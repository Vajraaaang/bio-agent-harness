"""Synthetic projection tests; the scientific labels here exercise gate logic."""

from copy import deepcopy

import pytest

from devbench.analysis import capability_envelope as envelope
from devbench.analysis import rna_release_evaluation as legacy
from devbench.analysis.evaluation_contracts import (
    AdmissionPolicy,
    CardResult,
    Cell,
    Stratum,
)
from tests.test_evaluation_admission_and_bounds import (
    identity,
    make_fixture_ledger,
    make_fixture_policy,
)

CELL = Cell(axis_a="transcriptomics", axis_b="research")


def inputs():
    raw = make_fixture_policy().model_dump()
    raw["axes_a"].append("unassessed assay")
    raw["axes_b"].append("unassessed task")
    designs = {
        str(n): {"strata": {f"study{n}": {"cell": CELL.model_dump()}}}
        for n in range(1, 5)
    }
    designs["1"]["strata"]["study1"].update(
        opportunities=[f"s{i}" for i in range(1200)],
        upper_gate=0.075,
        deltas={"study1.clopper_pearson": 0.01},
    )
    raw["claims"] = [
        {
            "endpoint": "study1.clopper_pearson",
            "card": 1,
            "kind": "confirmatory",
            "delta": 0.01,
        }
    ]
    designs.update(
        {
            "5": CELL.model_dump(),
            "6": {**CELL.model_dump(), "spatial_cohort": "kuppe_2022"},
        }
    )
    raw["designs"] = designs
    policy = AdmissionPolicy.model_validate(raw)
    return policy, make_fixture_ledger(policy)


def row(name, status="passed", **metrics):
    return Stratum(cell=CELL, stratum=name, status=status, metrics=metrics, reasons=[])


def build(policy, cards, ledger):
    return envelope._project_envelope(
        policy, cards, ledger, policy_sha256=legacy.record_digest(policy.model_dump())
    )


def test_every_cell_and_prospective_stratum_survives_and_failure_is_visible():
    policy, ledger = inputs()
    failed = row("study2", "failed").model_copy(
        update={"reasons": ["wrong|decision\n<script>"]}
    )
    cards = [CardResult(card=2, strata=[failed])]
    result = build(policy, cards, ledger)
    assert len(result.cells) == 4
    assert result.cells[0].claim == "uncalibrated_L1"
    assert all(r.claim == "unmeasured" for r in result.cells[1:])
    assert result.scorecards[0].strata[0].status == "unmeasured"
    assert result.scorecards[1].strata == [failed]
    assert len(result.scorecards[4].strata) == 5
    assert len(result.scorecards[5].strata) == 4
    assert not result.clinical_release_allowed and not result.clinically_validated_L4
    text = envelope.render_dossier(result)
    assert r"wrong&#124;decision\n&lt;script&gt;" in text
    assert "missing_prospective_stratum_result" in text
    assert text.count("## Scorecard ") == 6
    assert "unassessed assay" in text
    assert envelope.render_dossier(build(policy, cards, ledger)) == text


def test_unfrozen_duplicate_and_cross_cell_results_do_not_silently_disappear():
    policy, ledger = inputs()
    card = CardResult(card=2, strata=[row("study2")])
    with pytest.raises(ValueError, match="duplicate scorecard"):
        build(policy, [card, card], ledger)
    for results in (
        [row("study2"), row("study2")],
        [row("new")],
        [row("study2").model_copy(update={"cell": Cell(axis_a="x", axis_b="y")})],
    ):
        with pytest.raises(ValueError, match="unfrozen"):
            build(policy, [CardResult(card=2, strata=results)], ledger)
    with pytest.raises(ValueError, match="root"):
        envelope._project_envelope(policy, [card], ledger, policy_sha256="0" * 64)


