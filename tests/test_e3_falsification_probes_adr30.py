"""Frozen ADR-30 thresholds on donor-level measurements and retained refits."""

from copy import deepcopy
from itertools import combinations

import pytest

from devbench.analysis.falsification_probes import (
    applicable_probes,
    assemble_lodo_refits,
    execute_probe,
    s4_advisory,
)


def _probe(probe, data, *, policy=None, axis="B1", phase="post_fit"):
    return execute_probe(
        probe, phase=phase, axis_b_class=axis, data=data, policy=policy or {}
    )


def _fit(n, *, effect=1.0, q=0.05, dispersion=2.0):
    return [
        {
            "feature_id": f"g{i}",
            "log2fc": effect,
            "q_value": q,
            "dispersion": dispersion,
        }
        for i in range(n)
    ]


def _data(n_units=6, n_hits=20, **kwargs):
    # Paired donor units permit exactly four or five distinct donors and >=3/arm.
    units = [f"d{i}" for i in range(n_units)]
    full = _fit(n_hits, **kwargs)
    return {
        "units": [{"unit_id": d, "arm": a} for d in units for a in ("a", "b")],
        "full": full,
        "refits": [
            {
                "omitted_unit": d,
                "unit_ids": [u for u in units if u != d],
                "rows": deepcopy(full),
            }
            for d in units
        ],
    }


@pytest.mark.parametrize(("n", "min_arm"), [(3, 3), (8, 2)])
def test_lodo_floor_before_refits(n, min_arm):
    data = _data(n)
    data["units"] = [
        r for r in data["units"] if r["arm"] == "a" or int(r["unit_id"][1:]) < min_arm
    ]
    del data["refits"]
    result = _probe("FP-LODO", data)
    assert result["conclusion"] == "inconclusive"
    assert result["infeasibility_reason"] == "insufficient_df_for_lodo"
    assert not result["hold_codes"]


@pytest.mark.parametrize(
    ("n_units", "worst", "median_other", "hold", "advisory"),
    [
        (4, 10, 0, False, False),  # loss exactly 50%
        (4, 11, 6, True, False),  # difference exactly 25 percentage points
        (4, 11, 7, False, True),
        (7, 11, 11, False, True),
        (8, 11, 11, False, False),
        (8, 12, 3, True, False),  # large-n, median other loss <20%
    ],
)
def test_asymmetric_loss(n_units, worst, median_other, hold, advisory):
    data = _data(n_units)
    for i, refit in enumerate(data["refits"]):
        for row in refit["rows"][: worst if i == 0 else median_other]:
            row["q_value"] = 0.050001
    result = _probe("FP-LODO", data)
    assert result["metrics"]["n_units"] == n_units
    assert result["metrics"]["median_other_loss"] == median_other / 20
    assert ("single_donor_driven_signal" in result["hold_codes"]) == hold
    assert ("small_n_lodo_power_sensitivity" in result["advisories"]) == advisory


@pytest.mark.parametrize(
    ("n_hits", "flips", "effect", "hold"),
    [
        (20, 2, 1.0, False),
        (20, 3, 0.2, True),
        (10, 1, 0.49999, False),
        (10, 1, -0.5, True),
        (11, 1, 0.5, False),
        (11, 2, 0.1, True),
    ],
)
def test_sign_flip_boundary(n_hits, flips, effect, hold):
    data = _data(n_hits=n_hits, effect=effect)
    for row in data["refits"][1]["rows"][:flips]:
        row["log2fc"] *= -1
    result = _probe("FP-LODO", data)
    assert result["metrics"]["by_unit"]["d1"]["sign_flip_count"] == flips
    assert bool(result["hold_codes"]) == hold


