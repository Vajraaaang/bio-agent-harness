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

from devharness.custody.canonical import (
    canonical_json_bytes,
    canonical_json_str,
    parse_strict_json,
    sha256_json,
    utc_now,
)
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
        p1_body = {
            "plan_id": "p1",
            "session_id": "s1",
            "aim_id": "aim1",
            "branch_id": "s1:main",
            "purpose": "confirmatory",
            "execution_lane": "tier1_curated",
            "kernel_id": "bulk_de",
            "design_regime": "two_arm_independent_counts",
        }
        p1_sha = sha256_json(p1_body)
        r1_receipt = {
            "schema_version": "devharness.receipt/2",
            "run_id": "r1",
            "plan_id": "p1",
            "session_id": "s1",
            "aim_id": "aim1",
            "execution_lane": "tier1_curated",
            "kernel_id": "bulk_de",
            "status": "completed",
            "calibration_status": "calibrated_L2",
            "evidence_tier": "L2",
            "clinical_release_allowed": False,
        }
        r1_sha = sha256_json(r1_receipt)
        rev1_report = {
            "review_id": "rev1",
            "verdict": "PASS",
            "claim_tier": "L2",
            "holds": [],
            "clinical_release_allowed": False,
        }
        rev1_sha = sha256_json(rev1_report)
        with ledger.transaction() as c:
            c.execute(
                "INSERT INTO plans (plan_id, session_id, aim_id, branch_id, purpose, "
                "execution_lane, kernel_id, calibration_status, plan_json, plan_sha256, "
                "clinical_release_allowed, created_at) VALUES "
                "('p1', 's1', 'aim1', 's1:main', 'confirmatory', 'tier1_curated', 'bulk_de', "
                "'calibrated_L2', ?, ?, 0, 'now')",
                (canonical_json_str(p1_body), p1_sha),
            )
            ledger.append_event(
                c,
                session_id="s1",
                kind="plan_frozen",
                payload={
                    "plan_id": "p1",
                    "plan_sha256": p1_sha,
                    "kernel_id": "bulk_de",
                    "aim_id": "aim1",
                    "purpose": "confirmatory",
                    "calibration_status": "calibrated_L2",
                },
            )
            a1_seq, _ = ledger.append_event(
                c,
                session_id="s1",
                kind="approval_verified",
                payload={
                    "approval_id": "a1",
                    "plan_id": "p1",
                    "plan_sha256": p1_sha,
                    "role": "author",
                    "signer_id": "alice",
                },
            )
            c.execute(
                "INSERT INTO approvals (approval_id, plan_id, plan_sha256, role, key_id, "
                "signer_id, public_key_sha256, nonce, approval_sha256, signature, payload_json, "
                "verified_at, event_seq) VALUES ('a1', 'p1', ?, 'author', 'k1', 'alice', ?, "
                "'nonce-1', ?, 'sig1', '{}', 'now', ?)",
                (p1_sha, "f" * 64, "1" * 64, a1_seq),
            )
            a2_seq, _ = ledger.append_event(
                c,
                session_id="s1",
                kind="approval_verified",
                payload={
                    "approval_id": "a2",
                    "plan_id": "p1",
                    "plan_sha256": p1_sha,
                    "role": "reviewer",
                    "signer_id": "bob",
                },
            )
            c.execute(
                "INSERT INTO approvals (approval_id, plan_id, plan_sha256, role, key_id, "
                "signer_id, public_key_sha256, nonce, approval_sha256, signature, payload_json, "
                "verified_at, event_seq) VALUES ('a2', 'p1', ?, 'reviewer', 'k2', 'bob', ?, "
                "'nonce-2', ?, 'sig2', '{}', 'now', ?)",
                (p1_sha, "2" * 64, "3" * 64, a2_seq),
            )
            c.execute(
                "INSERT INTO runs (run_id, session_id, plan_id, plan_sha256, status, backend, "
                "tasks_json, receipt_json, receipt_sha256, evidence_tier, "
                "clinical_release_allowed, created_at, updated_at) VALUES "
                "('r1', 's1', 'p1', ?, 'completed', 'tier1_python', '[]', ?, ?, 'L2', "
                "0, 'now', 'now')",
                (p1_sha, canonical_json_str(r1_receipt), r1_sha),
            )
            ledger.append_event(
                c,
                session_id="s1",
                kind="run_completed",
                payload={
                    "run_id": "r1",
                    "plan_id": "p1",
                    "plan_sha256": p1_sha,
                    "receipt_sha256": r1_sha,
                    "status": "completed",
                    "evidence_tier": "L2",
                },
            )
            c.execute(
                "INSERT INTO critic_reviews (review_id, session_id, aim_id, run_id, verdict, "
                "claim_tier, stale, report_json, report_sha256, created_at) VALUES "
                "('rev1', 's1', 'aim1', 'r1', 'PASS', 'L2', 0, ?, ?, 'now')",
                (canonical_json_str(rev1_report), rev1_sha),
            )
            ledger.append_event(
                c,
                session_id="s1",
                kind="critic_reviewed",
                payload={
                    "review_id": "rev1",
                    "aim_id": "aim1",
                    "run_id": "r1",
                    "verdict": "PASS",
                    "claim_tier": "L2",
                    "report_sha256": rev1_sha,
                },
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
        assert ledger.verify_chain()[0] is True
        transition_aim(ledger, session_id="s1", aim_id="aim1", target_state="E1")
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
        with pytest.raises(ValueError, match="Missing custody immutability triggers"):
            ledger.verify_chain()
        CustodyLedger(ledger.db_path)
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


def test_formula_rce_rejection_and_custody_phase1_regressions() -> None:
    import pandas as pd

    from devharness.bio.design import parse_safe_formula
    from devharness.custody.trust import add_trusted_signer, init_trust_store, load_trust_store

    # 1. Host Python RCE payloads blocked strictly before any formula evaluation
    for malicious in (
        "__import__('os').system('id')",
        "~ arm + I(__import__('subprocess').getoutput('id'))",
        "~ arm + arm.upper()",
        "~ arm + unknown_func(batch)",
        "~ arm + missing_col",
    ):
        with pytest.raises((ValueError, KeyError)):
            parse_safe_formula(malicious, ("arm", "batch"))

    has_intercept, terms = parse_safe_formula("~ arm * C(batch)", ("arm", "batch"))
    assert has_intercept is True and len(terms) == 3

    # 2. Persistent TrustStore rejects untrusted self-signed keys, nonce replay, & stale revision
    with tempfile.TemporaryDirectory(prefix="dh_trust_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        priv_a, pub_a = generate_ed25519_keypair()
        priv_r, pub_r = generate_ed25519_keypair()
        priv_rogue, pub_rogue = generate_ed25519_keypair()
        signer_a = TrustedSigner(
            key_id="k-a", subject_id="alice", role="author", public_key_pem=pub_a
        )
        signer_r = TrustedSigner(
            key_id="k-r", subject_id="bob", role="reviewer", public_key_pem=pub_r
        )
        rogue = TrustedSigner(
            key_id="k-rogue", subject_id="eve", role="operator", public_key_pem=pub_rogue
        )
        init_trust_store(ws, [signer_a])
        add_trusted_signer(ws, signer_r)
        store = load_trust_store(ws)
        assert set(store) == {"k-a", "k-r"}

        plan_sha = "9" * 64
        app_rogue = sign_approval(
            build_approval_payload(
                plan_sha256=plan_sha, plan_id="p1", session_id="s1", revision=1, signer=rogue
            ),
            priv_rogue,
        )
        with pytest.raises(ValueError, match="absent from the configured signer"):
            verify_approval(
                plan_sha256=plan_sha,
                plan_id="p1",
                session_id="s1",
                approval=app_rogue,
                signers=store,
            )

        app_a = sign_approval(
            build_approval_payload(
                plan_sha256=plan_sha, plan_id="p1", session_id="s1", revision=1, signer=signer_a
            ),
            priv_a,
        )
        with pytest.raises(ValueError, match="Approval revision"):
            verify_approval(
                plan_sha256=plan_sha,
                plan_id="p1",
                session_id="s1",
                approval=app_a,
                signers=store,
                expected_revision=2,
            )

        app_r_same_nonce = app_a.model_copy()
        with pytest.raises(ValueError, match="distinct"):
            verify_dual_approvals(
                plan_sha256=plan_sha,
                plan_id="p1",
                session_id="s1",
                approvals=[app_a, app_r_same_nonce],
                signers=store,
            )

        # 3. Policy cross-check against SQLite ledger_meta refuses downgrade tamper
        ledger = CustodyLedger(ws / ".devharness-daemon" / "devharness.sqlite3")
        with pytest.raises(WorkspacePolicyError, match="conflicts with custody ledger"):
            c = sqlite3.connect(ledger.db_path)
            try:
                trigs = [
                    r[0]
                    for r in c.execute(
                        "SELECT name FROM sqlite_master WHERE type='trigger'"
                    ).fetchall()
                ]
                with c:
                    for trig in trigs:
                        c.execute(f'DROP TRIGGER IF EXISTS "{trig}"')
                    c.execute("UPDATE ledger_meta SET workspace_mode = 'private_offline'")
            finally:
                c.close()
            load_workspace_policy(ws)

        # 4. Concurrent ExecutionDAG lock integrity
        import concurrent.futures

        dag = ExecutionDAG(ws / ".devharness-daemon" / "dag")
        with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
            futs = [pool.submit(dag.record, kind="conc", payload={"i": i}) for i in range(16)]
            for fut in futs:
                fut.result()
        ok, count = dag.verify_root()
        assert ok and count == 16
        _ = (priv_r, pd.DataFrame())


def test_epistemic_skip_and_l2_l3_gate_rejections() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_ep2_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        ledger = CustodyLedger(ws / ".devharness-daemon" / "devharness.sqlite3")
        ledger.create_session(session_id="s1", title="Gates", workspace_mode="public_only")
        propose_aim(
            ledger,
            session_id="s1",
            branch_id="s1:main",
            aim_id="aim1",
            kind="de",
            question="Test gate",
            estimand="log2FC",
            claim_type="differential_expression",
            definition={},
        )
        # Direct E0 -> E5 skip MUST fail
        with pytest.raises(ValueError, match="Illegal epistemic transition"):
            transition_aim(
                ledger, session_id="s1", aim_id="aim1", target_state="E5", plan_id="p_none"
            )
        transition_aim(ledger, session_id="s1", aim_id="aim1", target_state="E1")

        # Single approval alone cannot enter E5
        p_sha = sha256_json({})
        with ledger.transaction() as c:
            c.execute(
                "INSERT INTO plans (plan_id, session_id, aim_id, branch_id, purpose, "
                "execution_lane, kernel_id, calibration_status, plan_json, plan_sha256, "
                "clinical_release_allowed, created_at) VALUES "
                "('p_single', 's1', 'aim1', 's1:main', 'confirmatory', 'tier1_curated', "
                "'bulk_de', 'calibrated_L2', '{}', ?, 0, 'now')",
                (p_sha,),
            )
            c.execute(
                "INSERT INTO approvals (approval_id, plan_id, plan_sha256, role, key_id, "
                "signer_id, public_key_sha256, nonce, approval_sha256, signature, payload_json, "
                "verified_at, event_seq) VALUES ('a1', 'p_single', ?, 'author', 'k1', 'alice', "
                "?, 'n1', ?, 'sig', '{}', 'now', 1)",
                (p_sha, "a" * 64, "b" * 64),
            )
        with pytest.raises(ValueError, match="dual"):
            transition_aim(
                ledger, session_id="s1", aim_id="aim1", target_state="E5", plan_id="p_single"
            )

        # Uncalibrated plan run cannot seal L2 at E6
        p_l1_sha = sha256_json({"l": 1})
        with ledger.transaction() as c:
            c.execute(
                "INSERT INTO approvals (approval_id, plan_id, plan_sha256, role, key_id, "
                "signer_id, public_key_sha256, nonce, approval_sha256, signature, payload_json, "
                "verified_at, event_seq) VALUES ('a2', 'p_single', ?, 'reviewer', 'k2', 'bob', "
                "?, 'n2', ?, 'sig', '{}', 'now', 1)",
                (p_sha, "c" * 64, "d" * 64),
            )
            c.execute(
                "INSERT INTO plans (plan_id, session_id, aim_id, branch_id, purpose, "
                "execution_lane, kernel_id, calibration_status, plan_json, plan_sha256, "
                "clinical_release_allowed, created_at) VALUES "
                "('p_l1', 's1', 'aim1', 's1:main', 'confirmatory', 'tier1_curated', "
                "'bulk_de', 'operator_acknowledged_L1', '{\"l\":1}', ?, 0, 'now')",
                (p_l1_sha,),
            )
            c.execute(
                "INSERT INTO runs (run_id, session_id, plan_id, plan_sha256, status, backend, "
                "tasks_json, receipt_json, receipt_sha256, evidence_tier, "
                "clinical_release_allowed, created_at, updated_at) VALUES "
                "('r_l1', 's1', 'p_l1', ?, 'completed', 'tier1_python', '[]', '{}', ?, 'L1', "
                "0, 'now', 'now')",
                (p_l1_sha, "e" * 64),
            )
            c.execute(
                "INSERT INTO critic_reviews (review_id, session_id, aim_id, run_id, verdict, "
                "claim_tier, stale, report_json, report_sha256, created_at) VALUES "
                "('rev_l1', 's1', 'aim1', 'r_l1', 'PASS', 'L2', 0, '{}', ?, 'now')",
                ("f" * 64,),
            )
        transition_aim(
            ledger, session_id="s1", aim_id="aim1", target_state="E5", plan_id="p_single"
        )
        with pytest.raises(ValueError, match="calibrated_L2"):
            transition_aim(
                ledger,
                session_id="s1",
                aim_id="aim1",
                target_state="E6",
                run_id="r_l1",
                review_id="rev_l1",
                requested_tier="L2",
            )


def _seed_chained_custody_db(db_path: Path) -> CustodyLedger:
    """Create a valid, chained ledger containing confirmatory/exploratory plans, runs, reviews."""
    ledger = CustodyLedger(db_path, workspace_mode="public_only")
    ledger.create_session(session_id="s1", title="Audit", workspace_mode="public_only")
    propose_aim(
        ledger,
        session_id="s1",
        branch_id="s1:main",
        aim_id="a1",
        kind="bulk_de",
        question="Primary aim",
        estimand="log2FC",
        claim_type="differential_expression",
        definition={},
    )
    p_conf = {
        "plan_id": "p_conf",
        "session_id": "s1",
        "aim_id": "a1",
        "branch_id": "s1:main",
        "purpose": "confirmatory",
        "execution_lane": "tier1_curated",
        "kernel_id": "bulk_de",
        "design_regime": "two_arm_independent_counts",
    }
    p_conf_sha = sha256_json(p_conf)
    p_exp = {
        "plan_id": "p_exp",
        "session_id": "s1",
        "aim_id": None,
        "branch_id": "s1:main",
        "purpose": "exploratory",
        "execution_lane": "tier1_curated",
        "kernel_id": "bulk_de",
        "design_regime": "uncalibrated_exploratory",
    }
    p_exp_sha = sha256_json(p_exp)
    r_conf_rec = {
        "schema_version": "devharness.receipt/2",
        "run_id": "r_conf",
        "plan_id": "p_conf",
        "session_id": "s1",
        "aim_id": "a1",
        "status": "completed",
        "calibration_status": "calibrated_L2",
        "evidence_tier": "L2",
        "clinical_release_allowed": False,
    }
    r_conf_sha = sha256_json(r_conf_rec)
    r_abst_rec = {
        "schema_version": "devharness.receipt/2",
        "run_id": "r_abst",
        "plan_id": "p_exp",
        "session_id": "s1",
        "aim_id": None,
        "status": "abstained",
        "calibration_status": "uncalibrated_L1",
        "evidence_tier": "none",
        "clinical_release_allowed": False,
    }
    r_abst_sha = sha256_json(r_abst_rec)
    rev_veto = {
        "review_id": "rev_veto",
        "verdict": "VETO",
        "claim_tier": "none",
        "holds": ["L3_external_cohort_must_use_independent_expression_input"],
        "clinical_release_allowed": False,
    }
    rev_veto_sha = sha256_json(rev_veto)

    with ledger.transaction() as c:
        c.execute(
            "INSERT INTO plans (plan_id, session_id, aim_id, branch_id, purpose, "
            "execution_lane, kernel_id, calibration_status, plan_json, plan_sha256, "
            "clinical_release_allowed, created_at) VALUES "
            "('p_conf', 's1', 'a1', 's1:main', 'confirmatory', 'tier1_curated', 'bulk_de', "
            "'calibrated_L2', ?, ?, 0, 'now')",
            (canonical_json_str(p_conf), p_conf_sha),
        )
        ledger.append_event(
            c,
            session_id="s1",
            kind="plan_frozen",
            payload={
                "plan_id": "p_conf",
                "plan_sha256": p_conf_sha,
                "kernel_id": "bulk_de",
                "aim_id": "a1",
                "purpose": "confirmatory",
                "calibration_status": "calibrated_L2",
            },
        )
        c.execute(
            "INSERT INTO plans (plan_id, session_id, aim_id, branch_id, purpose, "
            "execution_lane, kernel_id, calibration_status, plan_json, plan_sha256, "
            "clinical_release_allowed, created_at) VALUES "
            "('p_exp', 's1', NULL, 's1:main', 'exploratory', 'tier1_curated', 'bulk_de', "
            "'uncalibrated_L1', ?, ?, 0, 'now')",
            (canonical_json_str(p_exp), p_exp_sha),
        )
        ledger.append_event(
            c,
            session_id="s1",
            kind="plan_auto_recorded",
            payload={
                "plan_id": "p_exp",
                "plan_sha256": p_exp_sha,
                "aim_id": None,
                "purpose": "exploratory",
                "calibration_status": "uncalibrated_L1",
            },
        )
        c.execute(
            "INSERT INTO runs (run_id, session_id, plan_id, plan_sha256, status, backend, "
            "tasks_json, receipt_json, receipt_sha256, evidence_tier, "
            "clinical_release_allowed, created_at, updated_at) VALUES "
            "('r_conf', 's1', 'p_conf', ?, 'completed', 'tier1_python', '[]', ?, ?, 'L2', "
            "0, 'now', 'now')",
            (p_conf_sha, canonical_json_str(r_conf_rec), r_conf_sha),
        )
        ledger.append_event(
            c,
            session_id="s1",
            kind="run_completed",
            payload={
                "run_id": "r_conf",
                "plan_id": "p_conf",
                "plan_sha256": p_conf_sha,
                "receipt_sha256": r_conf_sha,
                "status": "completed",
                "evidence_tier": "L2",
            },
        )
        c.execute(
            "INSERT INTO runs (run_id, session_id, plan_id, plan_sha256, status, backend, "
            "tasks_json, receipt_json, receipt_sha256, evidence_tier, "
            "clinical_release_allowed, created_at, updated_at) VALUES "
            "('r_abst', 's1', 'p_exp', ?, 'failed', 'tier1_python', '[]', ?, ?, 'none', "
            "0, 'now', 'now')",
            (p_exp_sha, canonical_json_str(r_abst_rec), r_abst_sha),
        )
        ledger.append_event(
            c,
            session_id="s1",
            kind="run_abstained",
            payload={
                "run_id": "r_abst",
                "plan_id": "p_exp",
                "plan_sha256": p_exp_sha,
                "receipt_sha256": r_abst_sha,
                "status": "abstained",
                "evidence_tier": "none",
            },
        )
        c.execute(
            "INSERT INTO critic_reviews (review_id, session_id, aim_id, run_id, verdict, "
            "claim_tier, stale, report_json, report_sha256, created_at) VALUES "
            "('rev_veto', 's1', 'a1', 'r_conf', 'VETO', 'none', 0, ?, ?, 'now')",
            (canonical_json_str(rev_veto), rev_veto_sha),
        )
        ledger.append_event(
            c,
            session_id="s1",
            kind="critic_reviewed",
            payload={
                "review_id": "rev_veto",
                "aim_id": "a1",
                "run_id": "r_conf",
                "verdict": "VETO",
                "claim_tier": "none",
                "report_sha256": rev_veto_sha,
            },
        )
    ok, _cnt, _head = ledger.verify_chain()
    assert ok is True
    return ledger


def test_verify_chain_catches_all_four_offline_sqlite_tamper_vectors() -> None:
    # 1. TAMPER-3: Offline critic_reviews VETO -> PASS/L3 with recomputed report_sha256
    with tempfile.TemporaryDirectory(prefix="dh_t3_") as tmpdir:
        db = Path(tmpdir).resolve() / "t3.sqlite3"
        ledger = _seed_chained_custody_db(db)
        forged_rep = {
            "review_id": "rev_veto",
            "verdict": "PASS",
            "claim_tier": "L3",
            "holds": [],
            "clinical_release_allowed": False,
        }
        forged_sha = sha256_json(forged_rep)
        conn = sqlite3.connect(db)
        try:
            trig_sql = str(
                conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type='trigger' "
                    "AND name='critic_reviews_monotonic_stale'"
                ).fetchone()[0]
            )
            with conn:
                conn.execute("DROP TRIGGER critic_reviews_monotonic_stale")
                conn.execute(
                    "UPDATE critic_reviews SET verdict='PASS', claim_tier='L3', "
                    "report_json=?, report_sha256=? WHERE review_id='rev_veto'",
                    (canonical_json_str(forged_rep), forged_sha),
                )
                conn.execute(trig_sql)
        finally:
            conn.close()
        with pytest.raises(ValueError, match="disagrees with chained critic_reviewed event"):
            ledger.verify_chain()

    # 2. TAMPER-4: Offline runs evidence_tier='L3' + rewritten receipt_json & recomputed sha256
    with tempfile.TemporaryDirectory(prefix="dh_t4_") as tmpdir:
        db = Path(tmpdir).resolve() / "t4.sqlite3"
        ledger = _seed_chained_custody_db(db)
        conn = sqlite3.connect(db)
        try:
            trig_sql = str(
                conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type='trigger' "
                    "AND name='runs_no_update_terminal'"
                ).fetchone()[0]
            )
            raw_rec = parse_strict_json(
                str(
                    conn.execute("SELECT receipt_json FROM runs WHERE run_id='r_conf'").fetchone()[
                        0
                    ]
                )
            )
            assert isinstance(raw_rec, dict)
            raw_rec["evidence_tier"] = "L3"
            forged_rec_sha = sha256_json(raw_rec)
            with conn:
                conn.execute("DROP TRIGGER runs_no_update_terminal")
                conn.execute(
                    "UPDATE runs SET evidence_tier='L3', receipt_json=?, receipt_sha256=? "
                    "WHERE run_id='r_conf'",
                    (canonical_json_str(raw_rec), forged_rec_sha),
                )
                conn.execute(trig_sql)
        finally:
            conn.close()
        with pytest.raises(ValueError, match="disagrees with chained run_completed event"):
            ledger.verify_chain()

    # 3. TAMPER-5: Offline plans exploratory -> confirmatory (both column-only and full rewrite)
    with tempfile.TemporaryDirectory(prefix="dh_t5a_") as tmpdir:
        db = Path(tmpdir).resolve() / "t5a.sqlite3"
        ledger = _seed_chained_custody_db(db)
        conn = sqlite3.connect(db)
        try:
            trig_sql = str(
                conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type='trigger' AND name='plans_no_update'"
                ).fetchone()[0]
            )
            with conn:
                conn.execute("DROP TRIGGER plans_no_update")
                conn.execute(
                    "UPDATE plans SET purpose='confirmatory', calibration_status='calibrated_L2', "
                    "aim_id='a1' WHERE plan_id='p_exp'"
                )
                conn.execute(trig_sql)
        finally:
            conn.close()
        with pytest.raises(ValueError, match="Plan columns disagree with plan_json"):
            ledger.verify_chain()

    with tempfile.TemporaryDirectory(prefix="dh_t5b_") as tmpdir:
        db = Path(tmpdir).resolve() / "t5b.sqlite3"
        ledger = _seed_chained_custody_db(db)
        forged_plan = {
            "plan_id": "p_exp",
            "session_id": "s1",
            "aim_id": "a1",
            "branch_id": "s1:main",
            "purpose": "confirmatory",
            "execution_lane": "tier1_curated",
            "kernel_id": "bulk_de",
            "design_regime": "two_arm_independent_counts",
        }
        forged_plan_sha = sha256_json(forged_plan)
        conn = sqlite3.connect(db)
        try:
            trig_sql = str(
                conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type='trigger' AND name='plans_no_update'"
                ).fetchone()[0]
            )
            with conn:
                conn.execute("DROP TRIGGER plans_no_update")
                conn.execute(
                    "UPDATE plans SET purpose='confirmatory', calibration_status='calibrated_L2', "
                    "aim_id='a1', plan_json=?, plan_sha256=? WHERE plan_id='p_exp'",
                    (canonical_json_str(forged_plan), forged_plan_sha),
                )
                conn.execute(trig_sql)
        finally:
            conn.close()
        with pytest.raises(ValueError, match="Confirmatory plan missing chained plan_frozen event"):
            ledger.verify_chain()

    # 4. TAMPER-6: Forged trigger bodies (no-op SELECT 1 and comment-masked RAISE)
    for forged_trigger in (
        "CREATE TRIGGER events_no_delete BEFORE DELETE ON events BEGIN SELECT 1; END",
        "CREATE TRIGGER events_no_delete BEFORE DELETE ON events "
        "BEGIN /* SELECT RAISE(ABORT, 'append-only ledger'); */ SELECT 1; END",
    ):
        with tempfile.TemporaryDirectory(prefix="dh_t6_") as tmpdir:
            db = Path(tmpdir).resolve() / "t6.sqlite3"
            ledger = _seed_chained_custody_db(db)
            conn = sqlite3.connect(db)
            try:
                with conn:
                    conn.execute("DROP TRIGGER events_no_delete")
                    conn.execute(forged_trigger)
            finally:
                conn.close()
            with pytest.raises(ValueError, match="Tampered custody immutability trigger SQL"):
                ledger.verify_chain()

    # 5. Additional custody tampering checks: frozen calibration_status, un-invalidation,
    # and unchained critic_reviews/runs/plans row injection.
    with tempfile.TemporaryDirectory(prefix="dh_t_extra_") as tmpdir:
        db = Path(tmpdir).resolve() / "extra.sqlite3"
        ledger = _seed_chained_custody_db(db)
        propagate_invalidation(
            ledger,
            session_id="s1",
            seeds=[("critic_review", "rev_veto", "claim")],
            reason="mark stale",
        )
        assert ledger.verify_chain()[0] is True
        conn = sqlite3.connect(db)
        try:
            trig_sql = str(
                conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type='trigger' "
                    "AND name='critic_reviews_monotonic_stale'"
                ).fetchone()[0]
            )
            with conn:
                conn.execute("DROP TRIGGER critic_reviews_monotonic_stale")
                conn.execute("UPDATE critic_reviews SET stale = 0 WHERE review_id = 'rev_veto'")
                conn.execute(trig_sql)
        finally:
            conn.close()
        with pytest.raises(ValueError, match="stale flag tampered"):
            ledger.verify_chain()

    with tempfile.TemporaryDirectory(prefix="dh_t_cal_") as tmpdir:
        db = Path(tmpdir).resolve() / "cal.sqlite3"
        ledger = _seed_chained_custody_db(db)
        conn = sqlite3.connect(db)
        try:
            trig_sql = str(
                conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type='trigger' AND name='plans_no_update'"
                ).fetchone()[0]
            )
            with conn:
                conn.execute("DROP TRIGGER plans_no_update")
                conn.execute(
                    "UPDATE plans SET calibration_status = 'uncalibrated_L1' "
                    "WHERE plan_id = 'p_conf'"
                )
                conn.execute(trig_sql)
        finally:
            conn.close()
        with pytest.raises(ValueError, match="calibration_status disagrees with chained event"):
            ledger.verify_chain()

    with tempfile.TemporaryDirectory(prefix="dh_t_orphan_") as tmpdir:
        db = Path(tmpdir).resolve() / "orphan.sqlite3"
        ledger = _seed_chained_custody_db(db)
        rogue_rep = {
            "review_id": "rev_rogue",
            "verdict": "PASS",
            "claim_tier": "L3",
            "holds": [],
            "clinical_release_allowed": False,
        }
        conn = sqlite3.connect(db)
        try:
            with conn:
                conn.execute(
                    "INSERT INTO critic_reviews (review_id, session_id, aim_id, run_id, verdict, "
                    "claim_tier, stale, report_json, report_sha256, created_at) VALUES "
                    "('rev_rogue', 's1', 'a1', 'r_conf', 'PASS', 'L3', 0, ?, ?, 'now')",
                    (canonical_json_str(rogue_rep), sha256_json(rogue_rep)),
                )
        finally:
            conn.close()
        with pytest.raises(ValueError, match="missing chained critic_reviewed event"):
            ledger.verify_chain()


