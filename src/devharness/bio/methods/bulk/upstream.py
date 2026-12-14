"""PyDESeq2 0.5.4 gene-wise dispersion, NB IRLS and two-sided Wald z."""

import numpy as np
from pydeseq2 import utils
from scipy.linalg import solve

from .diagnostics import Array, NumericalFailure, Trace


def _path(trace: Trace, x: Array, y: Array, sizes: Array, alpha: float, phase: str) -> Array:
    """Guard the pinned solver's switch points. Its final bool combines two optimizers."""
    q, r = np.linalg.qr(x)
    beta = solve(r, q.T @ np.log(y / sizes + 0.1))
    dev = 1000.0
    ridge = np.eye(x.shape[1]) * 1e-6
    for i in range(1, 250):
        mu = np.maximum(sizes * np.exp(x @ beta), 0.5)
        w = mu / (1 + alpha * mu)
        z = np.log(mu / sizes) + (y - mu) / mu
        beta = solve((x.T * w) @ x + ridge, x.T @ (w * z), assume_a="pos")
        trace.details[phase + "_iterations"] = i
        if not np.isfinite(beta).all() or np.max(np.abs(beta)) > 30:
            raise NumericalFailure("IRLS optimizer switch refused")
        mu = np.maximum(sizes * np.exp(x @ beta), 0.5)
        updated = -2 * float(utils.nb_nll(y, mu, alpha))
        if abs(updated - dev) / (abs(updated) + 0.1) <= 1e-8:
            return np.asarray(beta)
        dev = updated
    raise TimeoutError("IRLS switch boundary")


def _irls(
    trace: Trace, x: Array, y: Array, sizes: Array, alpha: float, phase: str
) -> tuple[Array, Array]:
    trace.details["stage"] = phase
    expected = _path(trace, x, y, sizes, alpha, phase)
    beta, mu, _, ok = utils.irls_solver(y, sizes, x, alpha)
    if (
        not ok
        or not np.array_equal(beta, expected)
        or not np.array_equal(mu, sizes * np.exp(x @ expected))
    ):
        raise NumericalFailure("unverified IRLS path")
    return np.asarray(beta), np.asarray(mu)


def wald(trace: Trace, x: Array, y: Array, c: Array, offsets: Array) -> tuple[float, float, float]:
    sizes = np.exp(offsets)
    normalized = (y / sizes)[:, None]
    trace.details["stage"] = "initial dispersion"
    upper = float(max(10, len(x)))
    rough = trace.number("rough", utils.fit_rough_dispersions(normalized, x)[0])
    moments = trace.number("moment", utils.fit_moments_dispersions(normalized, sizes)[0])
    initial = trace.number("initial", np.clip(min(rough, moments), 1e-8, upper))
    if len(np.unique(x, axis=0)) == x.shape[1]:
        trace.details["mean"] = "linear"
        mu = utils.fit_lin_mu(y, sizes, x)
    else:
        trace.details["mean"] = "IRLS"
        _, mu = _irls(trace, x, y, sizes, initial, "pilot")
    trace.details["stage"] = "Cox-Reid MLE"
    mle, ok = utils.fit_alpha_mle(y, x, mu, initial, 1e-8, upper)
    if not ok:
        raise NumericalFailure("dispersion optimizer failed, grid replacement rejected")
    if not (1e-8 * (1 - 1e-14) <= mle <= upper * (1 + 1e-14)):
        raise NumericalFailure("invalid gene-wise dispersion")
    alpha = trace.number("dispersion", np.clip(mle, 1e-8, upper))
    beta, mu = _irls(trace, x, y, sizes, alpha, "final")
    trace.details["stage"] = "Wald z"
    p, z, se = utils.wald_test(x, alpha, beta, mu, 1e-6 * np.eye(len(c)), c, 0.0, None)
    trace.number("statistic", z)
    return float(c @ beta), float(se), float(p)
