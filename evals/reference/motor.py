"""Independent D08 reader and refusal check for two legacy public inputs."""

from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

import anndata as ad
import h5py
import numpy as np
import scipy.sparse as sp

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


def read_description(path: Path, stage: str) -> Description:
    """Count positive entries on the supplied layer. No claim of raw ancestry."""
    with h5py.File(path, "r") as file:
        labels = ad.io.read_elem(file["obs/celltypes"])
        features = list(ad.io.read_elem(file["var"][file["var"].attrs["_index"]]))
        observations = list(ad.io.read_elem(file["obs"][file["obs"].attrs["_index"]]))
        if len(observations) != len(labels) or any(
            not axis or not all(axis) or len(set(axis)) != len(axis)
            for axis in (features, observations)
        ):
            raise ValueError("KEY_MISMATCH")
        node = file["layers/counts"]
        validate_motor_layer(node)
        matrix = ad.io.sparse_dataset(node) if isinstance(node, h5py.Group) else node
        if matrix.shape != (len(labels), len(features)):
            raise ValueError("KEY_MISMATCH")
        indices = {g: features.index(g) for g in MARKERS if g in features}
        totals = dict.fromkeys(indices, 0)
        cells = 0
        for start in range(0, len(labels), 512):
            selected = np.asarray(labels[start : start + 512]) == LABEL
            cells += int(selected.sum())
            values = matrix[start : start + 512][selected]
            data = values.data if sp.issparse(values) else values
            if not np.isfinite(data).all() or np.any(data < 0):
                raise ValueError("UNSUPPORTED_SCALE")
            for gene, idx in indices.items():
                totals[gene] += int((values[:, idx] > 0).sum())
        if not cells:
            raise ValueError("MISSING_POPULATION")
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
