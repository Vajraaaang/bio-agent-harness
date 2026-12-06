"""Milestone 1 security & custody tests: JSON, POSIX fd, Ed25519, DAG, SQLite WAL, epistemic."""

from __future__ import annotations

import base64
import json
import os
import sqlite3
import tempfile
from datetime import timedelta
from pathlib import Path

import pytest

from devharness.custody.canonical import canonical_json_bytes, parse_strict_json, utc_now
from devharness.custody.dag import ExecutionDAG
from devharness.custody.epistemic import (
    add_dependency_edge,
    calibrated_abstention,
    evaluate_stopping,
    propagate_invalidation,
    propose_aim,
    transition_aim,
)
from devharness.custody.fs import state_directory, write_file_atomic
from devharness.custody.handoff import HandoffCodes
from devharness.custody.ledger import CustodyLedger
from devharness.custody.policy import (
    WorkspacePolicyError,
    init_workspace_policy,
    load_workspace_policy,
)
from devharness.custody.trust import (
    TrustedSigner,
    build_approval_payload,
    generate_ed25519_keypair,
    sign_approval,
    validate_public_point,
    verify_approval,
    verify_dual_approvals,
)


def test_canonical_json_rejects_nonfinite_and_duplicate_keys() -> None:
    with pytest.raises(ValueError, match="Duplicate"):
        parse_strict_json('{"a": 1, "a": 2}')
    with pytest.raises(ValueError, match="Nonfinite"):
        canonical_json_bytes({"x": float("nan")})
    with pytest.raises(ValueError, match="Nonfinite"):
        canonical_json_bytes({"x": float("inf")})


def test_posix_state_dir_and_symlink_escape_refusal() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_fs_") as tmpdir:
        base = Path(tmpdir).resolve()
        ws = base / "ws"
        ws.mkdir(mode=0o700)
        outside = base / "outside.txt"
        outside.write_text("secret", encoding="utf-8")

        with state_directory(ws, create=True) as fd:
            write_file_atomic(fd, "ok.json", b"{}", mode=0o600)
        os.symlink(outside, ws / ".devharness-daemon" / "evil.json")
        with pytest.raises((OSError, PermissionError)), state_directory(ws, create=False) as fd:
            from devharness.custody.fs import read_file_bounded

            read_file_bounded(fd, "evil.json", limit=1024)


def test_ed25519_dual_approval_and_low_order_point_rejection() -> None:
    priv_a, pub_a = generate_ed25519_keypair()
    priv_r, pub_r = generate_ed25519_keypair()
    signer_a = TrustedSigner(
        key_id="k-author", subject_id="alice", role="author", public_key_pem=pub_a
    )
    signer_r = TrustedSigner(
        key_id="k-reviewer", subject_id="bob", role="reviewer", public_key_pem=pub_r
    )
    signers = [signer_a, signer_r]
    plan_sha = "a" * 64
    pa = build_approval_payload(
        plan_sha256=plan_sha, plan_id="plan-1", session_id="sess-1", revision=1, signer=signer_a
    )
    pr = build_approval_payload(
        plan_sha256=plan_sha, plan_id="plan-1", session_id="sess-1", revision=1, signer=signer_r
    )
    sa = sign_approval(pa, priv_a)
    sr = sign_approval(pr, priv_r)
    receipts = verify_dual_approvals(
        plan_sha256=plan_sha,
        plan_id="plan-1",
        session_id="sess-1",
        approvals=[sa, sr],
        signers=signers,
    )
    assert len(receipts) == 2

    # Bit-flipping Ed25519 signature raises ValueError (forgery detection)
    raw_sig = bytearray(base64.b64decode(sa.signature))
    raw_sig[0] ^= 0x01
    forged = sa.model_copy(update={"signature": base64.b64encode(bytes(raw_sig)).decode("ascii")})
    with pytest.raises(ValueError, match="Invalid Ed25519 approval signature"):
        verify_approval(
            plan_sha256=plan_sha,
            plan_id="plan-1",
            session_id="sess-1",
            approval=forged,
            signers=signers,
        )

    with pytest.raises(ValueError, match="prime-order point"):
        validate_public_point(b"\x00" * 32)

    # Single signer cannot approve both roles
    sr_same = sign_approval(
        build_approval_payload(
            plan_sha256=plan_sha,
            plan_id="plan-1",
            session_id="sess-1",
            revision=1,
            signer=TrustedSigner(
                key_id="k-r2", subject_id="alice", role="reviewer", public_key_pem=pub_r
            ),
        ),
        priv_r,
    )
    with pytest.raises(ValueError):
        verify_dual_approvals(
            plan_sha256=plan_sha,
            plan_id="plan-1",
            session_id="sess-1",
            approvals=[sa, sr_same],
            signers=[
                signer_a,
                TrustedSigner(
                    key_id="k-r2", subject_id="alice", role="reviewer", public_key_pem=pub_r
                ),
            ],
        )

    # Expired approval fails closed
    expired_payload = build_approval_payload(
        plan_sha256=plan_sha,
        plan_id="plan-1",
        session_id="sess-1",
        revision=1,
        signer=signer_a,
        now=utc_now() - timedelta(hours=2),
        ttl_seconds=60,
    )
    with pytest.raises(ValueError, match="expired"):
        verify_approval(
            plan_sha256=plan_sha,
            plan_id="plan-1",
            session_id="sess-1",
            approval=sign_approval(expired_payload, priv_a),
            signers=signers,
        )


