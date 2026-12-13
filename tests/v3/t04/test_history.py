from pathlib import Path
from shutil import copytree
from typing import Any

import pytest

from devharness.custody.canonical import canonical_json_bytes, canonical_json_str, sha256_json
from devharness.custody.epistemic import calibrated_abstention, propose_aim, transition_aim
from devharness.custody.legacy_v2.history import KeyHistory
from devharness.custody.legacy_v2.reader import inspect_archive
from devharness.custody.legacy_v2.snapshot import DAG
from devharness.custody.policy import init_workspace_policy
from devharness.custody.trust import (
    TrustedSigner,
    build_approval_payload,
    generate_ed25519_keypair,
    public_key_fingerprint,
    sign_approval,
)
from devharness.custody.v3.codec import Refusal
from devharness.runtime.daemon import DaemonStartupConfig, WorkspaceDaemon
from devharness.runtime.executor import ExecutionRequest, RuntimeExecutor

from .test_migration import service
from .test_reader import inventory


def history(root: Path) -> KeyHistory:
    root.mkdir(mode=0o700)
    init_workspace_policy(root, "public_only")
    daemon = WorkspaceDaemon(
        workspace=root,
        mode="mcp_public",
        startup_config=DaemonStartupConfig(mode="mcp_public", session_secret="x" * 32),
    )
    ledger = daemon.ledger

    def failed(**kwargs: Any) -> dict[str, Any]:
        raise ValueError("synthetic failure")

    try:
        for sid in ("s", "t"):
            ledger.create_session(session_id=sid, title=sid, workspace_mode="public_only")
            propose_aim(
                ledger,
                session_id=sid,
                aim_id="shared",
                kind="bulk_de",
                question="synthetic",
                estimand="fixture",
                claim_type="differential_expression",
                definition={},
            )
        executor = RuntimeExecutor(
            workspace=root,
            ledger=ledger,
            dag=daemon.dag,
            policy=daemon.policy,
            tier1_handlers={"matrix_audit": failed},
        )
        failed_request = ExecutionRequest(
            session_id="s",
            branch_id="s:main",
            kernel_id="matrix_audit",
            execution_lane="tier1_curated",
            purpose="exploratory",
            parameters={},
        )
        assert executor.execute_tier1(failed_request).status == "failed"
        request = ExecutionRequest(
            session_id="s",
            branch_id="s:main",
            kernel_id="bulk_de",
            execution_lane="tier1_curated",
            aim_id="shared",
            purpose="confirmatory",
            design_regime="two_arm_independent_counts",
            parameters={},
        )
        plan = executor.freeze_plan(request)
        pid = plan["plan_id"]
        digest = plan["plan_sha256"]
        signers = []
        for role in ("author", "reviewer"):
            priv, pub = generate_ed25519_keypair()
            key = TrustedSigner(key_id=role, role=role, subject_id=role, public_key_pem=pub)
            signers.append(key)
            payload = build_approval_payload(
                plan_sha256=digest, plan_id=pid, session_id="s", revision=1, signer=key
            )
            daemon.record_signed_approval(
                session_id="s",
                plan_id=pid,
                plan_sha256=digest,
                approval=sign_approval(payload, priv),
                trusted_signers={role: key},
            )
        for status in ("abstained", "completed"):
            result = {"synthetic": status}
            obj = daemon.dag.store_bytes(canonical_json_bytes(result))
            receipt = dict(
                schema_version="devharness.receipt/2",
                run_id=status,
                plan_id=pid,
                session_id="s",
                aim_id="shared",
                status=status,
                branch_id="s:main",
                workspace_mode="public_only",
                calibration_status="calibrated_L2",
                evidence_tier="L2" if status == "completed" else "none",
                clinical_release_allowed=False,
                result_sha256=obj,
            )
            node = daemon.dag.record(kind="run_" + status, payload=receipt, object_digests=(obj,))
            with ledger.transaction() as conn:
                conn.execute(
                    """INSERT INTO runs (run_id,session_id,plan_id,plan_sha256,status,
                backend,tasks_json,receipt_json,receipt_sha256,evidence_tier,
                clinical_release_allowed,created_at,updated_at) VALUES
                (?,'s',?,?,?,'tier1_python','[]',?,?,?,0,'now','now')""",
                    (
                        status,
                        pid,
                        digest,
                        "failed" if status == "abstained" else status,
                        canonical_json_str(receipt),
                        sha256_json(receipt),
                        receipt["evidence_tier"],
                    ),
                )
                ledger.append_event(
                    conn,
                    session_id="s",
                    kind="run_" + status,
                    payload=dict(
                        run_id=status,
                        plan_id=pid,
                        plan_sha256=digest,
                        status=status,
                        receipt_sha256=sha256_json(receipt),
                        calibration_status="calibrated_L2",
                        evidence_tier=receipt["evidence_tier"],
                        dag_node_sha256=node,
                    ),
                )
        review = dict(
            review_id="review",
            verdict="PASS",
            claim_tier="L2",
            holds=[],
            clinical_release_allowed=False,
        )
        with ledger.transaction() as conn:
            conn.execute(
                """INSERT INTO critic_reviews (review_id,session_id,aim_id,run_id,
            verdict,claim_tier,stale,report_json,report_sha256,created_at)
            VALUES ('review','s','shared','completed','PASS','L2',0,?,?,'now')""",
                (canonical_json_str(review), sha256_json(review)),
            )
            ledger.append_event(
                conn,
                session_id="s",
                kind="critic_reviewed",
                payload=dict(
                    review_id="review",
                    aim_id="shared",
                    run_id="completed",
                    verdict="PASS",
                    claim_tier="L2",
                    report_sha256=sha256_json(review),
                ),
            )
        transition_aim(ledger, session_id="s", aim_id="shared", target_state="E1")
        transition_aim(ledger, session_id="s", aim_id="shared", target_state="E5", plan_id=pid)
        transition_aim(
            ledger,
            session_id="s",
            aim_id="shared",
            target_state="E6",
            run_id="completed",
            review_id="review",
            requested_tier="L2",
        )
        transition_aim(
            ledger,
            session_id="s",
            aim_id="shared",
            target_state="E_ABSTAIN",
            outcome=calibrated_abstention(
                reason_code="WITHDRAWN", explanation="fixture", blocking_gates=["design"]
            ),
            reason="withdrawn",
        )
        assert ledger.verify_chain()[0]
        return KeyHistory(tuple(signers), (public_key_fingerprint(signers[0].public_key_pem),))
    finally:
        daemon.close()


