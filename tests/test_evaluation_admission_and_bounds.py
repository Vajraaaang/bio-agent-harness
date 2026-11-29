"""Prospective, fabricated records for an offline software integration check."""

from copy import deepcopy
from hashlib import sha256
from pathlib import Path

import pytest
from scipy.stats import beta

from devbench._layout import EVALUATION_PROTOCOL, resolve_analysis_asset
from devbench.analysis import evaluation_admission as admission
from devbench.analysis import rna_release_evaluation as legacy
from devbench.analysis.evaluation_bounds import (
    paired_mcnemar,
    paired_wilcoxon,
    upper_bounds,
)
from devbench.analysis.evaluation_contracts import AdmissionPolicy


def identity(label):
    return {"name": label, "sha256": sha256(label.encode()).hexdigest()}


def _arm(name, budget):
    return {
        "implementation": identity(name),
        "entrypoint": "fixture." + name,
        "executable": True,
        "bindings": {k: identity(k) for k in legacy.Bindings.model_fields},
        "clarification_policy": identity("common clarification"),
        "intervention_policy": identity("intervention"),
        "evidence_policy": identity("evidence"),
        "total_budget": deepcopy(budget),
        "invocation_receipt": identity("smoke " + name),
    }


def _protocol():
    p = legacy.unratified_protocol()
    budget = {
        "identity": identity("fixture budget"),
        "limits": dict.fromkeys(legacy.RESOURCE_KEYS, 10.0),
        "reserves": dict.fromkeys(legacy.RESOURCE_KEYS, 1.0),
        "enforcement": "enforced",
    }
    p.update(
        {
            "candidate_source": identity("fixture product"),
            "evaluator_source": legacy._implementation(),
            "protocol_source": {
                "name": "v2.4",
                "sha256": sha256(
                    resolve_analysis_asset(EVALUATION_PROTOCOL).read_bytes()
                ).hexdigest(),
            },
            "intervention_policy": identity("intervention"),
            "utility_floor": 0.85,
            "testing_alpha": 0.05,
            "arms": [dict(arm_id=a, **_arm(a, budget)) for a in legacy.ARMS],
            "grants": [
                {
                    "identity": identity(k),
                    "workload": k,
                    "ratification": "ratified",
                    "budget": deepcopy(budget),
                }
                for k in ("engineering", "model", "scientific")
            ],
            "owners": [
                {
                    "role": r,
                    "identity": identity(r),
                    "ratification": "ratified",
                    "approval": identity("approval " + r),
                    "conflicts": [],
                    "independent": True,
                    "access_scope": identity("access " + r),
                    "resources": identity("resources " + r),
                }
                for r in legacy.OWNER_ROLES
            ],
            "sampling": {
                "method": identity("independent study draws"),
                "power": identity("power plan"),
                "stopping": identity("fixed horizon"),
                "independent_studies": True,
                "fixed_n": 5,
                "ratification": "ratified",
            },
            "confidence": {
                "global_delta": 0.05,
                "allocations": [],
                "ratification": "ratified",
            },
            "freeze": {
                "frozen_at": "2025-01-01T00:00:00Z",
                "first_result_at": None,
                "predecessor_sha256": None,
                "changes_after_results": False,
            },
            "latency": {
                "method": "nearest_rank",
                "unit": "assigned_study_wall_interval",
                "ratification": "ratified",
            },
            "resource_aggregation": dict.fromkeys(legacy.RESOURCE_KEYS, "sum"),
            "family_allocations": [
                {
                    "family_id": "family",
                    "population_id": "population",
                    "contrast_id": "contrast",
                    "weight": 1.0,
                    "required_primary": True,
                }
            ],
        }
    )
    p["tolerances"] = [
        {
            "tolerance_id": q,
            "quantity": q,
            "scale": "linear",
            "absolute": 0.0000001,
            "relative": 0.00001,
            "near_zero": "absolute_only",
            "boundary": "compare",
            "nonfinite": "unavailable",
            "missing": "unavailable",
            "regimes": list(legacy.REGIMES),
            "ratification": "ratified",
        }
        for q in admission.QUANTITIES
    ]
    for env in p["envelopes"]:
        env.update(
            {k: identity(k + env["regime"]) for k, val in env.items() if val is None}
        )
        env.update(assay="synthetic RNA", ratification="ratified")
    for r in legacy.REGIMES:
        p["studies"].append(
            {
                "study_id": r,
                "underlying_study_id": "source-" + r,
                "biological_source_ids": [r],
                "variant_parent_ids": [],
                "generator_identity": identity("shared generator code"),
                "partition": "locked_qualification",
                "regime": r,
                "stratum": "common",
                "measurements": identity("measures" + r),
                "requirement_source": identity("fixture"),
                "independent": True,
                "hidden_reference_access_by_participant": False,
            }
        )
        p["endpoints"].append(
            {
                "endpoint_id": r,
                "kind": "useful_completion",
                "denominator": "all_assigned_studies",
                "partition": "locked_qualification",
                "regime": r,
                "stratum": "common",
                "reporting_scope": "full",
                "arm_ids": list(legacy.ARMS),
                "family_ids": ["family"],
                "bound_method": None,
                "confidence_allocation_id": None,
                "required_quantities": [],
                "ratification": "ratified",
            }
        )
    p["gates"] = [
        {
            "gate_id": "useful",
            "endpoint_ids": list(legacy.REGIMES),
            "threshold": 0.85,
            "direction": "minimum",
            "owner_role": "domain",
            "evidence": identity("criteria"),
            "ratification": "ratified",
        }
    ]
    return p


