"""Bounded H5AD projection. Only the independently admitted layer supplies raw depth."""

from collections.abc import Iterator
from dataclasses import dataclass
from hashlib import sha256
from math import isclose, isfinite, log1p
from typing import BinaryIO

import h5py
import numpy as np

from devharness.bio.measurement_v3.blocks import LIMIT, backed, blocks, embedded, shared
from devharness.bio.measurement_v3.errors import decoding
from devharness.bio.measurement_v3.model import Keys, Matrix, Node
from devharness.custody.v3.codec import SAFE, require

from .model import Design, FrameKey, Point
from .statistic import RELATIVE_ERROR

MAX_SPOTS = 1024
MAX_BYTES = 256 << 20


@dataclass(frozen=True, slots=True)
class Position:
    frame: FrameKey
    unit: str
    local: Point


def verify_object(file: BinaryIO, spec: Matrix) -> None:
    require(0 < spec.size <= MAX_BYTES, "RESOURCE_LIMIT")
    file.seek(0)
    digest = sha256()
    remaining = spec.size
    while remaining:
        block = file.read(min(remaining, 1 << 20))
        require(0 < len(block) <= remaining, "INPUT_MISMATCH")
        digest.update(block)
        remaining -= len(block)
    require(not file.read(1) and digest.hexdigest() == spec.content, "INPUT_MISMATCH")
    file.seek(0)


def layout(
    item: h5py.Dataset | h5py.Group,
    encoding: str,
    version: str,
    expected: tuple[int, ...],
) -> None:
    """Storage determines the layout. Any explicit declaration must agree."""
    attrs = item.attrs
    for key, value in (("encoding-type", encoding), ("encoding-version", version)):
        if key in attrs:
            declared = attrs[key]
            require(isinstance(declared, str) and declared == value, "INPUT_MISMATCH")
    if "shape" in attrs:
        shape = attrs["shape"]
        require(
            isinstance(shape, np.ndarray)
            and shape.dtype.kind in "iu"
            and shape.shape == (len(expected),)
            and tuple(map(int, shape)) == expected,
            "INPUT_MISMATCH",
        )


def matrix_layout(item: h5py.Dataset | h5py.Group, shape: tuple[int, int]) -> None:
    """Verify the admitted counts and, when selected, normalized X before reading either."""
    if isinstance(item, h5py.Dataset):
        require(item.shape == shape, "INPUT_MISMATCH")
        layout(item, "array", "0.2.0", shape)
        return
    require(
        isinstance(item, h5py.Group) and "encoding-type" in item.attrs and "shape" in item.attrs,
        "INPUT_MISMATCH",
    )
    layout(item, "csr_matrix", "0.1.0", shape)
    for name in ("data", "indices", "indptr"):
        child = backed(item, name)
        require(isinstance(child, h5py.Dataset) and child.ndim == 1, "INPUT_MISMATCH")
        layout(child, "array", "0.2.0", child.shape)


def identity_axis(root: h5py.File, axis: str, keys: Keys) -> h5py.Group:
    """Validate the layout of the same named dataset whose keys T06 compares."""
    group = backed(root, axis)
    require(isinstance(group, h5py.Group) and not shared(group), "KEY_MISMATCH")
    name = group.attrs.get("_index", "_index")
    require(isinstance(name, str), "KEY_MISMATCH")
    column = backed(group, name, text=True)
    require(isinstance(column, h5py.Dataset) and not shared(column), "KEY_MISMATCH")
    layout(column, "string-array", "0.2.0", (len(keys),))
    embedded(root, axis, keys)
    return group


def labels(group: h5py.Group, name: str, size: int) -> tuple[str, ...]:
    column = backed(group, name, text=True)
    require(
        isinstance(column, h5py.Dataset) and not shared(column) and column.shape == (size,),
        "KEY_MISMATCH",
    )
    layout(column, "string-array", "0.2.0", (size,))
    values = tuple(column.asstr()[:])
    require(all(k.strip() == k and k and len(k) <= 256 for k in values), "KEY_MISMATCH")
    return values


def declared_x(root: h5py.File, target: int, shape: tuple[int, int]) -> None:
    # One closed recipe. Refuse competing declarations, including sparse children.
    x = backed(root, "X")
    matrix_layout(x, shape)
    allowed = {"encoding-type", "encoding-version", "shape"}
    attrs = x.attrs
    size = attrs.get("target_sum")
    scale = attrs.get("scale")
    transform = attrs.get("transformation")
    require(
        set(attrs) <= allowed | {"scale", "transformation", "target_sum"}
        and isinstance(scale, str)
        and scale == "log_normalized"
        and isinstance(transform, str)
        and transform == "log1p"
        and isinstance(size, (int, np.integer))
        and not isinstance(size, bool)
        and int(size) == target
        and set(root.attrs) <= allowed,
        "UNSUPPORTED_SCALE",
    )
    if "uns" in root:
        uns = backed(root, "uns")
        require(
            isinstance(uns, h5py.Group) and not len(uns) and set(uns.attrs) <= allowed,
            "UNSUPPORTED_SCALE",
        )
    if isinstance(x, h5py.Group):
        for name in ("data", "indices", "indptr"):
            item = backed(x, name)
            require(not shared(item) and set(item.attrs) <= allowed, "UNSUPPORTED_SCALE")


