"""COUNT-1 admission. All readers expose observations by features.

Delimited tables and 10x directories are genes by samples on disk. Parquet
uses observation rows unless the string index is a gene identifier. AnnData
selectors are X, raw/X (adata.raw.X) or layers/<name>.
"""

import asyncio
import binascii
import csv
import gzip
import sys
from base64 import b64decode
from collections.abc import Iterator, Mapping
from concurrent.futures import CancelledError
from contextlib import nullcontext
from pathlib import Path
from typing import Any, Literal, Self
from zipfile import BadZipFile

import h5py  # type: ignore[import-untyped]
import hdf5plugin
import numpy as np
import pyarrow as pa  # type: ignore[import-untyped]
import pyarrow.compute as pc  # type: ignore[import-untyped]
import pyarrow.csv as arrow_csv  # type: ignore[import-untyped]
import pyarrow.parquet as pq  # type: ignore[import-untyped]
import zarr
from pydantic import Field, model_validator
from scipy import sparse  # type: ignore[import-untyped]

from ..models import Model, Refusal, parse, require

type Keys = tuple[str, ...]
type Indices = tuple[int, ...]
type Failure = Literal["cancelled", "interrupted", "timeout", "io_error", "failed"]
type MatrixData = tuple[Any, Keys, Keys]


SCALES = {
    "representation",
    "normalization",
    "transformation",
    "transform",
    "valuescale",
    "expressionscale",
    "measurementclass",
    "datascale",
    "normalizationmethod",
    "transformationmethod",
    "scale",
    "declaredscale",
    "measurementkind",
    "kind",
    "measurementscale",
}
RAW = {"raw", "counts", "raw_integer_counts", "raw_counts"}
EXPECTED = {"expected_counts", "expected counts", "expectedcounts"}
CODES = {
    "category",
    "categorylabels",
    "categorycodes",
    "enumlabels",
    "levels",
    "flagvalues",
    "flagmeanings",
    "categories",
    "categorical",
    "iscategorical",
    "numcategories",
    "codes",
    "enum",
    "enumvalues",
    "dictionary",
    "dictionaryencoded",
    "boolean",
    "isboolean",
    "arrow:extension:name",
    "arrow:extension:metadata",
}
TYPES = {
    "type",
    "dtype",
    "datatype",
    "logicaltype",
    "logicaldtype",
    "valuetype",
    "semantictype",
    "pandastype",
    "numpytype",
}
ENCODINGS = {"encodingtype", "encoding"}
FEATURE_INDEX = {"gene", "geneid", "feature", "featureid"}


def numeric(dtype: np.dtype[Any], *, integer: bool = False) -> None:
    require(
        dtype.metadata is None
        and dtype.kind in ("iu" if integer else "iuf")
        and dtype.itemsize <= 8,
        "INVALID_SCHEMA",
    )


def text(value: object) -> str:
    if isinstance(value, bytes):
        value = value.decode("utf-8")
    return value.strip().casefold() if isinstance(value, str) else ""


def label(key: object) -> str:
    return (
        text(key).replace("-", "").replace("_", "").replace(" ", "").replace("normalis", "normaliz")
    )


# Reserved names are matched in declaration scopes only. Never substring-search
# free text, feature names or the contents of unrelated annotations.
TRANSFORM_FLAGS = frozenset({"isnormalized", "isimputed", "istransformed", "isrounded"})
TRANSFORMS = TRANSFORM_FLAGS | frozenset(
    label(name)
    for name in (
        "normalized_expression",
        "corrected_expression",
        "imputed_expression",
        "continuous_normalized",
        "imputed",
        "rounded",
        "normalized",
        "tmm",
        "rle",
        "combat",
        "harmony",
        "batch_corrected",
        "log",
        "ln",
        "log1p",
        "log1p_cpm",
        "log1p_cp10k",
        "log2",
        "log2(1+x)",
        "log10",
        "log10(1+x)",
        "cpm",
        "cp10k",
        "tpm",
        "rpkm",
        "fpkm",
        "rlog",
        "vst",
        "sct",
        "sctransform",
        "zscore",
        "scaled",
        "normalization",
        "transformed",
        "inferred",
        "normalized_counts",
        "log_transformed",
        "log_normalized",
        "lognorm",
        "logcpm",
        "logcounts",
        "normalize_total",
        "length_scaled_abundance",
        "ambient_adjusted",
        "expected_counts",
        "devharness_transform",
    )
)
UNS_MARKERS = SCALES | CODES | TYPES | TRANSFORMS | ENCODINGS


