"""Per-feature numerical trace. No last-iterate estimates on failure."""

from dataclasses import dataclass, field
from fractions import Fraction
from math import isfinite
from typing import Any, Literal

import numpy as np

from devharness.custody.v3.codec import SAFE, require

type Array = np.ndarray[Any, Any]
type Status = Literal["estimated", "unavailable", "filtered", "failed"]


@dataclass(frozen=True, slots=True)
class Fit:
    status: Status
    reason: str | None
    convergence: str
    reference: str
    diagnostics: tuple[tuple[str, str | float | int], ...]
    effect: float | None = None
    se: float | None = None
    p: Fraction | None = None


class NumericalFailure(Exception):
    """A failed stage aborts only this feature."""


@dataclass
class Trace:
    procedure: str
    details: dict[str, str | float | int] = field(default_factory=dict)

    def number(self, key: str, value: float) -> float:
        value = float(value)
        if not isfinite(value) or abs(value) > SAFE:
            raise NumericalFailure("invalid " + key)
        self.details[key] = value
        return value

    def failed(self, message: str, reason: str = "NONCONVERGENCE") -> Fit:
        state = {"SINGULAR": "singular", "BUDGET_EXHAUSTED": "exhausted"}.get(reason, "failed")
        self.details["failure"] = message
        return Fit("failed", reason, state, self.procedure, tuple(self.details.items()))

    def estimated(self, effect: float, se: float, p: float) -> Fit:
        if not (isfinite(effect) and abs(effect) <= SAFE and 0 < se <= SAFE and 0 <= p <= 1):
            raise NumericalFailure("invalid Wald result")
        if p == 0:
            self.details["tail"] = "binary64 underflow to zero"
        return Fit(
            "estimated",
            None,
            "converged",
            self.procedure,
            tuple(self.details.items()),
            float(effect),
            float(se),
            Fraction(float(p)),
        )


def check_design(x: Array, contrast: Array, offsets: Array) -> None:
    require(
        x.ndim == 2
        and 1 < x.shape[1] < len(x)
        and x.size <= 65536
        and offsets.shape == (len(x),)
        and contrast.shape == (x.shape[1],)
        and np.isfinite(x).all()
        and np.isfinite(offsets).all()
        and np.isfinite(contrast).all()
        and np.array_equal(contrast, np.eye(x.shape[1])[-1])
        and np.linalg.matrix_rank(x) == x.shape[1],
        "NOT_ESTIMABLE",
    )
