"""Hardened OCI-only container execution with live pre-start container inspect."""

from __future__ import annotations

import base64
import binascii
import gzip
import io
import os
import re
import shutil
import subprocess
import tarfile
import tempfile
import threading
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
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
_FORBIDDEN_ALLOWED_SYSCALLS: frozenset[str] = frozenset({"memfd_create", "execveat", "clone3"})
_ALLOWED_NS_MODES: frozenset[str] = frozenset({"", "private", "shareable"})
_MAX_HARVEST_BYTES = 64 * 1024 * 1024

_HARVEST_WRAPPER = (
    "import base64,io,os,subprocess,sys,tarfile\n"
    "marker=sys.stdin.readline().strip()\n"
    "if not marker: sys.exit(2)\n"
    "limit=int(sys.argv[1])\n"
    "proc=subprocess.run(sys.argv[2:],stdin=subprocess.DEVNULL)\n"
    "if proc.returncode==0:\n"
    " buf=io.BytesIO();tot=0\n"
    " with tarfile.open(fileobj=buf,mode='w:gz') as tf:\n"
    "  for dp,_,fns in sorted(os.walk('/outputs',followlinks=False)):\n"
    "   for fn in sorted(fns):\n"
    "    p=os.path.join(dp,fn)\n"
    "    if os.path.islink(p) or not os.path.isfile(p): continue\n"
    "    sz=os.path.getsize(p);tot+=sz\n"
    "    if tot>limit: raise RuntimeError('outputs exceed limit')\n"
    "    tf.add(p,arcname=os.path.relpath(p,'/outputs'),recursive=False)\n"
    " sys.stdout.flush();sys.stderr.flush()\n"
    " b64=base64.b64encode(buf.getvalue()).decode('ascii')\n"
    " sys.stdout.write('\\n'+marker+':BEGIN\\n'+b64+'\\n'+marker+':END\\n')\n"
    " sys.stdout.flush()\n"
    "sys.exit(proc.returncode)\n"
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
    errno_map: dict[str, Any] = {}
    for entry in parsed.get("syscalls", []):
        if not isinstance(entry, dict):
            continue
        act = str(entry.get("action") or "")
        names = [str(n) for n in entry.get("names", []) if isinstance(n, str)]
        if act == "SCMP_ACT_ALLOW":
            allowed.update(names)
        elif act in {"SCMP_ACT_ERRNO", "SCMP_ACT_KILL", "SCMP_ACT_KILL_PROCESS"}:
            denied.update(names)
            for name in names:
                errno_map[name] = (act, entry.get("errnoRet"))
    leaked = sorted((REQUIRED_SECCOMP_DENIED_SYSCALLS | _FORBIDDEN_ALLOWED_SYSCALLS) & allowed)
    if leaked:
        raise OciIsolationError(f"Seccomp profile allows forbidden syscalls: {leaked}")
    missing = sorted(REQUIRED_SECCOMP_DENIED_SYSCALLS - denied)
    if missing:
        raise OciIsolationError(f"Seccomp profile missing mandatory denied syscalls: {missing}")
    if errno_map.get("clone3") != ("SCMP_ACT_ERRNO", 38):
        raise OciIsolationError("Seccomp profile must return ENOSYS (38) on clone3")
    return parsed


def build_create_command(
    *,
    engine: EngineKind,
    binary: str,
    spec: OciExecutionSpec,
    container_name: str,
    seccomp_path: Path,
    harvest_marker: str | None = None,
) -> list[str]:
    """Build hardened OCI create/exec arguments with kernel-enforced /outputs and /tmp quotas."""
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

    outputs_tmpfs = f"/outputs:rw,noexec,nosuid,nodev,size={spec.output_quota_mb}m"
    scratch_tmpfs = "/tmp:rw,noexec,nosuid,nodev,size=64m"
    merged_env = {"TMPDIR": "/tmp", "MPLCONFIGDIR": "/tmp", **spec.env}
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
        outputs_tmpfs,
        "--tmpfs",
        scratch_tmpfs,
        "--workdir",
        "/outputs",
    ]
    if spec.input_dir is not None:
        cmd.extend(["--mount", f"type=bind,src={spec.input_dir},dst=/inputs,readonly"])
    for key, val in sorted(merged_env.items()):
        cmd.extend(["-e", f"{key}={val}"])
    if harvest_marker is not None and spec.output_dir is not None:
        limit_bytes = min(int(spec.output_quota_mb) * 1024 * 1024, _MAX_HARVEST_BYTES)
        cmd.append("-i")
        cmd.extend(
            [
                spec.image_ref,
                "python3",
                "-c",
                _HARVEST_WRAPPER,
                str(limit_bytes),
                *spec.command,
            ]
        )
    else:
        cmd.extend([spec.image_ref, *spec.command])
    return cmd


