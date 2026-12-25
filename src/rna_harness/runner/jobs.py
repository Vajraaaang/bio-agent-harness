"""One detached supervisor per attempt. Durable job state lives only in the study ledger."""

import os
import shutil
import signal
import stat
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from importlib import metadata
from io import BytesIO
from pathlib import Path
from threading import Thread
from typing import Any, Literal
from uuid import uuid4

from ..cas import intake, tree_names
from ..ledger import Ledger
from ..models import (
    Artifact,
    Change,
    CompleteRun,
    DispatchRun,
    JobSpec,
    Model,
    Mutation,
    QueueRun,
    ReconcileRun,
    Refusal,
    WorkerHandle,
    canonical,
    parse,
    require,
)
from . import sandbox

type Phase = Literal["resolve", "stage", "inspect", "retain", "commit"]


class Incident(Model):
    version: Literal["measurement.incident/1"] = "measurement.incident/1"
    manifest: str
    phase: Phase
    failure: Literal["cancelled", "interrupted", "timeout", "io_error", "failed"]
    proposed_revision: int | None
    proposed_receipt: str | None
    clinical_release_allowed: Literal[False] = False


@dataclass
class Progress:
    phase: Phase = "resolve"
    revision: int | None = None
    receipt: str | None = None


@contextmanager
def monitor(record: Callable[[Incident], None], manifest: str) -> Iterator[Progress]:
    """Keep the original exception and a bounded reconciliation key, never parser text."""
    ambient = sys.exception()
    state = Progress()
    try:
        yield state
    except BaseException as exc:
        from ..guardrails.counts import operational

        failure = operational(exc, ambient)
        incident = Incident(
            manifest=manifest,
            phase=state.phase,
            failure=failure or "failed",
            proposed_revision=state.revision,
            proposed_receipt=state.receipt,
        )
        try:
            record(incident)
        except BaseException as journal_error:
            # Preserve the first failure on a journal outage. A fresh cancellation
            # takes precedence and must carry the same reconciliation information.
            note = (
                f"Incident write unconfirmed ({type(journal_error).__name__}): "
                + incident.model_dump_json()
            )
            exc.add_note(note)
            if not isinstance(journal_error, Exception) or operational(journal_error, exc) in (
                "interrupted",
                "cancelled",
            ):
                journal_error.add_note(note)
                raise
        raise


def _commit(
    ledger: Ledger,
    change: Change,
    branch: str = "main",
    *,
    worker: subprocess.Popen[bytes] | None = None,
    idempotency_key: str | None = None,
) -> int:
    """Rebase internal observations on contention. The ledger fences every transition."""
    key = uuid4().hex if idempotency_key is None else idempotency_key
    while True:
        revision = ledger.state().head_seq
        try:
            return ledger._commit(
                Mutation(
                    actor="runner",
                    branch=branch,
                    change=change,
                    expected_rev=revision,
                    idempotency_key=key,
                ),
                worker,
            )
        except Refusal as exc:
            if str(exc) != "STALE_REVISION":
                raise


def _register(ledger: Ledger, key: str, size: int, kind: str, media: str) -> str:
    with ledger.read() as db:
        if db.execute("SELECT 1 FROM artifacts WHERE digest=?", (key,)).fetchone():
            return key
    try:
        _commit(ledger, Artifact(digest=key, byte_size=size, kind=kind, media_type=media))
    except Refusal as exc:
        if str(exc) != "IDENTITY_CONFLICT":
            raise
        with ledger.open_artifact(key):
            pass  # A concurrent publisher registered the same content.
    return key


def publish(
    ledger: Ledger, data: bytes, kind: str = "input", media: str = "application/octet-stream"
) -> str:
    key = sha256(data).hexdigest()
    ledger.objects.install(BytesIO(data), key, len(data))
    return _register(ledger, key, len(data), kind, media)


def spec_digest(spec: JobSpec) -> str:
    """Bind a pre-registration to the exact immutable analysis request."""
    return sha256(canonical(spec.model_dump()).encode()).hexdigest()


def _row(ledger: Ledger, run_id: str) -> dict[str, Any]:
    with ledger.read() as db:
        row = db.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        require(row and row["worker_handle_json"], "UNKNOWN_JOB")
        return dict(row)


