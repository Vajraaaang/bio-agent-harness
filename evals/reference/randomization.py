"""Synthetic verification of a fixed integer endpoint under a Fisher sharp null.

The unit roster, blind key order and assignment law belong to the evaluator.
No candidate permutations, transformed outcomes, fitted effects or p-values are inputs.
"""

import math
from dataclasses import dataclass
from fractions import Fraction as F
from random import Random
from typing import Literal

from evals.reference.design import Matrix, count, realign
from evals.reference.family import cutoff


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

    def support(self) -> tuple[tuple[int, F], ...]:
        n = len(self.pairs)
        units = {pair.unit for pair in self.pairs}
        members = {key for pair in self.pairs for key in (pair.first, pair.second)}
        if (
            not 2 <= n <= 16
            or len(units) != n
            or not all(units)
            or len(members) != 2 * n
            or not all(members)
        ):
            raise ValueError("PAIR_INCOMPLETE")
        if self.swaps is not None and (type(self.swaps) is not int or not 0 <= self.swaps <= n):
            raise ValueError("INVALID_PROCEDURE")
        if any(not isinstance(p.exchange, F) or not 0 < p.exchange < 1 for p in self.pairs):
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

    def finite(self, *, seed: int, draws: int) -> F:
        """Diagnostic only. Replay a fixed uniform iid stream with replacement."""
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
        return self.minimum <= cutoff(allocation_ppb, m)


def enumerate_null(law: Law, x: Matrix[str], pipeline: Pipeline, assignment: bytes) -> Trace:
    """Replay all legal masks, including ties and the observed assignment, on raw roots."""
    if (
        pipeline != Pipeline(pipeline.endpoint)
        or pipeline.randomized is not True
        or pipeline.interference_free is not True
        or pipeline.endpoint not in x.features
    ):
        raise ValueError("INVALID_PROCEDURE")
    support = law.support()
    n = len(law.pairs)
    if type(assignment) is not bytes or len(assignment) != (n + 7) // 8:
        raise ValueError("INVALID_PROCEDURE")
    observed_mask = int.from_bytes(assignment, "little")
    if observed_mask not in dict(support):
        raise ValueError("INVALID_PROCEDURE")
    keys = tuple(k for p in law.pairs for k in (p.first, p.second))
    aligned, _, _ = realign(x, keys, x.features)
    column = x.features.index(pipeline.endpoint)
    values = [count(row[column]) for row in aligned.values]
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
    if expected != reported:
        raise ValueError("INVALID_RESULT")
