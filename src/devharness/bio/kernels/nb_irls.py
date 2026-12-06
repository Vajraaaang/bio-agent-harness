"""Batched weighted negative-binomial IRLS with Schur-complement fixed-effect design."""

from __future__ import annotations

from functools import cached_property
from types import SimpleNamespace
from typing import Any

import numpy as np
from scipy.special import gammaln
from scipy.stats import chi2, f


def _solve_system(matrix: np.ndarray, rhs: np.ndarray) -> np.ndarray:
    """Solve independent linear systems without losing a batch to one singular gene."""
    if matrix.shape[-1] == 1:
        with np.errstate(divide="ignore", invalid="ignore"):
            return np.asarray(rhs / matrix[..., 0], dtype=float)
    try:
        return np.asarray(np.linalg.solve(matrix, rhs[..., None])[..., 0], dtype=float)
    except np.linalg.LinAlgError:
        result = np.full_like(rhs, np.nan, dtype=float)
        for index in range(len(rhs)):
            try:
                result[index] = np.linalg.solve(matrix[index], rhs[index])
            except np.linalg.LinAlgError:
                continue
        return result


def _invert_systems(systems: np.ndarray) -> np.ndarray:
    try:
        return np.asarray(np.linalg.inv(systems), dtype=float)
    except np.linalg.LinAlgError:
        covariance = np.full_like(systems, np.nan, dtype=float)
        for index, system in enumerate(systems):
            try:
                covariance[index] = np.linalg.inv(system)
            except np.linalg.LinAlgError:
                continue
        return covariance


def _deviance(counts: np.ndarray, mu: np.ndarray, alpha: np.ndarray) -> np.ndarray:
    with np.errstate(divide="ignore", invalid="ignore"):
        term1 = np.where(counts > 0, counts * np.log(np.maximum(counts, 1e-30) / mu), 0.0)
        inv_a = 1.0 / alpha
        term2 = (counts + inv_a) * np.log((counts + inv_a) / (mu + inv_a))
        return np.asarray(2.0 * np.sum(term1 - term2, axis=1), dtype=float)


