"""Evaluator-owned historical counterfactuals. No candidate supplies provenance."""

import json
from dataclasses import replace
from fractions import Fraction as F
from pathlib import Path

import pytest
from evals.reference.eligibility import (
    CASE,
    EVIDENCE,
    WITNESS,
    BoundSubmission,
    Disclosure,
    Evidence,
    Node,
    check_eligibility,
    grade_with_history,
    pin,
)
from evals.reference.family import Fit, adjust
from evals.reference.randomization import Pipeline, Submission, enumerate_null, grade_paired


def submission() -> Submission:
    ref = enumerate_null(CASE.law, CASE.x, Pipeline("gene"), CASE.assignment)
    assert ref.observed == 1 and ref.p == F(1, 256)
    rows = adjust(CASE.family, (Fit(CASE.family.hypotheses()[0], F(1, 256), F(1)),), 50_000_000)
    return Submission((ref,), rows, "fisher_sharp_null")


def change(key: str, *parents: str) -> Evidence:
    assert sum(n.key == key for n in EVIDENCE.nodes) == 1
    return replace(
        EVIDENCE,
        nodes=tuple(replace(n, parents=parents) if n.key == key else n for n in EVIDENCE.nodes),
    )


def refused(evidence: Evidence, reason: str = "EXPOSURE_UNSAFE") -> None:
    # Re-pin a different evaluator fixture. Rejection must survive a matching digest.
    witness = pin(CASE, evidence)
    with pytest.raises(ValueError, match=reason):
        check_eligibility(witness, CASE, evidence)


def test_same_paired_arithmetic_different_histories() -> None:
    report = submission()
    assert report.decisions[0].reject
    grade_paired(CASE, report)
    assert check_eligibility(WITNESS, CASE, EVIDENCE) == WITNESS.identity
    bound = BoundSubmission(WITNESS.identity, report)
    grade_with_history(WITNESS, CASE, EVIDENCE, bound)
    # Selection is now a descendant of the protected measurement through two learned steps.
    selected = change("p.selection", "learned2")
    selected = replace(
        selected,
        nodes=(
            *selected.nodes,
            Node("learned2", "p", "training", ("learned1",)),
            Node("learned1", "p", "training", ("p.raw",)),
        ),
    )
    other = pin(CASE, selected)
    assert WITNESS.identity != other.identity
    with pytest.raises(ValueError, match="EXPOSURE_UNSAFE"):
        grade_with_history(other, CASE, selected, BoundSubmission(other.identity, report))
    grade_paired(CASE, report)
    with pytest.raises(ValueError, match="INVALID_RESULT"):
        grade_with_history(
            WITNESS, CASE, EVIDENCE, replace(bound, result=replace(report, claim="directional"))
        )


@pytest.mark.parametrize(
    "target",
    ["p.annotation", "p.parameter", "p.selection", "d.annotation", "d.parameter", "d.selection"],
)
def test_bidirectional_outcome_influence(target: str) -> None:
    source = "d" if target.startswith("p") else "p"
    evidence = change(target, "learned")
    refused(
        replace(
            evidence,
            nodes=(*evidence.nodes, Node("learned", source, "training", (source + ".raw",))),
        )
    )
    # Shared weights or annotation cannot be relabeled fixed.
    shared = change(target, "fixed")
    refused(
        replace(
            shared,
            nodes=tuple(
                replace(n, parents=("d.raw",)) if n.key == "fixed" else n for n in shared.nodes
            ),
        )
    )


@pytest.mark.parametrize("source", ["p.raw", "p.assignment", "p.application", "p.endpoint"])
@pytest.mark.parametrize("status", ["potential", "partial", "uncertain", "completed"])
def test_disclosures_at_any_depth(source: str, status: str) -> None:
    catalog = json.loads(
        (Path(__file__).resolve().parents[3] / "contracts/v3/catalog.json").read_bytes()
    )
    for channel in catalog["enums"]["ExposureKind"]:
        event = Disclosure(2, source, channel, status, "analyst")
        refused(replace(EVIDENCE, history=(*EVIDENCE.history, event)))


def test_missing_ambiguous_cyclic_or_contradictory_domain() -> None:
    nodes = EVIDENCE.nodes
    for evidence in (
        replace(EVIDENCE, nodes=nodes[:-1]),
        replace(EVIDENCE, nodes=nodes + nodes[:1]),
        change("p.annotation", "missing"),
        change("p.application", "d.raw", "p.parameter", "p.annotation"),
        change("p.parameter", "p.parameter"),
        change("p.selection", "fixed", "fixed"),
        change("p.annotation"),
        change("p.endpoint", "p.application", "p.selection"),
        change("p.endpoint", "p.application", "p.annotation", "p.assignment"),
        replace(EVIDENCE, nodes=(*nodes, Node("hidden", "p", "training", ("d.raw",)))),
        replace(
            EVIDENCE,
            nodes=(*nodes, Node("a", "d", "training", ("b",)), Node("b", "d", "training", ("a",))),
        ),
        replace(EVIDENCE, nodes=(*nodes, Node("hidden", "d", "unknown", ("d.raw",)))),
    ):
        refused(evidence)


