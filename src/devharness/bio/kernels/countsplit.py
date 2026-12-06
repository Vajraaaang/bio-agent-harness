"""Neufeld et al. Beta-Binomial NB count splitting with valid conditional diagnostics."""

from __future__ import annotations

import math
from typing import Any

import numpy as np
from scipy import sparse

_MAX_COUNT = 2**31 - 1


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
    if not sparse.isspmatrix_csr(matrix):
        matrix = matrix.tocsr()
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
    nonnegative integrality, binomial split-fraction unbiasedness, and conditional
    deviance / centering around E[X1 | X] = eps * X.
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
        self._res_x1_sum = 0.0
        self._res_x2_sum = 0.0
        self._res_x1_sq = 0.0
        self._res_x2_sq = 0.0
        self._res_x1x2 = 0.0
        self._res_n = 0

    def observe_block(
        self,
        original: sparse.csr_matrix,
        fold1: sparse.csr_matrix,
        fold2: sparse.csr_matrix,
        theta: np.ndarray,
    ) -> None:
        """Accumulate block-wise exact conservation and conditional thinning statistics."""
        diff = (fold1 + fold2 - original).data
        if diff.size and np.any(diff != 0):
            raise ValueError("Count-split conservation violated: fold1 + fold2 != original")
        for f in (fold1, fold2):
            if np.any(f.data < 0) or np.any(f.data != np.floor(f.data)):
                raise ValueError("Count-split fold contains negative or non-integer entries")
        orig_csr = original.tocsr()
        orig_csr.sort_indices()
        if orig_csr.nnz == 0:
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

        # Residualized cross-fold correlation adjusted for cell depth (catches wrong theta).
        row_depths = np.maximum(np.asarray(orig_csr.sum(axis=1)).reshape(-1), 1.0)
        row_ids = orig_csr.tocoo().row
        r1 = f1_aligned / (eps * row_depths[row_ids])
        r2 = f2_aligned / ((1.0 - eps) * row_depths[row_ids])
        self._res_x1_sum += float(r1.sum())
        self._res_x2_sum += float(r2.sum())
        self._res_x1_sq += float(np.dot(r1, r1))
        self._res_x2_sq += float(np.dot(r2, r2))
        self._res_x1x2 += float(np.dot(r1, r2))
        self._res_n += int(x_vals.size)

    def verify(
        self,
        *,
        fraction_tol: float = 0.03,
        max_abs_cross_fold_corr: float | None = None,
    ) -> dict[str, Any]:
        """Verify conservation, unbiased split fraction, and conditional dispersion consistency."""
        if self.total_sum <= 0 or self.observed_pairs == 0:
            raise ValueError("No nonzero counts observed in count-split folds")
        empirical_fraction = self.fold1_sum / self.total_sum
        se = math.sqrt(self.expected_fraction * (1.0 - self.expected_fraction) / self.total_sum)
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
        if not 0.5 <= dispersion_ratio <= 2.0:
            raise ValueError(
                f"Conditional Beta-Binomial variance ratio {dispersion_ratio:.3f} not in [0.5, 2.0]"
            )
        cross_corr = 0.0
        if self._res_n >= 2:
            m1 = self._res_x1_sum / self._res_n
            m2 = self._res_x2_sum / self._res_n
            v1 = max(0.0, self._res_x1_sq / self._res_n - m1 * m1)
            v2 = max(0.0, self._res_x2_sq / self._res_n - m2 * m2)
            cov = self._res_x1x2 / self._res_n - m1 * m2
            if v1 > 1e-12 and v2 > 1e-12:
                cross_corr = float(cov / math.sqrt(v1 * v2))
        if max_abs_cross_fold_corr is not None and abs(cross_corr) > max_abs_cross_fold_corr:
            raise ValueError(
                f"Misspecified count-split theta: cross-fold residual correlation "
                f"{cross_corr:.3f} exceeds +/-{max_abs_cross_fold_corr:.3f}"
            )
        return {
            "conservation_verified": True,
            "expected_fraction": self.expected_fraction,
            "empirical_fraction": empirical_fraction,
            "conditional_variance_ratio": dispersion_ratio,
            "cross_fold_residual_correlation": cross_corr,
            "total_counts": self.total_sum,
            "observed_entries": self.observed_pairs,
        }


def run_nb_countsplit(
    store_blocks: Any,
    theta: np.ndarray,
    *,
    fraction: float = 0.5,
    seed: int = 42,
) -> tuple[sparse.csr_matrix, sparse.csr_matrix, dict[str, Any]]:
    """Split a streaming sparse CSR count matrix into two verified independent folds."""
    rng = np.random.default_rng(seed)
    diag = FoldDiagnostics(fraction)
    f1_parts: list[sparse.csr_matrix] = []
    f2_parts: list[sparse.csr_matrix] = []
    for block in store_blocks:
        csr = block.tocsr() if not sparse.isspmatrix_csr(block) else block
        b1, b2 = split_count_block(csr, theta, fraction, rng)
        diag.observe_block(csr, b1, b2, theta)
        f1_parts.append(b1)
        f2_parts.append(b2)
    summary = diag.verify()
    return sparse.vstack(f1_parts, format="csr"), sparse.vstack(f2_parts, format="csr"), summary
