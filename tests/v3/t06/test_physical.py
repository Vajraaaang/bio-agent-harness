"""Signed HDF5 physical identity controls. The file is never modified after staging."""

from io import BytesIO
from pathlib import Path

import h5py
import pytest

from ..t03.fixtures import END
from .test_admission import Host, derived, group, matrix
from .test_blocks import sparse_bytes


def physical(mode: str, marker: bool, col: bool = False) -> bytes:
    stream = BytesIO(sparse_bytes("h5ad", col, False))
    with h5py.File(stream, "r+") as f:
        if mode.startswith("dense"):
            del f["layers/raw"]
            f["layers/raw"] = [[1, 2], [3, 0]]
        if mode in {"group", "dense"}:
            f["X"] = f["layers/raw"]
        elif mode == "layers":
            f["X"] = f["layers"]
        else:
            f.copy("layers/raw", "X")
            if mode == "data":
                del f["X/data"]
                f["X/data"] = f["layers/raw/data"]
        if marker:
            f.create_group("uns/log1p")
    return stream.getvalue()


@pytest.mark.parametrize(
    "mode,col",
    [(mode, False) for mode in ("group", "data", "dense", "layers", "copy", "dense_copy")]
    + [(mode, True) for mode in ("group", "data", "copy")],
)
def test_alias_marker(tmp_path: Path, mode: str, col: bool) -> None:
    host = Host(tmp_path)
    data = physical(mode, True, col)
    m = matrix(data, ("x", "y")).model_copy(update=dict(format="h5ad", layer="raw"))
    root = host.signed_matrix("root", data, m)
    proof = host.api.admit(host.approve(root).encode(), END)
    assert proof.audits[0].aliased is (not mode.endswith("copy"))
    assert proof.refusal == (None if mode.endswith("copy") else "COUNT_ANCESTRY")
    assert proof.audits[0].compatible()
    assert host.api.historical(1)[1] == proof


@pytest.mark.parametrize("mode", ["group", "data", "dense", "copy", "dense_copy"])
def test_physical_double_sum(tmp_path: Path, mode: str) -> None:
    host = Host(tmp_path)
    data = physical(mode, False)
    x = matrix(data, ("a", "b")).model_copy(update=dict(format="h5ad"))
    raw = x.model_copy(update=dict(layer="raw", observations=("c", "d")))
    left = host.signed_matrix("left", data, x)
    right = host.signed_matrix("right", data, raw)
    total = derived(
        host.root("total", (2, 4, 6, 0), ("u", "v")),
        group("u", ("left", "a"), ("right", "c")),
        group("v", ("left", "b"), ("right", "d")),
    )
    proof = host.api.admit(host.approve(left, right, total).encode(), END)
    assert proof.audits[0].aliased is (not mode.endswith("copy"))
    assert proof.refusal == (None if mode.endswith("copy") else "COUNT_ANCESTRY")
    assert all(a.compatible() for a in proof.audits)
