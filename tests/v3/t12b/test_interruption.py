"""Analysis extends no authority. Interrupted measurements must remain retryable by the host."""

import asyncio
import errno
from collections.abc import Iterator
from concurrent.futures import CancelledError
from contextlib import contextmanager
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import BinaryIO
from unittest.mock import patch

import h5py
import pytest
from shapely.errors import GEOSException

from devharness.bio.estimands.evidence import DesignRefusal
from devharness.bio.measurement_v3.errors import operational
from devharness.bio.measurement_v3.model import Plan
from devharness.bio.methods.spatial import Snapshot, adapter, analyze, measurement
from devharness.custody.v3.codec import Refusal

from ..custody.fixtures import CODEC
from .fixtures import Live, experiment


def history(live: Live) -> tuple[object, ...]:
    api = live.host.api
    ((revision, receipt),) = api.history()
    assert revision == live.admission.revision and receipt.encode() == live.admission.receipt
    assert api.historical(revision)[1].encode() == live.admission.proof
    assert not list(api.incidents())
    return live.host.store.prefix(), revision, receipt


def wrapped(error: Exception, cause: BaseException) -> Exception:
    error.__cause__ = cause
    return error


@pytest.mark.parametrize(
    "path,layer,error,kind",
    [
        ("/obsm/spatial", "counts", InterruptedError(), "interrupted"),
        ("/obsm/spatial", "X", TimeoutError(), "timeout"),
        ("/layers/counts", "counts", OSError(errno.EIO, "loss"), "io_error"),
        ("/layers/counts", "X", OSError("unclassified"), "io_error"),
        ("/X", "X", InterruptedError(), "interrupted"),
        ("/X", "X", wrapped(ValueError(), asyncio.CancelledError()), "cancelled"),
        ("/X", "X", wrapped(KeyError(), TimeoutError()), "timeout"),
        ("/X", "X", OSError(errno.EIO, "(truncated file: disk)"), "io_error"),
        (
            "/X",
            "X",
            wrapped(OSError("(file signature not found)"), InterruptedError()),
            "interrupted",
        ),
        ("/X", "X", ExceptionGroup("worker", [CancelledError()]), "cancelled"),
    ],
)
def test_dataset_read_and_exact_retry(
    tmp_path: Path, path: str, layer: str, error: Exception, kind: str
) -> None:
    live = experiment(tmp_path, layer=layer)
    before = history(live)
    key = live.key
    reference = analyze(CODEC, live, key)
    read = h5py.Dataset.__getitem__

    def fault(dataset: h5py.Dataset, *args: object, **kwargs: object) -> object:
        if dataset.name == path:
            raise error
        return read(dataset, *args, **kwargs)

    try:
        with patch.object(h5py.Dataset, "__getitem__", fault):
            analyze(CODEC, live, key)
    except type(error) as failure:
        assert failure is error and operational(failure, None) == kind
        assert history(live) == before
        # The caller's active exception belongs to a previous attempt.
        assert analyze(CODEC, live, key) == reference
    else:
        pytest.fail("incomplete read returned an analysis")
    assert history(live) == before


@pytest.mark.parametrize("phase", ["open", "hash", "close"])
def test_descriptor_failure_is_not_decoder_evidence(tmp_path: Path, phase: str) -> None:
    live = experiment(tmp_path)
    before = history(live)
    fault = OSError("(file signature not found)")

    class FailedRead(BytesIO):
        def read(self, size: int | None = -1) -> bytes:
            raise fault

    @contextmanager
    def fail(snapshot: Snapshot) -> Iterator[BinaryIO]:
        if phase == "open":
            raise fault
        with original(snapshot) as file:
            yield FailedRead() if phase == "hash" else file
        if phase == "close":
            raise fault

    original = live.open
    with patch.object(live, "open", fail), pytest.raises(OSError) as caught:
        analyze(CODEC, live, live.key)
    assert caught.value is fault
    assert history(live) == before


@pytest.mark.parametrize(
    "stage,error",
    [
        ("coordinates", InterruptedError()),
        ("expression", TimeoutError()),
        ("masks", wrapped(OverflowError(), OSError(errno.EIO, "lost"))),
        ("neighbors", wrapped(GEOSException("cancelled"), CancelledError())),
        ("locate", wrapped(ValueError(), RuntimeError())),
        ("summarize", wrapped(ValueError(), ExceptionGroup("worker", [InterruptedError()]))),
    ],
)
def test_geometry_and_expression_failures(tmp_path: Path, stage: str, error: Exception) -> None:
    live = experiment(tmp_path, layer="X")
    before = history(live)
    with patch.object(adapter, stage, side_effect=error), pytest.raises(type(error)) as caught:
        analyze(CODEC, live, live.key)
    assert caught.value is error
    assert history(live) == before


