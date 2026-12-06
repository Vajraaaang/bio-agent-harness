"""Hardened OCI-only container execution with live pre-start container inspect."""

from __future__ import annotations

import shutil
import subprocess
import tempfile
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from devharness.custody.canonical import FrozenContract, NonemptyText, parse_strict_json
from devharness.runtime.images import EngineKind, probe_engines

DEFAULT_SECCOMP_PROFILE = Path(__file__).resolve().parent / "seccomp" / "minimal-compute.json"

REQUIRED_SECCOMP_DENIED_SYSCALLS: frozenset[str] = frozenset(
    {
        "add_key",
        "bpf",
        "io_uring_enter",
        "io_uring_register",
        "io_uring_setup",
        "kexec_load",
        "keyctl",
        "mount",
        "perf_event_open",
        "process_vm_readv",
        "process_vm_writev",
        "ptrace",
        "request_key",
        "umount2",
        "unshare",
        "userfaultfd",
    }
)


class OciIsolationError(RuntimeError):
    """Raised when OCI confinement, seccomp, inspect, or runtime checks fail."""


class OciExecutionSpec(FrozenContract):
    """Hardened container execution specification."""

    image_ref: NonemptyText
    command: tuple[NonemptyText, ...]
    input_dir: str | None = None
    output_quota_mb: int = 256
    memory_mb: int = 2048
    cpus: float = 2.0
    pids_limit: int = 128
    timeout_sec: float = 120.0
    env: dict[str, str] = {}
    uid: int = 65534
    gid: int = 65534


class ContainerInspectReport(FrozenContract):
    """Post-create, pre-start live container security verification report."""

    container_id: NonemptyText
    network_mode: NonemptyText
    readonly_rootfs: bool
    cap_drop: tuple[str, ...]
    security_opts: tuple[str, ...]
    privileged: bool
    outputs_tmpfs_opts: str
    mounts_all_readonly: bool


class OciExecutionResult(FrozenContract):
    """Outcome of a single OCI container execution."""

    engine: EngineKind
    container_id: str
    returncode: int
    stdout: str
    stderr: str
    timed_out: bool
    inspect_report: ContainerInspectReport | None = None


def verify_seccomp_profile(profile_path: Path = DEFAULT_SECCOMP_PROFILE) -> dict[str, Any]:
    """Validate that the OCI seccomp profile explicitly blocks high-risk syscalls."""
    if not profile_path.exists():
        raise OciIsolationError(f"Seccomp profile missing: {profile_path}")
    parsed = parse_strict_json(profile_path.read_bytes())
    if not isinstance(parsed, dict):
        raise OciIsolationError("Seccomp profile root must be a JSON object")
    denied: set[str] = set()
    for entry in parsed.get("syscalls", []):
        if not isinstance(entry, dict):
            continue
        if entry.get("action") in {"SCMP_ACT_ERRNO", "SCMP_ACT_KILL", "SCMP_ACT_KILL_PROCESS"}:
            for name in entry.get("names", []):
                if isinstance(name, str):
                    denied.add(name)
    missing = sorted(REQUIRED_SECCOMP_DENIED_SYSCALLS - denied)
    if missing:
        raise OciIsolationError(f"Seccomp profile missing mandatory denied syscalls: {missing}")
    return parsed


def build_create_command(
    *,
    engine: EngineKind,
    binary: str,
    spec: OciExecutionSpec,
    container_name: str,
    seccomp_path: Path,
) -> list[str]:
    """Build hardened OCI create/exec arguments with kernel-enforced /outputs quota."""
    if spec.output_quota_mb <= 0 or spec.output_quota_mb > 8192:
        raise OciIsolationError("output_quota_mb must be between 1 and 8192")
    if engine == "apptainer":
        cmd = [
            binary,
            "exec",
            "--containall",
            "--net",
            "--network=none",
            "--no-home",
            "--ro",
            "--workdir",
            f"/tmp/{container_name}",
        ]
        if spec.input_dir is not None:
            cmd.extend(["--bind", f"{spec.input_dir}:/inputs:ro"])
        cmd.extend([spec.image_ref, *spec.command])
        return cmd

    tmpfs_spec = f"/outputs:rw,noexec,nosuid,nodev,size={spec.output_quota_mb}m"
    cmd = [
        binary,
        "create",
        "--name",
        container_name,
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true",
        f"--security-opt=seccomp={seccomp_path.resolve()}",
        "--user",
        f"{spec.uid}:{spec.gid}",
        "--pids-limit",
        str(spec.pids_limit),
        "--memory",
        f"{spec.memory_mb}m",
        "--cpus",
        str(spec.cpus),
        "--tmpfs",
        tmpfs_spec,
        "--workdir",
        "/outputs",
    ]
    if spec.input_dir is not None:
        cmd.extend(["--mount", f"type=bind,src={spec.input_dir},dst=/inputs,readonly"])
    for key, val in sorted(spec.env.items()):
        cmd.extend(["-e", f"{key}={val}"])
    cmd.extend([spec.image_ref, *spec.command])
    return cmd


