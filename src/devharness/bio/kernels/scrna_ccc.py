"""Cell-cell communication kernel applying explicit library_size_log1p & bidirectional effects."""

from __future__ import annotations

import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

import numpy as np
from scipy import sparse

from devharness.bio.design import extract_biological_units
from devharness.bio.measurement import inspect_expression_artifact
from devharness.bio.multiplicity import adjust_probabilities
from devharness.bio.storage import ChunkedExpressionStore


def normalize_library_size_log1p(
    csr: sparse.csr_matrix, *, target_sum: float = 1e4
) -> sparse.csr_matrix:
    """Apply exact library-size log1p normalization to a sparse CSR matrix."""
    if not sparse.isspmatrix_csr(csr):
        csr = csr.tocsr()
    row_sums = np.asarray(csr.sum(axis=1)).reshape(-1)
    scales = np.where(row_sums > 0.0, target_sum / np.maximum(row_sums, 1.0), 0.0)
    normed = (sparse.diags(scales) @ csr).tocsr()
    normed.data = np.log1p(normed.data)
    return normed


def run_scrna_ccc(
    expression_path: Path,
    lr_pairs: Sequence[tuple[str, str]],
    *,
    cell_type_column: str,
    condition_column: str,
    numerator: str,
    denominator: str,
    unit_column: str | None = None,
    layer: str | None = None,
    normalization: Literal["library_size_log1p", "already_normalized"] = "library_size_log1p",
    min_cells_per_donor_type: int = 3,
    min_pct_expressed: float = 0.10,
) -> dict[str, Any]:
    """Compute donor-replicated ligand-receptor communication scores with dual L&R gates."""
    insp = inspect_expression_artifact(expression_path, layer=layer)
    if normalization == "library_size_log1p" and not insp.count_1_verified:
        raise ValueError(
            "Refusing library_size_log1p on already-transformed or non-COUNT-1 expression matrix; "
            "pass layer='counts' or normalization='already_normalized'"
        )
    store = ChunkedExpressionStore(expression_path, layer=insp.selected_layer)
    obs = store.obs_frame
    units, _ = extract_biological_units(obs, unit_column=unit_column)
    gene_idx = {g: i for i, g in enumerate(store.var_names)}

    relevant_genes = sorted({g for pair in lr_pairs for g in pair if g in gene_idx})
    if not relevant_genes:
        raise ValueError("No ligand/receptor genes found in expression matrix")
    rel_cols = np.asarray([gene_idx[g] for g in relevant_genes], dtype=np.intp)
    rel_pos = {g: i for i, g in enumerate(relevant_genes)}

    # Stream cell blocks, normalize per cell if requested, and accumulate donor means & expr pct.
    sums: dict[tuple[str, str], np.ndarray] = {}
    nz_counts: dict[tuple[str, str], np.ndarray] = {}
    counts_cells: dict[tuple[str, str], int] = {}
    donor_cond: dict[str, str] = {}
    offset = 0
    for block in store.iter_csr_blocks(block_rows=2048):
        n_rows = block.shape[0]
        norm_block = (
            normalize_library_size_log1p(block) if normalization == "library_size_log1p" else block
        )
        sub_dense = norm_block[:, rel_cols].toarray()
        obs_slice = obs.iloc[offset : offset + n_rows]
        unit_slice = units[offset : offset + n_rows]
        ct_slice = obs_slice[cell_type_column].astype(str).tolist()
        cond_slice = obs_slice[condition_column].astype(str).tolist()
        for row_i in range(n_rows):
            d = unit_slice[row_i]
            ct = ct_slice[row_i]
            cond_val = cond_slice[row_i]
            if d in donor_cond and donor_cond[d] != cond_val:
                raise ValueError(
                    f"Biological unit {d!r} spans conflicting conditions "
                    f"({donor_cond[d]!r} vs {cond_val!r})"
                )
            donor_cond[d] = cond_val
            key = (d, ct)
            if key not in sums:
                sums[key] = np.zeros(len(relevant_genes), dtype=float)
                nz_counts[key] = np.zeros(len(relevant_genes), dtype=float)
                counts_cells[key] = 0
            row_vals = sub_dense[row_i]
            sums[key] += row_vals
            nz_counts[key] += (row_vals > 0.0).astype(float)
            counts_cells[key] += 1
        offset += n_rows

    means = {
        k: sums[k] / counts_cells[k] for k in sums if counts_cells[k] >= min_cells_per_donor_type
    }
    pcts = {
        k: nz_counts[k] / counts_cells[k]
        for k in nz_counts
        if counts_cells[k] >= min_cells_per_donor_type
    }
    cell_types = sorted({ct for _, ct in means})
    donors_num = sorted(d for d, c in donor_cond.items() if c == numerator)
    donors_den = sorted(d for d, c in donor_cond.items() if c == denominator)
    if min(len(donors_num), len(donors_den)) < 2:
        raise ValueError("CCC contrast requires >= 2 biological units per arm")

    from scipy.stats import ttest_ind

    rows: list[dict[str, Any]] = []
    p_vals: list[float | None] = []
    for lig, rec in lr_pairs:
        if lig not in rel_pos or rec not in rel_pos:
            continue
        li, ri = rel_pos[lig], rel_pos[rec]
        for sender in cell_types:
            for receiver in cell_types:
                num_pairs = [
                    d for d in donors_num if (d, sender) in means and (d, receiver) in means
                ]
                den_pairs = [
                    d for d in donors_den if (d, sender) in means and (d, receiver) in means
                ]
                if len(num_pairs) < 2 or len(den_pairs) < 2:
                    continue
                all_pairs = num_pairs + den_pairs
                lig_pct_ok = (
                    max(
                        float(np.mean([pcts[(d, sender)][li] for d in num_pairs])),
                        float(np.mean([pcts[(d, sender)][li] for d in den_pairs])),
                    )
                    >= min_pct_expressed
                )
                rec_pct_ok = (
                    max(
                        float(np.mean([pcts[(d, receiver)][ri] for d in num_pairs])),
                        float(np.mean([pcts[(d, receiver)][ri] for d in den_pairs])),
                    )
                    >= min_pct_expressed
                )
                if not (lig_pct_ok and rec_pct_ok):
                    continue
                _ = all_pairs
                num_scores = [
                    math.sqrt(
                        max(0.0, float(means[(d, sender)][li]))
                        * max(0.0, float(means[(d, receiver)][ri]))
                    )
                    for d in num_pairs
                ]
                den_scores = [
                    math.sqrt(
                        max(0.0, float(means[(d, sender)][li]))
                        * max(0.0, float(means[(d, receiver)][ri]))
                    )
                    for d in den_pairs
                ]
                eff = float(np.mean(num_scores) - np.mean(den_scores))
                _, p = ttest_ind(num_scores, den_scores, equal_var=False)
                p_val = float(p) if np.isfinite(p) else None
                rows.append(
                    {
                        "ligand": lig,
                        "receptor": rec,
                        "sender": sender,
                        "receiver": receiver,
                        "effect": eff,
                        "direction": "up" if eff >= 0 else "down",
                        "p_value": p_val,
                        "q_value": None,
                    }
                )
                p_vals.append(p_val)
    q_vals = adjust_probabilities(p_vals, method="BH")
    for r, q in zip(rows, q_vals, strict=True):
        r["q_value"] = q
    return {
        "kernel_id": "scrna_ccc",
        "normalization_applied": normalization,
        "bidirectional_interactions": True,
        "clinical_release_allowed": False,
        "rows": rows,
    }
