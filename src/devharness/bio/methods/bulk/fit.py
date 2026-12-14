"""Numerical kernel only. The fixture host binds admission, design and authority."""

import warnings
from collections.abc import Callable
from functools import partial
from statistics import median

import numpy as np
from scipy.linalg import LinAlgWarning

from devharness.bio.methods.registry import Method
from devharness.custody.v3.codec import SAFE, require

from . import legacy, upstream
from .diagnostics import Array, Fit, NumericalFailure, Trace, check_design


def _checked[T](trace: Trace, action: Callable[[], T]) -> T | Fit:
    try:
        with warnings.catch_warnings(), np.errstate(divide="raise", invalid="raise", over="raise"):
            warnings.simplefilter("error", RuntimeWarning)
            warnings.simplefilter("error", LinAlgWarning)
            return action()
    except (np.linalg.LinAlgError, LinAlgWarning):
        return trace.failed("singular system", "SINGULAR")
    except TimeoutError as exc:
        return trace.failed(str(exc), "BUDGET_EXHAUSTED")
    except (
        FloatingPointError,
        OverflowError,
        ZeroDivisionError,
        RuntimeWarning,
        NumericalFailure,
    ) as exc:
        return trace.failed(str(exc) or type(exc).__name__)


def _eligible(x: Array, y: Array, include: bool, trace: Trace) -> Fit | None:
    if not include:
        return Fit("filtered", "FILTERED", "not_run", "none", (("mask", "excluded"),))
    if not np.any(y):
        return Fit("unavailable", "UNAVAILABLE", "not_run", "none", (("observation", "all zero"),))
    trace.details["stage"] = "positive support"
    if np.linalg.matrix_rank(x[y > 0]) < x.shape[1]:
        return trace.failed("separation or deficient positive support", "UNSUPPORTED")
    return None


def fit_counts(
    method: Method, counts: Array, x: Array, c: Array, offsets: Array, included: tuple[bool, ...]
) -> tuple[Fit, ...]:
    """Consume an already verified, observation-major immutable fixture projection."""
    require(
        type(method) is Method and method in (Method.LEGACY, Method.PYDESEQ), "INVALID_PROCEDURE"
    )
    check_design(x, c, offsets)
    require(
        type(counts) is np.ndarray
        and counts.dtype == np.uint64
        and counts.shape == (len(x), len(included))
        and counts.size <= 65536
        and all(type(k) is bool for k in included)
        and any(included)
        and np.max(counts) <= SAFE,
        "INPUT_MISMATCH",
    )
    name = "Wald F" if method is Method.LEGACY else "Wald z"
    traces = [Trace(name) for _ in included]
    pending: list[Fit | None] = []
    pilots = []
    values = counts.astype(float).T
    for trace, y, keep in zip(traces, values, included, strict=True):
        fit = _checked(trace, partial(_eligible, x, y, keep, trace))
        if fit is None and method is Method.LEGACY:
            estimate = _checked(trace, partial(legacy.pilot, trace, x, y, offsets))
            if isinstance(estimate, Fit):
                fit = estimate
            else:
                pilots.append(estimate)
        pending.append(fit)
    prior = median(pilots) if pilots else None

    def finish(trace: Trace, y: Array) -> Fit:
        if method is Method.LEGACY:
            assert prior is not None
            return trace.estimated(*legacy.wald(trace, x, y, c, offsets, prior))
        return trace.estimated(*upstream.wald(trace, x, y, c, offsets))

    return tuple(
        fit if fit is not None else _checked(trace, partial(finish, trace, y))
        for fit, trace, y in zip(pending, traces, values, strict=True)
    )