def _verify_tmpfs_flags(
    mount_opts: str, *, path: str, required: tuple[str, ...], require_size: bool = False
) -> None:
    tokens = {tok.strip().lower() for tok in mount_opts.split(",") if tok.strip()}
    for forbidden in ("exec", "suid", "dev"):
        if forbidden in tokens:
            raise OciIsolationError(f"{path} tmpfs contains forbidden flag {forbidden!r}")
    for req_flag in required:
        if req_flag not in tokens:
            raise OciIsolationError(f"{path} tmpfs missing {req_flag!r}: {mount_opts!r}")
    if require_size and not any(tok.startswith("size=") and len(tok) > 5 for tok in tokens):
        raise OciIsolationError(f"{path} tmpfs missing explicit size limit: {mount_opts!r}")


def _verify_inspect_tmpfs_and_mounts(
    host_cfg: Mapping[str, Any],
    mounts: Any,
    *,
    expected_quota_mb: int,
) -> tuple[str, bool]:
    tmpfs_map = host_cfg.get("Tmpfs")
    if not isinstance(tmpfs_map, Mapping):
        raise OciIsolationError("Missing kernel-enforced /outputs tmpfs mount")
    unknown_tmpfs = set(str(k) for k in tmpfs_map) - {"/outputs", "/tmp"}
    if unknown_tmpfs:
        raise OciIsolationError(f"Unexpected tmpfs mount destinations: {sorted(unknown_tmpfs)}")
    outputs_opts = str(tmpfs_map.get("/outputs") or "")
    if not outputs_opts:
        raise OciIsolationError("Missing kernel-enforced /outputs tmpfs mount")
    _verify_tmpfs_flags(
        outputs_opts,
        path="/outputs",
        required=("rw", "noexec", "nosuid", "nodev", f"size={expected_quota_mb}m"),
    )
    tmp_opts = str(tmpfs_map.get("/tmp") or "")
    if not tmp_opts:
        raise OciIsolationError("Missing kernel-enforced /tmp tmpfs mount")
    _verify_tmpfs_flags(
        tmp_opts,
        path="/tmp",
        required=("rw", "noexec", "nosuid", "nodev"),
        require_size=True,
    )
    if mounts is not None and not isinstance(mounts, list):
        raise OciIsolationError("Container inspect Mounts must be a list")
    host_mounts = host_cfg.get("Mounts")
    if host_mounts is not None and not isinstance(host_mounts, list):
        raise OciIsolationError("Container HostConfig.Mounts must be a list")
    combined_mounts: list[Any] = [*(mounts or ()), *(host_mounts or ())]
    for m in combined_mounts:
        if not isinstance(m, dict):
            raise OciIsolationError("Malformed container mount entry in inspect payload")
        m_type = str(m.get("Type") or "").lower()
        dest = str(m.get("Destination") or m.get("Target") or "")
        if m_type == "tmpfs" and dest in {"/outputs", "/tmp"}:
            continue
        is_ro = m.get("ReadOnly") is True or m.get("RW") is False
        if not is_ro or bool(m.get("RW", False)):
            raise OciIsolationError(f"Writable bind mount forbidden: {dest}")
    return outputs_opts, True


