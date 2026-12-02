"""Structural checks for governed exploratory source and declared output ports."""

from __future__ import annotations

import ast
import csv
import math
import os
import re
import shutil
import subprocess
from pathlib import Path

from devharness_core.provenance import hash_artifact

from .tier2_staging import ENTRY_LIMIT

SOURCE_BYTES = 512 * 1024
VAULT_BYTES = 1 << 40
LANE_TAGS = {
    "execution_lane": "tier2_exploratory",
    "claim_tier": "L1_execution_verified",
    "exploratory_only": True,
    "figure_verification": "produced_unverified",
    "clinical_release_allowed": False,
}
_FORBIDDEN = re.compile(
    r"/proc/1(?:/|\b)|/(?:var/)?run/docker\.sock|/etc/passwd|(?:~|/root)/\.codex\b"
)
_COUNT_MODELS = re.compile(
    r"DESeq\s*\(|DGEList\s*\(|NegativeBinomial\s*\(|glmQLFit\s*\("
)
_FIGURES = frozenset({"png", "svg", "plotly_json", "figure"})
_PRIVATE_CLASSIFICATIONS = frozenset(
    {"private", "clinical", "private_clinical", "controlled_access", "unclassified"}
)
_FORBIDDEN_SIDECAR_KEYS = frozenset(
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


def _parse_python(source):
    try:
        tree = ast.parse(source)
    except (SyntaxError, RecursionError) as error:
        raise ValueError("Exploratory Python syntax check failed") from error
    for node in ast.walk(tree):
        if (
            isinstance(node, ast.Constant)
            and isinstance(node.value, str)
            and _FORBIDDEN.search(node.value)
        ):
            raise PermissionError("Exploratory source references a forbidden host path")


def preflight_source(path, language, representations=()):
    """Syntax checks never evaluate the script. Paths and parser stderr stay local."""
    from devbench.core.population_data import bound_query_file

    digest = hash_artifact(path, max_bytes=SOURCE_BYTES, max_entries=1)["sha256"]
    with bound_query_file(path, digest, SOURCE_BYTES) as stream:
        source = stream.read(SOURCE_BYTES + 1).decode("utf-8", errors="strict")
    warnings = []
    if _FORBIDDEN.search(source):
        raise PermissionError("Exploratory source references a forbidden host path")
    if language == "python":
        _parse_python(source)
        syntax = "python_ast"
    elif language == "r":
        binary = shutil.which("Rscript")
        syntax = "r_parse_unavailable"
        if binary:
            # Only read stdin as text passed to parse(). No user-defined profile.
            check = subprocess.run(
                [binary, "--vanilla", "-e", "invisible(parse(file=file('stdin')))"],
                input=source.encode(),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=15,
                check=False,
                env={"PATH": os.defpath, "LC_ALL": "C"},
            )
            if check.returncode:
                raise ValueError("Exploratory R syntax check failed")
            syntax = "r_parse"
        else:
            warnings.append("r_syntax_check_unavailable")
    else:
        raise ValueError("Unsupported exploratory script language")
    if _COUNT_MODELS.search(source) and not (
        set(representations)
        & {"COUNT-1", "count_1_raw_counts", "aggregated_unit_counts"}
    ):
        warnings.append("suspected_non_count_1_fit")
    if re.search(r"hold.?out|test_ids|evaluation_ids", source, re.I) and re.search(
        r"train|fit\(", source, re.I
    ):
        warnings.append("suspected_holdout_id_mixing")
    return {"script_sha256": digest, "syntax_check": syntax, "warnings": warnings}


def port_format(spec):
    if "format" in spec:
        return spec["format"]
    path = Path(spec["path"])
    if path.name.endswith(".plotly.json"):
        return "plotly_json"
    return path.suffix.lower().lstrip(".") or spec["artifact_type"]


def port_kind(spec):
    fmt = port_format(spec)
    if fmt in _FIGURES:
        return "figure"
    return "continuous_matrix" if fmt in {"h5ad", "zarr"} else "table"


def _finite_json(path, maximum):
    from devbench.analysis.method_validation import _bounded_finite_json

    return _bounded_finite_json(path, maximum)


def _verify_h5ad(path, expected_sha256):
    from devbench.core.hdf5_custody import validate_h5ad_custody

    validate_h5ad_custody(path, expected_sha256=expected_sha256)


def _table_columns(path, fmt, spec):
    if fmt == "parquet":
        import pyarrow.parquet as pq

        with pq.ParquetFile(
            path,
            thrift_string_size_limit=262144,
            thrift_container_size_limit=65536,
            arrow_extensions_enabled=False,
        ) as reader:
            names = reader.schema_arrow.names
            if any(
                reader.metadata.row_group(i).total_byte_size < 0
                for i in range(reader.num_row_groups)
            ):
                raise ValueError("Invalid Parquet row group")
    else:
        with path.open(encoding="utf-8", newline="") as stream:
            rows = csv.reader(stream, delimiter="\t" if fmt == "tsv" else ",")
            names = next(rows, [])
            if any(len(row) != len(names) for row in rows):
                raise ValueError("Tabular output row differs from its header")
    if (
        not names
        or len(names) > 4096
        or len(set(names)) != len(names)
        or spec.get("columns", names) != names
    ):
        raise ValueError("Output columns differ from the declared table schema")
    return names


def _check_sidecar_value(value, clinical) -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str) or not k.strip():
                raise ValueError("Invalid plot_sidecar statistics key")
            if k == "clinical_release_allowed":
                if v is not False:
                    raise ValueError("plot_sidecar cannot enable clinical release")
                continue
            k_norm = k.strip().casefold()
            if (
                k_norm in _FORBIDDEN_SIDECAR_KEYS
                or k_norm in _NONFINITE_STRINGS
                or "private_data_local_studio_only" in k_norm
                or _FORBIDDEN_ROW_TOKEN_RE.search(k)
                or clinical(k)
            ):
                raise ValueError("Invalid plot_sidecar statistics key")
            if k_norm == "data_classification" and v is not None and (
                not isinstance(v, str)
                or v.strip().casefold() in _PRIVATE_CLASSIFICATIONS
            ):
                raise ValueError("Invalid plot_sidecar data_classification")
            _check_sidecar_value(v, clinical)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_sidecar_value(item, clinical)
    elif isinstance(value, str):
        v_norm = value.strip().casefold()
        if (
            v_norm in _FORBIDDEN_SIDECAR_KEYS
            or v_norm in _NONFINITE_STRINGS
            or "private_data_local_studio_only" in v_norm
            or _FORBIDDEN_ROW_TOKEN_RE.search(value)
            or clinical(value)
        ):
            raise ValueError("Invalid plot_sidecar statistics value")
    elif type(value) is float and not math.isfinite(value):
        raise ValueError("Non-finite plot_sidecar statistics value")


