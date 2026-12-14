"""T01 history must distinguish a read failure from an adjudicated input."""

import asyncio
import errno
from concurrent.futures import CancelledError
from dataclasses import replace
from io import BytesIO
from pathlib import Path
from typing import BinaryIO
from unittest.mock import patch
from zipfile import BadZipFile

import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from devharness.bio.measurement_v3.model import Matrix
from devharness.bio.measurement_v3.verify import scan
from devharness.custody.v3.codec import Refusal
from devharness.custody.v3.store import Store
from devharness.runtime.storage.admission import Admission

from ..custody.fixtures import CODEC
from ..t03.fixtures import END
from .test_admission import Host, derived, group, matrix
from .test_blocks import sparse_bytes


def reopen(h: Host) -> Admission:
    store = Store.open(h.policy.root, CODEC, h.policy, retained=h.store.prefix())
    return Admission(store, h.policy, h)


def wrapped(outer: Exception, cause: BaseException) -> Exception:
    outer.__cause__ = cause
    return outer


@pytest.mark.parametrize(
    "error,kind",
    [
        (InterruptedError(), "interrupted"),
        (TimeoutError(), "timeout"),
        (OSError(errno.EIO, "I/O"), "io_error"),
        (PermissionError(), "io_error"),
        (RuntimeError("worker"), "failed"),
        (MemoryError(), "failed"),
        (KeyboardInterrupt(), "interrupted"),
        (asyncio.CancelledError(), "cancelled"),
        (CancelledError(), "cancelled"),
        (pa.ArrowCancelled("abort"), "cancelled"),
        (wrapped(ValueError("reader failed"), InterruptedError()), "interrupted"),
        (wrapped(BadZipFile(), wrapped(RuntimeError(), asyncio.CancelledError())), "cancelled"),
        (wrapped(pa.ArrowInvalid("bad"), TimeoutError()), "timeout"),
        (ExceptionGroup("reader", [OSError(), CancelledError()]), "cancelled"),
    ],
)
def test_inspection_failure(tmp_path: Path, error: BaseException, kind: str) -> None:
    h = Host(tmp_path)
    raw = h.approve(h.root("x", (0, 1), ("x",))).encode()
    with patch("devharness.runtime.storage.admission.inspect_matrix", side_effect=error):
        with pytest.raises(type(error)):
            h.api.admit(raw, END)
    api = reopen(h)
    assert not list(api.history())
    ((revision, incident),) = api.incidents()
    assert revision == 1 and incident.phase == "inspect" and incident.failure == kind
    assert incident.proposed_receipt is None and incident.proposed_revision is None
    assert b"reader failed" not in incident.encode()
    proof = api.admit(raw, END)
    assert proof.refusal is None and proof.manifest == incident.manifest
    assert list(api.incidents()) == [(1, incident)]
    assert len(list(api.history())) == 1


@pytest.mark.parametrize("fmt", ["h5ad", "parquet", "zarr2-zip", "u64"])
def test_corrupt_data_is_a_receipted_refusal(tmp_path: Path, fmt: str) -> None:
    h = Host(tmp_path)
    raw = b"bad"
    spec = matrix(raw, ("x", "y")).model_copy(update=dict(format=fmt))
    plan = h.approve(h.signed_matrix("root", raw, spec))
    proof = h.api.admit(plan.encode(), END)
    assert proof.refusal == ("INVALID_SCHEMA" if fmt == "u64" else "INPUT_MISMATCH")
    api = reopen(h)
    assert api.historical(1) == (plan, proof)
    assert not list(api.incidents())


def test_suppressed_cancellation_behind_refusal(tmp_path: Path) -> None:
    h = Host(tmp_path)
    plan = h.approve(h.root("x", (0, 1), ("x",)))

    def interrupted(*args: object, **kwargs: object) -> None:
        try:
            raise asyncio.CancelledError
        except asyncio.CancelledError:
            raise Refusal("INPUT_MISMATCH") from None

    with patch("devharness.runtime.storage.admission.inspect_matrix", side_effect=interrupted):
        with pytest.raises(RuntimeError, match="incomplete measurement"):
            h.api.admit(plan.encode(), END)
    api = reopen(h)
    assert not list(api.history())
    assert next(api.incidents())[1].failure == "cancelled"
    assert api.admit(plan.encode(), END).refusal is None


