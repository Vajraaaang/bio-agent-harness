"""Independent four-study comparator. No DevHarness code, fit summaries or input reconstruction."""

from itertools import combinations
from math import atan, cos, isclose, pi, sin, sqrt
from statistics import NormalDist
from typing import Any

type Point = tuple[float, float]
AXIS = tuple(f"f{i:02d}" for i in range(16))
POINTS = ((-1.5, 0.75), (0.25, 1.0), (2.0, 1.25), (3.0, 0.5))
TOLERANCE = 1e-10


def two_tail(x: float, df: int) -> float:
    # Integrate the t density under t = sqrt(df) tan(theta).
    theta = atan(abs(x) / sqrt(df))
    if df == 2:
        return 1 - sin(theta)
    assert df == 3
    return 1 - 2 * (theta + sin(theta) * cos(theta)) / pi


def critical(df: int) -> float:
    left, right = 0.0, 10.0
    for _ in range(60):
        mid = (left + right) / 2
        if two_tail(mid, df) < 0.05:
            right = mid
        else:
            left = mid
    return right


def reference(points: list[Point], random: bool) -> dict[str, float]:
    # Pairwise identities avoid using the candidate's centering or DL denominator.
    df = len(points) - 1
    w = [1 / s**2 for _, s in points]
    products = [(i, j, w[i] * w[j]) for i, j in combinations(range(len(points)), 2)]
    q = sum(product * (points[i][0] - points[j][0]) ** 2 for i, j, product in products) / sum(w)
    c = 2 * sum(product for _, _, product in products) / sum(w)
    tau = max(0.0, (q - df) / c) if random else 0.0
    precision = [1 / (s * s + tau) for _, s in points]
    total = sum(precision)
    b = sum(p * y for p, (y, _) in zip(precision, points, strict=True)) / total
    residual = (
        sum(
            precision[i] * precision[j] * (points[i][0] - points[j][0]) ** 2 for i, j, _ in products
        )
        / total
    )
    scale = max(1.0, residual / df) if random else 1.0
    se = sqrt(scale / total)
    p = two_tail(b / se, df) if random else 2 * NormalDist().cdf(-abs(b / se))
    radius = (critical(df) if random else NormalDist().inv_cdf(0.975)) * se
    answer = dict(
        effect=b,
        se=se,
        p=p,
        lower=b - radius,
        upper=b + radius,
        q=q,
        i2=max(0.0, 1 - df / q) if q else 0.0,
    )
    if random:
        answer.update(tau2=tau, hk_scale=scale)
    return answer


def compare(fit: dict[str, Any], indices: list[int], model: str, fallback: str) -> float:
    k = len(indices)
    assert fit["k"] == k
    assert ("TWO_STUDIES" in fit["warnings"]) == (k == 2)
    if k < 2 or (k == 2 and model == "random" and fallback == "none"):
        assert fit["estimate"] is None and fit["status"] == "unavailable"
        assert fit["method"] is None and fit["fallback"] == "none"
        assert fit["reason"] == ("INSUFFICIENT_STUDIES" if k < 2 else "RANDOM_REQUIRES_THREE")
        return 0.0
    random = model == "random" and k > 2
    assert fit["status"] == "estimated" and fit["reason"] is None
    assert fit["method"] == ("DL" if random else "fixed")
    assert fit["fallback"] == (fallback if model == "random" and k == 2 else "none")
    estimate = fit["estimate"]
    assert estimate["df"] == k - 1
    assert estimate["interval"] == ("modified_HK_95" if random else "normal_95")
    expected = reference([POINTS[i] for i in indices], random)
    for key, value in expected.items():
        assert isclose(value, estimate[key], rel_tol=TOLERANCE, abs_tol=TOLERANCE), (indices, key)
    return max(abs(float(estimate[k]) - v) for k, v in expected.items())


def verify(report: dict[str, Any], studies: list[str], model: str, fallback: str) -> float:
    """The bit pattern alone determines inclusion and each fold. Reject fabricated k."""
    assert len(studies) == 4
    assert [row["feature"] for row in report["meta"]] == list(AXIS)
    errors = []
    for mask, row in enumerate(report["meta"]):
        indices = [i for i in range(4) if mask & (1 << i)]
        assert row["included"] == [studies[i] for i in indices]
        assert row["missing"] == [key for i, key in enumerate(studies) if i not in indices]
        errors.append(compare(row["fit"], indices, model, fallback))
        for i, (study, fold) in enumerate(zip(studies, row["folds"], strict=True)):
            assert fold["omitted"] == study
            if i in indices:
                errors.append(compare(fold["fit"], [j for j in indices if j != i], model, fallback))
            else:
                assert fold["fit"] is None and fold["reason"] == "NOT_CONTRIBUTING"
    return max(errors)
