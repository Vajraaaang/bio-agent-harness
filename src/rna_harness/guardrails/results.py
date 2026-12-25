"""Verify a tested family independently of its solver and gate report citations."""

import math
import warnings
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from math import isfinite
from typing import Any, Literal, Self

import numpy as np
from pydantic import field_validator, model_validator
from scipy.linalg import LinAlgWarning  # type: ignore[import-untyped]
from scipy.stats import false_discovery_control  # type: ignore[import-untyped]

from ..models import Model, Refusal, canonical, digest_key, parse, require, validate_job_output

type Array = np.ndarray[Any, Any]
type Status = Literal["estimated", "unavailable", "filtered", "failed", "lrt_eligible"]
type Method = Literal["BH", "BY", "holm", "Holm"]
SAFE = (1 << 53) - 1


def _boolean(value: object) -> bool:
    # Zero-dimensional boolean arrays also coerce to 0.0 or 1.0.
    return isinstance(value, (bool, np.bool_)) or (
        isinstance(value, np.ndarray) and value.dtype.kind == "b"
    )


class Fit(Model):
    status: Status
    reason: str | None
    convergence: str
    reference: str
    diagnostics: tuple[tuple[str, str | float | int], ...]
    effect: float | None = None
    se: float | None = None
    p: float | None = None

    @field_validator("effect", "se", "p", mode="before")
    @classmethod
    def reject_boolean(cls, value: Any) -> Any:
        require(not _boolean(value), "INVALID_ESTIMATE")
        return value

    @model_validator(mode="after")
    def check_estimate(self) -> Self:
        if self.status == "estimated":
            require(
                self.convergence == "converged"
                and self.reason is None
                and self.effect is not None
                and self.se is not None
                and self.se > 0
                and self.p is not None
                and 0 <= self.p <= 1,
                "INVALID_ESTIMATE",
            )
        else:
            require(self.reason and self.effect is self.se is self.p is None, "LAST_ITERATE")
        return self


class NumericalFailure(Exception):
    """A failed stage aborts only this feature."""


@dataclass
class Trace:
    procedure: str
    details: dict[str, str | float | int] = field(default_factory=dict)

    def number(self, key: str, value: float) -> float:
        if _boolean(value):
            raise NumericalFailure("invalid " + key)
        value = float(value)
        if not isfinite(value) or abs(value) > SAFE:
            raise NumericalFailure("invalid " + key)
        self.details[key] = value
        return value

    def failed(self, message: str, reason: str = "NONCONVERGENCE") -> Fit:
        state = {"SINGULAR": "singular", "BUDGET_EXHAUSTED": "exhausted"}.get(reason, "failed")
        self.details["failure"] = message
        return Fit(
            status="failed",
            reason=reason,
            convergence=state,
            reference=self.procedure,
            diagnostics=tuple(self.details.items()),
        )

    def estimated(self, effect: float, se: float, p: float) -> Fit:
        if any(_boolean(v) for v in (effect, se, p)):
            raise NumericalFailure("invalid Wald result")
        if not (isfinite(effect) and abs(effect) <= SAFE and 0 < se <= SAFE and 0 <= p <= 1):
            raise NumericalFailure("invalid Wald result")
        if p == 0:
            self.details["tail"] = "binary64 underflow to zero"
        return Fit(
            status="estimated",
            reason=None,
            convergence="converged",
            reference=self.procedure,
            diagnostics=tuple(self.details.items()),
            effect=float(effect),
            se=float(se),
            p=float(p),
        )


def _checked[T](trace: Trace, action: Callable[[], T]) -> T | Fit:
    try:
        with warnings.catch_warnings(), np.errstate(divide="raise", invalid="raise", over="raise"):
            warnings.simplefilter("error", Warning)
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
        Warning,
        NumericalFailure,
    ) as exc:
        return trace.failed(str(exc) or type(exc).__name__)


