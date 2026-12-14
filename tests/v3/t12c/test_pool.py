"""Analytic reference cases for the T12c numerical kernel."""

from math import erfc, sqrt
from statistics import NormalDist

import pytest


def test_fixed_and_explicit_two_study_policy() -> None:
    from devharness.bio.methods.cohorts.pool import pool

    pairs = ((1.0, 1.0), (3.0, 2.0))
    fixed = pool(pairs, "fixed", "none", "two_sided")
    assert fixed.k == 2 and fixed.method == "fixed" and fixed.fallback == "none"
    assert fixed.estimate is not None and "TWO_STUDIES" in fixed.warnings
    estimate = fixed.estimate
    assert estimate.interval == "normal_95"
    assert estimate.effect == 7 / 5
    assert estimate.se == pytest.approx(sqrt(4 / 5), abs=1e-12)
    assert estimate.q == 4 / 5 and estimate.i2 == 0 and estimate.tau2 is None
    assert estimate.p == pytest.approx(erfc(1.4 / sqrt(1.6)), abs=1e-12)
    assert estimate.upper == pytest.approx(1.4 + NormalDist().inv_cdf(0.975) * sqrt(0.8))
    refused = pool(pairs, "random", "none", "two_sided")
    assert refused.estimate is None and refused.reason == "RANDOM_REQUIRES_THREE"
    fallback = pool(pairs, "random", "exploratory_declared", "two_sided")
    assert fallback.method == "fixed" and fallback.estimate == estimate
    assert fallback.fallback == "exploratory_declared" and "FIXED_SENSITIVITY" in fallback.warnings


def test_three_study_moments() -> None:
    from devharness.bio.methods.cohorts.pool import pool

    fit = pool(((-2.0, 1.0), (0.0, 1.0), (2.0, 1.0)), "random", "none", "two_sided")
    assert fit.k == 3 and fit.method == "DL"
    row = fit.estimate
    assert row and row.interval == "modified_HK_95" and row.df == 2
    assert row.q == 8 and row.tau2 == 3 and row.i2 == 0.75
    assert row.effect == 0 and row.p == 1 and row.se == pytest.approx(sqrt(4 / 3))
    # For df=2 the central mass within ±t is t/sqrt(2+t²).
    assert row.upper == pytest.approx(sqrt(4 / 3) * sqrt(2 * 0.95**2 / (1 - 0.95**2)), abs=1e-10)


@pytest.mark.parametrize("pairs", [(), ((1.0, 1.0),)])
def test_too_few(pairs: tuple[tuple[float, float], ...]) -> None:
    from devharness.bio.methods.cohorts.pool import pool

    fit = pool(pairs, "fixed", "none", "positive")
    assert fit.k == len(pairs) and fit.reason == "INSUFFICIENT_STUDIES"
    assert fit.estimate is None and fit.method is None


def test_floor_and_arithmetic_failure() -> None:
    from devharness.bio.methods.cohorts.pool import pool

    fit = pool(((1.0, 1.0), (1.0, 2.0), (1.0, 3.0)), "random", "none", "negative")
    assert fit.estimate and fit.estimate.q == fit.estimate.tau2 == 0
    assert fit.estimate.se == pytest.approx(6 / 7) and "HK_FLOOR" in fit.warnings
    failed = pool(((1.0, 1e-200), (2.0, 1e-200)), "fixed", "none", "positive")
    assert failed.estimate is None and failed.status == "failed" and failed.reason
    assert failed.k == 2 and failed.method == "fixed"
    # A positive normal tail beyond binary64 resolution must not become an exact zero.
    tiny = pool(((90.0, 1.0), (91.0, 1.0)), "fixed", "none", "two_sided")
    assert tiny.estimate is None and tiny.status == "failed"
