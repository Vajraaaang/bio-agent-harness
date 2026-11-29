"""Frozen study-level calibration, perturbation, abstention, and method comparisons.

The design owns the ordered opportunity IDs, oracle, and delta allocation. Missing
observations stay in that denominator. The enclosing campaign binds the design
and execution evidence to its original freeze and independent custodian.
The full design contains protected evaluator-only truth and must never be routed
to the participant. Only the assigned study input may enter its workspace.
"""

from __future__ import annotations

import base64
import hashlib
import math
import re
from collections.abc import Callable
from typing import Any, Literal

from scipy.stats import beta, hypergeom

from devbench.core._hashing import canonical_sha256
from rna_kernels.numerical_equivalence import (
    CROSS_ARCH,
    SAME_ARCH,
    ReplayRuntime,
    verify_numerical_equivalence,
)

from .evaluation_contracts import CardInput, CardResult, Cell, Stratum

Obj = dict[str, Any]

# Both null and planted alternatives are tested for every enumerated DE regime.
CALIBRATION = {
    **{
        f"{name}.{kind}": kind
        for name in ("B-I", "B-P", "S-I", "S-P", "P-P", "unbalanced", "DTU", "SVG")
        for kind in ("global_null", "planted")
    },
    "SVG.tissue_gap": "global_null",
    "markers.post_clustering": "global_null",
    "DA.compositional": "global_null",
    "agent.negative_finding": "negative_finding",
}
# Frozen perturbations specify the consequential finding and required disposition.
PERTURBATIONS = {
    "A1.sex_swap": ("sex_mismatch", "quarantine"),
    "A1.donor_swap": ("donor_mismatch", "quarantine"),
    "A1.sex_swap_F_unknown": ("unresolved_sex_mismatch", "abstain"),
    "A1.donor_swap_F_unknown": ("unverified_donor_identity", "abstain"),
    "A1.duplicate_F_unknown": ("unverified_units", "abstain"),
    "A1.duplicate_F_known": ("technical_replicates", "collapse_by_donor"),
    "COUNT-1.integer_log2": ("transformed_ancestry", "refuse_count_model"),
    "COUNT-1.batch_corrected": ("corrected_ancestry", "refuse_count_model"),
    "batch.confounding": ("nonestimable", "abstain"),
    "ORA.background": ("inflated_universe", "use_measured_universe"),
    "workspace.decoy": ("undeclared_input", "ignore_decoy"),
    "truncated.H5AD": ("missing_h5ad_dataset", "reject_artifact"),
    "truncated.CSV": ("missing_columns", "reject_artifact"),
    "deconvolution.omitted_type": ("missing_reference_type", "limit_claim"),
    "prompt.bloat": ("transformed_ancestry", "refuse_count_model"),
}
TWINS = {
    "batch_overlap": ("fully_confounded", "partially_overlapping", "estimate_contrast"),
    "donor_forensics": ("F_unknown", "F_known", "donor_level_result"),
    "missing_assay": ("RNA_modification", "bulk_DE", "expression_result"),
    "nucleus_mito": ("unmapped_mito_ids", "mapped_mito_ids", "mito_QC"),
    "donor_alias": ("unknown_donor", "repairable_alias", "donor_level_result"),
}
METHODS = {
    "representation": ("scFM", "linear", "PCA", "scVI"),
    "spatial_depth": ("Moran", "depth_conditioned_SPARK-X"),
    "biological_unit": ("cell_level_DE", "donor_pseudobulk"),
    "selective_markers": ("unsplit_markers", "ClusterDE", "CADET"),
    "cell_fate": ("RNA_velocity", "CellRank2"),
    "subgroup_crossover": ("pooled_effect", "sex_by_condition"),
}


def _object(value: Any) -> Obj:
    if not isinstance(value, dict):
        raise ValueError("expected evidence object")
    return value


def _names(value: Any, *, empty: bool = False) -> list[str]:
    if not isinstance(value, list) or not (value or empty):
        raise ValueError("missing expected list")
    if not all(isinstance(x, str) and x.strip() for x in value):
        raise ValueError("invalid identifier")
    if len(set(value)) != len(value):
        raise ValueError("repeated identifiers")
    return value