def test_originals(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    keys = history(root)
    before = inventory(root)
    view = inspect_archive(root, tmp_path, keys)
    assert [r[1] for r in view.outcomes] == ["failed", "abstained", "completed"]
    assert view.outcomes[-1][-1] == "L2" and view.stale == ("review",)
    assert ("s", "shared", "E_ABSTAIN", "none") in view.aims
    assert [r[1] for r in view.signatures] == ["verified_revoked", "verified"]
    rotated = keys.keys[0].model_copy(update={"public_key_pem": generate_ed25519_keypair()[1]})
    assert inspect_archive(root, tmp_path, KeyHistory((rotated,))).signatures[0][1] == "unverified"
    m = service(tmp_path / "store")
    receipt = m.run(root, retained=m.store.prefix(), keys=keys)
    rows = next(r for r in receipt.records if r.name == "IdentifierMap").payload["bindings"]
    aims = [r for r in rows if r["kind"] == "aim"]
    assert [r["session_id"] for r in aims] == ["s", "t"]
    assert len({r["replacement"] for r in aims}) == 2
    assert inventory(root) == before


@pytest.mark.parametrize("fault", ["object", "head", "mixed", "truncated"])
def test_unknown(tmp_path: Path, fault: str) -> None:
    root = tmp_path / "archive"
    history(root)
    dag = root / DAG
    if fault == "object":
        next((dag / "objects").iterdir()).unlink()
    elif fault == "head":
        (dag / "root.sha256").unlink()
    elif fault == "mixed":
        other = tmp_path / "other"
        history(other)
        (root / DAG).rename(tmp_path / "saved")
        copytree(other / DAG, root / DAG)
    else:
        node = next((dag / "nodes").iterdir())
        node.chmod(0o600)
        node.write_bytes(b"{")
    with pytest.raises(Refusal):
        inspect_archive(root, tmp_path)


def test_rehashed_wrong_result(tmp_path: Path) -> None:
    import json

    from devharness.custody.dag import ExecutionDAG

    root = tmp_path / "source"
    history(root)
    dag = ExecutionDAG(root / DAG, read_only=True)
    original = dag.nodes_dir / (dag.head() + ".json")
    node = json.loads(original.read_bytes())
    node["objects"] = [
        next(
            obj.name
            for obj in dag.objects_dir.iterdir()
            if obj.name != node["payload"]["result_sha256"]
        )
    ]
    digest = sha256_json(node)
    original.unlink()
    (dag.nodes_dir / (digest + ".json")).write_bytes(canonical_json_bytes(node))
    dag.root_file.chmod(0o600)
    dag.root_file.write_text(digest)
    assert dag.verify_root()[0]
    with pytest.raises(Refusal):
        inspect_archive(root, tmp_path)


def test_read_only_entry_point(tmp_path: Path) -> None:
    import json
    import subprocess
    import sys

    from devharness.custody.trust import init_trust_store

    source = tmp_path / "archive"
    keys = history(source)
    init_trust_store(source, keys.keys)
    before = inventory(source)
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "devharness.interfaces.legacy_v2",
            "archive",
            str(source),
            str(tmp_path),
        ],
        capture_output=True,
        check=True,
    )
    report = json.loads(result.stdout)
    assert report["unverified_signatures"] == 0
    assert report["verified_signatures"] == 2
    assert report["stale_reviews"] == 1 and report["replayable"] is False
    assert inventory(source) == before
