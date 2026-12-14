"""Equal zero/one values do not erase a signed source's logical type."""

import json
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import h5py
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from devharness.custody.v3.codec import Refusal

from ..t03.fixtures import END
from .test_admission import Host, matrix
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
