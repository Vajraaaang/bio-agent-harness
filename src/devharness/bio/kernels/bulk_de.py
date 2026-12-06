"""Unified bulk DE kernel: NB-IRLS, 2D tximport offsets, PyDESeq2 parametric, Gaussian OLS."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any, Literal

import numpy as np
import pandas as pd
from patsy import dmatrix
from scipy.special import gammaln
from scipy.stats import chi2
from scipy.stats import f as f_dist
from scipy.stats import t as t_dist

from devharness.bio.design import require_design_condition
from devharness.bio.kernels.nb_irls import DenseDesign, FixedEffectDesign, fit_statsmodels_nb
from devharness.bio.kernels.normalization import calibrate_dispersions
from devharness.bio.kernels.streaming_rle import streaming_median_ratio_factors
from devharness.bio.multiplicity import adjust_probabilities


def _estimate_mom_dispersions(
    counts: np.ndarray,
    design: Any,
    design_mat: np.ndarray,
    offset: np.ndarray,
) -> np.ndarray:
    """Design-conditioned residual Pearson MoM dispersions with empirical-Bayes shrinkage."""
    n_genes, n_samples = counts.shape
    n_params = design_mat.shape[1]
    df_resid = max(1, n_samples - n_params)
    # Initial Poisson-regime IRLS pass gives design-adjusted mu without arm-pooling inflation.
    init_fit = fit_statsmodels_nb(design, counts, np.full(n_genes, 1e-3), offset)
    off_2d = offset if offset.ndim == 2 else offset[None, :]
    lin = design.predict(init_fit.params) + off_2d
    mu_hat = np.where(
        init_fit.converged[:, None] & np.isfinite(lin),
        np.maximum(np.exp(np.clip(lin, -20.0, 20.0)), 1e-6),
        np.nan,
    )
    q, _ = np.linalg.qr(design_mat, mode="reduced")
    leverage = np.sum(q**2, axis=1)
    dof_weights = np.maximum(1.0 - leverage, 1e-3)
    num = np.sum((counts - mu_hat) ** 2 - dof_weights[None, :] * mu_hat, axis=1)
    den = np.sum(dof_weights[None, :] * (mu_hat**2), axis=1)
    raw = num / np.maximum(den, 1e-12)
    raw_clipped = np.clip(np.where(np.isfinite(raw), raw, 0.05), 1e-4, 10.0)
    alpha_prior = float(np.median(raw_clipped)) if n_genes > 0 else 0.05
    df_prior = 10.0
    shrunk = (df_resid * raw_clipped + df_prior * alpha_prior) / (df_resid + df_prior)
    return np.clip(shrunk, 1e-4, 10.0)


def _nb_llf_per_gene(counts: np.ndarray, mu: np.ndarray, alpha: np.ndarray) -> np.ndarray:
    inv = 1.0 / np.maximum(alpha[:, None], 1e-8)
    mu_safe = np.maximum(mu, 1e-12)
    with np.errstate(divide="ignore", invalid="ignore"):
        ll = (
            counts * np.log(mu_safe)
            - (counts + inv) * np.log(mu_safe + inv)
            + inv * np.log(inv)
            + gammaln(counts + inv)
            - gammaln(inv)
            - gammaln(counts + 1.0)
        )
    return np.asarray(np.sum(ll, axis=1), dtype=float)


def _gaussian_fit(
    values: np.ndarray, design: np.ndarray, contrast: np.ndarray
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """Streaming OLS + nested F-test for continuous normalized expression matrices."""
    n_samples, n_params = design.shape
    df_resid = n_samples - n_params
    if df_resid <= 0:
        raise ValueError("Gaussian OLS requires positive residual degrees of freedom")
    q, r = np.linalg.qr(design, mode="reduced")
    beta = np.linalg.solve(r, q.T @ values.T).T
    fitted = beta @ design.T
    rss = np.sum((values - fitted) ** 2, axis=1)
    s2 = rss / df_resid
    cov_base = np.linalg.inv(design.T @ design)
    c_var = float(contrast @ cov_base @ contrast)
    se = np.sqrt(np.maximum(s2 * c_var, 0.0))
    eff = beta @ contrast
    crit = float(t_dist.ppf(0.975, df_resid))
    t_stat = np.where(se > 0.0, eff / se, 0.0)
    p = 2.0 * t_dist.sf(np.abs(t_stat), df_resid)
    lower = eff - crit * se
    upper = eff + crit * se
    return eff, se, lower, upper, p


def _nb_de_matrix(
    counts: np.ndarray,
    design_df: pd.DataFrame,
    target_col: str,
    *,
    effective_lengths: np.ndarray | None = None,
    alpha_fdr: float = 0.05,
    use_pydeseq2: bool = False,
) -> dict[str, Any]:
    design_mat = np.asarray(design_df, dtype=float)
    require_design_condition(design_mat)
    cols = list(design_df.columns)
    target_idx = cols.index(target_col)
    contrast = np.zeros(len(cols), dtype=float)
    contrast[target_idx] = 1.0

    # Filter all-zero rows from estimation while preserving BH denominator option if needed
    row_sums = counts.sum(axis=1)
    expressed = row_sums > 0
    if not np.any(expressed):
        raise ValueError("All features have zero total counts")

    sub_counts = counts[expressed]
    if effective_lengths is not None:
        eff_sub = effective_lengths[expressed]
        if (
            eff_sub.shape != sub_counts.shape
            or np.any(eff_sub <= 0)
            or not np.isfinite(eff_sub).all()
        ):
            raise ValueError("effective_lengths must be strictly positive and finite")
        # 2D tximport-style log-effective-length normalization centered per gene + library size.
        log_len = np.log(eff_sub)
        log_len -= log_len.mean(axis=1, keepdims=True)
        norm_counts = sub_counts / np.exp(log_len)
        factors, norm_info = streaming_median_ratio_factors(
            lambda: [norm_counts], sub_counts.shape[1]
        )
        offset = np.log(factors)[None, :] + log_len
        norm_method = "tximport_2d_rle_offset"
    else:
        factors, norm_info = streaming_median_ratio_factors(
            lambda: [sub_counts], sub_counts.shape[1]
        )
        offset = np.log(factors)
        norm_method = str(norm_info["method"])

    nb_design = FixedEffectDesign.from_design(design_df) or DenseDesign(design_mat)
    fit_type_used = "nb_irls_eb"
    alpha_vec = _estimate_mom_dispersions(sub_counts, nb_design, design_mat, offset)
    if use_pydeseq2 and effective_lengths is None and len(sub_counts) >= 2:
        try:
            sub_genes = [f"g{i}" for i in range(len(sub_counts))]
            cal = calibrate_dispersions(
                sub_counts, sub_genes, design_df, design_df, fit_type="parametric", strict=False
            )
            alpha_vec = np.asarray(cal["dispersions"], dtype=float)
            fit_type_used = str(cal["trend_type"])
        except Exception:
            fit_type_used = "mean_fallback"
    batch = fit_statsmodels_nb(nb_design, sub_counts, alpha_vec, offset)

    # Fit reduced design (without target) so complete-separation markers get finite LRT p.
    red_df = design_df.drop(columns=[target_col])
    red_design = DenseDesign(np.asarray(red_df, dtype=float))
    red_batch = fit_statsmodels_nb(red_design, sub_counts, alpha_vec, offset)

    effects: list[float | None] = []
    ses: list[float | None] = []
    lowers: list[float | None] = []
    uppers: list[float | None] = []
    p_vals: list[float | None] = []
    statuses: list[str] = []

    log2_inv = 1.0 / math.log(2.0)
    crit = float(t_dist.ppf(0.975, max(1, sub_counts.shape[1] - design_mat.shape[1])))

    # Compute group means for bounded separation log2FC fallback when one arm is all zero.
    target_vals = design_mat[:, target_idx]
    mask_hi = target_vals > np.median(target_vals)
    mask_lo = ~mask_hi

    for idx in range(len(sub_counts)):
        off_row = offset[idx] if offset.ndim == 2 else offset
        g_res = batch[idx]
        norm_row = sub_counts[idx] / factors
        mean_hi = float(np.mean(norm_row[mask_hi]))
        mean_lo = float(np.mean(norm_row[mask_lo]))
        separated = (mean_hi == 0.0) != (mean_lo == 0.0)

        if bool(batch.converged[idx]) and not separated and np.isfinite(g_res.params).all():
            eff = float(g_res.params[target_idx]) * log2_inv
            cov = g_res.covariance
            se_raw = float(cov[target_idx, target_idx])
            if np.isfinite(se_raw) and 0.0 < se_raw < 1e4:
                se = math.sqrt(se_raw) * log2_inv
                wald = g_res.f_test(contrast)
                p = float(wald.pvalue) if np.isfinite(wald.pvalue) else None
                if p is not None:
                    effects.append(eff)
                    ses.append(se)
                    lowers.append(eff - crit * se)
                    uppers.append(eff + crit * se)
                    p_vals.append(p)
                    statuses.append("estimated")
                    continue

        # Exact 1-df arm MLE when IRLS fails to converge under complete separation.
        scale_row = np.exp(off_row)
        rate_hi = max(
            1e-12,
            float(sub_counts[idx][mask_hi].sum()) / max(1e-12, float(scale_row[mask_hi].sum())),
        )
        rate_lo = max(
            1e-12,
            float(sub_counts[idx][mask_lo].sum()) / max(1e-12, float(scale_row[mask_lo].sum())),
        )
        bounded_eff = math.log2(rate_hi / rate_lo)
        if bool(red_batch.converged[idx]):
            r_res = red_batch[idx]
            mu_red = np.exp(red_design.predict(r_res.params[None, :])[0] + off_row)
            ll_red = float(
                _nb_llf_per_gene(
                    sub_counts[idx : idx + 1], mu_red[None, :], alpha_vec[idx : idx + 1]
                )[0]
            )
            if bool(batch.converged[idx]):
                mu_full = np.exp(nb_design.predict(g_res.params[None, :])[0] + off_row)
            else:
                mu_full = np.where(mask_hi, scale_row * rate_hi, scale_row * rate_lo)
            ll_full = float(
                _nb_llf_per_gene(
                    sub_counts[idx : idx + 1], mu_full[None, :], alpha_vec[idx : idx + 1]
                )[0]
            )
            lr = max(0.0, 2.0 * (ll_full - ll_red))
            p_lr = float(chi2.sf(lr, 1))
            if math.isfinite(p_lr):
                effects.append(bounded_eff)
                ses.append(None)
                lowers.append(None)
                uppers.append(None)
                p_vals.append(p_lr)
                statuses.append("estimated")
                continue

        effects.append(None)
        ses.append(None)
        lowers.append(None)
        uppers.append(None)
        p_vals.append(None)
        statuses.append("failed")

    q_vals = adjust_probabilities(p_vals, method="BH")
    return {
        "expressed_mask": expressed,
        "effects": effects,
        "ses": ses,
        "lowers": lowers,
        "uppers": uppers,
        "p_values": p_vals,
        "q_values": q_vals,
        "statuses": statuses,
        "normalization": norm_method,
        "fit_type": fit_type_used,
        "alpha_fdr": alpha_fdr,
        "df_resid": sub_counts.shape[1] - design_mat.shape[1],
        "f_dist_ref": str(f_dist.name),
    }


def run_bulk_de(
    counts: np.ndarray,
    gene_ids: Sequence[str],
    metadata: pd.DataFrame,
    *,
    formula: str,
    target_term: str,
    measurement_class: Literal[
        "raw_integer_counts",
        "length_scaled_expected_counts",
        "ambient_adjusted_counts",
        "continuous_normalized",
    ] = "raw_integer_counts",
    effective_lengths: np.ndarray | None = None,
    fdr: float = 0.05,
    use_pydeseq2: bool = False,
) -> dict[str, Any]:
    """Run audited bulk DE on counts, tximport expected counts, or continuous data."""
    arr = np.asarray(counts, dtype=float)
    if arr.shape != (len(gene_ids), len(metadata)):
        raise ValueError("counts shape must match (len(gene_ids), len(metadata))")
    if not np.isfinite(arr).all():
        raise ValueError("Bulk DE input matrix contains non-finite entries")
    rhs = formula.strip().removeprefix("~").strip()
    design_df = dmatrix("~ " + rhs, metadata, return_type="dataframe")
    if target_term not in design_df.columns:
        matching = [
            c
            for c in design_df.columns
            if c.startswith((f"{target_term}[", f"C({target_term})")) or c == target_term
        ]
        if len(matching) != 1:
            raise ValueError(
                f"Ambiguous or missing target term '{target_term}' in {list(design_df.columns)}"
            )
        target_col = matching[0]
    else:
        target_col = target_term

    if measurement_class == "continuous_normalized":
        design_mat = np.asarray(design_df, dtype=float)
        require_design_condition(design_mat)
        contrast = np.zeros(design_mat.shape[1], dtype=float)
        contrast[list(design_df.columns).index(target_col)] = 1.0
        eff, se, lower, upper, p_arr = _gaussian_fit(arr, design_mat, contrast)
        p_list: list[float | None] = [float(p) if np.isfinite(p) else None for p in p_arr]
        q_list = adjust_probabilities(p_list, method="BH")
        rows = [
            {
                "feature_id": gid,
                "status": "estimated" if p is not None else "failed",
                "effect": float(e) if p is not None else None,
                "se": float(s) if p is not None else None,
                "lower": float(lo) if p is not None else None,
                "upper": float(hi) if p is not None else None,
                "p_value": p,
                "q_value": q,
            }
            for gid, e, s, lo, hi, p, q in zip(
                gene_ids, eff, se, lower, upper, p_list, q_list, strict=True
            )
        ]
        return {
            "kernel_id": "bulk_de",
            "model": "gaussian_ols",
            "normalization": "documented_continuous",
            "design_columns": list(design_df.columns),
            "clinical_release_allowed": False,
            "rows": rows,
        }

    if np.any(arr < 0):
        raise ValueError("Count models require nonnegative counts")
    res = _nb_de_matrix(
        arr,
        design_df,
        target_col,
        effective_lengths=effective_lengths,
        alpha_fdr=fdr,
        use_pydeseq2=use_pydeseq2,
    )
    expressed_indices = list(np.flatnonzero(res["expressed_mask"]))
    rows_out: list[dict[str, Any]] = [
        {
            "feature_id": gid,
            "status": "filtered",
            "effect": None,
            "se": None,
            "lower": None,
            "upper": None,
            "p_value": None,
            "q_value": None,
        }
        for gid in gene_ids
    ]
    for pos, idx in enumerate(expressed_indices):
        rows_out[int(idx)] = {
            "feature_id": gene_ids[int(idx)],
            "status": res["statuses"][pos],
            "effect": res["effects"][pos],
            "se": res["ses"][pos],
            "lower": res["lowers"][pos],
            "upper": res["uppers"][pos],
            "p_value": res["p_values"][pos],
            "q_value": res["q_values"][pos],
        }
    return {
        "kernel_id": "bulk_de",
        "model": "negative_binomial_irls_lrt",
        "fit_type": res["fit_type"],
        "normalization": res["normalization"],
        "design_columns": list(design_df.columns),
        "df_resid": res["df_resid"],
        "clinical_release_allowed": False,
        "rows": rows_out,
    }
