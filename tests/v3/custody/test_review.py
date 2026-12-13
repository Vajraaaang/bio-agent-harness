"""Rehashed and end-of-transaction counterexamples from the independent T01 reviews."""

import json
import sqlite3
from copy import deepcopy
from pathlib import Path

import pytest

from devharness.custody.v3 import graph
from devharness.custody.v3.codec import Refusal
from devharness.custody.v3.store import Store

from ..contracts.make_vectors import uid
from ..contracts.pipeline import Pipeline
from .fixtures import ACTOR, CODEC, TOKEN, Double, build, ids, proposal, ready, rewrite
from .test_recovery import evidence


@pytest.fixture(scope="module")
def signed() -> Pipeline:
    return build()


@pytest.mark.parametrize(
    ("change", "code"),
    [
        ("source", "SOURCE_INELIGIBLE"),
        ("measurement", "INPUT_MISMATCH"),
        ("worker", "VERIFICATION_REQUIRED"),
        ("unknown", "VERIFICATION_REQUIRED"),
        ("event", "INVALID_RESULT"),
        ("receipt", "INVALID_RESULT"),
    ],
)
def test_evidence_bindings(tmp_path: Path, signed: Pipeline, change: str, code: str) -> None:
    p = deepcopy(signed)
    store = ready(tmp_path / "domain", p, Double())
    if change == "source":
        rewrite(p, "Artifact", "source_class", "independent_validation", only=p.outputs[0])
    elif change == "measurement":
        rewrite(p, "Artifact", "measurement", p.add("Measurement"), only=p.outputs[0])
    elif change in ("worker", "unknown"):
        check = p.add("Evidence", verified_by=uid(89) if change == "worker" else None)
        rewrite(p, "Verification", "checks", [check])
    else:
        kind, field = ("Event", "created_at") if change == "event" else ("Receipt", "recorded_at")
        rewrite(p, kind, field, "0012-01-01T00:00:00.000000Z")
    with pytest.raises(Refusal, match=code):
        store.publish(ACTOR, TOKEN, proposal(p))
    assert store.prefix().sequence == 0


@pytest.mark.parametrize(
    ("guard", "code"),
    [
        ("authorized", "AUTHORIZATION_REQUIRED"),
        ("access", "ACCESS_FENCED"),
        ("current", "SCOPE_FENCED"),
        ("verified", "VERIFICATION_REQUIRED"),
    ],
)
def test_late_revocation(tmp_path: Path, signed: Pipeline, guard: str, code: str) -> None:
    policy = Double()

    def revoke(point: str) -> None:
        if point == "before_publish_commit":
            policy.denied = guard

    store = ready(tmp_path / "domain", signed, policy, revoke)
    with pytest.raises(Refusal, match=code):
        store.publish(ACTOR, TOKEN, proposal(signed))
    assert store.prefix().sequence == 0


def test_anchor_key_revocation(tmp_path: Path, signed: Pipeline) -> None:
    policy = Double()

    def revoke(point: str) -> None:
        if point == "before_anchor_commit":
            policy.witness = ""

    store = ready(tmp_path / "domain", signed, policy, revoke)
    store.publish(ACTOR, TOKEN, proposal(signed))
    receipt, key = evidence(ids(signed)["WitnessAppend"], policy)
    with pytest.raises(Refusal, match="REVOKED"):
        store.anchor(ACTOR, receipt, key, uid(501))
    assert store.prefix().ordinal == 0


