"""Content-addressed input fingerprinting and active-branch Tier 1 cache-resume."""

from __future__ import annotations

import hashlib
import os
import re
import sqlite3
import stat
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

from devharness.bio.kernels.registry import get_kernel
from devharness.bio.snapshot import collect_bio_source_snapshot
from devharness.custody.canonical import (
    DIGEST_RE,
    MAX_JSON_BYTES,
    Digest,
    FrozenContract,
    NonemptyText,
    parse_strict_json,
    sha256_json,
)
from devharness.custody.dag import ExecutionDAG
from devharness.custody.failure_memory import collect_invalidated_compute_ids
from devharness.custody.fs import DIR_FLAGS
from devharness.custody.ledger import CustodyLedger
from devharness.custody.v2_scope import RETIREMENT_POLICY, require_l1_scope

ARTIFACT_BINDING_PARAM_KEYS: frozenset[str] = frozenset(
    {
        "expression",
        "expressions",
        "metadata",
        "effective_lengths",
        "table_id",
        "counts_table",
        "study_tables",
        "study_table_ids",
    }
)
STOCHASTIC_KERNELS: frozenset[str] = frozenset({"scrna_nb_countsplit"})
TIER1_OUTPUT_ID_SHA_PAIRS: tuple[tuple[str, str | None], ...] = (
    ("table_id", "table_sha256"),
    ("lodo_table_id", "lodo_table_sha256"),
    ("summary_table_id", None),
    ("rank_sensitivity_table_id", "rank_sensitivity_table_sha256"),
    ("transformed_dataset_id", "transformed_dataset_sha256"),
    ("transform_summary_table_id", "transform_summary_table_sha256"),
    ("pseudobulk_counts_id", "pseudobulk_counts_sha256"),
    ("pseudobulk_metadata_id", "pseudobulk_metadata_sha256"),
    ("cell_counts_table_id", "cell_counts_table_sha256"),
    ("fold_1_table_id", "fold_1_table_sha256"),
    ("fold_2_table_id", "fold_2_table_sha256"),
)

_SAFE_ARTIFACT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_MANAGED_STATE_NAMES_FOLDED: frozenset[str] = frozenset(
    {".devharness-daemon", ".devharness-trust", ".devharness-policy.json"}
)
_ALLOWED_MANAGED_SUBDIRS: frozenset[str] = frozenset({"outputs", "tier2_outputs"})
_HASH_CHUNK_BYTES = 1024 * 1024
_MAX_CACHE_ORIGIN_HOPS = 16


class InputFingerprintResolution(FrozenContract):
    """Result of resolving execution artifact/file inputs and canonical parameters."""

    resolved: bool
    canonical_parameters: dict[str, Any] = {}
    resolved_input_sha256s: dict[str, str | list[str]] = {}
    resolved_artifact_ids: tuple[str, ...] = ()
    unresolved_refs: tuple[str, ...] = ()


class CacheHitRecord(FrozenContract):
    """Verified Tier 1 cache-hit source metadata and full DAG payload."""

    cache_key_sha256: Digest
    source_run_id: NonemptyText
    source_branch_id: NonemptyText
    source_dag_node_sha256: Digest
    result_sha256: Digest
    calibration_status: Literal["uncalibrated_L1", "operator_acknowledged_L1"]
    payload: dict[str, Any]
    verified_output_artifact_ids: tuple[str, ...] = ()


def _hash_regular_file_verified(path: Path) -> str:
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError as exc:
        raise PermissionError(
            f"Cannot open regular file without symlink traversal: {path}"
        ) from exc
    opened = False
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise PermissionError(f"Expected regular file, got mode {st.st_mode}: {path}")
        digest = hashlib.sha256()
        with os.fdopen(fd, "rb") as stream:
            opened = True
            while chunk := stream.read(_HASH_CHUNK_BYTES):
                digest.update(chunk)
        return digest.hexdigest()
    finally:
        if not opened:
            os.close(fd)


