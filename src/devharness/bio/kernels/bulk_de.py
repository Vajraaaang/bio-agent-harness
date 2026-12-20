"""Unified bulk DE kernel: NB-IRLS, 2D tximport offsets, PyDESeq2 parametric, Gaussian OLS."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence
from typing import Any, Literal

import numpy as np
import pandas as pd
from scipy.optimize import linprog
from scipy.special import gammaln
from scipy.stats import chi2
from scipy.stats import f as f_dist
from scipy.stats import t as t_dist

from devharness.bio.design import (
    BIOLOGICAL_UNIT_COLUMNS,
    build_design_matrix,
    bulk_design_digest,
    bulk_model_metadata,
    bulk_target_refusal,
    conflicting_unit_labels,
    extract_biological_units,
    is_batch_identity,
    missing_design_labels,
    parse_safe_formula,
    require_design_condition,
)
from devharness.bio.kernels.nb_irls import DenseDesign, FixedEffectDesign, fit_statsmodels_nb
from devharness.bio.kernels.normalization import calibrate_dispersions
from devharness.bio.kernels.streaming_rle import streaming_median_ratio_factors
from devharness.bio.multiplicity import adjust_probabilities


def _finite_nb_support(x: np.ndarray, positive: np.ndarray) -> bool:
    """Exclude likelihood improvement at infinity along an unpenalized direction.

    Any such direction vanishes on positive counts and is nonpositive
    elsewhere. Full positive-row rank rules it out. Otherwise require a
    certificate orthogonal to X with strictly positive weights on the
    zero rows. This also admits finite fits with sparse crossed support.
    """
    if positive.all() or np.linalg.matrix_rank(x[positive]) == x.shape[1]:
        return True
    certificate = linprog(
        np.zeros(len(x)),
        A_eq=x.T,
        b_eq=np.zeros(x.shape[1]),
        bounds=[(None, None) if pos else (1.0, None) for pos in positive],
    )
    return bool(
        certificate.success
        and np.isfinite(certificate.x).all()
        and (certificate.x[~positive] > 0).all()
        and np.max(np.abs(x.T @ certificate.x)) <= 1e-9
    )


def _nb_support(
    counts: np.ndarray, design: np.ndarray, target: int
) -> tuple[np.ndarray, np.ndarray]:
    levels = np.unique(design[:, target])
    separated = np.zeros(len(counts), dtype=bool)
    if len(levels) == 2:
        high = design[:, target] == levels[1]
        separated = counts[:, high].any(axis=1) != counts[:, ~high].any(axis=1)
    # Only complete arm separation has the existing target ridge penalty.
    # All remaining terms must admit a finite unpenalized fit.
    nuisance = np.delete(design, target, axis=1)
    supported = np.ones(len(counts), dtype=bool)
    for idx in np.flatnonzero((counts == 0).any(axis=1)):
        x = nuisance if separated[idx] else design
        supported[idx] = _finite_nb_support(x, counts[idx] > 0)
    return separated, supported


def _estimate_mom_dispersions(
    counts: np.ndarray,
    design: Any,
    design_mat: np.ndarray,
    offset: np.ndarray,
    supported: np.ndarray,
) -> np.ndarray:
    """Design-conditioned residual Pearson MoM dispersions with empirical-Bayes shrinkage."""
    n_genes, n_samples = counts.shape
    n_params = design_mat.shape[1]
    df_resid = n_samples - n_params
    if df_resid <= 0:
        raise ValueError("Negative-binomial dispersion estimation requires positive residual df")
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
    valid = supported & np.isfinite(raw)
    raw_clipped = np.clip(np.where(valid, raw, np.nan), 1e-4, 10.0)
    if not valid.any():
        return np.asarray(raw_clipped, dtype=float)
    alpha_prior = float(np.median(raw_clipped[valid]))
    df_prior = 10.0
    shrunk = (df_resid * raw_clipped + df_prior * alpha_prior) / (df_resid + df_prior)
    return np.asarray(np.clip(shrunk, 1e-4, 10.0), dtype=float)


def _reported_dispersions(report: dict[str, Any], genes: Sequence[str]) -> np.ndarray:
    """Exclude unresolved or imputed PyDESeq2 estimates, retaining successful retries."""
    failed = {gene for gene in genes if not report["mean_converged"][gene]}
    for issue in report["diagnostics"]:
        if "gene_id" in issue:
            failed.add(issue["gene_id"])
        else:
            failed.update(issue["gene_ids"])
    if not failed.issubset(genes):
        raise ValueError("Unmatched gene in dispersion diagnostics")
    values = np.asarray(report["dispersions"], dtype=float).copy()
    values[[gene in failed for gene in genes]] = np.nan
    return values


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
    # Change units by an exact power of two before squaring residuals.
    # This keeps the variance test relative even for tiny or huge data.
    _, exponent = np.frexp(np.max(np.abs(values), axis=1))
    scaled = np.ldexp(values, -exponent[:, None])
    q, r = np.linalg.qr(design, mode="reduced")
    beta = np.linalg.solve(r, q.T @ scaled.T).T
    residual = scaled - beta @ design.T
    rss = np.sum(residual**2, axis=1)
    # A backward error on the scale of the data and model products is
    # consistent with QR roundoff alone. Never divide by that noise.
    magnitude = np.max(np.abs(scaled) + np.abs(beta) @ np.abs(design.T), axis=1)
    resolution = np.finfo(float).eps * max(design.shape) * magnitude
    unresolved = np.max(np.abs(residual), axis=1) <= resolution
    s2 = rss / df_resid
    cov_base = np.linalg.inv(design.T @ design)
    c_var = float(contrast @ cov_base @ contrast)
    se = np.sqrt(np.maximum(s2 * c_var, 0.0))
    eff = beta @ contrast
    # Preserve the established constant-null diagnostic, including zero rows.
    constant_null = (np.ptp(scaled, axis=1) == 0) & (np.abs(eff) <= resolution)
    eff[constant_null] = 0.0
    se[constant_null] = 0.0
    crit = float(t_dist.ppf(0.975, df_resid))
    t_stat = np.zeros_like(eff)
    np.divide(eff, se, out=t_stat, where=~unresolved & (se > 0.0))
    p = 2.0 * t_dist.sf(np.abs(t_stat), df_resid)
    with np.errstate(over="ignore", under="ignore"):
        lower = np.ldexp(eff - crit * se, exponent)
        upper = np.ldexp(eff + crit * se, exponent)
        eff = np.ldexp(eff, exponent)
        se = np.ldexp(se, exponent)
    finite = np.isfinite([eff, se, lower, upper]).all(axis=0)
    p = np.where(finite & (constant_null | (~unresolved & (se > 0))), p, np.nan)
    return eff, se, lower, upper, p


def _fit_separated_gene_lrt(
    *,
    y_row: np.ndarray,
    alpha_slice: np.ndarray,
    design_mat: np.ndarray,
    red_design: DenseDesign,
    red_params: np.ndarray,
    off_row: np.ndarray,
    target_idx: int,
    log2_inv: float,
) -> tuple[float, float] | None:
    """Covariate-preserving Firth/ridge-stabilized NB LRT for completely separated genes."""
    if not np.isfinite(red_params).all() or not np.isfinite(off_row).all():
        return None
    mu_red = np.exp(np.clip(red_design.predict(red_params[None, :])[0] + off_row, -20.0, 20.0))
    ll_red = float(_nb_llf_per_gene(y_row[None, :], mu_red[None, :], alpha_slice)[0])
    beta_full = np.insert(red_params.copy(), target_idx, 0.0)
    alpha_i = float(alpha_slice[0])
    for _ in range(25):
        eta = np.clip(design_mat @ beta_full + off_row, -20.0, 20.0)
        mu_f = np.exp(eta)
        w = mu_f / (1.0 + alpha_i * mu_f)
        score = design_mat.T @ ((y_row - mu_f) / (1.0 + alpha_i * mu_f))
        score[target_idx] -= 1e-2 * beta_full[target_idx]
        hess = (design_mat.T * w) @ design_mat
        hess[target_idx, target_idx] += 1e-2
        try:
            step = np.linalg.solve(hess, score)
        except np.linalg.LinAlgError:
            return None
        if not np.isfinite(step).all():
            return None
        beta_full += np.clip(step, -2.0, 2.0)
        if float(np.max(np.abs(step))) < 1e-6:
            break
    else:
        return None
    mu_full = np.exp(np.clip(design_mat @ beta_full + off_row, -20.0, 20.0))
    ll_full = float(_nb_llf_per_gene(y_row[None, :], mu_full[None, :], alpha_slice)[0])
    if not math.isfinite(ll_full) or not math.isfinite(ll_red):
        return None
    lr = max(0.0, 2.0 * (ll_full - ll_red))
    p_lr = float(chi2.sf(lr, 1))
    eff_sep = float(beta_full[target_idx]) * log2_inv
    if math.isfinite(p_lr) and math.isfinite(eff_sep):
        return eff_sep, p_lr
    return None


def _nb_de_matrix(
    counts: np.ndarray,
    gene_ids: Sequence[str],
    design_df: pd.DataFrame,
    target_col: str,
    *,
    effective_lengths: np.ndarray | None = None,
    control_genes: Sequence[str] | None = None,
    alpha_fdr: float = 0.05,
    use_pydeseq2: bool = False,
) -> dict[str, Any]:
    design_mat = np.asarray(design_df, dtype=float)
    require_design_condition(design_mat)
    df_resid = int(design_mat.shape[0] - design_mat.shape[1])
    if df_resid <= 0:
        raise ValueError("Negative-binomial DE requires positive residual degrees of freedom")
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
    control_mask: np.ndarray | None = None
    if control_genes is not None:
        ctrl_set = {str(g) for g in control_genes}
        exp_genes = [str(g) for g, keep in zip(gene_ids, expressed, strict=True) if keep]
        control_mask = np.asarray([g in ctrl_set for g in exp_genes], dtype=bool)
        if not np.any(control_mask):
            raise ValueError("None of the specified control_genes matched expressed features")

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
        sf_source = norm_counts[control_mask] if control_mask is not None else norm_counts
        factors, _ = streaming_median_ratio_factors(lambda: [sf_source], sub_counts.shape[1])
        offset = np.log(factors)[None, :] + log_len
        norm_method = (
            "tximport_control_rle" if control_mask is not None else "tximport_2d_rle_offset"
        )
    else:
        sf_source = sub_counts[control_mask] if control_mask is not None else sub_counts
        factors, norm_info = streaming_median_ratio_factors(
            lambda: [sf_source], sub_counts.shape[1]
        )
        offset = np.log(factors)
        norm_method = (
            "spike_in_control_rle" if control_mask is not None else str(norm_info["method"])
        )

    nb_design = FixedEffectDesign.from_design(design_df) or DenseDesign(design_mat)
    fit_type_used = "nb_irls_eb"
    separated_rows, supported = _nb_support(sub_counts, design_mat, target_idx)
    if use_pydeseq2 and effective_lengths is None and len(sub_counts) >= 2:
        sub_genes = [f"g{i}" for i in range(len(sub_counts))]
        cal = calibrate_dispersions(
            sub_counts,
            sub_genes,
            design_df,
            design_df,
            fit_type="parametric",
            strict=False,
            size_factors=factors,
        )
        alpha_vec = _reported_dispersions(cal, sub_genes)
        fit_type_used = str(cal["trend_type"])
    else:
        alpha_vec = _estimate_mom_dispersions(sub_counts, nb_design, design_mat, offset, supported)
    batch = fit_statsmodels_nb(nb_design, sub_counts, alpha_vec, offset)

    red_design = DenseDesign(np.asarray(design_df.drop(columns=[target_col]), dtype=float))
    red_batch = fit_statsmodels_nb(red_design, sub_counts, alpha_vec, offset)

    effects: list[float | None] = []
    ses: list[float | None] = []
    lowers: list[float | None] = []
    uppers: list[float | None] = []
    p_vals: list[float | None] = []
    statuses: list[str] = []
    failures: dict[int, str] = {}

    log2_inv = 1.0 / math.log(2.0)
    crit = float(t_dist.ppf(0.975, max(1, sub_counts.shape[1] - design_mat.shape[1])))

    for idx in range(len(sub_counts)):
        off_row = offset[idx] if offset.ndim == 2 else offset
        g_res = batch[idx]
        separated = bool(separated_rows[idx])
        usable = bool(supported[idx] and np.isfinite(alpha_vec[idx]) and alpha_vec[idx] >= 1e-8)

        if usable and batch.converged[idx] and not separated and np.isfinite(g_res.params).all():
            eff = float(g_res.params[target_idx]) * log2_inv
            se_raw = float(g_res.covariance[target_idx, target_idx])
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

        sep_fit = (
            _fit_separated_gene_lrt(
                y_row=sub_counts[idx],
                alpha_slice=alpha_vec[idx : idx + 1],
                design_mat=design_mat,
                red_design=red_design,
                red_params=red_batch[idx].params,
                off_row=off_row,
                target_idx=target_idx,
                log2_inv=log2_inv,
            )
            if usable and separated and bool(red_batch.converged[idx])
            else None
        )
        if sep_fit is not None:
            effects.append(sep_fit[0])
            ses.append(None)
            lowers.append(None)
            uppers.append(None)
            p_vals.append(sep_fit[1])
            statuses.append("estimated")
            continue

        effects.append(None)
        ses.append(None)
        lowers.append(None)
        uppers.append(None)
        p_vals.append(None)
        statuses.append("failed")
        failures[idx] = "separation_lrt_unavailable" if separated else "wald_estimate_unavailable"
        if supported[idx] and not usable:
            failures[idx] = "dispersion_unavailable"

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
        "failures": failures,
        "normalization": norm_method,
        "fit_type": fit_type_used,
        "alpha_fdr": alpha_fdr,
        "df_resid": sub_counts.shape[1] - design_mat.shape[1],
        "f_dist_ref": str(f_dist.name),
    }


def _assert_no_pseudoreplication(
    metadata: pd.DataFrame,
    *,
    rhs: str,
    target_term: str,
    unit_column: str | None,
) -> None:
    lower_cols = {str(c).casefold(): str(c) for c in metadata.columns}
    has_unit_col = unit_column is not None or any(c in lower_cols for c in BIOLOGICAL_UNIT_COLUMNS)
    if not has_unit_col:
        return
    units, resolved_unit_col = extract_biological_units(metadata, unit_column=unit_column)
    if conflicting_unit_labels(metadata, units, resolved_unit_col):
        raise ValueError("UNIT_UNVERIFIED: conflicting biological unit assignments")
    if len(set(units)) >= len(metadata):
        return
    _, terms = parse_safe_formula(rhs or "1", [str(c) for c in metadata.columns])
    if (
        not any(
            len(term) == 1
            and term[0].column == resolved_unit_col
            and (
                term[0].categorical
                or not pd.api.types.is_numeric_dtype(metadata[resolved_unit_col])
            )
            for term in terms
        )
        or metadata[resolved_unit_col].astype(str).tolist() != units
    ):
        raise ValueError(
            f"Pseudoreplication refused: repeated biological units in "
            f"'{resolved_unit_col}' require unit blocking in formula"
        )
    target_meta_col = next(
        (
            str(c)
            for c in metadata.columns
            if str(c) == target_term or target_term.startswith((f"{c}[", f"C({c})["))
        ),
        None,
    )
    target_vals = (
        metadata[target_meta_col].astype(str).tolist()
        if target_meta_col is not None
        else [""] * len(metadata)
    )
    if min(Counter(units).values()) < 2:
        raise ValueError("PAIR_INCOMPLETE: blocked units require within-unit contrasts")
    pair_counts = Counter(zip(units, target_vals, strict=True))
    if max(pair_counts.values(), default=0) > 1:
        raise ValueError(
            f"Pseudoreplication refused: repeated observations per "
            f"({resolved_unit_col}, {target_term}) pair cannot be fit without aggregation"
        )


def _validate_lengths(
    arr: np.ndarray, effective_lengths: np.ndarray | None, measurement_class: str
) -> None:
    if effective_lengths is not None:
        if measurement_class == "continuous_normalized":
            raise ValueError("Continuous model cannot consume effective_lengths")
        if (
            effective_lengths.shape != arr.shape
            or not np.isfinite(effective_lengths).all()
            or np.any(effective_lengths <= 0)
        ):
            raise ValueError(
                "effective_lengths must match counts and be strictly positive and finite"
            )


def _main_target(design: pd.DataFrame, metadata: pd.DataFrame, rhs: str, term: str) -> str:
    """Resolve only parsed main effects, preserving punctuation in observed levels."""
    _, terms = parse_safe_formula(rhs, list(metadata.columns))
    candidates = (
        [term]
        if term in design.columns
        else [str(c) for c in design.columns if c.startswith((f"{term}[", f"C({term})["))]
    )
    if len(candidates) == 1:
        candidate = candidates[0]
        for factors in terms:
            if len(factors) != 1:
                continue
            factor = factors[0]
            column = factor.column
            if candidate == column:
                return candidate
            prefix = f"C({column})" if factor.categorical else column
            if candidate.startswith(f"{prefix}[") and any(
                candidate in (f"{prefix}[T.{level}]", f"{prefix}[{level}]")
                for level in metadata[column].astype(str).unique()
            ):
                return candidate
    raise ValueError(f"Ambiguous or missing target term '{term}' in {list(design.columns)}")


def _contrast_target(
    design: pd.DataFrame, metadata: pd.DataFrame, rhs: str, term: str, *, allow_named_mean: bool
) -> tuple[str, bool]:
    intercept, terms = parse_safe_formula(rhs, list(metadata.columns))
    main = {f[0].column for f in terms if len(f) == 1}
    for col in metadata:
        if is_batch_identity(str(col)) and (
            missing_design_labels(metadata[col])
            or (metadata[col].nunique() > 1 and (col not in main or col == term))
        ):
            raise ValueError("DESIGN_MISMATCH: unresolved batch identity")
    for factors in terms:
        if len(factors) != 1:
            continue
        target = factors[0].column
        if target != term and not term.startswith((f"{target}[", f"C({target})[")):
            continue
        if missing_design_labels(metadata[target]):
            raise ValueError("DESIGN_MISMATCH: missing target labels")
        # The direct Gaussian API also exposes a named group mean. This is
        # never an audited arm contrast, a log-rate difference or an LRT.
        explicit_mean = allow_named_mean and not intercept and len(terms) == 1 and term != target
        if not explicit_mean and (reason := bulk_target_refusal(design, target, terms)):
            raise ValueError(reason)
        return _main_target(design, metadata, rhs, term), explicit_mean
    raise ValueError(f"Ambiguous or missing target term '{term}'")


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
    control_genes: Sequence[str] | None = None,
    fdr: float = 0.05,
    use_pydeseq2: bool = False,
    count_1_verified: bool | None = None,
    unit_column: str | None = None,
    audited_design_sha256: str | None = None,
) -> dict[str, Any]:
    """Run audited bulk DE on counts, tximport expected counts, or continuous data."""
    arr = np.asarray(counts, dtype=float)
    if arr.shape != (len(gene_ids), len(metadata)):
        raise ValueError("counts shape must match (len(gene_ids), len(metadata))")
    if not np.isfinite(arr).all():
        raise ValueError("Bulk DE input matrix contains non-finite entries")
    rhs = formula.strip().removeprefix("~").strip()
    _assert_no_pseudoreplication(
        metadata, rhs=rhs, target_term=target_term, unit_column=unit_column
    )
    design_df = build_design_matrix("~ " + rhs, bulk_model_metadata(metadata))
    if audited_design_sha256 is not None:
        units, column = extract_biological_units(metadata, unit_column=unit_column)
        if bulk_design_digest(design_df, units, column, target_term) != audited_design_sha256:
            raise ValueError("DESIGN_MISMATCH: consumed design differs from audit")
    _validate_lengths(arr, effective_lengths, measurement_class)
    target_col, explicit_mean = _contrast_target(
        design_df,
        metadata,
        rhs,
        target_term,
        allow_named_mean=measurement_class == "continuous_normalized"
        and audited_design_sha256 is None,
    )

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
                **(
                    {
                        "failure_reason": (
                            "unresolved_residual_variance"
                            if np.isfinite([e, s, lo, hi]).all()
                            else "nonfinite_gaussian_estimate"
                        )
                    }
                    if p is None
                    else {}
                ),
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
            **({"estimand": "explicit_level_mean"} if explicit_mean else {}),
            "normalization": "documented_continuous",
            "design_columns": list(design_df.columns),
            "clinical_release_allowed": False,
            "rows": rows,
        }

    if measurement_class not in (
        "raw_integer_counts",
        "length_scaled_expected_counts",
        "ambient_adjusted_counts",
    ):
        raise ValueError(f"Unsupported measurement_class: {measurement_class!r}")
    if np.any(arr < 0):
        raise ValueError("Count models require nonnegative counts")
    if count_1_verified is False:
        raise ValueError("Count models require COUNT-1 verified inputs")
    if measurement_class == "raw_integer_counts" and np.any(arr != np.floor(arr)):
        raise ValueError("raw_integer_counts requires exact nonnegative integers (COUNT-1)")
    if measurement_class == "length_scaled_expected_counts" and effective_lengths is None:
        raise ValueError("length_scaled_expected_counts requires effective_lengths (COUNT-1)")
    if measurement_class == "ambient_adjusted_counts" and (
        count_1_verified is not True or np.any(arr != np.floor(arr))
    ):
        raise ValueError(
            "ambient_adjusted_counts requires COUNT-1 verification and exact nonnegative "
            "integer counts before negative-binomial count modeling"
        )
    res = _nb_de_matrix(
        arr,
        gene_ids,
        design_df,
        target_col,
        effective_lengths=effective_lengths,
        control_genes=control_genes,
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
        if pos in res["failures"]:
            rows_out[int(idx)]["failure_reason"] = res["failures"][pos]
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
