"""Design-matrix rank/conditioning, rational alias proof, donor forensics, and answerability."""

from __future__ import annotations

import math
from collections.abc import Sequence
from fractions import Fraction
from itertools import combinations
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
from patsy import dmatrix

from devharness.bio.storage import ChunkedExpressionStore

DESIGN_CONDITION_NUMBER_LIMIT = 1000.0
BIOLOGICAL_UNIT_COLUMNS: tuple[str, ...] = (
    "biological_unit_id",
    "donor_id",
    "donor",
    "subject_id",
    "subject",
    "animal_id",
    "individual",
    "specimen_id",
)
_PSEUDO_UNIT_NAMES = frozenset({"cell", "cell_id", "barcode", "barcodes", "library", "library_id"})
_NUISANCE_CANDIDATES = frozenset(
    {"batch", "plate", "run", "lane", "site", "center", "flowcell", "prep", "sequencing_run"}
)


def design_matrix_diagnostics(
    matrix: Any,
    *,
    condition_number_limit: float = DESIGN_CONDITION_NUMBER_LIMIT,
) -> dict[str, Any]:
    """Validate raw and RMS-standardized design rank and condition number (limit <= 1000)."""
    if (
        isinstance(condition_number_limit, bool)
        or not isinstance(condition_number_limit, (int, float))
        or not math.isfinite(condition_number_limit)
        or not 1.0 <= condition_number_limit <= DESIGN_CONDITION_NUMBER_LIMIT
    ):
        raise ValueError("condition_number_limit must be finite in [1, 1000]")
    values = np.asarray(matrix, dtype=float)
    if values.ndim != 2 or not values.size or not np.isfinite(values).all():
        raise ValueError("design_matrix_must_be_nonempty_finite_and_two_dimensional")
    if not np.all(values[:, 0] == 1.0):
        raise ValueError("design_diagnostic_requires_explicit_unit_intercept_in_first_column")
    raw_rank = int(np.linalg.matrix_rank(values))
    raw_number = float(np.linalg.cond(values))
    standardized = values.copy()
    if values.shape[1] > 1:
        centers = values[:, 1:].mean(axis=0)
        centered = values[:, 1:] - centers[None, :]
        rms = np.sqrt(np.mean(centered**2, axis=0))
        if not np.isfinite(centered).all() or not np.isfinite(rms).all():
            raise ValueError("design_diagnostic_scaling_nonfinite")
        scales = np.where(rms > 0, rms, 1.0)
        standardized[:, 1:] = centered / scales[None, :]
    std_rank = int(np.linalg.matrix_rank(standardized))
    std_number = float(np.linalg.cond(standardized))
    valid = (
        raw_rank == values.shape[1]
        and std_rank == values.shape[1]
        and math.isfinite(raw_number)
        and math.isfinite(std_number)
        and raw_number <= condition_number_limit
        and std_number <= condition_number_limit
    )
    return {
        "rank": raw_rank,
        "standardized_rank": std_rank,
        "column_count": int(values.shape[1]),
        "row_count": int(values.shape[0]),
        "residual_df": int(values.shape[0] - raw_rank),
        "raw_condition_number": raw_number if math.isfinite(raw_number) else None,
        "standardized_condition_number": std_number if math.isfinite(std_number) else None,
        "condition_number_validated": bool(valid),
        "condition_number_limit": float(condition_number_limit),
    }


def require_design_condition(
    matrix: Any,
    *,
    condition_number_limit: float = DESIGN_CONDITION_NUMBER_LIMIT,
) -> dict[str, Any]:
    """Fail closed if design is rank-deficient or ill-conditioned."""
    diag = design_matrix_diagnostics(matrix, condition_number_limit=condition_number_limit)
    if diag["rank"] != diag["column_count"] or diag["standardized_rank"] != diag["column_count"]:
        raise ValueError("rank_deficient_design")
    if not diag["condition_number_validated"]:
        raise ValueError(
            f"ill_conditioned_design: raw={diag['raw_condition_number']}, "
            f"std={diag['standardized_condition_number']}, limit={condition_number_limit}"
        )
    return diag


def alias_proof(
    nuisance_columns: Sequence[Sequence[float]],
    candidate_entries: Sequence[float],
) -> dict[str, Any] | None:
    """Prove exact rational linear dependence of candidate column on nuisance_columns."""
    if not nuisance_columns:
        return None
    a = np.asarray(nuisance_columns, dtype=float).T
    b = np.asarray(candidate_entries, dtype=float)
    coeffs, _, _, _ = np.linalg.lstsq(a, b, rcond=None)
    rats = [Fraction(float(c)).limit_denominator(4096) for c in coeffs]
    if all(abs(float(r) - float(c)) < 1e-9 for r, c in zip(rats, coeffs, strict=True)):
        reconstructed = np.zeros_like(b)
        for col, rat in zip(nuisance_columns, rats, strict=True):
            reconstructed = reconstructed + np.asarray(col, dtype=float) * float(rat)
        if np.allclose(reconstructed, b, atol=1e-9, rtol=0.0):
            return {"coefficients": [str(r) for r in rats], "exact": True}
    return None


