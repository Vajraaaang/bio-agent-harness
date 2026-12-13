"""Bounded major-axis reads. Validate raw sparse coordinates before any reduction."""

from collections.abc import Iterator
from dataclasses import dataclass
from math import prod
from typing import Any, BinaryIO
from zipfile import ZIP_STORED, ZipFile

import h5py
import numpy as np
import pyarrow.parquet as pq

from devharness.custody.v3.codec import parse, require

from .model import Matrix

LIMIT = 65536
SCALE_KEYS = {"representation", "transformation", "scale", "declared_scale"}
type Array = np.ndarray[Any, Any]


@dataclass(frozen=True)
class Block:
    start: int
    stop: int
    values: Array
    pointers: Array | None = None
    indices: Array | None = None
    transposed: bool = False
    transformed: bool = False
    aliased: bool = False


def numeric(dtype: np.dtype[Any]) -> None:
    require(dtype.kind in "iuf" and dtype.itemsize <= 8, "INVALID_SCHEMA")


def sparse(
    data: Any,
    indices: Any,
    pointers: Any,
    shape: tuple[int, int],
    column: bool,
    transformed: bool,
    start: int,
    stop: int,
    *,
    aliased: bool = False,
) -> Iterator[Block]:
    major, minor = shape[::-1] if column else shape
    require(
        data.ndim == indices.ndim == pointers.ndim == 1
        and data.shape == indices.shape
        and pointers.shape == (major + 1,)
        and indices.dtype.kind in "iu"
        and pointers.dtype.kind in "iu"
    )
    numeric(data.dtype)
    total = data.shape[0]
    require(int(pointers[0]) == 0 and int(pointers[major]) == total, "KEY_MISMATCH")
    while start < stop:
        ptr = np.asarray(pointers[start : min(start + 4096, stop) + 1])
        require(
            np.all(ptr[1:] >= ptr[:-1]) and 0 <= int(ptr[0]) <= int(ptr[-1]) <= total,
            "KEY_MISMATCH",
        )
        lo = int(ptr[0])
        count = int(np.searchsorted(ptr, lo + LIMIT, side="right")) - 1
        require(count > 0, "RESOURCE_LIMIT")
        hi = int(ptr[count])
        offsets = ptr[: count + 1].astype(np.int64) - lo
        keys = np.asarray(indices[lo:hi])
        require(np.all(keys >= 0) and np.all(keys < minor), "KEY_MISMATCH")
        # Canonical compressed storage requires strictly increasing minor keys per major.
        bad = np.flatnonzero(keys[1:] <= keys[:-1]) + 1
        require(not len(bad) or np.isin(bad, offsets).all(), "KEY_MISMATCH")
        yield Block(
            start,
            start + count,
            np.asarray(data[lo:hi]),
            offsets,
            keys,
            column,
            transformed,
            aliased,
        )
        start += count


