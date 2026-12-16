"""Bounded out-of-core expression storage across H5AD, Zarr v3, Parquet, CSV/TSV, and 10x MTX."""

from __future__ import annotations

import csv
import gzip
import stat
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Literal

import h5py
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import zarr
from scipy import sparse

from devharness.bio.measurement_v3.logical import parquet_schemas
from devharness.custody.canonical import sha256_file
from devharness.custody.v3.codec import parse

ExpressionFormat = Literal["h5ad", "zarr", "parquet", "csv", "tsv", "mtx"]
_MAX_AXIS_BYTES = 64 * 1024 * 1024
_BLOCK_ROWS = 2048


def detect_expression_format(path: Path) -> ExpressionFormat:
    """Detect supported expression container or table format from path."""
    p = Path(path)
    if p.is_dir():
        if (p / "zarr.json").exists() or (p / ".zgroup").exists() or (p / "X").exists():
            return "zarr"
        if (p / "matrix.mtx").exists() or (p / "matrix.mtx.gz").exists():
            return "mtx"
        raise ValueError(f"Unsupported directory expression format: {p.name}")
    name = p.name.lower()
    if name.endswith(".h5ad"):
        return "h5ad"
    if name.endswith(".parquet") or name.endswith(".pq"):
        return "parquet"
    if name.endswith(".tsv") or name.endswith(".tsv.gz"):
        return "tsv"
    if name.endswith(".csv") or name.endswith(".csv.gz"):
        return "csv"
    if name.endswith(".mtx") or name.endswith(".mtx.gz"):
        return "mtx"
    raise ValueError(f"Unsupported expression file suffix: {p.name}")


def _axis_key(key: str) -> None:
    if key in {"", ".", ".."} or "/" in key or "\x00" in key:
        raise ValueError("Invalid axis key")


def _axis_member(group: Any, key: str) -> Any:
    """Check the link before dereferencing it and the backing before any values."""
    _axis_key(key)
    _require_hard_link(group, key)
    item = group[key]
    if h5py.h5o.get_info(item.id).rc != 1:
        raise ValueError("Ambiguous H5AD axis link")
    if not isinstance(item, h5py.Group):
        _require_local_dataset(item)
    return item


def _local_zarr_tree(path: Path) -> None:
    """A directory link can hide an entire axis from the directory digest."""
    mode = path.lstat().st_mode
    if stat.S_ISDIR(mode):
        for child in path.iterdir():
            _local_zarr_tree(child)
    elif not stat.S_ISREG(mode) or path.stat().st_nlink != 1:
        raise ValueError("Zarr backing requires local unaliased files without links")


def _read_h5_index(frame: h5py.Group, size: int) -> list[str]:
    idx_attr = frame.attrs.get("_index", "_index")
    idx_name = idx_attr.decode("utf-8") if isinstance(idx_attr, bytes) else str(idx_attr)
    ds = _axis_member(frame, idx_name)
    if not isinstance(ds, h5py.Dataset) or ds.shape != (size,):
        raise ValueError("H5AD axis index shape mismatch")
    out: list[str] = []
    total_bytes = 0
    for start in range(0, size, 1024):
        chunk = ds.asstr()[start : start + 1024].tolist()
        total_bytes += sum(len(str(x).encode("utf-8")) for x in chunk)
        if total_bytes > _MAX_AXIS_BYTES:
            raise ValueError("H5AD axis index exceeds metadata budget")
        out.extend(str(x) for x in chunk)
    return out


def _read_nullable_axis(group: Any, size: int, remaining: int) -> tuple[Any, int]:
    """Decode AnnData's typed value/mask pair without rounding identifiers."""
    encoding = group.attrs.get("encoding-type")
    if (
        encoding not in ("nullable-integer", "nullable-boolean")
        or group.attrs.get("encoding-version") != "0.1.0"
        or set(group.keys()) != {"values", "mask"}
    ):
        raise ValueError("Unsupported grouped axis encoding")
    if isinstance(group, h5py.Group):
        values, mask = _axis_member(group, "values"), _axis_member(group, "mask")
    else:
        values, mask = group["values"], group["mask"]
    for item in (values, mask):
        if not isinstance(item, (h5py.Dataset, zarr.Array)) or item.shape != (size,):
            raise ValueError("Invalid nullable axis shape")
    dtype = values.dtype
    boolean = encoding == "nullable-boolean"
    if (
        mask.dtype.kind != "b"
        or dtype.kind not in ("b" if boolean else "iu")
        or dtype.metadata is not None
        or dtype.itemsize > 8
    ):
        raise ValueError("Invalid nullable axis type")
    cost = size * (dtype.itemsize + 1)
    if cost > remaining:
        raise ValueError("Nullable axis exceeds metadata budget")
    data = np.asarray(values[:], dtype=dtype.newbyteorder("="))
    missing = np.asarray(mask[:])
    if boolean:
        return pd.arrays.BooleanArray(data, missing), cost
    return pd.arrays.IntegerArray(data, missing), cost