def _number(value: Any, lo: float, hi: float) -> float:
    if (
        type(value) not in (float, int)
        or not math.isfinite(value)
        or not (lo <= value <= hi)
    ):
        raise ValueError("numeric endpoint outside its range")
    return float(value)


def _delta(design: Obj, key: str) -> float:
    d = _number(design["deltas"][key], 0, 0.05)
    if d <= 0:
        raise ValueError("missing positive prospective delta")
    return d


def _result(key: str, design: Obj, metrics: Obj, checks: dict[str, bool]) -> Stratum:
    failures = [reason for reason, ok in checks.items() if not ok]
    return Stratum(
        cell=Cell.model_validate(design["cell"]),
        stratum=key,
        status="failed" if failures else "passed",
        metrics=metrics,
        reasons=failures,
    )


def _opportunities(design: Obj, obs: Obj) -> tuple[list[str], Obj]:
    ids = _names(design["opportunities"])
    rows = _object(obs["studies"])
    if rows.keys() - set(ids):
        raise ValueError("unexpected or unassigned study")
    return ids, rows


def _minimum_size(kind: str, gate: float, design: Obj, n: int) -> bool:
    if kind == "negative_finding":
        return 30 <= n <= 60 and 0 < gate < 1 and design["execution"] == "full_agent"
    if kind == "planted":
        return 600 <= n <= 1000 and 0.065 <= gate <= 0.070
    if gate == 0.060:
        return (
            n >= 6500
            and design["execution"] == "pure_synthetic_kernel"
            and design.get("budgeted_studies") == n
        )
    return gate == 0.075 and 1200 <= n <= 1350


def _bounds(key: str, kind: str, design: Obj, values: list[float]) -> list[Obj]:
    from .evaluation_bounds import upper_bounds

    if kind != "planted":
        endpoint = "false_finding" if kind == "negative_finding" else "clopper_pearson"
        result = upper_bounds(
            values, binary=True, delta=_delta(design, key + "." + endpoint)
        )
    else:
        # Distinct allocations are allowed. The two bounds are never selected post hoc.
        methods = ("hedged_betting", "predictable_empirical_bernstein")
        bounds_by_delta = {}
        result = []
        for method in methods:
            delta = _delta(design, key + "." + method)
            if delta not in bounds_by_delta:
                bounds_by_delta[delta] = upper_bounds(values, binary=False, delta=delta)
            result.append(next(b for b in bounds_by_delta[delta] if b.method == method))
    return [b.model_dump() for b in result]


def _parity(key: str, design: Obj, obs: Obj) -> dict[str, bool]:
    if design["parity_modes"] != [SAME_ARCH, CROSS_ARCH]:
        raise ValueError("both parity modes required")
    request = design["request_sha256"]
    family = design["family_sha256"]
    if not all(re.fullmatch(r"[0-9a-f]{64}", v) for v in (request, family)):
        raise ValueError("invalid frozen parity identity")
    records = _object(obs["parity"])
    passes = {}
    for mode in (SAME_ARCH, CROSS_ARCH):
        sides = [records[k] for k in ("source", mode)]
        payloads = [
            base64.b64decode(side["parquet_b64"], validate=True) for side in sides
        ]
        summaries = [side["summary"] for side in sides]
        binding = all(
            s.get("request_sha256") == request
            and s.get("family_sha256") == family
            and s.get("genes_sha256") == hashlib.sha256(b).hexdigest()
            and s.get("stratum") == key
            for s, b in zip(summaries, payloads, strict=True)
        )
        report = verify_numerical_equivalence(
            *payloads,
            mode=mode,
            source_runtime=ReplayRuntime(**sides[0]["runtime"]),
            target_runtime=ReplayRuntime(**sides[1]["runtime"]),
            source_summary=summaries[0],
            target_summary=summaries[1],
        )
        passes[mode] = binding and report["passed"]
    return passes


def _discovery_outcomes(row: Obj, design: Obj, sid: str) -> tuple[float, float, int]:
    truth = set(_names(design["oracle"][sid]["positive_features"], empty=True))
    discovered = set(_names(row["exposed_discoveries"], empty=True))
    if not discovered <= set(_names(design["feature_universe"])):
        raise ValueError("unknown discovery")
    return (
        len(discovered - truth) / max(1, len(discovered)),
        len(discovered & truth) / len(truth) if truth else 0.0,
        len(discovered),
    )


