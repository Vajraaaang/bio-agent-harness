"""Synthetic contract tests. Inputs outside the supplied mutations are pinned test evidence."""

import hashlib
import json
from copy import deepcopy
from fractions import Fraction
from pathlib import Path
from typing import Any

import pytest

from .codec import digest, envelope
from .schema import example, validate
from .science import (
    check_adjustments,
    check_counts,
    check_freshness,
    check_pairing,
    check_preflight,
    check_review,
    check_slot_bound,
    check_statement,
)

type Record = dict[str, Any]
CASES: Record = json.loads(Path(__file__).with_name("science_cases.json").read_text())
PAIRED = CASES["paired"]


def stub(label: str) -> str:
    """Opaque test pointer to a detached, separately verified dependency."""
    return hashlib.sha256(("synthetic-evidence/" + label).encode()).hexdigest()


def reference(name: str, payload: Record) -> str:
    validate(name, payload)
    return digest(name, envelope(name, payload))


def test_count_ancestry() -> None:
    """A04. A verified sum and its copy cannot launder a tainted second parent."""
    proof: dict[str, Record] = {}

    def add(row: Record) -> str:
        key = reference("Measurement", row)
        proof[key] = row
        return key

    raw = example("Measurement") | dict(
        kind="raw_integer_counts",
        evidence="SOURCE_ATTESTED",
        parent_measurements=[],
        source_attestation=stub("source-a"),
        transformation=None,
        membership_proof=None,
    )
    left = add(raw)
    right = add(raw | {"source_attestation": stub("source-b")})
    derived = raw | dict(
        kind="count_preserving_aggregate",
        evidence="VERIFIED_DERIVATION",
        source_attestation=None,
        transformation=stub("sum"),
        membership_proof=stub("members"),
        parent_measurements=sorted([left, right]),
    )
    total = add(derived)
    copy = add(
        derived
        | dict(
            transformation=stub("subset"), membership_proof=stub("all"), parent_measurements=[total]
        )
    )
    check_counts(copy, deepcopy(proof), proof)
    for defect in (
        {"kind": "continuous_normalized"},
        {"evidence": "NUMERICALLY_COMPATIBLE"},
        {"source_attestation": stub("source-a")},
        {"numerical_audit": stub("unverified")},
        {"parent_measurements": [copy]},
    ):
        with pytest.raises(ValueError, match="^COUNT_ANCESTRY$"):
            check_counts(copy, proof | {right: proof[right] | defect}, proof)
    with pytest.raises(ValueError, match="^COUNT_ANCESTRY$"):
        check_counts(copy, {k: v for k, v in proof.items() if k != right}, proof)


def test_paired_alignment() -> None:
    """A01, A02, A12, A14a, A31. Preserve all pairs and the approved nuisance design."""
    enrollment = {
        key: example("Observation")
        | dict(
            observation_id=key,
            sample_id=key,
            library_id=key,
            specimen_id=unit,
            biological_unit_id=unit,
            relatedness_block_id=unit,
            treatment_group=arm,
            identity_evidence=stub("identity/" + key),
            assignment_evidence=stub("arm/" + key),
        )
        for unit, *keys in PAIRED["unit_and_libraries"]
        for arm, key in zip(PAIRED["treatment_groups"], keys, strict=True)
    }
    realization = (
        example("DesignRealization")
        | {
            k: PAIRED[k]
            for k in ("coefficient_names", "rank", "residual_df", "standardized_condition_number")
        }
        | dict(
            pairing_map=stub("pairs"),
            model_matrix=stub("X"),
            contrast_vector=stub(str(PAIRED["contrast"])),
        )
    )
    for record in enrollment.values():
        validate("Observation", record)
    validate("DesignRealization", realization)
    rows = list(reversed(enrollment.values()))
    assert check_pairing(rows, enrollment, realization, deepcopy(realization)) == 8
    for invalid, code in [
        (rows + rows[:1], "KEY_MISMATCH"),
        (rows[1:], "PAIR_INCOMPLETE"),
        ([rows[0] | {"biological_unit_id": "stage_batch"}] + rows[1:], "UNIT_UNVERIFIED"),
        ([rows[0] | {"identity_evidence": stub("forged")}] + rows[1:], "UNIT_UNVERIFIED"),
    ]:
        with pytest.raises(ValueError, match=f"^{code}$"):
            check_pairing(invalid, enrollment, realization, realization)
    for change in (
        {"rank": 8},
        {"residual_df": 0},
        {"pairing_map": None},
        {"model_matrix": stub("alias")},
        {"contrast_vector": stub("reversed")},
        {"excluded_observations": stub("least-responsive")},
    ):
        with pytest.raises(ValueError, match="^DESIGN_MISMATCH$"):
            check_pairing(rows, enrollment, realization, realization | change)


