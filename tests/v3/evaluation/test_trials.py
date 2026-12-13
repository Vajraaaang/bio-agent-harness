"""A36, A32. Fabricated studies test arithmetic and accounting only."""

from dataclasses import replace
from fractions import Fraction as F

import pytest
from evals.reference.family import Family, Fit
from evals.reference.protocol import (
    MANIFESTS,
    Manifest,
    Scenario,
    Slot,
    Study,
    Unit,
    freeze,
    synthetic_plan,
)
from evals.reference.trials import Observation, Outcome, reconcile, verify_report


def test_partition_and_seed_custody() -> None:
    assert [m.phase for m in MANIFESTS] == ["development", "calibration", "locked", "external"]
    assert len({m.digest for m in MANIFESTS}) == 4
    assert all(m.version == "t05/1" for m in MANIFESTS)
    assert all(m.status == "NOT_EVALUATED" and not m.studies for m in MANIFESTS[2:])
    freeze(MANIFESTS)
    with pytest.raises(ValueError):
        freeze(MANIFESTS[:-1])
    dev, cal, locked, external = MANIFESTS
    first, second = dev.studies[0], cal.studies[0]
    unit = first.units[0]
    other = second.units[0]
    for bad in (
        replace(second, seed=first.seed),
        replace(second, fixture=first.fixture),
        replace(second, key=first.key),
        replace(second, units=(replace(other, block=unit.block), *second.units[1:])),
        replace(second, units=(replace(other, aliases=(unit.key,)), *second.units[1:])),
        replace(second, units=(replace(other, key=unit.aliases[0]), *second.units[1:])),
    ):
        with pytest.raises(ValueError):
            freeze((dev, replace(cal, studies=(bad, *cal.studies[1:])), locked, external))
    with pytest.raises(ValueError):
        freeze((dev, cal, replace(locked, source="public_observation"), external))
    with pytest.raises(ValueError):
        freeze((dev, cal, replace(locked, studies=dev.studies), external))
    with pytest.raises(ValueError):
        reconcile(locked, ())


FAMILY = Family(("null1", "null2", "signal"))
A, B, C = FAMILY.hypotheses()
GLOBAL = Scenario("global", ())
PARTIAL = Scenario("partial", (C,), sentinel=C, truth=F(2))
SLOT = Slot("small", 5_000_000)


def plan(n: int = 4, *, intervals: bool = False, attempt: int = 1) -> Manifest:
    return synthetic_plan(
        "calibration",
        FAMILY,
        (GLOBAL, PARTIAL),
        (SLOT,),
        n,
        coverage_control=intervals,
        attempt=attempt,
    )


def observe(
    s: Study, *, false: bool = False, hit: bool = False, interval: bool = False
) -> Observation:
    p = F(1, 1024) if false else F(1)
    rows = (
        Fit(A, p, F(0)),
        Fit(B, p, F(0)),
        Fit(C, F(1, 1024) if hit else F(1), F(3), interval=(F(2), F(4)) if interval else None),
    )
    return Observation(s, (Outcome(SLOT.key, rows),))


def test_no_calls_failures_missingness_and_coverage() -> None:
    m = plan(intervals=True)
    data = [
        observe(s, hit=s.stratum == "partial", interval=s.stratum == "partial") for s in m.studies
    ]
    data[4] = Observation(m.studies[4], (Outcome("small", (), "abstain", "blind no-call"),))
    data[5] = Observation(m.studies[5], (Outcome("small", (), "failure", "timeout"),))
    data[6] = Observation(
        m.studies[6],
        (
            Outcome(
                "small",
                (
                    Fit(A, F(1), F(0)),
                    Fit(B, None, None, "filtered", "FILTERED"),
                    Fit(C, None, None, "failed", "SINGULAR"),
                ),
            ),
        ),
    )
    report = reconcile(m, tuple(data))
    part = report.strata[1]
    assert (part.trials, part.no_calls, part.failures, part.exclusions) == (4, 3, 2, 1)
    assert part.conditional_coverage == 1 and part.bias == 1
    assert (part.bias_sum, part.bias_denominator, part.estimates_missing) == (F(1), 1, 3)
    assert (part.intervals_observed, part.intervals_covered, part.intervals_missing) == (1, 1, 3)
    assert [(b.metric, b.numerator, b.denominator) for b in part.bounds] == [
        ("program", 0, 4),
        ("slot", 0, 4),
        ("power", 1, 4),
        ("coverage", 1, 4),
        ("numerical_failure", 2, 4),
    ]
    assert not report.meets_targets
    assert report.error_per_bound == F(1, 40 * 8)
    assert not report.clinical_release_allowed


