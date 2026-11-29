"""Outcome-blind diagnostics and post-fit falsification of a frozen estimate.

The coordinator verifies custody and aim/fit binding before calling these pure
kernels. Refit rows come from retained sensitivity outputs. No kernel changes
the frozen inference procedure or accepts a producer's pass/fail verdict.
"""

from __future__ import annotations

import math
import re
from collections import defaultdict
from statistics import median

from scipy import stats

from devbench.core._hashing import canonical_sha256
from devbench.engine.epistemic_graph import evaluate_stopping

_AXES = {f"B{i}" for i in range(1, 13)} | {"B_OPEN"}
_LODO = {"B1", "B3", "B4", "B6", "B9", "B10"}
_AMBIENT = {"B1", "B2", "B3", "B6", "B9"}
_SINGLE = {
    "scrna",
    "scrnaseq",
    "snrna",
    "snrnaseq",
    "singlecell",
    "singlecellrnaseq",
    "singlenucleusrnaseq",
    "singlenucleus",
    "p1",
    "pseudobulk",
}
_NUCLEAR = {"snrna", "snrnaseq", "singlenucleus", "singlenucleusrnaseq"}


def _assay(value):
    name = str(value).lower().replace("-", "").replace("_", "").replace(" ", "")
    aliases = {
        "singlecellrnasequencing": "scrnaseq",
        "singlecellrnaseq": "scrnaseq",
        "singlenucleusrnasequencing": "snrnaseq",
        "singlenucleusrnaseq": "snrnaseq",
        "bulkrnasequencing": "bulk",
        "bulkrnaseq": "bulk",
        "bulkrna": "bulk",
        "spatialtranscriptomics": "spatial",
        "spatialrnaseq": "spatial",
        "singlecell": "scrnaseq",
        "singlenucleus": "snrnaseq",
        "scrna": "scrnaseq",
        "snrna": "snrnaseq",
    }
    return aliases.get(name, name)


def applicable_probes(
    *,
    phase: str,
    axis_b_class: str,
    assay: str,
    depth_imbalance: bool = False,
    spatial_lodo: bool = False,
) -> set[str]:
    """The pre-fit set describes available diagnostics, not obligations on E2."""
    if axis_b_class not in _AXES or phase not in {"pre_fit", "post_fit"}:
        raise ValueError("Unknown inference class or probe phase")
    if phase == "pre_fit":
        return {"FP-COMP", "FP-STAB"} if axis_b_class in {"B2", "B7"} else {"FP-COMP"}
    probes = {"FP-NULL"}
    if axis_b_class in _LODO or (axis_b_class == "B8" and spatial_lodo):
        probes.add("FP-LODO")
    if axis_b_class in _AMBIENT and _assay(assay) in _SINGLE:
        probes.add("FP-AMBIENT")
    if axis_b_class == "B8" or depth_imbalance:
        probes.add("FP-DEPTH")
    if axis_b_class in {"B1", "B10"}:
        probes.add("FP-COMP")
    if axis_b_class in {"B3", "B6"}:
        probes.add("FP-STAB")
    return probes


class _Infeasible(ValueError):
    """An evaluation could not yield a discriminating scientific conclusion."""


def _need(condition, reason):
    if not condition:
        raise _Infeasible(reason)


def _number(value):
    if isinstance(value, bool) or not isinstance(value, (float, int)):
        raise ValueError("Expected a numeric measurement")
    if not math.isfinite(value):
        raise ValueError("Nonfinite probe measurement")
    return float(value)


def _prob(value):
    p = _number(value)
    if not 0 <= p <= 1:
        raise ValueError("Probability outside [0,1]")
    return p


def _key(value):
    if not isinstance(value, str) or not value.strip():
        raise ValueError("A nonempty measurement identifier is required")
    return value


