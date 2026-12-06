"""Unified Tier 1 curated & Tier 2 OCI exploratory executor with mandatory receipts."""

from __future__ import annotations

import hashlib
import tempfile
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, Literal

from devharness.bio.calibration import lookup_calibration_status
from devharness.bio.kernels.registry import get_kernel
from devharness.custody.canonical import (
    Digest,
    FrozenContract,
    NonemptyText,
    canonical_json_bytes,
    canonical_json_str,
    sha256_json,
    utc_now_iso,
)
from devharness.custody.dag import ExecutionDAG
from devharness.custody.ledger import CustodyLedger
from devharness.custody.policy import WorkspacePolicy
from devharness.runtime.images import load_images_lock
from devharness.runtime.oci import OciEngine, OciExecutionSpec, OciIsolationError

Tier1Callable = Callable[..., dict[str, Any]]


class ExecutionRequest(FrozenContract):
    """Typed execution request for Tier 1 kernels or Tier 2 OCI exploration."""

    session_id: NonemptyText
    branch_id: NonemptyText
    aim_id: NonemptyText | None = None
    plan_id: NonemptyText | None = None
    execution_lane: Literal["tier1_curated", "tier2_exploratory"]
    kernel_id: NonemptyText
    purpose: Literal["exploratory", "confirmatory", "benchmark"] = "confirmatory"
    design_regime: str = "two_arm_independent_counts"
    operator_acknowledged_l1: bool = False
    parameters: dict[str, Any] = {}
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
    ) -> ExecutionResult:
        now = utc_now_iso()
        receipt_body = {
            "schema_version": "devharness.receipt/2",
            "run_id": run_id,
            "plan_id": plan_id,
            "session_id": request.session_id,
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
        receipt_sha = sha256_json(receipt_body)
        ledger_status = "completed" if status == "completed" else "failed"
        if status == "cancelled":
            ledger_status = "cancelled"
        obj_digest = self.dag.store_bytes(canonical_json_bytes(payload))
        dag_node_sha = self.dag.record(
            kind=f"run_{status}",
            payload=receipt_body,
            object_digests=(obj_digest,),
        )
        with self.ledger.transaction() as conn:
            existing_plan = conn.execute(
                "SELECT 1 FROM plans WHERE plan_id = ?", (plan_id,)
            ).fetchone()
            if existing_plan is None:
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
                        canonical_json_str(request.model_dump(mode="json")),
                        plan_sha256,
                        now,
                    ),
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
                    canonical_json_str([{"step": request.kernel_id, "status": status}]),
                    canonical_json_str(receipt_body),
                    receipt_sha,
                    evidence_tier,
                    now,
                    now,
                ),
            )
            self.ledger.append_event(
                conn,
                session_id=request.session_id,
                kind=f"run_{status}",
                payload={
                    "run_id": run_id,
                    "plan_id": plan_id,
                    "receipt_sha256": receipt_sha,
                    "dag_node_sha256": dag_node_sha,
                    "status": status,
                },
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
        spec = get_kernel(request.kernel_id)
        cal_status = lookup_calibration_status(
            kernel_id=spec.kernel_id,
            design_regime=request.design_regime,
            operator_acknowledged_l1=request.operator_acknowledged_l1,
        )
        plan_id = request.plan_id or f"plan-{uuid.uuid4().hex[:16]}"
        body = request.model_dump(mode="json")
        body["plan_id"] = plan_id
        plan_sha = sha256_json(body)
        now = utc_now_iso()
        with self.ledger.transaction() as conn:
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
                payload={"plan_id": plan_id, "plan_sha256": plan_sha, "kernel_id": spec.kernel_id},
            )
        self.dag.record(
            kind="plan_frozen",
            payload={"plan_id": plan_id, "plan_sha256": plan_sha, "kernel_id": spec.kernel_id},
        )
        return {
            "plan_id": plan_id,
            "plan_sha256": plan_sha,
            "kernel_id": spec.kernel_id,
            "calibration_status": cal_status,
            "clinical_release_allowed": False,
        }

    def execute_tier1(self, request: ExecutionRequest) -> ExecutionResult:
        """Execute a Tier 1 curated kernel and record receipt + DAG regardless of outcome."""
        if request.execution_lane != "tier1_curated":
            raise ValueError("execute_tier1 requires execution_lane='tier1_curated'")
        spec = get_kernel(request.kernel_id)
        cal_status = lookup_calibration_status(
            kernel_id=spec.kernel_id,
            design_regime=request.design_regime,
            operator_acknowledged_l1=request.operator_acknowledged_l1,
        )
        run_id = f"run-{uuid.uuid4().hex[:16]}"
        if request.plan_id is not None:
            with self.ledger.transaction() as conn:
                prow = conn.execute(
                    "SELECT plan_sha256, kernel_id, session_id FROM plans WHERE plan_id = ?",
                    (request.plan_id,),
                ).fetchone()
            if prow is None:
                raise ValueError(f"Unknown frozen plan_id: {request.plan_id}")
            if (
                str(prow["kernel_id"]) != spec.kernel_id
                or str(prow["session_id"]) != request.session_id
            ):
                raise ValueError("Frozen plan_id does not match requested session/kernel")
            plan_id = request.plan_id
            plan_sha = str(prow["plan_sha256"])
        else:
            plan_id = f"plan-{uuid.uuid4().hex[:16]}"
            plan_sha = sha256_json({"plan_id": plan_id, **request.model_dump(mode="json")})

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
            )

        try:
            output = handler(**request.parameters)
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
            )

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
        )

    def execute_tier2_oci(self, request: ExecutionRequest) -> ExecutionResult:
        """Execute exploratory inline code strictly inside a pinned OCI container."""
        if request.execution_lane != "tier2_exploratory":
            raise ValueError("execute_tier2_oci requires execution_lane='tier2_exploratory'")
        if "script_path" in request.parameters:
            raise ValueError(
                "Passing arbitrary workspace script_path is disallowed; supply inline_code"
            )
        if not request.inline_code or not request.inline_code.strip():
            raise ValueError("inline_code is required for Tier 2 exploratory execution")

        run_id = f"run-{uuid.uuid4().hex[:16]}"
        plan_id = f"plan-{uuid.uuid4().hex[:16]}"
        code_sha = hashlib.sha256(request.inline_code.encode("utf-8")).hexdigest()
        plan_sha = sha256_json({"plan_id": plan_id, "code_sha256": code_sha})
        cal_status: Literal["calibrated_L2", "uncalibrated_L1", "operator_acknowledged_L1"] = (
            "operator_acknowledged_L1" if request.operator_acknowledged_l1 else "uncalibrated_L1"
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
            )

        images_lock = load_images_lock()
        img_key = "r-bioconductor" if request.language == "r" else "python-science"
        image = images_lock.images[img_key]
        if request.language == "r":
            syntax = engine.check_r_syntax_in_container(
                image_ref=image.pinned_ref,
                r_code=request.inline_code,
            )
            if not syntax["valid"]:
                return self._record_run(
                    request=request,
                    run_id=run_id,
                    plan_id=plan_id,
                    plan_sha256=plan_sha,
                    calibration_status=cal_status,
                    status="failed",
                    backend=f"oci:{engine.engine}",
                    evidence_tier="none",
                    payload={"syntax_check": syntax, "code_sha256": code_sha},
                    error=f"R syntax check failed in container: {syntax['stderr']}",
                )

        ext = "R" if request.language == "r" else "py"
        with tempfile.TemporaryDirectory(prefix="dh_oci_in_") as tmpdir:
            script_file = Path(tmpdir) / f"exploratory.{ext}"
            script_file.write_text(request.inline_code, encoding="utf-8")
            cmd: tuple[str, ...] = (
                ("Rscript", "--vanilla", f"/inputs/exploratory.{ext}")
                if request.language == "r"
                else ("python3", f"/inputs/exploratory.{ext}")
            )
            try:
                oci_res = engine.run(
                    OciExecutionSpec(
                        image_ref=image.pinned_ref,
                        command=cmd,
                        input_dir=tmpdir,
                    )
                )
            except OciIsolationError as exc:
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
                    error=str(exc),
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
            },
            error=None if ok else (oci_res.stderr or f"Exit code {oci_res.returncode}"),
        )
