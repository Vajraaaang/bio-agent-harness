"""Signed fixture regressions for contradictory metadata and mislabelled sums."""

import json
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from struct import pack
from unittest.mock import patch
from zipfile import ZipFile

import h5py
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from devharness.bio.measurement_v3.blocks import Block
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


@pytest.mark.parametrize(
    "prior", ["measurement.proof/1", "measurement.proof/2", "measurement.proof/3"]
)
def test_historical_proof_is_not_current(tmp_path: Path, prior: str) -> None:
    from devharness.runtime.storage.admission import STREAM, Receipt

    host = Host(tmp_path)
    plan = host.approve(host.root("root", (1, 2), ("x",)))
    raw = plan.encode()
    proof = host.api.admit(raw, END)
    assert proof.refusal is None and proof.version == "measurement.proof/4"
    assert proof.audits[0].logical_dtype == "uint64"
    audit = proof.audits[0].model_copy(update=dict(logical_dtype=None))
    old = proof.model_copy(update={"version": prior, "audits": (audit,)})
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
    assert host.api.historical(2)[1].encode() == proof.encode().replace(
        b"measurement.proof/4", prior.encode()
    ).replace(b'"logical_dtype":"uint64",', b"")
    assert next(host.api.history(1))[1].encode() == receipt.encode()
    with pytest.raises(Refusal, match="UNKNOWN_VERSION"), host.api.pages(2, raw):
        pytest.fail("historical admission reused")
    with host.api.pages(1, raw) as page:
        assert page(0, 1)[0].values.tolist() == [[1, 2]]
    refreshed = host.api.admit(raw, END)
    assert refreshed == proof and refreshed.digest() != old.digest()
    with host.api.pages(3, raw) as page:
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


def test_ambiguous_old_mismatch_survives_reinspection(tmp_path: Path) -> None:
    from devharness.runtime.storage.admission import STREAM, Receipt

    host = Host(tmp_path)
    plan = host.approve(host.root("root", (0, 0), ("x",)))
    raw = plan.encode()
    reference = host.api.admit(raw, END)
    old = reference.model_copy(
        update=dict(
            version="measurement.proof/3", audits=(), signed_sources=(), refusal="INPUT_MISMATCH"
        )
    )
    host.stage(old.encode())
    receipt = Receipt(
        manifest=plan.digest(),
        manifest_length=len(raw),
        proof=old.digest(),
        length=len(old.encode()),
        refusal="INPUT_MISMATCH",
    )
    host.store.domain_compare_exchange(host.policy.principal.actor, STREAM, 1, receipt.encode())
    with pytest.raises(Refusal), host.api.pages(2, raw):
        pytest.fail("served historical refusal")
    fresh = host.api.admit(raw, END)
    assert fresh.version == "measurement.proof/4" and fresh.refusal is None
    assert host.api.historical(2) == (plan, old)
    assert host.api.historical(2)[1].encode() == old.encode()
    assert host.api.historical(3) == (plan, fresh)
    assert not list(host.api.incidents())


