"""Milestone 1 Layer 2 runtime tests: seccomp, inspect, OCI fail-closed, daemon, supervisor."""

from __future__ import annotations

import io
import json
import subprocess
import tempfile
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from devharness.custody.canonical import canonical_json_str
from devharness.custody.policy import init_workspace_policy
from devharness.custody.trust import (
    TrustedSigner,
    build_approval_payload,
    generate_ed25519_keypair,
    sign_approval,
)
from devharness.runtime.daemon import (
    DaemonStartupConfig,
    WorkspaceDaemon,
    parse_stdin_startup_config,
)
from devharness.runtime.executor import ExecutionRequest, RuntimeExecutor
from devharness.runtime.images import load_images_lock, probe_engines
from devharness.runtime.oci import (
    DEFAULT_SECCOMP_PROFILE,
    REQUIRED_SECCOMP_DENIED_SYSCALLS,
    OciEngine,
    OciExecutionSpec,
    OciIsolationError,
    build_create_command,
    verify_container_inspect_payload,
    verify_seccomp_profile,
)
from devharness.runtime.supervisor import JobSupervisor


def test_seccomp_profile_and_oci_command_hardening() -> None:
    prof = verify_seccomp_profile(DEFAULT_SECCOMP_PROFILE)
    denied: set[str] = set()
    denied_errno_map: dict[str, tuple[str, int | None]] = {}
    for rule in prof["syscalls"]:
        action = str(rule.get("action", ""))
        if action == "SCMP_ACT_ERRNO":
            errno_ret = rule.get("errnoRet")
            for name in rule.get("names", []):
                denied.add(name)
                denied_errno_map[name] = (action, errno_ret)
    assert REQUIRED_SECCOMP_DENIED_SYSCALLS.issubset(denied)
    for high_risk in ("keyctl", "unshare", "ptrace", "bpf", "io_uring_setup"):
        assert denied_errno_map[high_risk] == ("SCMP_ACT_ERRNO", 1)

    spec_small_quota = OciExecutionSpec(
        image_ref="ghcr.io/vajraaaang/devharness-python-science@sha256:" + ("a" * 64),
        command=("python3", "/inputs/script.py"),
        input_dir="/tmp/ro_inputs",
        output_quota_mb=4,
    )
    cmd_small = build_create_command(
        engine="docker",
        binary="/usr/bin/docker",
        spec=spec_small_quota,
        container_name="dh-test-4m",
        seccomp_path=DEFAULT_SECCOMP_PROFILE,
    )
    assert "/outputs:rw,noexec,nosuid,nodev,size=4m" in " ".join(cmd_small)

    spec = OciExecutionSpec(
        image_ref="ghcr.io/vajraaaang/devharness-python-science@sha256:" + ("a" * 64),
        command=("python3", "/inputs/script.py"),
        input_dir="/tmp/ro_inputs",
        output_quota_mb=128,
    )
    cmd = build_create_command(
        engine="docker",
        binary="/usr/bin/docker",
        spec=spec,
        container_name="dh-test",
        seccomp_path=DEFAULT_SECCOMP_PROFILE,
    )
    joined = " ".join(cmd)
    assert "--network=none" in joined
    assert "--read-only" in joined
    assert "--cap-drop=ALL" in joined
    assert "--security-opt=no-new-privileges:true" in joined
    assert "--security-opt=seccomp=" in joined
    assert "/outputs:rw,noexec,nosuid,nodev,size=128m" in joined
    assert "dst=/inputs,readonly" in joined

    lock = load_images_lock()
    assert lock.clinical_release_allowed is False
    assert "python-science" in lock.images and "r-bioconductor" in lock.images
    probes = probe_engines()
    assert {p.engine for p in probes} == {"docker", "podman", "apptainer"}


