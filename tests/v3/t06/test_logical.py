"""Equal zero/one values do not erase a signed source's logical type."""

import json
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import h5py
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from devharness.custody.v3.codec import Refusal

from ..t03.fixtures import END
from .test_admission import Host, group, matrix
from .test_blocks import sparse_bytes


def signed(host: Host, data: bytes, fmt: str, valid: bool, layer: str = "X") -> None:
    spec = matrix(data, ("x", "y")).model_copy(update=dict(format=fmt, layer=layer))
    raw = host.approve(host.signed_matrix("root", data, spec)).encode()
    proof = host.api.admit(raw, END)
    assert host.api.historical(1)[1] == proof
    if valid:
        assert proof.refusal is None
        with host.api.pages(1, raw) as read:
            assert read(0, 2)[0].stop == 2
    else:
        assert proof.refusal in {"INVALID_SCHEMA", "COUNT_ANCESTRY", "INPUT_MISMATCH"}
        with pytest.raises(Refusal), host.api.pages(1, raw):
            pytest.fail("served a nonquantitative matrix")


def hdf(layout: str, field: str, kind: str, *, empty: bool = False) -> bytes:
    dtype = h5py.enum_dtype({"absent": 0, "present": 1}, basetype="u1") if kind == "enum" else kind
    data = BytesIO()
    with h5py.File(data, "w") as f:
        if layout == "dense":
            f.create_dataset("X", data=[[0, 1], [1, 0]], dtype=dtype)
        else:
            g = f.create_group("X")
            g.attrs.update({"encoding-type": layout + "_matrix", "shape": [2, 2]})
            arrays = dict(data=[0, 1], indices=[1, 0], indptr=[0, 1, 2])
            if empty:
                arrays = dict(data=[], indices=[], indptr=[0, 0, 0])
            for name, values in arrays.items():
                g.create_dataset(name, data=values, dtype=dtype if name == field else "u1")
    return data.getvalue()


@pytest.mark.parametrize("layout", ["dense", "csr", "csc"])
@pytest.mark.parametrize("kind", ["u1", "enum", "bool"])
def test_signed_hdf(tmp_path: Path, layout: str, kind: str) -> None:
    signed(Host(tmp_path), hdf(layout, "data", kind), "h5ad", kind == "u1")


@pytest.mark.parametrize("logical", ["plain", "dictionary", "pandas"])
def test_signed_parquet(tmp_path: Path, logical: str) -> None:
    column = pa.array([0, 1], type=pa.uint8())
    a = column.dictionary_encode() if logical == "dictionary" else column
    table = pa.table({"b": column, "a": a})
    if logical == "pandas":
        table = pa.Table.from_pandas(pd.DataFrame({"b": [0, 1], "a": pd.Categorical([0, 1])}))
    data = BytesIO()
    pq.write_table(table, data, use_dictionary=True)
    pf = pq.ParquetFile(data)
    assert "RLE_DICTIONARY" in pf.metadata.row_group(0).column(1).encodings
    assert pa.types.is_integer(pf.schema_arrow.field("a").type)
    signed(Host(tmp_path), data.getvalue(), "parquet", logical == "plain")


@pytest.mark.parametrize(
    "attrs",
    [{"encoding-type": "categorical"}, {"categories": [0, 1]}, {"logical_type": "dictionary"}],
)
def test_signed_zarr(tmp_path: Path, attrs: dict[str, object]) -> None:
    data = BytesIO(sparse_bytes("zarr2-zip", False, False))
    with ZipFile(data, "a") as z:
        z.writestr("layers/raw/data/.zattrs", json.dumps(attrs))
    signed(Host(tmp_path), data.getvalue(), "zarr2-zip", False, "raw")


@pytest.mark.parametrize("layout", ["csr", "csc"])
@pytest.mark.parametrize("field", ["data", "indices", "indptr"])
@pytest.mark.parametrize("empty", [False, True])
def test_sparse_roles(tmp_path: Path, layout: str, field: str, empty: bool) -> None:
    signed(Host(tmp_path), hdf(layout, field, "enum", empty=empty), "h5ad", False)


@pytest.mark.parametrize("layout", ["csr", "csc"])
def test_empty_sparse(tmp_path: Path, layout: str) -> None:
    signed(Host(tmp_path), hdf(layout, "data", "u1", empty=True), "h5ad", True)


def test_bitfield(tmp_path: Path) -> None:
    data = BytesIO()
    with h5py.File(data, "w") as f:
        bits = h5py.h5t.STD_B8LE
        cell = h5py.h5d.create(f.id, b"X", bits, h5py.h5s.create_simple((2, 2)))
        cell.write(h5py.h5s.ALL, h5py.h5s.ALL, np.zeros((2, 2), dtype="u1"), mtype=bits)
        assert f["X"].dtype == np.dtype("u1")
    signed(Host(tmp_path), data.getvalue(), "h5ad", False)


