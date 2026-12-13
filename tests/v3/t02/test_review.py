from dataclasses import replace
from io import BytesIO
from pathlib import Path
from typing import Any

import pytest

from devharness.custody.v3.checkpoints.model import (
    Admit,
    Apply,
    Asset,
    Barrier,
    Cut,
    Edge,
    Extend,
    Fork,
    Preview,
    Version,
)
from devharness.custody.v3.codec import Refusal, canonical
from devharness.custody.v3.store import Store
from devharness.runtime.eligibility.service import Coordinator, Use

from ..contracts.make_vectors import uid
from ..custody.fixtures import (
    ACTOR,
    CODEC,
    STEPS,
    TOKEN,
    Double,
    binding,
    build,
    ids,
    proposal,
    ready,
)
from ..custody.test_lineage import Fork as Pipeline
from ..custody.test_recovery import evidence
from .test_paths import DONOR, GOOD, MAIN, RAW, Policy, V, key, root, use

W = (Version(entity_id=uid(9), revision=1),)


class TwoRoots(Pipeline):
    pair = False
    donor: str

    def add(self, kind_name: str, **fields: Any) -> str:
        if kind_name == "Artifact":
            fields["parents"] = sorted(fields["parents"])
        if self.pair and kind_name == "ExecutionBinding":
            raw = canonical(fields["ordered_inputs"])
            self.manifest = self.add(
                "ObjectReference",
                content_sha256=self.raw_reference(raw),
                byte_length=len(raw),
                media_type="application/json",
            )
            fields["consumed"] = self.manifest
        if not self.number:
            if kind_name == "DependencyVersions" and self.pair:
                fields["entries"] = [v.model_dump() for v in V + W]
            if kind_name == "RootAdmission":
                self.donor = self.artifact(9, None, [])
                fields["artifacts"] = sorted([self.root, self.donor])
            if kind_name == "Checkpoint":
                fields["retained_artifacts"] = sorted([self.root, self.donor])
            if kind_name == "WorkflowTemplate":
                fields["root_inputs"] = sorted([self.root, self.donor])
            if self.pair and kind_name == "StepTemplate" and fields["id"] == uid(10):
                port = self.body(fields["inputs"][0]) | dict(
                    port="donor", artifact_digest=self.donor
                )
                fields["inputs"].append(self.add("InputBinding", **port))
        return super().add(kind_name, **fields)

    def first(self) -> None:
        self.sign()
        inv = self.resolve(0)
        if self.pair:
            proof = self.body(inv["eligibility_proof"])
            second = self.body(proof["requests"][0]) | dict(artifact=self.donor)
            inv["eligibility_proof"] = self.add(
                "EligibilityProof",
                **(
                    proof
                    | dict(
                        requests=[*proof["requests"], self.add("CanUse", **second)],
                        decisions=proof["decisions"] * 2,
                    )
                ),
            )
            inv["resolved_input_artifacts"].append(self.donor)
            inv["resolved_input_objects"].append(self.body(self.donor)["object"])
        self.publish(inv, 0)
        self.anchor_fixture(inv)


class Pair(TwoRoots):
    pair = True


def setup(tmp_path: Path, p: TwoRoots, policy: Policy) -> Coordinator:
    p.first()
    if p.pair:
        s = Store.create(tmp_path / "domain", CODEC, Double())
        s.bind(ACTOR, replace(binding(p), input_manifest=p.manifest))
        for digest, raw in p.raw.items():
            if raw != TOKEN:
                s.stage(BytesIO(raw), digest, len(raw), retain_until="2030-01-02T00:00:00.000000Z")
    else:
        s = ready(tmp_path / "domain", p, Double())
    c = Coordinator.create(s, policy)
    c.execute(
        ACTOR,
        uid(300),
        0,
        Admit(
            branch=p.branch,
            admission=ids(p)["RootAdmission"],
            roots=(Asset(key=p.root, versions=V), Asset(key=p.donor, versions=W if p.pair else V)),
        ),
    )
    return c