def test_post_create_pre_start_live_inspect_fail_closed() -> None:
    valid_payload = [
        {
            "HostConfig": {
                "NetworkMode": "none",
                "ReadonlyRootfs": True,
                "Privileged": False,
                "CapDrop": ["ALL"],
                "SecurityOpt": [
                    "no-new-privileges:true",
                    f"seccomp={DEFAULT_SECCOMP_PROFILE}",
                ],
                "Tmpfs": {"/outputs": "rw,noexec,nosuid,nodev,size=128m"},
            },
            "Mounts": [{"Destination": "/inputs", "RW": False}],
        }
    ]
    report = verify_container_inspect_payload(
        valid_payload,
        container_id="cid-ok",
        expected_quota_mb=128,
    )
    assert report.network_mode == "none" and report.readonly_rootfs is True

    # Tampered HostConfig (host network or writable bind mount) MUST raise before start
    bad_net = json.loads(json.dumps(valid_payload))
    bad_net[0]["HostConfig"]["NetworkMode"] = "bridge"
    with pytest.raises(OciIsolationError, match="NetworkMode"):
        verify_container_inspect_payload(bad_net, container_id="cid-bad", expected_quota_mb=128)

    bad_mount = json.loads(json.dumps(valid_payload))
    bad_mount[0]["Mounts"] = [{"Destination": "/inputs", "RW": True}]
    with pytest.raises(OciIsolationError, match="Writable bind mount"):
        verify_container_inspect_payload(bad_mount, container_id="cid-bad", expected_quota_mb=128)

    # Full OciEngine.run: verify mismatched inspect removes container without EVER calling start!
    engine = OciEngine(engine="docker", binary="/usr/bin/docker")
    calls: list[list[str]] = []

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        subcmd = cmd[1]
        if subcmd == "create":
            return subprocess.CompletedProcess(cmd, 0, stdout="cid-123\n", stderr="")
        if subcmd == "inspect":
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(bad_net), stderr="")
        if subcmd == "rm":
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        raise AssertionError(f"Unexpected subcommand {cmd} after inspect failure")

    with patch("devharness.runtime.oci.subprocess.run", side_effect=fake_run):
        with pytest.raises(OciIsolationError):
            engine.run(
                OciExecutionSpec(
                    image_ref="ghcr.io/vajraaaang/devharness-python-science@sha256:" + ("a" * 64),
                    command=("python3", "-c", "print(1)"),
                    output_quota_mb=128,
                )
            )
    assert [c[1] for c in calls] == ["create", "inspect", "rm"]


def test_r_syntax_in_container_contract_and_no_non_oci_fallback() -> None:
    calls: list[list[str]] = []
    engine = OciEngine(engine="docker", binary="/usr/bin/docker")
    good_inspect = [
        {
            "HostConfig": {
                "NetworkMode": "none",
                "ReadonlyRootfs": True,
                "Privileged": False,
                "CapDrop": ["ALL"],
                "SecurityOpt": ["no-new-privileges:true", "seccomp=/tmp/p.json"],
                "Tmpfs": {"/outputs": "rw,noexec,nosuid,nodev,size=16m"},
            },
            "Mounts": [{"Destination": "/inputs", "RW": False}],
        }
    ]

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        if cmd[1] == "create":
            return subprocess.CompletedProcess(cmd, 0, stdout="cid-r\n", stderr="")
        if cmd[1] == "inspect":
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(good_inspect), stderr="")
        if cmd[1] == "start":
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    with patch("devharness.runtime.oci.subprocess.run", side_effect=fake_run):
        out = engine.check_r_syntax_in_container(
            image_ref="ghcr.io/vajraaaang/devharness-r-bioconductor@sha256:" + ("b" * 64),
            r_code="x <- 1 + 1\n",
        )
    assert out["valid"] is True
    assert [c[1] for c in calls] == ["create", "inspect", "start", "rm"]

    # When no OCI engine is ready, Executor fails closed without non-OCI fallback
    with tempfile.TemporaryDirectory(prefix="dh_nooci_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        cfg = parse_stdin_startup_config(
            io.StringIO(canonical_json_str({"mode": "mcp_public", "session_secret": "s" * 32}))
        )
        daemon = WorkspaceDaemon(workspace=ws, mode="mcp_public", startup_config=cfg)
        daemon.ledger.create_session(session_id="s1", title="Study", workspace_mode="public_only")

        def fail_oci() -> OciEngine:
            raise OciIsolationError("no OCI daemon")

        executor = RuntimeExecutor(
            workspace=ws,
            ledger=daemon.ledger,
            dag=daemon.dag,
            policy=daemon.policy,
            oci_engine_factory=fail_oci,
        )
        res = executor.execute_tier2_oci(
            ExecutionRequest(
                session_id="s1",
                branch_id="s1:main",
                execution_lane="tier2_exploratory",
                kernel_id="exploratory_python",
                inline_code="print('hello')",
                language="python",
            )
        )
        assert res.status == "failed"
        assert res.evidence_tier == "none"
        assert len(res.execution_receipt_sha256) == 64
        assert "no OCI daemon" in (res.error or "")


