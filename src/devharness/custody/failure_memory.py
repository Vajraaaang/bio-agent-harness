"""Layer 0 failure memory, checkpoint recommendation, and anti-thrashing loop detection."""

from __future__ import annotations

import re
import sqlite3
from collections import deque
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Any, Literal

from pydantic import Field

from devharness.custody.canonical import (
    DIGEST_RE,
    Digest,
    FrozenContract,
    NonemptyText,
    parse_strict_json,
    sha256_json,
)
from devharness.custody.epistemic import BACKTRACK_TRIGGERS, BacktrackTrigger
from devharness.custody.ledger import CustodyLedger

CheckpointStrategy = Literal[
    "provenance_ancestor",
    "root_intake",
    "branch_prior_run_fallback",
    "branch_latest_clean",
    "no_clean_checkpoint",
]
DeadEndSourceKind = Literal[
    "branch_backtrack",
    "branch_retired",
    "deterministic_run_failure",
    "critic_veto",
]
FailureClass = Literal["deterministic", "transient", "unknown"]
LoopDecision = Literal[
    "allow",
    "allow_with_warning",
    "override_allowed",
    "block_cross_branch_repeat",
    "block_repeated_same_branch",
]

_AUXILIARY_MEASUREMENT_CLASSES: frozenset[str] = frozenset(
    {"derived_result", "metadata_only", "plot_spec"}
)
_COUNT1_TAINTED_CLASSES: frozenset[str] = frozenset(
    {"continuous_normalized", "ambient_adjusted_counts"}
)
_COUNT1_MARKER_RE = re.compile(
    r"(?:count[-_ ]?1|tainted_noncount|non[-_]?count|continuous_normalized|"
    r"ambient_adjusted|log1p|normalized_counts|\btpm\b|\brpkm\b|\bfpkm\b)",
    re.IGNORECASE,
)
_TRANSIENT_RE_RULES: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\b(?:timed?\s*out|timeout|deadline exceeded)\b", re.I), "timeout"),
    (re.compile(r"\b(?:cancell?ed|interrupted)\b", re.I), "cancelled"),
    (
        re.compile(
            r"(?:oci_unavailable|oci runtime unavailable|container runtime|"
            r"daemon is not running|docker|podman|image pull)",
            re.I,
        ),
        "oci_unavailable",
    ),
    (
        re.compile(
            r"(?:connection refused|connection reset|connection aborted|"
            r"temporarily unavailable|network is unreachable|broken pipe)",
            re.I,
        ),
        "network_or_io_transient",
    ),
    (
        re.compile(r"(?:database is locked|sqlite_busy|database table is locked)", re.I),
        "sqlite_busy",
    ),
    (
        re.compile(
            r"(?:\beagain\b|\bebusy\b|\beintr\b|\benospc\b|\bepipe\b|"
            r"no space left on device|resource temporarily unavailable)",
            re.I,
        ),
        "os_transient",
    ),
    (
        re.compile(
            r"(?:out of memory|\bmemoryerror\b|\boom\b|cannot allocate memory)",
            re.I,
        ),
        "oom_transient",
    ),
    (
        re.compile(
            r"(?:\b(?:http|status)\s*(?:429|502|503|504)\b|"
            r"429 too many requests|502 bad gateway|503 service unavailable|504 gateway timeout)",
            re.I,
        ),
        "http_transient",
    ),
)
_DETERMINISTIC_RULES: tuple[tuple[re.Pattern[str], str, BacktrackTrigger], ...] = (
    (_COUNT1_MARKER_RE, "count1_violation", "count1_tainted"),
    (
        re.compile(
            r"(?:confound|pseudoreplic|design rank|rank deficient|"
            r"not estimable|non-estimable|answerability|insufficient replicates|"
            r"single biological unit|collinear)",
            re.I,
        ),
        "design_confounded",
        "design_confounded",
    ),
    (
        re.compile(
            r"(?:validationerror|schema|invalid parameter|missing required|"
            r"unknown column|column not found|formula|\bkeyerror\b|\btypeerror\b|"
            r"\bvalueerror\b|invalid argument|bad parameter)",
            re.I,
        ),
        "invalid_parameters_or_schema",
        "runtime_error",
    ),
    (
        re.compile(
            r"(?:permissionerror|not visible on branch|hash mismatch|"
            r"missing handler|unknown kernel|policy|forbidden|custody)",
            re.I,
        ),
        "policy_or_custody_violation",
        "runtime_error",
    ),
    (
        re.compile(
            r"(?:syntaxerror|nameerror|zerodivisionerror|importerror|"
            r"modulenotfounderror|attributeerror|indexerror|runtimeerror|"
            r"traceback|non-zero exit|exit code)",
            re.I,
        ),
        "runtime_deterministic_error",
        "runtime_error",
    ),
)
_TRANSIENT_RETURNCODES: frozenset[int] = frozenset({137, 143, -9, -15})


class CheckpointRecommendation(FrozenContract):
    """Deepest untainted provenance checkpoint recommendation for branch backtracking."""

    session_id: NonemptyText
    branch_id: NonemptyText
    strategy: CheckpointStrategy
    recommended_from_run_id: str | None = None
    recommended_from_branch_id: str | None = None
    recommended_from_dag_node: Digest | None = None
    recommended_from_artifact_ids: tuple[str, ...] = ()
    target_failed_run_id: str | None = None
    target_tainted_artifact_id: str | None = None
    require_count_1: bool = False
    tainted_run_ids: tuple[str, ...] = ()
    tainted_artifact_ids: tuple[str, ...] = ()
    candidate_depth: int | None = None
    rationale: NonemptyText
    clinical_release_allowed: Literal[False] = False


class DeadEndRecord(FrozenContract):
    """Structured dead-end constraint projected from custody events, runs, and critic vetoes."""

    dead_end_id: NonemptyText
    session_id: NonemptyText
    branch_id: NonemptyText
    superseded_by_branch_id: str | None = None
    source_kind: DeadEndSourceKind
    trigger: BacktrackTrigger | None = None
    defect_code: str | None = None
    failed_run_id: str | None = None
    from_run_id: str | None = None
    kernel_id: str | None = None
    failure_class: FailureClass | None = None
    failure_fingerprint: Digest | None = None
    constraint: NonemptyText
    reason: str = ""
    event_seq: int | None = None
    created_at: str = ""


class DeadEndMemory(FrozenContract):
    """Session-wide or branch-filtered summary of recorded dead ends and failure constraints."""

    session_id: NonemptyText
    dead_ends: tuple[DeadEndRecord, ...] = ()
    total_count: int = 0
    by_trigger: dict[str, int] = Field(default_factory=dict)
    retired_branch_ids: tuple[str, ...] = ()
    deterministic_failure_fingerprints: tuple[Digest, ...] = ()
    clinical_release_allowed: Literal[False] = False


class FailureClassification(FrozenContract):
    """Deterministic vs transient classification for a run failure or abstention."""

    failure_class: FailureClass
    reason_code: NonemptyText
    suggested_defect_code: str | None = None
    suggested_trigger: BacktrackTrigger | None = None
    is_retryable_without_override: bool


class FailureMatch(FrozenContract):
    """Prior deterministic failure matching a candidate execution fingerprint."""

    run_id: NonemptyText
    branch_id: NonemptyText
    kernel_id: NonemptyText
    status: NonemptyText
    failure_class: Literal["deterministic"] = "deterministic"
    defect_code: str | None = None
    trigger: BacktrackTrigger | None = None
    error: str | None = None
    from_backtrack: bool = False
    created_at: str = ""


class FailureLoopCheckResult(FrozenContract):
    """Anti-thrashing decision for repeating a deterministic failure across or within branches."""

    session_id: NonemptyText
    branch_id: NonemptyText
    fingerprint: Digest
    blocked: bool
    decision: LoopDecision
    prior_match_count: int
    same_branch_match_count: int
    cross_branch_match_count: int
    prior_matches: tuple[FailureMatch, ...] = ()
    transient_match_count: int = 0
    override_reason: str | None = None
    message: str = ""
    clinical_release_allowed: Literal[False] = False


@dataclass(frozen=True)
class _RunInfo:
    run_id: str
    plan_id: str
    branch_id: str
    kernel_id: str
    execution_lane: str
    status: str
    backend: str
    created_at: str
    plan_obj: dict[str, Any]
    receipt: dict[str, Any]
    event_seq: int | None
    dag_node: str | None


@dataclass(frozen=True)
class _ArtifactInfo:
    artifact_id: str
    sha256: str
    measurement_class: str
    count_1_verified: int
    tainted_noncount: int
    source_lane: str
    metadata: dict[str, Any]