def _verify_inspect_tmpfs_and_mounts(
    host_cfg: Mapping[str, Any],
    mounts: Any,
    *,
    expected_quota_mb: int,
) -> tuple[str, bool]:
    tmpfs_map = host_cfg.get("Tmpfs")
    outputs_opts = str(tmpfs_map.get("/outputs") or "") if isinstance(tmpfs_map, Mapping) else ""
    if not outputs_opts:
        raise OciIsolationError("Missing kernel-enforced /outputs tmpfs mount")
    expected_size = f"size={expected_quota_mb}m"
    for req_flag in ("noexec", "nosuid", "nodev", expected_size):
        if req_flag not in outputs_opts.lower():
            raise OciIsolationError(f"/outputs tmpfs missing {req_flag!r}: {outputs_opts!r}")
    if isinstance(mounts, Sequence):
        for m in mounts:
            if isinstance(m, dict) and bool(m.get("RW", True)):
                raise OciIsolationError(f"Writable bind mount forbidden: {m.get('Destination')}")
    return outputs_opts, True


def verify_container_inspect_payload(
    raw_inspect: Any,
    *,
    container_id: str,
    expected_quota_mb: int,
) -> ContainerInspectReport:
    """Validate Docker/Podman live `inspect` JSON before allowing `container start`."""
    if not isinstance(raw_inspect, list) or not raw_inspect or not isinstance(raw_inspect[0], dict):
        raise OciIsolationError("Empty or malformed OCI inspect output")
    record = raw_inspect[0]
    host_cfg = record.get("HostConfig")
    if not isinstance(host_cfg, dict):
        raise OciIsolationError("Container inspect missing HostConfig")

    network_mode = str(host_cfg.get("NetworkMode") or "")
    if network_mode != "none":
        raise OciIsolationError(f"Container NetworkMode must be 'none', got {network_mode!r}")

    readonly_rootfs = bool(host_cfg.get("ReadonlyRootfs"))
    if not readonly_rootfs:
        raise OciIsolationError("Container ReadonlyRootfs must be true")

    privileged = bool(host_cfg.get("Privileged"))
    if privileged:
        raise OciIsolationError("Privileged containers are forbidden")

    cap_drop = tuple(str(c) for c in (host_cfg.get("CapDrop") or []))
    if not any(c.upper() == "ALL" for c in cap_drop):
        raise OciIsolationError(f"Container CapDrop must include ALL, got {cap_drop}")

    sec_opts = tuple(str(o) for o in (host_cfg.get("SecurityOpt") or []))
    if not any("no-new-privileges" in o for o in sec_opts):
        raise OciIsolationError(f"Missing no-new-privileges in SecurityOpt: {sec_opts}")
    if not any("seccomp=" in o or "seccomp:" in o for o in sec_opts):
        raise OciIsolationError(f"Missing seccomp profile in SecurityOpt: {sec_opts}")

    outputs_opts, mounts_all_readonly = _verify_inspect_tmpfs_and_mounts(
        host_cfg,
        record.get("Mounts") or [],
        expected_quota_mb=expected_quota_mb,
    )
    return ContainerInspectReport(
        container_id=container_id,
        network_mode=network_mode,
        readonly_rootfs=readonly_rootfs,
        cap_drop=cap_drop,
        security_opts=sec_opts,
        privileged=privileged,
        outputs_tmpfs_opts=outputs_opts,
        mounts_all_readonly=mounts_all_readonly,
    )


