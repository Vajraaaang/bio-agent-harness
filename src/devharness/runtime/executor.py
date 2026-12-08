"""Unified Tier 1 curated & Tier 2 OCI exploratory executor with mandatory receipts."""

from __future__ import annotations

import csv
import hashlib
import os
import re
import shutil
import tempfile
import threading
import uuid
from collections.abc import Callable
from contextvars import ContextVar
from pathlib import Path
from typing import Any, Literal

import h5py
import pyarrow.parquet as pq
from pydantic import ValidationError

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
    sha256_file,
    sha256_json,
    utc_now_iso,
)
from devharness.custody.dag import ExecutionDAG
from devharness.custody.epistemic import add_dependency_edge
from devharness.custody.ledger import CustodyLedger
from devharness.custody.policy import WorkspacePolicy
from devharness.custody.trust import (
    has_valid_dual_approval_pair,
    load_trust_store,
    public_key_fingerprint,
)
from devharness.runtime.images import load_images_lock
from devharness.runtime.oci import OciEngine, OciExecutionSpec, OciIsolationError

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
_ALLOWED_MANAGED_ARTIFACT_SUBDIRS: frozenset[str] = frozenset({"outputs", "tier2_outputs"})
_MAX_INSPECT_TABLE_BYTES = 16 * 1024 * 1024
_MAX_SCHEMA_COLUMNS = 64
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
                    obs_cols = sorted(
                        str(k) for k in obs_grp.keys() if not str(k).startswith("_")
                    )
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


def _resolve_plan_calibration_status(
    *,
    kernel_id: str,
    design_regime: str,
    parameters: dict[str, Any],
    operator_acknowledged_l1: bool,
) -> Literal["calibrated_L2", "uncalibrated_L1", "operator_acknowledged_L1"]:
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
    operator_acknowledged_l1: bool = False
    parameters: dict[str, Any] = {}
    input_artifact_ids: tuple[str, ...] = ()
    inline_code: str | None = None
    language: Literal["python", "r"] = "python"