@dataclass
class _ProvenanceState:
    visible_runs: set[str]
    runs: dict[str, _RunInfo]
    artifacts: dict[str, _ArtifactInfo]
    run_inputs: dict[str, list[str]]
    run_outputs: dict[str, list[str]]
    run_parent_runs: dict[str, list[str]]
    artifact_parents: dict[str, list[str]]
    artifact_producers: dict[str, list[str]]
    child_runs: dict[str, list[str]]
    child_artifacts: dict[str, list[str]]
    consumer_runs: dict[str, list[str]]
    veto_abstain_runs: set[str]
    backtrack_failed_runs: dict[str, tuple[BacktrackTrigger | None, str | None]]
    invalidated_runs: frozenset[str]
    invalidated_artifacts: frozenset[str]
    visible_art_cache: dict[str, bool]


@contextmanager
def _open_conn(
    ledger: CustodyLedger, conn: sqlite3.Connection | None
) -> Iterator[sqlite3.Connection]:
    if conn is not None:
        yield conn
        return
    with ledger.transaction() as tx_conn:
        yield tx_conn


def _parse_dict_json(raw: Any) -> dict[str, Any]:
    if not isinstance(raw, str) or not raw.strip():
        return {}
    parsed = parse_strict_json(raw)
    return parsed if isinstance(parsed, dict) else {}


def _truncate_text(text: str, *, max_len: int = 512) -> str:
    clean = " ".join(text.split())
    if not clean:
        return ""
    if len(clean) <= max_len:
        return clean
    return clean[: max_len - 3] + "..."


def _valid_trigger(val: Any) -> BacktrackTrigger | None:
    if isinstance(val, str) and val in BACKTRACK_TRIGGERS:
        return val  # type: ignore[return-value]
    return None


def _normalize_json_for_fp(val: Any) -> Any:
    if isinstance(val, tuple):
        return [_normalize_json_for_fp(item) for item in val]
    if isinstance(val, list):
        return [_normalize_json_for_fp(item) for item in val]
    if isinstance(val, dict):
        return {str(k): _normalize_json_for_fp(v) for k, v in val.items()}
    return val


def _append_unique(mapping: dict[str, list[str]], key: str, item: str) -> None:
    bucket = mapping.setdefault(key, [])
    if item not in bucket:
        bucket.append(item)


def _is_artifact_count1_tainted(art: _ArtifactInfo) -> bool:
    if art.measurement_class in _AUXILIARY_MEASUREMENT_CLASSES:
        return False
    return (
        art.measurement_class in _COUNT1_TAINTED_CLASSES
        or art.source_lane == "tier2_exploratory"
        or art.count_1_verified != 1
        or art.tainted_noncount != 0
    )


def collect_invalidated_compute_ids(
    ledger: CustodyLedger,
    *,
    session_id: str,
    conn: sqlite3.Connection | None = None,
) -> tuple[frozenset[str], frozenset[str]]:
    """Return (invalidated_run_ids, invalidated_artifact_ids) for compute invalidations."""
    inv_runs: set[str] = set()
    inv_artifacts: set[str] = set()
    with _open_conn(ledger, conn) as tx_conn:
        rows = tx_conn.execute(
            "SELECT payload_json FROM events "
            "WHERE session_id = ? AND kind = 'epistemic_invalidation' ORDER BY seq ASC",
            (session_id,),
        ).fetchall()
    for row in rows:
        payload = _parse_dict_json(row["payload_json"])
        impact = payload.get("impact")
        if not isinstance(impact, list):
            continue
        for item in impact:
            if not isinstance(item, dict) or str(item.get("use", "compute")) != "compute":
                continue
            ident = item.get("id")
            if not isinstance(ident, str) or not ident:
                continue
            kind = item.get("kind")
            if kind == "run":
                inv_runs.add(ident)
            elif kind == "artifact":
                inv_artifacts.add(ident)
    return frozenset(inv_runs), frozenset(inv_artifacts)


def compute_failure_fingerprint(
    *,
    kernel_id: str,
    canonical_parameters: Mapping[str, Any],
    resolved_input_sha256s: Mapping[str, str | Sequence[str]] | Sequence[str],
    execution_lane: Literal["tier1_curated", "tier2_exploratory"] = "tier1_curated",
    inline_code_sha256: str | None = None,
    language: str | None = None,
) -> str:
    """Compute a canonical SHA-256 execution fingerprint for deterministic failure matching."""
    if not isinstance(kernel_id, str) or not kernel_id.strip():
        raise ValueError("kernel_id must be a non-empty string")
    if execution_lane not in ("tier1_curated", "tier2_exploratory"):
        raise ValueError(f"Invalid execution_lane: {execution_lane!r}")
    if inline_code_sha256 is not None and (
        not isinstance(inline_code_sha256, str) or not DIGEST_RE.fullmatch(inline_code_sha256)
    ):
        raise ValueError(f"Invalid inline_code_sha256: {inline_code_sha256!r}")

    normalized_inputs: dict[str, str | list[str]] | list[str]
    if isinstance(resolved_input_sha256s, Mapping):
        norm_map: dict[str, str | list[str]] = {}
        for k, v in resolved_input_sha256s.items():
            key_str = str(k)
            if isinstance(v, str):
                if not DIGEST_RE.fullmatch(v):
                    raise ValueError(f"Invalid input SHA-256 digest for {key_str!r}: {v!r}")
                norm_map[key_str] = v
            elif isinstance(v, Sequence) and not isinstance(v, (bytes, bytearray)):
                items: list[str] = []
                for item in v:
                    if not isinstance(item, str) or not DIGEST_RE.fullmatch(item):
                        raise ValueError(f"Invalid input SHA-256 digest for {key_str!r}: {item!r}")
                    items.append(item)
                norm_map[key_str] = items
            else:
                raise TypeError(f"Unsupported input digest value for {key_str!r}")
        normalized_inputs = norm_map
    elif isinstance(resolved_input_sha256s, Sequence) and not isinstance(
        resolved_input_sha256s, (str, bytes, bytearray)
    ):
        seq_items: list[str] = []
        for item in resolved_input_sha256s:
            if not isinstance(item, str) or not DIGEST_RE.fullmatch(item):
                raise ValueError(f"Invalid input SHA-256 digest: {item!r}")
            seq_items.append(item)
        normalized_inputs = seq_items
    else:
        raise TypeError("resolved_input_sha256s must be a mapping or sequence of SHA-256 digests")

    norm_params = _normalize_json_for_fp(dict(canonical_parameters))
    return sha256_json(
        {
            "schema_version": "devharness.failure-fp/1",
            "execution_lane": execution_lane,
            "kernel_id": kernel_id.strip(),
            "canonical_parameters": norm_params,
            "resolved_inputs": normalized_inputs,
            "inline_code_sha256": inline_code_sha256,
            "language": language,
        }
    )


def classify_failure(
    *,
    status: str,
    backend: str | None = None,
    error: str | None = None,
    timed_out: bool = False,
    returncode: int | None = None,
) -> FailureClassification:
    """Classify a run failure or abstention as transient, deterministic, or unknown."""
    if status == "cancelled":
        return FailureClassification(
            failure_class="transient",
            reason_code="run_cancelled",
            is_retryable_without_override=True,
        )
    if backend in ("oci_cancelled", "oci_unavailable") or (
        isinstance(backend, str) and backend.startswith("transient:")
    ):
        return FailureClassification(
            failure_class="transient",
            reason_code=str(backend),
            is_retryable_without_override=True,
        )
    if timed_out:
        return FailureClassification(
            failure_class="transient",
            reason_code="execution_timed_out",
            is_retryable_without_override=True,
        )
    if returncode in _TRANSIENT_RETURNCODES:
        return FailureClassification(
            failure_class="transient",
            reason_code="process_killed_or_oom",
            is_retryable_without_override=True,
        )

    err_text = error.strip() if isinstance(error, str) else ""
    for pattern, code in _TRANSIENT_RE_RULES:
        if err_text and pattern.search(err_text):
            return FailureClassification(
                failure_class="transient",
                reason_code=code,
                is_retryable_without_override=True,
            )

    if status in ("completed", "queued", "running"):
        return FailureClassification(
            failure_class="unknown",
            reason_code=f"status_{status}",
            is_retryable_without_override=True,
        )

    if backend == "oci_r_unsupported":
        return FailureClassification(
            failure_class="deterministic",
            reason_code="oci_r_unsupported",
            suggested_defect_code="oci_r_unsupported",
            suggested_trigger="runtime_error",
            is_retryable_without_override=False,
        )

    for det_pat, reason_code, trigger in _DETERMINISTIC_RULES:
        if err_text and det_pat.search(err_text):
            return FailureClassification(
                failure_class="deterministic",
                reason_code=reason_code,
                suggested_defect_code=reason_code,
                suggested_trigger=trigger,
                is_retryable_without_override=False,
            )

    if status == "abstained":
        return FailureClassification(
            failure_class="deterministic",
            reason_code="run_abstained",
            suggested_defect_code="design_confounded",
            suggested_trigger="design_confounded",
            is_retryable_without_override=False,
        )

    if (returncode is not None and returncode != 0) or err_text:
        return FailureClassification(
            failure_class="deterministic",
            reason_code="runtime_deterministic_error",
            suggested_defect_code="runtime_deterministic_error",
            suggested_trigger="runtime_error",
            is_retryable_without_override=False,
        )

    return FailureClassification(
        failure_class="unknown",
        reason_code="missing_error_signal",
        is_retryable_without_override=True,
    )


