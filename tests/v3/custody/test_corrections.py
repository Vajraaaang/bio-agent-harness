"""Primary review regressions for T01."""

import json
import sqlite3
from dataclasses import asdict
from pathlib import Path
from typing import Any

import pytest

from devharness.custody.v3.codec import Refusal
from devharness.custody.v3.ledger import Prefix
from devharness.custody.v3.store import Store

from ..contracts.make_vectors import uid
from .fixtures import ACTOR, CODEC, TOKEN, Double, build, ids, proposal, ready, rewrite
from .test_recovery import evidence


@pytest.mark.parametrize("route", ["open", "collect"])
@pytest.mark.parametrize(
    ("field", "bad"),
    [
        ("position", 0.5),
        ("position", False),
        ("sequence", False),
        ("ordinal", 0.0),
        ("event", "wrong"),
        ("execution", "A" * 64),
        ("witness", "1" * 63),
        ("exposure", ""),
        ("budget", "a" * 65),
        ("journal", None),
        ("genesis", 0),
    ],
)
def test_retained(tmp_path: Path, route: str, field: str, bad: Any) -> None:
    policy = Double()
    root = tmp_path / "db"
    store = Store.create(root, CODEC, policy)
    first = store.prefix()
    store.takeover(ACTOR, 1)
    fields = asdict(first)
    if field == "genesis" or field == "position" and bad == 0.5:
        fields["event"] = first.execution
    if field != "genesis":
        fields[field] = bad
    retained = Prefix(**fields)
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        if route == "open":
            Store.open(root, CODEC, policy, retained=retained)
        else:
            store.collect(retained)
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        Store.open(root, CODEC, policy, retained=first)


@pytest.mark.parametrize("swap", [False, True])
def test_realization(tmp_path: Path, swap: bool) -> None:
    p = build()
    template = p.body(p.plan)["design"]
    if swap:
        template = p.add(
            "DesignTemplate",
            **(
                p.body(template)
                | {"minimum_replication": p.add("ReplicationRule", units_per_arm=2)}
            ),
        )
    realization = p.add("DesignRealization", template=template)
    rewrite(p, "ExecutionBinding", "realization", realization)
    rewrite(p, "Publication", "realization", realization)
    store = ready(tmp_path / "db", p, Double())
    if not swap:
        store.publish(ACTOR, TOKEN, proposal(p))
        return
    with pytest.raises(Refusal, match="DESIGN_MISMATCH"):
        store.publish(ACTOR, TOKEN, proposal(p))
    empty(store)


def empty(store: Store) -> None:
    with sqlite3.connect(store.database) as db:
        for table in ("events", "winners", "outputs", "outbox", "results", "receipts"):
            assert not db.execute(f"SELECT * FROM {table}").fetchone()


@pytest.mark.parametrize("action", ["anchor", "publish", "exposure"])
def test_initial_denial(tmp_path: Path, action: str) -> None:
    policy = Double(denied=action)
    root = tmp_path / "db"
    p = build()
    store = ready(root, p, policy)
    before = store.prefix()
    with pytest.raises(Refusal, match="FORBIDDEN"):
        if action == "publish":
            store.publish(ACTOR, TOKEN, proposal(p))
        elif action == "anchor":
            store.anchor(ACTOR, *evidence(ids(p)["WitnessAppend"], policy), uid(701))
        else:
            subject = p.add(
                "Exposure",
                id=uid(450),
                domain_id=uid(2),
                sequence=1,
                partition_ids=[uid(500)],
                status="potential",
                disclosure_kind="diagnostic",
            )
            store.observe(ACTOR, json.dumps(p.wires[subject]).encode(), (), uid(451))
    reopened = Store.open(root, CODEC, policy, retained=before)
    empty(reopened)
    with sqlite3.connect(store.database) as db:
        assert db.execute("SELECT actor,code FROM refusals").fetchall() == [(ACTOR, "FORBIDDEN")]


@pytest.mark.parametrize(
    "fault",
    [
        "missing",
        "boolean",
        "reordered",
        "duplicate",
        "swapped",
        "scope",
        "entity",
        "decision",
        "action",
        "revision",
        "guard",
        "transaction",
        "absent",
    ],
)
def test_proof_denial(tmp_path: Path, fault: str) -> None:
    class Broken(Double):
        def proofs(self, request: Any) -> Any:
            from .proof_fixture import supply

            return supply(request, fault)

    p = build()
    store = ready(tmp_path / "db", p, Broken())
    with pytest.raises(Refusal):
        store.publish(ACTOR, TOKEN, proposal(p))
    empty(store)


def test_historical_proof(tmp_path: Path) -> None:
    class Offline(Double):
        def proofs(self, request: Any) -> Any:
            pytest.fail("no live proof on replay")

    p = build()
    root = tmp_path / "db"
    store = ready(root, p, Double())
    store.publish(ACTOR, TOKEN, proposal(p))
    before = store.prefix()
    with sqlite3.connect(store.database) as db:
        assert db.execute("SELECT count(*) FROM guard_proofs").fetchone() == (20,)
        db.execute("DELETE FROM guard_proofs")
    assert Store.open(root, CODEC, Offline(), retained=before).prefix() == before
    with sqlite3.connect(store.database) as db:
        assert db.execute("SELECT count(distinct proof) FROM guard_proofs").fetchone() == (20,)


def test_rehashed_history_cannot_substitute_proofs(tmp_path: Path) -> None:
    from hashlib import sha256

    from ..contracts.codec import canonical

    root = tmp_path / "db"
    p = build()
    policy = Double()
    store = ready(root, p, policy)
    before = store.prefix()
    store.publish(ACTOR, TOKEN, proposal(p))
    with sqlite3.connect(store.database) as db:
        trigger = db.execute(
            "SELECT sql FROM sqlite_master WHERE name='history_UPDATE'"
        ).fetchone()[0]
        pos, previous, raw = db.execute(
            "SELECT position,previous,body FROM history ORDER BY position DESC LIMIT 1"
        ).fetchone()
        entry = json.loads(raw)
        groups = json.loads(entry["data"]["proofs"])
        groups[1]["proofs"][0] = groups[0]["proofs"][0]
        entry["data"]["proofs"] = canonical(groups).decode()
        changed = canonical(entry)
        key = sha256(
            b"devharness.storage.entry/1\0" + bytes.fromhex(previous) + changed
        ).hexdigest()
        db.execute("DROP TRIGGER history_UPDATE")
        db.execute("UPDATE history SET body=?,digest=? WHERE position=?", (changed, key, pos))
        db.execute("UPDATE metadata SET head=?", (key,))
        db.execute("DELETE FROM guard_proofs")
        db.execute(trigger)
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        Store.open(root, CODEC, policy, retained=before)
