"""Single WAL SQLite custody ledger with row-to-row SHA-256 chain and immutability triggers."""

from __future__ import annotations

import errno
import os
import re
import sqlite3
import stat
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from devharness.custody.canonical import (
    DIGEST_RE,
    canonical_json_str,
    parse_strict_json,
    sha256_bytes,
    sha256_file,
    sha256_json,
    utc_now_iso,
)
from devharness.custody.dag import DagBinding, ExecutionDAG
from devharness.custody.fs import DIR_FLAGS, FILE_FLAGS, canonical_workspace_path, output_birth_ns
from devharness.custody.trust import (
    has_valid_dual_approval_pair,
    load_trust_store,
    validate_canonical_ed25519_b64,
    verify_approval,
)
from devharness.custody.v2_scope import RETIRED, RETIREMENT_POLICY, require_l1_scope

_OUTPUT_ATTEMPT: ContextVar[tuple[Path, str] | None] = ContextVar(
    "devharness_output_attempt", default=None
)

# A missing birth time cannot establish that the inode has been recycled.
# Older registrations stored only the exact digest, including a null birth.
_OUTPUT_ALIAS = (
    "(json_extract(metadata_json,'$._output_file') IN (?,?) "
    "OR json_extract(metadata_json,'$._output_inode')=?)"
)


@dataclass(frozen=True)
class _OutputIdentity:
    exact: str
    inode: str
    unknown_birth: str

    def bindings(self) -> tuple[str, str, str | None]:
        # Match a missing birth on either side. Two known generations must match exactly.
        return (
            self.exact,
            self.unknown_birth,
            self.inode if self.exact == self.unknown_birth else None,
        )


GENESIS_SHA256 = sha256_bytes(b"devharness.ledger.v2.genesis")
SCHEMA_VERSION = "devharness.ledger/2"
MIN_SQLITE_VERSION = (3, 51, 3)
SAFE_ARTIFACT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
SAFE_BRANCH_ID_RE = re.compile(r"^[A-Za-z0-9_.:-]{1,128}$")

