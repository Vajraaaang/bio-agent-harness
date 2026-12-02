"""Stage a frozen script on the daemon's existing cleanup-verifiable OCI transport."""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import stat
import subprocess
import time
from contextlib import ExitStack, contextmanager, suppress
from pathlib import Path
from uuid import uuid4

from devbench.engine import mounted_kernel_oci as oci
from devbench.engine.tier_a_executor import _write_record
from devbench.engine.workflow_operations import OperationBlocked
from devbench.platform.plugin_jobs import canonical, digest

from .approval import verified_isolation
from .failure_diagnostics import (
    BoundedStreamCapture,
    classify_container_failure,
    make_diagnostics,
)
from .registry import tier2_base_images

_PORT = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,95}\Z")


def _stage(path):
    if not path.is_absolute() or any(c.is_symlink() for c in (path, *path.parents)):
        raise OperationBlocked("input_scope_violation")
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    # Anchor creation and ownership checks to no-follow descriptors. A symlink
    # swap below a writable parent cannot redirect chmod/chown onto user files.
    flags = os.O_NOFOLLOW | os.O_DIRECTORY | os.O_RDONLY
    with ExitStack() as opened:
        parent = os.open("/", flags)
        opened.callback(os.close, parent)
        for component in path.parts[1:]:
            parent = os.open(component, flags, dir_fd=parent)
            opened.callback(os.close, parent)
        for member in ("inputs", "outputs"):
            try:
                os.mkdir(member, mode=0o700, dir_fd=parent)
            except FileExistsError:
                pass
            fd = os.open(member, flags, dir_fd=parent)
            opened.callback(os.close, fd)
            info = os.fstat(fd)
            if info.st_mode & 0o022 or info.st_uid != os.getuid():
                raise OperationBlocked("input_scope_violation")
            if member == "outputs" and os.geteuid() == 0:
                from devbench.engine.method_executor import _container_ids

                os.fchown(fd, *_container_ids())
    return path


def _image(runtime, image):
    observed = runtime._call(
        [
            "image",
            "inspect",
            image,
            "--format",
            '{"id":{{json .Id}},"os":{{json .Os}},"arch":{{json .Architecture}},'
            '"volumes":{{json (index .Config "Volumes")}}}',
        ],
        json_result=True,
        timeout=2,
    )
    if observed["id"] != image or observed["os"] != "linux" or observed["volumes"]:
        raise OperationBlocked("runtime_prerequisite_missing")
    return "linux/" + observed["arch"]


def _command(stage, identity, limits, platform, language, curated=False):
    from devbench.engine.exploratory_images import EXPLORATORY_IMAGE_ID
    from devbench.engine.method_executor import _container_ids

    uid, gid = _container_ids()
    scientific_python = (
        language == "python" and identity["image_id"] != EXPLORATORY_IMAGE_ID
    )
    scientific = curated or scientific_python or language == "r"
    timeout = limits.get("timeout_sec", 300)
    memory = limits.get("memory_mb", 2048 if scientific else 512)
    cpus = limits.get("cpus", 1)
    pids_limit = "128" if scientific else "64"
    tmpfs_size = "134217728" if scientific else "67108864"
    # These are the same two stage mounts and ownership label checked during
    # orphan reconciliation by recover_mounted_container().
    command = [
        "create",
        "--name",
        identity["name"],
        "--pull=never",
        "--platform",
        platform,
        "--network",
        "none",
        "--read-only",
        "--cap-drop",
        "ALL",
        "--security-opt",
        "no-new-privileges=true",
        "--user",
        f"{uid}:{gid}",
        "--pids-limit",
        pids_limit,
        "--memory",
        f"{memory}m",
        "--memory-swap",
        f"{memory}m",
        "--cpus",
        str(cpus),
        "--ulimit",
        "fsize=67108864:67108864",
        "--log-driver",
        "none",
        "--ipc",
        "private",
        "--tmpfs",
        f"/tmp:rw,nosuid,nodev,noexec,size={tmpfs_size},mode=1777",
        "-e",
        "HOME=/tmp",
        "-e",
        "MPLCONFIGDIR=/tmp/mpl",
        "-e",
        "NUMBA_CACHE_DIR=/tmp/numba",
        "-e",
        "OMP_NUM_THREADS=1",
        "-e",
        "OPENBLAS_NUM_THREADS=1",
        "-e",
        "MKL_NUM_THREADS=1",
        "-e",
        "VECLIB_MAXIMUM_THREADS=1",
        "-e",
        "NUMEXPR_NUM_THREADS=1",
        "--label",
        f"{oci._LABEL}={identity['request_sha256']}",
        "--mount",
        f"type=bind,src={stage / 'inputs'},dst=/inputs,readonly,"
        "bind-recursive=disabled",
        "--mount",
        f"type=bind,src={stage / 'outputs'},dst=/outputs,bind-recursive=disabled",
        "--workdir",
        "/outputs",
        "--entrypoint",
        "/usr/bin/timeout",
        identity["image_id"],
        "--signal=KILL",
        str(timeout),
    ]
    interpreter = (
        ["python3.13", "-P", "-s", "-B", "/inputs/script.py"]
        if (curated or scientific_python)
        else ["python3", "-I", "-B", "/inputs/script.py"]
        if language == "python"
        else [
            "Rscript",
            "--vanilla",
            "-e",
            "invisible(parse('/inputs/script.R')); "
            "source('/inputs/script.R', chdir=FALSE)",
        ]
    )
    return [
        *command,
        "python3",
        "-I",
        "-S",
        "-B",
        "/inputs/.devbench-launch.py",
        *interpreter,
    ]


