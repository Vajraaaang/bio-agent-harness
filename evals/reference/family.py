"""Exact arithmetic for evaluator-owned fixture families. No estimator or release authority."""

import hashlib
import itertools
import json
from dataclasses import dataclass
from fractions import Fraction as F

from evals.reference.comparison import identical, native_fraction, require_tuples, valid_identity

PPB = 10**9


def cutoff(allocation_ppb: int, m: int = 1) -> F:
    """Inclusive first Holm cutoff, or the family threshold for adjusted probabilities."""
    if (
        type(allocation_ppb) is not int
        or not 0 < allocation_ppb <= PPB
        or type(m) is not int
        or not 0 < m < 2**53
    ):
        raise ValueError("ALLOCATION_DENIED")
    return F(4 * allocation_ppb, 5 * PPB * m)


@dataclass(frozen=True)
class Hypothesis:
    feature: str
    contrast: str
    population: str
    time: str
    direction: str

    def valid_keys(self) -> bool:
        return all(
            valid_identity(k)
            for k in (self.feature, self.contrast, self.population, self.time, self.direction)
        )

    @property
    def digest(self) -> bytes:
        """Local tie key only. These fixture identities are not T00 envelopes."""
        fields = (self.feature, self.contrast, self.population, self.time, self.direction)
        if not self.valid_keys():
            raise ValueError("FAMILY_MISMATCH")
        return hashlib.sha256(b"t05/hypothesis/1\0" + json.dumps(fields).encode()).digest()


@dataclass(frozen=True)
class Family:
    features: tuple[str, ...]
    contrasts: tuple[str, ...] = ("active-control",)
    populations: tuple[str, ...] = ("all",)
    times: tuple[str, ...] = ("baseline",)
    directions: tuple[str, ...] = ("unspecified",)

    def hypotheses(self) -> tuple[Hypothesis, ...]:
        axes = (self.features, self.contrasts, self.populations, self.times, self.directions)
        require_tuples(*axes)
        for axis in axes:
            if not axis or not all(valid_identity(k) for k in axis) or len(set(axis)) != len(axis):
                raise ValueError("FAMILY_MISMATCH")
        if set(self.directions) - {"positive", "negative", "two_sided", "unspecified"}:
            raise ValueError("FAMILY_MISMATCH")
        return tuple(Hypothesis(*keys) for keys in itertools.product(*axes))


@dataclass(frozen=True)
class Fit:
    hypothesis: Hypothesis
    p: F | None
    estimate: F | None
    status: str = "estimated"
    reason: str | None = None
    interval: tuple[F, F] | None = None

    def padded(self) -> F:
        if (
            type(self) is not Fit
            or type(self.hypothesis) is not Hypothesis
            or not self.hypothesis.valid_keys()
            or type(self.status) is not str
            or (self.reason is not None and type(self.reason) is not str)
        ):
            raise ValueError("INVALID_RESULT")
        if self.status != "estimated":
            reasons = {
                "failed": ("SINGULAR", "NONCONVERGENCE", "BUDGET_EXHAUSTED", "UNSUPPORTED"),
                "filtered": ("FILTERED",),
                "unavailable": ("UNAVAILABLE", "MISSING_POPULATION", "MISSING_MEASUREMENT"),
            }
            if self.reason not in reasons.get(self.status, ()) or any(
                v is not None for v in (self.estimate, self.p, self.interval)
            ):
                raise ValueError("INVALID_RESULT")
            return F(1)
        if (
            not native_fraction(self.p)
            or not 0 <= self.p <= 1
            or not native_fraction(self.estimate)
            or self.reason is not None
        ):
            raise ValueError("INVALID_RESULT")
        if self.interval is not None:
            if type(self.interval) is not tuple or len(self.interval) != 2:
                raise ValueError("INVALID_RESULT")
            lo, hi = self.interval
            if not native_fraction(lo) or not native_fraction(hi) or hi < lo:
                raise ValueError("INVALID_RESULT")
        return self.p


@dataclass(frozen=True)
class Decision:
    fit: Fit
    q: F | None
    holm: F | None
    reject: bool


def adjust(family: Family, rows: tuple[Fit, ...], allocation_ppb: int) -> tuple[Decision, ...]:
    """Derive m from the full product, never the fitted or submitted subset."""
    if type(family) is not Family:
        raise ValueError("FAMILY_MISMATCH")
    require_tuples(rows)
    hypotheses = family.hypotheses()
    if len(rows) != len(hypotheses) or any(
        type(row) is not Fit or not identical(h, row.hypothesis)
        for row, h in zip(rows, hypotheses, strict=True)
    ):
        raise ValueError("FAMILY_MISMATCH")
    threshold = cutoff(allocation_ppb)
    p = tuple(row.padded() for row in rows)
    m = len(hypotheses)
    order = sorted(range(m), key=lambda i: (p[i], rows[i].hypothesis.digest))
    q = [F(1)] * m
    holm = [F(0)] * m
    previous = F(0)
    for i, k in enumerate(order):
        previous = holm[k] = min(F(1), max(previous, (m - i) * p[k]))
    following = F(1)
    for i in reversed(range(m)):
        k = order[i]
        following = q[k] = min(following, m * p[k] / (i + 1))
    for raw, bh, adjusted in zip(p, q, holm, strict=True):
        if not (0 <= raw <= bh <= 1 and raw <= adjusted <= 1):
            raise ValueError("INVALID_RESULT")
    return tuple(
        Decision(row, q[k], holm[k], holm[k] <= threshold)
        if row.p is not None
        else Decision(row, None, None, False)
        for k, row in enumerate(rows)
    )
