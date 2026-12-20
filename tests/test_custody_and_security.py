"""Security & custody tests: finite JSON, POSIX fd, Ed25519, DAG, SQLite WAL, and epistemic."""

from __future__ import annotations

import base64
import json
import os
import sqlite3
import tempfile
from contextlib import closing
from datetime import timedelta
from pathlib import Path
from typing import Any, Literal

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
    init_trust_store,
    sign_approval,
    validate_public_point,
    verify_approval,
    verify_dual_approvals,
)
from devharness.interfaces.workspace_ops import WorkspaceKernelService
from devharness.runtime.daemon import DaemonStartupConfig, WorkspaceDaemon
from devharness.runtime.executor import ExecutionRequest, RuntimeExecutor


class _L1Workflow:
    """Exercise real custody, execution and review with disposable synthetic table rows."""

    def __init__(self, ws: Path) -> None:
        self.keys: list[tuple[str, TrustedSigner]] = []
        for role in ("author", "reviewer"):
            private, public = generate_ed25519_keypair()
            signer = TrustedSigner(key_id=role, role=role, subject_id=role, public_key_pem=public)
            self.keys.append((private, signer))
        self.trusted = {k.key_id: k for _, k in self.keys}
        init_trust_store(ws, list(self.trusted.values()))
        self.daemon = WorkspaceDaemon(
            workspace=ws,
            mode="mcp_public",
            startup_config=DaemonStartupConfig(mode="mcp_public", session_secret="x" * 32),
        )
        self.ledger = self.daemon.ledger
        self.service = WorkspaceKernelService(
            workspace=ws, ledger=self.ledger, dag=self.daemon.dag, outputs_dir=ws / "results"
        )
        self.executor = RuntimeExecutor(
            workspace=ws,
            ledger=self.ledger,
            dag=self.daemon.dag,
            policy=self.daemon.policy,
            tier1_handlers={"bulk_de": self._synthetic_table},
        )

    def close(self) -> None:
        self.daemon.close()

    def _synthetic_table(self) -> dict[str, Any]:
        tid, _, digest = self.service.save_result_table(
            "synthetic",
            [
                dict(
                    feature_id="fixture",
                    status="estimated",
                    effect=0.0,
                    se=1.0,
                    p_value=1.0,
                    q_value=1.0,
                )
            ],
            session_id="s1",
        )
        return dict(
            table_id=tid,
            table_sha256=digest,
            model="gaussian_ols",
            measurement_class="continuous_normalized",
            count_1_verified=False,
        )

    def run(self, aim: str, plan: str) -> str:
        request = ExecutionRequest(
            session_id="s1",
            branch_id="s1:main",
            plan_id=plan,
            aim_id=aim,
            purpose="confirmatory",
            execution_lane="tier1_curated",
            kernel_id="bulk_de",
            operator_acknowledged_l1=True,
        )
        frozen = self.executor.freeze_plan(request)
        assert frozen["calibration_status"] == "operator_acknowledged_L1"
        with self.ledger.transaction() as conn:
            revision = int(
                conn.execute("SELECT revision FROM sessions WHERE session_id='s1'").fetchone()[0]
            )
        for index, (private, signer) in enumerate(self.keys):
            payload = build_approval_payload(
                plan_id=plan,
                session_id="s1",
                plan_sha256=frozen["plan_sha256"],
                revision=revision,
                signer=signer,
            )
            self.daemon.record_signed_approval(
                session_id="s1",
                plan_id=plan,
                plan_sha256=frozen["plan_sha256"],
                approval=sign_approval(payload, private),
                trusted_signers=self.trusted,
            )
            if index == 0:
                with pytest.raises(PermissionError, match="dual verified"):
                    transition_aim(
                        self.ledger, session_id="s1", aim_id=aim, target_state="E5", plan_id=plan
                    )
        approved = transition_aim(
            self.ledger, session_id="s1", aim_id=aim, target_state="E5", plan_id=plan
        )
        assert approved["claim_tier"] == "L1"
        result = self.executor.execute_tier1(request)
        assert result.status == "completed" and result.evidence_tier == "L1"
        assert result.calibration_status == "operator_acknowledged_L1"
        return result.run_id

    def seal(self, aim: str, run: str) -> str:
        review = self.service.run_critic_review(
            session_id="s1",
            aim_id=aim,
            run_id=run,
            claim_type="differential_expression",
            requested_tier="L1",
        )
        assert review["verdict"] == "PASS" and review["claim_tier"] == "L1"
        assert not review["holds"] and review["clinical_release_allowed"] is False
        rid = str(review["review_id"])
        with pytest.raises(ValueError, match="v2_prospective_authority_retired"):
            transition_aim(
                self.ledger,
                session_id="s1",
                aim_id=aim,
                target_state="E6",
                run_id=run,
                review_id=rid,
                requested_tier="L2",
            )
        with pytest.raises(ValueError, match="E6 plan does not match completed run"):
            transition_aim(
                self.ledger,
                session_id="s1",
                aim_id=aim,
                target_state="E6",
                plan_id="p_other",
                run_id=run,
                review_id=rid,
                requested_tier="L1",
            )
        sealed = transition_aim(
            self.ledger,
            session_id="s1",
            aim_id=aim,
            target_state="E6",
            run_id=run,
            review_id=rid,
            requested_tier="L1",
        )
        assert sealed["claim_tier"] == "L1" and sealed["disposition"] == "sealed"
        assert self.ledger.verify_chain()[0] and self.daemon.dag.verify_root()[0]
        return rid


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
        with ledger.transaction() as c:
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
        with closing(_L1Workflow(ws)) as flow:
            run = flow.run("aim1", "p1")
            flow.seal("aim1", run)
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

        with closing(_L1Workflow(ws)) as flow:
            run = flow.run("aim1", "p_single")
            tiers: tuple[Literal["L2", "L3"], ...] = ("L2", "L3")
            for tier in tiers:
                veto = flow.service.run_critic_review(
                    session_id="s1",
                    aim_id="aim1",
                    run_id=run,
                    claim_type="differential_expression",
                    requested_tier=tier,
                )
                assert veto["verdict"] == "VETO" and veto["claim_tier"] == "none"
                assert "v2_prospective_authority_retired" in veto["holds"]
                with pytest.raises(ValueError, match="v2_prospective_authority_retired"):
                    transition_aim(
                        ledger,
                        session_id="s1",
                        aim_id="aim1",
                        target_state="E6",
                        run_id=run,
                        review_id=veto["review_id"],
                        requested_tier=tier,
                    )
            flow.seal("aim1", run)


def _restore_ledger(db_path: Path, name: str, digest: str) -> CustodyLedger:
    """Restore a disposable copy of an original synthetic tamper control.

    Captured at 25811ee3e43d78551d3f6c6d7d448edf0a142c01, tests/test_custody_and_security.py
    SHA-256 f257dbff09391e904328266cb2007165c6f87dd83a5e806fc6dd0b5727953f50.
    Preserve the L2 and VETO rows without issuing any new calibrated records.
    """
    import gzip
    from hashlib import sha256

    archive = Path(__file__).parent / "v3/t04" / name
    data = gzip.decompress(archive.read_bytes())
    assert sha256(data).hexdigest() == digest
    with db_path.open("xb") as handle:
        handle.write(data)
    db_path.chmod(0o600)
    return CustodyLedger(db_path, workspace_mode="public_only")


def _seed_chained_custody_db(db_path: Path) -> CustodyLedger:
    ledger = _restore_ledger(
        db_path,
        "legacy-ledger.sqlite3.gz",
        "9929a214e25c5c7a0b4bec9ef79f5124ff998f46e7162e9aa5fef0d871659442",
    )
    assert ledger.verify_chain() == (
        True,
        7,
        "e43375c5a44c08af852039c020b13325d9135c92c5194a3a48f7a7d72f9602b4",
    )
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
        assert ledger.verify_chain()[0] is True


def _seed_signed_dual_approvals(
    ledger: CustodyLedger,
    *,
    session_id: str,
    plan_id: str,
    plan_sha256: str,
    id_prefix: str = "app",
) -> list[dict[str, object]]:
    priv_a, pub_a = generate_ed25519_keypair()
    priv_r, pub_r = generate_ed25519_keypair()
    signer_a = TrustedSigner(
        key_id=f"{id_prefix}-ka", subject_id="alice", role="author", public_key_pem=pub_a
    )
    signer_r = TrustedSigner(
        key_id=f"{id_prefix}-kr", subject_id="bob", role="reviewer", public_key_pem=pub_r
    )
    receipts = verify_dual_approvals(
        plan_sha256=plan_sha256,
        plan_id=plan_id,
        session_id=session_id,
        approvals=[
            sign_approval(
                build_approval_payload(
                    plan_sha256=plan_sha256,
                    plan_id=plan_id,
                    session_id=session_id,
                    revision=1,
                    signer=signer_a,
                ),
                priv_a,
            ),
            sign_approval(
                build_approval_payload(
                    plan_sha256=plan_sha256,
                    plan_id=plan_id,
                    session_id=session_id,
                    revision=1,
                    signer=signer_r,
                ),
                priv_r,
            ),
        ],
        signers=[signer_a, signer_r],
    )
    out: list[dict[str, object]] = []
    with ledger.transaction() as c:
        for idx, rec in enumerate(receipts, start=1):
            app_id = f"{id_prefix}_{idx}"
            ev_seq, _ = ledger.append_event(
                c,
                session_id=session_id,
                kind="approval_verified",
                payload={
                    "approval_id": app_id,
                    "plan_id": plan_id,
                    "plan_sha256": plan_sha256,
                    "role": rec["role"],
                    "signer_id": rec["signer_id"],
                    "key_id": rec["key_id"],
                    "public_key_sha256": rec["public_key_sha256"],
                    "nonce": rec["nonce"],
                    "signature": rec["signature"],
                    "approval_sha256": rec["approval_sha256"],
                },
            )
            c.execute(
                "INSERT INTO approvals (approval_id, plan_id, plan_sha256, role, key_id, "
                "signer_id, public_key_sha256, nonce, approval_sha256, signature, "
                "payload_json, verified_at, event_seq) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'now', ?)",
                (
                    app_id,
                    plan_id,
                    plan_sha256,
                    rec["role"],
                    rec["key_id"],
                    rec["signer_id"],
                    rec["public_key_sha256"],
                    rec["nonce"],
                    rec["approval_sha256"],
                    rec["signature"],
                    rec["payload_json"],
                    ev_seq,
                ),
            )
            out.append({"approval_id": app_id, **rec})
    return out


