"""Offline SpatialData inspection and a checksummed sparse Parquet/R handoff.

SpatialData 0.8 writes container encoding 0.1 (Zarr 2) or 0.2 (Zarr 3).
Images are inspected exclusively via NGFF metadata. Counts are never densified.
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
from collections.abc import Mapping, Sequence
from itertools import islice
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from scipy import io, sparse

from .spatial_graphs import MASK_KEYS, MAX_SPOTS, Rows, validate_layout

_SCHEMA = "devbench.spatial-stage/1"
_FILES = ("spots.parquet", "genes.parquet", "counts.mtx", "masks.parquet")
_MAX_GENES = 100_000
_MAX_NNZ = 16_000_000
_MAX_METADATA_BYTES = 4 << 20
_MAX_MEMBER_BYTES = 768 << 20
_UNITS = {
    "micrometer": "um",
    "micrometers": "um",
    "µm": "um",
    "μm": "um",
    "um": "um",
    "millimeter": "mm",
    "millimeters": "mm",
    "mm": "mm",
    "nanometer": "nm",
    "nm": "nm",
    "centimeter": "cm",
    "cm": "cm",
    "meter": "m",
    "m": "m",
}


def _member(name: str) -> str:
    if not isinstance(name, str) or not name or Path(name).name != name or name == "..":
        raise ValueError("invalid_spatial_element_name")
    return name


def _regular(path: Path, limit: int) -> None:
    if path.is_symlink() or not path.is_file() or path.stat().st_size > limit:
        raise ValueError(f"invalid_or_oversized_local_spatial_file: {path.name}")


def _json(path: Path) -> Any:
    _regular(path, _MAX_METADATA_BYTES)
    with path.open("rb") as stream:
        return json.load(stream)


def _attrs(group: Path) -> dict[str, Any]:
    if group.is_symlink() or not group.is_dir():
        raise ValueError("invalid_spatial_element_directory")
    if (group / "zarr.json").exists():
        return _json(group / "zarr.json").get("attributes", {})
    return _json(group / ".zattrs") if (group / ".zattrs").exists() else {}


def _elements(store: Path, group: str) -> list[Path]:
    parent = store / group
    if parent.is_symlink():
        raise ValueError("invalid_spatial_element_directory")
    if not parent.exists():
        return []
    with os.scandir(parent) as entries:
        names = list(islice(entries, 1025))
    if len(names) > 1024 or any(entry.is_symlink() for entry in names):
        raise ValueError("spatial_inventory_slot_budget_or_symlink")
    return sorted(Path(entry.path) for entry in names if entry.is_dir())


def _geo_info(path: Path) -> tuple[pq.ParquetFile, str, dict[str, Any]]:
    _regular(path, _MAX_MEMBER_BYTES)
    table = pq.ParquetFile(
        path,
        thrift_string_size_limit=_MAX_METADATA_BYTES,
        thrift_container_size_limit=100_000,
    )
    meta = table.schema_arrow.metadata or {}
    if b"geo" not in meta or len(meta[b"geo"]) > _MAX_METADATA_BYTES:
        raise ValueError("missing_geoparquet_metadata")
    geo = json.loads(meta[b"geo"])
    column = geo["primary_column"]
    return table, column, geo["columns"][column]


def _spatial_axes(axes: Any) -> list[dict[str, Any]]:
    return [
        axis
        for axis in axes
        if isinstance(axis, dict) and axis.get("name") in {"x", "y"}
    ]


def _coordinate_info(attrs: dict[str, Any]) -> tuple[set[str], set[str]]:
    frames: set[str] = set()
    units: set[str] = set()
    ome = attrs.get("ome", attrs)
    for desc in [attrs, *ome.get("multiscales", [])]:
        axes = _spatial_axes(desc.get("axes", []))
        for transform in desc.get("coordinateTransformations", []):
            target = transform.get("output", {})
            if isinstance(target, dict):
                if "name" in target:
                    frames.add(target["name"])
                axes.extend(_spatial_axes(target.get("axes", [])))
        units.update(axis["unit"] for axis in axes if axis.get("unit"))
    return frames, units


def inspect_spatialdata(path: str | Path) -> dict[str, Any]:
    """Inspect bounded local group metadata and shape footers, never array chunks."""
    store = Path(path)
    marker = (
        store / "zarr.json" if (store / "zarr.json").exists() else store / ".zgroup"
    )
    version = _json(marker)["zarr_format"]
    metadata = _attrs(store).get("spatialdata_attrs", {})
    container = metadata.get("version")
    software = metadata.get("spatialdata_software_version")
    if software is not None:
        from packaging.version import Version

        if Version(software) < Version("0.8"):
            raise ValueError("spatialdata_writer_requires_version_0_8_or_later")
    if (version, container) not in {(2, "0.1"), (3, "0.2")}:
        raise ValueError("unsupported_or_missing_spatialdata_container_encoding")
    frames: set[str] = set()
    units: set[str] = set()
    inventory: dict[str, list[dict[str, Any]]] = {}
    for kind in ("tables", "shapes", "images", "labels", "points"):
        inventory[kind] = []
        for element in _elements(store, kind):
            attrs = _attrs(element)
            local_frames, local_units = _coordinate_info(attrs)
            frames |= local_frames
            units |= local_units
            entry = {
                "name": element.name,
                "path": element.relative_to(store).as_posix(),
                "frames": sorted(local_frames),
                "coordinate_units": sorted(local_units),
            }
            _inspect_element(entry, element, attrs, kind)
            inventory[kind].append(entry)
    return {
        "format": "spatialdata",
        "container_encoding": container,
        "writer_version": software,
        "zarr_format": version,
        "frames": sorted(frames),
        "coordinate_units": sorted(units),
        **inventory,
        "masks": [item for item in inventory["shapes"] if item.get("polygon_mask")],
        "count_1_verified": False,
        "clinical_release_allowed": False,
    }


def _inspect_element(
    entry: dict[str, Any], element: Path, attrs: dict[str, Any], kind: str
) -> None:
    if kind == "tables":
        entry.update(
            encoding=attrs.get("encoding-type"),
            region=attrs.get("region"),
            region_key=attrs.get("region_key"),
            instance_key=attrs.get("instance_key"),
        )
    elif kind in {"images", "labels"}:
        scales = attrs.get("ome", attrs).get("multiscales", [])
        entry.update(
            lazy=True,
            datasets=[
                dataset["path"]
                for scale in scales
                for dataset in scale.get("datasets", [])
            ],
        )
    elif kind == "shapes" and (element / "shapes.parquet").exists():
        t, column, geo = _geo_info(element / "shapes.parquet")
        entry.update(
            geometry_column=column,
            geometry_encoding=geo["encoding"],
            polygon_mask=bool(
                set(geo.get("geometry_types", [])) & {"Polygon", "MultiPolygon"}
            )
            or all(key in t.schema_arrow.names for key in MASK_KEYS),
            num_rows=t.metadata.num_rows,
        )


def _digest(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _counts(matrix: Any, shape: tuple[int, int]) -> sparse.csr_matrix:
    if not sparse.issparse(matrix) or matrix.shape != shape or matrix.nnz > _MAX_NNZ:
        raise ValueError("spatial_counts_require_bounded_spot_by_gene_sparse_matrix")
    coo = matrix.tocoo()
    if (
        coo.data.dtype.kind not in "iuf"
        or (
            coo.data.dtype.kind == "f"
            and (
                not np.isfinite(coo.data).all()
                or np.any(coo.data != np.floor(coo.data))
            )
        )
        or np.any(coo.data < 0)
        or np.any(coo.data > 2**53 - 1)
    ):
        raise ValueError("spatial_counts_require_nonnegative_exact_integers")
    csr = sparse.csr_matrix(coo, dtype=np.int64)
    if csr.nnz != coo.nnz:
        raise ValueError("duplicate_spatial_count_coordinates")
    csr.eliminate_zeros()
    csr.sort_indices()
    return csr


def _validate_genes(genes: Sequence[str]) -> None:
    if not 0 < len(genes) <= _MAX_GENES or len(set(genes)) != len(genes):
        raise ValueError("invalid_or_duplicate_spatial_genes")
    if any(not isinstance(g, str) or not g.strip() or len(g) > 1024 for g in genes):
        raise ValueError("invalid_spatial_gene_identifier")


def _mask_arrow(masks: Rows) -> pa.Table:
    import shapely
    from shapely.geometry import shape

    polygons = [shape(row["geometry"]) for row in masks]
    records = [
        {**row, "geometry": shapely.to_wkb(p)}
        for row, p in zip(masks, polygons, strict=True)
    ]
    geo = {
        "version": "1.1.0",
        "primary_column": "geometry",
        "columns": {
            "geometry": {
                "encoding": "WKB",
                "geometry_types": sorted({p.geom_type for p in polygons}),
                "crs": None,
            }
        },
    }
    return pa.Table.from_pylist(records).replace_schema_metadata(
        {b"geo": json.dumps(geo).encode()}
    )


def stage_spatial_inputs(
    directory: str | Path,
    spots: Rows,
    counts: Any,
    genes: Sequence[str],
    masks: Rows,
    *,
    provenance: Mapping[str, Any] | None = None,
) -> Path:
    """Atomically publish the complete handoff to an absent or empty directory."""
    target = Path(directory)
    if target.is_symlink() or (target.exists() and any(target.iterdir())):
        raise ValueError("spatial_stage_destination_must_be_empty")
    validate_layout(spots, masks)
    _validate_genes(genes)
    matrix = _counts(counts, (len(spots), len(genes)))
    target.parent.mkdir(exist_ok=True, parents=True)
    with TemporaryDirectory(dir=target.parent) as temp:
        root = Path(temp) / "stage"
        root.mkdir()
        pq.write_table(pa.Table.from_pylist(list(spots)), root / _FILES[0])
        pq.write_table(pa.table({"gene_id": genes}), root / _FILES[1])
        io.mmwrite(str(root / _FILES[2]), matrix.T, field="integer", symmetry="general")
        pq.write_table(_mask_arrow(masks), root / _FILES[3])
        manifest = {
            "schema": _SCHEMA,
            "files": {name: _digest(root / name) for name in _FILES},
            "n_spots": len(spots),
            "n_genes": len(genes),
            "nnz": matrix.nnz,
            "count_orientation": "genes_by_spots",
            "count_1_verified": False,
            "provenance": dict(provenance or {}),
            "clinical_release_allowed": False,
        }
        (root / "manifest.json").write_text(
            json.dumps(manifest, sort_keys=True, allow_nan=False)
        )
        root.rename(target)
    return target


def verify_spatial_stage(stage: str | Path) -> dict[str, Any]:
    root = Path(stage)
    if root.is_symlink():
        raise ValueError("invalid_spatial_stage")
    manifest = _json(root / "manifest.json")
    if (
        manifest.get("schema") != _SCHEMA
        or set(manifest.get("files", {})) != set(_FILES)
        or manifest.get("clinical_release_allowed") is not False
        or manifest.get("count_orientation") != "genes_by_spots"
    ):
        raise ValueError("invalid_spatial_stage_manifest")
    for name in _FILES:
        _regular(root / name, _MAX_MEMBER_BYTES)
        if _digest(root / name) != manifest["files"][name]:
            raise ValueError(f"spatial_stage_hash_mismatch: {name}")
    rows, cols, nnz, fmt, field, symmetry = io.mminfo(str(root / _FILES[2]))
    if (
        (rows, cols, nnz) != (manifest["n_genes"], manifest["n_spots"], manifest["nnz"])
        or not (
            0 < rows <= _MAX_GENES and 0 < cols <= MAX_SPOTS and 0 <= nnz <= _MAX_NNZ
        )
        or (fmt, field, symmetry) != ("coordinate", "integer", "general")
    ):
        raise ValueError("invalid_spatial_matrix_market_header")
    if (
        pq.ParquetFile(root / _FILES[0]).metadata.num_rows != cols
        or pq.ParquetFile(root / _FILES[1]).metadata.num_rows != rows
    ):
        raise ValueError("spatial_stage_axis_length_mismatch")
    return manifest


def _read_parquet_rows(
    table: pq.ParquetFile, limit: int, columns: list[str] | None = None
) -> list[dict[str, Any]]:
    metadata = table.metadata
    if (
        metadata.num_rows > limit
        or metadata.num_row_groups > 65536
        or sum(
            metadata.row_group(i).total_byte_size
            for i in range(metadata.num_row_groups)
        )
        > _MAX_MEMBER_BYTES
    ):
        raise ValueError("spatial_parquet_size_budget")
    return [
        row
        for batch in table.iter_batches(batch_size=8192, columns=columns)
        for row in batch.to_pylist()
    ]


def _mask_rows(path: Path) -> list[dict[str, Any]]:
    import shapely
    from shapely.geometry import mapping, shape

    table, column, geo = _geo_info(path)
    encoding = geo["encoding"]
    rows = _read_parquet_rows(table, MAX_SPOTS, [*MASK_KEYS, column])
    for row in rows:
        value = row.pop(column)
        if encoding == "WKB":
            polygon = shapely.from_wkb(value)
        elif encoding in {"polygon", "multipolygon"}:
            kind = "Polygon" if encoding == "polygon" else "MultiPolygon"
            polygon = shape({"type": kind, "coordinates": _geoarrow_coords(value)})
        else:
            raise ValueError("unsupported_geoparquet_polygon_encoding")
        row["geometry"] = mapping(polygon)
    return rows


def _geoarrow_coords(value: Any) -> Any:
    if isinstance(value, dict):
        if set(value) != {"x", "y"}:
            raise ValueError("expected_2d_geoarrow_position")
        return [value["x"], value["y"]]
    return [
        _geoarrow_coords(element) if isinstance(element, (dict, list)) else element
        for element in value
    ]


def read_spatial_inputs(
    stage: str | Path,
) -> tuple[list[dict[str, Any]], sparse.csr_matrix, list[str], list[dict[str, Any]]]:
    """Recheck all member digests and restore original spot/gene order."""
    verify_spatial_stage(stage)
    root = Path(stage)
    spots = _read_parquet_rows(pq.ParquetFile(root / _FILES[0]), MAX_SPOTS)
    genes = [
        r["gene_id"]
        for r in _read_parquet_rows(
            pq.ParquetFile(root / _FILES[1]), _MAX_GENES, ["gene_id"]
        )
    ]
    masks = _mask_rows(root / _FILES[3])
    validate_layout(spots, masks)
    _validate_genes(genes)
    matrix = _counts(io.mmread(str(root / _FILES[2])).T, (len(spots), len(genes)))
    return spots, matrix, genes, masks


def _validate_codecs(codecs: Sequence[Mapping[str, Any]]) -> None:
    allowed = {
        "bytes",
        "zstd",
        "gzip",
        "blosc",
        "zlib",
        "lz4",
        "bz2",
        "shuffle",
        "delta",
        "transpose",
        "vlen-utf8",
        "vlen-bytes",
        "crc32",
        "crc32c",
        "packbits",
        "bitround",
        "sharding_indexed",
    }
    for codec in codecs:
        name = codec.get("name", codec.get("id"))
        if name not in allowed:
            raise ValueError("unsupported_spatial_table_chunk_codec")
        if name == "sharding_indexed":
            config = codec["configuration"]
            _validate_codecs([*config["codecs"], *config["index_codecs"]])


def _validate_table_files(table: Path) -> None:
    """Validate local table members before asking a codec registry to decode chunks."""
    members = 0
    for parent, dirs, files in table.walk(on_error=_raise_oserror):
        members += len(dirs) + len(files)
        if members > 1_000_000 or any(
            (parent / n).is_symlink() for n in (*dirs, *files)
        ):
            raise ValueError("spatial_table_symlink_or_file_count_budget")
        if ".zarray" in files:
            meta = _json(parent / ".zarray")
            _validate_codecs(
                [c for c in [meta.get("compressor"), *(meta.get("filters") or [])] if c]
            )
        if "zarr.json" in files:
            meta = _json(parent / "zarr.json")
            if meta.get("storage_transformers"):
                raise ValueError("unsupported_spatial_table_storage_transformer")
            _validate_codecs(meta.get("codecs", []))


def _raise_oserror(error: OSError) -> None:
    raise error


def _open_table(path: Path, version: int) -> Any:
    import zarr

    _validate_table_files(path)
    if zarr.__version__.startswith("2.") and version == 3:
        from devbench.core.zarr_expression_store import open_zarr_group

        return open_zarr_group(path)
    if zarr.__version__.startswith("2."):
        return zarr.open_group(str(path), mode="r")
    return zarr.open_group(str(path), mode="r", use_consolidated=False)


def _array(array: Any, limit: int, ndim: int = 1) -> np.ndarray:
    if (
        not hasattr(array, "shape")
        or len(array.shape) != ndim
        or math.prod(array.shape) > limit
        or math.prod(array.chunks) * array.dtype.itemsize > 64 << 20
    ):
        raise ValueError("spatial_table_array_outside_read_budget")
    return np.asarray(array[:])


def _column(group: Any, limit: int) -> list[Any]:
    encoding = group.attrs.get("encoding-type", "array")
    if encoding == "categorical":
        levels = _column(group["categories"], limit)
        codes = _array(group["codes"], limit)
        if (
            codes.dtype.kind not in "iu"
            or np.any(codes < -1)
            or np.any(codes >= len(levels))
        ):
            raise ValueError("invalid_spatial_categorical_codes")
        return [levels[i] if i >= 0 else None for i in codes]
    if encoding in {"nullable-string-array", "nullable-integer", "nullable-boolean"}:
        values, missing = _array(group["values"], limit), _array(group["mask"], limit)
        if values.shape != missing.shape or missing.dtype.kind != "b":
            raise ValueError("invalid_nullable_spatial_column")
        return [None if m else v for m, v in zip(missing, values.tolist(), strict=True)]
    return _array(group, limit).tolist()


def _read_table_counts(group: Any, shape: tuple[int, int]) -> sparse.csr_matrix:
    encoding = group.attrs.get("encoding-type")
    if (
        encoding not in {"csr_matrix", "csc_matrix"}
        or tuple(group.attrs["shape"]) != shape
    ):
        raise ValueError("spatial_table_requires_sparse_integer_count_slot")
    data = _array(group["data"], _MAX_NNZ)
    indices = _array(group["indices"], _MAX_NNZ)
    pointers = _array(group["indptr"], max(shape) + 1)
    if indices.dtype.kind not in "iu" or pointers.dtype.kind not in "iu":
        raise ValueError("invalid_spatial_sparse_indices")
    ctor = sparse.csr_matrix if encoding == "csr_matrix" else sparse.csc_matrix
    matrix = ctor((data, indices, pointers), shape=shape)
    matrix.check_format(full_check=True)
    return _counts(matrix, shape)


def _registration(attrs: Mapping[str, Any], frame: str, units: str) -> np.ndarray:
    transforms = [
        t
        for t in attrs.get("coordinateTransformations", [])
        if t.get("output", {}).get("name") == frame
    ]
    if len(transforms) != 1 or units not in _UNITS:
        raise ValueError("spatial_mask_requires_unique_registered_physical_frame")
    transform = transforms[0]
    axes = transform["output"].get("axes", [])
    input_axes = transform.get("input", {}).get("axes", [])
    for axis_list in (axes, input_axes):
        if [axis["name"] for axis in axis_list] != ["x", "y"]:
            raise ValueError("spatial_mask_requires_registered_xy_axes")
    for axis in axes:
        unit = axis.get("unit")
        if unit not in {None, "unit"} and _UNITS.get(unit) != _UNITS[units]:
            raise ValueError("spatial_coordinate_units_conflict")
    if transform["type"] == "identity":
        return np.eye(3)
    from spatialdata.transformations.ngff.ngff_transformations import (
        NgffBaseTransformation,
    )

    matrix = np.asarray(NgffBaseTransformation.from_dict(transform).to_affine().affine)
    if (
        matrix.shape != (3, 3)
        or not np.isfinite(matrix).all()
        or not np.allclose(matrix[2], [0, 0, 1])
        or np.linalg.det(matrix[:2, :2]) == 0
    ):
        raise ValueError("invalid_spatial_mask_affine_transform")
    return matrix


def _registered_masks(group: Path, frame: str, units: str) -> list[dict[str, Any]]:
    from shapely.affinity import affine_transform
    from shapely.geometry import mapping, shape

    matrix = _registration(_attrs(group), frame, units)
    rows = _mask_rows(group / "shapes.parquet")
    params = matrix[[0, 0, 1, 1, 0, 1], [0, 1, 0, 1, 2, 2]].tolist()
    for row in rows:
        row["geometry"] = mapping(affine_transform(shape(row["geometry"]), params))
    return rows


def _extract_spots(
    table: Any, spatial_key: str, extra_obs_columns: Sequence[str]
) -> list[dict[str, Any]]:
    obs = table["obs"]
    key = "spot_id" if "spot_id" in obs else obs.attrs["_index"]
    ids = _column(obs[_member(key)], MAX_SPOTS)
    coords = _array(table["obsm"][_member(spatial_key)], 2 * MAX_SPOTS, ndim=2)
    if coords.shape != (len(ids), 2):
        raise ValueError("spatial_obsm_requires_registered_2d_coordinates")
    spots = [
        {"spot_id": i, "x": float(x), "y": float(y)}
        for i, (x, y) in zip(ids, coords, strict=True)
    ]
    common = [
        name
        for name in (
            "arm",
            "cell_type",
            "domain",
            "reference_domain",
            "histology_label",
        )
        if name in obs
    ]
    fields = set(MASK_KEYS) | set(common) | set(extra_obs_columns)
    if len(fields) > 64 or fields & {"spot_id", "x", "y"}:
        raise ValueError("invalid_spatial_observation_fields")
    for field in sorted(fields):
        values = _column(obs[_member(field)], len(ids))
        for spot, value in zip(spots, values, strict=True):
            spot[field] = value
    return spots


def stage_spatialdata(
    store: str | Path,
    directory: str | Path,
    *,
    table: str,
    mask_element: str,
    coordinate_frame: str,
    coordinate_units: str,
    counts_layer: str = "counts",
    spatial_key: str = "spatial",
    extra_obs_columns: Sequence[str] = (),
) -> Path:
    """Stage one registered table and polygon layer from an operator-admitted store.

    The caller declares the physical frame and units of the table's obsm coordinates.
    The shape element must have an actual NGFF transform to that same frame.
    Integer storage alone does not establish raw-count ancestry.
    """
    source = Path(store)
    if Path(directory).resolve().is_relative_to(source.resolve()):
        raise ValueError("spatial_stage_must_be_outside_read_only_source")
    inventory = inspect_spatialdata(source)
    if table not in {e["name"] for e in inventory["tables"]} or mask_element not in {
        e["name"] for e in inventory["masks"]
    }:
        raise ValueError("spatial_table_or_tissue_mask_element_missing")
    if (
        not coordinate_frame.strip()
        or coordinate_units not in _UNITS
        or re.search(
            r"umap|(?:^|[^a-z])pca|t[\W_]*sne|latent|embedding",
            coordinate_frame.lower(),
        )
    ):
        raise ValueError("spatial_coordinates_require_named_physical_frame_and_units")
    masks_path = source / "shapes" / _member(mask_element)
    masks = _registered_masks(masks_path, coordinate_frame, coordinate_units)
    root = _open_table(source / "tables" / _member(table), inventory["zarr_format"])
    spots = _extract_spots(root, spatial_key, extra_obs_columns)
    var = root["var"]
    genes = _column(var[_member(var.attrs["_index"])], _MAX_GENES)
    slot = root["X"] if counts_layer == "X" else root["layers"][_member(counts_layer)]
    counts = _read_table_counts(slot, (len(spots), len(genes)))
    return stage_spatial_inputs(
        directory,
        spots,
        counts,
        genes,
        masks,
        provenance={
            "format": "spatialdata",
            "container_encoding": inventory["container_encoding"],
            "table": table,
            "mask_element": mask_element,
            "counts_layer": counts_layer,
            "spatial_key": spatial_key,
            "coordinate_frame": coordinate_frame,
            "coordinate_units": coordinate_units,
            "table_frame_source": "operator_declaration",
            "source_mask_sha256": _digest(masks_path / "shapes.parquet"),
        },
    )


def stage_sha256(stage: str | Path) -> str:
    return _digest(Path(stage) / "manifest.json")


def require_admitted_stage(stage, admission, reference=None):
    """Require the source and reference bound by the trusted caller."""
    if type(admission) is not _RawSpatialAdmission or admission.stage != stage_sha256(
        stage
    ):
        raise ValueError("verified_raw_count_stage_binding_required")
    if reference is not None and admission.reference != _reference_members(reference):
        raise ValueError("verified_raw_reference_binding_required")


class _RawSpatialAdmission:
    """Internal capability for a reviewed worker or trusted generator."""

    def __init__(self, stage, source_roots, reference=None):
        self.stage = stage_sha256(stage)
        self.source_roots = dict(source_roots)
        self.reference = (
            _reference_members(reference) if reference is not None else None
        )


def _reference_members(reference):
    return {
        name: _digest(Path(reference) / name)
        for name in ("cells.parquet", "genes.parquet", "counts.mtx")
    }


def _generated_count_admission(stage, expected_counts, *, generator, reference=None):
    """Internal generator bridge. Compare the staged matrix to the actual raw draws."""
    _, actual, _, _ = read_spatial_inputs(stage)
    expected = _counts(sparse.csr_matrix(expected_counts), actual.shape)
    if (actual != expected).nnz:
        raise ValueError("stage differs from generated raw counts")
    return _RawSpatialAdmission(stage, {"synthetic_generator": generator}, reference)


def _mounted_count_admission(stage, records, reference):
    provenance = verify_spatial_stage(stage)["provenance"]
    spatial = records["expression"]
    if not (
        spatial["table"] == provenance["table"]
        and spatial["counts_layer"] == provenance["counts_layer"]
    ):
        raise ValueError("registered raw count slot differs from projection")
    for record in records.values():
        if record["count_1_verified"] is not True or not re.fullmatch(
            "[a-f0-9]{64}", record["source_sha256"]
        ):
            raise ValueError("unverified raw count ancestry")
    if (reference is not None) != ("reference" in records):
        raise ValueError("unbound reference ancestry")
    return _RawSpatialAdmission(
        stage, {p: r["source_sha256"] for p, r in records.items()}, reference
    )
