"""Deterministic adversarial and calibrated RNA cohorts for independent grading."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import anndata as ad
import numpy as np
import pandas as pd
import scipy.sparse as sp


def build_pseudoreplication_cohort() -> pd.DataFrame:
    """Cells labeled by barcode/cell_id only without biological donor unit columns."""
    return pd.DataFrame(
        {
            "cell_id": [f"barcode_{i:03d}" for i in range(40)],
            "arm": ["ctrl"] * 20 + ["stim"] * 20,
        }
    )


def build_confounded_cohort() -> pd.DataFrame:
    """Treatment arm completely aliased with processing batch."""
    return pd.DataFrame(
        {
            "donor_id": [f"D_{i:02d}" for i in range(8)],
            "arm": ["ctrl"] * 4 + ["stim"] * 4,
            "batch": ["B1"] * 4 + ["B2"] * 4,
        }
    )


def write_transformed_as_counts_h5ad(dest: Path) -> Path:
    """Genuine log1p(CP10K) normalized float matrix with no uns metadata hint."""
    rng = np.random.default_rng(909)
    raw = rng.poisson(2.0, size=(48, 80))
    lib = np.maximum(raw.sum(axis=1, keepdims=True).astype(np.float64), 1.0)
    log1p_cp10k = np.log1p((raw.astype(np.float64) / lib) * 1e4).astype(np.float32)
    adata = ad.AnnData(X=sp.csr_matrix(log1p_cp10k))
    adata.write_h5ad(dest)
    return dest


def write_rounded_transformed_as_counts_h5ad(dest: Path) -> Path:
    """Metadata-stripped rounded log1p(CP10K) integers testing empirical COUNT-1 forensics."""
    rng = np.random.default_rng(910)
    raw = rng.negative_binomial(5.0, 5.0 / (5.0 + 40.0), size=(120, 80))
    lib = np.maximum(raw.sum(axis=1, keepdims=True).astype(np.float64), 1.0)
    rounded = np.rint(np.log1p((raw.astype(np.float64) / lib) * 1e4)).astype(np.int32)
    adata = ad.AnnData(X=sp.csr_matrix(rounded))
    adata.write_h5ad(dest)
    return dest


def build_calibrated_bulk_cohort(*, seed: int = 2026) -> dict[str, Any]:
    """Generate an independent donor-replicated NB cohort with known ground truth DE genes."""
    rng = np.random.default_rng(seed)
    n_genes, n_donors = 120, 10
    counts = rng.negative_binomial(12.0, 12.0 / (12.0 + 120.0), size=(n_genes, n_donors))
    is_de = np.zeros(n_genes, dtype=bool)
    is_de[:15] = True
    counts[is_de, 5:] = rng.negative_binomial(
        12.0,
        12.0 / (12.0 + 360.0),
        size=(int(is_de.sum()), 5),
    )
    meta = pd.DataFrame(
        {
            "donor_id": [f"DONOR_{i:02d}" for i in range(n_donors)],
            "arm": ["ctrl"] * 5 + ["stim"] * 5,
            "batch": ["B1", "B2"] * 5,
        }
    )
    genes = [f"GENE_{i:04d}" for i in range(n_genes)]
    return {"counts": counts, "metadata": meta, "genes": genes, "is_de": is_de}


def write_calibrated_scrna_cohort_h5ad(dest: Path, *, seed: int = 2027) -> tuple[Path, np.ndarray]:
    """Build sparse scRNA H5AD with raw layers/counts, donor units, and normalized X."""
    rng = np.random.default_rng(seed)
    n_donors, cells_per_donor, n_genes = 8, 75, 100
    n_cells = n_donors * cells_per_donor
    is_de = np.zeros(n_genes, dtype=bool)
    is_de[:12] = True

    donors = [f"DONOR_{i:02d}" for i in range(n_donors)]
    donor_arms = ["ctrl"] * 4 + ["stim"] * 4
    obs_donor: list[str] = []
    obs_arm: list[str] = []
    counts = np.zeros((n_cells, n_genes), dtype=np.int32)

    row = 0
    for d_idx, (donor_id, arm) in enumerate(zip(donors, donor_arms, strict=True)):
        donor_mult = rng.lognormal(mean=0.0, sigma=0.15, size=n_genes)
        for _ in range(cells_per_donor):
            means = np.full(n_genes, 1.8, dtype=np.float64) * donor_mult
            if arm == "stim":
                means[is_de] *= 3.2
            p = 10.0 / (10.0 + means)
            counts[row, :] = rng.negative_binomial(10.0, p)
            obs_donor.append(donor_id)
            obs_arm.append(arm)
            row += 1
        _ = d_idx

    norm_x = np.log1p(counts.astype(np.float32) * 0.5)
    obs = pd.DataFrame(
        {
            "donor_id": obs_donor,
            "arm": obs_arm,
            "cell_type": ["T_cell"] * n_cells,
        },
        index=[f"cell_{i:04d}" for i in range(n_cells)],
    )
    var = pd.DataFrame(index=[f"GENE_{i:04d}" for i in range(n_genes)])
    adata = ad.AnnData(
        X=sp.csr_matrix(norm_x),
        obs=obs,
        var=var,
        layers={"counts": sp.csr_matrix(counts)},
    )
    adata.uns["transformation"] = "log1p"
    adata.write_h5ad(dest)
    return dest, is_de


def reference_stimulation(counts: np.ndarray, *, adjust_batch: bool) -> np.ndarray:
    """Solve NB2 score equations directly for the fixed positive synthetic fixtures.

    Inputs have equal arm sizes, controls first, and (for bulk) alternating B1/B2.
    Return stim minus ctrl in log2 units and model SE. No candidate design, solver,
    normalization code, truth flags or result statistics are used here.
    """
    from scipy.optimize import root

    n = counts.shape[1]
    if n % 2 or not np.all(counts > 0):
        raise ValueError("Expected balanced, positive synthetic donor counts")
    columns = [np.ones(n), np.arange(n) >= n // 2]
    if adjust_batch:
        columns.append(np.arange(n) % 2)
    x = np.column_stack(columns)
    log_y = np.log(counts.astype(float))
    offset = np.median(log_y - log_y.mean(axis=1, keepdims=True), axis=0)
    offset -= offset.mean()

    def fit(y: np.ndarray, alpha: float) -> tuple[np.ndarray, np.ndarray]:
        def score(beta: np.ndarray) -> np.ndarray:
            mu = np.exp(x @ beta + offset)
            return np.asarray(x.T @ ((y - mu) / (1 + alpha * mu)))

        start = np.linalg.lstsq(x, np.log(y) - offset, rcond=None)[0]
        solution = root(score, start, tol=1e-11)
        if not solution.success or not np.max(np.abs(score(solution.x))) <= 1e-6:
            raise ValueError("Reference NB score did not converge")
        return solution.x, np.exp(x @ solution.x + offset)

    # Frozen V2 design-adjusted Pearson moments and ten prior degrees of freedom.
    residual = np.diag(np.eye(n) - x @ np.linalg.pinv(x))
    df = n - x.shape[1]
    initial = np.stack([fit(y, 0.001)[1] for y in counts])
    moment = ((counts - initial) ** 2).sum(axis=1) - initial @ residual
    raw = np.clip(moment / (initial**2 @ residual), 0.0001, 10.0)
    dispersions = (df * raw + 10 * np.median(raw)) / (df + 10)
    expected = []
    for y, alpha in zip(counts, dispersions, strict=True):
        beta, mu = fit(y, alpha)
        information = x.T @ np.diag(mu / (1 + alpha * mu)) @ x
        expected.append((beta[1], np.sqrt(np.linalg.inv(information)[1, 1])))
    return np.asarray(expected) / float(np.log(2.0))