def _check_axis_columns(
    group: Any, columns: dict[str, Any], index_name: str, index_values: list[str]
) -> None:
    """AnnData may use one physical array for a named index and the same column."""
    if "column-order" in group.attrs:
        order = [_decode_attr(key) for key in group.attrs["column-order"]]
        if index_name in order:
            if (
                index_name == "_index"
                or index_name in columns
                or _decode_attr(group.attrs.get("_index")) != index_name
                or len(set(index_values)) != len(index_values)
                or not all(key.strip() for key in index_values)
            ):
                raise ValueError("Ambiguous named axis column")
            columns[index_name] = index_values
        if len(order) != len(columns) or set(order) != set(columns):
            raise ValueError("Declared axis columns do not match storage")


def _read_h5_dataframe(frame: h5py.Group, size: int) -> pd.DataFrame:
    index_vals = _read_h5_index(frame, size)
    idx_attr = frame.attrs.get("_index", "_index")
    idx_name = idx_attr.decode("utf-8") if isinstance(idx_attr, bytes) else str(idx_attr)
    total_bytes = sum(len(x.encode("utf-8")) for x in index_vals)
    cols: dict[str, Any] = {}
    for key in frame:
        if key == idx_name:
            continue
        node = _axis_member(frame, key)
        if isinstance(node, h5py.Dataset) and node.shape == (size,):
            if h5py.check_string_dtype(node.dtype) or node.dtype.kind == "S":
                vals: list[str] = []
                for start in range(0, size, 1024):
                    chunk = node.asstr()[start : start + 1024].tolist()
                    total_bytes += sum(len(str(v).encode("utf-8")) for v in chunk)
                    if total_bytes > _MAX_AXIS_BYTES:
                        raise ValueError("H5AD axis metadata exceeds budget")
                    vals.extend(str(v) for v in chunk)
                cols[key] = vals
            else:
                total_bytes += int(node.dtype.itemsize) * size
                if total_bytes > _MAX_AXIS_BYTES:
                    raise ValueError("H5AD axis metadata exceeds budget")
                cols[key] = np.asarray(node[:])
        elif (
            isinstance(node, h5py.Group)
            and set(node.keys()) == {"categories", "codes"}
            and node.attrs.get("encoding-type") == "categorical"
        ):
            cat_ds = _axis_member(node, "categories")
            code_ds = _axis_member(node, "codes")
            if not isinstance(cat_ds, h5py.Dataset) or not isinstance(code_ds, h5py.Dataset):
                raise ValueError("H5AD categorical axis must contain datasets")
            if h5py.check_string_dtype(cat_ds.dtype) or cat_ds.dtype.kind == "S":
                cats = [str(v) for v in cat_ds.asstr()[:].tolist()]
            else:
                cats = [str(v) for v in np.asarray(cat_ds[:]).tolist()]
            total_bytes += sum(len(c.encode("utf-8")) for c in cats) + 8 * size
            if total_bytes > _MAX_AXIS_BYTES:
                raise ValueError("H5AD axis metadata exceeds budget")
            codes = np.asarray(code_ds[:], dtype=np.int64)
            cols[key] = [cats[c] if 0 <= c < len(cats) else "" for c in codes]
        elif isinstance(node, h5py.Group):
            cols[key], cost = _read_nullable_axis(node, size, _MAX_AXIS_BYTES - total_bytes)
            total_bytes += cost
        else:
            raise ValueError("Unsupported H5AD axis column")
    _check_axis_columns(frame, cols, idx_name, index_vals)
    return pd.DataFrame(cols, index=pd.Index(index_vals, name=idx_name))


def _require_hard_link(group: Any, key: str) -> None:
    if not isinstance(group.get(key, getlink=True), h5py.HardLink):
        raise ValueError("H5AD selected storage requires a direct hard link")


def _require_local_dataset(item: Any) -> None:
    if not isinstance(item, h5py.Dataset) or item.is_virtual or item.external:
        raise ValueError("H5AD requires local non-virtual dataset backing")


def list_h5ad_layers(path: Path) -> list[str]:
    """Return available layer names inside an H5AD file."""
    with h5py.File(path, "r") as handle:
        if "layers" not in handle:
            return []
        _require_hard_link(handle, "layers")
        if not isinstance(handle["layers"], h5py.Group):
            return []
        return sorted(str(k) for k in handle["layers"].keys())