def _hash_directory_tree_verified(directory: Path) -> str:
    try:
        dir_fd = os.open(directory, DIR_FLAGS)
    except OSError as exc:
        raise PermissionError(f"Directory store must not be a symlink: {directory}") from exc
    try:
        st = os.fstat(dir_fd)
        if not stat.S_ISDIR(st.st_mode):
            raise PermissionError(f"Expected directory store: {directory}")
    finally:
        os.close(dir_fd)

    entries: list[tuple[str, Path]] = []
    for root_str, dirnames, filenames in os.walk(directory, followlinks=False):
        root_path = Path(root_str)
        for dname in dirnames:
            dpath = root_path / dname
            if dpath.is_symlink():
                raise PermissionError(f"Symlink disallowed inside directory store: {dpath}")
        for fname in filenames:
            fpath = root_path / fname
            if fpath.is_symlink():
                raise PermissionError(f"Symlink disallowed inside directory store: {fpath}")
            entries.append((fpath.relative_to(directory).as_posix(), fpath))

    entries.sort(key=lambda item: item[0])
    digest = hashlib.sha256()
    digest.update(b"devharness.dirtree.v1\0")
    for rel_posix, fpath in entries:
        digest.update(rel_posix.encode("utf-8"))
        digest.update(b"\0")
        digest.update(_hash_regular_file_verified(fpath).encode("ascii"))
        digest.update(b"\0")
    return digest.hexdigest()


def hash_workspace_path_verified(path: Path) -> str:
    """Compute verified SHA-256 for a regular file or symlink-free directory store (.zarr/.mtx)."""
    if path.is_symlink():
        raise PermissionError(f"Symlink path disallowed: {path}")
    if path.is_dir():
        return _hash_directory_tree_verified(path)
    return _hash_regular_file_verified(path)


def _is_allowed_managed_rel(rel: Path, session_id: str | None) -> bool:
    parts = rel.parts
    if not parts or parts[0] != ".devharness-daemon":
        return False
    if any(part.casefold() in _MANAGED_STATE_NAMES_FOLDED for part in parts[1:]):
        return False
    if len(parts) >= 3 and parts[1] in _ALLOWED_MANAGED_SUBDIRS:
        return True
    return bool(
        session_id is not None
        and len(parts) >= 4
        and parts[1] == "studio_uploads"
        and parts[2] == session_id
    )


def _check_no_symlinks_under(base: Path, parts: tuple[str, ...]) -> None:
    probe = base
    for part in parts:
        if part in ("", "."):
            continue
        probe = probe / part
        if probe.is_symlink():
            raise PermissionError(f"Symlink path component disallowed: {probe}")


def _resolve_safe_workspace_path(workspace: Path, raw_ref: str, *, session_id: str | None) -> Path:
    if not raw_ref or not raw_ref.strip() or "\x00" in raw_ref:
        raise PermissionError("Empty or invalid path reference")
    ws_root = workspace.resolve()
    raw = Path(raw_ref)
    if ".." in raw.parts:
        raise PermissionError("Parent traversal ('..') disallowed in path reference")
    if not raw.is_absolute():
        _check_no_symlinks_under(ws_root, raw.parts)
        candidate = ws_root / raw
    else:
        candidate = raw
        if raw.is_relative_to(ws_root):
            _check_no_symlinks_under(ws_root, raw.relative_to(ws_root).parts)
        else:
            if not raw.resolve().is_relative_to(ws_root):
                raise PermissionError("Path reference escapes workspace")
            cur = raw
            while cur != cur.parent and cur.resolve() != ws_root:
                if cur.is_symlink():
                    raise PermissionError("Symlink path component disallowed")
                cur = cur.parent
    resolved = candidate.resolve()
    if not resolved.is_relative_to(ws_root):
        raise PermissionError("Path reference escapes workspace")
    rel = resolved.relative_to(ws_root)
    _check_no_symlinks_under(ws_root, rel.parts)
    if any(
        part.casefold() in _MANAGED_STATE_NAMES_FOLDED for part in rel.parts
    ) and not _is_allowed_managed_rel(rel, session_id):
        raise PermissionError("Managed custody state path disallowed")
    return resolved


def _normalize_param_value(val: Any) -> Any:
    if isinstance(val, tuple):
        return [_normalize_param_value(item) for item in val]
    if isinstance(val, list):
        return [_normalize_param_value(item) for item in val]
    if isinstance(val, dict):
        return {str(k): _normalize_param_value(v) for k, v in val.items()}
    return val