def _root(ledger: Ledger, run_id: str) -> Path:
    return ledger.root / sha256(run_id.encode()).hexdigest()


def submit(
    ledger: Ledger,
    spec: JobSpec,
    *,
    freeze_id: str | None = None,
    branch: str = "main",
    run_id: str | None = None,
    idempotency_key: str | None = None,
) -> str:
    """Queue once. Callers can supply a stable run ID for a dropped submission reply."""
    spec = JobSpec.model_validate(spec)
    if idempotency_key is not None:
        require(idempotency_key and run_id is None)
        if prior := _submission(ledger, idempotency_key, spec, branch, freeze_id):
            return prior
    run_id = uuid4().hex if run_id is None else run_id
    tree_names(sorted([*spec.inputs, ".rna-spec", ".rna-metadata"]))
    with ledger.read() as db:
        previous = db.execute("SELECT * FROM runs WHERE run_id=?", (run_id,)).fetchone()
        if previous:
            require(
                previous["spec_digest"] == spec_digest(spec)
                and previous["freeze_id"] == freeze_id
                and previous["branch"] == branch
                and previous["worker_handle_json"],
                "KEY_CONFLICT",
            )
            return run_id
    key = publish(ledger, canonical(spec.model_dump()).encode(), "spec", "application/json")
    if spec.method == "run_code":
        require(freeze_id is None, "INVALID_FREEZE")
        publish(ledger, str(spec.parameters["script"]).encode(), "script", "text/plain")
    try:
        return _start(ledger, spec, key, run_id, branch, freeze_id, idempotency_key=idempotency_key)
    except Refusal as exc:
        # A concurrent submit may win the unique events key while our supervisor
        # is waiting at its stdin gate. Only the winner can release that gate.
        if (
            str(exc) == "KEY_CONFLICT"
            and idempotency_key is not None
            and (prior := _submission(ledger, idempotency_key, spec, branch, freeze_id))
        ):
            return prior
        raise


def _submission(
    ledger: Ledger, key: str, spec: JobSpec, branch: str, freeze_id: str | None
) -> str | None:
    with ledger.read() as db:
        row = db.execute(
            "SELECT kind,branch,payload_json FROM events WHERE idempotency_key=?", (key,)
        ).fetchone()
        if row is None:
            return None
        require(row["kind"] == "QueueRun" and row["branch"] == branch, "KEY_CONFLICT")
        prior = QueueRun.model_validate_json(row["payload_json"])
        require(
            prior.freeze_id == freeze_id and prior.spec_digest == spec_digest(spec), "KEY_CONFLICT"
        )
        return prior.run_id


def _start(
    ledger: Ledger,
    spec: JobSpec,
    key: str,
    run_id: str,
    branch: str,
    freeze_id: str | None,
    retry_of: str | None = None,
    *,
    idempotency_key: str | None = None,
) -> str:
    exploratory = spec.method == "run_code"
    proc = subprocess.Popen(
        [sys.executable, "-I", "-m", "rna_harness.runner.jobs", str(ledger.root), run_id],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
        env=sandbox.worker_env(ledger.root, ledger.root),
        cwd=ledger.root,
    )
    Thread(target=proc.wait, daemon=True).start()
    assert proc.stdin is not None
    assert proc.stdout is not None
    with proc.stdin, proc.stdout:
        # An immediate cancel must reach the handler, even before worker dispatch.
        require(proc.stdout.readline() == b"ready\n", "SUPERVISOR_UNAVAILABLE")
        queue = QueueRun(
            run_id=run_id,
            spec_digest=key,
            method=spec.method,
            isolation=spec.isolation,
            lane="exploratory_unverified"
            if exploratory
            else ("governed_confirmatory" if freeze_id else "governed_exploratory"),
            dependencies=spec.lineage(key),
            freeze_id=freeze_id,
            worker_handle=WorkerHandle(
                supervisor_pid=proc.pid, supervisor_started_utc=sandbox.birth(proc.pid)
            ),
        )
        if retry_of is None:
            _commit(ledger, queue, branch, idempotency_key=idempotency_key)
        else:
            _commit(
                ledger,
                ReconcileRun(
                    run_id=retry_of,
                    decision="retry",
                    failure_reason="WORKER_LOST_RETRIED",
                    retry=queue,
                ),
                branch,
            )
        proc.stdin.write(b"1")
    return run_id