def _output_budget(outputs):
    total = 0
    with os.scandir(outputs) as entries:
        for count, entry in enumerate(entries, start=1):
            info = entry.stat(follow_symlinks=False)
            total += info.st_size
            reason = None
            if count > 64:
                reason = "Container wrote more than 64 output files."
            elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                reason = (
                    "Container wrote a non-regular file or hardlink in /outputs "
                    f"({entry.name})."
                )
            elif info.st_size > 64 * 1024**2:
                reason = (
                    f"Output file '{entry.name}' exceeded the 64 MiB per-file "
                    "output limit."
                )
            elif total > 256 * 1024**2:
                reason = "Container outputs exceeded the 256 MiB total output budget."
            if reason is not None:
                raise OperationBlocked(
                    "resource_quota_exceeded",
                    diagnostics=make_diagnostics(
                        error_code="resource_quota_exceeded",
                        failure_kind="resource_quota_exceeded",
                        summary=reason,
                        remediation=(
                            "Write compact regular output files within the 64 MiB "
                            "per-file and 256 MiB total limits."
                        ),
                    ),
                )


def _stop_attach(process):
    if process is None:
        return
    if process.poll() is None:
        with suppress(OSError):
            process.terminate()
        try:
            process.wait(timeout=1.5)
        except subprocess.TimeoutExpired:
            with suppress(OSError):
                process.kill()
            with suppress(subprocess.TimeoutExpired, OSError):
                process.wait(timeout=1.5)


def _launch_attached(runtime, container):
    attach_proc = subprocess.Popen(
        runtime.command(["start", "--attach", container]),
        env=runtime.env,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
    )
    stderr_capture = BoundedStreamCapture(attach_proc.stderr)
    try:
        # Confirm the daemon accepted start before releasing the admission fence.
        accept_end = time.monotonic() + 3.0
        while time.monotonic() < accept_end and attach_proc.poll() is None:
            probe = runtime._call(
                ["container", "inspect", container, "--format", "{{json .State}}"],
                json_result=True,
                timeout=2,
            )
            started_at = probe.get("StartedAt")
            if probe.get("Running") or (
                isinstance(started_at, str)
                and started_at
                and not started_at.startswith("0001-")
            ):
                break
            time.sleep(0.02)
    except BaseException:
        _stop_attach(attach_proc)
        stderr_capture.finish(timeout=1.0)
        raise
    return attach_proc, stderr_capture


def _collect_stderr(attach_proc, stderr_capture, *, wait_sec):
    attach_rc = None
    if attach_proc is not None:
        if wait_sec > 0:
            with suppress(subprocess.TimeoutExpired, OSError):
                attach_proc.wait(timeout=wait_sec)
        attach_rc = attach_proc.poll()
        _stop_attach(attach_proc)
    if stderr_capture is None:
        return attach_rc, ""
    return attach_rc, stderr_capture.finish(timeout=max(1.0, wait_sec))


