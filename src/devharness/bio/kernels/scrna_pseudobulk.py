"""Sparse-streaming donor pseudobulk DE kernel (zero dense cell caps, separation-safe)."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from scipy import sparse

from devharness.bio.design import (
    conflicting_unit_labels,
    extract_biological_units,
    is_batch_identity,
    missing_design_labels,
)
from devharness.bio.kernels.bulk_de import run_bulk_de
from devharness.bio.measurement import inspect_expression_artifact
from devharness.bio.storage import ChunkedExpressionStore


def _build_donor_metadata(
    obs: pd.DataFrame,
    keep_mask: np.ndarray,
    eligible_donors: Sequence[str],
    *,
    resolved_unit_col: str,
    condition_column: str,
    covariates: Sequence[str],
) -> pd.DataFrame:
    retained = obs.loc[keep_mask & obs["_unit_id"].isin(eligible_donors)]
    for col in (condition_column, *covariates):
        if missing_design_labels(retained[col]):
            raise ValueError(f"DESIGN_MISMATCH: missing donor labels for '{col}'")
    meta_rows: list[dict[str, Any]] = []
    for d in eligible_donors:
        sub_obs = obs.loc[keep_mask & (obs["_unit_id"] == d)]
        conds = sub_obs[condition_column].astype(str).unique().tolist()
        if len(conds) != 1:
            raise ValueError(f"Donor '{d}' spans multiple condition levels: {conds}")
        row_meta: dict[str, Any] = {
            resolved_unit_col: d,
            condition_column: conds[0],
            "cell_count": int(len(sub_obs)),
        }
        for cov in covariates:
            vals = sub_obs[cov].unique()
            if len(vals) != 1 or pd.isna(vals[0]):
                raise ValueError(
                    f"Donor '{d}' spans multiple values or missing data for covariate '{cov}'"
                )
            row_meta[cov] = vals[0]
        meta_rows.append(row_meta)
    return pd.DataFrame(meta_rows).set_index(resolved_unit_col, drop=False)


def _cell_mask(obs: pd.DataFrame, column: str | None, target: str | None) -> np.ndarray:
    if column is None:
        if target is not None:
            raise ValueError("DESIGN_MISMATCH: target_cell_type requires cell_type_column")
    else:
        if column not in obs.columns:
            raise KeyError(f"Cell type column '{column}' missing from obs")
        if missing_design_labels(obs[column]):
            raise ValueError("DESIGN_MISMATCH: missing cell type labels")
        if target is not None:
            return np.asarray(obs[column].astype(str) == str(target), dtype=bool)
    return np.ones(len(obs), dtype=bool)


def aggregate_donor_pseudobulk(
    store: ChunkedExpressionStore,
    *,
    condition_column: str,
    unit_column: str | None = None,
    cell_type_column: str | None = None,
    target_cell_type: str | None = None,
    covariates: Sequence[str] = (),
    min_cells_per_donor: int = 5,
) -> tuple[np.ndarray, pd.DataFrame]:
    """Sum sparse CSR cell chunks into donor-level pseudobulk counts without dense cell RAM."""
    obs = store.obs_frame.copy()
    if condition_column not in obs.columns:
        raise KeyError(f"Condition column '{condition_column}' missing from obs")
    for cov in covariates:
        if cov not in obs.columns:
            raise KeyError(f"Covariate column '{cov}' missing from obs")
    units, resolved_unit_col = extract_biological_units(obs, unit_column=unit_column)
    if conflicting_unit_labels(obs, units, resolved_unit_col):
        raise ValueError("UNIT_UNVERIFIED: conflicting pseudobulk unit assignments")
    fields = [condition_column, resolved_unit_col, *covariates]
    if len(fields) != len(set(fields)) or set(fields).intersection(
        {"_unit_id", "_arm", "cell_count", "total_counts"}
    ):
        raise ValueError("DESIGN_MISMATCH: conflicting pseudobulk metadata roles")
    keep_mask = _cell_mask(obs, cell_type_column, target_cell_type)
    # Preserve recognized nuisance identities through exploratory aggregation.
    # Inference must still explicitly declare the varying ones.
    known = [c for c in obs if is_batch_identity(c) and c not in fields]
    covariates = [*covariates, *known]
    obs["_unit_id"] = units

    kept_units = obs.loc[keep_mask, "_unit_id"].astype(str).tolist()
    donor_counts_cells = pd.Series(kept_units).value_counts()
    eligible_donors = sorted(
        str(d) for d, cnt in donor_counts_cells.items() if int(cnt) >= min_cells_per_donor
    )
    if not eligible_donors:
        raise ValueError("No biological units satisfy min_cells_per_donor")

    donor_index = {d: i for i, d in enumerate(eligible_donors)}
    n_donors = len(eligible_donors)
    pb_matrix = np.zeros((store.n_vars, n_donors), dtype=np.float64)

    offset = 0
    for block in store.iter_csr_blocks(block_rows=2048):
        n_rows = block.shape[0]
        sub_mask = keep_mask[offset : offset + n_rows]
        if np.any(sub_mask):
            sub_block = block[sub_mask]
            sub_units = obs.iloc[offset : offset + n_rows].loc[sub_mask, "_unit_id"].astype(str)
            pairs = [(idx, donor_index[d]) for idx, d in enumerate(sub_units) if d in donor_index]
            if pairs:
                r_ids, c_ids = zip(*pairs, strict=True)
                indicator = sparse.csr_matrix(
                    (np.ones(len(pairs), dtype=np.float64), (r_ids, c_ids)),
                    shape=(sub_block.shape[0], n_donors),
                )
                pb_matrix += (sub_block.T @ indicator).toarray()
        offset += n_rows

    pb_meta = _build_donor_metadata(
        obs,
        keep_mask,
        eligible_donors,
        resolved_unit_col=resolved_unit_col,
        condition_column=condition_column,
        covariates=covariates,
    )
    return pb_matrix, pb_meta


def _pseudobulk_formula(metadata: pd.DataFrame, covariates: Sequence[str]) -> str:
    """Preserve quantitative donor values and nominal batch IDs in every fold."""
    terms = ["_arm"]
    for cov in covariates:
        if metadata[cov].nunique() < 2:
            continue
        numeric = pd.api.types.is_numeric_dtype(metadata[cov])
        if is_batch_identity(cov) or not numeric or pd.api.types.is_bool_dtype(metadata[cov]):
            terms.append(f"C({cov})")
        else:
            terms.append(cov)
    return "~ " + " + ".join(terms)


def run_scrna_pseudobulk_dreamlet(
    expression_path: Path,
    *,
    condition_column: str,
    numerator: str,
    denominator: str,
    unit_column: str | None = None,
    cell_type_column: str | None = None,
    target_cell_type: str | None = None,
    covariates: Sequence[str] = (),
    layer: str | None = None,
    min_cells_per_donor: int = 5,
    min_donors_per_arm: int = 2,
    fdr: float = 0.05,
    compute_lodo: bool = True,
) -> dict[str, Any]:
    """Run donor-level pseudobulk DE on sparse scRNA-seq with separation-safe inference & LODO."""
    insp = inspect_expression_artifact(expression_path, layer=layer)
    if not insp.count_1_verified:
        raise PermissionError(
            f"COUNT-1 verification failed for scrna_pseudobulk_dreamlet: {insp.reasons}"
        )
    store = ChunkedExpressionStore(expression_path, layer=insp.selected_layer)
    pb_counts, pb_meta = aggregate_donor_pseudobulk(
        store,
        condition_column=condition_column,
        unit_column=unit_column,
        cell_type_column=cell_type_column,
        target_cell_type=target_cell_type,
        covariates=covariates,
        min_cells_per_donor=min_cells_per_donor,
    )
    keep_mask = pb_meta[condition_column].isin([denominator, numerator]).to_numpy()
    if not np.all(keep_mask):
        pb_counts = pb_counts[:, keep_mask]
        pb_meta = pb_meta.iloc[keep_mask].copy()
    pb_meta["_arm"] = (pb_meta[condition_column].astype(str) == numerator).astype(int)
    n_num = int((pb_meta["_arm"] == 1).sum())
    n_den = int((pb_meta["_arm"] == 0).sum())
    if min(n_num, n_den) < min_donors_per_arm:
        raise ValueError(
            f"Insufficient biological units per arm ({n_num} vs {n_den}); "
            "cells do not count as independent donors"
        )

    pb_formula = _pseudobulk_formula(pb_meta, covariates)
    primary = run_bulk_de(
        pb_counts,
        store.var_names,
        pb_meta,
        formula=pb_formula,
        target_term="_arm",
        measurement_class="raw_integer_counts",
        fdr=fdr,
    )
    lodo_results: dict[str, list[dict[str, Any]]] = {}
    skipped_lodo_donors: list[str] = []
    if compute_lodo and len(pb_meta) >= 5:
        donors: Sequence[str] = [str(d) for d in pb_meta.index.tolist()]
        for idx, omitted in enumerate(donors):
            sub_meta = pb_meta.drop(index=omitted)
            if min(int((sub_meta["_arm"] == 1).sum()), int((sub_meta["_arm"] == 0).sum())) < 2:
                skipped_lodo_donors.append(omitted)
                continue
            sub_formula = _pseudobulk_formula(sub_meta, covariates)
            sub_counts = np.delete(pb_counts, idx, axis=1)
            try:
                fit = run_bulk_de(
                    sub_counts,
                    store.var_names,
                    sub_meta,
                    formula=sub_formula,
                    target_term="_arm",
                    measurement_class="raw_integer_counts",
                    fdr=fdr,
                )
            except ValueError:
                skipped_lodo_donors.append(omitted)
                continue
            lodo_results[omitted] = fit["rows"]

    return {
        "kernel_id": "scrna_pseudobulk_dreamlet",
        "cells_count_as_independent_donors": False,
        "clinical_release_allowed": False,
        "selected_layer": insp.selected_layer,
        "formula": pb_formula,
        "n_cells_observed": store.n_obs,
        "n_genes": store.n_vars,
        "donor_count": len(pb_meta),
        "arm_donor_counts": {numerator: n_num, denominator: n_den},
        "normalization": primary["normalization"],
        "rows": primary["rows"],
        "lodo_fits": lodo_results,
        "skipped_lodo_donors": skipped_lodo_donors,
    }


def run_pseudobulk_aggregate(
    expression_path: Path,
    *,
    output_h5ad_path: Path,
    condition_column: str,
    unit_column: str | None = None,
    cell_type_column: str | None = None,
    target_cell_type: str | None = None,
    covariates: Sequence[str] = (),
    layer: str | None = None,
    min_cells_per_donor: int = 5,
) -> dict[str, Any]:
    """Aggregate raw integer scRNA counts into a count-preserving donor pseudobulk H5AD + tables."""
    import anndata as ad

    insp = inspect_expression_artifact(expression_path, layer=layer)
    if not insp.count_1_verified:
        raise PermissionError(
            f"COUNT-1 verification failed for pseudobulk_aggregate: {insp.reasons}"
        )
    store = ChunkedExpressionStore(expression_path, layer=insp.selected_layer)
    pb_counts, pb_meta = aggregate_donor_pseudobulk(
        store,
        condition_column=condition_column,
        unit_column=unit_column,
        cell_type_column=cell_type_column,
        target_cell_type=target_cell_type,
        covariates=covariates,
        min_cells_per_donor=min_cells_per_donor,
    )
    int_counts = np.rint(pb_counts).astype(np.int64)
    pb_meta_out = pb_meta.copy()
    # The aggregate index is the H5AD observation key. Carry it on the
    # separate metadata table without replacing the biological unit column.
    sample_keys = pb_meta_out.index.astype(str)
    units, resolved_column = extract_biological_units(pb_meta_out, unit_column=unit_column)
    if (
        resolved_column.casefold() in {"sample", "sample_id"}
        or not sample_keys.is_unique
        or sample_keys.tolist() != units
        or any(
            pb_meta_out[c].astype(str).tolist() != units
            for c in pb_meta_out.columns
            if str(c).casefold() in {"sample", "sample_id"}
        )
    ):
        raise ValueError("KEY_MISMATCH: conflicting or duplicate pseudobulk observation keys")
    # Keep the index dataset distinct from the named unit data column.
    pb_meta_out.index = pb_meta_out.index.rename(None)
    pb_meta_out["sample_id"] = sample_keys
    pb_meta_out["total_counts"] = int_counts.sum(axis=0).astype(np.int64)
    pb_mat = sparse.csr_matrix(int_counts.T)
    out_ad = ad.AnnData(
        X=pb_mat,
        obs=pb_meta_out,
        var=pd.DataFrame(index=pd.Index([str(g) for g in store.var_names])),
        layers={"counts": pb_mat.copy()},
    )
    output_h5ad_path.parent.mkdir(parents=True, exist_ok=True)
    out_ad.write_h5ad(output_h5ad_path)

    cell_count_rows: list[dict[str, Any]] = []
    if cell_type_column and cell_type_column in store.obs_frame.columns:
        obs_all = store.obs_frame.copy()
        units_all, resolved_ucol = extract_biological_units(obs_all, unit_column=unit_column)
        obs_all["_unit_id"] = units_all
        ct_tab = pd.crosstab(obs_all["_unit_id"], obs_all[cell_type_column].astype(str))
        cond_by_unit = obs_all.groupby("_unit_id")[condition_column].first().astype(str).to_dict()
        for uid in sorted(ct_tab.index.tolist()):
            row_c: dict[str, Any] = {
                resolved_ucol: str(uid),
                condition_column: str(cond_by_unit.get(uid, "")),
            }
            for col in sorted(ct_tab.columns.tolist()):
                row_c[str(col)] = int(ct_tab.loc[uid, col])
            cell_count_rows.append(row_c)

    return {
        "kernel_id": "pseudobulk_aggregate",
        "output_h5ad_path": str(output_h5ad_path),
        "selected_layer": insp.selected_layer,
        "n_cells_observed": int(store.n_obs),
        "n_genes": int(store.n_vars),
        "donor_count": int(len(pb_meta_out)),
        "biological_unit_count": int(len(pb_meta_out)),
        "metadata_rows": pb_meta_out.reset_index(drop=True).to_dict(orient="records"),
        "cell_count_rows": cell_count_rows,
        "count_1_verified": True,
        "measurement_class": "raw_integer_counts",
        "clinical_release_allowed": False,
    }