def _elapsed(handle: WorkerHandle) -> int:
    start = datetime.fromisoformat(handle.started_utc or handle.supervisor_started_utc)
    return max(0, int((datetime.now(UTC) - start).total_seconds() * 1e6))


def status(ledger: Ledger, run_id: str) -> dict[str, Any]:
    row = _row(ledger, run_id)
    if row["status"] in ("queued", "running"):
        h = WorkerHandle.model_validate_json(row["worker_handle_json"])
        if not sandbox.live(h.supervisor_pid, h.supervisor_started_utc):
            # Re-read after death: completion may have committed just after our snapshot.
            row = _row(ledger, run_id)
            if row["status"] in ("queued", "running"):
                h = WorkerHandle.model_validate_json(row["worker_handle_json"])
                sandbox.stop_lost_group(h, _root(ledger, run_id))
                if row["isolation"] == "oci" and h.pid is not None:
                    sandbox.stop_container(h.container_owner)
                try:
                    _commit(
                        ledger,
                        CompleteRun(
                            run_id=run_id,
                            status="needs_reconciliation",
                            usage={"observed_wall_us": _elapsed(h)},
                            env_provenance={"isolation": row["isolation"]},
                            failure_reason="SUPERVISOR_LOST",
                        ),
                        row["branch"],
                    )
                except Refusal as exc:
                    if str(exc) != "INVALID_TRANSITION":
                        raise
                row = _row(ledger, run_id)
    return row


def wait(ledger: Ledger, run_id: str, timeout: float | None = None) -> dict[str, Any]:
    start = time.monotonic()
    while (row := status(ledger, run_id))["status"] in ("queued", "running"):
        if timeout is not None and time.monotonic() - start >= timeout:
            raise TimeoutError(run_id)
        time.sleep(0.05)
    return row


def cancel(ledger: Ledger, run_id: str) -> dict[str, Any]:
    row = status(ledger, run_id)
    if row["status"] in ("queued", "running"):
        h = WorkerHandle.model_validate_json(row["worker_handle_json"])
        if sandbox.live(h.supervisor_pid, h.supervisor_started_utc):
            with suppress(ProcessLookupError):
                os.kill(h.supervisor_pid, signal.SIGTERM)
    return wait(ledger, run_id, timeout=30)


def reconcile(
    ledger: Ledger,
    run_id: str,
    decision: Literal["mark_failed", "retry"],
    failure_reason: str | None = None,
) -> str:
    row = status(ledger, run_id)
    require(row["status"] == "needs_reconciliation", "INVALID_TRANSITION")
    h = WorkerHandle.model_validate_json(row["worker_handle_json"])
    sandbox.stop_lost_group(h, _root(ledger, run_id))
    if decision == "retry":
        key = row["spec_digest"]
        return _start(
            ledger, ledger.job_spec(key), key, uuid4().hex, row["branch"], row["freeze_id"], run_id
        )
    require(decision == "mark_failed" and failure_reason, "FAILURE_REASON_REQUIRED")
    _commit(
        ledger,
        ReconcileRun(run_id=run_id, decision=decision, failure_reason=failure_reason or ""),
        row["branch"],
    )
    return run_id