def _fit(rows):
    fits = {}
    _need(rows, "missing_fit_rows")
    for row in rows:
        feature = _key(row["feature_id"])
        if feature in fits:
            raise ValueError("Duplicate fit feature")
        _need(
            row.get("q_value") is not None and row.get("log2fc") is not None,
            "incomplete_feature_estimates",
        )
        q = _prob(row["q_value"])
        if "p_value" in row and _prob(row["p_value"]) > q:
            raise ValueError("p-value exceeds q-value")
        fits[feature] = (_number(row["log2fc"]), q, row.get("dispersion"))
    return fits


def _matched(full, rows):
    reduced = _fit(rows)
    _need(full.keys() == reduced.keys(), "refit_feature_universe_mismatch")
    return reduced


def _roster(rows):
    if not rows:
        raise ValueError("Missing frozen biological-unit roster")
    members = [(_key(r["unit_id"]), _key(r["arm"])) for r in rows]
    if len(members) != len(set(members)):
        raise ValueError("Duplicate donor-arm pair in frozen roster")
    return set(members)


def _arms(units, reason="insufficient_df_for_lodo"):
    arms = defaultdict(set)
    for unit, arm in _roster(units):
        arms[arm].add(unit)
    _need(len(arms) >= 2, reason)
    return arms


def _sha(value):
    if not isinstance(value, str) or not re.fullmatch("[0-9a-f]{64}", value):
        raise ValueError("A frozen fit digest is required")
    return value


def _table_rows(rows, scale):
    """Normalize an accepted numeric table, preserving failed estimates as missing."""
    normalized = []
    for row in rows:
        feature = next(
            (
                _key(row[k])
                for k in ("hypothesis_id", "feature_id", "gene_id")
                if k in row
            ),
            None,
        )
        if not feature or row.get("estimate_status", "estimated") != "estimated":
            raise ValueError("Per-donor refit lacks a fitted hypothesis")
        effect = row.get("log2fc", row.get("effect"))
        p, q = _prob(row["p_value"]), _prob(row["q_value"])
        if scale and scale not in row and {"dispersion", "variance"} & row.keys():
            raise ValueError("Refit uses an incompatible dispersion measure")
        raw = row.get(scale)
        variance = None if raw is None else _number(raw)
        if p > q or (variance is not None and variance < 0):
            raise ValueError("Invalid per-donor estimate")
        normalized.append(
            {
                "feature_id": feature,
                "log2fc": _number(effect),
                "p_value": p,
                "q_value": q,
                "dispersion": variance,
            }
        )
    _fit(normalized)
    return normalized


def assemble_lodo_refits(*, full_fit: dict, donor_fits: list[dict]) -> dict:
    """Assemble separately authenticated fits of the same frozen estimand.

    Each input cites its retained receipt. The caller resolves receipt identities
    and numerical tables through its custody authority before invoking this adapter.
    This function checks estimand, omission membership, feature universe, numeric
    scale, and completeness across those accepted outputs.
    """
    primary_sha = _sha(full_fit["receipt_sha256"])
    estimand = _sha(full_fit["estimand_sha256"])
    members = _roster(full_fit["units"])
    donors = {donor for donor, arm in members}
    primary = full_fit["rows"]
    _need(primary, "missing_fit_rows")
    scale = next(
        (
            k
            for k in ("dispersion", "variance")
            if any(row.get(k) is not None for row in primary)
        ),
        None,
    )
    full = _table_rows(primary, scale)
    refits = []
    receipts = {primary_sha}
    omissions = set()
    for fit in donor_fits:
        donor = _key(fit["omitted_unit"])
        sha = _sha(fit["receipt_sha256"])
        if sha in receipts or donor in omissions or donor not in donors:
            raise ValueError("Duplicate or foreign donor fit")
        if (
            fit["primary_fit_sha256"] != primary_sha
            or fit["estimand_sha256"] != estimand
        ):
            raise ValueError("Changed primary fit or frozen estimand")
        expected = {pair for pair in members if pair[0] != donor}
        if _roster(fit["units"]) != expected:
            raise ValueError("Refit changes a retained donor or arm")
        rows = _table_rows(fit["rows"], scale)
        if {r["feature_id"] for r in rows} != {r["feature_id"] for r in full}:
            raise ValueError("Refit feature universe differs from primary")
        receipts.add(sha)
        omissions.add(donor)
        refits.append(
            {
                "omitted_unit": donor,
                "unit_ids": sorted(donors - {donor}),
                "rows": rows,
                "receipt_sha256": sha,
            }
        )
    _need(omissions == donors, "missing_lodo_refits")
    return {
        "units": full_fit["units"],
        "full": full,
        "refits": refits,
        "dispersion_measure": scale,
        "primary_fit_sha256": primary_sha,
    }