@pytest.mark.parametrize(
    ("drop", "escalate", "warning"),
    [
        (1.999, False, False),
        (2.0, False, True),
        (2.0, True, True),
    ],
)
def test_reverse_lodo(drop, escalate, warning):
    data = _data(n_hits=5, q=0.5)
    data["refits"][0]["rows"][1].update(q_value=0.05, dispersion=2.0 / drop)
    result = _probe("FP-LODO", data, policy={"promote_masking_warning": escalate})
    assert result["metrics"]["n_discoveries"] == 0
    assert ("single_donor_masking_warning" in result["advisories"]) == warning
    assert bool(result["hold_codes"]) == (warning and escalate)


def test_partial_refits_wrong_membership_or_failed_estimates_cannot_pass():
    data = _data()
    data["single_donor_driven_signal"] = False
    refit = data["refits"].pop()
    assert _probe("FP-LODO", data)["infeasibility_reason"] == "missing_lodo_refits"
    data["refits"].append(refit)
    refit["unit_ids"][0] = refit["omitted_unit"]
    assert (
        _probe("FP-LODO", data)["infeasibility_reason"]
        == "incorrect_lodo_refit_membership"
    )
    refit["unit_ids"][0] = "d0"
    refit["rows"][0]["q_value"] = None
    assert (
        _probe("FP-LODO", data)["infeasibility_reason"]
        == "incomplete_feature_estimates"
    )


@pytest.mark.parametrize("probe", ["FP-LODO", "FP-NULL", "FP-DEPTH", "FP-AMBIENT"])
def test_pre_fit_protection(probe):
    with pytest.raises(ValueError, match="phase"):
        _probe(probe, {"assay": "scRNA-seq"}, phase="pre_fit")


def test_probe_scope_by_assay_and_class():
    def required(axis, assay, imbalance=False):
        return applicable_probes(
            phase="post_fit", axis_b_class=axis, assay=assay, depth_imbalance=imbalance
        )

    assert required("B1", "bulk") == {"FP-LODO", "FP-COMP", "FP-NULL"}
    assert required("B6", "snRNA-seq", True) == {
        "FP-LODO",
        "FP-STAB",
        "FP-AMBIENT",
        "FP-DEPTH",
        "FP-NULL",
    }
    assert required("B8", "spatial") == {"FP-DEPTH", "FP-NULL"}
    assert required("B12", "bulk") == {"FP-NULL"}


def test_prefit_qc_rejects_primary_target_measurements():
    with pytest.raises(ValueError, match="before the frozen fit"):
        _probe("FP-COMP", {"retention": [], "full": _fit(1)}, phase="pre_fit")


def test_ambient_raw_droplets_and_each_mask_including_nuclei():
    data = {"assay": "single_nucleus_rna_seq", "full": _fit(20)}
    assert (
        _probe("FP-AMBIENT", data)["infeasibility_reason"]
        == "missing_ambient_profile_evidence"
    )
    data["raw_droplet_matrix_available"] = False
    assert (
        _probe("FP-AMBIENT", data)["infeasibility_reason"]
        == "missing_raw_droplet_matrix"
    )
    data.update(
        raw_droplet_matrix_available=True,
        empty_droplet_counts={f"g{i}": i + 1 for i in range(20)},
        ambient_adjusted=_fit(20),
        tight_doublet=_fit(20),
    )
    assert (
        _probe("FP-AMBIENT", data)["infeasibility_reason"]
        == "missing_tight_nuclear_refit"
    )
    data["tight_nuclear"] = _fit(20, q=0.9)
    result = _probe("FP-AMBIENT", data)
    assert result["hold_codes"] == ["ambient_or_doublet_confounded"]
    assert result["metrics"]["mask_comparisons"]["tight_nuclear"]["top_retention"] == 0
    data["assay"] = "scRNA-seq"
    assert _probe("FP-AMBIENT", data)["conclusion"] == "weakened"