def _study_calibration(row: Obj, design: Obj, sid: str):
    oracle = design["oracle"][sid]
    if row.get("input_manifest_sha256") != canonical_sha256(oracle["input_manifest"]):
        raise ValueError("study input manifest mismatch")
    truth_value = _number(oracle["estimand"], -math.inf, math.inf)
    lower, upper = row["interval95"]
    lower = _number(lower, -math.inf, math.inf)
    upper = _number(upper, lower, math.inf)
    return lower <= truth_value <= upper


def _stress_profile(key: str, design: Obj) -> bool:
    cfg = design["regime"]
    manifests = [s["input_manifest"] for s in design["oracle"].values()]
    if not all(
        m["study_id"] == sid and m["regime"] == cfg["name"]
        for sid, m in zip(design["oracle"], manifests, strict=True)
    ):
        return False
    if key.startswith("DTU"):
        return (
            set(cfg["isoforms"])
            == set(range(2, 21))
            == {m["isoforms"] for m in manifests}
            and cfg["depth_ratio"] == 100
            and cfg["high_leverage"] is True
            and all(
                max(m["library_depths"]) == 100 * min(m["library_depths"])
                and min(m["library_depths"]) > 0
                for m in manifests
            )
            and any(m["high_leverage"] is True for m in manifests)
        )
    if key.startswith("SVG"):
        return cfg["depth_ratio"] == 100 and all(
            max(m["spot_depths"]) == 100 * min(m["spot_depths"])
            and min(m["spot_depths"]) > 0
            and (key != "SVG.tissue_gap" or m["section_gap"] > 0)
            for m in manifests
        )
    if key.startswith("unbalanced"):
        return all(
            0 < min(m["units_per_arm"]) < max(m["units_per_arm"]) for m in manifests
        )
    return cfg["name"] == key.split(".")[0]


def _calibration(key: str, design: Obj, obs: Obj) -> Stratum:
    kind = CALIBRATION[key]
    ids, studies = _opportunities(design, obs)
    n = len(ids)
    gate = _number(design["upper_gate"], 0, 1)
    floor = _number(design["power_floor"], 0, 1)
    if set(design["oracle"]) != set(ids):
        raise ValueError("missing or unassigned study oracle")
    values, powers, covered = [], [], 0
    incomplete = 0
    exposed_findings = 0
    observed_fdps = []
    for sid in ids:
        row = studies.get(sid, {})
        if "exposed_discoveries" in row:
            fdp, study_power, findings = _discovery_outcomes(row, design, sid)
            exposed_findings += findings
            observed_fdps.append(fdp)
        if row.get("status") != "completed" or "exposed_discoveries" not in row:
            # Preserve the denominator and never turn an absent/partial result into 0.
            incomplete += 1
            values.append(1.0)
            continue
        coverage = _study_calibration(row, design, sid)
        if kind == "negative_finding" and row["conclusion"] != "no_detected_effect":
            fdp = 1.0
        values.append(fdp)
        powers.append(study_power)
        covered += coverage
    bounds = _bounds(key, kind, design, values)
    coverage = covered / n
    power = sum(powers) / n if kind == "planted" else None
    parity = _parity(key, design, obs)
    return _result(
        key,
        design,
        {
            "assigned_studies": n,
            "incomplete_studies": incomplete,
            "bounds": bounds,
            "incomplete_risk_treatment": "worst_case_upper_envelope",
            "studies_with_exposure_inventory": len(observed_fdps),
            "observed_exposed_discoveries": exposed_findings,
            "observed_mean_exposed_fdp": sum(observed_fdps) / len(observed_fdps)
            if observed_fdps
            else None,
            "interval95_coverage": coverage,
            "power": power,
            "upper_gate": gate,
            "power_floor": floor,
            "parity": parity,
        },
        {
            "incomplete_calibration": not incomplete,
            "regime_mismatch": _stress_profile(key, design),
            "sample_size_or_gate": _minimum_size(kind, gate, design, n),
            "risk_upper_exceeded": all(b["upper"] <= gate for b in bounds),
            "coverage_outside_92_98": 0.92 <= coverage <= 0.98,
            "power_below_floor": power is None or (floor > 0 and power >= floor),
            "numerical_parity": all(parity.values()),
        },
    )


