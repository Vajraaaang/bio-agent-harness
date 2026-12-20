"""Public V2 emitter compatibility, including ledger-only approval events."""

import json
from contextlib import closing
from pathlib import Path
from typing import Any

import pytest

from devharness.custody.legacy_v2.reader import inspect_archive
from devharness.custody.policy import init_workspace_policy
from devharness.custody.trust import (
    TrustedSigner,
    build_approval_payload,
    generate_ed25519_keypair,
    init_trust_store,
    sign_approval,
)
from devharness.interfaces.mcp_server import DevHarnessMcpController

from .test_migration import service
from .test_reader import inventory


def call(ctrl: DevHarnessMcpController, name: str, **args: Any) -> dict[str, Any]:
    response = ctrl.call_tool(name, dict(session_id="s", **args))[0]
    assert response.type == "text"
    result: dict[str, Any] = json.loads(response.text)
    assert result["ok"], result
    return result


def emit(root: Path, action: str) -> None:
    init_workspace_policy(root, "public_only")
    with closing(DevHarnessMcpController(root)) as ctrl:
        call(ctrl, "session_open", title="Synthetic")
        if action == "approve":
            call(
                ctrl,
                "aim_propose",
                aim_id="aim",
                kind="bulk_de",
                question="Synthetic",
                estimand="fixture",
                claim_type="differential_expression",
            )
            call(ctrl, "aim_transition", aim_id="aim", target_state="E1")
            plan = call(
                ctrl,
                "plan_freeze",
                aim_id="aim",
                kernel_id="bulk_de",
                parameters={},
                operator_acknowledged_l1=True,
            )
            assert plan["calibration_status"] == "operator_acknowledged_L1"
            keys = []
            approvals = []
            for role in ("author", "reviewer"):
                private, public = generate_ed25519_keypair()
                key = TrustedSigner(key_id=role, subject_id=role, role=role, public_key_pem=public)
                keys.append(key)
                payload = build_approval_payload(
                    plan_id=plan["plan_id"],
                    session_id="s",
                    plan_sha256=plan["plan_sha256"],
                    revision=plan["session_revision"],
                    signer=key,
                )
                approvals.append(sign_approval(payload, private).model_dump(mode="json"))
            init_trust_store(root, keys)
            call(
                ctrl,
                "aim_transition",
                aim_id="aim",
                plan_id=plan["plan_id"],
                target_state="E5",
                approvals=approvals,
            )
        else:
            call(
                ctrl,
                "branch_manage",
                action="create" if action == "retire" else action,
                branch_id="alt",
                parent_branch_id="s:main",
                reason="revisit" if action == "backtrack" else "",
            )
            if action == "retire":
                call(ctrl, "branch_manage", action="retire", branch_id="alt", reason="done")
        assert ctrl.ledger.verify_chain()[0] and ctrl.dag.verify_root()[0]


@pytest.mark.parametrize("action", ["create", "retire", "backtrack", "approve"])
def test_real_mcp(tmp_path: Path, action: str) -> None:
    source = tmp_path / "archive"
    emit(source, action)
    before = inventory(source)
    archive = inspect_archive(source, tmp_path)
    if action == "approve":
        assert [v for _, v in archive.signatures] == ["verified", "verified"]
        assert archive.aims[0][2] == "E5"
    m = service(tmp_path / "dest")
    result = m.run(source, retained=m.store.prefix())
    assert result.receipt.payload["source_event_count"] == archive.events
    assert inventory(source) == before


@pytest.mark.parametrize("style", ["fork", "ledger", "parentless"])
def test_branch_without_dag(tmp_path: Path, style: str) -> None:
    from devharness.custody.dag import ExecutionDAG
    from devharness.custody.epistemic import fork_branch
    from devharness.custody.legacy_v2.snapshot import DAG
    from devharness.custody.v3.codec import Refusal

    from .test_reader import fixture

    source = tmp_path / "archive"
    ledger = fixture(source)
    if style == "ledger":
        ledger.create_branch(
            session_id="first", branch_id="alt", title="alt", parent_branch_id="first:main"
        )
    else:
        fork_branch(
            ledger,
            ExecutionDAG(source / DAG),
            session_id="first",
            branch_id="alt",
            title="alt",
            parent_branch_id="first:main" if style == "fork" else None,
        )
        assert inspect_archive(source, tmp_path).count == 1
        (source / DAG).rename(tmp_path / "detached")
    if style == "fork":
        with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
            inspect_archive(source, tmp_path)
    else:
        assert inspect_archive(source, tmp_path).unresolved_branches == ("alt",)
    m = service(tmp_path / "dest")
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        m.run(source, retained=m.store.prefix())