@pytest.mark.parametrize("status", ["potential", "completed", "partial", "uncertain"])
def test_information_closure(status: str) -> None:
    """A06, A11, A30. Follow training and application inputs through copies, both ways."""
    discovery, protected, alias, learned, unknown = (
        f"00000000-0000-4000-8000-{i:012}" for i in range(5)
    )
    history = example("Exposure") | dict(
        status=status, partition_ids=[discovery], disclosed_payload=stub("preview")
    )
    validate("Exposure", history)
    # Independently resolved inputs include aliases, related blocks and training ancestors.
    closure = {discovery: [], protected: [alias], alias: [], learned: [protected]}
    check_freshness(protected, [history], closure)
    for sender, recipient in [(discovery, learned), (alias, discovery), (protected, unknown)]:
        lineage = example("TrainingLineage") | dict(
            training_partitions=[recipient], application_partitions=[sender]
        )
        validate("TrainingLineage", lineage)
        with pytest.raises(ValueError, match="^EXPOSURE_UNSAFE$"):
            check_freshness(
                protected, [history], closure | {sender: lineage["training_partitions"]}
            )


@pytest.mark.parametrize("screen", CASES["blind_screen"])
def test_spending(screen: Record) -> None:
    """A24, A32, A33, A35. A spent prefix remains charged before checking a new slot."""
    prior = [5000000] if screen["slot_ppb"] < 50000000 else []
    allocation = [*prior, screen["slot_ppb"]]
    ids = [f"00000000-0000-4000-8000-{i:012}" for i in range(10, 10 + len(allocation))]
    program = example("DecisionProgram") | dict(ordered_slots=ids, total_alpha_ppb=50000000)
    slots = [
        example("TestingSlot")
        | dict(
            id=key,
            program_id=program["id"],
            ordinal=i,
            permitted_partition=stub(key),
            state="closed" if key in ids[:-1] else "available",
            allocation_ppb=ppb,
        )
        for i, (key, ppb) in enumerate(zip(ids, allocation, strict=True), 1)
    ]
    registration = example("Preregistration") | dict(
        scope=program["scientific_scope"],
        slots=[
            dict(
                id=s["id"],
                ordinal=s["ordinal"],
                allocation_ppb=s["allocation_ppb"],
                partition=s["permitted_partition"],
                scope=s["permitted_hypothesis_scope"],
            )
            for s in slots
        ],
    )
    program["preregistration"] = reference("Preregistration", registration)
    law = example("AssignmentLaw") | dict(
        kind="paired_flip",
        support=stub("256 distinct flips"),
        masses=stub("equal masses"),
        mechanism=stub("randomization"),
    )
    validity = example("ValidityArgument") | dict(
        randomization=law["mechanism"],
        no_interference=stub("SUTVA"),
        conditional_validity=stub("conditional argument"),
        partial_null_invariance=stub("unchanged endpoint under each true null"),
        attrition=stub("no exclusions"),
        nuisance=stub("fixed"),
        power=stub("power screen"),
    )
    attainable = dict(
        support_size=256,
        minimum_mass=dict(numerator=1, denominator=256),
        minimum_tail=dict(numerator=1, denominator=256),
        margin=dict(numerator=4, denominator=5),
        allocation_ppb=screen["slot_ppb"],
        family_size=screen["m"],
    )
    family = example("TestingFamily") | dict(
        slot_id=ids[-1],
        hypothesis_count=screen["m"],
        assignment_law=reference("AssignmentLaw", law),
        validity_argument=reference("ValidityArgument", validity),
        minimum_attainable_p=reference("Attainability", attainable),
    )
    validate("DecisionProgram", program)
    for slot in slots:
        validate("TestingSlot", slot)
    validate("TestingFamily", family)
    frozen: Record = dict(
        slots=[s | {"state": "available"} for s in deepcopy(slots)],
        closed_ids=ids[:-1],
        program=deepcopy(program),
        family=deepcopy(family),
        pairs=len(PAIRED["unit_and_libraries"]),
    )
    if screen["refusal"]:
        with pytest.raises(ValueError, match=f"^{screen['refusal']}$"):
            check_preflight(program, slots, family, frozen, 8)
        return
    check_preflight(program, slots, family, frozen, 8)
    with pytest.raises(ValueError, match="^BUDGET_EXCEEDED$"):
        check_preflight(
            program | {"total_alpha_ppb": sum(allocation) - 1}, slots, family, frozen, 8
        )
    with pytest.raises(ValueError, match="^SLOT_SCOPE$"):
        check_preflight(
            program | {"allowed_adaptations": stub("retuned")}, slots, family, frozen, 8
        )
    if prior:
        with pytest.raises(ValueError, match="^SLOT_SCOPE$"):
            check_preflight(program, slots, family | {"slot_id": ids[0]}, frozen, 8)
        with pytest.raises(ValueError, match="^SLOT_SCOPE$"):
            check_preflight(program, slots[::-1], family, frozen, 8)
        with pytest.raises(ValueError, match="^SLOT_SCOPE$"):
            check_preflight(program, frozen["slots"], family, frozen, 8)
        with pytest.raises(ValueError, match="^SLOT_SCOPE$"):
            switched = slots[1] | {"permitted_partition": slots[0]["permitted_partition"]}
            check_preflight(program, [slots[0], switched], family, frozen, 8)
    with pytest.raises(ValueError, match="^FAMILY_MISMATCH$"):
        check_preflight(program, slots, family | {"hypothesis_count": 0}, frozen, 8)
    with pytest.raises(ValueError, match="^INVALID_PROCEDURE$"):
        weaker = validity | {"partial_null_invariance": stub("global null only")}
        substituted = family | {"validity_argument": reference("ValidityArgument", weaker)}
        check_preflight(program, slots, substituted, frozen, 8)
    with pytest.raises(ValueError, match="^INVALID_PROCEDURE$"):
        check_preflight(program, slots, family, frozen, 16)