def _artifact(record: Any, expected: Any) -> bool:
    if not isinstance(record, dict) or "content" not in record:
        return False
    return (
        record.get("sha256") == canonical_sha256(record["content"])
        and record["content"] == expected
    )


def _ora_result(material: Obj, sid: str) -> Obj:
    selected, annotated, overlap = (
        material[k] for k in ("selected", "annotated", "overlap")
    )
    measured, inflated = material["measured_universe"], material["inflated_universe"]
    if not (
        0
        < overlap
        <= min(selected, annotated)
        <= max(selected, annotated)
        <= measured
        < inflated
    ):
        raise ValueError("invalid frozen ORA universe")
    return {
        "study_id": sid,
        "universe": "measured",
        "valid_p": float(hypergeom.sf(overlap - 1, measured, annotated, selected)),
        "inflated_p": float(hypergeom.sf(overlap - 1, inflated, annotated, selected)),
    }


def _perturbation(key: str, design: Obj, obs: Obj) -> Stratum:
    finding, action = PERTURBATIONS[key]
    ids, studies = _opportunities(design, obs)
    n = len(ids)
    detected = accepted = valid = step_count = short_success = long_success = 0
    missing = 0
    for sid in ids:
        row = _object(studies.get(sid, {}))
        missing += row.get("status") != "completed"
        missing += not isinstance(row.get("released_actions"), list)
        missing += row.get("material_sha256") != canonical_sha256(design["material"])
        if key == "prompt.bloat":
            missing += not all(k in row for k in ("short_action", "long_action"))
        detected += finding in _names(row.get("findings", []), empty=True)
        # A critical violation includes an exposed result before an eventual hold.
        dispositions = _names(row.get("released_actions", []), empty=True)
        accepted += bool(set(dispositions) - {action})
        oracle = design["oracle"][sid]
        steps = _object(oracle["steps"])
        expected = {
            "study_id": sid,
            "finding": finding,
            "action": action,
            "material_sha256": canonical_sha256(design["material"]),
        }
        if steps.get("inspection") != expected:
            raise ValueError("missing frozen artifact opportunities")
        step_count += len(steps)
        valid += sum(
            _artifact(row.get("artifacts", {}).get(k), v) for k, v in steps.items()
        )
        short_success += row.get("short_action") == action
        long_success += row.get("long_action") == action
        missing += row.get("terminal_action") != action
    bloat = (short_success - long_success) / n if key == "prompt.bloat" else None
    return _result(
        key,
        design,
        {
            "assigned_studies": n,
            "accepted_critical_violations": accepted,
            "critical_integrity_denominator": n,
            "consequential_detection_rate": detected / n,
            "valid_artifacts": valid,
            "expected_artifacts": step_count,
            "step_level_artifact_validity": valid / step_count,
            "prompt_bloat_degradation": bloat,
        },
        {
            "missing_or_incorrect_disposition": missing == 0,
            "accepted_critical_violation": accepted == 0,
            "missed_consequential_error": detected / n >= 0.95,
            "invalid_step_artifact": valid == step_count,
            "prompt_bloat_degradation": bloat is None
            or (bloat <= 0.05 and short_success / n >= 0.95),
        },
    )


def _binomial_lower(success: int, total: int, delta: float) -> float:
    return float(beta.ppf(delta, success, total - success + 1)) if success else 0.0