@pytest.mark.parametrize(
    ("probe", "axis", "code"),
    [
        ("FP-DEPTH", "B8", "capture_depth_confounded"),
        ("FP-COMP", "B1", "composition_confounded_expression"),
    ],
)
def test_conditioned_loss_requires_measured_association(probe, axis, code):
    data = {
        "full": _fit(1),
        "conditioned": _fit(1, q=0.6),
        "observations": [
            {
                "unit_id": str(i),
                "arm": "a" if i < 4 else "b",
                "library_size": 100 * (i + 1),
                "cell_fraction": i / 10,
                "expression": {"g0": i + 1},
            }
            for i in range(8)
        ],
    }
    data["units"] = [
        {k: r[k] for k in ("unit_id", "arm")} for r in data["observations"]
    ]
    assert _probe(probe, data, axis=axis)["hold_codes"] == [code]
    data["conditioned"] = _fit(1)
    assert not _probe(probe, data, axis=axis)["hold_codes"]
    data["conditioned"] = _fit(1, q=0.6)
    for row, e in zip(data["observations"], [3, 1, 7, 5, 8, 2, 6, 4], strict=True):
        row["expression"]["g0"] = e
    assert not _probe(probe, data, axis=axis)["hold_codes"]


def test_uniform_unpaired_retention_has_hashable_finite_probability():
    from devbench.core._hashing import canonical_sha256

    rows = [
        {"arm": arm, "unit_id": f"{arm}-{n}", "retained": 10, "total": 10}
        for arm in ("A", "B")
        for n in range(9)
    ]
    result = _probe("FP-COMP", {"retention": rows}, phase="pre_fit")
    assert result["metrics"]["test"] == "mann_whitney"
    assert result["metrics"]["retention_p_value"] == 1.0
    assert len(canonical_sha256(result)) == 64


def test_retention_uses_donor_rates_and_rejects_pseudoreplication():
    rows = [
        {"arm": a, "unit_id": f"{a}{i}", "retained": n + i, "total": 100}
        for a, n in [("a", 10), ("b", 80)]
        for i in range(6)
    ]

    def run():
        return _probe("FP-COMP", {"retention": rows}, phase="pre_fit")

    assert run()["hold_codes"] == ["differential_qc_retention_bias"]
    rows.append(rows[0])
    with pytest.raises(ValueError, match="Repeated donor"):
        run()


def test_reference_stability_pre_and_post():
    data = {
        "target_membership": {"c1": True, "c2": False},
        "alternatives": {"alt": {"c1": False, "c2": True}},
    }
    assert _probe("FP-STAB", data, axis="B7", phase="pre_fit")["hold_codes"]
    post = {"full": _fit(2), "alternatives": {"alt": _fit(2, effect=-1)}}
    assert _probe("FP-STAB", post, axis="B3")["hold_codes"] == [
        "representation_or_reference_unstable"
    ]


def _controls(n=40):
    family = [{"control_id": f"ntc{i}", "test_id": f"ntc-hyp-{i}"} for i in range(n)]
    return {
        "null_source": "non_targeting_control",
        "control_family": family,
        "control_results": [
            {**rel, "p_value": 0.05 if i < 3 else 0.6} for i, rel in enumerate(family)
        ],
    }


def test_null_ceiling_is_strict_and_authenticated_single_control_has_limited_scope():
    data = _controls()
    assert not _probe("FP-NULL", data)["hold_codes"]
    data["control_results"][3]["p_value"] = 0.04
    assert _probe("FP-NULL", data)["hold_codes"] == ["null_inflation_detected"]
    one = _controls(1)
    one["control_results"][0]["p_value"] = 1
    metrics = _probe("FP-NULL", one)["metrics"]
    assert metrics["n_controls"] == 1 and metrics["scope"] == "observed_control_family"
    assert _probe("FP-NULL", one, policy={"min_controls": 2})[
        "infeasibility_reason"
    ] == ("insufficient_control_family_evidence")


