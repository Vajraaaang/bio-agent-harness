"""Single job supervisor: foreground/background execution, cancellation, and SSE event bus."""

from __future__ import annotations

import os
import queue
import signal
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
    pgids: list[int] = field(default_factory=list)
    containers: list[tuple[str, str]] = field(default_factory=list)
    done_event: threading.Event = field(default_factory=threading.Event)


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
        slot: _JobSlot,
        step: str,
        receipt_sha256: str | None = None,
    ) -> None:
        evt = SupervisorEvent(
            event_id=f"evt-{uuid.uuid4().hex[:12]}",
            job_id=slot.job_id,
            session_id=slot.session_id,
            status=slot.status,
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

    def register_pgid(self, job_id: str, pgid: int) -> None:
        """Associate an OS process group ID for SIGTERM/SIGKILL cancellation."""
        with self._lock:
            slot = self._jobs.get(job_id)
            if slot is not None:
                slot.pgids.append(pgid)

    def register_container(self, job_id: str, container_id: str, binary: str) -> None:
        """Associate an active OCI container ID for `kill` upon job cancellation."""
        with self._lock:
            slot = self._jobs.get(job_id)
            if slot is not None:
                slot.containers.append((binary, container_id))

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
        self._emit(slot=slot, step="queued")

        def _worker() -> ExecutionResult:
            with self._lock:
                if slot.cancel_event.is_set():
                    slot.status = "cancelled"
                    slot.tasks = [{"step": request.kernel_id, "status": "cancelled"}]
                    slot.done_event.set()
                    raise RuntimeError("Job cancelled before start")
                slot.status = "running"
                slot.tasks = [{"step": request.kernel_id, "status": "running"}]
            self._emit(slot=slot, step="running")
            if custom_runner is not None:
                res = custom_runner(request)
            elif request.execution_lane == "tier1_curated":
                res = self.executor.execute_tier1(request)
            else:
                res = self.executor.execute_tier2_oci(
                    request,
                    on_container_created=lambda cid, binary: self.register_container(
                        job_id, cid, binary
                    ),
                )
            if slot.cancel_event.is_set():
                with self._lock:
                    slot.status = "cancelled"
                    slot.error = "Job cancelled"
                    slot.tasks = [{"step": request.kernel_id, "status": "cancelled"}]
                    slot.done_event.set()
                return res
            with self._lock:
                slot.result = res
                slot.status = res.status
                slot.error = res.error
                slot.tasks = [{"step": request.kernel_id, "status": slot.status}]
            self._emit(
                slot=slot,
                step=slot.status,
                receipt_sha256=res.execution_receipt_sha256,
            )
            slot.done_event.set()
            return res

        def _on_done(fut: Future[ExecutionResult]) -> None:
            exc = fut.exception()
            if exc is not None:
                with self._lock:
                    if not slot.done_event.is_set():
                        slot.status = "cancelled" if slot.cancel_event.is_set() else "failed"
                        slot.error = str(exc)
                        slot.tasks = [{"step": request.kernel_id, "status": slot.status}]
                        slot.done_event.set()
                self._emit(slot=slot, step=slot.status)

        slot.future = self._pool.submit(_worker)
        slot.future.add_done_callback(_on_done)
        if wait_sec > 0.0:
            slot.done_event.wait(timeout=wait_sec)
        return self.status(job_id)

    def status(self, job_id: str) -> JobRecord:
        """Return current snapshot for a supervised job."""
        with self._lock:
            slot = self._jobs.get(job_id)
            if slot is None:
                raise KeyError(f"Unknown job_id: {job_id}")
            return JobRecord(
                job_id=slot.job_id,
                session_id=slot.session_id,
                kernel_id=slot.kernel_id,
                status=slot.status,
                tasks=list(slot.tasks),
                result=slot.result,
                error=slot.error,
            )

    def cancel(self, job_id: str) -> JobRecord:
        """Cancel a running or queued job and terminate tracked PGIDs and OCI containers."""
        with self._lock:
            slot = self._jobs.get(job_id)
            if slot is None:
                raise KeyError(f"Unknown job_id: {job_id}")
            slot.cancel_event.set()
            pgids = list(slot.pgids)
            containers = list(slot.containers)
            if slot.future is not None:
                slot.future.cancel()
        for binary, cid in containers:
            subprocess.run([binary, "kill", cid], capture_output=True, timeout=5, check=False)
        for pgid in pgids:
            try:
                os.killpg(pgid, signal.SIGTERM)
            except OSError:
                continue
        with self._lock:
            if slot.status in {"queued", "running"}:
                slot.status = "cancelled"
                slot.tasks = [{"step": slot.kernel_id, "status": "cancelled"}]
                slot.done_event.set()
        self._emit(slot=slot, step="cancelled")
        return self.status(job_id)

    def shutdown(self, *, wait: bool = True) -> None:
        """Cleanly shut down the supervisor thread pool."""
        self._pool.shutdown(wait=wait)