def test_failed_attempt_cost_and_operator_burden_stay_in_useful_denominator():
    policy, ledger = inputs()
    attempt = ledger["attempts"][0]
    attempt.update(status="failed")
    attempt["usage"].update(spend_usd=4.0, wall_seconds=7.0, reviews=2.0)
    attempt["interventions"] = [
        {
            "intervention_id": "fix",
            "actor": identity("domain"),
            "scope": "assigned study",
            "action": "operator correction",
            "policy": policy.protocol["intervention_policy"],
            "usage": dict(attempt["usage"]),
        }
    ]
    ledger["outcomes"][0]["useful"] = False
    result = build(policy, [], ledger)
    arm = result.burden["by_arm"]["A0"]
    assert (arm["assigned_studies"], arm["useful_studies"]) == (5, 4)
    assert arm["attempt_statuses"] == {"failed": 1, "completed": 4}
    assert arm["spend_usd_per_useful_study"] == 1
    assert arm["attempt_wall_seconds_per_useful_study"] == 7 / 4
    assert arm["human_interventions_per_useful_study"] == 1 / 4
    assert arm["human_intervention_seconds_per_useful_study"] == 7 / 4
    assert arm["reviews_per_useful_study"] == 0.5
    assert arm["assigned_study_latency_p95_seconds"] == 1
    assert arm["assigned_study_latency_seconds_per_useful_study"] == 5 / 4
    assert result.cells[0].claim == "none"

    attempt["usage"]["spend_usd"] = None
    attempt["interventions"][0]["actor"] = identity("unattributed")
    ledger["outcomes"][0]["useful"] = None
    arm = build(policy, [], ledger).burden["by_arm"]["A0"]
    assert arm["unknown_usefulness_studies"] == 1
    assert arm["interventions_with_unknown_actor_type"] == 1
    assert arm["total_spend_usd"] is arm["spend_usd_per_useful_study"] is None
    assert arm["human_intervention_seconds_per_useful_study"] is None


def test_other_cards_cannot_rescue_failed_calibration_or_replace_independent_evidence():
    fixture, _ = inputs()
    locked = fixture.model_copy(update={"mode": "locked_qualification"})
    checks = {n: [row(f"study{n}")] for n in envelope.CARDS}
    checks[1] = [
        row(
            "study1",
            bounds=[
                {
                    "method": "clopper_pearson",
                    "n": 1200,
                    "mean": 0.0,
                    "upper": 1 - 0.01 ** (1 / 1200),
                    "delta": 0.01,
                }
            ],
        )
    ]
    checks[6] = [
        row(
            "panel",
            panel_mode="locked_qualification",
            panel_origin="human_expert_panel",
            independent_expert_validation=True,
            independent_biological_replication=True,
        )
    ]
    # Unit projection only; no locked release or panel is constructed by this test.
    assert (
        envelope._claim(locked, checks, "locked_completed", True)
        == "L3_scientifically_supported"
    )
    assert (
        envelope._claim(fixture, checks, "locked_completed", True) == "uncalibrated_L1"
    )
    assert envelope._claim(locked, checks, "completed", True) == "uncalibrated_L1"
    assert envelope._claim(locked, checks, None, True) == "none"
    assert (
        envelope._claim(locked, checks, "locked_completed", False) == "uncalibrated_L1"
    )
    for n in (2, 3, 4, 5, 6):
        failed = {**checks, n: [row(f"study{n}", "failed")]}
        assert (
            envelope._claim(locked, failed, "locked_completed", True)
            == "L2_statistically_calibrated"
        )
    for name in ("independent_expert_validation", "independent_biological_replication"):
        missing = deepcopy(checks)
        missing[6][0].metrics[name] = False
        assert (
            envelope._claim(locked, missing, "locked_completed", True)
            == "L2_statistically_calibrated"
        )
    missing = deepcopy(checks)
    missing[1][0].metrics["bounds"][0]["delta"] = 0.2
    assert (
        envelope._claim(locked, missing, "locked_completed", True) == "uncalibrated_L1"
    )
    missing[1] = [row("study1", "failed")]
    assert (
        envelope._claim(locked, missing, "locked_completed", True) == "uncalibrated_L1"
    )
    solo = locked.model_copy(
        update={
            "governance": locked.governance.model_copy(
                update={"tier": "solo", "requested_level": "L2"}
            )
        }
    )
    assert (
        envelope._claim(solo, checks, "locked_completed", True)
        == "L2_statistically_calibrated"
    )