def _load_session_runs(conn: sqlite3.Connection, session_id: str) -> dict[str, _RunInfo]:
    ev_rows = conn.execute(
        "SELECT seq, kind, payload_json FROM events WHERE session_id = ? "
        "AND kind IN ('run_completed', 'run_failed', 'run_abstained', 'run_cancelled', "
        "'plan_frozen', 'plan_auto_recorded') ORDER BY seq ASC",
        (session_id,),
    ).fetchall()
    run_seq: dict[str, int] = {}
    run_dag: dict[str, str] = {}
    plan_seq: dict[str, int] = {}
    for er in ev_rows:
        parsed = _parse_dict_json(er["payload_json"])
        seq = int(er["seq"])
        kind = str(er["kind"])
        if kind.startswith("run_"):
            rid = parsed.get("run_id")
            if isinstance(rid, str) and rid:
                run_seq[rid] = seq
                dag_node = parsed.get("dag_node_sha256")
                if isinstance(dag_node, str) and DIGEST_RE.fullmatch(dag_node):
                    run_dag[rid] = dag_node
        else:
            pid = parsed.get("plan_id")
            if isinstance(pid, str) and pid:
                plan_seq[pid] = seq

    rows = conn.execute(
        "SELECT r.run_id, r.plan_id, r.status, r.backend, r.receipt_json, r.created_at, "
        "p.branch_id, p.kernel_id, p.execution_lane, p.plan_json "
        "FROM runs r JOIN plans p ON r.plan_id = p.plan_id "
        "WHERE r.session_id = ? ORDER BY r.created_at ASC, r.run_id ASC",
        (session_id,),
    ).fetchall()
    runs: dict[str, _RunInfo] = {}
    for rr in rows:
        rid = str(rr["run_id"])
        pid = str(rr["plan_id"])
        runs[rid] = _RunInfo(
            run_id=rid,
            plan_id=pid,
            branch_id=str(rr["branch_id"]),
            kernel_id=str(rr["kernel_id"]),
            execution_lane=str(rr["execution_lane"]),
            status=str(rr["status"]),
            backend=str(rr["backend"]),
            created_at=str(rr["created_at"]),
            plan_obj=_parse_dict_json(rr["plan_json"]),
            receipt=_parse_dict_json(rr["receipt_json"]),
            event_seq=run_seq.get(rid, plan_seq.get(pid)),
            dag_node=run_dag.get(rid),
        )
    return runs


def _load_backtrack_failed_runs(
    conn: sqlite3.Connection, session_id: str
) -> dict[str, tuple[BacktrackTrigger | None, str | None]]:
    rows = conn.execute(
        "SELECT payload_json FROM events "
        "WHERE session_id = ? AND kind = 'branch_backtrack' ORDER BY seq ASC",
        (session_id,),
    ).fetchall()
    out: dict[str, tuple[BacktrackTrigger | None, str | None]] = {}
    for er in rows:
        payload = _parse_dict_json(er["payload_json"])
        frid = payload.get("failed_run_id")
        if not isinstance(frid, str) or not frid:
            continue
        trig = _valid_trigger(payload.get("backtrack_trigger"))
        if trig == "hypothesis_pivot":
            continue
        raw_def = payload.get("defect_code")
        defect = str(raw_def).strip() if isinstance(raw_def, str) and raw_def.strip() else None
        out[frid] = (trig, defect)
    return out


def _load_provenance_state(
    conn: sqlite3.Connection,
    ledger: CustodyLedger,
    *,
    session_id: str,
    branch_id: str,
) -> _ProvenanceState:
    visible_runs = ledger.branch_visible_run_ids(session_id, branch_id, conn=conn)
    runs = _load_session_runs(conn, session_id)
    art_rows = conn.execute(
        "SELECT artifact_id, sha256, measurement_class, count_1_verified, "
        "tainted_noncount, source_lane, metadata_json FROM artifacts WHERE session_id = ?",
        (session_id,),
    ).fetchall()
    artifacts = {
        str(ar["artifact_id"]): _ArtifactInfo(
            artifact_id=str(ar["artifact_id"]),
            sha256=str(ar["sha256"]),
            measurement_class=str(ar["measurement_class"]),
            count_1_verified=int(ar["count_1_verified"]),
            tainted_noncount=int(ar["tainted_noncount"]),
            source_lane=str(ar["source_lane"]),
            metadata=_parse_dict_json(ar["metadata_json"]),
        )
        for ar in art_rows
    }

    run_inputs: dict[str, list[str]] = {}
    run_outputs: dict[str, list[str]] = {}
    run_parent_runs: dict[str, list[str]] = {}
    artifact_parents: dict[str, list[str]] = {}
    artifact_producers: dict[str, list[str]] = {}
    child_runs: dict[str, list[str]] = {}
    child_artifacts: dict[str, list[str]] = {}
    consumer_runs: dict[str, list[str]] = {}

    edge_rows = conn.execute(
        "SELECT source_kind, source_id, target_kind, target_id FROM dependency_edges "
        "WHERE session_id = ? AND edge_use = 'compute'",
        (session_id,),
    ).fetchall()
    for er in edge_rows:
        sk, sid, tk, tid = (
            str(er["source_kind"]),
            str(er["source_id"]),
            str(er["target_kind"]),
            str(er["target_id"]),
        )
        if sk == "artifact" and tk == "run" and tid in visible_runs and sid in artifacts:
            _append_unique(run_inputs, tid, sid)
            _append_unique(consumer_runs, sid, tid)
        elif sk == "run" and tk == "artifact" and sid in visible_runs and tid in artifacts:
            _append_unique(run_outputs, sid, tid)
            _append_unique(artifact_producers, tid, sid)
        elif sk == "run" and tk == "run" and sid in visible_runs and tid in visible_runs:
            _append_unique(run_parent_runs, tid, sid)
            _append_unique(child_runs, sid, tid)

    for rid in visible_runs:
        info = runs.get(rid)
        if info is None:
            continue
        p_rid = info.receipt.get("parent_run_id")
        if isinstance(p_rid, str) and p_rid in visible_runs:
            _append_unique(run_parent_runs, rid, p_rid)
            _append_unique(child_runs, p_rid, rid)
        in_aids = info.receipt.get("input_artifact_ids")
        if isinstance(in_aids, list):
            for aid in in_aids:
                if isinstance(aid, str) and aid in artifacts:
                    _append_unique(run_inputs, rid, aid)
                    _append_unique(consumer_runs, aid, rid)

    for aid, art in artifacts.items():
        meta_rid = art.metadata.get("run_id")
        if isinstance(meta_rid, str) and meta_rid in visible_runs:
            _append_unique(run_outputs, meta_rid, aid)
            _append_unique(artifact_producers, aid, meta_rid)

    lin_rows = conn.execute(
        "SELECT l.child_artifact_id, l.parent_artifact_id FROM artifact_lineage l "
        "JOIN artifacts c ON l.child_artifact_id = c.artifact_id "
        "WHERE c.session_id = ?",
        (session_id,),
    ).fetchall()
    for lr in lin_rows:
        c_id, p_id = str(lr["child_artifact_id"]), str(lr["parent_artifact_id"])
        if c_id in artifacts and p_id in artifacts:
            _append_unique(artifact_parents, c_id, p_id)
            _append_unique(child_artifacts, p_id, c_id)

    rev_rows = conn.execute(
        "SELECT run_id FROM critic_reviews "
        "WHERE session_id = ? AND stale = 0 AND verdict IN ('VETO', 'ABSTAIN') "
        "AND run_id IS NOT NULL",
        (session_id,),
    ).fetchall()
    veto_abstain_runs = {str(rr["run_id"]) for rr in rev_rows}
    backtrack_failed_runs = _load_backtrack_failed_runs(conn, session_id)
    inv_runs, inv_arts = collect_invalidated_compute_ids(ledger, session_id=session_id, conn=conn)

    return _ProvenanceState(
        visible_runs=visible_runs,
        runs=runs,
        artifacts=artifacts,
        run_inputs=run_inputs,
        run_outputs=run_outputs,
        run_parent_runs=run_parent_runs,
        artifact_parents=artifact_parents,
        artifact_producers=artifact_producers,
        child_runs=child_runs,
        child_artifacts=child_artifacts,
        consumer_runs=consumer_runs,
        veto_abstain_runs=veto_abstain_runs,
        backtrack_failed_runs=backtrack_failed_runs,
        invalidated_runs=inv_runs,
        invalidated_artifacts=inv_arts,
        visible_art_cache={},
    )