def scale_conflict(attrs: Any, compatible: set[str] = RAW) -> bool:
    """Every attached scale must agree, even when another key explicitly says raw."""
    for key in attrs or ():
        name = label(key)
        if name == "expectedcounts" and compatible == EXPECTED:
            continue
        if name in TRANSFORM_FLAGS:
            value = attrs[key]
            if (isinstance(value, (bool, np.bool_)) and not value) or text(value) == "false":
                continue
        if name in TRANSFORMS or (name in SCALES and text(attrs[key]) not in compatible):
            return True
    return False


def parquet_schemas(pf: Any) -> tuple[Any, ...]:
    """Arrow projection may hide original field metadata or dictionary types."""
    schema = pf.schema_arrow
    footer = pf.metadata.metadata or {}
    if b"ARROW:schema" not in footer:
        return (schema,)
    source = pa.BufferReader(b64decode(footer[b"ARROW:schema"], validate=True))
    original = pa.ipc.read_schema(source)
    require(source.tell() == source.size() and original.equals(schema, check_metadata=False))
    return schema, original


def _arrow_index(schema: Any) -> str | None:
    labels = [
        f.name for f in schema if pa.types.is_string(f.type) or pa.types.is_large_string(f.type)
    ]
    require(len(labels) <= 1 and len(labels) < len(schema), "INVALID_SCHEMA")
    return labels[0] if labels else None


class Declarations(Model):
    """Only evidence for the requested quantity can describe the selected array."""

    expected: bool = False

    def conflict(self, attrs: Any) -> bool:
        return scale_conflict(attrs, EXPECTED if self.expected else RAW)

    def tainted_name(self, key: str) -> bool:
        return label(key) in TRANSFORMS and not (self.expected and label(key) == "expectedcounts")

    def metadata(self, attrs: Any, dtype: np.dtype[Any], encoding: str = "") -> bool:
        """Reject unsupported logical types. Report conflicting scales separately."""
        if attrs is None:
            return False
        compatible = {"numeric", dtype.name, dtype.str}
        if dtype.kind in "iu":
            compatible.add("integer")
        else:
            compatible.add("float")
            if dtype.itemsize == 8:
                compatible.add("double")
        for key in attrs:
            name = label(key)
            require(name not in CODES)
            if name in ENCODINGS:
                require(encoding and text(attrs[key]) == encoding)
            elif name in TYPES:
                require(text(attrs[key]) in compatible)
        return self.conflict(attrs)

    def comment(self, line: str) -> None:
        """Apply the same logical and scale checks as for decoded numeric columns."""
        # Only a separator after a registered key starts its value. Colons
        # inside Arrow keys and either separator inside values stay intact.
        key, value = line, ""
        for i, char in enumerate(line):
            if char in ":=" and label(line[:i]) in UNS_MARKERS:
                key, value = line[:i], line[i + 1 :]
                break
        dtype = np.dtype("float64" if self.expected else "uint64")
        require(not self.metadata({key: value}, dtype), "SCALE_CONFLICT")

    def pandas_metadata(self, raw: bytes, schema: Any, dtype: np.dtype[Any]) -> bool:
        """Column indexes describe names. Only the data columns describe measurements."""
        frame = parse(raw)
        require(isinstance(frame, dict) and isinstance(frame.get("columns"), list))
        columns = frame["columns"]
        require(len(columns) == len(schema))
        taint = self.metadata(frame.get("attributes"), dtype)
        for column, field in zip(columns, schema, strict=True):
            require(isinstance(column, dict) and column.get("field_name") == field.name)
            if pa.types.is_string(field.type) or pa.types.is_large_string(field.type):
                continue
            require(text(column.get("pandas_type")) == dtype.name)
            require(text(column.get("numpy_type")) == dtype.name)
            taint |= self.metadata(column, dtype)
            taint |= self.metadata(column.get("metadata"), dtype)
        return taint

    def arrow_metadata(self, attrs: Any, schema: Any, dtype: np.dtype[Any]) -> bool:
        taint = self.metadata(attrs, dtype=dtype)
        for key in attrs or ():
            if label(key) == "pandas":
                taint |= self.pandas_metadata(attrs[key], schema, dtype)
            elif label(key) == "pandasattrs":
                frame_attrs = parse(attrs[key])
                require(isinstance(frame_attrs, dict))
                taint |= self.metadata(frame_attrs, dtype)
        return taint

    def parquet_taint(self, pf: Any) -> bool:
        """Parquet dictionary pages compress ordinary numbers. Arrow dictionaries label values."""
        schema = pf.schema_arrow
        footer = pf.metadata.metadata or {}
        # A single matrix block has one primitive dtype. Check that fact before
        # validating declarations at table, column and row group scope.
        index = _arrow_index(schema)
        first = next(f.type for f in schema if f.name != index)
        for i, field in enumerate(schema):
            if field.name == index:
                continue
            require(field.type == first)
            require(pa.types.is_integer(field.type) or pa.types.is_floating(field.type))
            require(pf.schema.column(i).logical_type.type in {"NONE", "INT", "FLOAT16"})
        dtype = np.dtype(first.to_pandas_dtype())
        numeric(dtype)
        taint = self.arrow_metadata(footer, schema, dtype)
        for declared in parquet_schemas(pf):
            taint |= self.arrow_metadata(declared.metadata, schema, dtype)
            for field in declared:
                taint |= self.arrow_metadata(field.metadata, schema, dtype)
        for row in range(pf.metadata.num_row_groups):
            group = pf.metadata.row_group(row)
            for i in range(group.num_columns):
                taint |= self.metadata(getattr(group.column(i), "metadata", None), dtype)
        return taint


