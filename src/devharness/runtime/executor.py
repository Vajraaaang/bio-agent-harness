"""Unified Tier 1 curated & Tier 2 OCI exploratory executor with mandatory receipts."""

from __future__ import annotations

import csv
import hashlib
import re
import shutil
import sqlite3
import tempfile
import threading
import uuid
from collections.abc import Callable
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Literal

import h5py
import pyarrow.parquet as pq
from pydantic import StrictBool, ValidationError

from devharness.bio.calibration import lookup_calibration_status
from devharness.bio.kernels.registry import get_kernel
from devharness.bio.viz.plotly_builder import validate_plotly_figure
from devharness.custody.canonical import (
    DIGEST_RE,
    Digest,
    FrozenContract,
    NonemptyText,
    canonical_json_bytes,
    canonical_json_str,
    parse_strict_json,
    sha256_json,
    utc_now_iso,
)
from devharness.custody.dag import ExecutionDAG, StagedDagRecord
from devharness.custody.epistemic import add_dependency_edge
from devharness.custody.failure_memory import (
    FailureLoopCheckResult,
    classify_failure,
    compute_failure_fingerprint,
    match_deterministic_failure_loop,
)
from devharness.custody.ledger import CustodyLedger
from devharness.custody.policy import WorkspacePolicy
from devharness.custody.v2_scope import RETIRED, RETIREMENT_POLICY, require_l1_scope
from devharness.runtime.cache import (
    InputFingerprintResolution,
    compute_tier1_cache_key,
    has_explicit_stochastic_seed,
    lookup_cached_run,
    resolve_execution_inputs,
)
from devharness.runtime.images import load_images_lock
from devharness.runtime.oci import (
    OciEngine,
    OciExecutionSpec,
    OciIsolationError,
    stage_file_cow_verified,
)