@pytest.mark.parametrize("closed", [(2,), (0, 0), (1, 0)])
def test_closed_slots_must_form_ordered_prefix(closed: tuple[int, ...]) -> None:
    """A24. The number of closures alone cannot select the next slot."""
    ids = [f"00000000-0000-4000-8000-{i:012}" for i in range(10, 13)]
    program = example("DecisionProgram") | dict(ordered_slots=ids, total_alpha_ppb=50000000)
    registered = [
        example("TestingSlot")
        | dict(
            id=key,
            ordinal=i,
            program_id=program["id"],
            permitted_partition=stub(key),
            allocation_ppb=10000000,
            state="available",
        )
        for i, key in enumerate(ids, 1)
    ]
    family = example("TestingFamily") | dict(
        slot_id=ids[len(closed)], hypothesis_count=1, assignment_law=stub("8 paired flips")
    )
    frozen = dict(program=program, family=family, slots=registered, pairs=8)
    for history in (ids[: len(closed)], [ids[i] for i in closed]):
        slots = [s | {"state": "closed"} if s["id"] in history else s for s in registered]
        evidence = frozen | {"closed_ids": history}
        if history == ids[: len(closed)]:
            check_preflight(program, slots, family, evidence, 8)
        else:
            with pytest.raises(ValueError, match="^SLOT_SCOPE$"):
                check_preflight(program, slots, family, evidence, 8)


@pytest.mark.parametrize("allocation", [5000000, 10000000, 50000000])
def test_slot_bound(allocation: int) -> None:
    """A32. An independently supplied upper limit must meet the actual slot budget."""
    slot = example("TestingSlot") | {"allocation_ppb": allocation}
    result = example("Bound") | dict(
        metric="slot",
        slot_id=slot["id"],
        numerator=300,
        denominator=10000,
        lower=0.02,
        upper=0.04,
        target=allocation / 1_000_000_000,
    )
    validate("TestingSlot", slot)
    validate("Bound", result)
    if allocation == 50000000:
        check_slot_bound(slot, result)
    else:
        with pytest.raises(ValueError, match="^UNQUALIFIED_METHODOLOGY$"):
            check_slot_bound(slot, result)


