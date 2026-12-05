"""Verify the bounded aggregate data and labels accompanying a produced figure."""

from __future__ import annotations

import math
import re
import sys
from pathlib import Path
from typing import Never

from devbench.analysis.sidecar_charts import has_contact_identifier
from devbench.core._files import read_bounded_file
from devbench.core._hashing import decode_receipt_json
from devbench.engine.workflow_operations import OperationBlocked

from ._sources import PRIVATE, clinical

_LIMIT = 4 * 1024**2


_EPISTEMIC_STATUSES = frozenset({"exploratory", "confirmatory", "descriptive"})
_EVIDENCE_LEVELS = frozenset({"L1", "L2", "L3"})
_PRIVATE_CLASSIFICATIONS = frozenset(
    {"private", "clinical", "private_clinical", "controlled_access", "unclassified"}
)
_FORBIDDEN_COLS = frozenset(
    {
        "cell_id",
        "barcode",
        "raw_counts",
        "feature_id",
        "ensembl_id",
        "patient_id",
        "subject_id",
        "ssn",
    }
)
_FORBIDDEN_ROW_TOKEN_RE = re.compile(
    r"(?:^|[^a-z0-9])(?:cell_id|barcode|patient_id|subject_id|raw_counts|feature_id|ensembl_id)(?:[^a-z0-9]|$)"
    r"|(?:^|[^a-z])ssn(?:[^a-z]|$)",
    re.IGNORECASE,
)
_NONFINITE_STRINGS = frozenset(
    {
        "nan",
        "+nan",
        "-nan",
        "inf",
        "+inf",
        "-inf",
        "infinity",
        "+infinity",
        "-infinity",
    }
)


def _reject(reason: str | None = None) -> Never:
    if reason:
        from .failure_diagnostics import make_diagnostics

        raise OperationBlocked(
            "scientific_refusal",
            diagnostics=make_diagnostics(
                error_code="scientific_refusal",
                failure_kind="output_contract_violation",
                summary=f"Plot sidecar rejected: {reason}",
                remediation=(
                    "Fix plot_sidecar.json to satisfy required schema fields "
                    "(columns with a named quantity, non-empty finite rows <= 4096, "
                    "axis_labels, transformations, sample_count >= donor_count, "
                    "no forbidden/clinical tokens, clinical_release_allowed=false)."
                ),
            ),
        )
    raise OperationBlocked("scientific_refusal")


def _check_finite(value) -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str):
                _reject()
            _check_finite(v)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_finite(item)
    elif type(value) is float and not math.isfinite(value):
        _reject()


def _opt_str(meta, key, max_len, *, allow_none=False, check_clinical=True):
    if key not in meta:
        return
    val = meta[key]
    if val is None and allow_none:
        return
    if not isinstance(val, str) or not 0 < len(val) <= max_len:
        _reject()
    if check_clinical and clinical(val):
        _reject()


def _valid_meta_str(val: str) -> bool:
    norm = val.strip().casefold()
    if norm in _NONFINITE_STRINGS or norm in _FORBIDDEN_COLS:
        return False
    if (
        _FORBIDDEN_ROW_TOKEN_RE.search(val)
        or clinical(val)
        or has_contact_identifier(val)
    ):
        return False
    if PRIVATE.casefold() in norm:
        return False
    return True


def _is_private_classification(value) -> bool:
    return value is not None and (
        not isinstance(value, str)
        or value.strip().casefold() in _PRIVATE_CLASSIFICATIONS
    )


def _scan_metadata_dict(mapping: dict) -> None:
    for k, v in mapping.items():
        if not isinstance(k, str):
            _reject()
        if k == "clinical_release_allowed":
            if v is not False:
                _reject()
            continue
        if not _valid_meta_str(k):
            _reject()
        if k.strip().casefold() == "data_classification":
            if _is_private_classification(v):
                _reject()
        _scan_metadata(v)


def _scan_metadata(value) -> None:
    if isinstance(value, dict):
        _scan_metadata_dict(value)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _scan_metadata(item)
    elif isinstance(value, str):
        if not _valid_meta_str(value):
            _reject()
    elif type(value) is float and not math.isfinite(value):
        _reject()