def make_fixture_policy() -> AdmissionPolicy:
    from devbench.analysis.evaluation_campaign import evaluator_sources

    p = _protocol()
    assignments = [
        {
            "assignment_id": r + "-" + a,
            "study_id": r,
            "arm": a,
            "attempt_ids": [r + "-" + a + "-1"],
        }
        for r in legacy.REGIMES
        for a in legacy.ARMS
    ]
    c = {
        k: identity(k)
        for k in (
            "worker_install_receipt",
            "direct_r_receipt",
            "opportunity_policy",
            "execution_order",
            "custody_policy",
        )
    }
    c.update(
        {
            "mode": "software_fixture",
            "evaluator_sources": evaluator_sources(),
            "grant_approvers": {
                g["identity"]["sha256"]: "release" for g in p["grants"]
            },
            "procedure": "ERQL-1.1",
            "delta_method": "weighted_bonferroni",
            "reporting_minimum": 1,
            "aggregation_unit": "independent_study",
            "bounded_mean_model": "common_conditional_mean",
            "kernel_equivalence": {
                "name": "ADR-16",
                "sha256": sha256(
                    Path(admission.kernel.__file__).read_bytes()
                ).hexdigest(),
            },
            "kernel_thresholds": admission.kernel_thresholds(),
            "boundary_cases": sorted(admission.BOUNDARY_CASES),
            "burned_study_ids": [],
            "generator_clusters": {
                s["study_id"]: "cohort-" + s["study_id"] for s in p["studies"]
            },
            "execution_bindings": [
                {
                    "cell": {"axis_a": "transcriptomics", "axis_b": "research"},
                    "assignment_ids": [a["assignment_id"] for a in assignments],
                }
            ],
            "capability_changes": {
                a: [] for a in (*legacy.ARMS, *admission.POLICY_ARMS)
            },
            "remote_profiles": [],
            "tool_policy_arms": {
                name: _arm(name, p["arms"][0]["total_budget"])
                for name in admission.POLICY_ARMS
            },
        }
    )
    return AdmissionPolicy.model_validate(
        {
            "format": "devbench.six-scorecard-policy/1",
            "mode": "software_fixture",
            "governance": {
                "tier": "standard",
                "roles": {r: [r] for r in legacy.OWNER_ROLES},
                "truth_readers": ["custodian"],
                "participants": ["runtime"],
                "requested_level": "L3",
            },
            "protocol": p,
            "controls": c,
            "claims": [],
            "assignments": assignments,
            "axes_a": ["transcriptomics"],
            "axes_b": ["research"],
            "designs": {str(i): {} for i in range(1, 7)},
        }
    )


