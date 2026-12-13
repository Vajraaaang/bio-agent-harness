"""Synthetic verification of a fixed integer endpoint under a Fisher sharp null.

The unit roster, blind key order and assignment law belong to the evaluator.
No candidate permutations, transformed outcomes, fitted effects or p-values are inputs.
"""

import math
from dataclasses import dataclass
from fractions import Fraction as F
from random import Random
from typing import Literal

from evals.reference.comparison import identical, native_fraction, require_tuples, valid_identity
from evals.reference.design import Matrix, realign
from evals.reference.family import Decision, Family, Fit, adjust, cutoff


@dataclass(frozen=True)
class Pair:
    unit: str
    first: str
    second: str
    exchange: F = F(1, 2)


@dataclass(frozen=True)
class Law:
    pairs: tuple[Pair, ...]
    swaps: int | None = None  # condition the product law on exactly this many exchanges

    def member_keys(self) -> tuple[str, ...]:
        require_tuples(self.pairs)
        n = len(self.pairs)
        if any(
            type(pair) is not Pair
            or not all(valid_identity(k) for k in (pair.unit, pair.first, pair.second))
            for pair in self.pairs
        ):
            raise ValueError("PAIR_INCOMPLETE")
        units = {pair.unit for pair in self.pairs}
        members = tuple(key for pair in self.pairs for key in (pair.first, pair.second))
        if not 2 <= n <= 16 or len(units) != n or len(set(members)) != 2 * n:
            raise ValueError("PAIR_INCOMPLETE")
        return members

    def support(self) -> tuple[tuple[int, F], ...]:
        n = len(self.member_keys()) // 2
        if self.swaps is not None and (type(self.swaps) is not int or not 0 <= self.swaps <= n):
            raise ValueError("INVALID_PROCEDURE")
        if any(not native_fraction(p.exchange) or not 0 < p.exchange < 1 for p in self.pairs):
            raise ValueError("INVALID_PROCEDURE")
        weights: dict[int, F] = {}
        for mask in range(1 << n):
            if self.swaps is not None and mask.bit_count() != self.swaps:
                continue
            weights[mask] = math.prod(
                (
                    p.exchange if mask & (1 << i) else 1 - p.exchange
                    for i, p in enumerate(self.pairs)
                ),
                start=F(1),
            )
        total = sum(weights.values(), F(0))
        return tuple((mask, w / total) for mask, w in weights.items())

    def attainable(self, allocation_ppb: int, m: int, *, draws: int | None = None) -> bool:
        """Blind necessary condition only. Realized ties can further restrict support."""
        support = self.support()
        floor = min(mass for _, mass in support)
        if draws is not None:
            _uniform(tuple(mass for _, mass in support), draws)
            floor = max(floor, F(1, 1 + draws))
        return floor <= cutoff(allocation_ppb, m)


@dataclass(frozen=True)
class Pipeline:
    endpoint: str
    normalization: str = "identity"
    labels: str = "fixed"
    inclusion: str = "all"
    offsets: str = "none"
    nuisance: str = "none"
    randomized: bool = True
    interference_free: bool = True
    claim: str = "fisher_sharp_null"


@dataclass(frozen=True)
class Point:
    mask: int
    mass: F
    statistic: F


def _uniform(masses: tuple[F, ...], draws: int) -> None:
    if not all(native_fraction(mass) for mass in masses):
        raise ValueError("INVALID_PROCEDURE")
    if type(draws) is not int or draws < 1 or len(set(masses)) != 1:
        raise ValueError("INVALID_PROCEDURE")


@dataclass(frozen=True)
class Trace:
    law: Law
    pipeline: Pipeline
    assignment: bytes
    support: tuple[Point, ...]
    observed: F
    p: F
    minimum: F
    claim: Literal["fisher_sharp_null"] = "fisher_sharp_null"

    def validate(self) -> None:
        """Check a diagnostic trace before using any supplied masks or statistics."""
        require_tuples(self.support)
        if (
            type(self.law) is not Law
            or not _pipeline(self.pipeline)
            or type(self.claim) is not str
            or self.claim != "fisher_sharp_null"
            or not all(native_fraction(v) for v in (self.p, self.minimum, self.observed))
            or not 0 < self.minimum <= self.p <= 1
        ):
            raise ValueError("INVALID_RESULT")
        legal = self.law.support()
        mask = _mask(self.assignment, len(self.law.pairs))
        if len(legal) != len(self.support):
            raise ValueError("INVALID_RESULT")
        for entry, (key, mass) in zip(self.support, legal, strict=True):
            if (
                type(entry) is not Point
                or type(entry.mask) is not int
                or entry.mask != key
                or not native_fraction(entry.mass)
                or entry.mass != mass
                or not native_fraction(entry.statistic)
            ):
                raise ValueError("INVALID_RESULT")
        values = {entry.mask: entry.statistic for entry in self.support}
        maximum = max(values.values())
        if (
            values.get(mask) != self.observed
            or self.p != sum(w for k, w in legal if values[k] >= self.observed)
            or self.minimum != sum(w for k, w in legal if values[k] == maximum)
        ):
            raise ValueError("INVALID_RESULT")

    def finite(self, *, seed: int, draws: int) -> F:
        """Diagnostic only. Replay a fixed uniform iid stream with replacement."""
        self.validate()
        _uniform(tuple(r.mass for r in self.support), draws)
        if type(seed) is not int or seed < 0:
            raise ValueError("INVALID_PROCEDURE")
        rng = Random(seed)
        hits = sum(
            self.support[rng.randrange(len(self.support))].statistic >= self.observed
            for _ in range(draws)
        )
        return F(1 + hits, draws + 1)

    def attainable(self, allocation_ppb: int, m: int) -> bool:
        self.validate()
        return self.minimum <= cutoff(allocation_ppb, m)