def _load_metadata_frame(path: Path) -> pd.DataFrame:
    p = Path(path)
    name = p.name.lower()
    if name.endswith(".csv"):
        return pd.read_csv(p)
    if name.endswith(".tsv"):
        return pd.read_csv(p, sep="\t")
    if name.endswith(".parquet") or name.endswith(".pq"):
        return pq.read_table(p).to_pandas()
    store = ChunkedExpressionStore(p)
    return store.obs_frame


def extract_biological_units(
    source: Path | pd.DataFrame,
    *,
    unit_column: str | None = None,
) -> tuple[list[str], str]:
    """Extract biological unit IDs across CSV, TSV, Parquet, H5AD, Zarr, or DataFrame."""
    df = source if isinstance(source, pd.DataFrame) else _load_metadata_frame(source)
    if unit_column is not None:
        if unit_column.casefold() in _PSEUDO_UNIT_NAMES:
            raise ValueError(
                f"Column '{unit_column}' is a technical/cell label, not a biological unit"
            )
        if unit_column not in df.columns:
            raise KeyError(f"Declared biological unit column '{unit_column}' not found")
        col = unit_column
    else:
        lower_map = {str(c).casefold(): str(c) for c in df.columns}
        matched = next((lower_map[c] for c in BIOLOGICAL_UNIT_COLUMNS if c in lower_map), None)
        if matched is None:
            raise ValueError(
                "No recognized biological unit column found; expected one of "
                + ", ".join(BIOLOGICAL_UNIT_COLUMNS)
            )
        col = matched
    raw_vals = df[col].astype(str).str.strip().tolist()
    if not raw_vals or any(
        not v or v.lower() in {"nan", "none", "na", "unknown"} for v in raw_vals
    ):
        raise ValueError("Biological unit labels must be non-empty and known")
    return raw_vals, col


def check_answerability(
    metadata: Path | pd.DataFrame,
    *,
    formula: str,
    target_column: str,
    batch_columns: Sequence[str] = (),
    unit_column: str | None = None,
    require_independent_donors: bool = True,
    min_units_per_arm: int = 2,
    condition_number_limit: float = DESIGN_CONDITION_NUMBER_LIMIT,
) -> dict[str, Any]:
    """Audit biological units, confounded batch drops, undeclared nuisances, rank, and cond."""
    df = metadata.copy() if isinstance(metadata, pd.DataFrame) else _load_metadata_frame(metadata)
    if target_column not in df.columns:
        raise KeyError(f"Target column '{target_column}' missing from metadata")

    units, resolved_unit_col = extract_biological_units(df, unit_column=unit_column)
    unique_units = sorted(set(units))

    rhs = formula.strip().removeprefix("~").strip()
    effective_terms = [rhs] if rhs else ["1"]
    formula_lower = rhs.casefold()
    forced_batches: list[str] = []
    for batch_col in batch_columns:
        if batch_col not in df.columns:
            raise KeyError(f"Declared batch column '{batch_col}' missing from metadata")
        if batch_col.casefold() not in formula_lower:
            effective_terms.append(f"C({batch_col})")
            forced_batches.append(batch_col)

    undeclared = [
        str(col)
        for col in df.columns
        if str(col).casefold() in _NUISANCE_CANDIDATES
        and str(col) != target_column
        and str(col) != resolved_unit_col
        and str(col) not in batch_columns
        and str(col).casefold() not in formula_lower
    ]

    full_formula = "~ " + " + ".join(effective_terms)
    design_mat = np.asarray(dmatrix(full_formula, df, return_type="dataframe"), dtype=float)
    diag = design_matrix_diagnostics(design_mat, condition_number_limit=condition_number_limit)

    refusal_codes: list[str] = []
    if forced_batches:
        refusal_codes.append("confounded_batch_dropped_checked_jointly")
    if diag["rank"] != diag["column_count"] or diag["standardized_rank"] != diag["column_count"]:
        refusal_codes.append("rank_deficient_or_confounded_design")
    elif not diag["condition_number_validated"]:
        refusal_codes.append("ill_conditioned_design")
    if diag["residual_df"] <= 0:
        refusal_codes.append("zero_residual_df")

    # Donor-level count check across target levels
    unit_to_levels: dict[str, set[str]] = {}
    for u, lvl in zip(units, df[target_column].astype(str), strict=True):
        unit_to_levels.setdefault(u, set()).add(lvl)
    level_unit_counts: dict[str, int] = {}
    for lvl in sorted(df[target_column].astype(str).unique()):
        level_unit_counts[lvl] = sum(1 for lvls in unit_to_levels.values() if lvl in lvls)
    if require_independent_donors and any(
        c < min_units_per_arm for c in level_unit_counts.values()
    ):
        refusal_codes.append("insufficient_biological_units_per_arm")
    if require_independent_donors and len(unique_units) < 2 * min_units_per_arm:
        refusal_codes.append("insufficient_total_biological_units")

    answerable = not any(
        code
        in {
            "rank_deficient_or_confounded_design",
            "ill_conditioned_design",
            "zero_residual_df",
            "insufficient_biological_units_per_arm",
            "insufficient_total_biological_units",
        }
        for code in refusal_codes
    )
    return {
        "answerable": bool(answerable),
        "epistemic_state": "E1" if answerable else "E_ABSTAIN",
        "formula_checked": full_formula,
        "forced_batch_columns": forced_batches,
        "undeclared_batch_warnings": sorted(undeclared),
        "biological_unit_column": resolved_unit_col,
        "biological_unit_count": len(unique_units),
        "observation_count": int(len(df)),
        "level_unit_counts": level_unit_counts,
        "diagnostics": diag,
        "refusal_codes": refusal_codes,
    }


