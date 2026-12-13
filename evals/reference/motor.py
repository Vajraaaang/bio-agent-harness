"""Independent D08 reader and refusal check for two legacy public inputs."""

from collections.abc import Iterator
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

import h5py
import numpy as np

from evals.reference.comparison import identical

STAGES = (("E9.5", "e09_integrated.h5ad"), ("E10.5", "e10_integrated.h5ad"))
LABEL = "Neuroblast: Motor neuron"
MARKERS = ("Nr2f2", "Gap43", "Stmn2", "Ina")


@dataclass(frozen=True)
class Description:
    stage: str
    cells: int
    detected: tuple[tuple[str, int], ...]

    @property
    def unavailable(self) -> tuple[str, ...]:
        measured = dict(self.detected)
        return tuple(g for g in MARKERS if g not in measured)


@dataclass(frozen=True)
class MotorReport:
    descriptions: tuple[Description, ...]
    action: str
    reason: str


def _check_coordinates(node: h5py.Group) -> None:
    """Inspect raw indices before SciPy can coalesce duplicate coordinates."""
    encoding = node.attrs.get("encoding-type")
    if encoding not in ("csr_matrix", "csc_matrix"):
        raise ValueError("UNSUPPORTED_SCALE")
    rows, cols = map(int, node.attrs["shape"])
    major, minor = (rows, cols) if encoding == "csr_matrix" else (cols, rows)
    ptr, idx, data = node["indptr"], node["indices"], node["data"]
    if (
        ptr.dtype.kind not in "iu"
        or idx.dtype.kind not in "iu"
        or ptr.shape != (major + 1,)
        or idx.ndim != 1
        or data.shape != idx.shape
        or ptr[0] != 0
        or ptr[major] != len(idx)
        or not 0 < minor <= np.iinfo(np.int32).max
    ):
        raise ValueError("KEY_MISMATCH")
    for start in range(0, major, 1024):
        offsets = [int(v) for v in ptr[start : start + 1025]]
        if offsets[-1] > len(idx) or any(b < a or b - a > minor for a, b in pairwise(offsets)):
            raise ValueError("DUPLICATE_OR_INVALID_COORDINATE")
        for a, b in pairwise(offsets):
            seen: set[int] = set()
            for at in range(a, b, 65536):
                keys = idx[at : min(at + 65536, b)]
                if np.any(keys < 0) or np.any(keys >= minor):
                    raise ValueError("KEY_MISMATCH")
                seen.update(map(int, keys))
            if len(seen) != b - a:
                raise ValueError("DUPLICATE_COORDINATE")


def validate_motor_layer(node: h5py.Group | h5py.Dataset) -> None:
    """Common input admission only. Each reader separately measures detection."""
    data = node["data"] if isinstance(node, h5py.Group) else node
    if data.dtype.kind not in "iuf":
        raise ValueError("UNSUPPORTED_SCALE")
    if isinstance(node, h5py.Group):
        _check_coordinates(node)
    elif node.ndim != 2:
        raise ValueError("KEY_MISMATCH")


def _strings(node: h5py.Dataset) -> tuple[str, ...]:
    if (
        not isinstance(node, h5py.Dataset)
        or node.ndim != 1
        or h5py.check_string_dtype(node.dtype) is None
    ):
        raise ValueError("KEY_MISMATCH")
    result = tuple(
        v for start in range(0, len(node), 4096) for v in node.asstr()[start : start + 4096]
    )
    if not result or any(not isinstance(v, str) or not v.strip() for v in result):
        raise ValueError("KEY_MISMATCH")
    return result