class FixedEffectDesign:
    """Fit weighted systems using disjoint unit columns and a small Schur system."""

    def __init__(
        self,
        matrix: np.ndarray,
        indicators: np.ndarray,
        reference: int | None,
        unit_ids: np.ndarray,
    ) -> None:
        self.matrix = matrix
        self.size = int(matrix.shape[1])
        self.unit_ids = unit_ids
        self.indicators = indicators
        self.reference = reference
        self.target_indices = np.asarray(
            [i for i in range(self.size) if i != reference and i not in indicators],
            dtype=np.intp,
        )
        self.targets = matrix[:, self.target_indices]
        self.unit_count = int(np.max(unit_ids)) + 1
        order = np.argsort(unit_ids, kind="stable")
        self.order = None if np.array_equal(order, np.arange(len(order))) else order
        group_sizes = np.bincount(unit_ids)
        self.starts = np.r_[0, np.cumsum(group_sizes[:-1])]
        self.group_width = int(group_sizes[0]) if np.all(group_sizes == group_sizes[0]) else None
        self.sorted_targets = self._ordered(self.targets.T).T
        self.target_products = self.cross_terms(self.sorted_targets)

    @classmethod
    def from_design(cls, design: Any) -> FixedEffectDesign | None:
        matrix = np.asarray(design, dtype=float)
        columns = getattr(design, "columns", ())
        indices = np.asarray(
            [
                i
                for i, name in enumerate(columns)
                if str(name).startswith(("biological_unit_", "fixed_block_"))
            ],
            dtype=np.intp,
        )
        if matrix.ndim != 2 or not len(indices) or not np.isfinite(matrix).all():
            return None
        candidates = matrix[:, indices]
        if (
            not np.all((candidates == 0) | (candidates == 1))
            or np.any(candidates.sum(axis=0) == 0)
            or np.any(candidates.sum(axis=1) > 1)
        ):
            return None
        complement = candidates.sum(axis=1) == 0
        reference: int | None = None
        if np.any(complement):
            intercepts = np.flatnonzero(np.all(matrix == 1, axis=0))
            if len(intercepts) != 1:
                return None
            reference = int(intercepts[0])
        mapping = (candidates @ np.arange(1, len(indices) + 1)).astype(np.intp)
        unit_ids = mapping if reference is not None else mapping - 1
        if matrix.shape[1] - (len(indices) + int(reference is not None)) > 16:
            return None
        return cls(matrix, indices, reference, unit_ids)

    @staticmethod
    def cross_terms(targets: np.ndarray) -> np.ndarray:
        return np.asarray(
            (targets[:, :, None] * targets[:, None, :]).reshape(len(targets), -1),
            dtype=float,
        )

    def _ordered(self, values: np.ndarray) -> np.ndarray:
        return values if self.order is None else values[:, self.order, ...]

    def _group_sum(self, values: np.ndarray) -> np.ndarray:
        if self.group_width is not None:
            return np.asarray(
                values.reshape(
                    len(values),
                    self.unit_count,
                    self.group_width,
                    *values.shape[2:],
                ).sum(axis=2),
                dtype=float,
            )
        return np.asarray(np.add.reduceat(values, self.starts, axis=1), dtype=float)

    def _system(
        self, original_weights: np.ndarray, ridge: float
    ) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
        weights = self._ordered(original_weights)
        diagonal = self._group_sum(weights)
        cross = self._group_sum(weights[:, :, None] * self.sorted_targets)
        num_targets = len(self.target_indices)
        hessian = (weights @ self.target_products).reshape(len(weights), num_targets, num_targets)
        if ridge and self.reference is not None:
            regularized = np.zeros((len(weights), num_targets + 1, num_targets + 1))
            regularized[:, 0, 0] = diagonal[:, 0] + ridge * self.unit_count
            regularized[:, 0, 1:] = regularized[:, 1:, 0] = cross[:, 0]
            regularized[:, 1:, 1:] = hessian + ridge * np.eye(num_targets)
            ref_cross = np.full((*cross[:, 1:].shape[:2], 1), -ridge)
            cross = np.concatenate((ref_cross, cross[:, 1:]), axis=2)
            diagonal = diagonal[:, 1:] + ridge
            hessian = regularized
        elif ridge:
            diagonal = diagonal + ridge
            hessian = hessian + ridge * np.eye(num_targets)
        with np.errstate(divide="ignore", invalid="ignore"):
            ratios = cross / diagonal[:, :, None]
        schur = hessian - ratios.swapaxes(1, 2) @ cross
        return diagonal, ratios, schur

    def solve(self, weights: np.ndarray, response: np.ndarray, *, ridge: float = 0.0) -> np.ndarray:
        weighted = self._ordered(weights * response)
        unit_rhs = self._group_sum(weighted)
        target_rhs = weighted @ self.sorted_targets
        retained_reference = bool(ridge and self.reference is not None)
        if retained_reference:
            target_rhs = np.column_stack((unit_rhs[:, 0], target_rhs))
            unit_rhs = unit_rhs[:, 1:]
        diagonal, ratios, schur = self._system(weights, ridge)
        target_rhs -= (ratios.swapaxes(1, 2) @ unit_rhs[..., None])[..., 0]
        tail = _solve_system(schur, target_rhs)
        unit = unit_rhs / diagonal - (ratios @ tail[..., None])[..., 0]
        if retained_reference:
            unit = np.column_stack((tail[:, 0], unit))
            tail = tail[:, 1:]
        beta = np.empty((len(weights), self.size), dtype=float)
        beta[:, self.target_indices] = tail
        if self.reference is None:
            beta[:, self.indicators] = unit
        else:
            beta[:, self.reference] = unit[:, 0]
            beta[:, self.indicators] = unit[:, 1:] - unit[:, :1]
        return beta

    def predict(self, beta: np.ndarray) -> np.ndarray:
        if self.reference is None:
            unit = beta[:, self.indicators]
        else:
            reference = beta[:, self.reference]
            unit = np.column_stack((reference, beta[:, self.indicators] + reference[:, None]))
        return np.asarray(
            unit[:, self.unit_ids] + beta[:, self.target_indices] @ self.targets.T, dtype=float
        )

    def contrast_covariance(self, weights: np.ndarray, contrasts: np.ndarray) -> np.ndarray:
        diagonal, ratios, schur = self._system(weights, 0.0)
        unit = contrasts[:, self.indicators]
        if self.reference is not None:
            unit = np.column_stack((contrasts[:, self.reference] - unit.sum(axis=1), unit))
        schur_covariance = _invert_systems(schur)
        target = contrasts[:, self.target_indices]
        if not np.any(unit):
            return np.asarray(target @ schur_covariance @ target.T, dtype=float)
        reduced = target - unit @ ratios
        with np.errstate(divide="ignore", invalid="ignore"):
            unit_covariance = (unit / diagonal[:, None, :]) @ unit.T
        return np.asarray(
            unit_covariance + reduced @ schur_covariance @ reduced.swapaxes(1, 2), dtype=float
        )

    def empty_unit(self, counts: np.ndarray) -> np.ndarray:
        return np.asarray(np.any(self._group_sum(self._ordered(counts)) == 0, axis=1), dtype=bool)


