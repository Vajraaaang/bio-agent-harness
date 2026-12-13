"""A03, A25 and A27. Validate a static synthetic trace, never schedule or fit."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from .codec import digest, envelope
from .make_vectors import uid
from .pipeline import Pipeline, check_approval, check_graph, check_invocation, check_template
from .schema import STAMP, Record, example

CASES = json.loads(Path(__file__).with_name("workflow_cases.json").read_text())


def test_signed_pipeline() -> None:
    pipeline = Pipeline(CASES["steps"])
    check_template(pipeline.steps)
    assert not pipeline.outputs
    approved = pipeline.sign()
    check_approval(pipeline, approved, STAMP)
    for index in range(3):
        invocation = pipeline.resolve(index)
        check_invocation(pipeline, invocation)
        pipeline.publish(invocation, index)
    assert len(pipeline.outputs) == 3
    assert not set(pipeline.outputs).intersection(approved)
    check_graph(pipeline.wires, pipeline.raw)
    check_approval(pipeline, approved, STAMP)
    # The template, approvers and input digests have remained immutable.
    assert approved <= pipeline.wires.keys()


def challenge(p: Pipeline, which: str) -> None:
    if which in ("cycle", "unknown_port"):
        broken = [dict(step) for step in p.steps]
        if which == "cycle":
            broken[0]["dependencies"] = [broken[2]["id"]]
        else:
            broken[1]["input"] = broken[1]["input"] | {"predecessor_port": "wrong"}
        check_template(broken)
        return
    signed = p.sign()
    if which == "revoked":
        p.revoked.add(p.signers["author"][1])
    if which == "role_alias":
        p.signers["independent_reviewer"] = p.signers["author"]
    if which == "correction":
        p.versions = p.add(
            "DependencyVersions", domain_id=uid(2), entries=[{"entity_id": uid(8), "revision": 2}]
        )
    check_approval(p, signed, "2031-01-01T00:00:00.000000Z" if which == "expired" else STAMP)
    first = p.resolve(0)
    p.publish(first, 0)
    if which == "second_winner":
        p.publish(first, 0)
        return
    invocation = p.resolve(1)
    changes: Record = {
        "proof_swap": {"eligibility_proof": first["eligibility_proof"]},
        "additional_step": {"workflow_step_id": uid(999)},
        "compatible_substitution": {
            "resolved_input_artifacts": [p.root],
            "resolved_input_objects": [p.body(p.root)["object"]],
        },
        "different_plan": {"plan": p.add("FrozenPlan", **(p.body(p.plan) | {"revision": 2}))},
        "wrong_environment": {"environment": p.add("Environment", os="other")},
    }
    if which == "stale_parent":
        p.eligible.clear()
    check_invocation(p, invocation | changes.get(which, {}))


@pytest.mark.parametrize(("mutation", "code"), CASES["challenges"].items())
def test_contract_denials(mutation: str, code: str) -> None:
    pipeline = Pipeline(CASES["steps"])
    with pytest.raises(ValueError, match=f"^{code}$"):
        challenge(pipeline, mutation)
    assert len(pipeline.outputs) <= 1


def test_reference_substitution() -> None:
    p = Pipeline(CASES["steps"])
    check_graph(p.wires, p.raw)
    # A well-formed digest of the wrong type is still invalid.
    original = p.wires.copy()
    p.add("WorkflowSubmit", plan=p.root)
    with pytest.raises(ValueError, match="WRONG_DOMAIN"):
        check_graph(p.wires, p.raw)
    del original[p.root]
    with pytest.raises(ValueError, match="REFERENCE_MISSING"):
        check_graph(original, p.raw)
    bad = envelope("Artifact", example("Artifact"))
    assert digest("Artifact", bad) != p.root
    with pytest.raises(ValueError, match="INPUT_MISMATCH"):
        check_graph(original | {p.root: bad}, p.raw)


def test_publication_prefix() -> None:
    from .pipeline import check_commit

    p = Pipeline(CASES["steps"])
    p.sign()
    first = p.resolve(0)
    p.publish(first, 0)
    committed, append = p.anchor_fixture(first)
    check_graph(p.wires, p.raw)
    check_commit(p, committed, append)
    changed = append | {"event_history_digest": p.prefix}
    with pytest.raises(ValueError, match="PREFIX_DIVERGENCE"):
        check_commit(p, committed, changed)
    publication = p.body(committed["publication"])
    verification = p.body(publication["verification"])
    binding = p.body(verification["binding"])
    binding["ordered_inputs"] = [p.outputs[0]]
    with pytest.raises(ValueError, match="INPUT_MISMATCH"):
        check_commit(p, committed, append)
    binding["ordered_inputs"] = first["resolved_input_artifacts"]
    with pytest.raises(ValueError, match="INVALID_RESULT"):
        check_commit(p, committed | {"result": p.root}, append)


@pytest.mark.parametrize("swap", ["principal", "policy", "witness", "sequence", "prefix"])
def test_rehashed_use_proof(swap: str) -> None:
    p = Pipeline(CASES["steps"])
    p.sign()
    inv = p.resolve(0)
    proof = p.body(inv["eligibility_proof"]).copy()
    request = p.body(proof["requests"][0]).copy()
    auth = p.body(request["authorization_context"]).copy()
    if swap == "principal":
        auth["principal"] = request["principal"] = p.add(
            "Principal", role="agent", id=uid(331), domain_id=uid(2)
        )
    elif swap == "policy":
        auth["policy"] = p.add("ApprovalPolicy", author=uid(101), reviewer=uid(102))
    elif swap == "witness":
        auth["witness"] = p.prefix
    elif swap == "prefix":
        proof["event_prefix"] = p.witness
    else:
        decision = p.body(proof["decisions"][0])
        proof["decisions"] = [
            p.add("EligibilityDecision", **(decision | {"evaluated_at_sequence": 100}))
        ]
    request["authorization_context"] = p.add("Authorization", **auth)
    proof["requests"] = [p.add("CanUse", **request)]
    inv["eligibility_proof"] = p.add("EligibilityProof", **proof)
    with pytest.raises(ValueError, match="INPUT_MISMATCH"):
        check_invocation(p, inv)


@pytest.mark.parametrize(
    ("kind", "field", "value"),
    [
        ("Task", "state", "CANCELLED"),
        ("Task", "state", "FAILED"),
        ("Task", "id", uid(912)),
        ("Task", "revision", 2),
        ("Task", "step_id", uid(11)),
        ("Task", "attempt_id", uid(902)),
        ("Task", "generation", 2),
        ("Attempt", "task_generation", 2),
        ("Attempt", "task_revision", 2),
        ("ReceiptBody", "task_id", uid(921)),
        ("ReceiptBody", "revision", 3),
        ("Event", "previous_event_sha256", "budget"),
        ("Event", "domain_sequence", 2),
        ("WitnessAppend", "domain_sequence", 2),
        ("DagNode", "previous", "budget"),
        ("Event", "entity_id", uid(913)),
        ("Event", "entity_revision", 2),
        ("Receipt", "actor_id", uid(94)),
        ("Command", "scope_id", uid(943)),
        ("DagNode", "objects", "input"),
        ("Task", "plan", "other_plan"),
        ("Task", "workflow", "other_workflow"),
    ],
)
def test_rehashed_publication(kind: str, field: str, value: str | int) -> None:
    from .pipeline import check_commit

    p = Pipeline(CASES["steps"])
    p.sign()
    inv = p.resolve(0)
    p.publish(inv, 0)
    commit, append = p.anchor_fixture(inv)
    check_graph(p.wires, p.raw)
    check_commit(p, commit, append)
    changes: Record = {
        "budget": p.add("Genesis", kind="budget"),
        "input": inv["resolved_input_objects"],
        "other_plan": p.add("FrozenPlan", **(p.body(p.plan) | {"revision": 2})),
        "other_workflow": p.add(
            "WorkflowTemplate", **(p.body(p.body(p.plan)["workflow"]) | {"revision": 2})
        ),
    }
    # Rebuild in construction order, replacing every inbound edge including nested rows.
    rewritten: dict[str, str] = {}
    records: dict[str, Record] = {}
    for key, wire in list(p.wires.items()):
        name = wire["schema_version"].split(":")[-2]
        payload = wire["payload"]
        if name == kind:
            payload = payload | {field: changes.get(str(value), value)}
        raw = json.dumps(payload)
        for old, new in rewritten.items():
            raw = raw.replace(old, new)
        replacement = p.add(name, **json.loads(raw))
        if replacement != key:
            rewritten[key] = replacement
        records[name] = p.body(replacement)
    for key in rewritten:
        del p.wires[key]
    if kind != "WitnessAppend":
        assert commit["event"] in rewritten
    if kind == "Task":
        assert len(rewritten) == 6
    check_graph(p.wires, p.raw)
    prefix = field in ("previous_event_sha256", "domain_sequence", "previous")
    code = "PREFIX_DIVERGENCE" if prefix else "INVALID_RESULT"
    with pytest.raises(ValueError, match=f"^{code}$"):
        check_commit(p, records["AtomicCommit"], records["WitnessAppend"])
