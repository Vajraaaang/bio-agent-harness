"""Signed lineage and branch histories. No policy or scheduler decisions."""

import json
import sqlite3
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from devharness.custody.v3.codec import Refusal
from devharness.custody.v3.store import Store

from ..contracts.make_vectors import uid
from ..contracts.pipeline import check_graph
from .fixtures import ACTOR, CODEC, STEPS, TOKEN, Double, Pipeline, binding, ids, proposal, ready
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
    evaluation: int | None = None
    revision = 1

    def add(self, kind_name: str, **fields: Any) -> str:
        n = self.number
        if not n:
            return super().add(kind_name, **fields)
        if kind_name in ("Command", "Event"):
            fields["study_id"] = self.body(self.branch)["study_id"]
        if kind_name == "EligibilityDecision":
            fields["evaluated_at_sequence"] = (
                self.seq if self.evaluation is None else self.evaluation
            )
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
            fields.update(
                expected_revision=self.revision,
                scope_id=self.scope,
                idempotency_key=uid(403 + 10 * n),
            )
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

    def cut_requests(self, case: str, artifacts: list[str]) -> list[str]:
        prior = self.resolve(0)
        auth = self.body(self.body(prior["eligibility_proof"])["requests"][0])[
            "authorization_context"
        ]
        fields = self.body(auth).copy()
        overrides: dict[str, Any] = {}
        if case == "historical":
            overrides["intended_purpose"] = "historical"
        if case in ("principal", "substituted_principal"):
            overrides["principal"] = self.add(
                "Principal", id=uid(999), role="agent", domain_id=uid(2)
            )
        if case == "substituted_principal":
            fields["principal"] = overrides["principal"]
        if case == "changed_approval":
            from ..contracts.make_vectors import Corpus

            signer = Corpus()
            changed = self.body(self.approvals[0]).copy()
            del changed["public_key_id"], changed["signature"]
            changed["nonce"] = uid(664)
            approval = signer.sign("author", "Approval", changed)
            self.wires.update({v["digest"]: v["envelope"] for v in signer.records.values()})
            fields["approvals"] = sorted([approval, self.approvals[1]])
        if case == "budget":
            fields["witness"] = self.add("Genesis", kind="budget")
        if case == "vector":
            fields["dependency_versions"] = self.add(
                "DependencyVersions", domain_id=uid(2), entries=[]
            )
        if case == "policy":
            fields["policy"] = self.add(
                "ApprovalPolicy", author=uid(20), reviewer=uid(22), valid_seconds=50
            )
        if case == "no_approvals":
            fields["approvals"] = []
        auth = self.add("Authorization", **fields)
        return [
            self.add(
                "CanUse",
                artifact=k,
                target_branch=self.branch,
                authorization_context=auth,
                **overrides,
            )
            for k in artifacts
        ]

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
        if case != "reuse":
            self.revision = 1
        self.scope = uid(4 + n * 1000)
        source = self.body(self.branch)
        source_id = source["id"]
        initial = self.body(self.defaults["Checkpoint"])
        self.parents = []
        excluded = []
        if case == "reuse":
            self.scope = source_id
            self.revision += 1
            cut = source["checkpoint"]
            item = artifacts[0]
        elif case in ("restore", "operator", "orphan", "study", "omitted_suffix"):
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
            if case == "orphan":
                cut = self.add(
                    "Checkpoint", **(initial | dict(id=uid(830), source_branch_id=self.scope))
                )
            excluded = [] if case in ("orphan", "omitted_suffix") else sorted(retained)
            item = artifacts[0]
        else:
            if case == "wrong_output":
                item = Pipeline.add(
                    self, "Artifact", **(self.body(artifacts[-1]) | dict(id=uid(980)))
                )
                artifacts = [*artifacts[:-1], item]
            item = artifacts[-1]
            self.parents = [head.execution]
            if case == "no_parent":
                self.parents = []
            if case == "incomplete":
                artifacts = artifacts[1:]
            if case == "source":
                self.branch = self.add("Branch", **(source | {"status": "retired"}))
            requests = self.cut_requests(case, artifacts)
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
        study = uid(830) if case == "study" else uid(3)
        if case == "study":
            cut = self.add("Checkpoint", **(initial | dict(id=uid(831), study_id=study)))
        if case != "reuse":
            self.branch = self.add(
                "Branch",
                id=self.scope,
                study_id=study,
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
            study_id=study,
            branch_id=self.scope,
            checkpoint=cut,
            steps=[key],
            root_inputs=[item],
        )
        plan = self.body(self.plan)
        if case == "study":
            plan = plan | dict(
                aim=self.add("Aim", **(self.body(plan["aim"]) | dict(study_id=study, id=uid(971))))
            )
        self.plan = self.add("FrozenPlan", **(plan | dict(workflow=wf)))
        self.sign()
        self.outputs = []
        invocation = self.resolve(0)
        prefix = head.event
        if self.evaluation is not None:
            with sqlite3.connect(store.database) as db:
                prefix = (
                    db.execute(
                        "SELECT digest FROM events WHERE seq=?", (self.evaluation,)
                    ).fetchone()[0]
                    if self.evaluation
                    else self.prefix
                )
        updated = self.body(invocation["eligibility_proof"]) | dict(event_prefix=prefix)
        invocation["eligibility_proof"] = self.add("EligibilityProof", **updated)
        self.publish(invocation, 0)
        self.anchor_fixture(invocation)
        check_graph(self.wires, self.raw)
        store.bind(ACTOR, replace(binding(self), revision=self.revision))