def _is_art_visible(
    state: _ProvenanceState,
    ledger: CustodyLedger,
    conn: sqlite3.Connection,
    *,
    session_id: str,
    branch_id: str,
    artifact_id: str,
) -> bool:
    cached = state.visible_art_cache.get(artifact_id)
    if cached is not None:
        return cached
    vis = ledger.is_artifact_visible_on_branch(session_id, branch_id, artifact_id, conn=conn)
    state.visible_art_cache[artifact_id] = vis
    return vis


def _detect_require_count_1(
    state: _ProvenanceState,
    *,
    seed_runs: set[str],
    tainted_artifact_id: str | None,
    backtrack_trigger: BacktrackTrigger | None,
    require_count_1: bool | None,
) -> bool:
    if require_count_1 is not None:
        return bool(require_count_1)
    if backtrack_trigger == "count1_tainted":
        return True
    if tainted_artifact_id is not None:
        art = state.artifacts.get(tainted_artifact_id)
        if art is not None and _is_artifact_count1_tainted(art):
            return True
    for rid in seed_runs:
        info = state.runs.get(rid)
        if info is None:
            continue
        if info.receipt.get("count_1_verified") is False:
            return True
        err = info.receipt.get("error")
        defect = info.receipt.get("defect_code")
        bt_info = state.backtrack_failed_runs.get(rid)
        bt_trig = bt_info[0] if bt_info is not None else None
        bt_def = bt_info[1] if bt_info is not None else None
        if bt_trig == "count1_tainted":
            return True
        for text in (err, defect, bt_def):
            if isinstance(text, str) and _COUNT1_MARKER_RE.search(text):
                return True
    return False


def _compute_forward_taint(
    state: _ProvenanceState,
    seed_runs: set[str],
    seed_artifacts: set[str],
) -> tuple[set[str], set[str]]:
    tainted_runs: set[str] = set()
    tainted_arts: set[str] = set()
    r_q: deque[str] = deque(seed_runs)
    a_q: deque[str] = deque(seed_artifacts)
    while r_q or a_q:
        while r_q:
            rid = r_q.popleft()
            if rid in tainted_runs:
                continue
            tainted_runs.add(rid)
            for child_r in state.child_runs.get(rid, ()):
                if child_r not in tainted_runs:
                    r_q.append(child_r)
            for out_a in state.run_outputs.get(rid, ()):
                if out_a not in tainted_arts:
                    a_q.append(out_a)
        while a_q:
            aid = a_q.popleft()
            if aid in tainted_arts:
                continue
            tainted_arts.add(aid)
            for child_a in state.child_artifacts.get(aid, ()):
                if child_a not in tainted_arts:
                    a_q.append(child_a)
            for cons_r in state.consumer_runs.get(aid, ()):
                if cons_r not in tainted_runs:
                    r_q.append(cons_r)
    return tainted_runs, tainted_arts


def _classify_intrinsic_taint(
    state: _ProvenanceState,
    ledger: CustodyLedger,
    conn: sqlite3.Connection,
    *,
    session_id: str,
    branch_id: str,
    forward_runs: set[str],
    forward_arts: set[str],
    tainted_artifact_id: str | None,
    require_count_1: bool,
) -> tuple[set[str], set[str]]:
    tainted_runs: set[str] = set(forward_runs)
    tainted_arts: set[str] = set(forward_arts)

    for aid, art in state.artifacts.items():
        if (
            aid in state.invalidated_artifacts
            or (require_count_1 and _is_artifact_count1_tainted(art))
            or not _is_art_visible(
                state, ledger, conn, session_id=session_id, branch_id=branch_id, artifact_id=aid
            )
        ):
            tainted_arts.add(aid)

    for rid in state.visible_runs:
        info = state.runs.get(rid)
        if info is None:
            tainted_runs.add(rid)
            continue
        rec_status = info.receipt.get("status")
        if (
            rid in state.invalidated_runs
            or info.status != "completed"
            or (isinstance(rec_status, str) and rec_status != "completed")
            or rid in state.veto_abstain_runs
            or rid in state.backtrack_failed_runs
            or (
                tainted_artifact_id is not None
                and tainted_artifact_id in state.run_outputs.get(rid, ())
            )
        ):
            tainted_runs.add(rid)
            continue
        if require_count_1:
            if (
                info.execution_lane == "tier2_exploratory"
                or info.receipt.get("count_1_verified") is False
            ):
                tainted_runs.add(rid)
                continue
            linked_arts = [*state.run_outputs.get(rid, ()), *state.run_inputs.get(rid, ())]
            if any(
                _is_artifact_count1_tainted(state.artifacts[a])
                for a in linked_arts
                if a in state.artifacts
            ):
                tainted_runs.add(rid)

    return tainted_runs, tainted_arts


def _collect_backward_ancestors(
    state: _ProvenanceState,
    start_runs: set[str],
    start_arts: set[str],
) -> tuple[set[str], set[str]]:
    seen_runs: set[str] = set()
    seen_arts: set[str] = set()
    r_q: deque[str] = deque(start_runs)
    a_q: deque[str] = deque(start_arts)
    while r_q or a_q:
        while r_q:
            rid = r_q.popleft()
            if rid in seen_runs:
                continue
            seen_runs.add(rid)
            for p_rid in state.run_parent_runs.get(rid, ()):
                if p_rid not in seen_runs:
                    r_q.append(p_rid)
            for in_aid in state.run_inputs.get(rid, ()):
                if in_aid not in seen_arts:
                    a_q.append(in_aid)
        while a_q:
            aid = a_q.popleft()
            if aid in seen_arts:
                continue
            seen_arts.add(aid)
            for p_aid in state.artifact_parents.get(aid, ()):
                if p_aid not in seen_arts:
                    a_q.append(p_aid)
            for prod_r in state.artifact_producers.get(aid, ()):
                if prod_r not in seen_runs:
                    r_q.append(prod_r)
    return seen_runs, seen_arts


def _has_clean_ancestry(
    run_id: str,
    state: _ProvenanceState,
    tainted_runs: set[str],
    tainted_arts: set[str],
) -> bool:
    if run_id in tainted_runs:
        return False
    anc_runs, anc_arts = _collect_backward_ancestors(state, {run_id}, set())
    return not any(r in tainted_runs for r in anc_runs) and not any(
        a in tainted_arts for a in anc_arts
    )


def _make_depth_calculators(
    state: _ProvenanceState,
) -> tuple[Callable[[str], int], Callable[[str], int]]:
    run_memo: dict[str, int] = {}
    art_memo: dict[str, int] = {}
    active_runs: set[str] = set()
    active_arts: set[str] = set()

    def depth_art(aid: str) -> int:
        if aid in art_memo:
            return art_memo[aid]
        if aid in active_arts:
            return 0
        active_arts.add(aid)
        best = 0
        for pr in state.artifact_producers.get(aid, ()):
            if pr not in active_runs:
                best = max(best, 1 + depth_run(pr))
        for pa in state.artifact_parents.get(aid, ()):
            if pa not in active_arts:
                best = max(best, 1 + depth_art(pa))
        active_arts.remove(aid)
        art_memo[aid] = best
        return best

    def depth_run(rid: str) -> int:
        if rid in run_memo:
            return run_memo[rid]
        if rid in active_runs:
            return 0
        active_runs.add(rid)
        best = 0
        for pr in state.run_parent_runs.get(rid, ()):
            if pr not in active_runs:
                best = max(best, 1 + depth_run(pr))
        for ia in state.run_inputs.get(rid, ()):
            if ia not in active_arts:
                best = max(best, 1 + depth_art(ia))
        active_runs.remove(rid)
        run_memo[rid] = best
        return best

    return depth_run, depth_art