def _open_h5_matrix_node(handle: h5py.File, layer: str | None) -> h5py.Dataset | h5py.Group:
    if layer is None or layer == "X":
        _require_hard_link(handle, "X")
        node = handle["X"]
    else:
        if not layer or "/" in layer or "\x00" in layer or layer in (".", ".."):
            raise ValueError("Invalid H5AD layer")
        if "layers" in handle:
            _require_hard_link(handle, "layers")
        layers = handle.get("layers")
        if not isinstance(layers, h5py.Group) or layer not in layers:
            raise KeyError(f"H5AD layer '{layer}' not found")
        _require_hard_link(layers, layer)
        node = layers[layer]
    if not isinstance(node, (h5py.Dataset, h5py.Group)):
        raise ValueError("H5AD matrix node must be a Dataset or sparse Group")
    if isinstance(node, h5py.Group):
        for part in ("data", "indices", "indptr"):
            _require_hard_link(node, part)
            _require_local_dataset(node[part])
    else:
        _require_local_dataset(node)
    return node


def _h5_matrix_attrs(handle: h5py.File, layer: str | None) -> dict[str, Any]:
    node = _open_h5_matrix_node(handle, layer)
    attrs: dict[str, Any] = {str(k): _decode_attr(v) for k, v in node.attrs.items()}
    if "uns" in handle:
        _require_hard_link(handle, "uns")
    if "uns" in handle and isinstance(handle["uns"], h5py.Group):
        uns_grp = handle["uns"]
        attrs["uns_keys"] = sorted(str(k) for k in uns_grp.keys())
        if layer is None or layer == "X":
            for marker_key in ("transformation", "representation"):
                if marker_key not in attrs and marker_key in uns_grp:
                    _require_hard_link(uns_grp, marker_key)
                    sub_node = uns_grp[marker_key]
                    if isinstance(sub_node, h5py.Dataset) and sub_node.ndim == 0:
                        _require_local_dataset(sub_node)
                        attrs[marker_key] = _decode_attr(sub_node[()])
            if "devharness_transform" in uns_grp:
                _require_hard_link(uns_grp, "devharness_transform")
            dt_node = uns_grp.get("devharness_transform")
            if isinstance(dt_node, h5py.Group):
                for marker_key in ("transformation", "representation"):
                    if marker_key not in attrs and marker_key in dt_node:
                        _require_hard_link(dt_node, marker_key)
                        sub_node = dt_node[marker_key]
                        if isinstance(sub_node, h5py.Dataset) and sub_node.ndim == 0:
                            _require_local_dataset(sub_node)
                            attrs[marker_key] = _decode_attr(sub_node[()])
    else:
        attrs["uns_keys"] = []
    # Scope log1p flag strictly to X; a raw layer in layers/counts is not log1p-normalized.
    attrs["log1p_applies_to_selected"] = (layer is None or layer == "X") and (
        "log1p" in attrs["uns_keys"]
    )
    return attrs


def _decode_attr(value: Any) -> Any:
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    if isinstance(value, np.generic):
        return value.item()
    return value


def _read_zarr_axis(group: zarr.Group, name: str) -> tuple[list[str], pd.DataFrame]:
    sub = group[name]
    if not isinstance(sub, zarr.Group):
        raise ValueError(f"Zarr '{name}' must be a group")
    idx_attr = sub.attrs.get("_index", "_index")
    idx_name = str(idx_attr)
    _axis_key(idx_name)
    idx_node = sub[idx_name]
    if not isinstance(idx_node, zarr.Array):
        raise ValueError(f"Zarr '{name}/{idx_name}' must be an array")
    idx_arr = np.asarray(idx_node[:])
    idx_vals = [str(v.decode("utf-8") if isinstance(v, bytes) else v) for v in idx_arr.tolist()]
    total_bytes = sum(len(v.encode("utf-8")) for v in idx_vals)
    if total_bytes > _MAX_AXIS_BYTES:
        raise ValueError("Zarr axis index exceeds metadata budget")
    cols: dict[str, Any] = {}
    for key in sub.keys():
        if key == idx_name:
            continue
        _axis_key(key)
        item = sub[key]
        if isinstance(item, zarr.Array):
            vals = np.asarray(item[:])
            if vals.dtype.kind in ("S", "O", "U"):
                str_vals = [
                    str(v.decode("utf-8") if isinstance(v, bytes) else v) for v in vals.tolist()
                ]
                total_bytes += sum(len(v.encode("utf-8")) for v in str_vals)
                if total_bytes > _MAX_AXIS_BYTES:
                    raise ValueError("Zarr axis metadata exceeds budget")
                cols[key] = str_vals
            else:
                total_bytes += int(vals.nbytes)
                if total_bytes > _MAX_AXIS_BYTES:
                    raise ValueError("Zarr axis metadata exceeds budget")
                cols[key] = vals
        elif (
            isinstance(item, zarr.Group)
            and set(item.keys()) == {"categories", "codes"}
            and item.attrs.get("encoding-type") == "categorical"
        ):
            cats_node = item["categories"]
            codes_node = item["codes"]
            if not isinstance(cats_node, zarr.Array) or not isinstance(codes_node, zarr.Array):
                raise ValueError("Zarr categorical axis must contain arrays")
            cats_raw = np.asarray(cats_node[:])
            cats = [
                str(v.decode("utf-8") if isinstance(v, bytes) else v) for v in cats_raw.tolist()
            ]
            codes = np.asarray(codes_node[:], dtype=np.int64)
            total_bytes += sum(len(c.encode("utf-8")) for c in cats) + int(codes.nbytes)
            if total_bytes > _MAX_AXIS_BYTES:
                raise ValueError("Zarr axis metadata exceeds budget")
            cols[key] = [cats[c] if 0 <= c < len(cats) else "" for c in codes]
        elif isinstance(item, zarr.Group):
            cols[key], cost = _read_nullable_axis(
                item, len(idx_vals), _MAX_AXIS_BYTES - total_bytes
            )
            total_bytes += cost
        else:
            raise ValueError("Unsupported Zarr axis column")
    _check_axis_columns(sub, cols, idx_name, idx_vals)
    return idx_vals, pd.DataFrame(cols, index=pd.Index(idx_vals, name=idx_name))