def test_no_lost_rows_or_replacement_studies() -> None:
    m = plan()
    data = tuple(observe(s) for s in m.studies)
    r = data[0]
    slot = r.outcomes[0]
    for bad in (
        data[:-1],
        data + data[:1],
        data[:-1] + data[:1],
        (replace(r, study=replace(r.study, stratum="partial")), *data[1:]),
        (replace(r, study=replace(r.study, seed="winner")), *data[1:]),
        (replace(r, outcomes=()), *data[1:]),
        (replace(r, outcomes=(replace(slot, rows=slot.rows[:-1]),)), *data[1:]),
    ):
        with pytest.raises(ValueError):
            reconcile(m, bad)
    with pytest.raises(ValueError):
        reconcile(replace(m, trials_per_stratum=1), data)
    with pytest.raises(ValueError):
        reconcile(replace(m, scenarios=(GLOBAL,)), data)
    with pytest.raises(ValueError):
        reconcile(replace(m, slots=(SLOT, Slot("big", 50_000_000))), data)


def test_denominator_mismatch_and_always_abstain() -> None:
    m = plan(1)
    data = tuple(Observation(s, (Outcome("small", (), "abstain", "no call"),)) for s in m.studies)
    report = reconcile(m, data)
    assert not report.meets_targets
    part = report.strata[1]
    power = part.bounds[2]
    assert power.metric == "power" and power.lower == power.numerator == 0
    verify_report(m, data, report)
    for bounds in (
        part.bounds[:-1],
        part.bounds[::-1],
        part.bounds + part.bounds[:1],
        (*part.bounds[:2], replace(power, numerator=8300, denominator=10000), *part.bounds[3:]),
        (*part.bounds[:2], replace(power, target=F(0)), *part.bounds[3:]),
    ):
        fake = replace(report, strata=(report.strata[0], replace(part, bounds=bounds)))
        with pytest.raises(ValueError):
            verify_report(m, data, fake)
    for fake_part in (
        replace(part, no_calls=0),
        replace(part, trials=10000),
        replace(part, failures=4),
    ):
        with pytest.raises(ValueError):
            verify_report(m, data, replace(report, strata=(report.strata[0], fake_part)))


def test_slot_error_and_correlated_genes_10000_opportunities() -> None:
    m = plan(10000)
    data = tuple(
        observe(s, false=i % 10000 < 300, hit=i >= 10000 and i < 18300)
        for i, s in enumerate(m.studies)
    )
    report = reconcile(m, data)
    assert report.error_per_bound == F(1, 280)
    for stratum in report.strata:
        program, slot = stratum.bounds[:2]
        assert program.target == F(1, 20) and slot.target == F(1, 200)
        assert slot.numerator == program.numerator == 300  # 600 correlated false rejections
        assert slot.denominator == 10000 and program.passes and not slot.passes
        assert 0.034 < slot.upper < 0.036
        assert len(stratum.fdp) == 10000
    power = report.strata[1].bounds[2]
    assert power.numerator == 8300 and power.denominator == 10000
    assert 0.81 < power.lower < 0.83 and power.passes
    assert not report.meets_targets


@pytest.mark.parametrize("budget", [50_000_000, 10_000_000, 5_000_000])
def test_slots_use_actual_allocations(budget: int) -> None:
    slots = (Slot("small", budget),)
    if budget != SLOT.allocation_ppb:
        changed = replace(plan(1), slots=slots)
        with pytest.raises(ValueError, match="PARTITION_MISMATCH"):
            reconcile(changed, tuple(observe(s) for s in changed.studies))
    m = synthetic_plan("calibration", FAMILY, (GLOBAL, PARTIAL), slots, 1)
    report = reconcile(m, tuple(observe(s) for s in m.studies))
    assert report.strata[0].bounds[1].target == F(budget, 10**9)


