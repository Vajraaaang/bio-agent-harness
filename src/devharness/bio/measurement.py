"""4-class measurement taxonomy, COUNT-1 ancestry forensics, and H5AD layer auto-discovery."""

from __future__ import annotations

from dataclasses import dataclass
from math import exp, factorial, fsum, sqrt
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pandas as pd

from devharness.bio.storage import ChunkedExpressionStore, list_h5ad_layers
from devharness.custody.trust import TrustedSigner, verify_detached

MeasurementClass = Literal[
    "raw_integer_counts",
    "length_scaled_expected_counts",
    "ambient_adjusted_counts",
    "continuous_normalized",
]

SUSPECTED_TRANSFORM = "suspected_transformed_integer_counts"
_MAX_LEVEL = 20
_MAX_LIBRARIES = 128
_BLOCK_ENTRIES = 65_536
_MAX_VMR_FEATURES = 2000
_MAX_VMR_ROWS = 4096

_TRANSFORM_MARKERS = frozenset(
    {
        "normalized_expression",
        "corrected_expression",
        "imputed_expression",
        "log",
        "ln",
        "log1p",
        "log2",
        "log2(1+x)",
        "log10",
        "log10(1+x)",
        "cpm",
        "tpm",
        "rpkm",
        "fpkm",
        "rlog",
        "vst",
        "sct",
        "sctransform",
        "zscore",
        "scaled",
    }
)


