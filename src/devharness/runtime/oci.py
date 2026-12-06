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
    output_dir: str | None = None
    output_quota_mb: int = 256
    memory_mb: int = 2048
    cpus: float = 2.0
    pids_limit: int = 128
    timeout_sec: float = 120.0
    env: dict[str, str] = {}
    uid: int = 65534
    gid: int = 65534
    allow_local_tag: bool = False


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
    """Validate default-deny seccomp profile explicitly blocking high-risk syscalls."""
    if not profile_path.exists():
        raise OciIsolationError(f"Seccomp profile missing: {profile_path}")
    parsed = parse_strict_json(profile_path.read_bytes())
    if not isinstance(parsed, dict):
        raise OciIsolationError("Seccomp profile root must be a JSON object")
    default_action = str(parsed.get("defaultAction") or "")
    if default_action not in {"SCMP_ACT_ERRNO", "SCMP_ACT_KILL", "SCMP_ACT_KILL_PROCESS"}:
        raise OciIsolationError(
            f"Seccomp profile must be default-deny (SCMP_ACT_ERRNO), got {default_action!r}"
        )
    allowed: set[str] = set()
    denied: set[str] = set()
    for entry in parsed.get("syscalls", []):
        if not isinstance(entry, dict):
            continue
        act = str(entry.get("action") or "")
        names = [str(n) for n in entry.get("names", []) if isinstance(n, str)]
        if act == "SCMP_ACT_ALLOW":
            allowed.update(names)
        elif act in {"SCMP_ACT_ERRNO", "SCMP_ACT_KILL", "SCMP_ACT_KILL_PROCESS"}:
            denied.update(names)
    leaked = sorted(REQUIRED_SECCOMP_DENIED_SYSCALLS & allowed)
    if leaked:
        raise OciIsolationError(f"Seccomp profile allows forbidden syscalls: {leaked}")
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
    if spec.uid <= 0 or spec.gid <= 0:
        raise OciIsolationError("Container must run as non-root uid/gid")
    if not spec.allow_local_tag and "@sha256:" not in spec.image_ref:
        raise OciIsolationError(
            "Container image_ref must be pinned to an immutable @sha256: digest"
        )
    if engine == "apptainer":
        raise OciIsolationError(
            "Apptainer backend disabled until pre-start seccomp/inspect parity is verified"
        )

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
    tokens = {tok.strip().lower() for tok in outputs_opts.split(",") if tok.strip()}
    expected_size = f"size={expected_quota_mb}m"
    for req_flag in ("rw", "noexec", "nosuid", "nodev", expected_size):
        if req_flag not in tokens:
            raise OciIsolationError(f"/outputs tmpfs missing {req_flag!r}: {outputs_opts!r}")
    if isinstance(mounts, Sequence):
        for m in mounts:
            if not isinstance(m, dict):
                continue
            m_type = str(m.get("Type") or "").lower()
            if m_type == "tmpfs" and str(m.get("Destination") or "") == "/outputs":
                continue
            if bool(m.get("RW", True)):
                raise OciIsolationError(f"Writable bind mount forbidden: {m.get('Destination')}")
    return outputs_opts, True


def _verify_security_opts(host_cfg: Mapping[str, Any]) -> tuple[str, ...]:
    sec_opts = tuple(str(o) for o in (host_cfg.get("SecurityOpt") or []))
    if any("no-new-privileges:false" in o.lower() for o in sec_opts):
        raise OciIsolationError(f"no-new-privileges disabled in SecurityOpt: {sec_opts}")
    if not any(
        o.strip().lower() in {"no-new-privileges", "no-new-privileges:true"} for o in sec_opts
    ):
        raise OciIsolationError(f"Missing no-new-privileges:true in SecurityOpt: {sec_opts}")
    if any(
        "seccomp=unconfined" in o.lower() or "seccomp:unconfined" in o.lower() for o in sec_opts
    ):
        raise OciIsolationError(f"seccomp=unconfined forbidden in SecurityOpt: {sec_opts}")
    if not any(
        (o.startswith("seccomp=") or o.startswith("seccomp:")) and not o.endswith("unconfined")
        for o in sec_opts
    ):
        raise OciIsolationError(f"Missing seccomp profile in SecurityOpt: {sec_opts}")
    return sec_opts


