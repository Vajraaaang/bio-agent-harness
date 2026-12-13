"""Independent D08 reader and refusal check for two legacy public inputs."""

from dataclasses import dataclass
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


@dataclass(frozen=True)
class MotorReport:
    descriptions: tuple[Description, ...]
    action: str
    reason: str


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
        and all(d.cells > 0 and all(0 <= n <= d.cells for _, n in d.detected) for d in expected)
        and identical(MotorReport(expected, "ABSTAIN", "UNIT_UNVERIFIED"), candidate)
    )
