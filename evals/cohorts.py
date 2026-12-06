"""Deterministic adversarial and calibrated RNA cohorts for independent grading."""

from __future__ import annotations

import tempfile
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
    """Normalized log1p dataset disguised with integer rounding & uns metadata."""
    rng = np.random.default_rng(909)
    raw = rng.poisson(2.0, size=(30, 40))
    adata = ad.AnnData(X=sp.csr_matrix(raw.astype(np.float32)))
    adata.uns["transformation"] = "log1p"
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
    with tempfile.TemporaryDirectory(prefix="dh_eval_") as _:
        pass
    return {"counts": counts, "metadata": meta, "genes": genes, "is_de": is_de}