def _stage(ledger: Ledger, root: Path, spec: JobSpec, key: str) -> None:
    root.mkdir(mode=0o700)
    work = root / "work"
    work.mkdir()
    if spec.isolation == "oci":
        work.chmod(0o1777)  # Accessible to nobody in the container, private under root.
    inputs = root / "inputs"
    inputs.mkdir()
    for name, digest in {**spec.inputs, ".rna-spec": key}.items():
        path = inputs / name
        path.parent.mkdir(parents=True, exist_ok=True)
        with ledger.open_artifact(digest) as source, path.open("xb") as dest:
            shutil.copyfileobj(source, dest)
        path.chmod(0o444)
    if spec.method in ("run_de", "aggregate_pseudobulk"):
        # The frozen spec identifies the matrix. Its registration, independent
        # of caller parameters, supplies the declarations for that matrix only.
        matrix = spec.parameters.get("matrix")
        if isinstance(matrix, str) and matrix in spec.inputs:
            with ledger.read() as db:
                metadata_json = db.execute(
                    "SELECT metadata_json FROM artifacts WHERE digest=?", (spec.inputs[matrix],)
                ).fetchone()[0]
            declarations = inputs / ".rna-metadata"
            with declarations.open("x", encoding="utf-8") as file:
                file.write(metadata_json)
            declarations.chmod(0o444)
    for directory, _, _ in inputs.walk():
        directory.chmod(0o555)


def versions() -> dict[str, str]:
    result = {"python": sys.version.split()[0]}
    for name in (
        "rna-harness",
        "pydeseq2",
        "anndata",
        "scanpy",
        "numpy",
        "scipy",
        "pandas",
        "pyarrow",
        "statsmodels",
        "patsy",
    ):
        with suppress(metadata.PackageNotFoundError):
            result[name] = metadata.version(name)
    return result


def _files(directory: Path) -> Iterator[Path]:
    for path in directory.iterdir():
        mode = path.lstat().st_mode
        if stat.S_ISDIR(mode):
            yield from _files(path)
        else:
            require(stat.S_ISREG(mode) and path.lstat().st_nlink == 1, "UNSAFE_OUTPUT")
            yield path


def harvest(ledger: Ledger, root: Path, quota: int, *, exploratory: bool = False) -> dict[str, str]:
    """Repeat a torn directory observation, never the worker or its spend."""
    for attempt in range(3):
        try:
            files: dict[str, tuple[Path, str, int]] = {}
            total = 0
            for path in (root / "stdout", root / "stderr", *_files(root / "work")):
                size = path.lstat().st_size
                total += size
                require(total <= quota, "DISK_QUOTA")
                name = path.relative_to(root).as_posix()
                if not name.startswith("work/.cache/"):
                    files[name] = (path, sandbox.fingerprint(path), size)
            intake(ledger.objects, files)
            break
        except FileNotFoundError:
            if attempt == 2:
                raise
    return {
        name: _register(
            ledger,
            digest,
            size,
            "exploratory_unverified"
            if exploratory
            else ("log" if name in ("stdout", "stderr") else "output"),
            "application/vnd.apache.parquet"
            if name.endswith(".parquet")
            else "application/octet-stream",
        )
        for name, (_, digest, size) in files.items()
    }


def _observe(ledger: Ledger, env: dict[str, Any], files: dict[str, str]) -> str:
    env["outputs"] = files
    for path, field in (("work/.versions", "packages"), ("work/.session", "r_session")):
        if path in files and not (field == "packages" and "packages" in env):
            with ledger.open_artifact(files[path]) as source:
                raw = source.read(128 * 1024)
                if field == "packages":
                    env[field] = parse(raw)
                else:
                    env[field] = raw.decode(errors="replace")
    digest = publish(ledger, canonical(env).encode(), "environment", "application/json")
    env["environment_digest"] = digest
    return publish(ledger, canonical(files).encode(), "manifest", "application/json")