def _validate_enriched_metadata(meta, columns=None) -> None:
    for key, max_len in (
        ("plot_kind", 128),
        ("capability_id", 128),
        ("chart_type", 64),
        ("title", 240),
        ("subtitle", 400),
        ("color_encoding", 128),
        ("layer_or_unit", 128),
    ):
        _opt_str(meta, key, max_len)
    _opt_str(meta, "reference_group", 128, allow_none=True)
    if (
        "epistemic_status" in meta
        and meta["epistemic_status"] not in _EPISTEMIC_STATUSES
    ):
        _reject()
    if "evidence_level" in meta and meta["evidence_level"] not in _EVIDENCE_LEVELS:
        _reject()
    if "tested_universe_size" in meta:
        universe = meta["tested_universe_size"]
        if type(universe) is not int or universe < 0:
            _reject()
    if (
        "clinical_release_allowed" in meta
        and meta["clinical_release_allowed"] is not False
    ):
        _reject()
    if "uncertainty_columns" not in meta:
        return
    ucols = meta["uncertainty_columns"]
    if (
        not isinstance(ucols, list)
        or len(ucols) > 16
        or not all(
            isinstance(c, str) and 0 < len(c) <= 128 and not clinical(c) for c in ucols
        )
        or len(set(ucols)) != len(ucols)
    ):
        _reject()
    if columns is not None and not set(ucols) <= set(columns):
        _reject()


def _metadata(meta, columns=None):
    _check_finite(meta)
    _scan_metadata(meta)
    axes = meta.get("axis_labels")
    if (
        not isinstance(axes, dict)
        or not 1 <= len(axes) <= 4
        or not all(
            isinstance(label, str) and 0 < len(label) <= 200 and not clinical(label)
            for label in axes.values()
        )
    ):
        _reject("axis_labels must be a 1-4 entry dict of short non-clinical strings")
    transforms = meta.get("transformations")
    if (
        not isinstance(transforms, list)
        or len(transforms) > 16
        or not all(
            isinstance(t, str) and 0 < len(t) <= 200 and not clinical(t)
            for t in transforms
        )
    ):
        _reject("transformations must be a list of <= 16 non-clinical strings")
    for key in ("sample_count", "donor_count"):
        count = meta.get(key)
        if type(count) is not int or count < 0:
            _reject(f"{key} must be a non-negative integer")
    if meta["donor_count"] > meta["sample_count"]:
        _reject("donor_count cannot exceed sample_count")
    # Optional enriched visualization & epistemic custody fields
    _validate_enriched_metadata(meta, columns=columns)


def _quantity_indices(columns, chart_type):
    from devbench.analysis.sidecar_charts import CHART_TYPES

    # Long-form summaries have named quantities. A sample-by-feature array
    # does not become a plot summary by changing its declared artifact kind.
    quantities = {
        "value",
        "mean",
        "median",
        "count",
        "fraction",
        "percent",
        "percentage",
        "effect",
        "estimate",
        "score",
        "frequency",
        "x",
        "y",
        "log2fc",
        "p_value",
        "q_value",
        "lower",
        "upper",
        "n",
        "total",
    }
    kind = str(chart_type or "").strip().casefold()
    if kind == "diverging_bar":
        quantities.update({"delta", "change", "signed_effect"})
    if kind in CHART_TYPES:
        quantities.update(
            {
                "expression",
                "mean_expression",
                "median_expression",
                "mean_expr",
                "fraction_expressing",
                "fraction_expressed",
                "proportion",
                "rate",
                "pct_expressing",
                "percent_expressing",
                "umap_1",
                "umap_2",
                "umap1",
                "umap2",
                "pc1",
                "pc2",
                "base_mean",
                "basemean",
                "z",
                "q1",
                "q3",
                "p25",
                "p75",
                "q25",
                "q50",
                "q75",
                "log2foldchange",
                "logcpm",
                "aveexpr",
                "padj",
                "pvalue",
                "qvalue",
                "adj.p.val",
                "coefficient",
                "logfc",
                "fdr",
                "pval",
                "adj_p_val",
                "bh_q",
                "spatial_fdr",
                "ci_lower",
                "ci_upper",
                "credible interval lower",
                "credible interval upper",
                "gene_expression",
                "color_value",
                "min",
                "minimum",
                "p0",
                "whisker_low",
                "q2",
                "p50",
                "max",
                "maximum",
                "p100",
                "whisker_high",
            }
        )
    has_other_quantity = any(c.casefold() in quantities - {"x"} for c in columns)
    category_x = CHART_TYPES - {"scatter", "scattergl", "interval"}
    if has_other_quantity and kind in category_x:
        quantities.discard("x")  # This role may be a categorical stage or group.
    if kind in {"dot", "dotplot", "heatmap"}:
        quantities.discard("y")  # Feature category. A separate value is still required.
    measures = [i for i, c in enumerate(columns) if c.casefold() in quantities]
    if not measures:
        _reject("columns must include at least one recognized numeric quantity column")
    return measures


