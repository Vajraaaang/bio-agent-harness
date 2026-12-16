"""Signed, numerically identical fixtures for P1-13 and P2-03."""

import json
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from unittest.mock import patch
from zipfile import ZipFile

import h5py
import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from devharness.bio.measurement_v3.logical import Declarations
from devharness.bio.measurement_v3.model import Node, Plan
from devharness.custody.v3.codec import Refusal
from devharness.runtime.storage import Cache, Counts, Source

from ..contracts.make_vectors import uid
from ..t03.fixtures import END
from ..t10.test_storage import current, semantics
from .test_admission import BLOCK, UNIT, Host, derived, group, matrix
from .test_blocks import sparse_bytes
from .test_corrections import check
from .test_interruption import reopen
from .test_logical import annotated


@pytest.mark.parametrize("fmt", ["h5ad", "zarr2-zip", "consolidated"])
@pytest.mark.parametrize(
    "name",
    [
        "ComBat",
        "SCT",
        "tpm",
        "cpm",
        "tmm",
        "rle",
        "vst",
        "harmony",
        "devharness_transform/transformation",
        "notes",
    ],
)
@pytest.mark.parametrize("layer", ["X", "raw"])
def test_scoped_uns(tmp_path: Path, fmt: str, name: str, layer: str) -> None:
    data = annotated(fmt, name, "log1p")
    check(
        Host(tmp_path),
        data,
        "h5ad" if fmt == "h5ad" else "zarr2-zip",
        layer,
        layer == "X" and name != "notes",
    )


def dense(values: list[list[int]], marker: str) -> bytes:
    buf = BytesIO()
    with h5py.File(buf, "w") as f:
        f["X"] = np.array(values, dtype="<u8")
        f["X"].attrs["scale"] = "counts"
        f["X"].attrs[marker] = True
    return buf.getvalue()


def branches(h: Host, conflict: str) -> Plan:
    def node(name: str, key: str, values: list[int]) -> Node:
        raw = dense([values], "sct" if name == conflict else "notes")
        return h.signed_matrix(
            name, raw, matrix(raw, (key,)).model_copy(update=dict(format="h5ad"))
        )

    def copy(name: str, key: str, values: list[int]) -> Node:
        return node(name, key, values).model_copy(
            update=dict(
                operation="copy",
                kind="count_preserving_aggregate",
                attestation=None,
                source=None,
                parents=(key,),
                groups=(group(key, (key, key)),),
            )
        )

    total = derived(node("total", "z", [4, 3]), group("z", ("left", "x"), ("right", "y")))
    return h.approve(
        node("x", "x", [0, 3]),
        node("y", "y", [4, 0]),
        copy("left", "x", [0, 3]),
        copy("right", "y", [4, 0]),
        total,
    )


@pytest.mark.parametrize("conflict", ["", "x", "y", "left", "right", "total"])
def test_signed_branches(tmp_path: Path, conflict: str) -> None:
    h = Host(tmp_path)
    plan = branches(h, conflict)
    proof = h.api.admit(plan.encode(), END)
    assert proof.refusal == ("COUNT_ANCESTRY" if conflict else None)
    assert all(
        a.compatible() and a.transformed == (n.name == conflict)
        for n, a in zip(plan.nodes, proof.audits, strict=True)
    )
    if not conflict:
        with h.api.pages(1, plan.encode()) as read:
            assert read(0, 1)[0].values.tolist() == [[4, 3]]


@pytest.mark.parametrize("conflict", ["", "y", "left", "total"])
def test_proof_four_reinspection(tmp_path: Path, conflict: str) -> None:
    h = Host(tmp_path)
    plan = branches(h, conflict)
    target = plan.nodes[-1].matrix
    # Reproduce the old blind spot only while creating a genuine signed history and cache.
    with patch.object(Declarations, "metadata", return_value=False):
        old = h.api.admit(plan.encode(), END)
        assert old.version == "measurement.proof/4" and old.refusal is None
        src = Source(
            id=uid(11),
            content=target.content,
            size=target.size,
            counts=Counts(revision=1, manifest=plan.digest(), proof=old.digest()),
        )
        c, scope = current(h, src)
        cache = Cache(c, h.api)
        assert cache.reduce(scope, src, semantics(), uid(81)).sums == (3, 4)
    original = h.store.domain_read("offline.reductions.v1")
    api = reopen(h)
    if conflict:
        with pytest.raises(Refusal, match="COUNT_ANCESTRY"), api.pages(1, plan.encode()):
            pytest.fail("historical approval supplied current pages")
        for request in (81, 82):
            with pytest.raises(Refusal, match="COUNT_ANCESTRY"):
                cache.reduce(scope, src, semantics(), uid(request))
        assert h.store.domain_read("offline.reductions.v1") == original
    else:
        with api.pages(1, plan.encode()) as read:
            assert read(0, 1)[0].values.tolist() == [[4, 3]]
        assert cache.reduce(scope, src, semantics(), uid(82)).hit
    assert api.admit(plan.encode(), END).refusal == ("COUNT_ANCESTRY" if conflict else None)
    assert api.historical(1)[1].encode() == old.encode()


