"""Numerical kernel only. Identity, design and family checks live in the adapter."""

from fractions import Fraction
from math import erfc, isfinite, sqrt
from statistics import NormalDist
from typing import Literal

from scipy.special import stdtr, stdtrit

from devharness.bio.measurement_v3.model import Frozen, Keys
from devharness.custody.v3.codec import SAFE, require

type Pairs = tuple[tuple[float, float], ...]
type Model = Literal["fixed", "random"]
type Fallback = Literal["none", "exploratory_declared"]
type Direction = Literal["positive", "negative", "two_sided"]
type Method = Literal["fixed", "DL"]
MAX_STUDIES = 12


class Estimate(Frozen):
    effect: float
    se: float
    p: float
    lower: float
    upper: float
    interval: Literal["normal_95", "modified_HK_95"]
    q: float
    df: int
    i2: float
    tau2: float | None
    hk_scale: float | None


class Fit(Frozen):
    k: int
    method: Method | None
    fallback: Fallback
    fallback_reason: Literal["RANDOM_REQUIRES_THREE"] | None = None
    warnings: Keys
    status: Literal["estimated", "unavailable", "failed"]
    reason: str | None
    estimate: Estimate | None


def tail(statistic: float, direction: Direction, df: int | None = None) -> float:
    """One specified tail or both. Never derive a preferred direction from results."""
    z = (
        abs(statistic)
        if direction == "two_sided"
        else (statistic if direction == "positive" else -statistic)
    )
    one = erfc(z / sqrt(2)) / 2 if df is None else float(stdtr(df, -z))
    return one * 2 if direction == "two_sided" else one


def moments(
    y: tuple[Fraction, ...], weights: tuple[Fraction, ...]
) -> tuple[Fraction, Fraction, Fraction]:
    total = sum(weights, Fraction())
    mean = sum((v * w for v, w in zip(y, weights, strict=True)), Fraction()) / total
    q = sum((w * (v - mean) ** 2 for v, w in zip(y, weights, strict=True)), Fraction())
    return total, mean, q


def number(value: Fraction) -> float:
    result = float(value)
    if abs(result) > SAFE or (value and not result):
        raise ArithmeticError("not representable")
    return result


def estimate(pairs: Pairs, method: Method, direction: Direction, warnings: list[str]) -> Estimate:
    # Avoid cancellation in the DL denominator, Q and the sign of the weighted sum.
    y = tuple(Fraction(v) for v, _ in pairs)
    variances = tuple(Fraction(se) ** 2 for _, se in pairs)
    weights = tuple(1 / v for v in variances)
    d = len(y) - 1
    total, mean, q = moments(y, weights)
    tau = scale = None
    df = None
    if method == "DL":
        c = total - sum((w * w for w in weights), Fraction()) / total
        tau = max(Fraction(), (q - d) / c)
        total, mean, residual = moments(y, tuple(1 / (v + tau) for v in variances))
        scale = residual / d
        if scale < 1:
            warnings.append("HK_FLOOR")
            scale = Fraction(1)
        df = d
    effect = number(mean)
    se = sqrt(float((scale or Fraction(1)) / total))
    if not 0 < se <= SAFE:
        raise ArithmeticError("unrepresentable standard error")
    p = tail(effect / se, direction, df)
    critical = NormalDist().inv_cdf(0.975) if df is None else float(stdtrit(df, 0.975))
    low, high = effect - critical * se, effect + critical * se
    if not (0 < p <= 1 and -SAFE <= low < effect < high <= SAFE):
        raise ArithmeticError("unrepresentable probability or interval")
    return Estimate(
        effect=effect,
        se=se,
        p=p,
        lower=low,
        upper=high,
        interval="normal_95" if df is None else "modified_HK_95",
        q=number(q),
        df=d,
        i2=number(max(Fraction(), 1 - d / q)) if q else 0.0,
        tau2=number(tau) if tau is not None else None,
        hk_scale=number(scale) if scale is not None else None,
    )


def pool(pairs: Pairs, model: Model, fallback: Fallback, direction: Direction) -> Fit:
    """Pool exactly these contributors. k reports inputs even when no fit is possible."""
    k = len(pairs)
    require(k <= MAX_STUDIES, "RESOURCE_LIMIT")
    require(
        model in ("fixed", "random")
        and direction in ("positive", "negative", "two_sided")
        and (fallback == "none" or (model == "random" and fallback == "exploratory_declared")),
        "INVALID_PROCEDURE",
    )
    require(
        all(
            type(x) in (int, float) and abs(x) <= SAFE and isfinite(x) for row in pairs for x in row
        )
        and all(se > 0 for _, se in pairs),
        "INVALID_RESULT",
    )
    warnings = ["TWO_STUDIES"] if k == 2 else []
    if k < 2 or (k == 2 and model == "random" and fallback == "none"):
        return Fit(
            k=k,
            method=None,
            fallback="none",
            status="unavailable",
            estimate=None,
            reason="INSUFFICIENT_STUDIES" if k < 2 else "RANDOM_REQUIRES_THREE",
            warnings=tuple(warnings),
        )
    actual: Method = "fixed" if model == "fixed" or k == 2 else "DL"
    used: Fallback = "none"
    if model == "random" and actual == "fixed":
        warnings.append("FIXED_SENSITIVITY")
        used = "exploratory_declared"
    try:
        result = estimate(pairs, actual, direction, warnings)
    except ArithmeticError:
        return Fit(
            k=k,
            method=actual,
            fallback=used,
            fallback_reason="RANDOM_REQUIRES_THREE" if used != "none" else None,
            warnings=tuple(warnings),
            estimate=None,
            status="failed",
            reason="NUMERIC_RANGE",
        )
    return Fit(
        k=k,
        method=actual,
        fallback=used,
        fallback_reason="RANDOM_REQUIRES_THREE" if used != "none" else None,
        warnings=tuple(warnings),
        estimate=result,
        status="estimated",
        reason=None,
    )