def _resolve_artifact_row_hash(
    *,
    workspace: Path,
    ledger: CustodyLedger,
    conn: sqlite3.Connection,
    session_id: str,
    branch_id: str,
    artifact_id: str,
) -> str | None:
    if not _SAFE_ARTIFACT_ID_RE.fullmatch(artifact_id):
        return None
    if not ledger.is_artifact_visible_on_branch(session_id, branch_id, artifact_id, conn=conn):
        return None
    row = conn.execute(
        "SELECT relative_path, sha256 FROM artifacts WHERE session_id = ? AND artifact_id = ?",
        (session_id, artifact_id),
    ).fetchone()
    if row is None:
        return None
    try:
        resolved = _resolve_safe_workspace_path(
            workspace, str(row["relative_path"]), session_id=session_id
        )
        if not resolved.exists():
            return None
        actual_sha = hash_workspace_path_verified(resolved)
    except (OSError, PermissionError, ValueError):
        return None
    if actual_sha != str(row["sha256"]):
        return None
    return actual_sha


def _resolve_single_ref(
    raw_ref: str,
    *,
    workspace: Path,
    ledger: CustodyLedger,
    conn: sqlite3.Connection,
    session_id: str,
    branch_id: str,
) -> tuple[str | None, str | None]:
    ref = raw_ref.strip()
    if not ref or "\x00" in ref:
        return None, None
    if _SAFE_ARTIFACT_ID_RE.fullmatch(ref):
        arow = conn.execute(
            "SELECT 1 FROM artifacts WHERE session_id = ? AND artifact_id = ?",
            (session_id, ref),
        ).fetchone()
        if arow is not None:
            sha = _resolve_artifact_row_hash(
                workspace=workspace,
                ledger=ledger,
                conn=conn,
                session_id=session_id,
                branch_id=branch_id,
                artifact_id=ref,
            )
            return sha, (ref if sha is not None else None)
    try:
        resolved = _resolve_safe_workspace_path(workspace, ref, session_id=session_id)
        if not resolved.exists():
            return None, None
        rel_str = resolved.relative_to(workspace.resolve()).as_posix()
        path_rows = conn.execute(
            "SELECT artifact_id, sha256 FROM artifacts WHERE session_id = ? AND relative_path = ?",
            (session_id, rel_str),
        ).fetchall()
        actual_sha = hash_workspace_path_verified(resolved)
    except (OSError, PermissionError, ValueError):
        return None, None
    if not path_rows:
        return actual_sha, None
    for pr in path_rows:
        aid = str(pr["artifact_id"])
        if ledger.is_artifact_visible_on_branch(session_id, branch_id, aid, conn=conn):
            if actual_sha == str(pr["sha256"]):
                return actual_sha, aid
            return None, None
    return None, None


def _resolve_binding_list(
    key: str,
    value: list[Any] | tuple[Any, ...],
    *,
    workspace: Path,
    ledger: CustodyLedger,
    conn: sqlite3.Connection,
    session_id: str,
    branch_id: str,
    resolved_shas: dict[str, str | list[str]],
    resolved_aids: list[str],
    unresolved: list[str],
) -> None:
    if not value:
        unresolved.append(f"{key}:empty")
        return
    shas: list[str] = []
    for idx, item in enumerate(value):
        if isinstance(item, str):
            sha, aid = _resolve_single_ref(
                item,
                workspace=workspace,
                ledger=ledger,
                conn=conn,
                session_id=session_id,
                branch_id=branch_id,
            )
            if sha is None:
                unresolved.append(f"{key}[{idx}]:{item}")
                return
            shas.append(sha)
            if aid is not None and aid not in resolved_aids:
                resolved_aids.append(aid)
        elif isinstance(item, (dict, list, tuple)):
            _resolve_binding_value(
                f"{key}[{idx}]",
                item,
                workspace=workspace,
                ledger=ledger,
                conn=conn,
                session_id=session_id,
                branch_id=branch_id,
                resolved_shas=resolved_shas,
                resolved_aids=resolved_aids,
                unresolved=unresolved,
            )
        else:
            unresolved.append(f"{key}[{idx}]:invalid_type")
            return
    if shas:
        resolved_shas[key] = shas