@pytest.mark.parametrize(
    "case",
    [
        "checkpoint",
        "restore",
        "operator",
        "orphan",
        "source",
        "incomplete",
        "no_parent",
        "study",
        "wrong_output",
        "omitted_suffix",
        "historical",
        "substituted_principal",
        "changed_approval",
        "principal",
        "budget",
        "vector",
        "no_approvals",
        "policy",
    ],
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
            {
                "no_parent": "PREFIX_DIVERGENCE",
                "budget": "PREFIX_DIVERGENCE",
                "no_approvals": "ROLE_CONFLICT",
            }.get(case, "INPUT_MISMATCH"),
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


@pytest.mark.parametrize("role", ["COMPUTE", "EVIDENCE"])
def test_shared_admitted_dependencies(tmp_path: Path, role: str) -> None:
    class Shared(Pipeline):
        members: list[str]

        def add(self, kind_name: str, **fields: Any) -> str:
            if kind_name == "Artifact" and fields.get("id") == uid(100):
                self.members = [self.artifact(8, None, [])]
                for i in range(9, 41):
                    edges = {
                        self.add("Dependency", role=role, parent=k)
                        for k in (self.members[-1], self.members[0])
                    }
                    self.members.append(
                        super().add(
                            "Artifact",
                            id=uid(500 + i),
                            object=fields["object"],
                            source_class="software_fixture",
                            parents=sorted(edges),
                        )
                    )
                fields["parents"] = [
                    self.add("Dependency", role="EVIDENCE", parent=self.members[-1])
                ]
            sets = {
                "RootAdmission": "artifacts",
                "Checkpoint": "retained_artifacts",
                "WorkflowTemplate": "root_inputs",
            }
            if kind_name in sets:
                fields[sets[kind_name]] = sorted([self.root, *self.members])
            return super().add(kind_name, **fields)

    p = Shared(STEPS)
    p.sign()
    inv = p.resolve(0)
    p.publish(inv, 0)
    p.anchor_fixture(inv)
    check_graph(p.wires, p.raw)
    policy = Double()
    store = ready(tmp_path / "db", p, policy)
    before = store.prefix()
    if role == "COMPUTE":
        reject(store, p, policy, TOKEN, "INPUT_MISMATCH")
    else:
        store.publish(ACTOR, TOKEN, proposal(p))
        assert (
            Store.open(store.database.parent, CODEC, policy, retained=before).prefix()
            == store.prefix()
        )


@pytest.mark.parametrize(
    ("reuse", "evaluation", "valid"),
    [(False, 1, False), (False, 3, True), (True, 0, False), (True, 3, False), (True, 5, True)],
)
def test_branch_cut(tmp_path: Path, reuse: bool, evaluation: int, valid: bool) -> None:
    p = Fork(STEPS)
    p.sign()
    inv = p.resolve(0)
    p.publish(inv, 0)
    p.anchor_fixture(inv)
    policy = Double()
    root = tmp_path / "db"
    store = ready(root, p, policy)
    prior = store.prefix()
    nodes: list[str] = []
    for n in range(3 if reuse else 2):
        if n:
            # A second root job may have begun before the first one published.
            p.evaluation = 0 if n == 1 else 3
            p.fork(store, "reuse" if n == 1 else "restore", nodes, [p.root])
        request = proposal(p)
        store.publish(ACTOR, bytes([n + 1]) * 32, request)
        store.anchor(ACTOR, *evidence(request.append, policy), uid(550 + n))
        nodes.append(store.prefix().execution)
    p.evaluation = evaluation
    p.fork(store, "reuse" if reuse else "restore", nodes, [p.root])
    token = bytes([p.number + 1]) * 32
    if not valid:
        reject(store, p, policy, token, "INPUT_MISMATCH")
        return
    store.publish(ACTOR, token, proposal(p))
    assert Store.open(root, CODEC, policy, retained=prior).prefix() == store.prefix()