def _rho(left, right):
    if len(left) != len(right):
        raise ValueError("Unaligned measurement vectors")
    if min(len(set(left)), len(set(right))) < 2:
        return None
    return float(stats.spearmanr(left, right).statistic)


def _fdr(policy):
    value = _prob(policy.get("fdr", 0.05))
    if not 0 < value < 1:
        raise ValueError("A frozen FDR between zero and one is required")
    return value


def _checked_refits(data, donors, full):
    seen = set()
    for row in data.get("refits", []):
        omitted = _key(row["omitted_unit"])
        if omitted in seen or omitted not in donors:
            raise ValueError("Repeated or foreign omitted unit")
        remaining = row["unit_ids"]
        _need(
            len(remaining) == len(donors) - 1 and set(remaining) == donors - {omitted},
            "incorrect_lodo_refit_membership",
        )
        seen.add(omitted)
        yield omitted, _matched(full, row["rows"])
    _need(seen == donors, "missing_lodo_refits")


def _reverse(full, reduced, fdr):
    unmasked = [g for g in full if reduced[g][1] <= fdr]
    supported = []
    for g in unmasked:
        before, after = full[g][2], reduced[g][2]
        _need(
            before is not None and after is not None, "missing_reverse_lodo_dispersion"
        )
        before, after = _number(before), _number(after)
        if min(before, after) < 0:
            raise ValueError("Negative dispersion")
        if before > 0 and before >= 2 * after:
            supported.append(g)
    return len(unmasked), len(supported)


def _donor_metrics(full, reduced, discoveries, fdr):
    n = len(discoveries)
    metrics = {
        "rank_spearman": _rho([full[g][0] for g in full], [reduced[g][0] for g in full])
    }
    if not n:
        unmasked, masked = _reverse(full, reduced, fdr)
        return {**metrics, "unmasked": unmasked, "dispersion_supported": masked}
    flipped = [g for g in discoveries if full[g][0] * reduced[g][0] < 0]
    return {
        **metrics,
        "loss_count": sum(reduced[g][1] > fdr for g in discoveries),
        "sign_concordance": sum(
            (full[g][0] > 0) - (full[g][0] < 0)
            == (reduced[g][0] > 0) - (reduced[g][0] < 0)
            for g in discoveries
        )
        / n,
        "sign_flip_count": len(flipped),
        "sign_flip_hold": 10 * len(flipped) > n
        or (n <= 10 and any(abs(full[g][0]) >= 0.5 for g in flipped)),
    }


