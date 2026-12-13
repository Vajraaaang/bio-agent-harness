"""Signed lineage and branch histories. No policy or scheduler decisions."""

import json
import sqlite3
from pathlib import Path
from typing import Any

import pytest

from devharness.custody.v3.codec import Refusal
from devharness.custody.v3.store import Store

from ..contracts.make_vectors import uid
from ..contracts.pipeline import Pipeline, check_graph
from .fixtures import ACTOR, CODEC, STEPS, TOKEN, Double, binding, ids, proposal, ready
from .test_recovery import contradictory_history, evidence


def reject(store: Store, p: Pipeline, policy: Double, token: bytes, code: str) -> None:
    before = store.prefix()
    with pytest.raises(Refusal, match=code):
        store.publish(ACTOR, token, proposal(p))
    assert store.prefix().event == before.event
    with sqlite3.connect(store.database) as db:
        assert not db.execute(
            "SELECT 1 FROM winners WHERE publication=?",
            (p.body(proposal(p).commit)["publication"],),
        ).fetchone()
    contradictory_history(store, p, policy, code)


@pytest.mark.parametrize(
    "role",
    [
        "COMPUTE",
        "ANNOTATION",
        "EVIDENCE",
        "MEASUREMENT",
        "DISPLAY",
        "FIT",
        "CLAIM",
        "EXPOSURE",
        "MEMBERSHIP",
    ],
)
@pytest.mark.parametrize("producer", [40, 999])
def test_hidden_ancestor(tmp_path: Path, role: str, producer: int) -> None:
    class Nested(Pipeline):
        def add(self, kind_name: str, **fields: Any) -> str:
            if kind_name == "Artifact" and fields.get("id") == uid(100):
                item = self.artifact(9, uid(producer), [])
                if role != "COMPUTE":
                    for index in range(10, 25):
                        item = self.artifact(index, None, [item])
                fields["parents"] = [self.add("Dependency", parent=item, role=role)]
            return super().add(kind_name, **fields)

    p = Nested(STEPS)
    p.sign()
    invocation = p.resolve(0)
    p.publish(invocation, 0)
    p.anchor_fixture(invocation)
    check_graph(p.wires, p.raw)
    policy = Double()
    reject(ready(tmp_path / "db", p, policy), p, policy, TOKEN, "INPUT_MISMATCH")


@pytest.mark.parametrize("parent", [4, 864])
def test_invalid_first_parent(tmp_path: Path, parent: int) -> None:
    class Branch(Pipeline):
        def add(self, kind_name: str, **fields: Any) -> str:
            if kind_name == "Checkpoint":
                fields["source_branch_id"] = uid(parent)
            if kind_name == "Branch":
                fields["parent_branch_id"] = uid(parent)
            return super().add(kind_name, **fields)

    p = Branch(STEPS)
    p.sign()
    invocation = p.resolve(0)
    p.publish(invocation, 0)
    p.anchor_fixture(invocation)
    check_graph(p.wires, p.raw)
    policy = Double()
    reject(ready(tmp_path / "db", p, policy), p, policy, TOKEN, "INPUT_MISMATCH")


