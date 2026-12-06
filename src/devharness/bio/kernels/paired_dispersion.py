"""Vectorized Cox-Reid Schur MAP dispersion estimation for paired donor designs."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

import numpy as np
from scipy.optimize.elementwise import find_root
from scipy.special import digamma, gammaln

from devharness.bio.kernels.nb_irls import FixedEffectDesign


@dataclass(frozen=True)
class PairedDispersion:
    """Folded pair information matrices with shared empirical-Bayes trend pilot."""

    reducer: FixedEffectDesign
    pairs: np.ndarray
    contrast_products: np.ndarray
    inverse: np.ndarray
    linear_mean: bool
    root_solver: Callable[..., Any]

    @classmethod
    def from_design(cls, design: Any, pilot: dict[str, Any]) -> PairedDispersion | None:
        """Build PairedDispersion if design is a balanced two-observation-per-donor pairing."""
        if pilot.get("trend_type") not in {"parametric", "mean"}:
            return None
        reducer = FixedEffectDesign.from_design(design)
        if reducer is None or not np.all(np.bincount(reducer.unit_ids) == 2):
            return None
        pairs = np.argsort(reducer.unit_ids, kind="stable").reshape(-1, 2)
        differences = reducer.targets[pairs[:, 1]] - reducer.targets[pairs[:, 0]]
        products = (differences[:, :, None] * differences[:, None, :]).reshape(len(pairs), -1)
        inverse = np.linalg.pinv(reducer.matrix)
        linear = len(np.unique(reducer.matrix, axis=0)) == reducer.size
        return cls(reducer, pairs, products, inverse, linear, find_root)

    def _initial_statistics(
        self, counts: np.ndarray, factors: np.ndarray, lower: float, upper: float
    ) -> tuple[np.ndarray, np.ndarray]:
        normalized = counts / factors
        fitted = np.maximum(self.reducer.predict(normalized @ self.inverse.T), 1.0)
        rough = np.maximum(
            np.sum(((normalized - fitted) ** 2 - fitted) / fitted**2, axis=1)
            / max(1, fitted.shape[1] - self.reducer.size),
            0.0,
        )
        count_mean = normalized.mean(axis=1)
        moments = (normalized.var(axis=1, ddof=1) - np.mean(1.0 / factors) * count_mean) / (
            np.maximum(count_mean, 1e-12) ** 2
        )
        return count_mean, np.clip(np.minimum(rough, moments), lower, upper)

    def _means(
        self,
        counts: np.ndarray,
        factors: np.ndarray,
        rough_dispersion: np.ndarray,
        *,
        min_mu: float,
        beta_tol: float,
    ) -> tuple[np.ndarray, np.ndarray]:
        if self.linear_mean:
            return (
                np.maximum(
                    factors * self.reducer.predict((counts / factors) @ self.inverse.T), min_mu
                ),
                np.ones(len(counts), dtype=bool),
            )
        from pydeseq2.utils import nb_nll

        beta = np.log(counts / factors + 0.1) @ self.inverse.T
        means = factors * np.exp(self.reducer.predict(beta))
        active = np.arange(len(counts))
        converged = np.zeros(len(counts), dtype=bool)
        previous = np.full(len(counts), 1000.0)
        for _ in range(35):
            alpha = rough_dispersion[active, None]
            active_counts = counts[active]
            mu = np.maximum(means[active], min_mu)
            weights = mu / (1.0 + mu * alpha)
            response = np.log(mu / factors) + (active_counts - mu) / mu
            beta = self.reducer.solve(weights, response, ridge=1e-6)
            regular = (np.isfinite(beta) & (np.abs(beta) <= 30.0)).all(axis=1)
            new_means = factors * np.exp(self.reducer.predict(beta))
            mu = np.maximum(new_means, min_mu)
            deviance = -2.0 * np.atleast_1d(nb_nll(active_counts.T, mu.T, alpha[:, 0]))
            regular &= np.isfinite(deviance) & (np.isfinite(new_means) & (new_means > 0.0)).all(
                axis=1
            )
            finished = regular & (
                np.abs(deviance - previous[active]) <= beta_tol * (np.abs(deviance) + 0.1)
            )
            means[active] = new_means
            previous[active] = deviance
            converged[active[finished]] = True
            active = active[regular & ~finished]
            if active.size == 0:
                break
        return means, converged

    def _cr_gradient(
        self,
        log_alpha: np.ndarray,
        counts: np.ndarray,
        mu: np.ndarray,
        *,
        trend: np.ndarray | None = None,
        prior: float | None = None,
    ) -> np.ndarray:
        alpha = np.exp(log_alpha)[:, None]
        inv = 1.0 / alpha
        d_nb = (
            digamma(counts + inv) - digamma(inv) - np.log1p(alpha * mu) - (counts - mu) / (mu + inv)
        )
        grad_nb = -(inv * d_nb).sum(axis=1)
        w = mu / (1.0 + alpha * mu)
        dw = -(mu**2 * alpha) / ((1.0 + alpha * mu) ** 2)
        pair_sum_w = w[:, self.pairs[:, 0]] + w[:, self.pairs[:, 1]]
        pair_prod_w = w[:, self.pairs[:, 0]] * w[:, self.pairs[:, 1]]
        with np.errstate(divide="ignore", invalid="ignore"):
            ratio_w = pair_prod_w / pair_sum_w
            d_ratio = (
                dw[:, self.pairs[:, 0]] * (w[:, self.pairs[:, 1]] ** 2)
                + dw[:, self.pairs[:, 1]] * (w[:, self.pairs[:, 0]] ** 2)
            ) / (pair_sum_w**2)
            d_diag = np.sum(
                (dw[:, self.pairs[:, 0]] + dw[:, self.pairs[:, 1]]) / pair_sum_w, axis=1
            )
        n_t = len(self.reducer.target_indices)
        schur = (ratio_w @ self.contrast_products).reshape(len(log_alpha), n_t, n_t)
        d_schur = (d_ratio @ self.contrast_products).reshape(len(log_alpha), n_t, n_t)
        inv_schur = np.linalg.inv(schur)
        tr_schur = np.einsum("gij,gji->g", inv_schur, d_schur)
        grad_cr = -0.5 * (d_diag + tr_schur)
        grad = grad_nb + grad_cr
        if trend is not None and prior is not None:
            grad -= (log_alpha - np.log(trend)) / prior
        return np.asarray(grad, dtype=float)

    def _dispersion(
        self,
        counts: np.ndarray,
        mu: np.ndarray,
        lower: float,
        upper: float,
        initial: np.ndarray,
        *,
        trend: np.ndarray | None = None,
        prior: float | None = None,
    ) -> np.ndarray:
        lo_log = float(np.log(lower))
        hi_log = float(np.log(upper))

        def fn(x: np.ndarray) -> np.ndarray:
            return self._cr_gradient(x, counts, mu, trend=trend, prior=prior)

        g_lo = fn(np.full(len(counts), lo_log))
        g_hi = fn(np.full(len(counts), hi_log))
        # Negative gradient at lo_log or positive gradient at hi_log hits boundary.
        out = np.where(g_lo <= 0.0, lower, upper)
        interior = (g_lo > 0.0) & (g_hi < 0.0)
        if np.any(interior):
            idx = np.flatnonzero(interior)
            res = self.root_solver(
                lambda x: self._cr_gradient(
                    x,
                    counts[idx],
                    mu[idx],
                    trend=trend[idx] if trend is not None else None,
                    prior=prior,
                ),
                (np.full(idx.size, lo_log), np.full(idx.size, hi_log)),
            )
            out[idx] = np.clip(np.exp(res.x), lower, upper)
        _ = gammaln, initial
        return out

    def estimate(
        self,
        counts: np.ndarray,
        genes: list[str],
        factors: np.ndarray,
        pilot: dict[str, Any],
    ) -> dict[str, dict[str, Any]]:
        """Estimate genewise and MAP dispersions for a block of genes in paired designs."""
        lower = float(pilot["min_disp"])
        upper = float(pilot["max_disp"])
        with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
            count_mean, initial = self._initial_statistics(counts, factors, lower, upper)
            terms = dict(pilot["trend_coefficients"])
            trend = (
                terms["asymptDisp"] + terms["extraPois"] / np.maximum(count_mean, 1e-12)
                if pilot["trend_type"] == "parametric"
                else np.full(len(counts), terms["mean"])
            )
            mu, regular = self._means(
                counts,
                factors,
                initial,
                min_mu=float(pilot["min_mu"]),
                beta_tol=float(pilot["beta_tol"]),
            )
            regular &= np.isfinite(trend) & (trend > 0.0) & (mu > 0.0).all(axis=1)
            selected = np.flatnonzero(regular)
            if selected.size == 0:
                return {}
            c_sel, m_sel, t_sel = counts[selected], mu[selected], trend[selected]
            raw = self._dispersion(c_sel, m_sel, lower, upper, initial[selected])
            posterior = self._dispersion(
                c_sel,
                m_sel,
                lower,
                upper,
                t_sel,
                trend=t_sel,
                prior=float(pilot["prior_log_dispersion_variance"]),
            )
            outlier_dist = (
                np.log(raw)
                - np.log(t_sel)
                - 2.0 * np.sqrt(float(pilot["prior_squared_log_residuals"]))
            )
            valid = np.isfinite(raw) & np.isfinite(posterior) & (np.abs(outlier_dist) > 1e-4)
        out: dict[str, dict[str, Any]] = {}
        for i in np.flatnonzero(valid):
            outlier = bool(outlier_dist[i] > 0.0)
            out[genes[int(selected[i])]] = {
                "genewise_dispersion": float(raw[i]),
                "dispersion_alpha": float(raw[i] if outlier else posterior[i]),
                "trend_dispersion": float(t_sel[i]),
                "dispersion_outlier": outlier,
                "dispersion_converged": True,
            }
        return out