def _lodo(data, policy):
    arms = _arms(data.get("units", []))
    donors = set.union(*arms.values())
    _need(
        len(donors) >= 4 and min(map(len, arms.values())) >= 3,
        "insufficient_df_for_lodo",
    )
    full = _fit(data.get("full"))
    fdr = _fdr(policy)
    hits = [g for g in full if full[g][1] <= fdr]
    refits = _checked_refits(data, donors, full)
    metrics = {d: _donor_metrics(full, rows, hits, fdr) for d, rows in refits}
    result = {
        "n_units": len(donors),
        "n_discoveries": len(hits),
        "by_unit": {unit: metrics[unit] for unit in sorted(metrics)[:100]},
        "unit_rows_omitted": max(0, len(metrics) - 100),
    }
    if "primary_fit_sha256" in data:
        sources = {r["omitted_unit"]: _sha(r["receipt_sha256"]) for r in data["refits"]}
        result.update(
            primary_fit_sha256=_sha(data["primary_fit_sha256"]),
            donor_fit_receipts_sha256=canonical_sha256(sources),
            dispersion_measure=data.get("dispersion_measure"),
        )
    if not hits:
        masked = any(m["dispersion_supported"] for m in metrics.values())
        warning = ["single_donor_masking_warning"] if masked else []
        return (
            result,
            warning if policy.get("promote_masking_warning") is True else [],
            warning if policy.get("warn_single_donor_masking", True) else [],
        )
    ordered = sorted(m["loss_count"] for m in metrics.values())
    worst, other = ordered[-1], median(ordered[:-1])
    n = len(hits)
    result.update(worst_loss=worst / n, median_other_loss=other / n)
    collapse = 2 * worst > n and (
        4 * (worst - other) >= n or (len(donors) >= 8 and 5 * other < n)
    )
    holds = (
        ["single_donor_driven_signal"]
        if collapse or any(m["sign_flip_hold"] for m in metrics.values())
        else []
    )
    advisory = len(donors) < 8 and 2 * worst > n and 4 * (worst - other) < n
    if advisory and policy.get("promote_small_n_lodo_power_sensitivity") is True:
        holds.append("small_n_lodo_power_sensitivity")
    warn = advisory and policy.get("warn_small_n_lodo_power_sensitivity", True)
    return result, holds, ["small_n_lodo_power_sensitivity"] if warn else []


def _retention(data, policy):
    groups: dict[str, dict[str, float]] = defaultdict(dict)
    for row in data.get("retention", []):
        retained, total = row["retained"], row["total"]
        if (
            type(retained) is not int
            or type(total) is not int
            or not 0 <= retained <= total
        ):
            raise ValueError("Invalid QC cell counts")
        _need(total > 0, "empty_retention_unit")
        arm, donor = _key(row["arm"]), _key(row["unit_id"])
        if donor in groups[arm]:
            raise ValueError("Repeated donor-arm QC counts")
        groups[arm][donor] = retained / total
    _need(len(groups) == 2, "requires_two_qc_arms")
    left, right = groups.values()
    _need(min(len(left), len(right)) >= 2, "insufficient_qc_units")
    overlap = left.keys() & right.keys()
    if overlap:
        _need(left.keys() == right.keys(), "partially_paired_qc_design")
        deltas = [v - right[k] for k, v in left.items()]
        method = "paired_wilcoxon"
        p = float(stats.wilcoxon(deltas).pvalue) if any(deltas) else 1.0
    else:
        n_assignments = math.comb(len(left) + len(right), len(left))
        method = "donor_permutation" if n_assignments <= 10000 else "mann_whitney"
        if len(set(left.values()) | set(right.values())) == 1:
            p = 1.0
        else:
            p = float(
                stats.mannwhitneyu(
                    list(left.values()),
                    list(right.values()),
                    method=stats.PermutationMethod(n_resamples=n_assignments)
                    if method == "donor_permutation"
                    else "asymptotic",
                ).pvalue
            )
    return (
        {
            "retention_p_value": p,
            "test": method,
            "unit_counts": {a: len(g) for a, g in groups.items()},
        },
        (["differential_qc_retention_bias"] if p < 0.05 else []),
        [],
    )


