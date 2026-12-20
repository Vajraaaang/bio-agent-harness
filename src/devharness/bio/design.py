"""Design-matrix rank/conditioning, rational alias proof, donor forensics, and answerability."""

from __future__ import annotations

import hashlib
import json
import math
import re
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from itertools import combinations, product
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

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
    has_unit_intercept = bool(np.all(values[:, 0] == 1.0))
    raw_rank = int(np.linalg.matrix_rank(values))
    raw_number = float(np.linalg.cond(values))
    standardized = values.copy()
    if has_unit_intercept and values.shape[1] > 1:
        centers = values[:, 1:].mean(axis=0)
        centered = values[:, 1:] - centers[None, :]
        rms = np.sqrt(np.mean(centered**2, axis=0))
        if not np.isfinite(centered).all() or not np.isfinite(rms).all():
            raise ValueError("design_diagnostic_scaling_nonfinite")
        scales = np.where(rms > 0, rms, 1.0)
        standardized[:, 1:] = centered / scales[None, :]
    elif not has_unit_intercept:
        rms = np.sqrt(np.mean(values**2, axis=0))
        if not np.isfinite(rms).all():
            raise ValueError("design_diagnostic_scaling_nonfinite")
        scales = np.where(rms > 0, rms, 1.0)
        standardized = values / scales[None, :]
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


_CATEGORICAL_RE = re.compile(
    r"^C\(\s*([A-Za-z_][A-Za-z0-9_.-]*)\s*"
    r"(?:,\s*Treatment\(\s*reference\s*=\s*(['\"])([^'\"]+)\2\s*\))?\s*\)$"
)
_BARE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_.-]*$")


@dataclass(frozen=True)
class _FormulaFactor:
    column: str
    categorical: bool = False
    reference: str | None = None


def _split_top_level(expr: str, seps: set[str]) -> list[tuple[str, str]]:
    """Split formula RHS by top-level operators outside parens and quotes."""
    parts: list[tuple[str, str]] = []
    buf: list[str] = []
    depth = 0
    quote: str | None = None
    last_op = "+"
    for ch in expr:
        if quote is not None:
            buf.append(ch)
            if ch == quote:
                quote = None
            continue
        if ch in {"'", '"'}:
            quote = ch
            buf.append(ch)
        elif ch == "(":
            depth += 1
            buf.append(ch)
        elif ch == ")":
            depth -= 1
            if depth < 0:
                raise ValueError("Unsafe or unsupported formula syntax: unmatched ')'")
            buf.append(ch)
        elif depth == 0 and ch in seps:
            token = "".join(buf).strip()
            if not token:
                raise ValueError("Unsafe or unsupported formula syntax: empty term")
            parts.append((last_op, token))
            buf.clear()
            last_op = ch
        else:
            buf.append(ch)
    if depth != 0 or quote is not None:
        raise ValueError("Unsafe or unsupported formula syntax: unclosed group or quote")
    tail = "".join(buf).strip()
    if not tail:
        raise ValueError("Unsafe or unsupported formula syntax: trailing operator")
    parts.append((last_op, tail))
    return parts


def _parse_single_factor(token: str, columns: set[str]) -> _FormulaFactor:
    m = _CATEGORICAL_RE.fullmatch(token.strip())
    if m is not None:
        col, _, ref = m.groups()
        if col not in columns:
            raise KeyError(f"Formula references unknown column '{col}'")
        return _FormulaFactor(column=col, categorical=True, reference=ref)
    if _BARE_IDENT_RE.fullmatch(token.strip()):
        col = token.strip()
        if col not in columns:
            raise KeyError(f"Formula references unknown column '{col}'")
        return _FormulaFactor(column=col, categorical=False, reference=None)
    raise ValueError(f"Unsafe or unsupported formula token: {token!r}")


def _expand_term_factors(term: str, col_set: set[str]) -> list[tuple[_FormulaFactor, ...]]:
    star_parts = _split_top_level(term, {"*"})
    if len(star_parts) > 5:
        raise ValueError("Formula interaction order exceeds maximum allowed (5)")
    factor_groups = [
        tuple(_parse_single_factor(tok, col_set) for _, tok in _split_top_level(sp, {":"}))
        for _, sp in star_parts
    ]
    expanded: list[tuple[_FormulaFactor, ...]] = []
    n_grp = len(factor_groups)
    for r in range(1, n_grp + 1):
        for combo in combinations(range(n_grp), r):
            expanded.append(tuple(f for idx in combo for f in factor_groups[idx]))
    return expanded


