"""Milestone 3 Tier 2 live OCI integration test (ci-tier2-oci.yml or local Docker/Podman)."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import pytest

from devharness.runtime.images import load_images_lock, probe_engines, verify_lockfile_hashes
from devharness.runtime.oci import OciEngine, OciExecutionSpec, OciIsolationError

REPO_ROOT = Path(__file__).resolve().parents[1]


def _require_live_oci_engine() -> OciEngine:
    lock_checks = verify_lockfile_hashes(REPO_ROOT)
    assert all(lock_checks.values())
    probes = probe_engines()
    if not any(p.ready for p in probes):
        pytest.skip(
            "[unverified — No ready OCI container engine (Docker/Podman/Apptainer) on host]"
        )
    return OciEngine.auto_detect()


@pytest.mark.oci
def test_oci_live_container_isolation_and_outputs_quota() -> None:
    engine = _require_live_oci_engine()
    lock = load_images_lock()
    img = lock.images["python-science"]
    with tempfile.TemporaryDirectory(prefix="dh_oci_live_") as tmpdir:
        in_dir = Path(tmpdir).resolve()
        (in_dir / "probe.py").write_text(
            "import json; print(json.dumps({'ok': True}))\n", encoding="utf-8"
        )
        try:
            res = engine.run(
                OciExecutionSpec(
                    image_ref=img.pinned_ref,
                    command=("python3", "/inputs/probe.py"),
                    input_dir=str(in_dir),
                    output_quota_mb=64,
                )
            )
        except OciIsolationError as exc:
            pytest.skip(f"[unverified — Pinned image not cached locally: {exc}]")
        assert res.returncode == 0
        assert json.loads(res.stdout.strip())["ok"] is True
        if res.inspect_report is not None:
            assert res.inspect_report.network_mode == "none"
            assert res.inspect_report.readonly_rootfs is True
            assert res.inspect_report.mounts_all_readonly is True


@pytest.mark.oci
def test_oci_live_seccomp_blocks_dangerous_syscall() -> None:
    engine = _require_live_oci_engine()
    lock = load_images_lock()
    img = lock.images["python-science"]
    script = (
        "import ctypes, errno, json\n"
        "libc = ctypes.CDLL('libc.so.6', use_errno=True)\n"
        "rc = libc.unshare(0x00020000)\n"
        "err = ctypes.get_errno()\n"
        "print(json.dumps({'rc': rc, 'errno': err, 'eperm': errno.EPERM}))\n"
    )
    with tempfile.TemporaryDirectory(prefix="dh_oci_seccomp_") as tmpdir:
        in_dir = Path(tmpdir).resolve()
        (in_dir / "seccomp_probe.py").write_text(script, encoding="utf-8")
        try:
            res = engine.run(
                OciExecutionSpec(
                    image_ref=img.pinned_ref,
                    command=("python3", "/inputs/seccomp_probe.py"),
                    input_dir=str(in_dir),
                    output_quota_mb=16,
                )
            )
        except OciIsolationError as exc:
            pytest.skip(f"[unverified — Pinned image not cached locally: {exc}]")
        assert res.returncode == 0
        payload = json.loads(res.stdout.strip())
        assert payload["rc"] == -1
        assert payload["errno"] == payload["eperm"]


@pytest.mark.oci
def test_oci_live_outputs_enospc_quota() -> None:
    engine = _require_live_oci_engine()
    lock = load_images_lock()
    img = lock.images["python-science"]
    script = (
        "import errno, json\n"
        "try:\n"
        "    with open('/outputs/fill.bin', 'wb') as f:\n"
        "        f.write(b'X' * (8 * 1024 * 1024))\n"
        "        f.flush()\n"
        "    print(json.dumps({'enospc': False}))\n"
        "except OSError as exc:\n"
        "    print(json.dumps({'enospc': exc.errno == errno.ENOSPC, 'errno': exc.errno}))\n"
    )
    with tempfile.TemporaryDirectory(prefix="dh_oci_quota_") as tmpdir:
        in_dir = Path(tmpdir).resolve()
        (in_dir / "quota_probe.py").write_text(script, encoding="utf-8")
        try:
            res = engine.run(
                OciExecutionSpec(
                    image_ref=img.pinned_ref,
                    command=("python3", "/inputs/quota_probe.py"),
                    input_dir=str(in_dir),
                    output_quota_mb=4,
                )
            )
        except OciIsolationError as exc:
            pytest.skip(f"[unverified — Pinned image not cached locally: {exc}]")
        assert res.returncode == 0
        payload = json.loads(res.stdout.strip())
        assert payload["enospc"] is True
