"""Signed, numerically identical fixtures for P1-13 and P2-03."""

from dataclasses import replace
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

import h5py
import numpy as np
import pytest

from devharness.bio.measurement_v3.logical import Declarations
from devharness.bio.measurement_v3.model import Node, Plan
from devharness.custody.v3.codec import Refusal
from devharness.runtime.storage import Cache, Counts, Source

from ..contracts.make_vectors import uid
from ..t03.fixtures import END
from ..t10.test_storage import current, semantics
from .test_admission import BLOCK, UNIT, Host, derived, group, matrix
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