@pytest.mark.parametrize("fault", ["inner", "nested", "claim", "surplus", "outer"])
def test_contradictions(tmp_path: Path, fault: str) -> None:
    """Both individual chains remain valid after the injected contradiction."""
    import sqlite3

    from devharness.custody.canonical import canonical_json_bytes, canonical_json_str, sha256_json
    from devharness.custody.dag import ExecutionDAG
    from devharness.custody.ledger import CustodyLedger
    from devharness.custody.legacy_v2.snapshot import DAG, DB
    from devharness.custody.v3.codec import Refusal

    source = tmp_path / "archive"
    emit(source, "approve" if fault in ("claim", "surplus") else "backtrack")
    dag = ExecutionDAG(source / DAG)
    ledger = CustodyLedger(source / DB, read_only=True)
    if fault == "surplus":
        dag.record(kind="approval_verified", payload={"approval_id": "invented"})
    else:
        head = dag.head()
        last = dag.read_node(head)
        data = last["payload"]
        kind = last["kind"]
        data.pop("receipt_sha256")
        if fault == "claim":
            data["claim_tier"] = "L3"
        elif fault == "nested":
            data["branch"]["head_sha256"] = "0" * 64
        elif fault == "inner":
            data["dag_node_sha256"] = head
        data["receipt_sha256"] = (
            "1" * 64
            if fault == "outer"
            else sha256_json(dict(kind=kind, payload=data, clinical_release_allowed=False))
        )
        if fault == "claim":
            with pytest.raises(ValueError, match="v2_prospective_authority_retired"):
                dag.record(kind=kind, payload=data)
            assert dag.head() == head
        with closing(sqlite3.connect(source / DB)) as db, db:
            db.row_factory = sqlite3.Row
            trigger = db.execute(
                "SELECT sql FROM sqlite_master WHERE name='events_no_delete'"
            ).fetchone()[0]
            db.execute("DROP TRIGGER events_no_delete")
            db.execute("DELETE FROM events WHERE seq=(SELECT MAX(seq) FROM events)")
            db.execute(trigger)
            db.execute("UPDATE sqlite_sequence SET seq=seq-1 WHERE name='events'")
            if fault == "claim":
                with pytest.raises(ValueError, match="v2_prospective_authority_retired"):
                    ledger.append_event(db, session_id="s", kind=kind, payload=data)
                # Independently corrupt the offline copy. Even with a consistent hash
                # chain, this wrapper disagrees with the original E5 transition.
                previous = db.execute(
                    "SELECT event_sha256 FROM events ORDER BY seq DESC LIMIT 1"
                ).fetchone()[0]
                event = dict(
                    event_id="evt-forged",
                    session_id="s",
                    kind=kind,
                    payload_sha256=sha256_json(data),
                    prev_sha256=previous,
                    created_at="now",
                )
                db.execute(
                    "INSERT INTO events(event_id,session_id,kind,payload_json,payload_sha256,"
                    "prev_sha256,event_sha256,created_at) VALUES (:event_id,:session_id,:kind,"
                    ":body,:payload_sha256,:prev_sha256,:digest,:created_at)",
                    dict(event, body=canonical_json_str(data), digest=sha256_json(event)),
                )
            else:
                ledger.append_event(db, session_id="s", kind=kind, payload=data)
        dag.root_file.chmod(0o600)
        (dag.nodes_dir / (head + ".json")).unlink()
        digest = sha256_json(last)
        forged = dag.nodes_dir / (digest + ".json")
        forged.write_bytes(canonical_json_bytes(last))
        forged.chmod(0o444)
        dag.root_file.write_text(digest + "\n")
    assert ledger.verify_chain()[0] and dag.verify_root()[0]
    with pytest.raises(Refusal):
        inspect_archive(source, tmp_path)


def test_public_registry_still_refused(tmp_path: Path) -> None:
    from devharness.custody.v3.codec import Refusal

    from .test_reader import fixture

    source = tmp_path / "archive"
    ledger = fixture(source)
    ledger.add_private_identifiers(["synthetic-redaction-marker"])
    with pytest.raises(Refusal, match="FORBIDDEN"):
        inspect_archive(source, tmp_path)