def _state_never_started(observed):
    status_str = observed.get("Status")
    started_at = observed.get("StartedAt")
    return status_str == "created" or (
        isinstance(started_at, str)
        and started_at.startswith("0001-")
        and status_str != "exited"
    )


def _start_bounded(
    jobs,
    rid,
    runtime,
    container,
    stage,
    timeout,
    *,
    memory_limit_mb=None,
    language=None,
    lane="tier2_exploratory",
):
    can_attach = callable(getattr(runtime, "command", None)) and isinstance(
        getattr(runtime, "env", None), dict
    )
    attach_proc = None
    stderr_capture = None
    try:
        started_mono = time.monotonic()
        with jobs.worker_admission(rid):
            if can_attach:
                attach_proc, stderr_capture = _launch_attached(runtime, container)
            else:
                runtime._call(["start", container], timeout=3)
        end = time.monotonic() + timeout + 2
        while True:
            _output_budget(stage / "outputs")
            observed = runtime._call(
                ["container", "inspect", container, "--format", "{{json .State}}"],
                json_result=True,
                timeout=2,
            )
            never_started = (not observed["Running"]) and _state_never_started(observed)
            waiting_for_start = (
                never_started
                and attach_proc is not None
                and attach_proc.poll() is None
            )
            if not observed["Running"] and not waiting_for_start:
                attach_rc, stderr_text = _collect_stderr(
                    attach_proc, stderr_capture, wait_sec=2.0
                )
                if never_started and attach_proc is not None:
                    # Re-inspect once after attach exits to eliminate TOCTOU races
                    # where the container started and exited right after inspect.
                    with suppress(RuntimeError, ValueError, OSError):
                        observed = runtime._call(
                            [
                                "container",
                                "inspect",
                                container,
                                "--format",
                                "{{json .State}}",
                            ],
                            json_result=True,
                            timeout=2,
                        )
                    never_started = (not observed["Running"]) and _state_never_started(
                        observed
                    )
                _output_budget(stage / "outputs")
                failed = (
                    observed["ExitCode"] != 0
                    or observed["Running"]
                    or never_started
                    or (attach_rc is not None and attach_rc != 0)
                    or bool(observed.get("Error"))
                    or bool(observed.get("OOMKilled"))
                )
                if failed:
                    error_code, diag = classify_container_failure(
                        state=observed,
                        stderr_text=stderr_text,
                        memory_limit_mb=memory_limit_mb,
                        timeout_sec=timeout,
                        elapsed_sec=time.monotonic() - started_mono,
                        lane=lane,
                        language=language,
                        attach_exit_code=attach_rc,
                        workspace=getattr(jobs, "workspace", None),
                    )
                    raise OperationBlocked(error_code, diagnostics=diag)
                return
            if time.monotonic() >= end:
                attach_rc, stderr_text = _collect_stderr(
                    attach_proc, stderr_capture, wait_sec=0.0
                )
                error_code, diag = classify_container_failure(
                    state=observed,
                    stderr_text=stderr_text,
                    memory_limit_mb=memory_limit_mb,
                    timeout_sec=timeout,
                    elapsed_sec=time.monotonic() - started_mono,
                    lane=lane,
                    language=language,
                    timed_out_by_host=True,
                    attach_exit_code=attach_rc,
                    workspace=getattr(jobs, "workspace", None),
                )
                raise OperationBlocked(error_code, diagnostics=diag)
            time.sleep(0.05)
    finally:
        _stop_attach(attach_proc)
        if stderr_capture is not None:
            stderr_capture.finish(timeout=1.0)