class ExecutionResult(FrozenContract):
    """Execution response with always-present receipt digest even on failure/abstention."""

    run_id: NonemptyText
    plan_id: NonemptyText
    execution_lane: Literal["tier1_curated", "tier2_exploratory"]
    status: Literal["completed", "failed", "abstained", "cancelled"]
    calibration_status: Literal["calibrated_L2", "uncalibrated_L1", "operator_acknowledged_L1"]
    evidence_tier: Literal["none", "L1", "L2", "L3"]
    clinical_release_allowed: Literal[False] = False
    execution_receipt_sha256: Digest
    dag_node_sha256: Digest
    payload: dict[str, Any] = {}
    error: str | None = None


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

    def _assert_branch_active(self, session_id: str, branch_id: str) -> None:
        with self.ledger.transaction() as conn:
            row = conn.execute(
                "SELECT status FROM branches WHERE session_id = ? AND branch_id = ?",
                (session_id, branch_id),
            ).fetchone()
        if row is not None and str(row["status"]) == "retired":
            raise ValueError(
                f"Branch {branch_id!r} is retired; switch to or create an active branch"
            )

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

    def _resolve_parent_dag_nodes(
        self, *, session_id: str, parent_run_id: str | None, input_aids: tuple[str, ...]
    ) -> tuple[str, ...]:
        target_run_ids: list[str] = []
        if parent_run_id:
            target_run_ids.append(parent_run_id)
        with self.ledger.transaction() as conn:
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
                    if rid and rid not in target_run_ids:
                        target_run_ids.append(rid)
            if not target_run_ids:
                return ()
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
            except Exception:
                continue
            if not isinstance(parsed, dict):
                continue
            ev_rid = parsed.get("run_id")
            node = parsed.get("dag_node_sha256")
            if isinstance(ev_rid, str) and isinstance(node, str) and DIGEST_RE.fullmatch(node):
                run_to_dag[ev_rid] = node
        parents: list[str] = []
        for rid in target_run_ids:
            node = run_to_dag.get(rid)
            if (
                node is not None
                and node not in parents
                and (self.dag.nodes_dir / f"{node}.json").exists()
            ):
                parents.append(node)
        return tuple(parents)

    def _build_receipt_body(
        self,
        *,
        request: ExecutionRequest,
        run_id: str,
        plan_id: str,
        calibration_status: Literal["calibrated_L2", "uncalibrated_L1", "operator_acknowledged_L1"],
        status: Literal["completed", "failed", "abstained", "cancelled"],
        evidence_tier: Literal["none", "L1", "L2", "L3"],
        payload: dict[str, Any],
        error: str | None,
        all_input_aids: tuple[str, ...],
        now: str,
    ) -> dict[str, Any]:
        bio_count = payload.get("biological_unit_count", payload.get("donor_count"))
        receipt_body: dict[str, Any] = {
            "schema_version": "devharness.receipt/2",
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
        return receipt_body

    def _record_run_dependency_edges(
        self,
        conn: Any,
        *,
        request: ExecutionRequest,
        run_id: str,
        all_input_aids: tuple[str, ...],
        all_output_aids: tuple[str, ...],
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

    def _record_run(
        self,
        *,
        request: ExecutionRequest,
        run_id: str,
        plan_id: str,
        plan_sha256: str,
        calibration_status: Literal["calibrated_L2", "uncalibrated_L1", "operator_acknowledged_L1"],
        status: Literal["completed", "failed", "abstained", "cancelled"],
        backend: str,
        evidence_tier: Literal["none", "L1", "L2", "L3"],
        payload: dict[str, Any],
        error: str | None,
        auto_plan_body: dict[str, Any] | None = None,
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
        )
        receipt_sha = sha256_json(receipt_body)
        ledger_status = "completed" if status == "completed" else "failed"
        if status == "cancelled":
            ledger_status = "cancelled"
        parent_dag_nodes = self._resolve_parent_dag_nodes(
            session_id=request.session_id,
            parent_run_id=request.parent_run_id,
            input_aids=all_input_aids,
        )
        obj_digest = self.dag.store_bytes(canonical_json_bytes(payload))
        dag_node_sha = self.dag.record(
            kind=f"run_{status}",
            payload=receipt_body,
            parents=parent_dag_nodes,
            object_digests=(obj_digest,),
        )
        with self.ledger.transaction() as conn:
            existing_plan = conn.execute(
                "SELECT 1 FROM plans WHERE plan_id = ?", (plan_id,)
            ).fetchone()
            if existing_plan is None:
                auto_body = (
                    dict(auto_plan_body)
                    if auto_plan_body is not None
                    else {**request.model_dump(mode="json"), "plan_id": plan_id}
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
            }
            if request.parent_run_id:
                run_event_payload["parent_run_id"] = request.parent_run_id
            if request.step_name:
                run_event_payload["step_name"] = request.step_name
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
            )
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
        )

    def freeze_plan(self, request: ExecutionRequest) -> dict[str, Any]:
        """Freeze an immutable execution plan in SQLite + DAG prior to approval/fit."""
        if request.purpose == "confirmatory" and not request.aim_id:
            raise ValueError("Confirmatory plan freeze requires a non-null aim_id")
        self._assert_branch_active(request.session_id, request.branch_id)
        spec = get_kernel(request.kernel_id)
        cal_status = _resolve_plan_calibration_status(
            kernel_id=spec.kernel_id,
            design_regime=request.design_regime,
            parameters=request.parameters,
            operator_acknowledged_l1=request.operator_acknowledged_l1,
        )
        plan_id = request.plan_id or f"plan-{uuid.uuid4().hex[:16]}"
        body = request.model_dump(mode="json")
        body["plan_id"] = plan_id
        plan_sha = sha256_json(body)
        now = utc_now_iso()
        with self.ledger.transaction() as conn:
            if request.aim_id is not None:
                aim_row = conn.execute(
                    "SELECT 1 FROM aims WHERE session_id = ? AND aim_id = ?",
                    (request.session_id, request.aim_id),
                ).fetchone()
                if aim_row is None:
                    raise ValueError(f"Unknown aim_id for session: {request.aim_id}")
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
                    "purpose": request.purpose,
                    "calibration_status": cal_status,
                },
            )
        self.dag.record(
            kind="plan_frozen",
            payload={
                "plan_id": plan_id,
                "plan_sha256": plan_sha,
                "kernel_id": spec.kernel_id,
                "aim_id": request.aim_id,
                "purpose": request.purpose,
                "calibration_status": cal_status,
            },
        )
        return {
            "plan_id": plan_id,
            "plan_sha256": plan_sha,
            "kernel_id": spec.kernel_id,
            "calibration_status": cal_status,
            "clinical_release_allowed": False,
        }

    def _load_and_verify_frozen_plan(
        self, request: ExecutionRequest
    ) -> tuple[str, str, dict[str, Any], str]:
        if request.plan_id is None:
            raise PermissionError("Confirmatory execution requires a frozen plan_id")
        with self.ledger.transaction() as conn:
            prow = conn.execute(
                "SELECT plan_sha256, kernel_id, session_id, aim_id, purpose, "
                "calibration_status, plan_json FROM plans WHERE plan_id = ?",
                (request.plan_id,),
            ).fetchone()
            if prow is None:
                raise ValueError(f"Unknown frozen plan_id: {request.plan_id}")
            if (
                str(prow["kernel_id"]) != request.kernel_id
                or str(prow["session_id"]) != request.session_id
            ):
                raise ValueError("Frozen plan_id does not match requested session/kernel")
            if str(prow["purpose"]) == "confirmatory" and (
                prow["aim_id"] is None or request.aim_id is None
            ):
                raise PermissionError("Confirmatory execution requires a plan bound to aim_id")
            if (prow["aim_id"] is None) != (request.aim_id is None) or (
                prow["aim_id"] is not None and str(prow["aim_id"]) != str(request.aim_id)
            ):
                raise PermissionError("Frozen plan_id belongs to a different aim_id")
            parsed_plan = parse_strict_json(str(prow["plan_json"]))
            if not isinstance(parsed_plan, dict):
                raise ValueError("Corrupt stored plan_json")
            stored_sha = str(prow["plan_sha256"])
            if sha256_json(parsed_plan) != stored_sha:
                raise PermissionError("Stored plan_json digest mismatch")
            if (
                parsed_plan.get("design_regime") != request.design_regime
                or str(prow["purpose"]) != request.purpose
            ):
                raise PermissionError("Execution request diverges from frozen plan purpose/regime")
            if bool(parsed_plan.get("operator_acknowledged_l1", False)) != bool(
                request.operator_acknowledged_l1
            ):
                raise PermissionError(
                    "Execution request operator_acknowledged_l1 diverges from frozen plan"
                )
            frozen_params = dict(parsed_plan.get("parameters") or {})
            if request.parameters and request.parameters != frozen_params:
                raise PermissionError("Frozen plan parameter mutation rejected")
            if request.purpose == "confirmatory":
                app_rows = conn.execute(
                    "SELECT key_id, role, signer_id, public_key_sha256 FROM approvals "
                    "WHERE plan_id = ? AND plan_sha256 = ?",
                    (request.plan_id, stored_sha),
                ).fetchall()
                try:
                    trust_store = load_trust_store(self.workspace, required=False)
                except (ValueError, ValidationError, OSError) as exc:
                    raise PermissionError(f"Workspace Ed25519 trust store invalid: {exc}") from exc
                if trust_store:
                    active_signers = {
                        (
                            signer.key_id,
                            signer.subject_id,
                            signer.role,
                            public_key_fingerprint(signer.public_key_pem),
                        )
                        for signer in trust_store.values()
                    }
                    active_rows = [
                        row
                        for row in app_rows
                        if (
                            str(row["key_id"]),
                            str(row["signer_id"]),
                            str(row["role"]),
                            str(row["public_key_sha256"]),
                        )
                        in active_signers
                    ]
                else:
                    active_rows = list(app_rows)
                if not has_valid_dual_approval_pair(active_rows):
                    raise PermissionError(
                        "Confirmatory execution requires dual verified Ed25519 approvals "
                        "from active trusted signers"
                    )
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

    def execute_tier1(self, request: ExecutionRequest) -> ExecutionResult:
        """Execute a Tier 1 curated kernel and record receipt + DAG regardless of outcome."""
        if request.execution_lane != "tier1_curated":
            raise ValueError("execute_tier1 requires execution_lane='tier1_curated'")
        self._assert_branch_active(request.session_id, request.branch_id)
        spec = get_kernel(request.kernel_id)
        run_id = f"run-{uuid.uuid4().hex[:16]}"
        auto_plan_body: dict[str, Any] | None = None
        if request.plan_id is not None:
            plan_id, plan_sha, exec_params, cal_status_str = self._load_and_verify_frozen_plan(
                request
            )
            cal_status: Literal["calibrated_L2", "uncalibrated_L1", "operator_acknowledged_L1"] = (
                "calibrated_L2"
                if cal_status_str == "calibrated_L2"
                else (
                    "operator_acknowledged_L1"
                    if cal_status_str == "operator_acknowledged_L1"
                    else "uncalibrated_L1"
                )
            )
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
            plan_body = request.model_dump(mode="json")
            plan_body["plan_id"] = plan_id
            plan_sha = sha256_json(plan_body)
            auto_plan_body = plan_body
            exec_params = dict(request.parameters)

        handler = self._tier1_handlers.get(spec.kernel_id)
        if handler is None:
            return self._record_run(
                request=request,
                run_id=run_id,
                plan_id=plan_id,
                plan_sha256=plan_sha,
                calibration_status=cal_status,
                status="failed",
                backend="tier1_python",
                evidence_tier="none",
                payload={"kernel_id": spec.kernel_id},
                error=f"No execution handler bound for kernel {spec.kernel_id!r}",
                auto_plan_body=auto_plan_body,
            )

        token = _CURRENT_SESSION_ID.set(request.session_id)
        try:
            self._validate_kernel_parameters(spec.kernel_id, exec_params)
            output = handler(**exec_params)
        except Exception as exc:
            return self._record_run(
                request=request,
                run_id=run_id,
                plan_id=plan_id,
                plan_sha256=plan_sha,
                calibration_status=cal_status,
                status="failed",
                backend="tier1_python",
                evidence_tier="none",
                payload={"kernel_id": spec.kernel_id},
                error=f"{type(exc).__name__}: {exc}",
                auto_plan_body=auto_plan_body,
            )
        finally:
            _CURRENT_SESSION_ID.reset(token)

        if _is_bulk_de_uncalibrated_execution(
            kernel_id=spec.kernel_id,
            exec_params=exec_params,
            payload=output,
        ):
            effective_ack_l1 = (
                request.operator_acknowledged_l1 or cal_status == "operator_acknowledged_L1"
            )
            if request.purpose == "confirmatory" and not effective_ack_l1:
                return self._record_run(
                    request=request,
                    run_id=run_id,
                    plan_id=plan_id,
                    plan_sha256=plan_sha,
                    calibration_status="uncalibrated_L1",
                    status="abstained",
                    backend="tier1_python",
                    evidence_tier="none",
                    payload=output,
                    error=(
                        "bulk_de confirmatory calibrated_L2 requires COUNT-1 verified "
                        "raw_integer_counts with negative_binomial_irls_lrt"
                    ),
                    auto_plan_body=auto_plan_body,
                )
            cal_status = "operator_acknowledged_L1" if effective_ack_l1 else "uncalibrated_L1"

        tier: Literal["none", "L1", "L2", "L3"] = (
            "L2" if (request.purpose == "confirmatory" and cal_status == "calibrated_L2") else "L1"
        )
        return self._record_run(
            request=request,
            run_id=run_id,
            plan_id=plan_id,
            plan_sha256=plan_sha,
            calibration_status=cal_status,
            status="completed",
            backend="tier1_python",
            evidence_tier=tier,
            payload=output,
            error=None,
            auto_plan_body=auto_plan_body,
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

    def _stage_oci_inputs(
        self, staging_dir: Path, session_id: str, artifact_ids: tuple[str, ...]
    ) -> list[str]:
        staging_dir.chmod(0o755)
        shutil.copy2(_GUEST_LAUNCH_SRC, staging_dir / "_guest_launch.py")
        (staging_dir / "_guest_launch.py").chmod(0o444)
        staged: list[str] = []
        manifest_entries: list[dict[str, Any]] = []
        if artifact_ids:
            data_dir = staging_dir / "data"
            data_dir.mkdir(mode=0o755, exist_ok=True)
            data_dir.chmod(0o755)
            data_root = data_dir.resolve()
            seen_aids: set[str] = set()
            with self.ledger.transaction() as conn:
                for aid in artifact_ids:
                    if aid in seen_aids:
                        continue
                    seen_aids.add(aid)
                    if not _SAFE_ARTIFACT_ID_RE.fullmatch(aid):
                        raise PermissionError(f"Invalid artifact_id format: {aid!r}")
                    row = conn.execute(
                        "SELECT relative_path, sha256, format, measurement_class, "
                        "count_1_verified, source_lane FROM artifacts "
                        "WHERE session_id = ? AND artifact_id = ?",
                        (session_id, aid),
                    ).fetchone()
                    if row is None:
                        raise KeyError(f"Unknown artifact {aid!r} in session {session_id!r}")
                    src = self._resolve_workspace_artifact_src(
                        str(row["relative_path"]), aid, session_id=session_id
                    )
                    if sha256_file(src) != str(row["sha256"]):
                        raise PermissionError(f"Artifact custody digest mismatch: {aid}")
                    dst = data_root / f"{aid}{src.suffix}"
                    if dst.parent != data_root or dst.is_symlink():
                        raise PermissionError(f"Staged path escapes staging directory: {aid}")
                    src_fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW)
                    with os.fdopen(src_fd, "rb") as src_stream:
                        dst_fd = os.open(
                            dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o444
                        )
                        with os.fdopen(dst_fd, "wb") as dst_stream:
                            shutil.copyfileobj(src_stream, dst_stream)
                    os.chmod(dst, 0o444)
                    staged.append(dst.name)
                    manifest_entries.append(
                        {
                            "artifact_id": aid,
                            "staged_filename": dst.name,
                            "staged_path": f"/inputs/data/{dst.name}",
                            "original_name": Path(str(row["relative_path"])).name,
                            "format": str(row["format"]),
                            "measurement_class": str(row["measurement_class"]),
                            "count_1_verified": bool(row["count_1_verified"]),
                            "sha256": str(row["sha256"]),
                            "source_lane": str(row["source_lane"]),
                        }
                    )
        manifest_path = staging_dir / "manifest.json"
        manifest_path.write_bytes(
            canonical_json_bytes({"session_id": session_id, "inputs": manifest_entries})
        )
        manifest_path.chmod(0o444)
        return staged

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
        dest_root.mkdir(mode=0o700, parents=True, exist_ok=True)
        parents = tuple((aid, "tier2_input") for aid in dict.fromkeys(input_artifact_ids) if aid)
        out_records: list[dict[str, Any]] = []
        total_bytes = 0
        for item in sorted(harvest_dir.rglob("*")):
            if not item.is_file() or item.is_symlink():
                continue
            size = item.stat().st_size
            total_bytes += size
            if total_bytes > 64 * 1024 * 1024:
                raise ValueError("Harvested Tier 2 outputs exceed 64 MiB custody limit")
            rel_sub = item.relative_to(harvest_dir)
            target = (dest_root / rel_sub).resolve()
            if not target.is_relative_to(dest_root):
                raise PermissionError("Harvested output path escapes output sandbox")
            target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            shutil.copyfile(item, target)
            target.chmod(0o600)

            metadata: dict[str, Any] = {
                "run_id": run_id,
                "filename": rel_sub.as_posix(),
                "bytes": size,
            }
            if branch_id:
                metadata["branch_id"] = branch_id
            if aim_id:
                metadata["aim_id"] = aim_id

            if target.name.endswith(".plotly.json"):
                try:
                    raw_fig = parse_strict_json(target.read_bytes())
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
                target.write_bytes(canonical_bytes)
                target.chmod(0o600)
                size = len(canonical_bytes)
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
                        "bytes": size,
                        "title": title_text,
                        "evidence_level": "L1",
                        "epistemic_status": "exploratory",
                        "clinical_release_allowed": False,
                    }
                )
            else:
                fmt = target.suffix.lstrip(".").lower() or "bin"
                measurement_class = "derived_result"
                schema_meta = _inspect_harvested_file_schema(target, fmt, size)
                if schema_meta:
                    metadata.update(schema_meta)

            digest = self.dag.store_file(target)
            aid = f"t2_{uuid.uuid4().hex[:12]}"
            self.ledger.register_artifact(
                artifact_id=aid,
                session_id=session_id,
                relative_path=target.relative_to(self.workspace).as_posix(),
                sha256=digest,
                fmt=fmt,
                measurement_class=measurement_class,
                count_1_verified=False,
                tainted_noncount=True,
                privacy_class=(
                    "private" if self.policy.workspace_mode == "private_offline" else "public"
                ),
                source_lane="tier2_exploratory",
                metadata=metadata,
                parents=parents,
            )
            out_records.append(
                {
                    "artifact_id": aid,
                    "filename": rel_sub.as_posix(),
                    "sha256": digest,
                    "bytes": size,
                    "format": fmt,
                    "measurement_class": measurement_class,
                }
            )
        return out_records

    def execute_tier2_oci(
        self,
        request: ExecutionRequest,
        *,
        on_container_created: Callable[[str, str], None] | None = None,
        cancel_event: threading.Event | None = None,
    ) -> ExecutionResult:
        """Execute exploratory inline code strictly inside a hardened OCI container."""
        if request.execution_lane != "tier2_exploratory":
            raise ValueError("execute_tier2_oci requires execution_lane='tier2_exploratory'")
        self._assert_branch_active(request.session_id, request.branch_id)
        if "script_path" in request.parameters:
            raise ValueError(
                "Passing arbitrary workspace script_path is disallowed; supply inline_code"
            )
        if not request.inline_code or not request.inline_code.strip():
            raise ValueError("inline_code is required for Tier 2 exploratory execution")

        run_id = f"run-{uuid.uuid4().hex[:16]}"
        plan_id = f"plan-{uuid.uuid4().hex[:16]}"
        code_sha = hashlib.sha256(request.inline_code.encode("utf-8")).hexdigest()
        plan_body = request.model_dump(mode="json")
        plan_body["plan_id"] = plan_id
        plan_body["code_sha256"] = code_sha
        plan_sha = sha256_json(plan_body)
        cal_status: Literal["calibrated_L2", "uncalibrated_L1", "operator_acknowledged_L1"] = (
            "operator_acknowledged_L1" if request.operator_acknowledged_l1 else "uncalibrated_L1"
        )

        if request.language == "r":
            return self._record_run(
                request=request,
                run_id=run_id,
                plan_id=plan_id,
                plan_sha256=plan_sha,
                calibration_status=cal_status,
                status="failed",
                backend="oci_r_unsupported",
                evidence_tier="none",
                payload={"code_sha256": code_sha, "language": "r"},
                error=(
                    "R exploratory container image is disabled until a reproducible "
                    "hash-pinned Bioconductor lockfile is locked"
                ),
                auto_plan_body=plan_body,
            )

        try:
            engine = self._oci_engine_factory()
        except OciIsolationError as exc:
            return self._record_run(
                request=request,
                run_id=run_id,
                plan_id=plan_id,
                plan_sha256=plan_sha,
                calibration_status=cal_status,
                status="failed",
                backend="oci_unavailable",
                evidence_tier="none",
                payload={"code_sha256": code_sha, "language": request.language},
                error=str(exc),
                auto_plan_body=plan_body,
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
                    in_path, request.session_id, request.input_artifact_ids
                )
            except Exception as exc:
                return self._record_run(
                    request=request,
                    run_id=run_id,
                    plan_id=plan_id,
                    plan_sha256=plan_sha,
                    calibration_status=cal_status,
                    status="failed",
                    backend=f"oci:{engine.engine}",
                    evidence_tier="none",
                    payload={"code_sha256": code_sha},
                    error=f"{type(exc).__name__}: {exc}",
                    auto_plan_body=plan_body,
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
                harvested = (
                    self._register_harvested_outputs(
                        run_id=run_id,
                        session_id=request.session_id,
                        harvest_dir=Path(out_tmp),
                        input_artifact_ids=request.input_artifact_ids,
                        branch_id=request.branch_id,
                        aim_id=request.aim_id,
                    )
                    if oci_res.returncode == 0 and not oci_res.timed_out
                    else []
                )
            except Exception as exc:
                return self._record_run(
                    request=request,
                    run_id=run_id,
                    plan_id=plan_id,
                    plan_sha256=plan_sha,
                    calibration_status=cal_status,
                    status="failed",
                    backend=f"oci:{engine.engine}",
                    evidence_tier="none",
                    payload={"code_sha256": code_sha, "staged_inputs": staged_files},
                    error=str(exc),
                    auto_plan_body=plan_body,
                )

        ok = oci_res.returncode == 0 and not oci_res.timed_out
        return self._record_run(
            request=request,
            run_id=run_id,
            plan_id=plan_id,
            plan_sha256=plan_sha,
            calibration_status=cal_status,
            status="completed" if ok else "failed",
            backend=f"oci:{engine.engine}",
            evidence_tier="L1" if ok else "none",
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
        )
