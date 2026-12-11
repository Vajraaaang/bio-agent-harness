"""Single job supervisor: foreground/background execution, cancellation, and SSE event bus."""

from __future__ import annotations

import queue
import subprocess
import threading
import uuid
from collections import deque
from collections.abc import Callable, Sequence
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Any, Literal

from devharness.custody.canonical import FrozenContract, NonemptyText, utc_now_iso
from devharness.runtime.executor import ExecutionRequest, ExecutionResult, RuntimeExecutor

JobStatus = Literal["queued", "running", "completed", "failed", "abstained", "cancelled"]
DagStepStatus = Literal[
    "queued", "running", "completed", "failed", "abstained", "cancelled", "skipped"
]
DagRunStatus = Literal["queued", "running", "completed", "partial_failure", "failed", "cancelled"]


class SupervisorEvent(FrozenContract):
    """Push event delivered over the in-process bus for Studio SSE streams."""

    event_id: NonemptyText
    job_id: NonemptyText
    session_id: NonemptyText
    status: JobStatus
    step: NonemptyText
    receipt_sha256: str | None = None
    clinical_release_allowed: Literal[False] = False
    timestamp: NonemptyText


class JobRecord(FrozenContract):
    """Immutable snapshot of a supervised execution job."""

    job_id: NonemptyText
    session_id: NonemptyText
    kernel_id: NonemptyText
    status: JobStatus
    tasks: list[dict[str, str]]
    result: ExecutionResult | None = None
    error: str | None = None
    clinical_release_allowed: Literal[False] = False


class DagStepSpec(FrozenContract):
    """Declarative node in a supervised multi-step execution DAG."""

    step_id: NonemptyText
    request: ExecutionRequest
    depends_on: tuple[NonemptyText, ...] = ()
    parent_step_id: NonemptyText | None = None
    output_bindings: dict[str, str] = {}


class StepCheckpoint(FrozenContract):
    """Execution checkpoint snapshot for a single step in a DAG run."""

    step_id: NonemptyText
    job_id: str | None = None
    branch_id: NonemptyText
    kernel_id: NonemptyText
    status: DagStepStatus
    run_id: str | None = None
    execution_receipt_sha256: str | None = None
    dag_node_sha256: str | None = None
    cache_hit: bool = False
    cache_source_run_id: str | None = None
    result: ExecutionResult | None = None
    error: str | None = None
    clinical_release_allowed: Literal[False] = False


class DagRunRecord(FrozenContract):
    """Immutable snapshot of a supervised DAG or batch execution."""

    dag_id: NonemptyText
    session_id: NonemptyText
    status: DagRunStatus
    execution_order: tuple[str, ...]
    steps: dict[str, StepCheckpoint]
    completed_step_ids: tuple[str, ...] = ()
    failed_step_ids: tuple[str, ...] = ()
    skipped_step_ids: tuple[str, ...] = ()
    cached_step_ids: tuple[str, ...] = ()
    clinical_release_allowed: Literal[False] = False


@dataclass
class _JobSlot:
    job_id: str
    session_id: str
    kernel_id: str
    status: JobStatus = "queued"
    tasks: list[dict[str, str]] = field(default_factory=list)
    result: ExecutionResult | None = None
    error: str | None = None
    future: Future[ExecutionResult] | None = None
    cancel_event: threading.Event = field(default_factory=threading.Event)
    containers: list[tuple[str, str]] = field(default_factory=list)
    done_event: threading.Event = field(default_factory=threading.Event)
    terminal_emitted: bool = False


@dataclass
class _DagSlot:
    dag_id: str
    session_id: str
    specs: dict[str, DagStepSpec]
    deps: dict[str, tuple[str, ...]]
    dependents: dict[str, tuple[str, ...]]
    execution_order: tuple[str, ...]
    checkpoints: dict[str, StepCheckpoint]
    status: DagRunStatus = "queued"
    active_jobs: dict[str, str] = field(default_factory=dict)
    cancel_event: threading.Event = field(default_factory=threading.Event)
    done_event: threading.Event = field(default_factory=threading.Event)
    wake_cond: threading.Condition = field(default_factory=threading.Condition)