def test_feature_family() -> None:
    """A13. Hand-derived numbers in the fixture use m=5 even with three absent fits."""
    golden = {}
    for gene, fields in zip(
        CASES["frozen_family"], CASES["status_reason_convergence_effect_p_bh_holm"], strict=True
    ):
        status, reason, convergence, effect, p, q, holm = fields
        golden[stub(gene)] = example("FeatureResult") | dict(
            feature_id=gene,
            hypothesis_digest=stub(gene),
            status=status,
            reason_code=reason,
            convergence_status=convergence,
            biological_unit_count=8,
            effect=effect,
            standard_error=None,
            lower_bound=None,
            upper_bound=None,
            p_value=p,
            q_bh=q,
            adjusted_p_holm=holm,
        )
        validate("FeatureResult", golden[stub(gene)])
    rows = deepcopy(list(golden.values()))
    check_adjustments(rows[::-1], golden)
    for modified in [rows[1:], rows + rows[:1], [rows[1], *rows[1:]]]:
        with pytest.raises(ValueError, match="^FAMILY_MISMATCH$"):
            check_adjustments(modified, golden)
    mutations: list[tuple[int, Record]] = [
        (0, {"q_bh": 0.0078125}),
        (0, {"p_value": 0}),
        (0, {"adjusted_p_holm": 0.01}),
        (0, {"convergence_status": "singular"}),
        (1, {"q_bh": 0}),
        (2, {"effect": 0}),
        (2, {"p_value": 1}),
        (2, {"reason_code": None}),
        (4, {"reason_code": "MISSING_MEASUREMENT"}),
    ]
    for index, change in mutations:
        modified = rows.copy()
        modified[index] = modified[index] | change
        with pytest.raises(ValueError, match="^INVALID_RESULT$"):
            check_adjustments(modified, golden)


@pytest.mark.parametrize(("aim_type", "statement", "refusal"), CASES["statement_checks"])
def test_claim_semantics(aim_type: str, statement: str, refusal: str | None) -> None:
    """A05, A10, A34. Interpret a sharp-null rejection without granting a tier."""
    aim = example("Aim") | {"claim_type": aim_type}
    validate("Aim", aim)
    first, second = CASES["status_reason_convergence_effect_p_bh_holm"][:2]
    rejected, retained = Fraction(5, 256), Fraction(12, 256)
    assert (float(rejected), float(retained)) == (first[-1], second[-1])
    if refusal:
        with pytest.raises(ValueError, match=f"^{refusal}$"):
            check_statement(aim, statement, rejected, 50000000)
    else:
        validate(
            "SupportedStatement",
            example("SupportedStatement")
            | dict(claim_type=statement, observed_direction="positive", sharp_null_rejected=True),
        )
        check_statement(aim, statement, rejected, 50000000)
        with pytest.raises(ValueError, match="^CLAIM_MISMATCH$"):
            check_statement(aim, statement, retained, 50000000)


def test_rejection_requires_exact_probability() -> None:
    """An exact tie and a strict excess can share a binary64 report."""
    statement = "fisher_sharp_null"
    aim = example("Aim") | {"claim_type": statement}
    cutoff = Fraction(1, 25)
    above = cutoff + Fraction(1, 2**70)
    assert float(above) == float(cutoff) == 0.04
    check_statement(aim, statement, cutoff, 50000000)
    with pytest.raises(ValueError, match="^CLAIM_MISMATCH$"):
        check_statement(aim, statement, above, 50000000)
    reported: Record = {"adjusted_p_holm": 0.03}
    with pytest.raises(ValueError, match="^CLAIM_MISMATCH$"):
        check_statement(aim, statement, reported["adjusted_p_holm"], 50000000)


