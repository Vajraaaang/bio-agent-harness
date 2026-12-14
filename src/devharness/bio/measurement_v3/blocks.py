"""Bounded major-axis reads. Validate raw sparse coordinates before any reduction."""

from collections.abc import Iterator
from dataclasses import dataclass
from math import prod
from typing import Any, BinaryIO
from zipfile import ZIP_STORED, ZipFile

import h5py
import numpy as np
import pyarrow.parquet as pq

from devharness.custody.v3.codec import Refusal, parse, require

from .errors import decoding
from .logical import UNS_MARKERS, ZARR_TYPES, Declarations, label, numeric
from .model import Matrix

LIMIT = 65536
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

    def require_counts(self) -> None:
        """Validate before filtering zeroes or converting individual scalars."""
        numeric(self.values.dtype, integer=True)
        require(
            not self.transformed and not self.aliased and np.all(self.values >= 0), "COUNT_ANCESTRY"
        )
        for component in (self.indices, self.pointers):
            if component is not None:
                numeric(component.dtype, integer=True)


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
    )
    numeric(data.dtype)
    numeric(indices.dtype, integer=True)
    numeric(pointers.dtype, integer=True)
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
            # ENUM and BITFIELD can present as unsigned integers in h5py.
            source = item.id.get_type()
            require(source.get_class() in (h5py.h5t.INTEGER, h5py.h5t.FLOAT))
            numeric(item.dtype)
            require(source == h5py.h5t.py_create(item.dtype))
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


def hdf_taint(
    declarations: Declarations,
    root: Any,
    container: Any,
    item: Any,
    encoding: str,
    dtype: np.dtype[Any],
) -> bool:
    taint = declarations.metadata(root.attrs, dtype, "anndata")
    if container is not root:
        taint |= declarations.metadata(container.attrs, dtype, "dict")
    elif "uns" in root:
        uns = backed(root, "uns")
        require(isinstance(uns, h5py.Group))
        taint |= declarations.metadata(uns.attrs, dtype, "dict")
        taint |= any(label(key) in UNS_MARKERS for key in uns)
    return taint | declarations.metadata(item.attrs, dtype, encoding)


