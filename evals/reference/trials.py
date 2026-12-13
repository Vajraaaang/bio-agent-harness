"""Reconcile synthetic observations against a separate, outcome-blind study roster."""

import math
from dataclasses import dataclass
from fractions import Fraction as F
from typing import Literal

from scipy.stats import beta

from evals.reference.comparison import identical, native_fraction, require_tuples, valid_identity
from evals.reference.family import Fit, adjust
from evals.reference.protocol import Manifest, Scenario, Spec, Study, check_attempt, validate_study


@dataclass(frozen=True)
class Outcome:
    slot_id: str
    rows: tuple[Fit, ...]
    status: str = "completed"
    reason: str | None = None


@dataclass(frozen=True)
class Observation:
    study: Study
    outcomes: tuple[Outcome, ...]


@dataclass(frozen=True)
class Bound:
    spec: Spec
    metric: str
    numerator: int
    denominator: int
    lower: float
    upper: float
    target: F

    @property
    def passes(self) -> bool:
        if not native_fraction(self.target):
            raise ValueError("INVALID_RESULT")
        return self.lower >= self.target if self.spec.side == "lower" else self.upper <= self.target


def _limit(spec: Spec, hits: int, n: int, error: F) -> Bound:
    """One-sided Clopper-Pearson limits. Avoid subtraction at the upper tail."""
    lo, hi = 0.0, 1.0
    if spec.side == "lower" and hits:
        lo = float(beta.ppf(float(error), hits, n - hits + 1))
    if spec.side == "upper" and hits != n:
        hi = float(beta.isf(float(error), hits + 1, n - hits))
    if not 0 <= lo <= hi <= 1 or not math.isfinite(hi):
        raise ValueError("INVALID_RESULT")
    return Bound(spec, spec.metric, hits, n, lo, hi, spec.target)


@dataclass(frozen=True)
class Indicators:
    false_claims: tuple[bool, ...]
    detected: bool
    covered: bool | None
    error: F | None
    no_call: bool
    failure: bool
    exclusions: int
    missing_fits: int
    fdp: F


@dataclass(frozen=True)
class Stratum:
    key: str
    nulls: int
    alternatives: int
    trials: int
    no_calls: int
    failures: int
    exclusions: int
    missing_fits: int
    bounds: tuple[Bound, ...]
    intervals_observed: int | None
    intervals_covered: int | None
    intervals_missing: int | None
    bias_sum: F | None
    bias_denominator: int | None
    estimates_missing: int | None
    fdp: tuple[F, ...]

    @property
    def conditional_coverage(self) -> F | None:
        if self.intervals_covered is None or not self.intervals_observed:
            return None
        return F(self.intervals_covered, self.intervals_observed)

    @property
    def bias(self) -> F | None:
        if self.bias_sum is None or not self.bias_denominator:
            return None
        if not native_fraction(self.bias_sum) or type(self.bias_denominator) is not int:
            raise ValueError("INVALID_RESULT")
        return self.bias_sum / self.bias_denominator

    @property
    def fdr(self) -> F:
        require_tuples(self.fdp)
        if not all(native_fraction(value) for value in self.fdp) or type(self.trials) is not int:
            raise ValueError("INVALID_RESULT")
        return sum(self.fdp, F(0)) / self.trials

    @property
    def no_call_rate(self) -> F:
        return F(self.no_calls, self.trials)


@dataclass(frozen=True)
class Report:
    manifest: str
    history: tuple[str, ...]
    error_per_bound: F
    strata: tuple[Stratum, ...]
    clinical_release_allowed: Literal[False] = False

    @property
    def meets_targets(self) -> bool:
        """Arithmetic screen only. No gate status or claim may be derived here."""
        require_tuples(self.strata)
        for group in self.strata:
            require_tuples(group.bounds)
        bounds = [b for group in self.strata for b in group.bounds]
        return (
            any(g.nulls and not g.alternatives for g in self.strata)
            and any(
                g.nulls and g.alternatives and any(b.metric == "power" for b in g.bounds)
                for g in self.strata
            )
            and all(group.trials >= 10_000 and group.missing_fits == 0 for group in self.strata)
            and all(b.passes for b in bounds)
        )


