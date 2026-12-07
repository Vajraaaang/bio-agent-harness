"""Neufeld et al. Beta-Binomial NB count splitting with valid conditional diagnostics."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any

import numpy as np
from scipy import sparse
from scipy.stats import norm

_MAX_COUNT = 2**31 - 1
_ClusterMoment = tuple[int, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]


def _expected_abs_corr(df: float) -> float:
    """Exact null E[|r|] for Pearson correlation with df degrees of freedom."""
    d = max(float(df), 1.0)
    return math.exp(math.lgamma(0.5 * d) - math.lgamma(0.5 * (d + 1.0))) / math.sqrt(math.pi)


def _check_top_decile_corr(
    corrs: np.ndarray,
    *,
    df: float,
    max_abs_cross_fold_corr: float,
    context: str,
) -> None:
    """Catch subset gene-level theta misspecification diluted in genome-wide mean |r|."""
    n_genes = int(corrs.size)
    if n_genes < 10 or df < 20.0:
        return
    k_top = max(2, int(math.ceil(0.10 * n_genes)))
    p_frac = k_top / float(n_genes)
    z_cut = float(norm.isf(0.5 * p_frac))
    mu_top = float(2.0 * norm.pdf(z_cut) / p_frac) / math.sqrt(df)
    top_mean = float(np.mean(np.sort(np.abs(corrs))[-k_top:]))
    top_floor = mu_top + max(max_abs_cross_fold_corr, 4.5 / math.sqrt(float(k_top) * df))
    if top_mean > top_floor:
        raise ValueError(
            f"Misspecified count-split theta ({context}): top-decile cross-fold |r|="
            f"{top_mean:.3f} exceeds {top_floor:.3f}"
        )


def _fold_block(template: sparse.csr_matrix, values: np.ndarray) -> sparse.csr_matrix:
    out = sparse.csr_matrix(
        (values.astype(np.int64, copy=False), template.indices.copy(), template.indptr.copy()),
        shape=template.shape,
    )
    out.eliminate_zeros()
    out.sort_indices()
    return out


def split_count_block(
    matrix: sparse.csr_matrix,
    theta: np.ndarray,
    fraction: float,
    rng: np.random.Generator,
) -> tuple[sparse.csr_matrix, sparse.csr_matrix]:
    """Split raw counts into two folds via Beta-Binomial thinning."""
    matrix = matrix.tocsr().copy()
    matrix.sort_indices()
    matrix.sum_duplicates()
    source = matrix.data
    if (
        source.dtype.kind not in "iuf"
        or not np.all(np.isfinite(source))
        or np.any(source < 0)
        or np.any(source > _MAX_COUNT)
        or np.any(source != np.floor(source))
    ):
        raise ValueError("NB split requires nonnegative raw integer counts")
    if theta.shape != (matrix.shape[1],) or not 0.0 < fraction < 1.0:
        raise ValueError("NB split parameters do not match the feature axis")
    size = theta[matrix.indices]
    a, b = fraction * size, (1.0 - fraction) * size
    if not np.isfinite(size).all() or np.any(a <= 0.0) or np.any(b <= 0.0):
        raise ValueError("NB split size must yield positive Beta shapes")
    probabilities = rng.beta(a, b)
    counts = source.astype(np.int64, copy=False)
    fold1_vals = rng.binomial(counts, probabilities)
    fold2_vals = counts - fold1_vals
    return _fold_block(matrix, fold1_vals), _fold_block(matrix, fold2_vals)


class FoldDiagnostics:
    """Conditional & conservation diagnostics for count-split folds on real heterogeneous scRNA.

    Unlike marginal across-cell correlation (which is strictly positive whenever cell types
    or library sizes vary), this verifies exact additive conservation (X1 + X2 == X),
    nonnegative integrality, binomial split-fraction unbiasedness, conditional variance
    consistency around E[X1 | X] = eps * X, and per-gene mean-centered cross-fold residual
    correlation across all cells.
    """

    def __init__(self, expected_fraction: float) -> None:
        if not 0.0 < expected_fraction < 1.0:
            raise ValueError("expected_fraction must lie strictly in (0, 1)")
        self.expected_fraction = float(expected_fraction)
        self.total_sum = 0
        self.fold1_sum = 0
        self.fold2_sum = 0
        self.conditional_residual_sum = 0.0
        self.conditional_expected_var_sum = 0.0
        self.observed_pairs = 0
        self._n_vars: int | None = None
        self._n_cells = 0
        self._g_sum1: np.ndarray | None = None
        self._g_sum2: np.ndarray | None = None
        self._g_sq1: np.ndarray | None = None
        self._g_sq2: np.ndarray | None = None
        self._g_prod: np.ndarray | None = None
        self._cluster_stats: dict[str, _ClusterMoment] = {}

    def _ensure_gene_accumulators(self, n_vars: int) -> None:
        if self._n_vars is None:
            self._n_vars = int(n_vars)
            self._g_sum1 = np.zeros(n_vars, dtype=np.float64)
            self._g_sum2 = np.zeros(n_vars, dtype=np.float64)
            self._g_sq1 = np.zeros(n_vars, dtype=np.float64)
            self._g_sq2 = np.zeros(n_vars, dtype=np.float64)
            self._g_prod = np.zeros(n_vars, dtype=np.float64)
        elif self._n_vars != int(n_vars):
            raise ValueError(f"Inconsistent feature count: {n_vars} != {self._n_vars}")

    def observe_block(
        self,
        original: sparse.csr_matrix,
        fold1: sparse.csr_matrix,
        fold2: sparse.csr_matrix,
        theta: np.ndarray,
        *,
        cluster_labels: Sequence[str] | None = None,
    ) -> None:
        """Accumulate block-wise exact conservation and conditional thinning statistics."""
        diff = (fold1 + fold2 - original).data
        if diff.size and np.any(diff != 0):
            raise ValueError("Count-split conservation violated: fold1 + fold2 != original")
        for f in (fold1, fold2):
            if np.any(f.data < 0) or np.any(f.data != np.floor(f.data)):
                raise ValueError("Count-split fold contains negative or non-integer entries")
        orig_csr = original.tocsr().copy()
        orig_csr.sum_duplicates()
        orig_csr.eliminate_zeros()
        orig_csr.sort_indices()
        n_vars = int(orig_csr.shape[1])
        self._ensure_gene_accumulators(n_vars)
        n_block_cells = int(orig_csr.shape[0])
        self._n_cells += n_block_cells
        if cluster_labels is not None and len(cluster_labels) != n_block_cells:
            raise ValueError("cluster_labels length must match block row count")
        if orig_csr.nnz == 0:
            if cluster_labels is not None:
                for lbl in cluster_labels:
                    key = str(lbl)
                    if key not in self._cluster_stats:
                        self._cluster_stats[key] = (
                            0,
                            np.zeros(n_vars, dtype=np.float64),
                            np.zeros(n_vars, dtype=np.float64),
                            np.zeros(n_vars, dtype=np.float64),
                            np.zeros(n_vars, dtype=np.float64),
                            np.zeros(n_vars, dtype=np.float64),
                        )
                    cnt, s1, s2, q1, q2, pr = self._cluster_stats[key]
                    self._cluster_stats[key] = (cnt + 1, s1, s2, q1, q2, pr)
            return
        # Extract fold1 values aligned to original nonzero coordinates.
        f1_aligned = np.asarray(fold1[orig_csr.nonzero()]).reshape(-1).astype(float)
        x_vals = orig_csr.data.astype(float)
        f2_aligned = x_vals - f1_aligned
        eps = self.expected_fraction
        th = theta[orig_csr.indices]
        self.fold1_sum += int(f1_aligned.sum())
        self.fold2_sum += int(f2_aligned.sum())
        self.total_sum += int(x_vals.sum())
        # E[X1 | X=x] = eps * x; Var(X1 | X=x) = eps*(1-eps)*x * (theta + x) / (theta + 1)
        resid = f1_aligned - eps * x_vals
        cond_var = eps * (1.0 - eps) * x_vals * (th + x_vals) / (th + 1.0)
        self.conditional_residual_sum += float(np.sum(resid**2))
        self.conditional_expected_var_sum += float(np.sum(cond_var))
        self.observed_pairs += int(x_vals.size)

        # Accumulate per-gene sufficient statistics using fold-specific leave-one-gene-out
        # library depth so folds remain conditionally independent even at tiny n_vars.
        coo = orig_csr.tocoo()
        if n_vars >= 2:
            d1_row = np.asarray(fold1.sum(axis=1, dtype=np.float64), dtype=float).reshape(-1)
            d2_row = np.asarray(fold2.sum(axis=1, dtype=np.float64), dtype=float).reshape(-1)
            lo1 = np.maximum(d1_row[coo.row] - f1_aligned, eps)
            lo2 = np.maximum(d2_row[coo.row] - f2_aligned, 1.0 - eps)
            scale = float(n_vars - 1)
            r1 = np.log1p((f1_aligned * scale) / lo1)
            r2 = np.log1p((f2_aligned * scale) / lo2)
        else:
            r1 = np.log1p(f1_aligned / eps)
            r2 = np.log1p(f2_aligned / (1.0 - eps))
        col_ids = coo.col.astype(np.intp, copy=False)
        if cluster_labels is not None:
            labels_arr = np.asarray([str(lbl) for lbl in cluster_labels])
            row_labels = labels_arr[coo.row]
            for key in np.unique(labels_arr):
                if key not in self._cluster_stats:
                    self._cluster_stats[key] = (
                        0,
                        np.zeros(n_vars, dtype=np.float64),
                        np.zeros(n_vars, dtype=np.float64),
                        np.zeros(n_vars, dtype=np.float64),
                        np.zeros(n_vars, dtype=np.float64),
                        np.zeros(n_vars, dtype=np.float64),
                    )
                cnt, s1, s2, q1, q2, pr = self._cluster_stats[key]
                cnt_k = cnt + int(np.count_nonzero(labels_arr == key))
                emask = row_labels == key
                if np.any(emask):
                    ecols = col_ids[emask]
                    s1 += np.bincount(ecols, weights=r1[emask], minlength=n_vars)
                    s2 += np.bincount(ecols, weights=r2[emask], minlength=n_vars)
                    q1 += np.bincount(ecols, weights=r1[emask] * r1[emask], minlength=n_vars)
                    q2 += np.bincount(ecols, weights=r2[emask] * r2[emask], minlength=n_vars)
                    pr += np.bincount(ecols, weights=r1[emask] * r2[emask], minlength=n_vars)
                self._cluster_stats[key] = (cnt_k, s1, s2, q1, q2, pr)
            return
        assert self._g_sum1 is not None and self._g_sum2 is not None
        assert self._g_sq1 is not None and self._g_sq2 is not None and self._g_prod is not None
        self._g_sum1 += np.bincount(col_ids, weights=r1, minlength=n_vars)
        self._g_sum2 += np.bincount(col_ids, weights=r2, minlength=n_vars)
        self._g_sq1 += np.bincount(col_ids, weights=r1 * r1, minlength=n_vars)
        self._g_sq2 += np.bincount(col_ids, weights=r2 * r2, minlength=n_vars)
        self._g_prod += np.bincount(col_ids, weights=r1 * r2, minlength=n_vars)

    @staticmethod
    def _corrs_from_moments(
        n_obs: int,
        sum1: np.ndarray,
        sum2: np.ndarray,
        sq1: np.ndarray,
        sq2: np.ndarray,
        prod: np.ndarray,
    ) -> np.ndarray:
        if n_obs < 4:
            return np.empty(0, dtype=np.float64)
        n = float(n_obs)
        m1 = sum1 / n
        m2 = sum2 / n
        v1 = np.maximum(0.0, sq1 / n - m1 * m1)
        v2 = np.maximum(0.0, sq2 / n - m2 * m2)
        cov = prod / n - m1 * m2
        valid = (v1 > 1e-12) & (v2 > 1e-12)
        if not np.any(valid):
            return np.empty(0, dtype=np.float64)
        return np.clip(cov[valid] / np.sqrt(v1[valid] * v2[valid]), -1.0, 1.0)

    def _collect_group_corrs(self) -> list[tuple[str, int, np.ndarray]]:
        group_corrs: list[tuple[str, int, np.ndarray]] = []
        if self._cluster_stats:
            for key, (cnt, s1, s2, q1, q2, pr) in sorted(self._cluster_stats.items()):
                if cnt >= 4:
                    c_arr = self._corrs_from_moments(cnt, s1, s2, q1, q2, pr)
                    if c_arr.size:
                        group_corrs.append((key, cnt, c_arr))
        elif (
            self._n_cells >= 2
            and self._g_sum1 is not None
            and self._g_sum2 is not None
            and self._g_sq1 is not None
            and self._g_sq2 is not None
            and self._g_prod is not None
        ):
            c_arr = self._corrs_from_moments(
                self._n_cells,
                self._g_sum1,
                self._g_sum2,
                self._g_sq1,
                self._g_sq2,
                self._g_prod,
            )
            if c_arr.size:
                group_corrs.append(("all", self._n_cells, c_arr))
        return group_corrs

    def _pooled_cluster_corrs(self) -> tuple[np.ndarray, np.ndarray, float, int]:
        """Compute pooled cluster-centered residual correlations and per-gene effective df."""
        if not self._cluster_stats or self._n_vars is None:
            empty = np.empty(0, dtype=np.float64)
            return empty, empty, 0.0, 0
        n_vars = self._n_vars
        ss1_tot = np.zeros(n_vars, dtype=np.float64)
        ss2_tot = np.zeros(n_vars, dtype=np.float64)
        cp_tot = np.zeros(n_vars, dtype=np.float64)
        var_num = np.zeros(n_vars, dtype=np.float64)
        total_df = 0.0
        testable_cells = 0
        for cnt, s1, s2, q1, q2, pr in self._cluster_stats.values():
            if cnt < 2:
                continue
            n = float(cnt)
            total_df += n - 1.0
            testable_cells += cnt
            ss1 = np.maximum(0.0, q1 - (s1 * s1) / n)
            ss2 = np.maximum(0.0, q2 - (s2 * s2) / n)
            cp = pr - (s1 * s2) / n
            ss1_tot += ss1
            ss2_tot += ss2
            cp_tot += cp
            var_num += (ss1 * ss2) / (n - 1.0)
        valid = (ss1_tot > 1e-12) & (ss2_tot > 1e-12)
        if not np.any(valid):
            empty = np.empty(0, dtype=np.float64)
            return empty, empty, total_df, testable_cells
        denom = ss1_tot[valid] * ss2_tot[valid]
        corrs = np.clip(cp_tot[valid] / np.sqrt(denom), -1.0, 1.0)
        eff_df = np.clip(denom / np.maximum(var_num[valid], 1e-30), 1.0, max(total_df, 1.0))
        return corrs, eff_df, total_df, testable_cells

    def verify(
        self,
        *,
        fraction_tol: float = 0.03,
        max_abs_cross_fold_corr: float | None = 0.25,
    ) -> dict[str, Any]:
        """Verify conservation, unbiased split fraction, and per-gene conditional independence."""
        if self.total_sum <= 0 or self.observed_pairs == 0:
            raise ValueError("No nonzero counts observed in count-split folds")
        empirical_fraction = self.fold1_sum / self.total_sum
        se = (
            math.sqrt(self.conditional_expected_var_sum) / self.total_sum
            if self.conditional_expected_var_sum > 0
            else math.sqrt(self.expected_fraction * (1.0 - self.expected_fraction) / self.total_sum)
        )
        allowed = max(fraction_tol, 6.0 * se)
        if abs(empirical_fraction - self.expected_fraction) > allowed:
            raise ValueError(
                f"Count-split empirical fraction {empirical_fraction:.4f} deviates from "
                f"{self.expected_fraction:.4f} (tol={allowed:.4f})"
            )
        dispersion_ratio = (
            self.conditional_residual_sum / self.conditional_expected_var_sum
            if self.conditional_expected_var_sum > 0
            else 1.0
        )
        disp_margin = max(0.5, min(0.85, 3.5 / math.sqrt(self.observed_pairs)))
        disp_lo = 1.0 - disp_margin
        disp_hi = max(2.0, 1.0 + 2.0 * disp_margin)
        if not disp_lo <= dispersion_ratio <= disp_hi:
            raise ValueError(
                f"Conditional Beta-Binomial variance ratio {dispersion_ratio:.3f} "
                f"not in [{disp_lo:.2f}, {disp_hi:.2f}]"
            )
        cross_corr = 0.0
        mean_abs_corr = 0.0
        n_genes_used = 0
        group_corrs = self._collect_group_corrs()
        total_w = 0.0
        total_w_indep = 0.0
        weighted_mu_abs = 0.0
        agg_se_abs = 0.0
        two_var_coupled = self._n_vars == 2
        if group_corrs:
            weights = np.array(
                [max(cnt - 1, 1) * int(arr.size) for _, cnt, arr in group_corrs],
                dtype=float,
            )
            total_w = float(np.sum(weights))
            total_w_indep = float(
                sum(
                    max(cnt - 1, 1) * (1 if (two_var_coupled and arr.size >= 2) else int(arr.size))
                    for _, cnt, arr in group_corrs
                )
            )
            group_means = np.array([float(np.mean(arr)) for _, _, arr in group_corrs], dtype=float)
            group_abs_means = np.array(
                [float(np.mean(np.abs(arr))) for _, _, arr in group_corrs], dtype=float
            )
            group_mu_abs = np.array(
                [_expected_abs_corr(float(max(cnt - 1, 1))) for _, cnt, _ in group_corrs],
                dtype=float,
            )
            group_var_abs = np.array(
                [
                    max(0.0, 1.0 / float(max(cnt - 1, 1)) - mu * mu)
                    for (_, cnt, _), mu in zip(group_corrs, group_mu_abs, strict=True)
                ],
                dtype=float,
            )
            cross_corr = float(np.sum(weights * group_means) / total_w)
            mean_abs_corr = float(np.sum(weights * group_abs_means) / total_w)
            weighted_mu_abs = float(np.sum(weights * group_mu_abs) / total_w)
            var_num_abs = float(
                np.sum(
                    [
                        (
                            (int(arr.size) ** 2)
                            if (two_var_coupled and arr.size >= 2)
                            else int(arr.size)
                        )
                        * (float(max(cnt - 1, 1)) ** 2)
                        * v
                        for (_, cnt, arr), v in zip(group_corrs, group_var_abs, strict=True)
                    ]
                )
            )
            agg_se_abs = math.sqrt(var_num_abs) / total_w
            n_genes_used = int(sum(arr.size for _, _, arr in group_corrs))

        pooled_corrs, pooled_eff_df, pooled_total_df, pooled_testable_cells = (
            self._pooled_cluster_corrs()
        )
        if not group_corrs and pooled_corrs.size > 0:
            cross_corr = float(np.mean(pooled_corrs))
            mean_abs_corr = float(np.mean(np.abs(pooled_corrs)))
            n_genes_used = int(pooled_corrs.size)

        if max_abs_cross_fold_corr is not None and self._n_cells >= 10:
            z_multi = max(4.0, math.sqrt(2.0 * math.log(max(len(group_corrs), 1) * 1000.0)))
            # Gate each cluster independently so a tiny rare cluster cannot blind large clusters.
            for key, cnt, c_arr in group_corrs:
                if cnt < 10:
                    continue
                df_c = float(cnt - 1)
                n_indep = 1 if (two_var_coupled and c_arr.size >= 2) else max(int(c_arr.size), 1)
                c_mean = float(np.mean(c_arr))
                c_mean_abs = float(np.mean(np.abs(c_arr)))
                c_mu = _expected_abs_corr(df_c)
                c_var = max(0.0, 1.0 / df_c - c_mu * c_mu)
                c_mean_floor = max(
                    max_abs_cross_fold_corr,
                    z_multi / math.sqrt(max(float(n_indep) * df_c, 1.0)),
                )
                c_abs_floor = c_mu + max(
                    max_abs_cross_fold_corr,
                    z_multi * math.sqrt(c_var / float(n_indep)),
                )
                if abs(c_mean) > c_mean_floor or c_mean_abs > c_abs_floor:
                    raise ValueError(
                        f"Misspecified count-split theta in cluster {key!r} (n={cnt}): "
                        f"cross-fold residual correlation {c_mean:.3f} (mean|r|={c_mean_abs:.3f}) "
                        f"exceeds +/-{max_abs_cross_fold_corr:.3f}"
                    )
                _check_top_decile_corr(
                    c_arr,
                    df=df_c,
                    max_abs_cross_fold_corr=max_abs_cross_fold_corr,
                    context=f"cluster {key!r}, n={cnt}",
                )
            if group_corrs:
                agg_mean_floor = max(
                    max_abs_cross_fold_corr,
                    4.0 / math.sqrt(max(total_w_indep, 1.0)),
                )
                agg_abs_floor = weighted_mu_abs + max(
                    max_abs_cross_fold_corr,
                    4.0 * agg_se_abs,
                )
                if abs(cross_corr) > agg_mean_floor or mean_abs_corr > agg_abs_floor:
                    raise ValueError(
                        "Misspecified count-split theta: cross-fold residual correlation "
                        f"{cross_corr:.3f} (mean|r|={mean_abs_corr:.3f}) exceeds "
                        f"+/-{max_abs_cross_fold_corr:.3f}"
                    )
            if self._cluster_stats:
                if (
                    pooled_total_df < 4.0
                    or pooled_testable_cells < max(4, self._n_cells // 2)
                    or pooled_corrs.size == 0
                ):
                    raise ValueError(
                        "Misspecified count-split theta: insufficient testable within-cluster "
                        f"degrees of freedom (testable_cells={pooled_testable_cells}, "
                        f"df={pooled_total_df:.1f}, genes={pooled_corrs.size})"
                    )
                p_mu_arr = np.array(
                    [_expected_abs_corr(float(d)) for d in pooled_eff_df], dtype=float
                )
                p_var_arr = np.maximum(0.0, 1.0 / pooled_eff_df - p_mu_arr * p_mu_arr)
                p_mean = float(np.mean(pooled_corrs))
                p_abs = float(np.mean(np.abs(pooled_corrs)))
                p_denom = (
                    1.0
                    if (two_var_coupled and pooled_corrs.size >= 2)
                    else float(pooled_corrs.size)
                )
                p_se_mean = math.sqrt(float(np.mean(1.0 / pooled_eff_df)) / p_denom)
                p_mu_mean = float(np.mean(p_mu_arr))
                p_se_abs = math.sqrt(float(np.mean(p_var_arr)) / p_denom)
                p_mean_floor = max(max_abs_cross_fold_corr, 4.0 * p_se_mean)
                p_abs_floor = p_mu_mean + max(max_abs_cross_fold_corr, 4.0 * p_se_abs)
                if abs(p_mean) > p_mean_floor or p_abs > p_abs_floor:
                    raise ValueError(
                        "Misspecified count-split theta: pooled within-cluster residual "
                        f"correlation {p_mean:.3f} (mean|r|={p_abs:.3f}, "
                        f"expected_null={p_mu_mean:.3f}) "
                        f"exceeds +/-{max_abs_cross_fold_corr:.3f}"
                    )
                _check_top_decile_corr(
                    pooled_corrs,
                    df=float(np.median(pooled_eff_df)),
                    max_abs_cross_fold_corr=max_abs_cross_fold_corr,
                    context="pooled within-cluster",
                )
        return {
            "conservation_verified": True,
            "expected_fraction": self.expected_fraction,
            "empirical_fraction": empirical_fraction,
            "conditional_variance_ratio": dispersion_ratio,
            "cross_fold_residual_correlation": cross_corr,
            "mean_abs_cross_fold_correlation": mean_abs_corr,
            "per_gene_residual_corr_genes": n_genes_used,
            "total_counts": self.total_sum,
            "observed_entries": self.observed_pairs,
        }


def run_nb_countsplit(
    store_blocks: Any,
    theta: np.ndarray,
    *,
    fraction: float = 0.5,
    seed: int = 42,
    max_abs_cross_fold_corr: float | None = 0.25,
    cluster_labels: Sequence[str] | None = None,
) -> tuple[sparse.csr_matrix, sparse.csr_matrix, dict[str, Any]]:
    """Split a streaming sparse CSR count matrix into two verified independent folds."""
    rng = np.random.default_rng(seed)
    diag = FoldDiagnostics(fraction)
    f1_parts: list[sparse.csr_matrix] = []
    f2_parts: list[sparse.csr_matrix] = []
    offset = 0
    for block in store_blocks:
        csr = block.tocsr() if not sparse.isspmatrix_csr(block) else block
        b1, b2 = split_count_block(csr, theta, fraction, rng)
        n_rows = int(csr.shape[0])
        block_clusters = (
            cluster_labels[offset : offset + n_rows] if cluster_labels is not None else None
        )
        offset += n_rows
        diag.observe_block(csr, b1, b2, theta, cluster_labels=block_clusters)
        f1_parts.append(b1)
        f2_parts.append(b2)
    if cluster_labels is not None and len(cluster_labels) != offset:
        raise ValueError(
            f"cluster_labels length ({len(cluster_labels)}) "
            f"must match total observations ({offset})"
        )
    summary = diag.verify(max_abs_cross_fold_corr=max_abs_cross_fold_corr)
    return sparse.vstack(f1_parts, format="csr"), sparse.vstack(f2_parts, format="csr"), summary
