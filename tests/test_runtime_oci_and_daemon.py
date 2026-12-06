"""Milestone 1 Layer 2 runtime tests: seccomp, inspect, OCI fail-closed, daemon, supervisor."""

from __future__ import annotations

import gzip
import io
import json
import logging
import os
import subprocess
import sys
import tempfile
import threading
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from devharness.custody.canonical import (
    canonical_json_str,
    parse_strict_json,
    sha256_file,
    sha256_json,
)
from devharness.custody.epistemic import propose_aim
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
from devharness.runtime.executor import ExecutionRequest, ExecutionResult, RuntimeExecutor
from devharness.runtime.images import load_images_lock, probe_engines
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
        real_exec = RuntimeExecutor(
            workspace=ws_priv,
            ledger=daemon.ledger,
            dag=daemon.dag,
            policy=daemon.policy,
            tier1_handlers={"bulk_de": lambda: {"ok": True}},
        )
        plan_req = ExecutionRequest(
            session_id="s1",
            branch_id="s1:main",
            aim_id="a1",
            execution_lane="tier1_curated",
            kernel_id="bulk_de",
            purpose="confirmatory",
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
        app = sign_approval(
            build_approval_payload(
                plan_sha256=plan_sha,
                plan_id="p1",
                session_id="s1",
                revision=1,
                signer=signer,
            ),
            priv_k,
        )
        app2 = sign_approval(
            build_approval_payload(
                plan_sha256=plan_sha,
                plan_id="p1",
                session_id="s1",
                revision=1,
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
            assert job.result is not None and job.result.calibration_status == "calibrated_L2"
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
                assert f_pl["calibration_status"] == "calibrated_L2"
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