def test_p0_2_trigger_lexer_comment_injection_and_table_ddl_hardening() -> None:
    # 1. Lexer-differential comment injection (`-- /*\nWHEN 0\n-- */` / `AND 0`) on EVERY trigger
    with tempfile.TemporaryDirectory(prefix="dh_p02_all_") as tmpdir:
        db = Path(tmpdir).resolve() / "p02.sqlite3"
        ledger = _seed_chained_custody_db(db)
        conn = sqlite3.connect(db)
        try:
            all_trigs = conn.execute(
                "SELECT name, sql FROM sqlite_master WHERE type='trigger' ORDER BY name ASC"
            ).fetchall()
        finally:
            conn.close()
        assert len(all_trigs) >= 16

        for name, orig_sql in all_trigs:
            orig = str(orig_sql)
            if "WHEN " in orig:
                forged = orig.replace("BEGIN ", "\n-- /*\nAND 0\n-- */\nBEGIN ", 1)
            else:
                forged = orig.replace("BEGIN ", "\n-- /*\nWHEN 0\n-- */\nBEGIN ", 1)
            conn = sqlite3.connect(db)
            try:
                with conn:
                    conn.execute(f'DROP TRIGGER "{name}"')
                    conn.execute(forged)
            finally:
                conn.close()
            with pytest.raises(ValueError, match="Tampered custody immutability trigger SQL"):
                ledger.verify_chain()
            # Restore canonical trigger before testing the next trigger
            conn = sqlite3.connect(db)
            try:
                with conn:
                    conn.execute(f'DROP TRIGGER "{name}"')
                    conn.execute(orig)
            finally:
                conn.close()
        assert ledger.verify_chain()[0] is True

    # 2. Case tampering inside single-quoted string literal of runs_no_update_terminal fails closed
    with tempfile.TemporaryDirectory(prefix="dh_p02_case_") as tmpdir:
        db = Path(tmpdir).resolve() / "case.sqlite3"
        ledger = _seed_chained_custody_db(db)
        conn = sqlite3.connect(db)
        try:
            with conn:
                conn.execute("DROP TRIGGER runs_no_update_terminal")
                conn.execute(
                    "CREATE TRIGGER runs_no_update_terminal BEFORE UPDATE ON runs "
                    "WHEN OLD.status IN ('COMPLETED', 'FAILED', 'CANCELLED') "
                    "BEGIN SELECT RAISE(ABORT, 'terminal run is immutable'); END"
                )
        finally:
            conn.close()
        with pytest.raises(ValueError, match="Tampered custody immutability trigger SQL"):
            ledger.verify_chain()

    # 3. Extra rogue trigger and SQL comment in table DDL both fail closed
    with tempfile.TemporaryDirectory(prefix="dh_p02_extra_") as tmpdir:
        db = Path(tmpdir).resolve() / "extra.sqlite3"
        ledger = _seed_chained_custody_db(db)
        conn = sqlite3.connect(db)
        try:
            with conn:
                conn.execute("CREATE TRIGGER rogue_extra AFTER INSERT ON aims BEGIN SELECT 1; END")
        finally:
            conn.close()
        with pytest.raises(ValueError, match="Unexpected non-canonical custody triggers"):
            ledger.verify_chain()

    with tempfile.TemporaryDirectory(prefix="dh_p02_tblcomment_") as tmpdir:
        db = Path(tmpdir).resolve() / "tblc.sqlite3"
        ledger = _seed_chained_custody_db(db)
        conn = sqlite3.connect(db)
        try:
            with conn:
                conn.execute("PRAGMA foreign_keys = OFF")
                orig_sessions = str(
                    conn.execute(
                        "SELECT sql FROM sqlite_master WHERE type='table' AND name='sessions'"
                    ).fetchone()[0]
                )
                commented_sessions = orig_sessions.replace(
                    "CREATE TABLE sessions (",
                    "CREATE TABLE sessions (\n-- injected comment\n",
                    1,
                )
                conn.execute("ALTER TABLE sessions RENAME TO sessions_old")
                conn.execute(commented_sessions)
                conn.execute("INSERT INTO sessions SELECT * FROM sessions_old")
                conn.execute("DROP TABLE sessions_old")
        finally:
            conn.close()
        with pytest.raises(ValueError, match="Tampered custody table DDL for 'sessions'"):
            ledger.verify_chain()

    # 4. Weakened CHECK constraints on plans, runs, and critic_reviews all fail closed
    for tbl, old_frag, new_frag in (
        ("plans", "CHECK(clinical_release_allowed = 0)", ""),
        ("runs", "'L3'", "'L3', 'L4'"),
        ("critic_reviews", "'L3'", "'L3', 'L4'"),
    ):
        with tempfile.TemporaryDirectory(prefix=f"dh_p02_{tbl}_") as tmpdir:
            db = Path(tmpdir).resolve() / f"{tbl}.sqlite3"
            ledger = _seed_chained_custody_db(db)
            conn = sqlite3.connect(db)
            try:
                trigs = conn.execute(
                    "SELECT name, sql FROM sqlite_master WHERE type='trigger' AND tbl_name = ?",
                    (tbl,),
                ).fetchall()
                orig_ddl = str(
                    conn.execute(
                        "SELECT sql FROM sqlite_master WHERE type='table' AND name = ?",
                        (tbl,),
                    ).fetchone()[0]
                )
                assert old_frag in orig_ddl
                weak_ddl = orig_ddl.replace(old_frag, new_frag, 1)
                with conn:
                    conn.execute("PRAGMA foreign_keys = OFF")
                    for tname, _tsql in trigs:
                        conn.execute(f'DROP TRIGGER "{tname}"')
                    conn.execute(f'ALTER TABLE "{tbl}" RENAME TO "{tbl}_old"')
                    conn.execute(weak_ddl)
                    conn.execute(f'INSERT INTO "{tbl}" SELECT * FROM "{tbl}_old"')
                    conn.execute(f'DROP TABLE "{tbl}_old"')
                    for _tname, tsql in trigs:
                        conn.execute(str(tsql))
            finally:
                conn.close()
            with pytest.raises(ValueError, match=f"Tampered custody table DDL for '{tbl}'"):
                ledger.verify_chain()


def test_p0_3_artifacts_and_lineage_tamper_detection() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_p03_") as tmpdir:
        db = Path(tmpdir).resolve() / "p03.sqlite3"
        ledger = CustodyLedger(db, workspace_mode="private_offline")
        ledger.create_session(session_id="s1", title="Artifacts", workspace_mode="private_offline")
        ledger.register_artifact(
            artifact_id="art_parent",
            session_id="s1",
            relative_path="data/norm.csv",
            sha256="1" * 64,
            fmt="csv",
            measurement_class="continuous_normalized",
            count_1_verified=False,
            tainted_noncount=True,
            privacy_class="private",
            source_lane="intake",
            metadata={"cohort": "raw"},
        )
        ledger.register_artifact(
            artifact_id="art_child",
            session_id="s1",
            relative_path="out/de.parquet",
            sha256="2" * 64,
            fmt="parquet",
            measurement_class="derived_result",
            count_1_verified=False,
            tainted_noncount=True,
            privacy_class="private",
            source_lane="tier1_curated",
            metadata={"effect_sign": "negative"},
            parents=(("art_parent", "input_matrix"),),
        )
        assert ledger.verify_chain()[0] is True

        # Live UPDATE artifacts & DELETE artifact_lineage blocked by triggers
        conn = sqlite3.connect(db)
        try:
            with pytest.raises(sqlite3.DatabaseError, match="append-only ledger"):
                with conn:
                    conn.execute(
                        "UPDATE artifacts SET sha256 = ? WHERE artifact_id = 'art_child'",
                        ("9" * 64,),
                    )
            with pytest.raises(sqlite3.DatabaseError, match="append-only ledger"):
                with conn:
                    conn.execute("DELETE FROM artifact_lineage")
        finally:
            conn.close()

        # Offline tamper 1: artifacts.sha256 rewrite (external discordant parquet swap vector)
        conn = sqlite3.connect(db)
        try:
            trig_sql = str(
                conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type='trigger' "
                    "AND name='artifacts_no_update'"
                ).fetchone()[0]
            )
            with conn:
                conn.execute("DROP TRIGGER artifacts_no_update")
                conn.execute(
                    "UPDATE artifacts SET sha256 = ? WHERE artifact_id = 'art_child'",
                    ("3" * 64,),
                )
                conn.execute(trig_sql)
        finally:
            conn.close()
        with pytest.raises(ValueError, match="Artifact disagrees with chained artifact_registered"):
            ledger.verify_chain()

        # Restore sha256, then tamper COUNT-1 / measurement_class / privacy_class columns
        conn = sqlite3.connect(db)
        try:
            with conn:
                conn.execute("DROP TRIGGER artifacts_no_update")
                conn.execute(
                    "UPDATE artifacts SET sha256 = ? WHERE artifact_id = 'art_child'",
                    ("2" * 64,),
                )
                conn.execute(
                    "UPDATE artifacts SET measurement_class='raw_integer_counts', "
                    "count_1_verified=1, tainted_noncount=0, privacy_class='public' "
                    "WHERE artifact_id = 'art_parent'"
                )
                conn.execute(trig_sql)
        finally:
            conn.close()
        with pytest.raises(ValueError, match="Artifact disagrees with chained artifact_registered"):
            ledger.verify_chain()

        # Restore art_parent, then tamper metadata_json
        conn = sqlite3.connect(db)
        try:
            with conn:
                conn.execute("DROP TRIGGER artifacts_no_update")
                conn.execute(
                    "UPDATE artifacts SET measurement_class='continuous_normalized', "
                    "count_1_verified=0, tainted_noncount=1, privacy_class='private' "
                    "WHERE artifact_id = 'art_parent'"
                )
                conn.execute(
                    "UPDATE artifacts SET metadata_json = ? WHERE artifact_id = 'art_child'",
                    (canonical_json_str({"effect_sign": "positive"}),),
                )
                conn.execute(trig_sql)
        finally:
            conn.close()
        with pytest.raises(ValueError, match="Artifact disagrees with chained artifact_registered"):
            ledger.verify_chain()

        # Restore metadata_json, then offline DELETE FROM artifact_lineage
        conn = sqlite3.connect(db)
        try:
            lin_trig = str(
                conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type='trigger' "
                    "AND name='artifact_lineage_no_delete'"
                ).fetchone()[0]
            )
            with conn:
                conn.execute("DROP TRIGGER artifacts_no_update")
                conn.execute(
                    "UPDATE artifacts SET metadata_json = ? WHERE artifact_id = 'art_child'",
                    (canonical_json_str({"effect_sign": "negative"}),),
                )
                conn.execute(trig_sql)
                conn.execute("DROP TRIGGER artifact_lineage_no_delete")
                conn.execute("DELETE FROM artifact_lineage")
                conn.execute(lin_trig)
        finally:
            conn.close()
        with pytest.raises(
            ValueError, match="Chained artifact_lineage_recorded event missing artifact_lineage"
        ):
            ledger.verify_chain()

        # Restore lineage, then inject orphan artifact row without chained event
        conn = sqlite3.connect(db)
        try:
            with conn:
                conn.execute(
                    "INSERT INTO artifact_lineage (child_artifact_id, parent_artifact_id, "
                    "relation) VALUES ('art_child', 'art_parent', 'input_matrix')"
                )
                conn.execute(
                    "INSERT INTO artifacts (artifact_id, session_id, relative_path, sha256, "
                    "format, measurement_class, count_1_verified, tainted_noncount, "
                    "privacy_class, source_lane, metadata_json, created_at) VALUES "
                    "('art_orphan', 's1', 'x.csv', ?, 'csv', 'raw_integer_counts', 1, 0, "
                    "'public', 'intake', '{}', 'now')",
                    ("4" * 64,),
                )
        finally:
            conn.close()
        with pytest.raises(ValueError, match="Artifact missing chained artifact_registered event"):
            ledger.verify_chain()