_DDL_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS ledger_meta (
        singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
        schema_version TEXT NOT NULL CHECK(schema_version = 'devharness.ledger/2'),
        ledger_id TEXT NOT NULL UNIQUE,
        workspace_mode TEXT CHECK(workspace_mode IN ('public_only', 'private_offline')),
        clinical_release_allowed INTEGER NOT NULL DEFAULT 0 CHECK(clinical_release_allowed = 0),
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS events (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        event_id TEXT NOT NULL UNIQUE,
        session_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        payload_sha256 TEXT NOT NULL,
        prev_sha256 TEXT NOT NULL,
        event_sha256 TEXT NOT NULL UNIQUE,
        created_at TEXT NOT NULL,
        clinical_release_allowed INTEGER NOT NULL DEFAULT 0 CHECK(clinical_release_allowed = 0)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS sessions (
        session_id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        workspace_mode TEXT NOT NULL CHECK(workspace_mode IN ('public_only', 'private_offline')),
        revision INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS artifacts (
        artifact_id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL REFERENCES sessions(session_id),
        relative_path TEXT NOT NULL,
        sha256 TEXT NOT NULL,
        format TEXT NOT NULL,
        measurement_class TEXT NOT NULL CHECK(measurement_class IN (
            'raw_integer_counts',
            'length_scaled_expected_counts',
            'ambient_adjusted_counts',
            'continuous_normalized',
            'metadata_only',
            'derived_result',
            'plot_spec'
        )),
        count_1_verified INTEGER NOT NULL CHECK(
            count_1_verified IN (0, 1)
            AND (
                count_1_verified = 0
                OR (
                    tainted_noncount = 0
                    AND measurement_class IN ('raw_integer_counts', 'length_scaled_expected_counts')
                )
            )
        ),
        tainted_noncount INTEGER NOT NULL CHECK(tainted_noncount IN (0, 1)),
        privacy_class TEXT NOT NULL CHECK(privacy_class IN ('public', 'private')),
        source_lane TEXT NOT NULL CHECK(source_lane IN (
            'intake', 'tier1_curated', 'tier2_exploratory', 'export'
        )),
        metadata_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS artifact_lineage (
        child_artifact_id TEXT NOT NULL REFERENCES artifacts(artifact_id),
        parent_artifact_id TEXT NOT NULL REFERENCES artifacts(artifact_id),
        relation TEXT NOT NULL,
        PRIMARY KEY(child_artifact_id, parent_artifact_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS branches (
        branch_id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL REFERENCES sessions(session_id),
        parent_branch_id TEXT,
        title TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('active', 'retired')),
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS aims (
        aim_id TEXT NOT NULL,
        session_id TEXT NOT NULL REFERENCES sessions(session_id),
        branch_id TEXT NOT NULL REFERENCES branches(branch_id),
        kind TEXT NOT NULL,
        question TEXT NOT NULL,
        estimand TEXT NOT NULL,
        claim_type TEXT NOT NULL,
        epistemic_state TEXT NOT NULL CHECK(epistemic_state IN (
            'E0', 'E1', 'E2', 'E3', 'E4', 'E5', 'E6', 'E_ABSTAIN'
        )),
        claim_tier TEXT NOT NULL DEFAULT 'none' CHECK(claim_tier IN ('none', 'L1', 'L2', 'L3')),
        disposition TEXT NOT NULL DEFAULT 'active',
        definition_json TEXT NOT NULL,
        outcome_json TEXT,
        clinical_release_allowed INTEGER NOT NULL DEFAULT 0 CHECK(clinical_release_allowed = 0),
        updated_revision INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(session_id, aim_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS plans (
        plan_id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL REFERENCES sessions(session_id),
        aim_id TEXT,
        branch_id TEXT NOT NULL REFERENCES branches(branch_id),
        purpose TEXT NOT NULL CHECK(purpose IN ('exploratory', 'confirmatory', 'benchmark')),
        execution_lane TEXT NOT NULL CHECK(
            execution_lane IN ('tier1_curated', 'tier2_exploratory')
        ),
        kernel_id TEXT NOT NULL,
        calibration_status TEXT NOT NULL CHECK(calibration_status IN (
            'calibrated_L2', 'uncalibrated_L1', 'operator_acknowledged_L1'
        )),
        plan_json TEXT NOT NULL,
        plan_sha256 TEXT NOT NULL UNIQUE,
        clinical_release_allowed INTEGER NOT NULL DEFAULT 0 CHECK(clinical_release_allowed = 0),
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS approvals (
        approval_id TEXT PRIMARY KEY,
        plan_id TEXT NOT NULL REFERENCES plans(plan_id),
        plan_sha256 TEXT NOT NULL,
        role TEXT NOT NULL CHECK(role IN ('author', 'reviewer', 'operator', 'calibrator')),
        key_id TEXT NOT NULL,
        signer_id TEXT NOT NULL,
        public_key_sha256 TEXT NOT NULL,
        nonce TEXT NOT NULL UNIQUE,
        approval_sha256 TEXT NOT NULL UNIQUE,
        signature TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        verified_at TEXT NOT NULL,
        event_seq INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS runs (
        run_id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL REFERENCES sessions(session_id),
        plan_id TEXT NOT NULL REFERENCES plans(plan_id),
        plan_sha256 TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN (
            'queued', 'running', 'completed', 'failed', 'cancelled'
        )),
        backend TEXT NOT NULL,
        tasks_json TEXT NOT NULL,
        receipt_json TEXT,
        receipt_sha256 TEXT,
        evidence_tier TEXT NOT NULL DEFAULT 'none' CHECK(evidence_tier IN (
            'none', 'L1', 'L2', 'L3'
        )),
        clinical_release_allowed INTEGER NOT NULL DEFAULT 0 CHECK(clinical_release_allowed = 0),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS dependency_edges (
        session_id TEXT NOT NULL REFERENCES sessions(session_id),
        source_kind TEXT NOT NULL,
        source_id TEXT NOT NULL,
        target_kind TEXT NOT NULL,
        target_id TEXT NOT NULL,
        edge_use TEXT NOT NULL CHECK(edge_use IN ('compute', 'claim')),
        PRIMARY KEY(session_id, source_kind, source_id, target_kind, target_id, edge_use)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS critic_reviews (
        review_id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL REFERENCES sessions(session_id),
        aim_id TEXT NOT NULL,
        run_id TEXT REFERENCES runs(run_id),
        verdict TEXT NOT NULL CHECK(verdict IN ('PASS', 'VETO', 'ABSTAIN')),
        claim_tier TEXT NOT NULL CHECK(claim_tier IN ('none', 'L1', 'L2', 'L3')),
        stale INTEGER NOT NULL DEFAULT 0 CHECK(stale IN (0, 1)),
        report_json TEXT NOT NULL,
        report_sha256 TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS joint_families (
        family_id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL REFERENCES sessions(session_id),
        procedure TEXT NOT NULL CHECK(procedure IN ('BH', 'BY', 'holm', 'stageR_OFDR')),
        status TEXT NOT NULL CHECK(status IN ('frozen', 'released', 'invalidated')),
        specification_json TEXT NOT NULL,
        specification_sha256 TEXT NOT NULL,
        release_json TEXT,
        release_sha256 TEXT,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS private_identifiers (
        identifier TEXT PRIMARY KEY,
        recorded_at TEXT NOT NULL
    )
    """,
)

_IMMUTABLE_TABLES: tuple[str, ...] = (
    "ledger_meta",
    "events",
    "approvals",
    "plans",
    "artifacts",
    "artifact_lineage",
    "dependency_edges",
    "private_identifiers",
)

_RUN_EVENT_KINDS: frozenset[str] = frozenset(
    {"run_completed", "run_failed", "run_abstained", "run_cancelled"}
)
_VALID_WORKSPACE_MODES: frozenset[str] = frozenset({"public_only", "private_offline"})
_VALID_EPISTEMIC_STATES: frozenset[str] = frozenset(
    {"E0", "E1", "E2", "E3", "E4", "E5", "E6", "E_ABSTAIN"}
)
ALLOWED_EPISTEMIC_TRANSITIONS: dict[str, frozenset[str]] = {
    "E0": frozenset({"E1", "E_ABSTAIN"}),
    "E1": frozenset({"E2", "E4", "E5", "E_ABSTAIN"}),
    "E2": frozenset({"E3", "E4", "E5", "E_ABSTAIN"}),
    "E3": frozenset({"E2", "E4", "E5", "E6", "E_ABSTAIN"}),
    "E4": frozenset({"E2", "E3", "E5", "E6", "E_ABSTAIN"}),
    "E5": frozenset({"E2", "E3", "E6", "E_ABSTAIN"}),
    "E6": frozenset({"E_ABSTAIN"}),
    "E_ABSTAIN": frozenset({"E1", "E2"}),
}
_VALID_CLAIM_TIERS: frozenset[str] = frozenset({"none", "L1", "L2", "L3"})
_CLAIM_TIER_RANK: dict[str, int] = {"none": 0, "L1": 1, "L2": 2, "L3": 3}
_VALID_APPROVAL_ROLES: frozenset[str] = frozenset({"author", "reviewer", "operator", "calibrator"})
_VALID_JOINT_PROCEDURES: frozenset[str] = frozenset({"BH", "BY", "holm", "stageR_OFDR"})
_REVERT_RANK: dict[str, int] = {"E0": 0, "E1": 1, "E2": 2, "E3": 3}
_CREATE_TABLE_NAME_RE = re.compile(r"^create\s+table\s+([a-z_][a-z0-9_]*)\s*\(")

_LEGACY_LEDGER_META_DDL = """
CREATE TABLE ledger_meta (
    singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
    schema_version TEXT NOT NULL CHECK(schema_version = 'devharness.ledger/2'),
    ledger_id TEXT NOT NULL UNIQUE,
    clinical_release_allowed INTEGER NOT NULL DEFAULT 0 CHECK(clinical_release_allowed = 0),
    created_at TEXT NOT NULL,
    workspace_mode TEXT CHECK(workspace_mode IN ('public_only', 'private_offline'))
)
"""


def _build_canonical_triggers() -> dict[str, tuple[str, str]]:
    triggers: dict[str, tuple[str, str]] = {}
    for table in _IMMUTABLE_TABLES:
        for action in ("UPDATE", "DELETE"):
            name = f"{table}_no_{action.lower()}"
            triggers[name] = (
                table,
                f"BEFORE {action} ON {table} BEGIN SELECT RAISE(ABORT, 'append-only ledger'); END",
            )
    triggers["branches_no_delete"] = (
        "branches",
        "BEFORE DELETE ON branches BEGIN SELECT RAISE(ABORT, 'append-only ledger'); END",
    )
    triggers["branches_monotonic_status"] = (
        "branches",
        "BEFORE UPDATE ON branches "
        "WHEN NOT (OLD.status = 'active' AND NEW.status = 'retired' "
        "AND NEW.branch_id = OLD.branch_id "
        "AND NEW.session_id = OLD.session_id "
        "AND NEW.parent_branch_id IS OLD.parent_branch_id "
        "AND NEW.title = OLD.title "
        "AND NEW.created_at = OLD.created_at) "
        "BEGIN SELECT RAISE(ABORT, 'branches immutable except active->retired'); END",
    )
    triggers["aims_no_delete"] = (
        "aims",
        "BEFORE DELETE ON aims BEGIN SELECT RAISE(ABORT, 'append-only ledger'); END",
    )
    triggers["runs_no_delete"] = (
        "runs",
        "BEFORE DELETE ON runs BEGIN SELECT RAISE(ABORT, 'append-only ledger'); END",
    )
    triggers["runs_no_update_terminal"] = (
        "runs",
        "BEFORE UPDATE ON runs "
        "WHEN OLD.status IN ('completed', 'failed', 'cancelled') "
        "BEGIN SELECT RAISE(ABORT, 'terminal run is immutable'); END",
    )
    triggers["critic_reviews_no_delete"] = (
        "critic_reviews",
        "BEFORE DELETE ON critic_reviews BEGIN SELECT RAISE(ABORT, 'append-only ledger'); END",
    )
    triggers["critic_reviews_monotonic_stale"] = (
        "critic_reviews",
        "BEFORE UPDATE ON critic_reviews "
        "WHEN NOT (OLD.stale = 0 AND NEW.stale = 1 "
        "AND NEW.review_id = OLD.review_id "
        "AND NEW.session_id = OLD.session_id "
        "AND NEW.aim_id = OLD.aim_id "
        "AND NEW.run_id IS OLD.run_id "
        "AND NEW.verdict = OLD.verdict "
        "AND NEW.claim_tier = OLD.claim_tier "
        "AND NEW.report_json = OLD.report_json "
        "AND NEW.report_sha256 = OLD.report_sha256 "
        "AND NEW.created_at = OLD.created_at) "
        "BEGIN SELECT RAISE(ABORT, 'critic_reviews immutable except stale 0->1'); END",
    )
    triggers["sessions_no_delete"] = (
        "sessions",
        "BEFORE DELETE ON sessions BEGIN SELECT RAISE(ABORT, 'append-only ledger'); END",
    )
    triggers["sessions_monotonic_revision"] = (
        "sessions",
        "BEFORE UPDATE ON sessions "
        "WHEN NOT (NEW.session_id = OLD.session_id "
        "AND NEW.title = OLD.title "
        "AND NEW.workspace_mode = OLD.workspace_mode "
        "AND NEW.created_at = OLD.created_at "
        "AND NEW.revision >= OLD.revision) "
        "BEGIN SELECT RAISE(ABORT, 'sessions immutable except monotonic revision'); END",
    )
    triggers["joint_families_no_delete"] = (
        "joint_families",
        "BEFORE DELETE ON joint_families BEGIN SELECT RAISE(ABORT, 'append-only ledger'); END",
    )
    triggers["joint_families_monotonic_status"] = (
        "joint_families",
        "BEFORE UPDATE ON joint_families "
        "WHEN NOT (NEW.family_id = OLD.family_id "
        "AND NEW.session_id = OLD.session_id "
        "AND NEW.procedure = OLD.procedure "
        "AND NEW.specification_json = OLD.specification_json "
        "AND NEW.specification_sha256 = OLD.specification_sha256 "
        "AND NEW.created_at = OLD.created_at "
        "AND ((OLD.status = 'frozen' AND NEW.status = 'released' "
        "AND NEW.release_json IS NOT NULL AND NEW.release_sha256 IS NOT NULL) "
        "OR (OLD.status = 'frozen' AND NEW.status = 'invalidated' "
        "AND NEW.release_json IS NULL AND NEW.release_sha256 IS NULL) "
        "OR (OLD.status = 'released' AND NEW.status = 'invalidated' "
        "AND NEW.release_json IS OLD.release_json "
        "AND NEW.release_sha256 IS OLD.release_sha256))) "
        "BEGIN SELECT RAISE(ABORT, 'joint_families immutable except valid status transition'); END",
    )
    return triggers


_CANONICAL_TRIGGERS: dict[str, tuple[str, str]] = _build_canonical_triggers()
_LEGACY_TRIGGER_EQUIVALENTS: dict[str, tuple[str, str, str]] = {
    "branches_monotonic_status": (
        "branches_no_update",
        "branches",
        "BEFORE UPDATE ON branches BEGIN SELECT RAISE(ABORT, 'append-only ledger'); END",
    ),
}


def _normalize_unquoted_sql(chunk: str) -> str:
    collapsed = re.sub(r"\s+", " ", chunk.lower())
    return re.sub(r"\s*([(),;])\s*", r"\1", collapsed)


def _normalize_canonical_sql(sql: str, *, kind: str) -> str:
    """Normalize canonical table/trigger SQL while rejecting any comment outside string literals."""
    parts: list[str] = []
    buf: list[str] = []
    i = 0
    n = len(sql)
    while i < n:
        ch = sql[i]
        if ch == "'":
            if buf:
                parts.append(_normalize_unquoted_sql("".join(buf)))
                buf.clear()
            start = i
            i += 1
            closed = False
            while i < n:
                if sql[i] == "'":
                    if i + 1 < n and sql[i + 1] == "'":
                        i += 2
                        continue
                    i += 1
                    closed = True
                    break
                i += 1
            if not closed:
                raise ValueError(f"Unterminated SQL string literal in {kind} SQL")
            parts.append(sql[start:i])
            continue
        two = sql[i : i + 2]
        if two in ("--", "/*", "*/"):
            raise ValueError(f"SQL comment token {two!r} forbidden in {kind} SQL")
        buf.append(ch)
        i += 1
    if buf:
        parts.append(_normalize_unquoted_sql("".join(buf)))
    normalized = "".join(parts).strip().rstrip(";").strip()
    if kind == "trigger":
        return re.sub(r"^create\s+trigger\s+if\s+not\s+exists\s+", "create trigger ", normalized)
    return re.sub(r"^create\s+table\s+if\s+not\s+exists\s+", "create table ", normalized)


def _build_canonical_table_ddls() -> dict[str, tuple[str, ...]]:
    ddls: dict[str, tuple[str, ...]] = {}
    for stmt in _DDL_STATEMENTS:
        norm = _normalize_canonical_sql(stmt, kind="table")
        match = _CREATE_TABLE_NAME_RE.match(norm)
        if match is None:
            raise RuntimeError(f"Unable to parse canonical table DDL: {norm!r}")
        ddls[match.group(1)] = (norm,)
    ddls["ledger_meta"] = (
        ddls["ledger_meta"][0],
        _normalize_canonical_sql(_LEGACY_LEDGER_META_DDL, kind="table"),
    )
    return ddls


_CANONICAL_TABLE_DDLS: dict[str, tuple[str, ...]] = _build_canonical_table_ddls()


def _expected_ledger_run_status(event_status: str) -> str:
    if event_status == "completed":
        return "completed"
    if event_status == "cancelled":
        return "cancelled"
    if event_status in ("failed", "abstained"):
        return "failed"
    return event_status


def _calibration_status_compatible(
    *,
    expected_plan_cal: str,
    receipt_cal: str,
    evidence_tier: str,
) -> bool:
    if receipt_cal == expected_plan_cal:
        return True
    return (
        expected_plan_cal == "calibrated_L2"
        and receipt_cal in ("uncalibrated_L1", "operator_acknowledged_L1")
        and evidence_tier in ("none", "L1")
    )


def _replay_revert_target(current_state: str, incoming_use: str) -> str:
    if current_state == "E_ABSTAIN":
        return "E_ABSTAIN"
    if incoming_use == "claim":
        return "E3" if _REVERT_RANK.get(current_state, 3) >= 3 else current_state
    return "E1" if _REVERT_RANK.get(current_state, 3) >= 1 else current_state


@dataclass
class _AimReplayState:
    epistemic_state: str
    claim_tier: str
    disposition: str
    kind: str
    estimand: str
    claim_type: str
    branch_id: str | None = None
    question_sha256: str | None = None
    definition_sha256: str | None = None
    outcome_sha256: str | None = None
    e5_plan_id: str | None = None
    e5_seq: int = 0
    e3_from_e5_run: str | None = None


@dataclass
class _SessionReplayState:
    workspace_mode: str
    title: str | None = None


@dataclass
class _BranchReplayState:
    session_id: str
    parent_branch_id: str | None
    title: str
    status: str = "active"


@dataclass
class _JointFamilyReplayState:
    session_id: str
    procedure: str
    specification_sha256: str
    status: str = "frozen"
    release_sha256: str | None = None


@dataclass
class _ChainedEventIndex:
    policy_started: bool = False
    freeze_predecessors: dict[str, str] = field(default_factory=dict)
    approval_revisions: dict[int, int] = field(default_factory=dict)
    run_sequences: dict[str, int] = field(default_factory=dict)
    receipts: dict[str, dict[str, Any]] = field(default_factory=dict)
    branch_publications: list[tuple[str, dict[str, Any]]] = field(default_factory=list)
    sessions: dict[str, _SessionReplayState] = field(default_factory=dict)
    session_rev_bumps: dict[str, int] = field(default_factory=dict)
    branches: dict[str, _BranchReplayState] = field(default_factory=dict)
    joint_families: dict[str, _JointFamilyReplayState] = field(default_factory=dict)
    private_identifier_hashes: set[str] = field(default_factory=set)
    private_identifier_modes: set[str] = field(default_factory=set)
    plan_frozen: dict[str, tuple[str, dict[str, Any]]] = field(default_factory=dict)
    plan_auto: dict[str, tuple[str, dict[str, Any]]] = field(default_factory=dict)
    runs: dict[str, tuple[str, str, dict[str, Any]]] = field(default_factory=dict)
    critic_reviews: dict[str, tuple[str, dict[str, Any]]] = field(default_factory=dict)
    approvals: dict[int, tuple[str, dict[str, Any]]] = field(default_factory=dict)
    approvals_by_plan: dict[str, list[tuple[str, dict[str, Any]]]] = field(default_factory=dict)
    artifacts: dict[str, tuple[str, dict[str, Any]]] = field(default_factory=dict)
    artifact_lineage: dict[tuple[str, str], tuple[str, str]] = field(default_factory=dict)
    aims: dict[tuple[str, str], _AimReplayState] = field(default_factory=dict)
    dependency_edges: set[tuple[str, str, str, str, str, str]] = field(default_factory=set)
    invalidated_reviews: set[tuple[str, str]] = field(default_factory=set)
    active_reviews_by_aim: dict[tuple[str, str], set[str]] = field(default_factory=dict)

    def _stale_aim_reviews(self, sid: str, aim_id: str) -> None:
        for rev_id in self.active_reviews_by_aim.pop((sid, aim_id), set()):
            self.invalidated_reviews.add((sid, rev_id))

    def _mark_review_stale(self, sid: str, rev_id: str) -> None:
        self.invalidated_reviews.add((sid, rev_id))
        for active in self.active_reviews_by_aim.values():
            active.discard(rev_id)

    def _record_session_created(self, seq: int, sid: str, parsed: Any) -> None:
        if not isinstance(parsed, dict) or str(parsed.get("session_id")) != sid:
            raise ValueError(f"Malformed session_created event at seq={seq}")
        ws_mode = parsed.get("workspace_mode")
        if not isinstance(ws_mode, str) or ws_mode not in _VALID_WORKSPACE_MODES:
            raise ValueError(f"Invalid session_created workspace_mode at seq={seq}")
        if sid in self.sessions:
            raise ValueError(f"Duplicate session_created event for session_id={sid}")
        title_raw = parsed.get("title")
        self.sessions[sid] = _SessionReplayState(
            workspace_mode=ws_mode,
            title=str(title_raw) if isinstance(title_raw, str) else None,
        )
        main_branch = f"{sid}:main"
        if main_branch in self.branches:
            raise ValueError(f"Duplicate main branch for session_id={sid}")
        self.branches[main_branch] = _BranchReplayState(
            session_id=sid,
            parent_branch_id=None,
            title="main",
            status="active",
        )

    def _record_branch_created(self, seq: int, sid: str, parsed: Any) -> None:
        if (
            not isinstance(parsed, dict)
            or not isinstance(parsed.get("branch_id"), str)
            or not isinstance(parsed.get("title"), str)
        ):
            raise ValueError(f"Malformed branch_created event at seq={seq}")
        bid = str(parsed["branch_id"])
        if bid in self.branches:
            raise ValueError(f"Duplicate branch_created event for branch_id={bid}")
        parent_bid = parsed.get("parent_branch_id")
        if parent_bid is not None:
            if not isinstance(parent_bid, str):
                raise ValueError(f"Malformed branch_created parent_branch_id at seq={seq}")
            if parent_bid == bid:
                raise ValueError(
                    f"Self-referential branch_created parent_branch_id={bid} at seq={seq}"
                )
            parent_br = self.branches.get(parent_bid)
            if parent_br is None or parent_br.session_id != sid:
                raise ValueError(
                    f"branch_created references unknown or cross-session parent_branch_id "
                    f"{parent_bid!r} at seq={seq}"
                )
        self.branches[bid] = _BranchReplayState(
            session_id=sid,
            parent_branch_id=str(parent_bid) if isinstance(parent_bid, str) else None,
            title=str(parsed["title"]),
            status="active",
        )

    def _record_branch_retired(self, seq: int, sid: str, parsed: Any) -> None:
        if not isinstance(parsed, dict) or not isinstance(parsed.get("branch_id"), str):
            raise ValueError(f"Malformed branch_retired event at seq={seq}")
        bid = str(parsed["branch_id"])
        br = self.branches.get(bid)
        if br is None or br.session_id != sid:
            raise ValueError(f"branch_retired references unknown branch {bid} at seq={seq}")
        if br.status != "active":
            raise ValueError(f"branch_retired already retired branch {bid} at seq={seq}")
        br.status = "retired"

    def _record_private_identifiers(self, seq: int, parsed: Any) -> None:
        if not isinstance(parsed, dict):
            raise ValueError(f"Malformed private_identifier_recorded event at seq={seq}")
        raw_hashes = parsed.get("identifier_sha256s")
        raw_idents = parsed.get("identifiers")
        if raw_hashes is None and raw_idents is None:
            raise ValueError(f"private_identifier_recorded missing identifiers at seq={seq}")
        if raw_hashes is not None:
            if not isinstance(raw_hashes, list):
                raise ValueError(f"Malformed identifier_sha256s at seq={seq}")
            for h in raw_hashes:
                if not isinstance(h, str) or not DIGEST_RE.fullmatch(h):
                    raise ValueError(f"Invalid identifier_sha256 at seq={seq}")
                self.private_identifier_hashes.add(h)
        if raw_idents is not None:
            if not isinstance(raw_idents, list):
                raise ValueError(f"Malformed identifiers list at seq={seq}")
            for ident in raw_idents:
                if not isinstance(ident, str) or not ident.strip():
                    raise ValueError(f"Invalid private identifier at seq={seq}")
                self.private_identifier_hashes.add(sha256_bytes(ident.strip().encode("utf-8")))
        ws_mode = parsed.get("workspace_mode")
        if ws_mode is not None:
            if not isinstance(ws_mode, str) or ws_mode not in _VALID_WORKSPACE_MODES:
                raise ValueError(f"Invalid workspace_mode on private_identifier_recorded seq={seq}")
            self.private_identifier_modes.add(ws_mode)

    def _record_joint_family_frozen(self, seq: int, sid: str, parsed: Any) -> None:
        if (
            not isinstance(parsed, dict)
            or not isinstance(parsed.get("family_id"), str)
            or not isinstance(parsed.get("procedure"), str)
            or not isinstance(parsed.get("specification_sha256"), str)
        ):
            raise ValueError(f"Malformed joint_family_frozen event at seq={seq}")
        fid = str(parsed["family_id"])
        proc = str(parsed["procedure"])
        spec_sha = str(parsed["specification_sha256"])
        if proc not in _VALID_JOINT_PROCEDURES or not DIGEST_RE.fullmatch(spec_sha):
            raise ValueError(f"Invalid joint_family_frozen fields at seq={seq}")
        if fid in self.joint_families:
            raise ValueError(f"Duplicate joint_family_frozen event for family_id={fid}")
        self.joint_families[fid] = _JointFamilyReplayState(
            session_id=sid,
            procedure=proc,
            specification_sha256=spec_sha,
            status="frozen",
        )

    def _record_joint_family_released(self, seq: int, sid: str, parsed: Any) -> None:
        if (
            not isinstance(parsed, dict)
            or not isinstance(parsed.get("family_id"), str)
            or not isinstance(parsed.get("release_sha256"), str)
        ):
            raise ValueError(f"Malformed joint_family_released event at seq={seq}")
        fid = str(parsed["family_id"])
        rel_sha = str(parsed["release_sha256"])
        if not DIGEST_RE.fullmatch(rel_sha):
            raise ValueError(f"Invalid joint_family_released digest at seq={seq}")
        fam = self.joint_families.get(fid)
        if fam is None or fam.session_id != sid or fam.status != "frozen":
            raise ValueError(f"Illegal joint_family_released for family_id={fid} at seq={seq}")
        fam.status = "released"
        fam.release_sha256 = rel_sha

    def _record_plan(self, seq: int, sid: str, kind: str, parsed: Any) -> None:
        if not isinstance(parsed, dict) or not isinstance(parsed.get("plan_id"), str):
            raise ValueError(f"Malformed {kind} event at seq={seq}")
        pid = str(parsed["plan_id"])
        if pid in self.plan_frozen or pid in self.plan_auto:
            raise ValueError(f"Duplicate plan event for plan_id={pid}")
        if kind == "plan_frozen":
            self.plan_frozen[pid] = (sid, parsed)
        else:
            self.plan_auto[pid] = (sid, parsed)

    def _record_artifact(self, seq: int, sid: str, parsed: Any) -> None:
        if not isinstance(parsed, dict) or not isinstance(parsed.get("artifact_id"), str):
            raise ValueError(f"Malformed artifact_registered event at seq={seq}")
        aid = str(parsed["artifact_id"])
        if aid in self.artifacts:
            raise ValueError(f"Duplicate artifact_registered event for artifact_id={aid}")
        self.artifacts[aid] = (sid, parsed)
        self.session_rev_bumps[sid] = self.session_rev_bumps.get(sid, 0) + 1

    def _record_artifact_lineage(self, seq: int, sid: str, parsed: Any) -> None:
        if (
            not isinstance(parsed, dict)
            or not isinstance(parsed.get("child_artifact_id"), str)
            or not isinstance(parsed.get("parent_artifact_id"), str)
            or not isinstance(parsed.get("relation"), str)
        ):
            raise ValueError(f"Malformed artifact_lineage_recorded event at seq={seq}")
        edge = (str(parsed["child_artifact_id"]), str(parsed["parent_artifact_id"]))
        if edge in self.artifact_lineage:
            raise ValueError(f"Duplicate artifact_lineage_recorded event for edge={edge}")
        self.artifact_lineage[edge] = (sid, str(parsed["relation"]))

    def _record_dependency_edge(self, seq: int, sid: str, parsed: Any) -> None:
        if not isinstance(parsed, dict):
            raise ValueError(f"Malformed dependency_edge_recorded event at seq={seq}")
        fields = ("source_kind", "source_id", "target_kind", "target_id", "edge_use")
        if any(not isinstance(parsed.get(f), str) or not str(parsed[f]) for f in fields):
            raise ValueError(f"Malformed dependency_edge_recorded event at seq={seq}")
        edge_use = str(parsed["edge_use"])
        if edge_use not in ("compute", "claim"):
            raise ValueError(f"Invalid dependency edge_use={edge_use!r} at seq={seq}")
        if str(parsed["source_kind"]) == "literature" and edge_use != "claim":
            raise ValueError(f"Literature compute edge forbidden at seq={seq}")
        edge = (
            sid,
            str(parsed["source_kind"]),
            str(parsed["source_id"]),
            str(parsed["target_kind"]),
            str(parsed["target_id"]),
            edge_use,
        )
        self.dependency_edges.add(edge)

    def _record_aim_proposed(self, seq: int, sid: str, parsed: Any) -> None:
        if not isinstance(parsed, dict):
            raise ValueError(f"Malformed aim_proposed event at seq={seq}")
        for req in ("aim_id", "kind", "estimand", "claim_type"):
            if not isinstance(parsed.get(req), str):
                raise ValueError(f"Malformed aim_proposed event at seq={seq}")
        key = (sid, str(parsed["aim_id"]))
        if key in self.aims:
            raise ValueError(f"Duplicate aim_proposed event for {key}")
        branch = parsed.get("branch_id")
        q_sha = parsed.get("question_sha256")
        def_sha = parsed.get("definition_sha256")
        self.aims[key] = _AimReplayState(
            epistemic_state="E0",
            claim_tier="none",
            disposition="active",
            kind=str(parsed["kind"]),
            estimand=str(parsed["estimand"]),
            claim_type=str(parsed["claim_type"]),
            branch_id=str(branch) if isinstance(branch, str) else None,
            question_sha256=str(q_sha) if isinstance(q_sha, str) else None,
            definition_sha256=str(def_sha) if isinstance(def_sha, str) else None,
        )
        self.session_rev_bumps[sid] = self.session_rev_bumps.get(sid, 0) + 1

    def _plan_dual_approvals_for_replay(
        self, sid: str, plan_id: str, plan_sha256: str | None
    ) -> list[dict[str, Any]]:
        matched: list[dict[str, Any]] = []
        for ev_sid, pay in self.approvals_by_plan.get(plan_id, ()):
            if ev_sid != sid:
                continue
            if (
                plan_sha256 is not None
                and "plan_sha256" in pay
                and str(pay["plan_sha256"]) != plan_sha256
            ):
                continue
            if all(
                isinstance(pay.get(k), str) and str(pay[k])
                for k in ("role", "signer_id", "public_key_sha256")
            ):
                matched.append(pay)
        return matched

    def _validate_e5_transition_replay(
        self, seq: int, sid: str, aim_id: str, claim_tier: str, parsed: dict[str, Any]
    ) -> None:
        plan_id = parsed.get("plan_id")
        ev_plan = self.plan_frozen.get(plan_id) if isinstance(plan_id, str) else None
        if ev_plan is None or ev_plan[0] != sid:
            raise ValueError(f"E5 epistemic_transition lacks frozen plan_id at seq={seq}")
        p_pay = ev_plan[1]
        cal = str(p_pay.get("calibration_status", ""))
        if (
            p_pay.get("purpose") != "confirmatory"
            or p_pay.get("aim_id") != aim_id
            or cal not in ("calibrated_L2", "operator_acknowledged_L1")
        ):
            raise ValueError(f"E5 epistemic_transition plan invariant violated at seq={seq}")
        if self.policy_started:
            current = self.aims[sid, aim_id]
            revision = self.session_rev_bumps.get(sid, 0) + 1
            if (
                plan_id not in self.freeze_predecessors
                or cal != "operator_acknowledged_L1"
                or p_pay.get("branch_id") != current.branch_id
                or parsed.get("approval_revision") != revision
                or type(parsed.get("approval_revision")) is not int
                or not has_valid_dual_approval_pair(
                    [
                        approval
                        for n, (session, approval) in self.approvals.items()
                        if session == sid
                        and approval.get("plan_id") == plan_id
                        and self.approval_revisions.get(n) == revision
                    ]
                )
            ):
                raise ValueError(f"E5 lacks current plan or revision at seq={seq}")
            current.e5_plan_id = str(plan_id)
            current.e5_seq = seq
        expected_tier = "L2" if cal == "calibrated_L2" else "L1"
        if claim_tier != expected_tier:
            raise ValueError(
                f"E5 epistemic_transition tier {claim_tier!r} != {expected_tier!r} at seq={seq}"
            )
        p_sha = str(p_pay["plan_sha256"]) if isinstance(p_pay.get("plan_sha256"), str) else None
        if not has_valid_dual_approval_pair(
            self._plan_dual_approvals_for_replay(sid, str(plan_id), p_sha)
        ):
            raise ValueError(f"E5 epistemic_transition lacks dual approvals at seq={seq}")

    def _validate_e6_transition_replay(
        self, seq: int, sid: str, aim_id: str, claim_tier: str, parsed: dict[str, Any]
    ) -> None:
        run_id = parsed.get("run_id")
        review_id = parsed.get("review_id")
        if not isinstance(run_id, str) or not isinstance(review_id, str):
            raise ValueError(f"E6 epistemic_transition requires run_id and review_id at seq={seq}")
        ev_run = self.runs.get(run_id)
        ev_rev = self.critic_reviews.get(review_id)
        if ev_run is None or ev_run[0] != sid or ev_run[1] != "run_completed":
            raise ValueError(f"E6 epistemic_transition lacks completed run_id at seq={seq}")
        if (
            ev_rev is None
            or ev_rev[0] != sid
            or ev_rev[1].get("aim_id") != aim_id
            or ev_rev[1].get("verdict") != "PASS"
            or (sid, review_id) in self.invalidated_reviews
        ):
            raise ValueError(f"E6 epistemic_transition lacks non-stale PASS review at seq={seq}")
        if ev_rev[1].get("run_id") is not None and str(ev_rev[1]["run_id"]) != run_id:
            raise ValueError(f"E6 epistemic_transition review run_id mismatch at seq={seq}")
        rev_tier = str(ev_rev[1].get("claim_tier", "none"))
        if _CLAIM_TIER_RANK.get(claim_tier, 99) > _CLAIM_TIER_RANK.get(rev_tier, -1):
            raise ValueError(f"E6 epistemic_transition exceeds critic review tier at seq={seq}")
        run_plan_id = str(ev_run[2].get("plan_id") or "")
        ev_plan = self.plan_frozen.get(run_plan_id) or self.plan_auto.get(run_plan_id)
        if ev_plan is None or ev_plan[0] != sid:
            raise ValueError(f"E6 epistemic_transition run lacks chained plan at seq={seq}")
        p_pay = ev_plan[1]
        if p_pay.get("aim_id") is not None and str(p_pay["aim_id"]) != aim_id:
            raise ValueError(f"E6 epistemic_transition run belongs to different aim at seq={seq}")
        if self.policy_started:
            self._check_current_seal(sid, aim_id, parsed, p_pay, ev_run[2], ev_rev[1])
        if claim_tier in ("L2", "L3"):
            if (
                run_plan_id not in self.plan_frozen
                or p_pay.get("aim_id") != aim_id
                or p_pay.get("purpose") != "confirmatory"
                or p_pay.get("calibration_status") != "calibrated_L2"
                or str(ev_run[2].get("evidence_tier")) != "L2"
            ):
                raise ValueError(f"E6 L2/L3 epistemic_transition lacks calibrated run at seq={seq}")
            if (
                "calibration_status" in ev_run[2]
                and str(ev_run[2]["calibration_status"]) != "calibrated_L2"
            ):
                raise ValueError(
                    f"E6 L2/L3 epistemic_transition run calibration downgraded at seq={seq}"
                )
            p_sha = str(p_pay["plan_sha256"]) if isinstance(p_pay.get("plan_sha256"), str) else None
            if not has_valid_dual_approval_pair(
                self._plan_dual_approvals_for_replay(sid, run_plan_id, p_sha)
            ):
                raise ValueError(f"E6 L2/L3 epistemic_transition lacks dual approvals at seq={seq}")

    def _check_current_seal(
        self,
        sid: str,
        aim_id: str,
        seal: dict[str, Any],
        plan: dict[str, Any],
        run: dict[str, Any],
        review: dict[str, Any],
    ) -> None:
        aim = self.aims[sid, aim_id]
        if (
            seal.get("claim_tier") != "L1"
            or review.get("claim_tier") != "L1"
            or run.get("evidence_tier") != "L1"
            or review.get("run_id") != run["run_id"]
            or seal.get("plan_id") not in (None, run["plan_id"])
            or run.get("retirement_policy") != RETIREMENT_POLICY
            or review.get("retirement_policy") != RETIREMENT_POLICY
        ):
            raise ValueError("Current seal requires matching L1 run and review")
        if plan.get("purpose") == "confirmatory" or aim.epistemic_state == "E5":
            if (
                (aim.epistemic_state != "E5" and aim.e3_from_e5_run != run["run_id"])
                or plan.get("purpose") != "confirmatory"
                or aim.e5_plan_id != run["plan_id"]
                or self.run_sequences[run["run_id"]] <= aim.e5_seq
                or plan.get("branch_id") != aim.branch_id
                or plan.get("aim_id") != aim_id
            ):
                raise ValueError("Current seal does not match E5 plan, aim, branch and run")

    def _validate_transition_evidence_replay(
        self,
        seq: int,
        sid: str,
        aim_id: str,
        to_state: str,
        claim_tier: str,
        parsed: dict[str, Any],
    ) -> None:
        if to_state in ("E_ABSTAIN", "E1"):
            if claim_tier != "none":
                raise ValueError(f"Invalid claim_tier {claim_tier!r} for {to_state} at seq={seq}")
            return
        if to_state == "E2":
            if claim_tier != "L1":
                raise ValueError(f"Invalid claim_tier {claim_tier!r} for E2 at seq={seq}")
            return
        if to_state == "E3":
            run_id = parsed.get("run_id")
            ev_run = self.runs.get(run_id) if isinstance(run_id, str) else None
            if (
                claim_tier != "L1"
                or ev_run is None
                or ev_run[0] != sid
                or ev_run[1] != "run_completed"
                or (
                    self.policy_started
                    and (
                        ev_run[2].get("retirement_policy") != RETIREMENT_POLICY
                        or parsed.get("plan_id") not in (None, ev_run[2].get("plan_id"))
                    )
                )
            ):
                raise ValueError(f"E3 epistemic_transition lacks completed run_id at seq={seq}")
            return
        if to_state == "E4":
            plan_id = parsed.get("plan_id")
            ev_plan = (
                self.plan_frozen.get(plan_id) or self.plan_auto.get(plan_id)
                if isinstance(plan_id, str)
                else None
            )
            if (
                claim_tier != "L1"
                or ev_plan is None
                or ev_plan[0] != sid
                or ev_plan[1].get("purpose") != "benchmark"
                or (
                    self.policy_started and ev_plan[1].get("retirement_policy") != RETIREMENT_POLICY
                )
            ):
                raise ValueError(f"E4 epistemic_transition lacks benchmark plan_id at seq={seq}")
            return
        if to_state == "E5":
            self._validate_e5_transition_replay(seq, sid, aim_id, claim_tier, parsed)
            return
        self._validate_e6_transition_replay(seq, sid, aim_id, claim_tier, parsed)

    def _record_aim_transition(self, seq: int, sid: str, parsed: Any) -> None:
        if not isinstance(parsed, dict) or not isinstance(parsed.get("aim_id"), str):
            raise ValueError(f"Malformed epistemic_transition event at seq={seq}")
        aim_id = str(parsed["aim_id"])
        key = (sid, aim_id)
        cur = self.aims.get(key)
        if cur is None:
            raise ValueError(f"epistemic_transition for unknown aim {key} at seq={seq}")
        from_state = str(parsed.get("from_state"))
        to_state = str(parsed.get("to_state"))
        claim_tier = str(parsed.get("claim_tier"))
        if to_state not in _VALID_EPISTEMIC_STATES or claim_tier not in _VALID_CLAIM_TIERS:
            raise ValueError(f"Forbidden epistemic_transition target/tier at seq={seq}")
        if cur.epistemic_state != from_state:
            raise ValueError(
                f"Discontinuous epistemic_transition for {key} at seq={seq}: "
                f"expected from_state={cur.epistemic_state!r}, got {from_state!r}"
            )
        if to_state not in ALLOWED_EPISTEMIC_TRANSITIONS.get(from_state, frozenset()):
            raise ValueError(
                f"Illegal epistemic_transition {from_state} -> {to_state} for {key} at seq={seq}"
            )
        self._validate_transition_evidence_replay(seq, sid, aim_id, to_state, claim_tier, parsed)
        expected_disp = (
            "abstained" if to_state == "E_ABSTAIN" else ("sealed" if to_state == "E6" else "active")
        )
        if "disposition" in parsed and str(parsed["disposition"]) != expected_disp:
            raise ValueError(f"Malformed epistemic_transition disposition at seq={seq}")
        cur.e3_from_e5_run = (
            parsed.get("run_id") if from_state == "E5" and to_state == "E3" else None
        )
        cur.epistemic_state = to_state
        cur.claim_tier = claim_tier
        cur.disposition = expected_disp
        if isinstance(parsed.get("outcome_sha256"), str):
            cur.outcome_sha256 = str(parsed["outcome_sha256"])
        if to_state == "E_ABSTAIN":
            self._stale_aim_reviews(sid, aim_id)
        staled = parsed.get("staled_review_ids")
        if isinstance(staled, list):
            for rev_id in staled:
                if isinstance(rev_id, str):
                    self._mark_review_stale(sid, rev_id)
        self.session_rev_bumps[sid] = self.session_rev_bumps.get(sid, 0) + 1

    def _record_invalidation(self, sid: str, parsed: Any) -> None:
        self.session_rev_bumps[sid] = self.session_rev_bumps.get(sid, 0) + 1
        if not isinstance(parsed, dict):
            return
        impact = parsed.get("impact")
        if isinstance(impact, list):
            for item in impact:
                if not isinstance(item, dict) or not isinstance(item.get("id"), str):
                    continue
                item_kind = item.get("kind")
                item_id = str(item["id"])
                item_use = str(item.get("use", "compute"))
                if item_kind == "critic_review":
                    self._mark_review_stale(sid, item_id)
                elif item_kind == "joint_bh_family" and item_use == "compute":
                    fam = self.joint_families.get(item_id)
                    if fam is not None and fam.session_id == sid:
                        fam.status = "invalidated"
                elif item_kind == "aim":
                    cur = self.aims.get((sid, item_id))
                    if cur is not None:
                        reverted = _replay_revert_target(cur.epistemic_state, item_use)
                        cur.e3_from_e5_run = None
                        cur.epistemic_state = reverted
                        cur.claim_tier = "none"
                        cur.disposition = "abstained" if reverted == "E_ABSTAIN" else "invalidated"
                    self._stale_aim_reviews(sid, item_id)
        staled = parsed.get("staled_review_ids")
        if isinstance(staled, list):
            for rev_id in staled:
                if isinstance(rev_id, str):
                    self._mark_review_stale(sid, rev_id)

    def _record_critic_review(self, seq: int, sid: str, parsed: Any) -> None:
        if not isinstance(parsed, dict) or not isinstance(parsed.get("review_id"), str):
            raise ValueError(f"Malformed critic_reviewed event at seq={seq}")
        rev_id = str(parsed["review_id"])
        if rev_id in self.critic_reviews:
            raise ValueError(f"Duplicate critic_reviewed event for review_id={rev_id}")
        if self.policy_started and parsed.get("verdict") == "PASS":
            run = self.runs.get(str(parsed.get("run_id")))
            if (
                run is None
                or run[0] != sid
                or run[1] != "run_completed"
                or run[2].get("retirement_policy") != RETIREMENT_POLICY
            ):
                raise ValueError(f"Current PASS lacks prior L1 run at seq={seq}")
        self.critic_reviews[rev_id] = (sid, parsed)
        if isinstance(parsed.get("aim_id"), str):
            self.active_reviews_by_aim.setdefault((sid, str(parsed["aim_id"])), set()).add(rev_id)

    def _record_run_event(self, seq: int, sid: str, kind: str, parsed: Any) -> None:
        if not isinstance(parsed, dict) or not isinstance(parsed.get("run_id"), str):
            raise ValueError(f"Malformed {kind} event at seq={seq}")
        rid = str(parsed["run_id"])
        if rid in self.runs:
            raise ValueError(f"Duplicate run event for run_id={rid}")
        if self.policy_started:
            pid = parsed["plan_id"]
            pair = self.plan_frozen.get(pid) or self.plan_auto.get(pid)
            if (
                pair is None
                or pair[0] != sid
                or pair[1].get("retirement_policy") != RETIREMENT_POLICY
                or any(
                    parsed.get(k) != pair[1].get(k)
                    for k in ("plan_sha256", "branch_id", "calibration_status")
                )
            ):
                raise ValueError(f"Run lacks current plan at seq={seq}")
            if pair[1].get("purpose") == "confirmatory" and (
                pid not in self.freeze_predecessors
                or parsed.get("calibration_status") != "operator_acknowledged_L1"
                or parsed.get("cache_hit")
                or not has_valid_dual_approval_pair(
                    self._plan_dual_approvals_for_replay(sid, pid, parsed["plan_sha256"])
                )
            ):
                raise ValueError(f"Run lacks current confirmatory approvals at seq={seq}")
        self.run_sequences[rid] = seq
        self.runs[rid] = (sid, kind, parsed)

    def _record_approval_verified(self, seq: int, sid: str, parsed: Any) -> None:
        if not isinstance(parsed, dict):
            raise ValueError(f"Malformed approval_verified event at seq={seq}")
        self.approvals[seq] = (sid, parsed)
        if parsed.get("plan_id") in self.freeze_predecessors:
            self.approval_revisions[seq] = self.session_rev_bumps.get(sid, 0) + 1
        pid = parsed.get("plan_id")
        if isinstance(pid, str) and pid:
            self.approvals_by_plan.setdefault(pid, []).append((sid, parsed))

    def check_policy(self, kind: str, payload: Any, previous: str) -> None:
        """A historical prefix may precede current policy, never restore it in reverse."""
        if kind not in _RUN_EVENT_KINDS and kind not in (
            "plan_frozen",
            "plan_auto_recorded",
            "epistemic_transition",
            "critic_reviewed",
            "approval_verified",
        ):
            return
        if not isinstance(payload, dict):
            raise ValueError("Invalid authority event")
        if "retirement_policy" in payload:
            if payload["retirement_policy"] != RETIREMENT_POLICY:
                raise ValueError("Unknown retirement policy")
            self.policy_started = True
        if not self.policy_started:
            return
        require_l1_scope(payload)
        if kind != "approval_verified" and payload.get("retirement_policy") != RETIREMENT_POLICY:
            raise ValueError("Missing current retirement policy after cutover")
        if kind == "plan_frozen":
            self.freeze_predecessors[payload["plan_id"]] = previous
        if kind == "approval_verified" and (
            payload.get("plan_id") not in self.freeze_predecessors
            or not payload.get("approval_sha256")
        ):
            raise ValueError("Approval does not bind a current frozen plan")

    def record(self, seq: int, sid: str, kind: str, parsed: Any) -> None:
        if kind in ("plan_frozen", "plan_auto_recorded"):
            self._record_plan(seq, sid, kind, parsed)
            return
        if kind in _RUN_EVENT_KINDS:
            self._record_run_event(seq, sid, kind, parsed)
            return
        if kind in ("branch_backtrack", "branch_compared") and isinstance(parsed, dict):
            self.branch_publications.append((kind, parsed))
        handlers = {
            "session_created": lambda: self._record_session_created(seq, sid, parsed),
            "branch_created": lambda: self._record_branch_created(seq, sid, parsed),
            "branch_retired": lambda: self._record_branch_retired(seq, sid, parsed),
            "private_identifier_recorded": lambda: self._record_private_identifiers(seq, parsed),
            "joint_family_frozen": lambda: self._record_joint_family_frozen(seq, sid, parsed),
            "joint_family_released": lambda: self._record_joint_family_released(seq, sid, parsed),
            "critic_reviewed": lambda: self._record_critic_review(seq, sid, parsed),
            "approval_verified": lambda: self._record_approval_verified(seq, sid, parsed),
            "artifact_registered": lambda: self._record_artifact(seq, sid, parsed),
            "artifact_lineage_recorded": lambda: self._record_artifact_lineage(seq, sid, parsed),
            "dependency_edge_recorded": lambda: self._record_dependency_edge(seq, sid, parsed),
            "aim_proposed": lambda: self._record_aim_proposed(seq, sid, parsed),
            "epistemic_transition": lambda: self._record_aim_transition(seq, sid, parsed),
            "epistemic_invalidation": lambda: self._record_invalidation(sid, parsed),
        }
        fn = handlers.get(kind)
        if fn is not None:
            fn()


def require_patched_sqlite() -> tuple[int, int, int]:
    """Ensure SQLite runtime supports safe WAL concurrency (>= 3.51.3)."""
    version = sqlite3.sqlite_version_info
    if version < MIN_SQLITE_VERSION:
        raise RuntimeError(
            f"SQLite >= {MIN_SQLITE_VERSION} required for WAL custody; found {version}"
        )
    return (int(version[0]), int(version[1]), int(version[2]))


def _compute_event_sha256(
    *,
    event_id: str,
    session_id: str,
    kind: str,
    payload_sha256: str,
    prev_sha256: str,
    created_at: str,
) -> str:
    return sha256_json(
        {
            "event_id": event_id,
            "session_id": session_id,
            "kind": kind,
            "payload_sha256": payload_sha256,
            "prev_sha256": prev_sha256,
            "created_at": created_at,
        }
    )


def _install_write_ceiling(conn: sqlite3.Connection) -> None:
    """Connection-local guards leave the historical schema and stored bytes untouched."""
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='events'").fetchone():
        return
    for table, action, test in (
        ("plans", "INSERT", "NEW.calibration_status='calibrated_L2'"),
        (
            "approvals",
            "INSERT",
            "NOT EXISTS(SELECT 1 FROM plans p JOIN events e "
            "ON p.session_id=e.session_id WHERE p.plan_id=NEW.plan_id "
            "AND p.plan_sha256=NEW.plan_sha256 AND e.kind='plan_frozen' "
            "AND json_extract(e.payload_json,'$.plan_id')=p.plan_id "
            "AND json_extract(p.plan_json,'$.predecessor_sha256')=e.prev_sha256 "
            f"AND json_extract(p.plan_json,'$.retirement_policy')='{RETIREMENT_POLICY}' "
            "AND (p.purpose!='confirmatory' OR "
            "(p.calibration_status='operator_acknowledged_L1' AND "
            "json_type(p.plan_json,'$.operator_acknowledged_l1')='true')))",
        ),
        ("aims", "INSERT", "NEW.claim_tier IN ('L2','L3')"),
        ("aims", "UPDATE", "NEW.claim_tier IN ('L2','L3')"),
        (
            "critic_reviews",
            "INSERT",
            "NEW.claim_tier IN ('L2','L3') OR "
            "json_extract(NEW.report_json,'$.claim_tier') IN ('L2','L3')",
        ),
        (
            "runs",
            "INSERT",
            "NEW.evidence_tier IN ('L2','L3') OR "
            "json_extract(NEW.receipt_json,'$.evidence_tier') IN ('L2','L3') OR "
            "json_extract(NEW.receipt_json,'$.calibration_status')='calibrated_L2'",
        ),
        (
            "runs",
            "UPDATE",
            "NEW.evidence_tier IN ('L2','L3') OR "
            "json_extract(NEW.receipt_json,'$.evidence_tier') IN ('L2','L3') OR "
            "json_extract(NEW.receipt_json,'$.calibration_status')='calibrated_L2'",
        ),
        (
            "events",
            "INSERT",
            "CASE WHEN json_valid(NEW.payload_json) THEN "
            "json_extract(NEW.payload_json,'$.claim_tier') IN ('L2','L3') OR "
            "json_extract(NEW.payload_json,'$.evidence_tier') IN ('L2','L3') OR "
            "json_extract(NEW.payload_json,'$.calibration_status')='calibrated_L2' END",
        ),
    ):
        conn.execute(
            f"CREATE TEMP TRIGGER ceiling_{table}_{action} BEFORE {action} ON main.{table} "
            f"WHEN {test} BEGIN SELECT RAISE(ABORT, '{RETIRED}'); END"
        )


def _current_status(body: dict[str, Any]) -> str:
    if body.get("retirement_policy") != RETIREMENT_POLICY:
        raise PermissionError(f"{RETIRED}: missing current retirement policy")
    ack = body.get("operator_acknowledged_l1")
    if type(ack) is not bool:
        raise ValueError("operator_acknowledged_l1 must be a boolean")
    return "operator_acknowledged_L1" if ack else "uncalibrated_L1"


def append_ledger_event(
    conn: sqlite3.Connection,
    *,
    session_id: str,
    kind: str,
    payload: dict[str, Any],
) -> tuple[int, str]:
    """Append a chained event row within an active SQLite ledger transaction."""
    if not conn.in_transaction:
        raise RuntimeError("append_event requires an active transaction")
    require_l1_scope(payload)
    if kind == "critic_reviewed":
        payload = payload | {"retirement_policy": RETIREMENT_POLICY}
    payload_str = canonical_json_str(payload)
    payload_sha = sha256_bytes(payload_str.encode("utf-8"))
    prev_row = conn.execute("SELECT event_sha256 FROM events ORDER BY seq DESC LIMIT 1").fetchone()
    prev_sha = str(prev_row["event_sha256"]) if prev_row is not None else GENESIS_SHA256
    event_id = f"evt-{uuid.uuid4().hex}"
    created_at = utc_now_iso()
    event_sha = _compute_event_sha256(
        event_id=event_id,
        session_id=session_id,
        kind=kind,
        payload_sha256=payload_sha,
        prev_sha256=prev_sha,
        created_at=created_at,
    )
    cur = conn.execute(
        "INSERT INTO events (event_id, session_id, kind, payload_json, payload_sha256, "
        "prev_sha256, event_sha256, created_at, clinical_release_allowed) "
        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)",
        (
            event_id,
            session_id,
            kind,
            payload_str,
            payload_sha,
            prev_sha,
            event_sha,
            created_at,
        ),
    )
    return int(cur.lastrowid or 0), event_sha


def _resolve_expected_triggers(
    present: dict[str, tuple[str, str]],
) -> dict[str, tuple[str, str]]:
    expected: dict[str, tuple[str, str]] = {}
    for name, spec in _CANONICAL_TRIGGERS.items():
        legacy = _LEGACY_TRIGGER_EQUIVALENTS.get(name)
        if name not in present and legacy is not None and legacy[0] in present:
            expected[legacy[0]] = (legacy[1], legacy[2])
        else:
            expected[name] = spec
    return expected


class CustodyLedger:
    """Single WAL SQLite epistemic and custody ledger with append-only event chaining."""

    def __init__(
        self,
        db_path: Path,
        *,
        workspace_mode: str | None = None,
        read_only: bool = False,
    ) -> None:
        require_patched_sqlite()
        self.read_only = bool(read_only)
        if db_path.parent.is_symlink() or db_path.is_symlink():
            raise PermissionError("Ledger database path must not be a symlink")
        resolved = canonical_workspace_path(db_path.parent) / db_path.name
        if resolved.is_symlink():
            raise PermissionError("Ledger database path must not be a symlink")
        self.db_path = resolved
        self._verification_dag = ExecutionDAG(self.db_path.parent / "dag", read_only=True)
        if self.read_only:
            if not self.db_path.exists():
                raise FileNotFoundError(f"Custody ledger not found: {self.db_path}")
            self._validate_db_and_sidecars(fix_perms=False)
        else:
            self.db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            self._init_schema(workspace_mode=workspace_mode)

    def _validate_db_and_sidecars(self, *, fix_perms: bool = False) -> None:
        parent = self.db_path.parent
        if parent.is_symlink():
            raise PermissionError("Ledger directory must not be a symlink")
        try:
            dir_fd = os.open(parent, DIR_FLAGS)
        except OSError as exc:
            if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                raise PermissionError(
                    "Ledger directory cannot be a symlink or non-directory"
                ) from exc
            raise PermissionError(f"Ledger directory cannot be opened safely: {exc}") from exc
        try:
            dir_info = os.fstat(dir_fd)
            if (
                dir_info.st_uid != os.getuid()
                or not stat.S_ISDIR(dir_info.st_mode)
                or (stat.S_IMODE(dir_info.st_mode) & 0o022) != 0
            ):
                raise PermissionError("Ledger directory must be owner-controlled")
            for suffix in ("", "-wal", "-shm", "-journal"):
                self._validate_db_entry(dir_fd, suffix, fix_perms=fix_perms)
        finally:
            os.close(dir_fd)

    def _validate_db_entry(self, dir_fd: int, suffix: str, *, fix_perms: bool) -> None:
        fname = f"{self.db_path.name}{suffix}"
        is_sidecar = suffix != ""
        try:
            info = os.stat(fname, dir_fd=dir_fd, follow_symlinks=False)
        except FileNotFoundError:
            return
        except OSError as exc:
            raise PermissionError(f"Ledger SQLite file cannot be verified safely: {exc}") from exc
        if stat.S_ISLNK(info.st_mode):
            raise PermissionError("Ledger SQLite file must not be a symlink")
        if is_sidecar and info.st_nlink == 0:
            return
        if info.st_uid != os.getuid() or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise PermissionError(
                "Ledger SQLite file must be an owner-only regular file with nlink=1"
            )
        if fix_perms and (stat.S_IMODE(info.st_mode) & 0o077) != 0:
            self._tighten_db_file_perms(dir_fd, fname, is_sidecar=is_sidecar)

    @staticmethod
    def _tighten_db_file_perms(dir_fd: int, fname: str, *, is_sidecar: bool) -> None:
        try:
            fd = os.open(fname, FILE_FLAGS | os.O_RDONLY, dir_fd=dir_fd)
        except FileNotFoundError as exc:
            if is_sidecar:
                return
            raise PermissionError(f"Ledger SQLite file cannot be tightened safely: {exc}") from exc
        except OSError as exc:
            raise PermissionError(f"Ledger SQLite file cannot be tightened safely: {exc}") from exc
        try:
            finfo = os.fstat(fd)
            if is_sidecar and finfo.st_nlink == 0:
                return
            if (
                finfo.st_uid != os.getuid()
                or not stat.S_ISREG(finfo.st_mode)
                or finfo.st_nlink != 1
            ):
                raise PermissionError(
                    "Ledger SQLite file must be an owner-only regular file with nlink=1"
                )
            os.fchmod(fd, 0o600)
        finally:
            os.close(fd)

    def _enforce_private_db_perms(self) -> None:
        self._validate_db_and_sidecars(fix_perms=True)

    def _connect(self) -> sqlite3.Connection:
        self._validate_db_and_sidecars(fix_perms=False)
        if self.read_only:
            conn = sqlite3.connect(
                f"{self.db_path.as_uri()}?mode=ro",
                uri=True,
                isolation_level=None,
                timeout=15.0,
            )
            conn.row_factory = sqlite3.Row
            try:
                conn.execute("PRAGMA query_only = ON")
                conn.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone()
                return conn
            except sqlite3.OperationalError:
                conn.close()
                wal_path = Path(f"{self.db_path}-wal")
                if not wal_path.exists() or wal_path.stat().st_size == 0:
                    imm_conn = sqlite3.connect(
                        f"{self.db_path.as_uri()}?mode=ro&immutable=1",
                        uri=True,
                        isolation_level=None,
                        timeout=15.0,
                    )
                    imm_conn.row_factory = sqlite3.Row
                    imm_conn.execute("PRAGMA query_only = ON")
                    return imm_conn
                raise
        conn = sqlite3.connect(self.db_path, isolation_level=None, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA synchronous = FULL")
        mode = conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]
        if str(mode).lower() != "wal":
            conn.close()
            raise RuntimeError(f"Expected WAL journal_mode, got {mode!r}")
        self._enforce_private_db_perms()
        _install_write_ceiling(conn)
        return conn

    def _init_schema(self, *, workspace_mode: str | None = None) -> None:
        with self.transaction() as conn:
            for ddl in _DDL_STATEMENTS:
                conn.execute(ddl)
            cols = {
                str(r["name"]) for r in conn.execute("PRAGMA table_info(ledger_meta)").fetchall()
            }
            if "workspace_mode" not in cols:
                conn.execute(
                    "ALTER TABLE ledger_meta ADD COLUMN workspace_mode TEXT "
                    "CHECK(workspace_mode IN ('public_only', 'private_offline'))"
                )
            existing_trigs = {
                str(r["name"])
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type = 'trigger'"
                ).fetchall()
            }
            if "branches_no_update" in existing_trigs:
                conn.execute("DROP TRIGGER branches_no_update")
            for name, (_tbl, body) in _CANONICAL_TRIGGERS.items():
                conn.execute(f"CREATE TRIGGER IF NOT EXISTS {name} {body}")
            row = conn.execute(
                "SELECT ledger_id, workspace_mode FROM ledger_meta WHERE singleton = 1"
            ).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO ledger_meta (singleton, schema_version, ledger_id, "
                    "workspace_mode, clinical_release_allowed, created_at) "
                    "VALUES (1, ?, ?, ?, 0, ?)",
                    (SCHEMA_VERSION, uuid.uuid4().hex, workspace_mode, utc_now_iso()),
                )
            elif (
                workspace_mode is not None
                and row["workspace_mode"] is not None
                and str(row["workspace_mode"]) != workspace_mode
            ):
                raise PermissionError(
                    f"Ledger workspace_mode {row['workspace_mode']!r} != {workspace_mode!r}"
                )
            ws_row = conn.execute(
                "SELECT session_id FROM sessions WHERE session_id = '_workspace'"
            ).fetchone()
            if ws_row is None and workspace_mode in ("public_only", "private_offline"):
                now = utc_now_iso()
                conn.execute(
                    "INSERT INTO sessions (session_id, title, workspace_mode, revision, "
                    "created_at, updated_at) "
                    "VALUES ('_workspace', 'Workspace Control', ?, 0, ?, ?)",
                    (workspace_mode, now, now),
                )
        self._enforce_private_db_perms()

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Execute an immediate ACID transaction (or deferred read snapshot when read_only)."""
        conn = self._connect()
        try:
            conn.execute("BEGIN" if self.read_only else "BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def append_event(
        self,
        conn: sqlite3.Connection,
        *,
        session_id: str,
        kind: str,
        payload: dict[str, Any],
    ) -> tuple[int, str]:
        """Append a chained event row within an active transaction."""
        require_l1_scope(payload)
        if kind == "approval_verified":
            self.require_current_plan(
                conn, session_id=session_id, plan_id=str(payload.get("plan_id")), frozen=True
            )
        if kind == "critic_reviewed" and payload.get("verdict") == "PASS":
            plan = self.require_current_run(
                conn, session_id=session_id, run_id=str(payload.get("run_id"))
            )
            if plan["purpose"] == "confirmatory":
                if plan["aim_id"] != payload.get("aim_id"):
                    raise PermissionError("Review does not match the approved aim")
                self.require_current_approvals(conn, plan=plan, run_id=payload["run_id"])
        return append_ledger_event(conn, session_id=session_id, kind=kind, payload=payload)

    def require_current_plan(
        self,
        conn: sqlite3.Connection,
        *,
        session_id: str,
        plan_id: str,
        frozen: bool = False,
    ) -> sqlite3.Row:
        """Check current applicability separately from historical replay."""
        row = conn.execute(
            "SELECT p.*, b.status AS branch_status FROM plans p JOIN branches b "
            "ON b.session_id=p.session_id AND b.branch_id=p.branch_id "
            "WHERE p.plan_id=? AND p.session_id=?",
            (plan_id, session_id),
        ).fetchone()
        if not isinstance(row, sqlite3.Row) or row["branch_status"] != "active":
            raise PermissionError("Unknown or inactive plan branch")
        body = parse_strict_json(row["plan_json"])
        if (
            _current_status(body) != row["calibration_status"]
            or sha256_json(body) != row["plan_sha256"]
            or any(
                body.get(k) != row[k]
                for k in (
                    "plan_id",
                    "aim_id",
                    "branch_id",
                    "session_id",
                    "purpose",
                    "execution_lane",
                    "kernel_id",
                )
            )
        ):
            raise PermissionError(f"{RETIRED}: invalid plan binding")
        if row["purpose"] == "confirmatory":
            if row["calibration_status"] != "operator_acknowledged_L1":
                raise PermissionError(f"{RETIRED}: explicit operator_acknowledged_l1=True required")
            aim = conn.execute(
                "SELECT branch_id,disposition FROM aims WHERE session_id=? AND aim_id=?",
                (session_id, row["aim_id"]),
            ).fetchone()
            if (
                row["execution_lane"] != "tier1_curated"
                or aim is None
                or aim["branch_id"] != row["branch_id"]
                or aim["disposition"] != "active"
            ):
                raise PermissionError("Confirmatory plan requires its active aim and branch")
        if frozen or row["purpose"] == "confirmatory":
            event = conn.execute(
                "SELECT prev_sha256,payload_json FROM events WHERE session_id=? AND "
                "kind='plan_frozen' AND json_extract(payload_json,'$.plan_id')=?",
                (session_id, plan_id),
            ).fetchone()
            if (
                event is None
                or body.get("predecessor_sha256") != event["prev_sha256"]
                or parse_strict_json(event["payload_json"]).get("plan_sha256") != row["plan_sha256"]
            ):
                raise PermissionError("A current frozen plan and verified predecessor are required")
        self.require_current_ancestry(conn)
        return row

    def require_current_run(
        self, conn: sqlite3.Connection, *, session_id: str, run_id: str
    ) -> sqlite3.Row:
        """Check the completed receipt and published ancestry through its actual plan."""
        run = conn.execute(
            "SELECT * FROM runs WHERE run_id=? AND session_id=? AND status='completed'",
            (run_id, session_id),
        ).fetchone()
        if run is None or run["evidence_tier"] != "L1":
            raise PermissionError(f"{RETIRED}: current completed L1 run required")
        plan = self.require_current_plan(conn, session_id=session_id, plan_id=run["plan_id"])
        receipt = self._verify_single_run_receipt(
            run, expected_calibration=plan["calibration_status"]
        )
        if (
            receipt is None
            or (self._verification_dag.root.exists() and "result_sha256" not in receipt)
            or receipt.get("retirement_policy") != RETIREMENT_POLICY
            or any(
                receipt.get(k) != plan[k]
                for k in (
                    "aim_id",
                    "plan_sha256",
                    "branch_id",
                    "execution_lane",
                    "kernel_id",
                    "calibration_status",
                )
            )
        ):
            raise PermissionError(f"{RETIRED}: receipt does not match current plan")
        self.require_current_run_outputs(conn, run_id)
        return plan

    def require_current_run_outputs(self, conn: sqlite3.Connection, run_id: str) -> None:
        """Recheck registered files before relying on a run or its cached delivery."""
        rows = conn.execute(
            "SELECT e.source_id,e.target_id FROM runs r JOIN dependency_edges e "
            "ON e.session_id=r.session_id AND e.source_kind='run' "
            "AND e.source_id=COALESCE("
            "json_extract(r.receipt_json,'$.cache_source_run_id'),r.run_id) "
            "AND e.target_kind='artifact' AND e.edge_use='compute' WHERE r.run_id=?",
            (run_id,),
        ).fetchall()
        if rows:
            try:
                self.check_curated_outputs(
                    conn, rows[0][0], tuple(row[1] for row in rows), published=True
                )
            except FileNotFoundError as exc:
                raise FileNotFoundError("Curated output file missing") from exc

    def require_current_approvals(
        self,
        conn: sqlite3.Connection,
        *,
        plan: sqlite3.Row,
        entering_e5: bool = False,
        run_id: str | None = None,
    ) -> None:
        """Verify live keys, signatures, TTL and the revision authorized at E5 or direct use."""
        sid, pid = plan["session_id"], plan["plan_id"]
        session = conn.execute(
            "SELECT revision FROM sessions WHERE session_id=?", (sid,)
        ).fetchone()
        revision = int(session[0])
        aim = conn.execute(
            "SELECT epistemic_state FROM aims WHERE session_id=? AND aim_id=?",
            (sid, plan["aim_id"]),
        ).fetchone()
        cutoff: int | None = None
        if not entering_e5 and aim and (aim[0] == "E5" or (run_id is not None and aim[0] == "E3")):
            # The public workflow can record the completed run between E5 and E6.
            # Only an immediate E5 -> E3 for this run can carry that approval.
            events = conn.execute(
                "SELECT seq,payload_json FROM events WHERE session_id=? "
                "AND kind='epistemic_transition' AND json_extract(payload_json,'$.aim_id')=? "
                "ORDER BY seq DESC LIMIT 2",
                (sid, plan["aim_id"]),
            ).fetchall()
            result_cutoff: int | None = None
            if aim[0] == "E3":
                result = parse_strict_json(events[0][1]) if events else {}
                if (
                    len(events) != 2
                    or result.get("from_state") != "E5"
                    or result.get("to_state") != "E3"
                    or result.get("run_id") != run_id
                    or result.get("plan_id") not in (None, pid)
                    or result.get("retirement_policy") != RETIREMENT_POLICY
                ):
                    raise PermissionError("E3 does not bind this confirmatory run to E5")
                result_cutoff = int(events.pop(0)[0])
            if not events:
                raise PermissionError("Missing current E5")
            event = events[0]
            transition = parse_strict_json(event[1])
            if (
                transition.get("to_state") != "E5"
                or transition.get("plan_id") != pid
                or transition.get("retirement_policy") != RETIREMENT_POLICY
            ):
                raise PermissionError("Confirmatory plan does not match current E5")
            revision = transition["approval_revision"]
            cutoff = int(event[0])
            if (
                run_id is not None
                and not conn.execute(
                    "SELECT 1 FROM events WHERE session_id=? AND seq>? AND kind='run_completed' "
                    "AND json_extract(payload_json,'$.run_id')=? AND (? IS NULL OR seq<?)",
                    (sid, cutoff, run_id, result_cutoff, result_cutoff),
                ).fetchone()
            ):
                raise PermissionError("Confirmatory run must follow its current E5")
        elif run_id is not None:
            raise PermissionError("A confirmatory seal requires the matching current E5")
        root = self.db_path.parent
        if root.name == ".devharness-daemon":
            root = root.parent
        try:
            trust = load_trust_store(root, required=True)
        except (ValueError, OSError) as exc:
            raise PermissionError(f"Workspace Ed25519 trust store invalid: {exc}") from exc
        active = []
        for row in conn.execute(
            "SELECT * FROM approvals WHERE plan_id=? AND plan_sha256=?",
            (pid, plan["plan_sha256"]),
        ):
            if cutoff is not None and row["event_seq"] >= cutoff:
                continue
            try:
                receipt = verify_approval(
                    plan_id=pid,
                    plan_sha256=plan["plan_sha256"],
                    session_id=sid,
                    approval={
                        "payload": parse_strict_json(row["payload_json"]),
                        "signature": row["signature"],
                    },
                    signers=trust,
                    expected_revision=revision,
                )
            except ValueError:
                continue
            if all(
                row[k] == receipt[k]
                for k in (
                    "key_id",
                    "role",
                    "signer_id",
                    "public_key_sha256",
                    "approval_sha256",
                    "nonce",
                )
            ):
                active.append(receipt)
        if not has_valid_dual_approval_pair(active):
            raise PermissionError(
                "Confirmatory use requires dual verified Ed25519 approvals "
                "from active trusted signers at the applicable revision"
            )

    def _verify_triggers_and_meta(self, conn: sqlite3.Connection) -> str | None:
        table_rows = conn.execute(
            "SELECT name, sql FROM sqlite_master WHERE type = 'table' AND name NOT LIKE 'sqlite_%'"
        ).fetchall()
        tables = {str(r["name"]): str(r["sql"]) if r["sql"] is not None else "" for r in table_rows}
        missing_tables = sorted(set(_CANONICAL_TABLE_DDLS) - set(tables))
        if missing_tables:
            raise ValueError(f"Missing custody ledger tables: {missing_tables}")
        extra_tables = sorted(set(tables) - set(_CANONICAL_TABLE_DDLS))
        if extra_tables:
            raise ValueError(f"Unexpected non-canonical custody tables: {extra_tables}")
        sys_rows = conn.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' AND name LIKE 'sqlite_%'"
        ).fetchall()
        extra_sys = sorted({str(r["name"]) for r in sys_rows} - {"sqlite_sequence"})
        if extra_sys:
            raise ValueError(f"Unexpected sqlite internal tables: {extra_sys}")
        for tbl_name, allowed_norms in _CANONICAL_TABLE_DDLS.items():
            try:
                actual_tbl_norm = _normalize_canonical_sql(tables[tbl_name], kind="table")
            except ValueError as exc:
                raise ValueError(f"Tampered custody table DDL for {tbl_name!r}: {exc}") from exc
            if actual_tbl_norm not in allowed_norms:
                raise ValueError(f"Tampered custody table DDL for {tbl_name!r}")
        trig_rows = conn.execute(
            "SELECT name, tbl_name, sql FROM sqlite_master WHERE type = 'trigger'"
        ).fetchall()
        present = {
            str(r["name"]): (str(r["tbl_name"]), str(r["sql"]) if r["sql"] is not None else "")
            for r in trig_rows
        }
        expected_trigs = _resolve_expected_triggers(present)
        missing = sorted(set(expected_trigs) - set(present))
        if missing:
            raise ValueError(f"Missing custody immutability triggers: {missing}")
        extra = sorted(set(present) - set(expected_trigs))
        if extra:
            raise ValueError(f"Unexpected non-canonical custody triggers: {extra}")
        for name, (expected_tbl, expected_body) in expected_trigs.items():
            actual_tbl, actual_sql = present[name]
            expected_norm = _normalize_canonical_sql(
                f"CREATE TRIGGER {name} {expected_body}", kind="trigger"
            )
            try:
                actual_norm = _normalize_canonical_sql(actual_sql, kind="trigger")
            except ValueError as exc:
                raise ValueError(
                    f"Tampered custody immutability trigger SQL for {name!r}: {exc}"
                ) from exc
            if actual_tbl != expected_tbl or actual_norm != expected_norm:
                raise ValueError(f"Tampered custody immutability trigger SQL for {name!r}")
        meta = conn.execute(
            "SELECT schema_version, workspace_mode, clinical_release_allowed "
            "FROM ledger_meta WHERE singleton = 1"
        ).fetchone()
        if (
            meta is None
            or str(meta["schema_version"]) != SCHEMA_VERSION
            or int(meta["clinical_release_allowed"]) != 0
        ):
            raise ValueError("ledger_meta clinical_release_allowed invariant violated")
        raw_mode = meta["workspace_mode"]
        if raw_mode is not None and str(raw_mode) not in _VALID_WORKSPACE_MODES:
            raise ValueError(f"Invalid ledger_meta workspace_mode: {raw_mode!r}")
        return str(raw_mode) if raw_mode is not None else None

    @staticmethod
    def _verify_events_chain(rows: list[sqlite3.Row]) -> tuple[str, _ChainedEventIndex]:
        expected_prev = GENESIS_SHA256
        expected_seq = 1
        index = _ChainedEventIndex()
        for row in rows:
            seq = int(row["seq"])
            if seq != expected_seq:
                raise ValueError(
                    f"Event sequence gap at seq={row['seq']} (expected {expected_seq})"
                )
            if int(row["clinical_release_allowed"]) != 0:
                raise ValueError("clinical_release_allowed violated")
            parsed = parse_strict_json(str(row["payload_json"]))
            actual_payload_sha = sha256_bytes(str(row["payload_json"]).encode("utf-8"))
            if actual_payload_sha != row["payload_sha256"]:
                raise ValueError(f"Payload tamper detected at seq={row['seq']}")
            if row["prev_sha256"] != expected_prev:
                raise ValueError(f"Chain break at seq={row['seq']}")
            expected_event_sha = _compute_event_sha256(
                event_id=str(row["event_id"]),
                session_id=str(row["session_id"]),
                kind=str(row["kind"]),
                payload_sha256=actual_payload_sha,
                prev_sha256=expected_prev,
                created_at=str(row["created_at"]),
            )
            if row["event_sha256"] != expected_event_sha:
                raise ValueError(f"Event digest tamper detected at seq={row['seq']}")
            index.check_policy(str(row["kind"]), parsed, expected_prev)
            index.record(seq, str(row["session_id"]), str(row["kind"]), parsed)
            expected_prev = expected_event_sha
            expected_seq += 1
        return expected_prev, index

    @staticmethod
    def _verify_single_plan_event(
        pr: sqlite3.Row,
        *,
        ev_frozen: tuple[str, dict[str, Any]] | None,
        ev_auto: tuple[str, dict[str, Any]] | None,
    ) -> None:
        pid = str(pr["plan_id"])
        purpose = str(pr["purpose"])
        if purpose == "confirmatory":
            if ev_frozen is None:
                raise ValueError(
                    f"Confirmatory plan missing chained plan_frozen event: plan_id={pid}"
                )
            ev_sid, ev_payload = ev_frozen
        elif ev_frozen is not None:
            ev_sid, ev_payload = ev_frozen
        elif ev_auto is not None:
            ev_sid, ev_payload = ev_auto
        else:
            raise ValueError(
                f"Plan missing chained plan_frozen/plan_auto_recorded event: plan_id={pid}"
            )
        if ev_sid != str(pr["session_id"]) or str(ev_payload.get("plan_id")) != pid:
            raise ValueError(f"Plan session/id disagrees with chained event: plan_id={pid}")
        if str(ev_payload.get("plan_sha256")) != str(pr["plan_sha256"]):
            raise ValueError(f"Plan digest disagrees with chained event: plan_id={pid}")
        for key in ("kernel_id", "purpose", "calibration_status"):
            if key in ev_payload and str(ev_payload[key]) != str(pr[key]):
                raise ValueError(f"Plan {key} disagrees with chained event: plan_id={pid}")
        if "aim_id" in ev_payload and ev_payload["aim_id"] != pr["aim_id"]:
            raise ValueError(f"Plan aim_id disagrees with chained event: plan_id={pid}")

    @classmethod
    def _verify_plans(
        cls,
        plan_rows: list[sqlite3.Row],
        *,
        index: _ChainedEventIndex,
    ) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
        plan_digests: dict[str, str] = {}
        plan_sessions: dict[str, str] = {}
        plan_calibrations: dict[str, str] = {}
        for pr in plan_rows:
            pid = str(pr["plan_id"])
            if int(pr["clinical_release_allowed"]) != 0:
                raise ValueError("plan clinical_release_allowed violated")
            parsed_plan = parse_strict_json(str(pr["plan_json"]))
            if not isinstance(parsed_plan, dict):
                raise ValueError(f"Plan payload must be a JSON object for plan_id={pid}")
            if sha256_json(parsed_plan) != str(pr["plan_sha256"]):
                raise ValueError(f"Plan digest tamper detected for plan_id={pid}")
            if (
                parsed_plan.get("plan_id") != pid
                or parsed_plan.get("session_id") != str(pr["session_id"])
                or parsed_plan.get("aim_id") != pr["aim_id"]
                or parsed_plan.get("branch_id") != str(pr["branch_id"])
                or parsed_plan.get("purpose") != str(pr["purpose"])
                or parsed_plan.get("execution_lane") != str(pr["execution_lane"])
                or parsed_plan.get("kernel_id") != str(pr["kernel_id"])
            ):
                raise ValueError(f"Plan columns disagree with plan_json for plan_id={pid}")
            event = index.plan_frozen.get(pid) or index.plan_auto.get(pid)
            if event and ("retirement_policy" in event[1] or "retirement_policy" in parsed_plan):
                if (
                    parsed_plan.get("retirement_policy") != RETIREMENT_POLICY
                    or event[1].get("retirement_policy") != RETIREMENT_POLICY
                    or _current_status(parsed_plan) != pr["calibration_status"]
                    or event[1].get("branch_id") != pr["branch_id"]
                    or parsed_plan.get("predecessor_sha256") != index.freeze_predecessors.get(pid)
                ):
                    raise ValueError(f"Current plan policy or predecessor mismatch: {pid}")
            cls._verify_single_plan_event(
                pr,
                ev_frozen=index.plan_frozen.get(pid),
                ev_auto=index.plan_auto.get(pid),
            )
            plan_digests[pid] = str(pr["plan_sha256"])
            plan_sessions[pid] = str(pr["session_id"])
            plan_calibrations[pid] = str(pr["calibration_status"])
        if (set(index.plan_frozen) | set(index.plan_auto)) - set(plan_digests):
            raise ValueError("Chained plan event missing plans row")
        return plan_digests, plan_sessions, plan_calibrations

    @staticmethod
    def _verify_single_approval_row(
        ar: sqlite3.Row,
        *,
        plan_digests: dict[str, str],
        plan_sessions: dict[str, str],
        ev_sid: str,
        ev_payload: dict[str, Any],
    ) -> None:
        app_id = str(ar["approval_id"])
        pid = str(ar["plan_id"])
        plan_sha = str(ar["plan_sha256"])
        role = str(ar["role"])
        key_id = str(ar["key_id"])
        signer_id = str(ar["signer_id"])
        pub_sha = str(ar["public_key_sha256"])
        nonce = str(ar["nonce"])
        app_sha = str(ar["approval_sha256"])
        sig = str(ar["signature"])
        payload_str = str(ar["payload_json"])
        if not all((app_id, pid, plan_sha, role, key_id, signer_id, pub_sha, nonce, app_sha, sig)):
            raise ValueError(f"Approval {app_id} has empty required cryptographic field")
        if role not in _VALID_APPROVAL_ROLES:
            raise ValueError(f"Approval {app_id} has invalid role {role!r}")
        if not DIGEST_RE.fullmatch(pub_sha) or not DIGEST_RE.fullmatch(app_sha):
            raise ValueError(f"Approval {app_id} has invalid SHA-256 digest column")
        validate_canonical_ed25519_b64(sig)
        if pid not in plan_digests or plan_digests[pid] != plan_sha:
            raise ValueError(f"Approval {app_id} does not bind stored plan digest")
        parsed_payload = parse_strict_json(payload_str)
        if not isinstance(parsed_payload, dict):
            raise ValueError(f"Approval {app_id} payload_json must be a JSON object")
        if (
            "clinical_release_allowed" in parsed_payload
            and parsed_payload["clinical_release_allowed"] is not False
        ):
            raise ValueError(f"Approval {app_id} clinical_release_allowed violated")
        if (
            parsed_payload.get("plan_id") != pid
            or parsed_payload.get("plan_sha256") != plan_sha
            or parsed_payload.get("session_id") != plan_sessions[pid]
            or parsed_payload.get("role") != role
            or parsed_payload.get("key_id") != key_id
            or parsed_payload.get("signer_id") != signer_id
            or parsed_payload.get("nonce") != nonce
        ):
            raise ValueError(f"Approval {app_id} columns disagree with payload_json")
        if sha256_json({"payload": parsed_payload, "signature": sig}) != app_sha:
            raise ValueError(f"Approval {app_id} approval_sha256 tamper detected")
        if (
            ev_sid != plan_sessions[pid]
            or str(ev_payload.get("plan_id")) != pid
            or str(ev_payload.get("role")) != role
            or str(ev_payload.get("signer_id")) != signer_id
        ):
            raise ValueError(f"Approval {app_id} disagrees with chained approval_verified event")
        for field_name, col_val in (
            ("approval_id", app_id),
            ("plan_sha256", plan_sha),
            ("key_id", key_id),
            ("public_key_sha256", pub_sha),
            ("nonce", nonce),
            ("signature", sig),
            ("approval_sha256", app_sha),
        ):
            if field_name in ev_payload and str(ev_payload[field_name]) != col_val:
                raise ValueError(
                    f"Approval {app_id} {field_name} disagrees with chained approval_verified event"
                )

    @classmethod
    def _verify_approvals(
        cls,
        app_rows: list[sqlite3.Row],
        *,
        plan_digests: dict[str, str],
        plan_sessions: dict[str, str],
        approval_events: dict[int, tuple[str, dict[str, Any]]],
    ) -> None:
        seen_app_seqs: set[int] = set()
        for ar in app_rows:
            ev_seq = int(ar["event_seq"])
            ev_app = approval_events.get(ev_seq)
            if ev_app is None or ev_seq in seen_app_seqs:
                raise ValueError(
                    f"Approval {ar['approval_id']} missing matching chained approval_verified event"
                )
            ev_sid, ev_payload = ev_app
            cls._verify_single_approval_row(
                ar,
                plan_digests=plan_digests,
                plan_sessions=plan_sessions,
                ev_sid=ev_sid,
                ev_payload=ev_payload,
            )
            seen_app_seqs.add(ev_seq)
        if seen_app_seqs != set(approval_events):
            raise ValueError("Chained approval_verified event missing approvals row")

    @staticmethod
    def _verify_critic_reviews(
        review_rows: list[sqlite3.Row],
        *,
        critic_events: dict[str, tuple[str, dict[str, Any]]],
        invalidated_reviews: set[tuple[str, str]],
    ) -> None:
        seen_reviews: set[str] = set()
        for cr in review_rows:
            rev_id = str(cr["review_id"])
            parsed_rep = parse_strict_json(str(cr["report_json"]))
            if (
                not isinstance(parsed_rep, dict)
                or parsed_rep.get("clinical_release_allowed") is not False
            ):
                raise ValueError(f"Critic review clinical_release_allowed violated: {rev_id}")
            if (
                str(parsed_rep.get("verdict")) != str(cr["verdict"])
                or str(parsed_rep.get("claim_tier")) != str(cr["claim_tier"])
                or ("review_id" in parsed_rep and str(parsed_rep["review_id"]) != rev_id)
                or ("aim_id" in parsed_rep and str(parsed_rep["aim_id"]) != str(cr["aim_id"]))
                or ("run_id" in parsed_rep and parsed_rep["run_id"] != cr["run_id"])
            ):
                raise ValueError(f"Critic review columns disagree with signed report: {rev_id}")
            if sha256_json(parsed_rep) != str(cr["report_sha256"]):
                raise ValueError(f"Critic review tamper detected for review_id={rev_id}")
            ev_cr = critic_events.get(rev_id)
            if ev_cr is None:
                raise ValueError(
                    f"Critic review missing chained critic_reviewed event: review_id={rev_id}"
                )
            ev_sid, ev_payload = ev_cr
            if (
                ev_sid != str(cr["session_id"])
                or str(ev_payload.get("review_id")) != rev_id
                or str(ev_payload.get("aim_id")) != str(cr["aim_id"])
                or ev_payload.get("run_id") != cr["run_id"]
                or str(ev_payload.get("verdict")) != str(cr["verdict"])
                or str(ev_payload.get("claim_tier")) != str(cr["claim_tier"])
                or str(ev_payload.get("report_sha256")) != str(cr["report_sha256"])
            ):
                raise ValueError(
                    "Critic review disagrees with chained critic_reviewed event: "
                    f"review_id={rev_id}"
                )
            expected_stale = 1 if (str(cr["session_id"]), rev_id) in invalidated_reviews else 0
            if int(cr["stale"]) != expected_stale:
                raise ValueError(f"Invalidated critic review stale flag tampered: {rev_id}")
            seen_reviews.add(rev_id)
        if seen_reviews != set(critic_events):
            raise ValueError("Chained critic_reviewed event missing critic_reviews row")

    @staticmethod
    def _verify_single_run_receipt(
        rr: sqlite3.Row,
        *,
        expected_calibration: str,
    ) -> dict[str, Any] | None:
        rid = str(rr["run_id"])
        if rr["receipt_json"] is None and rr["receipt_sha256"] is None:
            return None
        if rr["receipt_json"] is None or rr["receipt_sha256"] is None:
            raise ValueError(f"Incomplete run receipt fields for run_id={rid}")
        raw_rec = parse_strict_json(str(rr["receipt_json"]))
        if not isinstance(raw_rec, dict) or raw_rec.get("clinical_release_allowed") is not False:
            raise ValueError(f"Run receipt clinical_release_allowed violated: {rid}")
        if sha256_json(raw_rec) != str(rr["receipt_sha256"]):
            raise ValueError(f"Run receipt tamper detected for run_id={rid}")
        if (
            str(raw_rec.get("run_id")) != rid
            or str(raw_rec.get("plan_id")) != str(rr["plan_id"])
            or str(raw_rec.get("session_id")) != str(rr["session_id"])
            or _expected_ledger_run_status(str(raw_rec.get("status"))) != str(rr["status"])
            or str(raw_rec.get("evidence_tier")) != str(rr["evidence_tier"])
            or (
                "calibration_status" in raw_rec
                and not _calibration_status_compatible(
                    expected_plan_cal=expected_calibration,
                    receipt_cal=str(raw_rec["calibration_status"]),
                    evidence_tier=str(rr["evidence_tier"]),
                )
            )
        ):
            raise ValueError(f"Run columns disagree with receipt_json for run_id={rid}")
        return raw_rec

    @classmethod
    def _verify_runs(
        cls,
        run_rows: list[sqlite3.Row],
        *,
        plan_digests: dict[str, str],
        plan_sessions: dict[str, str],
        plan_calibrations: dict[str, str],
        run_events: dict[str, tuple[str, str, dict[str, Any]]],
    ) -> dict[str, dict[str, Any]]:
        receipts: dict[str, dict[str, Any]] = {}
        for rr in run_rows:
            rid = str(rr["run_id"])
            pid = str(rr["plan_id"])
            if int(rr["clinical_release_allowed"]) != 0:
                raise ValueError(f"Run clinical_release_allowed violated: {rid}")
            if (
                pid not in plan_digests
                or plan_digests[pid] != str(rr["plan_sha256"])
                or plan_sessions[pid] != str(rr["session_id"])
            ):
                raise ValueError(f"Run {rid} does not match stored plan digest/session")
            parsed_rec = cls._verify_single_run_receipt(
                rr, expected_calibration=plan_calibrations[pid]
            )
            ev_run = run_events.get(rid)
            if ev_run is None:
                raise ValueError(f"Run missing chained run event: run_id={rid}")
            ev_sid, ev_kind, ev_payload = ev_run
            ev_status = str(ev_payload.get("status"))
            if parsed_rec and (
                "retirement_policy" in parsed_rec or "retirement_policy" in ev_payload
            ):
                require_l1_scope(parsed_rec)
                if (
                    parsed_rec.get("retirement_policy") != RETIREMENT_POLICY
                    or ev_payload.get("retirement_policy") != RETIREMENT_POLICY
                    or parsed_rec.get("plan_sha256") != plan_digests[pid]
                    or parsed_rec.get("branch_id") != ev_payload.get("branch_id")
                    or parsed_rec.get("calibration_status") != plan_calibrations[pid]
                    or parsed_rec.get("evidence_tier")
                    != ("L1" if ev_status == "completed" else "none")
                ):
                    raise ValueError(f"Current run receipt mismatch: {rid}")
            if (
                ev_sid != str(rr["session_id"])
                or str(ev_payload.get("run_id")) != rid
                or str(ev_payload.get("plan_id")) != pid
                or ev_kind != f"run_{ev_status}"
                or _expected_ledger_run_status(ev_status) != str(rr["status"])
                or rr["receipt_sha256"] is None
                or parsed_rec is None
                or str(ev_payload.get("receipt_sha256")) != str(rr["receipt_sha256"])
                or str(parsed_rec.get("status")) != ev_status
                or (
                    "plan_sha256" in ev_payload
                    and str(ev_payload["plan_sha256"]) != str(rr["plan_sha256"])
                )
                or (
                    "evidence_tier" in ev_payload
                    and str(ev_payload["evidence_tier"]) != str(rr["evidence_tier"])
                )
                or (
                    "calibration_status" in ev_payload
                    and str(ev_payload["calibration_status"])
                    != str(parsed_rec.get("calibration_status"))
                )
            ):
                raise ValueError(f"Run disagrees with chained {ev_kind} event: run_id={rid}")
            receipts[rid] = parsed_rec
        if receipts.keys() != run_events.keys():
            raise ValueError("Chained run event missing runs row")
        return receipts

    @staticmethod
    def _verify_artifacts(
        artifact_rows: list[sqlite3.Row],
        *,
        artifact_events: dict[str, tuple[str, dict[str, Any]]],
    ) -> dict[str, str]:
        artifact_sessions: dict[str, str] = {}
        for ar in artifact_rows:
            aid = str(ar["artifact_id"])
            sid = str(ar["session_id"])
            count_1 = int(ar["count_1_verified"])
            tainted = int(ar["tainted_noncount"])
            mclass = str(ar["measurement_class"])
            pclass = str(ar["privacy_class"])
            if (
                count_1 not in (0, 1)
                or tainted not in (0, 1)
                or pclass not in ("public", "private")
            ):
                raise ValueError(f"Artifact invariant violated for artifact_id={aid}")
            if count_1 == 1 and (
                tainted != 0
                or mclass not in ("raw_integer_counts", "length_scaled_expected_counts")
            ):
                raise ValueError(f"Artifact COUNT-1 invariant violated for artifact_id={aid}")
            parsed_meta = parse_strict_json(str(ar["metadata_json"]))
            if not isinstance(parsed_meta, dict):
                raise ValueError(f"Artifact metadata_json must be a JSON object: {aid}")
            ev_art = artifact_events.get(aid)
            if ev_art is None:
                raise ValueError(
                    f"Artifact missing chained artifact_registered event: artifact_id={aid}"
                )
            ev_sid, ev_payload = ev_art
            if (
                ev_sid != sid
                or str(ev_payload.get("artifact_id")) != aid
                or ("session_id" in ev_payload and str(ev_payload["session_id"]) != sid)
                or str(ev_payload.get("sha256")) != str(ar["sha256"])
                or str(ev_payload.get("measurement_class")) != mclass
                or not isinstance(ev_payload.get("count_1_verified"), bool)
                or int(ev_payload["count_1_verified"]) != count_1
                or not isinstance(ev_payload.get("tainted_noncount"), bool)
                or int(ev_payload["tainted_noncount"]) != tainted
                or str(ev_payload.get("privacy_class")) != pclass
                or (
                    "relative_path" in ev_payload
                    and str(ev_payload["relative_path"]) != str(ar["relative_path"])
                )
                or ("format" in ev_payload and str(ev_payload["format"]) != str(ar["format"]))
                or (
                    "source_lane" in ev_payload
                    and str(ev_payload["source_lane"]) != str(ar["source_lane"])
                )
                or (
                    "metadata_sha256" in ev_payload
                    and (
                        sha256_bytes(str(ar["metadata_json"]).encode("utf-8"))
                        != str(ev_payload["metadata_sha256"])
                        or sha256_json(parsed_meta) != str(ev_payload["metadata_sha256"])
                    )
                )
            ):
                raise ValueError(
                    f"Artifact disagrees with chained artifact_registered event: artifact_id={aid}"
                )
            artifact_sessions[aid] = sid
        if set(artifact_sessions) != set(artifact_events):
            raise ValueError("Chained artifact_registered event missing artifacts row")
        return artifact_sessions

    @staticmethod
    def _verify_artifact_lineage(
        lineage_rows: list[sqlite3.Row],
        *,
        lineage_events: dict[tuple[str, str], tuple[str, str]],
        artifact_sessions: dict[str, str],
    ) -> None:
        seen_edges: set[tuple[str, str]] = set()
        for lr in lineage_rows:
            child = str(lr["child_artifact_id"])
            parent = str(lr["parent_artifact_id"])
            rel = str(lr["relation"])
            edge = (child, parent)
            if child not in artifact_sessions or parent not in artifact_sessions:
                raise ValueError(f"Artifact lineage references unknown artifact: {edge}")
            ev = lineage_events.get(edge)
            if ev is None:
                raise ValueError(
                    f"Artifact lineage missing chained artifact_lineage_recorded event: {edge}"
                )
            ev_sid, ev_rel = ev
            if ev_sid != artifact_sessions[child] or ev_rel != rel:
                raise ValueError(f"Artifact lineage disagrees with chained event: {edge}")
            if artifact_sessions[child] != artifact_sessions[parent]:
                raise ValueError(f"Cross-session artifact lineage forbidden: {edge}")
            seen_edges.add(edge)
        if seen_edges != set(lineage_events):
            raise ValueError("Chained artifact_lineage_recorded event missing artifact_lineage row")

    @staticmethod
    def _verify_aims(
        aim_rows: list[sqlite3.Row],
        *,
        aim_states: dict[tuple[str, str], _AimReplayState],
    ) -> None:
        seen_aims: set[tuple[str, str]] = set()
        for ar in aim_rows:
            sid = str(ar["session_id"])
            aid = str(ar["aim_id"])
            key = (sid, aid)
            if int(ar["clinical_release_allowed"]) != 0:
                raise ValueError(f"Aim clinical_release_allowed violated: {aid}")
            tier = str(ar["claim_tier"])
            state = str(ar["epistemic_state"])
            if tier not in _VALID_CLAIM_TIERS:
                raise ValueError(f"Forbidden aim claim_tier {tier!r} for aim_id={aid}")
            if state not in _VALID_EPISTEMIC_STATES:
                raise ValueError(f"Invalid aim epistemic_state {state!r} for aim_id={aid}")
            expected = aim_states.get(key)
            if expected is None:
                raise ValueError(f"Aim missing chained aim_proposed event: {aid}")
            if (
                state != expected.epistemic_state
                or tier != expected.claim_tier
                or str(ar["disposition"]) != expected.disposition
                or str(ar["kind"]) != expected.kind
                or str(ar["estimand"]) != expected.estimand
                or str(ar["claim_type"]) != expected.claim_type
                or (expected.branch_id is not None and str(ar["branch_id"]) != expected.branch_id)
            ):
                raise ValueError(f"Aim disagrees with chained epistemic events: aim_id={aid}")
            if expected.question_sha256 is not None and (
                sha256_bytes(str(ar["question"]).encode("utf-8")) != expected.question_sha256
            ):
                raise ValueError(f"Aim question tamper detected: aim_id={aid}")
            if expected.definition_sha256 is not None and (
                sha256_bytes(str(ar["definition_json"]).encode("utf-8"))
                != expected.definition_sha256
            ):
                raise ValueError(f"Aim definition_json tamper detected: aim_id={aid}")
            if ar["outcome_json"] is not None:
                parsed_out = parse_strict_json(str(ar["outcome_json"]))
                if (
                    isinstance(parsed_out, dict)
                    and "clinical_release_allowed" in parsed_out
                    and parsed_out["clinical_release_allowed"] is not False
                ):
                    raise ValueError(f"Aim outcome clinical_release_allowed violated: {aid}")
                if expected.outcome_sha256 is None or (
                    sha256_bytes(str(ar["outcome_json"]).encode("utf-8")) != expected.outcome_sha256
                ):
                    raise ValueError(f"Aim outcome_json tamper detected: aim_id={aid}")
            elif expected.outcome_sha256 is not None:
                raise ValueError(f"Aim outcome_json missing for chained outcome: aim_id={aid}")
            seen_aims.add(key)
        if seen_aims != set(aim_states):
            raise ValueError("Chained aim_proposed event missing aims row")

    @staticmethod
    def _verify_dependency_edges(
        edge_rows: list[sqlite3.Row],
        *,
        edge_events: set[tuple[str, str, str, str, str, str]],
    ) -> None:
        seen_edges: set[tuple[str, str, str, str, str, str]] = set()
        for er in edge_rows:
            edge = (
                str(er["session_id"]),
                str(er["source_kind"]),
                str(er["source_id"]),
                str(er["target_kind"]),
                str(er["target_id"]),
                str(er["edge_use"]),
            )
            if edge[5] not in ("compute", "claim") or (
                edge[1] == "literature" and edge[5] != "claim"
            ):
                raise ValueError(f"Invalid dependency edge invariant violated: {edge}")
            if edge not in edge_events:
                raise ValueError(
                    f"Dependency edge missing chained dependency_edge_recorded event: {edge}"
                )
            seen_edges.add(edge)
        if seen_edges != edge_events:
            raise ValueError("Chained dependency_edge_recorded event missing dependency_edges row")

    @staticmethod
    def _verify_sessions_and_mode(
        session_rows: list[sqlite3.Row],
        *,
        meta_workspace_mode: str | None,
        session_events: dict[str, _SessionReplayState],
        rev_bumps: dict[str, int],
        artifact_rows: list[sqlite3.Row],
        private_identifier_modes: set[str],
    ) -> None:
        observed_modes: set[str] = set()
        if meta_workspace_mode is not None:
            observed_modes.add(meta_workspace_mode)
        observed_modes.update(private_identifier_modes)
        for ev_sess in session_events.values():
            observed_modes.add(ev_sess.workspace_mode)
        seen_user_sessions: set[str] = set()
        for sr in session_rows:
            sid = str(sr["session_id"])
            smode = str(sr["workspace_mode"])
            if smode not in _VALID_WORKSPACE_MODES:
                raise ValueError(f"Invalid session workspace_mode {smode!r} for session_id={sid}")
            observed_modes.add(smode)
            srev = int(sr["revision"])
            if sid == "_workspace":
                if str(sr["title"]) != "Workspace Control":
                    raise ValueError("Workspace control session title tampered")
                expected_ws_rev = rev_bumps.get("_workspace", 0)
                if srev != expected_ws_rev:
                    raise ValueError(
                        f"Workspace session revision {srev} != expected {expected_ws_rev}"
                    )
                continue
            ev_s = session_events.get(sid)
            if ev_s is None:
                raise ValueError(f"Session missing chained session_created event: session_id={sid}")
            if smode != ev_s.workspace_mode:
                raise ValueError(
                    f"Session workspace_mode {smode!r} disagrees with chained "
                    f"session_created mode {ev_s.workspace_mode!r}: session_id={sid}"
                )
            if ev_s.title is not None and str(sr["title"]) != ev_s.title:
                raise ValueError(
                    f"Session title disagrees with chained session_created event: session_id={sid}"
                )
            expected_rev = 1 + rev_bumps.get(sid, 0)
            if srev != expected_rev:
                raise ValueError(
                    f"Session revision {srev} disagrees with chained events "
                    f"(expected {expected_rev}): session_id={sid}"
                )
            seen_user_sessions.add(sid)
        if seen_user_sessions != set(session_events):
            raise ValueError("Chained session_created event missing sessions row")
        if len(observed_modes) > 1:
            raise ValueError(
                f"Conflicting workspace_mode values in custody ledger: {sorted(observed_modes)}"
            )
        has_private_artifact = any(str(ar["privacy_class"]) == "private" for ar in artifact_rows)
        if has_private_artifact and "public_only" in observed_modes:
            raise ValueError(
                "Workspace mode 'public_only' conflicts with private artifacts in custody ledger"
            )

    @staticmethod
    def _verify_branches(
        branch_rows: list[sqlite3.Row],
        *,
        expected_branches: dict[str, _BranchReplayState],
    ) -> None:
        seen_branches: set[str] = set()
        by_id: dict[str, sqlite3.Row] = {}
        for br in branch_rows:
            bid = str(br["branch_id"])
            by_id[bid] = br
            expected = expected_branches.get(bid)
            if expected is None:
                raise ValueError(f"Branch missing chained creation event: branch_id={bid}")
            if (
                str(br["session_id"]) != expected.session_id
                or br["parent_branch_id"] != expected.parent_branch_id
                or str(br["title"]) != expected.title
                or str(br["status"]) != expected.status
            ):
                raise ValueError(f"Branch disagrees with chained events: branch_id={bid}")
            seen_branches.add(bid)
        if seen_branches != set(expected_branches):
            raise ValueError("Chained branch event missing branches row")
        verified_acyclic: set[str] = set()
        for bid in by_id:
            cur: str | None = bid
            visiting: set[str] = set()
            expected_sid = str(by_id[bid]["session_id"])
            while cur is not None and cur not in verified_acyclic:
                if cur in visiting:
                    raise ValueError(f"Cycle detected in branch hierarchy at branch_id={cur!r}")
                visiting.add(cur)
                row = by_id.get(cur)
                if row is None or str(row["session_id"]) != expected_sid:
                    raise ValueError(
                        f"Branch hierarchy references missing or cross-session parent {cur!r}"
                    )
                raw_parent = row["parent_branch_id"]
                cur = str(raw_parent) if raw_parent is not None else None
            verified_acyclic.update(visiting)

    @staticmethod
    def _verify_private_identifiers(
        priv_rows: list[sqlite3.Row],
        *,
        expected_hashes: set[str],
    ) -> None:
        actual_hashes = {sha256_bytes(str(r["identifier"]).encode("utf-8")) for r in priv_rows}
        if actual_hashes != expected_hashes:
            raise ValueError(
                "private_identifiers table disagrees with chained "
                "private_identifier_recorded events"
            )

    @staticmethod
    def _verify_joint_families(
        family_rows: list[sqlite3.Row],
        *,
        expected_families: dict[str, _JointFamilyReplayState],
    ) -> None:
        seen_families: set[str] = set()
        for fr in family_rows:
            fid = str(fr["family_id"])
            expected = expected_families.get(fid)
            if expected is None:
                raise ValueError(
                    f"Joint family missing chained joint_family_frozen event: family_id={fid}"
                )
            parsed_spec = parse_strict_json(str(fr["specification_json"]))
            if not isinstance(parsed_spec, dict) or sha256_json(parsed_spec) != str(
                fr["specification_sha256"]
            ):
                raise ValueError(f"Joint family specification tamper detected: family_id={fid}")
            if (
                str(fr["session_id"]) != expected.session_id
                or str(fr["procedure"]) != expected.procedure
                or str(fr["status"]) != expected.status
                or str(fr["specification_sha256"]) != expected.specification_sha256
            ):
                raise ValueError(f"Joint family disagrees with chained events: family_id={fid}")
            if (fr["release_json"] is None) != (fr["release_sha256"] is None):
                raise ValueError(f"Incomplete joint family release fields: family_id={fid}")
            if expected.release_sha256 is not None:
                if fr["release_json"] is None or fr["release_sha256"] is None:
                    raise ValueError(f"Joint family missing chained release: family_id={fid}")
                parsed_rel = parse_strict_json(str(fr["release_json"]))
                if (
                    not isinstance(parsed_rel, dict)
                    or sha256_json(parsed_rel) != str(fr["release_sha256"])
                    or str(fr["release_sha256"]) != expected.release_sha256
                ):
                    raise ValueError(f"Joint family release tamper detected: family_id={fid}")
            elif fr["release_json"] is not None or fr["release_sha256"] is not None:
                raise ValueError(f"Joint family has unchained release payload: family_id={fid}")
            seen_families.add(fid)
        if seen_families != set(expected_families):
            raise ValueError("Chained joint_family_frozen event missing joint_families row")

    def verify_chain(self) -> tuple[bool, int, str]:
        """Verify immutability triggers, event chain, and cross-table chained bindings."""
        conn = self._connect()
        try:
            conn.execute("BEGIN")
            return self._verify_ledger_snapshot(conn)
        finally:
            conn.close()

    def _verify_ledger_snapshot(self, conn: sqlite3.Connection) -> tuple[bool, int, str]:
        """Historical SQL replay, including detached migration and pending recovery."""
        result, _ = self._replay_snapshot(conn)
        return result

    def _verify_snapshot(self, conn: sqlite3.Connection) -> tuple[bool, int, str]:
        """Active execution, cache, approval and transition preflight."""
        result, index = self._replay_snapshot(conn)
        self._check_ancestry(conn, index)
        return result

    def require_current_ancestry(self, conn: sqlite3.Connection) -> None:
        """Verify producers even mid-review, before the new review event is appended."""
        self._producer_index(conn)

    def _producer_index(self, conn: sqlite3.Connection) -> _ChainedEventIndex:
        if not conn.in_transaction:
            raise RuntimeError("DAG verification requires a ledger snapshot")
        _, index = self._verify_events_chain(
            conn.execute("SELECT * FROM events ORDER BY seq").fetchall()
        )
        digests, sessions, calibrations = self._verify_plans(
            conn.execute("SELECT * FROM plans").fetchall(), index=index
        )
        index.receipts = self._verify_runs(
            conn.execute("SELECT * FROM runs").fetchall(),
            plan_digests=digests,
            plan_sessions=sessions,
            plan_calibrations=calibrations,
            run_events=index.runs,
        )
        self._check_ancestry(conn, index)
        return index

    def _check_ancestry(self, conn: sqlite3.Connection, index: _ChainedEventIndex) -> None:
        if conn.execute("PRAGMA database_list").fetchone()[2] != str(self.db_path):
            raise ValueError("Wrong ledger for DAG ancestry")
        chain = self._verification_dag.verified_ancestry()
        self._check_branch_publications(chain, index)
        plans = {sha256_json(event) for _, event in index.plan_frozen.values()}
        required = {sha256_json(index.plan_frozen[pid][1]) for pid in index.freeze_predecessors}
        published: set[str] = set()
        for key, node in chain.items():
            if node.kind == "plan_frozen":
                if node.payload_sha256 not in plans or node.parents or node.objects:
                    raise ValueError("Unpaired DAG plan publication")
                plans.remove(node.payload_sha256)
                required.discard(node.payload_sha256)
            elif node.kind in _RUN_EVENT_KINDS and node.runtime_record:
                published.add(key)
        if required:
            raise ValueError("Frozen plan outside verified DAG chain")
        earlier: dict[str, str] = {}
        for rid, (sid, kind, event) in index.runs.items():
            digest = event.get("dag_node_sha256")
            receipt = index.receipts[rid]
            if (
                "dag_node_sha256" not in event
                and "recorded_at" not in receipt
                and "result_sha256" not in receipt
                and (
                    not self._verification_dag.root.exists()
                    or sha256_json({k: v for k, v in event.items() if k != "receipt_sha256"})
                    == event["receipt_sha256"]
                )
            ):
                # A relational-only inline record has no DAG publication to reconcile.
                continue
            if not isinstance(digest, str) or digest not in chain:
                raise ValueError("Run outside verified DAG chain")
            node = chain[digest]
            if node.kind != kind or node.payload_sha256 != event["receipt_sha256"]:
                raise ValueError("DAG node does not match committed receipt")
            published.discard(digest)
            if event.get("retirement_policy") == RETIREMENT_POLICY:
                self._check_run_parents(node, receipt, earlier, index)
                earlier[digest] = sid
        if published:
            raise ValueError("Missing ledger event for DAG run publication")

    @staticmethod
    def _check_branch_publications(chain: dict[str, DagBinding], index: _ChainedEventIndex) -> None:
        for kind, payload in index.branch_publications:
            body = dict(payload)
            node = chain.get(str(body.pop("dag_node_sha256", "")))
            expected = "branch_comparison" if kind == "branch_compared" else kind
            if node is None or node.kind != expected or node.payload_sha256 != sha256_json(body):
                raise ValueError("Divergent branch DAG publication")

    @staticmethod
    def _check_run_parents(
        node: DagBinding,
        receipt: dict[str, Any],
        earlier: dict[str, str],
        index: _ChainedEventIndex,
    ) -> None:
        if not node.runtime_record:
            return
        if node.objects != (receipt.get("result_sha256"),):
            raise ValueError("DAG result does not match committed receipt")
        for key in ("parent_run_id", "cache_source_run_id"):
            if key not in receipt:
                continue
            parent = index.runs.get(str(receipt[key]))
            if parent is None or parent[2].get("dag_node_sha256") not in node.parents:
                raise ValueError("Missing committed DAG parent")
            if key == "cache_source_run_id" and parent[1] != "run_completed":
                raise ValueError("Missing completed DAG cache producer")
        if any(earlier.get(digest) != receipt["session_id"] for digest in node.parents):
            raise ValueError("Uncommitted DAG parent")

    def _replay_snapshot(
        self, conn: sqlite3.Connection
    ) -> tuple[tuple[bool, int, str], _ChainedEventIndex]:
        meta_workspace_mode = self._verify_triggers_and_meta(conn)
        rows = conn.execute(
            "SELECT seq, event_id, session_id, kind, payload_json, payload_sha256, "
            "prev_sha256, event_sha256, created_at, clinical_release_allowed "
            "FROM events ORDER BY seq ASC"
        ).fetchall()
        session_rows = conn.execute(
            "SELECT session_id, title, workspace_mode, revision FROM sessions"
        ).fetchall()
        branch_rows = conn.execute(
            "SELECT branch_id, session_id, parent_branch_id, title, status FROM branches"
        ).fetchall()
        priv_rows = conn.execute("SELECT identifier FROM private_identifiers").fetchall()
        family_rows = conn.execute(
            "SELECT family_id, session_id, procedure, status, specification_json, "
            "specification_sha256, release_json, release_sha256 FROM joint_families"
        ).fetchall()
        plan_rows = conn.execute(
            "SELECT plan_id, session_id, aim_id, branch_id, purpose, execution_lane, "
            "kernel_id, calibration_status, plan_json, plan_sha256, "
            "clinical_release_allowed FROM plans"
        ).fetchall()
        app_rows = conn.execute(
            "SELECT approval_id, plan_id, plan_sha256, role, key_id, signer_id, "
            "public_key_sha256, nonce, approval_sha256, signature, payload_json, event_seq "
            "FROM approvals"
        ).fetchall()
        review_rows = conn.execute(
            "SELECT review_id, session_id, aim_id, run_id, verdict, claim_tier, stale, "
            "report_json, report_sha256 FROM critic_reviews"
        ).fetchall()
        run_rows = conn.execute(
            "SELECT run_id, session_id, plan_id, plan_sha256, status, receipt_json, "
            "receipt_sha256, evidence_tier, clinical_release_allowed FROM runs"
        ).fetchall()
        artifact_rows = conn.execute(
            "SELECT artifact_id, session_id, relative_path, sha256, format, "
            "measurement_class, count_1_verified, tainted_noncount, privacy_class, "
            "source_lane, metadata_json FROM artifacts"
        ).fetchall()
        lineage_rows = conn.execute(
            "SELECT child_artifact_id, parent_artifact_id, relation FROM artifact_lineage"
        ).fetchall()
        aim_rows = conn.execute(
            "SELECT aim_id, session_id, branch_id, kind, question, estimand, claim_type, "
            "epistemic_state, claim_tier, disposition, definition_json, outcome_json, "
            "clinical_release_allowed FROM aims"
        ).fetchall()
        edge_rows = conn.execute(
            "SELECT session_id, source_kind, source_id, target_kind, target_id, edge_use "
            "FROM dependency_edges"
        ).fetchall()
        head_sha, index = self._verify_events_chain(rows)
        self._verify_sessions_and_mode(
            session_rows,
            meta_workspace_mode=meta_workspace_mode,
            session_events=index.sessions,
            rev_bumps=index.session_rev_bumps,
            artifact_rows=artifact_rows,
            private_identifier_modes=index.private_identifier_modes,
        )
        self._verify_branches(branch_rows, expected_branches=index.branches)
        self._verify_private_identifiers(priv_rows, expected_hashes=index.private_identifier_hashes)
        self._verify_joint_families(family_rows, expected_families=index.joint_families)
        plan_digests, plan_sessions, plan_calibrations = self._verify_plans(plan_rows, index=index)
        self._verify_approvals(
            app_rows,
            plan_digests=plan_digests,
            plan_sessions=plan_sessions,
            approval_events=index.approvals,
        )
        for approval in app_rows:
            revision = index.approval_revisions.get(approval["event_seq"])
            if revision is not None:
                signed = parse_strict_json(approval["payload_json"]).get("revision")
                if type(signed) is not int or signed != revision:
                    raise ValueError("Approval revision does not match its verified predecessor")
        self._verify_critic_reviews(
            review_rows,
            critic_events=index.critic_reviews,
            invalidated_reviews=index.invalidated_reviews,
        )
        index.receipts = self._verify_runs(
            run_rows,
            plan_digests=plan_digests,
            plan_sessions=plan_sessions,
            plan_calibrations=plan_calibrations,
            run_events=index.runs,
        )
        artifact_sessions = self._verify_artifacts(
            artifact_rows,
            artifact_events=index.artifacts,
        )
        self._verify_artifact_lineage(
            lineage_rows,
            lineage_events=index.artifact_lineage,
            artifact_sessions=artifact_sessions,
        )
        self._verify_aims(aim_rows, aim_states=index.aims)
        self._verify_dependency_edges(edge_rows, edge_events=index.dependency_edges)
        return (True, len(rows), head_sha), index

    def add_private_identifiers(self, identifiers: list[str]) -> int:
        """Persist workspace private donor/sample identifiers across daemon restarts."""
        cleaned = sorted({str(x).strip() for x in identifiers if len(str(x).strip()) >= 2})
        if not cleaned:
            return 0
        now = utc_now_iso()
        with self.transaction() as conn:
            inserted: list[str] = []
            for ident in cleaned:
                cur = conn.execute(
                    "INSERT OR IGNORE INTO private_identifiers (identifier, recorded_at) "
                    "VALUES (?, ?)",
                    (ident, now),
                )
                if cur.rowcount > 0:
                    inserted.append(ident)
            if inserted:
                meta_row = conn.execute(
                    "SELECT workspace_mode FROM ledger_meta WHERE singleton = 1"
                ).fetchone()
                ws_mode = (
                    str(meta_row["workspace_mode"])
                    if meta_row is not None and meta_row["workspace_mode"] is not None
                    else None
                )
                payload: dict[str, Any] = {
                    "identifier_sha256s": sorted(
                        sha256_bytes(ident.encode("utf-8")) for ident in inserted
                    ),
                    "count": len(inserted),
                }
                if ws_mode is not None:
                    payload["workspace_mode"] = ws_mode
                self.append_event(
                    conn,
                    session_id="_workspace",
                    kind="private_identifier_recorded",
                    payload=payload,
                )
        return len(cleaned)

    def list_private_identifiers(self, *, limit: int = 5000) -> list[str]:
        """Return persisted workspace private identifiers for outbound diagnostic redaction."""
        with self.transaction() as conn:
            rows = conn.execute(
                "SELECT identifier FROM private_identifiers ORDER BY identifier ASC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [str(r["identifier"]) for r in rows]

    def create_session(
        self,
        *,
        session_id: str,
        title: str,
        workspace_mode: str,
    ) -> dict[str, Any]:
        """Create an investigation session with a default 'main' branch."""
        now = utc_now_iso()
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO sessions (session_id, title, workspace_mode, revision, "
                "created_at, updated_at) VALUES (?, ?, ?, 1, ?, ?)",
                (session_id, title, workspace_mode, now, now),
            )
            conn.execute(
                "INSERT INTO branches (branch_id, session_id, parent_branch_id, title, "
                "status, created_at) VALUES (?, ?, NULL, 'main', 'active', ?)",
                (f"{session_id}:main", session_id, now),
            )
            seq, head = self.append_event(
                conn,
                session_id=session_id,
                kind="session_created",
                payload={
                    "session_id": session_id,
                    "workspace_mode": workspace_mode,
                    "title": title,
                },
            )
        return {"session_id": session_id, "revision": 1, "event_seq": seq, "head_sha256": head}

    @contextmanager
    def _use_conn(self, conn: sqlite3.Connection | None = None) -> Iterator[sqlite3.Connection]:
        if conn is not None:
            yield conn
            return
        with self.transaction() as tx_conn:
            yield tx_conn

    @staticmethod
    def _resolve_run_dag_node_in_conn(
        conn: sqlite3.Connection, *, session_id: str, run_id: str
    ) -> str | None:
        ev_rows = conn.execute(
            "SELECT payload_json FROM events WHERE session_id = ? "
            "AND kind IN ('run_completed', 'run_failed', 'run_abstained', 'run_cancelled') "
            "ORDER BY seq DESC",
            (session_id,),
        ).fetchall()
        for er in ev_rows:
            parsed = parse_strict_json(str(er["payload_json"]))
            if isinstance(parsed, dict) and parsed.get("run_id") == run_id:
                cand = parsed.get("dag_node_sha256")
                if isinstance(cand, str) and DIGEST_RE.fullmatch(cand):
                    return cand
                return None
        return None

    def _load_branch_nodes(
        self, conn: sqlite3.Connection, session_id: str
    ) -> tuple[list[dict[str, Any]], dict[str, dict[str, Any]]]:
        brows = conn.execute(
            "SELECT branch_id, session_id, parent_branch_id, title, status, created_at "
            "FROM branches WHERE session_id = ? ORDER BY created_at ASC, branch_id ASC",
            (session_id,),
        ).fetchall()
        ev_rows = conn.execute(
            "SELECT seq, kind, payload_json, created_at FROM events "
            "WHERE session_id = ? "
            "AND kind IN ('session_created', 'branch_created', 'branch_retired') "
            "ORDER BY seq ASC",
            (session_id,),
        ).fetchall()
        session_created_seq = 0
        created_meta: dict[str, dict[str, Any]] = {}
        created_seq: dict[str, int] = {}
        retired_meta: dict[str, dict[str, Any]] = {}
        retired_seq: dict[str, int] = {}
        for er in ev_rows:
            kind = str(er["kind"])
            seq = int(er["seq"])
            if kind == "session_created":
                session_created_seq = seq
                continue
            parsed = parse_strict_json(str(er["payload_json"]))
            if not isinstance(parsed, dict) or not isinstance(parsed.get("branch_id"), str):
                continue
            bid = str(parsed["branch_id"])
            if kind == "branch_created":
                created_meta[bid] = parsed
                created_seq[bid] = seq
            else:
                retired_meta[bid] = {**parsed, "retired_at": str(er["created_at"])}
                retired_seq[bid] = seq

        ordered: list[dict[str, Any]] = []
        by_id: dict[str, dict[str, Any]] = {}
        children_map: dict[str, list[str]] = {}
        for br in brows:
            bid = str(br["branch_id"])
            parent_bid = str(br["parent_branch_id"]) if br["parent_branch_id"] is not None else None
            cmeta = created_meta.get(bid, {})
            rmeta = retired_meta.get(bid, {})
            cseq = created_seq.get(bid, session_created_seq if parent_bid is None else 0)
            entry: dict[str, Any] = {
                "branch_id": bid,
                "session_id": str(br["session_id"]),
                "parent_branch_id": parent_bid,
                "title": str(br["title"]),
                "status": str(br["status"]),
                "created_at": str(br["created_at"]),
                "created_seq": cseq,
                "retired_seq": retired_seq.get(bid),
                "fork_from_run_id": cmeta.get("fork_from_run_id"),
                "fork_from_dag_node": cmeta.get("fork_from_dag_node"),
                "reason": cmeta.get("reason") or "",
                "retired_reason": rmeta.get("reason") or None,
                "retired_at": rmeta.get("retired_at"),
                "superseded_by_branch_id": rmeta.get("superseded_by_branch_id"),
                "child_branch_ids": [],
                "depth": 0,
            }
            ordered.append(entry)
            by_id[bid] = entry
            if parent_bid is not None:
                children_map.setdefault(parent_bid, []).append(bid)
        for bid, kids in children_map.items():
            if bid in by_id:
                by_id[bid]["child_branch_ids"] = list(kids)

        depths: dict[str, int] = {}
        for bid in by_id:
            if bid in depths:
                continue
            trail: list[str] = []
            visiting: set[str] = set()
            cur: str | None = bid
            while cur is not None and cur not in depths:
                if cur in visiting:
                    raise ValueError(f"Cycle detected in branch tree at {cur!r}")
                node = by_id.get(cur)
                if node is None:
                    raise ValueError(
                        f"Branch tree references missing or cross-session parent {cur!r}"
                    )
                visiting.add(cur)
                trail.append(cur)
                cur = node["parent_branch_id"]
            base_depth = depths[cur] + 1 if cur is not None else 0
            for offset, node_id in enumerate(reversed(trail)):
                d = base_depth + offset
                depths[node_id] = d
                by_id[node_id]["depth"] = d
        return ordered, by_id

    def branch_tree(
        self, session_id: str, *, conn: sqlite3.Connection | None = None
    ) -> list[dict[str, Any]]:
        """Return the cycle-checked branch tree for a session with topology & seq metadata."""
        with self._use_conn(conn) as tx_conn:
            ordered, _ = self._load_branch_nodes(tx_conn, session_id)
        return ordered

    def branch_ancestry(
        self, session_id: str, branch_id: str, *, conn: sqlite3.Connection | None = None
    ) -> list[dict[str, Any]]:
        """Return the ordered branch ancestry [root, ..., branch_id] with cycle detection."""
        with self._use_conn(conn) as tx_conn:
            _, by_id = self._load_branch_nodes(tx_conn, session_id)
        if branch_id not in by_id:
            raise KeyError(f"Unknown branch_id {branch_id!r} in session {session_id!r}")
        chain: list[dict[str, Any]] = []
        seen: set[str] = set()
        cur: str | None = branch_id
        while cur is not None:
            if cur in seen:
                raise ValueError(f"Cycle detected in branch ancestry at {cur!r}")
            seen.add(cur)
            node = by_id.get(cur)
            if node is None:
                raise ValueError(
                    f"Branch ancestry references missing or cross-session parent {cur!r}"
                )
            chain.append(node)
            cur = node["parent_branch_id"]
        chain.reverse()
        return chain

    @staticmethod
    def _collect_run_and_plan_seqs(
        conn: sqlite3.Connection, session_id: str
    ) -> tuple[dict[str, str], dict[str, int | None]]:
        run_rows = conn.execute(
            "SELECT r.run_id, r.plan_id, p.branch_id "
            "FROM runs r JOIN plans p ON r.plan_id = p.plan_id "
            "WHERE r.session_id = ?",
            (session_id,),
        ).fetchall()
        ev_rows = conn.execute(
            "SELECT seq, kind, payload_json FROM events "
            "WHERE session_id = ? "
            "AND kind IN ('run_completed', 'run_failed', 'run_abstained', 'run_cancelled', "
            "'plan_frozen', 'plan_auto_recorded') "
            "ORDER BY seq ASC",
            (session_id,),
        ).fetchall()
        run_seq: dict[str, int] = {}
        plan_seq: dict[str, int] = {}
        for er in ev_rows:
            parsed = parse_strict_json(str(er["payload_json"]))
            if not isinstance(parsed, dict):
                continue
            seq = int(er["seq"])
            if str(er["kind"]) in _RUN_EVENT_KINDS:
                if isinstance(parsed.get("run_id"), str):
                    run_seq[str(parsed["run_id"])] = seq
            elif isinstance(parsed.get("plan_id"), str):
                plan_seq[str(parsed["plan_id"])] = seq
        run_branch: dict[str, str] = {}
        eff_seq: dict[str, int | None] = {}
        for rr in run_rows:
            rid = str(rr["run_id"])
            run_branch[rid] = str(rr["branch_id"])
            eff_seq[rid] = run_seq.get(rid, plan_seq.get(str(rr["plan_id"])))
        return run_branch, eff_seq

    @staticmethod
    def _compute_ancestor_cutoffs(
        ancestry: list[dict[str, Any]],
        run_branch: dict[str, str],
        eff_seq: dict[str, int | None],
    ) -> dict[str, int | None]:
        cutoff_by_branch: dict[str, int | None] = {str(b["branch_id"]): None for b in ancestry}
        for idx in range(1, len(ancestry)):
            child = ancestry[idx]
            fork_rid = child.get("fork_from_run_id")
            prefix_branches = {str(ancestry[j]["branch_id"]) for j in range(idx)}
            if isinstance(fork_rid, str) and fork_rid:
                f_branch = run_branch.get(fork_rid)
                f_seq = eff_seq.get(fork_rid)
                prev_limit = cutoff_by_branch.get(f_branch) if f_branch is not None else None
                if (
                    f_branch not in prefix_branches
                    or f_seq is None
                    or (prev_limit is not None and f_seq > prev_limit)
                ):
                    raise ValueError(
                        f"Branch {child['branch_id']!r} fork_from_run_id {fork_rid!r} "
                        "is not visible on its ancestor prefix"
                    )
                hop_cutoff = f_seq
            else:
                hop_cutoff = int(child["created_seq"]) - 1
            for j in range(idx):
                anc_bid = str(ancestry[j]["branch_id"])
                cur_limit = cutoff_by_branch[anc_bid]
                cutoff_by_branch[anc_bid] = (
                    hop_cutoff if cur_limit is None else min(cur_limit, hop_cutoff)
                )
        return cutoff_by_branch

    def branch_visible_run_ids(
        self,
        session_id: str,
        branch_id: str,
        *,
        up_to_run_id: str | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> set[str]:
        """Return run IDs causally visible on branch_id (respecting ancestor fork checkpoints)."""
        with self._use_conn(conn) as tx_conn:
            ancestry = self.branch_ancestry(session_id, branch_id, conn=tx_conn)
            run_branch, eff_seq = self._collect_run_and_plan_seqs(tx_conn, session_id)

        cutoff_by_branch = self._compute_ancestor_cutoffs(ancestry, run_branch, eff_seq)
        visible: set[str] = set()
        for rid, r_bid in run_branch.items():
            if r_bid not in cutoff_by_branch:
                continue
            limit = cutoff_by_branch[r_bid]
            r_seq = eff_seq.get(rid)
            if limit is None or (r_seq is not None and r_seq <= limit):
                visible.add(rid)

        if up_to_run_id is None:
            return visible
        if up_to_run_id not in visible:
            raise ValueError(f"Run {up_to_run_id!r} is not visible on branch {branch_id!r}")
        up_seq = eff_seq.get(up_to_run_id)
        if up_seq is None:
            return {up_to_run_id}
        return {rid for rid in visible if (s := eff_seq.get(rid)) is not None and s <= up_seq}

    @staticmethod
    def _declares_output(receipt: dict[str, Any], aid: str, digest: str) -> bool:
        """Runtime results bind named outputs or the full harvested file inventory."""
        if "recorded_at" not in receipt and "result_sha256" not in receipt:
            # Inline receipts use only the independently chained compute edge.
            return True
        for key in (
            "table",
            "lodo_table",
            "summary_table",
            "rank_sensitivity_table",
            "transformed_dataset",
            "transform_summary_table",
            "pseudobulk_counts",
            "pseudobulk_metadata",
            "cell_counts_table",
            "fold_1_table",
            "fold_2_table",
        ):
            if receipt.get(f"{key}_id") == aid:
                return bool(receipt.get(f"{key}_sha256", digest) == digest)
        return any(
            isinstance(item, dict)
            and item.get("artifact_id") == aid
            and item.get("sha256") == digest
            for item in receipt.get("harvested_outputs", ())
        )

    def _current_producers(
        self, conn: sqlite3.Connection, session_id: str, producers: set[tuple[str, str, str]]
    ) -> bool:
        """A branch checkpoint cannot confer current authority on an old output."""
        index = self._producer_index(conn)
        for rid, aid, digest in producers:
            receipt = index.receipts.get(rid)
            if (
                receipt is None
                or receipt.get("session_id") != session_id
                or receipt.get("status") != "completed"
                or receipt.get("retirement_policy") != RETIREMENT_POLICY
                or receipt.get("evidence_tier") != "L1"
                or (session_id, "run", rid, "artifact", aid, "compute")
                not in index.dependency_edges
                or not self._declares_output(receipt, aid, digest)
            ):
                return False
        return True

    def is_artifact_visible_on_branch(
        self,
        session_id: str,
        branch_id: str,
        artifact_id: str,
        *,
        up_to_run_id: str | None = None,
        allow_explicit_checkpoints: bool = True,
        conn: sqlite3.Connection | None = None,
    ) -> bool:
        """Return True iff artifact_id and all lineage parents are visible on branch_id."""
        with self._use_conn(conn) as tx_conn:
            ancestry = self.branch_ancestry(session_id, branch_id, conn=tx_conn)
            anc_ids = {str(b["branch_id"]) for b in ancestry}
            visible_runs = self.branch_visible_run_ids(
                session_id, branch_id, up_to_run_id=up_to_run_id, conn=tx_conn
            )
            queue: list[str] = [artifact_id]
            visited: set[str] = set()
            producers: set[tuple[str, str, str]] = set()
            while queue:
                cur_aid = queue.pop(0)
                if cur_aid in visited:
                    continue
                visited.add(cur_aid)
                arow = tx_conn.execute(
                    "SELECT source_lane, metadata_json, sha256 FROM artifacts "
                    "WHERE session_id = ? AND artifact_id = ?",
                    (session_id, cur_aid),
                ).fetchone()
                if arow is None:
                    return False
                prod_rows = tx_conn.execute(
                    "SELECT source_id FROM dependency_edges "
                    "WHERE session_id = ? AND source_kind = 'run' "
                    "AND target_kind = 'artifact' AND target_id = ?",
                    (session_id, cur_aid),
                ).fetchall()
                producing_runs = [str(r["source_id"]) for r in prod_rows]
                meta_run_id: str | None = None
                meta_branch_id: str | None = None
                parsed_meta = parse_strict_json(str(arow["metadata_json"]))
                if isinstance(parsed_meta, dict):
                    raw_rid = parsed_meta.get("run_id")
                    raw_bid = parsed_meta.get("branch_id")
                    if isinstance(raw_rid, str) and raw_rid:
                        meta_run_id = raw_rid
                    if isinstance(raw_bid, str) and raw_bid:
                        meta_branch_id = raw_bid
                has_explicit_cp = False
                if allow_explicit_checkpoints:
                    cp_rows = tx_conn.execute(
                        "SELECT target_id FROM dependency_edges "
                        "WHERE session_id = ? AND source_kind = 'artifact' "
                        "AND source_id = ? AND target_kind = 'branch'",
                        (session_id, cur_aid),
                    ).fetchall()
                    has_explicit_cp = any(str(r["target_id"]) in anc_ids for r in cp_rows)

                if producing_runs:
                    if meta_run_id and meta_run_id not in producing_runs:
                        return False
                    producers.update((rid, cur_aid, arow["sha256"]) for rid in producing_runs)
                    runs_ok = all(r in visible_runs for r in producing_runs) and (
                        meta_branch_id is None or meta_branch_id in anc_ids
                    )
                    node_ok = runs_ok or (has_explicit_cp and up_to_run_id is None)
                else:
                    # Neither metadata nor a checkpoint proves production.
                    node_ok = (
                        not meta_run_id
                        and str(arow["source_lane"]) == "intake"
                        and (has_explicit_cp or meta_branch_id is None or meta_branch_id in anc_ids)
                    )
                if not node_ok:
                    return False
                parent_rows = tx_conn.execute(
                    "SELECT parent_artifact_id FROM artifact_lineage WHERE child_artifact_id = ?",
                    (cur_aid,),
                ).fetchall()
                for pr in parent_rows:
                    pid = str(pr["parent_artifact_id"])
                    if pid not in visited:
                        queue.append(pid)
            if producers:
                return self._current_producers(tx_conn, session_id, producers)
        return True

    def _validate_and_resolve_branch_fork(
        self,
        conn: sqlite3.Connection,
        *,
        session_id: str,
        parent_branch_id: str | None,
        fork_from_run_id: str | None,
        fork_from_dag_node: str | None,
    ) -> str | None:
        if parent_branch_id is not None:
            prow = conn.execute(
                "SELECT 1 FROM branches WHERE session_id = ? AND branch_id = ?",
                (session_id, parent_branch_id),
            ).fetchone()
            if prow is None:
                raise KeyError(
                    f"Unknown parent_branch_id {parent_branch_id!r} in session {session_id!r}"
                )
        if fork_from_run_id is not None:
            if parent_branch_id is None:
                raise ValueError("fork_from_run_id requires parent_branch_id")
            rrow = conn.execute(
                "SELECT 1 FROM runs WHERE session_id = ? AND run_id = ?",
                (session_id, fork_from_run_id),
            ).fetchone()
            if rrow is None:
                raise KeyError(
                    f"Unknown fork_from_run_id {fork_from_run_id!r} in session {session_id!r}"
                )
            if fork_from_run_id not in self.branch_visible_run_ids(
                session_id, parent_branch_id, conn=conn
            ):
                raise ValueError(
                    f"fork_from_run_id {fork_from_run_id!r} is not in ancestry of "
                    f"parent_branch_id {parent_branch_id!r}"
                )
        if fork_from_dag_node is not None:
            if not DIGEST_RE.fullmatch(fork_from_dag_node):
                raise ValueError(f"Invalid fork_from_dag_node digest: {fork_from_dag_node!r}")
            return fork_from_dag_node
        if fork_from_run_id is not None:
            return self._resolve_run_dag_node_in_conn(
                conn, session_id=session_id, run_id=fork_from_run_id
            )
        return None

    def create_branch(
        self,
        *,
        session_id: str,
        branch_id: str,
        title: str,
        parent_branch_id: str | None = None,
        fork_from_run_id: str | None = None,
        fork_from_dag_node: str | None = None,
        reason: str = "",
        conn: sqlite3.Connection | None = None,
    ) -> dict[str, Any]:
        """Create a new active branch chained to an existing session and optional parent branch."""
        if not SAFE_BRANCH_ID_RE.fullmatch(branch_id):
            raise PermissionError(f"Invalid branch_id format: {branch_id!r}")
        if conn is not None and not conn.in_transaction:
            raise RuntimeError("create_branch with explicit conn requires an active transaction")
        clean_title = title.strip() or branch_id
        now = utc_now_iso()
        with self._use_conn(conn) as tx_conn:
            srow = tx_conn.execute(
                "SELECT 1 FROM sessions WHERE session_id = ? AND session_id != '_workspace'",
                (session_id,),
            ).fetchone()
            if srow is None:
                raise KeyError(f"Unknown session_id: {session_id}")
            self.require_current_ancestry(tx_conn)
            resolved_dag_node = self._validate_and_resolve_branch_fork(
                tx_conn,
                session_id=session_id,
                parent_branch_id=parent_branch_id,
                fork_from_run_id=fork_from_run_id,
                fork_from_dag_node=fork_from_dag_node,
            )
            tx_conn.execute(
                "INSERT INTO branches (branch_id, session_id, parent_branch_id, title, "
                "status, created_at) VALUES (?, ?, ?, ?, 'active', ?)",
                (branch_id, session_id, parent_branch_id, clean_title, now),
            )
            ev_payload: dict[str, Any] = {
                "branch_id": branch_id,
                "parent_branch_id": parent_branch_id,
                "title": clean_title,
            }
            if fork_from_run_id:
                ev_payload["fork_from_run_id"] = fork_from_run_id
            if resolved_dag_node:
                ev_payload["fork_from_dag_node"] = resolved_dag_node
            if reason:
                ev_payload["reason"] = reason
            seq, head = self.append_event(
                tx_conn,
                session_id=session_id,
                kind="branch_created",
                payload=ev_payload,
            )
        return {
            "branch_id": branch_id,
            "session_id": session_id,
            "parent_branch_id": parent_branch_id,
            "title": clean_title,
            "status": "active",
            "fork_from_run_id": fork_from_run_id,
            "fork_from_dag_node": resolved_dag_node,
            "reason": reason,
            "created_at": now,
            "event_seq": seq,
            "head_sha256": head,
        }

    def retire_branch(
        self,
        *,
        session_id: str,
        branch_id: str,
        reason: str = "",
        superseded_by_branch_id: str | None = None,
        conn: sqlite3.Connection | None = None,
    ) -> dict[str, Any]:
        """Monotonically retire an active branch while keeping all custody history intact."""
        if conn is not None and not conn.in_transaction:
            raise RuntimeError("retire_branch with explicit conn requires an active transaction")
        with self._use_conn(conn) as tx_conn:
            brow = tx_conn.execute(
                "SELECT branch_id, parent_branch_id, title, status, created_at "
                "FROM branches WHERE session_id = ? AND branch_id = ?",
                (session_id, branch_id),
            ).fetchone()
            if brow is None:
                raise KeyError(f"Unknown branch_id {branch_id!r} in session {session_id!r}")
            if str(brow["status"]) != "active":
                raise ValueError(f"Branch {branch_id!r} is already retired")
            if superseded_by_branch_id is not None:
                if superseded_by_branch_id == branch_id:
                    raise ValueError(f"Branch {branch_id!r} cannot supersede itself")
                srow = tx_conn.execute(
                    "SELECT status FROM branches WHERE session_id = ? AND branch_id = ?",
                    (session_id, superseded_by_branch_id),
                ).fetchone()
                if srow is None:
                    raise ValueError(
                        f"Unknown superseded_by_branch_id {superseded_by_branch_id!r} "
                        f"in session {session_id!r}"
                    )
                if str(srow["status"]) != "active":
                    raise ValueError(
                        f"superseded_by_branch_id {superseded_by_branch_id!r} is not active"
                    )
            tx_conn.execute(
                "UPDATE branches SET status = 'retired' "
                "WHERE session_id = ? AND branch_id = ? AND status = 'active'",
                (session_id, branch_id),
            )
            ev_payload: dict[str, Any] = {"branch_id": branch_id}
            if reason:
                ev_payload["reason"] = reason
            if superseded_by_branch_id:
                ev_payload["superseded_by_branch_id"] = superseded_by_branch_id
            seq, head = self.append_event(
                tx_conn,
                session_id=session_id,
                kind="branch_retired",
                payload=ev_payload,
            )
        return {
            "branch_id": branch_id,
            "session_id": session_id,
            "parent_branch_id": brow["parent_branch_id"],
            "title": str(brow["title"]),
            "status": "retired",
            "reason": reason,
            "superseded_by_branch_id": superseded_by_branch_id,
            "event_seq": seq,
            "head_sha256": head,
        }

    def list_branches(self, session_id: str) -> list[dict[str, Any]]:
        """List all branches in a session with chained fork/retirement metadata."""
        with self.transaction() as conn:
            brows = conn.execute(
                "SELECT branch_id, session_id, parent_branch_id, title, status, created_at "
                "FROM branches WHERE session_id = ? ORDER BY created_at ASC, branch_id ASC",
                (session_id,),
            ).fetchall()
            ev_rows = conn.execute(
                "SELECT kind, payload_json, created_at FROM events "
                "WHERE session_id = ? AND kind IN ('branch_created', 'branch_retired') "
                "ORDER BY seq ASC",
                (session_id,),
            ).fetchall()
        created_meta: dict[str, dict[str, Any]] = {}
        retired_meta: dict[str, dict[str, Any]] = {}
        for er in ev_rows:
            parsed = parse_strict_json(str(er["payload_json"]))
            if not isinstance(parsed, dict) or not isinstance(parsed.get("branch_id"), str):
                continue
            bid = str(parsed["branch_id"])
            if str(er["kind"]) == "branch_created":
                created_meta[bid] = parsed
            else:
                retired_meta[bid] = {**parsed, "retired_at": str(er["created_at"])}
        out: list[dict[str, Any]] = []
        for br in brows:
            bid = str(br["branch_id"])
            cmeta = created_meta.get(bid, {})
            rmeta = retired_meta.get(bid, {})
            out.append(
                {
                    "branch_id": bid,
                    "session_id": str(br["session_id"]),
                    "parent_branch_id": br["parent_branch_id"],
                    "title": str(br["title"]),
                    "status": str(br["status"]),
                    "created_at": str(br["created_at"]),
                    "fork_from_run_id": cmeta.get("fork_from_run_id"),
                    "fork_from_dag_node": cmeta.get("fork_from_dag_node"),
                    "reason": cmeta.get("reason") or "",
                    "retired_reason": rmeta.get("reason") or None,
                    "retired_at": rmeta.get("retired_at"),
                    "superseded_by_branch_id": rmeta.get("superseded_by_branch_id"),
                }
            )
        return out

    def list_artifact_lineage(self, session_id: str) -> list[dict[str, Any]]:
        """List all recorded child<-parent artifact lineage edges within a session."""
        with self.transaction() as conn:
            rows = conn.execute(
                "SELECT l.child_artifact_id, l.parent_artifact_id, l.relation, "
                "c.measurement_class AS child_measurement_class, "
                "c.count_1_verified AS child_count_1_verified, "
                "p.measurement_class AS parent_measurement_class, "
                "p.count_1_verified AS parent_count_1_verified "
                "FROM artifact_lineage l "
                "JOIN artifacts c ON l.child_artifact_id = c.artifact_id "
                "JOIN artifacts p ON l.parent_artifact_id = p.artifact_id "
                "WHERE c.session_id = ? "
                "ORDER BY c.created_at ASC, l.child_artifact_id ASC, l.parent_artifact_id ASC",
                (session_id,),
            ).fetchall()
        return [
            {
                "child_artifact_id": str(r["child_artifact_id"]),
                "parent_artifact_id": str(r["parent_artifact_id"]),
                "relation": str(r["relation"]),
                "child_measurement_class": str(r["child_measurement_class"]),
                "child_count_1_verified": bool(int(r["child_count_1_verified"])),
                "parent_measurement_class": str(r["parent_measurement_class"]),
                "parent_count_1_verified": bool(int(r["parent_count_1_verified"])),
            }
            for r in rows
        ]

    def list_dependency_edges(self, session_id: str) -> list[dict[str, Any]]:
        """List all recorded compute and claim dependency edges within a session."""
        with self.transaction() as conn:
            rows = conn.execute(
                "SELECT source_kind, source_id, target_kind, target_id, edge_use "
                "FROM dependency_edges WHERE session_id = ? "
                "ORDER BY source_kind, source_id, target_kind, target_id, edge_use",
                (session_id,),
            ).fetchall()
        return [
            {
                "source_kind": str(r["source_kind"]),
                "source_id": str(r["source_id"]),
                "target_kind": str(r["target_kind"]),
                "target_id": str(r["target_id"]),
                "edge_use": str(r["edge_use"]),
            }
            for r in rows
        ]

    def bump_revision(self, conn: sqlite3.Connection, session_id: str) -> int:
        """Increment and return the session revision inside an active transaction."""
        conn.execute(
            "UPDATE sessions SET revision = revision + 1, updated_at = ? WHERE session_id = ?",
            (utc_now_iso(), session_id),
        )
        row = conn.execute(
            "SELECT revision FROM sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
        if row is None:
            raise KeyError(f"Unknown session {session_id}")
        return int(row["revision"])

    @contextmanager
    def curated_output_attempt(self, run_id: str) -> Iterator[None]:
        """Bind even registrations whose handler later fails or whose receipt is rejected."""
        token = _OUTPUT_ATTEMPT.set((self.db_path, run_id))
        try:
            yield
        finally:
            _OUTPUT_ATTEMPT.reset(token)

    @staticmethod
    def _file_identity(path: Path, info: os.stat_result) -> _OutputIdentity:
        inode = [info.st_dev, info.st_ino]
        return _OutputIdentity(
            exact=sha256_json([*inode, output_birth_ns(path, info)]),
            inode=sha256_json(inode),
            unknown_birth=sha256_json([*inode, None]),
        )

    def _output_workspace(self) -> Path:
        root = self.db_path.parent
        return root.parent if root.name == ".devharness-daemon" else root

    def require_no_unpublished_input(
        self, reference: str, *, conn: sqlite3.Connection | None = None
    ) -> None:
        """Check physical output ownership in addition to ID, branch and digest checks."""
        ref = reference.strip()
        if not ref or "\x00" in ref:
            return
        with self._use_conn(conn) as tx:
            row = tx.execute(
                "SELECT relative_path FROM artifacts WHERE artifact_id=?", (ref,)
            ).fetchone()
            root = self._output_workspace()
            path = (root / (row[0] if row else ref)).resolve()
            if not path.is_relative_to(root):
                return
            try:
                info = path.stat()
            except (FileNotFoundError, NotADirectoryError):
                # Preserve the caller's ordinary missing-input diagnostics.
                return
            identity = self._file_identity(path, info)
            relative = path.relative_to(root).as_posix()
            for owner in tx.execute(
                "SELECT * FROM (SELECT artifact_id,session_id,relative_path,sha256,metadata_json, "
                f"{_OUTPUT_ALIAS} AS alias_match FROM artifacts "
                "WHERE json_extract(metadata_json,'$._output_attempt') IS NOT NULL) "
                "WHERE relative_path=? OR alias_match",
                (*identity.bindings(), relative),
            ):
                meta = parse_strict_json(owner["metadata_json"])
                if (
                    owner["relative_path"] != relative
                    or (row is not None and owner["artifact_id"] != ref)
                    or not stat.S_ISREG(info.st_mode)
                    or info.st_nlink != 1
                    or (
                        meta.get("_output_file") != identity.exact
                        and (owner["alias_match"] or sha256_file(path) != owner["sha256"])
                    )
                ):
                    raise PermissionError("Unpublished run output cannot be reused")
                producer = (meta["_output_attempt"], owner["artifact_id"], owner["sha256"])
                if not self._current_producers(tx, owner["session_id"], {producer}):
                    raise PermissionError("Derived output lacks a matching committed L1 producer")

    def _output_file(self, relative_path: str) -> tuple[str, _OutputIdentity]:
        root = self._output_workspace()
        path = (root / relative_path).resolve(strict=True)
        if not path.is_relative_to(root):
            raise PermissionError("Curated output escapes workspace")
        info = path.stat()
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise PermissionError("Curated output requires an independent regular file")
        return path.relative_to(root).as_posix(), self._file_identity(path, info)

    def _bind_curated_output(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        relative_path: str,
        digest: str,
        metadata: dict[str, Any],
    ) -> dict[str, Any]:
        path, identity = self._output_file(relative_path)
        # Include all sessions, including orphan registrations with no run row. A digest
        # narrows the search for renamed files but is never evidence of aliasing by itself.
        if conn.execute(
            "SELECT 1 FROM artifacts WHERE relative_path=? OR "
            f"(sha256=? AND {_OUTPUT_ALIAS}) LIMIT 1",
            (path, digest, *identity.bindings()),
        ).fetchone():
            raise PermissionError("Curated output aliases an earlier registration")
        bound = metadata | {
            "_output_attempt": run_id,
            "_output_file": identity.exact,
            "_output_inode": identity.inode,
        }
        bound.setdefault("run_id", run_id)
        return bound

    def check_curated_outputs(
        self,
        conn: sqlite3.Connection,
        run_id: str,
        artifact_ids: tuple[str, ...],
        *,
        published: bool = False,
    ) -> tuple[str, ...]:
        """Only this handler's files may acquire its compute edges."""
        registered = []
        for aid in artifact_ids:
            row = conn.execute(
                "SELECT relative_path,metadata_json,sha256 FROM artifacts WHERE artifact_id=?",
                (aid,),
            ).fetchone()
            if row is None:
                # A receipt-only declaration must never bind a future registration.
                continue
            meta = parse_strict_json(row["metadata_json"])
            attempt = meta.get("_output_attempt")
            if attempt is not None or _OUTPUT_ATTEMPT.get() is not None:
                if attempt != run_id:
                    raise PermissionError("Curated output belongs to another attempt")
                path, identity = self._output_file(row["relative_path"])
                if identity.exact != meta.get("_output_file"):
                    # Historical custody allows byte-for-byte restoration at the committed
                    # path, never substitution with another attempt's file.
                    if (
                        not published
                        or conn.execute(
                            f"SELECT 1 FROM artifacts WHERE {_OUTPUT_ALIAS} LIMIT 1",
                            identity.bindings(),
                        ).fetchone()
                        or sha256_file(self._output_workspace() / path) != row["sha256"]
                    ):
                        raise PermissionError("Curated output changed after registration")
            registered.append(aid)
        return tuple(registered)

    def register_artifact(
        self,
        *,
        artifact_id: str,
        session_id: str,
        relative_path: str,
        sha256: str,
        fmt: str,
        measurement_class: str,
        count_1_verified: bool,
        tainted_noncount: bool,
        privacy_class: str,
        source_lane: str,
        metadata: dict[str, Any],
        parents: tuple[tuple[str, str], ...] = (),
    ) -> dict[str, Any]:
        """Register an artifact and enforce sticky ancestry tainting."""
        if not SAFE_ARTIFACT_ID_RE.fullmatch(artifact_id):
            raise PermissionError(f"Invalid artifact_id format: {artifact_id!r}")
        now = utc_now_iso()
        with self.transaction() as conn:
            sticky_count = bool(count_1_verified) and not bool(tainted_noncount)
            sticky_taint = bool(tainted_noncount)
            sticky_privacy = privacy_class
            if source_lane == "tier2_exploratory" and measurement_class != "derived_result":
                sticky_count = False
                sticky_taint = True
            for parent_id, _relation in parents:
                prow = conn.execute(
                    "SELECT session_id FROM artifacts WHERE artifact_id = ?",
                    (parent_id,),
                ).fetchone()
                if prow is None:
                    raise KeyError(f"Unknown artifact {parent_id}")
                if str(prow["session_id"]) != session_id:
                    raise ValueError(
                        f"Cross-session artifact lineage forbidden: parent {parent_id!r} "
                        f"belongs to session {prow['session_id']!r}, expected {session_id!r}"
                    )
                anc = self.ancestry_status(conn, parent_id)
                if not anc["count_1_verified"] or anc["tainted_noncount"]:
                    sticky_count = False
                    sticky_taint = True
                if anc["privacy_class"] == "private":
                    sticky_privacy = "private"
            if measurement_class in (
                "continuous_normalized",
                "ambient_adjusted_counts",
                "derived_result",
                "metadata_only",
                "plot_spec",
            ):
                sticky_count = False
                if measurement_class in ("continuous_normalized", "ambient_adjusted_counts"):
                    sticky_taint = True
            attempt = _OUTPUT_ATTEMPT.get()
            if attempt and attempt[0] == self.db_path:
                metadata = self._bind_curated_output(
                    conn, attempt[1], relative_path, sha256, metadata
                )
            metadata_str = canonical_json_str(metadata)
            metadata_sha = sha256_bytes(metadata_str.encode("utf-8"))
            conn.execute(
                "INSERT INTO artifacts (artifact_id, session_id, relative_path, sha256, format, "
                "measurement_class, count_1_verified, tainted_noncount, privacy_class, "
                "source_lane, metadata_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    artifact_id,
                    session_id,
                    relative_path,
                    sha256,
                    fmt,
                    measurement_class,
                    int(sticky_count),
                    int(sticky_taint),
                    sticky_privacy,
                    source_lane,
                    metadata_str,
                    now,
                ),
            )
            for parent_id, relation in parents:
                conn.execute(
                    "INSERT INTO artifact_lineage (child_artifact_id, parent_artifact_id, "
                    "relation) VALUES (?, ?, ?)",
                    (artifact_id, parent_id, relation),
                )
            rev = self.bump_revision(conn, session_id)
            self.append_event(
                conn,
                session_id=session_id,
                kind="artifact_registered",
                payload={
                    "artifact_id": artifact_id,
                    "session_id": session_id,
                    "relative_path": relative_path,
                    "sha256": sha256,
                    "format": fmt,
                    "measurement_class": measurement_class,
                    "count_1_verified": sticky_count,
                    "tainted_noncount": sticky_taint,
                    "privacy_class": sticky_privacy,
                    "source_lane": source_lane,
                    "metadata_sha256": metadata_sha,
                },
            )
            for parent_id, relation in parents:
                self.append_event(
                    conn,
                    session_id=session_id,
                    kind="artifact_lineage_recorded",
                    payload={
                        "child_artifact_id": artifact_id,
                        "parent_artifact_id": parent_id,
                        "relation": relation,
                    },
                )
        return {
            "artifact_id": artifact_id,
            "revision": rev,
            "count_1_verified": sticky_count,
            "tainted_noncount": sticky_taint,
            "privacy_class": sticky_privacy,
        }

    def ancestry_status(self, conn: sqlite3.Connection, artifact_id: str) -> dict[str, Any]:
        """Walk the entire recursive lineage DAG for an artifact."""
        rows = conn.execute(
            """
            WITH RECURSIVE anc(id) AS (
                SELECT ?
                UNION
                SELECT l.parent_artifact_id
                FROM artifact_lineage l JOIN anc ON l.child_artifact_id = anc.id
            )
            SELECT a.artifact_id, a.count_1_verified, a.tainted_noncount, a.privacy_class,
                   a.measurement_class, a.source_lane
            FROM artifacts a JOIN anc ON a.artifact_id = anc.id
            """,
            (artifact_id,),
        ).fetchall()
        if not rows:
            raise KeyError(f"Unknown artifact {artifact_id}")
        count_ok = all(
            bool(r["count_1_verified"]) and not bool(r["tainted_noncount"]) for r in rows
        )
        tainted = any(bool(r["tainted_noncount"]) for r in rows)
        priv = "private" if any(r["privacy_class"] == "private" for r in rows) else "public"
        return {
            "artifact_id": artifact_id,
            "ancestor_count": len(rows),
            "count_1_verified": count_ok,
            "tainted_noncount": tainted,
            "privacy_class": priv,
            "ancestors": [dict(r) for r in rows],
        }