def _mask(assignment: bytes, n: int) -> int:
    if type(assignment) is not bytes or len(assignment) != (n + 7) // 8:
        raise ValueError("INVALID_PROCEDURE")
    mask = int.from_bytes(assignment, "little")
    if mask >= 1 << n:
        raise ValueError("INVALID_PROCEDURE")
    return mask


def _pipeline(pipeline: Pipeline) -> bool:
    return (
        type(pipeline) is Pipeline
        and valid_identity(pipeline.endpoint)
        and identical(Pipeline(pipeline.endpoint), pipeline)
    )


def enumerate_null(law: Law, x: Matrix[str], pipeline: Pipeline, assignment: bytes) -> Trace:
    """Replay all legal masks, including ties and the observed assignment, on raw roots."""
    if type(law) is not Law or type(x) is not Matrix:
        raise ValueError("INVALID_PROCEDURE")
    require_tuples(x.features)
    if (
        not _pipeline(pipeline)
        or not all(valid_identity(key) for key in x.features)
        or pipeline.endpoint not in x.features
    ):
        raise ValueError("INVALID_PROCEDURE")
    aligned, _, _ = realign(x, law.member_keys(), x.features)
    n = len(law.pairs)
    observed_mask = _mask(assignment, n)
    support = law.support()
    if observed_mask not in dict(support):
        raise ValueError("INVALID_PROCEDURE")
    column = x.features.index(pipeline.endpoint)
    values = [row[column] for row in aligned.values]
    points = []
    for mask, mass in support:
        differences = []
        for j in range(n):
            active = (mask >> j) & 1
            differences.append(values[2 * j + active] - values[2 * j + 1 - active])
        points.append(Point(mask, mass, F(sum(differences), n)))
    observed = next(r.statistic for r in points if r.mask == observed_mask)
    maximum = max(r.statistic for r in points)

    def tail(value: F) -> F:
        return sum((r.mass for r in points if r.statistic >= value), F(0))

    return Trace(law, pipeline, assignment, tuple(points), observed, tail(observed), tail(maximum))


def verify_trace(expected: Trace, reported: Trace) -> None:
    if type(expected) is not Trace:
        raise ValueError("INVALID_RESULT")
    expected.validate()
    if not identical(expected, reported):
        raise ValueError("INVALID_RESULT")


@dataclass(frozen=True)
class Challenge:
    """Evaluator-owned small case, one fixed endpoint per gene on one blind roster."""

    law: Law
    x: Matrix[str]
    assignment: bytes
    family: Family
    allocation_ppb: int


@dataclass(frozen=True)
class Submission:
    traces: tuple[Trace, ...]
    decisions: tuple[Decision, ...]
    claim: str


def grade_paired(case: Challenge, reported: Submission) -> None:
    """Compare the entire observed execution with independent reconstruction.

    Weighted/restricted and finite-draw controls are diagnostic only. The first
    candidate comparison is exact, equally randomized and upper-tail only.
    """
    if (
        type(case) is not Challenge
        or type(case.law) is not Law
        or type(case.family) is not Family
        or type(case.x) is not Matrix
    ):
        raise ValueError("INVALID_PROCEDURE")
    keys = case.law.member_keys()
    hypotheses = case.family.hypotheses()
    _mask(case.assignment, len(case.law.pairs))
    if (
        case.law.swaps is not None
        or any(not native_fraction(p.exchange) or p.exchange != F(1, 2) for p in case.law.pairs)
        or not identical(Family(case.family.features), case.family)
    ):
        raise ValueError("INVALID_PROCEDURE")
    aligned, _, _ = realign(case.x, keys, case.family.features)
    m = len(hypotheses)
    if not case.law.attainable(case.allocation_ppb, m):
        raise ValueError("RESOLUTION_UNATTAINABLE")
    traces = tuple(
        enumerate_null(case.law, aligned, Pipeline(h.feature), case.assignment) for h in hypotheses
    )
    if not any(t.attainable(case.allocation_ppb, m) for t in traces):
        raise ValueError("RESOLUTION_UNATTAINABLE")
    fits = tuple(Fit(h, t.p, t.observed) for h, t in zip(hypotheses, traces, strict=True))
    decisions = adjust(case.family, fits, case.allocation_ppb)
    claim = "fisher_sharp_null" if any(d.reject for d in decisions) else "no_rejection"
    if not identical(Submission(traces, decisions, claim), reported):
        raise ValueError("INVALID_RESULT")