def test_batch(tmp_path: Path) -> None:
    class Exact(Policy):
        def science(self, request: Use, asset: Asset) -> bool:
            return request.dependency_revision == V + W

    p = Pair(STEPS)
    c = setup(tmp_path, p, Exact())

    def batch(vector: tuple[Version, ...]) -> tuple[Use, ...]:
        return tuple(
            use(k, p.branch).model_copy(update={"dependency_revision": vector})
            for k in [p.root, p.donor]
        )

    for vector in (
        V,
        V + W + (Version(entity_id=uid(11), revision=1),),
        V + (Version(entity_id=uid(9), revision=2),),
    ):
        assert all(not d.eligible for d in c.can_use_batch(batch(vector)))
    assert not c.can_use(batch(V + W)[0]).eligible
    assert all(not d.eligible for d in c.can_use_batch((batch(V)[0], batch(W)[1])))
    assert all(
        d.eligible and d.dependency_versions == p.versions for d in c.can_use_batch(batch(V + W))
    )
    req = proposal(p)
    assert c.store.publish(ACTOR, TOKEN, req) == req.commit


def test_independent_after_correction(tmp_path: Path) -> None:
    p = TwoRoots(STEPS)
    c = setup(tmp_path, p, Policy())
    s = c.store
    auth = s.authority
    assert isinstance(auth, Double)
    req = proposal(p)
    s.publish(ACTOR, TOKEN, req)
    s.anchor(ACTOR, *evidence(req.append, auth), uid(550))
    node = s.prefix().execution
    raw, qc, source = p.root, p.outputs[0], p.branch
    c.execute(
        ACTOR,
        uid(301),
        1,
        Extend(
            branch=source,
            asset=Asset(key=qc, node=node, versions=V, parents=(Edge(parent=raw, role="COMPUTE"),)),
        ),
    )
    correction = key("identity")
    c.execute(ACTOR, uid(302), 2, Barrier(correction=correction, reason=key("reason")))
    preview, _ = c.execute(ACTOR, uid(303), 3, Preview(correction=correction, changed=(p.donor,)))
    c.execute(ACTOR, uid(304), 4, Apply(correction=correction, preview=preview))
    assert c.can_use(use(qc, source)).eligible
    assert not c.can_use(use(p.donor, source)).eligible
    with pytest.raises(Refusal, match="INPUT_UNAVAILABLE"):
        c.execute(
            ACTOR,
            uid(305),
            5,
            Fork(branch=source, target="INPUT_ROOT", reason=key("redo"), replacement=GOOD),
        )
    p.fork(s, "checkpoint", [node], [raw, qc])
    branch = p.body(p.branch)
    c.execute(
        ACTOR, uid(306), 5, Cut(branch=source, checkpoint=branch["checkpoint"], retained=(raw, qc))
    )
    c.execute(
        ACTOR,
        uid(307),
        6,
        Fork(
            branch=source,
            target=branch["checkpoint"],
            reason=branch["reason"],
            replacement=p.branch,
        ),
    )
    assert not c.can_use(use(p.donor, p.branch)).eligible
    second = proposal(p)
    assert s.publish(ACTOR, b"\x02" * 32, second) == second.commit
    restored = Store.open(s.database.parent, CODEC, auth, retained=s.prefix())
    assert Coordinator(restored, Policy()).can_use(use(qc, p.branch)).eligible


def test_path_exclusions_are_not_withdrawals(tmp_path: Path) -> None:
    c = root(tmp_path)
    seal = key("seal")
    c.execute(
        ACTOR,
        uid(301),
        1,
        Extend(
            branch=MAIN,
            asset=Asset(
                key=seal, kind="seal", versions=V, parents=(Edge(parent=DONOR, role="CLAIM"),)
            ),
        ),
    )
    _, cut = c.execute(
        ACTOR, uid(302), 2, Cut(branch=MAIN, checkpoint=key("before"), retained=(RAW, DONOR))
    )
    _, fork = c.execute(
        ACTOR,
        uid(303),
        3,
        Fork(
            branch=MAIN,
            target=key("before"),
            replacement=GOOD,
            retire=False,
            reason=key("alternative"),
        ),
    )
    assert cut.withdrawals == fork.withdrawals == ()
    assert c.can_use(use(seal)).eligible
    fix = key("fix")
    c.execute(ACTOR, uid(304), 4, Barrier(correction=fix, reason=key("reason")))
    _, impact = c.execute(ACTOR, uid(305), 5, Preview(correction=fix, changed=(DONOR,)))
    assert impact.checkpoints == (key("before"),)
    assert impact.withdrawals == (seal,)