def _ambient(data, policy):
    profile = data.get("empty_droplet_counts")
    if data.get("raw_droplet_matrix_available") is False:
        if profile:
            raise ValueError("Frozen droplet inventory contradicts measured profile")
        raise _Infeasible("missing_raw_droplet_matrix")
    _need(profile, "missing_ambient_profile_evidence")
    full = _fit(data["full"])
    _need(set(profile) == full.keys(), "ambient_feature_universe_mismatch")
    if any(type(n) is not int or n < 0 for n in profile.values()):
        raise ValueError("Invalid empty-droplet counts")
    _need(sum(profile.values()) > 0, "empty_ambient_profile")
    fdr = _fdr(policy)
    hits = {g for g in full if full[g][1] <= fdr}
    cutoff = sorted(profile.values(), reverse=True)[math.ceil(0.1 * len(full)) - 1]
    high = {g for g, n in profile.items() if n >= cutoff and n > 0}
    table = [
        [len(hits & high), len(hits - high)],
        [len(high - hits), len(full.keys() - (high | hits))],
    ]
    enrich = float(stats.fisher_exact(table, alternative="greater").pvalue)
    masks = ["ambient_adjusted", "tight_doublet"]
    if _assay(data["assay"]) in _NUCLEAR:
        masks.append("tight_nuclear")
    stability = {}
    collapsed = False
    for mask in masks:
        _need(mask in data, "missing_" + mask + "_refit")
        adjusted = _matched(full, data[mask])
        retained = sum(adjusted[g][1] <= fdr for g in hits)
        stability[mask] = {
            "retained": retained,
            "top_retention": retained / len(hits) if hits else None,
            "effect_correlation": _rho(
                [full[g][0] for g in full], [adjusted[g][0] for g in full]
            ),
        }
        collapsed |= bool(hits and retained == 0)
    return (
        {
            "empty_droplet_enrichment_p": enrich,
            "n_discoveries": len(hits),
            "mask_comparisons": stability,
        },
        (["ambient_or_doublet_confounded"] if collapsed or enrich < 0.05 else []),
        [],
    )


def _conditioned(data, policy, *, depth):
    full = _fit(data["full"])
    adjusted = _matched(full, data.get("conditioned"))
    fdr = _fdr(policy)
    hits = [g for g in full if full[g][1] <= fdr]
    obs = data.get("observations", [])
    roster = _roster(data.get("units"))
    observed = [(_key(r.get("unit_id")), _key(r.get("arm"))) for r in obs]
    if len(observed) != len(roster) or set(observed) != roster:
        raise ValueError(
            "Covariate observations must match the entire frozen donor-arm roster"
        )
    for row in obs:
        expression = row.get("expression")
        if not isinstance(expression, dict) or expression.keys() != full.keys():
            raise ValueError("Observed hypotheses differ from the frozen fit")
        for value in expression.values():
            _number(value)
    _need(len({u for u, a in roster}) >= 3, "insufficient_covariate_observations")
    key = "library_size" if depth else "cell_fraction"
    x = [_number(r[key]) if depth else _prob(r[key]) for r in obs]
    if depth and x and min(x) <= 0:
        raise ValueError("Nonpositive library size")
    metrics, confounded, undefined = {}, [], []

    for g in hits:
        corr = _rho(x, [_number(r["expression"][g]) for r in obs])
        if corr is None:
            undefined.append(g)
            continue
        if len(metrics) < 20:
            metrics[g] = corr
        if abs(corr) > 0.6 and adjusted[g][1] > fdr:
            confounded.append(g)
    _need(not undefined or confounded, "unidentifiable_covariate_association")
    code = "capture_depth_confounded" if depth else "composition_confounded_expression"
    return (
        {
            "n_discoveries": len(hits),
            "feature_spearman_preview": metrics,
            "n_undefined_associations": len(undefined),
            "observed_donor_arm_pairs": len(observed),
            "n_lost_correlated_hits": len(confounded),
            "lost_correlated_hits_preview": confounded[:20],
        },
        ([code] if confounded else []),
        [],
    )


def _stability(data, policy, *, pre):
    alternatives = data.get("alternatives")
    _need(alternatives, "missing_stability_alternatives")
    if pre:
        baseline = data.get("target_membership")
        _need(baseline and any(baseline.values()), "missing_target_population")
        similarity = {}
        for name, members in alternatives.items():
            _need(baseline.keys() == members.keys(), "unstable_measurement_universe")
            if any(
                type(b) is not bool for m in (baseline, members) for b in m.values()
            ):
                raise ValueError("Expected target membership for each cell")
            shared = sum(baseline[c] and members[c] for c in members)
            similarity[name] = shared / sum(baseline[c] or members[c] for c in members)
        unstable = min(similarity.values()) < _prob(
            policy.get("min_target_jaccard", 0.5)
        )
        metrics = {"target_jaccard": similarity}
    else:
        full = _fit(data["full"])
        hits = [g for g in full if full[g][1] <= _fdr(policy)]
        reversals = {}
        for name, rows in alternatives.items():
            reduced = _matched(full, rows)
            reversals[name] = sum(full[g][0] * reduced[g][0] < 0 for g in hits)
        unstable = any(reversals.values())
        metrics = {"reversed_effects": reversals}
    return metrics, ["representation_or_reference_unstable"] if unstable else [], []


