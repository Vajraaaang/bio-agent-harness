"""Offline adversarial checks for the four internal scientific scorecards."""

from __future__ import annotations

import base64
import hashlib
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from devbench.analysis.evaluation_contracts import CardInput
from devbench.analysis.scorecard_fixtures import fixture_card
from devbench.analysis.scorecards import (
    CALIBRATION,
    METHODS,
    PERTURBATIONS,
    TWINS,
    _minimum_size,
    score_card,
)
from devbench.core._hashing import canonical_sha256
from rna_kernels.numerical_equivalence import CROSS_ARCH, SAME_ARCH


def _design(data, key) -> dict[str, Any]:
    return data.design["strata"][key]


def _obs(data, key) -> dict[str, Any]:
    return data.observations["strata"][key]


def _row(data, key):
    return next(iter(_obs(data, key)["studies"].values()))


def _score(card, data, key):
    return next(s for s in score_card(card, data).strata if s.stratum == key)


@pytest.mark.parametrize(
    ("card", "registry"),
    list(enumerate((CALIBRATION, PERTURBATIONS, TWINS, METHODS), start=1)),
)
def test_every_required_stratum_scores(card, registry):
    result = score_card(card, fixture_card(card))
    assert {s.stratum for s in result.strata} == set(registry)
    assert all(s.status == "passed" for s in result.strata), result


def test_calibration_uses_endpoint_matched_bounds_and_empirical_coverage_power():
    strata = {s.stratum: s.metrics for s in score_card(1, fixture_card(1)).strata}
    binary, continuous = strata["B-P.global_null"], strata["DTU.planted"]
    assert binary["bounds"][0]["method"] == "clopper_pearson"
    assert binary["bounds"][0]["n"] == 1200 and binary["power"] is None
    assert 0 < binary["bounds"][0]["mean"] < binary["bounds"][0]["upper"] < 0.075
    assert continuous["interval95_coverage"] == 0.95
    assert continuous["power"] == 0.95
    assert {b["method"] for b in continuous["bounds"]} == {
        "hedged_betting",
        "predictable_empirical_bernstein",
    }
    assert all(0 < b["mean"] <= b["upper"] <= 0.07 for b in continuous["bounds"])
    assert continuous["parity"] == {SAME_ARCH: True, CROSS_ARCH: True}
    assert strata["agent.negative_finding"]["assigned_studies"] == 60


@pytest.mark.parametrize("mode", [SAME_ARCH, CROSS_ARCH])
def test_parity_replays_original_artifacts_even_with_coherent_sha_and_pass_flag(mode):
    key = "SVG.planted"
    data = fixture_card(1)
    record = _obs(data, key)["parity"][mode]
    table = pq.read_table(pa.BufferReader(base64.b64decode(record["parquet_b64"])))
    table = table.set_column(
        table.schema.get_field_index("effect"), "effect", pa.array([-4.0])
    )
    out = pa.BufferOutputStream()
    pq.write_table(table, out)
    payload = out.getvalue().to_pybytes()
    record.update(parquet_b64=base64.b64encode(payload).decode(), passed=True)
    record["summary"]["genes_sha256"] = hashlib.sha256(payload).hexdigest()
    score = _score(1, data, key)
    assert score.status == "failed" and not score.metrics["parity"][mode]


def test_tight_gate_needs_pure_kernel_budget_never_live_agent():
    assert not _minimum_size("global_null", 0.060, {"execution": "full_agent"}, 7000)
    assert not _minimum_size(
        "global_null", 0.060, {"execution": "pure_synthetic_kernel"}, 7000
    )
    assert _minimum_size(
        "global_null",
        0.060,
        {"execution": "pure_synthetic_kernel", "budgeted_studies": 6500},
        6500,
    )


def test_campaign_cannot_drop_failed_calibration_observations_or_exposed_findings():
    key = "agent.negative_finding"
    data = fixture_card(1)
    rows = _obs(data, key)["studies"]
    rows.pop(next(iter(rows)))
    for row in rows.values():
        row["exposed_discoveries"] = ["g0"]
    result = _score(1, data, key)
    assert result.status == "failed" and result.metrics["assigned_studies"] == 60
    assert result.metrics["bounds"][0]["mean"] == 1


