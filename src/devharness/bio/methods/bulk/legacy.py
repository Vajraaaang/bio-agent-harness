"""V2 dense NB equations with visible stopping, finite moments and no LRT rescue."""

import numpy as np
from scipy.stats import f

from devharness.bio.kernels.nb_irls import DenseDesign

from .diagnostics import Array, NumericalFailure, Trace


def _deviance(y: Array, mu: Array, alpha: float) -> float:
    positive = y > 0
    saturated = np.sum(y[positive] * np.log(y[positive] / mu[positive]))
    shape = 1 / alpha
    other = np.sum((y + shape) * np.log((y + shape) / (mu + shape)))
    return float(2 * (saturated - other))


def solve(
    trace: Trace, x: Array, y: Array, offsets: Array, alpha: float, *, phase: str, limit: int = 200
) -> tuple[Array, Array]:
    trace.details["stage"] = phase
    design = DenseDesign(x)
    mu = (y + y.mean()) / 2
    dev = _deviance(y, mu, alpha)
    for step in range(1, limit + 1):
        weights = mu / (1 + alpha * mu)
        response = np.log(mu) + (y - mu) / mu - offsets
        beta = design.solve(weights[None, :], response[None, :])[0]
        trace.details[phase + "_iterations"] = step
        if not np.isfinite(beta).all():
            raise np.linalg.LinAlgError("singular normal equations")
        eta = x @ beta + offsets
        if np.max(np.abs(eta)) >= 36:
            raise NumericalFailure("predictor bound")
        mu = np.exp(eta)
        updated = _deviance(y, mu, alpha)
        if abs(updated - dev) <= 1e-8:
            return beta, mu
        dev = updated
    raise TimeoutError("IRLS limit")


def pilot(trace: Trace, x: Array, y: Array, offsets: Array) -> float:
    _, mu = solve(trace, x, y, offsets, 0.001, phase="pilot")
    trace.details["stage"] = "Pearson moments"
    q, _ = np.linalg.qr(x, mode="reduced")
    weights = np.maximum(1 - (q * q).sum(axis=1), 0.001)
    raw = trace.number("moment", np.sum((y - mu) ** 2 - weights * mu) / np.sum(weights * mu**2))
    return trace.number("bounded", np.clip(raw, 1e-4, 10.0))


def wald(
    trace: Trace, x: Array, y: Array, c: Array, offsets: Array, prior: float
) -> tuple[float, float, float]:
    df = len(y) - len(c)
    trace.number("median_prior", prior)
    alpha = trace.number(
        "dispersion", (df * float(trace.details["bounded"]) + 10 * prior) / (df + 10)
    )
    if not 1e-4 <= alpha <= 10:
        raise NumericalFailure("invalid moment shrinkage")
    beta, mu = solve(trace, x, y, offsets, alpha, phase="final")
    trace.details["stage"] = "Wald F"
    information = (x.T * (mu / (1 + alpha * mu))) @ x
    variance = c @ np.linalg.solve(information, c)
    effect = c @ beta
    statistic = trace.number("statistic", float(effect**2 / variance))
    trace.details["residual_df"] = df
    return float(effect), float(np.sqrt(variance)), float(f.sf(statistic, 1, df))