def _select_clean_run_artifacts(
    ledger: CustodyLedger,
    conn: sqlite3.Connection,
    *,
    session_id: str,
    branch_id: str,
    run_id: str,
    state: _ProvenanceState,
    tainted_arts: set[str],
    require_count_1: bool,
) -> tuple[str, ...]:
    selected: list[str] = []
    for aid in state.run_outputs.get(run_id, ()):
        if aid in tainted_arts:
            continue
        art = state.artifacts.get(aid)
        if art is None:
            continue
        if require_count_1 and (art.count_1_verified != 1 or art.tainted_noncount != 0):
            continue
        if ledger.is_artifact_visible_on_branch(
            session_id,
            branch_id,
            aid,
            up_to_run_id=run_id,
            allow_explicit_checkpoints=True,
            conn=conn,
        ):
            selected.append(aid)
    return tuple(selected)


def _auto_seed_runs(state: _ProvenanceState) -> set[str]:
    bad_runs: list[str] = []
    for rid in state.visible_runs:
        info = state.runs.get(rid)
        if info is None:
            continue
        rec_status = info.receipt.get("status")
        if (
            info.status != "completed"
            or (isinstance(rec_status, str) and rec_status != "completed")
            or rid in state.veto_abstain_runs
        ):
            bad_runs.append(rid)
    if not bad_runs:
        return set()
    latest = max(
        bad_runs,
        key=lambda r: (
            state.runs[r].event_seq or 0,
            state.runs[r].created_at,
            r,
        ),
    )
    return {latest}


def _find_best_clean_run(
    candidates: set[str],
    state: _ProvenanceState,
    tainted_runs: set[str],
    tainted_arts: set[str],
    depth_run: Callable[[str], int],
) -> str | None:
    valid = [
        rid
        for rid in candidates
        if rid in state.runs and _has_clean_ancestry(rid, state, tainted_runs, tainted_arts)
    ]
    if not valid:
        return None
    return max(
        valid,
        key=lambda r: (depth_run(r), state.runs[r].event_seq or 0, r),
    )


def _clean_intake_artifacts(
    state: _ProvenanceState,
    ledger: CustodyLedger,
    conn: sqlite3.Connection,
    *,
    session_id: str,
    branch_id: str,
    candidate_artifacts: Sequence[str],
    tainted_arts: set[str],
    require_count_1: bool,
) -> tuple[str, ...]:
    clean: list[str] = []
    for aid in sorted(set(candidate_artifacts)):
        art = state.artifacts.get(aid)
        if art is None or art.source_lane != "intake" or aid in tainted_arts:
            continue
        if require_count_1 and _is_artifact_count1_tainted(art):
            continue
        if _is_art_visible(
            state, ledger, conn, session_id=session_id, branch_id=branch_id, artifact_id=aid
        ):
            clean.append(aid)
    return tuple(clean)


def _recommend_unseeded(
    state: _ProvenanceState,
    ledger: CustodyLedger,
    conn: sqlite3.Connection,
    *,
    session_id: str,
    branch_id: str,
    tainted_runs: set[str],
    tainted_arts: set[str],
    tainted_run_tuple: tuple[str, ...],
    tainted_art_tuple: tuple[str, ...],
    effective_c1: bool,
    depth_run: Callable[[str], int],
) -> CheckpointRecommendation:
    best_clean = _find_best_clean_run(
        state.visible_runs, state, tainted_runs, tainted_arts, depth_run
    )
    if best_clean is not None:
        out_aids = _select_clean_run_artifacts(
            ledger,
            conn,
            session_id=session_id,
            branch_id=branch_id,
            run_id=best_clean,
            state=state,
            tainted_arts=tainted_arts,
            require_count_1=effective_c1,
        )
        return CheckpointRecommendation(
            session_id=session_id,
            branch_id=branch_id,
            strategy="branch_latest_clean",
            recommended_from_run_id=best_clean,
            recommended_from_branch_id=state.runs[best_clean].branch_id,
            recommended_from_dag_node=state.runs[best_clean].dag_node,
            recommended_from_artifact_ids=out_aids,
            require_count_1=effective_c1,
            tainted_run_ids=tainted_run_tuple,
            tainted_artifact_ids=tainted_art_tuple,
            candidate_depth=depth_run(best_clean),
            rationale=(
                f"No failed or tainted runs detected on branch {branch_id}; "
                f"selected latest clean run {best_clean}."
            ),
        )
    intakes = _clean_intake_artifacts(
        state,
        ledger,
        conn,
        session_id=session_id,
        branch_id=branch_id,
        candidate_artifacts=list(state.artifacts),
        tainted_arts=tainted_arts,
        require_count_1=effective_c1,
    )
    strategy: CheckpointStrategy = "root_intake" if intakes else "no_clean_checkpoint"
    rationale = (
        f"Selected clean intake artifacts on branch {branch_id}."
        if intakes
        else f"No clean runs or untainted intake artifacts found on branch {branch_id}."
    )
    return CheckpointRecommendation(
        session_id=session_id,
        branch_id=branch_id,
        strategy=strategy,
        recommended_from_artifact_ids=intakes,
        require_count_1=effective_c1,
        tainted_run_ids=tainted_run_tuple,
        tainted_artifact_ids=tainted_art_tuple,
        candidate_depth=0 if intakes else None,
        rationale=rationale,
    )


def _recommend_seeded(
    state: _ProvenanceState,
    ledger: CustodyLedger,
    conn: sqlite3.Connection,
    *,
    session_id: str,
    branch_id: str,
    seed_runs: set[str],
    seed_arts: set[str],
    failed_run_id: str | None,
    tainted_artifact_id: str | None,
    tainted_runs: set[str],
    tainted_arts: set[str],
    tainted_run_tuple: tuple[str, ...],
    tainted_art_tuple: tuple[str, ...],
    effective_c1: bool,
    depth_run: Callable[[str], int],
) -> CheckpointRecommendation:
    target_seed = failed_run_id or (next(iter(seed_runs)) if seed_runs else None)
    anc_runs, anc_arts = _collect_backward_ancestors(state, seed_runs, seed_arts)
    best_anc = _find_best_clean_run(
        anc_runs - seed_runs, state, tainted_runs, tainted_arts, depth_run
    )
    if best_anc is not None:
        out_aids = _select_clean_run_artifacts(
            ledger,
            conn,
            session_id=session_id,
            branch_id=branch_id,
            run_id=best_anc,
            state=state,
            tainted_arts=tainted_arts,
            require_count_1=effective_c1,
        )
        return CheckpointRecommendation(
            session_id=session_id,
            branch_id=branch_id,
            strategy="provenance_ancestor",
            recommended_from_run_id=best_anc,
            recommended_from_branch_id=state.runs[best_anc].branch_id,
            recommended_from_dag_node=state.runs[best_anc].dag_node,
            recommended_from_artifact_ids=out_aids,
            target_failed_run_id=target_seed,
            target_tainted_artifact_id=tainted_artifact_id,
            require_count_1=effective_c1,
            tainted_run_ids=tainted_run_tuple,
            tainted_artifact_ids=tainted_art_tuple,
            candidate_depth=depth_run(best_anc),
            rationale=(
                f"Selected deepest untainted provenance ancestor run {best_anc} "
                f"on branch {state.runs[best_anc].branch_id}."
            ),
        )

    anc_intakes = _clean_intake_artifacts(
        state,
        ledger,
        conn,
        session_id=session_id,
        branch_id=branch_id,
        candidate_artifacts=list(anc_arts),
        tainted_arts=tainted_arts,
        require_count_1=effective_c1,
    )
    if anc_intakes:
        return CheckpointRecommendation(
            session_id=session_id,
            branch_id=branch_id,
            strategy="root_intake",
            recommended_from_artifact_ids=anc_intakes,
            target_failed_run_id=target_seed,
            target_tainted_artifact_id=tainted_artifact_id,
            require_count_1=effective_c1,
            tainted_run_ids=tainted_run_tuple,
            tainted_artifact_ids=tainted_art_tuple,
            candidate_depth=0,
            rationale=(
                f"No clean ancestor run remained; falling back to clean intake artifacts "
                f"on branch {branch_id}."
            ),
        )

    unlinked_seed = (
        target_seed is not None
        and not state.run_inputs.get(target_seed)
        and not state.run_parent_runs.get(target_seed)
        and tainted_artifact_id is None
    )
    if unlinked_seed and target_seed is not None:
        seed_seq = state.runs[target_seed].event_seq
        prior_cands = {
            rid
            for rid in state.visible_runs
            if rid != target_seed
            and (
                seed_seq is None
                or ((r_seq := state.runs[rid].event_seq) is not None and r_seq < seed_seq)
            )
        }
        prior_best = _find_best_clean_run(prior_cands, state, tainted_runs, tainted_arts, depth_run)
        if prior_best is not None:
            out_aids = _select_clean_run_artifacts(
                ledger,
                conn,
                session_id=session_id,
                branch_id=branch_id,
                run_id=prior_best,
                state=state,
                tainted_arts=tainted_arts,
                require_count_1=effective_c1,
            )
            return CheckpointRecommendation(
                session_id=session_id,
                branch_id=branch_id,
                strategy="branch_prior_run_fallback",
                recommended_from_run_id=prior_best,
                recommended_from_branch_id=state.runs[prior_best].branch_id,
                recommended_from_dag_node=state.runs[prior_best].dag_node,
                recommended_from_artifact_ids=out_aids,
                target_failed_run_id=target_seed,
                target_tainted_artifact_id=tainted_artifact_id,
                require_count_1=effective_c1,
                tainted_run_ids=tainted_run_tuple,
                tainted_artifact_ids=tainted_art_tuple,
                candidate_depth=depth_run(prior_best),
                rationale=(
                    f"Target run {target_seed} had no provenance edges; "
                    f"fell back to prior clean run {prior_best}."
                ),
            )

    return CheckpointRecommendation(
        session_id=session_id,
        branch_id=branch_id,
        strategy="no_clean_checkpoint",
        target_failed_run_id=target_seed,
        target_tainted_artifact_id=tainted_artifact_id,
        require_count_1=effective_c1,
        tainted_run_ids=tainted_run_tuple,
        tainted_artifact_ids=tainted_art_tuple,
        candidate_depth=None,
        rationale=(
            f"All upstream candidates on branch {branch_id} are tainted or invalidated; "
            f"no clean checkpoint exists."
        ),
    )


