"""Single job supervisor: foreground/background execution, cancellation, and SSE event bus."""

from __future__ import annotations

import queue
import subprocess
import threading
import uuid
from collections.abc import Callable
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Literal

from devharness.custody.canonical import FrozenContract, NonemptyText, utc_now_iso
from devharness.runtime.executor import ExecutionRequest, ExecutionResult, RuntimeExecutor

JobStatus = Literal["queued", "running", "completed", "failed", "abstained", "cancelled"]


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


class JobSupervisor:
    """Single background/foreground job supervisor replacing dual supervisor/worker paths."""

    def __init__(self, executor: RuntimeExecutor, *, max_workers: int = 2) -> None:
        self.executor = executor
        self._pool = ThreadPoolExecutor(max_workers=max_workers, thread_name_prefix="dh-job")
        self._lock = threading.Lock()
        self._jobs: dict[str, _JobSlot] = {}
        self._subscribers: list[queue.Queue[SupervisorEvent]] = []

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

    def _emit(
        self,
        *,
        job_id: str,
        session_id: str,
        status: JobStatus,
        step: str,
        receipt_sha256: str | None = None,
    ) -> None:
        evt = SupervisorEvent(
            event_id=f"evt-{uuid.uuid4().hex[:12]}",
            job_id=job_id,
            session_id=session_id,
            status=status,
            step=step,
            receipt_sha256=receipt_sha256,
            timestamp=utc_now_iso(),
        )
        with self._lock:
            subs = list(self._subscribers)
        for q in subs:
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

    def _emit_terminal_and_signal(
        self,
        slot: _JobSlot,
        *,
        status: JobStatus,
        receipt_sha256: str | None = None,
    ) -> None:
        try:
            self._emit(
                job_id=slot.job_id,
                session_id=slot.session_id,
                status=status,
                step=status,
                receipt_sha256=receipt_sha256,
            )
        finally:
            slot.done_event.set()

    def _run_slot_worker(
        self,
        slot: _JobSlot,
        request: ExecutionRequest,
        custom_runner: Callable[[ExecutionRequest], ExecutionResult] | None,
    ) -> ExecutionResult:
        cancelled_before_start = False
        emit_cancelled = False
        with self._lock:
            if slot.cancel_event.is_set() or slot.status == "cancelled":
                cancelled_before_start = True
                emit_cancelled = self._mark_cancelled_locked(slot)
            else:
                slot.status = "running"
                slot.tasks = [{"step": request.kernel_id, "status": "running"}]
        if cancelled_before_start:
            if emit_cancelled:
                self._emit_terminal_and_signal(slot, status="cancelled")
            raise RuntimeError("Job cancelled before start")
        self._emit(
            job_id=slot.job_id,
            session_id=slot.session_id,
            status="running",
            step="running",
        )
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
        emit_status: JobStatus | None = None
        emit_receipt: str | None = None
        with self._lock:
            if slot.cancel_event.is_set() or slot.status == "cancelled":
                if self._mark_cancelled_locked(slot):
                    emit_status = "cancelled"
            elif slot.status in {"queued", "running"}:
                slot.result = res
                slot.status = res.status
                slot.error = res.error
                slot.tasks = [{"step": request.kernel_id, "status": slot.status}]
                if not slot.terminal_emitted:
                    slot.terminal_emitted = True
                    emit_status = slot.status
                    emit_receipt = res.execution_receipt_sha256
        if emit_status is not None:
            self._emit_terminal_and_signal(
                slot,
                status=emit_status,
                receipt_sha256=emit_receipt,
            )
        return res

    def _on_future_done(self, slot: _JobSlot, fut: Future[ExecutionResult]) -> None:
        if fut.cancelled():
            return
        exc = fut.exception()
        if exc is None:
            return
        emit_status: JobStatus | None = None
        with self._lock:
            if slot.status in {"queued", "running"}:
                slot.status = "cancelled" if slot.cancel_event.is_set() else "failed"
                slot.error = str(exc)
                slot.tasks = [{"step": slot.kernel_id, "status": slot.status}]
            if not slot.terminal_emitted:
                slot.terminal_emitted = True
                emit_status = slot.status
        if emit_status is not None:
            self._emit_terminal_and_signal(slot, status=emit_status)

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
            self._jobs[job_id] = slot
        self._emit(
            job_id=slot.job_id,
            session_id=slot.session_id,
            status="queued",
            step="queued",
        )
        fut = self._pool.submit(self._run_slot_worker, slot, request, custom_runner)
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
        with self._lock:
            emit_cancelled = self._mark_cancelled_locked(slot)
            snap = self._snapshot_locked(slot)
        if emit_cancelled:
            self._emit_terminal_and_signal(slot, status="cancelled")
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

    def shutdown(self, *, wait: bool = True) -> None:
        """Cleanly shut down the supervisor thread pool."""
        self._pool.shutdown(wait=wait)