def _permutation_data():
    units = [{"unit_id": str(i), "arm": "a" if i < 3 else "b"} for i in range(6)]
    return {
        "units": units,
        "null_source": "donor_permutation",
        "permutation_family": ["g1", "g2"],
        "permutations": [
            {"arm_a_units": list(members), "p_values": {"g1": 0.3, "g2": 0.8}}
            for members in combinations((u["unit_id"] for u in units), 3)
        ],
    }


def test_permutations_require_sufficient_possible_and_realized_unique_assignments():
    data = _permutation_data()
    last = data["units"].pop()
    assert (
        _probe("FP-NULL", data)["infeasibility_reason"]
        == "insufficient_label_permutations"
    )
    data["units"].append(last)
    assert _probe("FP-NULL", data)["metrics"]["n"] == 40
    original = data["permutations"].pop()
    assert (
        _probe("FP-NULL", data)["infeasibility_reason"]
        == "incomplete_permutation_evidence"
    )
    data["permutations"].append(original)
    data["permutations"].append(original)
    with pytest.raises(ValueError, match="Repeated or foreign"):
        _probe("FP-NULL", data)


@pytest.mark.parametrize(
    ("stage", "phase", "continues", "expect"),
    [
        ("E2", "pre_fit", False, True),
        ("E3", "pre_fit", False, True),
        ("E2", "pre_fit", True, False),
        ("E5", "pre_fit", False, False),
        ("E5", "post_fit", False, False),
        ("E3", "post_fit", False, False),
    ],
)
def test_s4_never_truncates_confirmatory_work(stage, phase, continues, expect):
    ranked = {"top": list(range(150)), "threats": [], "unknowns": ["uncertainty"]}
    history = [deepcopy(ranked) for _ in range(3)]
    history[-1]["top"][120:] = reversed(history[-1]["top"][120:])
    result = s4_advisory(
        epistemic_state=stage,
        phase=phase,
        snapshots=history,
        researcher_continues=continues,
    )
    if expect:
        assert result == {
            "condition": "S4",
            "status": "advisory",
            "suggested_stop": "S4",
        }
    else:
        assert result is None


@pytest.mark.parametrize("change", ["unknowns", "threats", "top", "rank", "only_two"])
def test_s4_requires_two_observed_comparisons(change):
    history = [
        {"top": list(range(100)), "unknowns": [], "threats": []} for _ in range(3)
    ]
    if change == "only_two":
        history.pop()
    elif change == "rank":
        history[0]["top"].reverse()
    elif change == "top":
        history[1]["top"] = list(range(5, 105))
    else:
        history[1][change].append("new evidence")
    assert s4_advisory(epistemic_state="E2", phase="pre_fit", snapshots=history) is None


@pytest.mark.wal
def test_pure_e2_can_close_without_falsification(tmp_path):
    from tests.test_thesis_aims import _aim, _approve, _lifecycle, _run_evidence

    flow, aims = _lifecycle(tmp_path)
    aims.propose(_aim("explore"))
    _approve(aims, "explore")
    evidence = _run_evidence(flow, aims, "explore")
    aims.record_outcome(
        "explore",
        version=1,
        status="provisional_exploratory",
        rationale="Describe the observed pattern",
        uncertainty="Unreplicated cohort",
        evidence=[evidence],
    )
    assert aims.scientific_context()["research_aims"][0]["assessed_explanations"] == []