def recommend_checkpoint(
    ledger: CustodyLedger,
    *,
    session_id: str,
    branch_id: str,
    failed_run_id: str | None = None,
    tainted_artifact_id: str | None = None,
    backtrack_trigger: BacktrackTrigger | None = None,
    require_count_1: bool | None = None,
    conn: sqlite3.Connection | None = None,
) -> CheckpointRecommendation:
    """Recommend the deepest untainted provenance checkpoint on a branch."""
    if backtrack_trigger is not None and backtrack_trigger not in BACKTRACK_TRIGGERS:
        raise ValueError(f"Invalid backtrack_trigger: {backtrack_trigger!r}")

    with _open_conn(ledger, conn) as tx_conn:
        state = _load_provenance_state(tx_conn, ledger, session_id=session_id, branch_id=branch_id)
        if failed_run_id is not None:
            if failed_run_id not in state.runs:
                raise KeyError(f"Unknown failed_run_id {failed_run_id!r} in session {session_id!r}")
            if failed_run_id not in state.visible_runs:
                raise ValueError(
                    f"failed_run_id {failed_run_id!r} is not visible on branch {branch_id!r}"
                )
        if tainted_artifact_id is not None:
            if tainted_artifact_id not in state.artifacts:
                raise KeyError(
                    f"Unknown tainted_artifact_id {tainted_artifact_id!r} in session {session_id!r}"
                )
            if not _is_art_visible(
                state,
                ledger,
                tx_conn,
                session_id=session_id,
                branch_id=branch_id,
                artifact_id=tainted_artifact_id,
            ):
                raise ValueError(
                    f"tainted_artifact_id {tainted_artifact_id!r} is not visible on "
                    f"branch {branch_id!r}"
                )

        seed_runs: set[str] = {failed_run_id} if failed_run_id is not None else set()
        seed_arts: set[str] = {tainted_artifact_id} if tainted_artifact_id is not None else set()
        if not seed_runs and not seed_arts:
            seed_runs = _auto_seed_runs(state)

        effective_c1 = _detect_require_count_1(
            state,
            seed_runs=seed_runs,
            tainted_artifact_id=tainted_artifact_id,
            backtrack_trigger=backtrack_trigger,
            require_count_1=require_count_1,
        )
        fwd_runs, fwd_arts = _compute_forward_taint(state, seed_runs, seed_arts)
        tainted_runs, tainted_arts = _classify_intrinsic_taint(
            state,
            ledger,
            tx_conn,
            session_id=session_id,
            branch_id=branch_id,
            forward_runs=fwd_runs,
            forward_arts=fwd_arts,
            tainted_artifact_id=tainted_artifact_id,
            require_count_1=effective_c1,
        )
        depth_run, _ = _make_depth_calculators(state)
        tainted_run_tuple = tuple(sorted(r for r in tainted_runs if r in state.visible_runs))
        tainted_art_tuple = tuple(sorted(a for a in tainted_arts if a in state.artifacts))

        if not seed_runs and not seed_arts:
            return _recommend_unseeded(
                state,
                ledger,
                tx_conn,
                session_id=session_id,
                branch_id=branch_id,
                tainted_runs=tainted_runs,
                tainted_arts=tainted_arts,
                tainted_run_tuple=tainted_run_tuple,
                tainted_art_tuple=tainted_art_tuple,
                effective_c1=effective_c1,
                depth_run=depth_run,
            )
        return _recommend_seeded(
            state,
            ledger,
            tx_conn,
            session_id=session_id,
            branch_id=branch_id,
            seed_runs=seed_runs,
            seed_arts=seed_arts,
            failed_run_id=failed_run_id,
            tainted_artifact_id=tainted_artifact_id,
            tainted_runs=tainted_runs,
            tainted_arts=tainted_arts,
            tainted_run_tuple=tainted_run_tuple,
            tainted_art_tuple=tainted_art_tuple,
            effective_c1=effective_c1,
            depth_run=depth_run,
        )


def _extract_veto_holds(report: dict[str, Any]) -> list[str]:
    holds: list[str] = []
    raw_holds = report.get("holds")
    if isinstance(raw_holds, list):
        for h in raw_holds:
            if isinstance(h, dict):
                code = h.get("code") or h.get("reason_code") or h.get("message")
                if isinstance(code, str) and code.strip():
                    holds.append(code.strip())
            elif isinstance(h, str) and h.strip():
                holds.append(h.strip())
    if not holds:
        pr = report.get("primary_reason") or report.get("reason")
        if isinstance(pr, str) and pr.strip():
            holds.append(pr.strip())
    return holds


def _resolve_legacy_run_fingerprint(
    info: _RunInfo,
    art_sha_by_id: dict[str, str],
) -> str | None:
    raw_fp = info.receipt.get("execution_fingerprint")
    if isinstance(raw_fp, str) and DIGEST_RE.fullmatch(raw_fp):
        return raw_fp
    plan = info.plan_obj
    if not plan:
        return None
    raw_in_aids = plan.get("input_artifact_ids")
    if raw_in_aids is None:
        raw_in_aids = info.receipt.get("input_artifact_ids")
    resolved_seq: list[str] = []
    if isinstance(raw_in_aids, list):
        for aid in raw_in_aids:
            if not isinstance(aid, str) or aid not in art_sha_by_id:
                return None
            sha = art_sha_by_id[aid]
            if not DIGEST_RE.fullmatch(sha):
                return None
            resolved_seq.append(sha)
    lane = info.execution_lane
    if lane not in ("tier1_curated", "tier2_exploratory"):
        return None
    raw_params = plan.get("parameters")
    params = raw_params if isinstance(raw_params, dict) else {}
    code_sha = plan.get("code_sha256")
    valid_code_sha = (
        code_sha if isinstance(code_sha, str) and DIGEST_RE.fullmatch(code_sha) else None
    )
    lang = plan.get("language")
    return compute_failure_fingerprint(
        kernel_id=info.kernel_id,
        canonical_parameters=params,
        resolved_input_sha256s=resolved_seq,
        execution_lane=lane,  # type: ignore[arg-type]
        inline_code_sha256=valid_code_sha,
        language=str(lang) if isinstance(lang, str) and lang else None,
    )