def _verify_security_opts(host_cfg: Mapping[str, Any]) -> tuple[str, ...]:
    raw_opts = host_cfg.get("SecurityOpt")
    if not isinstance(raw_opts, Sequence) or isinstance(raw_opts, (str, bytes)):
        raise OciIsolationError("Container inspect SecurityOpt must be a non-empty list")
    sec_opts = tuple(str(o) for o in raw_opts)
    norm_opts = [re.sub(r"\s*([:=])\s*", r"\1", o.strip().lower()) for o in sec_opts]
    for low in norm_opts:
        if low in {
            "no-new-privileges:false",
            "no-new-privileges=false",
            "no-new-privileges:0",
            "no-new-privileges=0",
        }:
            raise OciIsolationError(f"no-new-privileges disabled in SecurityOpt: {sec_opts}")
        if "seccomp=unconfined" in low or "seccomp:unconfined" in low:
            raise OciIsolationError(f"seccomp=unconfined forbidden in SecurityOpt: {sec_opts}")
    if not any(
        low
        in {
            "no-new-privileges",
            "no-new-privileges:true",
            "no-new-privileges=true",
            "no-new-privileges:1",
            "no-new-privileges=1",
        }
        for low in norm_opts
    ):
        raise OciIsolationError(f"Missing no-new-privileges:true in SecurityOpt: {sec_opts}")
    has_seccomp = False
    for opt in sec_opts:
        stripped = opt.strip()
        for prefix in ("seccomp=", "seccomp:"):
            if stripped.lower().startswith(prefix):
                val = stripped[len(prefix) :].strip()
                if not val or val.lower() == "unconfined":
                    raise OciIsolationError(f"Invalid empty or unconfined seccomp: {sec_opts}")
                if val.startswith("{"):
                    parsed_inline = parse_strict_json(val)
                    if not isinstance(parsed_inline, Mapping):
                        raise OciIsolationError("Inline seccomp profile must be a JSON object")
                    with tempfile.NamedTemporaryFile(
                        mode="w", suffix=".json", encoding="utf-8"
                    ) as tf_p:
                        tf_p.write(val)
                        tf_p.flush()
                        verify_seccomp_profile(Path(tf_p.name))
                has_seccomp = True
    if not has_seccomp:
        raise OciIsolationError(f"Missing seccomp profile in SecurityOpt: {sec_opts}")
    return sec_opts


def _require_pos_int(host_cfg: Mapping[str, Any], key: str) -> int:
    val = host_cfg.get(key)
    if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
        raise OciIsolationError(f"Container {key} limit must be a positive integer, got {val!r}")
    return val


def _verify_namespaces_and_devices(host_cfg: Mapping[str, Any]) -> None:
    if host_cfg.get("CapAdd"):
        raise OciIsolationError(f"Container CapAdd is forbidden: {host_cfg.get('CapAdd')}")
    if [d for d in (host_cfg.get("Devices") or []) if d]:
        raise OciIsolationError("Host device passthrough forbidden")
    if [d for d in (host_cfg.get("DeviceRequests") or []) if d]:
        raise OciIsolationError("Host DeviceRequests passthrough forbidden")
    for ns_key in ("PidMode", "IpcMode", "UTSMode", "CgroupnsMode"):
        ns_val = str(host_cfg.get(ns_key) or "").strip().lower()
        if ns_val not in _ALLOWED_NS_MODES:
            raise OciIsolationError(f"Forbidden {ns_key}={ns_val!r} namespace mode")
    if "Binds" in host_cfg and host_cfg["Binds"] is not None:
        binds = host_cfg["Binds"]
        if not isinstance(binds, list):
            raise OciIsolationError("Container HostConfig.Binds must be a list")
        for bind in binds:
            b_str = str(bind)
            parts = b_str.split(":")
            if len(parts) < 3 or parts[-1].lower() != "ro":
                raise OciIsolationError(f"Writable HostConfig.Binds spec forbidden: {b_str!r}")


