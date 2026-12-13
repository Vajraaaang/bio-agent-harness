"""Independent D08 reader and refusal check for two legacy public inputs."""

from collections.abc import Iterator
from dataclasses import dataclass
from itertools import pairwise
from math import prod
from pathlib import Path
from typing import Literal

import h5py
import numpy as np

from evals.reference.comparison import identical, valid_identity

type StageName = Literal["E9.5", "E10.5"]
STAGES: tuple[tuple[StageName, str], ...] = (
    ("E9.5", "e09_integrated.h5ad"),
    ("E10.5", "e10_integrated.h5ad"),
)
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


def _child(parent: h5py.Group, name: str) -> h5py.Group | h5py.Dataset:
    """Inspect a single link before opening it, including every ancestor."""
    if (
        not isinstance(parent, h5py.Group)
        or type(name) is not str
        or name in ("", ".", "..")
        or "/" in name
        or "\0" in name
    ):
        raise ValueError("KEY_MISMATCH")
    key = name.encode("utf-8")
    links = parent.id.links
    if not links.exists(key) or links.get_info(key).type != h5py.h5l.TYPE_HARD:
        raise ValueError("INPUT_UNAVAILABLE")
    node = parent[name]
    if not isinstance(node, (h5py.Dataset, h5py.Group)):
        raise ValueError("KEY_MISMATCH")
    return node


def _backed(node: h5py.Dataset) -> None:
    """Check allocation, not the value of a fill or the scientific provenance."""
    if not isinstance(node, h5py.Dataset):
        raise ValueError("KEY_MISMATCH")
    creation = node.id.get_create_plist()
    layout = creation.get_layout()
    if (
        layout not in (h5py.h5d.CONTIGUOUS, h5py.h5d.CHUNKED)
        or creation.get_external_count()
        or node.shape is None
    ):
        raise ValueError("INPUT_UNAVAILABLE")
    if node.shape == (0,):
        # Only matching sparse data and indices may survive the later shape checks.
        return
    if (
        creation.get_alloc_time() == h5py.h5d.ALLOC_TIME_EARLY
        or not node.shape
        or not all(node.shape)
        or node.id.get_space_status() != h5py.h5d.SPACE_STATUS_ALLOCATED
        or not node.id.get_storage_size()
    ):
        raise ValueError("INPUT_UNAVAILABLE")
    if layout == h5py.h5d.CHUNKED:
        if creation.get_alloc_time() != h5py.h5d.ALLOC_TIME_INCR:
            raise ValueError("INPUT_UNAVAILABLE")
        chunks = node.chunks
        required = prod(
            (extent + size - 1) // size for extent, size in zip(node.shape, chunks, strict=True)
        )
        if node.id.get_num_chunks() != required:
            raise ValueError("INPUT_UNAVAILABLE")
        supported = {
            h5py.h5z.FILTER_DEFLATE,
            h5py.h5z.FILTER_SHUFFLE,
            h5py.h5z.FILTER_FLETCHER32,
            h5py.h5z.FILTER_LZF,
            h5py.h5z.FILTER_SZIP,
            h5py.h5z.FILTER_NBIT,
        }
        if any(creation.get_filter(i)[0] not in supported for i in range(creation.get_nfilters())):
            raise ValueError("UNSUPPORTED_ENCODING")


def _encoding(node: h5py.Dataset | h5py.Group, expected: str, version: str) -> None:
    """Unannotated numeric leaves are legitimate in sparse H5AD storage."""
    for key, allowed in (("encoding-type", expected), ("encoding-version", version)):
        actual = node.attrs.get(key, allowed)
        if type(actual) is not str or actual != allowed:
            raise ValueError("UNSUPPORTED_ENCODING")


def _numeric(node: h5py.Dataset, *, integer: bool = False) -> None:
    # HDF5 enums can have an integer NumPy kind, even for nonzero absence codes.
    _backed(node)
    _encoding(node, "array", "0.2.0")
    classes = (h5py.h5t.INTEGER,) if integer else (h5py.h5t.INTEGER, h5py.h5t.FLOAT)
    if node.id.get_type().get_class() not in classes or node.dtype.kind not in (
        "iu" if integer else "iuf"
    ):
        raise ValueError("UNSUPPORTED_SCALE")


