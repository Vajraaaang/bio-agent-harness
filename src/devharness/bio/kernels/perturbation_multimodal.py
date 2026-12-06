"""Donor-level propeller cell-type composition testing."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal

import numpy as np
from scipy import stats

from devharness.bio.multiplicity import adjust_probabilities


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