def _rows(columns, rows, *, chart_type=None):
    if (
        not isinstance(columns, list)
        or not 1 <= len(columns) <= 32
        or not all(
            isinstance(c, str)
            and 0 < len(c) <= 128
            and c.strip()
            and c.strip().casefold() not in _NONFINITE_STRINGS
            and c.strip().casefold() not in _FORBIDDEN_COLS
            and not _FORBIDDEN_ROW_TOKEN_RE.search(c)
            and not clinical(c)
            and PRIVATE.casefold() not in c.casefold()
            for c in columns
        )
    ):
        _reject("columns must be 1-32 valid non-forbidden column names")
    if len(set(columns)) != len(columns):
        _reject("columns contain duplicate names")
    measures = _quantity_indices(columns, chart_type)
    count = 0
    for row in rows:
        count += 1
        if (
            count > 4096
            or not isinstance(row, (tuple, list))
            or len(row) != len(columns)
        ):
            _reject("rows must be <= 4096 lists matching len(columns)")
        if not all(
            type(v) in (int, float) and abs(v) <= sys.float_info.max
            for i in measures
            if (v := row[i]) is not None
        ):
            _reject("quantity columns must contain finite numeric values")
        if not all(
            v is None
            or (
                isinstance(v, (str, int, float, bool))
                and not (isinstance(v, float) and not math.isfinite(v))
                and (not isinstance(v, str) or _valid_meta_str(v))
            )
            for v in row
        ):
            _reject("row values contain non-finite or forbidden/clinical tokens")
    if not count:
        _reject("rows must be non-empty")


def parse_plot_sidecar_json(raw):
    if len(raw) > _LIMIT:
        _reject()
    return validate_plot_sidecar_json(decode_receipt_json(raw))


def validate_plot_sidecar_json(data):
    if type(data) is not dict:
        _reject()
    columns, rows = data.get("columns"), data.get("rows") or []
    _rows(columns, rows, chart_type=data.get("chart_type"))
    _metadata(data, columns=columns)
    _validate_chart_table(data)
    return columns, rows


def _validate_chart_table(data):
    from devbench.analysis.sidecar_charts import chart_from_sidecar

    try:
        chart_from_sidecar(data)
    except ValueError as exc:
        _reject(str(exc))


def verify_plot_sidecar(path: Path, fmt: str):
    if fmt == "json":
        parse_plot_sidecar_json(read_bounded_file(path, _LIMIT))
        return
    if fmt != "parquet" or path.stat().st_size > _LIMIT:
        _reject()
    import pyarrow.parquet as pq

    file = pq.ParquetFile(path)
    meta = (file.schema_arrow.metadata or {}).get(b"devbench.plot_sidecar")
    if not meta:
        _reject()
    parsed = decode_receipt_json(meta)
    if type(parsed) is not dict:
        _reject()
    columns = file.schema_arrow.names
    if file.metadata.num_rows > 4096:
        _reject("rows must be <= 4096 lists matching len(columns)")
    rows: list[tuple] = []
    uncompressed_bytes = 0
    for batch in file.iter_batches(batch_size=32):
        uncompressed_bytes += batch.nbytes
        if uncompressed_bytes > _LIMIT:
            _reject("expanded plot sidecar exceeds the 4 MiB budget")
        rows.extend(zip(*(col.to_pylist() for col in batch.columns), strict=True))
    _rows(columns, rows, chart_type=parsed.get("chart_type"))
    _metadata(parsed, columns=columns)
    _validate_chart_table({**parsed, "columns": columns, "rows": rows})