def _resolve_binding_value(
    key: str,
    value: Any,
    *,
    workspace: Path,
    ledger: CustodyLedger,
    conn: sqlite3.Connection,
    session_id: str,
    branch_id: str,
    resolved_shas: dict[str, str | list[str]],
    resolved_aids: list[str],
    unresolved: list[str],
) -> None:
    if value is None:
        return
    if isinstance(value, str):
        sha, aid = _resolve_single_ref(
            value,
            workspace=workspace,
            ledger=ledger,
            conn=conn,
            session_id=session_id,
            branch_id=branch_id,
        )
        if sha is None:
            unresolved.append(f"{key}:{value}")
            return
        resolved_shas[key] = sha
        if aid is not None and aid not in resolved_aids:
            resolved_aids.append(aid)
        return
    if isinstance(value, (list, tuple)):
        _resolve_binding_list(
            key,
            value,
            workspace=workspace,
            ledger=ledger,
            conn=conn,
            session_id=session_id,
            branch_id=branch_id,
            resolved_shas=resolved_shas,
            resolved_aids=resolved_aids,
            unresolved=unresolved,
        )
        return
    if isinstance(value, dict):
        if not value:
            unresolved.append(f"{key}:empty")
            return
        for sub_k, sub_v in sorted(value.items(), key=lambda kv: str(kv[0])):
            _resolve_binding_value(
                f"{key}.{sub_k}",
                sub_v,
                workspace=workspace,
                ledger=ledger,
                conn=conn,
                session_id=session_id,
                branch_id=branch_id,
                resolved_shas=resolved_shas,
                resolved_aids=resolved_aids,
                unresolved=unresolved,
            )
        return
    unresolved.append(f"{key}:invalid_type")


def resolve_execution_inputs(
    *,
    workspace: Path,
    ledger: CustodyLedger,
    session_id: str,
    branch_id: str,
    execution_lane: Literal["tier1_curated", "tier2_exploratory"],
    kernel_id: str,
    parameters: Mapping[str, Any],
    input_artifact_ids: Sequence[str] = (),
    conn: sqlite3.Connection | None = None,
) -> InputFingerprintResolution:
    """Resolve input_artifact_ids and artifact-binding params to verified SHA-256 digests."""
    binding_keys = set(ARTIFACT_BINDING_PARAM_KEYS)
    if execution_lane == "tier1_curated":
        try:
            spec = get_kernel(kernel_id)
            binding_keys.update(p.name for p in spec.input_ports)
        except KeyError:
            pass

    canonical_params = {
        str(k): _normalize_param_value(v)
        for k, v in parameters.items()
        if str(k) not in binding_keys
    }
    resolved_shas: dict[str, str | list[str]] = {}
    resolved_aids: list[str] = []
    unresolved: list[str] = []

    def _run(tx_conn: sqlite3.Connection) -> None:
        if input_artifact_ids:
            id_shas: list[str] = []
            for idx, aid in enumerate(input_artifact_ids):
                if not isinstance(aid, str) or not _SAFE_ARTIFACT_ID_RE.fullmatch(aid):
                    unresolved.append(f"input_artifact_ids[{idx}]:{aid!r}")
                    continue
                sha = _resolve_artifact_row_hash(
                    workspace=workspace,
                    ledger=ledger,
                    conn=tx_conn,
                    session_id=session_id,
                    branch_id=branch_id,
                    artifact_id=aid,
                )
                if sha is None:
                    unresolved.append(f"input_artifact_ids[{idx}]:{aid}")
                    continue
                id_shas.append(sha)
                if aid not in resolved_aids:
                    resolved_aids.append(aid)
            if not unresolved and id_shas:
                resolved_shas["input_artifact_ids"] = id_shas

        for key in sorted(binding_keys):
            if key not in parameters:
                continue
            _resolve_binding_value(
                key,
                parameters[key],
                workspace=workspace,
                ledger=ledger,
                conn=tx_conn,
                session_id=session_id,
                branch_id=branch_id,
                resolved_shas=resolved_shas,
                resolved_aids=resolved_aids,
                unresolved=unresolved,
            )

    if conn is not None:
        _run(conn)
    else:
        with ledger.transaction() as tx_conn:
            _run(tx_conn)

    return InputFingerprintResolution(
        resolved=len(unresolved) == 0,
        canonical_parameters=canonical_params,
        resolved_input_sha256s=resolved_shas,
        resolved_artifact_ids=tuple(resolved_aids),
        unresolved_refs=tuple(unresolved),
    )