def parse_safe_formula(
    formula: str,
    columns: Sequence[str],
) -> tuple[bool, list[tuple[_FormulaFactor, ...]]]:
    """Parse a strict non-eval R-style RHS formula into intercept flag and interaction terms."""
    if not isinstance(formula, str) or len(formula) > 2048:
        raise ValueError("Formula must be a concise string")
    text = formula.strip()
    if "~" in text:
        lhs, rhs = text.split("~", 1)
        if lhs.strip() or "~" in rhs:
            raise ValueError("Only single right-hand-side formulas ('~ ...') are allowed")
        text = rhs.strip()
    if not text:
        return True, []

    col_set = {str(c) for c in columns}
    has_intercept = True
    seen_terms: dict[tuple[str, ...], tuple[_FormulaFactor, ...]] = {}

    for op, raw_term in _split_top_level(text, {"+", "-"}):
        term = raw_term.strip()
        if op == "-":
            if term != "1":
                raise ValueError(f"Unsupported subtraction term '- {term}' in formula")
            has_intercept = False
            continue
        if term in {"0", "1"}:
            has_intercept = term == "1"
            continue
        for merged in _expand_term_factors(term, col_set):
            key = tuple(f.column for f in merged)
            # A repeat may be collapsed only if its coding and references
            # agree. Otherwise term order would select the fitted contrast.
            if seen_terms.setdefault(key, merged) != merged:
                raise ValueError("conflicting_formula_coding: inconsistent repeated term")
            if len(seen_terms) > 64:
                raise ValueError("Expanded formula exceeds maximum term count (64)")
    return has_intercept, list(seen_terms.values())


def extract_formula_columns(formula: str, columns: Sequence[str]) -> set[str]:
    """Return the set of metadata column names referenced by a safe formula."""
    _, terms = parse_safe_formula(formula, columns)
    return {factor.column for term in terms for factor in term}


def _encode_factor_columns(
    series: pd.Series,
    factor: _FormulaFactor,
    *,
    drop_reference: bool,
) -> list[tuple[str, np.ndarray]]:
    is_cat = (
        factor.categorical
        or pd.api.types.is_bool_dtype(series)
        or isinstance(series.dtype, pd.CategoricalDtype)
        or not pd.api.types.is_numeric_dtype(series)
    )
    if not is_cat:
        vals = pd.to_numeric(series, errors="raise").to_numpy(dtype=float)
        if not np.isfinite(vals).all():
            raise ValueError(f"Numeric covariate '{factor.column}' contains non-finite entries")
        return [(factor.column, vals)]

    if series.isna().any():
        raise ValueError(f"Categorical covariate '{factor.column}' contains missing/NA entries")
    raw_str = series.astype(str).tolist()
    levels = sorted(set(raw_str))
    if not levels:
        raise ValueError(f"Categorical covariate '{factor.column}' is empty")
    ref = factor.reference
    if ref is not None:
        if ref not in levels:
            raise ValueError(f"Reference level {ref!r} absent from column '{factor.column}'")
        ordered = [ref] + [lvl for lvl in levels if lvl != ref]
    else:
        ordered = levels
    emitted = ordered[1:] if drop_reference else ordered
    prefix = f"C({factor.column})" if factor.categorical else factor.column
    tag = "T." if drop_reference else ""
    out: list[tuple[str, np.ndarray]] = []
    arr = np.asarray(raw_str, dtype=object)
    for lvl in emitted:
        out.append((f"{prefix}[{tag}{lvl}]", (arr == lvl).astype(float)))
    return out