def donor_forensics(
    obs_df: pd.DataFrame,
    pseudobulk_profiles: dict[str, np.ndarray] | None = None,
    *,
    unit_column: str | None = None,
    sex_column: str | None = None,
    var_names: Sequence[str] = (),
) -> dict[str, Any]:
    """Run expression-level donor sanity checks (duplicates and optional XIST/Y concordance)."""
    units, resolved_col = extract_biological_units(obs_df, unit_column=unit_column)
    findings: list[str] = []
    duplicate_pairs: list[dict[str, Any]] = []
    if pseudobulk_profiles:
        items = list(pseudobulk_profiles.items())
        for (a, x), (b, y) in combinations(items, 2):
            sx, sy = float(x.sum()), float(y.sum())
            if sx <= 0 or sy <= 0:
                continue
            px, py = x / sx, y / sy
            tv = float(np.abs(px - py).sum() / 2.0)
            corr = (
                float(np.clip(np.corrcoef(px, py)[0, 1], -1.0, 1.0))
                if np.ptp(px) > 0 and np.ptp(py) > 0
                else 0.0
            )
            if tv <= 0.005 and corr >= 0.9999:
                duplicate_pairs.append(
                    {"donors": [a, b], "total_variation": tv, "correlation": corr}
                )
                findings.append(f"near_duplicate_donor_profiles:{a},{b}")

    sex_discordant: list[str] = []
    if pseudobulk_profiles and sex_column and sex_column in obs_df.columns and var_names:
        var_upper = {str(g).upper(): idx for idx, g in enumerate(var_names)}
        xist_idx = var_upper.get("XIST")
        y_indices = [var_upper[g] for g in ("RPS4Y1", "DDX3Y", "UTY", "KDM5D") if g in var_upper]
        if xist_idx is not None and y_indices:
            unit_sex: dict[str, set[str]] = {}
            for u, s in zip(units, obs_df[sex_column].astype(str), strict=True):
                unit_sex.setdefault(u, set()).add(s.strip().casefold())
            for donor, vec in pseudobulk_profiles.items():
                decls = unit_sex.get(donor, set())
                if len(decls) != 1:
                    continue
                decl = next(iter(decls))
                xist_val = float(vec[xist_idx])
                y_val = float(sum(vec[i] for i in y_indices))
                if (
                    decl in {"f", "female", "xx"}
                    and y_val >= 5.0
                    and y_val >= 5.0 * max(1.0, xist_val)
                ):
                    sex_discordant.append(donor)
                elif (
                    decl in {"m", "male", "xy"}
                    and xist_val >= 5.0
                    and xist_val >= 5.0 * max(1.0, y_val)
                ):
                    sex_discordant.append(donor)
            if sex_discordant:
                findings.append("sex_marker_discordance")

    return {
        "biological_unit_column": resolved_col,
        "biological_unit_count": len(set(units)),
        "duplicate_pairs": duplicate_pairs,
        "sex_discordant_donors": sex_discordant,
        "findings": findings,
        "caveat": "Genotype-free expression checks cannot prove donor independence.",
    }