def has_explicit_stochastic_seed(kernel_id: str, parameters: Mapping[str, Any]) -> bool:
    """Return True if kernel is deterministic or explicit non-negative integer seed is set."""
    if kernel_id not in STOCHASTIC_KERNELS:
        return True
    seed = parameters.get("seed")
    return type(seed) is int and seed >= 0


def compute_tier1_cache_key(
    *,
    kernel_id: str,
    design_regime: str,
    calibration_status: Literal["calibrated_L2", "uncalibrated_L1", "operator_acknowledged_L1"],
    operator_acknowledged_l1: bool,
    canonical_parameters: Mapping[str, Any],
    resolved_input_sha256s: Mapping[str, str | list[str]],
    kernel_snapshot_sha256: str | None = None,
) -> str:
    """Compute a deterministic SHA-256 cache key for a Tier 1 execution."""
    if type(operator_acknowledged_l1) is not bool:
        raise ValueError("operator_acknowledged_l1 must be a boolean")
    snap_sha = kernel_snapshot_sha256 or str(collect_bio_source_snapshot()["snapshot_sha256"])
    return sha256_json(
        {
            "schema_version": "devharness.cache-key/1",
            "retirement_policy": RETIREMENT_POLICY,
            "execution_lane": "tier1_curated",
            "kernel_id": kernel_id,
            "kernel_snapshot_sha256": snap_sha,
            "design_regime": design_regime,
            "calibration_status": calibration_status,
            "operator_acknowledged_l1": bool(operator_acknowledged_l1),
            "canonical_parameters": _normalize_param_value(dict(canonical_parameters)),
            "resolved_input_sha256s": {
                str(k): _normalize_param_value(v) for k, v in resolved_input_sha256s.items()
            },
        }
    )


def _collect_payload_output_pairs(payload: Mapping[str, Any]) -> list[tuple[str, str | None]]:
    pairs: list[tuple[str, str | None]] = []
    seen: set[str] = set()
    for id_key, sha_key in TIER1_OUTPUT_ID_SHA_PAIRS:
        raw_id = payload.get(id_key)
        if isinstance(raw_id, str) and raw_id.strip() and raw_id not in seen:
            seen.add(raw_id)
            raw_sha = payload.get(sha_key) if sha_key is not None else None
            expected = str(raw_sha) if isinstance(raw_sha, str) and raw_sha else None
            pairs.append((raw_id, expected))
    raw_harvested = payload.get("harvested_outputs")
    if isinstance(raw_harvested, list):
        for entry in raw_harvested:
            if isinstance(entry, dict):
                aid = str(entry.get("artifact_id") or "").strip()
                if aid and aid not in seen:
                    seen.add(aid)
                    sha_val = entry.get("sha256")
                    pairs.append(
                        (aid, str(sha_val) if isinstance(sha_val, str) and sha_val else None)
                    )
    return pairs


def _verify_cached_output_artifacts(
    *,
    workspace: Path,
    ledger: CustodyLedger,
    conn: sqlite3.Connection,
    session_id: str,
    branch_id: str,
    payload: Mapping[str, Any],
    invalidated_artifacts: frozenset[str],
) -> tuple[str, ...] | None:
    pairs = _collect_payload_output_pairs(payload)
    verified: list[str] = []
    for aid, expected_payload_sha in pairs:
        if aid in invalidated_artifacts or not _SAFE_ARTIFACT_ID_RE.fullmatch(aid):
            return None
        if not ledger.is_artifact_visible_on_branch(session_id, branch_id, aid, conn=conn):
            return None
        arow = conn.execute(
            "SELECT relative_path, sha256 FROM artifacts WHERE session_id = ? AND artifact_id = ?",
            (session_id, aid),
        ).fetchone()
        if arow is None:
            return None
        stored_sha = str(arow["sha256"])
        if expected_payload_sha is not None and expected_payload_sha != stored_sha:
            return None
        try:
            resolved = _resolve_safe_workspace_path(
                workspace, str(arow["relative_path"]), session_id=session_id
            )
            if not resolved.exists():
                return None
            actual_sha = hash_workspace_path_verified(resolved)
        except (OSError, PermissionError, ValueError):
            return None
        if actual_sha != stored_sha:
            return None
        verified.append(aid)
    return tuple(verified)