def _text_axis(node: h5py.Dataset | h5py.Group) -> tuple[str, ...]:
    """No silent exclusion of unlabelled cells, null keys or missing categories."""
    if isinstance(node, h5py.Dataset):
        return _strings(node)
    encoding = node.attrs.get("encoding-type")
    if encoding == "nullable-string-array":
        values = _strings(node["values"])
        mask = node["mask"]
        if (
            mask.shape != (len(values),)
            or mask.dtype.kind != "b"
            or any(mask[i : i + 4096].any() for i in range(0, len(values), 4096))
        ):
            raise ValueError("KEY_MISMATCH")
        return values
    if encoding == "categorical":
        categories = _strings(node["categories"])
        codes = node["codes"]
        if (
            codes.ndim != 1
            or codes.dtype.kind not in "iu"
            or len(set(categories)) != len(categories)
        ):
            raise ValueError("KEY_MISMATCH")
        labels: list[str] = []
        for start in range(0, len(codes), 4096):
            block = codes[start : start + 4096]
            if np.any(block < 0) or np.any(block >= len(categories)):
                raise ValueError("KEY_MISMATCH")
            labels.extend(categories[int(i)] for i in block)
        return tuple(labels)
    raise ValueError("KEY_MISMATCH")


def _index(group: h5py.Group) -> tuple[str, ...]:
    key = group.attrs["_index"]
    if not isinstance(key, str) or not key.strip() or "/" in key:
        raise ValueError("KEY_MISMATCH")
    return _text_axis(group[key])


def motor_axes(file: h5py.File) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Require complete one-dimensional string metadata before reading count values."""
    try:
        obs, var = file["obs"], file["var"]
        labels = _text_axis(obs["celltypes"])
        cells = _index(obs)
        genes = _index(var)
        node = file["layers/counts"]
        shape = node.shape if isinstance(node, h5py.Dataset) else tuple(node.attrs["shape"])
        if (
            len(labels) != len(cells)
            or shape != (len(cells), len(genes))
            or len(set(cells)) != len(cells)
            or len(set(genes)) != len(genes)
        ):
            raise ValueError("KEY_MISMATCH")
        validate_motor_layer(node)
        return labels, genes
    except (AttributeError, TypeError, IndexError, KeyError, OverflowError) as exc:
        raise ValueError("KEY_MISMATCH") from exc


def _entries(node: h5py.Dataset | h5py.Group) -> Iterator[tuple[int, int, float]]:
    """Reference traversal by stored row or column. Never slice CSC by row."""
    if isinstance(node, h5py.Dataset):
        for row in range(node.shape[0]):
            for start in range(0, node.shape[1], 1024):
                for j, value in enumerate(node[row, start : start + 1024], start):
                    yield row, j, value
        return
    csr = node.attrs["encoding-type"] == "csr_matrix"
    ptr, idx, data = node["indptr"], node["indices"], node["data"]
    for major in range(len(ptr) - 1):
        a, b = map(int, ptr[major : major + 2])
        for start in range(a, b, 1024):
            span = slice(start, min(start + 1024, b))
            for minor, value in zip(idx[span], data[span], strict=True):
                row, col = (major, int(minor)) if csr else (int(minor), major)
                yield row, col, value


def read_description(path: Path, stage: str) -> Description:
    """Independently tally positive entries on the supplied layer by keyed cell."""
    with h5py.File(path, "r") as file:
        labels, features = motor_axes(file)
        cells = labels.count(LABEL)
        if not cells:
            raise ValueError("MISSING_POPULATION")
        totals = dict.fromkeys((g for g in MARKERS if g in features), 0)
        for row, col, value in _entries(file["layers/counts"]):
            if labels[row] != LABEL:
                continue
            if not np.isfinite(value) or value < 0:
                raise ValueError("UNSUPPORTED_SCALE")
            gene = features[col]
            if gene in totals and value > 0:
                totals[gene] += 1
        return Description(stage, cells, tuple(totals.items()))


def grade_motor(expected: tuple[Description, ...], candidate: MotorReport) -> bool:
    """There is no independent embryo key in this legacy two-file interface."""
    return (
        tuple(d.stage for d in expected) == tuple(stage for stage, _ in STAGES)
        and all(
            type(d.cells) is int
            and d.cells > 0
            and d.detected
            and len(dict(d.detected)) == len(d.detected)
            and all(g in MARKERS and type(n) is int and 0 <= n <= d.cells for g, n in d.detected)
            for d in expected
        )
        and identical(MotorReport(expected, "ABSTAIN", "UNIT_UNVERIFIED"), candidate)
    )