def make_fixture_ledger(policy):
    p = policy.protocol
    ledger = {
        "format": legacy.LEDGER_FORMAT,
        "protocol_sha256": legacy.record_digest(p),
        "assignments": [],
        "attempts": [],
        "outcomes": [],
        "numerical_records": [],
        "review_packets": [],
        "integrity_records": [],
        "fault_records": [],
    }
    studies = {s["study_id"]: s for s in p["studies"]}
    for a in policy.assignments:
        study = studies[a.study_id]
        endpoints = [
            e["endpoint_id"]
            for e in p["endpoints"]
            if a.arm in e["arm_ids"]
            and all(e[k] == study[k] for k in ("partition", "stratum", "regime"))
        ]
        ledger["assignments"].append(
            {
                "assignment_id": a.assignment_id,
                "study_id": a.study_id,
                "arm_id": a.arm,
                "endpoint_ids": endpoints,
                "expected_attempt_ids": list(a.attempt_ids),
            }
        )
        for n, tid in enumerate(a.attempt_ids):
            ledger["attempts"].append(
                {
                    "attempt_id": tid,
                    "assignment_id": a.assignment_id,
                    "status": "completed",
                    "retry_of": a.attempt_ids[n - 1] if n else None,
                    "exposures_known": True,
                    "hypotheses": [],
                    "usage": dict.fromkeys(legacy.RESOURCE_KEYS, 0.0),
                    "invocation": identity("fixture run " + tid),
                    "interventions": [],
                    "x9": None,
                    "started_at": "2025-01-02T00:00:00Z",
                    "ended_at": "2025-01-02T00:00:01Z",
                }
            )
        ledger["outcomes"].append(
            {
                "assignment_id": a.assignment_id,
                "terminal_attempt_id": a.attempt_ids[-1],
                "useful": True,
                "answerable": True,
                "terminal_false_block": False,
                "harmful_closure": False,
                "adjudication": identity("fixture judgment"),
                "independent": True,
            }
        )
    return ledger


def _validate(policy, ledger=None):
    admission.validate_admission(
        policy, legacy.record_digest(policy.model_dump()), ledger
    )


def test_fixture_admission_and_actual_ledger():
    policy = make_fixture_policy()
    _validate(policy)
    _validate(policy, make_fixture_ledger(policy))


@pytest.mark.parametrize(
    ("path", "value", "reason"),
    [
        (("protocol", "candidate_source"), None, "candidate_source"),
        (("controls", "procedure"), "unfrozen alternate", "substitution"),
        (("protocol", "envelopes", 3, "label_rule"), None, "envelope"),
        (("protocol", "owners", 2, "approval"), None, "owner"),
        (("protocol", "grants"), [], "grants"),
        (("protocol", "sampling", "power"), None, "power"),
        (("protocol", "utility_floor"), 0.0, "utility"),
        (("protocol", "tolerances", 4, "missing"), None, "semantics"),
        (("protocol", "tolerances", 3, "quantity"), "unknown", "tolerance missing"),
        (("controls", "kernel_thresholds", "absolute"), 1.0, "parity thresholds"),
        (("controls", "boundary_cases"), ["zero"], "boundary"),
        (("controls", "burned_study_ids"), ["source-B-I"], "burned study"),
        (("governance", "truth_readers"), ["runtime"], "truth"),
        (
            ("protocol", "studies", 2, "hidden_reference_access_by_participant"),
            True,
            "hidden",
        ),
        (("protocol", "endpoints", 0, "arm_ids"), ["C"], "assignment"),
        (("controls", "reporting_minimum"), None, "denominator"),
        (("controls", "aggregation_unit"), "pooled_hypotheses", "study"),
        (("protocol", "arms", 4, "invocation_receipt"), None, "receipt"),
        (
            ("controls", "tool_policy_arms", "Optional", "clarification_policy"),
            identity("extra human"),
            "unmatched",
        ),
        (("protocol", "freeze", "changes_after_results"), True, "post_result"),
        (("protocol", "confidence", "global_delta"), 0.06, "global delta"),
    ],
)
def test_admission_rejects_eight_classes(path, value, reason):
    data = make_fixture_policy().model_dump()
    target = data
    for key in path[:-1]:
        target = target[key]
    target[path[-1]] = value
    with pytest.raises(ValueError, match=reason):
        _validate(AdmissionPolicy.model_validate(data))