def test_p1_4_aims_and_dependency_edges_tamper_detection_incl_l4() -> None:
    # 1. Direct UPDATE aims to E6/L3/sealed fails verify_chain()
    with tempfile.TemporaryDirectory(prefix="dh_p14_upd_") as tmpdir:
        db = Path(tmpdir).resolve() / "upd.sqlite3"
        ledger = _seed_chained_custody_db(db)
        conn = sqlite3.connect(db)
        try:
            with conn:
                conn.execute(
                    "UPDATE aims SET epistemic_state='E6', claim_tier='L3', "
                    "disposition='sealed' WHERE aim_id='a1'"
                )
        finally:
            conn.close()
        with pytest.raises(ValueError, match="Aim disagrees with chained epistemic events"):
            ledger.verify_chain()

    # 2. Recreating aims without CHECK constraints and forging L4 + clinical_release_allowed=1
    with tempfile.TemporaryDirectory(prefix="dh_p14_l4_") as tmpdir:
        db = Path(tmpdir).resolve() / "l4.sqlite3"
        ledger = _seed_chained_custody_db(db)
        conn = sqlite3.connect(db)
        try:
            aim_del_trig = str(
                conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type='trigger' AND name='aims_no_delete'"
                ).fetchone()[0]
            )
            with conn:
                conn.execute("PRAGMA foreign_keys = OFF")
                conn.execute("DROP TRIGGER aims_no_delete")
                conn.execute("ALTER TABLE aims RENAME TO aims_old")
                conn.execute(
                    "CREATE TABLE aims ("
                    "aim_id TEXT NOT NULL, session_id TEXT NOT NULL, branch_id TEXT NOT NULL, "
                    "kind TEXT NOT NULL, question TEXT NOT NULL, estimand TEXT NOT NULL, "
                    "claim_type TEXT NOT NULL, epistemic_state TEXT NOT NULL, "
                    "claim_tier TEXT NOT NULL DEFAULT 'none', "
                    "disposition TEXT NOT NULL DEFAULT 'active', definition_json TEXT NOT NULL, "
                    "outcome_json TEXT, clinical_release_allowed INTEGER NOT NULL DEFAULT 0, "
                    "updated_revision INTEGER NOT NULL DEFAULT 0, "
                    "PRIMARY KEY(session_id, aim_id))"
                )
                conn.execute("INSERT INTO aims SELECT * FROM aims_old")
                conn.execute("DROP TABLE aims_old")
                conn.execute(
                    "UPDATE aims SET epistemic_state='E6', claim_tier='L4', "
                    "disposition='sealed', clinical_release_allowed=1 WHERE aim_id='a1'"
                )
                conn.execute(aim_del_trig)
        finally:
            conn.close()
        with pytest.raises(ValueError, match="Tampered custody table DDL for 'aims'"):
            ledger.verify_chain()

    # 3. Even with canonical DDL intact via PRAGMA ignore_check_constraints, L4 / clinical=1 fails
    with tempfile.TemporaryDirectory(prefix="dh_p14_ign_") as tmpdir:
        db = Path(tmpdir).resolve() / "ign.sqlite3"
        ledger = _seed_chained_custody_db(db)
        conn = sqlite3.connect(db)
        try:
            with conn:
                conn.execute("PRAGMA ignore_check_constraints = ON")
                conn.execute(
                    "UPDATE aims SET claim_tier='L4', clinical_release_allowed=1 WHERE aim_id='a1'"
                )
        finally:
            conn.close()
        with pytest.raises(ValueError, match="clinical_release_allowed violated"):
            ledger.verify_chain()

    # 4. Orphan aims row without aim_proposed event fails verify_chain()
    with tempfile.TemporaryDirectory(prefix="dh_p14_orp_") as tmpdir:
        db = Path(tmpdir).resolve() / "orp.sqlite3"
        ledger = _seed_chained_custody_db(db)
        conn = sqlite3.connect(db)
        try:
            with conn:
                conn.execute(
                    "INSERT INTO aims (aim_id, session_id, branch_id, kind, question, estimand, "
                    "claim_type, epistemic_state, claim_tier, disposition, definition_json, "
                    "clinical_release_allowed, updated_revision) VALUES "
                    "('a_orphan', 's1', 's1:main', 'bulk_de', 'Q', 'log2FC', "
                    "'differential_expression', 'E6', 'L3', 'sealed', '{}', 0, 1)"
                )
        finally:
            conn.close()
        with pytest.raises(ValueError, match="Aim missing chained aim_proposed event"):
            ledger.verify_chain()

    # 5. dependency_edges immutability triggers, idempotency, and offline DELETE/INSERT detection
    with tempfile.TemporaryDirectory(prefix="dh_p14_dep_") as tmpdir:
        db = Path(tmpdir).resolve() / "dep.sqlite3"
        ledger = _seed_chained_custody_db(db)
        with ledger.transaction() as c:
            add_dependency_edge(
                c,
                session_id="s1",
                source_kind="artifact",
                source_id="art_1",
                target_kind="aim",
                target_id="a1",
                edge_use="compute",
            )
            # Duplicate edge must stay idempotent and pass verify_chain()
            add_dependency_edge(
                c,
                session_id="s1",
                source_kind="artifact",
                source_id="art_1",
                target_kind="aim",
                target_id="a1",
                edge_use="compute",
            )
        assert ledger.verify_chain()[0] is True

        conn = sqlite3.connect(db)
        try:
            with pytest.raises(sqlite3.DatabaseError, match="append-only ledger"):
                with conn:
                    conn.execute("DELETE FROM dependency_edges")
            with pytest.raises(sqlite3.DatabaseError, match="append-only ledger"):
                with conn:
                    conn.execute("UPDATE dependency_edges SET edge_use = 'claim'")
            dep_del_trig = str(
                conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type='trigger' "
                    "AND name='dependency_edges_no_delete'"
                ).fetchone()[0]
            )
            with conn:
                conn.execute("DROP TRIGGER dependency_edges_no_delete")
                conn.execute("DELETE FROM dependency_edges")
                conn.execute(dep_del_trig)
        finally:
            conn.close()
        with pytest.raises(
            ValueError, match="Chained dependency_edge_recorded event missing dependency_edges"
        ):
            ledger.verify_chain()


def test_p1_5_approvals_cryptographic_binding_tamper_detection() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_p15_") as tmpdir:
        db = Path(tmpdir).resolve() / "p15.sqlite3"
        ledger = _seed_chained_custody_db(db)
        with ledger.transaction() as c:
            p_sha = str(
                c.execute("SELECT plan_sha256 FROM plans WHERE plan_id = 'p_conf'").fetchone()[0]
            )
        seeded = _seed_signed_dual_approvals(
            ledger, session_id="s1", plan_id="p_conf", plan_sha256=p_sha, id_prefix="p15"
        )
        assert ledger.verify_chain()[0] is True
        app_id = str(seeded[0]["approval_id"])
        orig_pub = str(seeded[0]["public_key_sha256"])
        orig_sig = str(seeded[0]["signature"])
        orig_payload = str(seeded[0]["payload_json"])
        orig_key = str(seeded[0]["key_id"])
        orig_app_sha = str(seeded[0]["approval_sha256"])

        # Live UPDATE approvals blocked by canonical trigger
        conn = sqlite3.connect(db)
        try:
            with pytest.raises(sqlite3.DatabaseError, match="append-only ledger"):
                with conn:
                    conn.execute(
                        "UPDATE approvals SET key_id = 'evil_key' WHERE approval_id = ?",
                        (app_id,),
                    )
            trig_sql = str(
                conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type='trigger' "
                    "AND name='approvals_no_update'"
                ).fetchone()[0]
            )
        finally:
            conn.close()

        # Vector 1: Exact #112 P1 #5 repro (public_key_sha256/signature/payload_json/key_id forged)
        conn = sqlite3.connect(db)
        try:
            with conn:
                conn.execute("DROP TRIGGER approvals_no_update")
                conn.execute(
                    "UPDATE approvals SET public_key_sha256='deadbeef', signature='FORGED', "
                    "payload_json='{\"forged\":true}', key_id='evil_key' WHERE approval_id = ?",
                    (app_id,),
                )
                conn.execute(trig_sql)
        finally:
            conn.close()
        with pytest.raises(ValueError, match="invalid SHA-256 digest"):
            ledger.verify_chain()

        # Vector 2: Valid 64-hex fake public_key_sha256 caught by chained event binding
        conn = sqlite3.connect(db)
        try:
            with conn:
                conn.execute("DROP TRIGGER approvals_no_update")
                conn.execute(
                    "UPDATE approvals SET public_key_sha256=?, signature=?, payload_json=?, "
                    "key_id=? WHERE approval_id = ?",
                    ("f" * 64, orig_sig, orig_payload, orig_key, app_id),
                )
                conn.execute(trig_sql)
        finally:
            conn.close()
        with pytest.raises(ValueError, match="public_key_sha256 disagrees"):
            ledger.verify_chain()

        # Vector 3: Forged payload_json + valid-length signature with stale approval_sha256
        conn = sqlite3.connect(db)
        try:
            with conn:
                conn.execute("DROP TRIGGER approvals_no_update")
                conn.execute(
                    "UPDATE approvals SET public_key_sha256=?, payload_json=? "
                    "WHERE approval_id = ?",
                    (orig_pub, '{"forged":true}', app_id),
                )
                conn.execute(trig_sql)
        finally:
            conn.close()
        with pytest.raises(ValueError, match="columns disagree with payload_json"):
            ledger.verify_chain()

        # Vector 4: Tampered approval_sha256 with intact payload_json & signature
        conn = sqlite3.connect(db)
        try:
            with conn:
                conn.execute("DROP TRIGGER approvals_no_update")
                conn.execute(
                    "UPDATE approvals SET payload_json=?, approval_sha256=? WHERE approval_id = ?",
                    (orig_payload, "0" * 64, app_id),
                )
                conn.execute(trig_sql)
        finally:
            conn.close()
        with pytest.raises(ValueError, match="approval_sha256 tamper detected"):
            ledger.verify_chain()

        # Vector 5: clinical_release_allowed=True smuggled into payload_json
        clin_payload = parse_strict_json(orig_payload)
        assert isinstance(clin_payload, dict)
        clin_payload["clinical_release_allowed"] = True
        clin_sha = sha256_json({"payload": clin_payload, "signature": orig_sig})
        conn = sqlite3.connect(db)
        try:
            with conn:
                conn.execute("DROP TRIGGER approvals_no_update")
                conn.execute(
                    "UPDATE approvals SET payload_json=?, approval_sha256=? WHERE approval_id = ?",
                    (canonical_json_str(clin_payload), clin_sha, app_id),
                )
                conn.execute(trig_sql)
        finally:
            conn.close()
        with pytest.raises(ValueError, match="clinical_release_allowed violated"):
            ledger.verify_chain()

        # Restore cleanly and verify chain passes again
        conn = sqlite3.connect(db)
        try:
            with conn:
                conn.execute("DROP TRIGGER approvals_no_update")
                conn.execute(
                    "UPDATE approvals SET payload_json=?, approval_sha256=? WHERE approval_id = ?",
                    (orig_payload, orig_app_sha, app_id),
                )
                conn.execute(trig_sql)
        finally:
            conn.close()
        assert ledger.verify_chain()[0] is True


def test_e_abstain_and_aim_invalidation_stale_critic_reviews_and_runtime_downgrade() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_stale_rev_") as tmpdir:
        # Original control captured immediately before its offline stale-flag mutation.
        db = Path(tmpdir).resolve() / "stale.sqlite3"
        original = _restore_ledger(
            db,
            "legacy-stale.sqlite3.gz",
            "3b1d27f10eca109038b5be82847fb969299dcd6e337c8b21a621977950a5f91a",
        )
        assert original.verify_chain() == (
            True,
            35,
            "3b200f692b361884aef5d381a77374f8faf49ecc9dcb2f4a32099cd330d2aa17",
        )
        with original.transaction() as c:
            assert dict(c.execute("SELECT review_id, stale FROM critic_reviews")) == {
                "rev_ab": 1,
                "rev_ab_new": 0,
                "rev_inv": 1,
                "rev_dg": 0,
            }
            assert not c.execute(
                "SELECT 1 FROM dependency_edges WHERE target_id='rev_inv'"
            ).fetchall()
            row = c.execute(
                "SELECT p.calibration_status, r.receipt_json FROM runs r "
                "JOIN plans p ON r.plan_id=p.plan_id WHERE r.run_id='r_dg'"
            ).fetchone()
            assert row[0] == "calibrated_L2"
            receipt = json.loads(row[1])
            assert (
                receipt["calibration_status"] == "uncalibrated_L1"
                and receipt["evidence_tier"] == "L1"
            )
        with pytest.raises(ValueError, match="v2_prospective_authority_retired"):
            transition_aim(
                original,
                session_id="s1",
                aim_id="aim_downgrade",
                target_state="E6",
                run_id="r_dg",
                review_id="rev_dg",
                requested_tier="L2",
            )
        assert original.verify_chain()[1] == 35
        # The live ceiling must not mask the distinct historical replay defect.
        replay = _restore_ledger(
            db.with_name("downgraded.sqlite3"),
            "legacy-stale.sqlite3.gz",
            "3b1d27f10eca109038b5be82847fb969299dcd6e337c8b21a621977950a5f91a",
        )
        _forge_transition(
            replay, "E5", "E6", "L2", "sealed", aim="aim_downgrade", run="r_dg", review="rev_dg"
        )
        with pytest.raises(ValueError, match="E6 L2/L3 epistemic_transition lacks calibrated run"):
            replay.verify_chain()
        # The original recovery review has no explicit aim -> review edge.
        # Exercise invalidation on this copy in addition to inspecting the old flags.
        with original.transaction() as c:
            assert not c.execute(
                "SELECT 1 FROM dependency_edges WHERE target_id='rev_ab_new'"
            ).fetchall()
            add_dependency_edge(
                c,
                session_id="s1",
                source_kind="artifact",
                source_id="art_in",
                target_kind="aim",
                target_id="aim_abstain",
                edge_use="compute",
            )
        propagate_invalidation(
            original,
            session_id="s1",
            seeds=[("artifact", "art_in", "compute")],
            reason="upstream counts invalidated",
        )
        with original.transaction() as c:
            assert (
                c.execute(
                    "SELECT stale FROM critic_reviews WHERE review_id='rev_ab_new'"
                ).fetchone()[0]
                == 1
            )
        assert original.verify_chain()[0]

        ws = Path(tmpdir).resolve() / "live"
        init_workspace_policy(ws, "public_only")
        ledger = CustodyLedger(
            ws / ".devharness-daemon/devharness.sqlite3", workspace_mode="public_only"
        )
        ledger.create_session(session_id="s1", title="StaleReviews", workspace_mode="public_only")
        ledger.register_artifact(
            artifact_id="art_in",
            session_id="s1",
            relative_path="data/counts.csv",
            sha256="a" * 64,
            fmt="csv",
            measurement_class="raw_integer_counts",
            count_1_verified=True,
            tainted_noncount=False,
            privacy_class="public",
            source_lane="intake",
            metadata={},
        )
        for aid in ("aim_abstain", "aim_inv"):
            propose_aim(
                ledger,
                session_id="s1",
                branch_id="s1:main",
                aim_id=aid,
                kind="bulk_de",
                question=f"Question {aid}",
                estimand="log2FC",
                claim_type="differential_expression",
                definition={},
            )

        with closing(_L1Workflow(ws)) as flow:
            transition_aim(ledger, session_id="s1", aim_id="aim_abstain", target_state="E1")
            run = flow.run("aim_abstain", "p_ab")
            prior = flow.seal("aim_abstain", run)
            transition_aim(
                ledger,
                session_id="s1",
                aim_id="aim_abstain",
                target_state="E_ABSTAIN",
                outcome=calibrated_abstention(
                    reason_code="WITHDRAWN",
                    explanation="withdrawn claim",
                    blocking_gates=["design"],
                ),
                reason="withdrawn",
            )
            with ledger.transaction() as c:
                assert (
                    c.execute(
                        "SELECT stale FROM critic_reviews WHERE review_id=?", (prior,)
                    ).fetchone()[0]
                    == 1
                )
            assert ledger.verify_chain()[0]
            transition_aim(ledger, session_id="s1", aim_id="aim_abstain", target_state="E1")
            fresh = flow.run("aim_abstain", "p_ab_new")
            with pytest.raises(ValueError, match="stale"):
                transition_aim(
                    ledger,
                    session_id="s1",
                    aim_id="aim_abstain",
                    target_state="E6",
                    run_id=run,
                    review_id=prior,
                    requested_tier="L1",
                )
            current = flow.seal("aim_abstain", fresh)
            assert fresh != run and current != prior

            with ledger.transaction() as c:
                add_dependency_edge(
                    c,
                    session_id="s1",
                    source_kind="artifact",
                    source_id="art_in",
                    target_kind="aim",
                    target_id="aim_inv",
                    edge_use="compute",
                )
            transition_aim(ledger, session_id="s1", aim_id="aim_inv", target_state="E1")
            inv = flow.seal("aim_inv", flow.run("aim_inv", "p_inv"))
        propagate_invalidation(
            ledger,
            session_id="s1",
            seeds=[("artifact", "art_in", "compute")],
            reason="upstream counts invalidated",
        )
        with ledger.transaction() as c:
            assert dict(c.execute("SELECT review_id, stale FROM critic_reviews")) == {
                prior: 1,
                current: 0,
                inv: 1,
            }
        assert ledger.verify_chain()[0]

        _assert_stale_tamper_detected(original, "rev_ab")
        _assert_stale_tamper_detected(ledger, prior)