Tier1Callable = Callable[..., dict[str, Any]]
_SAFE_ARTIFACT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")
_MANAGED_STATE_NAMES: frozenset[str] = frozenset(
    {
        ".devharness-daemon",
        ".devharness-trust",
        ".devharness-policy.json",
    }
)
_MANAGED_STATE_NAMES_FOLDED: frozenset[str] = frozenset(
    name.casefold() for name in _MANAGED_STATE_NAMES
)
_GUEST_LAUNCH_SRC = Path(__file__).resolve().parent / "guest_launch.py"
_CURRENT_SESSION_ID: ContextVar[str] = ContextVar("_CURRENT_SESSION_ID", default="_workspace")
_CURRENT_BRANCH_ID: ContextVar[str | None] = ContextVar("_CURRENT_BRANCH_ID", default=None)
_ALLOWED_MANAGED_ARTIFACT_SUBDIRS: frozenset[str] = frozenset({"outputs", "tier2_outputs"})
_MAX_INSPECT_TABLE_BYTES = 16 * 1024 * 1024
_MAX_SCHEMA_COLUMNS = 64
_MAX_HARVEST_BYTES = 64 * 1024 * 1024
_MAX_HARVEST_FILES = 256
_MAX_HARVEST_DEPTH = 16
_ARTIFACT_BINDING_PARAM_KEYS: frozenset[str] = frozenset(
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
_TIER1_OUTPUT_ID_KEYS: tuple[str, ...] = (
    "table_id",
    "lodo_table_id",
    "summary_table_id",
    "rank_sensitivity_table_id",
    "transformed_dataset_id",
    "transform_summary_table_id",
    "pseudobulk_counts_id",
    "pseudobulk_metadata_id",
    "cell_counts_table_id",
    "fold_1_table_id",
    "fold_2_table_id",
)


def _is_allowed_managed_artifact_rel(rel: Path, session_id: str | None) -> bool:
    """Allow verified derived/upload subdirs under .devharness-daemon/ while blocking DB/DAG."""
    parts = rel.parts
    if not parts or parts[0] != ".devharness-daemon":
        return False
    if any(part.casefold() in _MANAGED_STATE_NAMES_FOLDED for part in parts[1:]):
        return False
    if len(parts) >= 3 and parts[1] in _ALLOWED_MANAGED_ARTIFACT_SUBDIRS:
        return True
    return bool(
        session_id is not None
        and len(parts) >= 4
        and parts[1] == "studio_uploads"
        and parts[2] == session_id
    )


def _inspect_harvested_file_schema(path: Path, fmt: str, size: int) -> dict[str, Any]:
    """Extract compact bounded schema metadata from harvested CSV/TSV/Parquet/H5AD files."""
    meta: dict[str, Any] = {}
    try:
        if fmt in ("csv", "tsv") and size <= _MAX_INSPECT_TABLE_BYTES:
            delim = "\t" if fmt == "tsv" else ","
            with path.open("r", encoding="utf-8", errors="replace", newline="") as handle:
                reader = csv.reader(handle, delimiter=delim)
                header = next(reader, None)
                if header:
                    meta["columns"] = [str(c) for c in header[:_MAX_SCHEMA_COLUMNS]]
                    meta["n_columns"] = len(header)
                    n_rows = 0
                    for _ in reader:
                        n_rows += 1
                    meta["n_rows"] = n_rows
        elif fmt == "parquet":
            pf = pq.ParquetFile(path)
            cols = list(pf.schema_arrow.names)
            meta["columns"] = cols[:_MAX_SCHEMA_COLUMNS]
            meta["n_columns"] = len(cols)
            meta["n_rows"] = int(pf.metadata.num_rows)
        elif fmt == "h5ad":
            with h5py.File(path, "r") as handle:
                x_obj = handle.get("X")
                shape = getattr(x_obj, "shape", None)
                if shape is None and isinstance(x_obj, h5py.Group) and "shape" in x_obj.attrs:
                    raw_shape = x_obj.attrs["shape"]
                    shape = (int(raw_shape[0]), int(raw_shape[1]))
                if shape is not None and len(shape) == 2:
                    meta["n_obs"] = int(shape[0])
                    meta["n_vars"] = int(shape[1])
                obs_grp = handle.get("obs")
                if isinstance(obs_grp, h5py.Group):
                    obs_cols = sorted(str(k) for k in obs_grp.keys() if not str(k).startswith("_"))
                    meta["obs_columns"] = obs_cols[:_MAX_SCHEMA_COLUMNS]
                layers_grp = handle.get("layers")
                if isinstance(layers_grp, h5py.Group):
                    meta["available_layers"] = sorted(str(k) for k in layers_grp.keys())[:16]
    except Exception:
        return {}
    return meta


def _stamp_tier2_plotly_epistemic_header(
    fig: dict[str, Any],
    *,
    run_id: str,
    branch_id: str | None,
    aim_id: str | None,
) -> dict[str, Any]:
    """Ensure every harvested Tier-2 Plotly spec carries a server-derived L1 epistemic banner."""
    stamped = dict(fig)
    layout = dict(stamped.get("layout") or {})
    banner = "L1 · exploratory · Tier-2 OCI · clinical_release_allowed=false"
    raw_title = layout.get("title")
    if isinstance(raw_title, str):
        title_dict: dict[str, Any] = {"text": raw_title}
    elif isinstance(raw_title, dict):
        title_dict = dict(raw_title)
    else:
        title_dict = {"text": "Exploratory Figure"}
    title_text = str(title_dict.get("text") or "Exploratory Figure")
    if "clinical_release_allowed=false" not in title_text:
        title_dict["text"] = f"{title_text}<br><sup>{banner}</sup>"
    layout["title"] = title_dict
    existing_meta = layout.get("meta")
    merged_meta = dict(existing_meta) if isinstance(existing_meta, dict) else {}
    merged_meta.update(
        {
            "evidence_level": "L1",
            "epistemic_status": "exploratory",
            "source_lane": "tier2_exploratory",
            "run_id": run_id,
            "branch_id": branch_id,
            "aim_id": aim_id,
            "clinical_release_allowed": False,
        }
    )
    layout["meta"] = merged_meta
    stamped["layout"] = layout
    return validate_plotly_figure(stamped)


def current_execution_session_id() -> str:
    """Return the active execution session ID inside a Tier 1 worker invocation."""
    return _CURRENT_SESSION_ID.get()


def current_execution_branch_id() -> str | None:
    """Return the active execution branch ID inside a Tier 1 worker invocation, if set."""
    return _CURRENT_BRANCH_ID.get()


def _resolve_plan_calibration_status(
    *,
    kernel_id: str,
    design_regime: str,
    parameters: dict[str, Any],
    operator_acknowledged_l1: bool,
) -> Literal["uncalibrated_L1", "operator_acknowledged_L1"]:
    if type(operator_acknowledged_l1) is not bool:
        raise ValueError("operator_acknowledged_l1 must be a boolean")
    if kernel_id == "bulk_de":
        raw_meas = parameters.get("measurement_class")
        if raw_meas is not None and raw_meas != "raw_integer_counts":
            return "operator_acknowledged_L1" if operator_acknowledged_l1 else "uncalibrated_L1"
    return lookup_calibration_status(
        kernel_id=kernel_id,
        design_regime=design_regime,
        operator_acknowledged_l1=operator_acknowledged_l1,
    )


def _is_bulk_de_uncalibrated_execution(
    *,
    kernel_id: str,
    exec_params: dict[str, Any],
    payload: dict[str, Any],
) -> bool:
    if kernel_id != "bulk_de":
        return False
    return (
        payload.get("model") != "negative_binomial_irls_lrt"
        or payload.get("measurement_class") not in (None, "raw_integer_counts")
        or exec_params.get("measurement_class") not in (None, "raw_integer_counts")
        or payload.get("count_1_verified") is False
    )


class ExecutionRequest(FrozenContract):
    """Typed execution request for Tier 1 kernels or Tier 2 OCI exploration."""

    session_id: NonemptyText
    branch_id: NonemptyText
    aim_id: NonemptyText | None = None
    plan_id: NonemptyText | None = None
    parent_run_id: NonemptyText | None = None
    step_name: str | None = None
    execution_lane: Literal["tier1_curated", "tier2_exploratory"]
    kernel_id: NonemptyText
    purpose: Literal["exploratory", "confirmatory", "benchmark"] = "confirmatory"
    design_regime: str = "two_arm_independent_counts"
    operator_acknowledged_l1: StrictBool = False
    parameters: dict[str, Any] = {}
    input_artifact_ids: tuple[str, ...] = ()
    inline_code: str | None = None
    language: Literal["python", "r"] = "python"
    use_cache: bool = False
    force_retry_reason: str | None = None


def _canonical_plan_body(request: ExecutionRequest, *, plan_id: str) -> dict[str, Any]:
    """Serialize frozen/auto plan body excluding runtime-only cache/retry controls."""
    body = request.model_dump(mode="json", exclude={"use_cache", "force_retry_reason"})
    body["retirement_policy"] = RETIREMENT_POLICY
    body["plan_id"] = plan_id
    return body


def _clean_retry_reason(reason: str | None) -> str | None:
    if isinstance(reason, str):
        stripped = reason.strip()
        if stripped:
            return stripped
    return None


class ExecutionResult(FrozenContract):
    """Execution response with always-present receipt digest even on failure/abstention."""

    run_id: NonemptyText
    plan_id: NonemptyText
    execution_lane: Literal["tier1_curated", "tier2_exploratory"]
    status: Literal["completed", "failed", "abstained", "cancelled"]
    calibration_status: Literal["uncalibrated_L1", "operator_acknowledged_L1"]
    evidence_tier: Literal["none", "L1"]
    clinical_release_allowed: Literal[False] = False
    execution_receipt_sha256: Digest
    dag_node_sha256: Digest
    payload: dict[str, Any] = {}
    error: str | None = None
    cache_hit: bool = False
    cache_source_run_id: str | None = None


class RuntimeExecutor:
    """Executes Tier 1 kernels and Tier 2 OCI workloads against DAG + SQLite ledger."""

    def __init__(
        self,
        *,
        workspace: Path,
        ledger: CustodyLedger,
        dag: ExecutionDAG,
        policy: WorkspacePolicy,
        tier1_handlers: dict[str, Tier1Callable] | None = None,
        oci_engine_factory: Callable[[], OciEngine] | None = None,
    ) -> None:
        self.workspace = workspace.resolve()
        self.ledger = ledger
        self.dag = dag
        self.policy = policy
        self._tier1_handlers = dict(tier1_handlers or {})
        self._oci_engine_factory = oci_engine_factory or OciEngine.auto_detect

    def _assert_branch_active(
        self, session_id: str, branch_id: str, *, conn: sqlite3.Connection | None = None
    ) -> None:
        def _check(tx_conn: sqlite3.Connection) -> None:
            row = tx_conn.execute(
                "SELECT status FROM branches WHERE session_id = ? AND branch_id = ?",
                (session_id, branch_id),
            ).fetchone()
            if row is None:
                raise ValueError(f"Unknown branch {branch_id!r} for session {session_id!r}")
            if str(row["status"]) != "active":
                raise ValueError(
                    f"Branch {branch_id!r} is not active (status={str(row['status'])!r}); "
                    "switch to or create an active branch"
                )

        if conn is not None:
            _check(conn)
        else:
            with self.ledger.transaction() as tx_conn:
                _check(tx_conn)

    @staticmethod
    def _assert_aim_exists(conn: sqlite3.Connection, session_id: str, aim_id: str | None) -> None:
        if aim_id is None:
            return
        aim_row = conn.execute(
            "SELECT 1 FROM aims WHERE session_id = ? AND aim_id = ?",
            (session_id, aim_id),
        ).fetchone()
        if aim_row is None:
            raise ValueError(f"Unknown aim_id for session: {aim_id}")

    def _validate_param_artifact_ref(
        self,
        conn: sqlite3.Connection,
        *,
        session_id: str,
        branch_id: str,
        raw_ref: str,
    ) -> None:
        ref = raw_ref.strip()
        if not ref:
            return
        if _SAFE_ARTIFACT_ID_RE.fullmatch(ref):
            arow = conn.execute(
                "SELECT 1 FROM artifacts WHERE artifact_id = ?",
                (ref,),
            ).fetchone()
            if arow is not None:
                if not self.ledger.is_artifact_visible_on_branch(
                    session_id, branch_id, ref, conn=conn
                ):
                    raise PermissionError(
                        f"Artifact {ref!r} is not visible on branch {branch_id!r} "
                        f"in session {session_id!r}"
                    )
                return
        if "\x00" in ref:
            return
        try:
            raw_path = Path(ref)
            candidate = raw_path if raw_path.is_absolute() else (self.workspace / raw_path)
            resolved = candidate.resolve()
        except OSError:
            return
        if not resolved.is_relative_to(self.workspace):
            return
        rel_str = resolved.relative_to(self.workspace).as_posix()
        path_rows = conn.execute(
            "SELECT session_id, artifact_id FROM artifacts WHERE relative_path = ?",
            (rel_str,),
        ).fetchall()
        if not path_rows:
            return
        if not any(
            str(pr["session_id"]) == session_id
            and self.ledger.is_artifact_visible_on_branch(
                session_id, branch_id, str(pr["artifact_id"]), conn=conn
            )
            for pr in path_rows
        ):
            raise PermissionError(
                f"Artifact path {rel_str!r} is not visible on branch {branch_id!r} "
                f"in session {session_id!r}"
            )

    def _collect_param_artifact_refs(self, request: ExecutionRequest) -> list[str]:
        keys = set(_ARTIFACT_BINDING_PARAM_KEYS)
        if request.execution_lane == "tier1_curated":
            try:
                spec = get_kernel(request.kernel_id)
                keys.update(p.name for p in spec.input_ports)
            except KeyError:
                pass
        refs: list[str] = []
        for key in sorted(keys):
            val = request.parameters.get(key)
            if isinstance(val, str):
                refs.append(val)
            elif isinstance(val, (list, tuple)):
                for item in val:
                    if isinstance(item, str):
                        refs.append(item)
        return refs

    @staticmethod
    def _check_parent_scope(conn: sqlite3.Connection, session_id: str, run_id: str) -> None:
        row = conn.execute(
            "SELECT receipt_json FROM runs WHERE session_id=? AND run_id=?",
            (session_id, run_id),
        ).fetchone()
        if row is not None:
            receipt = parse_strict_json(row[0])
            if receipt.get("retirement_policy") != RETIREMENT_POLICY:
                raise PermissionError(f"{RETIRED}: historical parent run")
            require_l1_scope(receipt)

    def _validate_branch_execution_inputs(
        self,
        request: ExecutionRequest,
        *,
        check_aim: bool = True,
        conn: sqlite3.Connection | None = None,
    ) -> None:
        def _validate(tx_conn: sqlite3.Connection) -> None:
            self._assert_branch_active(request.session_id, request.branch_id, conn=tx_conn)
            self.ledger._verify_snapshot(tx_conn)
            if request.parent_run_id is not None:
                self._check_parent_scope(tx_conn, request.session_id, request.parent_run_id)
            if check_aim:
                self._assert_aim_exists(tx_conn, request.session_id, request.aim_id)
            if request.parent_run_id is not None:
                run_row = tx_conn.execute(
                    "SELECT 1 FROM runs WHERE session_id = ? AND run_id = ?",
                    (request.session_id, request.parent_run_id),
                ).fetchone()
                visible_runs = self.ledger.branch_visible_run_ids(
                    request.session_id, request.branch_id, conn=tx_conn
                )
                if run_row is None or request.parent_run_id not in visible_runs:
                    raise PermissionError(
                        f"parent_run_id {request.parent_run_id!r} is not visible on branch "
                        f"{request.branch_id!r} in session {request.session_id!r}"
                    )
            for aid in request.input_artifact_ids:
                if not aid or not _SAFE_ARTIFACT_ID_RE.fullmatch(aid):
                    raise PermissionError(f"Invalid artifact_id format: {aid!r}")
                if not self.ledger.is_artifact_visible_on_branch(
                    request.session_id, request.branch_id, aid, conn=tx_conn
                ):
                    raise PermissionError(
                        f"Artifact {aid!r} is not visible on branch {request.branch_id!r} "
                        f"in session {request.session_id!r}"
                    )
                self.ledger.require_no_unpublished_input(aid, conn=tx_conn)
            for raw_ref in self._collect_param_artifact_refs(request):
                self._validate_param_artifact_ref(
                    tx_conn,
                    session_id=request.session_id,
                    branch_id=request.branch_id,
                    raw_ref=raw_ref,
                )
                self.ledger.require_no_unpublished_input(raw_ref, conn=tx_conn)

        if conn is not None:
            _validate(conn)
        else:
            with self.ledger.transaction() as tx_conn:
                _validate(tx_conn)

    def _collect_run_input_artifact_ids(
        self, request: ExecutionRequest, payload: dict[str, Any]
    ) -> tuple[str, ...]:
        ordered: list[str] = []
        seen: set[str] = set()
        for aid in request.input_artifact_ids:
            if aid and aid not in seen:
                seen.add(aid)
                ordered.append(aid)
        raw_payload_inputs = payload.get("input_artifact_ids")
        if isinstance(raw_payload_inputs, (list, tuple)):
            for item in raw_payload_inputs:
                aid = str(item).strip()
                if aid and aid not in seen:
                    seen.add(aid)
                    ordered.append(aid)
        return tuple(ordered)

    def _collect_run_output_artifact_ids(self, payload: dict[str, Any]) -> tuple[str, ...]:
        ordered: list[str] = []
        seen: set[str] = set()
        for key in _TIER1_OUTPUT_ID_KEYS:
            raw = payload.get(key)
            if isinstance(raw, str) and raw.strip() and raw not in seen:
                seen.add(raw)
                ordered.append(raw)
        raw_harvested = payload.get("harvested_outputs")
        if isinstance(raw_harvested, list):
            for entry in raw_harvested:
                if isinstance(entry, dict):
                    aid = str(entry.get("artifact_id") or "").strip()
                    if aid and aid not in seen:
                        seen.add(aid)
                        ordered.append(aid)
        return tuple(ordered)

    @staticmethod
    def _build_run_to_dag_map(conn: sqlite3.Connection, session_id: str) -> dict[str, str]:
        run_events = conn.execute(
            "SELECT payload_json FROM events WHERE session_id = ? "
            "AND kind IN ('run_completed', 'run_failed', 'run_abstained', 'run_cancelled') "
            "ORDER BY seq ASC",
            (session_id,),
        ).fetchall()
        run_to_dag: dict[str, str] = {}
        for row in run_events:
            try:
                parsed = parse_strict_json(str(row["payload_json"]))
            except Exception as exc:
                raise ValueError(
                    f"Corrupt run event payload_json in custody ledger: {exc}"
                ) from exc
            if not isinstance(parsed, dict):
                raise ValueError(
                    "Corrupt run event payload_json in custody ledger: expected JSON object"
                )
            ev_rid = parsed.get("run_id")
            node = parsed.get("dag_node_sha256")
            if isinstance(ev_rid, str) and isinstance(node, str) and DIGEST_RE.fullmatch(node):
                run_to_dag[ev_rid] = node
        return run_to_dag

    def _resolve_parent_dag_nodes_in_conn(
        self,
        conn: sqlite3.Connection,
        *,
        session_id: str,
        parent_run_id: str | None,
        input_aids: tuple[str, ...],
        branch_id: str | None,
        extra_parent_nodes: tuple[str, ...] = (),
    ) -> tuple[str, ...]:
        visible_runs = (
            self.ledger.branch_visible_run_ids(session_id, branch_id, conn=conn)
            if branch_id is not None
            else None
        )
        target_run_ids: list[str] = []
        if parent_run_id:
            if visible_runs is not None and parent_run_id not in visible_runs:
                raise PermissionError(
                    f"parent_run_id {parent_run_id!r} is not visible on branch {branch_id!r}"
                )
            target_run_ids.append(parent_run_id)
        if input_aids:
            placeholders = ",".join("?" for _ in input_aids)
            edge_rows = conn.execute(
                f"SELECT DISTINCT source_id FROM dependency_edges "
                f"WHERE session_id = ? AND source_kind = 'run' "
                f"AND target_kind = 'artifact' AND target_id IN ({placeholders})",
                (session_id, *input_aids),
            ).fetchall()
            for er in edge_rows:
                rid = str(er["source_id"])
                if not rid or rid in target_run_ids:
                    continue
                if visible_runs is not None and rid not in visible_runs:
                    continue
                target_run_ids.append(rid)
        parents: list[str] = []
        if target_run_ids:
            run_to_dag = self._build_run_to_dag_map(conn, session_id)
            for rid in target_run_ids:
                node = run_to_dag.get(rid)
                if (
                    node is not None
                    and node not in parents
                    and (self.dag.nodes_dir / f"{node}.json").exists()
                ):
                    parents.append(node)
        for extra_node in extra_parent_nodes:
            if (
                extra_node
                and DIGEST_RE.fullmatch(extra_node)
                and extra_node not in parents
                and (self.dag.nodes_dir / f"{extra_node}.json").exists()
            ):
                parents.append(extra_node)
        return tuple(parents)

    def _resolve_parent_dag_nodes(
        self,
        *,
        session_id: str,
        parent_run_id: str | None,
        input_aids: tuple[str, ...],
        branch_id: str | None = None,
        extra_parent_nodes: tuple[str, ...] = (),
        conn: sqlite3.Connection | None = None,
    ) -> tuple[str, ...]:
        if conn is not None:
            return self._resolve_parent_dag_nodes_in_conn(
                conn,
                session_id=session_id,
                parent_run_id=parent_run_id,
                input_aids=input_aids,
                branch_id=branch_id,
                extra_parent_nodes=extra_parent_nodes,
            )
        with self.ledger.transaction() as tx_conn:
            return self._resolve_parent_dag_nodes_in_conn(
                tx_conn,
                session_id=session_id,
                parent_run_id=parent_run_id,
                input_aids=input_aids,
                branch_id=branch_id,
                extra_parent_nodes=extra_parent_nodes,
            )

    def _build_receipt_body(
        self,
        *,
        request: ExecutionRequest,
        run_id: str,
        plan_id: str,
        calibration_status: Literal["uncalibrated_L1", "operator_acknowledged_L1"],
        status: Literal["completed", "failed", "abstained", "cancelled"],
        evidence_tier: Literal["none", "L1"],
        payload: dict[str, Any],
        error: str | None,
        all_input_aids: tuple[str, ...],
        now: str,
        cache_hit: bool = False,
        cache_source_run_id: str | None = None,
        cache_key_sha256: str | None = None,
        execution_fingerprint: str | None = None,
        failure_class: str | None = None,
        defect_code: str | None = None,
        timed_out: bool | None = None,
        returncode: int | None = None,
        force_retry_reason: str | None = None,
        loop_blocked: bool = False,
    ) -> dict[str, Any]:
        require_l1_scope(payload)
        if (
            evidence_tier != ("L1" if status == "completed" else "none")
            or calibration_status
            != (
                "operator_acknowledged_L1"
                if request.operator_acknowledged_l1
                else "uncalibrated_L1"
            )
            or type(request.operator_acknowledged_l1) is not bool
        ):
            raise ValueError(f"{RETIRED}: invalid receipt authority")
        if request.purpose == "confirmatory" and (
            not request.operator_acknowledged_l1
            or request.plan_id != plan_id
            or request.execution_lane != "tier1_curated"
            or cache_hit
        ):
            raise PermissionError(f"{RETIRED}: explicit frozen operator_acknowledged_l1 required")
        bio_count = payload.get("biological_unit_count", payload.get("donor_count"))
        receipt_body: dict[str, Any] = {
            "schema_version": "devharness.receipt/2",
            "retirement_policy": RETIREMENT_POLICY,
            "run_id": run_id,
            "plan_id": plan_id,
            "session_id": request.session_id,
            "branch_id": request.branch_id,
            "aim_id": request.aim_id,
            "execution_lane": request.execution_lane,
            "kernel_id": request.kernel_id,
            "status": status,
            "calibration_status": calibration_status,
            "evidence_tier": evidence_tier,
            "workspace_mode": self.policy.workspace_mode,
            "clinical_release_allowed": False,
            "error": error,
            "result_sha256": sha256_json(payload),
            "recorded_at": now,
        }
        if request.parent_run_id:
            receipt_body["parent_run_id"] = request.parent_run_id
        if request.step_name:
            receipt_body["step_name"] = request.step_name
        if all_input_aids:
            receipt_body["input_artifact_ids"] = list(all_input_aids)
        for rec_key in (
            "table_id",
            "table_sha256",
            "lodo_table_id",
            "lodo_table_sha256",
            "summary_table_id",
            "rank_sensitivity_table_id",
            "rank_sensitivity_table_sha256",
            "transformed_dataset_id",
            "transformed_dataset_sha256",
            "transform_summary_table_id",
            "transform_summary_table_sha256",
            "pseudobulk_counts_id",
            "pseudobulk_counts_sha256",
            "pseudobulk_metadata_id",
            "pseudobulk_metadata_sha256",
            "cell_counts_table_id",
            "cell_counts_table_sha256",
            "fold_1_table_id",
            "fold_1_table_sha256",
            "fold_2_table_id",
            "fold_2_table_sha256",
            "input_matrix_sha256",
            "input_matrix_values_sha256",
            "input_matrix_centered_sha256",
            "input_metadata_sha256",
            "model",
            "measurement_class",
        ):
            if payload.get(rec_key) is not None:
                receipt_body[rec_key] = str(payload[rec_key])
        raw_harvested = payload.get("harvested_outputs")
        if isinstance(raw_harvested, list) and raw_harvested:
            receipt_body["harvested_outputs"] = [
                {
                    "artifact_id": str(item.get("artifact_id", "")),
                    "filename": str(item.get("filename", "")),
                    "sha256": str(item.get("sha256", "")),
                    "format": str(item.get("format", "")),
                    "measurement_class": str(item.get("measurement_class", "derived_result")),
                }
                for item in raw_harvested
                if isinstance(item, dict) and item.get("artifact_id")
            ]
        if isinstance(payload.get("count_1_verified"), bool):
            receipt_body["count_1_verified"] = payload["count_1_verified"]
        raw_unit_hashes = payload.get("biological_unit_hashes")
        if isinstance(raw_unit_hashes, list):
            receipt_body["biological_unit_hashes"] = sorted(
                {str(x) for x in raw_unit_hashes if str(x)}
            )
        for sketch_key in ("input_matrix_feature_sketch", "input_matrix_sample_sketch"):
            raw_sketch = payload.get(sketch_key)
            if isinstance(raw_sketch, (list, tuple)):
                receipt_body[sketch_key] = sorted({str(x) for x in raw_sketch if str(x)})
        if bio_count is not None:
            receipt_body["biological_unit_count"] = int(bio_count)
        self._stamp_governance_receipt_fields(
            receipt_body,
            cache_hit=cache_hit,
            cache_source_run_id=cache_source_run_id,
            cache_key_sha256=cache_key_sha256,
            execution_fingerprint=execution_fingerprint,
            failure_class=failure_class,
            defect_code=defect_code,
            timed_out=timed_out,
            returncode=returncode,
            force_retry_reason=force_retry_reason,
            loop_blocked=loop_blocked,
        )
        return receipt_body

    @staticmethod
    def _stamp_governance_receipt_fields(
        receipt_body: dict[str, Any],
        *,
        cache_hit: bool,
        cache_source_run_id: str | None,
        cache_key_sha256: str | None,
        execution_fingerprint: str | None,
        failure_class: str | None,
        defect_code: str | None,
        timed_out: bool | None,
        returncode: int | None,
        force_retry_reason: str | None,
        loop_blocked: bool,
    ) -> None:
        if cache_hit:
            receipt_body["cache_hit"] = True
        if cache_source_run_id is not None:
            receipt_body["cache_source_run_id"] = cache_source_run_id
        if cache_key_sha256 is not None:
            receipt_body["cache_key_sha256"] = cache_key_sha256
        if execution_fingerprint is not None:
            receipt_body["execution_fingerprint"] = execution_fingerprint
        if failure_class is not None:
            receipt_body["failure_class"] = failure_class
        if defect_code is not None:
            receipt_body["defect_code"] = defect_code
        if timed_out is not None:
            receipt_body["timed_out"] = bool(timed_out)
        if returncode is not None:
            receipt_body["returncode"] = int(returncode)
        if force_retry_reason is not None:
            receipt_body["force_retry_reason"] = force_retry_reason
        if loop_blocked:
            receipt_body["loop_blocked"] = True

    def _record_run_dependency_edges(
        self,
        conn: Any,
        *,
        request: ExecutionRequest,
        run_id: str,
        all_input_aids: tuple[str, ...],
        all_output_aids: tuple[str, ...],
        skip_output_artifact_edges: bool = False,
        cache_source_run_id: str | None = None,
    ) -> None:
        for in_aid in all_input_aids:
            add_dependency_edge(
                conn,
                session_id=request.session_id,
                source_kind="artifact",
                source_id=in_aid,
                target_kind="run",
                target_id=run_id,
                edge_use="compute",
            )
        if request.parent_run_id:
            add_dependency_edge(
                conn,
                session_id=request.session_id,
                source_kind="run",
                source_id=request.parent_run_id,
                target_kind="run",
                target_id=run_id,
                edge_use="compute",
            )
        if skip_output_artifact_edges:
            if cache_source_run_id and cache_source_run_id != request.parent_run_id:
                add_dependency_edge(
                    conn,
                    session_id=request.session_id,
                    source_kind="run",
                    source_id=cache_source_run_id,
                    target_kind="run",
                    target_id=run_id,
                    edge_use="compute",
                )
        else:
            for out_aid in all_output_aids:
                add_dependency_edge(
                    conn,
                    session_id=request.session_id,
                    source_kind="run",
                    source_id=run_id,
                    target_kind="artifact",
                    target_id=out_aid,
                    edge_use="compute",
                )
        if request.aim_id:
            add_dependency_edge(
                conn,
                session_id=request.session_id,
                source_kind="run",
                source_id=run_id,
                target_kind="aim",
                target_id=request.aim_id,
                edge_use="compute",
            )

    def _check_cache_commit(
        self,
        conn: sqlite3.Connection,
        request: ExecutionRequest,
        receipt: dict[str, Any],
        source_node: str | None,
    ) -> None:
        """Recheck visibility, invalidation and output bytes inside the committing snapshot."""
        if not request.use_cache or request.purpose == "confirmatory":
            raise PermissionError("Cache delivery requires explicit exploratory reuse")
        hit = lookup_cached_run(
            workspace=self.workspace,
            ledger=self.ledger,
            dag=self.dag,
            session_id=request.session_id,
            branch_id=request.branch_id,
            kernel_id=request.kernel_id,
            cache_key_sha256=str(receipt.get("cache_key_sha256")),
            conn=conn,
        )
        if (
            hit is None
            or hit.source_run_id != receipt.get("cache_source_run_id")
            or hit.source_dag_node_sha256 != source_node
            or hit.result_sha256 != receipt["result_sha256"]
            or hit.calibration_status != receipt["calibration_status"]
        ):
            raise PermissionError("Stale or substituted cache origin at commit")

    def _check_run_commit(
        self,
        conn: sqlite3.Connection,
        request: ExecutionRequest,
        plan_id: str,
        plan_sha256: str,
        auto_plan_body: dict[str, Any] | None,
    ) -> None:
        self.ledger._verify_snapshot(conn)
        self._assert_branch_active(request.session_id, request.branch_id, conn=conn)
        if request.plan_id is not None:
            plan = self.ledger.require_current_plan(
                conn, session_id=request.session_id, plan_id=plan_id, frozen=True
            )
            self._verify_frozen_plan_fields(plan, parse_strict_json(plan["plan_json"]), request)
            if plan["plan_sha256"] != plan_sha256 or plan_id != request.plan_id:
                raise PermissionError("Frozen plan mismatch at commit")
            if request.purpose == "confirmatory":
                self.ledger.require_current_approvals(conn, plan=plan)
        else:
            body = _canonical_plan_body(request, plan_id=plan_id)
            if request.execution_lane == "tier2_exploratory":
                body["code_sha256"] = hashlib.sha256(
                    (request.inline_code or "").encode()
                ).hexdigest()
            if (
                request.purpose == "confirmatory"
                or auto_plan_body != body
                or sha256_json(body) != plan_sha256
            ):
                raise PermissionError("Invalid automatic plan at commit")

    def _record_run(
        self,
        *,
        request: ExecutionRequest,
        run_id: str,
        plan_id: str,
        plan_sha256: str,
        calibration_status: Literal["uncalibrated_L1", "operator_acknowledged_L1"],
        status: Literal["completed", "failed", "abstained", "cancelled"],
        backend: str,
        evidence_tier: Literal["none", "L1"],
        payload: dict[str, Any],
        error: str | None,
        auto_plan_body: dict[str, Any] | None = None,
        cache_hit: bool = False,
        cache_source_run_id: str | None = None,
        cache_source_dag_node: str | None = None,
        cache_key_sha256: str | None = None,
        execution_fingerprint: str | None = None,
        failure_class: str | None = None,
        defect_code: str | None = None,
        timed_out: bool | None = None,
        returncode: int | None = None,
        force_retry_reason: str | None = None,
        loop_blocked: bool = False,
        skip_output_artifact_edges: bool = False,
    ) -> ExecutionResult:
        now = utc_now_iso()
        all_input_aids = self._collect_run_input_artifact_ids(request, payload)
        all_output_aids = self._collect_run_output_artifact_ids(payload)
        receipt_body = self._build_receipt_body(
            request=request,
            run_id=run_id,
            plan_id=plan_id,
            calibration_status=calibration_status,
            status=status,
            evidence_tier=evidence_tier,
            payload=payload,
            error=error,
            all_input_aids=all_input_aids,
            now=now,
            cache_hit=cache_hit,
            cache_source_run_id=cache_source_run_id,
            cache_key_sha256=cache_key_sha256,
            execution_fingerprint=execution_fingerprint,
            failure_class=failure_class,
            defect_code=defect_code,
            timed_out=timed_out,
            returncode=returncode,
            force_retry_reason=force_retry_reason,
            loop_blocked=loop_blocked,
        )
        receipt_body["plan_sha256"] = plan_sha256
        receipt_sha = sha256_json(receipt_body)
        ledger_status = "completed" if status == "completed" else "failed"
        if status == "cancelled":
            ledger_status = "cancelled"
        obj_digest = self.dag.store_bytes(canonical_json_bytes(payload))
        extra_parents = (cache_source_dag_node,) if cache_source_dag_node else ()
        staged: StagedDagRecord | None = None
        try:
            with self.ledger.transaction() as conn:
                self._check_run_commit(conn, request, plan_id, plan_sha256, auto_plan_body)
                if cache_hit:
                    self._check_cache_commit(conn, request, receipt_body, cache_source_dag_node)
                elif status == "completed" and request.execution_lane == "tier1_curated":
                    all_output_aids = self.ledger.check_curated_outputs(
                        conn, run_id, all_output_aids
                    )
                parent_dag_nodes = self._resolve_parent_dag_nodes(
                    session_id=request.session_id,
                    parent_run_id=request.parent_run_id,
                    input_aids=all_input_aids,
                    branch_id=request.branch_id,
                    extra_parent_nodes=extra_parents,
                    conn=conn,
                )
                existing_plan = conn.execute(
                    "SELECT 1 FROM plans WHERE plan_id = ?", (plan_id,)
                ).fetchone()
                if existing_plan is None:
                    auto_body = (
                        dict(auto_plan_body)
                        if auto_plan_body is not None
                        else _canonical_plan_body(request, plan_id=plan_id)
                    )
                    conn.execute(
                        "INSERT INTO plans (plan_id, session_id, aim_id, branch_id, purpose, "
                        "execution_lane, kernel_id, calibration_status, plan_json, plan_sha256, "
                        "clinical_release_allowed, created_at) "
                        "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)",
                        (
                            plan_id,
                            request.session_id,
                            request.aim_id,
                            request.branch_id,
                            request.purpose,
                            request.execution_lane,
                            request.kernel_id,
                            calibration_status,
                            canonical_json_str(auto_body),
                            plan_sha256,
                            now,
                        ),
                    )
                    self.ledger.append_event(
                        conn,
                        session_id=request.session_id,
                        kind="plan_auto_recorded",
                        payload={
                            "plan_id": plan_id,
                            "plan_sha256": plan_sha256,
                            "aim_id": request.aim_id,
                            "branch_id": request.branch_id,
                            "purpose": request.purpose,
                            "calibration_status": calibration_status,
                            "retirement_policy": RETIREMENT_POLICY,
                        },
                    )
                conn.execute(
                    "INSERT INTO runs (run_id, session_id, plan_id, plan_sha256, status, backend, "
                    "tasks_json, receipt_json, receipt_sha256, evidence_tier, "
                    "clinical_release_allowed, created_at, updated_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?, ?)",
                    (
                        run_id,
                        request.session_id,
                        plan_id,
                        plan_sha256,
                        ledger_status,
                        backend,
                        canonical_json_str(
                            [
                                {
                                    "step": request.step_name or request.kernel_id,
                                    "kernel_id": request.kernel_id,
                                    "status": status,
                                }
                            ]
                        ),
                        canonical_json_str(receipt_body),
                        receipt_sha,
                        evidence_tier,
                        now,
                        now,
                    ),
                )
                staged = self.dag.begin_staged_record(
                    kind=f"run_{status}",
                    payload=receipt_body,
                    parents=parent_dag_nodes,
                    object_digests=(obj_digest,),
                )
                dag_node_sha = staged.node_sha
                run_event_payload: dict[str, Any] = {
                    "run_id": run_id,
                    "plan_id": plan_id,
                    "plan_sha256": plan_sha256,
                    "branch_id": request.branch_id,
                    "receipt_sha256": receipt_sha,
                    "dag_node_sha256": dag_node_sha,
                    "status": status,
                    "evidence_tier": evidence_tier,
                    "calibration_status": calibration_status,
                    "retirement_policy": RETIREMENT_POLICY,
                }
                if request.parent_run_id:
                    run_event_payload["parent_run_id"] = request.parent_run_id
                if request.step_name:
                    run_event_payload["step_name"] = request.step_name
                if cache_hit:
                    run_event_payload["cache_hit"] = True
                    if cache_source_run_id:
                        run_event_payload["cache_source_run_id"] = cache_source_run_id
                if loop_blocked:
                    run_event_payload["loop_blocked"] = True
                self.ledger.append_event(
                    conn,
                    session_id=request.session_id,
                    kind=f"run_{status}",
                    payload=run_event_payload,
                )
                self._record_run_dependency_edges(
                    conn,
                    request=request,
                    run_id=run_id,
                    all_input_aids=all_input_aids,
                    all_output_aids=all_output_aids,
                    skip_output_artifact_edges=skip_output_artifact_edges,
                    cache_source_run_id=cache_source_run_id,
                )
                # Event and edge writers can run after initial validation. Recheck the
                # same files at the last SQL barrier, including a cache delivery.
                if status == "completed" and request.execution_lane == "tier1_curated":
                    self.ledger.check_curated_outputs(
                        conn,
                        cache_source_run_id if cache_hit and cache_source_run_id else run_id,
                        all_output_aids,
                        published=cache_hit,
                    )
            dag_node_sha = staged.commit()
        except Exception:
            if staged is not None:
                staged.abort()
            raise
        return ExecutionResult(
            run_id=run_id,
            plan_id=plan_id,
            execution_lane=request.execution_lane,
            status=status,
            calibration_status=calibration_status,
            evidence_tier=evidence_tier,
            execution_receipt_sha256=receipt_sha,
            dag_node_sha256=dag_node_sha,
            payload=payload,
            error=error,
            cache_hit=cache_hit,
            cache_source_run_id=cache_source_run_id,
        )

    def freeze_plan(self, request: ExecutionRequest) -> dict[str, Any]:
        """Freeze an immutable execution plan in SQLite + DAG prior to approval/fit."""
        request = ExecutionRequest.model_validate(request)
        if request.execution_lane != "tier1_curated":
            raise ValueError("freeze_plan requires execution_lane='tier1_curated'")
        if request.use_cache and request.purpose == "confirmatory":
            raise ValueError("use_cache=True is forbidden for confirmatory plans")
        if request.purpose == "confirmatory" and not request.aim_id:
            raise ValueError("Confirmatory plan freeze requires a non-null aim_id")
        spec = get_kernel(request.kernel_id)
        cal_status = _resolve_plan_calibration_status(
            kernel_id=spec.kernel_id,
            design_regime=request.design_regime,
            parameters=request.parameters,
            operator_acknowledged_l1=request.operator_acknowledged_l1,
        )
        plan_id = request.plan_id or f"plan-{uuid.uuid4().hex[:16]}"
        body = _canonical_plan_body(request, plan_id=plan_id)
        now = utc_now_iso()
        staged: StagedDagRecord | None = None
        try:
            with self.ledger.transaction() as conn:
                self._validate_branch_execution_inputs(request, check_aim=True, conn=conn)
                _, _, body["predecessor_sha256"] = self.ledger._verify_snapshot(conn)
                plan_sha = sha256_json(body)
                conn.execute(
                    "INSERT INTO plans (plan_id, session_id, aim_id, branch_id, purpose, "
                    "execution_lane, kernel_id, calibration_status, plan_json, plan_sha256, "
                    "clinical_release_allowed, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 0, ?)",
                    (
                        plan_id,
                        request.session_id,
                        request.aim_id,
                        request.branch_id,
                        request.purpose,
                        request.execution_lane,
                        request.kernel_id,
                        cal_status,
                        canonical_json_str(body),
                        plan_sha,
                        now,
                    ),
                )
                self.ledger.append_event(
                    conn,
                    session_id=request.session_id,
                    kind="plan_frozen",
                    payload={
                        "plan_id": plan_id,
                        "plan_sha256": plan_sha,
                        "kernel_id": spec.kernel_id,
                        "aim_id": request.aim_id,
                        "branch_id": request.branch_id,
                        "purpose": request.purpose,
                        "calibration_status": cal_status,
                        "retirement_policy": RETIREMENT_POLICY,
                    },
                )
                staged = self.dag.begin_staged_record(
                    kind="plan_frozen",
                    payload={
                        "plan_id": plan_id,
                        "plan_sha256": plan_sha,
                        "kernel_id": spec.kernel_id,
                        "aim_id": request.aim_id,
                        "branch_id": request.branch_id,
                        "purpose": request.purpose,
                        "calibration_status": cal_status,
                        "retirement_policy": RETIREMENT_POLICY,
                    },
                )
            staged.commit()
        except Exception:
            if staged is not None:
                staged.abort()
            raise
        return {
            "plan_id": plan_id,
            "plan_sha256": plan_sha,
            "kernel_id": spec.kernel_id,
            "calibration_status": cal_status,
            "clinical_release_allowed": False,
        }

    def _verify_frozen_plan_fields(
        self, prow: sqlite3.Row, parsed_plan: dict[str, Any], request: ExecutionRequest
    ) -> tuple[str, dict[str, Any]]:
        if str(prow["kernel_id"]) != request.kernel_id or (
            str(prow["session_id"]) != request.session_id
        ):
            raise ValueError("Frozen plan_id does not match requested session/kernel")
        if str(prow["branch_id"]) != request.branch_id:
            raise PermissionError("Frozen plan_id belongs to a different branch_id")
        if str(prow["execution_lane"]) != request.execution_lane:
            raise PermissionError("Frozen plan_id belongs to a different execution_lane")
        if str(prow["purpose"]) == "confirmatory" and (
            prow["aim_id"] is None or request.aim_id is None
        ):
            raise PermissionError("Confirmatory execution requires a plan bound to aim_id")
        if (prow["aim_id"] is None) != (request.aim_id is None) or (
            prow["aim_id"] is not None and str(prow["aim_id"]) != str(request.aim_id)
        ):
            raise PermissionError("Frozen plan_id belongs to a different aim_id")
        stored_sha = str(prow["plan_sha256"])
        if sha256_json(parsed_plan) != stored_sha:
            raise PermissionError("Stored plan_json digest mismatch")
        if (
            parsed_plan.get("branch_id") != request.branch_id
            or parsed_plan.get("execution_lane") != request.execution_lane
        ):
            raise PermissionError("Execution request diverges from frozen plan branch/lane")
        if (
            parsed_plan.get("design_regime") != request.design_regime
            or str(prow["purpose"]) != request.purpose
        ):
            raise PermissionError("Execution request diverges from frozen plan purpose/regime")
        if parsed_plan.get("operator_acknowledged_l1") is not request.operator_acknowledged_l1:
            raise PermissionError(
                "Execution request operator_acknowledged_l1 diverges from frozen plan"
            )
        if parsed_plan.get("parent_run_id") != request.parent_run_id:
            raise PermissionError("Frozen plan parent_run_id mutation rejected")
        if tuple(parsed_plan.get("input_artifact_ids") or ()) != tuple(request.input_artifact_ids):
            raise PermissionError("Frozen plan input_artifact_ids mutation rejected")
        frozen_params = dict(parsed_plan.get("parameters") or {})
        if request.parameters and sha256_json(request.parameters) != sha256_json(frozen_params):
            raise PermissionError("Frozen plan parameter mutation rejected")
        expected = _canonical_plan_body(request, plan_id=str(request.plan_id))
        expected["parameters"] = frozen_params
        expected["predecessor_sha256"] = parsed_plan.get("predecessor_sha256")
        if sha256_json(expected) != stored_sha:
            raise PermissionError("Frozen plan mutation or retired policy rejected")
        return stored_sha, frozen_params

    def _load_and_verify_frozen_plan(
        self, request: ExecutionRequest
    ) -> tuple[str, str, dict[str, Any], str]:
        if request.plan_id is None:
            raise PermissionError("Confirmatory execution requires a frozen plan_id")
        with self.ledger.transaction() as conn:
            prow = conn.execute(
                "SELECT plan_sha256, kernel_id, session_id, branch_id, execution_lane, "
                "aim_id, purpose, calibration_status, plan_json FROM plans WHERE plan_id = ?",
                (request.plan_id,),
            ).fetchone()
            if prow is None:
                raise ValueError(f"Unknown frozen plan_id: {request.plan_id}")
            parsed_plan = parse_strict_json(str(prow["plan_json"]))
            if not isinstance(parsed_plan, dict):
                raise ValueError("Corrupt stored plan_json")
            stored_sha, frozen_params = self._verify_frozen_plan_fields(prow, parsed_plan, request)
            if request.use_cache and str(prow["purpose"]) == "confirmatory":
                raise PermissionError("use_cache=True is forbidden for confirmatory plans")
            self.ledger._verify_snapshot(conn)
            plan = self.ledger.require_current_plan(
                conn, session_id=request.session_id, plan_id=request.plan_id, frozen=True
            )
            if request.purpose == "confirmatory":
                self.ledger.require_current_approvals(conn, plan=plan)
        return request.plan_id, stored_sha, frozen_params, str(prow["calibration_status"])

    _BINDING_KEYS = frozenset(
        {
            "expression",
            "expressions",
            "metadata",
            "effective_lengths",
            "layer",
            "measurement_class",
            "batch_columns",
            "unit_column",
            "section_column",
            "arm_column",
            "donor_column",
            "counts_table",
            "study_tables",
            "study_table_ids",
            "table_id",
            "regulon_weights",
            "lr_pairs",
            "covariates",
            "control_genes",
        }
    )

    def _validate_kernel_parameters(self, kernel_id: str, params: dict[str, Any]) -> None:
        spec = get_kernel(kernel_id)
        if spec.parameter_model is None or not params:
            return
        excluded = {p.name for p in spec.input_ports} | self._BINDING_KEYS
        param_only = {k: v for k, v in params.items() if k not in excluded}
        try:
            spec.parameter_model.model_validate(param_only)
        except ValidationError as exc:
            raise ValueError(f"Invalid parameters for kernel {kernel_id!r}: {exc}") from exc

    def _verify_payload_input_artifacts(
        self, *, session_id: str, branch_id: str, payload: dict[str, Any]
    ) -> None:
        raw_payload_inputs = payload.get("input_artifact_ids")
        if not isinstance(raw_payload_inputs, (list, tuple)) or not raw_payload_inputs:
            return
        with self.ledger.transaction() as conn:
            for item in raw_payload_inputs:
                aid = str(item).strip()
                if not aid:
                    continue
                if not _SAFE_ARTIFACT_ID_RE.fullmatch(aid):
                    raise PermissionError(f"Invalid artifact_id format: {aid!r}")
                if not self.ledger.is_artifact_visible_on_branch(
                    session_id, branch_id, aid, conn=conn
                ):
                    raise PermissionError(
                        f"Output-bound input artifact {aid!r} is not visible on branch "
                        f"{branch_id!r} in session {session_id!r}"
                    )

    def _check_failure_memory_guard(
        self,
        *,
        request: ExecutionRequest,
        input_res: InputFingerprintResolution,
        inline_code_sha256: str | None = None,
    ) -> tuple[str | None, FailureLoopCheckResult | None]:
        if not input_res.resolved:
            return None, None
        exec_fp = compute_failure_fingerprint(
            kernel_id=request.kernel_id,
            canonical_parameters=input_res.canonical_parameters,
            resolved_input_sha256s=input_res.resolved_input_sha256s,
            execution_lane=request.execution_lane,
            inline_code_sha256=inline_code_sha256,
            language=request.language if request.execution_lane == "tier2_exploratory" else None,
        )
        loop_check = match_deterministic_failure_loop(
            self.ledger,
            session_id=request.session_id,
            branch_id=request.branch_id,
            kernel_id=request.kernel_id,
            canonical_parameters=input_res.canonical_parameters,
            resolved_input_sha256s=input_res.resolved_input_sha256s,
            execution_lane=request.execution_lane,
            inline_code_sha256=inline_code_sha256,
            language=request.language if request.execution_lane == "tier2_exploratory" else None,
            force_retry_reason=_clean_retry_reason(request.force_retry_reason),
        )
        return exec_fp, loop_check

    def _record_loop_blocked_run(
        self,
        *,
        request: ExecutionRequest,
        run_id: str,
        plan_id: str,
        plan_sha256: str,
        calibration_status: Literal["uncalibrated_L1", "operator_acknowledged_L1"],
        exec_fp: str,
        loop_check: FailureLoopCheckResult,
        auto_plan_body: dict[str, Any] | None,
    ) -> ExecutionResult:
        payload: dict[str, Any] = {
            "kernel_id": request.kernel_id,
            "blocked_by_failure_memory": True,
            "error_code": "DETERMINISTIC_FAILURE_LOOP_BLOCKED",
            "execution_fingerprint": exec_fp,
            "decision": loop_check.decision,
            "prior_match_count": loop_check.prior_match_count,
            "same_branch_match_count": loop_check.same_branch_match_count,
            "cross_branch_match_count": loop_check.cross_branch_match_count,
            "prior_run_ids": [m.run_id for m in loop_check.prior_matches],
            "prior_branches": sorted({m.branch_id for m in loop_check.prior_matches}),
            "override_hint": (
                "Provide a non-empty force_retry_reason to override after fixing the cause."
            ),
        }
        return self._record_run(
            request=request,
            run_id=run_id,
            plan_id=plan_id,
            plan_sha256=plan_sha256,
            calibration_status=calibration_status,
            status="failed",
            backend="failure_memory_guard",
            evidence_tier="none",
            payload=payload,
            error=loop_check.message,
            auto_plan_body=auto_plan_body,
            execution_fingerprint=exec_fp,
            failure_class="deterministic",
            defect_code="deterministic_failure_loop_blocked",
            force_retry_reason=_clean_retry_reason(request.force_retry_reason),
            loop_blocked=True,
        )

    def _try_tier1_cache_hit(
        self,
        *,
        request: ExecutionRequest,
        run_id: str,
        plan_id: str,
        plan_sha256: str,
        exec_params: dict[str, Any],
        cal_status: Literal["uncalibrated_L1", "operator_acknowledged_L1"],
        input_res: InputFingerprintResolution,
        exec_fp: str | None,
        auto_plan_body: dict[str, Any] | None,
    ) -> tuple[str | None, ExecutionResult | None]:
        if not input_res.resolved or not has_explicit_stochastic_seed(
            request.kernel_id, exec_params
        ):
            return None, None
        cache_key = compute_tier1_cache_key(
            kernel_id=request.kernel_id,
            design_regime=request.design_regime,
            calibration_status=cal_status,
            operator_acknowledged_l1=request.operator_acknowledged_l1,
            canonical_parameters=input_res.canonical_parameters,
            resolved_input_sha256s=input_res.resolved_input_sha256s,
        )
        if not request.use_cache or request.purpose == "confirmatory":
            return cache_key, None
        hit = lookup_cached_run(
            workspace=self.workspace,
            ledger=self.ledger,
            dag=self.dag,
            session_id=request.session_id,
            branch_id=request.branch_id,
            kernel_id=request.kernel_id,
            cache_key_sha256=cache_key,
        )
        if hit is None or hit.calibration_status != cal_status:
            return cache_key, None
        res = self._record_run(
            request=request,
            run_id=run_id,
            plan_id=plan_id,
            plan_sha256=plan_sha256,
            calibration_status=hit.calibration_status,
            status="completed",
            backend="tier1_cache",
            evidence_tier="L1",
            payload=hit.payload,
            error=None,
            auto_plan_body=auto_plan_body,
            cache_hit=True,
            cache_source_run_id=hit.source_run_id,
            cache_source_dag_node=hit.source_dag_node_sha256,
            cache_key_sha256=cache_key,
            execution_fingerprint=exec_fp,
            force_retry_reason=_clean_retry_reason(request.force_retry_reason),
            skip_output_artifact_edges=True,
        )
        return cache_key, res

    def _record_tier1_failure(
        self,
        *,
        request: ExecutionRequest,
        run_id: str,
        plan_id: str,
        plan_sha256: str,
        calibration_status: Literal["uncalibrated_L1", "operator_acknowledged_L1"],
        status: Literal["failed", "abstained"],
        payload: dict[str, Any],
        error: str,
        auto_plan_body: dict[str, Any] | None,
        exec_fp: str | None,
        cache_key: str | None,
    ) -> ExecutionResult:
        cls_res = classify_failure(status=status, backend="tier1_python", error=error)
        return self._record_run(
            request=request,
            run_id=run_id,
            plan_id=plan_id,
            plan_sha256=plan_sha256,
            calibration_status=calibration_status,
            status=status,
            backend="tier1_python",
            evidence_tier="none",
            payload=payload,
            error=error,
            auto_plan_body=auto_plan_body,
            cache_key_sha256=cache_key,
            execution_fingerprint=exec_fp,
            failure_class=cls_res.failure_class,
            defect_code=cls_res.suggested_defect_code,
            force_retry_reason=_clean_retry_reason(request.force_retry_reason),
        )

    def execute_tier1(self, request: ExecutionRequest) -> ExecutionResult:
        """Execute a Tier 1 curated kernel and record receipt + DAG regardless of outcome."""
        request = ExecutionRequest.model_validate(request)
        if request.execution_lane != "tier1_curated":
            raise ValueError("execute_tier1 requires execution_lane='tier1_curated'")
        if request.use_cache and request.purpose == "confirmatory":
            raise PermissionError("use_cache=True is forbidden for confirmatory execution")
        self._validate_branch_execution_inputs(request, check_aim=(request.plan_id is None))
        spec = get_kernel(request.kernel_id)
        run_id = f"run-{uuid.uuid4().hex[:16]}"
        auto_plan_body: dict[str, Any] | None = None
        if request.plan_id is not None:
            plan_id, plan_sha, exec_params, cal_status_str = self._load_and_verify_frozen_plan(
                request
            )
            if cal_status_str not in ("uncalibrated_L1", "operator_acknowledged_L1"):
                raise PermissionError(RETIRED)
            cal_status: Literal["uncalibrated_L1", "operator_acknowledged_L1"] = (
                "operator_acknowledged_L1"
                if request.operator_acknowledged_l1
                else "uncalibrated_L1"
            )
            if exec_params:
                frozen_exec_req = request.model_copy(update={"parameters": exec_params})
                self._validate_branch_execution_inputs(frozen_exec_req, check_aim=False)
        else:
            if request.purpose == "confirmatory":
                raise PermissionError(
                    "Confirmatory execution requires a frozen plan_id with dual Ed25519 approvals"
                )
            cal_status = _resolve_plan_calibration_status(
                kernel_id=spec.kernel_id,
                design_regime=request.design_regime,
                parameters=request.parameters,
                operator_acknowledged_l1=request.operator_acknowledged_l1,
            )
            plan_id = f"plan-{uuid.uuid4().hex[:16]}"
            plan_body = _canonical_plan_body(request, plan_id=plan_id)
            plan_sha = sha256_json(plan_body)
            auto_plan_body = plan_body
            exec_params = dict(request.parameters)

        input_res = resolve_execution_inputs(
            workspace=self.workspace,
            ledger=self.ledger,
            session_id=request.session_id,
            branch_id=request.branch_id,
            execution_lane="tier1_curated",
            kernel_id=spec.kernel_id,
            parameters=exec_params,
            input_artifact_ids=request.input_artifact_ids,
        )
        exec_fp, loop_check = self._check_failure_memory_guard(request=request, input_res=input_res)
        is_frozen_confirmatory = request.plan_id is not None and request.purpose == "confirmatory"
        if (
            not is_frozen_confirmatory
            and loop_check is not None
            and loop_check.blocked
            and exec_fp is not None
        ):
            return self._record_loop_blocked_run(
                request=request,
                run_id=run_id,
                plan_id=plan_id,
                plan_sha256=plan_sha,
                calibration_status=cal_status,
                exec_fp=exec_fp,
                loop_check=loop_check,
                auto_plan_body=auto_plan_body,
            )
        cache_key, cached_res = self._try_tier1_cache_hit(
            request=request,
            run_id=run_id,
            plan_id=plan_id,
            plan_sha256=plan_sha,
            exec_params=exec_params,
            cal_status=cal_status,
            input_res=input_res,
            exec_fp=exec_fp,
            auto_plan_body=auto_plan_body,
        )
        if cached_res is not None:
            return cached_res

        handler = self._tier1_handlers.get(spec.kernel_id)
        if handler is None:
            return self._record_tier1_failure(
                request=request,
                run_id=run_id,
                plan_id=plan_id,
                plan_sha256=plan_sha,
                calibration_status=cal_status,
                status="failed",
                payload={"kernel_id": spec.kernel_id},
                error=f"No execution handler bound for kernel {spec.kernel_id!r}",
                auto_plan_body=auto_plan_body,
                exec_fp=exec_fp,
                cache_key=cache_key,
            )

        if is_frozen_confirmatory:
            # Input resolution can be long. Recheck live authority immediately before use.
            self._load_and_verify_frozen_plan(request)
        token = _CURRENT_SESSION_ID.set(request.session_id)
        branch_token = _CURRENT_BRANCH_ID.set(request.branch_id)
        try:
            self._validate_kernel_parameters(spec.kernel_id, exec_params)
            with self.ledger.curated_output_attempt(run_id):
                output = handler(**exec_params)
                declared = self._collect_run_output_artifact_ids(output)
                if declared:
                    with self.ledger.transaction() as conn:
                        self.ledger.check_curated_outputs(conn, run_id, declared)
        except Exception as exc:
            return self._record_tier1_failure(
                request=request,
                run_id=run_id,
                plan_id=plan_id,
                plan_sha256=plan_sha,
                calibration_status=cal_status,
                status="failed",
                payload={"kernel_id": spec.kernel_id},
                error=f"{type(exc).__name__}: {exc}",
                auto_plan_body=auto_plan_body,
                exec_fp=exec_fp,
                cache_key=cache_key,
            )
        finally:
            _CURRENT_BRANCH_ID.reset(branch_token)
            _CURRENT_SESSION_ID.reset(token)

        self._verify_payload_input_artifacts(
            session_id=request.session_id, branch_id=request.branch_id, payload=output
        )

        if _is_bulk_de_uncalibrated_execution(
            kernel_id=spec.kernel_id,
            exec_params=exec_params,
            payload=output,
        ):
            effective_ack_l1 = (
                request.operator_acknowledged_l1 or cal_status == "operator_acknowledged_L1"
            )
            if request.purpose == "confirmatory" and not effective_ack_l1:
                return self._record_tier1_failure(
                    request=request,
                    run_id=run_id,
                    plan_id=plan_id,
                    plan_sha256=plan_sha,
                    calibration_status="uncalibrated_L1",
                    status="abstained",
                    payload=output,
                    error=(
                        "bulk_de confirmatory calibrated_L2 requires COUNT-1 verified "
                        "raw_integer_counts with negative_binomial_irls_lrt"
                    ),
                    auto_plan_body=auto_plan_body,
                    exec_fp=exec_fp,
                    cache_key=cache_key,
                )
            cal_status = "operator_acknowledged_L1" if effective_ack_l1 else "uncalibrated_L1"

        return self._record_run(
            request=request,
            run_id=run_id,
            plan_id=plan_id,
            plan_sha256=plan_sha,
            calibration_status=cal_status,
            status="completed",
            backend="tier1_python",
            evidence_tier="L1",
            payload=output,
            error=None,
            auto_plan_body=auto_plan_body,
            cache_key_sha256=cache_key,
            execution_fingerprint=exec_fp,
            force_retry_reason=_clean_retry_reason(request.force_retry_reason),
        )

    def _check_no_symlinks_under(self, base: Path, parts: tuple[str, ...], aid: str) -> None:
        probe = base
        for part in parts:
            if part in ("", "."):
                continue
            probe = probe / part
            if probe.is_symlink():
                raise PermissionError(f"Symlink artifact disallowed: {aid}")

    def _resolve_workspace_artifact_src(
        self, rel_path: str, aid: str, *, session_id: str | None = None
    ) -> Path:
        if not rel_path or not rel_path.strip() or "\x00" in rel_path:
            raise PermissionError(f"Empty or invalid artifact path disallowed: {aid}")
        raw = Path(rel_path)
        if ".." in raw.parts:
            raise PermissionError(f"Parent traversal ('..') disallowed in artifact path: {aid}")
        if not raw.is_absolute():
            self._check_no_symlinks_under(self.workspace, raw.parts, aid)
            candidate = self.workspace / raw
        else:
            candidate = raw
            if raw.is_relative_to(self.workspace):
                self._check_no_symlinks_under(
                    self.workspace, raw.relative_to(self.workspace).parts, aid
                )
            else:
                if not raw.resolve().is_relative_to(self.workspace):
                    raise PermissionError(f"Artifact path escapes workspace: {aid}")
                cur = raw
                while cur != cur.parent and cur.resolve() != self.workspace:
                    if cur.is_symlink():
                        raise PermissionError(f"Symlink artifact disallowed: {aid}")
                    cur = cur.parent
        resolved = candidate.resolve()
        if not resolved.is_relative_to(self.workspace):
            raise PermissionError(f"Artifact path escapes workspace: {aid}")
        rel = resolved.relative_to(self.workspace)
        self._check_no_symlinks_under(self.workspace, rel.parts, aid)
        if any(
            part.casefold() in _MANAGED_STATE_NAMES_FOLDED for part in rel.parts
        ) and not _is_allowed_managed_artifact_rel(rel, session_id):
            raise PermissionError(f"Managed custody or daemon state artifact disallowed: {aid}")
        return resolved

    def _fetch_staged_artifact_rows(
        self,
        session_id: str,
        artifact_ids: tuple[str, ...],
        *,
        branch_id: str | None = None,
    ) -> list[tuple[str, dict[str, Any]]]:
        ordered: list[str] = []
        seen_aids: set[str] = set()
        for aid in artifact_ids:
            if aid in seen_aids:
                continue
            seen_aids.add(aid)
            if not _SAFE_ARTIFACT_ID_RE.fullmatch(aid):
                raise PermissionError(f"Invalid artifact_id format: {aid!r}")
            ordered.append(aid)
        if not ordered:
            return []
        branch_id = branch_id if branch_id is not None else f"{session_id}:main"
        fetched: list[tuple[str, dict[str, Any]]] = []
        with self.ledger.transaction() as conn:
            for aid in ordered:
                if not self.ledger.is_artifact_visible_on_branch(
                    session_id, branch_id, aid, conn=conn
                ):
                    raise PermissionError(
                        f"Artifact {aid!r} is not visible on branch {branch_id!r} "
                        f"in session {session_id!r}"
                    )
                row = conn.execute(
                    "SELECT relative_path, sha256, format, measurement_class, "
                    "count_1_verified, source_lane FROM artifacts "
                    "WHERE session_id = ? AND artifact_id = ?",
                    (session_id, aid),
                ).fetchone()
                if row is None:
                    raise KeyError(f"Unknown artifact {aid!r} in session {session_id!r}")
                fetched.append((aid, dict(row)))
        return fetched

    @staticmethod
    def _copy_verified_staged_file(src: Path, dst: Path, *, expected_sha256: str, aid: str) -> None:
        stage_file_cow_verified(src, dst, expected_sha256=expected_sha256, label=aid)

    def _stage_oci_inputs(
        self,
        staging_dir: Path,
        session_id: str,
        artifact_ids: tuple[str, ...],
        *,
        branch_id: str | None = None,
    ) -> list[str]:
        staging_dir.chmod(0o755)
        shutil.copy2(_GUEST_LAUNCH_SRC, staging_dir / "_guest_launch.py")
        (staging_dir / "_guest_launch.py").chmod(0o444)
        staged: list[str] = []
        manifest_entries: list[dict[str, Any]] = []
        rows = self._fetch_staged_artifact_rows(session_id, artifact_ids, branch_id=branch_id)
        if rows:
            data_dir = staging_dir / "data"
            data_dir.mkdir(mode=0o755, exist_ok=True)
            data_dir.chmod(0o755)
            data_root = data_dir.resolve()
            for aid, row_meta in rows:
                src = self._resolve_workspace_artifact_src(
                    str(row_meta["relative_path"]), aid, session_id=session_id
                )
                dst = data_root / f"{aid}{src.suffix}"
                if dst.parent != data_root or dst.is_symlink():
                    raise PermissionError(f"Staged path escapes staging directory: {aid}")
                self._copy_verified_staged_file(
                    src, dst, expected_sha256=str(row_meta["sha256"]), aid=aid
                )
                staged.append(dst.name)
                manifest_entries.append(
                    {
                        "artifact_id": aid,
                        "staged_filename": dst.name,
                        "staged_path": f"/inputs/data/{dst.name}",
                        "original_name": Path(str(row_meta["relative_path"])).name,
                        "format": str(row_meta["format"]),
                        "measurement_class": str(row_meta["measurement_class"]),
                        "count_1_verified": bool(row_meta["count_1_verified"]),
                        "sha256": str(row_meta["sha256"]),
                        "source_lane": str(row_meta["source_lane"]),
                    }
                )
        manifest_path = staging_dir / "manifest.json"
        manifest_path.write_bytes(
            canonical_json_bytes({"session_id": session_id, "inputs": manifest_entries})
        )
        manifest_path.chmod(0o444)
        return staged

    def _prepare_harvested_outputs(
        self,
        *,
        run_id: str,
        harvest_dir: Path,
        dest_root: Path,
        branch_id: str | None,
        aim_id: str | None,
    ) -> list[dict[str, Any]]:
        harvest_resolved = harvest_dir.resolve()
        dest_resolved = dest_root.resolve()
        prepared: list[dict[str, Any]] = []
        total_bytes = 0
        file_count = 0
        for item in sorted(harvest_dir.rglob("*")):
            if item.is_symlink() or not item.is_file():
                continue
            file_count += 1
            if file_count > _MAX_HARVEST_FILES:
                raise ValueError(f"Harvested Tier 2 outputs exceed {_MAX_HARVEST_FILES} file limit")
            rel_sub = item.relative_to(harvest_dir)
            if len(rel_sub.parts) > _MAX_HARVEST_DEPTH:
                raise PermissionError("Harvested output path exceeds maximum directory depth")
            self._check_no_symlinks_under(harvest_resolved, rel_sub.parts, rel_sub.as_posix())
            target = (dest_resolved / rel_sub).resolve()
            if not target.is_relative_to(dest_resolved):
                raise PermissionError("Harvested output path escapes output sandbox")
            raw_size = item.stat().st_size
            if total_bytes + raw_size > _MAX_HARVEST_BYTES:
                raise ValueError("Harvested Tier 2 outputs exceed 64 MiB custody limit")
            metadata: dict[str, Any] = {
                "run_id": run_id,
                "filename": rel_sub.as_posix(),
                "bytes": raw_size,
            }
            if branch_id:
                metadata["branch_id"] = branch_id
            if aim_id:
                metadata["aim_id"] = aim_id
            canonical_bytes: bytes | None = None
            if item.name.endswith(".plotly.json"):
                try:
                    raw_fig = parse_strict_json(item.read_bytes())
                    if not isinstance(raw_fig, dict):
                        raise ValueError("Plotly spec root must be a JSON object")
                    validated = validate_plotly_figure(raw_fig)
                    stamped = _stamp_tier2_plotly_epistemic_header(
                        validated, run_id=run_id, branch_id=branch_id, aim_id=aim_id
                    )
                    canonical_bytes = canonical_json_bytes(stamped)
                except Exception as exc:
                    raise ValueError(
                        f"Invalid harvested Plotly figure {rel_sub.as_posix()}: {exc}"
                    ) from exc
                final_size = len(canonical_bytes)
                total_bytes += final_size
                if total_bytes > _MAX_HARVEST_BYTES:
                    raise ValueError("Harvested Tier 2 outputs exceed 64 MiB custody limit")
                fmt = "plotly_json"
                measurement_class = "plot_spec"
                title_obj = (stamped.get("layout") or {}).get("title")
                title_text = (
                    str(title_obj.get("text", "")).split("<br>", 1)[0]
                    if isinstance(title_obj, dict)
                    else str(title_obj or rel_sub.stem)
                )
                metadata.update(
                    {
                        "bytes": final_size,
                        "title": title_text,
                        "evidence_level": "L1",
                        "epistemic_status": "exploratory",
                        "clinical_release_allowed": False,
                    }
                )
            else:
                final_size = raw_size
                total_bytes += final_size
                if total_bytes > _MAX_HARVEST_BYTES:
                    raise ValueError("Harvested Tier 2 outputs exceed 64 MiB custody limit")
                fmt = item.suffix.lstrip(".").lower() or "bin"
                measurement_class = "derived_result"
                schema_meta = _inspect_harvested_file_schema(item, fmt, final_size)
                if schema_meta:
                    metadata.update(schema_meta)
            prepared.append(
                {
                    "source": item,
                    "rel_sub": rel_sub,
                    "target": target,
                    "canonical_bytes": canonical_bytes,
                    "size": final_size,
                    "fmt": fmt,
                    "measurement_class": measurement_class,
                    "metadata": metadata,
                }
            )
        return prepared

    def _register_harvested_outputs(
        self,
        *,
        run_id: str,
        session_id: str,
        harvest_dir: Path,
        input_artifact_ids: tuple[str, ...] = (),
        branch_id: str | None = None,
        aim_id: str | None = None,
    ) -> list[dict[str, Any]]:
        if not harvest_dir.exists():
            return []
        dest_root = self.workspace / ".devharness-daemon" / "tier2_outputs" / run_id
        # Phase 1: validate all paths, entry count, Plotly specs/stamping, and post-stamping size
        prepared = self._prepare_harvested_outputs(
            run_id=run_id,
            harvest_dir=harvest_dir,
            dest_root=dest_root,
            branch_id=branch_id,
            aim_id=aim_id,
        )
        if not prepared:
            return []

        # Phase 2: write validated outputs to dest_root and stage in DAG before ledger registration
        staged_writes: list[dict[str, Any]] = []
        dest_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        try:
            for entry in prepared:
                target = Path(entry["target"])
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                canonical_bytes: bytes | None = entry["canonical_bytes"]
                if canonical_bytes is not None:
                    target.write_bytes(canonical_bytes)
                else:
                    shutil.copyfile(Path(entry["source"]), target)
                target.chmod(0o600)
                digest = self.dag.store_file(target)
                aid = f"t2_{uuid.uuid4().hex[:12]}"
                staged_writes.append({**entry, "artifact_id": aid, "digest": digest})
        except Exception:
            shutil.rmtree(dest_root, ignore_errors=True)
            raise

        parents = tuple((aid, "tier2_input") for aid in dict.fromkeys(input_artifact_ids) if aid)
        out_records: list[dict[str, Any]] = []
        privacy_class = "private" if self.policy.workspace_mode == "private_offline" else "public"
        for entry in staged_writes:
            target = Path(entry["target"])
            aid = str(entry["artifact_id"])
            digest = str(entry["digest"])
            self.ledger.register_artifact(
                artifact_id=aid,
                session_id=session_id,
                relative_path=target.relative_to(self.workspace).as_posix(),
                sha256=digest,
                fmt=str(entry["fmt"]),
                measurement_class=str(entry["measurement_class"]),
                count_1_verified=False,
                tainted_noncount=True,
                privacy_class=privacy_class,
                source_lane="tier2_exploratory",
                metadata=dict(entry["metadata"]),
                parents=parents,
            )
            out_records.append(
                {
                    "artifact_id": aid,
                    "filename": Path(entry["rel_sub"]).as_posix(),
                    "sha256": digest,
                    "bytes": int(entry["size"]),
                    "format": str(entry["fmt"]),
                    "measurement_class": str(entry["measurement_class"]),
                }
            )
        return out_records

    def _record_tier2_outcome(
        self,
        *,
        request: ExecutionRequest,
        run_id: str,
        plan_id: str,
        plan_sha256: str,
        calibration_status: Literal["uncalibrated_L1", "operator_acknowledged_L1"],
        status: Literal["completed", "failed", "abstained", "cancelled"],
        backend: str,
        payload: dict[str, Any],
        error: str | None,
        auto_plan_body: dict[str, Any],
        exec_fp: str | None,
        timed_out: bool = False,
        returncode: int | None = None,
    ) -> ExecutionResult:
        failure_class: str | None = None
        defect_code: str | None = None
        if status != "completed":
            cls_res = classify_failure(
                status=status,
                backend=backend,
                error=error,
                timed_out=timed_out,
                returncode=returncode,
            )
            failure_class = cls_res.failure_class
            defect_code = cls_res.suggested_defect_code
        return self._record_run(
            request=request,
            run_id=run_id,
            plan_id=plan_id,
            plan_sha256=plan_sha256,
            calibration_status=calibration_status,
            status=status,
            backend=backend,
            evidence_tier="L1" if status == "completed" else "none",
            payload=payload,
            error=error,
            auto_plan_body=auto_plan_body,
            execution_fingerprint=exec_fp,
            failure_class=failure_class,
            defect_code=defect_code,
            timed_out=timed_out,
            returncode=returncode,
            force_retry_reason=_clean_retry_reason(request.force_retry_reason),
        )

    def execute_tier2_oci(
        self,
        request: ExecutionRequest,
        *,
        on_container_created: Callable[[str, str], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> ExecutionResult:
        """Execute exploratory inline code strictly inside a hardened OCI container."""
        request = ExecutionRequest.model_validate(request)
        if request.execution_lane != "tier2_exploratory":
            raise ValueError("execute_tier2_oci requires execution_lane='tier2_exploratory'")
        if request.purpose == "confirmatory" or request.plan_id is not None:
            raise PermissionError("Tier 2 cannot execute a confirmatory or frozen plan")
        self._validate_branch_execution_inputs(request, check_aim=True)
        if "script_path" in request.parameters:
            raise ValueError(
                "Passing arbitrary workspace script_path is disallowed; supply inline_code"
            )
        if not request.inline_code or not request.inline_code.strip():
            raise ValueError("inline_code is required for Tier 2 exploratory execution")

        run_id = f"run-{uuid.uuid4().hex[:16]}"
        plan_id = f"plan-{uuid.uuid4().hex[:16]}"
        code_sha = hashlib.sha256(request.inline_code.encode("utf-8")).hexdigest()
        plan_body = _canonical_plan_body(request, plan_id=plan_id)
        plan_body["code_sha256"] = code_sha
        plan_sha = sha256_json(plan_body)
        cal_status: Literal["uncalibrated_L1", "operator_acknowledged_L1"] = (
            "operator_acknowledged_L1" if request.operator_acknowledged_l1 else "uncalibrated_L1"
        )

        input_res = resolve_execution_inputs(
            workspace=self.workspace,
            ledger=self.ledger,
            session_id=request.session_id,
            branch_id=request.branch_id,
            execution_lane="tier2_exploratory",
            kernel_id=request.kernel_id,
            parameters=request.parameters,
            input_artifact_ids=request.input_artifact_ids,
        )
        exec_fp: str | None = (
            compute_failure_fingerprint(
                kernel_id=request.kernel_id,
                canonical_parameters=input_res.canonical_parameters,
                resolved_input_sha256s=input_res.resolved_input_sha256s,
                execution_lane="tier2_exploratory",
                inline_code_sha256=code_sha,
                language=request.language,
            )
            if input_res.resolved
            else None
        )

        if cancel_event is not None and cancel_event.is_set():
            return self._record_tier2_outcome(
                request=request,
                run_id=run_id,
                plan_id=plan_id,
                plan_sha256=plan_sha,
                calibration_status=cal_status,
                status="cancelled",
                backend="oci_cancelled",
                payload={"code_sha256": code_sha},
                error="Job cancelled",
                auto_plan_body=plan_body,
                exec_fp=exec_fp,
            )

        _, loop_check = self._check_failure_memory_guard(
            request=request, input_res=input_res, inline_code_sha256=code_sha
        )
        if loop_check is not None and loop_check.blocked and exec_fp is not None:
            return self._record_loop_blocked_run(
                request=request,
                run_id=run_id,
                plan_id=plan_id,
                plan_sha256=plan_sha,
                calibration_status=cal_status,
                exec_fp=exec_fp,
                loop_check=loop_check,
                auto_plan_body=plan_body,
            )

        if request.language == "r":
            return self._record_tier2_outcome(
                request=request,
                run_id=run_id,
                plan_id=plan_id,
                plan_sha256=plan_sha,
                calibration_status=cal_status,
                status="failed",
                backend="oci_r_unsupported",
                payload={"code_sha256": code_sha, "language": "r"},
                error=(
                    "R exploratory container image is disabled until a reproducible "
                    "hash-pinned Bioconductor lockfile is locked"
                ),
                auto_plan_body=plan_body,
                exec_fp=exec_fp,
            )

        try:
            engine = self._oci_engine_factory()
        except OciIsolationError as exc:
            return self._record_tier2_outcome(
                request=request,
                run_id=run_id,
                plan_id=plan_id,
                plan_sha256=plan_sha,
                calibration_status=cal_status,
                status="failed",
                backend="oci_unavailable",
                payload={"code_sha256": code_sha, "language": request.language},
                error=str(exc),
                auto_plan_body=plan_body,
                exec_fp=exec_fp,
            )

        images_lock = load_images_lock()
        image = images_lock.images["python-science"]

        ext = "py"
        with (
            tempfile.TemporaryDirectory(prefix="dh_oci_in_") as tmpdir,
            tempfile.TemporaryDirectory(prefix="dh_oci_out_") as out_tmp,
        ):
            in_path = Path(tmpdir)
            try:
                staged_files = self._stage_oci_inputs(
                    in_path,
                    request.session_id,
                    request.input_artifact_ids,
                    branch_id=request.branch_id,
                )
            except Exception as exc:
                return self._record_tier2_outcome(
                    request=request,
                    run_id=run_id,
                    plan_id=plan_id,
                    plan_sha256=plan_sha,
                    calibration_status=cal_status,
                    status="failed",
                    backend=f"oci:{engine.engine}",
                    payload={"code_sha256": code_sha},
                    error=f"{type(exc).__name__}: {exc}",
                    auto_plan_body=plan_body,
                    exec_fp=exec_fp,
                )
            script_file = in_path / f"exploratory.{ext}"
            script_file.write_text(request.inline_code, encoding="utf-8")
            script_file.chmod(0o444)
            inner_cmd: tuple[str, ...] = ("python3", f"/inputs/exploratory.{ext}")
            cmd = ("python3", "/inputs/_guest_launch.py", *inner_cmd)
            try:
                oci_res = engine.run(
                    OciExecutionSpec(
                        image_ref=image.pinned_ref,
                        command=cmd,
                        input_dir=tmpdir,
                        output_dir=out_tmp,
                        allow_local_tag=not image.is_digest_pinned,
                    ),
                    on_container_created=on_container_created,
                    cancel_event=cancel_event,
                )
                is_cancelled = cancel_event is not None and cancel_event.is_set()
                harvested = (
                    self._register_harvested_outputs(
                        run_id=run_id,
                        session_id=request.session_id,
                        harvest_dir=Path(out_tmp),
                        input_artifact_ids=request.input_artifact_ids,
                        branch_id=request.branch_id,
                        aim_id=request.aim_id,
                    )
                    if not is_cancelled and oci_res.returncode == 0 and not oci_res.timed_out
                    else []
                )
            except Exception as exc:
                is_cancelled = cancel_event is not None and cancel_event.is_set()
                return self._record_tier2_outcome(
                    request=request,
                    run_id=run_id,
                    plan_id=plan_id,
                    plan_sha256=plan_sha,
                    calibration_status=cal_status,
                    status="cancelled" if is_cancelled else "failed",
                    backend=f"oci:{engine.engine}",
                    payload={"code_sha256": code_sha, "staged_inputs": staged_files},
                    error="Job cancelled" if is_cancelled else str(exc),
                    auto_plan_body=plan_body,
                    exec_fp=exec_fp,
                )

        if is_cancelled:
            return self._record_tier2_outcome(
                request=request,
                run_id=run_id,
                plan_id=plan_id,
                plan_sha256=plan_sha,
                calibration_status=cal_status,
                status="cancelled",
                backend=f"oci:{engine.engine}",
                payload={
                    "container_id": oci_res.container_id,
                    "returncode": oci_res.returncode,
                    "stdout": oci_res.stdout,
                    "stderr": oci_res.stderr,
                    "timed_out": oci_res.timed_out,
                    "pinned_image": image.pinned_ref,
                    "staged_inputs": staged_files,
                    "harvested_outputs": [],
                },
                error=oci_res.stderr or "Job cancelled",
                auto_plan_body=plan_body,
                exec_fp=exec_fp,
                timed_out=oci_res.timed_out,
                returncode=oci_res.returncode,
            )

        ok = oci_res.returncode == 0 and not oci_res.timed_out
        return self._record_tier2_outcome(
            request=request,
            run_id=run_id,
            plan_id=plan_id,
            plan_sha256=plan_sha,
            calibration_status=cal_status,
            status="completed" if ok else "failed",
            backend=f"oci:{engine.engine}",
            payload={
                "container_id": oci_res.container_id,
                "returncode": oci_res.returncode,
                "stdout": oci_res.stdout,
                "stderr": oci_res.stderr,
                "timed_out": oci_res.timed_out,
                "pinned_image": image.pinned_ref,
                "staged_inputs": staged_files,
                "harvested_outputs": harvested,
            },
            error=None if ok else (oci_res.stderr or f"Exit code {oci_res.returncode}"),
            auto_plan_body=plan_body,
            exec_fp=exec_fp,
            timed_out=oci_res.timed_out,
            returncode=oci_res.returncode,
        )