def test_attempts_require_fresh_seed_history_even_after_failure() -> None:
    prior = plan()
    current = plan(attempt=2)
    with pytest.raises(ValueError):
        reconcile(current, tuple(observe(s) for s in current.studies))
    repeated = replace(current, studies=prior.studies)
    with pytest.raises(ValueError):
        reconcile(repeated, tuple(observe(s) for s in repeated.studies), history=(prior,))
    second = reconcile(current, tuple(observe(s) for s in current.studies), history=(prior,))
    assert second.error_per_bound == F(1, 80 * 7)
    # An alias does not make a new unit or an independent study.
    with pytest.raises(ValueError):
        freeze(
            (
                replace(
                    MANIFESTS[0],
                    studies=(
                        replace(
                            MANIFESTS[0].studies[0],
                            units=(Unit("a", "related", ("b",)), Unit("b", "other", ("x",))),
                        ),
                    ),
                ),
                *MANIFESTS[1:],
            )
        )


def test_complete_screen_and_selective_null_abstention() -> None:
    m = plan(10000)
    good = tuple(observe(s, hit=s.stratum == "partial") for s in m.studies)
    report = reconcile(m, good)
    assert report.meets_targets
    assert report.strata[0].bounds[0].upper == pytest.approx(1 - float(F(1, 280)) ** 0.0001)
    # Power alone cannot rescue a scorer that omits every global-null measurement.
    bad = (
        tuple(
            Observation(s, (Outcome("small", (), "abstain", "withheld"),))
            for s in m.studies[:10000]
        )
        + good[10000:]
    )
    assert not reconcile(m, bad).meets_targets


def test_multiple_slots_share_one_program_event_and_failures_remain_visible() -> None:
    slots = (SLOT, Slot("second", 10_000_000))
    m = synthetic_plan("development", FAMILY, (GLOBAL, PARTIAL), slots, 2)

    def both(s: Study) -> Observation:
        first = observe(s, false=True).outcomes[0]
        return Observation(s, (first, replace(first, slot_id="second")))

    data = tuple(map(both, m.studies))
    report = reconcile(m, data)
    assert report.error_per_bound == F(1, 40 * 9)
    for group in report.strata:
        assert [b.numerator for b in group.bounds[:3]] == [2, 2, 2]
        assert group.fdr == 1
    with pytest.raises(ValueError):
        reconcile(m, (replace(data[0], outcomes=data[0].outcomes[::-1]), *data[1:]))
    blind = replace(report.strata[0], exclusions=False)
    with pytest.raises(ValueError):
        verify_report(m, data, replace(report, strata=(blind, report.strata[1])))


def test_powered_studies_without_null_challenges_cannot_clear_screen() -> None:
    all_signal = Scenario("all-signal", (A, B, C), sentinel=C, truth=F(2))
    m = synthetic_plan("development", FAMILY, (all_signal,), (SLOT,), 10_000)
    report = reconcile(m, tuple(observe(s, false=True, hit=True) for s in m.studies))
    assert all(b.passes for b in report.strata[0].bounds)
    assert not report.meets_targets


def test_selective_iterator_omission() -> None:
    from typing import cast

    from evals.reference.family import adjust

    m = plan(10000)

    def failed(s: Study) -> Observation:
        rows = cast(
            tuple[Fit, ...],
            iter(Fit(h, None, None, "failed", "SINGULAR") for h in FAMILY.hypotheses()),
        )
        return Observation(s, (Outcome("small", rows),))

    data = tuple(failed(s) if s.stratum == "global" else observe(s, hit=True) for s in m.studies)
    with pytest.raises(ValueError):
        reconcile(m, data)
    with pytest.raises(ValueError):
        adjust(FAMILY, failed(m.studies[0]).outcomes[0].rows, SLOT.allocation_ppb)


