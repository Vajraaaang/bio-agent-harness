"""4-class measurement taxonomy, COUNT-1 ancestry forensics, and H5AD layer auto-discovery."""

from __future__ import annotations

from dataclasses import dataclass
from math import exp, factorial, fsum, sqrt
from pathlib import Path
from typing import Any, Literal

import h5py
import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import zarr
from scipy.stats import chi2

from devharness.bio.measurement_v3.blocks import shared
from devharness.bio.measurement_v3.logical import (
    RAW,
    SCALES,
    TRANSFORM_FLAGS,
    TRANSFORMS,
    UNS_MARKERS,
    label,
    parquet_schemas,
    scale_conflict,
)
from devharness.bio.storage import ChunkedExpressionStore, list_h5ad_layers
from devharness.custody.trust import TrustedSigner, verify_detached
from devharness.custody.v3.codec import parse, require

MeasurementClass = Literal[
    "raw_integer_counts",
    "length_scaled_expected_counts",
    "ambient_adjusted_counts",
    "continuous_normalized",
]

_DECLARED_TRANSFORM = "declared_transformed_metadata"
SUSPECTED_TRANSFORM = "suspected_transformed_integer_counts"
_MAX_LEVEL = 20
_MAX_LIBRARIES = 128
_BLOCK_ENTRIES = 65_536
_MAX_VMR_FEATURES = 2000
_MAX_VMR_ROWS = 4096


def declares_count_transform(representation: Any, transformation: Any) -> bool:
    """Return True if attached metadata declares normalization, transformation, or imputation."""
    return any(label(value) in TRANSFORMS for value in (representation, transformation))


def _ztp_min_vmr(nz_mean: float) -> float:
    """Exact theoretical minimum Var(X|X>=1)/E[X|X>=1] for a zero-truncated Poisson(mu)."""
    if nz_mean <= 1.0001:
        return 0.0
    mu = nz_mean
    for _ in range(12):
        e = exp(-min(mu, 50.0))
        denom = max(1.0 - e, 1e-12)
        f_val = mu / denom - nz_mean
        df_val = (denom - mu * e) / (denom * denom)
        step = f_val / max(df_val, 1e-12)
        mu = max(1e-6, mu - step)
        if abs(step) < 1e-9:
            break
    return max(0.0, 1.0 + mu - nz_mean)


def _is_underdispersed_counts(
    n_eligible: int,
    n_vmr_lt50: int,
    n_disp_lt50: int,
    n_disp_lt75: int,
    n_samples: int,
) -> bool:
    """Chi-square-calibrated within-feature underdispersion test (0-FP on Poisson/NB)."""
    if n_eligible < 32 or n_samples < 4:
        return False
    df = float(n_samples - 1)
    p50 = float(chi2.cdf(0.50 * df, df))
    se50 = sqrt(max(p50 * (1.0 - p50), 1e-6) / float(n_eligible))
    req50 = max(0.50 if n_samples >= 10 else 0.70, p50 + 6.0 * se50)
    if (n_vmr_lt50 / n_eligible) >= req50 or (n_disp_lt50 / n_eligible) >= req50:
        return True
    if n_samples >= 10:
        p75 = float(chi2.cdf(0.75 * df, df))
        se75 = sqrt(max(p75 * (1.0 - p75), 1e-6) / float(n_eligible))
        req75 = p75 + max(0.18, 6.0 * se75)
        if (n_disp_lt75 / n_eligible) >= req75:
            return True
    return False


def _refine_lattice_candidate(
    uniq: np.ndarray,
    diffs: np.ndarray,
    shifted: np.ndarray,
    base: float,
) -> float | None:
    if base < 3.0:
        return None
    small_u = diffs[diffs <= 5.5 * base]
    if small_u.size < 15:
        return None
    s_grid = np.linspace(max(3.0, base - 0.6), base + 0.6, 81)
    m_mat = np.rint(small_u[None, :] / s_grid[:, None])
    errs = np.mean(np.abs(small_u[None, :] - s_grid[:, None] * m_mat), axis=1)
    best_i = int(np.argmin(errs))
    if float(errs[best_i]) > 0.65:
        return None
    s_cur = float(s_grid[best_i])
    for mult_cap in (5.5, 12.0, 25.0):
        sub_d = diffs[diffs <= mult_cap * s_cur]
        if sub_d.size >= 10:
            k_d = np.rint(sub_d / s_cur)
            valid = k_d >= 1
            if np.count_nonzero(valid) >= 10:
                s_cur = float(np.dot(k_d[valid], sub_d[valid]) / np.dot(k_d[valid], k_d[valid]))
    idx = 4
    while idx < shifted.size:
        idx = min(shifted.size, idx * 2)
        sub_s = shifted[1:idx]
        k_sub = np.rint(sub_s / s_cur)
        if np.any(k_sub < 1):
            break
        s_cur = float(np.dot(k_sub, sub_s) / np.dot(k_sub, k_sub))
    if s_cur < 3.0:
        return None
    k_all = np.rint(uniq / s_cur)
    if np.any(k_all < 1):
        return None
    s_final = float(np.dot(k_all, uniq) / np.dot(k_all, k_all))
    if s_final < 3.0:
        return None
    resid = np.abs(uniq - s_final * np.rint(uniq / s_final))
    if float(np.mean(resid <= 0.55)) >= 0.98 and float(np.max(resid)) <= 0.65:
        return s_final
    return None


