"""Donor-level propeller cell-type composition testing."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any, Literal

import numpy as np
from scipy import stats

from devharness.bio.multiplicity import adjust_probabilities


def _safe_welch_ttest(a: np.ndarray, b: np.ndarray) -> tuple[float | None, float | None]:
    """Warning-free Welch t-test returning (None, None) when both arms have zero variance."""
    n_a, n_b = int(a.size), int(b.size)
    if n_a < 2 or n_b < 2:
        return None, None
    mean_a = float(np.mean(a))
    mean_b = float(np.mean(b))
    var_a = float(np.sum((a - mean_a) ** 2)) / float(n_a - 1)
    var_b = float(np.sum((b - mean_b) ** 2)) / float(n_b - 1)
    tol = 1e-24 * max(1.0, mean_a * mean_a + mean_b * mean_b)
    if var_a <= tol:
        var_a = 0.0
    if var_b <= tol:
        var_b = 0.0
    vn_a = var_a / float(n_a)
    vn_b = var_b / float(n_b)
    se_sq = vn_a + vn_b
    if se_sq <= 0.0 or not math.isfinite(se_sq):
        return None, None
    denom = (vn_a * vn_a) / float(n_a - 1) + (vn_b * vn_b) / float(n_b - 1)
    if denom <= 0.0 or not math.isfinite(denom):
        return None, None
    df = (se_sq * se_sq) / denom
    if df <= 0.0 or not math.isfinite(df):
        return None, None
    t_val = (mean_a - mean_b) / math.sqrt(se_sq)
    p_val = float(2.0 * stats.t.sf(abs(t_val), df=df))
    if not (math.isfinite(t_val) and math.isfinite(p_val)):
        return None, None
    return float(t_val), float(min(1.0, max(0.0, p_val)))


def run_scrna_propeller(
    donor_cluster_counts: np.ndarray,
    cluster_names: Sequence[str],
    donor_arms: Sequence[str],
    *,
    numerator: str,
    denominator: str,
    transform: Literal["logit", "asin"] = "logit",
    donor_ids: Sequence[str] | None = None,
) -> dict[str, Any]:
    """Donor-level cell-type composition test (logit or arcsin-sqrt transformed proportions)."""
    if numerator == denominator:
        raise ValueError("numerator and denominator must be distinct")
    if donor_ids is not None:
        if len(donor_ids) != len(donor_arms) or len(set(donor_ids)) != len(donor_ids):
            raise ValueError("donor_ids must align with donor_arms and contain unique units")
    counts = np.asarray(donor_cluster_counts, dtype=float)
    if (
        counts.ndim != 2
        or counts.shape[0] != len(donor_arms)
        or counts.shape[1] != len(cluster_names)
    ):
        raise ValueError("donor_cluster_counts shape mismatch")
    if np.any(np.isinf(counts)):
        raise ValueError("donor_cluster_counts cannot contain infinite values")
    finite_entries = np.isfinite(counts)
    if np.any(counts[finite_entries] < 0.0):
        raise ValueError("donor_cluster_counts must be nonnegative")

    arm_arr = np.asarray([str(x) for x in donor_arms])
    num_mask = arm_arr == numerator
    den_mask = arm_arr == denominator
    if min(int(num_mask.sum()), int(den_mask.sum())) < 2:
        raise ValueError("Propeller test requires >= 2 biological units per arm")

    row_totals = counts.sum(axis=1)
    row_valid = np.all(finite_entries, axis=1) & (row_totals > 0.0)

    transformed = np.full_like(counts, np.nan, dtype=float)
    if np.any(row_valid):
        valid_counts = counts[row_valid]
        totals = valid_counts.sum(axis=1, keepdims=True)
        props = valid_counts / totals
        if transform == "asin":
            transformed[row_valid] = np.arcsin(np.sqrt(np.clip(props, 0.0, 1.0)))
        else:
            clipped = np.clip((valid_counts + 0.5) / (totals + 1.0), 1e-6, 1.0 - 1e-6)
            transformed[row_valid] = np.log(clipped / (1.0 - clipped))

    rows: list[dict[str, Any]] = []
    p_vals: list[float | None] = []
    for idx, cname in enumerate(cluster_names):
        a = transformed[num_mask & row_valid, idx]
        b = transformed[den_mask & row_valid, idx]
        stat, p_val = _safe_welch_ttest(a, b)
        eff = (
            float(a.mean() - b.mean())
            if (p_val is not None and a.size > 0 and b.size > 0)
            else None
        )
        if eff is not None and not math.isfinite(eff):
            eff = None
            stat = None
            p_val = None
        rows.append(
            {
                "cluster": str(cname),
                "status": "estimated" if p_val is not None else "failed",
                "effect": eff,
                "t_stat": stat,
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