def _build_design_from_parsed(
    has_intercept: bool,
    terms: Sequence[tuple[_FormulaFactor, ...]],
    df: pd.DataFrame,
) -> pd.DataFrame:
    out_cols: dict[str, np.ndarray] = {}
    if has_intercept:
        out_cols["Intercept"] = np.ones(len(df), dtype=float)

    first_cat_full_rank = not has_intercept
    for term in terms:
        if len(term) == 1:
            encoded = _encode_factor_columns(
                df[term[0].column],
                term[0],
                drop_reference=not first_cat_full_rank,
            )
            if (
                encoded
                and first_cat_full_rank
                and (
                    term[0].categorical
                    or pd.api.types.is_bool_dtype(df[term[0].column])
                    or isinstance(df[term[0].column].dtype, pd.CategoricalDtype)
                    or not pd.api.types.is_numeric_dtype(df[term[0].column])
                )
            ):
                first_cat_full_rank = False
            for name, vec in encoded:
                out_cols[name] = vec
        else:
            blocks = [_encode_factor_columns(df[f.column], f, drop_reference=True) for f in term]
            for prod_items in product(*blocks):
                name = ":".join(item[0] for item in prod_items)
                vec = prod_items[0][1].copy()
                for _, next_vec in prod_items[1:]:
                    vec = vec * next_vec
                out_cols[name] = vec

    if not out_cols:
        raise ValueError("Design formula produced zero columns")
    return pd.DataFrame(out_cols, index=df.index)


def build_design_matrix(formula: str, df: pd.DataFrame) -> pd.DataFrame:
    """Safely construct a finite design DataFrame without eval() or Patsy dmatrix()."""
    if df.empty:
        raise ValueError("Metadata DataFrame cannot be empty")
    cols = [str(c) for c in df.columns]
    has_intercept, terms = parse_safe_formula(formula, cols)
    return _build_design_from_parsed(has_intercept, terms, df)


def require_design_condition(
    matrix: Any,
    *,
    condition_number_limit: float = DESIGN_CONDITION_NUMBER_LIMIT,
) -> dict[str, Any]:
    """Fail closed if design is rank-deficient, saturated, or ill-conditioned."""
    diag = design_matrix_diagnostics(matrix, condition_number_limit=condition_number_limit)
    if diag["rank"] != diag["column_count"] or diag["standardized_rank"] != diag["column_count"]:
        raise ValueError("rank_deficient_design")
    if diag["residual_df"] <= 0:
        raise ValueError("zero_residual_df")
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


def _collapse_constant_units(
    df: pd.DataFrame, units: list[str], model_cols: Sequence[str]
) -> pd.DataFrame:
    if len(set(units)) >= len(df) or not model_cols:
        return df
    tagged = df.copy()
    tagged["_unit_tmp"] = units
    max_nunique = int(
        tagged.groupby("_unit_tmp", sort=False)[list(model_cols)].nunique(dropna=False).max().max()
    )
    if max_nunique <= 1:
        return tagged.groupby("_unit_tmp", sort=False, as_index=False).first()
    return df


def _target_alias_witness(design_df: pd.DataFrame, target_column: str) -> dict[str, Any] | None:
    mat = np.asarray(design_df, dtype=float)
    if mat.shape[1] < 2:
        return None
    prefixes = (f"{target_column}[", f"C({target_column})[")
    target_indices = [
        i for i, c in enumerate(design_df.columns) if c == target_column or c.startswith(prefixes)
    ]
    for target_idx in target_indices:
        nuis = [[float(x) for x in mat[:, j]] for j in range(mat.shape[1]) if j != target_idx]
        proof = alias_proof(nuis, [float(x) for x in mat[:, target_idx]])
        if proof is not None:
            return proof
    return None


def _unit_level_counts(df: pd.DataFrame, units: list[str], target_column: str) -> dict[str, int]:
    unit_to_levels: dict[str, set[str]] = {}
    for u, lvl in zip(units, df[target_column].astype(str), strict=True):
        unit_to_levels.setdefault(u, set()).add(lvl)
    return {
        lvl: sum(1 for lvls in unit_to_levels.values() if lvl in lvls)
        for lvl in sorted(df[target_column].astype(str).unique())
    }


