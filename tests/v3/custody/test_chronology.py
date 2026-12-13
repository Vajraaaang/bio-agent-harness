"""Adversarial live and reconstructed chronology checks."""

import json
import sqlite3
from dataclasses import replace
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest

from devharness.custody.v3.codec import SAFE, Refusal
from devharness.custody.v3.proofs import AnchorEvaluation, Evaluation
from devharness.custody.v3.store import Store

from ..contracts.codec import canonical
from ..contracts.make_vectors import uid
from ..contracts.pipeline import check_graph
from ..contracts.schema import STAMP
from .fixtures import (
    ACTOR,
    CODEC,
    STEPS,
    TOKEN,
    Double,
    Pipeline,
    binding,
    build,
    ids,
    proposal,
    ready,
    rewrite,
)
from .proof_fixture import supply
from .test_lineage import Fork, reject
from .test_recovery import evidence


def stage(s: Store, p: Pipeline, policy: Double, revision: int = 1) -> None:
    s.bind(ACTOR, replace(binding(p), revision=revision))
    for key, data in p.raw.items():
        if len(data) != 32:
            s.stage(BytesIO(data), key, len(data), retain_until=policy.now)


@pytest.mark.parametrize("revision", [SAFE - 1, SAFE])
def test_successor(tmp_path: Path, revision: int) -> None:
    p = build()
    rewrite(p, "Command", "expected_revision", revision)
    policy = Double()
    root = tmp_path / "db"
    s = Store.create(root, CODEC, policy)
    stage(s, p, policy, revision)
    if revision == SAFE:
        reject(s, p, policy, TOKEN, "INVALID_SCHEMA")
        return
    prior = s.prefix()
    s.publish(ACTOR, TOKEN, proposal(p))
    assert Store.open(root, CODEC, policy, retained=prior).prefix() == s.prefix()
    with sqlite3.connect(s.database) as db:
        assert db.execute("select revision from scopes").fetchone() == (SAFE,)


@pytest.mark.parametrize("fault", ["absent", "missing", "decision", "boolean"])
def test_revision_precedes_guards(tmp_path: Path, fault: str) -> None:
    class Stale(Double):
        def proofs(self, request: Evaluation) -> bytes | None:
            return supply(request, fault)

    p = build()
    policy = Stale()
    root = tmp_path / "db"
    s = Store.create(root, CODEC, policy)
    stage(s, p, policy, 2)
    prior = s.prefix()
    with pytest.raises(Refusal, match="STALE_REVISION"):
        s.publish(ACTOR, TOKEN, proposal(p))
    Store.open(root, CODEC, policy, retained=prior)
    with sqlite3.connect(s.database) as db:
        assert db.execute("select code from refusals").fetchall() == [("STALE_REVISION",)]
        assert not db.execute("select * from winners").fetchall()


def forged_anchor(store: Store, policy: Double, receipt: bytes, key: bytes) -> None:
    """Independently rehash the anchor evidence while leaving the signed receipt untouched."""
    prior = store.prefix()
    clean = Double(root=store.database.parent, witness=policy.witness)
    s = Store.open(store.database.parent, CODEC, clean, retained=prior)
    s.anchor(ACTOR, receipt, key, uid(501))
    with sqlite3.connect(s.database) as db:
        pos, previous, raw = db.execute(
            "select position,previous,body from history order by position desc limit 1"
        ).fetchone()
        entry = json.loads(raw)
        (group,) = json.loads(entry["data"]["proofs"])
        facts = group["proofs"][0]["statement"]
        for field in ("action", "entity", "guard", "decision", "source", "verified_by"):
            del facts[field]
        forged = policy.anchor_proof(AnchorEvaluation(**facts))
        assert forged
        entry["data"]["proofs"] = forged.decode()
        raw = canonical(entry)
        head = sha256(b"devharness.storage.entry/1\0" + bytes.fromhex(previous) + raw).hexdigest()
        ddl = db.execute("select sql from sqlite_master where name='history_UPDATE'").fetchone()[0]
        db.execute("DROP TRIGGER history_UPDATE")
        db.execute("UPDATE history SET body=?,digest=? WHERE position=?", (raw, head, pos))
        db.execute("UPDATE metadata SET head=?", (head,))
        db.execute("DELETE FROM guard_proofs WHERE action='anchor_prefix'")
        db.execute(ddl)
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        Store.open(store.database.parent, CODEC, clean, retained=prior)
    with sqlite3.connect(s.database) as db:
        assert db.execute("select quarantine from metadata").fetchone() == ("ANCHOR_REQUIRED",)