def _eligible(x: Array, y: Array, include: bool, trace: Trace) -> Fit | None:
    if not include:
        return Fit(
            status="filtered",
            reason="FILTERED",
            convergence="not_run",
            reference="none",
            diagnostics=(("mask", "excluded"),),
        )
    if not np.any(y):
        return Fit(
            status="unavailable",
            reason="UNAVAILABLE",
            convergence="not_run",
            reference="none",
            diagnostics=(("observation", "all zero"),),
        )
    trace.details["stage"] = "positive support"
    if np.linalg.matrix_rank(x[y > 0]) < x.shape[1]:
        return Fit(
            status="lrt_eligible",
            reason="DEFICIENT_POSITIVE_SUPPORT",
            convergence="not_run",
            reference=trace.procedure,
            diagnostics=tuple(trace.details.items()),
        )
    return None


def adjust_probabilities(
    p_values: Sequence[float | None],
    *,
    method: Method = "BH",
) -> list[float]:
    """Adjust p-values preserving 0 <= p <= q <= 1 and mapping failed (None) rows to p=1 in m."""
    if len(p_values) == 0:
        return []
    clean: list[float] = []
    for p in p_values:
        if p is None:
            clean.append(1.0)
        else:
            if isinstance(p, bool) or not isinstance(p, (int, float)) or not math.isfinite(p):
                raise ValueError("Probabilities must be finite numbers or None")
            if not 0.0 <= float(p) <= 1.0:
                raise ValueError(f"Probability {p} outside [0, 1]")
            clean.append(float(p))
    if method in ("BH", "BY"):
        raw_q = false_discovery_control(np.asarray(clean, dtype=float), method=method.lower())
        adj = [float(x) for x in raw_q]
    elif method in ("holm", "Holm"):
        total = len(clean)
        adj = [0.0] * total
        prev = 0.0
        for rank, idx in enumerate(sorted(range(total), key=clean.__getitem__)):
            prev = min(1.0, max(prev, (total - rank) * clean[idx]))
            adj[idx] = prev
    else:
        raise ValueError(f"Unknown multiplicity procedure: {method}")

    out: list[float] = []
    for orig, q in zip(p_values, adj, strict=True):
        if orig is None:
            out.append(1.0)
        else:
            p_val = float(orig)
            require(math.isfinite(q) and 0 <= q <= 1, "INVALID_ADJUSTMENT")
            q_val = max(p_val, float(q))
            out.append(q_val)
    return out


def checked_fit(
    x: Array, y: Array, procedure: str, action: Callable[[Trace], Fit], *, include: bool = True
) -> Fit:
    """Screen a full-rank design and return an explicit outcome for every feature.

    Positive-support rank loss routes to LRT review. It never certifies a valid LRT.
    """
    require(
        x.ndim == 2
        and x.shape[0] > x.shape[1] > 0
        and y.shape == (len(x),)
        and np.isfinite(x).all()
        and np.isfinite(y).all()
        and (y >= 0).all()
        and np.linalg.matrix_rank(x) == x.shape[1],
        "INVALID_FIT_INPUT",
    )
    trace = Trace(procedure)

    def run() -> Fit:
        route = _eligible(x, y, include, trace)
        if route is not None:
            return route
        return Fit.model_validate(action(trace))

    return _checked(trace, run)


class Family(Model):
    """Frozen label-blind selection. Fit outcomes cannot change membership."""

    genes: tuple[str, ...]
    tested: tuple[str, ...]
    min_mean: float

    @model_validator(mode="after")
    def partition(self) -> Self:
        require(
            self.min_mean >= 0
            and len(self.genes) == len(set(self.genes)) > 0
            and len(self.tested) == len(set(self.tested))
            and set(self.tested) <= set(self.genes),
            "FAMILY_MISMATCH",
        )
        return self

    @property
    def m_universe(self) -> int:
        return len(self.genes)

    @property
    def m_tested(self) -> int:
        return len(self.tested)