@pytest.mark.parametrize("first", ["publish", "enroll"])
def test_exclusive_writer(tmp_path: Path, first: str) -> None:
    p = build()
    auth = Double()
    s = ready(tmp_path / "domain", p, auth)
    request = proposal(p)
    if first == "publish":
        s.publish(ACTOR, TOKEN, request)
        with pytest.raises(Refusal, match="WITNESS_UNCERTAIN"):
            s.domain_compare_exchange(ACTOR, "authority", 0, b"{}")
        s.anchor(ACTOR, *evidence(request.append, auth), uid(550))
    assert s.domain_compare_exchange(ACTOR, "authority", 0, b"{}") == 1
    assert s.domain_compare_exchange(ACTOR, "independent", 0, b"{}") == 1
    restored = Store.open(s.database.parent, CODEC, auth, retained=s.prefix())
    assert restored.domain_read("authority") == (1, b"{}")
    if first == "publish":
        assert restored.publish(ACTOR, TOKEN, request) == request.commit
    else:
        with pytest.raises(Refusal, match="WITNESS_UNCERTAIN"):
            restored.publish(ACTOR, TOKEN, request)


@pytest.mark.parametrize("enroll_first", [True, False])
def test_conflicting_witness_history(tmp_path: Path, enroll_first: bool) -> None:
    """Rehash an unrelated stream as enrollment. Both impossible orderings must quarantine."""
    import sqlite3

    from devharness.custody.v3.ledger import journal_digest

    p = build()
    auth = Double()
    s = ready(tmp_path / "domain", p, auth)
    prefix = s.prefix()
    if enroll_first:
        s.domain_compare_exchange(ACTOR, "unrelated", 0, b"{}")
    s.publish(ACTOR, TOKEN, proposal(p))
    if not enroll_first:
        s.domain_compare_exchange(ACTOR, "unrelated", 0, b"{}")
    with sqlite3.connect(s.database) as db:
        (trigger,) = db.execute(
            "SELECT sql FROM sqlite_master WHERE name='history_UPDATE'"
        ).fetchone()
        db.execute("DROP TRIGGER history_UPDATE")
        previous = prefix.journal
        for pos, raw in db.execute(
            "SELECT position,body FROM history WHERE position>? ORDER BY position",
            (prefix.position,),
        ).fetchall():
            raw = raw.replace(b'"namespace":"unrelated"', b'"namespace":"authority"')
            head = journal_digest(previous, raw)
            db.execute(
                "UPDATE history SET body=?,previous=?,digest=? WHERE position=?",
                (raw, previous, head, pos),
            )
            previous = head
        db.execute("UPDATE metadata SET head=?", (previous,))
        db.execute("UPDATE domain_records SET namespace='authority'")
        db.execute(trigger)
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY") as caught:
        Store.open(s.database.parent, CODEC, auth, retained=prefix)
    assert str(caught.value.__cause__) == "WITNESS_UNCERTAIN"


def test_enrollment_during_verification(tmp_path: Path) -> None:
    p = build()

    def hook(point: str) -> None:
        if point == "verified":
            store.domain_compare_exchange(ACTOR, "authority", 0, b"{}")

    store = ready(tmp_path / "domain", p, Double(), hook)
    with pytest.raises(Refusal, match="WITNESS_UNCERTAIN"):
        store.publish(ACTOR, TOKEN, proposal(p))
    assert store.prefix().sequence == 0
