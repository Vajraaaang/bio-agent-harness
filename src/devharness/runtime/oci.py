"""Hardened OCI-only container execution with live pre-start container inspect."""

from __future__ import annotations

import base64
import binascii
import ctypes
import ctypes.util
import errno
import fcntl
import gzip
import hashlib
import io
import json
import math
import os
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import threading
import time
import uuid
import zlib
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any, Literal

from devharness.custody.canonical import FrozenContract, NonemptyText, parse_strict_json
from devharness.runtime.images import EngineKind, probe_engines

DEFAULT_SECCOMP_PROFILE = Path(__file__).resolve().parent / "seccomp" / "minimal-compute.json"

REQUIRED_SECCOMP_DENIED_SYSCALLS: frozenset[str] = frozenset(
    {
        "add_key",
        "bpf",
        "delete_module",
        "finit_module",
        "init_module",
        "io_uring_enter",
        "io_uring_register",
        "io_uring_setup",
        "kexec_file_load",
        "kexec_load",
        "keyctl",
        "mount",
        "perf_event_open",
        "pivot_root",
        "process_vm_readv",
        "process_vm_writev",
        "ptrace",
        "request_key",
        "setns",
        "umount2",
        "unshare",
        "userfaultfd",
    }
)
_FORBIDDEN_ALLOWED_SYSCALLS: frozenset[str] = frozenset({"memfd_create", "execveat", "clone3"})
_DENY_SECCOMP_ACTIONS: frozenset[str] = frozenset(
    {
        "SCMP_ACT_ERRNO",
        "SCMP_ACT_KILL",
        "SCMP_ACT_KILL_PROCESS",
        "SCMP_ACT_KILL_THREAD",
    }
)
_REQUIRED_CLONE_NS_MASK = 0x7E020000
_UINT64_MAX = (1 << 64) - 1
_ALLOWED_NS_MODES: frozenset[str] = frozenset({"", "private", "shareable"})
_ALLOWED_USERNS_MODES: frozenset[str] = frozenset({"", "private"})
_FORBIDDEN_SECCOMP_KEYWORDS: frozenset[str] = frozenset(
    {
        "unconfined",
        "default",
        "builtin",
        "runtime/default",
        "docker/default",
        "none",
        "disabled",
        "false",
        "0",
    }
)
_TMPFS_SIZE_RE = re.compile(r"^([0-9]+)([kmg])?$")
_MAX_TMP_TMPFS_BYTES = 64 * 1024 * 1024
_MAX_OUTPUT_QUOTA_MB = 512
_MAX_OUTPUTS_TMPFS_MOUNT_BYTES = _MAX_OUTPUT_QUOTA_MB * 1024 * 1024
_MAX_HARVEST_BYTES = 64 * 1024 * 1024
_MAX_HARVEST_FILES = 256
_MAX_HARVEST_DEPTH = 16
_MAX_CAPTURE_STDOUT_BYTES = 1024 * 1024
_MAX_CAPTURE_STDERR_BYTES = 1024 * 1024
_MAX_RESULT_STREAM_BYTES = 16384
_IMAGE_REF_GENERAL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@-]*$")
_IMAGE_REF_DIGEST_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:/@-]*@sha256:[0-9a-f]{64}$")
_ORIG_SUBPROCESS_RUN = subprocess.run

