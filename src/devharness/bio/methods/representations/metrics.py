"""Separate biological gates and batch error, including every held-out state and refit."""

from itertools import combinations, product
from math import dist

from devharness.bio.measurement_v3.model import Frozen, Keys

from .fit import Fit, Point, Vector, centroid, fit
from .inputs import TOL
from .lineage import Trace
from .programs import Programs, describe
from .protocol import MIN_RETENTION


class Fold(Frozen):
    omitted_unit: str
    stages: Keys
    predictions: tuple[str | None, ...]
    failure: str | None


class Assessment(Frozen):
    partition: str
    stages: Keys
    points: tuple[Point, ...]
    programs: Programs | None
    folds: tuple[Fold, ...]
    retention: float | None
    error: float | None
    reasons: Keys
    failure: str | None


def _evaluate_geometry(
    reference: dict[tuple[str, str], Vector],
    actual: dict[tuple[str, str], Vector],
    states: Keys,
    batches: Keys,
) -> tuple[float | None, float | None, Keys]:
    expected = set(product(states, batches))
    if len(batches) != 2 or set(reference) != expected:
        return None, None, ("missing_state_batch",)
    gaps, ratios = [], []
    for batch in batches:
        for x, y in combinations(states, 2):
            gap = dist(reference[x, batch], reference[y, batch])
            if gap <= TOL:
                return None, None, ("missing_reference_gap",)
            gaps.append(gap)
            ratios.append(dist(actual[x, batch], actual[y, batch]) / gap)
    residual = max(dist(actual[s, batches[0]], actual[s, batches[1]]) for s in states)
    retention = min(ratios)
    reasons = () if retention >= MIN_RETENTION else ("conservation",)
    return retention, residual / min(gaps), reasons


def _geometry(trace: Trace, points: tuple[Point, ...]) -> tuple[float | None, float | None, Keys]:
    axis = trace.application.design.features
    indices = tuple(axis.index(k) for k in trace.application.design.included)
    groups = {(r.known_state, r.batch) for r in points}
    reference = {}
    actual = {}
    for key in groups:
        rows = tuple(r for r in points if (r.known_state, r.batch) == key)
        reference[key] = centroid(tuple(r.normalized[i] for i in indices) for r in rows)
        actual[key] = centroid(r.coordinates for r in rows)
    return _evaluate_geometry(
        reference, actual, trace.study.states, tuple(sorted({r.batch for r in points}))
    )


def _refit(trace: Trace, unit: str) -> Fold:
    sub = Trace(
        trace.wire,
        trace.study,
        trace.ancestry,
        trace.strategy,
        trace.training,
        trace.application,
        tuple(r for r in trace.train if r.unit != unit),
        trace.apply,
    )
    fitted = fit(sub)
    return Fold(
        omitted_unit=unit,
        stages=tuple(sub.chain),
        predictions=tuple(r.predicted for r in fitted.points),
        failure=fitted.failure,
    )


def assess(trace: Trace, result: Fit) -> Assessment:
    points = result.points
    reasons: list[str] = []
    error = retention = None
    programs = None
    failure = result.failure
    folds = tuple(_refit(trace, u) for u in sorted({r.unit for r in trace.train}))
    if points:
        programs = describe(trace, points)
        retention, error, flags = _geometry(trace, points)
        reasons.extend(flags)
        if all(dist(p.coordinates, points[0].coordinates) <= TOL for p in points):
            reasons.append("collapse")
            if "conservation" not in reasons:
                reasons.append("conservation")
        predictions = tuple(r.predicted for r in points)
        if any(r.predicted != r.known_state for r in points):
            reasons.append("held_out_recall")
        if any(f.predictions != predictions for f in folds):
            reasons.append("stability")
        if any(p.inferred_order is None for p in points):
            reasons.append("undefined_order")
        if error is None:
            failure = flags[0]
    if any(f.failure is not None for f in folds):
        failure = failure or "incomplete_refit"
    return Assessment(
        partition=trace.application.partition,
        stages=tuple(trace.chain),
        points=points,
        programs=programs,
        folds=folds,
        retention=retention,
        error=error,
        reasons=tuple(reasons),
        failure=failure,
    )
