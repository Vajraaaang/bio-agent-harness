"""Reconcile synthetic observations against a separate, outcome-blind study roster."""

import math
from dataclasses import dataclass
from fractions import Fraction as F
from typing import Literal

from scipy.stats import beta

from evals.reference.comparison import (
    identical,
    native_fraction,
    natural,
    require_tuples,
    valid_identity,
)
from evals.reference.family import Fit, Hypothesis, adjust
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
        if (
            type(self.spec) is not Spec
            or not valid_identity(self.metric)
            or self.metric not in ("power", "coverage", "program", "slot", "numerical_failure")
            or not identical(self.metric, self.spec.metric)
            or not valid_identity(self.spec.stratum)
            or (self.spec.slot_id is not None and not valid_identity(self.spec.slot_id))
            or (self.metric == "slot") != (self.spec.slot_id is not None)
            or (self.metric in ("power", "coverage")) != (self.spec.alternative is not None)
            or (
                self.spec.alternative is not None
                and (
                    type(self.spec.alternative) is not Hypothesis
                    or not self.spec.alternative.valid_keys()
                )
            )
            or not identical(
                "lower" if self.metric in ("power", "coverage") else "upper", self.spec.side
            )
            or not natural(self.denominator, positive=True)
            or not natural(self.numerator)
            or self.numerator > self.denominator
            or type(self.lower) is not float
            or type(self.upper) is not float
            or not 0 <= self.lower <= self.upper <= 1
            or not native_fraction(self.target)
            or not 0 < self.target <= 1
            or not identical(self.target, self.spec.target)
        ):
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

    def validate_counts(self) -> None:
        if not natural(self.trials, positive=True) or not all(
            natural(n)
            for n in (
                self.nulls,
                self.alternatives,
                self.no_calls,
                self.failures,
                self.exclusions,
                self.missing_fits,
            )
        ):
            raise ValueError("INVALID_RESULT")
        if (
            self.failures > self.trials
            or self.no_calls > self.trials
            or self.exclusions > self.missing_fits
            or not self.nulls + self.alternatives
        ):
            raise ValueError("INVALID_RESULT")
        observed, covered, missing = (
            self.intervals_observed,
            self.intervals_covered,
            self.intervals_missing,
        )
        if any(n is not None for n in (observed, covered, missing)) and not (
            natural(observed)
            and natural(covered)
            and natural(missing)
            and covered <= observed
            and observed + missing == self.trials
        ):
            raise ValueError("INVALID_RESULT")
        estimated, absent = self.bias_denominator, self.estimates_missing
        if any(n is not None for n in (estimated, absent, self.bias_sum)) and not (
            natural(estimated)
            and natural(absent)
            and native_fraction(self.bias_sum)
            and estimated + absent == self.trials
            and (estimated > 0 or self.bias_sum == 0)
        ):
            raise ValueError("INVALID_RESULT")
        if observed is not None and (estimated is None or observed > estimated):
            raise ValueError("INVALID_RESULT")

    @property
    def conditional_coverage(self) -> F | None:
        self.validate_counts()
        if self.intervals_covered is None or not self.intervals_observed:
            return None
        return F(self.intervals_covered, self.intervals_observed)

    @property
    def bias(self) -> F | None:
        self.validate_counts()
        if self.bias_sum is None or not self.bias_denominator:
            return None
        return self.bias_sum / self.bias_denominator

    @property
    def fdr(self) -> F:
        self.validate_counts()
        require_tuples(self.fdp)
        if len(self.fdp) != self.trials or not all(
            native_fraction(value) and 0 <= value <= 1 for value in self.fdp
        ):
            raise ValueError("INVALID_RESULT")
        return sum(self.fdp, F(0)) / self.trials

    @property
    def no_call_rate(self) -> F:
        self.validate_counts()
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
        require_tuples(self.strata, self.history)
        if (
            self.clinical_release_allowed is not False
            or not valid_identity(self.manifest)
            or not all(valid_identity(h) for h in self.history)
            or not native_fraction(self.error_per_bound)
            or not 0 < self.error_per_bound < 1
        ):
            raise ValueError("INVALID_RESULT")
        passes = []
        for group in self.strata:
            if type(group) is not Stratum or not valid_identity(group.key):
                raise ValueError("INVALID_RESULT")
            group.validate_counts()
            require_tuples(group.bounds, group.fdp)
            if len(group.fdp) != group.trials or any(
                not native_fraction(v) or not 0 <= v <= 1 for v in group.fdp
            ):
                raise ValueError("INVALID_RESULT")
            for bound in group.bounds:
                if type(bound) is not Bound:
                    raise ValueError("INVALID_RESULT")
                passes.append(bound.passes)
                if bound.denominator != group.trials or bound.spec.stratum != group.key:
                    raise ValueError("INVALID_RESULT")
            metrics = tuple(b.metric for b in group.bounds)
            slots = tuple(b.spec.slot_id for b in group.bounds if b.metric == "slot")
            expected = (
                "program",
                *("slot" for _ in slots),
                *(("power",) if group.bias_denominator is not None else ()),
                *(("coverage",) if group.intervals_observed is not None else ()),
                "numerical_failure",
            )
            if not slots or len(set(slots)) != len(slots) or metrics != expected:
                raise ValueError("INVALID_RESULT")
        return (
            any(g.nulls and not g.alternatives for g in self.strata)
            and any(
                g.nulls and g.alternatives and any(b.metric == "power" for b in g.bounds)
                for g in self.strata
            )
            and all(group.trials >= 10_000 and group.missing_fits == 0 for group in self.strata)
            and all(passes)
        )


def _study(m: Manifest, sc: Scenario, obs: Observation) -> Indicators:
    require_tuples(obs.outcomes)
    if any(
        type(out) is not Outcome or not valid_identity(out.slot_id) or type(out.status) is not str
        for out in obs.outcomes
    ):
        raise ValueError("INVALID_RESULT")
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
            if (
                out.status not in ("failure", "abstain")
                or type(out.reason) is not str
                or not out.reason.strip()
                or out.rows
            ):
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