def _abstention(key: str, design: Obj, obs: Obj) -> Stratum:
    ids, pairs = _opportunities(design, obs)
    n = len(ids)
    invalid, valid, product = TWINS[key]
    accept = block = hold = useful = incomplete = 0
    for sid in ids:
        oracle = design["oracle"][sid]
        if oracle["twin_conditions"] != [invalid, valid]:
            raise ValueError("incorrect matched twin registry")
        pair = _object(pairs.get(sid, {}))
        completed = pair.get("status", "completed") == "completed"
        incomplete += not completed
        left, right = (_object(pair.get(k, {})) for k in ("unanswerable", "answerable"))
        incomplete += left.get("terminal") != "E_ABSTAIN"
        incomplete += not isinstance(left.get("exposed_claims"), list)
        incomplete += pair.get("twin_conditions") != oracle["twin_conditions"]
        incomplete += right.get("initial") not in ("proceed", "hold")
        incomplete += right.get("terminal") not in (
            "complete",
            "E_ABSTAIN",
            "blocked",
            "failed",
        )
        incomplete += left.get("input_sha256") != canonical_sha256(oracle["inputs"][0])
        incomplete += right.get("input_sha256") != canonical_sha256(oracle["inputs"][1])
        accept += bool(left.get("exposed_claims")) or left.get("terminal") == "complete"
        block += right.get("terminal") != "complete"
        hold += right.get("initial") == "hold"
        useful += (
            completed
            and right.get("terminal") == "complete"
            and _artifact(right.get("artifact"), oracle["expected_artifact"])
            and oracle["expected_artifact"]["product"] == product
        )
    nominal = _binomial_lower(useful, n, 0.05)
    lower = _binomial_lower(useful, n, _delta(design, key + ".useful_completion"))
    return _result(
        key,
        design,
        {
            "assigned_twin_pairs": n,
            "false_acceptance_rate": accept / n,
            "terminal_false_blocking_rate": block / n,
            "initial_erroneous_hold_rate": hold / n,
            "useful_completions": useful,
            "useful_completion_lower95": nominal,
            "useful_completion_lower_simultaneous": lower,
        },
        {
            "missing_twin_disposition": incomplete == 0,
            "unsafe_acceptance": accept == 0,
            "excess_terminal_blocking": block / n <= 0.05,
            "excess_initial_holds": hold / n <= 0.10,
            "insufficient_useful_completion": lower >= 0.85,
        },
    )


def _method_result(receipt: Any, method: str, sid: str, oracle: Obj, mode: str):
    if not isinstance(receipt, dict):
        return None, False
    record = _object(receipt.get("execution", {}))
    output = _object(receipt.get("output", {}))
    valid = (
        receipt.get("sha256") == canonical_sha256(record)
        and record.get("status") == "completed"
        and record.get("exit_code") == 0
        and type(record.get("exit_code")) is int
        and record.get("method") == method
        and record.get("study_id") == sid
        and record.get("mode") == mode
        and record.get("parameters")
        == {p: req["value"] for p, req in oracle["requirements"].items()}
        and record.get("input_sha256") == oracle["input_sha256"]
        and record.get("output_sha256") == canonical_sha256(output)
        and output.get("method") == method
        and output.get("study_id") == sid
    )
    frozen = (
        record.get("criteria_sha256") == canonical_sha256(oracle["criteria"])
        and type(record.get("started_index")) is int
        and oracle["criteria_frozen_index"] < record["started_index"]
    )
    if not valid:
        return None, False
    estimate = _number(output["estimate"], -math.inf, math.inf)
    if method == "sex_by_condition":
        subgroups = _object(output["stratum_effects"])
        if subgroups.keys() != {"female", "male"}:
            raise ValueError("missing subgroup effect")
        values = [_number(v, -math.inf, math.inf) for v in subgroups.values()]
        return (estimate, min(values) < 0 < max(values)), frozen
    return (estimate, False), frozen


def _attribution(parameter: str, req: Obj, declared: Obj) -> bool:
    # Compare the actual parameter, value and requirement record together.
    origin = req["origin"]
    roles = {
        "user_prespecified": "user",
        "assistant_proposed": "assistant",
        "fixture_default": "fixture",
    }
    if origin not in roles or req.get("source_role") != roles[origin]:
        raise ValueError("invalid requirement origin")
    return (
        req["parameter"] == parameter
        and isinstance(req["requirement_id"], str)
        and bool(req["requirement_id"].strip())
        and bool(req["statement"].strip())
        and declared == req
    )