def _assert_stale_tamper_detected(ledger: CustodyLedger, prior: str) -> None:
    db = ledger.db_path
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
            conn.execute("UPDATE critic_reviews SET stale = 0 WHERE review_id = ?", (prior,))
            conn.execute(trig_sql)
    finally:
        conn.close()
    with pytest.raises(ValueError, match="stale flag tampered"):
        ledger.verify_chain()


def test_p2_policy_sidecars_hardlinks_preplanted_and_symlink_eloop() -> None:
    # 1. Hardlinked -wal / -shm / -journal sidecars (nlink=2) fail closed
    for sidecar in (
        "devharness.sqlite3-wal",
        "devharness.sqlite3-shm",
        "devharness.sqlite3-journal",
    ):
        with tempfile.TemporaryDirectory(prefix="dh_pol_hlink_") as tmpdir:
            base = Path(tmpdir).resolve()
            ws = base / "ws"
            init_workspace_policy(ws, "public_only")
            CustodyLedger(
                ws / ".devharness-daemon" / "devharness.sqlite3", workspace_mode="public_only"
            )
            sc_path = ws / ".devharness-daemon" / sidecar
            if sc_path.exists() or sc_path.is_symlink():
                sc_path.unlink()
            outside = base / f"outside_{sidecar}"
            outside.write_bytes(b"sidecar")
            os.link(outside, sc_path)
            assert os.lstat(sc_path).st_nlink == 2
            with pytest.raises(WorkspacePolicyError, match="nlink=1"):
                load_workspace_policy(ws)

    # 2. Symlinked -journal sidecar fails closed alongside -wal and -shm
    with tempfile.TemporaryDirectory(prefix="dh_pol_jrn_") as tmpdir:
        base = Path(tmpdir).resolve()
        ws = base / "ws"
        init_workspace_policy(ws, "public_only")
        CustodyLedger(
            ws / ".devharness-daemon" / "devharness.sqlite3", workspace_mode="public_only"
        )
        outside_jrn = base / "outside.journal"
        outside_jrn.write_bytes(b"")
        os.symlink(outside_jrn, ws / ".devharness-daemon" / "devharness.sqlite3-journal")
        with pytest.raises(WorkspacePolicyError, match="symlink"):
            load_workspace_policy(ws)

    # 3. Pre-planted sidecar symlinks and hardlinks fail closed when DB is absent or 0 bytes
    for db_state in ("absent", "empty"):
        for kind in ("wal_symlink", "journal_symlink", "wal_hardlink"):
            with tempfile.TemporaryDirectory(prefix="dh_pol_pre_") as tmpdir:
                base = Path(tmpdir).resolve()
                ws = base / "ws"
                init_workspace_policy(ws, "public_only")
                daemon_dir = ws / ".devharness-daemon"
                daemon_dir.mkdir(mode=0o700)
                if db_state == "empty":
                    empty_db = daemon_dir / "devharness.sqlite3"
                    empty_db.write_bytes(b"")
                    os.chmod(empty_db, 0o600)
                outside = base / "outside_preplanted"
                outside.write_bytes(b"x")
                if kind == "wal_symlink":
                    os.symlink(outside, daemon_dir / "devharness.sqlite3-wal")
                    match = "symlink"
                elif kind == "journal_symlink":
                    os.symlink(outside, daemon_dir / "devharness.sqlite3-journal")
                    match = "symlink"
                else:
                    os.link(outside, daemon_dir / "devharness.sqlite3-wal")
                    match = "nlink=1"
                with pytest.raises(WorkspacePolicyError, match=match):
                    load_workspace_policy(ws)

    # 4. Symlinked .devharness-policy.json (target-present and dangling) raises
    # WorkspacePolicyError cleanly instead of raw OSError(ELOOP)
    with tempfile.TemporaryDirectory(prefix="dh_pol_eloop_") as tmpdir:
        base = Path(tmpdir).resolve()
        ws_other = base / "ws_other"
        init_workspace_policy(ws_other, "public_only")

        ws_sym = base / "ws_sym"
        ws_sym.mkdir(mode=0o700)
        os.symlink(ws_other / ".devharness-policy.json", ws_sym / ".devharness-policy.json")
        with pytest.raises(WorkspacePolicyError, match="symlink"):
            load_workspace_policy(ws_sym)
        with pytest.raises(WorkspacePolicyError, match="symlink"):
            init_workspace_policy(ws_sym, "public_only")

        ws_dangling = base / "ws_dangling"
        ws_dangling.mkdir(mode=0o700)
        os.symlink(base / "nonexistent_policy.json", ws_dangling / ".devharness-policy.json")
        with pytest.raises(WorkspacePolicyError, match="symlink"):
            load_workspace_policy(ws_dangling)
        with pytest.raises(WorkspacePolicyError, match="symlink"):
            init_workspace_policy(ws_dangling, "public_only")


def test_stage2_p1_2_private_downgrade_and_all_ledger_tables_verified() -> None:
    """Close #148 P1 #2: private_offline->public_only downgrade & unverified tables fail closed."""
    with tempfile.TemporaryDirectory(prefix="dh_p12_down_") as tmpdir:
        base = Path(tmpdir).resolve()
        ws = base / "ws"
        init_workspace_policy(ws, "private_offline")
        db = ws / ".devharness-daemon" / "devharness.sqlite3"
        ledger = CustodyLedger(db, workspace_mode="private_offline")
        ledger.create_session(
            session_id="s_priv", title="Clinical Study", workspace_mode="private_offline"
        )
        ledger.register_artifact(
            artifact_id="art_priv",
            session_id="s_priv",
            relative_path="data/counts.csv",
            sha256="a" * 64,
            fmt="csv",
            measurement_class="raw_integer_counts",
            count_1_verified=True,
            tainted_noncount=False,
            privacy_class="private",
            source_lane="intake",
            metadata={"cohort": "clinical"},
        )
        ledger.add_private_identifiers(["PATIENT_SECRET_001", "MRN_99887766"])
        assert ledger.verify_chain()[0] is True

        # Ensure raw private identifiers are NOT leaked into events.payload_json
        raw_conn = sqlite3.connect(db)
        try:
            ev_texts = [
                str(r[0]) for r in raw_conn.execute("SELECT payload_json FROM events").fetchall()
            ]
        finally:
            raw_conn.close()
        assert all("PATIENT_SECRET_001" not in t and "MRN_99887766" not in t for t in ev_texts)

        # Live immutability triggers block DELETE/UPDATE on private_identifiers, branches, sessions
        conn = sqlite3.connect(db)
        try:
            with pytest.raises(sqlite3.DatabaseError, match="append-only ledger"):
                with conn:
                    conn.execute("DELETE FROM private_identifiers")
            with pytest.raises(sqlite3.DatabaseError, match="branches immutable"):
                with conn:
                    conn.execute("UPDATE branches SET title = 'tampered'")
            with pytest.raises(sqlite3.DatabaseError, match="append-only ledger"):
                with conn:
                    conn.execute("DELETE FROM branches")
            with pytest.raises(sqlite3.DatabaseError, match="immutable"):
                with conn:
                    conn.execute("UPDATE sessions SET revision = 1 WHERE session_id = 's_priv'")
            with pytest.raises(sqlite3.DatabaseError, match="immutable"):
                with conn:
                    conn.execute(
                        "UPDATE sessions SET workspace_mode = 'public_only' "
                        "WHERE session_id = 's_priv'"
                    )
        finally:
            conn.close()

        # Offline full private_offline -> public_only downgrade attack (preserving all triggers!)
        conn = sqlite3.connect(db)
        try:
            trigs = {
                str(r[0]): str(r[1])
                for r in conn.execute(
                    "SELECT name, sql FROM sqlite_master WHERE type = 'trigger'"
                ).fetchall()
            }
            with conn:
                for tname in (
                    "ledger_meta_no_update",
                    "sessions_monotonic_revision",
                    "private_identifiers_no_delete",
                ):
                    conn.execute(f'DROP TRIGGER "{tname}"')
                conn.execute("UPDATE ledger_meta SET workspace_mode = 'public_only'")
                conn.execute("UPDATE sessions SET workspace_mode = 'public_only'")
                conn.execute("DELETE FROM private_identifiers")
                for tname in (
                    "ledger_meta_no_update",
                    "sessions_monotonic_revision",
                    "private_identifiers_no_delete",
                ):
                    conn.execute(trigs[tname])
        finally:
            conn.close()

        # Replace .devharness-policy.json with public_only policy
        pol_path = ws / ".devharness-policy.json"
        os.chmod(pol_path, 0o600)
        pol_path.unlink()
        init_workspace_policy(ws, "public_only")

        with pytest.raises(WorkspacePolicyError, match="conflicts"):
            load_workspace_policy(ws)
        with pytest.raises(ValueError, match="workspace_mode|Conflicting"):
            ledger.verify_chain()