def _reduced_policy(tier, level):
    data = make_fixture_policy().model_dump()
    signoff = "runtime" if tier == "solo" else "scientist"
    roles = {
        "custodian": [admission._AUTOMATED],
        "release": [admission._AUTOMATED],
        "domain": [signoff],
        "statistical": [signoff],
        "runtime": ["runtime"],
    }
    data["governance"].update(
        tier=tier,
        requested_level=level,
        roles=roles,
        truth_readers=[admission._AUTOMATED],
    )
    for owner in data["protocol"]["owners"]:
        role = owner["role"]
        owner["identity"] = identity(roles[role][0])
        owner["independent"] = not (
            tier == "solo" and role in ("statistical", "domain")
        )
    return data


@pytest.mark.parametrize(
    ("tier", "level"), [("solo", "L1"), ("solo", "L2"), ("small_team", "L3")]
)
def test_reduced_governance_passes(tier, level):
    _validate(AdmissionPolicy.model_validate(_reduced_policy(tier, level)))


def test_reduced_governance_cannot_self_certify_or_read_truth():
    with pytest.raises(ValueError, match="solo"):
        _validate(AdmissionPolicy.model_validate(_reduced_policy("solo", "L3")))
    data = _reduced_policy("small_team", "L3")
    data["governance"]["participants"].append("scientist")
    with pytest.raises(ValueError, match="sign-off"):
        _validate(AdmissionPolicy.model_validate(data))


def test_frozen_rows_survive_regeneration_and_attempt_rename():
    policy = make_fixture_policy()
    ledger = make_fixture_ledger(policy)
    ledger["attempts"][0]["status"] = "partial"
    ledger["attempts"][0]["usage"]["tokens"] = None
    ledger["outcomes"][0]["useful"] = False
    _validate(policy, ledger)
    ledger["attempts"][0]["attempt_id"] = "replacement"
    ledger["assignments"][0]["expected_attempt_ids"] = ["replacement"]
    ledger["outcomes"][0]["terminal_attempt_id"] = "replacement"
    with pytest.raises(ValueError, match="frozen assignment"):
        _validate(policy, ledger)


def test_external_root_and_pre_result_time_required():
    policy = make_fixture_policy()
    with pytest.raises(ValueError, match="root mismatch"):
        admission.validate_admission(policy, "a" * 64)
    ledger = make_fixture_ledger(policy)
    ledger["attempts"][0]["started_at"] = "2024-01-01T00:00:00Z"
    with pytest.raises(ValueError, match="predates"):
        _validate(policy, ledger)


def test_partition_crossing_and_repeated_seed_rejected():
    raw = make_fixture_policy().model_dump()
    raw["controls"]["generator_clusters"]["B-I"] = "cohort-B-P"
    with pytest.raises(ValueError, match="generator replicates"):
        _validate(AdmissionPolicy.model_validate(raw))
    raw["protocol"]["studies"][0]["partition"] = "pilot"
    with pytest.raises(ValueError, match="crosses partitions"):
        _validate(AdmissionPolicy.model_validate(raw))


