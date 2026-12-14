"""Closed fixture programs. The host supplies neither commands nor interpreter arguments."""

import os
import sys
from hashlib import file_digest, sha256
from pathlib import Path

from devharness.custody.v3.codec import Refusal, canonical, require
from devharness.runtime.resources.budget import Host, Profile

PYTHON = """import sys,time
time.sleep(int(sys.argv[1]))
sys.stdout.write('%02x' % ((1+sum(map(int,sys.argv[2:])))%256))
"""
TREE = """import os,sys,time
owner=os.getpid()
child=os.fork()
if child:
    _,status=os.waitpid(child,0)
    sys.exit(0 if status==0 else 125)
end=time.monotonic()+int(sys.argv[1])
while time.monotonic()<end:
    if os.getppid()!=owner: os._exit(125)
    time.sleep(min(0.1,max(0,end-time.monotonic())))
sys.stdout.write('%02x' % ((1+sum(map(int,sys.argv[2:])))%256))
"""
R = """a <- as.integer(commandArgs(TRUE))
Sys.sleep(a[1])
cat(sprintf("%02x", as.integer((1+sum(a[-1])) %% 256)))
"""
# A fresh isolated interpreter sets limits before exec, including in threaded hosts.
# Linux needs libseccomp. Missing controls abort before the adapter sees any input.
BOOT = """import os,resource,sys
cpu,ram,disk=map(int,sys.argv[1:4])
for limit,value in [(resource.RLIMIT_CORE,0),(resource.RLIMIT_CPU,cpu),
                    (resource.RLIMIT_FSIZE,disk),(resource.RLIMIT_NOFILE,512)]:
    hard=resource.getrlimit(limit)[1]
    if hard!=resource.RLIM_INFINITY: value=min(value,hard)
    resource.setrlimit(limit,(value,value))
if sys.platform=='linux':
    resource.setrlimit(resource.RLIMIT_AS,(ram,ram))
    os.sched_setaffinity(0,{min(os.sched_getaffinity(0))})
    import ctypes as c
    lib=c.CDLL('libseccomp.so.2')
    lib.seccomp_init.restype=c.c_void_p
    ctx=c.c_void_p(lib.seccomp_init(0x7fff0000))
    if not ctx: sys.exit(125)
    for op in (b'socket',b'socketpair',b'connect',b'bind',b'listen',b'accept',
               b'accept4',b'setsid',b'setpgid',b'io_uring_setup',b'unshare',b'setns'):
        nr=lib.seccomp_syscall_resolve_name(op)
        if nr<0 or lib.seccomp_rule_add(ctx,0x50001,nr,0): sys.exit(125)
    if lib.seccomp_load(ctx): sys.exit(125)
    lib.seccomp_release(ctx)
os.execv(sys.argv[4],sys.argv[4:])
"""
SANDBOX = """(version 1)
(allow default)
(deny network*)
(deny file-write*)
(allow file-write* (subpath (param "SCRATCH")) (literal "/dev/null"))
"""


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


def program(host: Host) -> str:
    if host.language == "python":
        if host.backend == "local" and host.delay:
            return TREE
        return PYTHON + (
            "sys.stdout.flush();sys.stdin.buffer.read(1)" if host.backend == "oci" else ""
        )
    return R + (
        'flush(stdout()); invisible(readLines(file("stdin"),n=1L,warn=FALSE))'
        if host.backend == "oci"
        else ""
    )


def identity(host: Host) -> str:
    runtime = Path(__file__).resolve().parent.parent
    files = ["backends/" + name + ".py" for name in ("local", "oci", "runtime", "supervisor")]
    files.append("resources/budget.py")
    if host.backend == "oci":
        files.append("seccomp/minimal-compute.json")
    common = [host.language, program(host), host.delay, [fingerprint(runtime / f) for f in files]]
    if host.backend == "oci":
        return sha256(canonical(["oci/1", host.image, *common])).hexdigest()
    require(host.image is None and sys.platform in ("darwin", "linux"), "SCOPE_UNSUPPORTED")
    paths = {executable("python"), executable(host.language)}
    if sys.platform == "darwin":
        paths.add(Path("/usr/bin/sandbox-exec"))
    images = [[str(path), fingerprint(path)] for path in sorted(paths)]
    return sha256(canonical(["local/1", images, BOOT, SANDBOX, *common])).hexdigest()


def arguments(host: Host, values: tuple[bytes, ...]) -> list[str]:
    require(
        1 <= len(values) <= 256 and all(type(v) is bytes and len(v) == 1 for v in values),
        "INPUT_MISMATCH",
    )
    argv = [str(host.delay), *(str(v[0]) for v in values)]
    if host.language == "python":
        return ["-I", "-S", "-B", "-c", program(host), *argv]
    return ["--vanilla", "--default-packages=NULL", "-e", program(host), *argv]


def command(host: Host, profile: Profile, values: tuple[bytes, ...], root: Path) -> list[str]:
    require(host.backend == "local" and host.image is None, "SCOPE_UNSUPPORTED")
    cmd = [
        str(executable("python")),
        "-I",
        "-S",
        "-B",
        "-c",
        BOOT,
        str(profile.wall_seconds),
        str(profile.memory_bytes),
        str(profile.storage_bytes),
        str(executable(host.language)),
        *arguments(host, values),
    ]
    if sys.platform == "darwin":
        return ["/usr/bin/sandbox-exec", "-D", f"SCRATCH={root}", "-p", SANDBOX, *cmd]
    require(sys.platform == "linux", "SCOPE_UNSUPPORTED")
    return cmd


SOCKET = Path("/var/run/docker.sock")


def docker() -> str:
    require(SOCKET.is_socket(), "INPUT_UNAVAILABLE")
    for path in (Path("/usr/local/bin/docker"), Path("/usr/bin/docker")):
        if path.is_file():
            return str(path.resolve(strict=True))
    raise Refusal("INPUT_UNAVAILABLE")