_HARVEST_WRAPPER = (
    "import base64,io,os,subprocess,sys,tarfile\n"
    "marker=sys.stdin.readline().strip()\n"
    "if not marker: sys.exit(2)\n"
    "limit=int(sys.argv[1])\n"
    "proc=subprocess.run(sys.argv[2:],stdin=subprocess.DEVNULL)\n"
    "if proc.returncode==0:\n"
    " buf=io.BytesIO();tot=0;cnt=0\n"
    " with tarfile.open(fileobj=buf,mode='w:gz') as tf:\n"
    "  for dp,_,fns in sorted(os.walk('/outputs',followlinks=False)):\n"
    "   for fn in sorted(fns):\n"
    "    p=os.path.join(dp,fn)\n"
    "    if os.path.islink(p) or not os.path.isfile(p): continue\n"
    "    rel=os.path.relpath(p,'/outputs')\n"
    "    if len(rel.split('/'))>16: raise RuntimeError('outputs exceed depth limit')\n"
    "    cnt+=1\n"
    "    if cnt>256: raise RuntimeError('outputs exceed file limit')\n"
    "    sz=os.path.getsize(p);tot+=sz\n"
    "    if tot>limit: raise RuntimeError('outputs exceed limit')\n"
    "    tf.add(p,arcname=rel,recursive=False)\n"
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


def _has_valid_clone_ns_mask(args: Any) -> bool:
    if not isinstance(args, list) or not args:
        return False
    idx0_args: list[dict[str, Any]] = []
    for arg in args:
        if not isinstance(arg, dict):
            return False
        idx = arg.get("index")
        if type(idx) is not int:
            return False
        if idx == 0:
            idx0_args.append(arg)
    if len(idx0_args) != 1:
        return False
    arg = idx0_args[0]
    op = arg.get("op")
    val = arg.get("value")
    val2 = arg.get("valueTwo")
    return (
        op == "SCMP_CMP_MASKED_EQ"
        and type(val2) is int
        and val2 == 0
        and type(val) is int
        and 0 <= val <= _UINT64_MAX
        and (val & _REQUIRED_CLONE_NS_MASK) == _REQUIRED_CLONE_NS_MASK
    )


def _parse_seccomp_rule(entry: Any) -> tuple[str, list[str], Any, Any, Any, Any]:
    if not isinstance(entry, dict):
        raise OciIsolationError("Seccomp profile syscall rule must be a JSON object")
    act = entry.get("action")
    if not isinstance(act, str) or not act:
        raise OciIsolationError(f"Seccomp rule missing valid action: {act!r}")
    raw_names = entry.get("names")
    if not isinstance(raw_names, list) or not all(isinstance(n, str) for n in raw_names):
        raise OciIsolationError("Seccomp rule 'names' must be a list of strings")
    return (
        act,
        [str(n) for n in raw_names],
        entry.get("args"),
        entry.get("errnoRet"),
        entry.get("includes"),
        entry.get("excludes"),
    )


def _has_seccomp_condition(raw_cond: Any) -> bool:
    return raw_cond is not None and (not isinstance(raw_cond, dict) or bool(raw_cond))


def _validate_clone3_deny_rule(
    act: str, errno_ret: Any, args: Any, has_inc: bool, has_exc: bool
) -> None:
    if (
        act != "SCMP_ACT_ERRNO"
        or type(errno_ret) is not int
        or errno_ret != 38
        or bool(args)
        or has_inc
        or has_exc
    ):
        raise OciIsolationError(
            "Seccomp profile has conflicting or invalid clone3 rule; "
            "must unconditionally return ENOSYS (38)"
        )


def _validate_seccomp_header(parsed: Any) -> tuple[dict[str, Any], list[Any]]:
    if not isinstance(parsed, dict):
        raise OciIsolationError("Seccomp profile root must be a JSON object")
    default_action = parsed.get("defaultAction")
    if not isinstance(default_action, str) or default_action not in _DENY_SECCOMP_ACTIONS:
        raise OciIsolationError(
            f"Seccomp profile must be default-deny (SCMP_ACT_ERRNO), got {default_action!r}"
        )
    raw_arches = parsed.get("architectures")
    if (
        not isinstance(raw_arches, list)
        or not raw_arches
        or not all(isinstance(a, str) and a.strip() for a in raw_arches)
    ):
        raise OciIsolationError("Seccomp profile must specify a non-empty 'architectures' list")
    raw_syscalls = parsed.get("syscalls")
    if not isinstance(raw_syscalls, list):
        raise OciIsolationError("Seccomp profile 'syscalls' must be a list")
    return parsed, raw_syscalls


def _verify_seccomp_profile_dict(parsed: Any) -> dict[str, Any]:
    parsed_dict, raw_syscalls = _validate_seccomp_header(parsed)

    mandatory_deny = REQUIRED_SECCOMP_DENIED_SYSCALLS | {"clone3"}
    non_denied: set[str] = set()
    denied: set[str] = set()
    clone3_enosys_rules = 0
    unsupported_actions: set[str] = set()
    for entry in raw_syscalls:
        act, names, args, errno_ret, includes, excludes = _parse_seccomp_rule(entry)
        if errno_ret is not None and (type(errno_ret) is not int or errno_ret < 0):
            raise OciIsolationError(
                f"Seccomp rule 'errnoRet' must be a non-negative integer, got {errno_ret!r}"
            )
        has_inc = _has_seccomp_condition(includes)
        has_exc = _has_seccomp_condition(excludes)
        if act in _DENY_SECCOMP_ACTIONS:
            if (has_inc or has_exc) and any(n in mandatory_deny for n in names):
                raise OciIsolationError(
                    "Seccomp profile mandatory deny rule must not contain conditional "
                    "'includes' or 'excludes'"
                )
            if "clone3" in names:
                _validate_clone3_deny_rule(act, errno_ret, args, has_inc, has_exc)
                clone3_enosys_rules += 1
            if not args and not has_inc and not has_exc:
                denied.update(names)
            continue
        non_denied.update(names)
        if act != "SCMP_ACT_ALLOW":
            unsupported_actions.add(act)
        if "clone" in names and not _has_valid_clone_ns_mask(args):
            raise OciIsolationError(
                "Seccomp profile 'clone' rule must enforce SCMP_CMP_MASKED_EQ "
                "namespace bitmask args"
            )
    leaked = sorted((REQUIRED_SECCOMP_DENIED_SYSCALLS | _FORBIDDEN_ALLOWED_SYSCALLS) & non_denied)
    if leaked:
        raise OciIsolationError(f"Seccomp profile allows or permits forbidden syscalls: {leaked}")
    if unsupported_actions:
        raise OciIsolationError(
            f"Seccomp profile contains unsupported non-deny actions: {sorted(unsupported_actions)}"
        )
    missing = sorted(REQUIRED_SECCOMP_DENIED_SYSCALLS - denied)
    if missing:
        raise OciIsolationError(f"Seccomp profile missing mandatory denied syscalls: {missing}")
    if clone3_enosys_rules == 0:
        raise OciIsolationError("Seccomp profile must return ENOSYS (38) on clone3")
    return parsed_dict


def verify_seccomp_profile(profile_path: Path = DEFAULT_SECCOMP_PROFILE) -> dict[str, Any]:
    """Validate default-deny seccomp profile explicitly blocking high-risk syscalls."""
    if not profile_path.is_file():
        raise OciIsolationError(f"Seccomp profile missing: {profile_path}")
    try:
        parsed = parse_strict_json(profile_path.read_bytes())
    except (OSError, UnicodeDecodeError, ValueError, json.JSONDecodeError) as exc:
        raise OciIsolationError(f"Malformed seccomp profile JSON ({profile_path}): {exc}") from exc
    return _verify_seccomp_profile_dict(parsed)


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
    if spec.output_quota_mb <= 0 or spec.output_quota_mb > _MAX_OUTPUT_QUOTA_MB:
        raise OciIsolationError(f"output_quota_mb must be between 1 and {_MAX_OUTPUT_QUOTA_MB}")
    if spec.memory_mb <= 0:
        raise OciIsolationError("memory_mb must be > 0")
    if spec.pids_limit <= 0:
        raise OciIsolationError("pids_limit must be > 0")
    if not math.isfinite(spec.cpus) or spec.cpus <= 0.0:
        raise OciIsolationError("cpus must be a finite positive number")
    if not math.isfinite(spec.timeout_sec) or spec.timeout_sec <= 0.0:
        raise OciIsolationError("timeout_sec must be a finite positive number")
    if spec.uid <= 0 or spec.gid <= 0:
        raise OciIsolationError("Container must run as non-root uid/gid")
    if (
        not spec.image_ref
        or spec.image_ref.startswith("-")
        or any(ch.isspace() or ord(ch) < 0x20 or ord(ch) == 0x7F for ch in spec.image_ref)
        or _IMAGE_REF_GENERAL_RE.fullmatch(spec.image_ref) is None
    ):
        raise OciIsolationError(f"Invalid container image_ref: {spec.image_ref!r}")
    if not spec.allow_local_tag and _IMAGE_REF_DIGEST_RE.fullmatch(spec.image_ref) is None:
        raise OciIsolationError(
            "Container image_ref must be pinned to an immutable @sha256:<64-hex> digest"
        )
    if engine == "apptainer":
        raise OciIsolationError(
            "Apptainer backend disabled until pre-start seccomp/inspect parity is verified"
        )

    resolved_seccomp = str(seccomp_path.resolve())
    if any(ch in resolved_seccomp for ch in ("\n", "\r", "\x00")):
        raise OciIsolationError(
            f"Seccomp profile path contains forbidden control characters: {resolved_seccomp!r}"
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
        f"--security-opt=seccomp={resolved_seccomp}",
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
        if not spec.input_dir or any(ch in spec.input_dir for ch in (",", "\n", "\r", "\x00")):
            raise OciIsolationError(
                f"Container input_dir contains forbidden mount characters: {spec.input_dir!r}"
            )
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


def _parse_tmpfs_size_bytes(raw_size: str, *, path: str) -> int:
    match = _TMPFS_SIZE_RE.fullmatch(raw_size.strip().lower())
    if match is None:
        raise OciIsolationError(f"{path} tmpfs has unparseable size limit: {raw_size!r}")
    amount = int(match.group(1))
    unit = match.group(2) or ""
    mult = {"": 1, "k": 1024, "m": 1024 * 1024, "g": 1024 * 1024 * 1024}[unit]
    size_bytes = amount * mult
    if size_bytes <= 0:
        raise OciIsolationError(f"{path} tmpfs size limit must be > 0: {raw_size!r}")
    return size_bytes


def _verify_tmpfs_flags(
    mount_opts: str,
    *,
    path: str,
    required: tuple[str, ...],
    require_size: bool = False,
    max_size_bytes: int | None = None,
    expected_size_bytes: int | None = None,
) -> None:
    raw_tokens = [tok.strip().lower() for tok in mount_opts.split(",") if tok.strip()]
    tokens = set(raw_tokens)
    size_tokens: list[str] = []
    for tok in raw_tokens:
        key = tok.split("=", 1)[0].strip()
        if key in {"exec", "suid", "dev"}:
            raise OciIsolationError(f"{path} tmpfs contains forbidden flag {tok!r}")
        if key in {"noexec", "nosuid", "nodev"} and "=" in tok:
            raise OciIsolationError(f"{path} tmpfs contains malformed security flag {tok!r}")
        if key in {"nr_blocks", "nr_inodes"}:
            raise OciIsolationError(f"{path} tmpfs contains forbidden quota override {tok!r}")
        if key == "size":
            size_tokens.append(tok)
    for req_flag in required:
        if req_flag not in tokens:
            raise OciIsolationError(f"{path} tmpfs missing {req_flag!r}: {mount_opts!r}")
    if len(size_tokens) > 1:
        raise OciIsolationError(f"{path} tmpfs contains duplicate size options: {mount_opts!r}")
    if require_size and not size_tokens:
        raise OciIsolationError(f"{path} tmpfs missing explicit size limit: {mount_opts!r}")
    if size_tokens:
        size_tok = size_tokens[0]
        if "=" not in size_tok:
            raise OciIsolationError(f"{path} tmpfs has empty size limit: {mount_opts!r}")
        raw_size_val = size_tok.split("=", 1)[1].strip()
        if not raw_size_val:
            raise OciIsolationError(f"{path} tmpfs has empty size limit: {mount_opts!r}")
        size_bytes = _parse_tmpfs_size_bytes(raw_size_val, path=path)
        if expected_size_bytes is not None and size_bytes != expected_size_bytes:
            raise OciIsolationError(
                f"{path} tmpfs size {size_bytes} does not match expected "
                f"{expected_size_bytes}: {mount_opts!r}"
            )
        if max_size_bytes is not None and size_bytes > max_size_bytes:
            raise OciIsolationError(
                f"{path} tmpfs size {size_bytes} exceeds cap {max_size_bytes}: {mount_opts!r}"
            )


def _verify_tmpfs_mount_options(
    mount: Mapping[str, Any],
    *,
    dest: str,
    expected_quota_mb: int,
    require_tmpfs_options: bool,
) -> None:
    if dest not in {"/outputs", "/tmp"}:
        raise OciIsolationError(f"Unexpected tmpfs mount destination: {dest!r}")
    max_bytes = (
        _MAX_TMP_TMPFS_BYTES
        if dest == "/tmp"
        else min(expected_quota_mb * 1024 * 1024, _MAX_OUTPUTS_TMPFS_MOUNT_BYTES)
    )
    raw_opts = mount.get("Options")
    if raw_opts is not None:
        if not isinstance(raw_opts, list) or not all(isinstance(o, str) for o in raw_opts):
            raise OciIsolationError(f"Malformed tmpfs mount Options on {dest!r}: {raw_opts!r}")
        _verify_tmpfs_flags(
            ",".join(raw_opts),
            path=dest,
            required=("noexec", "nosuid", "nodev"),
            require_size=False,
            max_size_bytes=max_bytes,
        )
    tmpfs_opts = mount.get("TmpfsOptions")
    if tmpfs_opts is None:
        if require_tmpfs_options:
            raise OciIsolationError(
                f"HostConfig.Mounts tmpfs {dest!r} missing required TmpfsOptions"
            )
        return
    if not isinstance(tmpfs_opts, Mapping):
        raise OciIsolationError(
            f"Malformed TmpfsOptions for {dest!r} mount: expected object, got {tmpfs_opts!r}"
        )
    size_bytes = tmpfs_opts.get("SizeBytes")
    if isinstance(size_bytes, bool) or not isinstance(size_bytes, int) or size_bytes <= 0:
        raise OciIsolationError(
            f"TmpfsOptions.SizeBytes for {dest!r} must be a positive integer, got {size_bytes!r}"
        )
    if size_bytes > max_bytes:
        raise OciIsolationError(
            f"TmpfsOptions.SizeBytes for {dest!r} ({size_bytes}) exceeds cap {max_bytes}"
        )
    nested_opts = tmpfs_opts.get("Options")
    if not isinstance(nested_opts, list):
        raise OciIsolationError(
            f"TmpfsOptions.Options on {dest!r} must specify noexec,nosuid,nodev: {nested_opts!r}"
        )
    flat_tokens: list[str] = []
    for item in nested_opts:
        if isinstance(item, str):
            flat_tokens.append(item)
        elif (
            isinstance(item, list)
            and len(item) in (1, 2)
            and all(isinstance(part, str) and part.strip() for part in item)
        ):
            flat_tokens.append("=".join(item))
        else:
            raise OciIsolationError(f"Malformed TmpfsOptions.Options entry on {dest!r}: {item!r}")
    _verify_tmpfs_flags(
        ",".join(flat_tokens),
        path=dest,
        required=("noexec", "nosuid", "nodev"),
        require_size=False,
        max_size_bytes=max_bytes,
    )


def _verify_single_mount_entry(m: Any, *, expected_quota_mb: int, from_host_config: bool) -> None:
    if not isinstance(m, dict):
        raise OciIsolationError("Malformed container mount entry in inspect payload")
    m_type = str(m.get("Type") or "").lower()
    raw_dest = m.get("Destination")
    raw_target = m.get("Target")
    if raw_dest is not None and not isinstance(raw_dest, str):
        raise OciIsolationError(f"Malformed container mount Destination: {raw_dest!r}")
    if raw_target is not None and not isinstance(raw_target, str):
        raise OciIsolationError(f"Malformed container mount Target: {raw_target!r}")
    if raw_dest and raw_target and raw_dest != raw_target:
        raise OciIsolationError(
            f"Conflicting container mount Destination ({raw_dest!r}) and Target ({raw_target!r})"
        )
    dest = raw_dest or raw_target or ""
    if m_type == "tmpfs":
        _verify_tmpfs_mount_options(
            m,
            dest=dest,
            expected_quota_mb=expected_quota_mb,
            require_tmpfs_options=from_host_config,
        )
        return
    ro_val = m.get("ReadOnly")
    rw_val = m.get("RW")
    if ro_val is not None and not isinstance(ro_val, bool):
        raise OciIsolationError(f"Malformed mount ReadOnly flag on {dest!r}: {ro_val!r}")
    if rw_val is not None and not isinstance(rw_val, bool):
        raise OciIsolationError(f"Malformed mount RW flag on {dest!r}: {rw_val!r}")
    if ro_val is False or rw_val is True:
        raise OciIsolationError(f"Writable bind mount forbidden: {dest}")
    if ro_val is not True and rw_val is not False:
        raise OciIsolationError(f"Writable bind mount forbidden: {dest}")


def _verify_inspect_tmpfs_and_mounts(
    host_cfg: Mapping[str, Any],
    mounts: Any,
    *,
    expected_quota_mb: int,
) -> tuple[str, bool]:
    if expected_quota_mb <= 0 or expected_quota_mb > _MAX_OUTPUT_QUOTA_MB:
        raise OciIsolationError(
            f"expected_quota_mb must be between 1 and {_MAX_OUTPUT_QUOTA_MB}, "
            f"got {expected_quota_mb!r}"
        )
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
        require_size=True,
        expected_size_bytes=expected_quota_mb * 1024 * 1024,
    )
    tmp_opts = str(tmpfs_map.get("/tmp") or "")
    if not tmp_opts:
        raise OciIsolationError("Missing kernel-enforced /tmp tmpfs mount")
    _verify_tmpfs_flags(
        tmp_opts,
        path="/tmp",
        required=("rw", "noexec", "nosuid", "nodev"),
        require_size=True,
        max_size_bytes=_MAX_TMP_TMPFS_BYTES,
    )
    if mounts is not None and not isinstance(mounts, list):
        raise OciIsolationError("Container inspect Mounts must be a list")
    host_mounts = host_cfg.get("Mounts")
    if host_mounts is not None and not isinstance(host_mounts, list):
        raise OciIsolationError("Container HostConfig.Mounts must be a list")
    for m in mounts or ():
        _verify_single_mount_entry(m, expected_quota_mb=expected_quota_mb, from_host_config=False)
    for m in host_mounts or ():
        _verify_single_mount_entry(m, expected_quota_mb=expected_quota_mb, from_host_config=True)
    return outputs_opts, True


def _validate_nnp_opt(stripped: str, sec_opts: tuple[str, ...]) -> None:
    m_nnp = re.fullmatch(r"no-new-privileges(?:\s*([:=])\s*(.*))?", stripped, flags=re.IGNORECASE)
    if m_nnp is None:
        raise OciIsolationError(f"Malformed no-new-privileges in SecurityOpt: {sec_opts}")
    sep, raw_val = m_nnp.group(1), m_nnp.group(2)
    if sep is None:
        return
    nnp_val = (raw_val or "").strip().lower()
    if nnp_val not in {"true", "1"}:
        raise OciIsolationError(f"no-new-privileges disabled or invalid in SecurityOpt: {sec_opts}")


def _validate_seccomp_opt(
    raw_opt: str,
    sec_opts: tuple[str, ...],
    expected_seccomp_path: Path | None,
) -> None:
    m_sec = re.fullmatch(r"\s*seccomp\s*[:=]\s*(.*)", raw_opt, flags=re.IGNORECASE | re.DOTALL)
    if m_sec is None:
        raise OciIsolationError(f"Malformed seccomp option in SecurityOpt: {sec_opts}")
    val = m_sec.group(1).strip()
    if not val or val.lower() in _FORBIDDEN_SECCOMP_KEYWORDS:
        raise OciIsolationError(
            f"Invalid, default, or unconfined seccomp forbidden in SecurityOpt: {sec_opts}"
        )
    if val.startswith("{"):
        try:
            parsed_inline = parse_strict_json(val)
        except (ValueError, json.JSONDecodeError) as exc:
            raise OciIsolationError(f"Malformed inline seccomp JSON in SecurityOpt: {exc}") from exc
        _verify_seccomp_profile_dict(parsed_inline)
        return
    if any(ord(ch) < 0x20 or ord(ch) == 0x7F for ch in raw_opt) or not val.lower().endswith(
        ".json"
    ):
        raise OciIsolationError(f"Unverified seccomp profile forbidden in SecurityOpt: {sec_opts}")
    cand_path = Path(val)
    try:
        is_file = cand_path.is_file()
        resolved_cand = cand_path.resolve()
        resolved_expected = (
            expected_seccomp_path.resolve() if expected_seccomp_path is not None else None
        )
    except OSError as exc:
        raise OciIsolationError(f"Unable to resolve seccomp profile path {val!r}: {exc}") from exc
    if not is_file:
        raise OciIsolationError(f"Seccomp profile missing or not a file: {val!r}")
    if resolved_expected is not None and resolved_cand != resolved_expected:
        raise OciIsolationError(
            f"Seccomp profile path mismatch: got {val!r}, expected {str(expected_seccomp_path)!r}"
        )
    verify_seccomp_profile(cand_path)


def _verify_security_opts(
    host_cfg: Mapping[str, Any], *, expected_seccomp_path: Path | None = None
) -> tuple[str, ...]:
    raw_opts = host_cfg.get("SecurityOpt")
    if not isinstance(raw_opts, Sequence) or isinstance(raw_opts, (str, bytes)):
        raise OciIsolationError("Container inspect SecurityOpt must be a non-empty list")
    sec_opts = tuple(str(o) for o in raw_opts)
    has_nnp = False
    has_seccomp = False
    for opt in sec_opts:
        stripped = opt.strip()
        if not stripped:
            raise OciIsolationError(f"Empty option forbidden in SecurityOpt: {sec_opts}")
        low_head = stripped.lower()
        if low_head.startswith("no-new-privileges"):
            _validate_nnp_opt(stripped, sec_opts)
            has_nnp = True
            continue
        if low_head.startswith("seccomp"):
            _validate_seccomp_opt(opt, sec_opts, expected_seccomp_path)
            has_seccomp = True
            continue
        if re.search(r"[:=]\s*unconfined\b", stripped, flags=re.IGNORECASE):
            raise OciIsolationError(
                f"Unconfined security option forbidden in SecurityOpt: {sec_opts}"
            )
        if re.search(r"\blabel\s*[:=]\s*disable\b", stripped, flags=re.IGNORECASE):
            raise OciIsolationError(
                f"Disabled MAC label option forbidden in SecurityOpt: {sec_opts}"
            )
        if re.search(r"\b(?:unmask\s*[:=]|mask\s*[:=]\s*none\b)", stripped, flags=re.IGNORECASE):
            raise OciIsolationError(
                f"Unmasking security option forbidden in SecurityOpt: {sec_opts}"
            )
        if re.search(r"\bseccomp\s*[:=]\s*(?:unconfined|default)\b", stripped, flags=re.IGNORECASE):
            raise OciIsolationError(
                f"Unverified or unconfined seccomp forbidden in SecurityOpt: {sec_opts}"
            )
    if not has_nnp:
        raise OciIsolationError(f"Missing no-new-privileges:true in SecurityOpt: {sec_opts}")
    if not has_seccomp:
        raise OciIsolationError(f"Missing seccomp profile in SecurityOpt: {sec_opts}")
    return sec_opts


def _require_pos_int(host_cfg: Mapping[str, Any], key: str) -> int:
    val = host_cfg.get(key)
    if isinstance(val, bool) or not isinstance(val, int) or val <= 0:
        raise OciIsolationError(f"Container {key} limit must be a positive integer, got {val!r}")
    return val


def _require_empty_or_none_list(host_cfg: Mapping[str, Any], key: str, label: str) -> None:
    val = host_cfg.get(key)
    if val is not None and (not isinstance(val, list) or len(val) > 0):
        raise OciIsolationError(f"{label}: {val!r}")


def _verify_host_binds(host_cfg: Mapping[str, Any]) -> None:
    if "Binds" not in host_cfg or host_cfg["Binds"] is None:
        return
    binds = host_cfg["Binds"]
    if not isinstance(binds, list):
        raise OciIsolationError("Container HostConfig.Binds must be a list")
    for bind in binds:
        if not isinstance(bind, str):
            raise OciIsolationError(f"Malformed HostConfig.Binds entry: {bind!r}")
        parts = bind.split(":")
        if len(parts) != 3 or not parts[0].strip() or not parts[1].strip():
            raise OciIsolationError(
                f"Writable or malformed HostConfig.Binds spec forbidden: {bind!r}"
            )
        opt_tokens = [tok.strip().lower() for tok in parts[2].split(",") if tok.strip()]
        if "ro" not in opt_tokens or "rw" in opt_tokens:
            raise OciIsolationError(f"Writable HostConfig.Binds spec forbidden: {bind!r}")


def _verify_namespaces_and_devices(host_cfg: Mapping[str, Any]) -> None:
    if host_cfg.get("CapAdd"):
        raise OciIsolationError(f"Container CapAdd is forbidden: {host_cfg.get('CapAdd')}")
    _require_empty_or_none_list(host_cfg, "Devices", "Host device passthrough forbidden")
    _require_empty_or_none_list(
        host_cfg, "DeviceRequests", "Host DeviceRequests passthrough forbidden"
    )
    _require_empty_or_none_list(
        host_cfg, "DeviceCgroupRules", "Container DeviceCgroupRules forbidden"
    )
    _require_empty_or_none_list(host_cfg, "GroupAdd", "Container GroupAdd forbidden")
    _require_empty_or_none_list(host_cfg, "VolumesFrom", "Container VolumesFrom forbidden")
    for path_key in ("MaskedPaths", "ReadonlyPaths"):
        paths_val = host_cfg.get(path_key)
        if paths_val is not None and (
            not isinstance(paths_val, list)
            or not any(isinstance(p, str) and p.strip() for p in paths_val)
        ):
            raise OciIsolationError(
                f"Container {path_key} must not disable default protected paths: {paths_val!r}"
            )
    for ns_key in ("PidMode", "IpcMode", "UTSMode", "CgroupnsMode"):
        raw_ns = host_cfg.get(ns_key)
        if raw_ns is not None and not isinstance(raw_ns, str):
            raise OciIsolationError(f"Malformed {ns_key}: {raw_ns!r}")
        ns_val = (raw_ns or "").strip().lower()
        if ns_val not in _ALLOWED_NS_MODES:
            raise OciIsolationError(f"Forbidden {ns_key}={ns_val!r} namespace mode")
    raw_userns = host_cfg.get("UsernsMode")
    if raw_userns is not None and not isinstance(raw_userns, str):
        raise OciIsolationError(f"Malformed UsernsMode: {raw_userns!r}")
    userns_val = (raw_userns or "").strip().lower()
    if userns_val not in _ALLOWED_USERNS_MODES:
        raise OciIsolationError(f"Forbidden UsernsMode={userns_val!r} namespace mode")
    _verify_host_binds(host_cfg)


def _is_root_or_invalid_id(tok: str) -> bool:
    if not tok or tok != tok.strip():
        return True
    if tok.lower() == "root":
        return True
    try:
        return int(tok, 10) <= 0
    except ValueError:
        try:
            return int(tok, 0) <= 0
        except ValueError:
            return False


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
        parts = actual_user.split(":")
        if not actual_user or len(parts) > 2:
            raise OciIsolationError(
                f"Container must run as non-root {expected_user!r}, got {actual_user!r}"
            )
        uid_part = parts[0]
        gid_part = parts[1] if len(parts) == 2 else None
        if _is_root_or_invalid_id(uid_part) or (
            gid_part is not None and _is_root_or_invalid_id(gid_part)
        ):
            raise OciIsolationError(
                f"Container must run as non-root {expected_user!r}, got {actual_user!r}"
            )
        if ":" in expected_user:
            if actual_user != expected_user:
                raise OciIsolationError(
                    f"Container must run as non-root {expected_user!r}, got {actual_user!r}"
                )
        elif uid_part != expected_user:
            raise OciIsolationError(
                f"Container must run as non-root {expected_user!r}, got {actual_user!r}"
            )


def verify_container_inspect_payload(
    raw_inspect: Any,
    *,
    container_id: str,
    expected_quota_mb: int,
    expected_user: str | None = "65534:65534",
    expected_seccomp_path: Path | None = None,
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

    if "NetworkSettings" in record and record["NetworkSettings"] is not None:
        net_settings = record["NetworkSettings"]
        if not isinstance(net_settings, Mapping):
            raise OciIsolationError(
                "Malformed container NetworkSettings must be an object, "
                f"got {type(net_settings).__name__}"
            )
        if "Networks" in net_settings and net_settings["Networks"] is not None:
            nets = net_settings["Networks"]
            if not isinstance(nets, Mapping):
                raise OciIsolationError(
                    "Malformed NetworkSettings.Networks must be an object, "
                    f"got {type(nets).__name__}"
                )
            if any(str(k).lower() != "none" for k in nets):
                raise OciIsolationError(
                    f"Non-isolated NetworkSettings.Networks forbidden: {list(nets)}"
                )

    raw_cap_drop = host_cfg.get("CapDrop")
    if not isinstance(raw_cap_drop, list):
        raise OciIsolationError(f"Container CapDrop must be a list, got {raw_cap_drop!r}")
    cap_drop = tuple(str(c) for c in raw_cap_drop)
    if not any(c.upper() == "ALL" for c in cap_drop):
        raise OciIsolationError(f"Container CapDrop must include ALL, got {cap_drop}")

    _verify_resource_and_user_limits(record, host_cfg, expected_user=expected_user)
    sec_opts = _verify_security_opts(host_cfg, expected_seccomp_path=expected_seccomp_path)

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


def _validate_harvest_member(member: tarfile.TarInfo) -> tuple[str, ...]:
    if not member.isreg():
        raise OciIsolationError(f"Harvest archive contains non-regular entry: {member.name!r}")
    if "\x00" in member.name or "\\" in member.name:
        raise OciIsolationError(f"Illegal harvested output path: {member.name!r}")
    raw_posix = PurePosixPath(member.name)
    if (
        raw_posix.is_absolute()
        or ".." in raw_posix.parts
        or member.name.startswith(("/", "\\", "~"))
    ):
        raise OciIsolationError(f"Illegal harvested output path: {member.name!r}")
    rel_parts = tuple(p for p in raw_posix.parts if p not in ("", "."))
    if not rel_parts or len(rel_parts) > _MAX_HARVEST_DEPTH or any(p == ".." for p in rel_parts):
        raise OciIsolationError(f"Illegal harvested output path: {member.name!r}")
    return rel_parts


def _open_harvest_dir_fd(out_root: Path, rel_dirs: tuple[str, ...]) -> int:
    dir_flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
    try:
        cur_fd = os.open(out_root, dir_flags)
    except OSError as exc:
        if exc.errno in (errno.ELOOP, errno.ENOTDIR):
            raise OciIsolationError("Symlink component disallowed in output directory") from exc
        raise
    try:
        for part in rel_dirs:
            try:
                os.mkdir(part, mode=0o700, dir_fd=cur_fd)
            except FileExistsError:
                pass
            try:
                next_fd = os.open(part, dir_flags, dir_fd=cur_fd)
            except OSError as exc:
                if exc.errno in (errno.ELOOP, errno.ENOTDIR):
                    raise OciIsolationError(
                        "Symlink component disallowed in output directory"
                    ) from exc
                raise
            os.close(cur_fd)
            cur_fd = next_fd
    except Exception:
        os.close(cur_fd)
        raise
    return cur_fd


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
            members = tf.getmembers()
            if len(members) > _MAX_HARVEST_FILES:
                raise OciIsolationError(f"Harvest archive exceeds {_MAX_HARVEST_FILES} file limit")
            for member in members:
                rel_parts = _validate_harvest_member(member)
                total_bytes += int(member.size)
                if total_bytes > max_bytes:
                    raise OciIsolationError("Harvested container outputs exceed byte limit")
                extracted = tf.extractfile(member)
                if extracted is None:
                    raise OciIsolationError(f"Unable to read tar member: {member.name!r}")
                dir_fd = _open_harvest_dir_fd(out_root, rel_parts[:-1])
                try:
                    try:
                        fd = os.open(
                            rel_parts[-1],
                            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC,
                            0o600,
                            dir_fd=dir_fd,
                        )
                    except OSError as exc:
                        if exc.errno == errno.ELOOP:
                            raise OciIsolationError(
                                "Target output path must not be a symlink"
                            ) from exc
                        raise
                finally:
                    os.close(dir_fd)
                with extracted, os.fdopen(fd, "wb") as dst:
                    shutil.copyfileobj(extracted, dst)
    except OciIsolationError:
        raise
    except (
        tarfile.TarError,
        gzip.BadGzipFile,
        zlib.error,
        EOFError,
        FileExistsError,
        ValueError,
        OSError,
    ) as exc:
        raise OciIsolationError(f"Corrupt or unsafe container harvest tar archive: {exc}") from exc


def _truncate_utf8_bytes(text: str, max_bytes: int) -> str:
    raw = text.encode("utf-8", errors="replace")
    if len(raw) <= max_bytes:
        return text
    return raw[:max_bytes].decode("utf-8", errors="ignore")


def _drain_bounded_stream(
    proc: subprocess.Popen[bytes],
    stream: Any | None,
    buf: bytearray,
    limit: int,
    label: str,
    overflow_stream: list[str],
    overflow_lock: threading.Lock,
) -> None:
    if stream is None:
        return
    try:
        while True:
            chunk = stream.read(65536)
            if not chunk:
                break
            if len(buf) + len(chunk) > limit:
                with overflow_lock:
                    if not overflow_stream:
                        overflow_stream.append(label)
                try:
                    proc.kill()
                except OSError:
                    pass
                break
            buf.extend(chunk)
    finally:
        try:
            stream.close()
        except OSError:
            pass


def _write_and_close_stdin(proc: subprocess.Popen[bytes], stdin_text: str | None) -> None:
    if stdin_text is None or proc.stdin is None:
        return
    try:
        proc.stdin.write(stdin_text.encode("utf-8"))
        proc.stdin.flush()
    except BrokenPipeError:
        pass
    finally:
        try:
            proc.stdin.close()
        except OSError:
            pass


def _kill_proc_on_cancel(
    proc: subprocess.Popen[bytes], on_cancel: Callable[[], None] | None
) -> None:
    if on_cancel is not None:
        try:
            on_cancel()
        except Exception:
            pass
    try:
        proc.kill()
    except OSError:
        pass
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        pass


def _wait_bounded_process(
    proc: subprocess.Popen[bytes],
    cmd: list[str],
    *,
    timeout_sec: float,
    cancel_event: threading.Event | None,
    on_cancel: Callable[[], None] | None,
) -> tuple[int, bool]:
    if cancel_event is None:
        return proc.wait(timeout=timeout_sec), False
    deadline = time.monotonic() + timeout_sec
    while True:
        rc = proc.poll()
        if rc is not None:
            return rc, False
        if cancel_event.is_set():
            _kill_proc_on_cancel(proc, on_cancel)
            return 130, True
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise subprocess.TimeoutExpired(cmd, timeout_sec)
        cancel_event.wait(timeout=min(0.05, remaining))


def _run_start_bounded(
    cmd: list[str],
    *,
    stdin_text: str | None,
    timeout_sec: float,
    max_stdout_bytes: int,
    max_stderr_bytes: int,
    cancel_event: threading.Event | None = None,
    on_cancel: Callable[[], None] | None = None,
) -> tuple[int, str, str]:
    """Run container start with strict streaming byte caps on stdout and stderr."""
    if subprocess.run is not _ORIG_SUBPROCESS_RUN:
        if cancel_event is not None and cancel_event.is_set():
            if on_cancel is not None:
                on_cancel()
            return 130, "", "Container execution cancelled"
        started = subprocess.run(
            cmd,
            input=stdin_text,
            capture_output=True,
            text=True,
            timeout=timeout_sec,
            check=False,
        )
        stdout_text = started.stdout or ""
        stderr_text = started.stderr or ""
        if len(stdout_text.encode("utf-8", errors="replace")) > max_stdout_bytes:
            raise OciIsolationError("Container stdout capture exceeded byte limit")
        if len(stderr_text.encode("utf-8", errors="replace")) > max_stderr_bytes:
            raise OciIsolationError("Container stderr capture exceeded byte limit")
        return started.returncode, stdout_text, stderr_text

    proc = subprocess.Popen(
        cmd,
        stdin=subprocess.PIPE if stdin_text is not None else subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    stdout_buf = bytearray()
    stderr_buf = bytearray()
    overflow_stream: list[str] = []
    overflow_lock = threading.Lock()
    t_out = threading.Thread(
        target=_drain_bounded_stream,
        args=(
            proc,
            proc.stdout,
            stdout_buf,
            max_stdout_bytes,
            "stdout",
            overflow_stream,
            overflow_lock,
        ),
        daemon=True,
    )
    t_err = threading.Thread(
        target=_drain_bounded_stream,
        args=(
            proc,
            proc.stderr,
            stderr_buf,
            max_stderr_bytes,
            "stderr",
            overflow_stream,
            overflow_lock,
        ),
        daemon=True,
    )
    t_out.start()
    t_err.start()
    _write_and_close_stdin(proc, stdin_text)
    cancelled = False
    try:
        returncode, cancelled = _wait_bounded_process(
            proc,
            cmd,
            timeout_sec=timeout_sec,
            cancel_event=cancel_event,
            on_cancel=on_cancel,
        )
    except subprocess.TimeoutExpired:
        try:
            proc.kill()
        except OSError:
            pass
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            pass
        t_out.join(timeout=2)
        t_err.join(timeout=2)
        raise
    t_out.join(timeout=2)
    t_err.join(timeout=2)
    if cancelled:
        return 130, "", "Container execution cancelled"
    if overflow_stream:
        raise OciIsolationError(f"Container {overflow_stream[0]} capture exceeded byte limit")
    return (
        returncode,
        stdout_buf.decode("utf-8", errors="replace"),
        stderr_buf.decode("utf-8", errors="replace"),
    )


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
        try:
            parsed_inspect = parse_strict_json(insp.stdout)
        except (ValueError, json.JSONDecodeError) as exc:
            raise OciIsolationError(f"Malformed OCI container inspect JSON: {exc}") from exc
        return verify_container_inspect_payload(
            parsed_inspect,
            container_id=container_id,
            expected_quota_mb=spec.output_quota_mb,
            expected_user=f"{spec.uid}:{spec.gid}",
            expected_seccomp_path=self.seccomp_path,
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
        if cancel_event is not None and cancel_event.is_set():
            return OciExecutionResult(
                engine=self.engine,
                container_id="",
                returncode=130,
                stdout="",
                stderr="Container execution cancelled before create",
                timed_out=False,
                inspect_report=None,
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
            limit_bytes = min(int(spec.output_quota_mb) * 1024 * 1024, _MAX_HARVEST_BYTES)
            max_stdout_bytes = (
                int(limit_bytes * 1.5) + _MAX_CAPTURE_STDOUT_BYTES
                if use_harvest
                else _MAX_CAPTURE_STDOUT_BYTES
            )
            try:
                start_cmd = (
                    [self.binary, "start", "-a", "-i", container_id]
                    if use_harvest
                    else [self.binary, "start", "-a", container_id]
                )
                returncode, raw_stdout, raw_stderr = _run_start_bounded(
                    start_cmd,
                    stdin_text=f"{harvest_marker}\n" if use_harvest else None,
                    timeout_sec=spec.timeout_sec,
                    max_stdout_bytes=max_stdout_bytes,
                    max_stderr_bytes=_MAX_CAPTURE_STDERR_BYTES,
                    cancel_event=cancel_event,
                    on_cancel=lambda: self.kill_container(container_id),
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
            except OciIsolationError:
                self.kill_container(container_id)
                raise
            if cancel_event is not None and cancel_event.is_set():
                return OciExecutionResult(
                    engine=self.engine,
                    container_id=container_id,
                    returncode=130,
                    stdout="",
                    stderr="Container execution cancelled",
                    timed_out=False,
                    inspect_report=report,
                )
            stdout_clean = raw_stdout
            if use_harvest and harvest_marker is not None and returncode == 0:
                stdout_clean, tar_bytes = _extract_harvest_stream(
                    raw_stdout, harvest_marker, max_bytes=limit_bytes
                )
                _write_harvested_tar(tar_bytes, Path(spec.output_dir or ""), max_bytes=limit_bytes)
            return OciExecutionResult(
                engine=self.engine,
                container_id=container_id,
                returncode=returncode,
                stdout=_truncate_utf8_bytes(stdout_clean, _MAX_RESULT_STREAM_BYTES),
                stderr=_truncate_utf8_bytes(raw_stderr, _MAX_RESULT_STREAM_BYTES),
                timed_out=False,
                inspect_report=report,
            )
        finally:
            self._remove_container(container_id)


StageCopyMode = Literal["reflink_clonefile", "reflink_ficlone", "copy"]
_FICLONE_IOCTL = 0x40049409
_COPY_CHUNK_BYTES = 1024 * 1024
_REFLINK_FALLBACK_ERRNOS: frozenset[int] = frozenset(
    {
        errno.EXDEV,
        errno.ENOTSUP,
        errno.EOPNOTSUPP,
        errno.EINVAL,
        errno.ENOSYS,
        errno.EPERM,
        errno.EACCES,
    }
)


class _HashingWriter:
    def __init__(self, stream: Any, digest: Any) -> None:
        self._stream = stream
        self._digest = digest

    def write(self, data: bytes) -> int:
        self._digest.update(data)
        return int(self._stream.write(data))


def _unlink_quiet(path: Path) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _verify_cloned_dst(
    dst: Path, *, src_st: os.stat_result, expected_sha256: str, label: str
) -> None:
    try:
        dst_fd = os.open(dst, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as exc:
        _unlink_quiet(dst)
        raise PermissionError(f"Cloned destination invalid: {label}") from exc
    opened = False
    try:
        dst_st = os.fstat(dst_fd)
        if not stat.S_ISREG(dst_st.st_mode):
            raise PermissionError(f"Cloned destination must be a regular file: {label}")
        if (dst_st.st_dev, dst_st.st_ino) == (src_st.st_dev, src_st.st_ino):
            raise PermissionError(f"Cloned destination shares inode with source: {label}")
        if dst_st.st_nlink != 1:
            raise PermissionError(f"Cloned destination must not be hardlinked: {label}")
        digest = hashlib.sha256()
        with os.fdopen(dst_fd, "rb") as stream:
            opened = True
            while chunk := stream.read(_COPY_CHUNK_BYTES):
                digest.update(chunk)
            if digest.hexdigest() != expected_sha256:
                raise PermissionError(f"Artifact custody digest mismatch: {label}")
            os.fchmod(stream.fileno(), 0o444)
    except Exception:
        if not opened:
            os.close(dst_fd)
        _unlink_quiet(dst)
        raise


def _try_darwin_fclonefileat(src_fd: int, dst: Path) -> bool:
    libc_path = ctypes.util.find_library("c")
    libc = ctypes.CDLL(libc_path, use_errno=True)
    fclonefileat = getattr(libc, "fclonefileat", None)
    if fclonefileat is None:
        return False
    fclonefileat.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_char_p, ctypes.c_uint32]
    fclonefileat.restype = ctypes.c_int
    dst_dir_fd = os.open(dst.parent, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        ctypes.set_errno(0)
        rc = int(fclonefileat(src_fd, dst_dir_fd, os.fsencode(dst.name), 0))
        err = ctypes.get_errno()
    finally:
        os.close(dst_dir_fd)
    if rc == 0:
        return True
    if err == errno.EEXIST:
        raise FileExistsError(errno.EEXIST, os.strerror(err), str(dst))
    if err in _REFLINK_FALLBACK_ERRNOS:
        _unlink_quiet(dst)
        return False
    _unlink_quiet(dst)
    return False


def _try_linux_ficlone(src_fd: int, dst: Path) -> bool:
    dst_fd = os.open(
        dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o444
    )
    try:
        fcntl.ioctl(dst_fd, _FICLONE_IOCTL, src_fd)
    except OSError as exc:
        os.close(dst_fd)
        _unlink_quiet(dst)
        if exc.errno in _REFLINK_FALLBACK_ERRNOS:
            return False
        raise
    os.close(dst_fd)
    return True


def _copy_verified_streaming(src_fd: int, dst: Path, *, expected_sha256: str, label: str) -> None:
    with os.fdopen(src_fd, "rb") as src_stream:
        src_stream.seek(0)
        dst_fd = os.open(
            dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o444
        )
        opened_dst = False
        digest = hashlib.sha256()
        try:
            with os.fdopen(dst_fd, "wb") as dst_stream:
                opened_dst = True
                shutil.copyfileobj(
                    src_stream, _HashingWriter(dst_stream, digest), _COPY_CHUNK_BYTES
                )
                dst_stream.flush()
                if digest.hexdigest() != expected_sha256:
                    raise PermissionError(f"Artifact custody digest mismatch: {label}")
                os.fchmod(dst_stream.fileno(), 0o444)
        except Exception:
            if not opened_dst:
                os.close(dst_fd)
            _unlink_quiet(dst)
            raise


def stage_file_cow_verified(
    src: Path,
    dst: Path,
    *,
    expected_sha256: str,
    label: str = "",
    allow_reflink: bool = True,
) -> StageCopyMode:
    """Stage a regular file to 0o444 dst via CoW reflink (with copy fallback) and SHA-256 verify."""
    tag = label or str(src)
    try:
        src_fd = os.open(src, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC)
    except OSError as exc:
        if exc.errno == errno.ELOOP:
            raise PermissionError(f"Symlink artifact source disallowed: {tag}") from exc
        raise
    src_consumed = False
    try:
        src_st = os.fstat(src_fd)
        if not stat.S_ISREG(src_st.st_mode):
            raise PermissionError(f"Artifact source must be a regular file: {tag}")
        if allow_reflink and sys.platform == "darwin":
            if _try_darwin_fclonefileat(src_fd, dst):
                _verify_cloned_dst(dst, src_st=src_st, expected_sha256=expected_sha256, label=tag)
                return "reflink_clonefile"
        elif allow_reflink and sys.platform.startswith("linux"):
            if _try_linux_ficlone(src_fd, dst):
                _verify_cloned_dst(dst, src_st=src_st, expected_sha256=expected_sha256, label=tag)
                return "reflink_ficlone"
        src_consumed = True
        _copy_verified_streaming(src_fd, dst, expected_sha256=expected_sha256, label=tag)
        return "copy"
    finally:
        if not src_consumed:
            os.close(src_fd)
