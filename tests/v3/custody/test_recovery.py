"""A38 storage cases. An external prefix is an input, not a discovery mechanism."""

import json
import sqlite3
from dataclasses import asdict, replace
from hashlib import sha256
from io import BytesIO
from pathlib import Path

import pytest

from devharness.custody.v3.codec import Refusal
from devharness.custody.v3.store import Store

from ..contracts.make_vectors import Corpus, uid
from .fixtures import ACTOR, CODEC, TOKEN, Double, Pipeline, build, ids, proposal, ready


def evidence(request: str, policy: Double) -> tuple[bytes, bytes]:
    fixture = Corpus()
    fixture.sign("witness", "WitnessReceipt", {"append_digest": request})
    policy.witness = fixture.records["witness_key"]["digest"]
    return tuple_bytes(fixture, "witness"), tuple_bytes(fixture, "witness_key")


def tuple_bytes(fixture: Corpus, name: str) -> bytes:
    return str(fixture.records[name]["canonical"]).encode()


@pytest.fixture(scope="module")
def signed() -> Pipeline:
    return build()


def test_rebuild_and_anchoring(tmp_path: Path, signed: Pipeline) -> None:
    root = tmp_path / "domain"
    policy = Double()
    store = ready(root, signed, policy)
    store.publish(ACTOR, TOKEN, proposal(signed))
    checkpoint = store.prefix()
    with sqlite3.connect(store.database) as db:
        db.execute("delete from outputs")
        db.execute("delete from results")
    (root / "view.json").write_bytes(b"untrusted view")
    reopened = Store.open(root, CODEC, policy, retained=checkpoint)
    assert reopened.prefix() == checkpoint
    assert json.loads((root / "view.json").read_bytes()) == asdict(checkpoint)
    bad, key = evidence("0" * 64, policy)
    with pytest.raises(Refusal, match="PREFIX_DIVERGENCE"):
        reopened.anchor(ACTOR, bad, key, uid(501))
    receipt, key = evidence(ids(signed)["WitnessAppend"], policy)
    corrupt = json.loads(receipt)
    corrupt["payload"]["signature"] = "0" * 128
    with pytest.raises(Refusal, match="INVALID_SIGNATURE"):
        reopened.anchor(ACTOR, json.dumps(corrupt).encode(), key, uid(501))
    policy.witness = ""
    with pytest.raises(Refusal, match="REVOKED"):
        reopened.anchor(ACTOR, receipt, key, uid(501))
    with sqlite3.connect(store.database) as db:
        assert db.execute("SELECT count(*) FROM outputs").fetchone() == (1,)
        assert db.execute("SELECT count(*) FROM results").fetchone() == (1,)
        assert db.execute("SELECT status FROM winners").fetchone() == ("COMMITTED_RESTRICTED",)
    policy.witness = CODEC.decode(key).digest
    reopened.anchor(ACTOR, receipt, key, uid(501))
    anchored = reopened.prefix()
    assert anchored.ordinal == 1 and anchored.sequence == 2
    assert anchored.witness == CODEC.decode(receipt).digest
    reopened.anchor(ACTOR, receipt, key, uid(501))
    assert reopened.prefix() == anchored
    assert Store.open(root, CODEC, policy, retained=checkpoint).prefix() == anchored
    with sqlite3.connect(store.database) as db:
        assert db.execute("SELECT status FROM winners").fetchone() == ("ANCHORED",)


