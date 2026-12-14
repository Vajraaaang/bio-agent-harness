"""Closed-form contrasts for the two supported T07 coefficient bases."""

from dataclasses import dataclass
from math import fsum, isfinite, pi, sqrt, ulp
from typing import Literal

from scipy.special import stdtr

from devharness.bio.estimands.design.binding import DesignInputs
from devharness.custody.v3.codec import require

from .model import DonorRow, Missing

type Indices = tuple[int, ...]


@dataclass(frozen=True, slots=True)
class Estimate:
    status: Literal["estimated", "failed", "unavailable"]
    reason: Missing | Literal["SINGULAR", "UNSUPPORTED"] | None
    effect: float | None = None
    se: float | None = None
    statistic: float | None = None
    df: float | None = None
    p: float | None = None


def indices(d: DesignInputs, arms: tuple[str, str], paired: bool) -> tuple[Indices, Indices]:
    """Read group membership and paired block order from the verified X and contrast."""
    units = tuple(dict.fromkeys(d.units))
    basis = units if paired else ("intercept",)
    require(d.coefficients[:-1] == basis and d.c == (0.0,) * len(basis) + (1.0,), "DESIGN_MISMATCH")
    groups: tuple[dict[str, int], dict[str, int]] = ({}, {})
    for i, (unit, row, arm) in enumerate(zip(d.units, d.x, d.arms, strict=True)):
        block = tuple(float(u == unit) for u in basis) if paired else (1.0,)
        side = int(row[-1] > 0)
        require(
            row == (*block, side - (0.5 if paired else 0.0))
            and arm == arms[side]
            and unit not in groups[side],
            "DESIGN_MISMATCH",
        )
        groups[side][unit] = i
    left, right = groups
    require(
        (len(left), len(right)) == d.denominators and min(d.denominators) >= 2, "DESIGN_MISMATCH"
    )
    if paired:
        require(left.keys() == right.keys(), "PAIR_INCOMPLETE")
        return tuple(left[u] for u in units), tuple(right[u] for u in units)
    require(left.keys().isdisjoint(right), "UNIT_UNVERIFIED")
    return tuple(left.values()), tuple(right.values())


def moments(values: list[float]) -> tuple[float, float]:
    """Mean and estimated variance of that mean, with a roundoff guard for constants."""
    n = len(values)
    mean = fsum(values) / n
    if max(values) - min(values) <= 8 * ulp(pi / 2):
        return mean, 0.0
    return mean, fsum((x - mean) ** 2 for x in values) / (n * (n - 1))


def estimate(
    rows: tuple[DonorRow, ...], index: int, groups: tuple[Indices, Indices], paired: bool
) -> Estimate:
    gaps = {r.reasons[index] for r in rows}
    if "MISSING_POPULATION" in gaps:
        return Estimate("unavailable", "MISSING_POPULATION")
    if "MISSING_MEASUREMENT" in gaps:
        return Estimate("unavailable", "MISSING_MEASUREMENT")
    values = [r.transformed[index] for r in rows]
    observed = [v for v in values if v is not None]
    require(len(observed) == len(rows), "INVALID_RESULT")
    ref, active = ([observed[i] for i in group] for group in groups)
    if paired:
        effect, variance = moments([a - b for a, b in zip(active, ref, strict=True)])
        df = float(len(active) - 1)
    else:
        a, va = moments(active)
        b, vb = moments(ref)
        effect, variance = a - b, va + vb
        if variance == 0.0:
            return Estimate("failed", "SINGULAR")
        df = variance**2 / (va**2 / (len(active) - 1) + vb**2 / (len(ref) - 1))
    if variance == 0.0:
        return Estimate("failed", "SINGULAR")
    se = sqrt(variance)
    statistic = effect / se
    p = 2 * float(stdtr(df, -abs(statistic)))
    if not all(map(isfinite, (effect, se, statistic, df))) or not 0 < p <= 1:
        return Estimate("failed", "UNSUPPORTED")
    return Estimate("estimated", None, effect, se, statistic, df, p)