class JobSupervisor:
    """Single background/foreground job supervisor replacing dual supervisor/worker paths."""

    def __init__(self, executor: RuntimeExecutor, *, max_workers: int = 2) -> None:
        self.executor = executor
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="dh-job")
        self._lock = threading.Lock()
        self._jobs: dict[str, _JobSlot] = {}
        self._dags: dict[str, _DagSlot] = {}
        self._subscribers: list[queue.Queue[SupervisorEvent]] = []
        self._shutdown = False

    def subscribe(self) -> queue.Queue[SupervisorEvent]:
        """Register a listener queue for real-time job state events (SSE push)."""
        q: queue.Queue[SupervisorEvent] = queue.Queue(maxsize=256)
        with self._lock:
            self._subscribers.append(q)
        return q

    def unsubscribe(self, q: queue.Queue[SupervisorEvent]) -> None:
        """Remove a listener queue cleanly."""
        with self._lock:
            if q in self._subscribers:
                self._subscribers.remove(q)

    def _emit_locked(
        self,
        *,
        job_id: str,
        session_id: str,
        status: JobStatus,
        step: str,
        receipt_sha256: str | None = None,
    ) -> None:
        """Enqueue an SSE event while holding self._lock for strict causal ordering."""
        evt = SupervisorEvent(
            event_id=f"evt-{uuid.uuid4().hex[:12]}",
            job_id=job_id,
            session_id=session_id,
            status=status,
            step=step,
            receipt_sha256=receipt_sha256,
            timestamp=utc_now_iso(),
        )
        for q in self._subscribers:
            try:
                q.put_nowait(evt)
            except queue.Full:
                continue

    def _kill_container_safe(self, binary: str, cid: str) -> None:
        try:
            subprocess.run([binary, "kill", cid], capture_output=True, timeout=5, check=False)
        except (OSError, subprocess.TimeoutExpired):
            pass

    def register_container(self, job_id: str, container_id: str, binary: str) -> None:
        """Associate an active OCI container ID and kill immediately if already cancelled."""
        cancelled = False
        with self._lock:
            slot = self._jobs.get(job_id)
            if slot is not None:
                slot.containers.append((binary, container_id))
                cancelled = slot.cancel_event.is_set()
        if cancelled:
            self._kill_container_safe(binary, container_id)

    def _mark_cancelled_locked(self, slot: _JobSlot) -> bool:
        if slot.status in {"queued", "running"}:
            slot.status = "cancelled"
            slot.error = slot.error or "Job cancelled"
            slot.tasks = [{"step": slot.kernel_id, "status": "cancelled"}]
        if slot.status == "cancelled" and not slot.terminal_emitted:
            slot.terminal_emitted = True
            return True
        return False

    def _begin_slot(self, slot: _JobSlot, kernel_id: str) -> None:
        cancelled_before_start = False
        signal_done = False
        try:
            with self._lock:
                if slot.cancel_event.is_set() or slot.status != "queued" or slot.terminal_emitted:
                    cancelled_before_start = True
                    if self._mark_cancelled_locked(slot):
                        signal_done = True
                        self._emit_locked(
                            job_id=slot.job_id,
                            session_id=slot.session_id,
                            status="cancelled",
                            step="cancelled",
                        )
                else:
                    slot.status = "running"
                    slot.tasks = [{"step": kernel_id, "status": "running"}]
                    self._emit_locked(
                        job_id=slot.job_id,
                        session_id=slot.session_id,
                        status="running",
                        step="running",
                    )
        finally:
            if signal_done:
                slot.done_event.set()
        if cancelled_before_start:
            raise RuntimeError("Job cancelled before start")

    def _finish_slot(self, slot: _JobSlot, kernel_id: str, res: ExecutionResult) -> None:
        signal_done = False
        try:
            with self._lock:
                if slot.cancel_event.is_set() or slot.status == "cancelled":
                    if self._mark_cancelled_locked(slot):
                        signal_done = True
                        self._emit_locked(
                            job_id=slot.job_id,
                            session_id=slot.session_id,
                            status="cancelled",
                            step="cancelled",
                        )
                elif slot.status in {"queued", "running"}:
                    slot.result = res
                    slot.status = res.status
                    slot.error = res.error
                    slot.tasks = [{"step": kernel_id, "status": slot.status}]
                    if not slot.terminal_emitted:
                        slot.terminal_emitted = True
                        signal_done = True
                        self._emit_locked(
                            job_id=slot.job_id,
                            session_id=slot.session_id,
                            status=slot.status,
                            step=slot.status,
                            receipt_sha256=res.execution_receipt_sha256,
                        )
        finally:
            if signal_done:
                slot.done_event.set()

    def _run_slot_worker(
        self,
        slot: _JobSlot,
        request: ExecutionRequest,
        custom_runner: Callable[[ExecutionRequest], ExecutionResult] | None,
    ) -> ExecutionResult:
        self._begin_slot(slot, request.kernel_id)
        if custom_runner is not None:
            res = custom_runner(request)
        elif request.execution_lane == "tier1_curated":
            res = self.executor.execute_tier1(request)
        else:
            res = self.executor.execute_tier2_oci(
                request,
                on_container_created=lambda cid, binary: self.register_container(
                    slot.job_id, cid, binary
                ),
                cancel_event=slot.cancel_event,
            )
        self._finish_slot(slot, request.kernel_id, res)
        return res

    def _on_future_done(self, slot: _JobSlot, fut: Future[ExecutionResult]) -> None:
        if fut.cancelled():
            return
        exc = fut.exception()
        if exc is None:
            return
        signal_done = False
        try:
            with self._lock:
                if slot.status in {"queued", "running"}:
                    slot.status = "cancelled" if slot.cancel_event.is_set() else "failed"
                    slot.error = str(exc)
                    slot.tasks = [{"step": slot.kernel_id, "status": slot.status}]
                if not slot.terminal_emitted:
                    slot.terminal_emitted = True
                    signal_done = True
                    self._emit_locked(
                        job_id=slot.job_id,
                        session_id=slot.session_id,
                        status=slot.status,
                        step=slot.status,
                    )
        finally:
            if signal_done:
                slot.done_event.set()

    def submit(
        self,
        request: ExecutionRequest,
        *,
        wait_sec: float = 0.0,
        custom_runner: Callable[[ExecutionRequest], ExecutionResult] | None = None,
    ) -> JobRecord:
        """Submit a job and optionally wait up to wait_sec for synchronous completion."""
        job_id = f"job-{uuid.uuid4().hex[:16]}"
        slot = _JobSlot(
            job_id=job_id,
            session_id=request.session_id,
            kernel_id=request.kernel_id,
            status="queued",
            tasks=[{"step": request.kernel_id, "status": "queued"}],
        )
        with self._lock:
            if self._shutdown:
                raise RuntimeError("cannot schedule new futures after shutdown")
            self._jobs[job_id] = slot
            self._emit_locked(
                job_id=slot.job_id,
                session_id=slot.session_id,
                status="queued",
                step="queued",
            )
        try:
            fut = self._pool.submit(self._run_slot_worker, slot, request, custom_runner)
        except Exception as exc:
            with self._lock:
                if slot.status in {"queued", "running"}:
                    slot.status = "failed"
                    slot.error = str(exc)
                    slot.tasks = [{"step": slot.kernel_id, "status": "failed"}]
                if not slot.terminal_emitted:
                    slot.terminal_emitted = True
                    self._emit_locked(
                        job_id=slot.job_id,
                        session_id=slot.session_id,
                        status="failed",
                        step="failed",
                    )
            slot.done_event.set()
            raise
        cancel_immediately = False
        with self._lock:
            slot.future = fut
            cancel_immediately = slot.cancel_event.is_set()
        fut.add_done_callback(lambda done_fut: self._on_future_done(slot, done_fut))
        if cancel_immediately:
            fut.cancel()
        if wait_sec > 0.0:
            slot.done_event.wait(timeout=wait_sec)
        return self.status(job_id)

    def status(self, job_id: str) -> JobRecord:
        """Return current snapshot for a supervised job."""
        with self._lock:
            slot = self._jobs.get(job_id)
            if slot is None:
                raise KeyError(f"Unknown job_id: {job_id}")
            return self._snapshot_locked(slot)

    def cancel(self, job_id: str) -> JobRecord:
        """Cancel a running or queued job and terminate tracked OCI containers."""
        with self._lock:
            slot = self._jobs.get(job_id)
            if slot is None:
                raise KeyError(f"Unknown job_id: {job_id}")
            if slot.status not in {"queued", "running"}:
                return self._snapshot_locked(slot)
            slot.cancel_event.set()
            containers = list(slot.containers)
            fut = slot.future
        if fut is not None:
            fut.cancel()
        for binary, cid in containers:
            self._kill_container_safe(binary, cid)
        signal_done = False
        try:
            with self._lock:
                if self._mark_cancelled_locked(slot):
                    signal_done = True
                    self._emit_locked(
                        job_id=slot.job_id,
                        session_id=slot.session_id,
                        status="cancelled",
                        step="cancelled",
                    )
                snap = self._snapshot_locked(slot)
        finally:
            if signal_done:
                slot.done_event.set()
        return snap

    def _snapshot_locked(self, slot: _JobSlot) -> JobRecord:
        return JobRecord(
            job_id=slot.job_id,
            session_id=slot.session_id,
            kernel_id=slot.kernel_id,
            status=slot.status,
            tasks=list(slot.tasks),
            result=slot.result,
            error=slot.error,
        )

    @staticmethod
    def _collect_dag_specs(
        steps: Sequence[DagStepSpec],
    ) -> tuple[str, dict[str, DagStepSpec]]:
        if not steps:
            raise ValueError("DAG must contain at least one step")
        specs: dict[str, DagStepSpec] = {}
        sessions: set[str] = set()
        for step in steps:
            if step.step_id in specs:
                raise ValueError(f"Duplicate DAG step_id: {step.step_id!r}")
            if step.request.use_cache and step.request.purpose == "confirmatory":
                raise PermissionError("use_cache=True is forbidden for confirmatory execution")
            if step.request.plan_id is not None and (
                step.output_bindings or step.parent_step_id is not None
            ):
                raise ValueError(
                    f"Step {step.step_id!r} cannot mutate frozen plan_id via dynamic bindings"
                )
            specs[step.step_id] = step
            sessions.add(step.request.session_id)
        if len(sessions) != 1:
            raise ValueError("All DAG steps must belong to the same session_id")
        return next(iter(sessions)), specs

    @staticmethod
    def _step_ordered_deps(
        sid: str, step: DagStepSpec, specs: dict[str, DagStepSpec]
    ) -> tuple[str, ...]:
        ordered: list[str] = []
        for dep in step.depends_on:
            if dep not in specs or dep == sid:
                raise ValueError(f"Invalid dependency {dep!r} on step {sid!r}")
            if dep not in ordered:
                ordered.append(dep)
        if step.parent_step_id is not None:
            if step.parent_step_id not in specs or step.parent_step_id == sid:
                raise ValueError(f"Invalid parent_step_id {step.parent_step_id!r} on step {sid!r}")
            if step.parent_step_id not in ordered:
                ordered.append(step.parent_step_id)
        for param_key, binding_ref in step.output_bindings.items():
            if not param_key or "." not in binding_ref:
                raise ValueError(f"Invalid output_bindings ref {binding_ref!r} on step {sid!r}")
            up_sid, payload_key = binding_ref.split(".", 1)
            if not up_sid or not payload_key or up_sid not in specs or up_sid == sid:
                raise ValueError(
                    f"Invalid output_bindings upstream step {up_sid!r} on step {sid!r}"
                )
            if up_sid not in ordered:
                ordered.append(up_sid)
        return tuple(ordered)

    @staticmethod
    def _topo_sort_dag(
        specs: dict[str, DagStepSpec],
        deps: dict[str, tuple[str, ...]],
        dependents_map: dict[str, list[str]],
    ) -> tuple[str, ...]:
        in_degree = {sid: len(dep_list) for sid, dep_list in deps.items()}
        q: deque[str] = deque(sid for sid in specs if in_degree[sid] == 0)
        order: list[str] = []
        while q:
            cur = q.popleft()
            order.append(cur)
            for nxt in dependents_map[cur]:
                in_degree[nxt] -= 1
                if in_degree[nxt] == 0:
                    q.append(nxt)
        if len(order) != len(specs):
            raise ValueError("Cycle detected in DAG step dependencies")
        return tuple(order)

    def _validate_and_order_dag(
        self, steps: Sequence[DagStepSpec]
    ) -> tuple[
        str,
        dict[str, DagStepSpec],
        dict[str, tuple[str, ...]],
        dict[str, tuple[str, ...]],
        tuple[str, ...],
    ]:
        session_id, specs = self._collect_dag_specs(steps)
        deps: dict[str, tuple[str, ...]] = {}
        dependents_map: dict[str, list[str]] = {sid: [] for sid in specs}
        for sid, step in specs.items():
            ordered_deps = self._step_ordered_deps(sid, step, specs)
            deps[sid] = ordered_deps
            for dep in ordered_deps:
                dependents_map[dep].append(sid)
        order = self._topo_sort_dag(specs, deps, dependents_map)
        return (
            session_id,
            specs,
            deps,
            {k: tuple(v) for k, v in dependents_map.items()},
            order,
        )

    @staticmethod
    def _prepare_step_request(
        step: DagStepSpec,
        checkpoints: dict[str, StepCheckpoint],
        *,
        use_cache: bool,
    ) -> tuple[ExecutionRequest | None, str | None]:
        req = step.request
        updates: dict[str, Any] = {}
        if step.parent_step_id is not None:
            up_cp = checkpoints.get(step.parent_step_id)
            if up_cp is None or up_cp.run_id is None:
                return None, f"Missing parent_step_id run_id from {step.parent_step_id!r}"
            updates["parent_run_id"] = up_cp.run_id
        if step.output_bindings:
            merged_params = dict(req.parameters)
            for param_key, binding_ref in step.output_bindings.items():
                up_sid, payload_key = binding_ref.split(".", 1)
                up_cp = checkpoints.get(up_sid)
                if up_cp is None or up_cp.result is None:
                    return None, f"Missing upstream result from {up_sid!r}"
                if payload_key not in up_cp.result.payload:
                    return (
                        None,
                        f"Missing output_binding key {payload_key!r} in step {up_sid!r} payload",
                    )
                merged_params[param_key] = up_cp.result.payload[payload_key]
            updates["parameters"] = merged_params
        if use_cache and req.execution_lane == "tier1_curated" and req.purpose != "confirmatory":
            updates["use_cache"] = True
        return (req.model_copy(update=updates) if updates else req), None

    @staticmethod
    def _propagate_skipped_locked(dag_slot: _DagSlot, failed_sid: str) -> None:
        q: deque[str] = deque(dag_slot.dependents.get(failed_sid, ()))
        while q:
            cur = q.popleft()
            cp = dag_slot.checkpoints[cur]
            if cp.status != "queued":
                continue
            dag_slot.checkpoints[cur] = cp.model_copy(
                update={
                    "status": "skipped",
                    "error": f"Skipped due to upstream step failure ({failed_sid})",
                }
            )
            q.extend(dag_slot.dependents.get(cur, ()))

    def _collect_finished_dag_jobs_locked(self, dag_slot: _DagSlot, *, fail_fast: bool) -> bool:
        progressed = False
        finished_sids: list[str] = []
        for sid, job_id in list(dag_slot.active_jobs.items()):
            job_slot = self._jobs.get(job_id)
            if job_slot is None or not job_slot.done_event.is_set():
                continue
            finished_sids.append(sid)
            res = job_slot.result
            cp = dag_slot.checkpoints[sid]
            dag_slot.checkpoints[sid] = cp.model_copy(
                update={
                    "status": job_slot.status,
                    "run_id": res.run_id if res is not None else None,
                    "execution_receipt_sha256": (
                        res.execution_receipt_sha256 if res is not None else None
                    ),
                    "dag_node_sha256": res.dag_node_sha256 if res is not None else None,
                    "cache_hit": res.cache_hit if res is not None else False,
                    "cache_source_run_id": res.cache_source_run_id if res is not None else None,
                    "result": res,
                    "error": job_slot.error,
                }
            )
            if job_slot.status != "completed" and not dag_slot.cancel_event.is_set():
                self._propagate_skipped_locked(dag_slot, sid)
                if fail_fast:
                    dag_slot.cancel_event.set()
            progressed = True
        for sid in finished_sids:
            dag_slot.active_jobs.pop(sid, None)
        return progressed

    def _notify_dag_wake(self, dag_slot: _DagSlot) -> None:
        with dag_slot.wake_cond:
            dag_slot.wake_cond.notify_all()

    def _dispatch_ready_dag_steps(
        self,
        dag_slot: _DagSlot,
        *,
        use_cache: bool,
        custom_runner: Callable[[ExecutionRequest], ExecutionResult] | None,
    ) -> list[tuple[str, ExecutionRequest]]:
        to_submit: list[tuple[str, ExecutionRequest]] = []
        with self._lock:
            if dag_slot.cancel_event.is_set() or self._shutdown:
                return []
            for sid in dag_slot.execution_order:
                cp = dag_slot.checkpoints[sid]
                if cp.status != "queued":
                    continue
                if any(dag_slot.checkpoints[d].status != "completed" for d in dag_slot.deps[sid]):
                    continue
                eff_req, bind_err = self._prepare_step_request(
                    dag_slot.specs[sid], dag_slot.checkpoints, use_cache=use_cache
                )
                if eff_req is None:
                    dag_slot.checkpoints[sid] = cp.model_copy(
                        update={"status": "failed", "error": bind_err}
                    )
                    self._propagate_skipped_locked(dag_slot, sid)
                    continue
                dag_slot.checkpoints[sid] = cp.model_copy(update={"status": "running"})
                to_submit.append((sid, eff_req))
        for sid, eff_req in to_submit:
            try:
                rec = self.submit(eff_req, wait_sec=0.0, custom_runner=custom_runner)
            except Exception as exc:
                with self._lock:
                    cp = dag_slot.checkpoints[sid]
                    dag_slot.checkpoints[sid] = cp.model_copy(
                        update={"status": "failed", "error": str(exc)}
                    )
                    self._propagate_skipped_locked(dag_slot, sid)
                continue
            with self._lock:
                dag_slot.active_jobs[sid] = rec.job_id
                job_slot = self._jobs.get(rec.job_id)
                fut = job_slot.future if job_slot is not None else None
            if fut is not None:
                fut.add_done_callback(lambda _f: self._notify_dag_wake(dag_slot))
            else:
                self._notify_dag_wake(dag_slot)
        return to_submit

    def _finalize_dag_locked(self, dag_slot: _DagSlot) -> None:
        statuses = {cp.status for cp in dag_slot.checkpoints.values()}
        if dag_slot.cancel_event.is_set():
            for sid, cp in list(dag_slot.checkpoints.items()):
                if cp.status in {"queued", "running"}:
                    dag_slot.checkpoints[sid] = cp.model_copy(
                        update={"status": "cancelled", "error": cp.error or "DAG cancelled"}
                    )
            dag_slot.status = "cancelled"
        elif statuses == {"completed"}:
            dag_slot.status = "completed"
        elif "completed" in statuses:
            dag_slot.status = "partial_failure"
        else:
            dag_slot.status = "failed"
        dag_slot.done_event.set()

    def _run_dag_coordinator(
        self,
        dag_slot: _DagSlot,
        *,
        use_cache: bool,
        fail_fast: bool,
        custom_runner: Callable[[ExecutionRequest], ExecutionResult] | None,
    ) -> None:
        try:
            with self._lock:
                dag_slot.status = "running"
            while True:
                if dag_slot.cancel_event.is_set():
                    with self._lock:
                        to_cancel = list(dag_slot.active_jobs.values())
                    for jid in to_cancel:
                        self.cancel(jid)
                    with self._lock:
                        self._collect_finished_dag_jobs_locked(dag_slot, fail_fast=fail_fast)
                        if not dag_slot.active_jobs:
                            self._finalize_dag_locked(dag_slot)
                            return
                else:
                    self._dispatch_ready_dag_steps(
                        dag_slot, use_cache=use_cache, custom_runner=custom_runner
                    )
                    with self._lock:
                        progressed = self._collect_finished_dag_jobs_locked(
                            dag_slot, fail_fast=fail_fast
                        )
                        has_queued_ready = any(
                            dag_slot.checkpoints[sid].status == "queued"
                            and all(
                                dag_slot.checkpoints[d].status == "completed"
                                for d in dag_slot.deps[sid]
                            )
                            for sid in dag_slot.execution_order
                        )
                        if (
                            not dag_slot.active_jobs
                            and not has_queued_ready
                            and not dag_slot.cancel_event.is_set()
                        ):
                            self._finalize_dag_locked(dag_slot)
                            return
                        if progressed or has_queued_ready or dag_slot.cancel_event.is_set():
                            continue
                with dag_slot.wake_cond:
                    dag_slot.wake_cond.wait(timeout=0.05)
        except Exception as exc:
            with self._lock:
                for sid, cp in list(dag_slot.checkpoints.items()):
                    if cp.status in {"queued", "running"}:
                        dag_slot.checkpoints[sid] = cp.model_copy(
                            update={"status": "failed", "error": str(exc)}
                        )
                dag_slot.status = "failed"
                dag_slot.done_event.set()
        finally:
            self._notify_dag_wake(dag_slot)

    @staticmethod
    def _snapshot_dag_locked(dag_slot: _DagSlot) -> DagRunRecord:
        completed = tuple(
            sid
            for sid in dag_slot.execution_order
            if dag_slot.checkpoints[sid].status == "completed"
        )
        failed = tuple(
            sid
            for sid in dag_slot.execution_order
            if dag_slot.checkpoints[sid].status in {"failed", "abstained"}
        )
        skipped = tuple(
            sid for sid in dag_slot.execution_order if dag_slot.checkpoints[sid].status == "skipped"
        )
        cached = tuple(
            sid for sid in dag_slot.execution_order if dag_slot.checkpoints[sid].cache_hit
        )
        return DagRunRecord(
            dag_id=dag_slot.dag_id,
            session_id=dag_slot.session_id,
            status=dag_slot.status,
            execution_order=dag_slot.execution_order,
            steps=dict(dag_slot.checkpoints),
            completed_step_ids=completed,
            failed_step_ids=failed,
            skipped_step_ids=skipped,
            cached_step_ids=cached,
        )

    def submit_dag(
        self,
        steps: Sequence[DagStepSpec],
        *,
        use_cache: bool = False,
        fail_fast: bool = False,
        wait_sec: float | None = None,
        custom_runner: Callable[[ExecutionRequest], ExecutionResult] | None = None,
    ) -> DagRunRecord:
        """Validate, topologically order, and execute a multi-step DAG over self._pool."""
        session_id, specs, deps, dependents, order = self._validate_and_order_dag(steps)
        dag_id = f"dag-{uuid.uuid4().hex[:16]}"
        checkpoints = {
            sid: StepCheckpoint(
                step_id=sid,
                branch_id=specs[sid].request.branch_id,
                kernel_id=specs[sid].request.kernel_id,
                status="queued",
            )
            for sid in order
        }
        dag_slot = _DagSlot(
            dag_id=dag_id,
            session_id=session_id,
            specs=specs,
            deps=deps,
            dependents=dependents,
            execution_order=order,
            checkpoints=checkpoints,
        )
        with self._lock:
            if self._shutdown:
                raise RuntimeError("cannot schedule new DAGs after shutdown")
            self._dags[dag_id] = dag_slot
        coordinator = threading.Thread(
            target=self._run_dag_coordinator,
            args=(dag_slot,),
            kwargs={
                "use_cache": use_cache,
                "fail_fast": fail_fast,
                "custom_runner": custom_runner,
            },
            name=f"dh-dag-{dag_id[-6:]}",
            daemon=True,
        )
        coordinator.start()
        if wait_sec is None:
            dag_slot.done_event.wait()
        elif wait_sec > 0.0:
            dag_slot.done_event.wait(timeout=wait_sec)
        return self.dag_status(dag_id)

    def submit_batch(
        self,
        requests: Sequence[ExecutionRequest],
        *,
        use_cache: bool = False,
        fail_fast: bool = False,
        wait_sec: float | None = None,
        custom_runner: Callable[[ExecutionRequest], ExecutionResult] | None = None,
    ) -> DagRunRecord:
        """Execute a batch of independent requests in parallel via submit_dag()."""
        if not requests:
            raise ValueError("Batch must contain at least one ExecutionRequest")
        steps = [
            DagStepSpec(step_id=f"batch_{idx}", request=req) for idx, req in enumerate(requests)
        ]
        return self.submit_dag(
            steps,
            use_cache=use_cache,
            fail_fast=fail_fast,
            wait_sec=wait_sec,
            custom_runner=custom_runner,
        )

    def dag_status(self, dag_id: str) -> DagRunRecord:
        """Return current snapshot for a supervised DAG execution."""
        with self._lock:
            dag_slot = self._dags.get(dag_id)
            if dag_slot is None:
                raise KeyError(f"Unknown dag_id: {dag_id}")
            return self._snapshot_dag_locked(dag_slot)

    def cancel_dag(self, dag_id: str) -> DagRunRecord:
        """Cancel a running DAG and all active child jobs."""
        with self._lock:
            dag_slot = self._dags.get(dag_id)
            if dag_slot is None:
                raise KeyError(f"Unknown dag_id: {dag_id}")
            if dag_slot.status in {"completed", "partial_failure", "failed", "cancelled"}:
                return self._snapshot_dag_locked(dag_slot)
            dag_slot.cancel_event.set()
            active_job_ids = list(dag_slot.active_jobs.values())
        for jid in active_job_ids:
            self.cancel(jid)
        self._notify_dag_wake(dag_slot)
        dag_slot.done_event.wait(timeout=2.0)
        return self.dag_status(dag_id)

    def shutdown(self, *, wait: bool = True) -> None:
        """Cleanly shut down the supervisor thread pool."""
        with self._lock:
            self._shutdown = True
        self._pool.shutdown(wait=wait)