def _zarr_matrix_attrs(grp: zarr.Group, layer: str | None) -> dict[str, Any]:
    if layer is None or layer == "X":
        mat = grp["X"]
    else:
        layers_grp = grp["layers"]
        if not isinstance(layers_grp, zarr.Group):
            raise ValueError("Zarr 'layers' must be a group")
        mat = layers_grp[layer]
    if not isinstance(mat, (zarr.Array, zarr.Group)):
        raise ValueError("Zarr matrix node must be an Array or Group")
    attrs = {str(k): _decode_attr(v) for k, v in mat.attrs.items()}
    uns_grp = grp["uns"] if "uns" in grp else None
    if (layer is None or layer == "X") and isinstance(uns_grp, zarr.Group):
        for marker_key in ("transformation", "representation"):
            if marker_key not in attrs and marker_key in uns_grp:
                sub_node = uns_grp[marker_key]
                if isinstance(sub_node, zarr.Array) and sub_node.ndim == 0:
                    attrs[marker_key] = _decode_attr(sub_node[()])
        if "devharness_transform" in uns_grp:
            dt_node = uns_grp["devharness_transform"]
            if isinstance(dt_node, zarr.Group):
                for marker_key in ("transformation", "representation"):
                    if marker_key not in attrs and marker_key in dt_node:
                        sub_node = dt_node[marker_key]
                        if isinstance(sub_node, zarr.Array) and sub_node.ndim == 0:
                            attrs[marker_key] = _decode_attr(sub_node[()])
    attrs["log1p_applies_to_selected"] = (
        (layer is None or layer == "X") and isinstance(uns_grp, zarr.Group) and ("log1p" in uns_grp)
    )
    return attrs


def _parquet_columns(pf: Any) -> list[str]:
    """Only an explicit first feature column is shared by the legacy readers."""
    names: list[str] = pf.schema_arrow.names
    error = (
        "KEY_MISMATCH: Parquet expression requires an explicit feature column "
        "and unique sample keys"
    )
    if len(names) < 2 or len(set(names)) != len(names) or not all(n.strip() for n in names):
        raise ValueError(error)
    first = pf.schema_arrow.field(0).type
    if not (pa.types.is_string(first) or pa.types.is_large_string(first)) and names[0] not in {
        "gene_id",
        "feature_id",
        "gene",
        "feature",
    }:
        raise ValueError(error)
    # pandas may materialize a physical index last, then silently drop it
    # when converting a selected batch. Never treat sample zero as a feature.
    for metadata in (pf.metadata.metadata, *(schema.metadata for schema in parquet_schemas(pf))):
        if not metadata or b"pandas" not in metadata:
            continue
        frame = parse(metadata[b"pandas"])
        indexes = frame.get("index_columns") if isinstance(frame, dict) else None
        if not isinstance(indexes, list) or any(
            not isinstance(index, dict) or index.get("kind") != "range" for index in indexes
        ):
            raise ValueError(error)
        columns = frame.get("columns")
        if (
            not isinstance(columns, list)
            or len(columns) != len(names)
            or [col.get("field_name") for col in columns if isinstance(col, dict)] != names
            or [col.get("name") for col in columns if isinstance(col, dict)] != names
        ):
            raise ValueError(error)
    return names