@pytest.mark.parametrize(
    "attrs",
    [
        {"encoding-type": "categorical"},
        {"categories": [0, 1]},
        {"logical_type": "enum"},
        {"declared-scale": "imputed"},
        {"measurement_kind": "expected_counts"},
    ],
)
def test_dense_declarations(tmp_path: Path, attrs: dict[str, object]) -> None:
    data = BytesIO()
    with h5py.File(data, "w") as f:
        f["X"] = np.zeros((2, 2), dtype="u1")
        f["X"].attrs.update(attrs)
    signed(Host(tmp_path), data.getvalue(), "h5ad", False)


@pytest.mark.parametrize("field", ["data", "indices", "indptr"])
@pytest.mark.parametrize("consolidated", [True, False])
def test_zarr_roles(tmp_path: Path, field: str, consolidated: bool) -> None:
    data = BytesIO(sparse_bytes("zarr2-zip", True, False))
    with ZipFile(data, "a") as z:
        path = f"layers/raw/{field}/"
        if consolidated:
            meta = json.loads(z.read(path + ".zarray"))
            meta["dtype"] = "|b1"
            z.writestr(
                ".zmetadata",
                json.dumps({"zarr_consolidated_format": 1, "metadata": {path + ".zarray": meta}}),
            )
        else:
            z.writestr(path + ".zattrs", json.dumps({"logical-type": "boolean"}))
    signed(Host(tmp_path), data.getvalue(), "zarr2-zip", False, "raw")


@pytest.mark.parametrize("kind", ["plain", "pandas", "field", "bool", "duration"])
def test_parquet_declarations(tmp_path: Path, kind: str) -> None:
    frame = pd.DataFrame({"b": [0, 0], "a": [0, 0]})
    table = pa.Table.from_pandas(frame)
    if kind == "pandas":
        # Integer Arrow schema with only the pandas categorical declaration retained.
        frame["a"] = pd.Categorical([0, 0])
        table = table.replace_schema_metadata(pa.Table.from_pandas(frame).schema.metadata)
    if kind == "field":
        table = table.set_column(
            1, pa.field("a", pa.int64(), metadata={b"logical_type": b"enum"}), table.column(1)
        )
    if kind in {"bool", "duration"}:
        t = pa.bool_() if kind == "bool" else pa.duration("ns")
        table = pa.table({"b": table.column(0).cast(t), "a": table.column(1).cast(t)})
    data = BytesIO()
    pq.write_table(table, data)
    signed(Host(tmp_path), data.getvalue(), "parquet", kind == "plain")


@pytest.mark.parametrize("role", ["lengths", "parent", "derived"])
def test_nonquantitative_dependency(tmp_path: Path, role: str) -> None:
    host = Host(tmp_path)
    root = host.root("root", (1, 1, 1, 1), ("x", "y"))
    plain = root.matrix
    data = BytesIO()
    with h5py.File(data, "w") as f:
        f.create_dataset(
            "X", data=[[1, 1], [1, 1]], dtype=h5py.enum_dtype({"one": 1}, basetype="u1")
        )
    raw = data.getvalue()
    m = matrix(raw, ("x", "y")).model_copy(update=dict(format="h5ad"))
    host.stage(raw)
    if role == "lengths":
        plan = host.approve(root.model_copy(update=dict(lengths=m)))
    else:
        if role == "parent":
            root = host.signed_matrix("root", raw, m)
        copy = root.model_copy(
            update=dict(
                name="copy",
                operation="copy",
                parents=("root",),
                source=None,
                attestation=None,
                kind="count_preserving_aggregate",
                matrix=m if role == "derived" else plain,
                groups=(group("x", ("root", "x")), group("y", ("root", "y"))),
            )
        )
        plan = host.approve(root, copy)
    assert host.api.admit(plan.encode(), END).refusal == "INVALID_SCHEMA"


@pytest.mark.parametrize("fmt", ["u64", "f64"])
def test_native_zero(tmp_path: Path, fmt: str) -> None:
    host = Host(tmp_path)
    data = (2).to_bytes(8, "little") + bytes(32)
    m = matrix(data, ("x", "y")).model_copy(update=dict(format=fmt))
    raw = host.approve(host.signed_matrix("root", data, m)).encode()
    proof = host.api.admit(raw, END)
    assert proof.audits[0].compatible()
    assert proof.refusal == ("COUNT_ANCESTRY" if fmt == "f64" else None)