def _check_finite_and_keys(value, clinical) -> None:
    if isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str) or not k.strip():
                raise ValueError("Invalid Parquet plot_sidecar key")
            if k == "clinical_release_allowed":
                if v is not False:
                    raise ValueError("Parquet plot_sidecar cannot enable clinical release")
                continue
            k_norm = k.strip().casefold()
            if (
                k_norm in _FORBIDDEN_SIDECAR_KEYS
                or k_norm in _NONFINITE_STRINGS
                or "private_data_local_studio_only" in k_norm
                or _FORBIDDEN_ROW_TOKEN_RE.search(k)
                or clinical(k)
            ):
                raise ValueError("Invalid Parquet plot_sidecar key")
            if k_norm == "data_classification" and v is not None and (
                not isinstance(v, str)
                or v.strip().casefold() in _PRIVATE_CLASSIFICATIONS
            ):
                raise ValueError("Invalid Parquet plot_sidecar data_classification")
            _check_finite_and_keys(v, clinical)
    elif isinstance(value, (list, tuple)):
        for item in value:
            _check_finite_and_keys(item, clinical)
    elif isinstance(value, str):
        v_norm = value.strip().casefold()
        if (
            v_norm in _FORBIDDEN_SIDECAR_KEYS
            or v_norm in _NONFINITE_STRINGS
            or "private_data_local_studio_only" in v_norm
            or _FORBIDDEN_ROW_TOKEN_RE.search(value)
            or clinical(value)
        ):
            raise ValueError("Invalid Parquet plot_sidecar value")
    elif type(value) is float and not math.isfinite(value):
        raise ValueError("Non-finite Parquet plot_sidecar value")