@pytest.mark.parametrize("at_anchor", [False, True])
@pytest.mark.parametrize("case", ["independent", "worker", "future", "unknown"])
def test_supplemental_source(tmp_path: Path, at_anchor: bool, case: str) -> None:
    p = build()
    source = p.add(
        "SourceRecord",
        source="default",
        actor_id=None if case == "unknown" else uid(89 if case == "worker" else 98),
        recorded_at="2099-01-01T00:00:00.000000Z" if case == "future" else STAMP,
    )
    check = p.add("Evidence", source=source, verified_by=uid(99))
    rewrite(p, "EventBody", "evidence", [check])

    class Policy(Double):
        def proofs(self, request: Evaluation) -> bytes | None:
            return supply(request, source=None if at_anchor else source)

        def anchor_proof(self, request: AnchorEvaluation) -> bytes | None:
            return supply(request, source=source if at_anchor else None)

    root = tmp_path / "db"
    policy = Policy()
    s = ready(root, p, policy)
    prior = s.prefix()
    if at_anchor and case == "future":
        # An event cannot carry a future source even as a prospective anchor
        # reference. The stricter event boundary now rejects it before anchoring.
        reject(s, p, policy, TOKEN, "PREFIX_DIVERGENCE")
        return
    if not at_anchor and case != "independent":
        reject(s, p, policy, TOKEN, "VERIFICATION_REQUIRED")
        return
    s.publish(ACTOR, TOKEN, proposal(p))
    receipt, key = evidence(ids(p)["WitnessAppend"], policy)
    if case == "independent":
        s.anchor(ACTOR, receipt, key, uid(501))
        assert Store.open(root, CODEC, policy, retained=prior).prefix().ordinal == 1
        return
    with pytest.raises(Refusal, match="ANCHOR_REQUIRED"):
        s.anchor(ACTOR, receipt, key, uid(501))
    assert s.prefix().ordinal == 0
    forged_anchor(s, policy, receipt, key)


def record_exposure(p: Pipeline, s: Store) -> str:
    recipient = p.add("Recipient", principal_id=ACTOR, domain_id=uid(2))
    item = p.add(
        "Exposure",
        id=uid(450),
        domain_id=uid(2),
        sequence=1,
        recipient=recipient,
        partition_ids=[uid(500)],
        status="potential",
        disclosure_kind="diagnostic",
    )
    s.observe(ACTOR, json.dumps(p.wires[item]).encode(), proposal(p).records, uid(451))
    return item


