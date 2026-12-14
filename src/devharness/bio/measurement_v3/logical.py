"""Check the source's declared semantics before NumPy can discard them."""

from base64 import b64decode
from dataclasses import dataclass
from typing import Any

import numpy as np
import pyarrow as pa

from devharness.custody.v3.codec import parse, require

SCALES = {
    "representation",
    "transformation",
    "scale",
    "declaredscale",
    "measurementkind",
    "kind",
    "measurementscale",
}
RAW = {"raw", "counts", "raw_integer_counts"}
LENGTHS = {"length", "lengths", "effective_length", "effective_lengths"}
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
TRANSFORMS = {"log1p", "normalized", "normalization", "transformed", "imputed", "rounded"}
UNS_MARKERS = SCALES | CODES | TYPES | TRANSFORMS | ENCODINGS
ZARR_TYPES = {f"<{k}{s}" for k in "iuf" for s in (2, 4, 8)} | {"|u1", "|i1"}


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
    return text(key).replace("-", "").replace("_", "").replace(" ", "")


@dataclass(frozen=True)
class Declarations:
    """Only evidence for the requested quantity can describe the selected array."""

    lengths: bool

    def metadata(self, attrs: Any, dtype: np.dtype[Any], encoding: str = "") -> bool:
        """Reject unsupported logical types. Report conflicting scales separately."""
        taint = False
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
            elif name in SCALES:
                taint |= text(attrs[key]) not in (LENGTHS if self.lengths else RAW)
            elif name in TRANSFORMS:
                taint = True
        return taint

    def pandas_metadata(self, raw: bytes, schema: Any, dtype: np.dtype[Any]) -> bool:
        """Column indexes describe names. Only the data columns describe measurements."""
        frame = parse(raw)
        require(isinstance(frame, dict) and isinstance(frame.get("columns"), list))
        columns = frame["columns"]
        require(len(columns) == len(schema))
        taint = self.metadata(frame.get("attributes"), dtype)
        for column, field in zip(columns, schema, strict=True):
            require(isinstance(column, dict) and column.get("field_name") == field.name)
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
        return taint

    def parquet_taint(self, pf: Any) -> bool:
        """Parquet dictionary pages compress ordinary numbers. Arrow dictionaries label values."""
        schema = pf.schema_arrow
        footer = pf.metadata.metadata or {}
        # A single matrix block has one primitive dtype. Check that fact before
        # validating declarations at table, column and row group scope.
        first = schema.field(0).type
        for i, field in enumerate(schema):
            require(field.type == first)
            require(pa.types.is_integer(field.type) or pa.types.is_floating(field.type))
            require(pf.schema.column(i).logical_type.type in {"NONE", "INT", "FLOAT16"})
        dtype = np.dtype(first.to_pandas_dtype())
        taint = self.arrow_metadata(footer, schema, dtype)
        schemas = [schema]
        # schema_arrow can silently project an integer dictionary onto its value type.
        if b"ARROW:schema" in footer:
            source = pa.BufferReader(b64decode(footer[b"ARROW:schema"], validate=True))
            original = pa.ipc.read_schema(source)
            require(
                source.tell() == source.size() and original.equals(schema, check_metadata=False)
            )
            schemas.append(original)
        for declared in schemas:
            taint |= self.arrow_metadata(declared.metadata, schema, dtype)
            for field in declared:
                taint |= self.arrow_metadata(field.metadata, schema, dtype)
        return taint