@pytest.mark.parametrize("damage", ["object", "edge", "history", "witness", "unknown", "truncated"])
def test_quarantine(tmp_path: Path, signed: Pipeline, damage: str) -> None:
    root = tmp_path / "domain"
    policy = Double()
    store = ready(root, signed, policy)
    store.publish(ACTOR, TOKEN, proposal(signed))
    trusted = store.prefix()
    if damage == "object":
        obj = root / "objects" / sha256(b"\x01").hexdigest()
        obj.chmod(0o600)
        obj.write_bytes(b"\x09")
        obj.chmod(0o400)
    elif damage == "witness":
        trusted = replace(trusted, witness=trusted.budget)
    elif damage == "truncated":
        trusted = replace(trusted, position=trusted.position + 1)
    else:
        with sqlite3.connect(store.database) as db:
            if damage == "edge":
                db.execute("INSERT INTO parents VALUES(?,?)", (trusted.execution, trusted.event))
            if damage == "history":
                db.execute("DROP TRIGGER history_UPDATE")
                db.execute("UPDATE history SET body=?", (b"{}",))
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        Store.open(root, CODEC, policy, retained=None if damage == "unknown" else trusted)
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        store.publish(ACTOR, TOKEN, proposal(signed))
    with sqlite3.connect(store.database) as db:
        assert db.execute("SELECT quarantine FROM metadata").fetchone()[0]


def test_reclaim(tmp_path: Path, signed: Pipeline) -> None:
    policy = Double()
    store = ready(tmp_path / "domain", signed, policy)
    for i, expiry in enumerate(("2030-01-01T00:00:00.000000Z", "2030-01-01T00:02:00.000000Z")):
        store.stage(
            BytesIO(b"orphan"),
            sha256(b"orphan").hexdigest(),
            6,
            retain_until=expiry,
            attempt_id=uid(60) if not i else None,
        )
        if not i:
            with sqlite3.connect(store.database) as db:
                raw = db.execute(
                    "SELECT body FROM history ORDER BY position DESC LIMIT 1"
                ).fetchone()[0]
                assert json.loads(raw)["data"] == dict(
                    key=sha256(b"orphan").hexdigest(),
                    attempt_id=uid(60),
                    retain_until=expiry,
                    expiry="2030-01-01T00:01:30.000000Z",
                )
            store = Store.open(store.database.parent, CODEC, policy, retained=store.prefix())
            assert store.collect(store.prefix()) == 0
    policy.now = "2030-01-01T00:01:31.000000Z"
    assert store.collect(store.prefix()) == 0
    policy.now = "2030-01-02T00:00:00.000000Z"
    assert store.collect(store.prefix()) == 4


def test_retained_publication(tmp_path: Path, signed: Pipeline) -> None:
    policy = Double()
    store = ready(tmp_path / "domain", signed, policy)
    store.publish(ACTOR, TOKEN, proposal(signed))
    policy.now = "2030-01-02T00:00:00.000000Z"
    assert store.collect(store.prefix()) == 0


def test_missing_unanchored_tail(tmp_path: Path) -> None:
    """Roll back a real disposable SQLite snapshot after a new potential disclosure."""
    p = build()
    root = tmp_path / "domain"
    policy = Double()
    store = ready(root, p, policy)
    store.publish(ACTOR, TOKEN, proposal(p))
    point = store.prefix()
    backup = tmp_path / "snapshot"
    with sqlite3.connect(store.database) as original, sqlite3.connect(backup) as target:
        original.backup(target)
    recipient = p.add("Recipient", principal_id=uid(51), domain_id=uid(2))
    exposure = p.add(
        "Exposure",
        id=uid(450),
        domain_id=uid(2),
        sequence=1,
        recipient=recipient,
        partition_ids=[uid(500)],
        status="potential",
        disclosure_kind="diagnostic",
    )
    store.observe(ACTOR, json.dumps(p.wires[exposure]).encode(), proposal(p).records, uid(451))
    tail = store.prefix()
    assert tail.exposure != point.exposure and tail.witness == point.witness
    assert Store.open(root, CODEC, policy, retained=tail).prefix() == tail
    with sqlite3.connect(backup) as source, sqlite3.connect(store.database) as target:
        source.backup(target)
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        Store.open(root, CODEC, policy, retained=tail)
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        Store.open(root, CODEC, policy, retained=point)


