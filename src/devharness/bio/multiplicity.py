"""Multiplicity adjustment (BH/BY/Holm/stageR) and finite tabular verification."""

from __future__ import annotations

import math
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
from scipy.stats import false_discovery_control

from devharness.custody.canonical import parse_strict_json

Procedure = Literal["BH", "BY", "holm", "stageR_OFDR"]
_P_COLUMNS = ("p_value", "pvalue", "pval", "p")
_Q_COLUMNS = ("q_value", "qvalue", "padj", "fdr", "adj_p_val")
_OPTIONAL_WALD_COLUMNS = frozenset({"se", "lower", "upper", "t_stat", "wald_stat"})


def adjust_probabilities(
    p_values: Sequence[float | None],
    *,
    method: Literal["BH", "BY", "holm"] = "BH",
) -> list[float | None]:
    """Adjust p-values preserving 0 <= p <= q <= 1 and mapping failed (None) rows to p=1 in m."""
    if not p_values:
        return []
    clean: list[float] = []
    for p in p_values:
        if p is None:
            clean.append(1.0)
        else:
            if isinstance(p, bool) or not isinstance(p, (int, float)) or not math.isfinite(p):
                raise ValueError("Probabilities must be finite numbers or None")
            if not 0.0 <= float(p) <= 1.0:
                raise ValueError(f"Probability {p} outside [0, 1]")
            clean.append(float(p))
    if method in ("BH", "BY"):
        raw_q = false_discovery_control(np.asarray(clean, dtype=float), method=method.lower())
        adj = [float(x) for x in raw_q]
    elif method == "holm":
        total = len(clean)
        adj = [0.0] * total
        prev = 0.0
        for rank, idx in enumerate(sorted(range(total), key=clean.__getitem__)):
            prev = min(1.0, max(prev, (total - rank) * clean[idx]))
            adj[idx] = prev
    else:
        raise ValueError(f"Unknown multiplicity procedure: {method}")

    out: list[float | None] = []
    for orig, q in zip(p_values, adj, strict=True):
        if orig is None:
            out.append(None)
        else:
            p_val = float(orig)
            q_val = min(1.0, max(p_val, float(q)))
            out.append(q_val)
    return out


def adjust_stage_r_ofdr(
    screen_p: Sequence[float | None],
    children_p: Sequence[Sequence[float | None]],
    *,
    alpha: float = 0.05,
    screen_method: Literal["BH", "BY"] = "BH",
) -> tuple[list[float | None], list[list[float | None]]]:
    """Two-stage stageR OFDR adjustment across omnibus screen and child contrasts."""
    if len(screen_p) != len(children_p):
        raise ValueError("screen_p and children_p lengths must match")
    parent_q = adjust_probabilities(screen_p, method=screen_method)
    selected = sum(1 for q in parent_q if q is not None and q <= alpha)
    total = len(parent_q)
    child_q: list[list[float | None]] = []
    for q_par, row in zip(parent_q, children_p, strict=True):
        if q_par is None or q_par > alpha or selected == 0:
            child_q.append([None if p is None else 1.0 for p in row])
            continue
        within = adjust_probabilities(row, method="holm")
        scaled: list[float | None] = []
        for p_orig, q_w in zip(row, within, strict=True):
            if p_orig is None or q_w is None:
                scaled.append(None)
            else:
                scaled.append(max(q_par, min(1.0, q_w * total / selected)))
        child_q.append(scaled)
    return parent_q, child_q


FlatProcedure = Literal["BH", "BY", "holm"]


def _verify_family(
    df: pd.DataFrame,
    expected_features: Sequence[str],
    method: FlatProcedure,
    prefiltered: frozenset[str],
) -> dict[str, int]:
    """Verify one ordered DE contrast, with eligibility supplied independently of results."""
    required = {"feature_id", "status", "effect", "p_value", "q_value"}
    if not df.columns.is_unique or not required.issubset(df.columns):
        raise ValueError("Missing or ambiguous DE columns")
    keys = tuple(expected_features)
    if (
        not keys
        or any(not isinstance(k, str) or not k.strip() for k in keys)
        or len(set(keys)) != len(keys)
        or not prefiltered.issubset(keys)
        or tuple(df["feature_id"]) != keys
    ):
        raise ValueError("DE family census mismatch")
    if method not in ("BH", "BY", "holm"):
        raise ValueError("Unsupported flat adjustment")
    if not df["status"].isin(("estimated", "failed", "filtered")).all():
        raise ValueError("Unknown DE status")
    if not (df["feature_id"].isin(prefiltered) == df["status"].eq("filtered")).all():
        raise ValueError("DE prefilter mismatch")
    estimates = df["status"].eq("estimated")
    numeric = [
        "effect",
        "p_value",
        "q_value",
        *sorted(_OPTIONAL_WALD_COLUMNS.intersection(df.columns)),
    ]
    if df.loc[~estimates, numeric].notna().any().any():
        raise ValueError("Unavailable DE rows must have null statistics")
    for col in numeric:
        for value in df.loc[estimates, col].dropna():
            if (
                isinstance(value, bool)
                or not isinstance(value, (int, float))
                or not math.isfinite(value)
            ):
                raise ValueError("Invalid DE number")
    if df.loc[estimates, ["effect", "p_value", "q_value"]].isna().any().any():
        raise ValueError("Missing DE estimate")
    tested = df.loc[~df["status"].eq("filtered")]
    ps = [float(v) if pd.notna(v) else None for v in tested["p_value"]]
    adjusted = adjust_probabilities(ps, method=method)
    for actual, expected in zip(tested["q_value"], adjusted, strict=True):
        if expected is not None and actual != expected:
            raise ValueError("DE adjusted probability mismatch")
    return {
        "estimated": int(estimates.sum()),
        "failed": int((df["status"] == "failed").sum()),
        "filtered": len(prefiltered),
        "family_size": len(tested),
    }