@pytest.mark.parametrize(
    "role", ["parent", "manifest", "binding", "source", "lengths", "target", "proof"]
)
@pytest.mark.parametrize("when", ["before", "between", "during"])
def test_retained_closure(tmp_path: Path, role: str, when: str) -> None:
    from devharness.runtime.storage import admission

    host = Host(tmp_path)
    values = pack("<3Q", 1, 10, 20)
    host.stage(values)
    a = host.root("left", (2, 3), ("x",)).model_copy(update=dict(lengths=matrix(values, ("x",))))
    b = host.root("right", (4, 6), ("y",))
    c = derived(host.root("total", (6, 9), ("z",)), group("z", ("left", "x"), ("right", "y")))
    plan = host.approve(a, b, c)
    raw = plan.encode()
    proof = host.api.admit(raw, END)
    assert proof.refusal is None and proof.authority and a.lengths
    receipt = next(host.api.history())[1]
    keys = dict(
        parent=a.matrix.content,
        manifest=plan.digest(),
        binding=proof.authority,
        source=sha256(host.sources["right"]).hexdigest(),
        lengths=a.lengths.content,
        target=c.matrix.content,
        proof=proof.digest(),
    )
    source = host.store.objects.path / keys[role]

    def alter() -> None:
        source.chmod(0o600)
        source.write_bytes(bytes(source.stat().st_size))
        source.chmod(0o400)

    if when == "before":
        alter()
    with pytest.raises(Refusal, match="INPUT_MISMATCH|FORBIDDEN"), host.api.pages(1, raw) as read:
        assert when != "before"
        assert read(0, 1)[0].values.tolist() == [[6, 9]]
        if when == "between":
            alter()
            read(0, 1)
        else:
            result = read(0, 1)

            def late(*args: object) -> tuple[Block, ...]:
                alter()
                return result

            with patch.object(admission, "blocks", side_effect=late):
                read(0, 1)
        pytest.fail("returned a page after a retained input changed")
    assert next(host.api.history())[1].encode() == receipt.encode()
    if role not in ("manifest", "proof"):
        assert host.api.historical(1)[1] == proof


def test_one_verification_per_retained_digest(tmp_path: Path) -> None:
    host = Host(tmp_path)
    plan = host.approve(host.root("root", (0, 1, 1, 0), ("x", "y")))
    proof = host.api.admit(plan.encode(), END)
    objects = host.store.objects
    with patch.object(objects, "verify", wraps=objects.verify) as verify:
        with host.api.pages(1, plan.encode()) as read:
            for i in range(10):
                assert read(i % 2, 1)[0].values.tolist() == [[i % 2, 1 - i % 2]]
    expected = {
        proof.manifest,
        proof.digest(),
        proof.authority,
        plan.nodes[0].matrix.content,
        sha256(host.sources["root"]).hexdigest(),
    }
    assert {call.args[0] for call in verify.call_args_list} == expected
    assert verify.call_count == len(expected)


def test_historical_enum_requires_full_reinspection(tmp_path: Path) -> None:
    from devharness.bio.measurement_v3.model import align
    from devharness.bio.measurement_v3.verify import Audit
    from devharness.runtime.storage.admission import STREAM, Proof, Receipt, fingerprint, origin

    from .test_logical import hdf

    host = Host(tmp_path)
    data = hdf("dense", "data", "enum")
    spec = matrix(data, ("x", "y")).model_copy(update=dict(format="h5ad"))
    node = host.signed_matrix("root", data, spec)
    plan = host.approve(node)
    # Model the old quantitative screen on the enum's backing bytes.
    audit = Audit(
        inspected=4,
        integer=True,
        nonnegative=True,
        finite=True,
        overflow=False,
        exact_storage=True,
        positive=False,
        transposed=False,
        transformed=False,
    )
    old = Proof(
        version="measurement.proof/3",
        manifest=plan.digest(),
        authority=fingerprint(host.binding),
        audits=(audit,),
        alignments=(align(node),),
        signed_sources=(origin(host.policy, node, host.sources["root"]),),
        refusal=None,
    )
    receipt = Receipt(
        manifest=plan.digest(),
        manifest_length=len(plan.encode()),
        proof=old.digest(),
        length=len(old.encode()),
        refusal=None,
    )
    host.stage(plan.encode())
    host.stage(old.encode())
    host.store.domain_compare_exchange(host.policy.principal.actor, STREAM, 0, receipt.encode())
    with pytest.raises(Refusal, match="UNKNOWN_VERSION"), host.api.pages(1, plan.encode()):
        pytest.fail("served historical enum")
    result = host.api.admit(plan.encode(), END)
    assert result.version == "measurement.proof/4" and result.refusal == "INVALID_SCHEMA"
    assert host.api.historical(1)[1].encode() == old.encode()
    assert host.api.historical(2) == (plan, result)
    with pytest.raises(Refusal), host.api.pages(2, plan.encode()):
        pytest.fail("served rejected enum")