def filter_genes(genes: Sequence[str], counts: Any, *, min_mean: float = 0.0) -> Family:
    """Rows are observations, columns are genes. No group labels enter selection."""
    require(
        len(genes) == len(set(genes)) > 0
        and all(genes)
        and counts.ndim == 2
        and counts.shape[0] > 0
        and counts.shape[1] == len(genes),
        "KEY_MISMATCH",
    )
    require(not _boolean(min_mean) and isfinite(min_mean) and min_mean >= 0, "INVALID_FILTER")
    values = counts if isinstance(counts, np.ndarray) else counts.data
    require(np.isfinite(values).all() and (values >= 0).all(), "INVALID_COUNTS")
    # Sparse mean scales each entry before reduction. Sum exact integers
    # first and divide once, using compensated sums outside that safe range.
    n = counts.shape[0]
    if values.dtype.kind in "iu" and int(values.max(initial=0)) * n <= 2**53:
        totals = np.asarray(counts.sum(axis=0, dtype=np.float64)).ravel()
    elif isinstance(counts, np.ndarray):
        totals = np.array([math.fsum(col) for col in counts.T])
    else:
        columns = counts.tocsc()
        totals = np.array(
            [
                math.fsum(columns.data[a:b])
                for a, b in zip(columns.indptr[:-1], columns.indptr[1:], strict=True)
            ]
        )
    means = totals / n
    return Family(
        genes=tuple(genes),
        tested=tuple(g for g, m in zip(genes, means, strict=True) if m >= min_mean),
        min_mean=min_mean,
    )


def verify_results(
    family: Family,
    fits: Mapping[str, Fit],
    reported_q: Mapping[str, float],
    *,
    method: Method = "BH",
) -> dict[str, Any]:
    """Recompute multiplicity from unadjusted fits. Return finite, auditable rows."""
    family = Family.model_validate(family)
    require(set(family.tested) == set(fits) == set(reported_q), "FAMILY_MISMATCH")
    ordered = [Fit.model_validate(fits[g]) for g in family.tested]
    require(all(f.status != "filtered" for f in ordered), "FAMILY_MISMATCH")
    adjusted = adjust_probabilities([f.p for f in ordered], method=method)
    rows = {}
    for gene, fit, q in zip(family.tested, ordered, adjusted, strict=True):
        p = 1.0 if fit.p is None else fit.p
        observed = reported_q[gene]
        require(
            isinstance(observed, (float, int))
            and not isinstance(observed, bool)
            and 0 <= p <= observed <= 1
            and math.isclose(q, observed, rel_tol=1e-12),
            "ADJUSTMENT_MISMATCH",
        )
        rows[gene] = {**fit.model_dump(), "p": p, "q": q}
    result = {
        "m_universe": family.m_universe,
        "m_tested": family.m_tested,
        "min_mean": family.min_mean,
        "method": method,
        "filtered": [g for g in family.genes if g not in fits],
        "rows": rows,
    }
    canonical(result)
    return result


def validate_claim(
    run: Mapping[str, Any],
    *,
    run_id: str,
    artifact: str | None,
    claim: Literal["verified", "confirmatory", "abstention"] = "verified",
) -> None:
    """Check a current materialized run row against one citation, without ledger I/O."""
    require(
        claim in ("verified", "confirmatory", "abstention")
        and run_id
        and run["run_id"] == run_id
        and dict(run).get("method") != "run_code"
        and run["lane"] in ("governed_exploratory", "governed_confirmatory")
        and run["evidence_tier"] in ("L1_verified", "L2_compared", "L3_replicated")
        and run["status"] == ("abstained" if claim == "abstention" else "succeeded"),
        "INELIGIBLE_CITATION",
    )
    row = dict(run)
    env = parse((row.get("env_provenance_json") or "{}").encode())
    if (
        row.get("worker_handle_json")
        or row.get("spec_digest")
        or "spec_digest" in env
        or row.get("method") in ("run_de", "aggregate_pseudobulk")
    ):
        validate_job_output(row, row["status"], row["output_digest"], env)
    if run["lane"] == "governed_confirmatory":
        require(run["freeze_id"], "INVALID_FREEZE")
    elif claim == "confirmatory":
        raise Refusal("INVALID_FREEZE")
    require(
        (artifact is not None or claim == "abstention") and artifact == run["output_digest"],
        "ARTIFACT_MISMATCH",
    )
    if artifact is not None:
        digest_key(artifact)