class ChunkedExpressionStore:
    """Bounded streaming reader for H5AD, Zarr v3/v2, Parquet, CSV/TSV, and 10x MTX."""

    def __init__(self, path: Path, *, layer: str | None = None) -> None:
        self.path = Path(path)
        self.format = detect_expression_format(self.path)
        self.layer = layer
        self.obs_names: list[str] = []
        self.var_names: list[str] = []
        self.obs_frame: pd.DataFrame = pd.DataFrame()
        self.var_frame: pd.DataFrame = pd.DataFrame()
        self.matrix_attrs: dict[str, Any] = {}
        self._samples_are_columns = False
        self._load_metadata()

    @property
    def n_obs(self) -> int:
        return len(self.obs_names)

    @property
    def n_vars(self) -> int:
        return len(self.var_names)

    def available_layers(self) -> list[str]:
        if self.format == "h5ad":
            return list_h5ad_layers(self.path)
        if self.format == "zarr":
            grp = zarr.open_group(str(self.path), mode="r")
            if "layers" in grp and isinstance(grp["layers"], zarr.Group):
                return sorted(str(k) for k in grp["layers"].keys())
        return []

    def content_sha256(self) -> str:
        """Compute deterministic content digest for file or directory store."""
        if self.path.is_file():
            return sha256_file(self.path)
        files = sorted(p for p in self.path.rglob("*") if p.is_file())
        from hashlib import sha256

        h = sha256()
        for f in files:
            h.update(str(f.relative_to(self.path)).encode("utf-8"))
            h.update(b"\0")
            h.update(sha256_file(f).encode("ascii"))
        return h.hexdigest()

    def _load_metadata(self) -> None:
        if self.format == "h5ad":
            with h5py.File(self.path, "r") as handle:
                obs_group = _axis_member(handle, "obs")
                var_group = _axis_member(handle, "var")
                if not isinstance(obs_group, h5py.Group) or not isinstance(var_group, h5py.Group):
                    raise ValueError("H5AD obs and var must be groups")
                node = _open_h5_matrix_node(handle, self.layer)
                shape = _h5_shape(node)
                n_obs, n_vars = int(shape[0]), int(shape[1])
                self.obs_frame = _read_h5_dataframe(obs_group, n_obs)
                self.var_frame = _read_h5_dataframe(var_group, n_vars)
                self.obs_names = [str(x) for x in self.obs_frame.index.tolist()]
                self.var_names = [str(x) for x in self.var_frame.index.tolist()]
                self.matrix_attrs = _h5_matrix_attrs(handle, self.layer)
                return
        if self.format == "zarr":
            _local_zarr_tree(self.path)
            _axis_key(self.layer or "X")
            grp = zarr.open_group(str(self.path), mode="r")
            # A stale consolidated catalog must not hide a direct design column.
            direct = zarr.open_group(str(self.path), mode="r", use_consolidated=False)
            obs_names, obs_df = _read_zarr_axis(direct, "obs")
            if grp.metadata.consolidated_metadata is not None:
                _, indexed = _read_zarr_axis(grp, "obs")
                same_columns = set(indexed) == set(obs_df)
                if not same_columns or not indexed[obs_df.columns].equals(obs_df):
                    raise ValueError("Conflicting Zarr observation axis metadata")
            var_names, var_df = _read_zarr_axis(grp, "var")
            self.obs_names = obs_names
            self.var_names = var_names
            self.obs_frame = obs_df
            self.var_frame = var_df
            self.matrix_attrs = _zarr_matrix_attrs(grp, self.layer)
            return
        if self.format in ("csv", "tsv", "parquet"):
            self._samples_are_columns = True
            if self.format == "parquet":
                pf = pq.ParquetFile(self.path)
                cols = _parquet_columns(pf)
                feature_col = str(cols[0])
                col0_tbl = pf.read(columns=[feature_col])
                self.var_names = [str(v) for v in col0_tbl.column(0).to_pylist()]
                self.obs_names = [str(c) for c in cols[1:]]
            else:
                sep = "\t" if self.format == "tsv" else ","
                header_df = pd.read_csv(self.path, sep=sep, nrows=0)
                if header_df.shape[1] < 2:
                    raise ValueError(
                        "Expression matrix table requires feature column and >=1 sample"
                    )
                feature_col = str(header_df.columns[0])
                col0_df = pd.read_csv(self.path, sep=sep, usecols=[0])
                self.var_names = [str(v) for v in col0_df.iloc[:, 0].tolist()]
                self.obs_names = [str(c) for c in header_df.columns[1:]]
            self.var_frame = pd.DataFrame(index=pd.Index(self.var_names, name=feature_col))
            self.obs_frame = pd.DataFrame(index=pd.Index(self.obs_names, name="sample_id"))
            return
        # 10x MTX directory or standalone .mtx(.gz) file
        mtx_file, barcodes, features = _resolve_mtx_files(self.path)
        self.obs_names = barcodes
        self.var_names = features
        self.obs_frame = pd.DataFrame(index=pd.Index(barcodes, name="barcode"))
        self.var_frame = pd.DataFrame(index=pd.Index(features, name="feature_id"))
        self.matrix_attrs = {"mtx_file": mtx_file.name}

    def iter_csr_blocks(self, *, block_rows: int = _BLOCK_ROWS) -> Iterator[sparse.csr_matrix]:
        """Yield observation-by-feature sparse CSR chunks bounded in memory."""
        if self.format == "h5ad":
            yield from _iter_h5ad_csr(self.path, self.layer, self.n_obs, self.n_vars, block_rows)
            return
        if self.format == "zarr":
            yield from _iter_zarr_csr(self.path, self.layer, self.n_obs, self.n_vars, block_rows)
            return
        if self.format == "mtx":
            yield from _iter_mtx_csr(self.path, self.n_obs, self.n_vars, block_rows)
            return
        # Stream tabular gene-by-sample in bounded column slices (block_rows samples per chunk).
        if self.format == "parquet":
            pf = pq.ParquetFile(self.path)
            sample_cols = _parquet_columns(pf)[1:]
            if sample_cols != self.obs_names:
                raise ValueError("Parquet sample keys changed")
            for start in range(0, len(sample_cols), block_rows):
                chunk_cols = sample_cols[start : start + block_rows]
                frame = pf.read(columns=chunk_cols).to_pandas()
                if list(frame.columns) != chunk_cols:
                    raise ValueError("Parquet sample projection mismatch")
                vals = frame.to_numpy(dtype=np.float64).T
                yield sparse.csr_matrix(vals)
            return
        sep = "\t" if self.format == "tsv" else ","
        for start in range(0, self.n_obs, block_rows):
            end = min(self.n_obs, start + block_rows)
            col_indices = list(range(1 + start, 1 + end))
            chunk_df = pd.read_csv(self.path, sep=sep, usecols=col_indices)
            vals = chunk_df.to_numpy(dtype=np.float64, copy=False).T
            yield sparse.csr_matrix(vals)