def causes(error: BaseException, ambient: BaseException | None) -> Iterator[BaseException]:
    """Follow explicit causes and group members, and only this operation's implicit context."""
    pending = [error]
    seen: set[int] = set()
    while pending:
        current = pending.pop()
        if id(current) in seen:
            continue
        seen.add(id(current))
        yield current
        if isinstance(current, BaseExceptionGroup):
            pending.extend(current.exceptions)
        if current.__cause__ is not None:
            pending.append(current.__cause__)
        # A retry inside an except block inherits the caller's active exception.
        if current.__context__ is not None and current.__context__ is not ambient:
            pending.append(current.__context__)


def operational(error: BaseException, ambient: BaseException | None) -> Failure | None:
    fallback: Failure | None = None
    for cause in causes(error, ambient):
        if isinstance(cause, (asyncio.CancelledError, CancelledError, pa.ArrowCancelled)):
            return "cancelled"
        if isinstance(cause, (KeyboardInterrupt, InterruptedError)):
            return "interrupted"
        if isinstance(cause, TimeoutError):
            return "timeout"
        if isinstance(cause, OSError):
            fallback = "io_error"
        elif isinstance(cause, (RuntimeError, MemoryError, SystemExit)) and fallback is None:
            fallback = "failed"
    return fallback


def decoding[T](fmt: str, source: Iterator[T]) -> Iterator[T]:
    """Limit format translation to the decoder, never the store or admission policy."""
    ambient = sys.exception()
    try:
        yield from source
        return
    except (BadZipFile, pa.ArrowInvalid, binascii.Error, UnicodeError) as exc:
        if operational(exc, ambient):
            raise
        raise Refusal("INPUT_MISMATCH") from exc
    except OSError as exc:
        # h5py uses plain OSError for malformed files as well as failed system calls.
        # Preserve every ambiguous failure, including wrappers, for operational recovery.
        if (
            fmt != "h5ad"
            or type(exc) is not OSError
            or exc.errno is not None
            or exc.__cause__ is not None
            or (exc.__context__ is not None and exc.__context__ is not ambient)
            or not any(
                marker in str(exc)
                for marker in (
                    "(file signature not found)",
                    "(truncated file:",
                    "(bad superblock",
                    "(bad object header",
                    "(bad byte number in an address)",
                    "(incorrect metadata checksum",
                    "(filter returned failure during read)",
                    "(data error detected by Fletcher32 checksum)",
                )
            )
        ):
            raise
    # Outside the handler so the confirmed format diagnostic is not an I/O cause.
    raise Refusal("INPUT_MISMATCH")


