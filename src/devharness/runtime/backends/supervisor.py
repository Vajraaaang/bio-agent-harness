"""Bound both pipes and supervise the entire session, including on exceptional exits."""

import os
import re
import selectors
import signal
import subprocess
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryFile

from devharness.custody.v3.codec import require
from devharness.runtime.backends.local import command, docker, environment, executable
from devharness.runtime.resources.budget import Host, Profile, Usage

# Linux wait4 reports the parent's pre-exec high water mark on fork.
# A trusted, freshly exec'd launcher reaps the actual adapter. Its account
# descriptor is closed before the adapter starts. Charge both peaks.
MONITOR = """import os,sys
fd=int(sys.argv[1])
child=os.fork()
if not child:
    os.close(fd)
    os.execv(sys.argv[2],sys.argv[2:])
_,status,usage=os.wait4(child,0)
with open('/proc/self/status',encoding='ascii') as stats:
    high=next(int(line.split()[1]) for line in stats if line.startswith('VmHWM:'))
if usage.ru_maxrss<=0 or high<=0: sys.exit(125)
peak=(high+int(usage.ru_maxrss))*1024
if os.write(fd,peak.to_bytes(8,'big'))!=8: sys.exit(125)
os.close(fd)
sys.exit(0 if status==0 else 125)
"""


@dataclass
class Meter:
    start: float
    deadline: float
    peak: int = 0
    cpu_us: int = 0
    disk: int = 0
    received: int = 0
    group: int | None = None
    container: str | None = None
    cleaned: bool = True
    heartbeats: int = 0
    read_blocks: int = 0
    written_blocks: int = 0
    guest_peak: int = 0
    members: int = 0
    scratch: str | None = None
    guest_cpu_us: int = 0
    guest_read: int = 0
    guest_write: int = 0

    def receipt(self, attempt: str, data: bytes | None, error: str | None) -> Usage:
        return Usage(
            attempt=attempt,
            cleaned=self.cleaned,
            peak_rss=self.peak + self.guest_peak,
            guest_peak=self.guest_peak,
            members=self.members,
            scratch=self.scratch,
            guest_cpu_us=self.guest_cpu_us,
            guest_read=self.guest_read,
            guest_write=self.guest_write,
            cpu_us=self.cpu_us + self.guest_cpu_us,
            elapsed_us=int((time.monotonic() - self.start) * 1e6),
            disk=self.disk,
            received=self.received,
            output=sha256(data).hexdigest() if data else None,
            error=error,
            group=self.group,
            container=self.container,
            heartbeats=self.heartbeats,
            read_blocks=self.read_blocks,
            written_blocks=self.written_blocks,
        )

    def enforce(self, profile: Profile) -> None:
        require(
            time.monotonic() < self.deadline
            and self.peak + self.guest_peak <= profile.memory_bytes
            and self.cpu_us + self.guest_cpu_us <= profile.cpus * profile.wall_seconds * 1_000_000
            and self.disk <= profile.storage_bytes
            and self.received <= profile.output_bytes,
            "BUDGET_EXCEEDED",
        )


def alive(group: int) -> bool:
    try:
        os.killpg(group, 0)
        return True
    except ProcessLookupError:
        return False


def sample(group: int, root: Path, meter: Meter) -> None:
    # No command lines, environment or process names. Only the worker group is charged.
    stats = subprocess.run(
        ["/bin/ps", "-axo", "pgid=,rss=,time="],
        check=True,
        timeout=2,
        env={"LC_ALL": "C"},
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
    )
    rss = 0
    members = 0
    cpu = 0.0
    for row in stats.stdout.splitlines():
        pgid, resident, duration = row.split()
        if int(pgid) == group:
            members += 1
            rss += int(resident) * 1024
            days, _, clock = duration.rpartition(b"-")
            cpu += float(days or 0) * 86400 + sum(
                float(part) * 60**i for i, part in enumerate(reversed(clock.split(b":")))
            )
    meter.members = max(meter.members, members)
    meter.peak = max(meter.peak, rss)
    meter.cpu_us = max(meter.cpu_us, int(cpu * 1e6))
    meter.disk = max(meter.disk, sum(p.lstat().st_size for p in root.rglob("*")))