def test_anchor_does_not_recharge_prior_history(
    tmp_path: Path, signed: Pipeline, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy = Double()
    root = tmp_path / "domain"
    store = ready(root, signed, policy)
    store.publish(ACTOR, TOKEN, proposal(signed))
    before = store.prefix()
    with sqlite3.connect(store.database) as db:
        limit = db.execute("SELECT count(*) FROM envelopes").fetchone()[0]
    monkeypatch.setattr(graph, "MAX_RECORDS", limit)
    receipt, key = evidence(ids(signed)["WitnessAppend"], policy)
    store.anchor(ACTOR, receipt, key, uid(501))
    assert Store.open(root, CODEC, policy, retained=before).prefix().ordinal == 1
    with pytest.raises(Refusal, match="KEY_CONFLICT"):
        store.anchor(ACTOR, receipt, key, uid(502))
    policy.witness = ""
    with pytest.raises(Refusal, match="REVOKED"):
        store.anchor(ACTOR, receipt, key, uid(501))


def test_exposure_retry_and_conflict(tmp_path: Path, signed: Pipeline) -> None:
    p = deepcopy(signed)
    store = ready(tmp_path / "domain", p, Double())
    store.publish(ACTOR, TOKEN, proposal(p))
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
    exposure = json.dumps(p.wires[subject]).encode()
    store.observe(ACTOR, exposure, proposal(p).records, uid(451))
    captured = store.prefix()
    store.observe(ACTOR, exposure, (), uid(451))
    assert captured == store.prefix()
    changed = CODEC.make("Exposure", p.body(subject) | {"id": uid(453)})
    with pytest.raises(Refusal, match="KEY_CONFLICT"):
        store.observe(ACTOR, changed.raw, (), uid(451))
    completed = CODEC.make(
        "Exposure",
        p.body(subject)
        | {"status": "completed", "disclosed_payload": p.body(p.outputs[0])["object"]},
    )
    with pytest.raises(Refusal, match="INVALID_TRANSITION"):
        store.observe(ACTOR, completed.raw, (), uid(455))
    assert store.prefix().exposure == captured.exposure


def test_unsynced_install_cannot_enter_exposure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import os
    from hashlib import sha256
    from io import BytesIO

    interrupted = False

    def fail_after_move(point: str) -> None:
        if interrupted and point == "before_object_sync":
            raise OSError("interrupted before directory sync")

    p = build()
    store = ready(tmp_path / "domain", p, Double(), fail_after_move)
    store.publish(ACTOR, TOKEN, proposal(p))
    previous = store.prefix()
    key = sha256(b"new").hexdigest()
    interrupted = True
    with pytest.raises(OSError, match="interrupted"):
        store.stage(BytesIO(b"new"), key, 3, retain_until="2030-02-01T00:00:00.000000Z")
    payload = p.add("ObjectReference", content_sha256=key, byte_length=3)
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
        disclosed_payload=payload,
    )
    exposure = json.dumps(p.wires[subject]).encode()
    original = os.fsync

    def refuse_sync(fd: int) -> None:
        if os.path.samestat(os.fstat(fd), store.objects.path.stat()):
            raise OSError("failed directory sync")
        original(fd)

    with monkeypatch.context() as patch:
        patch.setattr(os, "fsync", refuse_sync)
        with pytest.raises(OSError, match="failed directory sync"):
            store.observe(ACTOR, exposure, proposal(p).records, uid(451))
    assert store.prefix().exposure == previous.exposure
    with sqlite3.connect(store.database) as db:
        assert not db.execute("SELECT * FROM refs WHERE digest=?", (key,)).fetchone()
    store.observe(ACTOR, exposure, proposal(p).records, uid(451))
    assert store.prefix().exposure != previous.exposure


def test_exposure_ancestry_requires_committed_history(tmp_path: Path) -> None:
    p = build()
    root = tmp_path / "domain"
    policy = Double()
    store = ready(root, p, policy)
    store.publish(ACTOR, TOKEN, proposal(p))
    recipient = p.add("Recipient", principal_id=ACTOR, domain_id=uid(2))

    def potential(number: int, prior: list[str]) -> str:
        closure = p.add("InformationClosure", prior=prior)
        return p.add(
            "Exposure",
            id=uid(450 + number),
            domain_id=uid(2),
            sequence=number,
            recipient=recipient,
            partition_ids=[uid(500)],
            status="potential",
            disclosure_kind="diagnostic",
            information_closure=closure,
        )

    def observe(subject: str, event: str) -> None:
        store.observe(ACTOR, json.dumps(p.wires[subject]).encode(), proposal(p).records, event)

    future = p.add(
        "Exposure",
        id=uid(700),
        domain_id=uid(2),
        sequence=42,
        recipient=recipient,
        partition_ids=[uid(500)],
        status="completed",
        disclosure_kind="diagnostic",
        disclosed_payload=p.body(p.outputs[0])["object"],
    )
    with pytest.raises(Refusal, match="PREFIX_DIVERGENCE"):
        observe(potential(1, [future]), uid(601))
    assert store.prefix().sequence == 1
    first = potential(1, [])
    observe(first, uid(602))
    retained = store.prefix()
    observe(potential(2, [first]), uid(603))
    assert Store.open(root, CODEC, policy, retained=retained).prefix().sequence == 3
    with sqlite3.connect(store.database) as db:
        assert not db.execute("SELECT digest FROM envelopes WHERE digest=?", (future,)).fetchone()


def test_control_denial_is_retained(tmp_path: Path, signed: Pipeline) -> None:
    root = tmp_path / "domain"
    policy = Double()

    def revoke(point: str) -> None:
        if point == "before_takeover_commit":
            policy.denied = "takeover"

    store = ready(root, signed, policy, revoke)
    before = store.prefix()
    with pytest.raises(Refusal, match="STALE_REVISION"):
        store.takeover(ACTOR, 2)
    with pytest.raises(Refusal, match="FORBIDDEN"):
        store.takeover(ACTOR, 1)
    reopened = Store.open(root, CODEC, policy, retained=before)
    with sqlite3.connect(reopened.database) as db:
        assert db.execute("SELECT epoch FROM coordinator").fetchone() == (1,)
        assert db.execute("SELECT actor,code FROM refusals ORDER BY position").fetchall() == [
            (ACTOR, "STALE_REVISION"),
            (ACTOR, "FORBIDDEN"),
        ]