def unique(keys: Keys) -> None:
    require(
        keys
        and all(isinstance(k, str) and k.strip() == k and k for k in keys)
        and len(set(keys)) == len(keys),
        "KEY_MISMATCH",
    )


def permutation(target: Keys, source: Keys) -> Indices:
    unique(target)
    unique(source)
    index = {k: i for i, k in enumerate(source)}
    require(index.keys() == set(target), "KEY_MISMATCH")
    return tuple(index[k] for k in target)


def align(
    observations: Keys, features: Keys, source_obs: Keys, source_features: Keys
) -> tuple[Indices, Indices]:
    return permutation(observations, source_obs), permutation(features, source_features)


def sparse_keys(keys: Any, offsets: Any, major: int, minor: int, size: int) -> None:
    numeric(keys.dtype, integer=True)
    numeric(offsets.dtype, integer=True)
    require(
        keys.ndim == offsets.ndim == 1
        and len(keys) == size
        and len(offsets) == major + 1
        and offsets[0] == 0
        and offsets[-1] == size
        and (offsets[1:] >= offsets[:-1]).all()
        and (keys >= 0).all()
        and (keys < minor).all(),
        "KEY_MISMATCH",
    )
    if size:
        # Canonical compressed storage requires strictly increasing minor keys per major.
        bad = np.flatnonzero(keys[1:] <= keys[:-1]) + 1
        require(not len(bad) or np.isin(bad, offsets).all(), "KEY_MISMATCH")


# Only admit pipelines known to preserve every value. A decoded integer
# cannot reveal an earlier quantization step, including inside a shard.
_H5_LOSSLESS = {
    h5py.h5z.FILTER_DEFLATE,
    h5py.h5z.FILTER_SHUFFLE,
    h5py.h5z.FILTER_FLETCHER32,
    h5py.h5z.FILTER_LZF,
    h5py.h5z.FILTER_SZIP,
    h5py.h5z.FILTER_NBIT,
    hdf5plugin.Blosc.filter_id,
    hdf5plugin.Zstd.filter_id,
    hdf5plugin.LZ4.filter_id,
    hdf5plugin.BZip2.filter_id,
}
_ZARR_LOSSLESS = {
    "bytes",
    "transpose",
    "blosc",
    "zstd",
    "lz4",
    "gzip",
    "zlib",
    "bz2",
    "lzma",
    "crc32c",
    "crc32",
    "adler32",
    "shuffle",
}


def _check_zarr_codec(codec: Any) -> None:
    name = codec.get("name", codec.get("id"))
    if name == "sharding_indexed":
        config = codec["configuration"]
        for inner in (*config["codecs"], *config["index_codecs"]):
            _check_zarr_codec(inner)
    else:
        require(name in _ZARR_LOSSLESS, "LOSSY_FILTER")


def _physical(item: Any) -> None:
    if isinstance(item, h5py.Dataset):
        require(not shared(item), "SHARED_LAYER")
        pipeline = item.id.get_create_plist()
        for i in range(pipeline.get_nfilters()):
            require(pipeline.get_filter(i)[0] in _H5_LOSSLESS, "LOSSY_FILTER")
        # ENUM and BITFIELD can present as unsigned integers in h5py.
        source = item.id.get_type()
        require(source.get_class() in (h5py.h5t.INTEGER, h5py.h5t.FLOAT))
        numeric(item.dtype)
        require(source == h5py.h5t.py_create(item.dtype))
        require(not item.is_virtual and not item.external, "INPUT_MISMATCH")
    else:
        meta = item.metadata.to_dict()
        if meta["zarr_format"] == 2:
            for codec in meta["filters"] or ():
                _check_zarr_codec(codec)
            if meta["compressor"] is not None:
                _check_zarr_codec(meta["compressor"])
        else:
            for codec in meta["codecs"]:
                _check_zarr_codec(codec)
        numeric(item.dtype)


def shared(item: Any) -> bool:
    """A layer name identifies storage only along a single hard-link path."""
    return bool(h5py.h5o.get_info(item.id).rc != 1)


def _strings(values: Any) -> Keys:
    return tuple(v.decode("utf-8") if isinstance(v, bytes) else v for v in values)


