"""Sparse-streaming donor pseudobulk DE kernel (zero dense cell caps, separation-safe)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from devharness.bio.design import extract_biological_units
from devharness.bio.kernels.bulk_de import run_bulk_de
from devharness.bio.storage import ChunkedExpressionStore


def aggregate_donor_pseudobulk(
    store: ChunkedExpressionStore,
    *,
    condition_column: str,
    unit_column: str | None = None,
    cell_type_column: str | None = None,
    target_cell_type: str | None = None,
    min_cells_per_donor: int = 5,
) -> tuple[np.ndarray, pd.DataFrame]:
    """Sum sparse CSR cell chunks into donor-level pseudobulk counts without dense cell RAM."""
    obs = store.obs_frame.copy()
    if condition_column not in obs.columns:
        raise KeyError(f"Condition column '{condition_column}' missing from obs")
    units, resolved_unit_col = extract_biological_units(obs, unit_column=unit_column)
    obs["_unit_id"] = units

    if cell_type_column is not None and target_cell_type is not None:
        if cell_type_column not in obs.columns:
            raise KeyError(f"Cell type column '{cell_type_column}' missing from obs")
        keep_mask = obs[cell_type_column].astype(str).to_numpy() == str(target_cell_type)
    else:
        keep_mask = np.ones(len(obs), dtype=bool)

    kept_units = obs.loc[keep_mask, "_unit_id"].astype(str).tolist()
    donor_counts_cells = pd.Series(kept_units).value_counts()
    eligible_donors = sorted(
        str(d) for d, cnt in donor_counts_cells.items() if int(cnt) >= min_cells_per_donor
    )
    if not eligible_donors:
        raise ValueError("No biological units satisfy min_cells_per_donor")

    donor_index = {d: i for i, d in enumerate(eligible_donors)}
    pb_matrix = np.zeros((store.n_vars, len(eligible_donors)), dtype=np.float64)

    offset = 0
    for block in store.iter_csr_blocks(block_rows=2048):
        n_rows = block.shape[0]
        sub_mask = keep_mask[offset : offset + n_rows]
        if np.any(sub_mask):
            sub_block = block[sub_mask]
            sub_units = obs.iloc[offset : offset + n_rows].loc[sub_mask, "_unit_id"].astype(str)
            for idx, donor in enumerate(sub_units):
                d_col = donor_index.get(donor)
                if d_col is not None:
                    row_slice = sub_block[idx]
                    pb_matrix[row_slice.indices, d_col] += row_slice.data
        offset += n_rows

    meta_rows: list[dict[str, Any]] = []
    for d in eligible_donors:
        sub_obs = obs.loc[keep_mask & (obs["_unit_id"] == d)]
        conds = sub_obs[condition_column].astype(str).unique().tolist()
        if len(conds) != 1:
            raise ValueError(f"Donor '{d}' spans multiple condition levels: {conds}")
        meta_rows.append(
            {
                resolved_unit_col: d,
                condition_column: conds[0],
                "cell_count": int(len(sub_obs)),
            }
        )
    pb_meta = pd.DataFrame(meta_rows).set_index(resolved_unit_col, drop=False)
    return pb_matrix, pb_meta


def run_scrna_pseudobulk_dreamlet(
    expression_path: Path,
    *,
    condition_column: str,
    numerator: str,
    denominator: str,
    unit_column: str | None = None,
    cell_type_column: str | None = None,
    target_cell_type: str | None = None,
    layer: str | None = None,
    min_cells_per_donor: int = 5,
    min_donors_per_arm: int = 2,
    fdr: float = 0.05,
    compute_lodo: bool = True,
) -> dict[str, Any]:
    """Run donor-level pseudobulk DE on sparse scRNA-seq with separation-safe inference & LODO."""
    store = ChunkedExpressionStore(expression_path, layer=layer)
    pb_counts, pb_meta = aggregate_donor_pseudobulk(
        store,
        condition_column=condition_column,
        unit_column=unit_column,
        cell_type_column=cell_type_column,
        target_cell_type=target_cell_type,
        min_cells_per_donor=min_cells_per_donor,
    )
    all_donors = [str(d) for d in pb_meta.index.tolist()]
    keep_mask = pb_meta[condition_column].isin([denominator, numerator]).to_numpy()
    if not np.all(keep_mask):
        pb_counts = pb_counts[:, keep_mask]
        pb_meta = pb_meta.iloc[keep_mask].copy()
        _ = all_donors
    pb_meta["_arm"] = (pb_meta[condition_column].astype(str) == numerator).astype(int)
    n_num = int((pb_meta["_arm"] == 1).sum())
    n_den = int((pb_meta["_arm"] == 0).sum())
    if min(n_num, n_den) < min_donors_per_arm:
        raise ValueError(
            f"Insufficient biological units per arm ({n_num} vs {n_den}); "
            "cells do not count as independent donors"
        )

    primary = run_bulk_de(
        pb_counts,
        store.var_names,
        pb_meta,
        formula="~ _arm",
        target_term="_arm",
        measurement_class="raw_integer_counts",
        fdr=fdr,
    )
    lodo_results: dict[str, list[dict[str, Any]]] = {}
    if compute_lodo and len(pb_meta) >= 5:
        donors: Sequence[str] = [str(d) for d in pb_meta.index.tolist()]
        for idx, omitted in enumerate(donors):
            sub_meta = pb_meta.drop(index=omitted)
            if min(int((sub_meta["_arm"] == 1).sum()), int((sub_meta["_arm"] == 0).sum())) < 2:
                continue
            sub_counts = np.delete(pb_counts, idx, axis=1)
            fit = run_bulk_de(
                sub_counts,
                store.var_names,
                sub_meta,
                formula="~ _arm",
                target_term="_arm",
                measurement_class="raw_integer_counts",
                fdr=fdr,
            )
            lodo_results[omitted] = [r for r in fit["rows"] if r["status"] == "estimated"]

    return {
        "kernel_id": "scrna_pseudobulk_dreamlet",
        "cells_count_as_independent_donors": False,
        "clinical_release_allowed": False,
        "n_cells_observed": store.n_obs,
        "n_genes": store.n_vars,
        "donor_count": len(pb_meta),
        "arm_donor_counts": {numerator: n_num, denominator: n_den},
        "normalization": primary["normalization"],
        "rows": primary["rows"],
        "lodo_fits": lodo_results,
    }
