"""ORA hypergeometric enrichment, QR/SVD network checks, and calibrated pathway scoring."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np
from scipy.stats import hypergeom
from scipy.stats import t as t_dist

from devharness.bio.multiplicity import adjust_probabilities


def ora_enrichment(
    selected_genes: set[str],
    tested_universe: set[str],
    gene_sets: Mapping[str, set[str]],
    *,
    min_set_size: int = 3,
) -> list[dict[str, Any]]:
    """Exact one-sided hypergeometric ORA with full tested-universe custody and BH."""
    if not tested_universe or not selected_genes.issubset(tested_universe):
        raise ValueError("selected_genes must be a subset of nonempty tested_universe")
    n_pop = len(tested_universe)
    n_draw = len(selected_genes)
    rows: list[dict[str, Any]] = []
    p_vals: list[float | None] = []
    for set_id in sorted(gene_sets):
        members = gene_sets[set_id] & tested_universe
        k_set = len(members)
        if k_set < min_set_size:
            continue
        overlap = len(selected_genes & members)
        p = float(hypergeom.sf(overlap - 1, n_pop, k_set, n_draw)) if overlap > 0 else 1.0
        rows.append(
            {
                "pathway_id": set_id,
                "universe_size": n_pop,
                "set_size": k_set,
                "overlap": overlap,
                "p_value": p,
                "q_value": None,
            }
        )
        p_vals.append(p)
    q_vals = adjust_probabilities(p_vals, method="BH")
    for r, q in zip(rows, q_vals, strict=True):
        r["q_value"] = q
    return rows


def pathway_ulm_activity(
    stats_vector: np.ndarray,
    gene_ids: Sequence[str],
    regulon_weights: Mapping[str, Mapping[str, float]],
    *,
    min_set_size: int = 3,
) -> list[dict[str, Any]]:
    """Univariate/multivariate linear pathway activity using QR/SVD and Student-t calibration."""
    y = np.asarray(stats_vector, dtype=float)
    if y.shape != (len(gene_ids),) or not np.isfinite(y).all():
        raise ValueError("stats_vector must be finite and aligned with gene_ids")
    gene_idx = {g: i for i, g in enumerate(gene_ids)}
    n = len(gene_ids)
    if n < 5:
        raise ValueError("At least 5 genes required for pathway linear regression")

    rows: list[dict[str, Any]] = []
    p_vals: list[float | None] = []
    for source in sorted(regulon_weights):
        weights_map = regulon_weights[source]
        w = np.zeros(n, dtype=float)
        for g, weight in weights_map.items():
            if g in gene_idx:
                w[gene_idx[g]] = float(weight)
        if np.count_nonzero(w) < max(1, int(min_set_size)) or np.ptp(w) == 0.0:
            continue
        x = np.column_stack((np.ones(n, dtype=float), w))
        # Use QR / lstsq rather than unstable normal-equation matrix inversion inv(X.T @ X).
        q, r = np.linalg.qr(x, mode="reduced")
        if np.linalg.matrix_rank(x) < 2:
            continue
        beta = np.linalg.solve(r, q.T @ y)
        resid = y - x @ beta
        df = n - 2
        s2 = float(np.dot(resid, resid)) / df
        r_inv = np.linalg.solve(r, np.eye(2))
        se_slope = float(np.sqrt(max(1e-18, s2 * float(np.dot(r_inv[1], r_inv[1])))))
        t_stat = float(beta[1] / se_slope)
        p = float(2.0 * t_dist.sf(abs(t_stat), df=df))
        rows.append(
            {
                "source": source,
                "activity_score": float(t_stat),
                "slope": float(beta[1]),
                "se": se_slope,
                "p_value": p,
                "q_value": None,
            }
        )
        p_vals.append(p)
    q_vals = adjust_probabilities(p_vals, method="BH")
    for r_item, q_val in zip(rows, q_vals, strict=True):
        r_item["q_value"] = q_val
    return rows


def network_design_diagnostics(matrix: np.ndarray) -> dict[str, Any]:
    """Pivoted-QR / SVD rank and condition-number diagnostic for regulatory design inputs."""
    arr = np.asarray(matrix, dtype=float)
    if arr.ndim != 2 or not arr.size or not np.isfinite(arr).all():
        raise ValueError("Design matrix must be nonempty, 2D, and finite")
    svals = np.linalg.svd(arr, compute_uv=False)
    rank = int(np.linalg.matrix_rank(arr))
    cond = float(svals[0] / svals[-1]) if svals[-1] > 0 else float("inf")
    return {
        "rank": rank,
        "columns": int(arr.shape[1]),
        "condition_number": cond if np.isfinite(cond) else None,
    }
