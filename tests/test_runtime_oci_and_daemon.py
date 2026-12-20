"""Layer 2 runtime tests: seccomp, container inspect, OCI fail-closed, daemon, and supervisor."""

from __future__ import annotations

import concurrent.futures
import fcntl
import gzip
import io
import json
import logging
import os
import sqlite3
import subprocess
import sys
import tarfile
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from devharness.custody.canonical import (
    canonical_json_str,
    parse_strict_json,
    sha256_file,
    sha256_json,
)
from devharness.custody.epistemic import backtrack_branch, propose_aim, transition_aim
from devharness.custody.policy import init_workspace_policy
from devharness.custody.trust import (
    TrustedSigner,
    build_approval_payload,
    generate_ed25519_keypair,
    init_trust_store,
    sign_approval,
)
from devharness.runtime.daemon import (
    DaemonStartupConfig,
    WorkspaceDaemon,
    parse_stdin_startup_config,
)
from devharness.runtime.executor import (
    ExecutionRequest,
    ExecutionResult,
    RuntimeExecutor,
    current_execution_branch_id,
)
from devharness.runtime.images import (
    ImageSpec,
    PlatformImageLock,
    build_image,
    load_images_lock,
    probe_engines,
    verify_lockfile_hashes,
)
from devharness.runtime.oci import (
    DEFAULT_SECCOMP_PROFILE,
    REQUIRED_SECCOMP_DENIED_SYSCALLS,
    OciEngine,
    OciExecutionSpec,
    OciIsolationError,
    _run_start_bounded,
    _write_harvested_tar,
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
    assert "python-science" in lock.images and "r-bioconductor" not in lock.images
    probes = probe_engines()
    assert {p.engine for p in probes} == {"docker", "podman", "apptainer"}


def test_post_create_pre_start_live_inspect_fail_closed() -> None:
    valid_payload = [
        {
            "Config": {"User": "65534:65534"},
            "HostConfig": {
                "NetworkMode": "none",
                "ReadonlyRootfs": True,
                "Privileged": False,
                "Memory": 2147483648,
                "PidsLimit": 256,
                "NanoCpus": 2_000_000_000,
                "CapDrop": ["ALL"],
                "SecurityOpt": [
                    "no-new-privileges:true",
                    f"seccomp={DEFAULT_SECCOMP_PROFILE}",
                ],
                "Tmpfs": {
                    "/outputs": "rw,noexec,nosuid,nodev,size=128m",
                    "/tmp": "rw,noexec,nosuid,nodev,size=64m",
                },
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

    # Default-deny seccomp & tightened pre-start inspect rejections
    prof_checked = verify_seccomp_profile(DEFAULT_SECCOMP_PROFILE)
    assert (
        prof_checked["defaultAction"] == "SCMP_ACT_ERRNO" and prof_checked["defaultErrnoRet"] == 1
    )
    bad_seccomp = json.loads(json.dumps(valid_payload))
    bad_seccomp[0]["HostConfig"]["SecurityOpt"] = ["no-new-privileges:true", "seccomp=unconfined"]
    with pytest.raises(OciIsolationError, match="seccomp"):
        verify_container_inspect_payload(bad_seccomp, container_id="cid-sec", expected_quota_mb=128)
    for bad_uid in ("0:0", "1000:1000"):
        bad_user = json.loads(json.dumps(valid_payload))
        bad_user[0]["Config"]["User"] = bad_uid
        with pytest.raises(OciIsolationError, match="non-root"):
            verify_container_inspect_payload(
                bad_user, container_id="cid-usr", expected_quota_mb=128
            )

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


def test_python_oci_contract_r_refusal_and_no_non_oci_fallback() -> None:
    assert not hasattr(OciEngine, "check_r_syntax_in_container")
    assert not hasattr(JobSupervisor, "register_pgid")
    calls: list[list[str]] = []
    engine = OciEngine(engine="docker", binary="/usr/bin/docker")
    good_inspect = [
        {
            "Config": {"User": "65534:65534"},
            "HostConfig": {
                "NetworkMode": "none",
                "ReadonlyRootfs": True,
                "Privileged": False,
                "Memory": 2147483648,
                "PidsLimit": 256,
                "NanoCpus": 2_000_000_000,
                "CapDrop": ["ALL"],
                "SecurityOpt": [
                    "no-new-privileges:true",
                    f"seccomp={DEFAULT_SECCOMP_PROFILE}",
                ],
                "Tmpfs": {
                    "/outputs": "rw,noexec,nosuid,nodev,size=16m",
                    "/tmp": "rw,noexec,nosuid,nodev,size=64m",
                },
            },
            "Mounts": [{"Destination": "/inputs", "RW": False}],
        }
    ]

    def fake_run(cmd: list[str], **_kwargs: object) -> subprocess.CompletedProcess[str]:
        calls.append(cmd)
        if cmd[1] == "create":
            return subprocess.CompletedProcess(cmd, 0, stdout="cid-py\n", stderr="")
        if cmd[1] == "inspect":
            return subprocess.CompletedProcess(cmd, 0, stdout=json.dumps(good_inspect), stderr="")
        if cmd[1] == "start":
            return subprocess.CompletedProcess(cmd, 0, stdout="ok\n", stderr="")
        return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

    with patch("devharness.runtime.oci.subprocess.run", side_effect=fake_run):
        out = engine.run(
            OciExecutionSpec(
                image_ref="ghcr.io/vajraaaang/devharness-python-science@sha256:" + ("a" * 64),
                command=("python3", "-c", "print('ok')"),
                output_quota_mb=16,
            )
        )
    assert out.returncode == 0 and out.stdout.strip() == "ok"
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
        request = ExecutionRequest(
            session_id="s1",
            branch_id="s1:main",
            execution_lane="tier2_exploratory",
            kernel_id="exploratory_python",
            inline_code="print('hello')",
            language="python",
        )
        with pytest.raises(PermissionError, match="Tier 2 cannot execute a confirmatory"):
            executor.execute_tier2_oci(request)
        res = executor.execute_tier2_oci(request.model_copy(update={"purpose": "exploratory"}))
        assert res.status == "failed"
        assert res.evidence_tier == "none"
        assert len(res.execution_receipt_sha256) == 64
        assert "no OCI daemon" in (res.error or "")

        # Verify Tier 2 auto-recorded plan_json digest parity & events
        with daemon.ledger.transaction() as conn:
            prow = conn.execute(
                "SELECT plan_json, plan_sha256 FROM plans WHERE plan_id = ?", (res.plan_id,)
            ).fetchone()
            assert prow is not None
            parsed_plan = parse_strict_json(str(prow["plan_json"]))
            assert isinstance(parsed_plan, dict) and "code_sha256" in parsed_plan
            assert sha256_json(parsed_plan) == str(prow["plan_sha256"])
            auto_ev = conn.execute(
                "SELECT payload_json FROM events WHERE kind = 'plan_auto_recorded'"
            ).fetchone()
            assert auto_ev is not None
            auto_pl = parse_strict_json(str(auto_ev["payload_json"]))
            assert isinstance(auto_pl, dict) and auto_pl["plan_id"] == res.plan_id
            assert auto_pl["plan_sha256"] == str(prow["plan_sha256"])
            run_ev = conn.execute(
                "SELECT payload_json FROM events WHERE kind = 'run_failed'"
            ).fetchone()
            assert run_ev is not None
            run_pl = parse_strict_json(str(run_ev["payload_json"]))
            assert isinstance(run_pl, dict)
            assert run_pl["plan_sha256"] == str(prow["plan_sha256"])
            assert run_pl["evidence_tier"] == "none"
        daemon.close()

    # Apptainer without mandatory isolation fails closed
    appt = OciEngine(engine="apptainer", binary="/usr/bin/apptainer")
    with pytest.raises(OciIsolationError, match="Apptainer"):
        appt.run(
            OciExecutionSpec(
                image_ref="ghcr.io/vajraaaang/devharness-python-science@sha256:" + ("a" * 64),
                command=("python3", "-c", "print(1)"),
            )
        )


def _session_revision(daemon: WorkspaceDaemon) -> int:
    with daemon.ledger.transaction() as conn:
        return int(
            conn.execute("SELECT revision FROM sessions WHERE session_id='s1'").fetchone()[0]
        )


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
        # Live flock conflict blocks a second daemon on the same workspace until closed
        with pytest.raises(PermissionError, match="lock conflict"):
            WorkspaceDaemon(
                workspace=ws_priv, mode="studio_offline_private", startup_config=priv_cfg
            )
        assert daemon.verify_session_secret("x" * 32) is True
        daemon.ledger.create_session(
            session_id="s1", title="Priv", workspace_mode="private_offline"
        )
        propose_aim(
            daemon.ledger,
            session_id="s1",
            aim_id="a1",
            kind="bulk_de",
            question="Q",
            estimand="log2FC",
            claim_type="differential_expression",
            definition={},
        )
        transition_aim(daemon.ledger, session_id="s1", aim_id="a1", target_state="E1")
        real_exec = RuntimeExecutor(
            workspace=ws_priv,
            ledger=daemon.ledger,
            dag=daemon.dag,
            policy=daemon.policy,
            tier1_handlers={
                "bulk_de": lambda: {
                    "ok": True,
                    "model": "negative_binomial_irls_lrt",
                    "measurement_class": "raw_integer_counts",
                    "count_1_verified": True,
                }
            },
        )
        plan_req = ExecutionRequest(
            session_id="s1",
            branch_id="s1:main",
            aim_id="a1",
            execution_lane="tier1_curated",
            kernel_id="bulk_de",
            purpose="confirmatory",
            operator_acknowledged_l1=True,
            design_regime="two_arm_independent_counts",
        )
        frozen_p1 = real_exec.freeze_plan(plan_req.model_copy(update={"plan_id": "p1"}))
        plan_sha = str(frozen_p1["plan_sha256"])

        priv_k, pub_k = generate_ed25519_keypair()
        priv_k2, pub_k2 = generate_ed25519_keypair()
        signer = TrustedSigner(
            key_id="op1", subject_id="operator-1", role="operator", public_key_pem=pub_k
        )
        signer2 = TrustedSigner(
            key_id="rev1", subject_id="reviewer-1", role="reviewer", public_key_pem=pub_k2
        )
        init_trust_store(ws_priv, [signer, signer2])
        app = sign_approval(
            build_approval_payload(
                plan_sha256=plan_sha,
                plan_id="p1",
                session_id="s1",
                revision=_session_revision(daemon),
                signer=signer,
            ),
            priv_k,
        )
        app2 = sign_approval(
            build_approval_payload(
                plan_sha256=plan_sha,
                plan_id="p1",
                session_id="s1",
                revision=_session_revision(daemon),
                signer=signer2,
            ),
            priv_k2,
        )
        rec = daemon.record_signed_approval(
            session_id="s1",
            plan_id="p1",
            plan_sha256=plan_sha,
            approval=app,
            trusted_signers={"op1": signer, "rev1": signer2},
        )
        assert len(rec["approval_ids"]) == 1 and rec["clinical_release_allowed"] is False

        # Confirmatory run MUST reject single approval & param mutation, then pass with dual
        with pytest.raises(PermissionError, match="dual verified"):
            real_exec.execute_tier1(plan_req.model_copy(update={"plan_id": "p1"}))
        daemon.record_signed_approval(
            session_id="s1",
            plan_id="p1",
            plan_sha256=plan_sha,
            approval=app2,
            trusted_signers={"op1": signer, "rev1": signer2},
        )
        transition_aim(daemon.ledger, session_id="s1", aim_id="a1", target_state="E5", plan_id="p1")
        with pytest.raises(PermissionError, match="mutation"):
            real_exec.execute_tier1(
                plan_req.model_copy(update={"plan_id": "p1", "parameters": {"fdr": 0.25}})
            )

        # JobSupervisor synchronous wait_sec + SSE event queue + deterministic cancellation
        mock_exec = MagicMock()
        sup = JobSupervisor(mock_exec, max_workers=1)
        q = sup.subscribe()
        try:
            sup2 = JobSupervisor(real_exec, max_workers=1)
            q2 = sup2.subscribe()
            job = sup2.submit(
                plan_req.model_copy(update={"plan_id": "p1"}),
                wait_sec=5.0,
            )
            assert job.status == "completed"
            assert (
                job.result is not None
                and job.result.calibration_status == "operator_acknowledged_L1"
            )
            assert job.result.evidence_tier == "L1"
            events = []
            while not q2.empty():
                events.append(q2.get_nowait())
            assert any(e.status == "completed" for e in events)
            sup2.shutdown(wait=True)

            started_evt = threading.Event()
            release_evt = threading.Event()

            def _slow_runner(req: ExecutionRequest) -> object:
                started_evt.set()
                release_evt.wait(timeout=2.0)
                return real_exec.execute_tier1(req)

            slow_job = sup.submit(
                ExecutionRequest(
                    session_id="s1",
                    branch_id="s1:main",
                    execution_lane="tier1_curated",
                    kernel_id="bulk_de",
                    purpose="exploratory",
                ),
                wait_sec=0.0,
                custom_runner=_slow_runner,  # type: ignore[arg-type]
            )
            assert started_evt.wait(timeout=2.0)
            cancelled = sup.cancel(slow_job.job_id)
            release_evt.set()
            assert cancelled.status == "cancelled"
            assert sup.status(slow_job.job_id).status == "cancelled"
            sup.unsubscribe(q)
            sup.shutdown(wait=True)
        finally:
            daemon.close()


def test_p1_5_seccomp_inspect_harvest_and_stream_caps_fail_closed() -> None:
    base_profile = json.loads(DEFAULT_SECCOMP_PROFILE.read_text(encoding="utf-8"))

    with tempfile.TemporaryDirectory(prefix="dh_seccomp_reg_") as tmpdir:
        tp = Path(tmpdir)

        # 1) SCMP_ACT_LOG and SCMP_ACT_TRACE on forbidden syscalls MUST fail closed
        for bad_action in ("SCMP_ACT_LOG", "SCMP_ACT_TRACE"):
            prof_log = json.loads(json.dumps(base_profile))
            prof_log["syscalls"].append(
                {
                    "names": ["memfd_create", "execveat", "clone3", "ptrace"],
                    "action": bad_action,
                }
            )
            p_log = tp / f"bad_{bad_action.lower()}.json"
            p_log.write_text(json.dumps(prof_log), encoding="utf-8")
            with pytest.raises(OciIsolationError):
                verify_seccomp_profile(p_log)

        # 2) Unconditional clone SCMP_ACT_ALLOW (no SCMP_CMP_MASKED_EQ mask) MUST fail closed
        prof_clone = json.loads(json.dumps(base_profile))
        for rule in prof_clone["syscalls"]:
            if "clone" in rule.get("names", []):
                rule.pop("args", None)
        p_clone = tp / "bad_clone.json"
        p_clone.write_text(json.dumps(prof_clone), encoding="utf-8")
        with pytest.raises(OciIsolationError, match="clone"):
            verify_seccomp_profile(p_clone)

        # Weak clone mask (missing namespace bits) MUST fail closed
        prof_clone_weak = json.loads(json.dumps(base_profile))
        for rule in prof_clone_weak["syscalls"]:
            if "clone" in rule.get("names", []):
                rule["args"] = [{"index": 0, "value": 0, "valueTwo": 0, "op": "SCMP_CMP_MASKED_EQ"}]
        p_clone_weak = tp / "bad_clone_weak.json"
        p_clone_weak.write_text(json.dumps(prof_clone_weak), encoding="utf-8")
        with pytest.raises(OciIsolationError, match="clone"):
            verify_seccomp_profile(p_clone_weak)

        # syscalls=None & corrupt JSON MUST raise OciIsolationError (not TypeError/JSONDecodeError)
        p_null_sys = tp / "null_sys.json"
        p_null_sys.write_text(
            json.dumps({"defaultAction": "SCMP_ACT_ERRNO", "syscalls": None}), encoding="utf-8"
        )
        with pytest.raises(OciIsolationError):
            verify_seccomp_profile(p_null_sys)
        p_bad_json = tp / "corrupt.json"
        p_bad_json.write_text("{not valid json", encoding="utf-8")
        with pytest.raises(OciIsolationError):
            verify_seccomp_profile(p_bad_json)

    good_inspect = [
        {
            "Config": {"User": "65534:65534"},
            "HostConfig": {
                "NetworkMode": "none",
                "ReadonlyRootfs": True,
                "Privileged": False,
                "Memory": 2147483648,
                "PidsLimit": 256,
                "NanoCpus": 2_000_000_000,
                "CapDrop": ["ALL"],
                "SecurityOpt": [
                    "no-new-privileges:true",
                    f"seccomp={DEFAULT_SECCOMP_PROFILE}",
                ],
                "Tmpfs": {
                    "/outputs": "rw,noexec,nosuid,nodev,size=256m",
                    "/tmp": "rw,noexec,nosuid,nodev,size=64m",
                },
            },
            "Mounts": [{"Destination": "/inputs", "RW": False}],
        }
    ]
    verify_container_inspect_payload(good_inspect, container_id="cid-good", expected_quota_mb=256)

    # 3-7) All remaining inspect bypasses + P2 malformed/contradictory payload hardening
    bad_cases: list[tuple[str, str, object]] = [
        # 3) /tmp size=0 and oversized/unparseable /tmp sizes
        (
            "HostConfig",
            "Tmpfs",
            {
                "/outputs": "rw,noexec,nosuid,nodev,size=256m",
                "/tmp": "rw,noexec,nosuid,nodev,size=0",
            },
        ),
        (
            "HostConfig",
            "Tmpfs",
            {
                "/outputs": "rw,noexec,nosuid,nodev,size=256m",
                "/tmp": "rw,noexec,nosuid,nodev,size=999g",
            },
        ),
        (
            "HostConfig",
            "Tmpfs",
            {
                "/outputs": "rw,noexec,nosuid,nodev,size=256m",
                "/tmp": "rw,noexec,nosuid,nodev,size=bad",
            },
        ),
        # 4) Duplicate size= options on /outputs and /tmp
        (
            "HostConfig",
            "Tmpfs",
            {
                "/outputs": "rw,noexec,nosuid,nodev,size=256m,size=0",
                "/tmp": "rw,noexec,nosuid,nodev,size=64m",
            },
        ),
        (
            "HostConfig",
            "Tmpfs",
            {
                "/outputs": "rw,noexec,nosuid,nodev,size=256m",
                "/tmp": "rw,noexec,nosuid,nodev,size=64m,size=0",
            },
        ),
        # 5) no-new-privileges:f and non-true values
        (
            "HostConfig",
            "SecurityOpt",
            [
                "no-new-privileges:true",
                "no-new-privileges:f",
                f"seccomp={DEFAULT_SECCOMP_PROFILE}",
            ],
        ),
        (
            "HostConfig",
            "SecurityOpt",
            ["no-new-privileges:f", f"seccomp={DEFAULT_SECCOMP_PROFILE}"],
        ),
        # 6) Spaced inline seccomp JSON with SCMP_ACT_ALLOW & malformed inline JSON
        (
            "HostConfig",
            "SecurityOpt",
            [
                "no-new-privileges:true",
                f"seccomp={DEFAULT_SECCOMP_PROFILE}",
                'seccomp = {"defaultAction":"SCMP_ACT_ALLOW"}',
            ],
        ),
        (
            "HostConfig",
            "SecurityOpt",
            ["no-new-privileges:true", "seccomp={invalid"],
        ),
        # 7) Unverified seccomp=default / runtime/default
        (
            "HostConfig",
            "SecurityOpt",
            ["no-new-privileges:true", "seccomp=default"],
        ),
        (
            "HostConfig",
            "SecurityOpt",
            ["no-new-privileges:true", "seccomp=runtime/default"],
        ),
        # P2: CapDrop non-list and contradictory ReadOnly=False, RW=False mount
        ("HostConfig", "CapDrop", 123),
        ("Mounts", "__replace__", [{"Destination": "/inputs", "ReadOnly": False, "RW": False}]),
    ]
    for section, key, val in bad_cases:
        mutated = json.loads(json.dumps(good_inspect))
        if key == "__replace__":
            mutated[0][section] = val
        else:
            mutated[0][section][key] = val
        with pytest.raises(OciIsolationError):
            verify_container_inspect_payload(mutated, container_id="cid-bad", expected_quota_mb=256)

    # P2: corrupt deflate stream inside valid gzip header MUST wrap zlib.error in OciIsolationError
    valid_gz = gzip.compress(b"hello world" * 100)
    corrupt_deflate = valid_gz[:10] + bytes([b ^ 0xFF for b in valid_gz[10:22]]) + valid_gz[22:]
    with tempfile.TemporaryDirectory(prefix="dh_zlib_") as tmpdir:
        with pytest.raises(OciIsolationError, match="Corrupt"):
            _write_harvested_tar(corrupt_deflate, Path(tmpdir) / "out", max_bytes=1024 * 1024)

    # P2: strict streaming byte cap on container stdout/stderr
    with pytest.raises(OciIsolationError, match="stdout"):
        _run_start_bounded(
            [sys.executable, "-c", "import sys; sys.stdout.buffer.write(b'A' * 65536)"],
            stdin_text=None,
            timeout_sec=10.0,
            max_stdout_bytes=4096,
            max_stderr_bytes=4096,
        )
    with pytest.raises(OciIsolationError, match="stderr"):
        _run_start_bounded(
            [sys.executable, "-c", "import sys; sys.stderr.buffer.write(b'E' * 65536)"],
            stdin_text=None,
            timeout_sec=10.0,
            max_stdout_bytes=4096,
            max_stderr_bytes=4096,
        )


def test_p1_6_executor_artifact_symlink_managed_state_umask_and_receipt_contracts() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_exec_sec_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        cfg = DaemonStartupConfig(mode="mcp_public", session_secret="k" * 32)
        daemon = WorkspaceDaemon(workspace=ws, mode="mcp_public", startup_config=cfg)
        try:
            daemon.ledger.create_session(session_id="s1", title="Sec", workspace_mode="public_only")
            data_dir = ws / "data"
            data_dir.mkdir(parents=True, exist_ok=True)
            secret_csv = data_dir / "secret.csv"
            secret_csv.write_text("gene,s1\nTP53,10\n", encoding="utf-8")

            # Create internal symlinks targeting data dir, file, policy, and ledger DB
            (data_dir / "int_sym").symlink_to(data_dir)
            (data_dir / "int_sym_file").symlink_to(secret_csv)
            (data_dir / "pol_sym").symlink_to(ws / ".devharness-policy.json")
            (data_dir / "db_sym").symlink_to(ws / ".devharness-daemon" / "devharness.sqlite3")

            def _prov_handler() -> dict[str, object]:
                return {
                    "table_id": "tbl_1",
                    "table_sha256": "1" * 64,
                    "input_matrix_sha256": "2" * 64,
                    "input_metadata_sha256": "3" * 64,
                    "biological_unit_hashes": ["h_b", "h_a", "h_b", ""],
                    "biological_unit_count": 2,
                }

            executor = RuntimeExecutor(
                workspace=ws,
                ledger=daemon.ledger,
                dag=daemon.dag,
                policy=daemon.policy,
                tier1_handlers={"bulk_de": _prov_handler},
            )

            # Valid non-symlink artifact resolves cleanly
            assert executor._resolve_workspace_artifact_src("data/secret.csv", "a_ok") == secret_csv

            # All 3 audit traversal vectors + direct symlinks + managed state MUST fail closed
            forbidden_paths = (
                "data/nonexistent/../int_sym/secret.csv",
                "data/nonexistent/../int_sym_file",
                "data/nonexistent/../pol_sym",
                "data/nonexistent/../db_sym",
                "data/int_sym/secret.csv",
                "data/int_sym_file",
                ".devharness-policy.json",
                ".devharness-daemon/devharness.sqlite3",
                ".devharness-trust/trust.json",
            )
            for bad_rel in forbidden_paths:
                with pytest.raises(PermissionError):
                    executor._resolve_workspace_artifact_src(bad_rel, "aid_bad")

            # P2: staging data_dir MUST have 0o755 permissions even under umask 0o077
            daemon.ledger.register_artifact(
                artifact_id="a_valid",
                session_id="s1",
                relative_path="data/secret.csv",
                sha256=sha256_file(secret_csv),
                fmt="csv",
                measurement_class="raw_integer_counts",
                count_1_verified=True,
                tainted_noncount=False,
                privacy_class="public",
                source_lane="intake",
                metadata={},
            )
            stage_root = Path(tmpdir).resolve() / "stage_umask"
            stage_root.mkdir(mode=0o700, parents=True, exist_ok=True)
            old_umask = os.umask(0o077)
            try:
                staged = executor._stage_oci_inputs(stage_root, "s1", ("a_valid",))
            finally:
                os.umask(old_umask)
            assert staged == ["a_valid.csv"]
            assert ((stage_root / "data").stat().st_mode & 0o777) == 0o755
            assert ((stage_root / "data" / "a_valid.csv").stat().st_mode & 0o777) == 0o444

            # Cross-worker P0-1 & P1-1 receipt & event persistence checks
            res = executor.execute_tier1(
                ExecutionRequest(
                    session_id="s1",
                    branch_id="s1:main",
                    execution_lane="tier1_curated",
                    kernel_id="bulk_de",
                    purpose="exploratory",
                )
            )
            assert res.status == "completed"
            with daemon.ledger.transaction() as conn:
                rrow = conn.execute(
                    "SELECT receipt_json, receipt_sha256, plan_sha256 FROM runs WHERE run_id = ?",
                    (res.run_id,),
                ).fetchone()
                assert rrow is not None
                rec = parse_strict_json(str(rrow["receipt_json"]))
                assert isinstance(rec, dict)
                assert rec["input_matrix_sha256"] == "2" * 64
                assert rec["input_metadata_sha256"] == "3" * 64
                assert rec["biological_unit_hashes"] == ["h_a", "h_b"]
                assert sha256_json(rec) == str(rrow["receipt_sha256"])

                auto_ev = conn.execute(
                    "SELECT payload_json FROM events WHERE kind = 'plan_auto_recorded'"
                ).fetchone()
                assert auto_ev is not None
                auto_pl = parse_strict_json(str(auto_ev["payload_json"]))
                assert isinstance(auto_pl, dict)
                assert auto_pl["plan_id"] == res.plan_id
                assert auto_pl["plan_sha256"] == str(rrow["plan_sha256"])
                assert auto_pl["purpose"] == "exploratory"
                assert auto_pl["calibration_status"] == res.calibration_status

                run_ev = conn.execute(
                    "SELECT payload_json FROM events WHERE kind = 'run_completed'"
                ).fetchone()
                assert run_ev is not None
                run_pl = parse_strict_json(str(run_ev["payload_json"]))
                assert isinstance(run_pl, dict)
                assert run_pl["plan_sha256"] == str(rrow["plan_sha256"])
                assert run_pl["evidence_tier"] == "L1"

            # freeze_plan also binds aim_id, purpose, calibration_status in plan_frozen event
            propose_aim(
                daemon.ledger,
                session_id="s1",
                aim_id="a_freeze",
                kind="bulk_de",
                question="Q",
                estimand="log2FC",
                claim_type="differential_expression",
                definition={},
            )
            frozen = executor.freeze_plan(
                ExecutionRequest(
                    session_id="s1",
                    branch_id="s1:main",
                    aim_id="a_freeze",
                    execution_lane="tier1_curated",
                    kernel_id="bulk_de",
                    purpose="confirmatory",
                    design_regime="two_arm_independent_counts",
                )
            )
            with daemon.ledger.transaction() as conn:
                f_ev = conn.execute(
                    "SELECT payload_json FROM events WHERE kind = 'plan_frozen'"
                ).fetchone()
                assert f_ev is not None
                f_pl = parse_strict_json(str(f_ev["payload_json"]))
                assert isinstance(f_pl, dict)
                assert f_pl["plan_id"] == frozen["plan_id"]
                assert f_pl["aim_id"] == "a_freeze"
                assert f_pl["purpose"] == "confirmatory"
                assert (
                    f_pl["calibration_status"] == frozen["calibration_status"] == "uncalibrated_L1"
                )
        finally:
            daemon.close()


def test_p1_7_supervisor_queued_cancel_and_cancel_finish_race_sse() -> None:
    def _mk_result(run_id: str) -> ExecutionResult:
        return ExecutionResult(
            run_id=run_id,
            plan_id="plan-1",
            execution_lane="tier1_curated",
            status="completed",
            calibration_status="uncalibrated_L1",
            evidence_tier="L1",
            execution_receipt_sha256="a" * 64,
            dag_node_sha256="b" * 64,
            payload={},
        )

    req = ExecutionRequest(
        session_id="s1",
        branch_id="s1:main",
        execution_lane="tier1_curated",
        kernel_id="bulk_de",
        purpose="exploratory",
    )

    # Race 1: cancelling a queued job under max_workers=1 MUST NOT raise CancelledError in _on_done
    sup = JobSupervisor(MagicMock(), max_workers=1)
    q = sup.subscribe()
    cf_logger = logging.getLogger("concurrent.futures")
    cf_records: list[logging.LogRecord] = []

    class _CaptureHandler(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            cf_records.append(record)

    capture_handler = _CaptureHandler()
    cf_logger.addHandler(capture_handler)
    try:
        j1_started = threading.Event()
        j1_release = threading.Event()

        def _block_runner(_r: ExecutionRequest) -> ExecutionResult:
            j1_started.set()
            j1_release.wait(timeout=3.0)
            return _mk_result("run-j1")

        j1 = sup.submit(req, custom_runner=_block_runner)
        assert j1_started.wait(timeout=2.0)
        j2 = sup.submit(req, custom_runner=lambda _r: _mk_result("run-j2"))
        assert j2.status == "queued"

        j2_cancelled = sup.cancel(j2.job_id)
        assert j2_cancelled.status == "cancelled"
        j1_release.set()
        sup.shutdown(wait=True)

        assert not any(r.levelno >= logging.ERROR for r in cf_records)
        evts_j2 = []
        while not q.empty():
            ev = q.get_nowait()
            if ev.job_id == j2.job_id:
                evts_j2.append((ev.status, ev.step))
        terminal_j2 = [
            e for e in evts_j2 if e[0] in {"completed", "failed", "abstained", "cancelled"}
        ]
        assert terminal_j2 == [("cancelled", "cancelled")]
        assert sup.status(j1.job_id).status == "completed"
    finally:
        cf_logger.removeHandler(capture_handler)
        sup.unsubscribe(q)
        sup.shutdown(wait=True)

    # Race 2: worker finishes while cancel() is outside self._lock in _kill_container_safe ->
    # MUST emit EXACTLY ONE terminal SSE event ("cancelled"), never zero and never duplicate
    sup_race = JobSupervisor(MagicMock(), max_workers=1)
    q_race = sup_race.subscribe()
    try:
        running_evt = threading.Event()
        release_worker_evt = threading.Event()
        job_id_box: list[str] = []

        def _race_runner(_r: ExecutionRequest) -> ExecutionResult:
            running_evt.set()
            release_worker_evt.wait(timeout=3.0)
            return _mk_result("run-race")

        j_race = sup_race.submit(req, custom_runner=_race_runner)
        job_id_box.append(j_race.job_id)
        assert running_evt.wait(timeout=2.0)
        sup_race.register_container(j_race.job_id, "cid-race", "/usr/bin/docker")
        slot = sup_race._jobs[j_race.job_id]

        def _kill_hook(_binary: str, _cid: str) -> None:
            release_worker_evt.set()
            assert slot.done_event.wait(timeout=2.0)

        with patch.object(sup_race, "_kill_container_safe", side_effect=_kill_hook):
            res_cancel = sup_race.cancel(j_race.job_id)
        sup_race.shutdown(wait=True)

        assert res_cancel.status == "cancelled"
        assert sup_race.status(j_race.job_id).status == "cancelled"
        race_events = []
        while not q_race.empty():
            ev = q_race.get_nowait()
            if ev.job_id == j_race.job_id:
                race_events.append((ev.status, ev.step))
        terminal_race = [
            e for e in race_events if e[0] in {"completed", "failed", "abstained", "cancelled"}
        ]
        assert terminal_race == [("cancelled", "cancelled")]
    finally:
        sup_race.unsubscribe(q_race)
        sup_race.shutdown(wait=True)


def test_p2_daemon_close_releases_flock_on_unexpected_oserror() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_daemon_close_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        cfg = DaemonStartupConfig(mode="mcp_public", session_secret="z" * 32)
        daemon = WorkspaceDaemon(workspace=ws, mode="mcp_public", startup_config=cfg)
        with patch(
            "devharness.runtime.daemon.state_directory",
            side_effect=OSError("simulated EIO"),
        ):
            with pytest.raises(OSError, match="simulated EIO"):
                daemon.close()
        assert daemon._lock_fd is None

        # Lock MUST have been released cleanly so a new daemon starts immediately
        daemon2 = WorkspaceDaemon(workspace=ws, mode="mcp_public", startup_config=cfg)
        daemon2.close()


def test_p1_b_seccomp_profile_tightening() -> None:
    base_profile = json.loads(DEFAULT_SECCOMP_PROFILE.read_text(encoding="utf-8"))

    with tempfile.TemporaryDirectory(prefix="dh_p1b_prof_") as tmpdir:
        tp = Path(tmpdir).resolve()

        # Tightened verify_seccomp_profile: setns/init_module/kexec_file_load/pivot_root
        for dangerous in ("setns", "init_module", "kexec_file_load", "pivot_root"):
            prof = json.loads(json.dumps(base_profile))
            for rule in prof["syscalls"]:
                if rule.get("action") == "SCMP_ACT_ERRNO" and dangerous in rule.get("names", []):
                    rule["names"] = [n for n in rule["names"] if n != dangerous]
                if rule.get("action") == "SCMP_ACT_ALLOW" and "read" in rule.get("names", []):
                    rule["names"].append(dangerous)
            p_bad = tp / f"allow_{dangerous}.json"
            p_bad.write_text(json.dumps(prof), encoding="utf-8")
            with pytest.raises(OciIsolationError):
                verify_seccomp_profile(p_bad)

        # Conditional includes/excludes on mandatory deny rules MUST fail closed
        for cond_key, cond_val in (
            ("includes", {"minKernel": "99.99"}),
            ("excludes", {"arches": ["SCMP_ARCH_X86_64"]}),
        ):
            prof_cond = json.loads(json.dumps(base_profile))
            prof_cond["syscalls"][0][cond_key] = cond_val
            p_cond = tp / f"cond_{cond_key}.json"
            p_cond.write_text(json.dumps(prof_cond), encoding="utf-8")
            with pytest.raises(OciIsolationError, match=cond_key):
                verify_seccomp_profile(p_cond)

        # Negative and > uint64 clone masks MUST fail closed
        for label, bad_mask in (
            ("neg", -1),
            ("overflow_u64", (1 << 64) | 0x7E020000),
        ):
            prof_mask = json.loads(json.dumps(base_profile))
            for rule in prof_mask["syscalls"]:
                if "clone" in rule.get("names", []):
                    rule["args"] = [
                        {
                            "index": 0,
                            "value": bad_mask,
                            "valueTwo": 0,
                            "op": "SCMP_CMP_MASKED_EQ",
                        }
                    ]
            p_mask = tp / f"bad_mask_{label}.json"
            p_mask.write_text(json.dumps(prof_mask), encoding="utf-8")
            with pytest.raises(OciIsolationError, match="clone"):
                verify_seccomp_profile(p_mask)


def test_p1_b_oci_engine_run_seccomp_attacks() -> None:
    base_profile = json.loads(DEFAULT_SECCOMP_PROFILE.read_text(encoding="utf-8"))

    with tempfile.TemporaryDirectory(prefix="dh_p1b_run_") as tmpdir:
        tp = Path(tmpdir).resolve()

        # End-to-end OciEngine.run() MUST reject all 3 P1-B seccomp attacks BEFORE start
        weak_prof = json.loads(json.dumps(base_profile))
        for rule in weak_prof["syscalls"]:
            if rule.get("action") == "SCMP_ACT_ERRNO":
                rule["names"] = [
                    n for n in rule.get("names", []) if n not in {"setns", "init_module"}
                ]
            if rule.get("action") == "SCMP_ACT_ALLOW" and "read" in rule.get("names", []):
                rule["names"].extend(["setns", "init_module"])
        weak_path = tp / "weak_substituted.json"
        weak_path.write_text(json.dumps(weak_prof), encoding="utf-8")

        alt_valid_path = tp / "alt_copy.json"
        alt_valid_path.write_text(
            DEFAULT_SECCOMP_PROFILE.read_text(encoding="utf-8"), encoding="utf-8"
        )

        engine = OciEngine(engine="docker", binary="/usr/bin/docker")
        attack_opts = (
            "seccomp=/nonexistent/evil.json",
            "seccomp=unconfined.json",
            f"seccomp={weak_path}",
            f"seccomp={alt_valid_path}",
        )
        for seccomp_opt in attack_opts:
            calls: list[list[str]] = []
            inspect_payload = [
                {
                    "Config": {"User": "65534:65534"},
                    "HostConfig": {
                        "NetworkMode": "none",
                        "ReadonlyRootfs": True,
                        "Privileged": False,
                        "Memory": 2147483648,
                        "PidsLimit": 256,
                        "NanoCpus": 2_000_000_000,
                        "CapDrop": ["ALL"],
                        "SecurityOpt": ["no-new-privileges:true", seccomp_opt],
                        "Tmpfs": {
                            "/outputs": "rw,noexec,nosuid,nodev,size=128m",
                            "/tmp": "rw,noexec,nosuid,nodev,size=64m",
                        },
                    },
                    "Mounts": [],
                    "NetworkSettings": {"Networks": {}},
                }
            ]

            def _fake_run(
                cmd: list[str],
                _payload: list[dict[str, object]] = inspect_payload,
                _calls: list[list[str]] = calls,
                **_kwargs: object,
            ) -> subprocess.CompletedProcess[str]:
                _calls.append(cmd)
                if cmd[1] == "create":
                    return subprocess.CompletedProcess(cmd, 0, stdout="cid-sec\n", stderr="")
                if cmd[1] == "inspect":
                    return subprocess.CompletedProcess(
                        cmd, 0, stdout=json.dumps(_payload), stderr=""
                    )
                if cmd[1] == "rm":
                    return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")
                raise AssertionError(f"Container started despite seccomp bypass: {cmd}")

            with patch("devharness.runtime.oci.subprocess.run", side_effect=_fake_run):
                with pytest.raises(OciIsolationError):
                    engine.run(
                        OciExecutionSpec(
                            image_ref="ghcr.io/vajraaaang/devharness-python-science@sha256:"
                            + ("a" * 64),
                            command=("python3", "-c", "print(1)"),
                            output_quota_mb=128,
                        )
                    )
            assert [c[1] for c in calls] == ["create", "inspect", "rm"], seccomp_opt


def test_p1_c_all_13_oci_inspect_bypasses_and_command_bounds() -> None:
    good_inspect = [
        {
            "Config": {"User": "65534:65534"},
            "HostConfig": {
                "NetworkMode": "none",
                "ReadonlyRootfs": True,
                "Privileged": False,
                "Memory": 2147483648,
                "PidsLimit": 256,
                "NanoCpus": 2_000_000_000,
                "CapDrop": ["ALL"],
                "SecurityOpt": [
                    "no-new-privileges:true",
                    f"seccomp={DEFAULT_SECCOMP_PROFILE}",
                ],
                "Tmpfs": {
                    "/outputs": "rw,noexec,nosuid,nodev,size=256m",
                    "/tmp": "rw,noexec,nosuid,nodev,size=64m",
                },
                "MaskedPaths": None,
                "UsernsMode": "",
            },
            "Mounts": [{"Destination": "/inputs", "RW": False}],
            "NetworkSettings": {"Networks": {"none": {}}},
        }
    ]
    verify_container_inspect_payload(
        good_inspect,
        container_id="cid-good",
        expected_quota_mb=256,
        expected_seccomp_path=DEFAULT_SECCOMP_PROFILE,
    )

    # Valid HostConfig.Mounts tmpfs within caps and bare no-new-privileges still pass
    valid_extra = json.loads(json.dumps(good_inspect))
    valid_extra[0]["HostConfig"]["SecurityOpt"] = [
        "no-new-privileges",
        f"seccomp={DEFAULT_SECCOMP_PROFILE}",
    ]
    valid_extra[0]["HostConfig"]["MaskedPaths"] = ["/proc/kcore", "/proc/keys"]
    valid_extra[0]["HostConfig"]["UsernsMode"] = "private"
    valid_extra[0]["HostConfig"]["Mounts"] = [
        {
            "Type": "tmpfs",
            "Target": "/outputs",
            "TmpfsOptions": {
                "SizeBytes": 256 * 1024 * 1024,
                "Options": [["noexec"], ["nosuid"], ["nodev"]],
            },
        },
        {
            "Type": "tmpfs",
            "Target": "/tmp",
            "TmpfsOptions": {
                "SizeBytes": 64 * 1024 * 1024,
                "Options": [["noexec"], ["nosuid"], ["nodev"]],
            },
        },
    ]
    verify_container_inspect_payload(
        valid_extra,
        container_id="cid-valid-extra",
        expected_quota_mb=256,
        expected_seccomp_path=DEFAULT_SECCOMP_PROFILE,
    )

    # All 13 P1-C inspect bypasses + bonus hardening edge cases
    p1c_cases: list[tuple[str, str, str, object]] = [
        # 1-2) nr_blocks=0 on /outputs and /tmp
        (
            "nr_blocks_outputs",
            "HostConfig",
            "Tmpfs",
            {
                "/outputs": "rw,noexec,nosuid,nodev,size=256m,nr_blocks=0",
                "/tmp": "rw,noexec,nosuid,nodev,size=64m",
            },
        ),
        (
            "nr_blocks_tmp",
            "HostConfig",
            "Tmpfs",
            {
                "/outputs": "rw,noexec,nosuid,nodev,size=256m",
                "/tmp": "rw,noexec,nosuid,nodev,size=64m,nr_blocks=0",
            },
        ),
        # 3) HostConfig.Mounts tmpfs SizeBytes=0 / missing TmpfsOptions / over cap
        (
            "host_mounts_tmpfs_size0",
            "HostConfig",
            "Mounts",
            [{"Type": "tmpfs", "Target": "/outputs", "TmpfsOptions": {"SizeBytes": 0}}],
        ),
        (
            "host_mounts_tmpfs_missing_opts",
            "HostConfig",
            "Mounts",
            [{"Type": "tmpfs", "Target": "/tmp"}],
        ),
        (
            "host_mounts_tmpfs_tmp_over_cap",
            "HostConfig",
            "Mounts",
            [{"Type": "tmpfs", "Target": "/tmp", "TmpfsOptions": {"SizeBytes": 65 * 1024 * 1024}}],
        ),
        (
            "host_mounts_tmpfs_outputs_over_cap",
            "HostConfig",
            "Mounts",
            [
                {
                    "Type": "tmpfs",
                    "Target": "/outputs",
                    "TmpfsOptions": {"SizeBytes": 513 * 1024 * 1024},
                }
            ],
        ),
        # 4-6) SecurityOpt: systempaths=unconfined, apparmor=unconfined, label=disable, empty nnp:
        (
            "systempaths_unconfined",
            "HostConfig",
            "SecurityOpt",
            [
                "no-new-privileges:true",
                f"seccomp={DEFAULT_SECCOMP_PROFILE}",
                "systempaths=unconfined",
            ],
        ),
        (
            "apparmor_unconfined",
            "HostConfig",
            "SecurityOpt",
            [
                "no-new-privileges:true",
                f"seccomp={DEFAULT_SECCOMP_PROFILE}",
                "apparmor=unconfined",
            ],
        ),
        (
            "label_disable",
            "HostConfig",
            "SecurityOpt",
            [
                "no-new-privileges:true",
                f"seccomp={DEFAULT_SECCOMP_PROFILE}",
                "label=disable",
            ],
        ),
        (
            "any_unconfined",
            "HostConfig",
            "SecurityOpt",
            [
                "no-new-privileges:true",
                f"seccomp={DEFAULT_SECCOMP_PROFILE}",
                "custom-lsm=unconfined",
            ],
        ),
        (
            "empty_nnp_colon",
            "HostConfig",
            "SecurityOpt",
            ["no-new-privileges:", f"seccomp={DEFAULT_SECCOMP_PROFILE}"],
        ),
        (
            "empty_nnp_eq",
            "HostConfig",
            "SecurityOpt",
            ["no-new-privileges=", f"seccomp={DEFAULT_SECCOMP_PROFILE}"],
        ),
        # 7-11) DeviceCgroupRules, GroupAdd, UsernsMode=host, VolumesFrom, MaskedPaths=[]
        ("device_cgroup_rules", "HostConfig", "DeviceCgroupRules", ["a *:* rwm"]),
        ("group_add", "HostConfig", "GroupAdd", ["0"]),
        ("userns_host", "HostConfig", "UsernsMode", "host"),
        ("volumes_from", "HostConfig", "VolumesFrom", ["other"]),
        ("masked_paths_empty", "HostConfig", "MaskedPaths", []),
        ("readonly_paths_empty", "HostConfig", "ReadonlyPaths", []),
        # 12-13) Malformed NetworkSettings / Networks
        ("network_settings_str", "NetworkSettings", "__replace__", "bad"),
        ("networks_list", "NetworkSettings", "Networks", ["bridge"]),
        # P2-B: 4-part HostConfig.Binds "/etc:/mnt:rw:ro"
        ("binds_4_part", "HostConfig", "Binds", ["/etc:/mnt:rw:ro"]),
    ]
    for label, section, key, bad_val in p1c_cases:
        mutated = json.loads(json.dumps(good_inspect))
        if key == "__replace__":
            mutated[0][section] = bad_val
        else:
            mutated[0][section][key] = bad_val
        with pytest.raises(OciIsolationError):
            verify_container_inspect_payload(
                mutated,
                container_id=f"cid-{label}",
                expected_quota_mb=256,
                expected_seccomp_path=DEFAULT_SECCOMP_PROFILE,
            )

    # P2-B: build_create_command rejects non-positive memory_mb, pids_limit, cpus
    digest_ref = "ghcr.io/vajraaaang/devharness-python-science@sha256:" + ("a" * 64)
    for bad_spec in (
        OciExecutionSpec(image_ref=digest_ref, command=("python3", "-c", "1"), memory_mb=0),
        OciExecutionSpec(image_ref=digest_ref, command=("python3", "-c", "1"), pids_limit=-1),
        OciExecutionSpec(image_ref=digest_ref, command=("python3", "-c", "1"), cpus=0.0),
    ):
        with pytest.raises(OciIsolationError):
            build_create_command(
                engine="docker",
                binary="/usr/bin/docker",
                spec=bad_spec,
                container_name="dh-bad-limits",
                seccomp_path=DEFAULT_SECCOMP_PROFILE,
            )


def test_p0_1_executor_bulk_de_calibration_gate_and_duplicate_staging() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_p01_cal_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        cfg = DaemonStartupConfig(mode="mcp_public", session_secret="c" * 32)
        daemon = WorkspaceDaemon(workspace=ws, mode="mcp_public", startup_config=cfg)
        try:
            daemon.ledger.create_session(session_id="s1", title="Cal", workspace_mode="public_only")
            propose_aim(
                daemon.ledger,
                session_id="s1",
                aim_id="a1",
                kind="bulk_de",
                question="Q",
                estimand="log2FC",
                claim_type="differential_expression",
                definition={},
            )

            priv_a, pub_a = generate_ed25519_keypair()
            priv_r, pub_r = generate_ed25519_keypair()
            sa = TrustedSigner(
                key_id="op1", subject_id="alice", role="operator", public_key_pem=pub_a
            )
            sr = TrustedSigner(
                key_id="rev1", subject_id="bob", role="reviewer", public_key_pem=pub_r
            )
            trusted = {"op1": sa, "rev1": sr}

            init_trust_store(ws, [sa, sr])
            transition_aim(daemon.ledger, session_id="s1", aim_id="a1", target_state="E1")

            def _approve_plan(plan_id: str, plan_sha: str) -> None:
                for priv, signer in ((priv_a, sa), (priv_r, sr)):
                    app = sign_approval(
                        build_approval_payload(
                            plan_sha256=plan_sha,
                            plan_id=plan_id,
                            session_id="s1",
                            revision=_session_revision(daemon),
                            signer=signer,
                        ),
                        priv,
                    )
                    daemon.record_signed_approval(
                        session_id="s1",
                        plan_id=plan_id,
                        plan_sha256=plan_sha,
                        approval=app,
                        trusted_signers=trusted,
                    )

            mode_box: dict[str, object] = {
                "model": "negative_binomial_irls_lrt",
                "measurement_class": "raw_integer_counts",
                "count_1_verified": True,
                "input_matrix_values_sha256": "9" * 64,
            }

            calls: list[dict[str, object]] = []

            def _bulk_handler(**_kwargs: object) -> dict[str, object]:
                calls.append(dict(mode_box))
                return dict(mode_box)

            executor = RuntimeExecutor(
                workspace=ws,
                ledger=daemon.ledger,
                dag=daemon.dag,
                policy=daemon.policy,
                tier1_handlers={"bulk_de": _bulk_handler},
            )

            # 1) freeze_plan refuses calibrated_L2 for continuous_normalized & ambient_adjusted
            for non_raw in (
                "continuous_normalized",
                "ambient_adjusted_counts",
                "length_scaled_expected_counts",
            ):
                f_nonraw = executor.freeze_plan(
                    ExecutionRequest(
                        session_id="s1",
                        branch_id="s1:main",
                        aim_id="a1",
                        execution_lane="tier1_curated",
                        kernel_id="bulk_de",
                        purpose="confirmatory",
                        design_regime="two_arm_independent_counts",
                        parameters={"measurement_class": non_raw},
                    )
                )
                assert f_nonraw["calibration_status"] == "uncalibrated_L1", non_raw

            # The original abstentions and their exact reasons are preserved in
            # T04 test_historical_bulk_de_runtime_gates. Current authority is checked
            # before dispatch, including when the class is omitted.
            base = ExecutionRequest(
                session_id="s1",
                branch_id="s1:main",
                aim_id="a1",
                execution_lane="tier1_curated",
                kernel_id="bulk_de",
                purpose="confirmatory",
                design_regime="two_arm_independent_counts",
            )
            raw = base.model_copy(
                update={"parameters": {"measurement_class": "raw_integer_counts"}}
            )
            for unacknowledged in (base, raw):
                frozen = executor.freeze_plan(unacknowledged)
                assert frozen["calibration_status"] == "uncalibrated_L1"
                request = unacknowledged.model_copy(update={"plan_id": frozen["plan_id"]})
                with pytest.raises(PermissionError, match="acknowledged"):
                    _approve_plan(str(frozen["plan_id"]), str(frozen["plan_sha256"]))
                with pytest.raises(PermissionError, match="acknowledged"):
                    executor.execute_tier1(request)
                with pytest.raises(PermissionError, match="operator_acknowledged_l1"):
                    executor.execute_tier1(
                        request.model_copy(update={"operator_acknowledged_l1": True})
                    )
                assert calls == []
                with daemon.ledger.transaction() as conn:
                    assert conn.execute("SELECT COUNT(*) FROM approvals").fetchone()[0] == 0
                    assert conn.execute("SELECT COUNT(*) FROM runs").fetchone()[0] == 0

            mode_box.clear()
            mode_box.update(
                {
                    "model": "gaussian_ols",
                    "measurement_class": "continuous_normalized",
                    "count_1_verified": False,
                }
            )
            # A separately frozen & dual-approved operator_acknowledged_l1=True plan caps at L1
            f_ack = executor.freeze_plan(
                ExecutionRequest(
                    session_id="s1",
                    branch_id="s1:main",
                    aim_id="a1",
                    execution_lane="tier1_curated",
                    kernel_id="bulk_de",
                    purpose="confirmatory",
                    design_regime="two_arm_independent_counts",
                    operator_acknowledged_l1=True,
                    parameters={},
                )
            )
            _approve_plan(str(f_ack["plan_id"]), str(f_ack["plan_sha256"]))
            transition_aim(
                daemon.ledger,
                session_id="s1",
                aim_id="a1",
                target_state="E5",
                plan_id=str(f_ack["plan_id"]),
            )
            ack_ols = executor.execute_tier1(
                ExecutionRequest(
                    session_id="s1",
                    branch_id="s1:main",
                    aim_id="a1",
                    plan_id=str(f_ack["plan_id"]),
                    execution_lane="tier1_curated",
                    kernel_id="bulk_de",
                    purpose="confirmatory",
                    design_regime="two_arm_independent_counts",
                    operator_acknowledged_l1=True,
                )
            )
            assert ack_ols.status == "completed"
            assert ack_ols.calibration_status == "operator_acknowledged_L1"
            assert ack_ols.evidence_tier == "L1"

            assert calls == [mode_box]
            # Preserve the model/measurement checks as pure diagnostics even when
            # the unacknowledged request can no longer reach the handler.
            from devharness.runtime.executor import _is_bulk_de_uncalibrated_execution

            assert _is_bulk_de_uncalibrated_execution(
                kernel_id="bulk_de", exec_params={}, payload=dict(mode_box)
            )
            for bad_payload in (
                {
                    "model": "negative_binomial_irls_lrt",
                    "measurement_class": "ambient_adjusted_counts",
                    "count_1_verified": True,
                },
                {
                    "model": "negative_binomial_irls_lrt",
                    "measurement_class": "raw_integer_counts",
                    "count_1_verified": False,
                },
            ):
                mode_box.clear()
                mode_box.update(bad_payload)
                assert _is_bulk_de_uncalibrated_execution(
                    kernel_id="bulk_de", exec_params={}, payload=dict(mode_box)
                )
                with pytest.raises(PermissionError, match="acknowledged"):
                    executor.execute_tier1(base.model_copy(update={"plan_id": f_ack["plan_id"]}))
                assert len(calls) == 1

            # 5) Exploratory OLS completes cleanly but is downgraded to uncalibrated_L1 / L1
            mode_box.clear()
            mode_box.update(
                {
                    "model": "gaussian_ols",
                    "measurement_class": "continuous_normalized",
                    "count_1_verified": False,
                }
            )
            exp_ols = executor.execute_tier1(
                ExecutionRequest(
                    session_id="s1",
                    branch_id="s1:main",
                    execution_lane="tier1_curated",
                    kernel_id="bulk_de",
                    purpose="exploratory",
                    design_regime="two_arm_independent_counts",
                    parameters={"measurement_class": "continuous_normalized"},
                )
            )
            assert exp_ols.status == "completed"
            assert exp_ols.calibration_status == "uncalibrated_L1"
            assert exp_ols.evidence_tier == "L1"

            # Legitimate raw NB-IRLS retains its measurement receipt at acknowledged L1.
            mode_box.clear()
            mode_box.update(
                {
                    "model": "negative_binomial_irls_lrt",
                    "measurement_class": "raw_integer_counts",
                    "count_1_verified": True,
                    "input_matrix_values_sha256": "8" * 64,
                }
            )
            assert not _is_bulk_de_uncalibrated_execution(
                kernel_id="bulk_de", exec_params=raw.parameters, payload=dict(mode_box)
            )
            propose_aim(
                daemon.ledger,
                session_id="s1",
                aim_id="raw",
                kind="bulk_de",
                question="Q",
                estimand="log2FC",
                claim_type="differential_expression",
                definition={},
            )
            transition_aim(daemon.ledger, session_id="s1", aim_id="raw", target_state="E1")
            raw_ack = raw.model_copy(update={"aim_id": "raw", "operator_acknowledged_l1": True})
            f_raw = executor.freeze_plan(raw_ack)
            assert f_raw["calibration_status"] == "operator_acknowledged_L1"
            _approve_plan(str(f_raw["plan_id"]), str(f_raw["plan_sha256"]))
            transition_aim(
                daemon.ledger,
                session_id="s1",
                aim_id="raw",
                target_state="E5",
                plan_id=str(f_raw["plan_id"]),
            )
            ok_nb = executor.execute_tier1(raw_ack.model_copy(update={"plan_id": f_raw["plan_id"]}))
            assert len(calls) == 3 and calls[-1] == mode_box
            assert ok_nb.status == "completed"
            assert ok_nb.calibration_status == "operator_acknowledged_L1"
            assert ok_nb.evidence_tier == "L1"
            with daemon.ledger.transaction() as conn:
                rrow = conn.execute(
                    "SELECT receipt_json FROM runs WHERE run_id = ?", (ok_nb.run_id,)
                ).fetchone()
                assert rrow is not None
                rec = parse_strict_json(str(rrow["receipt_json"]))
                assert isinstance(rec, dict)
                assert rec["model"] == "negative_binomial_irls_lrt"
                assert rec["measurement_class"] == "raw_integer_counts"
                assert rec["count_1_verified"] is True
                assert rec["input_matrix_values_sha256"] == "8" * 64

            # 7) P2-C: _stage_oci_inputs deduplicates duplicate input_artifact_ids cleanly
            (ws / "data").mkdir(parents=True, exist_ok=True)
            csv_p = ws / "data" / "dup_test.csv"
            csv_p.write_text("gene,s1\nTP53,10\n", encoding="utf-8")
            daemon.ledger.register_artifact(
                artifact_id="a_dup",
                session_id="s1",
                relative_path="data/dup_test.csv",
                sha256=sha256_file(csv_p),
                fmt="csv",
                measurement_class="raw_integer_counts",
                count_1_verified=True,
                tainted_noncount=False,
                privacy_class="public",
                source_lane="intake",
                metadata={},
            )
            stage_dir = Path(tmpdir).resolve() / "stage_dup"
            stage_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            staged = executor._stage_oci_inputs(stage_dir, "s1", ("a_dup", "a_dup"))
            assert staged == ["a_dup.csv"]
        finally:
            daemon.close()


def _mk_supervisor_result(run_id: str) -> ExecutionResult:
    return ExecutionResult(
        run_id=run_id,
        plan_id="plan-p2a",
        execution_lane="tier1_curated",
        status="completed",
        calibration_status="uncalibrated_L1",
        evidence_tier="L1",
        execution_receipt_sha256="a" * 64,
        dag_node_sha256="b" * 64,
        payload={},
    )


def test_p2_a_supervisor_sse_deterministic_barriers_never_emit_running_after_cancelled() -> None:
    req = ExecutionRequest(
        session_id="s1",
        branch_id="s1:main",
        execution_lane="tier1_curated",
        kernel_id="bulk_de",
        purpose="exploratory",
    )

    # Barrier 1: cancel() races while worker emits "running" under self._lock ->
    # cancel() serializes after "running" so SSE order is queued -> running -> cancelled
    sup1 = JobSupervisor(MagicMock(), max_workers=1)
    q1 = sup1.subscribe()
    try:
        orig_emit_locked = sup1._emit_locked
        running_entered = threading.Event()
        cancel_ready = threading.Event()
        runner_release = threading.Event()
        cancel_err: list[BaseException] = []

        def _hook_emit_locked(
            *,
            job_id: str,
            session_id: str,
            status: str,
            step: str,
            receipt_sha256: str | None = None,
        ) -> None:
            if status == "running":
                running_entered.set()
                cancel_ready.wait(timeout=2.0)
                time.sleep(0.03)
            orig_emit_locked(
                job_id=job_id,
                session_id=session_id,
                status=status,  # type: ignore[arg-type]
                step=step,
                receipt_sha256=receipt_sha256,
            )

        def _slow_runner(_r: ExecutionRequest) -> ExecutionResult:
            runner_release.wait(timeout=2.0)
            return _mk_supervisor_result("run-b1")

        with patch.object(sup1, "_emit_locked", side_effect=_hook_emit_locked):
            job1 = sup1.submit(req, custom_runner=_slow_runner)

            def _do_cancel() -> None:
                try:
                    assert running_entered.wait(timeout=2.0)
                    cancel_ready.set()
                    sup1.cancel(job1.job_id)
                except BaseException as exc:  # pragma: no cover - surfaced below
                    cancel_err.append(exc)

            t_cancel = threading.Thread(target=_do_cancel)
            t_cancel.start()
            t_cancel.join(timeout=3.0)
            assert not t_cancel.is_alive()
            assert not cancel_err
            runner_release.set()
            sup1.shutdown(wait=True)

        evts1 = []
        while not q1.empty():
            ev = q1.get_nowait()
            if ev.job_id == job1.job_id:
                evts1.append(ev.status)
        assert evts1 == ["queued", "running", "cancelled"]
        assert sup1.status(job1.job_id).status == "cancelled"
    finally:
        sup1.unsubscribe(q1)
        sup1.shutdown(wait=True)

    # Barrier 2: cancel() completes after worker enters _run_slot_worker but before _begin_slot
    # acquires self._lock -> worker must NEVER emit "running" or a duplicate "cancelled"
    sup2 = JobSupervisor(MagicMock(), max_workers=1)
    q2 = sup2.subscribe()
    try:
        orig_begin_slot = sup2._begin_slot
        worker_entered = threading.Event()
        cancel_finished = threading.Event()

        def _hook_begin_slot(slot: object, kernel_id: str) -> None:
            worker_entered.set()
            assert cancel_finished.wait(timeout=2.0)
            orig_begin_slot(slot, kernel_id)  # type: ignore[arg-type]

        with patch.object(sup2, "_begin_slot", side_effect=_hook_begin_slot):
            job2 = sup2.submit(req, custom_runner=lambda _r: _mk_supervisor_result("run-b2"))
            assert worker_entered.wait(timeout=2.0)
            cancelled2 = sup2.cancel(job2.job_id)
            assert cancelled2.status == "cancelled"
            cancel_finished.set()
            sup2.shutdown(wait=True)

        evts2 = []
        while not q2.empty():
            ev = q2.get_nowait()
            if ev.job_id == job2.job_id:
                evts2.append(ev.status)
        assert evts2 == ["queued", "cancelled"]
        assert sup2.status(job2.job_id).status == "cancelled"
    finally:
        sup2.unsubscribe(q2)
        sup2.shutdown(wait=True)


def test_p2_a_supervisor_100_round_cancel_vs_start_stress() -> None:
    req = ExecutionRequest(
        session_id="s1",
        branch_id="s1:main",
        execution_lane="tier1_curated",
        kernel_id="bulk_de",
        purpose="exploratory",
    )
    terminal_states = {"completed", "failed", "abstained", "cancelled"}
    valid_sequences = (
        ["queued", "cancelled"],
        ["queued", "running", "cancelled"],
        ["queued", "running", "completed"],
    )
    sup = JobSupervisor(MagicMock(), max_workers=2)
    q = sup.subscribe()
    out_of_order = 0
    terminal_count_errors = 0
    try:
        for idx in range(100):

            def _fast_runner(_r: ExecutionRequest, round_idx: int = idx) -> ExecutionResult:
                if round_idx % 2 == 1:
                    time.sleep(0.0005)
                return _mk_supervisor_result(f"run-stress-{round_idx}")

            job = sup.submit(req, custom_runner=_fast_runner)
            if idx % 2 == 0:
                sup.cancel(job.job_id)
            else:
                canceller = threading.Thread(target=sup.cancel, args=(job.job_id,))
                canceller.start()
                canceller.join(timeout=3.0)
                assert not canceller.is_alive()

            slot = sup._jobs[job.job_id]
            assert slot.done_event.wait(timeout=3.0)
            if slot.future is not None:
                concurrent.futures.wait([slot.future], timeout=3.0)

            statuses: list[str] = []
            while not q.empty():
                ev = q.get_nowait()
                if ev.job_id == job.job_id:
                    statuses.append(ev.status)

            terminals = [s for s in statuses if s in terminal_states]
            if len(terminals) != 1:
                terminal_count_errors += 1
            if (
                not statuses
                or statuses[-1] not in terminal_states
                or (
                    "cancelled" in statuses
                    and "running" in statuses[statuses.index("cancelled") + 1 :]
                )
            ):
                out_of_order += 1
            assert statuses in valid_sequences, f"round={idx} statuses={statuses}"
            assert sup.status(job.job_id).status == terminals[0]

        assert out_of_order == 0
        assert terminal_count_errors == 0
    finally:
        sup.unsubscribe(q)
        sup.shutdown(wait=True)


def _base_valid_inspect_payload(
    *,
    quota_mb: int = 256,
    user: str = "65534:65534",
    seccomp_opt: str | None = None,
) -> list[dict[str, object]]:
    return [
        {
            "Config": {"User": user},
            "HostConfig": {
                "NetworkMode": "none",
                "ReadonlyRootfs": True,
                "Privileged": False,
                "Memory": 2147483648,
                "PidsLimit": 256,
                "NanoCpus": 2_000_000_000,
                "CapDrop": ["ALL"],
                "SecurityOpt": [
                    "no-new-privileges:true",
                    seccomp_opt or f"seccomp={DEFAULT_SECCOMP_PROFILE}",
                ],
                "Tmpfs": {
                    "/outputs": f"rw,noexec,nosuid,nodev,size={quota_mb}m",
                    "/tmp": "rw,noexec,nosuid,nodev,size=64m",
                },
            },
            "Mounts": [{"Destination": "/inputs", "RW": False}],
        }
    ]


def test_stage2_p1_5_1_oci_tmpfs_options_and_destination_target_shadowing() -> None:
    # Positive control: matching Destination/Target + explicit noexec,nosuid,nodev passes
    ok_payload = _base_valid_inspect_payload()
    hc_ok = ok_payload[0]["HostConfig"]
    assert isinstance(hc_ok, dict)
    hc_ok["Mounts"] = [
        {
            "Type": "tmpfs",
            "Destination": "/outputs",
            "Target": "/outputs",
            "Options": ["rw", "noexec", "nosuid", "nodev"],
            "TmpfsOptions": {
                "SizeBytes": 256 * 1024 * 1024,
                "Options": [["noexec"], ["nosuid"], ["nodev"], ["mode", "1777"]],
            },
        }
    ]
    verify_container_inspect_payload(
        ok_payload,
        container_id="cid-tmpfs-ok",
        expected_quota_mb=256,
        expected_seccomp_path=DEFAULT_SECCOMP_PROFILE,
    )

    # All 5 P1 #5.1 bypass vectors MUST fail closed with OciIsolationError
    p1_5_1_cases: list[tuple[str, str, list[dict[str, object]]]] = [
        # 1) TmpfsOptions without Options key
        (
            "tmpfs_opts_no_options",
            "HostConfig",
            [
                {
                    "Type": "tmpfs",
                    "Target": "/outputs",
                    "TmpfsOptions": {"SizeBytes": 256 * 1024 * 1024},
                }
            ],
        ),
        # 2) TmpfsOptions with empty Options list
        (
            "tmpfs_opts_empty_options",
            "HostConfig",
            [
                {
                    "Type": "tmpfs",
                    "Target": "/outputs",
                    "TmpfsOptions": {"SizeBytes": 256 * 1024 * 1024, "Options": []},
                }
            ],
        ),
        # 3) TmpfsOptions.Options missing noexec,nosuid,nodev (only mode=1777)
        (
            "tmpfs_opts_only_mode",
            "HostConfig",
            [
                {
                    "Type": "tmpfs",
                    "Target": "/outputs",
                    "TmpfsOptions": {
                        "SizeBytes": 256 * 1024 * 1024,
                        "Options": [["mode", "1777"]],
                    },
                }
            ],
        ),
        # 4a) HostConfig.Mounts top-level Options=["rw","exec","suid","dev"] with valid TmpfsOptions
        (
            "host_top_level_exec_with_tmpfs_opts",
            "HostConfig",
            [
                {
                    "Type": "tmpfs",
                    "Target": "/outputs",
                    "Options": ["rw", "exec", "suid", "dev"],
                    "TmpfsOptions": {
                        "SizeBytes": 256 * 1024 * 1024,
                        "Options": [["noexec"], ["nosuid"], ["nodev"]],
                    },
                }
            ],
        ),
        # 4b) Top-level Mounts entry with exec/suid/dev Options alongside valid TmpfsOptions
        (
            "mounts_top_level_exec_with_tmpfs_opts",
            "Mounts",
            [
                {
                    "Type": "tmpfs",
                    "Destination": "/outputs",
                    "Options": ["rw", "exec", "suid", "dev"],
                    "TmpfsOptions": {
                        "SizeBytes": 256 * 1024 * 1024,
                        "Options": [["noexec"], ["nosuid"], ["nodev"]],
                    },
                }
            ],
        ),
        # 5a) Destination="/outputs" shadowing Target="/etc" on tmpfs mount
        (
            "dest_shadows_target_tmpfs",
            "HostConfig",
            [
                {
                    "Type": "tmpfs",
                    "Destination": "/outputs",
                    "Target": "/etc",
                    "TmpfsOptions": {
                        "SizeBytes": 256 * 1024 * 1024,
                        "Options": [["noexec"], ["nosuid"], ["nodev"]],
                    },
                }
            ],
        ),
        # 5b) Destination shadowing Target on bind mount
        (
            "dest_shadows_target_bind",
            "Mounts",
            [{"Type": "bind", "Destination": "/inputs", "Target": "/etc", "RW": False}],
        ),
    ]
    for label, section, bad_mounts in p1_5_1_cases:
        mutated = _base_valid_inspect_payload()
        if section == "HostConfig":
            hc = mutated[0]["HostConfig"]
            assert isinstance(hc, dict)
            hc["Mounts"] = bad_mounts
        else:
            mutated[0]["Mounts"] = bad_mounts
        with pytest.raises(OciIsolationError):
            verify_container_inspect_payload(
                mutated,
                container_id=f"cid-{label}",
                expected_quota_mb=256,
                expected_seccomp_path=DEFAULT_SECCOMP_PROFILE,
            )


def test_stage2_p2_2_oci_tar_mount_user_and_quota_edge_cases() -> None:
    digest_ref = "ghcr.io/vajraaaang/devharness-python-science@sha256:" + ("a" * 64)

    # (a) _write_harvested_tar: embedded NUL in PAX path raises OciIsolationError
    pax_body = b" path=foo\x00bar.txt\n"
    pax_len = len(pax_body) + len(str(len(pax_body)))
    if len(str(pax_len)) != len(str(len(pax_body))):
        pax_len = len(pax_body) + len(str(pax_len))
    pax_record = f"{pax_len}".encode("ascii") + pax_body
    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w:gz", format=tarfile.PAX_FORMAT) as tf:
        pax_info = tarfile.TarInfo("PaxHeaders.0/nul")
        pax_info.type = tarfile.XHDTYPE
        pax_info.size = len(pax_record)
        tf.addfile(pax_info, io.BytesIO(pax_record))
        file_info = tarfile.TarInfo("safe.txt")
        file_info.size = 2
        tf.addfile(file_info, io.BytesIO(b"ok"))
    with tempfile.TemporaryDirectory(prefix="dh_pax_nul_") as tmpdir:
        with pytest.raises(OciIsolationError):
            _write_harvested_tar(tar_buf.getvalue(), Path(tmpdir) / "out", max_bytes=1024 * 1024)

    # (b) build_create_command rejects comma, newline, CR, NUL, and empty input_dir
    for bad_in in ("/tmp/in,readonly=false", "/tmp/a\nb", "/tmp/a\rb", "/tmp/a\x00b", ""):
        with pytest.raises(OciIsolationError, match="input_dir"):
            build_create_command(
                engine="docker",
                binary="/usr/bin/docker",
                spec=OciExecutionSpec(
                    image_ref=digest_ref,
                    command=("python3", "-c", "1"),
                    input_dir=bad_in,
                ),
                container_name="dh-bad-in",
                seccomp_path=DEFAULT_SECCOMP_PROFILE,
            )

    # (d) expected_user without ':' rejects root/zero/mismatched UID/GID forms
    for good_u in ("65534", "65534:65534", "65534:1000"):
        verify_container_inspect_payload(
            _base_valid_inspect_payload(user=good_u),
            container_id="cid-u-ok",
            expected_quota_mb=256,
            expected_user="65534",
            expected_seccomp_path=DEFAULT_SECCOMP_PROFILE,
        )
    for bad_u in (
        "",
        "0",
        "root",
        "root:root",
        "root:65534",
        "65534:root",
        "0:65534",
        "65534:0",
        "00:65534",
        "65534:00",
        "1000:65534",
        "65534:",
        ":65534",
        "65534:65534:0",
    ):
        with pytest.raises(OciIsolationError, match="non-root"):
            verify_container_inspect_payload(
                _base_valid_inspect_payload(user=bad_u),
                container_id="cid-u-bad",
                expected_quota_mb=256,
                expected_user="65534",
                expected_seccomp_path=DEFAULT_SECCOMP_PROFILE,
            )

    # (e) Aligned output_quota_mb <= 512 cap in build_create_command & inspect
    cmd_512 = build_create_command(
        engine="docker",
        binary="/usr/bin/docker",
        spec=OciExecutionSpec(
            image_ref=digest_ref, command=("python3", "-c", "1"), output_quota_mb=512
        ),
        container_name="dh-q-512",
        seccomp_path=DEFAULT_SECCOMP_PROFILE,
    )
    assert "/outputs:rw,noexec,nosuid,nodev,size=512m" in " ".join(cmd_512)
    for over_quota in (513, 8192):
        with pytest.raises(OciIsolationError, match="512"):
            build_create_command(
                engine="docker",
                binary="/usr/bin/docker",
                spec=OciExecutionSpec(
                    image_ref=digest_ref,
                    command=("python3", "-c", "1"),
                    output_quota_mb=over_quota,
                ),
                container_name="dh-q-over",
                seccomp_path=DEFAULT_SECCOMP_PROFILE,
            )
    with pytest.raises(OciIsolationError, match="512"):
        verify_container_inspect_payload(
            _base_valid_inspect_payload(quota_mb=513),
            container_id="cid-q-513",
            expected_quota_mb=513,
            expected_seccomp_path=DEFAULT_SECCOMP_PROFILE,
        )


def test_stage2_p2_2_oci_seccomp_profile_and_spaced_path_edge_cases() -> None:
    # (c) _validate_seccomp_opt supports valid seccomp_path containing spaces cleanly
    with tempfile.TemporaryDirectory(prefix="dh_seccomp_space_") as tmpdir:
        spaced_dir = Path(tmpdir).resolve() / "my seccomp dir"
        spaced_dir.mkdir(parents=True, exist_ok=True)
        spaced_prof = spaced_dir / "minimal-compute.json"
        spaced_prof.write_text(
            DEFAULT_SECCOMP_PROFILE.read_text(encoding="utf-8"), encoding="utf-8"
        )
        for sep in ("=", ":"):
            payload_space = _base_valid_inspect_payload(seccomp_opt=f"seccomp{sep}{spaced_prof}")
            verify_container_inspect_payload(
                payload_space,
                container_id="cid-space-ok",
                expected_quota_mb=256,
                expected_seccomp_path=spaced_prof,
            )
        for bad_ctrl_opt in (
            f"seccomp={spaced_prof}\n",
            f"seccomp={spaced_dir / 'bad\t.json'}",
        ):
            bad_ctrl_payload = _base_valid_inspect_payload(seccomp_opt=bad_ctrl_opt)
            with pytest.raises(OciIsolationError):
                verify_container_inspect_payload(
                    bad_ctrl_payload,
                    container_id="cid-space-ctrl",
                    expected_quota_mb=256,
                    expected_seccomp_path=spaced_prof,
                )

    # (f) clone3 exact int, conflicting clone3, dup clone idx 0, non-empty arches
    base_profile = json.loads(DEFAULT_SECCOMP_PROFILE.read_text(encoding="utf-8"))
    with tempfile.TemporaryDirectory(prefix="dh_seccomp_p2_") as tmpdir:
        tp = Path(tmpdir).resolve()

        # Float 38.0 and bool True on clone3 errnoRet
        for tag, bad_errno in (("float38", 38.0), ("bool_true", True)):
            prof = json.loads(json.dumps(base_profile))
            for rule in prof["syscalls"]:
                if "clone3" in rule.get("names", []):
                    rule["errnoRet"] = bad_errno
            p = tp / f"clone3_{tag}.json"
            p.write_text(json.dumps(prof), encoding="utf-8")
            with pytest.raises(OciIsolationError):
                verify_seccomp_profile(p)

        # Conflicting clone3 rules (errnoRet=1 before 38, and 1 after 38)
        for tag, prepend in (("before", True), ("after", False)):
            prof = json.loads(json.dumps(base_profile))
            bad_rule = {"names": ["clone3"], "action": "SCMP_ACT_ERRNO", "errnoRet": 1}
            if prepend:
                prof["syscalls"].insert(0, bad_rule)
            else:
                prof["syscalls"].append(bad_rule)
            p = tp / f"clone3_conflict_{tag}.json"
            p.write_text(json.dumps(prof), encoding="utf-8")
            with pytest.raises(OciIsolationError, match="clone3"):
                verify_seccomp_profile(p)

        # Duplicate index: 0 args on clone rule (OR-ed in OCI runtime!)
        prof_dup_clone = json.loads(json.dumps(base_profile))
        for rule in prof_dup_clone["syscalls"]:
            if "clone" in rule.get("names", []):
                rule["args"].append({"index": 0, "value": 0, "op": "SCMP_CMP_GE"})
        p_dup = tp / "dup_clone_idx0.json"
        p_dup.write_text(json.dumps(prof_dup_clone), encoding="utf-8")
        with pytest.raises(OciIsolationError, match="clone"):
            verify_seccomp_profile(p_dup)

        # Empty or missing architectures
        for tag, arches_val in (("empty", []), ("missing", None)):
            prof_arch = json.loads(json.dumps(base_profile))
            if arches_val is None:
                prof_arch.pop("architectures", None)
            else:
                prof_arch["architectures"] = arches_val
            p_arch = tp / f"arch_{tag}.json"
            p_arch.write_text(json.dumps(prof_arch), encoding="utf-8")
            with pytest.raises(OciIsolationError, match="architectures"):
                verify_seccomp_profile(p_arch)


def test_stage2_p1_5_2_and_custody_executor_regressions() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_stage2_exec_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        cfg = DaemonStartupConfig(mode="mcp_public", session_secret="m" * 32)
        daemon = WorkspaceDaemon(workspace=ws, mode="mcp_public", startup_config=cfg)
        try:
            daemon.ledger.create_session(session_id="s1", title="S1", workspace_mode="public_only")
            daemon.ledger.create_session(session_id="s2", title="S2", workspace_mode="public_only")
            propose_aim(
                daemon.ledger,
                session_id="s1",
                aim_id="a1",
                kind="bulk_de",
                question="Q1",
                estimand="log2FC",
                claim_type="differential_expression",
                definition={},
            )
            propose_aim(
                daemon.ledger,
                session_id="s2",
                aim_id="aim_only_in_s2",
                kind="bulk_de",
                question="Q2",
                estimand="log2FC",
                claim_type="differential_expression",
                definition={},
            )

            priv_a, pub_a = generate_ed25519_keypair()
            priv_r, pub_r = generate_ed25519_keypair()
            sa = TrustedSigner(
                key_id="op1", subject_id="alice", role="operator", public_key_pem=pub_a
            )
            sr = TrustedSigner(
                key_id="rev1", subject_id="bob", role="reviewer", public_key_pem=pub_r
            )
            init_trust_store(ws, [sa, sr])
            trusted = {"op1": sa, "rev1": sr}

            payload_box: dict[str, object] = {
                "model": "negative_binomial_irls_lrt",
                "measurement_class": "raw_integer_counts",
                "count_1_verified": True,
                "input_matrix_centered_sha256": "c" * 64,
                "input_matrix_feature_sketch": [
                    "f00998877665",
                    "f00112233445",
                    "f00112233445",
                    "",
                ],
                "input_matrix_sample_sketch": [
                    "s00998877665",
                    "s00112233445",
                    "s00998877665",
                ],
            }

            executor = RuntimeExecutor(
                workspace=ws,
                ledger=daemon.ledger,
                dag=daemon.dag,
                policy=daemon.policy,
                tier1_handlers={"bulk_de": lambda **_kw: dict(payload_box)},
            )

            # #149 P2-6: freeze_plan MUST reject nonexistent or cross-session aim_id
            for bad_aim in ("nonexistent_aim_xyz", "aim_only_in_s2"):
                for purpose in ("confirmatory", "exploratory"):
                    with pytest.raises(ValueError, match="Unknown aim_id for session"):
                        executor.freeze_plan(
                            ExecutionRequest(
                                session_id="s1",
                                branch_id="s1:main",
                                aim_id=bad_aim,
                                execution_lane="tier1_curated",
                                kernel_id="bulk_de",
                                purpose=purpose,
                            )
                        )
            with daemon.ledger.transaction() as conn:
                cnt = conn.execute(
                    "SELECT COUNT(*) AS c FROM plans WHERE session_id = 's1'"
                ).fetchone()
                assert cnt is not None and int(cnt["c"]) == 0

            # #149 P1-1: case-insensitive managed state blocking (macOS APFS protection)
            for upper_managed in (
                ".DEVHARNESS-POLICY.JSON",
                ".DevHarness-Policy.json",
                ".DEVHARNESS-DAEMON/devharness.sqlite3",
                ".DevHarness-Daemon/mode.lock",
                ".DEVHARNESS-TRUST/signers.json",
            ):
                with pytest.raises(PermissionError, match="Managed custody"):
                    executor._resolve_workspace_artifact_src(upper_managed, "aid_upper")

            # #150 P1 #5.2: uncalibrated plan frozen with operator_acknowledged_l1=False
            # cannot be replayed with operator_acknowledged_l1=True
            transition_aim(daemon.ledger, session_id="s1", aim_id="a1", target_state="E1")
            f_unack = executor.freeze_plan(
                ExecutionRequest(
                    session_id="s1",
                    branch_id="s1:main",
                    aim_id="a1",
                    execution_lane="tier1_curated",
                    kernel_id="bulk_de",
                    purpose="confirmatory",
                    design_regime="two_arm_independent_counts",
                    operator_acknowledged_l1=False,
                    parameters={"measurement_class": "continuous_normalized"},
                )
            )
            assert f_unack["calibration_status"] == "uncalibrated_L1"
            for priv, signer in ((priv_a, sa), (priv_r, sr)):
                app = sign_approval(
                    build_approval_payload(
                        plan_sha256=str(f_unack["plan_sha256"]),
                        plan_id=str(f_unack["plan_id"]),
                        session_id="s1",
                        revision=_session_revision(daemon),
                        signer=signer,
                    ),
                    priv,
                )
                with pytest.raises(PermissionError, match="acknowledged"):
                    daemon.record_signed_approval(
                        session_id="s1",
                        plan_id=str(f_unack["plan_id"]),
                        plan_sha256=str(f_unack["plan_sha256"]),
                        approval=app,
                        trusted_signers=trusted,
                    )
            with pytest.raises(PermissionError, match="operator_acknowledged_l1"):
                executor.execute_tier1(
                    ExecutionRequest(
                        session_id="s1",
                        branch_id="s1:main",
                        aim_id="a1",
                        plan_id=str(f_unack["plan_id"]),
                        execution_lane="tier1_curated",
                        kernel_id="bulk_de",
                        purpose="confirmatory",
                        design_regime="two_arm_independent_counts",
                        operator_acknowledged_l1=True,
                        parameters={"measurement_class": "continuous_normalized"},
                    )
                )

            # #148 P2 #1 + sketch persistence: valid dual-approved plan runs while signers trusted
            # and persists input_matrix_feature_sketch & input_matrix_sample_sketch in receipt_json
            f_ok = executor.freeze_plan(
                ExecutionRequest(
                    session_id="s1",
                    branch_id="s1:main",
                    aim_id="a1",
                    execution_lane="tier1_curated",
                    kernel_id="bulk_de",
                    purpose="confirmatory",
                    operator_acknowledged_l1=True,
                    design_regime="two_arm_independent_counts",
                    parameters={"measurement_class": "raw_integer_counts"},
                )
            )
            for priv, signer in ((priv_a, sa), (priv_r, sr)):
                app = sign_approval(
                    build_approval_payload(
                        plan_sha256=str(f_ok["plan_sha256"]),
                        plan_id=str(f_ok["plan_id"]),
                        session_id="s1",
                        revision=_session_revision(daemon),
                        signer=signer,
                    ),
                    priv,
                )
                daemon.record_signed_approval(
                    session_id="s1",
                    plan_id=str(f_ok["plan_id"]),
                    plan_sha256=str(f_ok["plan_sha256"]),
                    approval=app,
                    trusted_signers=trusted,
                )
            transition_aim(
                daemon.ledger,
                session_id="s1",
                aim_id="a1",
                target_state="E5",
                plan_id=str(f_ok["plan_id"]),
            )
            exec_req_ok = ExecutionRequest(
                session_id="s1",
                branch_id="s1:main",
                aim_id="a1",
                plan_id=str(f_ok["plan_id"]),
                execution_lane="tier1_curated",
                kernel_id="bulk_de",
                purpose="confirmatory",
                operator_acknowledged_l1=True,
                design_regime="two_arm_independent_counts",
                parameters={"measurement_class": "raw_integer_counts"},
            )
            res_ok = executor.execute_tier1(exec_req_ok)
            assert res_ok.status == "completed" and res_ok.evidence_tier == "L1"
            assert res_ok.calibration_status == "operator_acknowledged_L1"
            with daemon.ledger.transaction() as conn:
                rrow = conn.execute(
                    "SELECT receipt_json, receipt_sha256 FROM runs WHERE run_id = ?",
                    (res_ok.run_id,),
                ).fetchone()
                assert rrow is not None
                rec = parse_strict_json(str(rrow["receipt_json"]))
                assert isinstance(rec, dict)
                assert rec["input_matrix_feature_sketch"] == ["f00112233445", "f00998877665"]
                assert rec["input_matrix_sample_sketch"] == ["s00112233445", "s00998877665"]
                assert sha256_json(rec) == str(rrow["receipt_sha256"])

            # Revoke alice from workspace trust store -> re-executing the plan MUST fail closed
            init_trust_store(ws, [sr], overwrite=True)
            with pytest.raises(PermissionError, match="active trusted signers"):
                executor.execute_tier1(exec_req_ok)
        finally:
            daemon.close()


def test_stage2_p2_1_daemon_non_ascii_secret_and_mode_lock_hardening() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_stage2_daemon_") as tmpdir:
        base = Path(tmpdir).resolve()

        # Non-ASCII candidate against ASCII secret & non-ASCII secret matching without TypeError
        ws_ascii = base / "ws_ascii"
        init_workspace_policy(ws_ascii, "public_only")
        d_ascii = WorkspaceDaemon(
            workspace=ws_ascii,
            mode="mcp_public",
            startup_config=DaemonStartupConfig(mode="mcp_public", session_secret="a" * 32),
        )
        try:
            assert d_ascii.verify_session_secret("café" * 8) is False
            assert d_ascii.verify_session_secret("a" * 32) is True
            lock_stat = (ws_ascii / ".devharness-daemon" / "mode.lock").stat()
            assert lock_stat.st_nlink == 1
            assert (lock_stat.st_mode & 0o777) == 0o600
        finally:
            d_ascii.close()

        ws_utf8 = base / "ws_utf8"
        init_workspace_policy(ws_utf8, "public_only")
        utf8_secret = "clé-secrète-東京-" * 3
        d_utf8 = WorkspaceDaemon(
            workspace=ws_utf8,
            mode="mcp_public",
            startup_config=DaemonStartupConfig(mode="mcp_public", session_secret=utf8_secret),
        )
        try:
            assert d_utf8.verify_session_secret(utf8_secret) is True
            assert d_utf8.verify_session_secret("x" * 32) is False
            assert d_utf8.verify_session_secret("clé-autre-東京-" * 3) is False
        finally:
            d_utf8.close()

        # Hardlinked mode.lock MUST be rejected with PermissionError
        ws_hl = base / "ws_hardlink"
        init_workspace_policy(ws_hl, "public_only")
        state_hl = ws_hl / ".devharness-daemon"
        state_hl.mkdir(mode=0o700, parents=True, exist_ok=True)
        outside = base / "outside.lock"
        outside.write_text("ext", encoding="utf-8")
        outside.chmod(0o600)
        os.link(outside, state_hl / "mode.lock")
        with pytest.raises(PermissionError, match="mode lockfile"):
            WorkspaceDaemon(
                workspace=ws_hl,
                mode="mcp_public",
                startup_config=DaemonStartupConfig(mode="mcp_public", session_secret="h" * 32),
            )

        # Group/world-readable mode.lock (0o644 and 0o640) MUST be rejected with PermissionError
        for bad_mode in (0o644, 0o640):
            ws_perm = base / f"ws_perm_{bad_mode:o}"
            init_workspace_policy(ws_perm, "public_only")
            state_perm = ws_perm / ".devharness-daemon"
            state_perm.mkdir(mode=0o700, parents=True, exist_ok=True)
            lock_p = state_perm / "mode.lock"
            lock_p.write_text("", encoding="utf-8")
            lock_p.chmod(bad_mode)
            with pytest.raises(PermissionError, match="mode lockfile"):
                WorkspaceDaemon(
                    workspace=ws_perm,
                    mode="mcp_public",
                    startup_config=DaemonStartupConfig(mode="mcp_public", session_secret="p" * 32),
                )

        # Symlink mode.lock MUST be rejected with PermissionError
        ws_sym = base / "ws_symlink"
        init_workspace_policy(ws_sym, "public_only")
        state_sym = ws_sym / ".devharness-daemon"
        state_sym.mkdir(mode=0o700, parents=True, exist_ok=True)
        (state_sym / "mode.lock").symlink_to(outside)
        with pytest.raises(PermissionError, match="symlink"):
            WorkspaceDaemon(
                workspace=ws_sym,
                mode="mcp_public",
                startup_config=DaemonStartupConfig(mode="mcp_public", session_secret="s" * 32),
            )


def _mk_tar_gz(entries: list[tuple[str, bytes]]) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb") as gz:
        with tarfile.open(fileobj=gz, mode="w:") as tf:
            for name, content in entries:
                info = tarfile.TarInfo(name=name)
                info.size = len(content)
                tf.addfile(info, io.BytesIO(content))
    return buf.getvalue()


def test_audit_g3_runtime_branch_and_frozen_plan_isolation() -> None:
    """Unknown/cross-session branch rejection, frozen-plan immutability, aim_id, and DAG ctx."""
    with tempfile.TemporaryDirectory(prefix="dh_g3_rt_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        cfg = DaemonStartupConfig(mode="mcp_public", session_secret="g" * 32)
        daemon = WorkspaceDaemon(workspace=ws, mode="mcp_public", startup_config=cfg)
        try:
            daemon.ledger.create_session(session_id="s1", title="S1", workspace_mode="public_only")
            daemon.ledger.create_session(session_id="s2", title="S2", workspace_mode="public_only")
            propose_aim(
                daemon.ledger,
                session_id="s1",
                aim_id="a1",
                kind="bulk_de",
                question="Q1",
                estimand="log2FC",
                claim_type="differential_expression",
                definition={},
            )
            propose_aim(
                daemon.ledger,
                session_id="s2",
                aim_id="a_s2",
                kind="bulk_de",
                question="Q2",
                estimand="log2FC",
                claim_type="differential_expression",
                definition={},
            )
            seen_branches: list[str | None] = []
            handler_calls = 0

            def _handler(**_kw: object) -> dict[str, object]:
                nonlocal handler_calls
                handler_calls += 1
                seen_branches.append(current_execution_branch_id())
                return {
                    "model": "negative_binomial_irls_lrt",
                    "measurement_class": "raw_integer_counts",
                    "count_1_verified": True,
                }

            executor = RuntimeExecutor(
                workspace=ws,
                ledger=daemon.ledger,
                dag=daemon.dag,
                policy=daemon.policy,
                tier1_handlers={"bulk_de": _handler},
                oci_engine_factory=lambda: (_ for _ in ()).throw(
                    AssertionError("OCI should not be called")
                ),
            )
            assert current_execution_branch_id() is None

            # 1) Unknown and cross-session active/retired branches fail BEFORE handler/OCI/DAG
            daemon.ledger.create_branch(session_id="s2", branch_id="s2:ret", title="S2 Ret")
            daemon.ledger.retire_branch(session_id="s2", branch_id="s2:ret", reason="done")
            dag_head_before = daemon.dag.head()
            for bad_branch in ("s1:missing", "s2:main", "s2:ret"):
                t1_req = ExecutionRequest(
                    session_id="s1",
                    branch_id=bad_branch,
                    aim_id="a1",
                    execution_lane="tier1_curated",
                    kernel_id="bulk_de",
                    purpose="exploratory",
                )
                with pytest.raises(ValueError, match="Unknown branch|not active"):
                    executor.freeze_plan(t1_req)
                with pytest.raises(ValueError, match="Unknown branch|not active"):
                    executor.execute_tier1(t1_req)
                with pytest.raises(ValueError, match="Unknown branch|not active"):
                    executor.execute_tier2_oci(
                        ExecutionRequest(
                            session_id="s1",
                            branch_id=bad_branch,
                            execution_lane="tier2_exploratory",
                            kernel_id="exploratory_python",
                            purpose="exploratory",
                            inline_code="print(1)",
                        )
                    )
            assert handler_calls == 0
            assert daemon.dag.head() == dag_head_before

            # 2) Invalid/cross-session aim_id rejected on Tier 1 exploratory & Tier 2
            for bad_aim in ("nonexistent_aim", "a_s2"):
                with pytest.raises(ValueError, match="Unknown aim_id"):
                    executor.execute_tier1(
                        ExecutionRequest(
                            session_id="s1",
                            branch_id="s1:main",
                            aim_id=bad_aim,
                            execution_lane="tier1_curated",
                            kernel_id="bulk_de",
                            purpose="exploratory",
                        )
                    )
                with pytest.raises(ValueError, match="Unknown aim_id"):
                    executor.execute_tier2_oci(
                        ExecutionRequest(
                            session_id="s1",
                            branch_id="s1:main",
                            aim_id=bad_aim,
                            execution_lane="tier2_exploratory",
                            kernel_id="exploratory_python",
                            purpose="exploratory",
                            inline_code="print(1)",
                        )
                    )
            assert handler_calls == 0
            assert daemon.dag.head() == dag_head_before

            # 3) freeze_plan rejects tier2_exploratory
            with pytest.raises(ValueError, match="tier1_curated"):
                executor.freeze_plan(
                    ExecutionRequest(
                        session_id="s1",
                        branch_id="s1:main",
                        aim_id="a1",
                        execution_lane="tier2_exploratory",
                        kernel_id="bulk_de",
                        purpose="exploratory",
                        inline_code="print(1)",
                    )
                )

            # 4) ContextVar current_execution_branch_id set during handler and reset after
            r1 = executor.execute_tier1(
                ExecutionRequest(
                    session_id="s1",
                    branch_id="s1:main",
                    aim_id="a1",
                    execution_lane="tier1_curated",
                    kernel_id="bulk_de",
                    purpose="exploratory",
                )
            )
            assert r1.status == "completed"
            assert seen_branches == ["s1:main"]
            assert current_execution_branch_id() is None

            # 5) Frozen-plan branch_id/parent_run_id/input_artifact_ids immutability
            (ws / "data").mkdir(parents=True, exist_ok=True)
            in_csv = ws / "data" / "in.csv"
            in_csv.write_text("g,s1\nG1,10\n", encoding="utf-8")
            daemon.ledger.register_artifact(
                artifact_id="art_in",
                session_id="s1",
                relative_path="data/in.csv",
                sha256=sha256_file(in_csv),
                fmt="csv",
                measurement_class="raw_integer_counts",
                count_1_verified=True,
                tainted_noncount=False,
                privacy_class="public",
                source_lane="intake",
                metadata={},
            )
            transition_aim(daemon.ledger, session_id="s1", aim_id="a1", target_state="E1")
            plan_req = ExecutionRequest(
                session_id="s1",
                branch_id="s1:main",
                aim_id="a1",
                parent_run_id=r1.run_id,
                execution_lane="tier1_curated",
                kernel_id="bulk_de",
                purpose="confirmatory",
                operator_acknowledged_l1=True,
                design_regime="two_arm_independent_counts",
                input_artifact_ids=("art_in",),
            )
            frozen = executor.freeze_plan(plan_req)
            pid = str(frozen["plan_id"])
            psha = str(frozen["plan_sha256"])

            priv_a, pub_a = generate_ed25519_keypair()
            priv_r, pub_r = generate_ed25519_keypair()
            sa = TrustedSigner(key_id="op1", subject_id="op", role="author", public_key_pem=pub_a)
            sr = TrustedSigner(
                key_id="rev1", subject_id="rev", role="reviewer", public_key_pem=pub_r
            )
            init_trust_store(ws, [sa, sr], overwrite=True)
            a1_sig = sign_approval(
                build_approval_payload(
                    plan_sha256=psha,
                    plan_id=pid,
                    session_id="s1",
                    revision=_session_revision(daemon),
                    signer=sa,
                ),
                priv_a,
            )
            a2_sig = sign_approval(
                build_approval_payload(
                    plan_sha256=psha,
                    plan_id=pid,
                    session_id="s1",
                    revision=_session_revision(daemon),
                    signer=sr,
                ),
                priv_r,
            )
            daemon.record_signed_approval(
                session_id="s1",
                plan_id=pid,
                plan_sha256=psha,
                approval=a1_sig,
                secondary_approval=a2_sig,
                trusted_signers={"op1": sa, "rev1": sr},
            )

            transition_aim(
                daemon.ledger, session_id="s1", aim_id="a1", target_state="E5", plan_id=pid
            )
            # Mutating parent_run_id or input_artifact_ids raises PermissionError
            with pytest.raises(PermissionError, match="parent_run_id"):
                executor.execute_tier1(
                    plan_req.model_copy(update={"plan_id": pid, "parent_run_id": None})
                )
            with pytest.raises(PermissionError, match="input_artifact_ids"):
                executor.execute_tier1(
                    plan_req.model_copy(update={"plan_id": pid, "input_artifact_ids": ()})
                )

            # Backtrack/retire s1:main -> s1:clean; replaying s1:main frozen plan on s1:clean fails
            backtrack_branch(
                daemon.ledger,
                daemon.dag,
                session_id="s1",
                source_branch_id="s1:main",
                new_branch_id="s1:clean",
                title="Clean",
                from_run_id=r1.run_id,
                from_artifact_ids=("art_in",),
                retire_source=True,
                reason="re-branch",
            )
            with pytest.raises(PermissionError, match="different branch_id"):
                executor.execute_tier1(
                    plan_req.model_copy(update={"plan_id": pid, "branch_id": "s1:clean"})
                )
        finally:
            daemon.close()


def test_audit_custody_rollback_zero_orphan_dag_and_corrupt_event() -> None:
    """SQLite rollbacks in _record_run/record_signed_approval leave 0 orphan DAG nodes."""
    with tempfile.TemporaryDirectory(prefix="dh_dag_atom_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        cfg = DaemonStartupConfig(mode="mcp_public", session_secret="d" * 32)
        daemon = WorkspaceDaemon(workspace=ws, mode="mcp_public", startup_config=cfg)
        try:
            daemon.ledger.create_session(session_id="s1", title="S1", workspace_mode="public_only")
            daemon.ledger.create_session(session_id="s2", title="S2", workspace_mode="public_only")
            propose_aim(
                daemon.ledger,
                session_id="s1",
                aim_id="a1",
                kind="bulk_de",
                question="Q1",
                estimand="log2FC",
                claim_type="differential_expression",
                definition={},
            )
            executor = RuntimeExecutor(
                workspace=ws,
                ledger=daemon.ledger,
                dag=daemon.dag,
                policy=daemon.policy,
                tier1_handlers={"bulk_de": lambda: {"ok": True}},
            )
            frozen = executor.freeze_plan(
                ExecutionRequest(
                    session_id="s1",
                    branch_id="s1:main",
                    aim_id="a1",
                    execution_lane="tier1_curated",
                    kernel_id="bulk_de",
                    purpose="confirmatory",
                    operator_acknowledged_l1=True,
                )
            )
            pid = str(frozen["plan_id"])
            psha = str(frozen["plan_sha256"])

            priv_a, pub_a = generate_ed25519_keypair()
            priv_r, pub_r = generate_ed25519_keypair()
            sa = TrustedSigner(key_id="op1", subject_id="op", role="author", public_key_pem=pub_a)
            sr = TrustedSigner(
                key_id="rev1", subject_id="rev", role="reviewer", public_key_pem=pub_r
            )
            trusted = {"op1": sa, "rev1": sr}

            init_trust_store(ws, [sa, sr])
            # Mismatched plan_sha256 or cross-session plan_id rejected cleanly
            bad_app = sign_approval(
                build_approval_payload(
                    plan_sha256="f" * 64,
                    plan_id=pid,
                    session_id="s1",
                    revision=_session_revision(daemon),
                    signer=sa,
                ),
                priv_a,
            )
            with pytest.raises(PermissionError, match="plan_sha256 mismatch"):
                daemon.record_signed_approval(
                    session_id="s1",
                    plan_id=pid,
                    plan_sha256="f" * 64,
                    approval=bad_app,
                    trusted_signers=trusted,
                )
            bad_sess_app = sign_approval(
                build_approval_payload(
                    plan_sha256=psha,
                    plan_id=pid,
                    session_id="s2",
                    revision=_session_revision(daemon),
                    signer=sa,
                ),
                priv_a,
            )
            with pytest.raises(PermissionError, match="belongs to session"):
                daemon.record_signed_approval(
                    session_id="s2",
                    plan_id=pid,
                    plan_sha256=psha,
                    approval=bad_sess_app,
                    trusted_signers=trusted,
                )

            # Dual approval with replayed nonce on 2nd approval rolls back BOTH SQLite & DAG
            frozen_other = executor.freeze_plan(
                ExecutionRequest(
                    session_id="s1",
                    branch_id="s1:main",
                    aim_id="a1",
                    execution_lane="tier1_curated",
                    kernel_id="bulk_de",
                    purpose="confirmatory",
                    operator_acknowledged_l1=True,
                )
            )
            replayed_nonce = "replayed-nonce-001"
            prior_app = sign_approval(
                build_approval_payload(
                    plan_sha256=str(frozen_other["plan_sha256"]),
                    plan_id=str(frozen_other["plan_id"]),
                    session_id="s1",
                    revision=_session_revision(daemon),
                    signer=sa,
                ).model_copy(update={"nonce": replayed_nonce}),
                priv_a,
            )
            daemon.record_signed_approval(
                session_id="s1",
                plan_id=str(frozen_other["plan_id"]),
                plan_sha256=str(frozen_other["plan_sha256"]),
                approval=prior_app,
                trusted_signers=trusted,
            )

            app1 = sign_approval(
                build_approval_payload(
                    plan_sha256=psha,
                    plan_id=pid,
                    session_id="s1",
                    revision=_session_revision(daemon),
                    signer=sa,
                ).model_copy(update={"nonce": "fresh-nonce-001"}),
                priv_a,
            )
            app2 = sign_approval(
                build_approval_payload(
                    plan_sha256=psha,
                    plan_id=pid,
                    session_id="s1",
                    revision=_session_revision(daemon),
                    signer=sr,
                ).model_copy(update={"nonce": replayed_nonce}),
                priv_r,
            )
            dag_before = daemon.dag.list_chain()
            head_before = daemon.dag.head()
            with pytest.raises(sqlite3.IntegrityError):
                daemon.record_signed_approval(
                    session_id="s1",
                    plan_id=pid,
                    plan_sha256=psha,
                    approval=app1,
                    secondary_approval=app2,
                    trusted_signers=trusted,
                )
            assert daemon.dag.head() == head_before
            assert len(daemon.dag.list_chain()) == len(dag_before)
            with daemon.ledger.transaction() as conn:
                assert (
                    conn.execute(
                        "SELECT COUNT(*) FROM approvals WHERE plan_id = ?", (pid,)
                    ).fetchone()[0]
                    == 0
                )

            # _record_run SQLite failure (e.g., duplicate run_id) leaves 0 orphan DAG nodes
            req_exp = ExecutionRequest(
                session_id="s1",
                branch_id="s1:main",
                execution_lane="tier1_curated",
                kernel_id="bulk_de",
                purpose="exploratory",
            )
            ok_res = executor.execute_tier1(req_exp)
            head_ok = daemon.dag.head()
            chain_ok = len(daemon.dag.list_chain())
            with pytest.raises(PermissionError, match="Invalid automatic plan"):
                executor._record_run(
                    request=req_exp,
                    run_id=ok_res.run_id,
                    plan_id="plan-dup-test",
                    plan_sha256="a" * 64,
                    calibration_status="uncalibrated_L1",
                    status="completed",
                    backend="tier1_python",
                    evidence_tier="L1",
                    payload={"ok": True},
                    error=None,
                )
            from devharness.runtime.executor import _canonical_plan_body

            body = _canonical_plan_body(req_exp, plan_id="plan-dup-test")
            with pytest.raises(
                sqlite3.IntegrityError, match="UNIQUE constraint failed: runs.run_id"
            ):
                executor._record_run(
                    request=req_exp,
                    run_id=ok_res.run_id,
                    plan_id="plan-dup-test",
                    plan_sha256=sha256_json(body),
                    auto_plan_body=body,
                    calibration_status="uncalibrated_L1",
                    status="completed",
                    backend="tier1_python",
                    evidence_tier="L1",
                    payload={"ok": True},
                    error=None,
                )
            assert daemon.dag.head() == head_ok
            assert len(daemon.dag.list_chain()) == chain_ok
            assert daemon.ledger.verify_chain()[0] is True
            assert daemon.dag.verify_root()[0] is True

            # Corrupt run event payload_json raises ValueError in _resolve_parent_dag_nodes
            from contextlib import closing

            with closing(sqlite3.connect(daemon.ledger.db_path)) as conn, conn:
                conn.execute(
                    "INSERT INTO events (event_id, session_id, kind, payload_json, "
                    "payload_sha256, prev_sha256, event_sha256, created_at) "
                    "VALUES (?, ?, 'run_completed', '{bad', ?, '', ?, 'now')",
                    ("evt-corrupt-1", "s1", "d" * 64, "c" * 64),
                )
            with pytest.raises(ValueError, match="Corrupt run event"):
                executor._resolve_parent_dag_nodes(
                    session_id="s1",
                    parent_run_id=ok_res.run_id,
                    input_aids=(),
                )
            with pytest.raises(ValueError):
                executor._resolve_parent_dag_nodes(
                    session_id="s1",
                    branch_id="s1:main",
                    parent_run_id=ok_res.run_id,
                    input_aids=(),
                )
        finally:
            daemon.close()


def test_audit_oci_tar_bounds_image_ref_cancel_staging_lock_and_supervisor() -> None:
    """Tar entry/backslash bounds, image_ref regex, cancel mid-run, FIFO, flock race, shutdown."""
    # 1) >256 tar entries and mid-path backslash rejected without extracting any files
    with tempfile.TemporaryDirectory(prefix="dh_tar_bounds_") as tmpdir:
        tp = Path(tmpdir).resolve()
        many_gz = _mk_tar_gz([(f"f_{i:03d}.txt", b"") for i in range(257)])
        out_many = tp / "out_many"
        with pytest.raises(OciIsolationError, match="256 file limit"):
            _write_harvested_tar(many_gz, out_many, max_bytes=1024 * 1024)
        assert not any(out_many.rglob("*"))

        bs_gz = _mk_tar_gz([(r"a\..\b.txt", b"evil")])
        out_bs = tp / "out_bs"
        with pytest.raises(OciIsolationError, match="Illegal harvested output path"):
            _write_harvested_tar(bs_gz, out_bs, max_bytes=1024 * 1024)
        assert not any(out_bs.rglob("*"))

        deep_gz = _mk_tar_gz([("/".join([f"d{i}" for i in range(17)]) + "/x.txt", b"deep")])
        out_deep = tp / "out_deep"
        with pytest.raises(OciIsolationError, match="Illegal harvested output path"):
            _write_harvested_tar(deep_gz, out_deep, max_bytes=1024 * 1024)
        assert not any(out_deep.rglob("*"))

    # 2) Strict regex on spec.image_ref
    for bad_ref in (
        "evil/img@sha256:bad",
        "evil/img@sha256:" + ("a" * 63),
        "-flag@sha256:" + ("a" * 64),
        "evil/img name@sha256:" + ("a" * 64),
        "evil/img\n@sha256:" + ("a" * 64),
    ):
        with pytest.raises(OciIsolationError, match="image_ref|@sha256"):
            build_create_command(
                engine="docker",
                binary="/usr/bin/docker",
                spec=OciExecutionSpec(
                    image_ref=bad_ref,
                    command=("python3", "-c", "print(1)"),
                    allow_local_tag=False,
                ),
                container_name="dh-bad-ref",
                seccomp_path=DEFAULT_SECCOMP_PROFILE,
            )

    # 3) _run_start_bounded cancels promptly on cancel_event
    cancel_evt = threading.Event()
    cancel_calls: list[str] = []

    def _trigger_cancel() -> None:
        time.sleep(0.1)
        cancel_evt.set()

    t = threading.Thread(target=_trigger_cancel, daemon=True)
    t.start()
    t0 = time.monotonic()
    rc, _, _ = _run_start_bounded(
        [sys.executable, "-c", "import time; time.sleep(10)"],
        stdin_text=None,
        timeout_sec=10.0,
        max_stdout_bytes=4096,
        max_stderr_bytes=4096,
        cancel_event=cancel_evt,
        on_cancel=lambda: cancel_calls.append("killed"),
    )
    elapsed = time.monotonic() - t0
    t.join(timeout=2)
    assert rc == 130
    assert cancel_calls == ["killed"]
    assert elapsed < 3.0

    # 4) execute_tier2_oci with cancel_event records status="cancelled" and zero harvested files
    with tempfile.TemporaryDirectory(prefix="dh_t2_cancel_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        cfg = DaemonStartupConfig(mode="mcp_public", session_secret="c" * 32)
        daemon = WorkspaceDaemon(workspace=ws, mode="mcp_public", startup_config=cfg)
        try:
            daemon.ledger.create_session(session_id="s1", title="C1", workspace_mode="public_only")
            mock_engine = MagicMock(spec=OciEngine)
            mock_engine.engine = "docker"
            executor = RuntimeExecutor(
                workspace=ws,
                ledger=daemon.ledger,
                dag=daemon.dag,
                policy=daemon.policy,
                oci_engine_factory=lambda: mock_engine,
            )
            pre_cancel = threading.Event()
            pre_cancel.set()
            res_c = executor.execute_tier2_oci(
                ExecutionRequest(
                    session_id="s1",
                    branch_id="s1:main",
                    execution_lane="tier2_exploratory",
                    kernel_id="exploratory_python",
                    purpose="exploratory",
                    inline_code="print('should not run')",
                ),
                cancel_event=pre_cancel,
            )
            assert res_c.status == "cancelled"
            assert res_c.evidence_tier == "none"
            assert mock_engine.run.call_count == 0
            with daemon.ledger.transaction() as conn:
                rrow = conn.execute(
                    "SELECT status FROM runs WHERE run_id = ?", (res_c.run_id,)
                ).fetchone()
                evrow = conn.execute(
                    "SELECT kind FROM events WHERE session_id = 's1' AND kind = 'run_cancelled'"
                ).fetchone()
            assert rrow is not None and str(rrow["status"]) == "cancelled"
            assert evrow is not None
        finally:
            daemon.close()

    # 5) _stage_oci_inputs rejects FIFO and cleans up dst on digest mismatch
    with tempfile.TemporaryDirectory(prefix="dh_stage_fifo_") as tmpdir:
        base = Path(tmpdir).resolve()
        ws = base / "ws"
        init_workspace_policy(ws, "public_only")
        cfg = DaemonStartupConfig(mode="mcp_public", session_secret="f" * 32)
        daemon = WorkspaceDaemon(workspace=ws, mode="mcp_public", startup_config=cfg)
        try:
            daemon.ledger.create_session(session_id="s1", title="F1", workspace_mode="public_only")
            (ws / "data").mkdir(parents=True, exist_ok=True)
            fifo_p = ws / "data" / "pipe.csv"
            os.mkfifo(fifo_p)
            daemon.ledger.register_artifact(
                artifact_id="art_fifo",
                session_id="s1",
                relative_path="data/pipe.csv",
                sha256="a" * 64,
                fmt="csv",
                measurement_class="raw_integer_counts",
                count_1_verified=True,
                tainted_noncount=False,
                privacy_class="public",
                source_lane="intake",
                metadata={},
            )
            reg_p = ws / "data" / "reg.csv"
            reg_p.write_text("gene,s1\nTP53,10\n", encoding="utf-8")
            daemon.ledger.register_artifact(
                artifact_id="art_bad_sha",
                session_id="s1",
                relative_path="data/reg.csv",
                sha256="b" * 64,
                fmt="csv",
                measurement_class="raw_integer_counts",
                count_1_verified=True,
                tainted_noncount=False,
                privacy_class="public",
                source_lane="intake",
                metadata={},
            )
            executor = RuntimeExecutor(
                workspace=ws, ledger=daemon.ledger, dag=daemon.dag, policy=daemon.policy
            )
            st_dir = base / "stage"
            st_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
            with pytest.raises(PermissionError, match="regular file"):
                executor._stage_oci_inputs(st_dir, "s1", ("art_fifo",))
            st_dir_bad = base / "stage_bad_sha"
            st_dir_bad.mkdir(mode=0o700, parents=True, exist_ok=True)
            with pytest.raises(PermissionError, match="digest mismatch"):
                executor._stage_oci_inputs(st_dir_bad, "s1", ("art_bad_sha",))
            assert not (st_dir_bad / "data" / "art_bad_sha.csv").exists()
        finally:
            daemon.close()

    # 6) BlockingIOError missing/corrupt mode.json -> PermissionError("Daemon mode lock conflict")
    with tempfile.TemporaryDirectory(prefix="dh_flock_race_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        state_dir = ws / ".devharness-daemon"
        state_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        lock_file = state_dir / "mode.lock"
        fd = os.open(lock_file, os.O_RDWR | os.O_CREAT, 0o600)
        os.chmod(lock_file, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            # Case A: mode.json missing
            with pytest.raises(PermissionError, match="Daemon mode lock conflict"):
                WorkspaceDaemon(
                    workspace=ws,
                    mode="mcp_public",
                    startup_config=DaemonStartupConfig(mode="mcp_public", session_secret="r" * 32),
                )
            # Case B: mode.json corrupt
            (state_dir / "mode.json").write_text("{corrupt", encoding="utf-8")
            with pytest.raises(PermissionError, match="Daemon mode lock conflict"):
                WorkspaceDaemon(
                    workspace=ws,
                    mode="mcp_public",
                    startup_config=DaemonStartupConfig(mode="mcp_public", session_secret="r" * 32),
                )
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
            os.close(fd)

    # 7) Post-shutdown JobSupervisor.submit raises and leaves zero zombie "queued" slots
    sup = JobSupervisor(MagicMock(), max_workers=1)
    sup.shutdown(wait=True)
    req_sup = ExecutionRequest(
        session_id="s1",
        branch_id="s1:main",
        execution_lane="tier1_curated",
        kernel_id="bulk_de",
        purpose="exploratory",
    )
    with pytest.raises(RuntimeError, match="shutdown"):
        sup.submit(req_sup)
    assert all(slot.status != "queued" for slot in sup._jobs.values())

    # 8) images.py build_image rejects tampered lockfile SHA-256 and escaping paths
    with tempfile.TemporaryDirectory(prefix="dh_img_build_") as tmpdir:
        repo = Path(tmpdir).resolve()
        (repo / "sub").mkdir(parents=True, exist_ok=True)
        df_p = repo / "sub" / "Dockerfile"
        df_p.write_text("FROM scratch\n", encoding="utf-8")
        lf_p = repo / "sub" / "reqs.lock"
        lf_p.write_text("numpy==2.0.0\n", encoding="utf-8")
        spec_bad_sha = ImageSpec(
            image_name="test-img",
            repository="ghcr.io/example/test",
            tag="1.0.0",
            dockerfile="sub/Dockerfile",
            platforms={
                "linux/amd64": PlatformImageLock(
                    lockfile="sub/reqs.lock",
                    lockfile_sha256="0" * 64,
                )
            },
            interpreter="python3",
        )
        with pytest.raises(RuntimeError, match="SHA-256 mismatch"):
            build_image("docker", "/usr/bin/docker", spec_bad_sha, repo_root=repo)

        spec_escape = ImageSpec(
            image_name="test-img",
            repository="ghcr.io/example/test",
            tag="1.0.0",
            dockerfile="sub/Dockerfile",
            platforms={
                "linux/amd64": PlatformImageLock(
                    lockfile="../outside.lock",
                    lockfile_sha256="0" * 64,
                )
            },
            interpreter="python3",
        )
        with pytest.raises(RuntimeError, match="escapes repo_root"):
            build_image("docker", "/usr/bin/docker", spec_escape, repo_root=repo)
        assert verify_lockfile_hashes(
            repo,
            load_images_lock().model_copy(update={"images": {"test-img": spec_escape}}),
        ) == {"test-img:linux/amd64": False}
