import json
from io import BytesIO
from typing import Any
from zipfile import ZipFile

import h5py
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from devharness.bio.measurement_v3.blocks import blocks
from devharness.bio.measurement_v3.verify import scan
from devharness.custody.v3.codec import Refusal

from .test_admission import matrix


def sparse_bytes(fmt: str, col: bool, duplicate: bool) -> bytes:
    file = BytesIO()
    arrays = dict(data=[1, 2, 3], indices=[0, 0 if duplicate else 1, 0], indptr=[0, 2, 3])
    attrs = {"encoding-type": "csc_matrix" if col else "csr_matrix", "shape": [2, 2]}
    if fmt == "h5ad":
        with h5py.File(file, "w") as f:
            group = f.create_group("layers/raw")
            group.attrs.update(attrs)
            for key, values in arrays.items():
                group.create_dataset(key, data=values)
    else:
        with ZipFile(file, "w") as z:
            z.writestr("layers/raw/.zattrs", json.dumps(attrs))
            for key, values in arrays.items():
                prefix = f"layers/raw/{key}/"
                z.writestr(
                    prefix + ".zarray",
                    json.dumps(
                        dict(
                            zarr_format=2,
                            shape=[3],
                            chunks=[3],
                            dtype="<i8",
                            filters=None,
                            compressor=None,
                            order="C",
                            fill_value=0,
                        )
                    ),
                )
                z.writestr(prefix + "0", np.array(values, dtype="<i8").tobytes())
    return file.getvalue()


@pytest.mark.parametrize("fmt", ["h5ad", "zarr2-zip"])
@pytest.mark.parametrize("col", [True, False])
def test_coordinates(fmt: str, col: bool) -> None:
    raw = sparse_bytes(fmt, col, False)
    m = matrix(raw, ("x", "y")).model_copy(update=dict(format=fmt, layer="raw"))
    audit = scan(BytesIO(raw), m)
    assert audit.compatible() and audit.transposed == col and audit.inspected == 4
    (chunk,) = blocks(BytesIO(raw), m, 1, 2)
    assert chunk.values.tolist() == [3]
    with pytest.raises(Refusal, match="KEY_MISMATCH"):
        scan(BytesIO(sparse_bytes(fmt, col, True)), m)


def test_virtual_and_unwritten() -> None:
    for virtual in (True, False):
        f = BytesIO()
        with h5py.File(f, "w") as h:
            if virtual:
                layout = h5py.VirtualLayout(shape=(1, 2), dtype="i8")
                layout[:] = h5py.VirtualSource("missing.h5", "X", shape=(1, 2))
                h.create_virtual_dataset("X", layout)
            else:
                h.create_dataset("X", shape=(1, 2), dtype="i8", chunks=(1, 2))
        spec = matrix(f.getvalue(), ("x",)).model_copy(update=dict(format="h5ad"))
        with pytest.raises(Refusal, match="INPUT_MISMATCH"):
            scan(f, spec)


@pytest.mark.parametrize("last", [0.5, -1.0, float("nan"), float("inf"), float(2**64)])
def test_tail(last: float) -> None:
    n = 65537
    values = np.ones(n)
    values[-1] = last
    raw = n.to_bytes(8, "little") + values.tobytes()
    m = matrix(raw, tuple(map(str, range(n))), ("g",)).model_copy(update=dict(format="f64"))
    audit = scan(BytesIO(raw), m)
    assert audit.inspected == n and not audit.compatible()


class Meter(BytesIO):
    read_bytes = 0

    def read(self, size: int | None = -1) -> bytes:
        assert size is not None and 0 <= size <= 2**20
        data = super().read(size)
        self.read_bytes += len(data)
        return data


def test_million_rows() -> None:
    n = 1000000
    raw = n.to_bytes(8, "little") + np.arange(n, dtype="<u8").tobytes()
    stream = Meter(raw)
    m = matrix(raw, tuple(map(str, range(n))), ("g",))
    assert scan(stream, m).inspected == n
    assert stream.read_bytes == len(raw)
    for i in (0, 543210, n - 100) * 10:
        (result,) = blocks(stream, m, i, i + 100)
        assert result.values[:, 0].tolist() == list(range(i, i + 100))
    assert stream.read_bytes == len(raw) + 30 * 808


def test_parquet() -> None:
    data = BytesIO()
    pq.write_table(pa.table({"b": [0, 1, 2, 3], "a": [4, 5, 6, 7]}), data, row_group_size=2)
    m = matrix(data.getvalue(), ("w", "x", "y", "z")).model_copy(update=dict(format="parquet"))
    assert scan(data, m).compatible()
    (block,) = blocks(data, m, 2, 4)
    assert block.values.tolist() == [[2, 6], [3, 7]]
    with pytest.raises(Refusal):
        scan(data, m.model_copy(update=dict(features=("a", "b"))))


def test_embedded_labels() -> None:
    f = BytesIO()
    with h5py.File(f, "w") as h:
        h["X"] = np.array([[1, 2], [3, 4]])
        h["obs/_index"] = [b"x", b"y"]
        h["var/_index"] = [b"b", b"a"]
    spec = matrix(f.getvalue(), ("x", "y")).model_copy(update=dict(format="h5ad"))
    assert scan(f, spec).compatible()
    with pytest.raises(Refusal, match="KEY_MISMATCH"):
        scan(f, spec.model_copy(update=dict(observations=("y", "x"))))


def test_million_sparse_reads() -> None:
    n = 1000000
    f = BytesIO()
    with h5py.File(f, "w") as h:
        g = h.create_group("X")
        g.attrs.update({"encoding-type": "csr_matrix", "shape": [n, 2]})
        g["data"] = np.arange(n, dtype="<u8")
        g["indices"] = np.arange(n, dtype="<i4") % 2
        g["indptr"] = np.arange(n + 1, dtype="<i4")
    raw = f.getvalue()
    spec = matrix(raw, tuple(map(str, range(n)))).model_copy(update=dict(format="h5ad"))

    class Counted(BytesIO):
        total = 0

        def readinto(self, buffer: Any) -> int:
            assert not memoryview(buffer).readonly
            result = super().readinto(buffer)
            self.total += result
            return result

    stream = Counted(raw)
    assert scan(stream, spec).inspected == 2 * n
    assert 0 < stream.total < 2 * len(raw)
    before = stream.total
    for i in (0, 567890, n - 100) * 4:
        (block,) = blocks(stream, spec, i, i + 100)
        assert block.values.tolist() == list(range(i, i + 100))
    assert 0 < stream.total - before < 2**20
    print(
        "sparse input bytes",
        len(raw),
        "scan bytes",
        before,
        "12 pages bytes",
        stream.total - before,
    )


def test_integer_looking_transformed_layer() -> None:
    stream = BytesIO()
    with h5py.File(stream, "w") as f:
        f["X"] = np.array([[1, 2], [3, 4]])
        f["X"].attrs["transformation"] = "rounded"
    spec = matrix(stream.getvalue(), ("x", "y")).model_copy(update=dict(format="h5ad"))
    audit = scan(stream, spec)
    assert audit.compatible() and audit.transformed