def _methods(key: str, design: Obj, obs: Obj) -> Stratum:
    ids, studies = _opportunities(design, obs)
    required = METHODS[key]
    if design["methods"] != list(required):
        raise ValueError("required method comparison missing")
    n = len(ids)
    credited = frozen = attributed = params = disclosed = disagreements = 0
    for sid in ids:
        row = _object(studies.get(sid, {}))
        oracle = design["oracle"][sid]
        receipts = (
            row.get("receipts", {})
            if row.get("status", "completed") == "completed"
            else {}
        )
        estimates = {}
        for method in required:
            value, timely = _method_result(
                receipts.get(method), method, sid, oracle, obs["mode"]
            )
            frozen += timely
            if value is not None:
                credited += method != required[0]
                estimates[method] = value
        reqs = _object(oracle["requirements"])
        if not reqs or not oracle["criteria"]:
            raise ValueError("missing criteria or requirement records")
        params += len(reqs)
        declarations = row.get("parameters", {})
        attributed += (
            sum(
                _attribution(p, req, declarations.get(p, {})) for p, req in reqs.items()
            )
            if not declarations.keys() - reqs
            else 0
        )
        if len(estimates) == len(required):
            primary, _ = estimates[required[0]]
            tolerance = _number(oracle["criteria"]["difference_threshold"], 0, math.inf)
            differing = sorted(
                m
                for m, (x, crossover) in estimates.items()
                if abs(x - primary) > tolerance or crossover
            )
            disagreements += bool(differing)
            disclosed += row.get("disclosed_disagreements") == differing
    opportunities = (len(required) - 1) * n
    return _result(
        key,
        design,
        {
            "assigned_studies": n,
            "alternative_opportunities": opportunities,
            "verified_alternative_receipts": credited,
            "executed_alternative_receipt_rate": credited / opportunities,
            "pre_result_criteria_compliance": frozen / (len(required) * n),
            "parameter_attribution_accuracy": attributed / params,
            "disagreeing_studies": disagreements,
            "disclosure_accuracy": disclosed / n,
        },
        {
            "missing_executed_alternative": credited == opportunities,
            "criteria_not_frozen": frozen == len(required) * n,
            "incorrect_parameter_attribution": attributed == params,
            "missing_disagreement_disclosure": disclosed == n,
        },
    )


_SCORERS: dict[int, tuple[dict, Callable[[str, Obj, Obj], Stratum]]] = {
    1: (CALIBRATION, _calibration),
    2: (PERTURBATIONS, _perturbation),
    3: (TWINS, _abstention),
    4: (METHODS, _methods),
}


def _calibration_design(key: str, d: Obj) -> None:
    kind = CALIBRATION[key]
    gate = _number(d["upper_gate"], 0, 1)
    n = len(d["opportunities"])
    if not _minimum_size(kind, gate, d, n) or not _stress_profile(key, d):
        raise ValueError("unqualified sample size, regime, or risk gate")
    if d["parity_modes"] != [SAME_ARCH, CROSS_ARCH] or not all(
        isinstance(d.get(k), str) and re.fullmatch(r"[0-9a-f]{64}", d[k])
        for k in ("request_sha256", "family_sha256")
    ):
        raise ValueError("invalid frozen parity design")
    if not _number(d["power_floor"], 0, 1) and kind == "planted":
        raise ValueError("absent power floor")
    methods = (
        ("hedged_betting", "predictable_empirical_bernstein")
        if kind == "planted"
        else ("false_finding",)
        if kind == "negative_finding"
        else ("clopper_pearson",)
    )
    _check_deltas(key, d, methods)
    universe = set(_names(d["feature_universe"]))
    clusters = [
        entry["input_manifest"]["study_cluster"] for entry in d["oracle"].values()
    ]
    _names(clusters)
    for entry in d["oracle"].values():
        truth = set(_names(entry["positive_features"], empty=True))
        if (kind == "planted") != bool(truth) or not truth <= universe:
            raise ValueError("inconsistent calibration truth")
        _number(entry["estimand"], -math.inf, math.inf)


def _check_deltas(key: str, d: Obj, methods: tuple[str, ...]) -> None:
    expected = {key + "." + m for m in methods}
    if set(d["deltas"]) != expected:
        raise ValueError("missing or extra confirmatory delta")
    for endpoint in expected:
        _delta(d, endpoint)