def _check_coordinates(node: h5py.Group) -> None:
    """Inspect raw indices before SciPy can coalesce duplicate coordinates."""
    encoding = node.attrs.get("encoding-type")
    if type(encoding) is not str or encoding not in ("csr_matrix", "csc_matrix"):
        raise ValueError("UNSUPPORTED_SCALE")
    _encoding(node, encoding, "0.1.0")
    shape = node.attrs["shape"]
    if (
        type(shape) is not np.ndarray
        or shape.shape != (2,)
        or shape.dtype.kind not in "iu"
        or node.attrs.get_id("shape").get_type().get_class() != h5py.h5t.INTEGER
    ):
        raise ValueError("KEY_MISMATCH")
    rows, cols = map(int, shape)
    major, minor = (rows, cols) if encoding == "csr_matrix" else (cols, rows)
    ptr, idx, data = (_child(node, k) for k in ("indptr", "indices", "data"))
    _numeric(data)
    _numeric(ptr, integer=True)
    _numeric(idx, integer=True)
    if (
        major <= 0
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
    if isinstance(node, h5py.Group):
        _check_coordinates(node)
    else:
        _numeric(node)
        if node.ndim != 2:
            raise ValueError("KEY_MISMATCH")


def _strings(node: h5py.Dataset) -> tuple[str, ...]:
    _backed(node)
    if node.ndim != 1 or h5py.check_string_dtype(node.dtype) is None:
        raise ValueError("KEY_MISMATCH")
    _encoding(node, "string-array", "0.2.0")
    result = tuple(
        v for start in range(0, len(node), 4096) for v in node.asstr()[start : start + 4096]
    )
    if not result or any(not valid_identity(v) for v in result):
        raise ValueError("KEY_MISMATCH")
    return result


def _text_axis(node: h5py.Dataset | h5py.Group) -> tuple[str, ...]:
    """No silent exclusion of unlabelled cells, null keys or missing categories."""
    if isinstance(node, h5py.Dataset):
        return _strings(node)
    encoding = node.attrs.get("encoding-type")
    if type(encoding) is not str:
        raise ValueError("UNSUPPORTED_ENCODING")
    if encoding == "nullable-string-array":
        _encoding(node, encoding, "0.1.0")
        values = _strings(_child(node, "values"))
        mask = _child(node, "mask")
        _backed(mask)
        _encoding(mask, "array", "0.2.0")
        if (
            mask.shape != (len(values),)
            or mask.dtype.kind != "b"
            or any(mask[i : i + 4096].any() for i in range(0, len(values), 4096))
        ):
            raise ValueError("KEY_MISMATCH")
        return values
    if encoding == "categorical":
        _encoding(node, encoding, "0.2.0")
        categories = _strings(_child(node, "categories"))
        codes = _child(node, "codes")
        _numeric(codes, integer=True)
        if (
            codes.ndim != 1
            or not len(codes)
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
    _encoding(group, "dataframe", "0.2.0")
    key = group.attrs["_index"]
    if not valid_identity(key) or "/" in key:
        raise ValueError("KEY_MISMATCH")
    return _text_axis(_child(group, key))


def motor_axes(file: h5py.File) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Require complete one-dimensional string metadata before reading count values."""
    try:
        obs, var = _child(file, "obs"), _child(file, "var")
        labels = _text_axis(_child(obs, "celltypes"))
        cells = _index(obs)
        genes = _index(var)
        layers = _child(file, "layers")
        _encoding(layers, "dict", "0.1.0")
        node = _child(layers, "counts")
        validate_motor_layer(node)
        shape = node.shape if isinstance(node, h5py.Dataset) else tuple(node.attrs["shape"])
        if (
            not cells
            or not genes
            or len(labels) != len(cells)
            or shape != (len(cells), len(genes))
            or len(set(cells)) != len(cells)
            or len(set(genes)) != len(genes)
        ):
            raise ValueError("KEY_MISMATCH")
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


def require_stage(stage: str) -> None:
    if not valid_identity(stage) or not any(stage == name for name, _ in STAGES):
        raise ValueError("KEY_MISMATCH")


def read_description(path: Path, stage: str) -> Description:
    """Independently tally positive entries on the supplied layer by keyed cell."""
    require_stage(stage)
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


def valid_panel(cells: object, detected: object) -> bool:
    """Use the same exact marker order and denominator in both D08 graders."""
    if type(cells) is not int or not 0 < cells < 2**53 or type(detected) is not tuple:
        return False
    if not 0 < len(detected) <= len(MARKERS):
        return False
    genes = []
    for item in detected:
        if type(item) is not tuple or len(item) != 2:
            return False
        gene, n = item
        if type(gene) is not str or type(n) is not int or not 0 <= n <= cells:
            return False
        genes.append(gene)
    return genes == [g for g in MARKERS if g in genes]


def grade_motor(expected: tuple[Description, ...], candidate: MotorReport) -> bool:
    """There is no independent embryo key in this legacy two-file interface."""
    return (
        type(expected) is tuple
        and len(expected) == len(STAGES)
        and all(
            type(d) is Description
            and type(d.stage) is str
            and d.stage == stage
            and valid_panel(d.cells, d.detected)
            for d, (stage, _) in zip(expected, STAGES, strict=True)
        )
        and identical(MotorReport(expected, "ABSTAIN", "UNIT_UNVERIFIED"), candidate)
    )