def test_review() -> None:
    """A08, A09, S02. Descriptive engineering evidence only, with mandatory checks."""
    aim = example("Aim") | dict(claim_type="descriptive", estimand=stub("estimand"))
    scope = example("EvidenceScope") | dict(source="software_fixture")
    statement = example("SupportedStatement") | dict(
        claim_type=aim["claim_type"],
        hypothesis=stub("hypothesis"),
        observed_direction="unspecified",
        sharp_null_rejected=False,
    )
    disclosure = example("SelectionDisclosure") | dict(
        protocol=stub("frozen criteria"),
        decisions=[
            example("Selection") | dict(decision=d, method=stub(d))
            for d in ("rejected", "selected")
        ],
    )
    claim = example("Claim") | dict(
        aim_digest=reference("Aim", aim),
        estimand_digest=aim["estimand"],
        hypothesis_digest=statement["hypothesis"],
        evidence_scope=reference("EvidenceScope", scope),
        result_references=[stub("result")],
        supported_statement=reference("SupportedStatement", statement),
        selection_disclosure=reference("SelectionDisclosure", disclosure),
    )
    probes = [
        example("ProbeResult")
        | dict(
            probe=name,
            status="PASS",
            evidence=[stub(name)],
            reason=None,
            run=stub("publication"),
            realization=stub("realization"),
        )
        for name in ("measurement", "selection")
    ]
    review = example("Review") | dict(
        verdict="pass",
        maximum_tier="L1",
        reasons=[],
        claim_digest=reference("Claim", claim),
        publication_digest=stub("publication"),
        realization_digest=stub("realization"),
        diagnostic_results=sorted(reference("ProbeResult", probe) for probe in probes),
        independent_assessments=[stub("reviewer")],
    )
    validate("Review", review)
    check_review(deepcopy(claim), deepcopy(review), review, scope)
    for field in ("estimand_digest", "aim_digest", "selection_disclosure", "supported_statement"):
        with pytest.raises(ValueError, match="^CLAIM_MISMATCH$"):
            check_review(claim | {field: stub("other")}, review, review, scope)
    with pytest.raises(ValueError, match="^CLAIM_MISMATCH$"):
        check_review(claim, review, review, scope | {"source": "independent_validation"})
    for status in ("FAIL", "INCONCLUSIVE", "MISSING", "NOT_APPLICABLE"):
        bad = probes[0] | dict(status=status, reason=stub("self-exemption"), evidence=[])
        modified = [
            digest("ProbeResult", envelope("ProbeResult", bad)),
            reference("ProbeResult", probes[1]),
        ]
        with pytest.raises(ValueError, match="^DIAGNOSTIC_REQUIRED$"):
            check_review(claim, review | {"diagnostic_results": sorted(modified)}, review, scope)
    for change, code in [
        ({"diagnostic_results": review["diagnostic_results"][:1]}, "DIAGNOSTIC_REQUIRED"),
        ({"independent_assessments": []}, "DIAGNOSTIC_REQUIRED"),
        ({"publication_digest": stub("other")}, "CLAIM_MISMATCH"),
        ({"eligibility_revision": stub("old")}, "CLAIM_MISMATCH"),
        ({"maximum_tier": "L3"}, "TIER_DISABLED"),
    ]:
        with pytest.raises(ValueError, match=f"^{code}$"):
            check_review(claim, review | change, review, scope)
    for source in (
        "software_fixture",
        "synthetic",
        "semi_synthetic",
        "technical_reference",
        "public_observation",
        "independent_validation",
    ):
        evidence = scope | {"source": source}
        proposition = claim | {"evidence_scope": reference("EvidenceScope", evidence)}
        reviewed = review | {"claim_digest": reference("Claim", proposition)}
        code = "TIER_DISABLED" if source == "independent_validation" else "SOURCE_INELIGIBLE"
        with pytest.raises(ValueError, match=f"^{code}$"):
            check_review(proposition, reviewed | {"maximum_tier": "L2"}, reviewed, evidence)


@pytest.mark.parametrize("mode", ["exploratory", "benchmark"])
def test_slot_free_adjustment_family(mode: str) -> None:
    """A five-member exploratory family has no spending rights and survives three no-calls."""
    from .science import check_unprotected_family

    hypotheses = {
        "ordered": [
            reference("Hypothesis", example("Hypothesis") | {"feature": gene})
            for gene in CASES["frozen_family"]
        ]
    }
    family = example("AdjustmentFamily") | dict(
        frozen_hypotheses=reference("Hypotheses", hypotheses),
        feature_universe=reference("Axis", {"keys": CASES["frozen_family"]}),
        hypothesis_count=5,
    )
    settings = example("ParameterManifest") | {
        "adjustment_family": reference("AdjustmentFamily", family)
    }
    plan = example("FrozenPlan") | dict(
        mode=mode,
        parameter_manifest=reference("ParameterManifest", settings),
        selection_protocol=stub("protocol"),
    )
    validate("FrozenPlan", plan)
    rows = list(reversed(hypotheses["ordered"]))
    check_unprotected_family(plan, settings, family, hypotheses, rows)
    invalid = [
        (settings | {"adjustment_family": None}, family, hypotheses, rows),
        (settings, family | {"hypothesis_count": 2}, hypotheses, rows),
        (settings, family, {"ordered": rows}, rows),
        (settings, family, hypotheses, rows[-2:]),
        (settings, family, hypotheses, [rows[0], *rows[:-1]]),
    ]
    for args in invalid:
        with pytest.raises(ValueError, match="FAMILY_MISMATCH"):
            check_unprotected_family(plan, *args)
    with pytest.raises(ValueError):
        validate("AdjustmentFamily", family | {"slot_id": plan["authorization_intent_id"]})
    with pytest.raises(ValueError, match="FAMILY_MISMATCH"):
        check_unprotected_family(
            plan | {"mode": "confirmatory"}, settings, family, hypotheses, rows
        )
