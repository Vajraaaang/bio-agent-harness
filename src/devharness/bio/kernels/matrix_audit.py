"""Streaming matrix audit kernel (COUNT-1, biological units, design rank/cond, zero-inflation)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from devharness.bio.design import check_answerability, extract_biological_units
from devharness.bio.measurement import inspect_expression_artifact
from devharness.bio.storage import ChunkedExpressionStore


def run_matrix_audit(
    expression_path: Path,
    metadata_path: Path | None = None,
    *,
    formula: str = "~ condition",
    target_column: str = "condition",
    batch_columns: tuple[str, ...] = (),
    unit_column: str | None = None,
    layer: str | None = None,
) -> dict[str, Any]:
    """Audit count integrity, sparsity, biological units, and design answerability."""
    inspection = inspect_expression_artifact(expression_path, layer=layer)
    store = ChunkedExpressionStore(expression_path, layer=inspection.selected_layer)
    lib_depths = np.zeros(store.n_obs, dtype=float)
    nnz_total = 0
    row_offset = 0
    for block in store.iter_csr_blocks():
        n_rows = block.shape[0]
        lib_depths[row_offset : row_offset + n_rows] = np.asarray(block.sum(axis=1)).reshape(-1)
        nnz_total += int(block.nnz)
        row_offset += n_rows

    total_entries = max(1, store.n_obs * store.n_vars)
    zero_fraction = 1.0 - (nnz_total / total_entries)

    if metadata_path is None:
        meta_df = store.obs_frame
    elif metadata_path.name.lower().endswith((".parquet", ".pq")):
        meta_df = pd.read_parquet(metadata_path)
    else:
        meta_df = pd.read_csv(
            metadata_path, sep="\t" if metadata_path.name.lower().endswith(".tsv") else ","
        )
    answerability: dict[str, Any] | None = None
    units_summary: dict[str, Any] = {}
    if target_column in meta_df.columns:
        answerability = check_answerability(
            meta_df,
            formula=formula,
            target_column=target_column,
            batch_columns=batch_columns,
            unit_column=unit_column,
        )
        units_summary = {
            "biological_unit_column": answerability["biological_unit_column"],
            "biological_unit_count": answerability["biological_unit_count"],
        }
    else:
        try:
            units, col = extract_biological_units(meta_df, unit_column=unit_column)
            units_summary = {
                "biological_unit_column": col,
                "biological_unit_count": len(set(units)),
            }
        except (KeyError, ValueError):
            units_summary = {"biological_unit_column": None, "biological_unit_count": 0}

    return {
        "kernel_id": "matrix_audit",
        "clinical_release_allowed": False,
        "evidence_tier": "L1",
        "measurement_class": inspection.measurement_class,
        "count_1_verified": inspection.count_1_verified,
        "selected_layer": inspection.selected_layer,
        "n_obs": store.n_obs,
        "n_vars": store.n_vars,
        "zero_fraction": float(zero_fraction),
        "library_depth_min": float(lib_depths.min()) if lib_depths.size else 0.0,
        "library_depth_median": float(np.median(lib_depths)) if lib_depths.size else 0.0,
        "library_depth_max": float(lib_depths.max()) if lib_depths.size else 0.0,
        **units_summary,
        "answerability": answerability,
        "reasons": list(inspection.reasons),
    }
