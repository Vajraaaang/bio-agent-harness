"""Quantitative post-fit falsification probes (FP-LODO, FP-COMP, FP-AMBIENT, FP-DEPTH, FP-NULL)."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from statistics import median
from typing import Any

import numpy as np
from scipy import stats


def _fit_map(rows: Sequence[Mapping[str, Any]]) -> dict[str, tuple[float, float]]:
    out: dict[str, tuple[float, float]] = {}
    for r in rows:
        status = str(r.get("status", "estimated"))
        if status != "estimated":
            continue
        fid = str(r["feature_id"])
        eff = float(r["effect"])
        q = float(r["q_value"])
        if not (math.isfinite(eff) and math.isfinite(q)) or not 0.0 <= q <= 1.0:
            raise ValueError(
                "Falsification probe rows must have finite effect and q_value in [0,1]"
            )
        out[fid] = (eff, q)
    return out


def run_lodo_probe(
    primary_rows: Sequence[Mapping[str, Any]],
    donor_leaveout_rows: Mapping[str, Sequence[Mapping[str, Any]]],
    *,
    fdr: float = 0.05,
) -> dict[str, Any]:
    """FP-LODO: test whether primary discoveries collapse when leaving out a single donor."""
    if len(donor_leaveout_rows) < 3:
        return {"probe": "FP-LODO", "status": "inconclusive", "holds": []}
    primary = _fit_map(primary_rows)
    if not primary:
        return {"probe": "FP-AMBIENT", "status": "inconclusive", "holds": []}
    hits = {g for g, (_, q) in primary.items() if q <= fdr}
    if not hits:
        return {"probe": "FP-LODO", "status": "passed", "holds": [], "n_hits": 0}

    losses: list[int] = []
    sign_flips = False
    for donor_id, rows in donor_leaveout_rows.items():
        _ = donor_id
        sub = _fit_map(rows)
        retained = {g for g in hits if g in sub and sub[g][1] <= fdr}
        losses.append(len(hits - retained))
        flipped = sum(1 for g in retained if (sub[g][0] * primary[g][0]) < 0.0)
        if 10 * flipped > len(hits):
            sign_flips = True
    worst = max(losses)
    med_other = float(median(sorted(losses)[:-1]))
    n = len(hits)
    collapse = (2 * worst > n) and (
        4 * (worst - med_other) >= n or (len(losses) >= 8 and 5 * med_other < n)
    )
    holds: list[str] = []
    if collapse or sign_flips:
        holds.append("single_donor_driven_signal")
    return {
        "probe": "FP-LODO",
        "status": "failed" if holds else "passed",
        "holds": holds,
        "n_hits": n,
        "worst_loss_fraction": worst / n,
        "median_other_loss_fraction": med_other / n,
    }


def run_ambient_probe(
    primary_rows: Sequence[Mapping[str, Any]],
    empty_droplet_counts: Mapping[str, int],
    *,
    ambient_adjusted_rows: Sequence[Mapping[str, Any]] | None = None,
    fdr: float = 0.05,
) -> dict[str, Any]:
    """FP-AMBIENT: Fisher enrichment of DE hits in top 10% empty-droplet genes."""
    primary = _fit_map(primary_rows)
    if set(empty_droplet_counts) != set(primary):
        raise ValueError("Ambient profile genes must match primary tested universe")
    if not primary:
        return {"probe": "FP-AMBIENT", "status": "inconclusive", "holds": []}
    hits = {g for g, (_, q) in primary.items() if q <= fdr}
    counts_sorted = sorted(empty_droplet_counts.values(), reverse=True)
    cutoff = counts_sorted[max(0, math.ceil(0.1 * len(primary)) - 1)]
    high_amb = {g for g, c in empty_droplet_counts.items() if c >= cutoff and c > 0}
    table = [
        [len(hits & high_amb), len(hits - high_amb)],
        [len(high_amb - hits), len(primary.keys() - (high_amb | hits))],
    ]
    enrich_p = float(stats.fisher_exact(table, alternative="greater").pvalue)
    holds: list[str] = []
    if enrich_p < 0.05 and len(hits & high_amb) > 0:
        holds.append("ambient_rna_enrichment")
    concordance = None
    if ambient_adjusted_rows is not None:
        adj = _fit_map(ambient_adjusted_rows)
        adj_hits = {
            g for g in hits if g in adj and adj[g][1] <= fdr and adj[g][0] * primary[g][0] > 0
        }
        concordance = len(adj_hits) / len(hits) if hits else 1.0
        if hits and concordance < 0.5:
            holds.append("ambient_adjusted_concordance_collapse")
    return {
        "probe": "FP-AMBIENT",
        "status": "failed" if holds else "passed",
        "holds": holds,
        "fisher_p_value": enrich_p,
        "ambient_concordance": concordance,
    }


def run_depth_probe(
    primary_rows: Sequence[Mapping[str, Any]],
    library_depths: Sequence[float],
    group_labels: Sequence[str],
    *,
    fdr: float = 0.05,
) -> dict[str, Any]:
    """FP-DEPTH: check correlation between library depth and target arm."""
    if len(library_depths) != len(group_labels) or len(library_depths) < 4:
        return {"probe": "FP-DEPTH", "status": "inconclusive", "holds": []}
    primary = _fit_map(primary_rows)
    hits = [g for g, (_, q) in primary.items() if q <= fdr]
    unique_groups = sorted(set(group_labels))
    if len(unique_groups) != 2:
        return {"probe": "FP-DEPTH", "status": "inconclusive", "holds": []}
    binary = np.asarray([1.0 if g == unique_groups[1] else 0.0 for g in group_labels], dtype=float)
    depths = np.asarray(library_depths, dtype=float)
    if not np.all(np.isfinite(depths)):
        return {"probe": "FP-DEPTH", "status": "inconclusive", "holds": []}
    if np.ptp(depths) == 0.0:
        rho = 0.0
    else:
        rho = float(stats.spearmanr(depths, binary).statistic)
        if not math.isfinite(rho):
            rho = 0.0
    holds = ["library_depth_confounding"] if (abs(rho) > 0.6 and len(hits) > 0) else []
    return {
        "probe": "FP-DEPTH",
        "status": "failed" if holds else "passed",
        "holds": holds,
        "spearman_rho": rho,
    }


def run_null_probe(null_p_values: Sequence[float], *, alpha: float = 0.05) -> dict[str, Any]:
    """FP-NULL: check empirical rejection rate on negative-control or permuted-donor p-values."""
    if not 0.0 < alpha < 1.0:
        raise ValueError("alpha must be strictly between 0 and 1")
    if len(null_p_values) < 20:
        return {"probe": "FP-NULL", "status": "inconclusive", "holds": []}
    arr = np.asarray(null_p_values, dtype=float)
    if not np.all(np.isfinite(arr)) or np.any((arr < 0.0) | (arr > 1.0)):
        raise ValueError("Null probe p-values must be finite in [0, 1]")
    rej_rate = float(np.mean(arr <= alpha))
    max_allowed = max(1.5 * alpha, alpha + 0.025)
    holds = ["null_calibration_inflation"] if rej_rate > max_allowed else []
    return {
        "probe": "FP-NULL",
        "status": "failed" if holds else "passed",
        "holds": holds,
        "alpha": alpha,
        "max_allowed_rejection_rate": max_allowed,
        "empirical_rejection_rate": rej_rate,
    }


def _safe_logit_welch_p(l0: np.ndarray, l1: np.ndarray) -> float | None:
    """Warning-free Welch t-test on logit proportions (handling constant arms cleanly)."""
    n0, n1 = int(l0.size), int(l1.size)
    if n0 < 2 or n1 < 2:
        return None
    m0 = float(np.mean(l0))
    m1 = float(np.mean(l1))
    v0 = float(np.sum((l0 - m0) ** 2)) / float(n0 - 1)
    v1 = float(np.sum((l1 - m1) ** 2)) / float(n1 - 1)
    tol = 1e-24 * max(1.0, m0 * m0 + m1 * m1)
    if v0 <= tol:
        v0 = 0.0
    if v1 <= tol:
        v1 = 0.0
    vn0 = v0 / float(n0)
    vn1 = v1 / float(n1)
    se_sq = vn0 + vn1
    if se_sq <= 0.0 or not math.isfinite(se_sq):
        return 0.0 if abs(m0 - m1) > 1e-12 else 1.0
    denom = (vn0 * vn0) / float(n0 - 1) + (vn1 * vn1) / float(n1 - 1)
    if denom <= 0.0 or not math.isfinite(denom):
        return None
    df = (se_sq * se_sq) / denom
    if df <= 0.0 or not math.isfinite(df):
        return None
    pval = float(2.0 * stats.t.sf(abs(m0 - m1) / math.sqrt(se_sq), df=df))
    return float(min(1.0, max(0.0, pval))) if math.isfinite(pval) else None


def run_composition_probe(
    donor_proportions: Mapping[str, Mapping[str, Sequence[float]]],
    *,
    alpha: float = 0.05,
) -> dict[str, Any]:
    """FP-COMP: test whether cell-type composition shifts sharply across compared arms."""
    arms = sorted(donor_proportions.keys())
    if len(arms) != 2:
        return {"probe": "FP-COMP", "status": "inconclusive", "holds": []}
    a0, a1 = arms[0], arms[1]
    clusters = sorted(set(donor_proportions[a0].keys()) & set(donor_proportions[a1].keys()))
    if not clusters:
        return {"probe": "FP-COMP", "status": "inconclusive", "holds": []}
    p_vals: list[float] = []
    min_p = 1.0
    shifted_clusters: list[str] = []
    for cname in clusters:
        raw0 = np.asarray(donor_proportions[a0][cname], dtype=float)
        raw1 = np.asarray(donor_proportions[a1][cname], dtype=float)
        if (
            not np.all(np.isfinite(raw0))
            or not np.all(np.isfinite(raw1))
            or np.any((raw0 < 0.0) | (raw0 > 1.0))
            or np.any((raw1 < 0.0) | (raw1 > 1.0))
        ):
            raise ValueError("Composition probe proportions must be finite and in [0, 1]")
        v0 = np.clip(raw0, 1e-4, 1.0 - 1e-4)
        v1 = np.clip(raw1, 1e-4, 1.0 - 1e-4)
        if v0.size < 2 or v1.size < 2:
            continue
        l0 = np.log(v0 / (1.0 - v0))
        l1 = np.log(v1 / (1.0 - v1))
        fp = _safe_logit_welch_p(l0, l1)
        if fp is not None:
            p_vals.append(fp)
            if fp < min_p:
                min_p = fp
            if fp <= alpha:
                shifted_clusters.append(cname)
    if not p_vals:
        return {"probe": "FP-COMP", "status": "inconclusive", "holds": []}
    q_vals = stats.false_discovery_control(np.asarray(p_vals, dtype=float), method="bh")
    min_q = float(np.min(q_vals))
    holds = ["cell_type_composition_confounding"] if min_q <= alpha else []
    return {
        "probe": "FP-COMP",
        "status": "failed" if holds else "passed",
        "holds": holds,
        "min_q_value": min_q,
        "min_p_value": min_p,
        "shifted_clusters": shifted_clusters,
    }