def _control_values(data, policy):
    family = data.get("control_family")
    results = data.get("control_results")
    _need(family and results, "missing_identified_control_results")
    by_test = {}
    for row in family:
        test, control = _key(row["test_id"]), _key(row["control_id"])
        if test in by_test:
            raise ValueError("Duplicate test in frozen control family")
        by_test[test] = control
    values = {}
    for row in results:
        test, control = _key(row["test_id"]), _key(row["control_id"])
        if test in values or by_test.get(test) != control:
            raise ValueError("Unregistered or repeated control-test relation")
        values[test] = _prob(row["p_value"])
    _need(by_test.keys() == values.keys(), "incomplete_control_family_evidence")
    if full := data.get("full"):
        primary = {_key(r.get("feature_id", r.get("hypothesis_id"))): r for r in full}
        if len(primary) != len(full) or any(
            test not in primary or _prob(primary[test]["p_value"]) != p
            for test, p in values.items()
        ):
            raise ValueError(
                "Control test differs from the authenticated primary output"
            )
    n_controls = len(set(by_test.values()))
    if "min_controls" in policy:
        minimum = policy["min_controls"]
        if type(minimum) is not int or minimum < 1:
            raise ValueError("Invalid frozen control minimum")
        _need(n_controls >= minimum, "insufficient_control_family_evidence")
    return values.values(), {
        "scope": "observed_control_family",
        "n_controls": n_controls,
        "control_family_sha256": canonical_sha256(by_test),
    }


def _exchangeability(units):
    arms = _arms(units, "unsupported_permutation_design")
    _need(len(arms) == 2, "unsupported_permutation_design")
    a, b = (arms[key] for key in sorted(arms))
    _need(not a.intersection(b), "requires_blocked_permutations")
    explicit = any("exchangeability_block" in row for row in units)
    blocks = defaultdict(set)
    for row in units:
        block = _key(row.get("exchangeability_block")) if explicit else "all"
        blocks[block].add(row["unit_id"])
    sizes = {block: len(a & members) for block, members in blocks.items()}
    possible = math.prod(
        math.comb(len(members), sizes[block]) for block, members in blocks.items()
    )
    _need(possible >= 20, "insufficient_label_permutations")
    return a | b, blocks, sizes, possible


def _permutation_values(data):
    donors, blocks, sizes, possible = _exchangeability(data.get("units"))
    tests = [_key(v) for v in data.get("permutation_family", [])]
    _need(tests, "missing_permutation_test_family")
    if len(set(tests)) != len(tests):
        raise ValueError("Duplicate permutation test identity")
    assignments = set()
    values = []
    for row in data.get("permutations", []):
        allocation = row["arm_a_units"]
        key = frozenset(_key(u) for u in allocation)
        if len(key) != len(allocation) or key in assignments or not key <= donors:
            raise ValueError("Repeated or foreign donor permutation assignment")
        if any(len(key & members) != sizes[block] for block, members in blocks.items()):
            raise ValueError("Permutation changes a frozen exchangeability block")
        p = row["p_values"]
        if set(tests) != p.keys():
            raise ValueError("Incomplete permutation hypothesis family")
        assignments.add(key)
        values.extend(_prob(p[test]) for test in tests)
    _need(len(assignments) >= 20, "incomplete_permutation_evidence")
    return values, {
        "scope": "observed_permutation_family",
        "n_assignments": len(assignments),
        # Keep the ledger serializable even for very large cohorts.
        "possible_assignments": possible if possible.bit_length() < 512 else None,
        "possible_assignments_at_least_20": True,
        "n_exchangeability_blocks": len(blocks),
        "n_tests_per_assignment": len(tests),
    }