def _h5_shape(node: h5py.Dataset | h5py.Group) -> tuple[int, int]:
    if isinstance(node, h5py.Dataset):
        if len(node.shape) != 2:
            raise ValueError("Dense H5AD matrix must be 2D")
        return (int(node.shape[0]), int(node.shape[1]))
    raw_shape = node.attrs.get("shape")
    if raw_shape is None or len(raw_shape) != 2:
        raise ValueError("Sparse H5AD group missing 2D shape attribute")
    return (int(raw_shape[0]), int(raw_shape[1]))


def _iter_h5ad_csr(
    path: Path, layer: str | None, n_obs: int, n_vars: int, block_rows: int
) -> Iterator[sparse.csr_matrix]:
    with h5py.File(path, "r") as handle:
        node = _open_h5_matrix_node(handle, layer)
        if isinstance(node, h5py.Dataset):
            for start in range(0, n_obs, block_rows):
                end = min(n_obs, start + block_rows)
                yield sparse.csr_matrix(np.asarray(node[start:end, :]))
            return
        enc_raw = node.attrs.get("encoding-type", "csr_matrix")
        enc = enc_raw.decode("utf-8") if isinstance(enc_raw, bytes) else str(enc_raw)
        indptr = node["indptr"]
        indices = node["indices"]
        data = node["data"]
        if "csr" in enc:
            for start in range(0, n_obs, block_rows):
                end = min(n_obs, start + block_rows)
                ptr = np.asarray(indptr[start : end + 1], dtype=np.int64)
                p0, p1 = int(ptr[0]), int(ptr[-1])
                cols = np.asarray(indices[p0:p1], dtype=np.int32)
                vals = np.asarray(data[p0:p1])
                yield sparse.csr_matrix((vals, cols, ptr - p0), shape=(end - start, n_vars))
        else:
            # CSC matrix: stream row slabs bounded in RAM without holding all slabs together.
            col_chunk = max(256, min(block_rows, 4096))
            for r0 in range(0, n_obs, block_rows):
                r1 = min(n_obs, r0 + block_rows)
                slab_rows: list[np.ndarray] = []
                slab_cols: list[np.ndarray] = []
                slab_vals: list[np.ndarray] = []
                for c0 in range(0, n_vars, col_chunk):
                    c1 = min(n_vars, c0 + col_chunk)
                    cptr = np.asarray(indptr[c0 : c1 + 1], dtype=np.int64)
                    p0, p1 = int(cptr[0]), int(cptr[-1])
                    if p1 <= p0:
                        continue
                    cidx = np.asarray(indices[p0:p1], dtype=np.int32)
                    mask = (cidx >= r0) & (cidx < r1)
                    if not np.any(mask):
                        continue
                    counts = np.diff(cptr).astype(np.int64, copy=False)
                    col_ids = np.repeat(np.arange(c0, c1, dtype=np.int32), counts)
                    cdat = np.asarray(data[p0:p1])
                    slab_rows.append(cidx[mask] - r0)
                    slab_cols.append(col_ids[mask])
                    slab_vals.append(cdat[mask])
                if slab_vals:
                    yield sparse.coo_matrix(
                        (
                            np.concatenate(slab_vals),
                            (np.concatenate(slab_rows), np.concatenate(slab_cols)),
                        ),
                        shape=(r1 - r0, n_vars),
                    ).tocsr()
                else:
                    yield sparse.csr_matrix((r1 - r0, n_vars), dtype=float)