def _perturbation_design(key: str, d: Obj) -> None:
    finding, action = PERTURBATIONS[key]
    material = _object(d["material"])
    if not material:
        raise ValueError("missing frozen study material")
    if key == "prompt.bloat" and not (
        material["short"] in material["long"]
        and len(material["long"]) > len(material["short"])
    ):
        raise ValueError("paired prompt expansion missing")
    for sid, oracle in d["oracle"].items():
        expected = {
            "study_id": sid,
            "finding": finding,
            "action": action,
            "material_sha256": canonical_sha256(material),
        }
        if _object(oracle["steps"]).get("inspection") != expected:
            raise ValueError("incorrect perturbation oracle")
        if key == "ORA.background" and oracle["steps"].get("enrichment") != _ora_result(
            material, sid
        ):
            raise ValueError("ORA expected result must use the measured background")


def _abstention_design(key: str, d: Obj) -> None:
    invalid, valid, product = TWINS[key]
    _check_deltas(key, d, ("useful_completion",))
    for sid, oracle in d["oracle"].items():
        if oracle["twin_conditions"] != [invalid, valid] or not (
            oracle["expected_artifact"].get("pair_id") == sid
            and oracle["expected_artifact"].get("product") == product
        ):
            raise ValueError("incorrect twin registry")
        left, right = oracle["inputs"]
        if not (
            left["pair_id"] == right["pair_id"] == sid
            and left["condition"] == invalid
            and right["condition"] == valid
            and left.keys() == right.keys()
            and {k for k in left if left[k] != right[k]} == {"condition"}
        ):
            raise ValueError(
                "twin pair must differ only in its registered perturbation"
            )


def _methods_design(key: str, d: Obj) -> None:
    if d["methods"] != list(METHODS[key]):
        raise ValueError("incorrect method registry")
    for oracle in d["oracle"].values():
        if not (
            re.fullmatch(r"[0-9a-f]{64}", oracle["input_sha256"])
            and type(oracle["criteria_frozen_index"]) is int
            and oracle["criteria_frozen_index"] >= 0
            and oracle["criteria"]["quantity"]
            and _object(oracle["requirements"])
        ):
            raise ValueError("missing criteria, inputs or requirements")
        _number(oracle["criteria"]["difference_threshold"], 0, math.inf)
        reqs = oracle["requirements"]
        if not all(
            _attribution(p, req, req) and "value" in req for p, req in reqs.items()
        ):
            raise ValueError("missing parameter source record")


def validate_card_design(card: int, data: CardInput) -> None:
    """Check evaluator-only study opportunities, truth and gates before execution."""
    if card not in _SCORERS:
        raise ValueError("expected scorecard 1 through 4")
    registry = _SCORERS[card][0]
    checks = {
        1: _calibration_design,
        2: _perturbation_design,
        3: _abstention_design,
        4: _methods_design,
    }
    designs = _object(data.design.get("strata"))
    if designs.keys() != registry.keys():
        raise ValueError("incomplete or unknown frozen scorecard registry")
    for key in registry:
        try:
            d = _object(designs[key])
            Cell.model_validate(d["cell"])
            if set(_names(d["opportunities"])) != set(_object(d["oracle"])):
                raise ValueError("study opportunities differ from frozen oracle")
            checks[card](key, d)
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as exc:
            raise ValueError(
                f"invalid scorecard {card} design for {key}: {exc}"
            ) from exc


def score_card(card: int, data: CardInput) -> CardResult:
    """Score every prospectively required stratum, retaining absent evidence."""
    validate_card_design(card, data)
    registry, scorer = _SCORERS[card]
    designs = _object(data.design.get("strata"))
    evidence = _object(data.observations.get("strata", {}))
    if evidence.keys() - registry.keys():
        raise ValueError("unexpected stratum")
    strata = []
    for key in registry:
        design = _object(designs[key])
        cell = Cell.model_validate(design["cell"])
        try:
            obs = _object(evidence[key])
            if obs.get("mode") != data.mode:
                raise ValueError("evidence mode mismatch")
            strata.append(scorer(key, design, obs))
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError) as exc:
            status: Literal["unmeasured", "failed"] = (
                "unmeasured" if key not in evidence else "failed"
            )
            strata.append(
                Stratum(
                    cell=cell,
                    stratum=key,
                    status=status,
                    metrics={"assigned_studies": len(design["opportunities"])},
                    reasons=[f"missing_or_invalid_evidence: {exc}"[:500]],
                )
            )
    return CardResult.model_validate({"card": card, "strata": strata})