def _parse_verified_receipt(row: sqlite3.Row) -> dict[str, Any] | None:
    try:
        parsed = parse_strict_json(str(row["receipt_json"]))
    except Exception:
        return None
    if not isinstance(parsed, dict):
        return None
    if sha256_json(parsed) != str(row["receipt_sha256"]):
        return None
    if parsed.get("status") != "completed":
        return None
    return parsed


def _resolve_active_origin_row(
    start_row: sqlite3.Row,
    start_receipt: dict[str, Any],
    *,
    rows_by_run_id: Mapping[str, tuple[sqlite3.Row, dict[str, Any]]],
    visible_runs: set[str],
    invalidated_runs: frozenset[str],
    cache_key_sha256: str,
) -> tuple[sqlite3.Row, dict[str, Any]] | None:
    cur_row, cur_rec = start_row, start_receipt
    visited: set[str] = set()
    for _ in range(_MAX_CACHE_ORIGIN_HOPS):
        cur_rid = str(cur_row["run_id"])
        if cur_rid in visited:
            return None
        visited.add(cur_rid)
        if (
            cur_rid not in visible_runs
            or cur_rid in invalidated_runs
            or str(cur_row["branch_status"]) != "active"
            or cur_rec.get("cache_key_sha256") != cache_key_sha256
        ):
            return None
        if cur_rec.get("cache_hit") is not True:
            return cur_row, cur_rec
        src_rid = cur_rec.get("cache_source_run_id")
        if not isinstance(src_rid, str) or src_rid not in rows_by_run_id:
            return None
        cur_row, cur_rec = rows_by_run_id[src_rid]
    return None


def _load_completed_run_events(
    conn: sqlite3.Connection, session_id: str
) -> tuple[dict[str, int], dict[str, str]]:
    ev_rows = conn.execute(
        "SELECT seq, payload_json FROM events "
        "WHERE session_id = ? AND kind = 'run_completed' ORDER BY seq ASC",
        (session_id,),
    ).fetchall()
    run_seq: dict[str, int] = {}
    run_dag: dict[str, str] = {}
    for er in ev_rows:
        try:
            parsed = parse_strict_json(str(er["payload_json"]))
        except Exception:
            continue
        if not isinstance(parsed, dict):
            continue
        rid = parsed.get("run_id")
        node = parsed.get("dag_node_sha256")
        if isinstance(rid, str) and rid:
            run_seq[rid] = int(er["seq"])
            if isinstance(node, str) and DIGEST_RE.fullmatch(node):
                run_dag[rid] = node
    return run_seq, run_dag


def _load_verified_payload(
    dag: ExecutionDAG, source_dag_node: str | None, result_sha: Any, receipt: dict[str, Any]
) -> dict[str, Any] | None:
    if not isinstance(source_dag_node, str) or not DIGEST_RE.fullmatch(source_dag_node):
        return None
    if not isinstance(result_sha, str) or not DIGEST_RE.fullmatch(result_sha):
        return None
    try:
        node = dag.read_node(source_dag_node)
        if (
            node["kind"] != "run_completed"
            or sha256_json(node["payload"]) != sha256_json(receipt)
            or node["objects"] != [result_sha]
        ):
            return None
        raw_bytes = dag.read_object_bytes(result_sha, limit=MAX_JSON_BYTES)
        parsed = parse_strict_json(raw_bytes)
        require_l1_scope(parsed)
    except Exception:
        return None
    if not isinstance(parsed, dict) or sha256_json(parsed) != result_sha:
        return None
    return parsed