def _run_classification(info: _RunInfo) -> FailureClassification:
    rec_fc = info.receipt.get("failure_class")
    err_raw = info.receipt.get("error")
    err_str = str(err_raw) if isinstance(err_raw, str) else None
    rc_raw = info.receipt.get("returncode")
    rc = int(rc_raw) if isinstance(rc_raw, int) and not isinstance(rc_raw, bool) else None
    cls_res = classify_failure(
        status=str(info.receipt.get("status") or info.status),
        backend=info.backend,
        error=err_str,
        timed_out=bool(info.receipt.get("timed_out", False)),
        returncode=rc,
    )
    if rec_fc in ("deterministic", "transient", "unknown") and rec_fc != cls_res.failure_class:
        return FailureClassification(
            failure_class=rec_fc,
            reason_code=cls_res.reason_code,
            suggested_defect_code=cls_res.suggested_defect_code,
            suggested_trigger=cls_res.suggested_trigger,
            is_retryable_without_override=(rec_fc != "deterministic"),
        )
    return cls_res


def _project_event_dead_ends(
    conn: sqlite3.Connection,
    *,
    session_id: str,
    runs: dict[str, _RunInfo],
    art_sha_by_id: dict[str, str],
    veto_holds_by_run: dict[str, list[str]],
) -> tuple[list[DeadEndRecord], set[str]]:
    bt_rows = conn.execute(
        "SELECT seq, payload_json, created_at FROM events "
        "WHERE session_id = ? AND kind = 'branch_backtrack' ORDER BY seq ASC",
        (session_id,),
    ).fetchall()
    ret_rows = conn.execute(
        "SELECT seq, payload_json, created_at FROM events "
        "WHERE session_id = ? AND kind = 'branch_retired' ORDER BY seq ASC",
        (session_id,),
    ).fetchall()

    records: list[DeadEndRecord] = []
    bt_pairs: set[tuple[str, str | None]] = set()
    covered_run_ids: set[str] = set()

    for er in bt_rows:
        p = _parse_dict_json(er["payload_json"])
        src_b = str(p.get("source_branch_id") or "")
        new_b = str(p.get("new_branch_id") or "") or None
        if not src_b:
            continue
        trig = _valid_trigger(p.get("backtrack_trigger"))
        frid = (
            p.get("failed_run_id")
            if isinstance(p.get("failed_run_id"), str) and p.get("failed_run_id")
            else None
        )
        from_rid = (
            p.get("from_run_id")
            if isinstance(p.get("from_run_id"), str) and p.get("from_run_id")
            else None
        )
        raw_def = p.get("defect_code")
        defect = str(raw_def).strip() if isinstance(raw_def, str) and raw_def.strip() else None
        retire_src = bool(p.get("retire_source", False))
        if not retire_src and trig is None and frid is None and defect is None:
            continue
        if retire_src:
            bt_pairs.add((src_b, new_b))

        kernel_id: str | None = None
        f_class: FailureClass | None = None
        f_fp: str | None = None
        reason_parts = [str(p.get("reason") or "")]
        if frid and frid in runs:
            covered_run_ids.add(frid)
            r_info = runs[frid]
            kernel_id = r_info.kernel_id
            r_cls = _run_classification(r_info)
            f_class = r_cls.failure_class
            f_fp = _resolve_legacy_run_fingerprint(r_info, art_sha_by_id)
            if not defect and r_info.receipt.get("defect_code"):
                defect = str(r_info.receipt["defect_code"])
            if isinstance(r_info.receipt.get("error"), str) and r_info.receipt["error"].strip():
                reason_parts.append(str(r_info.receipt["error"]))
        elif frid:
            covered_run_ids.add(frid)

        holds = veto_holds_by_run.get(frid, []) if frid else []
        constraint = f"Avoid dead end on branch {src_b}"
        if new_b:
            constraint += f" (superseded by {new_b})"
        if trig:
            constraint += f" [{trig}]"
        if holds:
            constraint += f" [holds: {', '.join(holds)}]"
        reason_text = _truncate_text("; ".join(part for part in reason_parts if part.strip()))

        records.append(
            DeadEndRecord(
                dead_end_id=f"bt:{int(er['seq'])}",
                session_id=session_id,
                branch_id=src_b,
                superseded_by_branch_id=new_b,
                source_kind="branch_backtrack",
                trigger=trig,
                defect_code=defect,
                failed_run_id=frid,
                from_run_id=from_rid,
                kernel_id=kernel_id,
                failure_class=f_class,
                failure_fingerprint=f_fp,
                constraint=_truncate_text(constraint, max_len=1024),
                reason=reason_text,
                event_seq=int(er["seq"]),
                created_at=str(er["created_at"]),
            )
        )

    for er in ret_rows:
        p = _parse_dict_json(er["payload_json"])
        bid = str(p.get("branch_id") or "")
        sup = p.get("superseded_by_branch_id")
        sup_b = str(sup) if isinstance(sup, str) and sup else None
        if not bid or (bid, sup_b) in bt_pairs:
            continue
        reason_text = _truncate_text(str(p.get("reason") or ""))
        constraint = f"Branch {bid} retired" + (f" in favor of {sup_b}" if sup_b else "")
        records.append(
            DeadEndRecord(
                dead_end_id=f"ret:{int(er['seq'])}",
                session_id=session_id,
                branch_id=bid,
                superseded_by_branch_id=sup_b,
                source_kind="branch_retired",
                constraint=_truncate_text(constraint, max_len=1024),
                reason=reason_text,
                event_seq=int(er["seq"]),
                created_at=str(er["created_at"]),
            )
        )

    return records, covered_run_ids


def _project_failed_run_dead_ends(
    *,
    session_id: str,
    runs: dict[str, _RunInfo],
    covered_runs: set[str],
    art_sha_by_id: dict[str, str],
    veto_holds_by_run: dict[str, list[str]],
) -> list[DeadEndRecord]:
    out: list[DeadEndRecord] = []
    for rid, info in runs.items():
        if rid in covered_runs or info.receipt.get("loop_blocked") is True:
            continue
        rec_status = str(info.receipt.get("status") or info.status)
        if info.status != "failed" and rec_status not in ("failed", "abstained"):
            continue
        r_cls = _run_classification(info)
        if r_cls.failure_class != "deterministic":
            continue
        covered_runs.add(rid)
        f_fp = _resolve_legacy_run_fingerprint(info, art_sha_by_id)
        defect = (
            str(info.receipt["defect_code"])
            if isinstance(info.receipt.get("defect_code"), str)
            else r_cls.suggested_defect_code
        )
        holds = veto_holds_by_run.get(rid, [])
        constraint = f"Deterministic failure in kernel {info.kernel_id} on branch {info.branch_id}"
        if defect:
            constraint += f" ({defect})"
        if holds:
            constraint += f" [holds: {', '.join(holds)}]"
        out.append(
            DeadEndRecord(
                dead_end_id=f"run:{rid}",
                session_id=session_id,
                branch_id=info.branch_id,
                source_kind="deterministic_run_failure",
                trigger=r_cls.suggested_trigger,
                defect_code=defect,
                failed_run_id=rid,
                kernel_id=info.kernel_id,
                failure_class="deterministic",
                failure_fingerprint=f_fp,
                constraint=_truncate_text(constraint, max_len=1024),
                reason=_truncate_text(str(info.receipt.get("error") or "")),
                event_seq=info.event_seq,
                created_at=info.created_at,
            )
        )
    return out


def _project_veto_dead_ends(
    conn: sqlite3.Connection,
    *,
    session_id: str,
    runs: dict[str, _RunInfo],
    covered_runs: set[str],
    veto_rows: list[sqlite3.Row],
) -> list[DeadEndRecord]:
    aim_branch_rows = conn.execute(
        "SELECT aim_id, branch_id FROM aims WHERE session_id = ?",
        (session_id,),
    ).fetchall()
    aim_branches = {str(ar["aim_id"]): str(ar["branch_id"]) for ar in aim_branch_rows}
    out: list[DeadEndRecord] = []
    for vr in veto_rows:
        v_rid = vr["run_id"] if isinstance(vr["run_id"], str) and vr["run_id"] else None
        if v_rid is not None and v_rid in covered_runs:
            continue
        v_run = runs.get(v_rid) if v_rid else None
        v_branch = (
            v_run.branch_id
            if v_run is not None
            else aim_branches.get(str(vr["aim_id"]), f"{session_id}:main")
        )
        holds = _extract_veto_holds(_parse_dict_json(vr["report_json"]))
        constraint = f"Critic VETO on aim {vr['aim_id']}"
        if holds:
            constraint += f" [holds: {', '.join(holds)}]"
        out.append(
            DeadEndRecord(
                dead_end_id=f"veto:{vr['review_id']}",
                session_id=session_id,
                branch_id=v_branch,
                source_kind="critic_veto",
                failed_run_id=v_rid,
                kernel_id=v_run.kernel_id if v_run is not None else None,
                constraint=_truncate_text(constraint, max_len=1024),
                reason=_truncate_text(", ".join(holds)),
                event_seq=v_run.event_seq if v_run is not None else None,
                created_at=str(vr["created_at"]),
            )
        )
    return out