def _iter_zarr_csr(
    path: Path, layer: str | None, n_obs: int, n_vars: int, block_rows: int
) -> Iterator[sparse.csr_matrix]:
    grp = zarr.open_group(str(path), mode="r")
    if layer is None or layer == "X":
        node = grp["X"]
    else:
        layers_grp = grp["layers"]
        if not isinstance(layers_grp, zarr.Group):
            raise ValueError("Zarr 'layers' must be a group")
        node = layers_grp[layer]
    if isinstance(node, zarr.Array):
        for start in range(0, n_obs, block_rows):
            end = min(n_obs, start + block_rows)
            yield sparse.csr_matrix(np.asarray(node[start:end, :]))
        return
    if not isinstance(node, zarr.Group):
        raise ValueError("Invalid Zarr matrix node")
    enc = str(node.attrs.get("encoding-type", "csr_matrix"))
    indptr = node["indptr"]
    indices = node["indices"]
    data = node["data"]
    if (
        not isinstance(indptr, zarr.Array)
        or not isinstance(indices, zarr.Array)
        or not isinstance(data, zarr.Array)
    ):
        raise ValueError("Sparse Zarr matrix requires Array indptr/indices/data")
    if "csr" in enc:
        for start in range(0, n_obs, block_rows):
            end = min(n_obs, start + block_rows)
            ptr = np.asarray(indptr[start : end + 1], dtype=np.int64)
            p0, p1 = int(ptr[0]), int(ptr[-1])
            cols = np.asarray(indices[p0:p1], dtype=np.int32)
            vals = np.asarray(data[p0:p1])
            yield sparse.csr_matrix((vals, cols, ptr - p0), shape=(end - start, n_vars))
    else:
        col_chunk = max(256, min(block_rows, 4096))
        for r0 in range(0, n_obs, block_rows):
            r1 = min(n_obs, r0 + block_rows)
            slab_rows: list[np.ndarray] = []
            slab_cols: list[np.ndarray] = []
            slab_vals: list[np.ndarray] = []
            for c0 in range(0, n_vars, col_chunk):
                c1 = min(n_vars, c0 + col_chunk)
                cptr = np.asarray(indptr[c0 : c1 + 1], dtype=np.int64)
                p0, p1 = int(cptr[0]), int(cptr[-1])
                if p1 <= p0:
                    continue
                cidx = np.asarray(indices[p0:p1], dtype=np.int32)
                mask = (cidx >= r0) & (cidx < r1)
                if not np.any(mask):
                    continue
                counts = np.diff(cptr).astype(np.int64, copy=False)
                col_ids = np.repeat(np.arange(c0, c1, dtype=np.int32), counts)
                cdat = np.asarray(data[p0:p1])
                slab_rows.append(cidx[mask] - r0)
                slab_cols.append(col_ids[mask])
                slab_vals.append(cdat[mask])
            if slab_vals:
                yield sparse.coo_matrix(
                    (
                        np.concatenate(slab_vals),
                        (np.concatenate(slab_rows), np.concatenate(slab_cols)),
                    ),
                    shape=(r1 - r0, n_vars),
                ).tocsr()
            else:
                yield sparse.csr_matrix((r1 - r0, n_vars), dtype=float)


def _read_mtx_header_dims(mtx_path: Path) -> tuple[int, int]:
    opener = gzip.open if mtx_path.name.endswith(".gz") else open
    with opener(mtx_path, "rt", encoding="utf-8") as handle:
        header = handle.readline()
        if not header.startswith("%%MatrixMarket"):
            raise ValueError("Invalid MatrixMarket header")
        for line in handle:
            stripped = line.strip()
            if not stripped or stripped.startswith("%"):
                continue
            parts = stripped.split()
            if len(parts) >= 2:
                return int(parts[0]), int(parts[1])
    raise ValueError("Malformed MatrixMarket coordinate dimensions")