def hdf(
    file: BinaryIO,
    spec: Matrix,
    shape: tuple[int, int],
    declarations: Declarations,
    start: int,
    end: int | None,
) -> Iterator[Block]:
    with h5py.File(file, "r", rdcc_nbytes=2**20) as root:
        if end is None:
            embedded(root, "obs", spec.observations)
            embedded(root, "var", spec.features)
        container = root if spec.layer == "X" else backed(root, "layers")
        item = backed(container, spec.layer)
        aliased = shared(item) or (container is not root and shared(container))
        if isinstance(item, h5py.Dataset):
            taint = hdf_taint(declarations, root, container, item, "array", item.dtype)
            require(item.shape == shape and shape[1] <= LIMIT, "KEY_MISMATCH")
            stop = window(shape[0], start, end)
            for lo in range(start, stop, LIMIT // shape[1]):
                hi = min(stop, lo + LIMIT // shape[1])
                yield Block(lo, hi, item[lo:hi, :], transformed=taint, aliased=aliased)
            return
        require(isinstance(item, h5py.Group))
        enc = item.attrs.get("encoding-type")
        require(isinstance(enc, str) and enc in ("csr_matrix", "csc_matrix"))
        require(
            "shape" in item.attrs
            and item.attrs.get_id("shape").get_type().get_class() == h5py.h5t.INTEGER
        )
        require(item.attrs.get_id("shape").shape == (2,) and tuple(item.attrs["shape"]) == shape)
        col = enc == "csc_matrix"
        arrays = [backed(item, k) for k in ("data", "indices", "indptr")]
        require(all(isinstance(a, h5py.Dataset) for a in arrays))
        taint = hdf_taint(declarations, root, container, item, enc, arrays[0].dtype)
        for array in arrays:
            taint |= declarations.metadata(array.attrs, array.dtype, "array")
        yield from sparse(
            arrays[0],
            arrays[1],
            arrays[2],
            shape,
            col,
            taint,
            start,
            window(shape[int(col)], start, end),
            aliased=aliased or any(shared(array) for array in arrays),
        )


def member(z: ZipFile, name: str) -> bytes:
    try:
        return z.read(name)
    except KeyError as exc:
        raise Refusal("INPUT_MISMATCH") from exc


class Vector:
    """Zarr v2 uncompressed, fully populated 1-D chunks. No codec dispatch."""

    ndim = 1

    def __init__(self, z: ZipFile, path: str):
        self.z = z
        self.path = path + "/"
        meta = parse(member(z, self.path + ".zarray"))
        require(
            isinstance(meta, dict)
            and meta.get("zarr_format") == 2
            and {"compressor", "filters", "order", "shape", "chunks", "dtype"} <= meta.keys()
            and isinstance(meta["shape"], list)
            and len(meta["shape"]) == 1
            and isinstance(meta["chunks"], list)
            and len(meta["chunks"]) == 1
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
        require(isinstance(meta["dtype"], str) and meta["dtype"] in ZARR_TYPES)
        self.dtype = np.dtype(meta["dtype"])

    def __getitem__(self, key: int | slice) -> Any:
        if isinstance(key, int):
            return self[key : key + 1][0]
        lo, hi = key.start, key.stop
        result = np.empty(hi - lo, dtype=self.dtype)
        while lo < hi:
            number, offset = divmod(lo, self.chunk)
            data = member(self.z, self.path + str(number))
            require(len(data) == self.chunk * self.dtype.itemsize, "INPUT_MISMATCH")
            count = min(hi - lo, self.chunk - offset)
            result[lo - key.start : lo - key.start + count] = np.frombuffer(
                data, dtype=self.dtype, count=count, offset=offset * self.dtype.itemsize
            )
            lo += count
        return result


def zarr_taint(
    z: ZipFile,
    names: set[str],
    path: str,
    enc: str,
    declarations: Declarations,
    arrays: list[Vector],
) -> bool:
    dtype = arrays[0].dtype
    scopes = {
        "": ("anndata", dtype),
        "uns/" if path == "X/" else "layers/": ("dict", dtype),
        path: (enc, dtype),
    }
    scopes.update({v.path: ("array", v.dtype) for v in arrays})
    consolidated: dict[str, Any] = {}
    if ".zmetadata" in names:
        index = parse(z.read(".zmetadata"))
        require(
            isinstance(index, dict)
            and index.get("zarr_consolidated_format") == 1
            and isinstance(index.get("metadata"), dict)
        )
        consolidated = index["metadata"]
        require(not any(k.startswith(("obs/", "var/")) for k in consolidated), "UNKNOWN_VERSION")
    taint = path == "X/" and any(
        k.startswith("uns/") and label(k.split("/", 2)[1]) in UNS_MARKERS
        for k in (*names, *consolidated)
    )
    for scope, (encoding, actual) in scopes.items():
        taint |= zarr_scope(z, names, consolidated, scope, encoding, declarations, actual)
    return taint


def zarr_scope(
    z: ZipFile,
    names: set[str],
    consolidated: dict[str, Any],
    scope: str,
    encoding: str,
    declarations: Declarations,
    dtype: np.dtype[Any],
) -> bool:
    taint = False
    for suffix in (".zarray", ".zattrs", ".zgroup"):
        key = scope + suffix
        if key not in names and key not in consolidated:
            continue
        direct = parse(z.read(key)) if key in names else None
        if key in names:
            require(isinstance(direct, dict))
            taint |= declarations.metadata(direct, dtype, encoding)
        if key in consolidated:
            other = consolidated[key]
            require(isinstance(other, dict))
            taint |= declarations.metadata(other, dtype, encoding)
            if suffix == ".zarray":
                require(direct == other)
            if "shape" in other:
                require(direct is not None and direct.get("shape") == other["shape"])
                require(
                    isinstance(other["shape"], list) and all(type(n) is int for n in other["shape"])
                )
        if suffix != ".zattrs":
            require((suffix == ".zarray") == (encoding == "array"))
    return taint


def zipped(
    file: BinaryIO,
    spec: Matrix,
    shape: tuple[int, int],
    declarations: Declarations,
    start: int,
    end: int | None,
) -> Iterator[Block]:
    with ZipFile(file) as z:
        names = set(z.namelist())
        require(not any(n.startswith(("obs/", "var/")) for n in names), "UNKNOWN_VERSION")
        require(
            len(names) == len(z.filelist)
            and len(names) <= 65536
            and all(
                not i.flag_bits & 1 and i.compress_type == ZIP_STORED and i.file_size <= LIMIT * 8
                for i in z.filelist
            )
        )
        path = "X/" if spec.layer == "X" else "layers/" + spec.layer + "/"
        attrs = parse(member(z, path + ".zattrs"))
        require(isinstance(attrs, dict) and isinstance(attrs.get("shape"), list))
        enc = attrs.get("encoding-type")
        require(enc in ("csr_matrix", "csc_matrix") and tuple(attrs["shape"]) == shape)
        require(all(type(n) is int for n in attrs["shape"]))
        col = enc == "csc_matrix"
        arrays = [Vector(z, path + k) for k in ("data", "indices", "indptr")]
        taint = zarr_taint(z, names, path, enc, declarations, arrays)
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


def table(
    file: BinaryIO,
    spec: Matrix,
    shape: tuple[int, int],
    declarations: Declarations,
    start: int,
    stop: int,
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
        schema = pf.schema_arrow
        taint = declarations.parquet_taint(pf)
        offset = 0
        for j in range(pf.num_row_groups):
            rg = pf.metadata.row_group(j)
            if offset >= stop:
                break
            if offset + rg.num_rows <= start:
                offset += rg.num_rows
                continue
            require(rg.total_byte_size <= 8 * 2**20, "RESOURCE_LIMIT")
            conflict = taint
            for i in range(width):
                conflict |= declarations.arrow_metadata(
                    rg.column(i).metadata, schema, np.dtype(schema.field(i).type.to_pandas_dtype())
                )
            for batch in pf.iter_batches(
                step, row_groups=[j], columns=list(spec.features), use_threads=False
            ):
                require(batch.schema.equals(schema, check_metadata=False))
                require(all(not c.null_count for c in batch.columns))
                arr = [c.to_numpy() for c in batch.columns]
                for values in arr:
                    numeric(values.dtype)
                    require(values.dtype == arr[0].dtype)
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
    require(spec.format in ("u64", "f64"))
    require(spec.size == 8 + rows * width * 8 and file.read(8) == rows.to_bytes(8, "little"))
    file.seek(8 + start * width * 8)
    for lo in range(start, stop, step):
        hi = min(stop, lo + step)
        raw = file.read((hi - lo) * width * 8)
        require(len(raw) == (hi - lo) * width * 8, "INPUT_MISMATCH")
        yield Block(
            lo, hi, np.frombuffer(raw, "<u8" if spec.format == "u64" else "<f8").reshape(-1, width)
        )


def blocks(
    file: BinaryIO, spec: Matrix, start: int = 0, end: int | None = None, *, lengths: bool = False
) -> Iterator[Block]:
    declarations = Declarations(lengths)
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
        source = hdf(file, spec, shape, declarations, start, end)
    elif spec.format == "zarr2-zip":
        source = zipped(file, spec, shape, declarations, start, end)
    else:
        require(spec.layer == "X", "INPUT_MISMATCH")
        source = table(file, spec, shape, declarations, start, window(shape[0], start, end))
    yield from decoding(spec.format, source)