def project_dead_ends(
    ledger: CustodyLedger,
    *,
    session_id: str,
    branch_id: str | None = None,
    limit: int = 200,
    conn: sqlite3.Connection | None = None,
) -> DeadEndMemory:
    """Project session or branch dead-end constraints from custody events, runs, and vetoes."""
    cap = max(1, min(int(limit), 2000))
    with _open_conn(ledger, conn) as tx_conn:
        runs = _load_session_runs(tx_conn, session_id)
        art_rows = tx_conn.execute(
            "SELECT artifact_id, sha256 FROM artifacts WHERE session_id = ?",
            (session_id,),
        ).fetchall()
        art_sha_by_id = {str(ar["artifact_id"]): str(ar["sha256"]) for ar in art_rows}

        veto_rows = tx_conn.execute(
            "SELECT review_id, aim_id, run_id, report_json, created_at FROM critic_reviews "
            "WHERE session_id = ? AND stale = 0 AND verdict = 'VETO' ORDER BY created_at ASC",
            (session_id,),
        ).fetchall()
        veto_holds_by_run: dict[str, list[str]] = {}
        for vr in veto_rows:
            v_rid = vr["run_id"]
            if isinstance(v_rid, str) and v_rid:
                veto_holds_by_run.setdefault(v_rid, []).extend(
                    _extract_veto_holds(_parse_dict_json(vr["report_json"]))
                )

        records, covered_runs = _project_event_dead_ends(
            tx_conn,
            session_id=session_id,
            runs=runs,
            art_sha_by_id=art_sha_by_id,
            veto_holds_by_run=veto_holds_by_run,
        )
        records.extend(
            _project_failed_run_dead_ends(
                session_id=session_id,
                runs=runs,
                covered_runs=covered_runs,
                art_sha_by_id=art_sha_by_id,
                veto_holds_by_run=veto_holds_by_run,
            )
        )
        records.extend(
            _project_veto_dead_ends(
                tx_conn,
                session_id=session_id,
                runs=runs,
                covered_runs=covered_runs,
                veto_rows=veto_rows,
            )
        )
        retired_rows = tx_conn.execute(
            "SELECT branch_id FROM branches WHERE session_id = ? AND status = 'retired' "
            "ORDER BY created_at ASC, branch_id ASC",
            (session_id,),
        ).fetchall()
        retired_branches = tuple(
            str(r["branch_id"])
            for r in retired_rows
            if branch_id is None or str(r["branch_id"]) == branch_id
        )

    if branch_id is not None:
        records = [rec for rec in records if rec.branch_id == branch_id]
    records.sort(
        key=lambda rec: (rec.event_seq or 0, rec.created_at, rec.dead_end_id), reverse=True
    )
    bounded = tuple(records[:cap])

    by_trigger: dict[str, int] = {}
    fps: list[str] = []
    for rec in bounded:
        if rec.trigger is not None:
            by_trigger[rec.trigger] = by_trigger.get(rec.trigger, 0) + 1
        if rec.failure_fingerprint is not None and rec.failure_fingerprint not in fps:
            fps.append(rec.failure_fingerprint)

    return DeadEndMemory(
        session_id=session_id,
        dead_ends=bounded,
        total_count=len(bounded),
        by_trigger=by_trigger,
        retired_branch_ids=retired_branches,
        deterministic_failure_fingerprints=tuple(fps),
    )


def match_deterministic_failure_loop(
    ledger: CustodyLedger,
    *,
    session_id: str,
    branch_id: str,
    kernel_id: str,
    canonical_parameters: Mapping[str, Any],
    resolved_input_sha256s: Mapping[str, str | Sequence[str]] | Sequence[str],
    execution_lane: Literal["tier1_curated", "tier2_exploratory"] = "tier1_curated",
    inline_code_sha256: str | None = None,
    language: str | None = None,
    force_retry_reason: str | None = None,
    max_same_branch_failures: int = 2,
    conn: sqlite3.Connection | None = None,
) -> FailureLoopCheckResult:
    """Check whether a planned execution repeats a prior deterministic failure."""
    if (
        isinstance(max_same_branch_failures, bool)
        or not isinstance(max_same_branch_failures, int)
        or max_same_branch_failures < 1
    ):
        raise ValueError("max_same_branch_failures must be a positive integer")

    fingerprint = compute_failure_fingerprint(
        kernel_id=kernel_id,
        canonical_parameters=canonical_parameters,
        resolved_input_sha256s=resolved_input_sha256s,
        execution_lane=execution_lane,
        inline_code_sha256=inline_code_sha256,
        language=language,
    )
    override_reason = force_retry_reason.strip() if isinstance(force_retry_reason, str) else ""
    clean_override: str | None = override_reason or None

    with _open_conn(ledger, conn) as tx_conn:
        runs = _load_session_runs(tx_conn, session_id)
        backtrack_failed = _load_backtrack_failed_runs(tx_conn, session_id)
        art_rows = tx_conn.execute(
            "SELECT artifact_id, sha256 FROM artifacts WHERE session_id = ?",
            (session_id,),
        ).fetchall()
        art_sha_by_id = {str(ar["artifact_id"]): str(ar["sha256"]) for ar in art_rows}

    matches: list[FailureMatch] = []
    same_count = 0
    cross_count = 0
    transient_count = 0

    for rid, info in runs.items():
        if info.receipt.get("loop_blocked") is True:
            continue
        cand_fp = _resolve_legacy_run_fingerprint(info, art_sha_by_id)
        if cand_fp != fingerprint:
            continue

        bt_entry = backtrack_failed.get(rid)
        rec_status = str(info.receipt.get("status") or info.status)
        is_failed_run = info.status == "failed" or rec_status in ("failed", "abstained")
        if not is_failed_run and bt_entry is None:
            continue

        cls_res = _run_classification(info)
        if cls_res.failure_class == "transient":
            transient_count += 1
            continue
        if cls_res.failure_class != "deterministic" and bt_entry is None:
            continue

        trig = bt_entry[0] if bt_entry is not None else cls_res.suggested_trigger
        defect = (
            (bt_entry[1] if bt_entry is not None else None)
            or (
                str(info.receipt["defect_code"])
                if isinstance(info.receipt.get("defect_code"), str)
                and info.receipt["defect_code"].strip()
                else None
            )
            or cls_res.suggested_defect_code
        )
        err_val = info.receipt.get("error")
        matches.append(
            FailureMatch(
                run_id=rid,
                branch_id=info.branch_id,
                kernel_id=info.kernel_id,
                status=rec_status,
                defect_code=defect,
                trigger=trig,
                error=str(err_val) if isinstance(err_val, str) else None,
                from_backtrack=bt_entry is not None,
                created_at=info.created_at,
            )
        )
        if info.branch_id == branch_id:
            same_count += 1
        else:
            cross_count += 1

    blocked = False
    decision: LoopDecision = "allow"
    message = ""
    if cross_count >= 1:
        if clean_override is not None:
            decision = "override_allowed"
            message = f"Cross-branch deterministic failure override approved: {clean_override}"
        else:
            blocked = True
            decision = "block_cross_branch_repeat"
            message = (
                f"Blocked identical retry of deterministic failure {fingerprint[:12]} "
                f"previously recorded on another branch."
            )
    elif same_count >= max_same_branch_failures:
        if clean_override is not None:
            decision = "override_allowed"
            message = f"Same-branch deterministic failure override approved: {clean_override}"
        else:
            blocked = True
            decision = "block_repeated_same_branch"
            message = (
                f"Blocked repeated retry ({same_count} prior deterministic failures) "
                f"of {fingerprint[:12]} on branch {branch_id}."
            )
    elif same_count >= 1:
        decision = "allow_with_warning"
        message = (
            f"Warning: {same_count} prior deterministic failure matches {fingerprint[:12]} "
            f"on branch {branch_id}."
        )

    return FailureLoopCheckResult(
        session_id=session_id,
        branch_id=branch_id,
        fingerprint=fingerprint,
        blocked=blocked,
        decision=decision,
        prior_match_count=len(matches),
        same_branch_match_count=same_count,
        cross_branch_match_count=cross_count,
        prior_matches=tuple(matches),
        transient_match_count=transient_count,
        override_reason=clean_override,
        message=message,
    )
