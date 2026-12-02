"""Withhold populated inferential fields before publishing Tier 2 summaries."""

from __future__ import annotations

import csv
import math
import numbers
from pathlib import Path
from typing import Any

import pyarrow as pa
import pyarrow.parquet as pq

from devbench.core._files import _open_bounded
from devbench.core._hashing import decode_receipt_json
from devbench.engine.workflow_operations import OperationBlocked

from ._inspection import bounded_lines
from ._sources import text_input
from .failure_diagnostics import make_diagnostics

_PROBABILITIES = {
    "p",
    "p_value",
    "pvalue",
    "pval",
    "p_val",
    "p.value",
    "q",
    "q_value",
    "qvalue",
    "qval",
    "p_adj",
    "pvals",
    "pvals_adj",
    "padj",
    "p_val_adj",
    "adjusted_p_value",
    "fdr",
    "adj.p.val",
    "adj_p_val",
    "bh_q",
    "spatial_fdr",
}


def probability_field(name: str) -> bool:
    return name.strip().casefold() in _PROBABILITIES


def _populated_value(value: Any) -> bool:
    if value is None:
        return False
    if isinstance(value, numbers.Real) and not isinstance(value, bool):
        return not math.isnan(float(value))
    return True


def _reported(value: Any) -> bool:
    if isinstance(value, list):
        return any(_reported(item) for item in value)
    if not isinstance(value, dict):
        return False
    if any(
        probability_field(key) and _populated_value(item)
        for key, item in value.items()
    ):
        return True
    columns = value.get("columns")
    if isinstance(columns, list):
        indices = [
            i
            for i, key in enumerate(columns)
            if isinstance(key, str) and probability_field(key)
        ]
        for field in ("rows", "data"):
            rows = value.get(field)
            if (
                indices
                and isinstance(rows, list)
                and any(
                    _populated_value(row[i])
                    for row in rows
                    if isinstance(row, list)
                    for i in indices
                    if i < len(row)
                )
            ):
                return True
    return any(_reported(item) for item in value.values())


def _has_probability_field(field: pa.Field) -> bool:
    dtype = field.type
    return probability_field(field.name) or any(
        _has_probability_field(dtype.field(i)) for i in range(dtype.num_fields)
    )


def _parquet_reports(stream) -> bool:
    table = pq.ParquetFile(
        stream,
        thrift_string_size_limit=65536,
        thrift_container_size_limit=16384,
        arrow_extensions_enabled=False,
    )
    columns = [
        field.name for field in table.schema_arrow if _has_probability_field(field)
    ]
    if not columns:
        return False
    return any(
        _reported(row)
        for batch in table.iter_batches(columns=columns, batch_size=2048)
        for row in batch.to_pylist()
    )


def _delimited_reports(stream, fmt: str) -> bool:
    compressed = stream.read(2) == b"\x1f\x8b"
    stream.seek(0)
    with text_input(stream, compressed) as text:
        reader = csv.reader(
            bounded_lines(text, float("inf")),
            delimiter="," if fmt == "csv" else "\t",
            strict=True,
        )
        indices = [
            i for i, key in enumerate(next(reader, [])) if probability_field(key)
        ]
        return bool(indices) and any(
            row[i].strip() for row in reader for i in indices if i < len(row)
        )


def _h5ad_reports(stream) -> bool:
    import h5py

    from devbench.analysis.workbench_inputs import _h5ad_axis_header, _h5ad_index_name
    from devbench.core.hdf5_custody import validate_hdf5_tree

    from .query import _h5_column

    with h5py.File(stream, "r", rdcc_nbytes=1 << 20) as handle:
        validate_hdf5_tree(handle)
        for slot in ("obs", "var"):
            count, columns = _h5ad_axis_header(handle, slot, 4096)
            axis = handle[slot]
            for name in [_h5ad_index_name(axis), *columns]:
                if probability_field(name) and any(
                    value is not None
                    for value in _h5_column(axis, name, count, 0, count)
                ):
                    return True
        # Scanpy stores ranked marker tests as named arrays inside uns.
        if "uns" in handle:
            return bool(handle["uns"].visititems(_ranked_statistic))
    return False


def _ranked_statistic(name, node):
    import h5py
    import numpy as np

    if not isinstance(node, h5py.Dataset) or not probability_field(name.split("/")[-1]):
        return None
    if not node.size:
        return None
    dtype = node.dtype
    fields = dtype.names or ()
    types = [dtype[field] for field in fields] if fields else [dtype]
    if any(t.kind != "f" for t in types):
        return True
    # Statistical arrays use a column per group or a compound record per gene.
    # Cap the width as well as the number of rows read in one HDF5 selection.
    row_bytes = dtype.itemsize * math.prod(node.shape[1:])
    if row_bytes > 4 * 1024**2:
        raise ValueError("Inferential array exceeds its bounded row size")
    step = max(1, min(2048, (4 * 1024**2) // row_bytes))
    for index in range(0, node.shape[0] if node.ndim else 1, step):
        block = node[index : index + step] if node.ndim else node[()]
        values = [block[f] for f in fields] if fields else [block]
        if any(not np.isnan(value).all() for value in values):
            return True
    return None


def verify_withheld_statistics(path: Path, fmt: str) -> None:
    if fmt not in {"json", "parquet", "csv", "tsv", "h5ad"}:
        return
    with _open_bounded(path, 64 * 1024**2) as (stream, info):
        try:
            if fmt == "json":
                payload = decode_receipt_json(stream.read(info.st_size + 1))
                populated = _reported(payload)
            elif fmt == "h5ad":
                populated = _h5ad_reports(stream)
            elif fmt == "parquet":
                populated = _parquet_reports(stream)
            else:
                populated = _delimited_reports(stream, fmt)
        except OperationBlocked:
            raise
        except (
            ValueError,
            UnicodeDecodeError,
            csv.Error,
            pa.ArrowException,
            OSError,
            KeyError,
        ) as exc:
            raise OperationBlocked(
                "scientific_refusal",
                diagnostics=make_diagnostics(
                    error_code="scientific_refusal",
                    failure_kind="output_contract_violation",
                    summary=(
                        f"Exploratory {fmt} output could not be parsed for "
                        "inferential statistics checks."
                    ),
                    remediation=(
                        "Emit a valid UTF-8, JSON, CSV/TSV, Parquet, or "
                        "H5AD artifact."
                    ),
                ),
            ) from exc
    if populated:
        raise OperationBlocked(
            "scientific_refusal",
            diagnostics=make_diagnostics(
                error_code="scientific_refusal",
                failure_kind="scientific_refusal",
                summary="Exploratory output contains inferential p or q values.",
                remediation="Omit inferential fields or leave their estimates missing.",
            ),
        )
