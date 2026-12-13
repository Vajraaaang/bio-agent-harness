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
from ..contracts.pipeline import Pipeline
from .fixtures import ACTOR, CODEC, TOKEN, Double, build, ids, proposal, ready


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