@pytest.mark.parametrize("fmt", ["h5ad", "parquet", "zarr2-zip", "u64"])
def test_decoder_interruption(tmp_path: Path, fmt: str) -> None:
    h = Host(tmp_path)
    layer = "X"
    if fmt == "parquet":
        buf = BytesIO()
        pq.write_table(pa.table({"b": [0, 1], "a": [1, 0]}), buf)
        data = buf.getvalue()
    elif fmt == "u64":
        data = (2).to_bytes(8, "little") + bytes(32)
    else:
        data = sparse_bytes(fmt, False, False)
        layer = "raw"
    spec = matrix(data, ("x", "y")).model_copy(update=dict(format=fmt, layer=layer))
    raw = h.approve(h.signed_matrix("root", data, spec)).encode()

    class Interrupted(BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            raise InterruptedError

        def readinto(self, target: object) -> int:
            raise InterruptedError

    def interrupt(file: BinaryIO, matrix: Matrix, *, lengths: bool) -> None:
        scan(Interrupted(data), matrix, lengths=lengths)

    with patch("devharness.runtime.storage.admission.scan", side_effect=interrupt):
        with pytest.raises((InterruptedError, BadZipFile)):
            h.api.admit(raw, END)
    api = reopen(h)
    assert not list(api.history())
    assert next(api.incidents())[1].failure == "interrupted"
    assert api.admit(raw, END).refusal is None


@pytest.mark.parametrize("point", ["resolve", "lengths", "blocks", "retain"])
def test_partial_attempt(tmp_path: Path, point: str) -> None:
    h = Host(tmp_path)
    left = h.root("left", (1, 1), ("x",))
    left = left.model_copy(update=dict(lengths=left.matrix))
    right = h.root("right", (2, 3), ("y",))
    out = derived(h.root("total", (3, 4), ("z",)), group("z", ("left", "x"), ("right", "y")))
    raw = h.approve(left, right, out).encode()
    from devharness.runtime.storage import admission

    error = wrapped(ValueError("read"), TimeoutError())
    target = {
        "resolve": patch.object(h, "resolve", side_effect=error),
        "lengths": patch.object(
            admission,
            "inspect_matrix",
            side_effect=[scan(BytesIO((1).to_bytes(8, "little") * 3), left.matrix), error],
        ),
        "blocks": patch.object(admission, "blocks", side_effect=error),
        "retain": patch.object(admission, "preserve", side_effect=error),
    }[point]
    with target, pytest.raises(ValueError, match="read"):
        h.api.admit(raw, END)
    api = reopen(h)
    assert not list(api.history())
    incident = next(api.incidents())[1]
    assert incident.phase == (point if point in ("resolve", "retain") else "inspect")
    assert incident.failure == "timeout"
    assert api.admit(raw, END).refusal is None
    assert api.historical(1)[0].encode() == raw


@pytest.mark.parametrize(
    "point",
    ["before_data_sync", "after_object_sync", "before_domain_commit", "after_domain_commit"],
)
@pytest.mark.parametrize("rejected", [True, False])
def test_receipt_boundary(tmp_path: Path, point: str, rejected: bool) -> None:
    h = Host(tmp_path)
    node = h.root("x", (0, 1), ("x",))
    if rejected:
        node = node.model_copy(update=dict(scale="rounded"))
    plan = h.approve(node)
    raw = plan.encode()
    fired = False

    def hook(step: str) -> None:
        nonlocal fired
        if not fired and step == point:
            fired = True
            raise InterruptedError

    prefix = h.store.prefix()
    store = Store.open(h.policy.root, CODEC, h.policy, retained=prefix, hook=hook)
    with pytest.raises(InterruptedError):
        Admission(store, h.policy, h).admit(raw, END)
    assert fired
    api = reopen(h)
    incident = next(api.incidents())[1]
    assert incident.manifest == plan.digest() and incident.failure == "interrupted"
    assert incident.phase == ("commit" if "domain" in point else "stage")
    if point == "after_domain_commit":
        ((revision, receipt),) = api.history()
        assert incident.proposed_revision == revision == 1
        assert incident.proposed_receipt == receipt.digest()
        assert api.historical(1)[0] == plan
    else:
        assert not list(api.history())
        assert api.admit(raw, END).manifest == plan.digest()
    old = api.historical(1)[1]
    assert old.refusal == ("COUNT_ANCESTRY" if rejected else None)
    later = replace(h.policy, time=lambda: "2032-01-01T00:00:00.000000Z")
    collector = Store.open(later.root, CODEC, later, retained=api.store.prefix())
    collector.collect(collector.prefix())
    again = Admission(Store.open(later.root, CODEC, later, retained=collector.prefix()), later, h)
    assert list(again.incidents()) == [(1, incident)]
    assert again.historical(1) == (plan, old) and len(list(again.history())) == 1
    again.store.objects.verify(node.matrix.content, node.matrix.size)


def test_journal_outage_preserves_failure(tmp_path: Path) -> None:
    h = Host(tmp_path)
    plan = h.approve(h.root("x", (0, 1), ("x",)))
    with (
        patch("devharness.runtime.storage.admission.inspect_matrix", side_effect=TimeoutError),
        patch.object(h.store, "domain_compare_exchange", side_effect=OSError(errno.EIO, "disk")),
        pytest.raises(TimeoutError) as failure,
    ):
        h.api.admit(plan.encode(), END)
    (note,) = failure.value.__notes__
    assert "unconfirmed" in note and plan.digest() in note and "timeout" in note
    api = reopen(h)
    assert not list(api.history()) and not list(api.incidents())
    assert api.admit(plan.encode(), END).refusal is None


@pytest.mark.parametrize("previous", [InterruptedError, TimeoutError, RuntimeError])
@pytest.mark.parametrize("fmt", ["rounded", "h5ad", "zarr2-zip", "parquet"])
def test_retry_inside_handler(tmp_path: Path, previous: type[Exception], fmt: str) -> None:
    h = Host(tmp_path)
    if fmt == "rounded":
        node = h.root("one", (0, 1), ("x",)).model_copy(update=dict(scale="rounded"))
    else:
        data = b"bad"
        spec = matrix(data, ("x",)).model_copy(update=dict(format=fmt))
        node = h.signed_matrix("one", data, spec)
    raw = h.approve(node).encode()
    try:
        with patch("devharness.runtime.storage.admission.inspect_matrix", side_effect=previous):
            h.api.admit(raw, END)
    except previous:
        proof = h.api.admit(raw, END)
    else:
        pytest.fail("first failure swallowed")
    assert proof.refusal == ("COUNT_ANCESTRY" if fmt == "rounded" else "INPUT_MISMATCH")
    api = reopen(h)
    assert len(list(api.incidents())) == len(list(api.history())) == 1
    assert api.historical(1)[1] == proof


@pytest.mark.parametrize("stop", [asyncio.CancelledError, KeyboardInterrupt])
def test_journal_cancelled(tmp_path: Path, stop: type[BaseException]) -> None:
    h = Host(tmp_path)
    plan = h.approve(h.root("root", (0, 1), ("x",)))
    original = TimeoutError("decoder")
    with (
        patch("devharness.runtime.storage.admission.inspect_matrix", side_effect=original),
        patch.object(h.store, "domain_compare_exchange", side_effect=stop),
        pytest.raises(stop) as failure,
    ):
        h.api.admit(plan.encode(), END)
    assert failure.value.__context__ is original
    (note,) = failure.value.__notes__
    assert "unconfirmed" in note and plan.digest() in note and "timeout" in note
    api = reopen(h)
    assert not list(api.history()) and not list(api.incidents())
    assert api.admit(plan.encode(), END).refusal is None


def test_explicit_failure_chain_inside_handler(tmp_path: Path) -> None:
    h = Host(tmp_path)
    raw = h.approve(h.root("x", (0, 1), ("x",))).encode()
    try:
        raise InterruptedError
    except InterruptedError as previous:
        # Explicit causes still count even when they name the ambient exception.
        error = wrapped(Refusal("INPUT_MISMATCH"), previous)
        with (
            patch("devharness.runtime.storage.admission.inspect_matrix", side_effect=error),
            pytest.raises(RuntimeError, match="incomplete measurement"),
        ):
            h.api.admit(raw, END)
    assert next(h.api.incidents())[1].failure == "interrupted"
    assert not list(h.api.history())