class DenseDesign:
    """Small full-rank general design with bounded batched solves."""

    def __init__(self, matrix: np.ndarray) -> None:
        self.matrix = np.asarray(matrix, dtype=float)
        self.size = int(self.matrix.shape[1])
        self.products = FixedEffectDesign.cross_terms(self.matrix)

    def system(self, weights: np.ndarray) -> np.ndarray:
        return np.asarray((weights @ self.products).reshape(len(weights), self.size, self.size))

    def solve(self, weights: np.ndarray, response: np.ndarray, *, ridge: float = 0.0) -> np.ndarray:
        lhs = self.system(weights)
        if ridge:
            lhs = lhs + ridge * np.eye(self.size)
        rhs = (weights * response) @ self.matrix
        return _solve_system(lhs, rhs)

    def predict(self, beta: np.ndarray) -> np.ndarray:
        return np.asarray(beta @ self.matrix.T, dtype=float)

    def contrast_covariance(self, weights: np.ndarray, contrasts: np.ndarray) -> np.ndarray:
        inv = _invert_systems(self.system(weights))
        return np.asarray(contrasts @ inv @ contrasts.T, dtype=float)

    def empty_unit(self, counts: np.ndarray) -> np.ndarray:
        return np.zeros(len(counts), dtype=bool)


class NBIRLSBatch:
    """Batched NB IRLS result providing per-gene Wald/F tests."""

    def __init__(
        self,
        design: FixedEffectDesign | DenseDesign,
        counts: np.ndarray,
        alpha: np.ndarray,
        offset: np.ndarray,
        params: np.ndarray,
        weights: np.ndarray,
        converged: np.ndarray,
    ) -> None:
        self.design = design
        self.counts = counts
        self.alpha = alpha
        self.offset = offset
        self.params = params
        self.weights = weights
        self.converged = converged
        self.df_resid = int(counts.shape[1] - design.size)

    def __getitem__(self, index: int) -> NBIRLSGeneResult:
        return NBIRLSGeneResult(self, index)


class NBIRLSGeneResult:
    """Single-gene wrapper exposing covariance, log-likelihood, and Wald/F tests."""

    def __init__(self, batch: NBIRLSBatch, index: int) -> None:
        self.batch = batch
        self.index = index
        self.df_resid = batch.df_resid
        self.params = batch.params[index]

    @cached_property
    def covariance(self) -> np.ndarray:
        design = self.batch.design
        return np.asarray(
            design.contrast_covariance(
                self.batch.weights[self.index : self.index + 1],
                np.eye(design.size),
            )[0],
            dtype=float,
        )

    def cov_params(self) -> np.ndarray:
        return self.covariance

    @cached_property
    def llf(self) -> float:
        batch = self.batch
        gene = self.index
        off = batch.offset[gene] if batch.offset.ndim == 2 else batch.offset
        mu = np.exp(batch.design.predict(self.params[None, :])[0] + off)
        counts, alpha = batch.counts[gene], float(batch.alpha[gene])
        inverse = 1.0 / alpha
        return float(
            np.sum(
                counts * np.log(alpha * mu)
                - (counts + inverse) * np.log1p(alpha * mu)
                + gammaln(counts + inverse)
                - gammaln(inverse)
                - gammaln(counts + 1.0)
            )
        )

    def _contrast_test(self, contrast: Any, *, f_reference: bool) -> SimpleNamespace:
        matrix = np.atleast_2d(np.asarray(contrast, dtype=float))
        values = matrix @ self.params
        cov = matrix @ self.covariance @ matrix.T
        if not np.isfinite(cov).all() or not np.isfinite(values).all():
            return SimpleNamespace(
                statistic=float("nan"),
                df_num=0,
                df_denom=self.df_resid,
                pvalue=float("nan"),
            )
        df_num = int(np.linalg.matrix_rank(cov))
        if df_num == 0:
            return SimpleNamespace(
                statistic=0.0,
                df_num=0,
                df_denom=self.df_resid,
                pvalue=1.0,
            )
        score = float(values @ np.linalg.pinv(cov) @ values)
        if f_reference:
            stat = score / df_num
            return SimpleNamespace(
                statistic=stat,
                df_num=df_num,
                df_denom=self.df_resid,
                pvalue=float(f.sf(stat, df_num, self.df_resid)),
            )
        return SimpleNamespace(
            statistic=score, df_denom=df_num, pvalue=float(chi2.sf(score, df_num))
        )

    def wald_test(self, contrast: Any, *, scalar: bool = True) -> SimpleNamespace:
        _ = scalar
        return self._contrast_test(contrast, f_reference=False)

    def f_test(self, contrast: Any) -> SimpleNamespace:
        return self._contrast_test(contrast, f_reference=True)