def _null(data, policy):
    source = data.get("null_source")
    _need(
        source in {"negative_control", "non_targeting_control", "donor_permutation"},
        "missing_null_controls",
    )
    if "null_p_values" in data:
        raise ValueError(
            "Anonymous null p-values cannot identify controls or assignments"
        )
    values, details = (
        _permutation_values(data)
        if source == "donor_permutation"
        else _control_values(data, policy)
    )
    alpha = _prob(policy.get("nominal_level", 0.05))
    if not 0 < alpha < 1:
        raise ValueError("Null calibration requires a positive nominal level below one")
    ceiling = _prob(policy.get("null_ceiling", 0.075))
    rate = sum(p <= alpha for p in values) / len(values)
    return (
        {
            "null_source": source,
            "n": len(values),
            "nominal_level": alpha,
            "ceiling": ceiling,
            "rejection_rate": rate,
            **details,
        },
        ["null_inflation_detected"] if rate > ceiling else [],
        [],
    )


def execute_probe(
    probe_id: str, *, phase: str, axis_b_class: str, data: dict, policy: dict
) -> dict:
    """Evaluate an applicable probe on data already bound to accepted artifacts."""
    available = applicable_probes(
        phase=phase,
        axis_b_class=axis_b_class,
        assay=data.get("assay", ""),
        depth_imbalance=True,
        spatial_lodo=axis_b_class == "B8" and probe_id == "FP-LODO",
    )
    if (
        phase == "pre_fit"
        and {
            "full",
            "conditioned",
            "refits",
            "null_p_values",
            "control_results",
            "permutations",
        }
        & data.keys()
    ):
        raise ValueError(
            "Target-contrast measurements are forbidden before the frozen fit"
        )
    if probe_id not in available:
        raise ValueError("Probe outside its designated phase or inference class")
    kernels = {"FP-LODO": _lodo, "FP-AMBIENT": _ambient, "FP-NULL": _null}
    reason = None
    try:
        if probe_id == "FP-COMP" and phase == "pre_fit":
            metrics, holds, advisories = _retention(data, policy)
        elif probe_id == "FP-DEPTH" and axis_b_class == "B8" and "sections" in data:
            metrics, holds, advisories = _spatial_depth(data, policy)
        elif probe_id in {"FP-DEPTH", "FP-COMP"}:
            metrics, holds, advisories = _conditioned(
                data, policy, depth=probe_id == "FP-DEPTH"
            )
        elif probe_id == "FP-STAB":
            metrics, holds, advisories = _stability(
                data, policy, pre=phase == "pre_fit"
            )
        else:
            metrics, holds, advisories = kernels[probe_id](data, policy)
        conclusion = "supported" if holds else "weakened"
        if advisories and not holds:
            conclusion = "inconclusive"
    except _Infeasible as exc:
        conclusion, reason, metrics, holds, advisories = (
            "inconclusive",
            str(exc),
            {},
            [],
            [],
        )
    return {
        "probe_id": probe_id,
        "phase": phase,
        "conclusion": conclusion,
        "infeasibility_reason": reason,
        "hold_codes": holds,
        "advisories": advisories,
        "metrics": metrics,
    }


def rank_agreement(snapshots):
    """Two consecutive comparisons from three current, ordered ranked outputs."""
    if len(snapshots) != 3:
        return []
    pairs = []
    for before, after in zip(snapshots[:-1], snapshots[1:], strict=True):
        left, right = (s["top"][:100] for s in (before, after))
        if any(len(s) != len(set(s)) for s in (left, right)):
            raise ValueError("Duplicate feature in ranked output")
        common = set(left) & set(right)
        if len(common) < 2 or set(before["unknowns"]) != set(after["unknowns"]):
            return []
        # Ranks on the intersection. Avoid floating point rounding at rho = 1.
        rank = {f: i for i, f in enumerate(f for f in left if f in common)}
        d2 = sum(
            (i - rank[f]) ** 2 for i, f in enumerate(f for f in right if f in common)
        )
        n = len(common)
        pairs.append(
            {
                "jaccard": n / len(set(left) | set(right)),
                "spearman": 1 - 6 * d2 / (n * (n * n - 1)),
                "new_threats": sorted(set(after["threats"]) - set(before["threats"])),
                "unknowns": after["unknowns"],
            }
        )
    return pairs