class OciEngine:
    """Single hardened OCI execution facade (Docker / rootless Podman / Apptainer)."""

    def __init__(
        self,
        *,
        engine: EngineKind,
        binary: str | None = None,
        seccomp_path: Path = DEFAULT_SECCOMP_PROFILE,
    ) -> None:
        self.engine = engine
        resolved = binary or shutil.which(engine)
        if resolved is None:
            raise OciIsolationError(f"OCI binary for {engine!r} is unavailable")
        self.binary = resolved
        self.seccomp_path = seccomp_path
        verify_seccomp_profile(self.seccomp_path)

    @classmethod
    def auto_detect(cls, seccomp_path: Path = DEFAULT_SECCOMP_PROFILE) -> OciEngine:
        """Select the highest-priority ready OCI engine; fail closed if none is ready."""
        probes = {p.engine: p for p in probe_engines()}
        for candidate in ("podman", "docker", "apptainer"):
            probe = probes.get(candidate)
            if probe is not None and probe.ready and probe.binary_path is not None:
                return cls(engine=candidate, binary=probe.binary_path, seccomp_path=seccomp_path)
        raise OciIsolationError(
            "No ready OCI container runtime found (Docker, Podman, or Apptainer required; "
            "non-OCI subprocess fallback is disabled)"
        )

    def _remove_container(self, container_id: str) -> None:
        subprocess.run(
            [self.binary, "rm", "-f", container_id],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )

    def run(self, spec: OciExecutionSpec) -> OciExecutionResult:
        """Create, live-inspect, start, and reap an OCI container."""
        container_name = f"devharness-{uuid.uuid4().hex[:16]}"
        cmd = build_create_command(
            engine=self.engine,
            binary=self.binary,
            spec=spec,
            container_name=container_name,
            seccomp_path=self.seccomp_path,
        )
        if self.engine == "apptainer":
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=spec.timeout_sec,
                    check=False,
                )
                return OciExecutionResult(
                    engine=self.engine,
                    container_id=container_name,
                    returncode=proc.returncode,
                    stdout=proc.stdout[:16384],
                    stderr=proc.stderr[:16384],
                    timed_out=False,
                    inspect_report=None,
                )
            except subprocess.TimeoutExpired as exc:
                return OciExecutionResult(
                    engine=self.engine,
                    container_id=container_name,
                    returncode=124,
                    stdout=(exc.stdout or b"").decode("utf-8", errors="replace")[:8192]
                    if isinstance(exc.stdout, bytes)
                    else str(exc.stdout or "")[:8192],
                    stderr="Container execution timed out",
                    timed_out=True,
                    inspect_report=None,
                )

        created = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
        if created.returncode != 0:
            raise OciIsolationError(f"OCI container create failed: {created.stderr.strip()[:300]}")
        container_id = created.stdout.strip().splitlines()[0].strip() or container_name
        try:
            insp = subprocess.run(
                [self.binary, "inspect", container_id],
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            if insp.returncode != 0:
                raise OciIsolationError(
                    f"OCI container inspect failed: {insp.stderr.strip()[:240]}"
                )
            parsed_inspect = parse_strict_json(insp.stdout)
            report = verify_container_inspect_payload(
                parsed_inspect,
                container_id=container_id,
                expected_quota_mb=spec.output_quota_mb,
            )
            try:
                started = subprocess.run(
                    [self.binary, "start", "-a", container_id],
                    capture_output=True,
                    text=True,
                    timeout=spec.timeout_sec,
                    check=False,
                )
                return OciExecutionResult(
                    engine=self.engine,
                    container_id=container_id,
                    returncode=started.returncode,
                    stdout=started.stdout[:16384],
                    stderr=started.stderr[:16384],
                    timed_out=False,
                    inspect_report=report,
                )
            except subprocess.TimeoutExpired:
                subprocess.run(
                    [self.binary, "kill", container_id],
                    capture_output=True,
                    timeout=10,
                    check=False,
                )
                return OciExecutionResult(
                    engine=self.engine,
                    container_id=container_id,
                    returncode=124,
                    stdout="",
                    stderr="Container execution timed out",
                    timed_out=True,
                    inspect_report=report,
                )
        finally:
            self._remove_container(container_id)

    def check_r_syntax_in_container(
        self,
        *,
        image_ref: str,
        r_code: str,
        timeout_sec: float = 30.0,
    ) -> dict[str, Any]:
        """Validate R syntax strictly inside the pinned OCI image (no host Rscript)."""
        with tempfile.TemporaryDirectory(prefix="dh_rsyntax_") as tmpdir:
            script_path = Path(tmpdir) / "check_syntax.R"
            script_path.write_text(r_code, encoding="utf-8")
            result = self.run(
                OciExecutionSpec(
                    image_ref=image_ref,
                    command=(
                        "Rscript",
                        "--vanilla",
                        "-e",
                        "parse(file='/inputs/check_syntax.R')",
                    ),
                    input_dir=tmpdir,
                    timeout_sec=timeout_sec,
                    output_quota_mb=16,
                )
            )
        return {
            "valid": result.returncode == 0 and not result.timed_out,
            "returncode": result.returncode,
            "stderr": result.stderr[:1000],
            "container_id": result.container_id,
        }