def test_daemon_mutually_exclusive_modes_approvals_and_supervisor() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_daemon_") as tmpdir:
        base = Path(tmpdir).resolve()
        ws_pub = base / "pub"
        init_workspace_policy(ws_pub, "public_only")
        priv_cfg = DaemonStartupConfig(mode="studio_offline_private", session_secret="x" * 32)
        with pytest.raises(PermissionError, match="public_only"):
            WorkspaceDaemon(
                workspace=ws_pub, mode="studio_offline_private", startup_config=priv_cfg
            )

        ws_priv = base / "priv"
        init_workspace_policy(ws_priv, "private_offline")
        pub_cfg = DaemonStartupConfig(mode="mcp_public", session_secret="y" * 32)
        with pytest.raises(PermissionError, match="private_offline"):
            WorkspaceDaemon(workspace=ws_priv, mode="mcp_public", startup_config=pub_cfg)

        daemon = WorkspaceDaemon(
            workspace=ws_priv, mode="studio_offline_private", startup_config=priv_cfg
        )
        assert daemon.verify_session_secret("x" * 32) is True
        daemon.ledger.create_session(
            session_id="s1", title="Priv", workspace_mode="private_offline"
        )
        with daemon.ledger.transaction() as conn:
            conn.execute(
                "INSERT INTO plans (plan_id, session_id, aim_id, branch_id, purpose, "
                "execution_lane, kernel_id, calibration_status, plan_json, plan_sha256, "
                "clinical_release_allowed, created_at) VALUES "
                "('p1', 's1', NULL, 's1:main', 'confirmatory', 'tier1_curated', 'bulk_de', "
                "'calibrated_L2', '{}', ?, 0, 'now')",
                ("d" * 64,),
            )

        priv_k, pub_k = generate_ed25519_keypair()
        signer = TrustedSigner(
            key_id="op1", subject_id="operator-1", role="operator", public_key_pem=pub_k
        )
        app = sign_approval(
            build_approval_payload(
                plan_sha256="d" * 64,
                plan_id="p1",
                session_id="s1",
                revision=1,
                signer=signer,
            ),
            priv_k,
        )
        rec = daemon.record_signed_approval(
            session_id="s1",
            plan_id="p1",
            plan_sha256="d" * 64,
            approval=app,
            trusted_signers={"op1": signer},
        )
        assert len(rec["approval_ids"]) == 1 and rec["clinical_release_allowed"] is False

        # JobSupervisor synchronous wait_sec + SSE event queue + cancellation
        mock_exec = MagicMock()
        sup = JobSupervisor(mock_exec, max_workers=1)
        q = sup.subscribe()
        try:
            real_exec = RuntimeExecutor(
                workspace=ws_priv,
                ledger=daemon.ledger,
                dag=daemon.dag,
                policy=daemon.policy,
                tier1_handlers={"bulk_de": lambda: {"ok": True}},
            )
            sup2 = JobSupervisor(real_exec, max_workers=1)
            q2 = sup2.subscribe()
            job = sup2.submit(
                ExecutionRequest(
                    session_id="s1",
                    branch_id="s1:main",
                    execution_lane="tier1_curated",
                    kernel_id="bulk_de",
                ),
                wait_sec=5.0,
            )
            assert job.status == "completed"
            assert job.result is not None and job.result.calibration_status == "calibrated_L2"
            events = []
            while not q2.empty():
                events.append(q2.get_nowait())
            assert any(e.status == "completed" for e in events)
            sup2.shutdown(wait=True)

            def _slow_runner(req: ExecutionRequest) -> object:
                time.sleep(0.1)
                return real_exec.execute_tier1(req)

            # Cancel slow job
            slow_job = sup.submit(
                ExecutionRequest(
                    session_id="s1",
                    branch_id="s1:main",
                    execution_lane="tier1_curated",
                    kernel_id="bulk_de",
                ),
                wait_sec=0.0,
                custom_runner=_slow_runner,  # type: ignore[arg-type]
            )
            cancelled = sup.cancel(slow_job.job_id)
            assert cancelled.status in {"cancelled", "completed"}
            sup.unsubscribe(q)
            sup.shutdown(wait=True)
        finally:
            pass
