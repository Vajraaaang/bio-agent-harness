"""Milestone 3 Tier 2 live OCI integration test (ci-tier2-oci.yml or local Docker/Podman)."""

from __future__ import annotations

import io
import json
import os
import tempfile
from pathlib import Path

import pytest

from devharness.custody.canonical import canonical_json_str
from devharness.custody.policy import init_workspace_policy
from devharness.runtime.daemon import WorkspaceDaemon, parse_stdin_startup_config
from devharness.runtime.executor import ExecutionRequest, RuntimeExecutor
from devharness.runtime.images import load_images_lock, probe_engines, verify_lockfile_hashes
from devharness.runtime.oci import OciEngine, OciExecutionSpec

REPO_ROOT = Path(__file__).resolve().parents[1]


def _require_live_oci_engine() -> OciEngine:
    lock_checks = verify_lockfile_hashes(REPO_ROOT)
    assert all(lock_checks.values())
    probes = probe_engines()
    if not any(p.ready for p in probes):
        msg = "No ready OCI container engine (Docker/Podman/Apptainer) available on host"
        if os.environ.get("DEVHARNESS_REQUIRE_LIVE_OCI") == "1":
            pytest.fail(msg)
        pytest.skip(f"[unverified — {msg}]")
    return OciEngine.auto_detect()


def _prep_script(in_dir: Path, name: str, code: str) -> None:
    in_dir.chmod(0o755)
    script_path = in_dir / name
    script_path.write_text(code, encoding="utf-8")
    script_path.chmod(0o444)


@pytest.mark.oci
def test_oci_live_container_isolation_and_outputs_quota() -> None:
    engine = _require_live_oci_engine()
    lock = load_images_lock()
    img = lock.images["python-science"]
    with tempfile.TemporaryDirectory(prefix="dh_oci_live_") as tmpdir:
        in_dir = Path(tmpdir).resolve()
        _prep_script(in_dir, "probe.py", "import json; print(json.dumps({'ok': True}))\n")
        res = engine.run(
            OciExecutionSpec(
                image_ref=img.pinned_ref,
                command=("python3", "/inputs/probe.py"),
                input_dir=str(in_dir),
                output_quota_mb=64,
                allow_local_tag=not img.is_digest_pinned,
            )
        )
        assert res.returncode == 0
        assert json.loads(res.stdout.strip())["ok"] is True
        assert res.inspect_report is not None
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
        _prep_script(in_dir, "seccomp_probe.py", script)
        res = engine.run(
            OciExecutionSpec(
                image_ref=img.pinned_ref,
                command=("python3", "/inputs/seccomp_probe.py"),
                input_dir=str(in_dir),
                output_quota_mb=16,
                allow_local_tag=not img.is_digest_pinned,
            )
        )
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
        _prep_script(in_dir, "quota_probe.py", script)
        res = engine.run(
            OciExecutionSpec(
                image_ref=img.pinned_ref,
                command=("python3", "/inputs/quota_probe.py"),
                input_dir=str(in_dir),
                output_quota_mb=4,
                allow_local_tag=not img.is_digest_pinned,
            )
        )
        assert res.returncode == 0
        payload = json.loads(res.stdout.strip())
        assert payload["enospc"] is True


@pytest.mark.oci
def test_oci_live_harvests_outputs_tempfile_threads_and_r_execution() -> None:
    engine = _require_live_oci_engine()
    lock = load_images_lock()
    py_img = lock.images["python-science"]
    r_img = lock.images["r-bioconductor"]
    with tempfile.TemporaryDirectory(prefix="dh_oci_harvest_") as tmpdir:
        base = Path(tmpdir).resolve()
        # 1) Verify /tmp tempfile + Python threading (clone3 -> ENOSYS fallback) under --read-only
        in_dir = base / "in"
        out_dir = base / "out"
        in_dir.mkdir(parents=True, exist_ok=True)
        py_code = (
            "import json, tempfile, threading\n"
            "res = []\n"
            "def work(): res.append(42)\n"
            "t = threading.Thread(target=work); t.start(); t.join()\n"
            "with tempfile.NamedTemporaryFile(mode='w', delete=True) as tf:\n"
            "    tf.write('ok'); tf.flush()\n"
            "with open('/outputs/result.csv', 'w') as f: f.write('gene,val\\nTP53,1.5\\n')\n"
            "print(json.dumps({'thread_val': res[0]}))\n"
        )
        _prep_script(in_dir, "harvest_probe.py", py_code)
        res = engine.run(
            OciExecutionSpec(
                image_ref=py_img.pinned_ref,
                command=("python3", "/inputs/harvest_probe.py"),
                input_dir=str(in_dir),
                output_dir=str(out_dir),
                output_quota_mb=16,
                allow_local_tag=not py_img.is_digest_pinned,
            )
        )
        assert res.returncode == 0
        assert json.loads(res.stdout.strip())["thread_val"] == 42
        assert (out_dir / "result.csv").read_text(encoding="utf-8") == "gene,val\nTP53,1.5\n"

        # 2) Verify RuntimeExecutor registers harvested Tier 2 outputs as count_1=False, tainted
        ws = base / "ws"
        init_workspace_policy(ws, "public_only")
        cfg = parse_stdin_startup_config(
            io.StringIO(canonical_json_str({"mode": "mcp_public", "session_secret": "s" * 32}))
        )
        daemon = WorkspaceDaemon(workspace=ws, mode="mcp_public", startup_config=cfg)
        try:
            daemon.ledger.create_session(session_id="s1", title="T2", workspace_mode="public_only")
            exe = RuntimeExecutor(
                workspace=ws, ledger=daemon.ledger, dag=daemon.dag, policy=daemon.policy
            )
            run_res = exe.execute_tier2_oci(
                ExecutionRequest(
                    session_id="s1",
                    branch_id="s1:main",
                    execution_lane="tier2_exploratory",
                    kernel_id="exploratory_python",
                    inline_code="open('/outputs/result.csv', 'w').write('g,v\\nA,1\\n')\n",
                    language="python",
                )
            )
            assert run_res.status == "completed"
            harvested = run_res.payload["harvested_outputs"]
            assert len(harvested) == 1
            aid = harvested[0]["artifact_id"]
            with daemon.ledger.transaction() as conn:
                anc = daemon.ledger.ancestry_status(conn, aid)
            assert anc["count_1_verified"] is False
            assert anc["tainted_noncount"] is True
        finally:
            daemon.close()

        # 3) Verify live r-bioconductor Rscript + R_TempDir + syntax check under --read-only
        syn = engine.check_r_syntax_in_container(
            image_ref=r_img.pinned_ref,
            r_code="df <- data.frame(x = 1:3)\n",
            allow_local_tag=not r_img.is_digest_pinned,
        )
        assert syn["valid"] is True
        r_res = engine.run(
            OciExecutionSpec(
                image_ref=r_img.pinned_ref,
                command=("Rscript", "--vanilla", "-e", "cat(tempdir(), '\\n')"),
                output_quota_mb=16,
                allow_local_tag=not r_img.is_digest_pinned,
            )
        )
        assert r_res.returncode == 0
        assert "/tmp" in r_res.stdout
