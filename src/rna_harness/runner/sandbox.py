"""POSIX process groups and offline OCI command construction."""

import os
import re
import signal
import subprocess
import sys
import time
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import file_digest, sha256
from pathlib import Path

import psutil

from ..models import JobSpec, Refusal, WorkerHandle, require


@dataclass
class Meter:
    peak: int = 0
    cpu_us: int = 0
    read_blocks: int = 0
    written_blocks: int = 0
    cleaned: bool = False


def alive(group: int) -> bool:
    try:
        os.killpg(group, 0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # A group we cannot signal is not proof of cleanup.


def reaped(proc: subprocess.Popen[bytes], meter: Meter) -> bool:
    if proc.returncode is not None:
        return True
    pid, status, usage = os.wait4(proc.pid, os.WNOHANG)
    if not pid:
        return False
    proc.returncode = os.waitstatus_to_exitcode(status)
    scale = 1 if sys.platform == "darwin" else 1024
    meter.peak = max(meter.peak, int(usage.ru_maxrss) * scale)
    meter.cpu_us = max(meter.cpu_us, int((usage.ru_utime + usage.ru_stime) * 1e6))
    meter.read_blocks = usage.ru_inblock
    meter.written_blocks = usage.ru_oublock
    return True


def reap_group(proc: subprocess.Popen[bytes], meter: Meter) -> None:
    deadline = time.monotonic() + 3
    # A zombie-only group can yield EPERM on macOS. Collect the leader
    # before probing the group, and still terminate surviving descendants.
    reaped(proc, meter)
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        # Exit can race the signal. Only the check below certifies cleanup.
        pass
    while time.monotonic() < deadline:
        if reaped(proc, meter) and not alive(proc.pid):
            meter.cleaned = True
            return
        time.sleep(0.02)


def environment(root: Path) -> dict[str, str]:
    return {
        "PATH": "/usr/bin:/bin",
        "HOME": str(root),
        "TMPDIR": str(root),
        "LC_ALL": "C",
        "R_ENVIRON_USER": "/dev/null",
        "R_PROFILE_USER": "/dev/null",
        "R_DEFAULT_PACKAGES": "NULL",
        "OPENBLAS_NUM_THREADS": "1",
        "OMP_NUM_THREADS": "1",
        "VECLIB_MAXIMUM_THREADS": "1",
        "MKL_NUM_THREADS": "1",
    }


def executable(language: str) -> Path:
    if language == "python":
        return Path(sys.executable).resolve(strict=True)
    for path in (Path("/usr/local/bin/Rscript"), Path("/usr/bin/Rscript")):
        if path.is_file() and os.access(path, os.X_OK):
            return path.resolve(strict=True)
    raise Refusal("INPUT_UNAVAILABLE")


def fingerprint(path: Path) -> str:
    with path.open("rb") as file:
        return file_digest(file, "sha256").hexdigest()


def birth(pid: int) -> str:
    return datetime.fromtimestamp(psutil.Process(pid).create_time(), UTC).strftime(
        "%Y-%m-%dT%H:%M:%S.%fZ"
    )


def live(pid: int, started: str) -> bool:
    try:
        return birth(pid) == started and psutil.Process(pid).status() != psutil.STATUS_ZOMBIE
    except psutil.NoSuchProcess:
        return False


def _same_file(observed: Path, expected: Path) -> bool:
    try:
        # Compare device and inode across workspace spellings. A replacement
        # symlink in the attempt must not redirect ownership to its target.
        return os.path.samestat(observed.stat(), expected.lstat())
    except OSError:
        return False


def _owned_group(group: int, started: str, root: Path) -> bool:
    try:
        # A reused leader PID is never ours, even if its cwd matches.
        return birth(group) == started and os.getsid(group) == group
    except (psutil.NoSuchProcess, ProcessLookupError):
        pass
    except (psutil.AccessDenied, PermissionError):
        return False
    # The session leader was reaped. Only on this recovery path look for
    # a surviving member tied to the attempt's private work tree or logs.
    for pid in psutil.pids():
        try:
            if os.getpgid(pid) != group or os.getsid(pid) != group or birth(pid) < started:
                continue
            member = psutil.Process(pid)
            cwd = Path(member.cwd())
            in_work = cwd.is_dir() and any(
                _same_file(directory, root / "work") for directory in (cwd, *cwd.parents)
            )
            if in_work or any(
                f.fd in (1, 2) and _same_file(Path(f.path), log)
                for f in member.open_files()
                for log in (root / "stdout", root / "stderr")
            ):
                return member.is_running()
        except (OSError, psutil.Error):
            continue
    return False


def stop_lost_group(handle: WorkerHandle, root: Path) -> None:
    group = handle.pid
    if not group or not handle.started_utc or not alive(group):
        return
    if not _owned_group(group, handle.started_utc, root):
        return
    try:
        os.killpg(group, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        return
    deadline = time.monotonic() + 3
    while alive(group) and time.monotonic() < deadline:
        time.sleep(0.02)


def worker_env(work: Path, inputs: Path) -> dict[str, str]:
    return {
        **environment(work),
        "PATH": "/usr/bin:/bin:/usr/local/bin",
        "NUMEXPR_NUM_THREADS": "1",
        "BLIS_NUM_THREADS": "1",
        "R_HISTFILE": "/dev/null",
        "RNA_INPUTS": str(inputs),
        "RNA_WORK": str(work),
        "MPLCONFIGDIR": str(work / ".cache"),
    }


def container_owner(root: Path, handle: WorkerHandle) -> str:
    """Mint once at dispatch. The same study can reopen under a different spelling."""
    return sha256(
        os.fsencode(root) + f"\0{handle.supervisor_pid}:{handle.supervisor_started_utc}".encode()
    ).hexdigest()


def command(spec: JobSpec, root: Path, owner: str | None) -> list[str]:
    entry = ["-I", "-m", "rna_harness.runner.methods"]
    if spec.isolation == "process_only":
        # Preserve the environment's interpreter symlink for pyvenv.cfg discovery.
        return [sys.executable, *entry]
    require(spec.image, "IMAGE_DIGEST_REQUIRED")
    require(owner, "CONTAINER_OWNER_REQUIRED")
    return [
        "docker",
        "run",
        "--pull=never",
        "--rm",
        "--name",
        f"rna-{owner}",
        "--label",
        f"rna.owner={owner}",
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true",
        "--user=65534:65534",
        "--pids-limit=256",
        f"--cpus={spec.cpus}",
        f"--memory={spec.memory_mb}m",
        "-v",
        f"{root / 'inputs'}:/inputs:ro",
        "-v",
        f"{root / 'work'}:/work:rw",
        "--workdir=/work",
        str(spec.image),
        "python",
        "-I",
        "-m",
        "rna_harness.runner.sandbox",
    ]


def stop_container(owner: str | None) -> bool:
    """Only a successful listing can certify absence, including after an --rm race."""
    if owner is None:
        return False  # A legacy dispatch has no trustworthy label to query.
    listing = [
        "docker",
        "ps",
        "--all",
        "--no-trunc",
        "--filter",
        f"label=rna.owner={owner}",
        "--format",
        '{{.ID}} {{.Names}} {{.Label "rna.owner"}} {{.State}}',
    ]
    try:
        for attempt in range(2):
            found = subprocess.run(listing, check=False, capture_output=True, text=True, timeout=15)
            if found.returncode:
                return False
            fields = found.stdout.split()
            if not fields:
                return True
            if len(fields) != 4:
                return False
            cid, name, label, state = fields
            if name != f"rna-{owner}" or label != owner or not re.fullmatch("[0-9a-f]{64}", cid):
                return False
            if state in ("exited", "dead"):
                return True
            if attempt == 0:
                # Never remove by reusable name. Confirm the outcome even if rm raced exit.
                subprocess.run(
                    ["docker", "rm", "-f", cid], check=False, capture_output=True, timeout=15
                )
    except (OSError, subprocess.TimeoutExpired, UnicodeDecodeError):
        return False
    return False


# Block exec until the launcher has committed the worker PID. If the supervisor
# dies first, EOF closes the gate without ever starting scientific work.
_GATE = """
import os, sys
if sys.stdin.buffer.read(1) == b'1':
    os.execvp(sys.argv[1], sys.argv[1:])
"""


def launch(spec: JobSpec, root: Path, owner: str | None) -> subprocess.Popen[bytes]:
    work = root / "work"
    with (root / "stdout").open("xb") as out, (root / "stderr").open("xb") as err:
        return subprocess.Popen(
            [sys.executable, "-I", "-c", _GATE, *command(spec, root, owner)],
            cwd=work,
            env=worker_env(work, root / "inputs"),
            start_new_session=True,
            stdin=subprocess.PIPE,
            stdout=out,
            stderr=err,
        )


if __name__ == "__main__":
    # Inside OCI, PID 1 observes the actual workload and its waited-for children.
    # The host wait4 measures the Docker client separately. No job state lives here.
    import resource

    worker = subprocess.run([sys.executable, "-I", "-m", "rna_harness.runner.methods"], check=False)
    observed = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = int((observed.ru_utime + observed.ru_stime) * 1e6)
    with Path(".rusage").open("x") as log:
        print(cpu, observed.ru_maxrss * 1024, observed.ru_inblock, observed.ru_oublock, file=log)
    raise SystemExit(worker.returncode if worker.returncode >= 0 else 128 - worker.returncode)