def lookup_cached_run(
    *,
    workspace: Path,
    ledger: CustodyLedger,
    dag: ExecutionDAG,
    session_id: str,
    branch_id: str,
    kernel_id: str,
    cache_key_sha256: str,
    conn: sqlite3.Connection | None = None,
) -> CacheHitRecord | None:
    """Find the newest active, visible, untampered Tier 1 run matching cache_key_sha256."""
    if not DIGEST_RE.fullmatch(cache_key_sha256):
        return None

    def _lookup(tx_conn: sqlite3.Connection) -> CacheHitRecord | None:
        ledger._verify_snapshot(tx_conn)
        visible_runs = ledger.branch_visible_run_ids(session_id, branch_id, conn=tx_conn)
        if not visible_runs:
            return None
        inv_runs, inv_artifacts = collect_invalidated_compute_ids(
            ledger, session_id=session_id, conn=tx_conn
        )
        run_seq, run_dag = _load_completed_run_events(tx_conn, session_id)
        rows = tx_conn.execute(
            "SELECT r.run_id, r.receipt_json, r.receipt_sha256, r.created_at, "
            "p.branch_id, p.calibration_status, b.status AS branch_status "
            "FROM runs r "
            "JOIN plans p ON r.plan_id = p.plan_id "
            "JOIN branches b ON p.session_id = b.session_id AND p.branch_id = b.branch_id "
            "WHERE r.session_id = ? AND r.status = 'completed' "
            "AND p.purpose != 'confirmatory' AND p.execution_lane = 'tier1_curated' "
            "AND p.kernel_id = ?",
            (session_id, kernel_id),
        ).fetchall()

        verified_rows: dict[str, tuple[sqlite3.Row, dict[str, Any]]] = {}
        ordered_candidates: list[tuple[int, str, str]] = []
        for row in rows:
            rid = str(row["run_id"])
            rec = _parse_verified_receipt(row)
            if rec is None or rec.get("cache_key_sha256") != cache_key_sha256:
                continue
            try:
                ledger.require_current_run(tx_conn, session_id=session_id, run_id=rid)
            except PermissionError:
                continue
            verified_rows[rid] = (row, rec)
            ordered_candidates.append((run_seq.get(rid, -1), str(row["created_at"]), rid))

        ordered_candidates.sort(reverse=True)
        for _, _, cand_rid in ordered_candidates:
            cand_row, cand_rec = verified_rows[cand_rid]
            origin = _resolve_active_origin_row(
                cand_row,
                cand_rec,
                rows_by_run_id=verified_rows,
                visible_runs=visible_runs,
                invalidated_runs=inv_runs,
                cache_key_sha256=cache_key_sha256,
            )
            if origin is None:
                continue
            src_row, src_rec = origin
            src_rid = str(src_row["run_id"])
            src_dag_node = run_dag.get(src_rid)
            result_sha = src_rec.get("result_sha256")
            payload = _load_verified_payload(dag, src_dag_node, result_sha, src_rec)
            if payload is None or src_dag_node is None or not isinstance(result_sha, str):
                continue
            verified_arts = _verify_cached_output_artifacts(
                workspace=workspace,
                ledger=ledger,
                conn=tx_conn,
                session_id=session_id,
                branch_id=branch_id,
                payload=payload,
                invalidated_artifacts=inv_artifacts,
            )
            if verified_arts is None:
                continue
            cal_str = str(src_row["calibration_status"])
            cal_lit: Literal["uncalibrated_L1", "operator_acknowledged_L1"] = (
                "operator_acknowledged_L1"
                if cal_str == "operator_acknowledged_L1"
                else "uncalibrated_L1"
            )
            return CacheHitRecord(
                cache_key_sha256=cache_key_sha256,
                source_run_id=src_rid,
                source_branch_id=str(src_row["branch_id"]),
                source_dag_node_sha256=src_dag_node,
                result_sha256=result_sha,
                calibration_status=cal_lit,
                payload=payload,
                verified_output_artifact_ids=verified_arts,
            )
        return None

    if conn is not None:
        return _lookup(conn)
    with ledger.transaction() as tx_conn:
        return _lookup(tx_conn)