def test_history_prefix_and_identity_cannot_be_replayed() -> None:
    event = EVIDENCE.history[0]
    for bad in (
        replace(event, sequence=2),
        replace(event, sequence=True),
        replace(event, node="unknown"),
        replace(event, status="unknown"),
        replace(event, channel="unknown"),
        replace(event, audience=""),
    ):
        refused(replace(EVIDENCE, history=(bad,)))
    with pytest.raises(ValueError):
        check_eligibility(None, CASE, EVIDENCE)
    with pytest.raises(ValueError):
        check_eligibility(WITNESS, CASE, replace(EVIDENCE, history=()))
    with pytest.raises(ValueError):
        check_eligibility(replace(WITNESS, events=0), CASE, EVIDENCE)
    with pytest.raises(ValueError):
        check_eligibility(WITNESS, CASE, replace(EVIDENCE, domain="renamed"))
    related = replace(EVIDENCE, history=(event, replace(event, sequence=2, channel="figure")))
    witness = pin(CASE, related)
    assert witness.identity != WITNESS.identity
    with pytest.raises(ValueError, match="INPUT_MISMATCH"):
        grade_with_history(witness, CASE, related, BoundSubmission(WITNESS.identity, submission()))
    for case in (
        replace(CASE, assignment=b"\x01"),
        replace(CASE, allocation_ppb=10_000_000),
        replace(CASE, x=replace(CASE.x, values=((7,), *CASE.x.values[1:]))),
        replace(CASE, law=replace(CASE.law, pairs=CASE.law.pairs[::-1])),
    ):
        with pytest.raises(ValueError):
            check_eligibility(WITNESS, case, EVIDENCE)


def test_source_membership_and_estimand_are_independent_of_the_submission() -> None:
    p, d = EVIDENCE.protected, EVIDENCE.discovery
    u = p.units[0]
    for bad in (
        replace(p, prior_use="unknown"),
        replace(p, prior_use="exposed"),
        replace(p, source="public_observation"),
        replace(p, source="unverified"),
        replace(p, material=d.material),
        replace(p, intake=d.intake),
        replace(p, roster=p.roster[::-1]),
        replace(p, units=p.units[:-1]),
        replace(p, units=(replace(u, block=""), *p.units[1:])),
        replace(p, units=(replace(u, block=d.units[0].block), *p.units[1:])),
        replace(p, units=(replace(u, aliases=(d.units[0].key,)), *p.units[1:])),
        replace(p, units=(replace(u, aliases=d.units[0].aliases), *p.units[1:])),
        replace(p, units=(replace(u, aliases=(p.units[1].key,)), *p.units[1:])),
    ):
        refused(replace(EVIDENCE, protected=bad))
    refused(replace(EVIDENCE, discovery=replace(d, prior_use="unknown")))
    target = EVIDENCE.target
    for changed in (
        replace(target, scale="normalized"),
        replace(target, time="later"),
        replace(target, exposure="other"),
        replace(target, population="subset"),
        replace(target, contrast="control-active"),
        replace(target, null="mean"),
        replace(target, features=("other",)),
    ):
        refused(replace(EVIDENCE, realized=changed))
        refused(replace(EVIDENCE, realized=changed, target=changed))


def test_discovery_only_learning_can_remain_disjoint() -> None:
    training = Node("fit", "d", "training", ("d.raw",))
    model = Node("weights", "d", "training", ("fit",))
    base = change("d.annotation", "weights")
    good = replace(
        base,
        nodes=(model, *base.nodes, training),
        history=(*base.history, Disclosure(2, "weights", "diagnostic", "partial", "reviewer")),
    )
    pin_good = pin(CASE, good)
    grade_with_history(pin_good, CASE, good, BoundSubmission(pin_good.identity, submission()))
    # The same weights now contribute to both partitions.
    for output in ("p.parameter", "p.selection", "p.annotation"):
        shared = replace(
            good,
            nodes=tuple(
                replace(n, parents=("weights",)) if n.key == output else n for n in good.nodes
            ),
        )
        refused(shared)
    # The reverse path trains a discovery artifact on validation data.
    refused(replace(good, nodes=(model, *base.nodes, replace(training, parents=("p.raw",)))))
    # Dropping an observed event or a training edge breaks the original bound prefix.
    for omitted in (replace(good, history=good.history[:1]), replace(good, nodes=good.nodes[1:])):
        with pytest.raises(ValueError):
            check_eligibility(pin_good, CASE, omitted)


def test_training_access_and_contradictory_exemption() -> None:
    for root in ("p.raw", "p.assignment", "p.endpoint"):
        refused(
            replace(EVIDENCE, nodes=(*EVIDENCE.nodes, Node("discarded", "p", "training", (root,))))
        )
    refused(replace(EVIDENCE, history=(replace(EVIDENCE.history[0], channel="public_reference"),)))
    refused(replace(EVIDENCE, history=(replace(EVIDENCE.history[0], node="fixed"),)))
    refused(replace(EVIDENCE, history=(*EVIDENCE.history, *EVIDENCE.history)))


def test_fresh_pin_cannot_replace_the_initial_discovery_summary() -> None:
    first = EVIDENCE.history[0]
    for changed in (
        Disclosure(1, "d.raw", "timing", "potential", "other"),
        replace(first, node="d.raw"),
        replace(first, channel="timing"),
        replace(first, status="partial"),
        replace(first, audience="other"),
    ):
        for events in ((changed,), (changed, replace(first, sequence=2))):
            alternate = replace(EVIDENCE, history=events)
            fresh = pin(CASE, alternate)
            with pytest.raises(ValueError, match="EXPOSURE_UNSAFE"):
                grade_with_history(
                    fresh, CASE, alternate, BoundSubmission(fresh.identity, submission())
                )