def isolated(jobs, plan, stage, *, rid=None):
    from devbench.engine.exploratory_images import EXPLORATORY_IMAGE_ID

    image = plan["exploratory_code"]["base_image_id"]
    lang = plan["exploratory_code"]["language"]
    if not plan.get("_curated_diagnostic") and not any(
        row["image_id"] == image and row["language"] == lang
        for row in tier2_base_images()
    ):
        raise OperationBlocked("runtime_prerequisite_missing")
    sha, attempt = digest(plan), uuid4().hex
    identity = oci._identity(sha, image, attempt)
    if rid:
        jobs.stage(
            rid,
            mounted_container={
                "stage": str(stage),
                "request_sha": sha,
                "image_id": image,
                "attempt_id": attempt,
            },
        )
    limits = {
        k: v
        for k, v in (plan.get("resource_override") or {}).items()
        if v is not None
    }
    curated = plan.get("_curated_diagnostic", False)
    scientific = (
        curated or lang == "r" or (lang == "python" and image != EXPLORATORY_IMAGE_ID)
    )
    base_memory_mb = 2048 if scientific else 512
    if rid is not None and limits.get("memory_mb") is None:
        from .resource_sizing import (
            docker_engine_memory_mb,
            resolve_plan_memory_mb,
            stage_input_sizes_bytes,
        )

        managed_fn = getattr(jobs, "managed_run", None)
        managed = managed_fn(rid) if callable(managed_fn) else None
        allocated_mb = (
            managed["memory_mb"]
            if managed and type(managed.get("memory_mb")) is int
            else None
        )
        engine_mb = docker_engine_memory_mb()
        is_control_plan = plan.get("format") == "devbench.control-plan/1"
        supervisor_cap = (
            allocated_mb
            if is_control_plan and allocated_mb is not None and allocated_mb >= 256
            else None
        )
        estimated_mb = resolve_plan_memory_mb(
            plan,
            input_sizes_bytes=stage_input_sizes_bytes(stage / "inputs"),
            supervisor_budget_mb=supervisor_cap,
            engine_memory_mb=engine_mb,
        )
        if supervisor_cap is not None:
            effective_mb = min(estimated_mb, supervisor_cap)
        else:
            effective_mb = max(base_memory_mb, estimated_mb)
            if allocated_mb is not None and allocated_mb >= 256:
                effective_mb = max(effective_mb, allocated_mb)
            if isinstance(engine_mb, int) and engine_mb > 0:
                usable = min(
                    engine_mb, max(512, (int(engine_mb * 0.80) // 256) * 256)
                )
                effective_mb = min(effective_mb, usable)
        limits["memory_mb"] = effective_mb
    memory_limit_mb = limits.get("memory_mb", base_memory_mb)
    timeout_sec = limits.get("timeout_sec", 300)
    lane = (
        "tier1_curated" if curated else plan.get("execution_lane", "tier2_exploratory")
    )
    with oci._oci_lock(stage.parent), oci._private_runtime(stage) as runtime:
        command = _command(
            stage,
            identity,
            limits,
            _image(runtime, image),
            lang,
            curated,
        )
        intent = {**identity, **oci._daemon(runtime)}
        _write_record(stage.parent / oci._INTENT, intent)
        try:
            container = runtime._call(command, timeout=3 if rid is None else 30)
            observed = oci._owned(runtime, intent["name"], image, sha, container)
            _write_record(
                stage.parent / oci._CREATED, {**intent, "container_id": container}
            )
            proof = {"stage": str(stage), "document": observed}
            if not verified_isolation(jobs.workspace, plan, proof):
                raise OperationBlocked("runtime_prerequisite_missing")
            if rid:
                _start_bounded(
                    jobs,
                    rid,
                    runtime,
                    container,
                    stage,
                    timeout_sec,
                    memory_limit_mb=memory_limit_mb,
                    language=lang,
                    lane=lane,
                )
            return proof
        finally:
            cleanup = oci._clean(runtime, stage, intent)
            if oci._daemon(runtime) != {
                k: intent[k] for k in ("daemon_id", "endpoint")
            }:
                raise OperationBlocked("runtime_prerequisite_missing")
            _write_record(stage.parent / oci._RECOVERED, cleanup)


@contextmanager
def inspect_isolation(jobs, plan):
    # A no-start probe observes actual daemon configuration before auto-approval.
    # The worker independently checks its data-bearing container before start.
    stage = _stage(
        jobs.workspace / ".devbench-daemon" / "policy-probes" / uuid4().hex / "stage"
    )
    attempt = stage.parent
    with ExitStack() as cleanup:
        fd = os.open(attempt.parent, os.O_DIRECTORY | os.O_RDONLY | os.O_NOFOLLOW)
        cleanup.callback(os.close, fd)
        identity = os.stat(attempt.name, dir_fd=fd, follow_symlinks=False)
        try:
            try:
                observation = isolated(jobs, plan, stage)
            except (ValueError, RuntimeError, OSError):
                observation = None
            yield observation
        finally:
            # Preserve evidence of uncertain removal and delete only our attempt.
            if not os.path.samestat(identity, attempt.lstat()):
                raise OperationBlocked("input_scope_violation")
            proof = oci._optional_record(attempt, oci._RECOVERED)
            if not (attempt / oci._INTENT).exists() or (
                proof is not None and proof.get("cleanup_confirmed") is True
            ):
                shutil.rmtree(attempt.name, dir_fd=fd)


def _stage_inputs(ctx, bindings, directory):
    from .intake import verify_artifact_file, verify_artifact_identity

    manifest = {}
    for port, record in bindings.items():
        if not _PORT.fullmatch(port):
            raise OperationBlocked("invalid_request")
        ref = record["ref"]
        source = Path(record["path"])
        if port in {"bindings.json", "parameters.json", "script.py", "script.R"}:
            raise OperationBlocked("invalid_request")
        dest = directory / port
        if source.is_dir():
            verify_artifact_identity(
                ctx, record, until=float("inf"), allow_private=ctx.offline_only
            )
            # Reject symlinks and special files during the mounted snapshot.
            from ._sources import DirectoryInventory

            shutil.copytree(source, dest, symlinks=True)
            if DirectoryInventory(dest, float("inf")).sha256 != (
                record["detail"].get("source_sha256") or ref["sha256"]
            ):
                raise OperationBlocked("plan_identity_mismatch")
        else:
            with (
                verify_artifact_file(
                    ctx, record, until=float("inf"), allow_private=ctx.offline_only
                ) as stream,
                dest.open("xb") as out,
            ):
                sha = hashlib.sha256()
                while block := stream.read(1024 * 1024):
                    out.write(block)
                    sha.update(block)
            native_sha = record["detail"].get("source_sha256") or ref["sha256"]
            if sha.hexdigest() != native_sha:
                raise OperationBlocked("plan_identity_mismatch")
        manifest[port] = {
            "path": "/inputs/" + dest.name,
            "format": ref["format"],
            "representation_class": ref["representation_class"],
        }
    return manifest


def run_script(ctx, jobs, rid, plan, bindings, directory):
    code = plan["exploratory_code"]
    source = code["source_code"].encode()
    if hashlib.sha256(source).hexdigest() != plan["script_sha256"]:
        raise OperationBlocked("plan_identity_mismatch")
    stage = _stage(directory / "stage")
    inputs = stage / "inputs"
    script = inputs / ("script.py" if code["language"] == "python" else "script.R")
    script.write_bytes(source)
    shutil.copyfile(
        Path(__file__).with_name("guest_launch.py"), inputs / ".devbench-launch.py"
    )
    manifest = _stage_inputs(ctx, bindings, inputs)
    (inputs / "bindings.json").write_bytes(canonical(manifest))
    (inputs / "parameters.json").write_bytes(canonical(code.get("parameters") or {}))
    if os.geteuid() == 0:
        from devbench.engine.method_executor import _container_ids

        uid, gid = _container_ids()
        os.chown(stage / "outputs", uid, gid)
        inputs.chmod(0o755)
        for path in inputs.rglob("*"):
            path.chmod(0o755 if path.is_dir() else 0o444)
    try:
        isolated(jobs, plan, stage, rid=rid)
        # The runtime is gone. Detach files from its writable mount before
        # publishing them, including outputs that will subsequently be rejected.
        retained = directory / "produced"
        (stage / "outputs").rename(retained)
        (stage / "outputs").mkdir(mode=0o700)
        return retained
    finally:
        if (stage.parent / oci._RECOVERED).is_file():
            shutil.rmtree(inputs)
            shutil.rmtree(stage / "outputs")
            inputs.mkdir(mode=0o700)
            (stage / "outputs").mkdir(mode=0o700)
