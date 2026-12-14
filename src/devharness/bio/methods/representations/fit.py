"""Training-only statistics and deterministic application to held-out fixture donors."""

from collections.abc import Iterable
from dataclasses import dataclass
from math import dist, fsum, log1p
from statistics import fmean

from devharness.bio.measurement_v3.model import Frozen, Keys

from .inputs import TOL, Cell
from .lineage import Trace

type Vector = tuple[float, ...]


class Point(Frozen):
    key: str
    unit: str
    batch: str
    collection_reference: str | None
    normalized: Vector
    coordinates: Vector
    predicted: str | None
    inferred_order: float | None
    known_state: str


@dataclass(frozen=True, slots=True)
class Fit:
    points: tuple[Point, ...]
    failure: str | None


def centroid(rows: Iterable[Vector]) -> Vector:
    return tuple(fmean(col) for col in zip(*rows, strict=True))


def _normalize(cell: Cell, library: bool) -> Vector:
    scale = 10000.0 / sum(cell.counts) if library else 1.0 / cell.exposure
    return tuple(log1p(x * scale) for x in cell.counts)


def _integrate(
    trace: Trace, cells: tuple[Cell, ...], matrix: dict[str, Vector]
) -> dict[str, Vector]:
    mean = centroid(matrix[r.key] for r in trace.train)
    batches = sorted({r.batch for r in trace.train})
    centers = {b: centroid(matrix[r.key] for r in trace.train if r.batch == b) for b in batches}
    name = trace.strategy.algorithm
    trace.stage(
        "integration",
        "identity" if name == "unintegrated" else "integrate",
        {"method": name, "pooled": list(mean), "batches": {b: list(v) for b, v in centers.items()}},
    )
    if name == "unintegrated":
        return matrix
    if name == "pooled_centroid":
        return {r.key: mean for r in cells}
    return {
        r.key: tuple(
            x - z + m for x, z, m in zip(matrix[r.key], centers[r.batch], mean, strict=True)
        )
        for r in cells
    }


def _embed(trace: Trace, matrix: dict[str, Vector], names: Keys) -> dict[str, Vector]:
    center = centroid(matrix[r.key] for r in trace.train)
    variance = tuple(
        fmean((matrix[r.key][j] - m) ** 2 for r in trace.train) for j, m in enumerate(center)
    )
    # A shifted mean must not reorder mathematically tied axes due to roundoff.
    available = {j for j, v in enumerate(variance) if v > TOL**2}
    keep: list[int] = []
    while available and len(keep) < 2:
        peak = max(variance[i] for i in available)
        tied = (i for i in available if peak - variance[i] <= TOL)
        chosen = min(tied, key=names.__getitem__)
        keep.append(chosen)
        available.remove(chosen)
    trace.stage(
        "embedding",
        "scale",
        {"axes": [names[j] for j in keep], "center": list(center), "variance": list(variance)},
    )
    return {k: tuple(v[j] - center[j] for j in keep) for k, v in matrix.items()}


def _nearest(x: Vector, means: dict[str, Vector]) -> str | None:
    distances = sorted((dist(x, v), s) for s, v in means.items())
    return distances[0][1] if distances[1][0] - distances[0][0] > TOL else None


def _order(x: Vector, start: Vector, end: Vector) -> float | None:
    length = dist(start, end)
    if length <= TOL:
        return None
    return fsum((v - a) * (b - a) for v, a, b in zip(x, start, end, strict=True)) / length**2


def fit(trace: Trace) -> Fit:
    """Training labels enter only after projection. Holdout truth never trains a parameter."""
    design = trace.application.design
    cells = trace.train + trace.apply
    states = trace.study.states
    if {r.state for r in trace.train} != set(states):
        return Fit((), "missing_training_state")
    if len({r.batch for r in trace.train}) != 2:
        return Fit((), "missing_training_batch")
    if len({(r.state, r.batch) for r in trace.train}) != 2 * len(states):
        return Fit((), "missing_training_state_batch")
    keep = tuple(
        j
        for j, name in enumerate(design.features)
        if name in design.included and len({r.counts[j] for r in trace.train}) > 1
    )
    names = tuple(design.features[i] for i in keep)
    trace.stage("features", "subset", {"variable": list(names), "mask": list(design.included)})
    library = trace.study.normalization == "library"
    if library and any(sum(r.counts) == 0 for r in cells):
        return Fit((), "zero_library")
    trace.stage(
        "normalization",
        "normalize",
        {
            "scale": trace.study.normalization,
            "features": list(design.features),
            "divisors": [sum(r.counts) if library else r.exposure for r in trace.train],
        },
    )
    normalized = {r.key: _normalize(r, library) for r in cells}
    subset = {k: tuple(x[j] for j in keep) for k, x in normalized.items()}
    coords = _embed(trace, _integrate(trace, cells, subset), names)
    centers = {s: centroid(coords[r.key] for r in trace.train if r.state == s) for s in states}
    trace.stage("annotation", "annotate", {k: list(v) for k, v in centers.items()})
    start, end = centers[states[0]], centers[states[-1]]
    trace.stage(
        "order",
        "annotate",
        {"anchors": [states[0], states[-1]], "start": list(start), "end": list(end)},
    )
    return Fit(
        tuple(
            Point(
                key=r.key,
                unit=r.unit,
                batch=r.batch,
                collection_reference=r.time,
                normalized=normalized[r.key],
                coordinates=coords[r.key],
                predicted=_nearest(coords[r.key], centers),
                inferred_order=_order(coords[r.key], start, end),
                known_state=r.state,
            )
            for r in trace.apply
        ),
        None,
    )
