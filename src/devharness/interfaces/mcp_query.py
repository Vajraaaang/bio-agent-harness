"""Bounded SQLite-backed query_table spool for Parquet, CSV, TSV, and JSON result tables."""

from __future__ import annotations

import re
import sqlite3
from pathlib import Path
from typing import Any

import pandas as pd

from devharness.bio.multiplicity import validate_dataframe_integrity
from devharness.custody.canonical import parse_strict_json
from devharness.interfaces.workspace_ops import read_arrow_ipc

MAX_QUERY_LIMIT = 100
_SAFE_IDENT_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


def _load_dataframe(path: Path) -> pd.DataFrame:
    name = path.name.lower()
    if name.endswith((".parquet", ".pq")):
        return pd.read_parquet(path)
    if name.endswith((".arrow", ".ipc")):
        return read_arrow_ipc(path)
    if name.endswith(".csv"):
        return pd.read_csv(path)
    if name.endswith(".tsv"):
        return pd.read_csv(path, sep="\t")
    if name.endswith(".json"):
        data = parse_strict_json(path.read_bytes())
        if isinstance(data, dict) and isinstance(data.get("rows"), list):
            return pd.DataFrame(data["rows"])
        if isinstance(data, list):
            return pd.DataFrame(data)
    raise ValueError(f"Unsupported result table format: {path.suffix}")


def query_result_table(
    path: Path,
    *,
    columns: list[str] | None = None,
    order_by: str | None = None,
    descending: bool = False,
    max_q: float | None = None,
    search: str | None = None,
    limit: int = 25,
    offset: int = 0,
) -> dict[str, Any]:
    """Load result table into an ephemeral SQLite table and run a bounded parameterized query."""
    df = _load_dataframe(path)
    validate_dataframe_integrity(df)
    total_rows = int(len(df))
    bounded_limit = max(1, min(int(limit), MAX_QUERY_LIMIT))
    bounded_offset = max(0, int(offset))

    available_cols = [str(c) for c in df.columns if _SAFE_IDENT_RE.fullmatch(str(c))]
    if not available_cols:
        raise ValueError("Table exposes no valid queryable columns")
    selected_cols = available_cols
    if columns:
        invalid = [c for c in columns if c not in available_cols]
        if invalid:
            raise ValueError(f"Unknown columns requested: {invalid}")
        selected_cols = list(columns)

    sort_col = order_by if order_by is not None else available_cols[0]
    if sort_col not in available_cols:
        raise ValueError(f"Unknown order_by column: {sort_col}")
    sort_dir = "DESC" if descending else "ASC"

    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    try:
        df[available_cols].to_sql("tbl", conn, if_exists="replace", index=False)
        where_clauses: list[str] = []
        params: list[Any] = []
        if max_q is not None and "q_value" in available_cols:
            where_clauses.append('"q_value" IS NOT NULL AND "q_value" <= ?')
            params.append(float(max_q))
        if search and "feature_id" in available_cols:
            where_clauses.append('"feature_id" LIKE ?')
            params.append(f"%{search}%")

        where_sql = f"WHERE {' AND '.join(where_clauses)}" if where_clauses else ""
        count_row = conn.execute(
            f"SELECT COUNT(*) AS cnt FROM tbl {where_sql}",  # noqa: S608
            params,
        ).fetchone()
        matched_rows = int(count_row["cnt"]) if count_row is not None else 0

        col_list_sql = ", ".join(f'"{c}"' for c in selected_cols)
        query_sql = (
            f'SELECT {col_list_sql} FROM tbl {where_sql} ORDER BY "{sort_col}" {sort_dir} '  # noqa: S608
            "LIMIT ? OFFSET ?"
        )
        cur = conn.execute(query_sql, [*params, bounded_limit, bounded_offset])
        rows = [dict(r) for r in cur.fetchall()]
    finally:
        conn.close()

    return {
        "total_rows": total_rows,
        "matched_rows": matched_rows,
        "returned_rows": len(rows),
        "limit": bounded_limit,
        "offset": bounded_offset,
        "columns": selected_cols,
        "rows": rows,
        "clinical_release_allowed": False,
    }
