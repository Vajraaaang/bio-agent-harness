"""Signed fixture regressions for contradictory metadata and mislabelled sums."""

import json
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile

import h5py
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from devharness.bio.measurement_v3.model import Node
from devharness.custody.v3.codec import Refusal

from ..t03.fixtures import END
from .test_admission import Host, derived, group, matrix
from .test_blocks import sparse_bytes


def check(host: Host, raw: bytes, fmt: str, layer: str, tainted: bool) -> None:
    spec = matrix(raw, ("x", "y")).model_copy(update=dict(format=fmt, layer=layer))
    plan = host.approve(host.signed_matrix("root", raw, spec))
    proof = host.api.admit(plan.encode(), END)
    assert proof.refusal == ("COUNT_ANCESTRY" if tainted else None)
    (audit,) = proof.audits
    assert audit.compatible() and audit.transformed is tainted
    assert host.api.historical(1) == (plan, proof)
    if tainted:
        with pytest.raises(Refusal), host.api.pages(1, plan.encode()):
            pytest.fail("tainted result was reused")


@pytest.mark.parametrize("col", [False, True])
@pytest.mark.parametrize(
    "scope", ["X/data", "layers/raw/data", "layers", "uns", "layers/raw", "/", "clean"]
)
def test_hdf_metadata(tmp_path: Path, col: bool, scope: str) -> None:
    stream = BytesIO(sparse_bytes("h5ad", col, False))
    layer = "X" if scope in ("X/data", "uns") else "raw"
    with h5py.File(stream, "r+") as f:
        f.copy("layers/raw", "X")
        f.create_group("uns")
        if scope == "clean":
            f["X/data"].attrs["scale"] = "normalized"
            f["layers/raw/data"].attrs["representation"] = "counts"
        else:
            f[scope].attrs["transformation"] = "rounded"
    check(Host(tmp_path), stream.getvalue(), "h5ad", layer, scope != "clean")


@pytest.mark.parametrize("col", [False, True])
@pytest.mark.parametrize(
    "scope", ["X/data", "layers/raw/data", "layers", "uns", "consolidated", "clean"]
)
def test_zarr_metadata(tmp_path: Path, col: bool, scope: str) -> None:
    stream = BytesIO()
    layer = "X" if scope in ("X/data", "uns") else "raw"
    with ZipFile(BytesIO(sparse_bytes("zarr2-zip", col, False))) as src, ZipFile(stream, "w") as z:
        for item in src.namelist():
            for prefix in ("X", "layers/raw"):
                z.writestr(item.replace("layers/raw", prefix), src.read(item))
        attrs = {"representation": "imputed"}
        if scope == "consolidated":
            z.writestr(
                ".zmetadata",
                json.dumps(
                    {"zarr_consolidated_format": 1, "metadata": {"layers/raw/data/.zattrs": attrs}}
                ),
            )
        elif scope == "clean":
            z.writestr("X/data/.zattrs", json.dumps(attrs))
            z.writestr("layers/raw/data/.zattrs", json.dumps({"scale": "counts"}))
        else:
            z.writestr(scope + "/.zattrs", json.dumps(attrs))
    check(Host(tmp_path), stream.getvalue(), "zarr2-zip", layer, scope != "clean")


@pytest.mark.parametrize("scope", ["schema", "footer", "field", "clean"])
def test_parquet_metadata(tmp_path: Path, scope: str) -> None:
    data = BytesIO()
    field_meta = {b"representation": b"imputed" if scope == "field" else b"raw"}
    schema = pa.schema(
        [pa.field("b", pa.int64()), pa.field("a", pa.int64(), metadata=field_meta)],
        metadata={b"scale": b"normalized" if scope == "schema" else b"counts"},
    )
    with pq.ParquetWriter(data, schema) as writer:
        writer.write_table(pa.table([[1, 2], [3, 4]], schema=schema), row_group_size=1)
        if scope == "footer":
            writer.add_key_value_metadata({"transformation": "rounded"})
    check(Host(tmp_path), data.getvalue(), "parquet", "X", scope != "clean")


def relabel(node: Node, field: str, value: str | None) -> Node:
    (row,) = node.metadata
    return node.model_copy(update=dict(metadata=(row.model_copy(update={field: value}),)))


@pytest.mark.parametrize("field", ["specimen", "batch"])
@pytest.mark.parametrize(
    "labels", [("A", "B", "C"), ("A", "B", "A"), ("A", "A", "C"), ("A", "A", "A")]
)
def test_sum_lineage(tmp_path: Path, field: str, labels: tuple[str, str, str]) -> None:
    host = Host(tmp_path)
    a = host.root("left", (2, 3), ("x",))
    b = host.root("right", (4, 6), ("y",))
    c = derived(host.root("total", (6, 9), ("z",)), group("z", ("left", "x"), ("right", "y")))
    plan = host.approve(
        *(relabel(n, field, value) for n, value in zip((a, b, c), labels, strict=True))
    )
    proof = host.api.admit(plan.encode(), END)
    assert proof.refusal == (None if len(set(labels)) == 1 else "UNIT_UNVERIFIED")
    assert all(a.compatible() for a in proof.audits)


@pytest.mark.parametrize("prior", ["measurement.proof/1", "measurement.proof/2"])
def test_historical_proof_is_not_current(tmp_path: Path, prior: str) -> None:
    from devharness.runtime.storage.admission import STREAM, Receipt

    host = Host(tmp_path)
    plan = host.approve(host.root("root", (1, 2), ("x",)))
    raw = plan.encode()
    proof = host.api.admit(raw, END)
    assert proof.refusal is None and proof.version == "measurement.proof/3"
    old = proof.model_copy(update={"version": prior})
    host.stage(old.encode())
    receipt = Receipt(
        manifest=plan.digest(),
        manifest_length=len(raw),
        proof=old.digest(),
        length=len(old.encode()),
        refusal=None,
    )
    host.store.domain_compare_exchange(host.policy.principal.actor, STREAM, 1, receipt.encode())
    assert host.api.historical(2) == (plan, old)
    with pytest.raises(Refusal, match="UNKNOWN_VERSION"), host.api.pages(2, raw):
        pytest.fail("historical admission reused")
    with host.api.pages(1, raw) as page:
        assert page(0, 1)[0].values.tolist() == [[1, 2]]


@pytest.mark.parametrize("labels", [("A", None, None), (None, None, "A"), ("A", "A", None)])
def test_missing_batch_is_not_a_wildcard(tmp_path: Path, labels: tuple[str | None, ...]) -> None:
    host = Host(tmp_path)
    a = host.root("left", (2, 3), ("x",))
    b = host.root("right", (4, 6), ("y",))
    c = derived(host.root("total", (6, 9), ("z",)), group("z", ("left", "x"), ("right", "y")))
    plan = host.approve(*(relabel(n, "batch", v) for n, v in zip((a, b, c), labels, strict=True)))
    assert host.api.admit(plan.encode(), END).refusal == "UNIT_UNVERIFIED"


@pytest.mark.parametrize("output", [None, "unrelated"])
def test_aggregate_aliquots(tmp_path: Path, output: str | None) -> None:
    host = Host(tmp_path)
    a = relabel(host.root("left", (2, 3), ("x",)), "aliquot", "A")
    b = relabel(host.root("right", (4, 6), ("y",)), "aliquot", "B")
    c = derived(host.root("total", (6, 9), ("z",)), group("z", ("left", "x"), ("right", "y")))
    plan = host.approve(a, b, relabel(c, "aliquot", output))
    assert host.api.admit(plan.encode(), END).refusal == (
        None if output is None else "UNIT_UNVERIFIED"
    )