def plot_sidecar_schema():
    """JSON companion consumed by verify_plot_sidecar, including its size bounds."""
    from devbench.analysis.sidecar_charts import MAX_FACETS, MAX_REFERENCE_LINES

    return {
        "type": "object",
        "required": [
            "axis_labels",
            "transformations",
            "sample_count",
            "donor_count",
            "columns",
            "rows",
        ],
        "properties": {
            "axis_labels": {
                "type": "object",
                "minProperties": 1,
                "maxProperties": 4,
                "additionalProperties": {
                    "type": "string",
                    "minLength": 1,
                    "maxLength": 200,
                },
            },
            "transformations": {
                "type": "array",
                "maxItems": 16,
                "items": {"type": "string", "minLength": 1, "maxLength": 200},
            },
            "sample_count": {"type": "integer", "minimum": 0},
            "donor_count": {"type": "integer", "minimum": 0},
            "columns": {
                "type": "array",
                "minItems": 1,
                "maxItems": 32,
                "uniqueItems": True,
                "items": {"type": "string", "minLength": 1, "maxLength": 128},
            },
            "rows": {
                "type": "array",
                "minItems": 1,
                "maxItems": 4096,
                "items": {
                    "type": "array",
                    "minItems": 1,
                    "maxItems": 32,
                    "items": {"type": ["number", "string", "boolean", "null"]},
                },
            },
            "plot_kind": {"type": "string", "minLength": 1, "maxLength": 128},
            "capability_id": {"type": "string", "minLength": 1, "maxLength": 128},
            "chart_type": {
                "type": "string",
                "minLength": 1,
                "maxLength": 64,
                "description": (
                    "Supported custom RNA charts: dot/dotplot, bar, grouped_bar, "
                    "stacked_bar, diverging_bar (signed effects), heatmap, "
                    "box/violin (five-number summaries), "
                    "scatter/scattergl, line and interval."
                ),
            },
            "facet": {
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "description": (
                    f"Grouping column with 2–{MAX_FACETS} public aggregate labels. "
                    "A column named facet or panel is recognized automatically. "
                    "First appearance sets panel order."
                ),
            },
            "panel": {
                "type": "string",
                "minLength": 1,
                "maxLength": 128,
                "description": "Alias for facet.",
            },
            "facet_scales": {"enum": ["shared", "free_y"], "default": "shared"},
            "reference_lines": {
                "type": "array",
                "maxItems": MAX_REFERENCE_LINES,
                "items": {
                    "type": "object",
                    "additionalProperties": False,
                    "required": ["axis", "value", "label"],
                    "properties": {
                        "axis": {"enum": ["x", "y"]},
                        "value": {"type": "number"},
                        "label": {"type": "string", "minLength": 1, "maxLength": 64},
                    },
                },
            },
            "title": {"type": "string", "minLength": 1, "maxLength": 240},
            "subtitle": {"type": "string", "minLength": 1, "maxLength": 400},
            "epistemic_status": {
                "enum": ["exploratory", "confirmatory", "descriptive"]
            },
            "evidence_level": {"enum": ["L1", "L2", "L3"]},
            "tested_universe_size": {"type": "integer", "minimum": 0},
            "reference_group": {
                "type": ["string", "null"],
                "minLength": 1,
                "maxLength": 128,
            },
            "uncertainty_columns": {
                "type": "array",
                "maxItems": 16,
                "uniqueItems": True,
                "items": {"type": "string", "minLength": 1, "maxLength": 128},
            },
            "color_encoding": {"type": "string", "minLength": 1, "maxLength": 128},
            "layer_or_unit": {"type": "string", "minLength": 1, "maxLength": 128},
            "clinical_release_allowed": {"const": False, "default": False},
        },
    }
