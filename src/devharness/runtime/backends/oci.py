"""Local Docker only. No registry resolution, credentials, host input mounts or fallback."""

import json
import re
import subprocess
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

from devharness.custody.v3.codec import Refusal, digest_key, require
from devharness.runtime.oci import (
    DEFAULT_SECCOMP_PROFILE,
    verify_container_inspect_payload,
    verify_seccomp_profile,
)
from devharness.runtime.resources.budget import MIB, Host, Profile

from .local import arguments, docker, environment
from .supervisor import Meter, supervise


def create(host: Host, profile: Profile, name: str, values: tuple[bytes, ...]) -> list[str]:
    require(host.backend == "oci" and host.image is not None, "SCOPE_UNSUPPORTED")
    assert host.image is not None
    require(
        profile.output_bytes == MIB
        and 2 * MIB <= profile.storage_bytes <= 64 * MIB
        and profile.storage_bytes % MIB == 0,
        "SCOPE_UNSUPPORTED",
    )
    entry = "python3" if host.language == "python" else "Rscript"
    return [
        "create",
        "--pull=never",
        "--name",
        name,
        "--network=none",
        "--read-only",
        "--cap-drop=ALL",
        "--security-opt=no-new-privileges:true",
        f"--security-opt=seccomp={DEFAULT_SECCOMP_PROFILE}",
        "--user=65534:65534",
        "--pids-limit=16",
        f"--cpus={profile.cpus}",
        f"--memory={profile.memory_bytes}",
        f"--memory-swap={profile.memory_bytes}",
        "--log-driver=none",
        "--no-healthcheck",
        "--ipc=private",
        "--shm-size=1m",
        "--tmpfs=/outputs:rw,noexec,nosuid,nodev,size=1m",
        f"--tmpfs=/tmp:rw,noexec,nosuid,nodev,size={profile.storage_bytes // MIB - 1}m",
        "--workdir=/tmp",
        "-e",
        "HOME=/tmp",
        "-e",
        "TMPDIR=/tmp",
        "-e",
        "OPENBLAS_NUM_THREADS=1",
        "-e",
        "OMP_NUM_THREADS=1",
        "--entrypoint",
        entry,
        "sha256:" + digest_key(host.image),
        *arguments(host, values),
    ]


class Engine:
    def __init__(self, root: Path):
        self.root = root
        self.cli = [docker(), "--host=unix:///var/run/docker.sock", "--config", str(root)]
        self.env = environment(root)

    def _call(self, *args: str) -> bytes:
        result = subprocess.run(
            [*self.cli, *args],
            stdin=subprocess.DEVNULL,
            env=self.env,
            cwd=self.root,
            timeout=8,
            capture_output=True,
            check=True,
        )
        require(len(result.stdout) <= 1024 * 1024, "INVALID_RESULT")
        return result.stdout.strip()

    def preflight(self, host: Host, profile: Profile) -> None:
        create(host, profile, "check", (b"x",))
        verify_seccomp_profile(DEFAULT_SECCOMP_PROFILE)
        expected = "sha256:" + str(host.image)
        found = self._call("image", "inspect", "--format", "{{.Id}}", expected)
        require(found == expected.encode(), "INPUT_MISMATCH")

    def verify(self, cid: str, host: Host, profile: Profile) -> None:
        rows = json.loads(self._call("container", "inspect", cid))
        verify_container_inspect_payload(
            rows,
            container_id=cid,
            expected_quota_mb=1,
            expected_seccomp_path=DEFAULT_SECCOMP_PROFILE,
        )
        (row,) = rows
        settings = row["HostConfig"]
        require(
            row["Id"] == cid
            and row["Image"] == "sha256:" + str(host.image)
            and row["State"]["Status"] == "created"
            and settings["NanoCpus"] == profile.cpus * 10**9
            and settings["Memory"] == settings["MemorySwap"] == profile.memory_bytes
            and settings["PidsLimit"] == 16
            and not settings.get("Binds")
            and settings["LogConfig"]["Type"] == "none"
            and not settings.get("CapAdd")
            and set(settings["Tmpfs"]) == {"/tmp", "/outputs"}
            and settings["Tmpfs"]["/tmp"]
            == f"rw,noexec,nosuid,nodev,size={profile.storage_bytes // MIB - 1}m"
            and not row.get("Mounts"),
            "FORBIDDEN",
        )

    def run(
        self,
        host: Host,
        profile: Profile,
        values: tuple[bytes, ...],
        meter: Meter,
        check: Callable[[], None],
    ) -> bytes:
        name = "devharness-t10-" + uuid4().hex
        argv = create(host, profile, name, values)
        check()
        meter.container = name
        meter.cleaned = False
        cid = self._call(*argv).decode("ascii")
        require(re.fullmatch("[0-9a-f]{64}", cid), "EXECUTION_UNVERIFIED")
        meter.container = cid
        try:
            self.verify(cid, host, profile)
            result = supervise(host, values, self.root, profile, meter, check, cid=cid)
            require(
                self._call("inspect", "--format", "{{.State.Status}} {{.State.ExitCode}}", cid)
                == b"exited 0",
                "EXECUTION_UNVERIFIED",
            )
            return result
        finally:
            local_clean = meter.group is None or meter.cleaned
            meter.cleaned = False
            removed = self._call("rm", "-f", cid)
            if removed != cid.encode() or self._call(
                "ps", "-aq", "--no-trunc", "--filter", "id=" + cid
            ):
                raise Refusal("TERMINATION_UNVERIFIED")
            meter.cleaned = local_clean