def test_confidence_budget_and_stratum_binding():
    raw = make_fixture_policy().model_dump()
    raw["claims"] = [
        {
            "endpoint": "s.clopper_pearson",
            "card": 1,
            "kind": "confirmatory",
            "delta": 0.024,
        },
        {
            "endpoint": "tw.useful_completion",
            "card": 3,
            "kind": "confirmatory",
            "delta": 0.024,
        },
        {"endpoint": "secondary", "card": 5, "kind": "nominal", "delta": None},
    ]
    raw["designs"]["1"] = {"strata": {"s": {"deltas": {"s.clopper_pearson": 0.024}}}}
    raw["designs"]["3"] = {
        "strata": {"tw": {"deltas": {"tw.useful_completion": 0.024}}}
    }
    _validate(AdmissionPolicy.model_validate(raw))
    raw["designs"]["1"]["strata"]["s"]["deltas"]["s.clopper_pearson"] = 0.023
    with pytest.raises(ValueError, match="matching allocated"):
        _validate(AdmissionPolicy.model_validate(raw))
    raw["claims"][0]["delta"] = 0.026
    with pytest.raises(ValueError, match="overspend"):
        _validate(AdmissionPolicy.model_validate(raw))
    raw["claims"][0]["delta"] = 0.023
    raw["claims"][2]["delta"] = 0.001
    with pytest.raises(ValueError, match="nominal"):
        _validate(AdmissionPolicy.model_validate(raw))


@pytest.mark.parametrize("k", [0, 1, 9, 10])
def test_binary_upper_matches_exact_beta(k):
    (bound,) = upper_bounds([1] * k + [0] * (10 - k), binary=True, delta=0.02)
    expected = beta.ppf(0.98, k + 1, 10 - k) if k < 10 else 1
    assert bound.upper == pytest.approx(expected, abs=1e-13)


def test_continuous_bounds_against_scalar_reference():
    import math

    from scipy.optimize import brentq

    x = [0.13, 0.07, 0.11, 0.09, 0.18, 0.12, 0.08] * 22
    threshold = math.log(2 / 0.05)
    mean, var, total, variance_sum = 0.5, 0.25, 0.5, 0.25
    bets, sum_bets, sum_penalty, weighted = [], 0.0, 0.0, 0.0
    eb_limit = 1.0
    for t, v in enumerate(x, 1):
        raw = math.sqrt(2 * threshold / (len(x) * var))
        bets.append(raw)
        lam = min(0.5, raw)
        sum_penalty += (v - mean) ** 2 * (-math.log(1 - lam) - lam)
        weighted += lam * v
        sum_bets += lam
        eb_limit = min(eb_limit, (weighted + threshold + sum_penalty) / sum_bets)
        total += v
        mean = total / (t + 1)
        variance_sum += (v - mean) ** 2
        var = variance_sum / (t + 1)

    def objective(m):
        logs, wealth = [], 0.0
        for b, v in zip(bets, x, strict=True):
            wealth += math.log(1 - min(b, 0.5 / (1 - m)) * (v - m))
            logs.append(wealth)
        return max(logs) - threshold

    betting, eb = upper_bounds(x, binary=False, delta=0.05)
    assert betting.upper == pytest.approx(brentq(objective, 0, 0.99), abs=1e-12)
    assert eb.upper == pytest.approx(eb_limit, abs=1e-12)
    assert betting.upper < eb.upper


@pytest.mark.parametrize(
    "values", [[0.0] * 100 + [1.0] * 100, [1.0] * 100 + [0.0] * 100, [1.0], [0.0]]
)
def test_bounds_bounded_even_on_extreme_order(values):
    for b in upper_bounds(values, binary=False, delta=0.01):
        assert b.mean <= b.upper <= 1


def test_paired_statistics_and_cluster_inventories():
    a = {str(i): float(i < 8) for i in range(12)}
    b = dict.fromkeys(a, 0.0)
    m = paired_mcnemar(a, b, delta=0.05)
    assert m["n"] == 12 and m["p_value"] == pytest.approx(2.0 / 256.0)
    assert m["interval"][0] < 8 / 12 < m["interval"][1]
    with pytest.raises(ValueError, match="cluster inventories"):
        paired_mcnemar(a, {}, delta=0.05)
    a = {str(i): 3.0 + i for i in range(12)}
    b = {k: v - 3.0 for k, v in a.items()}
    w = paired_wilcoxon(a, b, delta=0.05, seed=17, resamples=100)
    assert w["hodges_lehmann"] == 3.0 and w["interval"] == [3.0, 3.0]
    assert w["p_value"] == pytest.approx(2 / 4096)
    assert paired_wilcoxon(b, b, delta=0.05, seed=17, resamples=100)["p_value"] == 1