def _check_sidecar(data):
    if not isinstance(data, dict):
        raise ValueError("A figure requires a structured plot_sidecar")
    if (
        "clinical_release_allowed" in data
        and data["clinical_release_allowed"] is not False
    ):
        raise ValueError("plot_sidecar cannot enable clinical release")
    axes = data.get("axis_labels", data.get("axes"))
    transforms = data.get("transformations")
    if (
        not isinstance(axes, (dict, list))
        or not axes
        or any(
            type(data.get(k)) is not int or data[k] < 0
            for k in ("sample_count", "donor_count")
        )
        or data["donor_count"] > data["sample_count"]
        or not isinstance(transforms, list)
    ):
        raise ValueError(
            "Incomplete plot_sidecar statistics, counts, axes or transformations"
        )
    from devbench.mcp._sources import clinical

    axis_vals = axes.values() if isinstance(axes, dict) else axes
    if any(
        not isinstance(v, str)
        or not v.strip()
        or v.strip().casefold() in _FORBIDDEN_SIDECAR_KEYS
        or v.strip().casefold() in _NONFINITE_STRINGS
        or clinical(v)
        for v in axis_vals
    ):
        raise ValueError("Invalid plot_sidecar axis labels")
    if isinstance(axes, dict) and any(
        not isinstance(k, str)
        or not k.strip()
        or k.strip().casefold() in _FORBIDDEN_SIDECAR_KEYS
        or k.strip().casefold() in _NONFINITE_STRINGS
        or clinical(k)
        for k in axes
    ):
        raise ValueError("Invalid plot_sidecar axis labels")
    if any(
        not isinstance(t, str)
        or not t.strip()
        or t.strip().casefold() in _FORBIDDEN_SIDECAR_KEYS
        or t.strip().casefold() in _NONFINITE_STRINGS
        or clinical(t)
        for t in transforms
    ):
        raise ValueError("Invalid plot_sidecar transformations")
    has_stats = False
    for stats_key in ("plotted_statistics", "statistics"):
        if stats_key in data and data[stats_key] is not None:
            stats = data[stats_key]
            _check_sidecar_value(stats, clinical)
            if isinstance(stats, (dict, list)) and stats:
                has_stats = True
    has_table = "columns" in data and "rows" in data
    if not has_stats and not has_table:
        raise ValueError(
            "Incomplete plot_sidecar statistics, counts, axes or transformations"
        )
    if has_table:
        from devbench.engine.workflow_operations import OperationBlocked
        from devbench.mcp.plot_sidecars import _rows, _validate_chart_table

        try:
            _rows(
                data.get("columns"), data.get("rows") or [],
                chart_type=data.get("chart_type"),
            )
            _validate_chart_table(data)
        except OperationBlocked as exc:
            raise ValueError("Invalid plot_sidecar columns or rows") from exc
    skip_keys = {"clinical_release_allowed"}
    for k, v in data.items():
        if k in skip_keys:
            continue
        _check_sidecar_value({k: v}, clinical)