class Fork(Pipeline):
    """Build new signed steps and commands using independent T00 fixture encoders."""

    number = 0
    seq = 0
    previous = ""
    witness_head = ""
    parents: list[str]
    tip = ""
    scope = ""

    def add(self, kind_name: str, **fields: Any) -> str:
        n = self.number
        if not n:
            return super().add(kind_name, **fields)
        if kind_name == "EligibilityDecision":
            fields["evaluated_at_sequence"] = self.seq
        if kind_name == "Artifact":
            fields.update(id=uid(101 + n), producer_publication=uid(40 + n))
        if kind_name in ("OutputManifest", "Task"):
            fields["publication_id"] = uid(40 + n)
        if kind_name == "Publication":
            fields.update(id=uid(40 + n), task_id=uid(70 + n))
        if kind_name == "Attempt":
            fields.update(
                id=uid(60 + n),
                task_id=uid(70 + n),
                lease_token_digest=self.raw_reference(bytes([n + 1]) * 32),
            )
        if kind_name == "DagNode":
            fields.update(previous=self.previous, parents=self.parents)
        if kind_name == "Command":
            fields.update(scope_id=self.scope, idempotency_key=uid(403 + 10 * n))
        if kind_name in ("AnchorIntent", "Outbound", "Receipt"):
            fields["id"] = uid(
                {"AnchorIntent": 401, "Outbound": 402, "Receipt": 404}[kind_name] + 10 * n
            )
        if kind_name == "Outbound":
            fields["idempotency_key"] = uid(401 + 10 * n)
        if kind_name == "Event":
            fields.update(
                event_id=uid(405 + 10 * n),
                domain_sequence=self.seq + 1,
                previous_event_sha256=self.tip,
            )
        if kind_name == "WitnessAppend":
            fields.update(
                intent_id=uid(401 + 10 * n),
                domain_sequence=n + 1,
                expected_previous_digest=self.witness_head,
            )
        return super().add(kind_name, **fields)

    def fork(self, store: Store, case: str, retained: list[str], artifacts: list[str]) -> None:
        head = store.prefix()
        with sqlite3.connect(store.database) as db:
            self.wires.update(
                {k: json.loads(raw) for k, raw in db.execute("SELECT digest,raw FROM envelopes")}
            )
        self.number += 1
        n = self.number
        self.seq, self.tip, self.previous, self.witness_head = (
            head.sequence,
            head.event,
            head.execution,
            head.witness,
        )
        self.scope = uid(4 + n * 1000)
        source = self.body(self.branch)
        source_id = source["id"]
        initial = self.body(self.defaults["Checkpoint"])
        self.parents = []
        excluded = []
        if case in ("restore", "operator", "orphan", "study"):
            cut = self.defaults["Checkpoint"]
            if case == "operator":
                admission = self.body(initial["eligibility_evaluation"]) | {"operator_id": uid(855)}
                cut = self.add(
                    "Checkpoint",
                    **(
                        initial
                        | dict(
                            id=uid(822),
                            eligibility_evaluation=self.add("RootAdmission", **admission),
                        )
                    ),
                )
            excluded = sorted(retained)
            item = artifacts[0]
        else:
            item = artifacts[-1]
            self.parents = [head.execution]
            if case == "no_parent":
                self.parents = []
            if case == "incomplete":
                artifacts = artifacts[1:]
            if case == "source":
                self.branch = self.add("Branch", **(source | {"status": "retired"}))
            prior = self.resolve(0)
            auth = self.body(self.body(prior["eligibility_proof"])["requests"][0])[
                "authorization_context"
            ]
            requests = [
                self.add(
                    "CanUse", artifact=k, target_branch=self.branch, authorization_context=auth
                )
                for k in artifacts
            ]
            decision = self.add("EligibilityDecision", applicable_evidence_ceiling="L1")
            proof = self.add(
                "EligibilityProof",
                requests=requests,
                event_prefix=head.event,
                decisions=[decision] * len(requests),
            )
            cut = self.add(
                "Checkpoint",
                id=uid(800 + n),
                study_id=uid(3),
                source_branch_id=source_id,
                retained_nodes=sorted(retained),
                retained_artifacts=sorted(artifacts),
                event_prefix=head.event,
                eligibility_evaluation=proof,
            )
        self.branch = self.add(
            "Branch",
            id=self.scope,
            study_id=uid(3),
            checkpoint=cut,
            excluded_nodes=excluded,
            parent_branch_id=None if case == "orphan" else source_id,
        )
        self.root = item
        step = self.steps[0]
        port = self.add("InputBinding", **(step["input"] | {"artifact_digest": item}))
        template = self.body(step["digest"]) | dict(id=uid(900 + n), inputs=[port])
        key = self.add("StepTemplate", **template)
        self.steps[0] = step | template | dict(digest=key)
        wf = self.add(
            "WorkflowTemplate",
            id=uid(950 + n),
            study_id=uid(3),
            branch_id=self.scope,
            checkpoint=cut,
            steps=[key],
            root_inputs=[item],
        )
        self.plan = self.add("FrozenPlan", **(self.body(self.plan) | dict(workflow=wf)))
        self.sign()
        self.outputs = []
        invocation = self.resolve(0)
        updated = self.body(invocation["eligibility_proof"]) | dict(event_prefix=head.event)
        invocation["eligibility_proof"] = self.add("EligibilityProof", **updated)
        self.publish(invocation, 0)
        self.anchor_fixture(invocation)
        check_graph(self.wires, self.raw)
        store.bind(ACTOR, binding(self))


@pytest.mark.parametrize(
    "case", ["checkpoint", "restore", "operator", "orphan", "source", "incomplete", "no_parent"]
)
def test_restore(tmp_path: Path, case: str) -> None:
    p = Fork(STEPS)
    p.sign()
    inv = p.resolve(0)
    p.publish(inv, 0)
    p.anchor_fixture(inv)
    policy = Double()
    root = tmp_path / "db"
    store = ready(root, p, policy)
    retained = store.prefix()
    store.publish(ACTOR, TOKEN, proposal(p))
    store.anchor(ACTOR, *evidence(ids(p)["WitnessAppend"], policy), uid(550))
    nodes = [store.prefix().execution]
    artifacts = [p.root, p.outputs[0]]
    p.fork(store, case, nodes, artifacts)
    if case not in ("checkpoint", "restore"):
        reject(
            store,
            p,
            policy,
            b"\x02" * 32,
            "PREFIX_DIVERGENCE" if case == "no_parent" else "INPUT_MISMATCH",
        )
        return
    for n in range(1, 4 if case == "checkpoint" else 2):
        if n > 1:
            p.fork(store, case, nodes, artifacts)
        request = proposal(p)
        token = bytes([n + 1]) * 32
        store.publish(ACTOR, token, request)
        assert store.publish(ACTOR, token, request) == request.commit
        store.anchor(ACTOR, *evidence(request.append, policy), uid(550 + n))
        nodes.append(store.prefix().execution)
        artifacts.append(p.outputs[0])
    restored = Store.open(root, CODEC, policy, retained=retained)
    assert restored.prefix() == store.prefix()
    with sqlite3.connect(restored.database) as db:
        assert db.execute("SELECT count(*) FROM winners").fetchone() == (len(nodes),)
        assert db.execute("SELECT count(*) FROM parents").fetchone() == (
            0 if case == "restore" else 3,
        )