def validate_dataframe_integrity(
    df: pd.DataFrame,
    *,
    expected_features: Sequence[str] | None = None,
    method: FlatProcedure | None = None,
    prefiltered: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Check generic bounds. Verify DE arithmetic only with a frozen family and procedure."""
    census: dict[str, int] = {}
    if expected_features is not None or method is not None or prefiltered:
        if expected_features is None or method is None:
            raise ValueError("Both DE family and adjustment method are required")
        census = _verify_family(df, expected_features, method, prefiltered)
    lower_cols = {str(c).casefold(): str(c) for c in df.columns}
    p_col = next((lower_cols[k] for k in _P_COLUMNS if k in lower_cols), None)
    q_col = next((lower_cols[k] for k in _Q_COLUMNS if k in lower_cols), None)
    status_col = lower_cols.get("status")
    if status_col is not None:
        statuses = df[status_col].astype(str).str.casefold()
        est_mask = ~statuses.isin({"filtered", "failed"})
    else:
        est_mask = pd.Series(True, index=df.index)

    numeric_all = df.select_dtypes(include=["number"])
    if not numeric_all.empty:
        arr_all = numeric_all.to_numpy(dtype=float, copy=False)
        if np.isinf(arr_all).any():
            raise ValueError("Infinite (+/-Inf) numeric values detected in tabular output")
    est_df = df.loc[est_mask]
    numeric_est = est_df.select_dtypes(include=["number"])
    if not numeric_est.empty:
        # Complete-separation LRT rows emit valid finite effect/p/q with unavailable Wald
        # uncertainty columns (se/lower/upper/t_stat/wald_stat = None -> NaN in Parquet).
        # Inf is already rejected across every column above; NaN remains forbidden in all
        # core estimate/probability/score columns.
        required_cols = [
            c for c in numeric_est.columns if str(c).casefold() not in _OPTIONAL_WALD_COLUMNS
        ]
        if required_cols:
            arr_est = numeric_est[required_cols].to_numpy(dtype=float, copy=False)
            if not np.isfinite(arr_est).all():
                raise ValueError("Non-finite NaN or Inf values detected in estimated tabular rows")

    if p_col is not None and not est_df.empty:
        p_vals = pd.to_numeric(est_df[p_col], errors="raise")
        if p_vals.isna().any() or not ((p_vals >= 0.0) & (p_vals <= 1.0)).all():
            raise ValueError(f"Invalid probability bounds in column {p_col}")
    if q_col is not None and not est_df.empty:
        q_vals = pd.to_numeric(est_df[q_col], errors="raise")
        if q_vals.isna().any() or not ((q_vals >= 0.0) & (q_vals <= 1.0)).all():
            raise ValueError(f"Invalid probability bounds in column {q_col}")
        if p_col is not None:
            p_vals = pd.to_numeric(est_df[p_col], errors="raise")
            if (q_vals < p_vals * (1.0 - 1e-12)).any():
                raise ValueError(f"Multiplicity invariant violated: {q_col} < {p_col}")
    return {
        **census,
        "rows": int(len(df)),
        "p_column": p_col,
        "q_column": q_col,
        "finite_verified": True,
    }


def validate_result_table(path: Path) -> dict[str, Any]:
    """Validate finiteness and probability bounds on JSON, CSV, TSV, or Parquet artifacts."""
    p = Path(path)
    name = p.name.lower()
    if name.endswith(".json"):
        data = parse_strict_json(p.read_bytes())
        if isinstance(data, dict) and isinstance(data.get("rows"), list):
            return validate_dataframe_integrity(pd.DataFrame(data["rows"]))
        if isinstance(data, list):
            return validate_dataframe_integrity(pd.DataFrame(data))
        return {"rows": 0, "p_column": None, "q_column": None, "finite_verified": True}
    if name.endswith(".parquet") or name.endswith(".pq"):
        df = pq.read_table(p).to_pandas()
        return validate_dataframe_integrity(df)
    if name.endswith(".csv"):
        return validate_dataframe_integrity(pd.read_csv(p))
    if name.endswith(".tsv"):
        return validate_dataframe_integrity(pd.read_csv(p, sep="\t"))
    raise ValueError(f"Unsupported result table format: {p.name}")