@pytest.mark.parametrize("case", ["valid", "nonce", "before", "unanchored", "unrelated", "branch"])
def test_second_node_and_parent_projection(tmp_path: Path, case: str) -> None:
    from .fixtures import binding

    p = build()
    policy = Double()
    root = tmp_path / "domain"
    store = ready(root, p, policy)
    store.publish(ACTOR, TOKEN, proposal(p))
    receipt, key = evidence(ids(p)["WitnessAppend"], policy)
    store.anchor(ACTOR, receipt, key, uid(501))
    previous = store.prefix()
    # Reuse step one's winning artifact. Its node is the parent, its anchor event is not.
    if case == "nonce":
        # A valid new signature, same signer/plan/nonce, different expiry.
        signing = Corpus()
        original = p.body(p.approvals[0])
        payload = {k: v for k, v in original.items() if k not in ("public_key_id", "signature")}
        payload["expires_at"] = "2030-11-30T00:00:00.000000Z"
        p.approvals[0] = signing.sign("author", "Approval", payload)
        p.wires.update({v["digest"]: v["envelope"] for v in signing.records.values()})
        assert p.body(p.approvals[0])["public_key_id"] == original["public_key_id"]
    if case == "branch":
        # Keep id, study, checkpoint and active status, but change the immutable reason.
        old = p.body(p.branch)
        reason = p.add("Reason", explanation="rewritten")
        p.branch = p.add("Branch", **(old | {"reason": reason}))
    current = p.resolve(1)
    seq = {"before": 0, "unanchored": 1}.get(case, 2)
    proof = p.body(current["eligibility_proof"])
    decision = p.add(
        "EligibilityDecision", **(p.body(proof["decisions"][0]) | {"evaluated_at_sequence": seq})
    )
    event_cut = [p.prefix, ids(p)["Event"], previous.event][seq]
    current["eligibility_proof"] = p.add(
        "EligibilityProof", requests=proof["requests"], decisions=[decision], event_prefix=event_cut
    )
    if case == "unrelated":
        recipient = p.add("Recipient", principal_id=ACTOR, domain_id=uid(2))
        subject = p.add(
            "Exposure",
            id=uid(450),
            domain_id=uid(2),
            sequence=1,
            recipient=recipient,
            partition_ids=[uid(500)],
            status="potential",
            disclosure_kind="diagnostic",
        )
        store.observe(ACTOR, json.dumps(p.wires[subject]).encode(), proposal(p).records, uid(451))
    latest = store.prefix()
    p.publish(current, 1)
    winner = p.winners[uid(11)]
    pub = p.body(winner)
    step = p.add(
        "Task",
        id=uid(71),
        workflow=p.body(p.plan)["workflow"],
        plan=p.plan,
        step_id=uid(11),
        state="SUCCEEDED",
        publication_id=pub["id"],
        attempt_id=uid(61),
    )
    result = p.add("TaskResult", task=step, publication=winner)
    node = p.add(
        "DagNode",
        previous=previous.execution,
        parents=[previous.execution],
        publication=winner,
        objects=[p.body(p.outputs[1])["object"]],
    )
    intent = p.add("AnchorIntent", id=uid(511), publication=winner)
    out = p.add("Outbound", id=uid(512), request=intent, idempotency_key=uid(511))
    command = p.add(
        "Command",
        principal_id=ACTOR,
        scope_id=uid(4),
        study_id=uid(3),
        expected_revision=2,
        verb="publish",
        payload=winner,
        idempotency_key=uid(513),
    )
    body = p.add("ReceiptBody", entity_id=uid(71), task_id=uid(71), output=pub["outputs"])
    rec = p.add(
        "Receipt", id=uid(514), command=command, actor_id=ACTOR, result=body, execution_root=node
    )
    changes = p.add(
        "EventBody", entity=winner, node=node, receipt=rec, outbound=[out], result=result
    )
    event = p.add(
        "Event",
        event_id=uid(515),
        domain_sequence=latest.sequence + 1,
        previous_event_sha256=latest.event,
        command_sha256=command,
        actor_id=ACTOR,
        study_id=uid(3),
        entity_id=uid(71),
        event_kind="publication_committed",
        payload=changes,
    )
    p.add(
        "AtomicCommit",
        publication=winner,
        receipt=rec,
        node=node,
        task=step,
        result=result,
        event=event,
        outbound=[out],
    )
    p.add(
        "WitnessAppend",
        intent_id=uid(511),
        domain_sequence=2,
        intent_digest=intent,
        expected_previous_digest=previous.witness,
        event_history_digest=event,
        execution_root_digest=node,
        exposure_registry_digest=latest.exposure,
        decision_budget_digest=previous.budget,
    )
    store.bind(ACTOR, replace(binding(p), revision=2))
    store.stage(BytesIO(b"\x02"), sha256(b"\x02").hexdigest(), 1, retain_until=policy.now)
    if case in ("nonce", "before", "unanchored", "branch"):
        code = {
            "before": "PREFIX_DIVERGENCE",
            "unanchored": "ANCHOR_REQUIRED",
            "nonce": "IDENTITY_CONFLICT",
            "branch": "INPUT_MISMATCH",
        }
        with pytest.raises(Refusal, match=code[case]):
            store.publish(ACTOR, b"\x02" * 32, proposal(p))
        recovered = Store.open(root, CODEC, policy, retained=previous)
        assert recovered.prefix().execution == previous.execution
        with sqlite3.connect(store.database) as db:
            assert db.execute("SELECT count(*) FROM winners").fetchone() == (1,)
            assert db.execute("SELECT count(*) FROM approvals").fetchone() == (2,)
        if case != "nonce":
            contradictory_history(store, p, policy, code[case])
        return
    store.publish(ACTOR, b"\x02" * 32, proposal(p))
    recovered = Store.open(root, CODEC, policy, retained=previous)
    assert (
        recovered.prefix().execution == node and recovered.prefix().sequence == latest.sequence + 1
    )
    with sqlite3.connect(store.database) as db:
        assert db.execute("select * from parents").fetchall() == [(node, previous.execution)]
        assert db.execute("select count(*) from winners").fetchone() == (2,)