def _supervise(ledger: Ledger, run_id: str, cancelled: Callable[[], bool]) -> None:
    row = _row(ledger, run_id)
    key, branch = row["spec_digest"], row["branch"]
    h = WorkerHandle.model_validate_json(row["worker_handle_json"])
    root = _root(ledger, run_id)
    env = {k: row[k] for k in ("run_id", "method", "lane", "freeze_id", "spec_digest", "isolation")}
    meter = sandbox.Meter()
    container_usage: dict[str, int] = {}

    def usage() -> dict[str, int]:
        return {
            **container_usage,
            "wall_us": _elapsed(h),
            "cpu_us": meter.cpu_us,
            "peak_bytes": meter.peak,
            "read_blocks": meter.read_blocks,
            "written_blocks": meter.written_blocks,
        }

    def incident(info: Incident) -> None:
        env["incident"] = info.model_dump()
        exc = sys.exception()
        reason = str(exc) if isinstance(exc, Refusal) else type(exc).__name__
        _commit(
            ledger,
            CompleteRun(
                run_id=run_id,
                status="failed"
                if isinstance(exc, Refusal) and reason != "CONTAINER_NOT_CLEAN"
                else "needs_reconciliation",
                failure_reason=reason,
                usage=usage(),
                env_provenance=env,
            ),
            branch,
        )

    with monitor(incident, key) as progress:
        spec = ledger.job_spec(key)
        env.update(
            inputs=spec.inputs,
            image_digest=spec.image,
            usage_scope="docker_client" if spec.isolation == "oci" else "process_group",
        )
        if spec.isolation == "process_only":
            env["packages"] = versions()
        if spec.method == "run_code":
            env["script_digest"] = sha256(str(spec.parameters["script"]).encode()).hexdigest()
        progress.phase = "stage"
        _stage(ledger, root, spec, key)
        owner = sandbox.container_owner(root, h) if spec.isolation == "oci" else None
        proc = sandbox.launch(spec, root, owner)
        try:
            assert proc.stdin is not None
            with proc.stdin:
                h = WorkerHandle(
                    supervisor_pid=h.supervisor_pid,
                    supervisor_started_utc=h.supervisor_started_utc,
                    pid=proc.pid,
                    container_owner=owner,
                    started_utc=sandbox.birth(proc.pid),
                )
                _commit(ledger, DispatchRun(run_id=run_id, worker_handle=h), branch)
                if not cancelled():
                    proc.stdin.write(b"1")
            progress.phase = "inspect"
            # wait4 without per-tick process-table or filesystem scans.
            while not cancelled() and not sandbox.reaped(proc, meter):
                time.sleep(0.2)
        finally:
            sandbox.reap_group(proc, meter)
            if spec.isolation == "oci" and (cancelled() or proc.returncode != 0):
                require(sandbox.stop_container(h.container_owner), "CONTAINER_NOT_CLEAN")
        progress.phase = "retain"
        files = harvest(ledger, root, spec.quota_bytes, exploratory=spec.method == "run_code")
        if spec.isolation == "oci" and "work/.rusage" in files:
            names = (
                "container_cpu_us",
                "container_peak_bytes",
                "container_read_blocks",
                "container_written_blocks",
            )
            with ledger.open_artifact(files["work/.rusage"]) as log:
                measurements = map(int, log.read(256).split())
                container_usage.update(zip(names, measurements, strict=True))
        if "work/adapter.R" in files:
            env["adapter_digest"] = files["work/adapter.R"]
        output = _observe(ledger, env, files)
        reason = None
        outcome: Literal["succeeded", "failed", "abstained", "needs_reconciliation"] = "succeeded"
        if cancelled():
            outcome, reason = "failed", "CANCELLED"
        elif (
            proc.returncode is None
            or proc.returncode < 0
            or not meter.cleaned
            or (spec.isolation == "oci" and proc.returncode >= 128)
        ):
            outcome, reason = "needs_reconciliation", f"WORKER_LOST:{proc.returncode}"
        elif proc.returncode == 42 and spec.method != "run_code":
            outcome, reason = "abstained", "GUARDRAIL_ABSTENTION"
        elif proc.returncode:
            outcome, reason = "failed", f"EXIT:{proc.returncode}"
        elif spec.method != "run_code":
            output = files["work/results.parquet"]
        progress.phase = "commit"
        progress.receipt = output
        progress.revision = ledger.state().head_seq
        _commit(
            ledger,
            CompleteRun(
                run_id=run_id,
                status=outcome,
                failure_reason=reason,
                output_digest=output,
                usage=usage(),
                env_provenance=env,
            ),
            branch,
            worker=proc,
        )


if __name__ == "__main__":
    stopped = False

    def _stop(*_: object) -> None:
        global stopped
        stopped = True

    signal.signal(signal.SIGTERM, _stop)
    print("ready", flush=True)
    if sys.stdin.buffer.read(1) == b"1":
        _supervise(Ledger(Path(sys.argv[1])), sys.argv[2], lambda: stopped)