def backed(group: Any, key: str, *, text: bool = False) -> Any:
    require(
        isinstance(group, h5py.Group)
        and key not in ("", ".", "..")
        and "/" not in key
        and "\x00" not in key,
        "INPUT_MISMATCH",
    )
    require(isinstance(group.get(key, getlink=True), h5py.HardLink), "INPUT_MISMATCH")
    item = group[key]
    if isinstance(item, h5py.Dataset):
        require(
            not item.is_virtual
            and not item.external
            and item.compression in (None, "gzip", "lzf")
            and item.scaleoffset is None,
            "INPUT_MISMATCH",
        )
        if text:
            require(h5py.check_string_dtype(item.dtype) is not None, "KEY_MISMATCH")
        else:
            numeric(item.dtype)
        props = item.id.get_create_plist()
        require(
            all(props.get_filter(i)[0] in {1, 2, 3, 32000} for i in range(props.get_nfilters())),
            "INPUT_MISMATCH",
        )
        if item.chunks:
            require(prod(item.chunks) <= LIMIT * 16, "RESOURCE_LIMIT")
            expected = prod((n + c - 1) // c for n, c in zip(item.shape, item.chunks, strict=True))
            require(item.id.get_num_chunks() == expected, "INPUT_MISMATCH")
        elif text and item.dtype.hasobject:
            require(item.id.get_space_status() == h5py.h5d.SPACE_STATUS_ALLOCATED, "INPUT_MISMATCH")
        else:
            require(item.id.get_storage_size() == item.size * item.dtype.itemsize, "INPUT_MISMATCH")
    return item


def metadata_text(value: object) -> str:
    if isinstance(value, bytes):
        value = value.decode("utf-8", errors="replace")
    return value.strip().casefold() if isinstance(value, str) else ""


def transformed_metadata(attrs: Any) -> bool:
    """A conflicting declaration at any applicable scope vetoes raw scale."""
    if attrs is None:
        return False
    for key in attrs:
        label = metadata_text(key)
        if label == "log1p":
            return True
        if label in SCALE_KEYS:
            if metadata_text(attrs[key]) not in {"raw", "counts", "raw_integer_counts"}:
                return True
    return False


def window(n: int, start: int, end: int | None) -> int:
    stop = n if end is None else end
    require(type(start) is int and type(stop) is int and 0 <= start < stop <= n, "KEY_MISMATCH")
    return stop


def embedded(root: Any, name: str, keys: tuple[str, ...]) -> None:
    if name not in root:
        return
    group = backed(root, name)
    index = group.attrs.get("_index", "_index")
    require(isinstance(index, str), "KEY_MISMATCH")
    column = backed(group, index, text=True)
    require(isinstance(column, h5py.Dataset) and column.shape == (len(keys),), "KEY_MISMATCH")
    for lo in range(0, len(keys), 1024):
        require(tuple(column.asstr()[lo : lo + 1024]) == keys[lo : lo + 1024], "KEY_MISMATCH")


def shared(item: Any) -> bool:
    """A layer name identifies storage only along a single hard-link path."""
    return bool(h5py.h5o.get_info(item.id).rc != 1)


def hdf(
    file: BinaryIO, spec: Matrix, shape: tuple[int, int], start: int, end: int | None
) -> Iterator[Block]:
    with h5py.File(file, "r", rdcc_nbytes=2**20) as root:
        aliased = False
        taint = transformed_metadata(root.attrs)
        if end is None:
            embedded(root, "obs", spec.observations)
            embedded(root, "var", spec.features)
        if spec.layer == "X":
            if "uns" in root:
                uns = backed(root, "uns")
                require(isinstance(uns, h5py.Group))
                taint |= transformed_metadata(uns.attrs) or any(
                    key in uns for key in (*SCALE_KEYS, "log1p")
                )
            item = backed(root, "X")
        else:
            layers = backed(root, "layers")
            aliased = shared(layers)
            taint |= transformed_metadata(layers.attrs)
            item = backed(layers, spec.layer)
        aliased |= shared(item)
        taint |= transformed_metadata(item.attrs)
        if isinstance(item, h5py.Dataset):
            require(item.shape == shape and shape[1] <= LIMIT, "KEY_MISMATCH")
            stop = window(shape[0], start, end)
            for lo in range(start, stop, LIMIT // shape[1]):
                hi = min(stop, lo + LIMIT // shape[1])
                yield Block(lo, hi, item[lo:hi, :], transformed=taint, aliased=aliased)
            return
        enc = item.attrs.get("encoding-type")
        require(enc in ("csr_matrix", "csc_matrix") and tuple(item.attrs.get("shape", ())) == shape)
        col = enc == "csc_matrix"
        arrays = [backed(item, k) for k in ("data", "indices", "indptr")]
        require(all(isinstance(a, h5py.Dataset) for a in arrays))
        taint |= any(transformed_metadata(a.attrs) for a in arrays)
        yield from sparse(
            arrays[0],
            arrays[1],
            arrays[2],
            shape,
            col,
            taint,
            start,
            window(shape[int(col)], start, end),
            aliased=aliased or shared(arrays[0]),
        )


class Vector:
    """Zarr v2 uncompressed, fully populated 1-D chunks. No codec dispatch."""

    ndim = 1

    def __init__(self, z: ZipFile, path: str):
        self.z = z
        self.path = path + "/"
        meta = parse(z.read(self.path + ".zarray"))
        require(
            meta["zarr_format"] == 2
            and meta["compressor"] is None
            and meta["filters"] is None
            and meta["order"] == "C"
            and meta.get("dimension_separator", ".") == "."
        )
        (n,) = meta["shape"]
        (chunk,) = meta["chunks"]
        require(type(n) is int and n >= 0 and type(chunk) is int and 0 < chunk <= LIMIT)
        self.shape = (n,)
        self.chunk = chunk
        require(meta["dtype"] in {f"<{k}{s}" for k in "iuf" for s in (2, 4, 8)} | {"|u1", "|i1"})
        self.dtype = np.dtype(meta["dtype"])

    def __getitem__(self, key: int | slice) -> Any:
        if isinstance(key, int):
            return self[key : key + 1][0]
        lo, hi = key.start, key.stop
        result = np.empty(hi - lo, dtype=self.dtype)
        while lo < hi:
            number, offset = divmod(lo, self.chunk)
            data = self.z.read(self.path + str(number))
            require(len(data) == self.chunk * self.dtype.itemsize, "INPUT_MISMATCH")
            count = min(hi - lo, self.chunk - offset)
            result[lo - key.start : lo - key.start + count] = np.frombuffer(
                data, dtype=self.dtype, count=count, offset=offset * self.dtype.itemsize
            )
            lo += count
        return result


def zarr_taint(z: ZipFile, names: set[str], path: str) -> bool:
    # Direct and consolidated metadata can disagree. Neither can clear the other.
    scopes = ["", "uns/" if path == "X/" else "layers/", path]
    scopes.extend(path + k + "/" for k in ("data", "indices", "indptr"))
    consolidated: dict[str, Any] = {}
    if ".zmetadata" in names:
        index = parse(z.read(".zmetadata"))
        require(index["zarr_consolidated_format"] == 1 and isinstance(index["metadata"], dict))
        consolidated = index["metadata"]
    markers = tuple(f"uns/{key}/" for key in (*SCALE_KEYS, "log1p"))
    if path == "X/" and any(k.startswith(markers) for k in (*names, *consolidated)):
        return True
    for scope in scopes:
        for suffix in (".zattrs", ".zarray", ".zgroup"):
            key = scope + suffix
            if key in names and transformed_metadata(parse(z.read(key))):
                return True
            if key in consolidated and transformed_metadata(consolidated[key]):
                return True
    return False


def zipped(
    file: BinaryIO, spec: Matrix, shape: tuple[int, int], start: int, end: int | None
) -> Iterator[Block]:
    with ZipFile(file) as z:
        names = set(z.namelist())
        require(not any(n.startswith(("obs/", "var/")) for n in names), "UNKNOWN_VERSION")
        require(
            len(names) == len(z.filelist)
            and len(names) <= 65536
            and all(i.compress_type == ZIP_STORED and i.file_size <= LIMIT * 8 for i in z.filelist)
        )
        path = "X/" if spec.layer == "X" else "layers/" + spec.layer + "/"
        taint = zarr_taint(z, names, path)
        attrs = parse(z.read(path + ".zattrs"))
        enc = attrs["encoding-type"]
        require(enc in ("csr_matrix", "csc_matrix") and tuple(attrs["shape"]) == shape)
        col = enc == "csc_matrix"
        arrays = [Vector(z, path + k) for k in ("data", "indices", "indptr")]
        yield from sparse(
            arrays[0],
            arrays[1],
            arrays[2],
            shape,
            col,
            taint,
            start,
            window(shape[int(col)], start, end),
        )


def parquet_taint(pf: Any) -> bool:
    schema = pf.schema_arrow
    if transformed_metadata(pf.metadata.metadata) or transformed_metadata(schema.metadata):
        return True
    return any(transformed_metadata(field.metadata) for field in schema)


def table(
    file: BinaryIO, spec: Matrix, shape: tuple[int, int], start: int, stop: int
) -> Iterator[Block]:
    rows, width = shape
    require(width <= LIMIT, "RESOURCE_LIMIT")
    step = LIMIT // width
    if spec.format == "parquet":
        pf = pq.ParquetFile(file, thrift_string_size_limit=2**20, thrift_container_size_limit=LIMIT)
        require(
            pf.metadata.num_rows == rows
            and tuple(pf.schema_arrow.names) == spec.features
            and pf.metadata.num_columns == width,
            "KEY_MISMATCH",
        )
        taint = parquet_taint(pf)
        offset = 0
        for j in range(pf.num_row_groups):
            rg = pf.metadata.row_group(j)
            if offset >= stop:
                break
            if offset + rg.num_rows <= start:
                offset += rg.num_rows
                continue
            require(rg.total_byte_size <= 8 * 2**20, "RESOURCE_LIMIT")
            conflict = taint or any(
                transformed_metadata(rg.column(i).metadata) for i in range(width)
            )
            for batch in pf.iter_batches(
                step, row_groups=[j], columns=list(spec.features), use_threads=False
            ):
                require(all(not c.null_count for c in batch.columns))
                arr = [c.to_numpy() for c in batch.columns]
                numeric(arr[0].dtype)
                require(all(a.dtype == arr[0].dtype for a in arr))
                lo, hi = max(start, offset), min(stop, offset + batch.num_rows)
                if hi > lo:
                    yield Block(
                        lo,
                        hi,
                        np.column_stack(arr)[lo - offset : hi - offset],
                        transformed=conflict,
                    )
                offset += batch.num_rows
                if offset >= stop:
                    return
        require(offset >= stop)
        return
    require(spec.size == 8 + rows * width * 8 and file.read(8) == rows.to_bytes(8, "little"))
    file.seek(8 + start * width * 8)
    for lo in range(start, stop, step):
        hi = min(stop, lo + step)
        raw = file.read((hi - lo) * width * 8)
        require(len(raw) == (hi - lo) * width * 8, "INPUT_MISMATCH")
        yield Block(
            lo, hi, np.frombuffer(raw, "<u8" if spec.format == "u64" else "<f8").reshape(-1, width)
        )


def blocks(file: BinaryIO, spec: Matrix, start: int = 0, end: int | None = None) -> Iterator[Block]:
    shape = (len(spec.observations), len(spec.features))
    require(
        min(shape) > 0
        and spec.layer not in {"", ".", ".."}
        and "/" not in spec.layer
        and "\x00" not in spec.layer,
        "KEY_MISMATCH",
    )
    file.seek(0)
    if spec.format == "h5ad":
        yield from hdf(file, spec, shape, start, end)
    elif spec.format == "zarr2-zip":
        yield from zipped(file, spec, shape, start, end)
    else:
        require(spec.layer == "X", "INPUT_MISMATCH")
        yield from table(file, spec, shape, start, window(shape[0], start, end))