def test_public_envelope_rejects_caller_scored_l3():
    policy, ledger = inputs()
    forged = {
        "policy_sha256": legacy.record_digest(policy.model_dump()),
        "ledger": ledger,
        "scorecards": [{"card": 6, "strata": [{"status": "passed"}]}],
        "claim": "L3_scientifically_supported",
    }
    with pytest.raises(ValueError, match="unbound campaign evidence"):
        envelope.build_envelope(
            policy,
            forged,
            expected_root=forged["policy_sha256"],
            expected_evidence_root=legacy.record_digest(forged),
        )


def test_protocol_directions_and_utility_floor_use_observed_assignments():
    policy, ledger = inputs()
    ledger["outcomes"][0]["useful"] = False
    result = build(policy, [], ledger)
    checks = result.protocol_gates
    first = checks["endpoints"][0]
    assert (first["arm"], first["observed"], first["status"]) == ("A0", 0, "failed")
    utility = next(r for r in checks["utility_floor"] if r["arm"] == "A0")
    assert utility["observed"] == 0.8 and utility["status"] == "failed"

    raw = policy.model_dump()
    raw["protocol"]["utility_floor"] = 0.8
    raw["protocol"]["gates"][0].update(direction="maximum", threshold=0.1)
    policy = AdmissionPolicy.model_validate(raw)
    ledger["protocol_sha256"] = legacy.record_digest(policy.protocol)
    result = build(policy, [], ledger)
    first, second = result.protocol_gates["endpoints"][:2]
    assert first["status"] == "passed" and second["status"] == "failed"
    assert result.protocol_gates["utility_floor"][0]["status"] == "passed"
    assert "Frozen protocol gates" in envelope.render_dossier(result)


def test_reporting_conditioned_risk_uses_actual_exposures_including_withdrawals():
    policy, _ = inputs()
    raw = policy.model_dump()
    ep = raw["protocol"]["endpoints"][0]
    ep.update(
        kind="fdp",
        denominator="independent_studies",
        reporting_scope="reporting_conditioned",
    )
    raw["controls"]["reporting_minimum"] = 2
    policy = AdmissionPolicy.model_validate(raw)
    ledger = make_fixture_ledger(policy)
    hypothesis = {
        "hypothesis_id": "g1",
        "family_id": "family",
        "contrast_id": "contrast",
        "population_id": "population",
        "reporting_scope": "reporting_conditioned",
        "exposed": True,
        "retained": False,
        "withdrawn": True,
        "false_discovery": True,
        "adjudication": identity("adjudicated"),
    }
    ledger["attempts"][0]["hypotheses"] = [hypothesis]
    result = build(policy, [], ledger)
    a0, b = result.protocol_gates["endpoints"][:2]
    assert a0["denominator"] == 1 and b["denominator"] == 0
    assert a0["reason"] == b["reason"] == "reporting_minimum_unmet"

    raw["controls"]["reporting_minimum"] = 1
    policy = AdmissionPolicy.model_validate(raw)
    result = build(policy, [], ledger)
    a0, b = result.protocol_gates["endpoints"][:2]
    assert a0["observed"] == 1 and b["observed"] is None
    ledger["attempts"][0]["exposures_known"] = False
    a0 = build(policy, [], ledger).protocol_gates["endpoints"][0]
    assert a0["denominator"] is None and a0["reason"] == "unknown_reporting_denominator"