def coordinates(file: BinaryIO, spec: Matrix, design: Design) -> tuple[Position, ...]:
    # Descriptor I/O is outside the decoder, even if its error mentions an HDF5 marker.
    verify_object(file, spec)
    return tuple(decoding("h5ad", _positions(file, spec, design)))


def _positions(file: BinaryIO, spec: Matrix, design: Design) -> Iterator[Position]:
    size = len(spec.observations)
    with h5py.File(file, "r", rdcc_nbytes=1 << 20) as root:
        obs = identity_axis(root, "obs", spec.observations)
        identity_axis(root, "var", spec.features)
        obsm = backed(root, "obsm")
        require(isinstance(obsm, h5py.Group) and not shared(obsm), "KEY_MISMATCH")
        xy = backed(obsm, "spatial")
        require(
            isinstance(xy, h5py.Dataset)
            and not shared(xy)
            and xy.shape == (size, 2)
            and xy.dtype.kind in "iu"
            and set(xy.attrs) <= {"encoding-type", "encoding-version", "shape"},
            "DESIGN_MISMATCH",
        )
        layout(xy, "array", "0.2.0", (size, 2))
        donor, specimen, section, frame, unit = (
            labels(obs, name, size)
            for name in ("donor", "specimen", "section", "coordinate_frame", "physical_unit")
        )
        shape = (size, len(spec.features))
        matrix_layout(backed(backed(root, "layers"), spec.layer), shape)
        if design.layer == "X":
            declared_x(root, design.target_sum, shape)
        for i, (x, y) in enumerate(xy[:]):
            yield Position((donor[i], specimen[i], section[i], frame[i]), unit[i], (int(x), int(y)))


def rows(file: BinaryIO, spec: Matrix, logged: bool) -> Iterator[tuple[int | float, ...]]:
    """Bound memory by one major block and one row, including structural zeros."""
    offset = 0
    width = len(spec.features)
    for block in blocks(file, spec):
        require(
            not block.transposed and block.start == offset and not block.aliased, "INPUT_MISMATCH"
        )
        offset = block.stop
        dtype = block.values.dtype
        if logged:
            require(dtype.kind == "f" and dtype.itemsize == 8, "UNSUPPORTED_SCALE")
        else:
            require(dtype.kind in "iu" and not block.transformed, "COUNT_ANCESTRY")
        for i in range(block.stop - block.start):
            if block.indices is None:
                yield tuple(block.values[i].tolist())
            else:
                assert block.pointers is not None
                lo, hi = block.pointers[i : i + 2]
                dense: list[int | float] = [0] * width
                for k, v in zip(block.indices[lo:hi], block.values[lo:hi], strict=True):
                    dense[int(k)] = v.item()
                yield tuple(dense)
    require(offset == len(spec.observations), "INPUT_MISMATCH")


def expression(
    file: BinaryIO, node: Node, design: Design, columns: tuple[int, ...]
) -> Iterator[tuple[int, tuple[float, ...] | None]]:
    raw = node.matrix
    require(len(raw.features) <= LIMIT, "RESOURCE_LIMIT")
    selected = (
        rows(file, raw.model_copy(update={"layer": "X"}), True) if design.layer == "X" else None
    )
    for counts in rows(file, raw, False):
        require(all(type(n) is int and n >= 0 for n in counts), "COUNT_ANCESTRY")
        depth = int(sum(counts))
        require(depth <= SAFE, "COUNT_ANCESTRY")
        if selected is None:
            yield (
                depth,
                (
                    tuple(log1p(design.target_sum * counts[i] / depth) for i in columns)
                    if depth
                    else None
                ),
            )
            continue
        observed = next(selected, None)
        require(observed is not None, "KEY_MISMATCH")
        assert observed is not None
        for count, value in zip(counts, observed, strict=True):
            expected = log1p(design.target_sum * count / depth) if depth else 0.0
            require(
                isfinite(value)
                and value >= 0
                and isclose(expected, value, rel_tol=RELATIVE_ERROR, abs_tol=0),
                "UNSUPPORTED_SCALE",
            )
        yield depth, tuple(float(observed[i]) for i in columns) if depth else None
    require(selected is None or next(selected, None) is None, "KEY_MISMATCH")
