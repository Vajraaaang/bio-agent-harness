"""Formula and contrast audits. Parse formula algebra, never evaluate caller Python."""

import ast
import math
from collections import defaultdict
from collections.abc import Mapping, Sequence
from decimal import Decimal
from numbers import Real
from typing import Any

import numpy as np
import patsy  # type: ignore[import-untyped]

from ..models import Refusal, require

DESIGN_CONDITION_NUMBER_LIMIT = 1000.0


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
    intercepts = np.all(values == 1.0, axis=0)
    has_unit_intercept = bool(intercepts.any())
    raw_rank = int(np.linalg.matrix_rank(values))
    raw_number = float(np.linalg.cond(values))
    standardized = values.copy()
    if has_unit_intercept and not intercepts.all():
        centers = values[:, ~intercepts].mean(axis=0)
        centered = values[:, ~intercepts] - centers[None, :]
        rms = np.sqrt(np.mean(centered**2, axis=0))
        if not np.isfinite(centered).all() or not np.isfinite(rms).all():
            raise ValueError("design_diagnostic_scaling_nonfinite")
        scales = np.where(rms > 0, rms, 1.0)
        standardized[:, ~intercepts] = centered / scales[None, :]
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


def _factor(code: str, columns: Mapping[str, Any], categorical: set[str]) -> Any:
    """Allow names, Q("non-standard name") and C(variable) in arbitrary terms."""
    expr = ast.parse(code, mode="eval").body
    force = False
    if isinstance(expr, ast.Call) and isinstance(expr.func, ast.Name) and expr.func.id == "C":
        require(len(expr.args) == 1 and not expr.keywords, "INVALID_FACTOR")
        force = True
        expr = expr.args[0]
    if isinstance(expr, ast.Name):
        key = expr.id
    elif (
        isinstance(expr, ast.Call)
        and isinstance(expr.func, ast.Name)
        and expr.func.id == "Q"
        and len(expr.args) == 1
        and not expr.keywords
        and isinstance(expr.args[0], ast.Constant)
        and isinstance(expr.args[0].value, str)
    ):
        key = expr.args[0].value
    else:
        raise Refusal("INVALID_FACTOR")
    require(key in columns, "UNKNOWN_FACTOR")
    return patsy.LookupFactor(key, force_categorical=force or key in categorical)


def _row_space(
    x: Any, rank: int, names: list[str], c: Any, *, original: Any | None = None
) -> tuple[list[str], bool]:
    """Test contrast membership and identify aliases in dimensionless coordinates."""
    if not rank:
        return names, False
    if rank == len(names):
        return [], True
    # Select the same singular directions as the rank check *before* changing
    # units. X.T @ U_r spans the retained row space. Divide it and c by the
    # original column norms, then orthonormalize in those coordinates.
    left, _, _ = np.linalg.svd(x, full_matrices=False)
    scales = np.linalg.norm(x if original is None else original, axis=0)
    scales[scales == 0] = 1
    basis, _ = np.linalg.qr((x / scales).T @ left[:, :rank])
    # I - QQ.T gives alias weights on the diagonal and the nonestimable
    # part of c. Allow rounding in the orthogonalization and projections.
    tolerance = 8 * np.finfo(float).eps * max(x.shape)
    weights = 1 - (basis**2).sum(axis=1)
    aliases = [name for name, w in zip(names, weights, strict=True) if w > tolerance]
    direction = (c / np.max(np.abs(c))) / scales
    direction /= np.max(np.abs(direction))
    residual = direction - basis @ (basis.T @ direction)
    return aliases, bool(np.linalg.norm(residual) <= tolerance * np.linalg.norm(direction))


def _check_labels(values: Sequence[Any], *, batch: bool = False) -> None:
    """Reject ambiguous categories before grouping or NumPy string coercion."""
    strings = isinstance(values[0], str)
    for v in values:
        if strings:
            valid = isinstance(v, str) and bool(v) and v == v.strip() and ":" not in v
        else:
            valid = isinstance(v, (int, np.integer)) and not isinstance(v, bool)
            if batch and isinstance(v, (float, np.floating)):
                valid = math.isfinite(v)
        require(valid, "MISSING_BATCH" if batch else "UNIT_UNVERIFIED")