def s4_advisory(*, epistemic_state, phase, snapshots, researcher_continues=False):
    if (
        phase != "pre_fit"
        or epistemic_state not in {"E2", "E3"}
        or researcher_continues
    ):
        return None
    return evaluate_stopping(
        {
            "epistemic_state": epistemic_state,
            "exploratory": True,
            "iterations": rank_agreement(snapshots),
        }
    )


def _spatial_depth(data, policy):
    """Evaluate collapse of matched gene calls within each section."""
    fdr = _fdr(policy)
    holds = []
    missing = 0
    tested = 0
    seen = set()
    for section in data["sections"]:
        key = (_key(section["donor_id"]), _key(section["section_id"]))
        if key in seen:
            raise ValueError("duplicate spatial fit section")
        seen.add(key)
        before, after = (
            section["sparkx_unadjusted"],
            section["sparkx_depth_conditioned"],
        )
        rho = section["gene_depth_correlations"]
        if not before or before.keys() != after.keys() or before.keys() != rho.keys():
            raise ValueError("unmatched paired spatial feature family")
        for gene, row in before.items():
            left, right = row["q_value"], after[gene]["q_value"]
            if left is None or right is None:
                missing += 1
                continue
            tested += 1
            if _prob(left) <= fdr and _prob(right) > fdr:
                if rho[gene] is None:
                    missing += 1
                    continue
                corr = _number(rho[gene])
                if abs(corr) > 1:
                    raise ValueError("invalid depth correlation")
                if abs(corr) > 0.6:
                    holds.append([*key, gene, corr])
    _need(holds or (tested and not missing), "incomplete_spatial_depth_estimates")
    return (
        {
            "lost_correlated_hits_preview": holds[:20],
            "n_lost_correlated_hits": len(holds),
            "n_missing": missing,
            "n_tested": tested,
        },
        ["capture_depth_confounded"] if holds else [],
        [],
    )


def spatial_probe_inputs(result):
    """Extract paired section fits and whole-donor refits."""
    if result.get("schema") == "devbench.spatial-svg/1":
        return {"FP-DEPTH": {"sections": result["sections"]}}
    if not result.get("group_fit"):
        return {}
    rep = result["replication"]
    if not rep["group_comparison_eligible"]:
        raise ValueError("comparative fit exceeds donor scope")
    sections = rep["sections_by_donor"]

    def rows(items):
        return [
            {
                "feature_id": r["endpoint"],
                "log2fc": r["effect"],
                "p_value": r["p"],
                "q_value": r["q"],
                "dispersion": r["variance"],
            }
            for r in items
        ]

    refits = []
    for fit in result["lodo_refits"]:
        omitted = fit["omitted_donor"]
        if sorted(fit["omitted_sections"]) != sorted(sections[omitted]):
            raise ValueError("partial donor deletion")
        refits.append(
            {
                "omitted_unit": omitted,
                "unit_ids": fit["retained_donors"],
                "rows": rows(fit["group_fit"]),
            }
        )
    return {
        "FP-LODO": {
            "units": [{"unit_id": d, "arm": a} for d, a in rep["donor_arms"].items()],
            "full": rows(result["group_fit"]),
            "refits": refits,
        }
    }


def spatial_probes(result):
    return [
        execute_probe(
            probe, phase="post_fit", axis_b_class="B8", data=data, policy={"fdr": 0.05}
        )
        for probe, data in spatial_probe_inputs(result).items()
    ]