@pytest.mark.parametrize("field", ["values", "pointers", "indices"])
def test_reconstruction_before_zero_elision(tmp_path: Path, field: str) -> None:
    from devharness.bio.measurement_v3.blocks import Block
    from devharness.bio.measurement_v3.verify import row_values

    root = Host(tmp_path).root("source", (0, 0), ("x",))
    enum = h5py.enum_dtype({"off": 0, "on": 1}, basetype="u1")
    block = Block(
        0,
        1,
        np.array([0], dtype=enum if field == "values" else "u1"),
        np.array([0, 1], dtype=enum if field == "pointers" else "u1"),
        np.array([0], dtype=enum if field == "indices" else "u1"),
    )
    with pytest.raises(Refusal, match="INVALID_SCHEMA"):
        list(row_values(root, 0, lambda node, index: block))


@pytest.mark.parametrize("scale", ["effective_length", "counts", "normalized"])
def test_positive_length_scale(tmp_path: Path, scale: str) -> None:
    host = Host(tmp_path)
    data = BytesIO()
    with h5py.File(data, "w") as f:
        f["X"] = np.ones((2, 2))
        f["X"].attrs["scale"] = scale
    raw = data.getvalue()
    host.stage(raw)
    m = matrix(raw, ("x", "y")).model_copy(update=dict(format="h5ad"))
    root = host.root("root", (0, 1, 0, 1), ("x", "y")).model_copy(update=dict(lengths=m))
    proof = host.api.admit(host.approve(root).encode(), END)
    assert proof.refusal == (None if scale == "effective_length" else "KEY_MISMATCH")


def annotated(fmt: str, name: str, value: object) -> bytes:
    if fmt == "h5ad":
        stream = BytesIO(sparse_bytes("h5ad", False, False))
        with h5py.File(stream, "r+") as f:
            f["X"] = [[0, 1], [1, 0]]
            f[f"uns/{name}"] = value
        return stream.getvalue()
    stream = BytesIO()
    with (
        ZipFile(BytesIO(sparse_bytes("zarr2-zip", False, False))) as original,
        ZipFile(stream, "w") as z,
    ):
        for key in original.namelist():
            z.writestr(key, original.read(key))
            z.writestr(key.replace("layers/raw", "X"), original.read(key))
        path = f"uns/{name}/.zattrs"
        if fmt == "consolidated":
            z.writestr(
                ".zmetadata", json.dumps({"zarr_consolidated_format": 1, "metadata": {path: {}}})
            )
        else:
            z.writestr(path, "{}")
    return stream.getvalue()


@pytest.mark.parametrize("fmt", ["h5ad", "zarr2-zip", "consolidated"])
@pytest.mark.parametrize(
    "name", ["logical_type", "categories", "imputed", "normalized", "rounded", "notes"]
)
@pytest.mark.parametrize("layer", ["X", "raw"])
def test_uns_children(tmp_path: Path, fmt: str, name: str, layer: str) -> None:
    data = annotated(fmt, name, "categorical" if name == "logical_type" else True)
    signed(
        Host(tmp_path),
        data,
        "h5ad" if fmt == "h5ad" else "zarr2-zip",
        name == "notes" or layer == "raw",
        layer,
    )


@pytest.mark.parametrize("fmt", ["h5ad", "zarr2-zip", "consolidated", "parquet"])
@pytest.mark.parametrize("logical", ["int64", "float64"])
def test_declared_value_dtype(tmp_path: Path, fmt: str, logical: str) -> None:
    stream = BytesIO()
    if fmt == "h5ad":
        stream = BytesIO(sparse_bytes(fmt, False, False))
        with h5py.File(stream, "r+") as f:
            f["layers/raw"].attrs["logical_type"] = logical
    elif fmt == "parquet":
        table = pa.table({"b": [0, 1], "a": [1, 0]})
        pq.write_table(table.replace_schema_metadata({"logical_type": logical}), stream)
    else:
        with (
            ZipFile(BytesIO(sparse_bytes("zarr2-zip", False, False))) as src,
            ZipFile(stream, "w") as z,
        ):
            path = "layers/raw/.zattrs"
            meta = json.loads(src.read(path)) | {"logical_type": logical}
            for key in src.namelist():
                z.writestr(
                    key,
                    json.dumps(meta) if key == path and fmt != "consolidated" else src.read(key),
                )
            if fmt == "consolidated":
                z.writestr(
                    ".zmetadata",
                    json.dumps({"zarr_consolidated_format": 1, "metadata": {path: meta}}),
                )
    signed(
        Host(tmp_path),
        stream.getvalue(),
        "zarr2-zip" if fmt == "consolidated" else fmt,
        logical == "int64",
        "X" if fmt == "parquet" else "raw",
    )