def test_execution_dag_tamper_detection() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_dag_") as tmpdir:
        dag = ExecutionDAG(Path(tmpdir).resolve() / "dag")
        d1 = dag.store_bytes(b"hello")
        n1 = dag.record(kind="step1", payload={"v": 1}, object_digests=(d1,))
        n2 = dag.record(kind="step2", payload={"v": 2}, parents=(n1,))
        ok, count = dag.verify_root()
        assert ok and count == 2

        node_file = dag.nodes_dir / f"{n2}.json"
        node_file.chmod(0o600)
        tampered = json.loads(node_file.read_text(encoding="utf-8"))
        tampered["payload"]["v"] = 999
        node_file.write_text(json.dumps(tampered), encoding="utf-8")
        with pytest.raises(ValueError):
            dag.verify_root()


def test_ledger_immutability_triggers_and_epistemic_invalidation() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_led_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        with pytest.raises(WorkspacePolicyError):
            init_workspace_policy(ws, "private_offline")
        assert load_workspace_policy(ws).workspace_mode == "public_only"

        ledger = CustodyLedger(ws / ".devharness-daemon" / "devharness.sqlite3")
        ledger.create_session(session_id="s1", title="Study", workspace_mode="public_only")
        ledger.register_artifact(
            artifact_id="art_qc",
            session_id="s1",
            relative_path="data/qc.h5ad",
            sha256="b" * 64,
            fmt="h5ad",
            measurement_class="raw_integer_counts",
            count_1_verified=True,
            tainted_noncount=False,
            privacy_class="public",
            source_lane="intake",
            metadata={},
        )
        ok, n_events, _ = ledger.verify_chain()
        assert ok and n_events >= 2

        # Immutability triggers block UPDATE/DELETE on events
        conn = sqlite3.connect(ledger.db_path)
        try:
            with pytest.raises(sqlite3.DatabaseError, match="append-only ledger|immutable"):
                with conn:
                    conn.execute("UPDATE events SET kind = 'tampered' WHERE seq = 1")
            with pytest.raises(sqlite3.DatabaseError, match="append-only ledger|immutable"):
                with conn:
                    conn.execute("DELETE FROM ledger_meta")
        finally:
            conn.close()

        # Epistemic progression + BFS invalidation propagation
        propose_aim(
            ledger,
            session_id="s1",
            branch_id="s1:main",
            aim_id="aim1",
            kind="de",
            question="Arm effect on myeloid genes",
            estimand="log2FC",
            claim_type="differential_expression",
            definition={},
        )
        # Insert real DB-backed plan, Ed25519 approval, completed run, and PASS critic review
        with ledger.transaction() as c:
            c.execute(
                "INSERT INTO plans (plan_id, session_id, aim_id, branch_id, purpose, "
                "execution_lane, kernel_id, calibration_status, plan_json, plan_sha256, "
                "clinical_release_allowed, created_at) VALUES "
                "('p1', 's1', 'aim1', 's1:main', 'confirmatory', 'tier1_curated', 'bulk_de', "
                "'calibrated_L2', '{}', ?, 0, 'now')",
                ("e" * 64,),
            )
            c.execute(
                "INSERT INTO approvals (approval_id, plan_id, plan_sha256, role, key_id, "
                "signer_id, public_key_sha256, signature, payload_json, verified_at, event_seq) "
                "VALUES ('a1', 'p1', ?, 'operator', 'k1', 'op1', ?, 'sig', '{}', 'now', 1)",
                ("e" * 64, "f" * 64),
            )
            c.execute(
                "INSERT INTO runs (run_id, session_id, plan_id, plan_sha256, status, backend, "
                "tasks_json, receipt_json, receipt_sha256, evidence_tier, "
                "clinical_release_allowed, created_at, updated_at) VALUES "
                "('r1', 's1', 'p1', ?, 'completed', 'tier1_python', '[]', '{}', ?, 'L2', "
                "0, 'now', 'now')",
                ("e" * 64, "c" * 64),
            )
            c.execute(
                "INSERT INTO critic_reviews (review_id, session_id, aim_id, run_id, verdict, "
                "claim_tier, stale, report_json, report_sha256, created_at) VALUES "
                "('rev1', 's1', 'aim1', 'r1', 'PASS', 'L2', 0, '{}', ?, 'now')",
                ("d" * 64,),
            )
            add_dependency_edge(
                c,
                session_id="s1",
                source_kind="artifact",
                source_id="art_qc",
                target_kind="aim",
                target_id="aim1",
                edge_use="compute",
            )
        transition_aim(ledger, session_id="s1", aim_id="aim1", target_state="E2")
        transition_aim(ledger, session_id="s1", aim_id="aim1", target_state="E5", plan_id="p1")
        transition_aim(
            ledger,
            session_id="s1",
            aim_id="aim1",
            target_state="E6",
            run_id="r1",
            review_id="rev1",
            requested_tier="L2",
        )
        report = propagate_invalidation(
            ledger,
            session_id="s1",
            seeds=[("artifact", "art_qc", "compute")],
            reason="upstream QC mask revised",
        )
        assert ("aim", "aim1") in report.impact
        summary = evaluate_stopping(ledger, session_id="s1")
        aim_states = {a["aim_id"]: a["epistemic_state"] for a in summary["aims"]}
        assert aim_states["aim1"] == "E1"

        abstain_pkt = calibrated_abstention(
            reason_code="CONFOUNDED_DESIGN",
            explanation="confounded batch-age",
            blocking_gates=["balanced_batches"],
        )
        transition_aim(
            ledger,
            session_id="s1",
            aim_id="aim1",
            target_state="E_ABSTAIN",
            outcome=abstain_pkt,
            reason="confounded batch-age",
        )
        summary2 = evaluate_stopping(ledger, session_id="s1")
        aim_states2 = {a["aim_id"]: a["epistemic_state"] for a in summary2["aims"]}
        assert aim_states2["aim1"] == "E_ABSTAIN" and summary2["ready_to_seal"] is True

        # Offline SQLite tamper test: even if an attacker drops immutability triggers,
        # mutating a historical payload breaks verify_chain() SHA-256 verification.
        conn2 = sqlite3.connect(ledger.db_path)
        try:
            trigs = [
                r[0]
                for r in conn2.execute(
                    "SELECT name FROM sqlite_master WHERE type='trigger' AND tbl_name='events'"
                ).fetchall()
            ]
            with conn2:
                for trig in trigs:
                    conn2.execute(f'DROP TRIGGER IF EXISTS "{trig}"')
                conn2.execute("UPDATE events SET payload_json = '{\"tampered\":1}' WHERE seq = 1")
        finally:
            conn2.close()
        with pytest.raises(ValueError, match="Payload tamper detected"):
            ledger.verify_chain()


def test_handoff_codes_ttl_and_origin_binding() -> None:
    import time

    codes = HandoffCodes(ttl_seconds=30.0)
    code = codes.issue("http://127.0.0.1:8765")
    assert codes.consume("http://other.example:8765", code) is False
    assert codes.consume("http://127.0.0.1:8765", code) is True
    assert codes.consume("http://127.0.0.1:8765", code) is False

    short_codes = HandoffCodes(ttl_seconds=0.02)
    code2 = short_codes.issue("http://127.0.0.1:8765")
    time.sleep(0.04)
    assert short_codes.consume("http://127.0.0.1:8765", code2) is False
    assert len(base64.b64encode(b"x" * 64)) == 88