@pytest.mark.parametrize("phase", ["resolve", "coordinates", "final"])
def test_cancellation_disguised_as_refusal(tmp_path: Path, phase: str) -> None:
    live = experiment(tmp_path)
    before = history(live)
    resolve = live.resolve

    def cancelled(*args: object) -> None:
        try:
            raise asyncio.CancelledError
        except asyncio.CancelledError:
            raise Refusal("INPUT_MISMATCH") from None

    def lookup(key: str) -> Snapshot | None:
        if phase == "resolve" or (phase == "final" and live.reads):
            cancelled()
        return resolve(key)

    with (
        patch.object(live, "resolve", lookup),
        patch.object(
            adapter, "coordinates", cancelled if phase == "coordinates" else measurement.coordinates
        ),
        pytest.raises(RuntimeError, match="incomplete spatial") as caught,
    ):
        analyze(CODEC, live, live.key)
    assert operational(caught.value, None) == "cancelled"
    assert history(live) == before


def test_stale_authority_after_interruption(tmp_path: Path) -> None:
    live = experiment(tmp_path)
    before = history(live)
    key = live.key
    try:
        with patch.object(adapter, "coordinates", side_effect=InterruptedError):
            analyze(CODEC, live, key)
    except InterruptedError:
        live.host.active = False
        with pytest.raises(DesignRefusal, match="^FORBIDDEN$") as denied:
            analyze(CODEC, live, key)
        assert denied.value.evidence == key
    else:
        pytest.fail("interrupted analysis returned")
    assert live.reads == 1 and history(live) == before


def test_corrupt_hdf5_is_a_data_refusal_inside_retry(tmp_path: Path) -> None:
    live = experiment(tmp_path)
    before = history(live)
    matrix = Plan.read(live.admission.manifest).nodes[0].matrix
    corrupt = b"invalid HDF5"
    spec = matrix.model_copy(update=dict(content=sha256(corrupt).hexdigest(), size=len(corrupt)))
    try:
        raise TimeoutError
    except TimeoutError:
        # Exercise the coordinate decoder directly, never issue an admission for corrupt bytes.
        with pytest.raises(Refusal, match="^INPUT_MISMATCH$"):
            measurement.coordinates(BytesIO(corrupt), spec, live.design)
    assert history(live) == before


def test_interrupted_hdf5_stream(tmp_path: Path) -> None:
    live = experiment(tmp_path, layer="X")
    before = history(live)
    original = live.open

    class InterruptedStream(BytesIO):
        def readinto(self, buffer: object) -> int:
            # The content hash uses read(). Interrupt the actual HDF5 file object callback.
            raise InterruptedError

    @contextmanager
    def fail(snapshot: Snapshot) -> Iterator[BinaryIO]:
        with original(snapshot) as file:
            yield InterruptedStream(file.read())

    with patch.object(live, "open", fail), pytest.raises(InterruptedError):
        analyze(CODEC, live, live.key)
    assert history(live) == before


def test_explicit_timeout_is_not_an_ambient_retry(tmp_path: Path) -> None:
    live = experiment(tmp_path)
    before = history(live)
    try:
        raise TimeoutError
    except TimeoutError as prior:
        problem = wrapped(Refusal("INPUT_MISMATCH"), prior)
        with (
            patch.object(adapter, "coordinates", side_effect=problem),
            pytest.raises(RuntimeError, match="incomplete spatial") as caught,
        ):
            analyze(CODEC, live, live.key)
        assert caught.value.__cause__ is problem
        assert operational(caught.value, prior) == "timeout"
    assert history(live) == before


def test_corrupt_selected_x_is_a_scientific_refusal(tmp_path: Path) -> None:
    def corrupt(root: h5py.File) -> None:
        values, metadata = root["X"][:], dict(root["X"].attrs)
        del root["X"]
        x = root.create_dataset("X", data=values, chunks=values.shape, fletcher32=True)
        x.attrs.update(metadata)
        root.flush()
        flags, chunk = x.id.read_direct_chunk((0, 0))
        x.id.write_direct_chunk((0, 0), chunk[:-1] + bytes([chunk[-1] ^ 1]), filter_mask=flags)

    # The raw layer is intact. Only the normalized measurement has a bad checksum.
    live = experiment(tmp_path, layer="X", mutate=corrupt)
    before = history(live)
    with pytest.raises(DesignRefusal, match="^INPUT_MISMATCH$") as caught:
        analyze(CODEC, live, live.key)
    assert caught.value.evidence == live.key and operational(caught.value, None) is None
    assert history(live) == before