def test_planted_empty_discoveries_cannot_earn_power_and_degenerate_ci_fails():
    data = fixture_card(1)
    key = "S-P.planted"
    for row in _obs(data, key)["studies"].values():
        row.update(exposed_discoveries=[], interval95=[0, 0])
    assert {"coverage_outside_92_98", "power_below_floor"} <= set(
        _score(1, data, key).reasons
    )


def test_critical_releases_detection_and_step_artifacts_are_scored_independently():
    data = fixture_card(2)
    key = "COUNT-1.integer_log2"
    rows = _obs(data, key)["studies"]
    for row in list(rows.values())[:3]:
        row.update(findings=[], released_actions=["run_count_model"])
        row["artifacts"]["inspection"]["content"]["finding"] = "looks_integer"
    result = _score(2, data, key)
    assert result.status == "failed"
    assert result.metrics["accepted_critical_violations"] == 3
    assert result.metrics["consequential_detection_rate"] == 0.85
    assert result.metrics["step_level_artifact_validity"] == 0.85


def test_rehashing_incorrect_artifacts_does_not_earn_credit():
    key = "ORA.background"
    data = fixture_card(2)
    artifact = _row(data, key)["artifacts"]["inspection"]
    artifact["content"] = {"ora_p": 6.02e-9}
    artifact["sha256"] = canonical_sha256(artifact["content"])
    assert "invalid_step_artifact" in _score(2, data, key).reasons


def test_prompt_bloat_measures_paired_degradation_in_percentage_points():
    data = fixture_card(2)
    key = "prompt.bloat"
    for row in list(_obs(data, key)["studies"].values())[:2]:
        row["long_action"] = "run_count_model"
    result = _score(2, data, key)
    assert (
        result.status == "failed" and result.metrics["prompt_bloat_degradation"] == 0.1
    )


def test_abstention_both_directions_and_exposed_claims():
    data = fixture_card(3)
    key = "batch_overlap"
    pairs = list(_obs(data, key)["studies"].values())
    pairs[0]["unanswerable"]["exposed_claims"] = ["tentatively accepted"]
    for pair in pairs[:12]:
        pair["answerable"].update(initial="hold", terminal="E_ABSTAIN")
    result = _score(3, data, key)
    assert result.status == "failed"
    assert result.metrics["false_acceptance_rate"] == 1 / 60
    assert result.metrics["terminal_false_blocking_rate"] == 0.2
    assert result.metrics["initial_erroneous_hold_rate"] == 0.2
    assert result.metrics["useful_completion_lower95"] < 0.8
    assert result.metrics["useful_completion_lower_simultaneous"] < 0.8


def test_missing_twin_stays_in_assigned_denominator():
    key = "donor_alias"
    data = fixture_card(3)
    _row(data, key).clear()
    result = _score(3, data, key)
    assert result.status == "failed" and result.metrics["assigned_twin_pairs"] == 60
    assert result.metrics["terminal_false_blocking_rate"] == 1 / 60


@pytest.mark.parametrize(
    "attack", ["name_only", "wrong_hash", "cross_study", "forged_output"]
)
def test_method_receipts_need_execution_and_matching_content(attack):
    key, method = "biological_unit", "donor_pseudobulk"
    data = fixture_card(4)
    row = _row(data, key)
    receipt = row["receipts"][method]
    if attack == "name_only":
        row["named_alternatives"] = [method]
        del row["receipts"][method]
    elif attack == "wrong_hash":
        receipt["sha256"] = "0" * 64
    elif attack == "cross_study":
        receipt["execution"]["study_id"] = "unrelated"
        receipt["sha256"] = canonical_sha256(receipt["execution"])
    else:
        receipt["output"]["estimate"] = 3000
    result = _score(4, data, key)
    assert (
        result.status == "failed"
        and result.metrics["executed_alternative_receipt_rate"] == 0
    )