@pytest.mark.parametrize("shared", [False, True])
def test_library_scope(tmp_path: Path, shared: bool) -> None:
    h = Host(tmp_path)
    keys = ("L:1", "L:2" if shared else "M:1")
    root = h.root("r", (0, 3, 4, 0), keys)
    units = (UNIT, uid(713))
    blocks = (BLOCK, uid(714))
    rows = tuple(
        row.model_copy(
            update=dict(
                unit=units[i], block=blocks[i], specimen=key, library=key[0], barcode=key[-1]
            )
        )
        for i, (key, row) in enumerate(zip(keys, reversed(root.metadata), strict=True))
    )
    plan = h.approve(root.model_copy(update=dict(metadata=rows)))
    assert h.binding and h.binding.cohort
    h.binding = replace(
        h.binding, cohort=replace(h.binding.cohort, units=units, relationships=blocks)
    )
    assert h.api.admit(plan.encode(), END).refusal == ("UNIT_UNVERIFIED" if shared else None)


def chunk_metadata(key: bytes, value: bytes) -> bytes:
    """Place a single declaration on the final column chunk of a fixed tiny file."""
    out = BytesIO()
    pq.write_table(
        pa.table({"b": [0, 4], "a": [3, 0]}),
        out,
        row_group_size=1,
        write_statistics=False,
        compression=None,
        store_schema=False,
    )
    data = out.getvalue()
    size = int.from_bytes(data[-8:-4], "little")
    footer = data[-8 - size : -8]
    # Compact Thrift ColumnMetaData fields 3–7 for 'a', then field 9.
    # Insert field 8 (list of one KeyValue), reducing field 9's delta by one.
    prefix = bytes.fromhex("1801611500160216641664")
    offset = footer.rindex(prefix) + len(prefix)
    assert footer[offset] == 0x26

    def string(raw: bytes) -> bytes:
        assert len(raw) < 128
        return bytes([0x18, len(raw)]) + raw

    entry = b"\x19\x1c" + string(key) + string(value) + b"\x00\x16"
    footer = footer[:offset] + entry + footer[offset + 1 :]
    result = data[: -size - 8] + footer + len(footer).to_bytes(4, "little") + b"PAR1"
    pf = pq.ParquetFile(BytesIO(result))
    assert pf.metadata.row_group(1).column(1).metadata == {key: value}
    assert pf.read().to_pydict() == {"b": [0, 4], "a": [3, 0]}
    return result


@pytest.mark.parametrize(
    "key,value",
    [
        (b"scale", b"normalized"),
        (b"transformation", b"log1p"),
        (b"sct", b"true"),
        (b"notes", b"tpm"),
    ],
)
def test_last_chunk(tmp_path: Path, key: bytes, value: bytes) -> None:
    check(Host(tmp_path), chunk_metadata(key, value), "parquet", "X", key != b"notes")