def reaped(proc: subprocess.Popen[bytes], meter: Meter) -> bool:
    if proc.returncode is not None:
        return True
    pid, status, usage = os.wait4(proc.pid, os.WNOHANG)
    if not pid:
        return False
    proc.returncode = os.waitstatus_to_exitcode(status)
    if sys.platform == "darwin":
        meter.peak = max(meter.peak, int(usage.ru_maxrss))
    meter.cpu_us = max(meter.cpu_us, int((usage.ru_utime + usage.ru_stime) * 1e6))
    meter.read_blocks = usage.ru_inblock
    meter.written_blocks = usage.ru_oublock
    return True


def reap_group(proc: subprocess.Popen[bytes], meter: Meter) -> None:
    deadline = time.monotonic() + 3
    if alive(proc.pid):
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
    while time.monotonic() < deadline:
        if reaped(proc, meter) and not alive(proc.pid):
            meter.cleaned = True
            return
        time.sleep(0.02)


def supervise(
    host: Host,
    values: tuple[bytes, ...],
    root: Path,
    profile: Profile,
    meter: Meter,
    check: Callable[[], None],
    *,
    cid: str | None = None,
    measure: Callable[[str, Meter], None] | None = None,
) -> bytes:
    if cid is None:
        argv = command(host, profile, values, root)
    else:
        require(host.backend == "oci" and re.fullmatch("[0-9a-f]{64}", cid), "FORBIDDEN")
        argv = [
            docker(),
            "--host=unix:///var/run/docker.sock",
            "--config",
            str(root),
            "start",
            "-a",
            "-i",
            cid,
        ]
    check()
    meter.enforce(profile)
    with TemporaryFile(dir=root) as stats:
        passed: tuple[int, ...] = ()
        if sys.platform == "linux":
            passed = (stats.fileno(),)
            argv = [
                str(executable("python")),
                "-I",
                "-S",
                "-B",
                "-c",
                MONITOR,
                str(passed[0]),
                *argv,
            ]
        else:
            require(sys.platform == "darwin", "SCOPE_UNSUPPORTED")
        proc = subprocess.Popen(
            argv,
            env=environment(root),
            cwd=root,
            stdin=subprocess.PIPE if cid else subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            start_new_session=True,
            umask=0o077,
            pass_fds=passed,
        )
        value = _drain(proc, root, profile, meter, check, cid, measure)
        if passed:
            raw = os.pread(stats.fileno(), 9, 0)
            require(len(raw) == 8 and int.from_bytes(raw) > 0, "CHARGE_UNVERIFIED")
            meter.peak = max(meter.peak, int.from_bytes(raw))
            meter.enforce(profile)
        return value


def _drain(
    proc: subprocess.Popen[bytes],
    root: Path,
    profile: Profile,
    meter: Meter,
    check: Callable[[], None],
    cid: str | None,
    measure: Callable[[str, Meter], None] | None,
) -> bytes:
    out = bytearray()
    meter.group = proc.pid
    meter.cleaned = False
    assert proc.stdout and proc.stderr
    with proc.stdout, proc.stderr, selectors.DefaultSelector() as selector:
        try:
            for pipe in (proc.stdout, proc.stderr):
                selector.register(pipe, selectors.EVENT_READ)
            next_sample = 0.0
            while selector.get_map() or not reaped(proc, meter):
                if time.monotonic() >= next_sample:
                    sample(proc.pid, root, meter)
                    next_sample = time.monotonic() + 0.1
                check()
                meter.enforce(profile)
                for key, _ in selector.select(0.04):
                    data = os.read(key.fd, 4096)
                    if not data:
                        selector.unregister(key.fd)
                        continue
                    meter.received += len(data)
                    meter.enforce(profile)
                    require(
                        key.fileobj is proc.stdout and len(out) + len(data) <= 2, "INVALID_RESULT"
                    )
                    out.extend(data)
                    if len(out) == 2 and cid:
                        assert measure and proc.stdin
                        measure(cid, meter)
                        proc.stdin.write(b"1\n")
                        proc.stdin.close()
            meter.enforce(profile)
            require(proc.returncode == 0 and len(out) == 2, "INVALID_RESULT")
            require(all(c in b"0123456789abcdef" for c in out), "INVALID_RESULT")
            return bytes.fromhex(out.decode("ascii"))
        finally:
            reap_group(proc, meter)
            if proc.stdin and not proc.stdin.closed:
                proc.stdin.close()
