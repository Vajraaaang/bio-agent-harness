"""Declarative, count-ancestry-preserving Tier 1 dataset transformation kernel."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, Literal

import anndata as ad
import numpy as np
import pandas as pd
import scipy.sparse as sp

from devharness.bio.measurement import inspect_expression_artifact
from devharness.bio.storage import ChunkedExpressionStore

TransformOperation = Literal["qc_filter", "merge_cohorts", "normalize_log1p"]


def _load_sparse_anndata(path: Path, *, layer: str | None = None) -> tuple[ad.AnnData, str, bool]:
    insp = inspect_expression_artifact(path, layer=layer)
    store = ChunkedExpressionStore(path, layer=insp.selected_layer)
    blocks = list(store.iter_csr_blocks(block_rows=4096))
    mat = (
        sp.vstack(blocks, format="csr")
        if blocks
        else sp.csr_matrix((store.n_obs, store.n_vars), dtype=np.float64)
    )
    obs = store.obs_frame.copy()
    if len(obs) != store.n_obs:
        obs = pd.DataFrame(index=store.obs_names)
    else:
        obs.index = pd.Index([str(x) for x in store.obs_names])
    var = pd.DataFrame(index=pd.Index([str(x) for x in store.var_names]))
    obsm: dict[str, Any] = {}
    if path.name.lower().endswith(".h5ad"):
        raw = ad.read_h5ad(path, backed="r")
        try:
            if raw.var is not None and not raw.var.empty:
                var = raw.var.copy()
                var.index = pd.Index([str(x) for x in store.var_names])
            for k in raw.obsm.keys():
                try:
                    arr = np.asarray(raw.obsm[k])
                    if arr.ndim == 2 and arr.shape[0] == store.n_obs and arr.shape[1] <= 64:
                        obsm[str(k)] = arr
                except Exception:
                    continue
        finally:
            raw.file.close()
    adata = ad.AnnData(X=mat, obs=obs, var=var, obsm=obsm)
    return adata, insp.measurement_class, bool(insp.count_1_verified)


def _compute_qc_masks(
    mat: sp.csr_matrix,
    obs: pd.DataFrame,
    var: pd.DataFrame,
    *,
    min_genes: int | None = None,
    max_genes: int | None = None,
    min_counts: float | None = None,
    max_counts: float | None = None,
    max_pct_mito: float | None = None,
    obs_in: Mapping[str, Sequence[str]] | None = None,
    obs_not_in: Mapping[str, Sequence[str]] | None = None,
) -> np.ndarray:
    n_obs = int(mat.shape[0])
    keep = np.ones(n_obs, dtype=bool)
    row_nnz = np.diff(mat.indptr)
    row_sum = np.asarray(mat.sum(axis=1), dtype=float).reshape(-1)
    if min_genes is not None:
        keep &= row_nnz >= int(min_genes)
    if max_genes is not None:
        keep &= row_nnz <= int(max_genes)
    if min_counts is not None:
        keep &= row_sum >= float(min_counts)
    if max_counts is not None:
        keep &= row_sum <= float(max_counts)
    if max_pct_mito is not None:
        mito_col = next(
            (c for c in ("pct_counts_mt", "pct_mito", "percent.mt") if c in obs.columns),
            None,
        )
        if mito_col is not None:
            pct_mt = pd.to_numeric(obs[mito_col], errors="coerce").to_numpy(dtype=float)
            keep &= np.isfinite(pct_mt) & (pct_mt <= float(max_pct_mito))
        else:
            mito_mask = np.asarray(
                [str(g).upper().startswith("MT-") for g in var.index.tolist()], dtype=bool
            )
            if np.any(mito_mask):
                mito_sum = np.asarray(mat[:, mito_mask].sum(axis=1), dtype=float).reshape(-1)
                pct_mt = np.where(row_sum > 0.0, 100.0 * mito_sum / np.maximum(row_sum, 1e-12), 0.0)
                keep &= pct_mt <= float(max_pct_mito)
    for col, allowed in (obs_in or {}).items():
        if col not in obs.columns:
            raise KeyError(f"obs_in filter column {col!r} missing from obs")
        keep &= obs[col].astype(str).isin({str(v) for v in allowed}).to_numpy()
    for col, excluded in (obs_not_in or {}).items():
        if col not in obs.columns:
            raise KeyError(f"obs_not_in filter column {col!r} missing from obs")
        keep &= ~obs[col].astype(str).isin({str(v) for v in excluded}).to_numpy()
    return keep


def _qc_filter_transform(
    expression_path: Path,
    *,
    output_path: Path,
    layer: str | None = None,
    min_genes: int | None = None,
    max_genes: int | None = None,
    min_counts: float | None = None,
    max_counts: float | None = None,
    max_pct_mito: float | None = None,
    obs_in: Mapping[str, Sequence[str]] | None = None,
    obs_not_in: Mapping[str, Sequence[str]] | None = None,
    min_cells_per_gene: int | None = None,
    min_gene_counts: float | None = None,
    group_column: str | None = None,
) -> dict[str, Any]:
    adata, meas_class, c1 = _load_sparse_anndata(expression_path, layer=layer)
    mat = adata.X.tocsr()
    n_obs_before, n_vars_before = int(mat.shape[0]), int(mat.shape[1])
    keep_obs = _compute_qc_masks(
        mat,
        adata.obs,
        adata.var,
        min_genes=min_genes,
        max_genes=max_genes,
        min_counts=min_counts,
        max_counts=max_counts,
        max_pct_mito=max_pct_mito,
        obs_in=obs_in,
        obs_not_in=obs_not_in,
    )
    if not np.any(keep_obs):
        raise ValueError("qc_filter retained zero observations")
    sub_mat = mat[keep_obs]
    keep_vars = np.ones(n_vars_before, dtype=bool)
    if min_cells_per_gene is not None:
        csc = sub_mat.tocsc()
        gene_nnz = np.diff(csc.indptr)
        keep_vars &= gene_nnz >= int(min_cells_per_gene)
    if min_gene_counts is not None:
        gene_sum = np.asarray(sub_mat.sum(axis=0), dtype=float).reshape(-1)
        keep_vars &= gene_sum >= float(min_gene_counts)
    if not np.any(keep_vars):
        raise ValueError("qc_filter retained zero features")

    final_mat = sub_mat[:, keep_vars].tocsr()
    out_obs = adata.obs.loc[keep_obs].copy()
    out_var = adata.var.loc[keep_vars].copy()
    out_obsm = {k: v[keep_obs] for k, v in adata.obsm.items()}
    layers: dict[str, Any] = {"counts": final_mat.copy()} if c1 else {}
    uns: dict[str, Any] = (
        {}
        if c1
        else {
            "representation": "continuous_normalized",
            "transformation": "noncount_ancestor",
            "devharness_transform": {
                "representation": "continuous_normalized",
                "transformation": "noncount_ancestor",
            },
        }
    )
    out_ad = ad.AnnData(
        X=final_mat, obs=out_obs, var=out_var, obsm=out_obsm, layers=layers, uns=uns
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    out_ad.write_h5ad(output_path)

    summary_rows: list[dict[str, Any]] = []
    if group_column and group_column in adata.obs.columns:
        before_cnts = adata.obs[group_column].astype(str).value_counts()
        after_cnts = out_obs[group_column].astype(str).value_counts()
        for grp in sorted(before_cnts.index.tolist()):
            b = int(before_cnts.get(grp, 0))
            a = int(after_cnts.get(grp, 0))
            summary_rows.append(
                {
                    "group": grp,
                    "n_obs_before": b,
                    "n_obs_after": a,
                    "retained_fraction": float(a / b) if b > 0 else 0.0,
                }
            )
    else:
        summary_rows.append(
            {
                "group": "all",
                "n_obs_before": n_obs_before,
                "n_obs_after": int(final_mat.shape[0]),
                "retained_fraction": (
                    float(final_mat.shape[0] / n_obs_before) if n_obs_before > 0 else 0.0
                ),
            }
        )

    return {
        "operation": "qc_filter",
        "output_path": str(output_path),
        "n_obs_before": n_obs_before,
        "n_obs_after": int(final_mat.shape[0]),
        "n_vars_before": n_vars_before,
        "n_vars_after": int(final_mat.shape[1]),
        "retained_obs_fraction": (
            float(final_mat.shape[0] / n_obs_before) if n_obs_before > 0 else 0.0
        ),
        "retained_vars_fraction": (
            float(final_mat.shape[1] / n_vars_before) if n_vars_before > 0 else 0.0
        ),
        "count_preserving": True,
        "measurement_class": meas_class if c1 else "continuous_normalized",
        "count_1_verified": bool(c1),
        "summary_rows": summary_rows,
        "clinical_release_allowed": False,
    }


def _resolve_unique_gene_map(
    adata: ad.AnnData, gene_id_column: str | None
) -> dict[str, tuple[int, str]]:
    symbols = [str(x) for x in adata.var.index.tolist()]
    if gene_id_column is None:
        counts = Counter(symbols)
        return {sym: (idx, sym) for idx, sym in enumerate(symbols) if sym and counts[sym] == 1}
    if gene_id_column not in adata.var.columns:
        raise KeyError(f"gene_id_column {gene_id_column!r} missing from var")
    raw_ids = [str(x).strip() for x in adata.var[gene_id_column].tolist()]
    valid_ids = [gid for gid in raw_ids if gid and gid.lower() not in {"nan", "none", "na", "null"}]
    counts = Counter(valid_ids)
    out: dict[str, tuple[int, str]] = {}
    for idx, (gid, sym) in enumerate(zip(raw_ids, symbols, strict=True)):
        if gid and gid.lower() not in {"nan", "none", "na", "null"} and counts[gid] == 1:
            out[gid] = (idx, sym)
    return out


def _merge_cohorts_transform(
    expression_paths: Sequence[Path],
    *,
    output_path: Path,
    cohort_labels: Sequence[str] | None = None,
    cohort_column: str = "cohort",
    gene_id_column: str | None = None,
    layer: str | None = None,
) -> dict[str, Any]:
    if len(expression_paths) < 2:
        raise ValueError("merge_cohorts requires at least 2 input expression datasets")
    labels = (
        [str(x) for x in cohort_labels]
        if cohort_labels is not None
        else [p.stem for p in expression_paths]
    )
    if len(labels) != len(expression_paths):
        raise ValueError("cohort_labels length must match expressions length")

    loaded: list[tuple[ad.AnnData, str, bool, dict[str, tuple[int, str]]]] = []
    for path in expression_paths:
        ad_i, mc_i, c1_i = _load_sparse_anndata(path, layer=layer)
        gmap = _resolve_unique_gene_map(ad_i, gene_id_column)
        loaded.append((ad_i, mc_i, c1_i, gmap))

    shared_keys = sorted(set.intersection(*(set(item[3].keys()) for item in loaded)))
    if not shared_keys:
        raise ValueError("merge_cohorts found zero shared unique features across inputs")

    all_c1 = all(item[2] for item in loaded)
    shared_obs_cols = sorted(
        set.intersection(*(set(str(c) for c in item[0].obs.columns) for item in loaded))
    )

    mats: list[sp.csr_matrix] = []
    obs_frames: list[pd.DataFrame] = []
    summary_rows: list[dict[str, Any]] = []
    total_obs_before = 0
    for idx, ((ad_i, mc_i, c1_i, gmap), lbl) in enumerate(zip(loaded, labels, strict=True)):
        col_indices = [gmap[k][0] for k in shared_keys]
        sub_mat = ad_i.X.tocsr()[:, col_indices]
        mats.append(sub_mat)
        sub_obs = (
            ad_i.obs[shared_obs_cols].copy()
            if shared_obs_cols
            else pd.DataFrame(index=ad_i.obs.index)
        )
        sub_obs.index = pd.Index([f"{lbl}_{i}_{oid}" for i, oid in enumerate(sub_obs.index)])
        sub_obs[cohort_column] = lbl
        obs_frames.append(sub_obs)
        total_obs_before += int(ad_i.n_obs)
        summary_rows.append(
            {
                "cohort": lbl,
                "n_obs": int(ad_i.n_obs),
                "n_vars_input": int(ad_i.n_vars),
                "n_vars_shared": len(shared_keys),
                "input_measurement_class": mc_i,
                "input_count_1_verified": bool(c1_i),
                "cohort_index": idx,
            }
        )

    merged_mat = sp.vstack(mats, format="csr")
    merged_obs = pd.concat(obs_frames, axis=0)
    first_map = loaded[0][3]
    var_index = pd.Index([first_map[k][1] for k in shared_keys])
    var_df = pd.DataFrame(index=var_index)
    if gene_id_column is not None:
        var_df[gene_id_column] = shared_keys
    if var_df.index.has_duplicates:
        var_df["source_symbol"] = var_df.index.astype(str)
        var_df.index = pd.Index(shared_keys)

    layers: dict[str, Any] = {"counts": merged_mat.copy()} if all_c1 else {}
    uns: dict[str, Any] = (
        {}
        if all_c1
        else {
            "representation": "continuous_normalized",
            "transformation": "noncount_ancestor",
            "devharness_transform": {
                "representation": "continuous_normalized",
                "transformation": "noncount_ancestor",
            },
        }
    )
    out_ad = ad.AnnData(X=merged_mat, obs=merged_obs, var=var_df, layers=layers, uns=uns)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    out_ad.write_h5ad(output_path)

    return {
        "operation": "merge_cohorts",
        "output_path": str(output_path),
        "n_obs_before": total_obs_before,
        "n_obs_after": int(merged_mat.shape[0]),
        "n_vars_before": min(int(item[0].n_vars) for item in loaded),
        "n_vars_after": len(shared_keys),
        "retained_obs_fraction": 1.0,
        "retained_vars_fraction": (
            float(len(shared_keys) / max(1, min(int(item[0].n_vars) for item in loaded)))
        ),
        "count_preserving": True,
        "measurement_class": "raw_integer_counts" if all_c1 else "continuous_normalized",
        "count_1_verified": bool(all_c1),
        "summary_rows": summary_rows,
        "clinical_release_allowed": False,
    }


def _normalize_log1p_transform(
    expression_path: Path,
    *,
    output_path: Path,
    layer: str | None = None,
    target_sum: float = 10_000.0,
) -> dict[str, Any]:
    if not np.isfinite(target_sum) or target_sum <= 0.0:
        raise ValueError("target_sum must be positive and finite")
    adata, _meas_class, _c1 = _load_sparse_anndata(expression_path, layer=layer)
    mat = adata.X.tocsr().astype(np.float64, copy=True)
    row_sums = np.asarray(mat.sum(axis=1), dtype=np.float64).reshape(-1)
    scales = np.where(row_sums > 0.0, float(target_sum) / np.maximum(row_sums, 1e-12), 0.0)
    norm_mat = sp.diags(scales) @ mat
    norm_csr = norm_mat.tocsr()
    norm_csr.data = np.log1p(np.maximum(norm_csr.data, 0.0))
    out_ad = ad.AnnData(
        X=norm_csr,
        obs=adata.obs.copy(),
        var=adata.var.copy(),
        obsm=dict(adata.obsm),
        uns={
            "log1p": {"base": None},
            "devharness_transform": {
                "representation": "normalized_expression",
                "transformation": "log1p",
                "target_sum": float(target_sum),
            },
        },
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    out_ad.write_h5ad(output_path)
    return {
        "operation": "normalize_log1p",
        "output_path": str(output_path),
        "n_obs_before": int(adata.n_obs),
        "n_obs_after": int(out_ad.n_obs),
        "n_vars_before": int(adata.n_vars),
        "n_vars_after": int(out_ad.n_vars),
        "retained_obs_fraction": 1.0,
        "retained_vars_fraction": 1.0,
        "count_preserving": False,
        "measurement_class": "continuous_normalized",
        "count_1_verified": False,
        "summary_rows": [
            {
                "operation": "normalize_log1p",
                "target_sum": float(target_sum),
                "n_obs": int(out_ad.n_obs),
                "n_vars": int(out_ad.n_vars),
            }
        ],
        "clinical_release_allowed": False,
    }


def run_dataset_transform(
    *,
    operation: TransformOperation,
    output_path: Path,
    expression_path: Path | None = None,
    expression_paths: Sequence[Path] = (),
    layer: str | None = None,
    min_genes: int | None = None,
    max_genes: int | None = None,
    min_counts: float | None = None,
    max_counts: float | None = None,
    max_pct_mito: float | None = None,
    obs_in: Mapping[str, Sequence[str]] | None = None,
    obs_not_in: Mapping[str, Sequence[str]] | None = None,
    min_cells_per_gene: int | None = None,
    min_gene_counts: float | None = None,
    group_column: str | None = None,
    cohort_labels: Sequence[str] | None = None,
    cohort_column: str = "cohort",
    gene_id_column: str | None = None,
    target_sum: float = 10_000.0,
) -> dict[str, Any]:
    """Run a certified Tier-1 dataset transformation with strict COUNT-1 tracking."""
    if operation == "qc_filter":
        if expression_path is None:
            raise ValueError("qc_filter requires 'expression'")
        return _qc_filter_transform(
            expression_path,
            output_path=output_path,
            layer=layer,
            min_genes=min_genes,
            max_genes=max_genes,
            min_counts=min_counts,
            max_counts=max_counts,
            max_pct_mito=max_pct_mito,
            obs_in=obs_in,
            obs_not_in=obs_not_in,
            min_cells_per_gene=min_cells_per_gene,
            min_gene_counts=min_gene_counts,
            group_column=group_column,
        )
    if operation == "merge_cohorts":
        paths = list(expression_paths)
        if not paths and expression_path is not None:
            paths = [expression_path]
        return _merge_cohorts_transform(
            paths,
            output_path=output_path,
            cohort_labels=cohort_labels,
            cohort_column=cohort_column,
            gene_id_column=gene_id_column,
            layer=layer,
        )
    if operation == "normalize_log1p":
        if expression_path is None:
            raise ValueError("normalize_log1p requires 'expression'")
        return _normalize_log1p_transform(
            expression_path,
            output_path=output_path,
            layer=layer,
            target_sum=target_sum,
        )
    raise ValueError(f"Unsupported dataset_transform operation: {operation!r}")