@pytest.mark.parametrize("conflict", [False, True])
def test_historical_lengths(tmp_path: Path, conflict: bool) -> None:
    h = Host(tmp_path)
    out = BytesIO()
    with h5py.File(out, "w") as f:
        f["X"] = [[10, 20]]
        f["X"].attrs["scale"] = "effective_length"
        f["X"].attrs["vst" if conflict else "notes"] = "normalized"
    data = out.getvalue()
    h.stage(data)
    lengths = matrix(data, ("x",)).model_copy(update=dict(format="h5ad"))
    plan = h.approve(h.root("r", (0, 3), ("x",)).model_copy(update=dict(lengths=lengths)))
    with patch.object(Declarations, "metadata", return_value=False):
        prior = h.api.admit(plan.encode(), END)
    assert prior.refusal is None
    if conflict:
        with pytest.raises(Refusal, match="KEY_MISMATCH"), h.api.pages(1, plan.encode()):
            pytest.fail("reused ambiguous lengths")
    else:
        with h.api.pages(1, plan.encode()) as read:
            assert read(0, 1)[0].values.tolist() == [[0, 3]]
    assert h.api.admit(plan.encode(), END).refusal == ("KEY_MISMATCH" if conflict else None)
    assert h.api.historical(1)[1].encode() == prior.encode()


def test_interrupted_current_check(tmp_path: Path) -> None:
    h = Host(tmp_path)
    plan = branches(h, "")
    proof = h.api.admit(plan.encode(), END)
    assert proof.refusal is None
    with patch.object(Declarations, "metadata", side_effect=InterruptedError):
        with pytest.raises(InterruptedError), h.api.pages(1, plan.encode()):
            pytest.fail("interrupted inspection served a page")
        with pytest.raises(InterruptedError):
            h.api.admit(plan.encode(), END)
    api = reopen(h)
    assert len(list(api.history())) == 1
    assert next(api.incidents())[1].failure == "interrupted"
    assert api.historical(1)[1].encode() == proof.encode()
    with api.pages(1, plan.encode()) as read:
        assert read(0, 1)[0].values.tolist() == [[4, 3]]


@pytest.mark.parametrize("fmt", ["h5ad", "zarr2-zip", "consolidated", "parquet"])
@pytest.mark.parametrize(
    "marker", ["notes", "RLE", "ComBat", "log1p_cpm", "measurement_class", "is_normalised"]
)
def test_selected_values(tmp_path: Path, fmt: str, marker: str) -> None:
    attrs = {marker: "normalized"}
    if fmt == "h5ad":
        data = BytesIO(sparse_bytes(fmt, False, False))
        with h5py.File(data, "r+") as f:
            f["layers/raw/data"].attrs.update(attrs)
    elif fmt == "parquet":
        data = BytesIO()
        table = pa.table({"b": [0, 4], "a": [3, 0]}).replace_schema_metadata(attrs)
        with pq.ParquetWriter(data, table.schema) as writer:
            writer.write_table(table)
            # Footer overrides cannot erase the embedded Arrow declaration.
            writer.add_key_value_metadata({marker: "counts"})
    else:
        data = BytesIO(sparse_bytes("zarr2-zip", False, False))
        with ZipFile(data, "a") as z:
            path = "layers/raw/data/.zattrs"
            if fmt == "consolidated":
                z.writestr(
                    ".zmetadata",
                    json.dumps({"zarr_consolidated_format": 1, "metadata": {path: attrs}}),
                )
            else:
                z.writestr(path, json.dumps(attrs))
    check(
        Host(tmp_path),
        data.getvalue(),
        "zarr2-zip" if fmt == "consolidated" else fmt,
        "X" if fmt == "parquet" else "raw",
        marker != "notes",
    )


def test_current_signed_closure(tmp_path: Path) -> None:
    h = Host(tmp_path)
    plan = branches(h, "")
    with patch("devharness.runtime.storage.admission.authorize", return_value=()):
        incomplete = h.api.admit(plan.encode(), END)
    assert incomplete.refusal is None and not incomplete.signed_sources
    with pytest.raises(Refusal, match="COUNT_ANCESTRY"), h.api.pages(1, plan.encode()):
        pytest.fail("served an incomplete signed closure")
    current_proof = h.api.admit(plan.encode(), END)
    assert len(current_proof.signed_sources) == 2 and current_proof.refusal is None
    assert h.api.historical(1)[1].encode() == incomplete.encode()


@pytest.mark.parametrize("flag", ["is_normalised", "is_normalized"])
@pytest.mark.parametrize("value", [True, False])
def test_normalization_flags(tmp_path: Path, flag: str, value: bool) -> None:
    stream = BytesIO()
    with h5py.File(stream, "w") as f:
        f["X"] = [[0, 3], [4, 0]]
        f["X"].attrs[flag] = value
        f["X"].attrs["representation"] = "raw_integer_counts"
    check(Host(tmp_path), stream.getvalue(), "h5ad", "X", value)