def test_reject_nonrepeatable_enrollment_and_outcomes() -> None:
    from typing import cast

    with pytest.raises(ValueError):
        freeze(cast(tuple[Manifest, ...], iter(MANIFESTS)))
    m = plan(1)
    first, last = map(observe, m.studies)
    for broken in (
        replace(first, outcomes=cast(tuple[Outcome, ...], iter(first.outcomes))),
        replace(
            first,
            outcomes=(
                replace(
                    first.outcomes[0], rows=cast(tuple[Fit, ...], list(first.outcomes[0].rows))
                ),
            ),
        ),
    ):
        with pytest.raises(ValueError):
            reconcile(m, (broken, last))
    with pytest.raises(ValueError):
        reconcile(m, cast(tuple[Observation, ...], iter((first, last))))


def test_conditional_denominators_distinguish_equal_ratios() -> None:
    m = plan(4, intervals=True)

    def observed(s: Study, present: bool) -> Observation:
        obs = observe(s)
        slot = obs.outcomes[0]
        fit = replace(slot.rows[2], interval=(F(4), F(5)) if present else None)
        return Observation(s, (replace(slot, rows=(*slot.rows[:2], fit)),))

    one = tuple(observed(s, i == 4) for i, s in enumerate(m.studies))
    four = tuple(observed(s, i >= 4) for i, s in enumerate(m.studies))
    r1, r4 = reconcile(m, one), reconcile(m, four)
    a, b = r1.strata[1], r4.strata[1]
    assert a.conditional_coverage == b.conditional_coverage == 0
    assert a.bounds[3] == b.bounds[3] and a.bounds[3].denominator == 4
    with pytest.raises(ValueError):
        verify_report(m, one, r4)
    assert (a.intervals_observed, a.intervals_covered, a.intervals_missing) == (1, 0, 3)
    assert (b.intervals_observed, b.intervals_covered, b.intervals_missing) == (4, 0, 0)
    with pytest.raises(ValueError):
        verify_report(m, four, replace(r4, strata=(r4.strata[0], replace(b, bias_denominator=1))))
    assert (b.bias_sum, b.bias_denominator, b.estimates_missing) == (F(4), 4, 0)
    assert r1.strata[0].intervals_missing is None


def narrow_fraction() -> F:
    from typing import cast

    import numpy as np

    return F(cast(int, np.int64(2**62)), cast(int, np.int64(2**63 - 1)))


def test_fixed_width_fraction_cannot_manufacture_power() -> None:
    import numpy as np
    from evals.reference.family import adjust

    m = plan(10_000)
    native = F(2**62, 2**63 - 1)

    def screen(p: F) -> tuple[Observation, ...]:
        rows = (Fit(A, F(1), F(0)), Fit(B, F(1), F(0)), Fit(C, p, F(2)))
        return tuple(
            observe(s) if s.stratum == "global" else Observation(s, (Outcome("small", rows),))
            for s in m.studies
        )

    clean = screen(native)
    decision = adjust(FAMILY, clean[-1].outcomes[0].rows, SLOT.allocation_ppb)[2]
    assert decision.q == decision.holm == 1 and not decision.reject
    report = reconcile(m, clean)
    assert report.strata[1].bounds[2].numerator == 0 and not report.meets_targets
    with np.errstate(over="raise"), pytest.raises(ValueError, match="INVALID_RESULT"):
        reconcile(m, screen(narrow_fraction()))


def test_fixed_width_fraction_boundaries() -> None:
    from evals.reference.family import adjust
    from evals.reference.randomization import Law, Pair

    bad = narrow_fraction()
    rows = observe(plan(1).studies[0]).outcomes[0].rows
    for fit in (
        replace(rows[0], p=bad),
        replace(rows[0], estimate=bad),
        replace(rows[0], interval=(bad, F(1))),
        replace(rows[0], interval=(F(0), bad)),
    ):
        with pytest.raises(ValueError):
            adjust(FAMILY, (fit, *rows[1:]), SLOT.allocation_ppb)
    with pytest.raises(ValueError):
        synthetic_plan("development", FAMILY, (GLOBAL, replace(PARTIAL, truth=bad)), (SLOT,), 1)
    with pytest.raises(ValueError):
        Law((Pair("x", "a", "b", bad), Pair("y", "c", "d"))).support()