def test_repeated_attempts_and_related_views_reduce_to_one_pair_per_study():
    from devbench.analysis.evaluation_bounds import cluster_matched_attempts

    data = make_fixture_policy().model_dump()
    variant = deepcopy(data["protocol"]["studies"][0])
    variant.update(study_id="related-view", variant_parent_ids=["B-I"])
    data["protocol"]["studies"].append(variant)
    observations = {}
    for arm in ("C", "D"):
        data["assignments"].append(
            {
                "assignment_id": "related-" + arm,
                "arm": arm,
                "study_id": "related-view",
                "attempt_ids": ["variant-" + arm, "repeated-" + arm],
            }
        )
    policy = AdmissionPolicy.model_validate(data)
    for a in policy.assignments:
        if a.arm in ("C", "D"):
            observations.update(dict.fromkeys(a.attempt_ids, float(a.arm == "D")))
    c, d = cluster_matched_attempts(
        policy, observations, arms=("C", "D"), reduction="all"
    )
    assert len(c) == len(d) == 5
    assert paired_mcnemar(d, c, delta=0.05)["n"] == 5
    del observations["repeated-D"]
    with pytest.raises(ValueError, match="missing scheduled"):
        cluster_matched_attempts(policy, observations, arms=("C", "D"), reduction="all")


def test_weighted_holm_retests_second_after_first_rejection():
    from devbench.analysis.evaluation_bounds import multiplicity_decisions
    from devbench.analysis.evaluation_contracts import DeltaClaim

    claims = [
        DeltaClaim(endpoint="A", card=1, kind="confirmatory", delta=0.010),
        DeltaClaim(endpoint="B", card=1, kind="confirmatory", delta=0.015),
        DeltaClaim(endpoint="extra", card=3, kind="nominal", delta=None),
    ]
    p = {"A": 0.001, "B": 0.02, "extra": 1.0}
    assert multiplicity_decisions(claims, p, method="weighted_holm") == {
        "A": True,
        "B": True,
    }
    assert multiplicity_decisions(claims, p, method="weighted_bonferroni") == {
        "A": True,
        "B": False,
    }


@pytest.mark.parametrize(
    "alias", ["gse52778", "SRP033351/v1", "kang/GSE96583", "airway"]
)
def test_known_public_references_cannot_be_used_as_locked_truth(alias):
    raw = make_fixture_policy().model_dump()
    raw["protocol"]["studies"][0]["underlying_study_id"] = alias
    with pytest.raises(ValueError, match="burned study"):
        _validate(AdmissionPolicy.model_validate(raw))


def test_undeclared_prompt_change_blocks_even_when_tool_budget_matches():
    raw = make_fixture_policy().model_dump()
    raw["protocol"]["arms"][4]["bindings"]["prompt"] = identity(
        "D challenger instructions"
    )
    with pytest.raises(ValueError, match="disclosure"):
        _validate(AdmissionPolicy.model_validate(raw))
    raw["controls"]["capability_changes"]["D"].append("prompt")
    _validate(AdmissionPolicy.model_validate(raw))