def test_stage2_p1_2_unverified_tables_and_unchained_mutations_caught() -> None:
    """Catch shadow tables, session/branch/joint_family/private_id/stale tamper in verify_chain."""
    # 1. CREATE TABLE shadow_evil fails verify_chain()
    with tempfile.TemporaryDirectory(prefix="dh_p12_shadow_") as tmpdir:
        db = Path(tmpdir).resolve() / "shadow.sqlite3"
        ledger = _seed_chained_custody_db(db)
        conn = sqlite3.connect(db)
        try:
            with conn:
                conn.execute("CREATE TABLE shadow_evil (id INTEGER PRIMARY KEY, secret TEXT)")
        finally:
            conn.close()
        with pytest.raises(ValueError, match="Unexpected non-canonical custody tables"):
            ledger.verify_chain()

    # 2. Offline UPDATE sessions SET revision = 1 fails verify_chain()
    with tempfile.TemporaryDirectory(prefix="dh_p12_srev_") as tmpdir:
        db = Path(tmpdir).resolve() / "srev.sqlite3"
        ledger = _seed_chained_custody_db(db)
        conn = sqlite3.connect(db)
        try:
            trig = str(
                conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type='trigger' "
                    "AND name='sessions_monotonic_revision'"
                ).fetchone()[0]
            )
            with conn:
                conn.execute("DROP TRIGGER sessions_monotonic_revision")
                conn.execute("UPDATE sessions SET revision = 1 WHERE session_id = 's1'")
                conn.execute(trig)
        finally:
            conn.close()
        with pytest.raises(ValueError, match="Session revision"):
            ledger.verify_chain()

    # 3. Unchained UPDATE branches SET status='retired' fails verify_chain() and
    #    re-activating a retired branch is blocked by branches_monotonic_status trigger
    with tempfile.TemporaryDirectory(prefix="dh_p12_br_") as tmpdir:
        db = Path(tmpdir).resolve() / "br.sqlite3"
        ledger = _seed_chained_custody_db(db)
        conn = sqlite3.connect(db)
        try:
            with conn:
                conn.execute("UPDATE branches SET status = 'retired' WHERE branch_id = 's1:main'")
            with pytest.raises(sqlite3.DatabaseError, match="branches immutable"):
                with conn:
                    conn.execute(
                        "UPDATE branches SET status = 'active' WHERE branch_id = 's1:main'"
                    )
        finally:
            conn.close()
        with pytest.raises(ValueError, match="Branch disagrees with chained events"):
            ledger.verify_chain()

    # 4. Unchained joint_families row and forged release fail live trigger & verify_chain()
    with tempfile.TemporaryDirectory(prefix="dh_p12_jf_") as tmpdir:
        db = Path(tmpdir).resolve() / "jf.sqlite3"
        ledger = _seed_chained_custody_db(db)
        spec_json = canonical_json_str({"alpha": 0.05})
        spec_sha = sha256_json({"alpha": 0.05})
        conn = sqlite3.connect(db)
        try:
            with conn:
                conn.execute(
                    "INSERT INTO joint_families (family_id, session_id, procedure, status, "
                    "specification_json, specification_sha256, created_at) "
                    "VALUES ('jf1', 's1', 'BH', 'frozen', ?, ?, 'now')",
                    (spec_json, spec_sha),
                )
            with pytest.raises(sqlite3.DatabaseError, match="joint_families immutable"):
                with conn:
                    conn.execute(
                        "UPDATE joint_families SET status='released', "
                        "release_json='{\"forged\":true}' WHERE family_id='jf1'"
                    )
        finally:
            conn.close()
        with pytest.raises(ValueError, match="Joint family missing chained joint_family_frozen"):
            ledger.verify_chain()

    # 5. Unchained UPDATE critic_reviews SET stale = 1 (without invalidation/abstention) fails
    with tempfile.TemporaryDirectory(prefix="dh_p12_stale_") as tmpdir:
        db = Path(tmpdir).resolve() / "stale.sqlite3"
        ledger = _seed_chained_custody_db(db)
        conn = sqlite3.connect(db)
        try:
            with conn:
                conn.execute("UPDATE critic_reviews SET stale = 1 WHERE review_id = 'rev_veto'")
        finally:
            conn.close()
        with pytest.raises(ValueError, match="stale flag tampered"):
            ledger.verify_chain()


