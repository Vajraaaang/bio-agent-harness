"""First positive and adverse controls for the two count procedures and Fisher arithmetic."""

from fractions import Fraction

import numpy as np
import pytest

from devharness.bio.methods.bulk.fit import fit_counts
from devharness.bio.methods.fisher.statistic import DiagnosticLaw, diagnostic
from devharness.bio.methods.registry import Method
from devharness.custody.v3.codec import Refusal


@pytest.mark.parametrize("method", [Method.LEGACY, Method.PYDESEQ])
def test_a13_keeps_full_family(method: Method) -> None:
    x = np.array([[1, i % 2, int(i >= 4)] for i in range(8)], dtype=float)
    good = [9, 24, 18, 10, 84, 38, 48, 91]
    y = np.array([good, [0] * 8, [0] * 4 + [8] * 4, good], dtype=np.uint64).T
    fits = fit_counts(
        method, y, x, np.array([0.0, 0.0, 1.0]), np.zeros(8), (True, True, True, False)
    )
    assert [f.status for f in fits] == ["estimated", "unavailable", "failed", "filtered"]
    assert fits[0].effect is not None and fits[0].effect > 0
    for f in fits[1:]:
        assert f.effect is f.se is None and f.p is None
        assert f.reason


def test_a35_mass_and_ties() -> None:
    law = DiagnosticLaw(pairs=2, support=((0, 1, 4), (1, 1, 2), (3, 1, 4)))
    result = diagnostic(law, ((7, 1), (1, 1)), 0)
    assert result.p == Fraction(1, 4) and result.statistic == 3
    with pytest.raises(Refusal):
        diagnostic(law, ((7, 1), (1, 1)), 2)


def test_a13_refuse_bad_dispersion_and_finite_failed_iterate(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from pydeseq2 import utils

    x = np.array([[1, i // 4] for i in range(8)], dtype=float)
    y = np.array([[8, 30, 17, 9, 50, 78, 99, 26]], dtype=np.uint64).T

    def check() -> str:
        (fit,) = fit_counts(Method.PYDESEQ, y, x, np.array([0.0, 1.0]), np.zeros(8), (True,))
        assert fit.status == "failed" and fit.effect is fit.se is None and fit.p is None
        return str(dict(fit.diagnostics)["failure"])

    with monkeypatch.context() as m:
        m.setattr(utils, "fit_alpha_mle", lambda *args: (0.1, False))
        assert "grid replacement rejected" in check()
        m.setattr(utils, "fit_alpha_mle", lambda *args: (np.nan, True))
        assert "invalid gene-wise dispersion" in check()
    monkeypatch.setattr(utils, "irls_solver", lambda *args: (np.zeros(2), np.ones(8), None, False))
    assert "unverified IRLS" in check()


def test_a13_singular_and_exhausted(monkeypatch: pytest.MonkeyPatch) -> None:
    from devharness.bio.kernels.nb_irls import DenseDesign
    from devharness.bio.methods.bulk import legacy

    x = np.array([[1, i // 4] for i in range(8)], dtype=float)
    y = np.array([[8, 30, 17, 9, 50, 78, 99, 26]], dtype=np.uint64).T

    def check(reason: str) -> None:
        (fit,) = fit_counts(Method.LEGACY, y, x, np.array([0.0, 1.0]), np.zeros(8), (True,))
        assert fit.status == "failed" and fit.effect is fit.se is None and fit.p is None
        assert fit.reason == reason

    with monkeypatch.context() as m:
        m.setattr(DenseDesign, "solve", lambda *args: np.full((1, 2), np.nan))
        check("SINGULAR")
    from functools import partial

    original = legacy.solve

    monkeypatch.setattr(legacy, "solve", partial(original, limit=1))
    check("BUDGET_EXHAUSTED")
    with pytest.raises(Refusal, match="NOT_ESTIMABLE"):
        fit_counts(Method.LEGACY, y, np.ones_like(x), np.array([0.0, 1.0]), np.zeros(8), (True,))


@pytest.mark.parametrize("n", [5, 10, 18, 21])
def test_a13_convex_dispersion_at_floor(n: int) -> None:
    arms = np.asarray([int(i >= n // 2) for i in range(n)])
    y = np.asarray(10 + 10 * arms, dtype=np.uint64)[:, None]
    x = np.column_stack([np.ones(n), arms])
    (fit,) = fit_counts(Method.LEGACY, y, x, np.array([0.0, 1.0]), np.zeros(n), (True,))
    assert fit.status == "estimated", fit
    assert fit.effect == pytest.approx(np.log(2.0), abs=1e-10, rel=0)
    d = dict(fit.diagnostics)
    assert d["bounded"] == d["median_prior"] == d["dispersion"] == 1e-4


@pytest.mark.parametrize(
    "bounded,prior", [(0.0, 1.0), (10.01, 0.2), (1.0, -0.01), (1.0, 11.0), (1.0, np.nan)]
)
def test_a13_refuse_invalid_shrinkage_components(bounded: float, prior: float) -> None:
    from devharness.bio.methods.bulk.diagnostics import NumericalFailure, Trace
    from devharness.bio.methods.bulk.legacy import wald

    x = np.array([[1, i // 4] for i in range(8)], dtype=float)
    y = np.array([8, 30, 17, 9, 50, 78, 99, 26], dtype=float)
    with pytest.raises(NumericalFailure):
        wald(Trace("Wald F", {"bounded": bounded}), x, y, np.array([0.0, 1.0]), np.zeros(8), prior)


def test_extreme_wald_tail_keeps_reported_zero() -> None:
    from devharness.bio.methods.bulk.diagnostics import Trace

    fit = Trace("Wald z").estimated(40.0, 1.0, 0.0)
    assert fit.p == 0 and dict(fit.diagnostics)["tail"] == "binary64 underflow to zero"