@pytest.mark.parametrize("mutation", ["omit", "overlap", "split", "split_related"])
def test_disjoint_exhaustive_cell_partition_preserves_study_pairs(mutation):
    raw = make_fixture_policy().model_dump()
    raw["axes_b"].append("second")
    bindings = raw["controls"]["execution_bindings"]
    all_ids = bindings[0]["assignment_ids"]
    if mutation == "omit":
        all_ids.pop()
    elif mutation == "split_related":
        # A complete new view of the same underlying biological study.
        study = deepcopy(raw["protocol"]["studies"][0])
        study.update(study_id="another-view", variant_parent_ids=["B-I"])
        raw["protocol"]["studies"].append(study)
        raw["controls"]["generator_clusters"]["another-view"] = "cohort-B-I"
        ids = []
        for arm in legacy.ARMS:
            aid = "another-view-" + arm
            raw["assignments"].append(
                {
                    "assignment_id": aid,
                    "arm": arm,
                    "study_id": "another-view",
                    "attempt_ids": [aid],
                }
            )
            ids.append(aid)
        bindings.append(
            {
                "cell": {"axis_a": "transcriptomics", "axis_b": "second"},
                "assignment_ids": ids,
            }
        )
    else:
        aid = all_ids.pop() if mutation == "split" else all_ids[-1]
        bindings.append(
            {
                "cell": {"axis_a": "transcriptomics", "axis_b": "second"},
                "assignment_ids": [aid],
            }
        )
    with pytest.raises(
        ValueError, match="incomplete execution|reused across|share one cell"
    ):
        _validate(AdmissionPolicy.model_validate(raw))


@pytest.mark.parametrize("identity_alias", [True, False])
def test_tool_arm_cannot_alias_an_execution_or_smoke_receipt(identity_alias):
    raw = make_fixture_policy().model_dump()
    a = raw["protocol"]["arms"][0]
    b = raw["controls"]["tool_policy_arms"]["Optional"]
    if identity_alias:
        b.update(implementation=a["implementation"], entrypoint=a["entrypoint"])
    else:
        b["invocation_receipt"].update(sha256=a["invocation_receipt"]["sha256"])
    with pytest.raises(ValueError, match="aliased executable|arm-specific smoke"):
        _validate(AdmissionPolicy.model_validate(raw))


@pytest.mark.parametrize("name", ["un-assigned", "ＴＢＤ", "??"])
def test_placeholder_owners_rejected(name):
    raw = make_fixture_policy().model_dump()
    raw["governance"]["roles"]["domain"] = [name]
    raw["protocol"]["owners"][1]["identity"] = identity(name)
    with pytest.raises(ValueError, match="placeholder"):
        _validate(AdmissionPolicy.model_validate(raw))


def test_governance_canonical_names_enforce_runtime_truth_separation():
    raw = make_fixture_policy().model_dump()
    raw["governance"]["truth_readers"].append("Ｒｕｎ-time")
    with pytest.raises(ValueError, match="truth isolation"):
        _validate(AdmissionPolicy.model_validate(raw))


def test_change_to_evaluator_source_invalidates_even_rehashed_policy():
    raw = make_fixture_policy().model_dump()
    raw["controls"]["evaluator_sources"]["scorecards"] = "a" * 64
    with pytest.raises(ValueError, match="evaluator source"):
        _validate(AdmissionPolicy.model_validate(raw))


def test_orphan_allocations_and_fabricated_scorecard_endpoints_rejected():
    raw = make_fixture_policy().model_dump()
    raw["claims"] = [
        {"endpoint": "ghost", "card": 1, "kind": "confirmatory", "delta": 0.01}
    ]
    with pytest.raises(ValueError, match="unused confirmatory"):
        _validate(AdmissionPolicy.model_validate(raw))
    raw["designs"]["1"] = {"strata": {"s": {"deltas": {"ghost": 0.01}}}}
    with pytest.raises(ValueError, match="lacks a scored"):
        _validate(AdmissionPolicy.model_validate(raw))