def _irl_step(
    design: FixedEffectDesign | DenseDesign,
    counts: np.ndarray,
    mu: np.ndarray,
    predictor: np.ndarray,
    alpha: np.ndarray,
    offset: np.ndarray,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    weights = mu / (1.0 + alpha * mu)
    endog = predictor + (counts - mu) / mu - offset
    beta = design.solve(weights, endog)
    next_predictor = design.predict(beta) + offset
    valid = (
        np.isfinite(beta).all(axis=1)
        & np.isfinite(next_predictor).all(axis=1)
        & (np.abs(next_predictor).max(axis=1) < 36.0)
    )
    next_mu = np.exp(np.where(valid[:, None], next_predictor, 0.0))
    deviance = _deviance(counts, next_mu, alpha)
    valid &= np.isfinite(deviance)
    return beta, weights, valid, next_predictor, next_mu, deviance


def fit_statsmodels_nb(
    design: FixedEffectDesign | DenseDesign,
    counts: np.ndarray,
    alpha: np.ndarray,
    offset: np.ndarray,
    *,
    maxiter: int = 200,
) -> NBIRLSBatch:
    """Fit batched NB/log-link IRLS supporting alpha >= 1e-8 and exact-fit convergence."""
    counts_arr = np.asarray(counts, dtype=float)
    alpha_arr = np.asarray(alpha, dtype=float)
    offset_arr = np.asarray(offset, dtype=float)
    start_mu = (counts_arr + counts_arr.mean(axis=1, keepdims=True)) / 2.0
    good = (
        np.isfinite(counts_arr).all(axis=1)
        & (counts_arr >= 0).all(axis=1)
        & (start_mu > 0).all(axis=1)
        & np.isfinite(alpha_arr)
        & (alpha_arr >= 1e-8)
        & ~design.empty_unit(counts_arr)
    )
    rows = np.flatnonzero(good)
    params = np.full((len(counts_arr), design.size), np.nan)
    covariance_weights = np.zeros_like(counts_arr)
    converged = np.zeros(len(counts_arr), dtype=bool)
    mu = start_mu[rows]
    predictor = np.log(mu)
    with np.errstate(divide="ignore", invalid="ignore", over="ignore"):
        deviance = _deviance(counts_arr[rows], mu, alpha_arr[rows, None])
        for _ in range(maxiter):
            if not rows.size:
                break
            row_off = offset_arr[rows] if offset_arr.ndim == 2 else offset_arr
            beta, weights, valid, predictor, mu, next_dev = _irl_step(
                design,
                counts_arr[rows],
                mu,
                predictor,
                alpha_arr[rows, None],
                row_off,
            )
            done = valid & (np.abs(next_dev - deviance) <= 1e-8)
            accepted = rows[done]
            params[accepted] = beta[done]
            covariance_weights[accepted] = weights[done]
            converged[accepted] = True
            keep = valid & ~done
            rows = rows[keep]
            mu = mu[keep]
            predictor = predictor[keep]
            deviance = next_dev[keep]
    return NBIRLSBatch(
        design, counts_arr, alpha_arr, offset_arr, params, covariance_weights, converged
    )