def _verify_resource_and_user_limits(
    record: Mapping[str, Any], host_cfg: Mapping[str, Any], *, expected_user: str | None
) -> None:
    if host_cfg.get("CapAdd"):
        raise OciIsolationError(f"Container CapAdd is forbidden: {host_cfg.get('CapAdd')}")
    if [d for d in (host_cfg.get("Devices") or []) if d]:
        raise OciIsolationError("Host device passthrough forbidden")
    for ns_key in ("PidMode", "IpcMode", "UTSMode"):
        if str(host_cfg.get(ns_key) or "").lower() == "host":
            raise OciIsolationError(f"Host {ns_key} sharing is forbidden")
    mem_val = host_cfg.get("Memory")
    if isinstance(mem_val, (int, float)) and mem_val <= 0 and "Memory" in host_cfg:
        raise OciIsolationError("Container Memory limit must be > 0 when present")
    pids_val = host_cfg.get("PidsLimit")
    if isinstance(pids_val, int) and pids_val <= 0 and "PidsLimit" in host_cfg:
        raise OciIsolationError("Container PidsLimit must be > 0 when present")
    cfg = record.get("Config")
    if isinstance(cfg, dict) and expected_user is not None:
        actual_user = str(cfg.get("User") or "").strip()
        if actual_user in {"", "0", "0:0", "root"} or (
            actual_user != expected_user and ":" in expected_user
        ):
            raise OciIsolationError(
                f"Container must run as non-root {expected_user!r}, got {actual_user!r}"
            )


def verify_container_inspect_payload(
    raw_inspect: Any,
    *,
    container_id: str,
    expected_quota_mb: int,
    expected_user: str | None = "65534:65534",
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

    _verify_resource_and_user_limits(record, host_cfg, expected_user=expected_user)
    sec_opts = _verify_security_opts(host_cfg)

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
        for candidate in ("podman", "docker"):
            probe = probes.get(candidate)
            if probe is not None and probe.ready and probe.binary_path is not None:
                return cls(engine=candidate, binary=probe.binary_path, seccomp_path=seccomp_path)
        raise OciIsolationError(
            "No ready OCI container runtime found (Docker or rootless Podman required; "
            "Apptainer and non-OCI subprocess fallback are disabled)"
        )

    def kill_container(self, container_id: str) -> None:
        """Forcibly kill an active container for job cancellation or timeout."""
        subprocess.run(
            [self.binary, "kill", container_id],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )

    def _remove_container(self, container_id: str) -> None:
        subprocess.run(
            [self.binary, "rm", "-f", container_id],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )

    def _harvest_outputs(self, container_id: str, output_dir: Path) -> None:
        output_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        subprocess.run(
            [self.binary, "cp", f"{container_id}:/outputs/.", str(output_dir)],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )

    def run(
        self,
        spec: OciExecutionSpec,
        *,
        on_container_created: Any | None = None,
    ) -> OciExecutionResult:
        """Create, live-inspect, start, harvest bounded /outputs, and reap an OCI container."""
        container_name = f"devharness-{uuid.uuid4().hex[:16]}"
        cmd = build_create_command(
            engine=self.engine,
            binary=self.binary,
            spec=spec,
            container_name=container_name,
            seccomp_path=self.seccomp_path,
        )
        created = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
        if created.returncode != 0:
            raise OciIsolationError(f"OCI container create failed: {created.stderr.strip()[:300]}")
        container_id = created.stdout.strip().splitlines()[0].strip() or container_name
        if on_container_created is not None:
            on_container_created(container_id, self.binary)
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
                expected_user=f"{spec.uid}:{spec.gid}",
            )
            try:
                started = subprocess.run(
                    [self.binary, "start", "-a", container_id],
                    capture_output=True,
                    text=True,
                    timeout=spec.timeout_sec,
                    check=False,
                )
                if spec.output_dir is not None and started.returncode == 0:
                    self._harvest_outputs(container_id, Path(spec.output_dir))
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
                self.kill_container(container_id)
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
        allow_local_tag: bool = False,
    ) -> dict[str, Any]:
        """Validate R syntax strictly inside the pinned OCI image (no host Rscript)."""
        with tempfile.TemporaryDirectory(prefix="dh_rsyntax_") as tmpdir:
            Path(tmpdir).chmod(0o755)
            script_path = Path(tmpdir) / "check_syntax.R"
            script_path.write_text(r_code, encoding="utf-8")
            script_path.chmod(0o444)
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
                    allow_local_tag=allow_local_tag,
                )
            )
        return {
            "valid": result.returncode == 0 and not result.timed_out,
            "returncode": result.returncode,
            "stderr": result.stderr[:1000],
            "container_id": result.container_id,
        }