def _verify_resource_and_user_limits(
    record: Mapping[str, Any], host_cfg: Mapping[str, Any], *, expected_user: str | None
) -> None:
    _verify_namespaces_and_devices(host_cfg)
    _require_pos_int(host_cfg, "Memory")
    _require_pos_int(host_cfg, "PidsLimit")
    _require_pos_int(host_cfg, "NanoCpus")
    cfg = record.get("Config")
    if not isinstance(cfg, Mapping):
        raise OciIsolationError("Container inspect missing Config")
    if expected_user is not None:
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

    if host_cfg.get("ReadonlyRootfs") is not True:
        raise OciIsolationError("Container ReadonlyRootfs must be true")
    readonly_rootfs = True

    if host_cfg.get("Privileged") is not False:
        raise OciIsolationError("Privileged containers are forbidden")
    privileged = False

    net_settings = record.get("NetworkSettings")
    if isinstance(net_settings, Mapping):
        nets = net_settings.get("Networks")
        if isinstance(nets, Mapping) and any(str(k).lower() != "none" for k in nets):
            raise OciIsolationError(
                f"Non-isolated NetworkSettings.Networks forbidden: {list(nets)}"
            )

    cap_drop = tuple(str(c) for c in (host_cfg.get("CapDrop") or []))
    if not any(c.upper() == "ALL" for c in cap_drop):
        raise OciIsolationError(f"Container CapDrop must include ALL, got {cap_drop}")

    _verify_resource_and_user_limits(record, host_cfg, expected_user=expected_user)
    sec_opts = _verify_security_opts(host_cfg)

    outputs_opts, mounts_all_readonly = _verify_inspect_tmpfs_and_mounts(
        host_cfg,
        record.get("Mounts"),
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


def _extract_harvest_stream(
    stdout: str, marker: str, *, max_bytes: int = _MAX_HARVEST_BYTES
) -> tuple[str, bytes]:
    begin_tok = f"{marker}:BEGIN"
    end_tok = f"{marker}:END"
    if stdout.count(begin_tok) != 1 or stdout.count(end_tok) != 1:
        raise OciIsolationError("Container output harvest stream missing or duplicated markers")
    b_idx = stdout.find(begin_tok)
    e_idx = stdout.find(end_tok)
    if b_idx == -1 or e_idx == -1 or e_idx <= b_idx:
        raise OciIsolationError("Container output harvest stream missing or malformed")
    payload_b64 = stdout[b_idx + len(begin_tok) : e_idx].strip()
    if len(payload_b64) > int(max_bytes * 1.5) + 8192:
        raise OciIsolationError("Harvested base64 output stream exceeds byte limit")
    clean_stdout = stdout[:b_idx].rstrip("\n") + stdout[e_idx + len(end_tok) :].lstrip("\n")
    try:
        raw_tar = base64.b64decode(payload_b64, validate=True)
    except (ValueError, binascii.Error) as exc:
        raise OciIsolationError("Container output harvest base64 stream is corrupt") from exc
    return clean_stdout, raw_tar


def _decompress_gzip_bounded(archive_bytes: bytes, *, max_raw_bytes: int) -> bytes:
    out = bytearray()
    with gzip.GzipFile(fileobj=io.BytesIO(archive_bytes), mode="rb") as gz:
        while True:
            chunk = gz.read(65536)
            if not chunk:
                break
            out.extend(chunk)
            if len(out) > max_raw_bytes:
                raise OciIsolationError("Decompressed harvest tar stream exceeds byte limit")
    return bytes(out)


def _write_harvested_tar(archive_bytes: bytes, output_dir: Path, *, max_bytes: int) -> None:
    if len(archive_bytes) > max_bytes + 65536:
        raise OciIsolationError("Compressed harvest tar stream exceeds byte limit")
    output_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    out_root = output_dir.resolve()
    total_bytes = 0
    decomp_cap = max(max_bytes * 2, 1024 * 1024)
    try:
        raw_tar = _decompress_gzip_bounded(archive_bytes, max_raw_bytes=decomp_cap)
        with tarfile.open(fileobj=io.BytesIO(raw_tar), mode="r:") as tf:
            for member in tf.getmembers():
                if not member.isreg():
                    raise OciIsolationError(
                        f"Harvest archive contains non-regular entry: {member.name!r}"
                    )
                raw_posix = PurePosixPath(member.name)
                if (
                    raw_posix.is_absolute()
                    or ".." in raw_posix.parts
                    or member.name.startswith(("/", "\\", "~"))
                ):
                    raise OciIsolationError(f"Illegal harvested output path: {member.name!r}")
                rel_parts = tuple(p for p in raw_posix.parts if p not in ("", "."))
                if not rel_parts or any(p == ".." for p in rel_parts):
                    raise OciIsolationError(f"Illegal harvested output path: {member.name!r}")
                rel = PurePosixPath(*rel_parts)
                total_bytes += int(member.size)
                if total_bytes > max_bytes:
                    raise OciIsolationError("Harvested container outputs exceed byte limit")
                target = out_root.joinpath(*rel.parts)
                probe = out_root
                for part in rel.parts[:-1]:
                    probe = probe / part
                    if probe.is_symlink():
                        raise OciIsolationError("Symlink component disallowed in output directory")
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                if target.is_symlink():
                    raise OciIsolationError("Target output path must not be a symlink")
                extracted = tf.extractfile(member)
                if extracted is None:
                    raise OciIsolationError(f"Unable to read tar member: {member.name!r}")
                fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
                with extracted, os.fdopen(fd, "wb") as dst:
                    shutil.copyfileobj(extracted, dst)
    except OciIsolationError:
        raise
    except (tarfile.TarError, gzip.BadGzipFile, EOFError, FileExistsError, OSError) as exc:
        raise OciIsolationError(f"Corrupt or unsafe container harvest tar archive: {exc}") from exc


class OciEngine:
    """Single hardened OCI execution facade (Docker / rootless Podman)."""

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

    def _inspect_and_verify(
        self, container_id: str, spec: OciExecutionSpec
    ) -> ContainerInspectReport:
        insp = subprocess.run(
            [self.binary, "inspect", container_id],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        if insp.returncode != 0:
            raise OciIsolationError(f"OCI container inspect failed: {insp.stderr.strip()[:240]}")
        parsed_inspect = parse_strict_json(insp.stdout)
        return verify_container_inspect_payload(
            parsed_inspect,
            container_id=container_id,
            expected_quota_mb=spec.output_quota_mb,
            expected_user=f"{spec.uid}:{spec.gid}",
        )

    def run(
        self,
        spec: OciExecutionSpec,
        *,
        on_container_created: Any | None = None,
        cancel_event: threading.Event | None = None,
    ) -> OciExecutionResult:
        """Create, live-inspect, start, harvest bounded /outputs before exit, and reap container."""
        container_name = f"devharness-{uuid.uuid4().hex[:16]}"
        harvest_marker = f"__DH_HARVEST_{uuid.uuid4().hex}__" if spec.output_dir else None
        cmd = build_create_command(
            engine=self.engine,
            binary=self.binary,
            spec=spec,
            container_name=container_name,
            seccomp_path=self.seccomp_path,
            harvest_marker=harvest_marker,
        )
        created = subprocess.run(cmd, capture_output=True, text=True, timeout=30, check=False)
        if created.returncode != 0:
            raise OciIsolationError(f"OCI container create failed: {created.stderr.strip()[:300]}")
        lines = [ln.strip() for ln in created.stdout.splitlines() if ln.strip()]
        container_id = lines[0] if lines else container_name
        try:
            if on_container_created is not None:
                on_container_created(container_id, self.binary)
            if cancel_event is not None and cancel_event.is_set():
                return OciExecutionResult(
                    engine=self.engine,
                    container_id=container_id,
                    returncode=130,
                    stdout="",
                    stderr="Container execution cancelled before inspect",
                    timed_out=False,
                    inspect_report=None,
                )
            report = self._inspect_and_verify(container_id, spec)
            if cancel_event is not None and cancel_event.is_set():
                return OciExecutionResult(
                    engine=self.engine,
                    container_id=container_id,
                    returncode=130,
                    stdout="",
                    stderr="Container execution cancelled before start",
                    timed_out=False,
                    inspect_report=report,
                )
            use_harvest = spec.output_dir is not None and harvest_marker is not None
            try:
                start_cmd = (
                    [self.binary, "start", "-a", "-i", container_id]
                    if use_harvest
                    else [self.binary, "start", "-a", container_id]
                )
                started = subprocess.run(
                    start_cmd,
                    input=f"{harvest_marker}\n" if use_harvest else None,
                    capture_output=True,
                    text=True,
                    timeout=spec.timeout_sec,
                    check=False,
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
            stdout_clean = started.stdout
            if use_harvest and harvest_marker is not None and started.returncode == 0:
                limit_bytes = min(int(spec.output_quota_mb) * 1024 * 1024, _MAX_HARVEST_BYTES)
                stdout_clean, tar_bytes = _extract_harvest_stream(
                    started.stdout, harvest_marker, max_bytes=limit_bytes
                )
                _write_harvested_tar(tar_bytes, Path(spec.output_dir or ""), max_bytes=limit_bytes)
            return OciExecutionResult(
                engine=self.engine,
                container_id=container_id,
                returncode=started.returncode,
                stdout=stdout_clean[:16384],
                stderr=started.stderr[:16384],
                timed_out=False,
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