def check_design(
    formula: str,
    data: Mapping[str, Sequence[Any]],
    contrast: Sequence[float] | Mapping[str, float],
    *,
    unit: str = "unit",
    arm: str = "arm",
    drop_incomplete: bool = False,
    condition_number_limit: float = DESIGN_CONDITION_NUMBER_LIMIT,
) -> dict[str, Any]:
    """Audit one observation per unit/arm. Only a valid audit permits fitting.

    A repeated unit requires an explicit blocking term. Missing pairs are
    refused unless the caller opts in to exclusion before building the matrix.
    """
    require(bool(data) and len({len(v) for v in data.values()}) == 1, "KEY_MISMATCH")
    # Series iterate in row order but integer subscripts can address labels.
    # Compare Python scalars so mixed signed/unsigned IDs never promote to float.
    data = {
        key: tuple(v.item() if isinstance(v, (np.integer, np.floating)) else v for v in values)
        for key, values in data.items()
    }
    if unit == "unit" and unit not in data and "donor" in data:
        unit = "donor"
    if arm == "arm" and arm not in data and "condition" in data:
        arm = "condition"
    require(unit in data and len(data[unit]), "UNIT_UNVERIFIED")
    grouped: dict[Any, set[Any]] = defaultdict(set)
    arms = data.get(arm, ["all"] * len(data[unit]))
    _check_labels(data[unit])
    _check_labels(arms)
    if "batch" in data:
        _check_labels(data["batch"], batch=True)
    for donor, group in zip(data[unit], arms, strict=True):
        require(group not in grouped[donor], "PSEUDOREPLICATION")
        grouped[donor].add(group)
    levels = set(arms)
    repeated = any(len(groups) > 1 for groups in grouped.values())
    try:
        desc = patsy.ModelDesc.from_formula(formula)
        require(not desc.lhs_termlist, "INVALID_FORMULA")
        terms = [
            patsy.Term([_factor(f.code, data, {unit, arm, "batch"}) for f in term.factors])
            for term in desc.rhs_termlist
        ]
        factors = {f.name() for t in terms for f in t.factors}
        main_effects = {t.factors[0].name() for t in terms if len(t.factors) == 1}
        # A library-keyed string covariate can carry the exact same unit IDs
        # under their dataset name. A numeric trend or a partial match cannot
        # substitute for the categorical blocking factor.
        blocked = unit in main_effects or any(
            all(type(value) is str for value in data[name]) and data[name] == data[unit]
            for name in main_effects
        )
        require(not repeated or blocked, "UNBLOCKED_REPEATS")
        missing = {u for u, groups in grouped.items() if repeated and groups != levels}
        require(not missing or drop_incomplete is True, "PAIR_INCOMPLETE")
        keep = [i for i, u in enumerate(data[unit]) if u not in missing]
        require(keep, "PAIR_INCOMPLETE")
        subset = {}
        for key in factors:
            selected = [data[key][i] for i in keep]
            # Check before even np.asarray: mixed strings and numbers can
            # silently turn a missing value or infinity into a category.
            require(
                all(
                    (isinstance(v, str) and v.strip())
                    or (isinstance(v, (Real, Decimal, np.bool_)) and math.isfinite(v))
                    for v in selected
                ),
                "MISSING_COVARIATE",
            )
            # Let Patsy distinguish categorical factors from numeric covariates
            # before array conversion can round distinct integer levels together.
            subset[key] = selected
        if not subset:  # Patsy cannot infer the row count for an intercept alone.
            require(len(terms) == 1, "INVALID_FORMULA")
            x = np.ones((len(keep), 1))
            names = ["Intercept"]
            term_columns = {"Intercept": names}
        else:
            matrix = patsy.dmatrix(patsy.ModelDesc([], terms), subset, NA_action="raise")
            names = list(matrix.design_info.column_names)
            term_columns = {t: names[s] for t, s in matrix.design_info.term_name_slices.items()}
            x = np.asarray(matrix)
    except (patsy.PatsyError, SyntaxError) as exc:
        raise Refusal("INVALID_FORMULA") from exc
    if isinstance(contrast, Mapping):
        require(set(contrast) <= set(names), "INVALID_CONTRAST")
        contrast = [contrast.get(n, 0.0) for n in names]
    require(
        len(contrast) == len(names)
        and all(
            isinstance(v, (int, float, np.integer, np.floating)) and not isinstance(v, bool)
            for v in contrast
        ),
        "INVALID_CONTRAST",
    )
    c = np.asarray(contrast, dtype=float)
    require(np.isfinite(c).all() and c.any(), "INVALID_CONTRAST")
    audit = design_matrix_diagnostics(x, condition_number_limit=condition_number_limit)
    rank = audit["rank"]
    aliases, estimable = _row_space(x, rank, names, c)
    confounded = [
        t
        for t, cols in term_columns.items()
        if t != "Intercept" and set(cols).intersection(aliases)
    ]
    issues = []
    if not estimable:
        issues.append("NOT_ESTIMABLE")
    if aliases:
        issues.append("CONFOUNDED")
    elif not audit["condition_number_validated"]:
        issues.append("ILL_CONDITIONED")
        _, _, vt = np.linalg.svd(x, full_matrices=False)
        weights = abs(vt[-1])
        confounded = [n for n, w in zip(names, weights, strict=True) if w >= weights.max() * 0.01]
    # Batch-specific slopes alone do not control for batch intercepts.
    if "batch" in data and "batch" not in main_effects and estimable:
        batches = [data["batch"][i] for i in keep]
        _, first, codes, sizes = np.unique(
            np.asarray(batches, dtype=object),
            return_index=True,
            return_inverse=True,
            return_counts=True,
        )
        # Center within batches after subtracting an anchor for exact cancellation
        # of constant columns. Preserve the grand mean only with an intercept.
        adjusted = x - x[first[codes]]
        totals = np.zeros((len(sizes), x.shape[1]))
        np.add.at(totals, codes, adjusted)
        adjusted -= (totals / sizes[:, None])[codes]
        if any(not term.factors for term in terms):
            adjusted += x.mean(axis=0)
        # Bound ||[X, batch]||₂ by the sum of the two operator norms.
        # Roundoff in a nearly zero residual must not set its own rank cutoff.
        scale = np.linalg.norm(x, ord=2) + math.sqrt(sizes.max())
        tolerance = np.finfo(float).eps * max(len(x), x.shape[1] + len(sizes)) * scale
        adjusted_rank = int(np.linalg.matrix_rank(adjusted, tol=tolerance))
        involved, adjusted_estimable = _row_space(adjusted, adjusted_rank, names, c, original=x)
        if not adjusted_estimable:
            confounded = sorted(
                {
                    "batch",
                    *confounded,
                    *(
                        t
                        for t, cols in term_columns.items()
                        if t != "Intercept" and set(cols).intersection(involved)
                    ),
                }
            )
            issues.append("BATCH_CONFOUNDED")
    if audit["residual_df"] < 1:
        issues.append("NO_RESIDUAL_DF")
    if any(
        sum(g in groups for u, groups in grouped.items() if u not in missing) < 2 for g in levels
    ):
        issues.append("INSUFFICIENT_REPLICATION")
    guidance = []
    if blocked and not repeated and len(levels) > 1:
        guidance.append(
            f"{unit} nested within {arm}: aggregate by donor or consider limma::duplicateCorrelation"
        )
    return {
        **audit,
        "valid": not issues,
        "issues": issues,
        "columns": names,
        "contrast": c.tolist(),
        "estimable": estimable,
        "confounded_terms": confounded,
        "aliased_columns": aliases,
        "guidance": guidance,
        "included_rows": keep,
        "excluded_units": sorted(map(str, missing)),
    }