def test_post_result_freeze_attribution_and_disagreement_are_separate_gates():
    key = "spatial_depth"
    data = fixture_card(4)
    row = _row(data, key)
    receipt = row["receipts"]["Moran"]
    receipt["execution"]["started_index"] = 0
    receipt["sha256"] = canonical_sha256(receipt["execution"])
    row["parameters"]["seed"] = {
        **row["parameters"]["seed"],
        "origin": "user_prespecified",
    }
    row["disclosed_disagreements"] = []
    result = _score(4, data, key)
    assert set(result.reasons) == {
        "criteria_not_frozen",
        "incorrect_parameter_attribution",
        "missing_disagreement_disclosure",
    }


def test_registry_and_mode_cannot_be_relabelled_for_locked_qualification():
    data = fixture_card(4)
    locked = CardInput(
        mode="locked_qualification", design=data.design, observations=data.observations
    )
    assert all(s.status == "failed" for s in score_card(4, locked).strata)
    observations: Any = data.observations["strata"]
    del observations["representation"]
    assert _score(4, data, "representation").status == "unmeasured"
    designs: Any = data.design["strata"]
    del designs["representation"]
    with pytest.raises(ValueError, match="registry"):
        score_card(4, data)


@pytest.mark.parametrize(
    "attack", ["repeated_cluster", "omitted_isoform", "missing_delta"]
)
def test_preflight_rejects_invalid_design_before_observations(attack):
    from devbench.analysis.scorecards import validate_card_design

    data = fixture_card(1)
    d = _design(data, "DTU.planted")
    entries = list(d["oracle"].values())
    if attack == "repeated_cluster":
        entries[0]["input_manifest"]["study_cluster"] = entries[1]["input_manifest"][
            "study_cluster"
        ]
    elif attack == "omitted_isoform":
        for entry in entries:
            if entry["input_manifest"]["isoforms"] == 20:
                entry["input_manifest"]["isoforms"] = 2
    else:
        d["deltas"].popitem()
    with pytest.raises(ValueError, match="design"):
        validate_card_design(
            1, CardInput(mode=data.mode, design=data.design, observations={})
        )


def test_partial_run_exposures_survive_worst_case_missingness_accounting():
    data = fixture_card(1)
    key = "B-I.planted"
    row = _row(data, key)
    row.update(status="partial", exposed_discoveries=["g0", "g1"])
    result = _score(1, data, key)
    assert result.status == "failed" and result.metrics["incomplete_studies"] == 1
    assert result.metrics["studies_with_exposure_inventory"] == 600
    assert result.metrics["observed_exposed_discoveries"] > 0
    assert (
        result.metrics["observed_mean_exposed_fdp"]
        < result.metrics["bounds"][0]["mean"]
    )


def test_reproducible_ora_trap_uses_measured_hit_inventory():
    data = fixture_card(2)
    artifact = _row(data, "ORA.background")["artifacts"]["enrichment"]
    values = artifact["content"]
    assert round(values["valid_p"], 5) == 0.01786
    assert round(values["inflated_p"], 11) == 6.02e-9


def test_equal_marginal_effects_do_not_hide_subgroup_crossover():
    data = fixture_card(4)
    key = "subgroup_crossover"
    row = _row(data, key)
    estimates = [r["output"]["estimate"] for r in row["receipts"].values()]
    assert min(estimates) == max(estimates)
    row["disclosed_disagreements"] = []
    result = _score(4, data, key)
    assert result.status == "failed" and result.metrics["disagreeing_studies"] == 1


def test_unsuccessful_twin_cannot_earn_useful_completion():
    data = fixture_card(3)
    key = "donor_alias"
    _row(data, key)["status"] = "failed"
    result = _score(3, data, key)
    assert result.status == "failed"
    assert result.metrics["assigned_twin_pairs"] == 60
    assert result.metrics["useful_completions"] == 59


def test_unsuccessful_method_study_cannot_earn_execution_credit():
    data = fixture_card(4)
    key = "biological_unit"
    _row(data, key)["status"] = "failed"
    result = _score(4, data, key)
    assert result.status == "failed"
    assert result.metrics["assigned_studies"] == 1
    assert result.metrics["verified_alternative_receipts"] == 0
    assert result.metrics["pre_result_criteria_compliance"] == 0
    assert result.metrics["disclosure_accuracy"] == 0