def _audit_unit_level_between_design(
    df: pd.DataFrame,
    units: list[str],
    model_cols: Sequence[str],
    *,
    full_formula: str,
    target_column: str,
    condition_number_limit: float,
    diag: dict[str, Any],
    refusal_codes: list[str],
    alias_witness: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Enforce unit-level residual df & rank for between-unit targets with repeated measures."""
    tagged = df.copy()
    tagged["_unit_tmp"] = units
    col_max_nu = (
        tagged.groupby("_unit_tmp", sort=False)[list(model_cols)].nunique(dropna=False).max()
    )
    if int(col_max_nu[target_column]) > 1:
        pair_counts = Counter(zip(units, df[target_column].astype(str).tolist(), strict=True))
        diag["unit_target_pair_count"] = len(pair_counts)
        if max(pair_counts.values(), default=0) > 1:
            if "pseudoreplicated_within_unit_target" not in refusal_codes:
                refusal_codes.append("pseudoreplicated_within_unit_target")
        return alias_witness
    unit_inv_cols = {c for c in model_cols if int(col_max_nu[c]) <= 1}
    has_int_u, parsed_terms = parse_safe_formula(full_formula, [str(c) for c in df.columns])
    unit_terms = [t for t in parsed_terms if all(f.column in unit_inv_cols for f in t)]
    if not (has_int_u or unit_terms):
        return alias_witness
    unit_df = tagged.groupby("_unit_tmp", sort=False, as_index=False).first()
    unit_design_df = _build_design_from_parsed(has_int_u, unit_terms, unit_df)
    unit_diag = design_matrix_diagnostics(
        np.asarray(unit_design_df, dtype=float),
        condition_number_limit=condition_number_limit,
    )
    diag["unit_residual_df"] = unit_diag["residual_df"]
    if (
        unit_diag["rank"] != unit_diag["column_count"]
        or unit_diag["standardized_rank"] != unit_diag["column_count"]
    ):
        if "rank_deficient_or_confounded_design" not in refusal_codes:
            refusal_codes.append("rank_deficient_or_confounded_design")
        if alias_witness is None:
            alias_witness = _target_alias_witness(unit_design_df, target_column)
    elif not unit_diag["condition_number_validated"]:
        if "ill_conditioned_design" not in refusal_codes:
            refusal_codes.append("ill_conditioned_design")
    if unit_diag["residual_df"] <= 0:
        if "zero_residual_df" not in refusal_codes:
            refusal_codes.append("zero_residual_df")
        refusal_codes.append("pseudoreplicated_zero_unit_residual_df")
    return alias_witness


def bulk_design_digest(
    design: pd.DataFrame, units: Sequence[str], unit_column: str, target: str
) -> str:
    """Bind the audited numeric design to ordered samples, unit assignment and target."""
    header = [list(design.columns), list(design.index), list(units), unit_column, target]
    digest = hashlib.sha256(json.dumps(header, separators=(",", ":")).encode())
    digest.update(np.asarray(design, dtype="<f8").tobytes())
    return digest.hexdigest()


def check_embedded_bulk_design(
    embedded: pd.DataFrame, aligned: pd.DataFrame, unit_column: str | None
) -> None:
    """Do not let an external sample sheet erase known batch or repeated-unit evidence."""
    for col in embedded.columns.intersection(aligned.columns):
        if embedded[col].astype(str).tolist() != aligned[col].astype(str).tolist():
            raise ValueError("KEY_MISMATCH: conflicting embedded metadata")
    for col in embedded.columns.difference(aligned.columns):
        if str(col).casefold() in _NUISANCE_CANDIDATES and (
            embedded[col].isna().any() or embedded[col].nunique() != 1
        ):
            raise ValueError("DESIGN_MISMATCH: unresolved embedded batch")
        if str(col).casefold() in BIOLOGICAL_UNIT_COLUMNS:
            units, _ = extract_biological_units(aligned, unit_column=unit_column)
            groups = embedded[col].astype(str).str.strip().tolist()
            if pd.Series(units).groupby(groups).nunique().gt(1).any():
                raise ValueError("UNIT_UNVERIFIED: conflicting embedded units")


def bulk_identity_columns(
    columns: Sequence[str], unit: str | None, batches: Sequence[str], target: str
) -> list[str]:
    """Find CSV identity fields, including potential evidence outside the formula."""
    declared = {unit, target, *batches}
    return [
        name
        for name in columns
        if name in declared
        or name.casefold() in BIOLOGICAL_UNIT_COLUMNS
        or name.casefold() in _NUISANCE_CANDIDATES
    ]


def is_batch_identity(column: str) -> bool:
    """Names reserved for nominal technical identities by the bulk audit."""
    return column.casefold() in _NUISANCE_CANDIDATES


def bulk_model_metadata(df: pd.DataFrame) -> pd.DataFrame:
    """Interpret recognized batch IDs as labels at both audit and fit."""
    nominal = {
        col: "category"
        for col in df.columns
        if is_batch_identity(str(col))
        and pd.api.types.is_numeric_dtype(df[col])
        and df[col].nunique() > 1
    }
    return df.astype(nominal) if nominal else df


def missing_design_labels(series: pd.Series) -> bool:
    """Also catch blank labels produced by missing categorical codes in stores."""
    return bool(
        series.isna().any()
        or series.astype(str)
        .str.strip()
        .str.casefold()
        .isin({"", "nan", "na", "none", "unknown", "<na>"})
        .any()
    )


def bulk_target_refusal(
    design: pd.DataFrame, target: str, terms: Sequence[tuple[_FormulaFactor, ...]]
) -> str | None:
    """Require an additive arm difference on the actual model basis."""
    if any(len(term) > 1 and any(f.column == target for f in term) for term in terms):
        return "unsupported_arm_contrast"
    columns = [
        col for col in design if col == target or col.startswith((f"{target}[", f"C({target})["))
    ]
    if len(columns) != 1:
        return "unsupported_arm_contrast"
    levels = np.unique(design[columns[0]].to_numpy(dtype=float))
    if len(levels) > 2 and columns[0] == target:
        return None  # Quantitative slope.
    if len(levels) != 2:
        return "unsupported_arm_contrast"
    if levels[1] - levels[0] != 1.0:
        return "unsupported_binary_target_scale"
    # Constant shifts in both arms must be absorbed entirely by nuisance
    # terms. Full dummy blocks can do this without a named intercept.
    nuisance = design.drop(columns=columns).to_numpy(dtype=float)
    if nuisance.shape[1] == 0:
        return "unsupported_arm_contrast"
    augmented = np.column_stack([nuisance, np.ones(len(design))])
    if np.linalg.matrix_rank(augmented) != np.linalg.matrix_rank(nuisance):
        return "unsupported_arm_contrast"
    return None


def _ambiguous_numeric_batch(
    df: pd.DataFrame, col: str, terms: Sequence[tuple[_FormulaFactor, ...]]
) -> bool:
    # Custom names are only known to the audit. Require an explicit formula
    # that also carries their nominal semantics to the kernel.
    return (
        not is_batch_identity(col)
        and pd.api.types.is_numeric_dtype(df[col])
        and not pd.api.types.is_bool_dtype(df[col])
        and df[col].nunique() > 1
        and any(f.column == col and not f.categorical for term in terms for f in term)
    )


def conflicting_unit_labels(df: pd.DataFrame, units: Sequence[str], column: str) -> bool:
    """Do not split a known biological unit into independent rows by renaming it."""
    if column.casefold() in {"sample", "sample_id"} or df[column].isna().any():
        return True
    selected = pd.Series(units, index=df.index)
    for name in df.columns:
        if str(name).casefold() in BIOLOGICAL_UNIT_COLUMNS and name != column:
            known = df[name].astype(str).str.strip()
            if selected.groupby(known).nunique().gt(1).any():
                return True
    return False


def _bulk_design_refusals(
    df: pd.DataFrame,
    units: list[str],
    unit_column: str,
    formula: str,
    batch_columns: Sequence[str],
    target: str,
    minimum_units: int,
    design: pd.DataFrame,
    diagnostics: dict[str, Any],
) -> list[str]:
    """The legacy bulk estimator consumes one row per observation without aggregation."""
    refusals = []
    _, terms = parse_safe_formula(formula, list(df.columns))
    main = {term[0].column: term[0] for term in terms if len(term) == 1}
    if target not in main:
        refusals.append("target_column_absent_from_formula")
    elif missing_design_labels(df[target]):
        refusals.append("DESIGN_MISMATCH")
    elif reason := bulk_target_refusal(design, target, terms):
        refusals.append(reason)
    candidates = {str(c) for c in df.columns if str(c).casefold() in _NUISANCE_CANDIDATES}
    batches = candidates.union(batch_columns)
    for col in batches:
        if (
            missing_design_labels(df[col])
            or _ambiguous_numeric_batch(df, col, terms)
            or (df[col].nunique() > 1 and (col not in main or col == target or col == unit_column))
        ):
            refusals.append("DESIGN_MISMATCH")
            break
    if conflicting_unit_labels(df, units, unit_column):
        refusals.append("UNIT_UNVERIFIED")
    if len(set(units)) < len(df):
        # Only units with within-unit variation contribute to a blocked contrast.
        distinct = df[target].groupby(units).nunique()
        paired = int(distinct.gt(1).sum())
        diagnostics["paired_biological_units"] = paired
        if paired < minimum_units:
            refusals.append("insufficient_paired_biological_units")
        if paired != len(distinct):
            refusals.append("PAIR_INCOMPLETE")
        block = main.get(unit_column)
        if (
            block is None
            or unit_column == target
            or (pd.api.types.is_numeric_dtype(df[unit_column]) and not block.categorical)
            or df[unit_column].astype(str).tolist() != units
            or len(set(zip(units, df[target].astype(str), strict=True))) < len(df)
        ):
            refusals.append("Pseudoreplication")
    return refusals


def _design_report(
    diag: dict[str, Any],
    requested: pd.DataFrame,
    modeled: pd.DataFrame,
    formula: str,
    limit: float,
) -> dict[str, Any]:
    """Keep legacy requested diagnostics separate from the nominal matrix used by every gate."""
    if requested is modeled:
        return diag
    original = design_matrix_diagnostics(
        build_design_matrix(formula, requested), condition_number_limit=limit
    )
    return {
        **diag,
        **original,
        "diagnostic_scope": "requested_formula",
        "nominal_batch_rank": diag["rank"],
        "nominal_batch_columns": diag["column_count"],
        "consumed_design": diag,
    }


def check_answerability(
    metadata: Path | pd.DataFrame,
    *,
    formula: str,
    target_column: str,
    batch_columns: Sequence[str] = (),
    unit_column: str | None = None,
    require_independent_donors: bool = True,
    bulk_fit: bool = False,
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
    used_cols = extract_formula_columns(rhs or "1", [str(c) for c in df.columns])

    effective_terms = [rhs] if rhs else ["1"]
    forced_batches = [b for b in batch_columns if b not in used_cols]
    for batch_col in batch_columns:
        if batch_col not in df.columns:
            raise KeyError(f"Declared batch column '{batch_col}' missing from metadata")
    effective_terms.extend(f"C({b})" for b in forced_batches)

    excluded_nuisance = {target_column, resolved_unit_col, *batch_columns, *used_cols}
    undeclared = [
        str(col)
        for col in df.columns
        if str(col).casefold() in _NUISANCE_CANDIDATES and str(col) not in excluded_nuisance
    ]

    full_formula = "~ " + " + ".join(effective_terms)
    model_cols = sorted(
        extract_formula_columns(full_formula, [str(c) for c in df.columns]) | {target_column}
    )
    eval_df = _collapse_constant_units(df, units, model_cols)
    model_df = bulk_model_metadata(eval_df) if bulk_fit else eval_df
    design_df = build_design_matrix(full_formula, model_df)
    diag = design_matrix_diagnostics(
        np.asarray(design_df, dtype=float), condition_number_limit=condition_number_limit
    )

    refusal_codes: list[str] = []
    alias_witness: dict[str, Any] | None = None
    if target_column not in used_cols:
        refusal_codes.append("target_column_absent_from_formula")
    if forced_batches:
        refusal_codes.append("confounded_batch_dropped_checked_jointly")
    if diag["rank"] != diag["column_count"] or diag["standardized_rank"] != diag["column_count"]:
        refusal_codes.append("rank_deficient_or_confounded_design")
        alias_witness = _target_alias_witness(design_df, target_column)
    elif not diag["condition_number_validated"]:
        refusal_codes.append("ill_conditioned_design")
    if diag["residual_df"] <= 0:
        refusal_codes.append("zero_residual_df")

    if len(unique_units) < len(df) and len(eval_df) == len(df) and model_cols:
        alias_witness = _audit_unit_level_between_design(
            model_df,
            units,
            model_cols,
            full_formula=full_formula,
            target_column=target_column,
            condition_number_limit=condition_number_limit,
            diag=diag,
            refusal_codes=refusal_codes,
            alias_witness=alias_witness,
        )

    level_unit_counts = _unit_level_counts(df, units, target_column)
    _, parsed_full_terms = parse_safe_formula(full_formula, [str(c) for c in df.columns])
    target_is_formula_cat = any(
        f.column == target_column and f.categorical for term in parsed_full_terms for f in term
    )
    is_numeric_target = (
        pd.api.types.is_numeric_dtype(df[target_column])
        and not pd.api.types.is_bool_dtype(df[target_column])
        and not target_is_formula_cat
    )
    if require_independent_donors:
        if is_numeric_target and len(level_unit_counts) >= max(3, 2 * min_units_per_arm):
            unit_vals = pd.to_numeric(eval_df[target_column], errors="raise").to_numpy(dtype=float)
            if not np.isfinite(unit_vals).all() or float(np.ptp(unit_vals)) <= 0.0:
                refusal_codes.append("insufficient_biological_units_per_arm")
        elif any(c < min_units_per_arm for c in level_unit_counts.values()):
            refusal_codes.append("insufficient_biological_units_per_arm")
        if len(unique_units) < 2 * min_units_per_arm:
            refusal_codes.append("insufficient_total_biological_units")

    fatal = {
        "target_column_absent_from_formula",
        "rank_deficient_or_confounded_design",
        "ill_conditioned_design",
        "zero_residual_df",
        "pseudoreplicated_zero_unit_residual_df",
        "pseudoreplicated_within_unit_target",
        "insufficient_biological_units_per_arm",
        "insufficient_total_biological_units",
    }
    bulk_refusals = (
        _bulk_design_refusals(
            df,
            units,
            resolved_unit_col,
            formula,
            batch_columns,
            target_column,
            2 * min_units_per_arm,
            design_df,
            diag,
        )
        if bulk_fit
        else []
    )
    refusal_codes.extend(code for code in bulk_refusals if code not in refusal_codes)
    answerable = not bulk_refusals and not any(code in fatal for code in refusal_codes)
    return {
        "answerable": bool(answerable),
        "epistemic_state": "E1" if answerable else "E_ABSTAIN",
        "formula_checked": full_formula,
        **(
            {
                "bulk_design_sha256": bulk_design_digest(
                    design_df, units, resolved_unit_col, target_column
                )
            }
            if bulk_fit and answerable
            else {}
        ),
        "forced_batch_columns": forced_batches,
        "undeclared_batch_warnings": sorted(undeclared),
        "biological_unit_column": resolved_unit_col,
        "biological_unit_count": len(unique_units),
        "observation_count": int(len(df)),
        "level_unit_counts": level_unit_counts,
        "alias_proof": alias_witness,
        "diagnostics": _design_report(
            diag, eval_df, model_df, full_formula, condition_number_limit
        ),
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
    sex_conflicting: list[str] = []
    if sex_column and sex_column in obs_df.columns:
        unit_sex: dict[str, set[str]] = {}
        for u, s in zip(units, obs_df[sex_column].astype(str), strict=True):
            unit_sex.setdefault(u, set()).add(s.strip().casefold())
        sex_conflicting = sorted(d for d, decls in unit_sex.items() if len(decls) > 1)
        if sex_conflicting:
            findings.append("conflicting_sex_declarations")
        if pseudobulk_profiles and var_names:
            var_upper = {str(g).upper(): idx for idx, g in enumerate(var_names)}
            xist_idx = var_upper.get("XIST")
            y_indices = [
                var_upper[g] for g in ("RPS4Y1", "DDX3Y", "UTY", "KDM5D") if g in var_upper
            ]
            if xist_idx is not None and y_indices:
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
        "sex_conflicting_donors": sex_conflicting,
        "findings": findings,
        "caveat": "Genotype-free expression checks cannot prove donor independence.",
    }