def contradictory_history(store: Store, p: Pipeline, policy: Double, code: str) -> None:
    """Replay a full legacy-style child entry with valid hashes but a premature cut."""
    from devharness.custody.v3.proofs import Evaluation

    from ..contracts.codec import canonical

    prior = store.prefix()
    message = proposal(p)
    commit = p.body(message.commit)
    event = p.body(commit["event"])
    task = p.body(commit["task"])
    command = p.body(event["command_sha256"])
    context = Evaluation(
        message.commit,
        message.append,
        commit["event"],
        event["previous_event_sha256"],
        event["domain_sequence"],
        ACTOR,
        command["scope_id"],
        command["expected_revision"],
        p.versions,
        task["id"],
        task["publication_id"],
        task["revision"],
        policy.now,
    )
    proofs = policy.proofs(context)
    assert proofs
    body = canonical(
        dict(
            actor=ACTOR,
            action="publish",
            time=policy.now,
            data=dict(
                commit=message.commit,
                append=message.append,
                proofs=proofs.decode(),
                journaled_at=policy.now,
            ),
        )
    )
    head = sha256(b"devharness.storage.entry/1\0" + bytes.fromhex(prior.journal) + body).hexdigest()
    with sqlite3.connect(store.database) as db:
        db.executemany(
            "INSERT OR IGNORE INTO envelopes VALUES(?,?)",
            [(k, canonical(v)) for k, v in p.wires.items()],
        )
        db.execute(
            "INSERT INTO history VALUES(?,?,?,?)", (prior.position + 1, prior.journal, body, head)
        )
        db.execute("UPDATE metadata SET position=?,head=?", (prior.position + 1, head))
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        Store.open(store.database.parent, CODEC, policy, retained=prior)
    with sqlite3.connect(store.database) as db:
        assert db.execute("SELECT quarantine FROM metadata").fetchone() == (code,)
