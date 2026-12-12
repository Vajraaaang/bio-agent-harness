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