def _check_parquet_cell(col, val, clinical) -> None:
    _check_finite_and_keys(val, clinical)
    if (
        isinstance(col, str)
        and col.strip().casefold() == "data_classification"
        and val is not None
        and (
            not isinstance(val, str)
            or val.strip().casefold() in _PRIVATE_CLASSIFICATIONS
        )
    ):
        raise ValueError("Invalid Parquet plot_sidecar data_classification")
    if col in ("plotted_statistics", "statistics"):
        if val is None or (isinstance(val, (dict, list)) and not val):
            raise ValueError("Incomplete Parquet plot_sidecar statistics")
        _check_sidecar_value(val, clinical)
    elif col in ("axis_labels", "axes"):
        if isinstance(val, dict) and val:
            if any(
                not isinstance(k, str)
                or not k.strip()
                or k.strip().casefold() in _FORBIDDEN_SIDECAR_KEYS
                or clinical(k)
                or not isinstance(v, str)
                or not v.strip()
                or clinical(v)
                for k, v in val.items()
            ):
                raise ValueError("Invalid Parquet plot_sidecar axis labels")
        elif isinstance(val, list) and val:
            if all(isinstance(item, (list, tuple)) and len(item) == 2 for item in val):
                if any(
                    not isinstance(k, str)
                    or not k.strip()
                    or k.strip().casefold() in _FORBIDDEN_SIDECAR_KEYS
                    or clinical(k)
                    or not isinstance(v, str)
                    or not v.strip()
                    or clinical(v)
                    for k, v in val
                ):
                    raise ValueError("Invalid Parquet plot_sidecar axis labels")
            elif any(
                not isinstance(v, str)
                or not v.strip()
                or v.strip().casefold() in _FORBIDDEN_SIDECAR_KEYS
                or v.strip().casefold() in _NONFINITE_STRINGS
                or clinical(v)
                for v in val
            ):
                raise ValueError("Invalid Parquet plot_sidecar axis labels")
        else:
            raise ValueError("Invalid Parquet plot_sidecar axis labels")
    elif col == "transformations":
        if not isinstance(val, list) or any(
            not isinstance(t, str) or not t.strip() or clinical(t) for t in val
        ):
            raise ValueError("Invalid Parquet plot_sidecar transformations")


def _check_parquet_sidecar(path: Path, spec: dict) -> None:
    import pyarrow.parquet as pq

    from devbench.mcp._sources import clinical

    cols = _table_columns(path, "parquet", spec)
    with pq.ParquetFile(
        path,
        thrift_string_size_limit=262144,
        thrift_container_size_limit=65536,
        arrow_extensions_enabled=False,
    ) as reader:
        if any(
            not isinstance(col, str)
            or not col.strip()
            or col.strip().casefold() in _FORBIDDEN_SIDECAR_KEYS
            or col.strip().casefold() in _NONFINITE_STRINGS
            or "private_data_local_studio_only" in col.strip().casefold()
            or _FORBIDDEN_ROW_TOKEN_RE.search(col) is not None
            or (col != "clinical_release_allowed" and clinical(col))
            for col in cols
        ):
            raise ValueError("Invalid Parquet plot_sidecar column")

        metadata = reader.schema_arrow.metadata or {}
        if b"devbench.plot_sidecar" in metadata:
            from devbench.core._hashing import decode_receipt_json
            from devbench.engine.workflow_operations import OperationBlocked
            from devbench.mcp.plot_sidecars import verify_plot_sidecar

            try:
                verify_plot_sidecar(path, "parquet")
            except OperationBlocked as exc:
                raise ValueError("Invalid Parquet plot_sidecar") from exc
            parsed = decode_receipt_json(metadata[b"devbench.plot_sidecar"])
            for k, v in parsed.items():
                if k == "clinical_release_allowed":
                    continue
                _check_sidecar_value({k: v}, clinical)
            row_count = 0
            for batch in reader.iter_batches(batch_size=256):
                for row in batch.to_pylist():
                    row_count += 1
                    if row_count > 4096:
                        raise ValueError("Parquet plot_sidecar exceeds row limit")
                    if (
                        "clinical_release_allowed" in row
                        and row["clinical_release_allowed"] is not False
                    ):
                        raise ValueError(
                            "Parquet plot_sidecar cannot enable clinical release"
                        )
                    for col, val in row.items():
                        _check_parquet_cell(col, val, clinical)
            if row_count == 0:
                raise ValueError("Parquet plot_sidecar contains no rows")
            return

        if not {
            "plotted_statistics",
            "sample_count",
            "donor_count",
            "axis_labels",
            "transformations",
        } <= set(cols):
            raise ValueError("Parquet plot_sidecar schema is incomplete")

        row_count = 0
        for batch in reader.iter_batches(batch_size=256):
            for row in batch.to_pylist():
                row_count += 1
                if row_count > 4096:
                    raise ValueError("Parquet plot_sidecar exceeds row limit")
                if (
                    "clinical_release_allowed" in row
                    and row["clinical_release_allowed"] is not False
                ):
                    raise ValueError(
                        "Parquet plot_sidecar cannot enable clinical release"
                    )
                for count_key in ("sample_count", "donor_count"):
                    if type(row.get(count_key)) is not int or row[count_key] < 0:
                        raise ValueError("Invalid Parquet plot_sidecar counts")
                if row["donor_count"] > row["sample_count"]:
                    raise ValueError("Invalid Parquet plot_sidecar counts")
                for col, val in row.items():
                    _check_parquet_cell(col, val, clinical)
        if row_count == 0:
            raise ValueError("Parquet plot_sidecar contains no rows")