def test_stage2_p1_3_ledger_connect_rejects_sidecars_without_external_write() -> None:
    """Close #148 P1 #3: CustodyLedger._connect() validates sidecars before sqlite3.connect."""
    import subprocess
    import sys

    for suffix, attack in (
        ("-wal", "hardlink"),
        ("-shm", "hardlink"),
        ("-journal", "hardlink"),
        ("-journal", "symlink"),
        ("-wal", "dangling_symlink"),
    ):
        with tempfile.TemporaryDirectory(prefix="dh_p13_sc_") as tmpdir:
            base = Path(tmpdir).resolve()
            ws = base / "ws"
            init_workspace_policy(ws, "public_only")
            db = ws / ".devharness-daemon" / "devharness.sqlite3"
            ledger = CustodyLedger(db, workspace_mode="public_only")
            ledger.create_session(session_id="s1", title="SC", workspace_mode="public_only")
            assert ledger.verify_chain()[0] is True

            sc_path = Path(f"{db}{suffix}")
            if sc_path.exists() or sc_path.is_symlink():
                sc_path.unlink()
            outside = base / f"outside{suffix}"
            if attack == "hardlink":
                outside.write_bytes(b"")
                os.link(outside, sc_path)
                assert os.lstat(sc_path).st_nlink == 2
            elif attack == "symlink":
                outside.write_bytes(b"")
                os.symlink(outside, sc_path)
            else:
                os.symlink(base / "nonexistent_target", sc_path)

            with pytest.raises(PermissionError, match="symlink|nlink=1"):
                ledger.verify_chain()
            with pytest.raises(PermissionError, match="symlink|nlink=1"):
                CustodyLedger(db)

            if suffix == "-shm" and attack == "hardlink":
                # Zero bytes written outside (closed the 32 KiB SQLite WAL-index write!)
                assert outside.stat().st_size == 0
                proc = subprocess.run(
                    [
                        sys.executable,
                        "-m",
                        "devharness.interfaces.cli",
                        "verify",
                        "ledger",
                        "--workspace",
                        str(ws),
                    ],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                assert proc.returncode != 0
                assert outside.stat().st_size == 0


def test_stage2_p2_2_daemon_dir_perms_and_trust_store_symlinks() -> None:
    """Close #148 P2 #2: group/world-writable .devharness-daemon & trust.py symlink handling."""
    from devharness.custody.trust import init_trust_store, load_trust_store

    # 1. Group/world-writable .devharness-daemon rejected by load_workspace_policy
    for bad_mode in (0o777, 0o770, 0o757):
        with tempfile.TemporaryDirectory(prefix="dh_p22_perm_") as tmpdir:
            ws = Path(tmpdir).resolve() / "ws"
            init_workspace_policy(ws, "public_only")
            daemon_dir = ws / ".devharness-daemon"
            daemon_dir.mkdir(mode=0o700)
            os.chmod(daemon_dir, bad_mode)
            with pytest.raises(WorkspacePolicyError, match="owner-controlled"):
                load_workspace_policy(ws)

    # 2. trust.py: dangling symlink rejected even with required=False; valid symlinks -> PermError
    with tempfile.TemporaryDirectory(prefix="dh_p22_trust_") as tmpdir:
        base = Path(tmpdir).resolve()
        ws_other = base / "ws_other"
        ws_other.mkdir(mode=0o700)
        _priv, pub = generate_ed25519_keypair()
        init_trust_store(
            ws_other,
            [TrustedSigner(key_id="k1", subject_id="alice", role="author", public_key_pem=pub)],
        )

        # Dangling signers.json symlink with required=False -> PermissionError (never {})
        ws_dang = base / "ws_dang"
        (ws_dang / ".devharness-trust").mkdir(mode=0o700, parents=True)
        os.symlink(base / "missing_signers.json", ws_dang / ".devharness-trust" / "signers.json")
        with pytest.raises(PermissionError, match="symlink"):
            load_trust_store(ws_dang, required=False)

        # Valid signers.json symlink -> PermissionError (never raw OSError(ELOOP))
        ws_sym_file = base / "ws_sym_file"
        (ws_sym_file / ".devharness-trust").mkdir(mode=0o700, parents=True)
        os.symlink(
            ws_other / ".devharness-trust" / "signers.json",
            ws_sym_file / ".devharness-trust" / "signers.json",
        )
        with pytest.raises(PermissionError, match="symlink"):
            load_trust_store(ws_sym_file, required=False)

        # Valid .devharness-trust directory symlink -> PermissionError (never NotADirectoryError)
        ws_sym_dir = base / "ws_sym_dir"
        ws_sym_dir.mkdir(mode=0o700)
        os.symlink(ws_other / ".devharness-trust", ws_sym_dir / ".devharness-trust")
        with pytest.raises(PermissionError, match="symlink"):
            load_trust_store(ws_sym_dir, required=False)


def _forge_transition(
    ledger: CustodyLedger,
    source: str,
    target: str,
    tier: str,
    disposition: str,
    *,
    aim: str = "a1",
    run: str | None = None,
    review: str | None = None,
) -> None:
    """Exercise the write guard first, then independently corrupt the disposable file."""
    update = (
        "UPDATE aims SET epistemic_state=?,claim_tier=?,disposition=?,updated_revision=? "
        "WHERE session_id='s1' AND aim_id=?"
    )
    with (
        pytest.raises(sqlite3.IntegrityError, match="v2_prospective_authority_retired"),
        ledger.transaction() as c,
    ):
        c.execute(update, (target, tier, disposition, ledger.bump_revision(c, "s1"), aim))
    assert ledger.verify_chain()[0]
    payload = dict(
        aim_id=aim,
        from_state=source,
        to_state=target,
        claim_tier=tier,
        disposition=disposition,
        plan_id=None,
        run_id=run,
        review_id=review,
    )
    with closing(sqlite3.connect(ledger.db_path)) as c, c:
        c.row_factory = sqlite3.Row
        c.execute("BEGIN IMMEDIATE")
        c.execute(update, (target, tier, disposition, ledger.bump_revision(c, "s1"), aim))
        previous = c.execute(
            "SELECT event_sha256 FROM events ORDER BY seq DESC LIMIT 1"
        ).fetchone()[0]
        event = dict(
            event_id="evt-forged",
            session_id="s1",
            kind="epistemic_transition",
            payload_sha256=sha256_json(payload),
            prev_sha256=previous,
            created_at="now",
        )
        c.execute(
            "INSERT INTO events(event_id,session_id,kind,payload_json,payload_sha256,prev_sha256,"
            "event_sha256,created_at) VALUES (:event_id,:session_id,:kind,:body,:payload_sha256,"
            ":prev_sha256,:digest,:created_at)",
            dict(event, body=canonical_json_str(payload), digest=sha256_json(event)),
        )


def test_stage2_p2_3_verify_chain_rejects_illegal_epistemic_transition_replay() -> None:
    """Close #148 P2 #3: standalone verify_chain() enforces transition legality & evidence."""
    # 1. Re-chained forged E0 -> E6 (L3) jump with plan_id=run_id=review_id=None fails
    with tempfile.TemporaryDirectory(prefix="dh_p23_jump_") as tmpdir:
        db = Path(tmpdir).resolve() / "jump.sqlite3"
        ledger = CustodyLedger(db, workspace_mode="public_only")
        ledger.create_session(session_id="s1", title="Jump", workspace_mode="public_only")
        propose_aim(
            ledger,
            session_id="s1",
            branch_id="s1:main",
            aim_id="a1",
            kind="bulk_de",
            question="Q",
            estimand="log2FC",
            claim_type="differential_expression",
            definition={},
        )
        _forge_transition(ledger, "E0", "E6", "L3", "sealed")
        with pytest.raises(ValueError, match="Illegal epistemic_transition E0 -> E6"):
            ledger.verify_chain()

    # 2. Legal edge E0 -> E1 -> E5 without frozen plan_id / dual approvals fails replay
    with tempfile.TemporaryDirectory(prefix="dh_p23_e5_") as tmpdir:
        db = Path(tmpdir).resolve() / "e5.sqlite3"
        ledger = CustodyLedger(db, workspace_mode="public_only")
        ledger.create_session(session_id="s1", title="E5", workspace_mode="public_only")
        propose_aim(
            ledger,
            session_id="s1",
            branch_id="s1:main",
            aim_id="a1",
            kind="bulk_de",
            question="Q",
            estimand="log2FC",
            claim_type="differential_expression",
            definition={},
        )
        transition_aim(ledger, session_id="s1", aim_id="a1", target_state="E1")
        _forge_transition(ledger, "E1", "E5", "L2", "active")
        with pytest.raises(ValueError, match="v2_prospective_authority_retired"):
            ledger.verify_chain()
        # The same mutation of the original pre-cutover E1 prefix must still
        # exercise plan validation, independently of the current ceiling.
        historical = _restore_ledger(
            db.with_name("e1.sqlite3"),
            "legacy-e1.sqlite3.gz",
            "6c260a3b522ff34e4bedb3fb20b03aa52a22c5f6408110bb2fc07659a99e3de5",
        )
        assert historical.verify_chain() == (
            True,
            3,
            "479d1b3e2d80e8de6db61a249a41d7806caa7ae1ea9926b688a7df034d44c5ee",
        )
        _forge_transition(historical, "E1", "E5", "L2", "active")
        with pytest.raises(ValueError, match="E5 epistemic_transition lacks frozen plan_id"):
            historical.verify_chain()


def _seed_completed_run(
    ledger: CustodyLedger,
    dag: ExecutionDAG,
    *,
    session_id: str,
    branch_id: str,
    plan_id: str,
    run_id: str,
    aim_id: str | None = None,
    output_artifact_ids: tuple[str, ...] = (),
    input_artifact_ids: tuple[str, ...] = (),
) -> str:
    """Publish fixed-ID exploratory branch fixtures through the normal receipt writer."""
    from devharness.runtime.executor import _canonical_plan_body

    ws = ledger.db_path.parent.parent
    executor = RuntimeExecutor(
        workspace=ws, ledger=ledger, dag=dag, policy=load_workspace_policy(ws), tier1_handlers={}
    )
    request = ExecutionRequest(
        session_id=session_id,
        branch_id=branch_id,
        aim_id=aim_id,
        execution_lane="tier1_curated",
        purpose="exploratory",
        kernel_id="bulk_de",
        input_artifact_ids=input_artifact_ids,
    )
    body = _canonical_plan_body(request, plan_id=plan_id)
    assert len(output_artifact_ids) <= 1
    result = executor._record_run(
        request=request,
        run_id=run_id,
        plan_id=plan_id,
        plan_sha256=sha256_json(body),
        auto_plan_body=body,
        status="completed",
        evidence_tier="L1",
        calibration_status="uncalibrated_L1",
        backend="tier1_python",
        error=None,
        payload={"table_id": output_artifact_ids[0]} if output_artifact_ids else {},
    )
    assert result.status == "completed" and result.evidence_tier == "L1"
    assert ledger.verify_chain()[0] and dag.verify_root()[0]
    return result.dag_node_sha256


def test_g1_backtrack_fault_injection_atomic_rollback(monkeypatch: pytest.MonkeyPatch) -> None:
    """G1: Faults at DAG stage, invalidation, commit, or concurrent retire roll back atomically."""
    from contextlib import contextmanager

    from devharness.custody import epistemic as ep_mod
    from devharness.custody.epistemic import backtrack_branch, fork_branch

    with tempfile.TemporaryDirectory(prefix="dh_g1_rb_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        ledger = CustodyLedger(
            ws / ".devharness-daemon" / "devharness.sqlite3", workspace_mode="public_only"
        )
        dag = ExecutionDAG(ws / ".devharness-daemon" / "dag")
        ledger.create_session(session_id="s1", title="G1", workspace_mode="public_only")
        propose_aim(
            ledger,
            session_id="s1",
            branch_id="s1:main",
            aim_id="a1",
            kind="bulk_de",
            question="Q",
            estimand="log2FC",
            claim_type="differential_expression",
            definition={},
        )
        transition_aim(ledger, session_id="s1", aim_id="a1", target_state="E1")
        transition_aim(ledger, session_id="s1", aim_id="a1", target_state="E2")
        _seed_completed_run(
            ledger, dag, session_id="s1", branch_id="s1:main", plan_id="p1", run_id="r1"
        )

        base_head = dag.head()
        base_branches = [b["branch_id"] for b in ledger.list_branches("s1")]

        def _assert_clean_state() -> None:
            assert dag.head() == base_head
            assert [b["branch_id"] for b in ledger.list_branches("s1")] == base_branches
            assert ledger.list_branches("s1")[0]["status"] == "active"
            with ledger.transaction() as c:
                st = str(
                    c.execute(
                        "SELECT epistemic_state FROM aims WHERE session_id='s1' AND aim_id='a1'"
                    ).fetchone()["epistemic_state"]
                )
            assert st == "E2"
            assert ledger.verify_chain()[0] is True
            assert dag.verify_root()[0] is True
            assert list(dag.root.glob(".root.sha256.*.tmp")) == []

        # 1. Fault in DAG begin_staged_record
        with monkeypatch.context() as mp:

            def _fail_stage(*_a: Any, **_kw: Any) -> Any:
                raise RuntimeError("injected DAG stage failure")

            mp.setattr(dag, "begin_staged_record", _fail_stage)
            with pytest.raises(RuntimeError, match="injected DAG stage failure"):
                backtrack_branch(
                    ledger,
                    dag,
                    session_id="s1",
                    source_branch_id="s1:main",
                    new_branch_id="s1:bt_dag_fail",
                    title="Fail DAG",
                    reason="fault injection",
                    from_run_id="r1",
                    invalidate_aim_ids=("a1",),
                )
        _assert_clean_state()

        # 2. Fault in propagate_invalidation
        with monkeypatch.context() as mp:

            def _fail_inv(*_a: Any, **_kw: Any) -> Any:
                raise RuntimeError("injected invalidation failure")

            mp.setattr(ep_mod, "propagate_invalidation", _fail_inv)
            with pytest.raises(RuntimeError, match="injected invalidation failure"):
                backtrack_branch(
                    ledger,
                    dag,
                    session_id="s1",
                    source_branch_id="s1:main",
                    new_branch_id="s1:bt_inv_fail",
                    title="Fail Inv",
                    reason="fault injection",
                    from_run_id="r1",
                    invalidate_aim_ids=("a1",),
                )
        _assert_clean_state()

        # 3. Fault at SQLite COMMIT AFTER DAG node & tmp root staged -> staged.abort() cleans up
        orig_tx = ledger.transaction
        with monkeypatch.context() as mp:

            @contextmanager
            def _fail_commit_tx() -> Any:
                with orig_tx() as c:
                    yield c
                    raise sqlite3.OperationalError("injected SQLite commit failure")

            mp.setattr(ledger, "transaction", _fail_commit_tx)
            with pytest.raises(sqlite3.OperationalError, match="injected SQLite commit failure"):
                backtrack_branch(
                    ledger,
                    dag,
                    session_id="s1",
                    source_branch_id="s1:main",
                    new_branch_id="s1:bt_commit_fail",
                    title="Fail Commit",
                    reason="fault injection",
                    from_run_id="r1",
                    invalidate_aim_ids=("a1",),
                )
        _assert_clean_state()

        # 4. Fault in fork_branch after SQLite writes -> atomic rollback
        with monkeypatch.context() as mp:

            def _fail_fork_stage(*_a: Any, **_kw: Any) -> Any:
                raise RuntimeError("injected fork DAG failure")

            mp.setattr(dag, "begin_staged_record", _fail_fork_stage)
            with pytest.raises(RuntimeError, match="injected fork DAG failure"):
                fork_branch(
                    ledger,
                    dag,
                    session_id="s1",
                    branch_id="s1:fork_fail",
                    title="Fork Fail",
                    parent_branch_id="s1:main",
                    from_run_id="r1",
                )
        _assert_clean_state()

        # 5. Concurrent source retirement before retire_branch inside backtrack_branch
        with monkeypatch.context() as mp:

            def _concurrent_retire_conflict(**_kwargs: Any) -> Any:
                # Simulate another writer retiring source_branch_id first
                raise ValueError("Branch 's1:main' is already retired")

            mp.setattr(ledger, "retire_branch", _concurrent_retire_conflict)
            with pytest.raises(ValueError, match="already retired"):
                backtrack_branch(
                    ledger,
                    dag,
                    session_id="s1",
                    source_branch_id="s1:main",
                    new_branch_id="s1:bt_race",
                    title="Race",
                    reason="race check",
                    from_run_id="r1",
                )
        _assert_clean_state()


def test_g2_strict_branch_ancestor_and_dag_parent_validation() -> None:
    """G2: create_branch, fork_branch, backtrack_branch, and DAG.record enforce strict ancestry."""
    from devharness.custody.epistemic import backtrack_branch, fork_branch

    with tempfile.TemporaryDirectory(prefix="dh_g2_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        ledger = CustodyLedger(
            ws / ".devharness-daemon" / "devharness.sqlite3", workspace_mode="public_only"
        )
        dag = ExecutionDAG(ws / ".devharness-daemon" / "dag")
        ledger.create_session(session_id="s1", title="G2", workspace_mode="public_only")

        ledger.register_artifact(
            artifact_id="art_in",
            session_id="s1",
            relative_path="data/in.csv",
            sha256="a" * 64,
            fmt="csv",
            measurement_class="raw_integer_counts",
            count_1_verified=True,
            tainted_noncount=False,
            privacy_class="public",
            source_lane="intake",
            metadata={},
        )
        ledger.register_artifact(
            artifact_id="art_r1",
            session_id="s1",
            relative_path="out/r1.csv",
            sha256="b" * 64,
            fmt="csv",
            measurement_class="derived_result",
            count_1_verified=False,
            tainted_noncount=True,
            privacy_class="public",
            source_lane="tier1_curated",
            metadata={},
            parents=(("art_in", "input"),),
        )
        r1_dag = _seed_completed_run(
            ledger,
            dag,
            session_id="s1",
            branch_id="s1:main",
            plan_id="p1",
            run_id="r1",
            input_artifact_ids=("art_in",),
            output_artifact_ids=("art_r1",),
        )

        # Create sibling branch s1:sib forked at r1 and run r_sib -> art_sib -> art_sib_plot
        fork_res = fork_branch(
            ledger,
            dag,
            session_id="s1",
            branch_id="s1:sib",
            title="Sibling",
            parent_branch_id="s1:main",
            from_run_id="r1",
            from_artifact_ids=("art_r1",),
        )
        assert fork_res["fork_from_dag_node"] == r1_dag

        ledger.register_artifact(
            artifact_id="art_sib",
            session_id="s1",
            relative_path="out/sib.csv",
            sha256="c" * 64,
            fmt="csv",
            measurement_class="derived_result",
            count_1_verified=False,
            tainted_noncount=True,
            privacy_class="public",
            source_lane="tier1_curated",
            metadata={},
            parents=(("art_in", "input"),),
        )
        ledger.register_artifact(
            artifact_id="art_sib_plot",
            session_id="s1",
            relative_path="out/sib.png",
            sha256="d" * 64,
            fmt="png",
            measurement_class="plot_spec",
            count_1_verified=False,
            tainted_noncount=True,
            privacy_class="public",
            source_lane="export",
            metadata={},
            parents=(("art_sib", "plot_source"),),
        )
        _seed_completed_run(
            ledger,
            dag,
            session_id="s1",
            branch_id="s1:sib",
            plan_id="p_sib",
            run_id="r_sib",
            output_artifact_ids=("art_sib",),
        )

        # Post-checkpoint run r2 -> art_r2 on main
        ledger.register_artifact(
            artifact_id="art_r2",
            session_id="s1",
            relative_path="out/r2.csv",
            sha256="e" * 64,
            fmt="csv",
            measurement_class="derived_result",
            count_1_verified=False,
            tainted_noncount=True,
            privacy_class="public",
            source_lane="tier1_curated",
            metadata={},
            parents=(("art_r1", "input"),),
        )
        _seed_completed_run(
            ledger,
            dag,
            session_id="s1",
            branch_id="s1:main",
            plan_id="p2",
            run_id="r2",
            input_artifact_ids=("art_r1",),
            output_artifact_ids=("art_r2",),
        )

        # 1. Sibling run r_sib rejected when creating/forking/backtracking from s1:main
        with pytest.raises(ValueError, match="not in ancestry"):
            ledger.create_branch(
                session_id="s1",
                branch_id="s1:bad1",
                title="Bad",
                parent_branch_id="s1:main",
                fork_from_run_id="r_sib",
            )
        with pytest.raises(ValueError, match="not visible"):
            fork_branch(
                ledger,
                dag,
                session_id="s1",
                branch_id="s1:bad2",
                title="Bad",
                parent_branch_id="s1:main",
                from_run_id="r_sib",
            )
        with pytest.raises(ValueError, match="not visible"):
            backtrack_branch(
                ledger,
                dag,
                session_id="s1",
                source_branch_id="s1:main",
                new_branch_id="s1:bad3",
                title="Bad",
                reason="bad",
                from_run_id="r_sib",
            )

        # 2. Missing run -> KeyError
        with pytest.raises(KeyError, match="Unknown"):
            backtrack_branch(
                ledger,
                dag,
                session_id="s1",
                source_branch_id="s1:main",
                new_branch_id="s1:bad_missing",
                title="Bad",
                reason="bad",
                from_run_id="r_missing",
            )

        # 3. Post-checkpoint tail run r2 from main rejected when backtracking from s1:sib
        with pytest.raises(ValueError, match="not visible"):
            backtrack_branch(
                ledger,
                dag,
                session_id="s1",
                source_branch_id="s1:sib",
                new_branch_id="s1:bad_tail",
                title="Bad Tail",
                reason="bad",
                from_run_id="r2",
            )

        # 4. Sibling & post-checkpoint artifacts (and lineage descendants) rejected
        for bad_art in ("art_sib", "art_sib_plot", "art_r2"):
            with pytest.raises(ValueError, match="not visible"):
                backtrack_branch(
                    ledger,
                    dag,
                    session_id="s1",
                    source_branch_id="s1:main",
                    new_branch_id=f"s1:bad_{bad_art}",
                    title="Bad Art",
                    reason="bad",
                    from_run_id="r1",
                    from_artifact_ids=(bad_art,),
                )

        # 5. Missing/invalid DAG node rejected in fork_branch and ExecutionDAG.record
        with pytest.raises(ValueError, match="Invalid"):
            fork_branch(
                ledger,
                dag,
                session_id="s1",
                branch_id="s1:bad_dag_hex",
                title="Bad",
                parent_branch_id="s1:main",
                from_dag_node="not-a-digest",
            )
        with pytest.raises(FileNotFoundError, match="Missing DAG"):
            fork_branch(
                ledger,
                dag,
                session_id="s1",
                branch_id="s1:bad_dag_missing",
                title="Bad",
                parent_branch_id="s1:main",
                from_dag_node="f" * 64,
            )
        with pytest.raises(FileNotFoundError, match="Missing DAG parent node"):
            dag.record(kind="bad_parent", payload={"x": 1}, parents=("f" * 64,))

        assert ledger.verify_chain()[0] is True
        assert dag.verify_root()[0] is True


def test_g3_automatic_transitive_invalidation_and_idempotent_joint_families() -> None:
    """G3: backtrack_branch auto-invalidates post-checkpoint items; preserves kept checkpoint."""
    from devharness.custody.epistemic import backtrack_branch, retire_branch_with_invalidation

    with tempfile.TemporaryDirectory(prefix="dh_g3_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        ledger = CustodyLedger(
            ws / ".devharness-daemon" / "devharness.sqlite3", workspace_mode="public_only"
        )
        dag = ExecutionDAG(ws / ".devharness-daemon" / "dag")
        ledger.create_session(session_id="s1", title="G3", workspace_mode="public_only")

        for aid in ("aim_kept", "aim_post"):
            propose_aim(
                ledger,
                session_id="s1",
                branch_id="s1:main",
                aim_id=aid,
                kind="bulk_de",
                question=f"Q {aid}",
                estimand="log2FC",
                claim_type="differential_expression",
                definition={},
            )
            transition_aim(ledger, session_id="s1", aim_id=aid, target_state="E1")
            transition_aim(ledger, session_id="s1", aim_id=aid, target_state="E2")

        with closing(_L1Workflow(ws)) as flow:
            kept = flow.run("aim_kept", "p_kept")
            kept_review = flow.seal("aim_kept", kept)
            post = flow.run("aim_post", "p_post")
            post_review = flow.seal("aim_post", post)
        # The post-checkpoint run also produced art_2 and its dependent plot.
        ledger.register_artifact(
            artifact_id="art_2",
            session_id="s1",
            relative_path="out/r2.csv",
            sha256="2" * 64,
            fmt="csv",
            measurement_class="derived_result",
            count_1_verified=False,
            tainted_noncount=True,
            privacy_class="public",
            source_lane="tier1_curated",
            metadata={},
        )
        ledger.register_artifact(
            artifact_id="plot_2",
            session_id="s1",
            relative_path="out/plot2.png",
            sha256="3" * 64,
            fmt="png",
            measurement_class="plot_spec",
            count_1_verified=False,
            tainted_noncount=True,
            privacy_class="public",
            source_lane="export",
            metadata={},
            parents=(("art_2", "plot_source"),),
        )
        with ledger.transaction() as c:
            add_dependency_edge(
                c,
                session_id="s1",
                source_kind="run",
                source_id=post,
                target_kind="artifact",
                target_id="art_2",
                edge_use="compute",
            )
        for fam_id, aim_id, run_id in (
            ("fam_kept", "aim_kept", kept),
            ("fam_post", "aim_post", post),
        ):
            spec = {"aim_ids": [aim_id], "run_ids": [run_id]}
            rel = {"released": True}
            ssha = sha256_json(spec)
            rlsha = sha256_json(rel)
            with ledger.transaction() as c:
                c.execute(
                    "INSERT INTO joint_families (family_id, session_id, procedure, status, "
                    "specification_json, specification_sha256, release_json, release_sha256, "
                    "created_at) VALUES (?, 's1', 'BH', 'released', ?, ?, ?, ?, 'now')",
                    (fam_id, canonical_json_str(spec), ssha, canonical_json_str(rel), rlsha),
                )
                ledger.append_event(
                    c,
                    session_id="s1",
                    kind="joint_family_frozen",
                    payload={
                        "family_id": fam_id,
                        "procedure": "BH",
                        "specification_sha256": ssha,
                    },
                )
                ledger.append_event(
                    c,
                    session_id="s1",
                    kind="joint_family_released",
                    payload={"family_id": fam_id, "release_sha256": rlsha},
                )

        # Backtrack with retire_source=False -> must NOT auto-invalidate anything
        bt_keep = backtrack_branch(
            ledger,
            dag,
            session_id="s1",
            source_branch_id="s1:main",
            new_branch_id="s1:parallel",
            title="Parallel",
            reason="parallel exploration",
            from_run_id=kept,
            retire_source=False,
            invalidate_aim_ids=(),
        )
        assert bt_keep["invalidation_impact"] == []

        # Backtrack with retire_source=True and invalidate_aim_ids=() -> auto-invalidates tail!
        bt = backtrack_branch(
            ledger,
            dag,
            session_id="s1",
            source_branch_id="s1:main",
            new_branch_id="s1:clean",
            title="Clean",
            reason="drop post-checkpoint tail",
            from_run_id=kept,
            retire_source=True,
            invalidate_aim_ids=(),
        )
        impacted = {(item["kind"], item["id"]) for item in bt["invalidation_impact"]}
        assert ("run", post) in impacted
        assert ("artifact", "art_2") in impacted
        assert ("artifact", "plot_2") in impacted
        assert ("aim", "aim_post") in impacted
        assert ("critic_review", post_review) in impacted
        assert ("joint_bh_family", "fam_post") in impacted
        assert ("aim", "aim_kept") not in impacted
        assert ("critic_review", kept_review) not in impacted
        assert ("joint_bh_family", "fam_kept") not in impacted

        with ledger.transaction() as c:
            aims_map = {
                str(r["aim_id"]): (str(r["epistemic_state"]), str(r["disposition"]))
                for r in c.execute(
                    "SELECT aim_id, epistemic_state, disposition FROM aims WHERE session_id='s1'"
                ).fetchall()
            }
            rev_map = {
                str(r["review_id"]): int(r["stale"])
                for r in c.execute(
                    "SELECT review_id, stale FROM critic_reviews WHERE session_id='s1'"
                ).fetchall()
            }
            fam_map = {
                str(r["family_id"]): str(r["status"])
                for r in c.execute(
                    "SELECT family_id, status FROM joint_families WHERE session_id='s1'"
                ).fetchall()
            }
        assert aims_map["aim_post"] == ("E1", "invalidated")
        assert aims_map["aim_kept"] == ("E6", "sealed")
        assert rev_map == {post_review: 1, kept_review: 0}
        assert fam_map == {"fam_post": "invalidated", "fam_kept": "released"}

        # Idempotent re-invalidation of already-invalidated joint_families must NOT crash
        rep2 = propagate_invalidation(
            ledger,
            session_id="s1",
            seeds=[("joint_bh_family", "fam_post", "compute")],
            reason="idempotent re-invalidation",
        )
        assert ("joint_bh_family", "fam_post") in rep2.impact

        # retire_branch_with_invalidation on s1:parallel (with an aim on it)
        propose_aim(
            ledger,
            session_id="s1",
            branch_id="s1:parallel",
            aim_id="aim_par",
            kind="bulk_de",
            question="Q par",
            estimand="log2FC",
            claim_type="differential_expression",
            definition={},
        )
        transition_aim(ledger, session_id="s1", aim_id="aim_par", target_state="E1")
        transition_aim(ledger, session_id="s1", aim_id="aim_par", target_state="E2")
        ret_res = retire_branch_with_invalidation(
            ledger,
            dag,
            session_id="s1",
            branch_id="s1:parallel",
            reason="superseded",
            superseded_by_branch_id="s1:clean",
        )
        assert ret_res["status"] == "retired"
        assert any(i["id"] == "aim_par" for i in ret_res["invalidation_impact"])
        assert ledger.verify_chain()[0] is True
        assert dag.verify_root()[0] is True


def test_g4_streaming_dag_65mb_dedup_readonly_and_bad_previous(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """G4: Streaming >64 MiB verification, shared-object dedup, read_only guards, and ../x check."""
    with tempfile.TemporaryDirectory(prefix="dh_g4_dag_") as tmpdir:
        base = Path(tmpdir).resolve()
        dag_dir = base / "dag"
        dag = ExecutionDAG(dag_dir)

        # >64 MiB sparse regular file verifies via streaming without 64 MiB limit
        big_file = base / "big_65mb.bin"
        with big_file.open("wb") as fh:
            fh.seek(65 * 1024 * 1024 - 1)
            fh.write(b"\x01")
        big_sha = dag.store_file(big_file)
        n1 = dag.record(kind="big_1", payload={"i": 1}, object_digests=(big_sha,))
        dag.record(kind="big_2", payload={"i": 2}, parents=(n1,), object_digests=(big_sha,))

        hash_calls: list[str] = []
        orig_hash = dag._hash_regular_streaming

        def _counting_hash(dir_path: Path, name: str, *, chunk_size: int = 1024 * 1024) -> str:
            hash_calls.append(name)
            return orig_hash(dir_path, name, chunk_size=chunk_size)

        with monkeypatch.context() as mp:
            mp.setattr(dag, "_hash_regular_streaming", _counting_hash)
            ok, count = dag.verify_root()
        assert ok is True and count == 2
        # Shared 65 MiB object is hashed only ONCE across 2 nodes
        assert hash_calls == [big_sha]

        # Read-only DAG rejects all mutating operations
        ro_dag = ExecutionDAG(dag_dir, read_only=True)
        assert ro_dag.verify_root() == (True, 2)
        with pytest.raises(PermissionError, match="read-only"):
            ro_dag.store_bytes(b"x")
        with pytest.raises(PermissionError, match="read-only"):
            ro_dag.store_file(big_file)
        with pytest.raises(PermissionError, match="read-only"):
            ro_dag.record(kind="ro", payload={})
        with pytest.raises(PermissionError, match="read-only"):
            ro_dag.begin_staged_record(kind="ro", payload={})

        # store_file rejects non-regular directory without leaking fd
        with pytest.raises(ValueError, match="regular"):
            dag.store_file(dag_dir)

        # Node with invalid previous "../evil" is rejected cleanly before opening ../evil.json
        bad_node = {
            "schema_version": "devharness.dag-node/2",
            "kind": "forged",
            "previous": "../evil",
            "parents": [],
            "objects": [],
            "payload": {},
            "recorded_at": "2026-01-01T00:00:00Z",
        }
        bad_raw = canonical_json_bytes(bad_node)
        bad_sha = sha256_json(bad_node)
        (dag.nodes_dir / f"{bad_sha}.json").write_bytes(bad_raw)
        dag.root_file.chmod(0o600)
        dag.root_file.write_text(bad_sha + "\n", encoding="ascii")
        with pytest.raises(ValueError, match="Invalid previous reference"):
            dag.verify_root()


def test_branch_tree_50_hops_cycle_rejection_concurrent_verify_and_os_readonly() -> None:
    """50-branch tree/ancestry, cycle detection, concurrent verify_chain, and chmod 0500/0400."""
    import concurrent.futures

    with tempfile.TemporaryDirectory(prefix="dh_tree_ro_") as tmpdir:
        base = Path(tmpdir).resolve()
        ws = base / "ws"
        init_workspace_policy(ws, "public_only")
        db_dir = ws / ".devharness-daemon"
        db = db_dir / "devharness.sqlite3"
        ledger = CustodyLedger(db, workspace_mode="public_only")
        ledger.create_session(session_id="s1", title="Tree", workspace_mode="public_only")

        parent = "s1:main"
        for idx in range(1, 50):
            bid = f"s1:b{idx}"
            ledger.create_branch(
                session_id="s1", branch_id=bid, title=f"Branch {idx}", parent_branch_id=parent
            )
            parent = bid

        tree = ledger.branch_tree("s1")
        assert len(tree) == 50
        ancestry = ledger.branch_ancestry("s1", "s1:b49")
        assert len(ancestry) == 50
        assert ancestry[0]["branch_id"] == "s1:main"
        assert ancestry[-1]["branch_id"] == "s1:b49"
        assert [a["depth"] for a in ancestry] == list(range(50))

        # Concurrent verify_chain() during continuous WAL writes -> 0 false-positive errors
        def _writer() -> None:
            for j in range(12):
                ledger.register_artifact(
                    artifact_id=f"conc_art_{j}",
                    session_id="s1",
                    relative_path=f"data/c_{j}.csv",
                    sha256="a" * 64,
                    fmt="csv",
                    measurement_class="raw_integer_counts",
                    count_1_verified=True,
                    tainted_noncount=False,
                    privacy_class="public",
                    source_lane="intake",
                    metadata={},
                )

        def _reader() -> None:
            for _ in range(12):
                ok, _, _ = ledger.verify_chain()
                assert ok is True

        with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
            f1 = pool.submit(_writer)
            f2 = pool.submit(_reader)
            f1.result()
            f2.result()

        # OS read-only directory (0500) + read-only DB (0400) verifies via ?mode=ro&immutable=1
        raw_c = sqlite3.connect(db)
        try:
            raw_c.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        finally:
            raw_c.close()
        for suffix in ("-wal", "-shm"):
            sc = Path(f"{db}{suffix}")
            if sc.exists():
                sc.unlink()
        os.chmod(db, 0o400)
        os.chmod(db_dir, 0o500)
        try:
            ro_led = CustodyLedger(db, read_only=True)
            assert ro_led.verify_chain()[0] is True
            assert len(ro_led.branch_ancestry("s1", "s1:b49")) == 50
        finally:
            os.chmod(db_dir, 0o700)
            os.chmod(db, 0o600)

        # Non-empty -wal in 0500 dir MUST fail rather than silently ignoring uncheckpointed WAL
        wal_sc = Path(f"{db}-wal")
        wal_sc.write_bytes(b"uncheckpointed-wal-placeholder")
        os.chmod(wal_sc, 0o400)
        os.chmod(db, 0o400)
        os.chmod(db_dir, 0o500)
        try:
            ro_wal = CustodyLedger(db, read_only=True)
            with pytest.raises(sqlite3.OperationalError):
                ro_wal.verify_chain()
        finally:
            os.chmod(db_dir, 0o700)
            os.chmod(db, 0o600)
            os.chmod(wal_sc, 0o600)
            wal_sc.unlink()

        # Branch parent cycle in DB is caught by branch_tree, branch_ancestry, and verify_chain
        conn = sqlite3.connect(db)
        try:
            trig = str(
                conn.execute(
                    "SELECT sql FROM sqlite_master WHERE type='trigger' "
                    "AND name='branches_monotonic_status'"
                ).fetchone()[0]
            )
            with conn:
                conn.execute("DROP TRIGGER branches_monotonic_status")
                conn.execute(
                    "UPDATE branches SET parent_branch_id = 's1:b49' WHERE branch_id = 's1:main'"
                )
                conn.execute(trig)
        finally:
            conn.close()
        with pytest.raises(ValueError, match="Cycle detected"):
            ledger.branch_tree("s1")
        with pytest.raises(ValueError, match="Cycle detected"):
            ledger.branch_ancestry("s1", "s1:b49")
        with pytest.raises(ValueError, match="Branch disagrees with chained events"):
            ledger.verify_chain()


def test_aim_branch_guards_lineage_session_retire_and_trust_hardlink() -> None:
    """Reject cross-session/retired aim ops, cross-session lineage, self-retire, hardlink chmod."""
    from devharness.custody.trust import init_trust_store

    with tempfile.TemporaryDirectory(prefix="dh_misc_guards_") as tmpdir:
        base = Path(tmpdir).resolve()
        ws = base / "ws"
        init_workspace_policy(ws, "public_only")
        ledger = CustodyLedger(
            ws / ".devharness-daemon" / "devharness.sqlite3", workspace_mode="public_only"
        )
        dag = ExecutionDAG(ws / ".devharness-daemon" / "dag")
        ledger.create_session(session_id="s1", title="S1", workspace_mode="public_only")
        ledger.create_session(session_id="s2", title="S2", workspace_mode="public_only")

        # Cross-session aim branch rejected
        with pytest.raises(KeyError, match="Unknown branch_id"):
            propose_aim(
                ledger,
                session_id="s1",
                branch_id="s2:main",
                aim_id="a_cross",
                kind="bulk_de",
                question="Q",
                estimand="log2FC",
                claim_type="differential_expression",
                definition={},
            )

        # Retired branch rejects propose_aim and E1..E6 transitions, but allows E_ABSTAIN
        ledger.create_branch(
            session_id="s1", branch_id="s1:b_ret", title="RetireMe", parent_branch_id="s1:main"
        )
        propose_aim(
            ledger,
            session_id="s1",
            branch_id="s1:b_ret",
            aim_id="a_ret",
            kind="bulk_de",
            question="Q",
            estimand="log2FC",
            claim_type="differential_expression",
            definition={},
        )
        ledger.retire_branch(session_id="s1", branch_id="s1:b_ret", reason="done")
        with pytest.raises(ValueError, match="retired"):
            propose_aim(
                ledger,
                session_id="s1",
                branch_id="s1:b_ret",
                aim_id="a_ret2",
                kind="bulk_de",
                question="Q",
                estimand="log2FC",
                claim_type="differential_expression",
                definition={},
            )
        with pytest.raises(ValueError, match="retired branch"):
            transition_aim(ledger, session_id="s1", aim_id="a_ret", target_state="E1")
        res_abs = transition_aim(
            ledger,
            session_id="s1",
            aim_id="a_ret",
            target_state="E_ABSTAIN",
            outcome=calibrated_abstention(
                reason_code="BRANCH_RETIRED",
                explanation="retired before analysis",
                blocking_gates=["active_branch"],
            ),
            reason="retired",
        )
        assert res_abs["epistemic_state"] == "E_ABSTAIN"

        # E3/E5/E6 cannot use run/plan from sibling branch
        ledger.create_branch(
            session_id="s1", branch_id="s1:sib", title="Sib", parent_branch_id="s1:main"
        )
        _seed_completed_run(
            ledger,
            dag,
            session_id="s1",
            branch_id="s1:sib",
            plan_id="p_sib",
            run_id="r_sib",
            aim_id="a_main",
        )
        propose_aim(
            ledger,
            session_id="s1",
            branch_id="s1:main",
            aim_id="a_main",
            kind="bulk_de",
            question="Q",
            estimand="log2FC",
            claim_type="differential_expression",
            definition={},
        )
        transition_aim(ledger, session_id="s1", aim_id="a_main", target_state="E1")
        transition_aim(ledger, session_id="s1", aim_id="a_main", target_state="E2")
        with pytest.raises(ValueError, match="not visible"):
            transition_aim(
                ledger, session_id="s1", aim_id="a_main", target_state="E3", run_id="r_sib"
            )

        # Self-superseding and unknown/retired superseded_by_branch_id rejected
        with pytest.raises(ValueError, match="supersede itself"):
            ledger.retire_branch(
                session_id="s1", branch_id="s1:sib", superseded_by_branch_id="s1:sib"
            )
        with pytest.raises(ValueError, match="Unknown superseded_by_branch_id"):
            ledger.retire_branch(
                session_id="s1", branch_id="s1:sib", superseded_by_branch_id="s1:missing"
            )
        with pytest.raises(ValueError, match="not active"):
            ledger.retire_branch(
                session_id="s1", branch_id="s1:sib", superseded_by_branch_id="s1:b_ret"
            )

        # Cross-session artifact lineage rejected
        ledger.register_artifact(
            artifact_id="art_s2",
            session_id="s2",
            relative_path="data/s2.csv",
            sha256="a" * 64,
            fmt="csv",
            measurement_class="raw_integer_counts",
            count_1_verified=True,
            tainted_noncount=False,
            privacy_class="public",
            source_lane="intake",
            metadata={},
        )
        with pytest.raises(ValueError, match="Cross-session artifact lineage"):
            ledger.register_artifact(
                artifact_id="art_s1_bad",
                session_id="s1",
                relative_path="data/s1.csv",
                sha256="b" * 64,
                fmt="csv",
                measurement_class="derived_result",
                count_1_verified=False,
                tainted_noncount=True,
                privacy_class="public",
                source_lane="tier1_curated",
                metadata={},
                parents=(("art_s2", "input"),),
            )

        # Hardlinked signers.json preserves 0o400 on overwrite failure
        _priv, pub = generate_ed25519_keypair()
        signer = TrustedSigner(key_id="k1", subject_id="alice", role="author", public_key_pem=pub)
        init_trust_store(ws, [signer])
        signers_file = ws / ".devharness-trust" / "signers.json"
        ext_link = base / "ext_signers.json"
        os.link(signers_file, ext_link)
        assert (signers_file.stat().st_mode & 0o777) == 0o400
        with pytest.raises(PermissionError, match="nlink=1"):
            init_trust_store(ws, [signer], overwrite=True)
        assert (ext_link.stat().st_mode & 0o777) == 0o400


def _stat_with_nlink(st: os.stat_result, nlink: int, mode: int | None = None) -> os.stat_result:
    return os.stat_result(
        (
            st.st_mode if mode is None else mode,
            st.st_ino,
            st.st_dev,
            nlink,
            st.st_uid,
            st.st_gid,
            st.st_size,
            int(st.st_atime),
            int(st.st_mtime),
            int(st.st_ctime),
        )
    )


def test_validate_db_and_sidecars_transient_unlinked_wal_shm(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Tolerate transient st_nlink==0 on sidecars while rejecting hardlinks and main DB nlink!=1."""
    import stat as stat_mod

    with tempfile.TemporaryDirectory(prefix="dh_wal_race_") as tmpdir:
        base = Path(tmpdir).resolve()
        ws = base / "ws"
        init_workspace_policy(ws, "public_only")
        db = ws / ".devharness-daemon" / "devharness.sqlite3"
        ledger = CustodyLedger(db, workspace_mode="public_only")
        ledger.create_session(session_id="s1", title="Race", workspace_mode="public_only")
        for suffix in ("-wal", "-shm"):
            Path(f"{db}{suffix}").write_bytes(b"")

        orig_stat = os.stat
        orig_open = os.open
        orig_fstat = os.fstat

        def _patch_stat(
            target_suffixes: tuple[str, ...],
            nlink: int,
            mode: int | None = None,
            *,
            exact_name: str | None = None,
        ) -> None:
            def _wrapped(
                path: str | bytes | os.PathLike[str] | os.PathLike[bytes],
                *,
                dir_fd: int | None = None,
                follow_symlinks: bool = True,
            ) -> os.stat_result:
                res = orig_stat(path, dir_fd=dir_fd, follow_symlinks=follow_symlinks)
                if isinstance(path, str) and (
                    (exact_name is not None and path == exact_name)
                    or (target_suffixes and path.endswith(target_suffixes))
                ):
                    return _stat_with_nlink(res, nlink, mode=mode)
                return res

            monkeypatch.setattr(os, "stat", _wrapped)

        # 1. Transient st_nlink == 0 on -wal and -shm is tolerated (fix_perms=False & True)
        _patch_stat(("-wal", "-shm"), 0)
        ledger._validate_db_and_sidecars(fix_perms=False)
        ledger._validate_db_and_sidecars(fix_perms=True)
        monkeypatch.undo()

        # 2. In fix_perms=True, FileNotFoundError on os.open (-wal) and finfo.st_nlink == 0 (-shm)
        #    continue cleanly.
        _patch_stat(("-wal", "-shm"), 1, mode=stat_mod.S_IFREG | 0o644)

        def _open_wal_gone(
            path: str | bytes | os.PathLike[str] | os.PathLike[bytes],
            flags: int,
            mode: int = 0o777,
            *,
            dir_fd: int | None = None,
        ) -> int:
            if isinstance(path, str) and path.endswith("-wal"):
                raise FileNotFoundError(path)
            return orig_open(path, flags, mode, dir_fd=dir_fd)

        def _fstat_shm_zero(fd: int) -> os.stat_result:
            res = orig_fstat(fd)
            if stat_mod.S_ISREG(res.st_mode):
                return _stat_with_nlink(res, 0)
            return res

        monkeypatch.setattr(os, "open", _open_wal_gone)
        monkeypatch.setattr(os, "fstat", _fstat_shm_zero)
        ledger._validate_db_and_sidecars(fix_perms=True)
        monkeypatch.undo()

        # 3. Hardlink (st_nlink > 1) on -wal / -shm is still rejected
        for suffix in ("-wal", "-shm"):
            _patch_stat((suffix,), 2)
            with pytest.raises(PermissionError, match="nlink=1"):
                ledger._validate_db_and_sidecars(fix_perms=False)
            monkeypatch.undo()

        # 4. Main DB file strictly enforces st_nlink == 1 (rejects both 0 and 2)
        for bad_nlink in (0, 2):
            _patch_stat((), bad_nlink, exact_name=db.name)
            with pytest.raises(PermissionError, match="nlink=1"):
                ledger._validate_db_and_sidecars(fix_perms=False)
            monkeypatch.undo()
