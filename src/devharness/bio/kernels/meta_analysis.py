"""Inverse-variance random-effects meta-analysis with modified HKSJ and full-family BH."""

from __future__ import annotations

import math
from collections.abc import Sequence
from typing import Any, Literal

import numpy as np
from scipy.optimize import minimize_scalar
from scipy.stats import chi2, norm, t

from devharness.bio.multiplicity import adjust_probabilities


def _reml_tau2(y: np.ndarray, v: np.ndarray) -> float:
    spread = float(np.ptp(y))
    if spread == 0.0:
        return 0.0
    scale = max(float(np.max(v)), spread**2)
    yy = (y - y[0]) / math.sqrt(scale)
    vv = v / scale

    def loss(tau: float) -> float:
        variance = vv + tau
        w = 1.0 / variance
        residual = yy - np.average(yy, weights=w)
        return float(np.sum(np.log(variance)) + np.log(w.sum()) + w @ residual**2)

    upper = float(len(y)) * (spread / math.sqrt(scale)) ** 2
    fit = minimize_scalar(
        loss,
        bounds=(0.0, upper),
        method="bounded",
        options={"xatol": max(np.finfo(float).tiny, upper * 1e-12)},
    )
    if not fit.success:
        raise ValueError("REML optimization failed")
    return float(fit.x * scale) if fit.fun < loss(0.0) else 0.0


def pool_effects(
    effects: Sequence[float],
    ses: Sequence[float],
    *,
    method: Literal["REML", "DL"] = "REML",
) -> dict[str, Any]:
    """Pool effect estimates across k >= 2 studies using modified Röver-Knapp-Friede HKSJ."""
    if len(effects) != len(ses) or len(effects) < 2:
        raise ValueError("At least 2 studies with matching effects and standard errors required")
    y = np.asarray(effects, dtype=float)
    se = np.asarray(ses, dtype=float)
    if not np.all(np.isfinite(y)) or not np.all(np.isfinite(se)) or np.any(se <= 0.0):
        raise ValueError("Effects must be finite and standard errors strictly positive")

    k = len(y)
    v = np.square(se)
    w = 1.0 / v
    fx = float(np.average(y, weights=w))
    q = float(w @ (y - fx) ** 2)
    warning: str | None = None
    if k == 2:
        used_method = "fixed_effect"
        tau = 0.0
        mu = fx
        sd = 1.0 / math.sqrt(float(w.sum()))
        dist: Any = norm
        warning = "Only two cohorts; fixed-effect sensitivity only."
        interval_method = "normal"
    else:
        used_method = method
        if method == "DL":
            c = float(2.0 * np.sum(w[1:] * np.cumsum(w[:-1])) / w.sum())
            tau = max(0.0, float((q - (k - 1)) / c))
        else:
            tau = _reml_tau2(y, v)
        wr = 1.0 / (v + tau)
        mu = float(np.average(y, weights=wr))
        raw_scale = float(wr @ (y - mu) ** 2) / (k - 1)
        # Röver-Knapp-Friede (2015) modified HKSJ prevents anti-conservative small-k CIs.
        if raw_scale < 1.0:
            scale = 1.0
            warning = "Modified HKSJ floor applied (scale < 1.0) to prevent small-k narrowing."
        else:
            scale = raw_scale
        sd = math.sqrt(scale / float(wr.sum()))
        dist = t(df=k - 1)
        interval_method = "modified_HKSJ"

    radius = float(dist.ppf(0.975)) * sd
    p = float(2.0 * dist.sf(abs(mu) / sd))
    return {
        "method": used_method,
        "k": k,
        "pooled_effect": mu,
        "se": sd,
        "ci_low": mu - radius,
        "ci_high": mu + radius,
        "p_value": p,
        "tau2": tau,
        "Q": q,
        "Q_p_value": float(chi2.sf(q, k - 1)),
        "I2_percent": float(100.0 * max(0.0, 1.0 - (k - 1) / q)) if q else 0.0,
        "direction_concordance": float(np.mean(np.sign(y) == np.sign(mu))),
        "interval_method": interval_method,
        "warning": warning,
    }


def meta_analyze_genes(
    study_tables: Sequence[dict[str, tuple[float, float]]],
    *,
    gene_universe: Sequence[str],
    method: Literal["REML", "DL"] = "REML",
) -> list[dict[str, Any]]:
    """Run gene-level meta-analysis, keeping failed genes in BH denominator m (p=1 padding)."""
    rows: list[dict[str, Any]] = []
    raw_p: list[float | None] = []
    for gene in gene_universe:
        effs: list[float] = []
        ses: list[float] = []
        for tab in study_tables:
            if gene in tab:
                e_val, s_val = tab[gene]
                if math.isfinite(e_val) and math.isfinite(s_val) and s_val > 0:
                    effs.append(float(e_val))
                    ses.append(float(s_val))
        if len(effs) < 2:
            rows.append(
                {
                    "feature_id": gene,
                    "status": "failed",
                    "k": len(effs),
                    "pooled_effect": None,
                    "se": None,
                    "ci_low": None,
                    "ci_high": None,
                    "p_value": None,
                    "q_value": None,
                }
            )
            raw_p.append(None)
        else:
            res = pool_effects(effs, ses, method=method)
            rows.append(
                {
                    "feature_id": gene,
                    "status": "estimated",
                    "k": res["k"],
                    "pooled_effect": res["pooled_effect"],
                    "se": res["se"],
                    "ci_low": res["ci_low"],
                    "ci_high": res["ci_high"],
                    "p_value": res["p_value"],
                    "q_value": None,
                    "tau2": res["tau2"],
                    "I2_percent": res["I2_percent"],
                    "interval_method": res["interval_method"],
                }
            )
            raw_p.append(float(res["p_value"]))
    # Adjust over the full tested gene universe (including failed rows padded to p=1.0).
    q_vals = adjust_probabilities(raw_p, method="BH")
    for row, q in zip(rows, q_vals, strict=True):
        row["q_value"] = q
    return rows
