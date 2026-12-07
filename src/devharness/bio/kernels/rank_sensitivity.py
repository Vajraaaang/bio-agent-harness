"""Rank-based sensitivity tests: Wilcoxon, Van Elteren, and QR Freedman-Lane permutation."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import Any

import numpy as np
from scipy import stats

from devharness.bio.multiplicity import adjust_probabilities

_MIN_UNITS = 6
_MAX_UNITS = 4096
_MIN_ARM = 3
_MAX_PERMUTATIONS = 4095


@dataclass(frozen=True)
class RankSensitivityPlan:
    """Frozen design and permutation schedule for rank-based sensitivity checks."""

    method: str
    n_units: int
    numerator: str
    denominator: str
    seed: int
    permutations: int
    strata_count: int
    numeric_covariate_count: int
    target: np.ndarray = field(repr=False, compare=False)
    groups: tuple[np.ndarray, ...] = field(repr=False, compare=False)
    q_nuisance: np.ndarray | None = field(default=None, repr=False, compare=False)
    contrast: np.ndarray | None = field(default=None, repr=False, compare=False)
    weights: np.ndarray | None = field(default=None, repr=False, compare=False)
    perm_indices: np.ndarray | None = field(default=None, repr=False, compare=False)


def _build_strata_and_covariates(
    strata: Sequence[str] | None,
    covariates: np.ndarray | None,
    n_units: int,
) -> tuple[tuple[np.ndarray, ...], np.ndarray]:
    if strata is None:
        groups: tuple[np.ndarray, ...] = (np.arange(n_units),)
    else:
        grouped: dict[str, list[int]] = {}
        for idx, s in enumerate(strata):
            grouped.setdefault(str(s), []).append(idx)
        groups = tuple(np.asarray(idxs, dtype=np.intp) for idxs in grouped.values())

    num_cov = np.empty((n_units, 0), dtype=float)
    if covariates is not None:
        raw = np.asarray(covariates, dtype=float)
        if raw.ndim == 1:
            raw = raw[:, None]
        if raw.shape[0] != n_units or not np.isfinite(raw).all():
            raise ValueError("Covariates must be finite and aligned with units")
        num_cov = raw - raw.mean(axis=0)
        norm = np.linalg.norm(num_cov, axis=0)
        num_cov = num_cov / np.where(norm > 0, norm, 1.0)
    return groups, num_cov


def prepare_rank_sensitivity(
    conditions: Sequence[str],
    unit_ids: Sequence[str],
    *,
    numerator: str,
    denominator: str,
    strata: Sequence[str] | None = None,
    covariates: np.ndarray | None = None,
    permutations: int = 999,
    seed: int = 0,
) -> RankSensitivityPlan:
    """Build a rank-sensitivity plan (Wilcoxon, Van Elteren, or QR Freedman-Lane)."""
    if not _MIN_UNITS <= len(conditions) <= _MAX_UNITS or len(unit_ids) != len(conditions):
        raise ValueError("Rank sensitivity requires 6 to 4096 aligned biological units")
    if len(set(unit_ids)) != len(unit_ids):
        raise ValueError("Rank sensitivity requires unique declared biological-unit labels")
    if set(conditions) != {numerator, denominator} or numerator == denominator:
        raise ValueError("Rank sensitivity requires exactly numerator and denominator conditions")
    if not 19 <= permutations <= _MAX_PERMUTATIONS:
        raise ValueError("Permutations must be in [19, 4095]")

    target = np.asarray(conditions) == numerator
    if min(int(target.sum()), int((~target).sum())) < _MIN_ARM:
        raise ValueError("Rank sensitivity requires at least 3 biological units per arm")

    groups, num_cov = _build_strata_and_covariates(strata, covariates, len(target))

    if strata is None and covariates is None:
        return RankSensitivityPlan(
            "wilcoxon", len(target), numerator, denominator, seed, 0, 0, 0, target, groups
        )
    if (
        strata is not None
        and covariates is None
        and all(_MIN_ARM <= int(target[g].sum()) <= len(g) - _MIN_ARM for g in groups)
    ):
        return RankSensitivityPlan(
            "van_elteren",
            len(target),
            numerator,
            denominator,
            seed,
            0,
            len(groups),
            0,
            target,
            groups,
        )

    samples = len(target)
    nuisance_cols = len(groups) + num_cov.shape[1]
    if samples <= nuisance_cols + 1:
        raise ValueError("No residual degrees of freedom for Freedman-Lane permutation")
    nuisance = np.zeros((samples, nuisance_cols), dtype=float)
    for col, grp in enumerate(groups):
        nuisance[grp, col] = 1.0 / np.sqrt(len(grp))
    nuisance[:, len(groups) :] = num_cov
    full = np.column_stack((nuisance, target.astype(float) / np.linalg.norm(target.astype(float))))
    if np.linalg.matrix_rank(full) != full.shape[1] or np.linalg.cond(full) > 1000.0:
        raise ValueError(
            "Rank sensitivity nuisance+condition design is rank-deficient or ill-conditioned"
        )

    q_nuis = np.linalg.qr(nuisance, mode="reduced")[0]
    contrast = target.astype(float) - q_nuis @ (q_nuis.T @ target.astype(float))
    rng = np.random.Generator(np.random.PCG64(seed))
    weights = np.empty((permutations, samples), dtype=float)
    perm_indices = np.arange(samples, dtype=np.intp)[None, :].repeat(permutations, axis=0)
    for row_idx in range(permutations):
        for grp in groups:
            perm_g = rng.permutation(grp)
            perm_indices[row_idx, grp] = perm_g
            weights[row_idx, perm_g] = contrast[grp]

    return RankSensitivityPlan(
        "freedman_lane",
        samples,
        numerator,
        denominator,
        seed,
        permutations,
        len(groups) if strata is not None else 0,
        num_cov.shape[1],
        target,
        groups,
        q_nuis,
        contrast,
        weights,
        perm_indices,
    )


def run_rank_sensitivity(
    plan: RankSensitivityPlan,
    matrix: np.ndarray,
    gene_ids: Sequence[str],
) -> list[dict[str, Any]]:
    """Run rank-based sensitivity test across genes (rows) x units (cols) with exact BH."""
    vals = np.asarray(matrix, dtype=float)
    if vals.shape != (len(gene_ids), plan.n_units):
        raise ValueError("Matrix shape must match (len(gene_ids), n_units)")

    n_genes = len(gene_ids)
    p_arr = np.full(n_genes, np.nan, dtype=float)
    eff_arr = np.full(n_genes, np.nan, dtype=float)

    row_finite = np.all(np.isfinite(vals), axis=1)
    row_nonconst = np.zeros(n_genes, dtype=bool)
    if np.any(row_finite):
        fin_vals = vals[row_finite]
        row_nonconst[row_finite] = np.any(fin_vals != fin_vals[:, :1], axis=1)
    valid_idx = np.flatnonzero(row_finite & row_nonconst)

    if valid_idx.size > 0 and plan.method in ("wilcoxon", "van_elteren"):
        sub_vals = vals[valid_idx]
        score = np.zeros(valid_idx.size, dtype=float)
        variance = np.zeros(valid_idx.size, dtype=float)
        weighted_pairs = 0.0
        for indices in plan.groups:
            t_mask = plan.target[indices]
            total = len(indices)
            pairs = float(t_mask.sum() * (~t_mask).sum())
            weight = 1.0 / (total + 1.0) if plan.method == "van_elteren" else 1.0
            centered = stats.rankdata(sub_vals[:, indices], axis=1) - (total + 1.0) / 2.0
            score += weight * centered[:, t_mask].sum(axis=1)
            variance += (
                weight**2 * pairs / (total * max(1, total - 1)) * np.sum(centered**2, axis=1)
            )
            weighted_pairs += weight * pairs
        valid = variance > 0.0
        continuity = 0.5 if plan.method == "wilcoxon" else 0.0
        abs_score = np.maximum(np.abs(score[valid]) - continuity, 0.0)
        p_sub = np.full(valid_idx.size, np.nan, dtype=float)
        p_sub[valid] = 2.0 * stats.norm.sf(abs_score / np.sqrt(variance[valid]))
        eff_sub = np.where(valid, score / weighted_pairs, np.nan)
        p_arr[valid_idx] = p_sub
        eff_arr[valid_idx] = eff_sub
    elif valid_idx.size > 0:
        assert plan.q_nuisance is not None
        assert plan.contrast is not None
        assert plan.perm_indices is not None
        sub_vals = vals[valid_idx]
        ranks = stats.rankdata(sub_vals, axis=1)
        resid = ranks - (ranks @ plan.q_nuisance) @ plan.q_nuisance.T
        contrast_norm2 = float(np.sum(plan.contrast**2))
        resid_norm2 = np.sum(resid**2, axis=1)
        non_degen = resid_norm2 > 1e-12
        if np.any(non_degen):
            active_idx = valid_idx[non_degen]
            resid_a = resid[non_degen]
            resid_norm2_a = resid_norm2[non_degen]
            obs = resid_a @ plan.contrast
            df_res = max(1, plan.n_units - plan.q_nuisance.shape[1] - 1)
            rss = np.maximum(1e-12, resid_norm2_a - (obs**2) / contrast_norm2)
            t_obs = np.abs(obs) / np.sqrt(rss / df_res)
            exceed = np.zeros(active_idx.size, dtype=np.int64)
            for perm_row in plan.perm_indices:
                p_resid = resid_a[:, perm_row]
                proj_q = p_resid @ plan.q_nuisance
                mz_pe_norm2 = np.maximum(1e-12, resid_norm2_a - np.sum(proj_q**2, axis=1))
                perm_num = p_resid @ plan.contrast
                rss_perm = np.maximum(1e-12, mz_pe_norm2 - (perm_num**2) / contrast_norm2)
                t_perm = np.abs(perm_num) / np.sqrt(rss_perm / df_res)
                exceed += (t_perm >= (t_obs - 1e-10)).astype(np.int64)
            p_arr[active_idx] = (exceed + 1.0) / (plan.permutations + 1.0)
            eff_arr[active_idx] = obs / (contrast_norm2 * plan.n_units)

    p_list: list[float | None] = [float(p) if np.isfinite(p) else None for p in p_arr]
    q_list = adjust_probabilities(p_list, method="BH")
    out: list[dict[str, Any]] = []
    for gid, eff, p, q in zip(gene_ids, eff_arr, p_list, q_list, strict=True):
        out.append(
            {
                "feature_id": gid,
                "status": "estimated" if p is not None else "failed",
                "effect": float(eff) if (p is not None and np.isfinite(eff)) else None,
                "p_value": p,
                "q_value": q,
            }
        )
    return out