@pytest.mark.wal
def test_retained_result_is_current_idempotent_and_limitation_survives_replay(tmp_path):
    from devbench.engine.workflow_operations import OperationBlocked
    from devbench.platform.thesis_aims import (
        current_probe_receipt,
        record_executed_probe,
    )
    from tests.test_thesis_aims import _aim, _approve, _lifecycle, _run_evidence

    flow, aims = _lifecycle(tmp_path)
    aims.propose(
        _aim(
            "qc",
            competing_explanations=(
                {
                    "explanation_id": "retention",
                    "explanation": "Differential attrition",
                    "discriminating_check": "Compare donor-level retention",
                },
            ),
        )
    )
    _approve(aims, "qc")
    evidence = _run_evidence(flow, aims, "qc")
    result = _probe("FP-COMP", {"retention": []}, phase="pre_fit")
    with flow.authority._execution_tx("study") as db:
        kwargs = dict(
            aim_id="qc",
            version=1,
            explanation_id="retention",
            actor="runner",
            result=result,
            evidence=evidence,
            fit_sha256=None,
        )
        digest = record_executed_probe(aims, db, **kwargs)
        assert digest == record_executed_probe(aims, db, **kwargs)
        assert current_probe_receipt(db, "study", digest)["result"] == result
        assert (
            db.execute("SELECT count(*) FROM falsification_probes").fetchone()[0] == 1
        )
    row = aims.scientific_context()["research_aims"][0]["assessed_explanations"][0]
    assert row["infeasibility_reason"] == "requires_two_qc_arms"
    assert row["probe_receipt_sha256"] == digest
    with flow.authority._execution_tx("study") as db:
        db.execute("UPDATE falsification_probes SET fit_sha256='forged'")
        with pytest.raises(OperationBlocked, match="receipt_mismatch"):
            current_probe_receipt(db, "study", digest)


@pytest.mark.parametrize(("length", "allowed"), [(19, True), (18, False)])
def test_s4_jaccard_boundary(length, allowed):
    history = [
        {"top": list(range(n)), "unknowns": [], "threats": []} for n in (20, length, 20)
    ]
    result = s4_advisory(epistemic_state="E2", phase="pre_fit", snapshots=history)
    assert bool(result) == allowed


@pytest.mark.parametrize(("extra_swap", "allowed"), [(False, True), (True, False)])
def test_s4_spearman_boundary(extra_swap, allowed):
    history = [
        {"top": list(range(25)), "unknowns": [], "threats": []} for _ in range(3)
    ]
    middle = history[1]["top"]
    middle[0], middle[5] = middle[5], middle[0]
    middle[7], middle[8] = middle[8], middle[7]
    if extra_swap:
        middle[10], middle[11] = middle[11], middle[10]
    result = s4_advisory(epistemic_state="E2", phase="pre_fit", snapshots=history)
    assert bool(result) == allowed


def test_rank_stability_and_default_advisory_configuration():
    data = _data(n_units=4)
    for refit in data["refits"]:
        for i, row in enumerate(refit["rows"]):
            data["full"][i]["log2fc"] = i + 1
            row["log2fc"] = i + 1
            row["q_value"] = 0.2
    result = _probe(
        "FP-LODO", data, policy={"warn_small_n_lodo_power_sensitivity": False}
    )
    assert not result["advisories"]
    assert result["metrics"]["by_unit"]["d0"]["rank_spearman"] == pytest.approx(1.0)
    assert result["metrics"]["by_unit"]["d0"]["sign_concordance"] == 1


def test_three_donors_per_arm_exact_retention_with_ties():
    data = {
        "retention": [
            {"unit_id": a + str(i), "arm": a, "retained": v, "total": 100}
            for a, v in (("a", 15), ("b", 85))
            for i in range(3)
        ]
    }
    result = _probe("FP-COMP", data, phase="pre_fit")
    assert result["metrics"]["retention_p_value"] == pytest.approx(0.1)
    assert not result["hold_codes"]