def _child(group: Any, name: str) -> Any:
    require(name and name not in (".", "..") and "/" not in name, "INVALID_LAYER")
    if isinstance(group, h5py.Group):
        require(isinstance(group.get(name, getlink=True), h5py.HardLink), "INPUT_MISMATCH")
    item = group[name]
    if isinstance(item, (h5py.Dataset, h5py.Group)):
        require(not shared(item), "SHARED_LAYER")
    return item


def _string_column(column: Any) -> Keys:
    """Read AnnData string arrays without treating missing labels as strings."""
    if text(column.attrs.get("encoding-type")) == "nullable-string-array":
        mask = _child(column, "mask")[:]
        column = _child(column, "values")
        require(mask.shape == column.shape and not mask.any(), "KEY_MISMATCH")
    require(getattr(column, "ndim", None) == 1, "KEY_MISMATCH")
    return _strings(column[:])


def _check_feature_types(group: Any, size: int) -> None:
    """Only the selected feature axis and actually used categories describe the matrix."""
    if "var" not in group:
        return
    frame = _child(group, "var")
    for key in frame:
        if label(key) not in {"featuretype", "featuretypes"}:
            continue
        column = _child(frame, key)
        if text(column.attrs.get("encoding-type")) == "categorical":
            categories = _string_column(_child(column, "categories"))
            codes = _child(column, "codes")
            _physical(codes)
            require(codes.dtype.kind in "iu" and codes.shape == (size,), "INVALID_FEATURE_TYPE")
            used = np.unique(codes[:])
            require(((used >= 0) & (used < len(categories))).all(), "INVALID_FEATURE_TYPE")
            types = tuple(categories[i] for i in used)
        else:
            types = _string_column(column)
            require(len(types) == size, "INVALID_FEATURE_TYPE")
        require(all(t == "Gene Expression" for t in types), "INVALID_FEATURE_TYPE")


def _index(group: Any, name: str, size: int) -> Keys:
    if name not in group:
        return tuple(map(str, range(size)))
    frame = _child(group, name)
    key = frame.attrs.get("_index", "_index")
    return _string_column(_child(frame, key))