def _fit_lattice_step(uniq: np.ndarray) -> float | None:
    """Detect y_i = round(s * k_i) multiplicative lattice scaling with real step s >= 3.0."""
    g = int(np.gcd.reduce(uniq.astype(np.int64)))
    if g >= 3:
        return float(g)
    diffs = np.diff(uniq)
    if diffs.size < 15:
        return None
    k_small = max(5, diffs.size // 4)
    small = np.sort(diffs)[:k_small]
    s_med = float(np.median(small))
    if s_med < 3.0:
        return None
    lo_d = float(np.percentile(small, 10))
    shifted = uniq - uniq[0]
    for base in (lo_d, s_med, s_med / 2.0):
        step = _refine_lattice_candidate(uniq, diffs, shifted, base)
        if step is not None:
            return step
    return None


def _has_scaled_integer_lattice(samples: list[np.ndarray]) -> bool:
    tested = 0
    hits = 0
    for vec in samples:
        nz = vec[vec > 0]
        if nz.size < 40:
            continue
        uniq = np.unique(nz)
        if uniq.size < 30:
            continue
        tested += 1
        if _fit_lattice_step(uniq) is not None:
            hits += 1
    return tested >= 4 and (hits / tested) >= 0.75


def _depths_are_constant_sum(depths: np.ndarray, *, min_median: float = 100.0) -> bool:
    """Detect constant-sum normalized library depths (e.g. CPM/TPM/CP10K) at float or int scale."""
    if depths.size < 4:
        return False
    pos = depths[depths > 0.0]
    if pos.size < 4:
        return False
    median = float(np.median(pos))
    if median < min_median:
        return False
    if median < 1_000.0 and pos.size < 8:
        return False
    mean = float(pos.mean())
    if mean <= 0.0:
        return False
    return float(pos.std()) < min(0.002 * mean, 0.25 * sqrt(mean))


class CountDistribution:
    """Streaming empirical forensics for COUNT-1 integrity across dense and sparse matrices."""

    def __init__(
        self,
        *,
        total_values: int | None = None,
        major_width: int,
        libraries_in_rows: bool = True,
    ) -> None:
        self.total_values = total_values
        self.major_width = major_width
        self.libraries_in_rows = libraries_in_rows
        if major_width < 1 or (
            total_values is not None and (total_values < 0 or total_values % major_width != 0)
        ):
            raise ValueError("Invalid logical count matrix dimensions")
        library_count = (
            (_MAX_LIBRARIES if total_values is None else total_values // major_width)
            if libraries_in_rows
            else major_width
        )
        self._library_count = max(1, library_count)
        self._stride = max(1, (self._library_count + _MAX_LIBRARIES - 1) // _MAX_LIBRARIES)
        self._depths = np.zeros((self._library_count + self._stride - 1) // self._stride)
        self._bins = np.zeros(_MAX_LEVEL, dtype=np.int64)
        self._seen = 0
        self._nonzeros = 0
        self._unindexed = False
        self._max = 0
        self._min_nonzero: int | None = None
        self._vmr_eligible = 0
        self._vmr_underdispersed = 0
        self._vmr_disp_lt50 = 0
        self._vmr_disp_lt75 = 0
        self._vmr_n_samples = 0
        self._feat_n_obs = 0
        self._feat_n_pos = 0
        self._feat_total_l = 0.0
        self._feat_sum: np.ndarray | None = None
        self._feat_sq: np.ndarray | None = None
        self._feat_q: np.ndarray | None = None
        self._lattice_row_samples: list[np.ndarray] = []
        self._lattice_col_samples: list[np.ndarray] = []

    def _record_lattice_samples_sparse(self, rblock_f: Any, *, n_obs: int, n_vars: int) -> None:
        if n_vars >= 40 and len(self._lattice_row_samples) < 16:
            need = 16 - len(self._lattice_row_samples)
            step = max(1, int(rblock_f.shape[0]) // need)
            for row_i in range(0, int(rblock_f.shape[0]), step):
                if len(self._lattice_row_samples) >= 16:
                    break
                row_data = np.asarray(rblock_f.getrow(row_i).data, dtype=np.float64)
                if row_data.size >= 40:
                    if row_data.size > 1024:
                        row_data = row_data[:: max(1, row_data.size // 1024)]
                    self._lattice_row_samples.append(row_data)
        if n_obs >= 40 and n_vars >= 4 and not self._lattice_col_samples:
            csc = rblock_f.tocsc()
            c_step = max(1, n_vars // 16)
            for col_j in range(0, n_vars, c_step):
                if len(self._lattice_col_samples) >= 16:
                    break
                col_data = np.asarray(csc.getcol(col_j).data, dtype=np.float64)
                if col_data.size >= 40:
                    if col_data.size > 1024:
                        col_data = col_data[:: max(1, col_data.size // 1024)]
                    self._lattice_col_samples.append(col_data)

    def observe_matrix_block(self, block: Any, *, shape: tuple[int, int]) -> None:
        """Accumulate streaming within-gene VMR & Pearson dispersion across both orientations."""
        n_obs, n_vars = int(shape[0]), int(shape[1])
        if n_obs < 4 or n_vars < 4 or int(block.shape[0]) == 0:
            return
        row_step = max(1, n_obs // _MAX_VMR_ROWS)
        rblock = block if row_step == 1 else block[::row_step]
        if int(rblock.shape[0]) == 0:
            return
        # Cast to float64 before squaring so int8/uint8/int16 sparse blocks never overflow.
        rblock_f = rblock if rblock.dtype == np.float64 else rblock.astype(np.float64)
        self._record_lattice_samples_sparse(rblock_f, n_obs=n_obs, n_vars=n_vars)
        if n_obs >= 64:
            r_sum = np.asarray(rblock_f.sum(axis=1), dtype=float).reshape(-1)
            r_sq_block = rblock_f.power(2)
            r_sq = np.asarray(r_sq_block.sum(axis=1), dtype=float).reshape(-1)
            g_mean = r_sum / float(n_vars)
            g_var = np.maximum(0.0, (r_sq - float(n_vars) * g_mean * g_mean) / float(n_vars - 1))
            mask = g_mean >= 1.0
            self._vmr_n_samples = n_vars
            self._vmr_eligible += int(np.count_nonzero(mask))
            self._vmr_underdispersed += int(np.count_nonzero(mask & (g_var < 0.50 * g_mean)))
            # Library-adjusted Pearson dispersion across columns when features are rows.
            col_l = np.asarray(rblock_f.sum(axis=0), dtype=float).reshape(-1)
            pos_c = col_l > 0.0
            n_pos_c = int(np.count_nonzero(pos_c))
            tot_l = float(col_l.sum())
            if n_pos_c >= 4 and tot_l > 0.0 and np.any(mask):
                inv_col = np.where(pos_c, 1.0 / np.maximum(col_l, 1e-12), 0.0)
                q_row = np.asarray(r_sq_block @ inv_col, dtype=float).reshape(-1)
                s_m = r_sum[mask]
                p_m = s_m / tot_l
                chi2_m = np.maximum(0.0, (tot_l / np.maximum(s_m, 1e-12)) * q_row[mask] - s_m)
                disp_m = chi2_m / (float(n_pos_c - 1) * np.maximum(1.0 - p_m, 1e-6))
                self._vmr_disp_lt50 += int(np.count_nonzero(disp_m < 0.50))
                self._vmr_disp_lt75 += int(np.count_nonzero(disp_m < 0.75))
        if n_vars >= 64:
            col_step = (n_vars + _MAX_VMR_FEATURES - 1) // _MAX_VMR_FEATURES
            sub = rblock_f if col_step == 1 else rblock_f[:, ::col_step]
            n_sub = int(sub.shape[1])
            if self._feat_sum is None:
                self._feat_sum = np.zeros(n_sub, dtype=np.float64)
                self._feat_sq = np.zeros(n_sub, dtype=np.float64)
                self._feat_q = np.zeros(n_sub, dtype=np.float64)
            if n_sub == self._feat_sum.size:
                assert self._feat_sq is not None and self._feat_q is not None
                self._feat_sum += np.asarray(sub.sum(axis=0), dtype=float).reshape(-1)
                sub_sq = sub.power(2)
                self._feat_sq += np.asarray(sub_sq.sum(axis=0), dtype=float).reshape(-1)
                row_l = np.asarray(sub.sum(axis=1), dtype=float).reshape(-1)
                pos_r = row_l > 0.0
                if np.any(pos_r):
                    inv_l = np.where(pos_r, 1.0 / np.maximum(row_l, 1e-12), 0.0)
                    self._feat_q += np.asarray(inv_l @ sub_sq, dtype=float).reshape(-1)
                    self._feat_total_l += float(row_l[pos_r].sum())
                    self._feat_n_pos += int(np.count_nonzero(pos_r))
                self._feat_n_obs += int(sub.shape[0])

    def _record_lattice_samples_dense(
        self, rblock: np.ndarray, *, n_rows: int, n_cols: int
    ) -> None:
        if n_cols >= 40 and len(self._lattice_row_samples) < 16:
            need = 16 - len(self._lattice_row_samples)
            s_step = max(1, int(rblock.shape[0]) // need)
            for row_i in range(0, int(rblock.shape[0]), s_step):
                if len(self._lattice_row_samples) >= 16:
                    break
                nz = rblock[row_i][rblock[row_i] > 0.0]
                if nz.size >= 40:
                    self._lattice_row_samples.append(nz[:1024])
        if n_rows >= 40 and n_cols >= 4 and not self._lattice_col_samples:
            c_step = max(1, n_cols // 16)
            for col_j in range(0, n_cols, c_step):
                if len(self._lattice_col_samples) >= 16:
                    break
                nz = rblock[:, col_j][rblock[:, col_j] > 0.0]
                if nz.size >= 40:
                    self._lattice_col_samples.append(nz[:1024])

    def _observe_within_feature_vmr(self, block: Any) -> None:
        arr2d = np.asarray(block)
        if arr2d.ndim != 2 or arr2d.shape[0] < 1 or arr2d.shape[1] < 2:
            return
        n_rows, n_cols = int(arr2d.shape[0]), int(arr2d.shape[1])
        row_step = max(1, n_rows // _MAX_VMR_ROWS)
        rblock = (arr2d if row_step == 1 else arr2d[::row_step]).astype(np.float64, copy=False)
        self._record_lattice_samples_dense(rblock, n_rows=n_rows, n_cols=n_cols)
        if n_cols >= 4 and (not self.libraries_in_rows or n_rows >= 64):
            self._vmr_n_samples = n_cols
            g_mean = rblock.mean(axis=1, dtype=float)
            g_var = rblock.var(axis=1, ddof=1, dtype=float)
            mask = g_mean >= 1.0
            self._vmr_eligible += int(np.count_nonzero(mask))
            self._vmr_underdispersed += int(np.count_nonzero(mask & (g_var < 0.50 * g_mean)))
            col_l = rblock.sum(axis=0, dtype=float)
            pos_c = col_l > 0.0
            n_pos_c = int(np.count_nonzero(pos_c))
            tot_l = float(col_l.sum())
            if n_pos_c >= 4 and tot_l > 0.0 and np.any(mask):
                inv_col = np.where(pos_c, 1.0 / np.maximum(col_l, 1e-12), 0.0)
                r_sum = rblock[mask].sum(axis=1, dtype=float)
                q_row = (rblock[mask] ** 2) @ inv_col
                p_m = r_sum / tot_l
                chi2_m = np.maximum(0.0, (tot_l / np.maximum(r_sum, 1e-12)) * q_row - r_sum)
                disp_m = chi2_m / (float(n_pos_c - 1) * np.maximum(1.0 - p_m, 1e-6))
                self._vmr_disp_lt50 += int(np.count_nonzero(disp_m < 0.50))
                self._vmr_disp_lt75 += int(np.count_nonzero(disp_m < 0.75))
        if self.libraries_in_rows and n_cols >= 64:
            col_step = (n_cols + _MAX_VMR_FEATURES - 1) // _MAX_VMR_FEATURES
            sub = rblock if col_step == 1 else rblock[:, ::col_step]
            n_sub = int(sub.shape[1])
            if self._feat_sum is None:
                self._feat_sum = np.zeros(n_sub, dtype=np.float64)
                self._feat_sq = np.zeros(n_sub, dtype=np.float64)
                self._feat_q = np.zeros(n_sub, dtype=np.float64)
            if n_sub == self._feat_sum.size:
                assert self._feat_sq is not None and self._feat_q is not None
                self._feat_sum += sub.sum(axis=0)
                sub_sq = sub * sub
                self._feat_sq += sub_sq.sum(axis=0)
                row_l = sub.sum(axis=1)
                pos_r = row_l > 0.0
                if np.any(pos_r):
                    inv_l = np.where(pos_r, 1.0 / np.maximum(row_l, 1e-12), 0.0)
                    self._feat_q += inv_l @ sub_sq
                    self._feat_total_l += float(row_l[pos_r].sum())
                    self._feat_n_pos += int(np.count_nonzero(pos_r))
                self._feat_n_obs += int(sub.shape[0])

    def observe(self, block: Any, *, library_indices: Any = None) -> None:
        """Observe a contiguous or coordinate-indexed slice of nonnegative integer counts."""
        if library_indices is None:
            self._observe_within_feature_vmr(block)
        values = np.asarray(block).reshape(-1)
        coords = (
            self._coordinates(library_indices, values.size) if library_indices is not None else None
        )
        if library_indices is None and values.size:
            self._unindexed = True
        for start in range(0, values.size, _BLOCK_ENTRIES):
            part = values[start : start + _BLOCK_ENTRIES]
            idx = coords[start : start + part.size] if isinstance(coords, np.ndarray) else coords
            self._observe_slice(part, idx)
            self._seen += part.size

    def _coordinates(self, supplied: Any, size: int) -> int | np.ndarray:
        ids = np.asarray(supplied)
        if (
            self.total_values is None
            or ids.dtype.kind not in "iu"
            or (ids.size and (ids.min() < 0 or ids.max() >= self._library_count))
            or (ids.ndim and ids.size != size)
        ):
            raise ValueError("Invalid sparse library coordinates or logical size")
        return int(ids) if ids.ndim == 0 else ids.reshape(-1)

    def _observe_slice(self, values: np.ndarray, indices: int | np.ndarray | None) -> None:
        nonzeros = int(np.count_nonzero(values))
        self._nonzeros += nonzeros
        if nonzeros == 0:
            return
        positive = values if nonzeros == values.size else values[values != 0]
        minimum = int(positive.min())
        self._min_nonzero = (
            minimum if self._min_nonzero is None else min(self._min_nonzero, minimum)
        )
        maximum = int(positive.max())
        self._max = max(self._max, maximum)
        small = positive if maximum <= _MAX_LEVEL else positive[positive <= _MAX_LEVEL]
        self._bins += np.bincount(small.astype(np.intp, copy=False), minlength=_MAX_LEVEL + 1)[1:]
        if self._max < 2**53:
            self._add_depths(values, indices)

    def _add_depths(self, values: np.ndarray, indices: int | np.ndarray | None) -> None:
        width, stride = self.major_width, self._stride
        if self.libraries_in_rows and indices is None:
            first = self._seen // width // stride
            end = self._seen + values.size
            last = min((end - 1) // width // stride + 1, self._depths.size)
            for sample in range(first, last):
                start = sample * stride * width - self._seen
                self._depths[sample] += values[max(0, start) : start + width].sum(dtype=float)
            return
        if indices is None and self._seen % width == 0 and values.size % width == 0:
            self._depths += values.reshape(-1, width)[:, ::stride].sum(axis=0, dtype=float)
            return
        if indices is None:
            indices = (np.arange(values.size) + self._seen) % width
        if isinstance(indices, (int, np.integer)):
            library = int(indices)
            if library % stride == 0 and library // stride < self._depths.size:
                self._depths[library // stride] += values.sum(dtype=float)
            return
        arr = np.asarray(indices)
        keep = (arr % stride) == 0
        slots = (arr[keep] // stride).astype(np.intp, copy=False)
        self._depths += np.bincount(
            slots, weights=values[keep].astype(float, copy=False), minlength=self._depths.size
        )

    def _library_depths(self, size: int) -> np.ndarray:
        if self._unindexed and self._seen != size:
            return self._depths[:0]
        if self.libraries_in_rows and self.total_values is None:
            return self._depths[: size // self.major_width]
        return self._depths

    def _normalized_depths(self, depths: np.ndarray) -> bool:
        """Detect constant-sum normalized matrices rounded to integers at any scale."""
        if not 5 <= self._max < 2**53:
            return False
        return _depths_are_constant_sum(depths, min_median=200.0)

    def _sparse_compressed_counts(self) -> bool:
        """Detect rounded log1p / log2(1+x) / log1p(CP10K) inside sparse scRNA matrices."""
        if self._nonzeros < 64:
            return False
        if self._max > 16:
            bins = self._bins[:16]
            n_in = int(bins.sum())
            if n_in * 10 < 9 * self._nonzeros:
                return False
        else:
            bins = self._bins[: self._max]
            n_in = self._nonzeros
        if n_in < 64:
            return False
        values = np.arange(1, bins.size + 1, dtype=float)
        nz_mean = float(values @ bins) / float(n_in)
        nz_var = max(0.0, float(values**2 @ bins) / float(n_in) - nz_mean**2)
        min_vmr = _ztp_min_vmr(nz_mean)
        if min_vmr <= 0.0:
            return False
        # Genuine zero-inflated Poisson(2..10) & NB(3,10) obey nz_var >= min_vmr * nz_mean
        # (even when P(X=2) > P(X=1)), whereas rounded log1p/log2/shifted transforms compress
        # nz_var far below the zero-truncated Poisson floor.
        if nz_mean >= 1.5 and nz_var < 0.55 * min_vmr * nz_mean:
            return True
        return bool(
            int(bins[0]) == 0 and 1.8 <= nz_mean <= 6.0 and nz_var < 0.72 * min_vmr * nz_mean
        )

    def _within_feature_underdispersed(self) -> bool:
        if _is_underdispersed_counts(
            self._vmr_eligible,
            self._vmr_underdispersed,
            self._vmr_disp_lt50,
            self._vmr_disp_lt75,
            self._vmr_n_samples,
        ):
            return True
        if (
            self._feat_n_obs >= 4
            and self._feat_sum is not None
            and self._feat_sq is not None
            and self._feat_q is not None
        ):
            n = float(self._feat_n_obs)
            g_mean = self._feat_sum / n
            g_var = np.maximum(0.0, (self._feat_sq - n * g_mean * g_mean) / (n - 1.0))
            mask = g_mean >= 1.0
            col_eligible = int(np.count_nonzero(mask))
            col_vmr_lt50 = int(np.count_nonzero(mask & (g_var < 0.50 * g_mean)))
            col_disp_lt50 = 0
            col_disp_lt75 = 0
            n_eff = self._feat_n_obs
            if self._feat_n_pos >= 4 and self._feat_total_l > 0.0 and col_eligible > 0:
                s_m = self._feat_sum[mask]
                p_m = s_m / self._feat_total_l
                chi2_m = np.maximum(
                    0.0,
                    (self._feat_total_l / np.maximum(s_m, 1e-12)) * self._feat_q[mask] - s_m,
                )
                disp_m = chi2_m / (float(self._feat_n_pos - 1) * np.maximum(1.0 - p_m, 1e-6))
                col_disp_lt50 = int(np.count_nonzero(disp_m < 0.50))
                col_disp_lt75 = int(np.count_nonzero(disp_m < 0.75))
                n_eff = self._feat_n_pos
            if _is_underdispersed_counts(
                col_eligible, col_vmr_lt50, col_disp_lt50, col_disp_lt75, n_eff
            ):
                return True
        return _has_scaled_integer_lattice(
            self._lattice_row_samples
        ) or _has_scaled_integer_lattice(self._lattice_col_samples)

    def _compressed_counts(self, size: int, depths: np.ndarray) -> bool:
        if self._within_feature_underdispersed():
            return True
        if self._nonzeros * 10 < 7 * size:
            return self._sparse_compressed_counts()
        if self._max > 16:
            if self._nonzeros < 64:
                return False
            small_lo = int(self._bins.sum())
            if small_lo * 50 < 49 * self._nonzeros:
                return False
            zeros = size - self._nonzeros
            n_in = zeros + small_lo
            vals_lo = np.arange(1, _MAX_LEVEL + 1, dtype=float)
            m_lo = float(vals_lo @ self._bins) / n_in
            v_lo = float(vals_lo**2 @ self._bins) / n_in - m_lo**2
            if m_lo > 0.0 and v_lo < 0.35 * m_lo:
                return True
            return bool(
                int(self._bins[0]) == 0
                and ((zeros >= 3 and zeros * 50 >= n_in) or (m_lo > 0.0 and v_lo < 0.65 * m_lo))
            )
        bins = self._bins[: self._max]
        levels = bins[bins > 0]
        values = np.arange(1, self._max + 1, dtype=float)
        mean = float(values @ bins) / size
        variance = float(values**2 @ bins) / size - mean**2
        zeros = size - self._nonzeros
        if (
            self._nonzeros >= 64
            and self._min_nonzero is not None
            and self._min_nonzero >= 2
            and ((zeros >= 3 and zeros * 50 >= size) or (mean > 0.0 and variance < 0.65 * mean))
        ):
            # Integers bounded in [2..16] with zero 1s indicate rounded log1p(CP10K)
            # when non-trivial zeros or sub-Poisson variance rule out dense Poisson(6..8).
            return True
        if self._nonzeros >= 64 and mean > 0.0 and variance < 0.35 * mean:
            return True
        if levels.size < 3:
            return False
        flat = (
            levels.size >= 4
            and levels.size == self._max
            and levels.min() >= 2
            and int(levels.max()) * 10 <= int(levels.min()) * 11
        )
        if flat and (
            levels.min() >= 16
            or (size <= 128 and depths.size >= 2 and depths.min() == depths.max())
        ):
            return True
        if self._nonzeros < 64 or (self._min_nonzero == 1 and levels.size > 12):
            return False
        if variance >= 0.82 * mean:
            return False
        expected_zeros = size * exp(-mean)
        expected = [expected_zeros * mean**k / factorial(k) for k in range(self._max + 1)]
        missing_tail = size - fsum(expected)
        if missing_tail < 4 or (
            missing_tail < 8 and zeros >= 0.8 * expected_zeros and variance >= 0.6 * mean
        ):
            return False
        discrepancy = missing_tail + fsum(
            (actual - target) ** 2 / target
            for actual, target in zip((zeros, *bins), expected, strict=True)
        )
        return bool(discrepancy >= self._max + 2 * sqrt(2 * self._max))

    @property
    def suspected_transform(self) -> bool:
        """Return True if empirical distribution indicates normalization or log-compression."""
        size = self._seen if self.total_values is None else self.total_values
        depths = self._library_depths(size)
        return self._normalized_depths(depths) or self._compressed_counts(size, depths)


def check_nonnegative_integers(values: np.ndarray) -> tuple[bool, bool, np.ndarray]:
    """Verify finite nonnegativity and exact integer equality (up to float53 safe range)."""
    arr = np.asarray(values)
    if arr.size == 0:
        return True, True, arr.astype(np.int64, copy=False)
    if not np.all(np.isfinite(arr)) or np.any(arr < 0):
        return False, False, np.empty(0, dtype=np.int64)
    if np.issubdtype(arr.dtype, np.integer):
        return True, True, arr.astype(np.int64, copy=False)
    if np.any(arr > float(2**53 - 1)):
        return True, False, np.empty(0, dtype=np.int64)
    floored = np.floor(arr)
    is_int = bool(np.array_equal(arr, floored))
    return (
        True,
        is_int,
        floored.astype(np.int64, copy=False) if is_int else np.empty(0, dtype=np.int64),
    )


@dataclass(frozen=True)
class ExpressionInspection:
    """Verified measurement inspection summary for an expression artifact."""

    path: str
    sha256: str
    format: str
    selected_layer: str
    available_layers: tuple[str, ...]
    n_obs: int
    n_vars: int
    measurement_class: MeasurementClass
    count_1_verified: bool
    suspected_transform: bool
    requires_effective_lengths: bool
    requires_ambient_concordance: bool
    reasons: tuple[str, ...]


def _uns_conflict(uns: Any, compatible: set[str]) -> bool:
    """Legacy AnnData may store the representation as a scalar in uns."""
    for key in uns.keys():
        name = label(key)
        if name not in UNS_MARKERS:
            continue
        if name not in SCALES and name not in TRANSFORM_FLAGS:
            return True
        if isinstance(uns, h5py.Group) and not isinstance(
            uns.get(key, getlink=True), h5py.HardLink
        ):
            return True
        item = uns[key]
        if not isinstance(item, (h5py.Dataset, zarr.Array)) or item.ndim != 0:
            return True
        if isinstance(item, h5py.Dataset) and (item.is_virtual or item.external or shared(item)):
            return True
        value = item[()]
        if isinstance(value, np.ndarray) and value.ndim == 0:
            value = value.item()
        if scale_conflict({key: value}, compatible) or scale_conflict(item.attrs, compatible):
            return True
    return False


def _matrix_conflict(root: Any, layer: str, compatible: set[str], *, hdf: bool) -> str | None:
    """Inspect every selected scope independently, including sparse components."""
    container = root if layer == "X" else root["layers"]
    matrix = container[layer]
    scopes = [root, matrix]
    if container is not root:
        scopes.append(container)
    elif "uns" in root:
        uns = root["uns"]
        if _uns_conflict(uns, compatible):
            return _DECLARED_TRANSFORM
        scopes.append(uns)
    if isinstance(matrix, (h5py.Group, zarr.Group)):
        scopes.extend(matrix[key] for key in ("data", "indices", "indptr"))
    if hdf and any(shared(item) for item in scopes):
        return "ambiguous_hdf_layer"
    if any(scale_conflict(item.attrs, compatible) for item in scopes):
        return _DECLARED_TRANSFORM
    return None


def _table_conflict(attrs: Any, columns: list[str], compatible: set[str]) -> bool:
    """Legacy tables have feature identifiers in column zero."""
    if scale_conflict(attrs, compatible):
        return True
    for key in attrs or ():
        if label(key) != "pandas":
            continue
        frame = parse(attrs[key])
        require(isinstance(frame, dict) and isinstance(frame.get("columns"), list))
        if scale_conflict(frame.get("attributes"), compatible):
            return True
        for column in frame["columns"]:
            require(isinstance(column, dict))
            if column.get("field_name") in columns and (
                scale_conflict(column, compatible)
                or scale_conflict(column.get("metadata"), compatible)
            ):
                return True
    return False


def _parquet_conflict(path: Path, compatible: set[str]) -> bool:
    with pq.ParquetFile(
        path, thrift_string_size_limit=2**20, thrift_container_size_limit=65536
    ) as pf:
        names = pf.schema_arrow.names[1:]
        require(pf.metadata.num_columns == len(names) + 1)
        if _table_conflict(pf.metadata.metadata, names, compatible):
            return True
        for schema in parquet_schemas(pf):
            if _table_conflict(schema.metadata, names, compatible):
                return True
            for index in range(1, len(schema)):
                if _table_conflict(schema.field(index).metadata, names, compatible):
                    return True
        for i in range(pf.num_row_groups):
            group = pf.metadata.row_group(i)
            for j in range(1, group.num_columns):
                if _table_conflict(group.column(j).metadata, names, compatible):
                    return True
    return False


def _declared_conflict(
    store: ChunkedExpressionStore, declared: MeasurementClass | None = None
) -> str | None:
    compatible: set[str] = {declared} if declared == "length_scaled_expected_counts" else RAW
    layer = store.layer or "X"
    if store.format in ("h5ad", "zarr"):
        require(layer not in (".", "..") and "/" not in layer and "\x00" not in layer)
    if store.format == "h5ad":
        with h5py.File(store.path, "r") as root:
            return _matrix_conflict(root, layer, compatible, hdf=True)
    if store.format == "zarr":
        # The default consolidated view can mask a direct declaration and vice versa.
        for mode in (None, False):
            group = zarr.open_group(str(store.path), mode="r", use_consolidated=mode)
            if reason := _matrix_conflict(group, layer, compatible, hdf=False):
                return reason
    if store.format == "parquet" and _parquet_conflict(store.path, compatible):
        return _DECLARED_TRANSFORM
    return None


def resolve_h5ad_layer(path: Path, requested_layer: str | None) -> str:
    """Resolve explicit H5AD layer, or auto-discover layers/counts when X is transformed."""
    if requested_layer is not None:
        return requested_layer
    layers = list_h5ad_layers(path)
    for candidate in ("counts", "raw_counts"):
        if candidate in layers:
            store_x = ChunkedExpressionStore(path, layer="X")
            if _declared_conflict(store_x):
                return candidate
            all_nonneg, all_int, suspected_x, _ = _scan_expression_store(store_x)
            if not all_nonneg or not all_int or suspected_x:
                return candidate
    return "X"


def _scan_expression_store(store: ChunkedExpressionStore) -> tuple[bool, bool, bool, bool]:
    total_entries = store.n_obs * store.n_vars
    dist = CountDistribution(
        total_values=total_entries, major_width=store.n_vars, libraries_in_rows=True
    )
    all_nonneg = True
    all_int = True
    row_depths = np.zeros(store.n_obs, dtype=np.float64)
    track_col_depths = store.format in ("h5ad", "zarr") and store.n_obs > store.n_vars >= 4
    col_depths = np.zeros(store.n_vars, dtype=np.float64) if track_col_depths else None
    row_offset = 0
    for block in store.iter_csr_blocks():
        nonneg, is_int, int_vals = check_nonnegative_integers(block.data)
        if not nonneg:
            return False, False, False, False
        n_rows = int(block.shape[0])
        row_depths[row_offset : row_offset + n_rows] = np.asarray(
            block.sum(axis=1), dtype=np.float64
        ).reshape(-1)
        if col_depths is not None:
            col_depths += np.asarray(block.sum(axis=0), dtype=np.float64).reshape(-1)
        if not is_int:
            all_int = False
        if is_int:
            dist.observe_matrix_block(block, shape=(store.n_obs, store.n_vars))
        if is_int and int_vals.size > 0:
            coo = block.tocoo()
            dist.observe(int_vals, library_indices=coo.row.astype(np.int64) + row_offset)
        row_offset += n_rows
    const_sum_depths = _depths_are_constant_sum(row_depths, min_median=200.0) or (
        col_depths is not None and _depths_are_constant_sum(col_depths, min_median=200.0)
    )
    return all_nonneg, all_int, (all_int and dist.suspected_transform), const_sum_depths


def _validate_effective_lengths_matrix(path: Path, *, n_obs: int, n_vars: int) -> None:
    low = path.name.lower()
    if low.endswith((".parquet", ".pq")):
        df = pd.read_parquet(path)
    elif low.endswith(".tsv"):
        df = pd.read_csv(path, sep="\t")
    else:
        df = pd.read_csv(path)
    num = df.select_dtypes(include=["number"]).to_numpy(dtype=float)
    if num.size == 0 or not np.all(np.isfinite(num)) or np.any(num <= 0.0):
        raise ValueError("effective_lengths must be a strictly positive finite numeric matrix")
    valid_shapes = {(n_obs, n_vars), (n_vars, n_obs)}
    if num.shape not in valid_shapes and (num.ndim == 2 and num.shape[1] - 1 == n_vars):
        raise ValueError(
            f"effective_lengths shape {num.shape} incompatible with expression ({n_obs}, {n_vars})"
        )
    if num.shape not in valid_shapes:
        raise ValueError(
            f"effective_lengths shape {num.shape} incompatible with expression ({n_obs}, {n_vars})"
        )


def _verify_suspected_override(
    *,
    digest: str,
    selected_layer: str,
    operator_override_payload: dict[str, Any] | None,
    operator_override_signature: str | None,
    trusted_signers: dict[str, TrustedSigner] | None,
) -> bool:
    if (
        trusted_signers is None
        or operator_override_payload is None
        or operator_override_signature is None
    ):
        return False
    key_id = operator_override_payload.get("key_id")
    if not isinstance(key_id, str) or key_id not in trusted_signers:
        return False
    signer = trusted_signers[key_id]
    if signer.role not in {"operator", "reviewer", "author"}:
        return False
    if (
        operator_override_payload.get("artifact_sha256") != digest
        or operator_override_payload.get("layer") != selected_layer
    ):
        return False
    verify_detached(operator_override_payload, operator_override_signature, signer.public_key_pem)
    return True


def inspect_expression_artifact(
    path: Path,
    *,
    layer: str | None = None,
    declared_class: MeasurementClass | None = None,
    effective_lengths_path: Path | None = None,
    operator_override_payload: dict[str, Any] | None = None,
    operator_override_signature: str | None = None,
    trusted_signers: dict[str, TrustedSigner] | None = None,
) -> ExpressionInspection:
    """Inspect expression matrix with 4-class measurement taxonomy and COUNT-1 forensics."""
    p = Path(path)
    selected_layer = (
        resolve_h5ad_layer(p, layer) if p.name.lower().endswith(".h5ad") else (layer or "X")
    )
    store = ChunkedExpressionStore(p, layer=selected_layer)
    all_nonneg, all_int, suspected, const_sum_depths = _scan_expression_store(store)

    reasons: list[str] = []
    conflict = _declared_conflict(store, declared_class)
    if not all_nonneg:
        reasons.append("negative_or_nonfinite_values")
    if not all_int:
        reasons.append("fractional_values")
    if conflict:
        reasons.append(conflict)
    if suspected:
        reasons.append(SUSPECTED_TRANSFORM)

    if declared_class == "length_scaled_expected_counts":
        if not all_nonneg:
            raise ValueError("length_scaled_expected_counts must be nonnegative and finite")
        if conflict:
            raise ValueError(f"length_scaled_expected_counts incompatible with {conflict}")
        if effective_lengths_path is None or not Path(effective_lengths_path).exists():
            raise ValueError("length_scaled_expected_counts requires an effective_lengths matrix")
        _validate_effective_lengths_matrix(
            Path(effective_lengths_path), n_obs=store.n_obs, n_vars=store.n_vars
        )
        digest = store.content_sha256()
        tx_override_ok = (
            _verify_suspected_override(
                digest=digest,
                selected_layer=selected_layer,
                operator_override_payload=operator_override_payload,
                operator_override_signature=operator_override_signature,
                trusted_signers=trusted_signers,
            )
            if suspected
            else True
        )
        if const_sum_depths or (suspected and not tx_override_ok):
            tx_reasons: list[str] = []
            if const_sum_depths:
                tx_reasons.append("constant_sum_normalized_depths")
            tx_reasons.append(SUSPECTED_TRANSFORM)
            return ExpressionInspection(
                path=str(p),
                sha256=digest,
                format=store.format,
                selected_layer=selected_layer,
                available_layers=tuple(store.available_layers()),
                n_obs=store.n_obs,
                n_vars=store.n_vars,
                measurement_class="continuous_normalized",
                count_1_verified=False,
                suspected_transform=True,
                requires_effective_lengths=False,
                requires_ambient_concordance=False,
                reasons=tuple(tx_reasons),
            )
        return ExpressionInspection(
            path=str(p),
            sha256=digest,
            format=store.format,
            selected_layer=selected_layer,
            available_layers=tuple(store.available_layers()),
            n_obs=store.n_obs,
            n_vars=store.n_vars,
            measurement_class="length_scaled_expected_counts",
            count_1_verified=True,
            suspected_transform=False,
            requires_effective_lengths=True,
            requires_ambient_concordance=False,
            reasons=("tximport_effective_lengths_bound",),
        )

    if declared_class == "ambient_adjusted_counts":
        if not all_nonneg:
            raise ValueError("ambient_adjusted_counts must be nonnegative and finite")
        return ExpressionInspection(
            path=str(p),
            sha256=store.content_sha256(),
            format=store.format,
            selected_layer=selected_layer,
            available_layers=tuple(store.available_layers()),
            n_obs=store.n_obs,
            n_vars=store.n_vars,
            measurement_class="ambient_adjusted_counts",
            count_1_verified=False,
            suspected_transform=suspected,
            requires_effective_lengths=False,
            requires_ambient_concordance=True,
            reasons=("ambient_adjusted_requires_fp_ambient_concordance",),
        )

    if declared_class == "continuous_normalized" or not all_nonneg or not all_int or conflict:
        return ExpressionInspection(
            path=str(p),
            sha256=store.content_sha256(),
            format=store.format,
            selected_layer=selected_layer,
            available_layers=tuple(store.available_layers()),
            n_obs=store.n_obs,
            n_vars=store.n_vars,
            measurement_class="continuous_normalized",
            count_1_verified=False,
            suspected_transform=suspected,
            requires_effective_lengths=False,
            requires_ambient_concordance=False,
            reasons=tuple(reasons) or ("continuous_normalized",),
        )

    digest = store.content_sha256()
    override_ok = (
        _verify_suspected_override(
            digest=digest,
            selected_layer=selected_layer,
            operator_override_payload=operator_override_payload,
            operator_override_signature=operator_override_signature,
            trusted_signers=trusted_signers,
        )
        if suspected
        else True
    )
    if suspected and not override_ok:
        return ExpressionInspection(
            path=str(p),
            sha256=digest,
            format=store.format,
            selected_layer=selected_layer,
            available_layers=tuple(store.available_layers()),
            n_obs=store.n_obs,
            n_vars=store.n_vars,
            measurement_class="continuous_normalized",
            count_1_verified=False,
            suspected_transform=True,
            requires_effective_lengths=False,
            requires_ambient_concordance=False,
            reasons=tuple(reasons),
        )

    return ExpressionInspection(
        path=str(p),
        sha256=digest,
        format=store.format,
        selected_layer=selected_layer,
        available_layers=tuple(store.available_layers()),
        n_obs=store.n_obs,
        n_vars=store.n_vars,
        measurement_class="raw_integer_counts",
        count_1_verified=True,
        suspected_transform=False,
        requires_effective_lengths=False,
        requires_ambient_concordance=False,
        reasons=("count_1_verified",),
    )