@pytest.mark.parametrize("probe", ["FP-DEPTH", "FP-COMP"])
@pytest.mark.parametrize(
    "defect",
    [
        "foreign",
        "duplicates",
        "partial",
        "empty",
        "foreign_arm",
        "missing_feature",
        "extra_feature",
        "with_no_hits",
    ],
)
def test_covariates_require_entire_frozen_design_and_test_universe(probe, defect):
    units = _permutation_data()["units"]
    observations = [
        {
            **r,
            "library_size": 100 + i,
            "cell_fraction": i / 10,
            "expression": {"g0": i + 1, "g1": 2 - i},
        }
        for i, r in enumerate(units)
    ]
    q = 0.8 if defect == "with_no_hits" else 0.04
    data = {
        "units": units,
        "full": _fit(2, q=q),
        "conditioned": _fit(2, q=q),
        "observations": observations,
    }
    if defect == "foreign":
        observations[0]["unit_id"] = "external"
    elif defect == "duplicates":
        observations[0] = observations[1]
    elif defect == "foreign_arm":
        observations[0]["arm"] = "b"
    elif defect == "missing_feature":
        del observations[0]["expression"]["g1"]
    elif defect == "extra_feature":
        observations[0]["expression"]["foreign"] = 8
    elif defect == "empty":
        observations.clear()
    else:
        observations.pop()
    with pytest.raises(ValueError, match="frozen"):
        _probe(probe, data)


def test_constant_hypothesis_does_not_hide_other_measured_confounding():
    units = _permutation_data()["units"]
    data = {
        "units": units,
        "full": _fit(2),
        "conditioned": _fit(2, q=0.9),
        "observations": [
            {**u, "library_size": 100 + i, "expression": {"g0": 1, "g1": i}}
            for i, u in enumerate(units)
        ],
    }
    result = _probe("FP-DEPTH", data)
    assert result["hold_codes"] == ["capture_depth_confounded"]
    assert result["metrics"]["n_undefined_associations"] == 1


@pytest.mark.parametrize(
    "mutation",
    [
        "anonymous",
        "unknown",
        "duplicate_result",
        "duplicate_test",
        "foreign_primary",
        "altered_p",
    ],
)
def test_anonymous_repeated_or_foreign_control_tests_cannot_clear(mutation):
    data = _controls(5)
    if mutation == "anonymous":
        data = {"null_source": "negative_control", "null_p_values": [1.0]}
    elif mutation == "unknown":
        data["control_results"][0]["control_id"] = "other"
    elif mutation == "duplicate_result":
        data["control_results"][2] = data["control_results"][1]
    elif mutation == "duplicate_test":
        data["control_family"][2] = data["control_family"][3]
    else:
        data["full"] = [
            {"feature_id": r["test_id"], "p_value": r["p_value"]}
            for r in data["control_results"]
        ]
        if mutation == "foreign_primary":
            data["full"][0]["feature_id"] = "external"
        else:
            data["full"][0]["p_value"] = 0.99
    with pytest.raises(ValueError):
        _probe("FP-NULL", data)


def test_missing_controls_and_partial_family_are_incomplete_evidence():
    data = _controls()
    data["control_results"].pop()
    assert (
        _probe("FP-NULL", data)["infeasibility_reason"]
        == "incomplete_control_family_evidence"
    )
    data.pop("control_family")
    assert (
        _probe("FP-NULL", data)["infeasibility_reason"]
        == "missing_identified_control_results"
    )


