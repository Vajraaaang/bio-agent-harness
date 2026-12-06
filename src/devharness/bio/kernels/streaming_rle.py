"""Exact O(samples)-RAM median-of-ratios size factor computation over count blocks."""

from __future__ import annotations

from collections.abc import Callable, Iterable
from pathlib import Path
from tempfile import TemporaryFile
from typing import Any, BinaryIO

import numpy as np

DEFAULT_RLE_SCRATCH_BYTES = 512 * 1024 * 1024
_RANK_READ_KEYS = 16_384
_KEY_BYTES = 8
_SIGN_BIT = np.uint64(1 << 63)
_MISSING = np.uint64(2**64 - 1)


def _count_blocks(
    iter_blocks: Callable[[], Iterable[np.ndarray]], sample_count: int
) -> Iterable[np.ndarray]:
    for block in iter_blocks():
        if block.ndim != 2 or block.shape[1] != sample_count or block.dtype.kind not in "iuf":
            raise ValueError("RLE blocks must be 2D numeric arrays matching sample_count")
        if not np.isfinite(block).all() or np.any(block < 0):
            raise ValueError("RLE requires finite nonnegative counts")
        yield block


def _from_ordered_key(key: np.uint64) -> float:
    raw = (key ^ _SIGN_BIT) if (key & _SIGN_BIT) else ~key
    return float(np.array([raw], dtype=np.uint64).view(np.float64)[0])


def _rank_key(spool: BinaryIO, start: int, count: int, target_rank: int) -> np.uint64:
    prefix = 0
    low = target_rank
    for shift in (48, 32, 16, 0):
        buckets = np.zeros(65_536, dtype=np.int64)
        spool.seek(start)
        remaining = count
        while remaining > 0:
            take = min(remaining, _RANK_READ_KEYS)
            keys = np.fromfile(spool, dtype=np.uint64, count=take)
            remaining -= len(keys)
            matched = (
                (keys >> shift) if shift == 48 else keys[(keys >> (shift + 16)) == prefix] >> shift
            )
            if shift < 48:
                matched = matched & 0xFFFF
            if matched.size:
                buckets += np.bincount(matched.astype(np.intp, copy=False), minlength=65_536)
        cumulative = np.cumsum(buckets)
        bucket = int(np.searchsorted(cumulative, low, side="right"))
        if bucket > 0:
            low -= int(cumulative[bucket - 1])
        prefix = (prefix << 16) | bucket
    return np.uint64(prefix)


def _write_ratios(
    spool: BinaryIO,
    iter_blocks: Callable[[], Iterable[np.ndarray]],
    sample_count: int,
    reference_count: int,
    poscounts: bool,
) -> np.ndarray:
    used = np.zeros(sample_count, dtype=np.int64)
    written = 0
    for counts in _count_blocks(iter_blocks, sample_count):
        positive = counts > 0
        eligible = positive.any(axis=1) if poscounts else positive.all(axis=1)
        sub = counts[eligible].astype(np.float64, copy=False)
        if not sub.size:
            continue
        with np.errstate(divide="ignore", invalid="ignore"):
            log_sub = np.where(sub > 0.0, np.log(sub), 0.0)
            n_pos = np.maximum(1, (sub > 0.0).sum(axis=1, keepdims=True))
            geom_log = log_sub.sum(axis=1, keepdims=True) / n_pos
            logs = log_sub - geom_log
        usable = sub > 0.0
        bits = np.where(usable, logs, 0.0).view(np.uint64)
        ordered = np.where(np.signbit(logs), ~bits, bits ^ _SIGN_BIT)
        ordered[~usable] = _MISSING
        for sample in range(sample_count):
            spool.seek((sample * reference_count + written) * _KEY_BYTES)
            ordered[:, sample].tofile(spool)
        used += usable.sum(axis=0)
        written += len(sub)
    if written != reference_count:
        raise ValueError("RLE reference changed between scans")
    return used


def streaming_median_ratio_factors(
    iter_blocks: Callable[[], Iterable[np.ndarray]],
    sample_count: int,
    *,
    scratch_dir: Path | None = None,
    max_scratch_bytes: int = DEFAULT_RLE_SCRATCH_BYTES,
) -> tuple[np.ndarray, dict[str, Any]]:
    """Compute exact DESeq2 RLE (or poscounts fallback) size factors in O(samples) RAM."""
    if type(sample_count) is not int or sample_count < 1:
        raise ValueError("RLE requires at least one sample")
    if type(max_scratch_bytes) is not int or max_scratch_bytes < 1:
        raise ValueError("RLE requires a positive scratch byte budget")
    complete = 0
    expressed = 0
    for counts in _count_blocks(iter_blocks, sample_count):
        positive = counts > 0
        complete += int(positive.all(axis=1).sum())
        expressed += int(positive.any(axis=1).sum())
    reference_count = complete or expressed
    if not reference_count:
        raise ValueError("no_normalization_reference: The count family contains only zeros")
    if sample_count * reference_count * _KEY_BYTES > max_scratch_bytes:
        raise ValueError("RLE reference exceeds its scratch byte budget")

    medians = np.empty(sample_count, dtype=float)
    with TemporaryFile(mode="w+b", buffering=0, dir=scratch_dir) as spool:
        usable_counts = _write_ratios(
            spool, iter_blocks, sample_count, reference_count, not complete
        )
        if (usable_counts == 0).any():
            raise ValueError("no_sample_normalization_reference: Sample has zero reference counts")
        for sample, usable in enumerate(usable_counts):
            start = sample * reference_count * _KEY_BYTES
            low = (int(usable) - 1) // 2
            high = int(usable) // 2
            lower = _from_ordered_key(_rank_key(spool, start, reference_count, low))
            upper = (
                lower
                if high == low
                else _from_ordered_key(_rank_key(spool, start, reference_count, high))
            )
            medians[sample] = (lower + upper) / 2.0
    factors = np.exp(medians - medians.mean())
    if not np.isfinite(factors).all() or (factors <= 0.0).any():
        raise ValueError("invalid_size_factors: Non-finite or non-positive factors")
    return factors, {
        "method": "median_of_ratios" if complete else "median_of_ratios_poscounts",
        "reference_gene_count": reference_count,
        "factor_centering": "geometric_mean_one",
    }