def _array(item: Any) -> Any:
    """Bound individual dense reads, including HDF5 fill-value regions."""
    if not isinstance(item, h5py.Dataset) or item.ndim < 2:
        return item[:]
    out = np.empty(item.shape, dtype=item.dtype)
    stride = max(1, (8 << 20) // max(1, item.dtype.itemsize * item.shape[1]))
    for start in range(0, len(out), stride):
        item.read_direct(out, np.s_[start : start + stride], np.s_[start : start + stride])
    return out


def _ann(root: Any, layer: str, check: Declarations) -> MatrixData:
    if layer in ("adata.raw.X", "raw.X"):
        layer = "raw/X"
    path = layer.split("/")
    require(layer in ("X", "raw/X") or (len(path) == 2 and path[0] == "layers"), "INVALID_LAYER")
    require(not check.tainted_name(path[-1]), "SCALE_CONFLICT")
    # A log1p annotation for X does not describe an independent raw snapshot.
    scopes = [(root.attrs, "anndata")]
    if layer == "X" and "uns" in root:
        uns = _child(root, "uns")
        scopes.append((uns.attrs, "dict"))
        for key in uns:
            if label(key) in UNS_MARKERS:
                marker = _child(uns, key)
                require(getattr(marker, "shape", None) == (), "SCALE_CONFLICT")
                scopes.append(({key: marker[()]}, ""))
    parent = root
    for part in path[:-1]:
        parent = _child(parent, part)
        scopes.append((parent.attrs, "raw" if part == "raw" else "dict"))
    feature_group = parent if layer == "raw/X" else root
    item = _child(parent, path[-1])

    def check_scopes(dtype: np.dtype[Any]) -> None:
        # Each container has its own structural encoding. Logical declarations
        # describe the selected values, including the data vector of CSR/CSC.
        for attrs, encoding in scopes:
            require(not check.metadata(attrs, dtype, encoding), "SCALE_CONFLICT")

    if hasattr(item, "dtype"):
        _physical(item)
        check_scopes(item.dtype)
        require(
            item.ndim == 2 and not check.metadata(item.attrs, item.dtype, "array"), "SCALE_CONFLICT"
        )
        _check_feature_types(feature_group, item.shape[1])
        x = _array(item)
    else:
        kind = text(item.attrs.get("encoding-type"))
        require(kind in ("csr_matrix", "csc_matrix"), "INVALID_ENCODING")
        shape = tuple(item.attrs["shape"])
        require(
            len(shape) == 2
            and all(
                isinstance(n, (int, np.integer)) and not isinstance(n, bool) and n > 0
                for n in shape
            ),
            "INVALID_SHAPE",
        )
        values, indices, indptr = (_child(item, k) for k in ("data", "indices", "indptr"))
        for part in (values, indices, indptr):
            _physical(part)
            require(
                part.ndim == 1 and not check.metadata(part.attrs, part.dtype, "array"),
                "SCALE_CONFLICT",
            )
        check_scopes(values.dtype)
        require(not check.metadata(item.attrs, values.dtype, kind), "SCALE_CONFLICT")
        _check_feature_types(feature_group, shape[1])
        keys, offsets = indices[:], indptr[:]
        csr = kind == "csr_matrix"
        major, minor = shape if csr else shape[::-1]
        sparse_keys(keys, offsets, major, minor, values.shape[0])
        factory = sparse.csr_matrix if csr else sparse.csc_matrix
        x = factory((values[:], keys, offsets), shape=shape)
    return (
        x,
        _index(root, "obs", x.shape[0]),
        _index(feature_group, "var", x.shape[1]),
    )


def _parquet(path: Path, check: Declarations) -> MatrixData:
    with pq.ParquetFile(path) as pf:
        names = tuple(pf.schema_arrow.names)
        unique(names)
        require(not check.parquet_taint(pf), "SCALE_CONFLICT")
        key = _arrow_index(pf.schema_arrow)
        genes = label(key) in FEATURE_INDEX
        if genes:
            require(not any(check.tainted_name(n) for n in names), "SCALE_CONFLICT")
        table = pf.read()
        require(all(not col.null_count for col in table.columns), "INPUT_MISMATCH")
        index = tuple(map(str, range(len(table))))
        if key is not None:
            index = tuple(table[key].to_pylist())
            names = tuple(name for name in names if name != key)
        x = np.column_stack([table[n].to_numpy() for n in names])
        return (x.T, names, index) if genes else (x, index, names)


def _stream(path: Path) -> Any:
    return gzip.open(path, "rb") if path.suffix == ".gz" else path.open("rb")


def _numbers(col: Any, expected: bool) -> Any:
    if expected:
        return pc.cast(col, pa.float64()).to_numpy()
    # Do not let decimal-to-binary rounding make a fractional lexeme integral.
    require(pc.all(pc.match_substring_regex(col, r"^[+]?[0-9]+(\.0+)?$")).as_py(), "NOT_INTEGER")
    digits = pc.replace_substring_regex(col, r"^[+]|\.0+$", "")
    return pc.cast(digits, pa.uint64()).to_numpy()


def _delimited(path: Path, delimiter: str, expected: bool) -> MatrixData:
    check = Declarations(expected=expected)
    with _stream(path) as stream:
        header = stream.readline().decode("utf-8-sig")
        while header.startswith("#"):
            candidate = header.lstrip("# " if delimiter == "\t" else "# \t")
            fields = next(csv.reader([candidate], delimiter=delimiter, strict=True))
            if fields and label(fields[0]) in FEATURE_INDEX:
                require(len(fields) > 1, "INVALID_HEADER")
                break
            # Never skip an ambiguous header and promote a gene to sample names.
            check.comment(candidate)
            require(delimiter not in candidate, "INVALID_HEADER")
            header = stream.readline().decode("utf-8")
        else:
            fields = next(csv.reader([header], delimiter=delimiter))
        obs = tuple(fields[1:])
        unique(obs)
        require(not any(check.tainted_name(field) for field in fields), "SCALE_CONFLICT")
        names = list(map(str, range(len(fields))))
        table = arrow_csv.read_csv(
            stream,
            read_options=arrow_csv.ReadOptions(column_names=names),
            parse_options=arrow_csv.ParseOptions(delimiter=delimiter),
            convert_options=arrow_csv.ConvertOptions(
                column_types=dict.fromkeys(names, pa.string())
            ),
        )
        return (
            np.stack([_numbers(c, expected) for c in table.columns[1:]]),
            obs,
            tuple(table[0].to_pylist()),
        )


def _sidecar(root: Path, names: tuple[str, ...]) -> Path:
    for name in names:
        for suffix in ("", ".gz"):
            p = root / (name + suffix)
            if p.is_file():
                return p
    raise Refusal("MISSING_10X_COMPONENT")


def _tenx(path: Path, expected: bool) -> MatrixData:
    if path.is_dir():
        path = _sidecar(path, ("matrix.mtx",))

    features = _sidecar(path.parent, ("features.tsv", "genes.tsv"))
    legacy = features.name.removesuffix(".gz") == "genes.tsv"
    ids = []
    with _stream(features) as f:
        for line in f:
            fields = line.rstrip(b"\r\n").split(b"\t")
            require(
                (legacy and len(fields) == 2)
                or (len(fields) >= 3 and fields[2] == b"Gene Expression"),
                "INVALID_FEATURE_TYPE",
            )
            ids.append(fields[0])
    genes = _strings(ids)
    with _stream(_sidecar(path.parent, ("barcodes.tsv",))) as f:
        obs = _strings(line.rstrip(b"\r\n").split(b"\t")[0] for line in f)
    check = Declarations(expected=expected)
    with _stream(path) as stream:
        header = stream.readline().lower().split()
        require(
            header
            in (
                [b"%%matrixmarket", b"matrix", b"coordinate", t, b"general"]
                for t in (b"integer", b"real")
            ),
            "INVALID_MTX",
        )
        line = stream.readline()
        while line.startswith(b"%"):
            check.comment(line.lstrip(b"% \t").decode("utf-8"))
            line = stream.readline()
        nr, nc, nnz = map(int, line.split())
        require((nr, nc) == (len(genes), len(obs)) and nnz >= 0, "KEY_MISMATCH")
        if not nnz:
            require(not stream.read(1), "INVALID_MTX")
            return sparse.csr_matrix((nc, nr), dtype=np.int64), obs, genes
        table = arrow_csv.read_csv(
            stream,
            read_options=arrow_csv.ReadOptions(column_names=["i", "j", "x"]),
            parse_options=arrow_csv.ParseOptions(delimiter=" "),
            convert_options=arrow_csv.ConvertOptions(
                column_types={"i": pa.int64(), "j": pa.int64(), "x": pa.string()}
            ),
        )
        require(
            len(table) == nnz and not table[0].null_count and not table[1].null_count, "INVALID_MTX"
        )
        i, j = table[0].to_numpy() - 1, table[1].to_numpy() - 1
        order = np.lexsort((i, j))
        keys = i[order]
        require((j >= 0).all() and (j < nc).all(), "KEY_MISMATCH")
        offsets = np.r_[0, np.bincount(j, minlength=nc).cumsum()]
        sparse_keys(keys, offsets, nc, nr, nnz)
        return (
            sparse.csr_matrix((_numbers(table[2], expected)[order], keys, offsets), shape=(nc, nr)),
            obs,
            genes,
        )


def _read(path: Path, layer: str, expected: bool) -> Iterator[MatrixData]:
    suffix = path.name.removesuffix(".gz").split(".")[-1].lower()
    if suffix in ("h5ad", "zarr"):
        with (
            h5py.File(path, "r")
            if suffix == "h5ad"
            else nullcontext(zarr.open_group(str(path), mode="r", use_consolidated=False))
        ) as root:
            yield _ann(root, layer, Declarations(expected=expected))
    else:
        require(layer == "X", "INVALID_LAYER")
        if suffix in ("csv", "tsv"):
            yield _delimited(path, "," if suffix == "csv" else "\t", expected)
        elif suffix == "parquet":
            yield _parquet(path, Declarations(expected=expected))
        elif suffix == "mtx" or path.is_dir():
            yield _tenx(path, expected)
        else:
            raise Refusal("UNKNOWN_FORMAT")


class CountAudit(Model):
    provenance: Literal["declared_raw", "verified_raw", "expected_counts"]
    storage: str
    flags: tuple[str, ...]
    route: Literal["COUNT-1", "tximport/limma-voom"]


class Counts(Model):
    """In-memory matrix, distinct from its serializable admission evidence."""

    matrix: Any = Field(exclude=True, repr=False)
    observations: Keys
    features: Keys
    audit: CountAudit
    leaves: tuple[frozenset[str], ...]

    @model_validator(mode="after")
    def freeze_buffers(self) -> Self:
        x = self.matrix
        require(
            x.shape == (len(self.observations), len(self.features))
            and len(self.leaves) == len(self.observations),
            "KEY_MISMATCH",
        )
        if self.audit.route == "COUNT-1":
            require(
                x.dtype == np.uint64 and self.audit.provenance != "expected_counts",
                "COUNT_ANCESTRY",
            )
        for buffer in (x.data, x.indices, x.indptr) if sparse.issparse(x) else (x,):
            buffer.setflags(write=False)
        return self

    def raw(self) -> Any:
        require(
            self.audit.route == "COUNT-1"
            and self.audit.provenance != "expected_counts"
            and self.matrix.dtype == np.uint64,
            "COUNT_ANCESTRY",
        )
        return self.matrix


def check_counts(
    source: Any,
    *,
    provenance: Literal["declared_raw", "verified_raw", "expected_counts"],
    layer: str = "X",
    metadata: Mapping[str, Any] | None = None,
    observations: Keys | None = None,
    features: Keys | None = None,
) -> Counts:
    """Admit a raw leaf on external evidence, never on integer appearance alone.

    Use verify_sum for derived counts. Distribution alerts are review flags, not
    proof of transformation. Expected counts require a separate downstream path.
    """
    require(provenance in ("verified_raw", "declared_raw", "expected_counts"), "COUNT_ANCESTRY")
    expected = provenance == "expected_counts"
    check = Declarations(expected=expected)
    require(all(label(k) not in CODES for k in metadata or ()), "INVALID_SCHEMA")
    require(not check.conflict(metadata), "SCALE_CONFLICT")
    if isinstance(source, (Path, str)):
        path = Path(source)
        try:
            (loaded,) = decoding(path.suffix.lstrip(".").lower(), _read(path, layer, expected))
            x, obs, genes = loaded
        except Refusal:
            raise
        except (KeyError, ValueError, IndexError, csv.Error, TypeError) as exc:
            raise Refusal("INPUT_MISMATCH") from exc
        require(
            (observations is None or obs == observations)
            and (features is None or genes == features),
            "KEY_MISMATCH",
        )
    else:
        require(
            layer == "X"
            and (isinstance(source, np.ndarray) or sparse.issparse(source))
            and not np.ma.isMaskedArray(source)
            and source.ndim == 2,
            "INVALID_ARRAY",
        )
        x = source
        obs = observations if observations is not None else tuple(map(str, range(x.shape[0])))
        genes = features if features is not None else tuple(map(str, range(x.shape[1])))
    unique(obs)
    unique(genes)
    require(x.shape == (len(obs), len(genes)), "KEY_MISMATCH")
    numeric(x.dtype)
    require(not check.metadata(metadata, x.dtype), "SCALE_CONFLICT")
    if sparse.issparse(x):
        require(x.format in ("csr", "csc") and x.data.ndim == 1, "INVALID_ENCODING")
        major, minor = x.shape if x.format == "csr" else x.shape[::-1]
        sparse_keys(x.indices, x.indptr, major, minor, len(x.data))
        values = x.data
    else:
        values = x
    require(np.isfinite(values).all() and (values >= 0).all(), "INVALID_COUNTS")
    maximum = values.max(initial=0)
    if x.dtype.kind == "f":
        require(x.dtype.itemsize in (4, 8), "INVALID_PRECISION")
        if not expected:
            limit = 2 ** (24 if x.dtype.itemsize == 4 else 53)
            require(maximum <= limit and (values == np.floor(values)).all(), "NOT_INTEGER")
    flags = []
    if maximum < 20:
        flags.append("low_max_possible_log")
    sums = np.asarray(x.sum(axis=1, dtype=np.float64)).ravel()
    for target in (10_000, 1_000_000):
        if len(sums) > 1 and np.allclose(sums, target, rtol=1e-6, atol=0):
            flags.append(f"constant_library_sum_{target}")
    audit = CountAudit(
        provenance=provenance,
        storage=x.dtype.name,
        flags=tuple(flags),
        route="tximport/limma-voom" if expected else "COUNT-1",
    )
    return Counts(
        matrix=x.copy() if expected else x.astype(np.uint64),
        observations=obs,
        features=genes,
        audit=audit,
        leaves=tuple(frozenset((k,)) for k in obs),
    )
