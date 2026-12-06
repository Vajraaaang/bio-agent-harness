"""Perturbation NTC calibration diagnostics, donor permutation tests, and propeller composition."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any, Literal

import numpy as np
from scipy import stats

from devharness.bio.multiplicity import adjust_probabilities


def ntc_diagnostics(
    ntc_p_values: Sequence[float],
    *,
    alpha: float = 0.05,
) -> dict[str, Any]:
    """Compute lambda_GC, Kolmogorov/DKW uniform-null gap, and conservative calibration status."""
    arr = np.asarray(ntc_p_values, dtype=float)
    if arr.size < 10 or not np.all(np.isfinite(arr)) or np.any((arr < 0.0) | (arr > 1.0)):
        raise ValueError("Need >= 10 finite NTC p-values in [0, 1]")
    chi2_vals = stats.chi2.isf(np.clip(arr, 1e-300, 1.0), df=1)
    lambda_gc = float(np.median(chi2_vals) / stats.chi2.ppf(0.5, df=1))
    sorted_p = np.sort(arr)
    n = len(sorted_p)
    empirical_cdf = np.arange(1, n + 1, dtype=float) / n
    dkw_eps = math.sqrt(math.log(2.0 / 0.05) / (2.0 * n))
    max_inflation = float(np.max(empirical_cdf - sorted_p))
    return {
        "n_ntc": n,
        "lambda_gc": lambda_gc,
        "dkw_max_inflation": max_inflation,
        "dkw_threshold": dkw_eps,
        "calibrated": bool(max_inflation <= dkw_eps and lambda_gc <= 1.25),
        "tail_rejection_rate": float(np.mean(arr <= alpha)),
    }


def donor_permutation_contrast(
    donor_values_num: Sequence[float],
    donor_values_den: Sequence[float],
    *,
    n_resamples: int = 1999,
    seed: int = 0,
) -> dict[str, Any]:
    """Exact two-sided donor-level permutation test on biological unit summaries."""
    a = np.asarray(donor_values_num, dtype=float)
    b = np.asarray(donor_values_den, dtype=float)
    if min(len(a), len(b)) < 2:
        raise ValueError("Donor permutation contrast requires >= 2 units per arm")
    res = stats.permutation_test(
        (a, b),
        lambda x, y: float(np.mean(x) - np.mean(y)),
        permutation_type="independent",
        n_resamples=n_resamples,
        rng=np.random.default_rng(seed),
    )
    return {
        "effect": float(res.statistic),
        "p_value": float(res.pvalue),
        "n_donors_num": int(len(a)),
        "n_donors_den": int(len(b)),
    }


def run_scrna_propeller(
    donor_cluster_counts: np.ndarray,
    cluster_names: Sequence[str],
    donor_arms: Sequence[str],
    *,
    numerator: str,
    denominator: str,
    transform: Literal["logit", "asin"] = "logit",
) -> dict[str, Any]:
    """Donor-level cell-type composition test (logit or arcsin-sqrt transformed proportions)."""
    counts = np.asarray(donor_cluster_counts, dtype=float)
    if counts.shape[0] != len(donor_arms) or counts.shape[1] != len(cluster_names):
        raise ValueError("donor_cluster_counts shape mismatch")
    totals = np.maximum(counts.sum(axis=1, keepdims=True), 1.0)
    props = counts / totals
    if transform == "asin":
        transformed = np.arcsin(np.sqrt(np.clip(props, 0.0, 1.0)))
    else:
        clipped = np.clip((counts + 0.5) / (totals + 1.0), 1e-6, 1.0 - 1e-6)
        transformed = np.log(clipped / (1.0 - clipped))

    arm_arr = np.asarray([str(x) for x in donor_arms])
    num_mask = arm_arr == numerator
    den_mask = arm_arr == denominator
    if min(int(num_mask.sum()), int(den_mask.sum())) < 2:
        raise ValueError("Propeller test requires >= 2 biological units per arm")

    rows: list[dict[str, Any]] = []
    p_vals: list[float | None] = []
    for idx, cname in enumerate(cluster_names):
        a = transformed[num_mask, idx]
        b = transformed[den_mask, idx]
        stat, p = stats.ttest_ind(a, b, equal_var=False)
        eff = float(a.mean() - b.mean())
        p_val = float(p) if np.isfinite(p) else None
        rows.append(
            {
                "cluster": str(cname),
                "effect": eff,
                "t_stat": float(stat) if np.isfinite(stat) else None,
                "p_value": p_val,
                "q_value": None,
            }
        )
        p_vals.append(p_val)
    q_vals = adjust_probabilities(p_vals, method="BH")
    for r, q in zip(rows, q_vals, strict=True):
        r["q_value"] = q
    return {
        "kernel_id": "scrna_propeller",
        "transform": transform,
        "clinical_release_allowed": False,
        "rows": rows,
    }