@pytest.mark.parametrize("case", ["direct", "indirect", "matching", "unrelated", "cut_only"])
def test_root_exposure_cut(tmp_path: Path, case: str) -> None:
    seed = build()
    policy = Double()
    root = tmp_path / "db"
    s = Store.create(root, CODEC, policy)
    item = record_exposure(seed, s)
    tip = s.prefix()
    with sqlite3.connect(s.database) as db:
        recorded = {k: json.loads(raw) for k, raw in db.execute("SELECT digest,raw FROM envelopes")}

    class Exposed(Pipeline):
        extra = ""

        def add(self, kind_name: str, **fields: Any) -> str:
            if kind_name == "Artifact" and fields.get("id") == uid(100) and case != "unrelated":
                dep = self.add("Dependency", parent=item, role="EXPOSURE")
                if case == "indirect":
                    self.extra = self.add(
                        "Artifact",
                        id=uid(901),
                        object=fields["object"],
                        source_class="software_fixture",
                        parents=[dep],
                    )
                    dep = self.add("Dependency", parent=self.extra, role="ANNOTATION")
                fields["parents"] = [dep]
            names = {
                "Checkpoint": "retained_artifacts",
                "RootAdmission": "artifacts",
                "WorkflowTemplate": "root_inputs",
            }
            if kind_name in names and self.extra:
                fields[names[kind_name]] = sorted([self.root, self.extra])
            if kind_name == "Checkpoint" and case == "matching":
                fields["event_prefix"] = tip.event
            if case in ("matching", "cut_only"):
                if kind_name == "EligibilityProof":
                    fields["event_prefix"] = tip.event
                if kind_name == "EligibilityDecision":
                    fields["evaluated_at_sequence"] = 1
            if kind_name == "Event":
                fields.update(domain_sequence=2, previous_event_sha256=tip.event)
            if kind_name == "WitnessAppend":
                fields["exposure_registry_digest"] = tip.exposure
            return super().add(kind_name, **fields)

    p = Exposed(STEPS)
    p.wires.update(recorded)
    p.sign()
    inv = p.resolve(0)
    p.publish(inv, 0)
    p.anchor_fixture(inv)
    check_graph(p.wires, p.raw)
    stage(s, p, policy)
    if case in ("matching", "unrelated"):
        s.publish(ACTOR, TOKEN, proposal(p))
        assert Store.open(root, CODEC, policy, retained=tip).prefix().sequence == 2
    else:
        reject(s, p, policy, TOKEN, "PREFIX_DIVERGENCE")


@pytest.mark.parametrize("at_event", [2, 3])
def test_exposure_ordinal_is_not_event_sequence(tmp_path: Path, at_event: int) -> None:
    class Later(Fork):
        exposure = ""

        def add(self, kind_name: str, **fields: Any) -> str:
            if self.number and kind_name == "Artifact":
                dep = self.add("Dependency", role="EVIDENCE", parent=self.exposure)
                fields["parents"] = sorted([*fields["parents"], dep])
            if self.number and kind_name == "WitnessAppend":
                fields["exposure_registry_digest"] = after.exposure
            if self.number and kind_name in ("EligibilityProof", "Checkpoint"):
                fields["event_prefix"] = after.event if at_event == 3 else prior.event
            result = super().add(kind_name, **fields)
            if self.number and kind_name == "EligibilityDecision":
                return Pipeline.add(
                    self, kind_name, **(fields | {"evaluated_at_sequence": at_event})
                )
            return result

    p = Later(STEPS)
    p.sign()
    inv = p.resolve(0)
    p.publish(inv, 0)
    p.anchor_fixture(inv)
    policy = Double()
    root = tmp_path / "db"
    s = ready(root, p, policy)
    s.publish(ACTOR, TOKEN, proposal(p))
    s.anchor(ACTOR, *evidence(ids(p)["WitnessAppend"], policy), uid(550))
    prior = s.prefix()
    p.exposure = record_exposure(p, s)
    after = s.prefix()
    p.fork(s, "checkpoint", [prior.execution], [p.root, p.outputs[0]])
    if at_event == 2:
        reject(s, p, policy, b"\x02" * 32, "PREFIX_DIVERGENCE")
    else:
        s.publish(ACTOR, b"\x02" * 32, proposal(p))
        assert Store.open(root, CODEC, policy, retained=prior).prefix().sequence == 4