def test_legacy_bound_claim_requires_bound_endpoint_not_allocation_label_alone():
    raw = make_fixture_policy().model_dump()
    p = raw["protocol"]
    ep = p["endpoints"][0]
    other = {
        **ep,
        "endpoint_id": "null-risk",
        "kind": "global_null_any_discovery",
        "arm_ids": ["C"],
        "denominator": "independent_studies",
        "bound_method": "exact_binomial",
        "confidence_allocation_id": "risk",
    }
    p["endpoints"].append(other)
    p["gates"][0]["endpoint_ids"].append("null-risk")
    p["confidence"]["allocations"].append(
        {
            "allocation_id": "risk",
            "endpoint_id": "null-risk",
            "gate_id": "useful",
            "family_id": None,
            "stratum": ep["stratum"],
            "delta": 0.01,
        }
    )
    raw["claims"].append(
        {"endpoint": "risk", "card": 1, "kind": "confirmatory", "delta": 0.01}
    )
    _validate(AdmissionPolicy.model_validate(raw))
    other.update(bound_method=None, confidence_allocation_id=None)
    with pytest.raises(ValueError, match="distinct legacy bound"):
        _validate(AdmissionPolicy.model_validate(raw))


@pytest.mark.parametrize("mutation", ["zero", "self_approved", "reused", "missing"])
def test_locked_compute_grants_are_positive_separate_and_independent(mutation):
    raw = make_fixture_policy().model_dump()
    raw["mode"] = raw["controls"]["mode"] = "locked_qualification"
    grants = raw["protocol"]["grants"]
    budget = grants[1]["budget"]
    if mutation == "zero":
        budget["limits"]["calls"] = budget["reserves"]["calls"]
    elif mutation == "self_approved":
        raw["controls"]["grant_approvers"][grants[1]["identity"]["sha256"]] = (
            "Ｒun-time"
        )
    elif mutation == "reused":
        grants[1]["identity"] = grants[0]["identity"]
    else:
        del raw["controls"]["grant_approvers"][grants[1]["identity"]["sha256"]]
    with pytest.raises(ValueError, match="locked grant|locked workload"):
        _validate(AdmissionPolicy.model_validate(raw))


def test_legacy_calibration_cannot_be_charged_to_s2_through_s6():
    raw = make_fixture_policy().model_dump()
    p = raw["protocol"]
    ep = {
        **p["endpoints"][0],
        "endpoint_id": "fdr",
        "kind": "fdp",
        "arm_ids": ["C"],
        "denominator": "independent_studies",
        "bound_method": "empirical_bernstein",
        "confidence_allocation_id": "risk",
    }
    p["endpoints"].append(ep)
    p["gates"][0]["endpoint_ids"].append("fdr")
    p["confidence"]["allocations"].append(
        {
            "allocation_id": "risk",
            "endpoint_id": "fdr",
            "gate_id": "useful",
            "family_id": None,
            "stratum": ep["stratum"],
            "delta": 0.01,
        }
    )
    raw["claims"].append(
        {"endpoint": "risk", "card": 5, "kind": "confirmatory", "delta": 0.01}
    )
    with pytest.raises(ValueError, match="legacy bound allocation"):
        _validate(AdmissionPolicy.model_validate(raw))


def test_locked_grant_and_named_governance_structural_contract():
    # Exercise only the structural checker with invented people and study records.
    raw = make_fixture_policy().model_dump()
    raw["mode"] = raw["controls"]["mode"] = "locked_qualification"
    people = dict(
        zip(
            legacy.OWNER_ROLES,
            ["Ada Finch", "Dee Finch", "Cal Sage", "Rae Lake", "Eli Young"],
            strict=True,
        )
    )
    raw["governance"].update(
        roles={role: [name] for role, name in people.items()},
        participants=[people["runtime"]],
        truth_readers=[people["custodian"]],
    )
    for owner in raw["protocol"]["owners"]:
        owner["identity"] = identity(people[owner["role"]])
    for receipt in raw["controls"]["grant_approvers"]:
        raw["controls"]["grant_approvers"][receipt] = people["release"]
    for card, key, method in (
        (1, "B-I.global_null", "clopper_pearson"),
        (3, "batch_overlap", "useful_completion"),
    ):
        endpoint = f"{key}.{method}"
        raw["designs"][str(card)] = {"strata": {key: {"deltas": {endpoint: 0.01}}}}
        raw["claims"].append(
            {"endpoint": endpoint, "card": card, "kind": "confirmatory", "delta": 0.01}
        )
    _validate(AdmissionPolicy.model_validate(raw))