def _study(m: Manifest, sc: Scenario, obs: Observation) -> Indicators:
    require_tuples(obs.outcomes)
    if any(
        type(out) is not Outcome
        or not valid_identity(out.slot_id)
        or not valid_identity(out.status)
        for out in obs.outcomes
    ):
        raise ValueError("SLOT_SCOPE")
    if tuple(out.slot_id for out in obs.outcomes) != tuple(s.key for s in m.slots):
        raise ValueError("SLOT_SCOPE")
    errors = []
    rejected = false = excluded = missing = 0
    detected = failure = no_call = False
    covered = None
    error = None
    for index, (slot, out) in enumerate(zip(m.slots, obs.outcomes, strict=True)):
        require_tuples(out.rows)
        if out.status != "completed":
            if out.status not in ("failure", "abstain") or not out.reason or out.rows:
                raise ValueError("INVALID_RESULT")
            errors.append(False)
            failure |= out.status == "failure"
            no_call = True
            missing += len(m.family.hypotheses())
            continue
        if out.reason is not None:
            raise ValueError("INVALID_RESULT")
        decisions = adjust(m.family, out.rows, slot.allocation_ppb)
        if len(decisions) != len(m.family.hypotheses()):
            raise ValueError("FAMILY_MISMATCH")
        false_here = 0
        for d in decisions:
            fit = d.fit
            excluded += int(fit.status == "filtered")
            missing += int(fit.p is None)
            failure |= fit.status == "failed"
            rejected += int(d.reject)
            false_here += int(d.reject and fit.hypothesis not in sc.nonnull)
            if index == 0 and fit.hypothesis == sc.sentinel:
                detected = d.reject
                no_call |= fit.p is None
                if fit.estimate is not None and sc.truth is not None:
                    error = fit.estimate - sc.truth
                    if fit.interval is not None:
                        lo, hi = fit.interval
                        covered = lo <= sc.truth <= hi
            if fit.interval is not None and not m.coverage_control:
                raise ValueError("UNSUPPORTED_CLAIM")
        no_call |= all(d.fit.p is None for d in decisions)
        false += false_here
        errors.append(false_here > 0)
    return Indicators(
        tuple(errors),
        detected,
        covered,
        error,
        no_call,
        failure,
        excluded,
        missing,
        F(false, max(1, rejected)),
    )


def _summarize(m: Manifest, sc: Scenario, rows: list[Indicators]) -> Stratum:
    n = len(rows)
    if n != m.trials_per_stratum:
        raise ValueError("INPUT_MISMATCH")
    failures = sum(r.failure for r in rows)
    intervals = [r.covered for r in rows if r.covered is not None]
    errors = [r.error for r in rows if r.error is not None]
    counts = [sum(any(r.false_claims) for r in rows)]
    counts.extend(sum(r.false_claims[j] for r in rows) for j in range(len(m.slots)))
    if sc.sentinel is not None:
        counts.append(sum(r.detected for r in rows))
        if m.coverage_control:
            counts.append(sum(intervals))  # Missing intervals still in denominator n.
    counts.append(failures)
    bounds = tuple(
        _limit(spec, hits, n, m.error_per_bound)
        for spec, hits in zip(m.specs(sc), counts, strict=True)
    )
    sentinel = sc.sentinel is not None
    coverage = sentinel and m.coverage_control
    return Stratum(
        sc.key,
        len(m.family.hypotheses()) - len(sc.nonnull),
        len(sc.nonnull),
        n,
        sum(r.no_call for r in rows),
        failures,
        sum(r.exclusions for r in rows),
        sum(r.missing_fits for r in rows),
        bounds,
        intervals_observed=len(intervals) if coverage else None,
        intervals_covered=sum(intervals) if coverage else None,
        intervals_missing=n - len(intervals) if coverage else None,
        bias_sum=sum(errors, F(0)) if sentinel else None,
        bias_denominator=len(errors) if sentinel else None,
        estimates_missing=n - len(errors) if sentinel else None,
        fdp=tuple(r.fdp for r in rows),
    )


def reconcile(
    m: Manifest, data: tuple[Observation, ...], *, history: tuple[Manifest, ...] = ()
) -> Report:
    """One observation per independent study, exact roster, no candidate summary data."""
    require_tuples(data)
    check_attempt(m, history)
    for row in data:
        if type(row) is not Observation:
            raise ValueError("INPUT_MISMATCH")
        validate_study(row.study)
    by_id = {r.study.key: r for r in data}
    if len(by_id) != len(data) or len(data) != len(m.studies):
        raise ValueError("INPUT_MISMATCH")
    scenarios = {s.key: s for s in m.scenarios}
    groups: dict[str, list[Indicators]] = {s.key: [] for s in m.scenarios}
    for expected in m.studies:
        actual = by_id.get(expected.key)
        if actual is None or actual.study != expected:
            raise ValueError("INPUT_MISMATCH")
        key = expected.stratum
        groups[key].append(_study(m, scenarios[key], actual))
    return Report(
        m.digest,
        tuple(h.digest for h in history),
        m.error_per_bound,
        tuple(_summarize(m, s, groups[s.key]) for s in m.scenarios),
    )


def verify_report(
    m: Manifest,
    data: tuple[Observation, ...],
    reported: Report,
    *,
    history: tuple[Manifest, ...] = (),
) -> None:
    expected = reconcile(m, data, history=history)
    if not identical(expected, reported):
        raise ValueError("UNQUALIFIED_METHODOLOGY")