def declares_count_transform(representation: Any, transformation: Any) -> bool:
    """Return True if attached metadata declares normalization, transformation, or imputation."""
    return any(
        isinstance(label, str) and label.strip().casefold() in _TRANSFORM_MARKERS
        for label in (representation, transformation)
    )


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
        self._vmr_n_samples = 0
        self._feat_n_obs = 0
        self._feat_sum: np.ndarray | None = None
        self._feat_sq: np.ndarray | None = None
        self._feat_max: np.ndarray | None = None

    def observe_matrix_block(self, block: Any, *, shape: tuple[int, int]) -> None:
        """Accumulate streaming within-gene VMR statistics across both matrix orientations."""
        n_obs, n_vars = int(shape[0]), int(shape[1])
        if n_obs < 4 or n_vars < 4 or int(block.shape[0]) == 0:
            return
        row_step = max(1, n_obs // _MAX_VMR_ROWS)
        rblock = block if row_step == 1 else block[::row_step]
        if int(rblock.shape[0]) == 0:
            return
        # Cast to float64 before squaring so int8/uint8/int16 sparse blocks never overflow.
        rblock_f = rblock if rblock.dtype == np.float64 else rblock.astype(np.float64)
        if n_obs >= 64:
            self._vmr_n_samples = n_vars
            r_sum = np.asarray(rblock_f.sum(axis=1), dtype=float).reshape(-1)
            r_sq = np.asarray(rblock_f.power(2).sum(axis=1), dtype=float).reshape(-1)
            r_max = np.asarray(rblock_f.max(axis=1).toarray(), dtype=float).reshape(-1)
            g_mean = r_sum / float(n_vars)
            g_var = np.maximum(0.0, (r_sq - float(n_vars) * g_mean * g_mean) / float(n_vars - 1))
            mask = g_mean >= 1.0
            self._vmr_eligible += int(np.count_nonzero(mask))
            self._vmr_underdispersed += int(
                np.count_nonzero(mask & (r_max <= 24.0) & (g_var < 0.35 * g_mean))
            )
        if n_vars >= 64:
            col_step = (n_vars + _MAX_VMR_FEATURES - 1) // _MAX_VMR_FEATURES
            sub = rblock_f if col_step == 1 else rblock_f[:, ::col_step]
            n_sub = int(sub.shape[1])
            if self._feat_sum is None:
                self._feat_sum = np.zeros(n_sub, dtype=np.float64)
                self._feat_sq = np.zeros(n_sub, dtype=np.float64)
                self._feat_max = np.zeros(n_sub, dtype=np.float64)
            if n_sub == self._feat_sum.size:
                self._feat_sum += np.asarray(sub.sum(axis=0), dtype=float).reshape(-1)
                assert self._feat_sq is not None and self._feat_max is not None
                self._feat_sq += np.asarray(sub.power(2).sum(axis=0), dtype=float).reshape(-1)
                sub_max = np.asarray(sub.max(axis=0).toarray(), dtype=float).reshape(-1)
                self._feat_max = np.maximum(self._feat_max, sub_max)
                self._feat_n_obs += int(sub.shape[0])

    def _observe_within_feature_vmr(self, block: Any) -> None:
        arr2d = np.asarray(block)
        if arr2d.ndim != 2 or arr2d.shape[0] < 1 or arr2d.shape[1] < 2:
            return
        n_rows, n_cols = int(arr2d.shape[0]), int(arr2d.shape[1])
        row_step = max(1, n_rows // _MAX_VMR_ROWS)
        rblock = arr2d if row_step == 1 else arr2d[::row_step]
        if n_cols >= 4 and (not self.libraries_in_rows or n_rows >= 64):
            self._vmr_n_samples = n_cols
            g_mean = rblock.mean(axis=1, dtype=float)
            g_var = rblock.var(axis=1, ddof=1, dtype=float)
            r_max = np.asarray(rblock.max(axis=1), dtype=float).reshape(-1)
            mask = g_mean >= 1.0
            self._vmr_eligible += int(np.count_nonzero(mask))
            self._vmr_underdispersed += int(
                np.count_nonzero(mask & (r_max <= 24.0) & (g_var < 0.35 * g_mean))
            )
        if self.libraries_in_rows and n_cols >= 64:
            col_step = (n_cols + _MAX_VMR_FEATURES - 1) // _MAX_VMR_FEATURES
            sub = (rblock if col_step == 1 else rblock[:, ::col_step]).astype(float, copy=False)
            n_sub = int(sub.shape[1])
            if self._feat_sum is None:
                self._feat_sum = np.zeros(n_sub, dtype=np.float64)
                self._feat_sq = np.zeros(n_sub, dtype=np.float64)
                self._feat_max = np.zeros(n_sub, dtype=np.float64)
            if n_sub == self._feat_sum.size:
                self._feat_sum += sub.sum(axis=0)
                assert self._feat_sq is not None and self._feat_max is not None
                self._feat_sq += (sub * sub).sum(axis=0)
                self._feat_max = np.maximum(self._feat_max, sub.max(axis=0))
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
        if depths.size < 4 or not 100 <= self._max < 2**53:
            return False
        median = float(np.median(depths))
        if median < 1_000:
            return False
        mean = float(depths.mean())
        return float(depths.std()) < min(0.002 * mean, 0.25 * sqrt(mean))

    def _sparse_compressed_counts(self) -> bool:
        """Detect rounded log1p / log2(1+x) / log1p(CP10K) inside sparse scRNA matrices."""
        if self._nonzeros < 64:
            return False
        if self._max > 16:
            bins16 = self._bins[:16]
            small16 = int(bins16.sum())
            if small16 * 50 < 49 * self._nonzeros:
                return False
            if int(bins16[0]) == 0:
                return True
            vals16 = np.arange(1, 17, dtype=float)
            nz_mean_16 = float(vals16 @ bins16) / small16
            nz_var_16 = float(vals16**2 @ bins16) / small16 - nz_mean_16**2
            return (
                (int(bins16[1]) > int(bins16[0]) or int(bins16[2]) > int(bins16[0]))
                and nz_mean_16 >= 2.0
                and nz_var_16 < 0.65 * nz_mean_16
            )
        if self._min_nonzero is not None and self._min_nonzero >= 2:
            # Sparse integer matrix with max<=16 and zero occurrences of count=1 is log/scaled.
            return True
        bins = self._bins[: self._max]
        # In raw sparse NB/Poisson UMI counts with max<=16, count=1 dominates.
        # In rounded log2(1+x) or log1p(CP10K), count=2 or 3 absorbs wide intervals.
        if self._max >= 2 and int(bins[1]) > int(bins[0]):
            return True
        if self._max >= 3 and int(bins[2]) > int(bins[0]):
            return True
        values = np.arange(1, self._max + 1, dtype=float)
        nz_mean = float(values @ bins) / self._nonzeros
        nz_var = float(values**2 @ bins) / self._nonzeros - nz_mean**2
        return self._max <= 10 and nz_mean >= 2.0 and nz_var < 0.65 * nz_mean

    def _within_feature_underdispersed(self) -> bool:
        row_frac_req = 0.50 if self._vmr_n_samples >= 10 else 0.70
        if (
            self._vmr_eligible >= 32
            and (self._vmr_underdispersed / self._vmr_eligible) >= row_frac_req
        ):
            return True
        if (
            self._feat_n_obs >= 4
            and self._feat_sum is not None
            and self._feat_sq is not None
            and self._feat_max is not None
        ):
            n = float(self._feat_n_obs)
            g_mean = self._feat_sum / n
            g_var = np.maximum(0.0, (self._feat_sq - n * g_mean * g_mean) / (n - 1.0))
            mask = g_mean >= 1.0
            col_eligible = int(np.count_nonzero(mask))
            col_under = int(
                np.count_nonzero(mask & (self._feat_max <= 24.0) & (g_var < 0.35 * g_mean))
            )
            col_frac_req = 0.50 if self._feat_n_obs >= 10 else 0.70
            if col_eligible >= 32 and (col_under / col_eligible) >= col_frac_req:
                return True
        return False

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


def resolve_h5ad_layer(path: Path, requested_layer: str | None) -> str:
    """Resolve explicit H5AD layer, or auto-discover layers/counts when X is transformed."""
    if requested_layer is not None:
        return requested_layer
    layers = list_h5ad_layers(path)
    for candidate in ("counts", "raw_counts"):
        if candidate in layers:
            store_x = ChunkedExpressionStore(path, layer="X")
            x_log = bool(store_x.matrix_attrs.get("log1p_applies_to_selected")) or (
                declares_count_transform(
                    store_x.matrix_attrs.get("representation"),
                    store_x.matrix_attrs.get("transformation"),
                )
            )
            if x_log:
                return candidate
            for blk in store_x.iter_csr_blocks(block_rows=2048):
                nonneg, is_int, _ = check_nonnegative_integers(blk.data)
                if not nonneg or not is_int:
                    return candidate
    return "X"


def _scan_expression_store(store: ChunkedExpressionStore) -> tuple[bool, bool, bool]:
    total_entries = store.n_obs * store.n_vars
    dist = CountDistribution(
        total_values=total_entries, major_width=store.n_vars, libraries_in_rows=True
    )
    all_nonneg = True
    all_int = True
    row_offset = 0
    for block in store.iter_csr_blocks():
        nonneg, is_int, int_vals = check_nonnegative_integers(block.data)
        if not nonneg:
            return False, False, False
        if not is_int:
            all_int = False
        if is_int:
            dist.observe_matrix_block(block, shape=(store.n_obs, store.n_vars))
        if is_int and int_vals.size > 0:
            coo = block.tocoo()
            dist.observe(int_vals, library_indices=coo.row.astype(np.int64) + row_offset)
        row_offset += block.shape[0]
    return all_nonneg, all_int, (all_int and dist.suspected_transform)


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
    all_nonneg, all_int, suspected = _scan_expression_store(store)

    reasons: list[str] = []
    rep_attr = store.matrix_attrs.get("representation")
    tx_attr = store.matrix_attrs.get("transformation")
    explicit_tx = declares_count_transform(rep_attr, tx_attr) or bool(
        store.matrix_attrs.get("log1p_applies_to_selected")
    )
    if not all_nonneg:
        reasons.append("negative_or_nonfinite_values")
    if not all_int:
        reasons.append("fractional_values")
    if explicit_tx:
        reasons.append("declared_transformed_metadata")
    if suspected:
        reasons.append(SUSPECTED_TRANSFORM)

    if declared_class == "length_scaled_expected_counts":
        if not all_nonneg:
            raise ValueError("length_scaled_expected_counts must be nonnegative and finite")
        if explicit_tx:
            raise ValueError("length_scaled_expected_counts cannot declare normalized transform")
        if effective_lengths_path is None or not Path(effective_lengths_path).exists():
            raise ValueError("length_scaled_expected_counts requires an effective_lengths matrix")
        _validate_effective_lengths_matrix(
            Path(effective_lengths_path), n_obs=store.n_obs, n_vars=store.n_vars
        )
        return ExpressionInspection(
            path=str(p),
            sha256=store.content_sha256(),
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

    if declared_class == "continuous_normalized" or not all_nonneg or not all_int or explicit_tx:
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