def _resolve_mtx_files(target: Path) -> tuple[Path, list[str], list[str]]:
    if target.is_file():
        n_rows, n_cols = _read_mtx_header_dims(target)
        parent = target.parent
        barcodes_cand = next(
            (parent / n for n in ("barcodes.tsv.gz", "barcodes.tsv") if (parent / n).exists()),
            None,
        )
        features_cand = next(
            (
                parent / n
                for n in ("features.tsv.gz", "features.tsv", "genes.tsv.gz", "genes.tsv")
                if (parent / n).exists()
            ),
            None,
        )
        if barcodes_cand is not None and features_cand is not None:
            barcodes = _read_10x_tsv_col(barcodes_cand, 0)
            features = _read_10x_tsv_col(features_cand, 0)
            if len(features) != n_rows or len(barcodes) != n_cols:
                raise ValueError(
                    "MTX header dimensions do not match features/barcodes lengths: "
                    f"({n_rows}, {n_cols}) != ({len(features)}, {len(barcodes)})"
                )
            return target, barcodes, features
        return (
            target,
            [f"obs_{i}" for i in range(n_cols)],
            [f"var_{j}" for j in range(n_rows)],
        )
    mtx = target / "matrix.mtx.gz" if (target / "matrix.mtx.gz").exists() else target / "matrix.mtx"
    if not mtx.exists():
        raise FileNotFoundError(f"Missing matrix.mtx(.gz) in {target}")
    barcodes_path = (
        target / "barcodes.tsv.gz"
        if (target / "barcodes.tsv.gz").exists()
        else target / "barcodes.tsv"
    )
    features_path = next(
        (
            target / name
            for name in ("features.tsv.gz", "features.tsv", "genes.tsv.gz", "genes.tsv")
            if (target / name).exists()
        ),
        None,
    )
    if not barcodes_path.exists() or features_path is None:
        raise FileNotFoundError(f"Missing 10x barcodes/features TSV in {target}")
    n_rows, n_cols = _read_mtx_header_dims(mtx)
    barcodes = _read_10x_tsv_col(barcodes_path, 0)
    features = _read_10x_tsv_col(features_path, 0)
    if len(features) != n_rows or len(barcodes) != n_cols:
        raise ValueError(
            "MTX header dimensions do not match features/barcodes lengths: "
            f"({n_rows}, {n_cols}) != ({len(features)}, {len(barcodes)})"
        )
    return mtx, barcodes, features


def _read_10x_tsv_col(path: Path, col: int) -> list[str]:
    opener = gzip.open if path.name.endswith(".gz") else open
    out: list[str] = []
    with opener(path, "rt", encoding="utf-8") as handle:
        reader = csv.reader(handle, delimiter="\t")
        for row in reader:
            if row:
                out.append(row[col])
    return out


def _iter_mtx_csr(
    directory: Path, n_obs: int, n_vars: int, block_rows: int
) -> Iterator[sparse.csr_matrix]:
    mtx, _, _ = _resolve_mtx_files(directory)
    opener = gzip.open if mtx.name.endswith(".gz") else open
    for r0 in range(0, n_obs, block_rows):
        r1 = min(n_obs, r0 + block_rows)
        rows: list[int] = []
        cols: list[int] = []
        vals: list[float] = []
        with opener(mtx, "rt", encoding="utf-8") as handle:
            header = handle.readline()
            if not header.startswith("%%MatrixMarket"):
                raise ValueError("Invalid MatrixMarket header")
            dims_seen = False
            for line in handle:
                stripped = line.strip()
                if not stripped or stripped.startswith("%"):
                    continue
                if not dims_seen:
                    dims_seen = True
                    continue
                parts = stripped.split()
                if len(parts) < 3:
                    raise ValueError("Malformed MatrixMarket coordinate entry")
                # MatrixMarket 10x MTX is gene (row, 1-based) x barcode (col, 1-based)
                g_idx = int(parts[0]) - 1
                b_idx = int(parts[1]) - 1
                if not (0 <= g_idx < n_vars and 0 <= b_idx < n_obs):
                    raise ValueError(
                        f"MatrixMarket coordinate ({g_idx + 1}, {b_idx + 1}) out of bounds "
                        f"for ({n_vars}, {n_obs})"
                    )
                if r0 <= b_idx < r1:
                    rows.append(b_idx - r0)
                    cols.append(g_idx)
                    vals.append(float(parts[2]))
        yield sparse.coo_matrix((vals, (rows, cols)), shape=(r1 - r0, n_vars)).tocsr()