def _check_figure(path, fmt, json_max):
    if fmt == "png":
        from PIL import Image

        with Image.open(path) as image:
            if image.format != "PNG" or min(image.size) < 1:
                raise ValueError("Invalid PNG figure")
            image.verify()
    elif fmt == "svg":
        from xml.etree.ElementTree import ParseError, iterparse

        try:
            with path.open("rb") as stream:
                if b"<!DOCTYPE" in stream.read(65536).upper():
                    raise ValueError("SVG document type declarations are unsupported")
                stream.seek(0)
                items = iterparse(stream, events=("start", "end"))
                if next(items)[1].tag.split("}")[-1] != "svg":
                    raise ValueError("Invalid SVG root")
                for event, element in items:
                    if event == "end":
                        element.clear()
        except (ParseError, StopIteration) as error:
            raise ValueError("Invalid SVG figure") from error
    else:
        data = _finite_json(path, json_max)
        if not isinstance(data, dict) or (
            fmt == "plotly_json"
            and (
                not isinstance(data.get("data"), list)
                or not isinstance(data.get("layout", {}), dict)
            )
        ):
            raise ValueError("Invalid JSON figure")


def validate_ports(contract, step, files):
    specs = contract["outputs"]
    maximum = contract["execution"]["max_output_bytes"]
    # The coordinator decodes JSON. The worker memory setting grants no
    # additional controller memory; large derivatives use the streaming formats.
    json_max = min(maximum, 32 * 1024**2)
    required = {name for name, spec in specs.items() if spec["required"]}
    if not files or not required <= files.keys() <= specs.keys():
        raise ValueError("Output inventory differs from the frozen manifest")
    sizes = 0
    hashes = {}
    for port in step.outputs:
        if port.name not in files:
            continue
        path = files[port.name]
        spec = specs[port.name]
        info = hash_artifact(
            path,
            max_bytes=min(maximum - sizes, spec.get("max_bytes", maximum)),
            max_entries=ENTRY_LIMIT,
        )
        sizes += info["size_bytes"]
        hashes[path.name] = info["sha256"]
        _validate_member(path, spec, json_max, info["sha256"])
        if port.artifact_kind == "figure" or port_kind(spec) == "figure":
            sidecar = spec.get("plot_sidecar", "plot_sidecar")
            if sidecar not in files or sidecar == port.name:
                raise ValueError(
                    "Each exploratory figure requires its declared plot_sidecar"
                )
            if port_format(specs[sidecar]) == "parquet":
                _check_parquet_sidecar(files[sidecar], specs[sidecar])
            else:
                _check_sidecar(_finite_json(files[sidecar], json_max))
    return hashes


def _validate_member(path, spec, json_max, expected_sha256):
    fmt = port_format(spec)
    if fmt == "zarr":
        meta = path / ("zarr.json" if (path / "zarr.json").is_file() else ".zgroup")
        if not path.is_dir() or _finite_json(meta, 65536).get("zarr_format") not in (
            2,
            3,
        ):
            raise ValueError("Invalid Zarr group metadata")
    elif not path.is_file():
        raise ValueError("Only a declared Zarr derivative may be a directory")
    elif fmt in _FIGURES:
        _check_figure(path, fmt, json_max)
    elif fmt in {"parquet", "csv", "tsv"}:
        _table_columns(path, fmt, spec)
    elif fmt == "h5ad":
        _verify_h5ad(path, expected_sha256)
    elif fmt in {"json", "plot_sidecar"} or spec["artifact_type"] == "json":
        _finite_json(path, json_max)
    else:
        raise ValueError("Unsupported exploratory output format")