def test_workspace_policy_blocks_daemon_dir_symlink_and_missing_ledger_meta_conflict() -> None:
    # P1-2: Symlinked .devharness-daemon directory must fail closed in load_workspace_policy
    with tempfile.TemporaryDirectory(prefix="dh_pol_sym_") as tmpdir:
        base = Path(tmpdir).resolve()
        ws = base / "ws"
        init_workspace_policy(ws, "public_only")
        evil_dir = base / "evil_daemon_dir"
        evil_dir.mkdir(mode=0o700)
        CustodyLedger(evil_dir / "devharness.sqlite3", workspace_mode="public_only")
        os.symlink(evil_dir, ws / ".devharness-daemon")
        assert (ws / ".devharness-daemon").is_symlink()
        assert not (ws / ".devharness-daemon" / "devharness.sqlite3").is_symlink()
        with pytest.raises(WorkspacePolicyError, match="symlink"):
            load_workspace_policy(ws)

    # Dangling .devharness-daemon symlink and symlinked -wal sidecar also fail closed
    with tempfile.TemporaryDirectory(prefix="dh_pol_dangling_") as tmpdir:
        base = Path(tmpdir).resolve()
        ws = base / "ws"
        init_workspace_policy(ws, "public_only")
        os.symlink(base / "does_not_exist", ws / ".devharness-daemon")
        with pytest.raises(WorkspacePolicyError, match="symlink"):
            load_workspace_policy(ws)

    with tempfile.TemporaryDirectory(prefix="dh_pol_wal_") as tmpdir:
        base = Path(tmpdir).resolve()
        ws = base / "ws"
        init_workspace_policy(ws, "public_only")
        CustodyLedger(
            ws / ".devharness-daemon" / "devharness.sqlite3", workspace_mode="public_only"
        )
        wal_path = ws / ".devharness-daemon" / "devharness.sqlite3-wal"
        if wal_path.exists():
            wal_path.unlink()
        outside_wal = base / "outside.wal"
        outside_wal.write_bytes(b"")
        os.symlink(outside_wal, wal_path)
        with pytest.raises(WorkspacePolicyError, match="symlink"):
            load_workspace_policy(ws)

    # P2-1: Missing ledger_meta table must NOT skip sessions.workspace_mode cross-check
    with tempfile.TemporaryDirectory(prefix="dh_pol_nometa_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        daemon_dir = ws / ".devharness-daemon"
        daemon_dir.mkdir(mode=0o700)
        db = daemon_dir / "devharness.sqlite3"
        conn = sqlite3.connect(db)
        try:
            with conn:
                conn.execute(
                    "CREATE TABLE sessions ("
                    "session_id TEXT PRIMARY KEY, title TEXT NOT NULL, "
                    "workspace_mode TEXT NOT NULL)"
                )
                conn.execute(
                    "INSERT INTO sessions VALUES ('s_priv', 'Clinical', 'private_offline')"
                )
        finally:
            conn.close()
        os.chmod(db, 0o600)
        with pytest.raises(WorkspacePolicyError, match="recorded session mode"):
            load_workspace_policy(ws)


def test_propagate_invalidation_preserves_e_abstain_state() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_abstain_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        ledger = CustodyLedger(
            ws / ".devharness-daemon" / "devharness.sqlite3", workspace_mode="public_only"
        )
        ledger.create_session(session_id="s1", title="Abstain", workspace_mode="public_only")
        propose_aim(
            ledger,
            session_id="s1",
            branch_id="s1:main",
            aim_id="aim_abstain",
            kind="bulk_de",
            question="Confounded comparison",
            estimand="log2FC",
            claim_type="differential_expression",
            definition={},
        )
        transition_aim(
            ledger,
            session_id="s1",
            aim_id="aim_abstain",
            target_state="E_ABSTAIN",
            outcome=calibrated_abstention(
                reason_code="CONFOUNDED_DESIGN",
                explanation="batch confounded with arm",
                blocking_gates=["design_rank"],
            ),
            reason="confounded",
        )
        with ledger.transaction() as c:
            add_dependency_edge(
                c,
                session_id="s1",
                source_kind="literature",
                source_id="pmid_12345",
                target_kind="aim",
                target_id="aim_abstain",
                edge_use="claim",
            )
            add_dependency_edge(
                c,
                session_id="s1",
                source_kind="artifact",
                source_id="art_1",
                target_kind="aim",
                target_id="aim_abstain",
                edge_use="compute",
            )

        propagate_invalidation(
            ledger,
            session_id="s1",
            seeds=[("literature", "pmid_12345", "claim")],
            reason="retracted paper",
        )
        with ledger.transaction() as c:
            row_after_claim = c.execute(
                "SELECT epistemic_state, claim_tier, disposition FROM aims "
                "WHERE session_id = 's1' AND aim_id = 'aim_abstain'"
            ).fetchone()
        assert row_after_claim is not None
        assert str(row_after_claim["epistemic_state"]) == "E_ABSTAIN"
        assert str(row_after_claim["claim_tier"]) == "none"
        assert str(row_after_claim["disposition"]) == "abstained"

        propagate_invalidation(
            ledger,
            session_id="s1",
            seeds=[("artifact", "art_1", "compute")],
            reason="upstream artifact changed",
        )
        with ledger.transaction() as c:
            row_after_compute = c.execute(
                "SELECT epistemic_state, claim_tier, disposition FROM aims "
                "WHERE session_id = 's1' AND aim_id = 'aim_abstain'"
            ).fetchone()
        assert row_after_compute is not None
        assert str(row_after_compute["epistemic_state"]) == "E_ABSTAIN"
        assert str(row_after_compute["claim_tier"]) == "none"
        assert str(row_after_compute["disposition"]) == "abstained"