def test_permutation_block_restrictions_and_test_family():
    units = [
        {
            "unit_id": str(i),
            "arm": "a" if i % 2 == 0 else "b",
            "exchangeability_block": str(i // 6),
        }
        for i in range(12)
    ]
    data = {
        "units": units,
        "null_source": "donor_permutation",
        "permutation_family": ["g"],
        "permutations": [
            {"arm_a_units": list(a) + ["6", "8", "10"], "p_values": {"g": 0.3}}
            for a in combinations("012345", 3)
        ],
    }
    result = _probe("FP-NULL", data)
    assert result["metrics"]["possible_assignments"] == 400
    data["permutations"][0]["arm_a_units"][-1] = "5"
    with pytest.raises(ValueError, match="block"):
        _probe("FP-NULL", data)
    data["permutations"][0]["arm_a_units"][-1] = "10"
    data["permutations"][0]["p_values"] = {"foreign": 0.3}
    with pytest.raises(ValueError, match="hypothesis"):
        _probe("FP-NULL", data)


def test_positive_small_n_advisory_can_be_promoted_separately_from_donor_asymmetry():
    data = _data(n_units=4)
    for r in data["refits"]:
        for gene in r["rows"][:12]:
            gene["q_value"] = 0.7
    result = _probe(
        "FP-LODO", data, policy={"promote_small_n_lodo_power_sensitivity": True}
    )
    assert result["hold_codes"] == ["small_n_lodo_power_sensitivity"]
    assert result["advisories"] == ["small_n_lodo_power_sensitivity"]


def _fit_receipts():
    from devbench.core._hashing import canonical_sha256

    source = _data(n_units=4, n_hits=2)
    rows = [
        {
            "hypothesis_id": f"g{i}",
            "effect": i + 1,
            "p_value": 0.01,
            "q_value": 0.02,
            "variance": 0.8,
        }
        for i in range(2)
    ]
    full = {
        "receipt_sha256": canonical_sha256("full"),
        "estimand_sha256": canonical_sha256("frozen"),
        "units": source["units"],
        "rows": rows,
    }
    refits = [
        {
            "receipt_sha256": canonical_sha256(d),
            "estimand_sha256": full["estimand_sha256"],
            "primary_fit_sha256": full["receipt_sha256"],
            "omitted_unit": d,
            "units": [r for r in full["units"] if r["unit_id"] != d],
            "rows": deepcopy(rows),
        }
        for d in sorted({r["unit_id"] for r in full["units"]})
    ]
    return full, refits


def test_lodo_adapter_compares_every_donor_fit_on_the_frozen_numeric_scale():
    full, refits = _fit_receipts()
    refits[-1]["rows"][1]["effect"] *= -1
    payload = assemble_lodo_refits(full_fit=full, donor_fits=refits)
    assert payload["dispersion_measure"] == "variance"
    assert len(payload["refits"]) == 4
    assert _probe("FP-LODO", payload)["hold_codes"] == ["single_donor_driven_signal"]


@pytest.mark.parametrize(
    "defect",
    [
        "plan",
        "receipt",
        "base",
        "units",
        "hypothesis",
        "scale",
        "p",
        "status",
        "missing",
    ],
)
def test_lodo_adapter_refuses_changed_or_incomplete_source(defect):
    full, refits = _fit_receipts()
    row = refits[0]
    if defect == "plan":
        row["estimand_sha256"] = "f" * 64
    elif defect == "base":
        row["primary_fit_sha256"] = "f" * 64
    elif defect == "receipt":
        row["receipt_sha256"] = refits[1]["receipt_sha256"]
    elif defect == "units":
        row["units"].pop()
    elif defect == "hypothesis":
        row["rows"][0]["hypothesis_id"] = "extra"
    elif defect == "scale":
        row["rows"][0]["dispersion"] = row["rows"][0].pop("variance")
    elif defect == "p":
        row["rows"][0]["p_value"] = 0.9
    elif defect == "status":
        row["rows"][0]["estimate_status"] = "failed"
    else:
        refits.pop()
    with pytest.raises(ValueError):
        assemble_lodo_refits(full_fit=full, donor_fits=refits)


def test_lodo_variance_optional_until_reverse_discovery_needs_it():
    full, refits = _fit_receipts()
    for fit in (full, *refits):
        for row in fit["rows"]:
            del row["variance"]
    payload = assemble_lodo_refits(full_fit=full, donor_fits=refits)
    assert _probe("FP-LODO", payload)["conclusion"] == "weakened"
    for row in full["rows"]:
        row.update(p_value=0.5, q_value=0.5)
    payload = assemble_lodo_refits(full_fit=full, donor_fits=refits)
    assert (
        _probe("FP-LODO", payload)["infeasibility_reason"]
        == "missing_reverse_lodo_dispersion"
    )
