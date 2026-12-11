"""Cell-cell communication kernel applying explicit library_size_log1p & bidirectional effects."""

from __future__ import annotations

import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

import numpy as np
from scipy import sparse
from scipy.stats import t as t_dist

from devharness.bio.design import extract_biological_units
from devharness.bio.measurement import inspect_expression_artifact
from devharness.bio.multiplicity import adjust_probabilities
from devharness.bio.storage import ChunkedExpressionStore


def _donor_lr_score(lig_val: float, rec_val: float) -> float | None:
    """Compute geometric mean LR score only when both ligand and receptor means are finite."""
    if not (math.isfinite(lig_val) and math.isfinite(rec_val)):
        return None
    return math.sqrt(max(0.0, lig_val) * max(0.0, rec_val))


def _safe_welch_p(a: Sequence[float], b: Sequence[float]) -> float | None:
    arr_a = np.asarray(a, dtype=float)
    arr_b = np.asarray(b, dtype=float)
    n_a, n_b = int(arr_a.size), int(arr_b.size)
    if n_a < 2 or n_b < 2:
        return None
    mean_a = float(np.mean(arr_a))
    mean_b = float(np.mean(arr_b))
    var_a = float(np.sum((arr_a - mean_a) ** 2)) / float(n_a - 1)
    var_b = float(np.sum((arr_b - mean_b) ** 2)) / float(n_b - 1)
    tol = 1e-24 * max(1.0, mean_a * mean_a + mean_b * mean_b)
    if var_a <= tol:
        var_a = 0.0
    if var_b <= tol:
        var_b = 0.0
    vn_a = var_a / float(n_a)
    vn_b = var_b / float(n_b)
    se_sq = vn_a + vn_b
    if se_sq <= 0.0 or not math.isfinite(se_sq):
        return None
    denom = (vn_a * vn_a) / float(n_a - 1) + (vn_b * vn_b) / float(n_b - 1)
    if denom <= 0.0 or not math.isfinite(denom):
        return None
    df = (se_sq * se_sq) / denom
    if df <= 0.0 or not math.isfinite(df):
        return None
    p_val = float(2.0 * t_dist.sf(abs(mean_a - mean_b) / math.sqrt(se_sq), df=df))
    return float(min(1.0, max(0.0, p_val))) if math.isfinite(p_val) else None


def _collect_finite_lr_scores(
    donors: Sequence[str],
    means: dict[tuple[str, str], np.ndarray],
    sender: str,
    receiver: str,
    li: int,
    ri: int,
) -> list[float]:
    scores: list[float] = []
    for d in donors:
        sc = _donor_lr_score(float(means[(d, sender)][li]), float(means[(d, receiver)][ri]))
        if sc is not None:
            scores.append(sc)
    return scores


def _score_ccc_interactions(
    lr_pairs: Sequence[tuple[str, str]],
    rel_pos: dict[str, int],
    cell_types: Sequence[str],
    donors_num: Sequence[str],
    donors_den: Sequence[str],
    means: dict[tuple[str, str], np.ndarray],
    pcts: dict[tuple[str, str], np.ndarray],
    min_pct_expressed: float,
) -> tuple[list[dict[str, Any]], list[float | None]]:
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
                num_scores = _collect_finite_lr_scores(num_pairs, means, sender, receiver, li, ri)
                den_scores = _collect_finite_lr_scores(den_pairs, means, sender, receiver, li, ri)
                if len(num_scores) < 2 or len(den_scores) < 2:
                    continue
                eff = float(np.mean(num_scores) - np.mean(den_scores))
                p_val = _safe_welch_p(num_scores, den_scores)
                rows.append(
                    {
                        "ligand": lig,
                        "receptor": rec,
                        "sender": sender,
                        "receiver": receiver,
                        "status": "estimated" if p_val is not None else "failed",
                        "effect": eff if p_val is not None else None,
                        "direction": ("up" if eff >= 0 else "down") if p_val is not None else None,
                        "p_value": p_val,
                        "q_value": None,
                    }
                )
                p_vals.append(p_val)
    return rows, p_vals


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
    if numerator == denominator:
        raise ValueError("numerator and denominator must be distinct")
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

    rows, p_vals = _score_ccc_interactions(
        lr_pairs, rel_pos, cell_types, donors_num, donors_den, means, pcts, min_pct_expressed
    )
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