@pytest.mark.parametrize(
    ("failure", "expected"),
    [
        ("fence", "SCOPE_FENCED"),
        ("inputs", "INPUT_UNAVAILABLE"),
        ("verified", "VERIFICATION_REQUIRED"),
        ("lease", "STALE_LEASE"),
    ],
)
def test_mixed_guard_order(tmp_path: Path, failure: str, expected: str) -> None:
    class MissingLast(Double):
        def proofs(self, request: Evaluation) -> bytes | None:
            return supply(request, "absent")

    policy = MissingLast(denied="" if failure == "fence" else failure)
    p = build()

    def hook(point: str) -> None:
        if point == "verified" and failure == "fence":
            s.fence(ACTOR, uid(70), 1, uid(60), "CANCEL_REQUESTED", "SCOPE_FENCED")

    s = ready(tmp_path / "authority", p, policy, hook)
    prior = s.prefix()
    token = b"!" * 32 if failure == "lease" else TOKEN
    with pytest.raises(Refusal, match=expected):
        s.publish(ACTOR, token, proposal(p))
    recovered = Store.open(s.database.parent, CODEC, policy, retained=prior)
    with sqlite3.connect(recovered.database) as db:
        assert db.execute("select code from refusals").fetchall() == [(expected,)]
        assert not db.execute("select * from winners").fetchall()


def test_future_exposure_is_not_observed(tmp_path: Path) -> None:
    p = build()
    policy = Double()
    s = ready(tmp_path / "authority", p, policy)
    prior = s.prefix()
    recipient = p.add("Recipient", principal_id=ACTOR, domain_id=uid(2))
    item = p.add(
        "Exposure",
        id=uid(450),
        domain_id=uid(2),
        sequence=1,
        recipient=recipient,
        partition_ids=[uid(500)],
        status="potential",
        disclosure_kind="diagnostic",
        created_at="2099-01-01T00:00:00.000000Z",
    )
    with pytest.raises(Refusal, match="INVALID_RESULT"):
        s.observe(ACTOR, json.dumps(p.wires[item]).encode(), proposal(p).records, uid(451))
    assert (
        Store.open(s.database.parent, CODEC, policy, retained=prior).prefix().exposure
        == prior.exposure
    )


def test_admission_source_postdates_checkpoint(tmp_path: Path) -> None:
    policy = Double()
    s = Store.create(tmp_path / "authority", CODEC, policy)
    seed = build()
    record_exposure(seed, s)
    cut = s.prefix()
    policy.now = "2030-01-01T00:00:30.000000Z"

    class Delayed(Pipeline):
        def add(self, kind_name: str, **fields: Any) -> str:
            if kind_name == "RootAdmission":
                source = self.add(
                    "SourceRecord", actor_id=uid(98), recorded_at="2030-01-01T00:00:01.000000Z"
                )
                fields["evidence"] = [self.add("Evidence", verified_by=uid(99), source=source)]
            if kind_name in ("Checkpoint", "EligibilityProof"):
                fields["event_prefix"] = cut.event
            if kind_name == "EligibilityDecision":
                fields["evaluated_at_sequence"] = 1
            if kind_name == "Event":
                fields.update(domain_sequence=2, previous_event_sha256=cut.event)
            if kind_name == "WitnessAppend":
                fields["exposure_registry_digest"] = cut.exposure
            return super().add(kind_name, **fields)

    p = Delayed(STEPS)
    with sqlite3.connect(s.database) as db:
        p.wires.update(
            {k: json.loads(raw) for k, raw in db.execute("select digest,raw from envelopes")}
        )
    p.sign()
    inv = p.resolve(0)
    p.publish(inv, 0)
    p.anchor_fixture(inv)
    check_graph(p.wires, p.raw)
    stage(s, p, policy)
    reject(s, p, policy, TOKEN, "PREFIX_DIVERGENCE")


@pytest.mark.parametrize("actor", [None, 89, 98])
def test_execution_source(tmp_path: Path, actor: int | None) -> None:
    p = build()
    source = p.add("SourceRecord", source="default", actor_id=uid(actor) if actor else None)
    check = p.add("Evidence", source=source, verified_by=uid(99))
    rewrite(p, "Verification", "checks", [check])
    policy = Double()
    root = tmp_path / "db"
    store = ready(root, p, policy)
    prior = store.prefix()
    if actor == 98:
        store.publish(ACTOR, TOKEN, proposal(p))
        assert Store.open(root, CODEC, policy, retained=prior).prefix() == store.prefix()
    else:
        reject(store, p, policy, TOKEN, "VERIFICATION_REQUIRED")
