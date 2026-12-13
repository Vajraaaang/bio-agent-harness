"""In-process inputs must not choose their own equality or numeric semantics."""

from dataclasses import replace
from fractions import Fraction as F
from typing import Any, cast

import numpy as np
import pytest
from evals.bounds import MotorStage
from evals.reference.design import realign
from evals.reference.eligibility import CASE
from evals.reference.family import Fit, adjust
from evals.reference.motor import Description, MotorReport, grade_motor
from evals.reference.randomization import Pipeline, enumerate_null
from evals.reference.trials import Observation, Outcome, reconcile

from .test_trials import FAMILY, SLOT, A, B, C, observe, plan


class Status(str):
    def __ne__(self, other: object) -> bool:
        return False


class Trap(str):
    def __bool__(self) -> bool:
        raise AssertionError("truth called before validation")

    def __eq__(self, other: object) -> bool:
        raise AssertionError("equality called before validation")

    def __ne__(self, other: object) -> bool:
        raise AssertionError("inequality called before validation")


def test_unavailable_sentinel_never_earns_power() -> None:
    m = plan(10_000)
    null = (Fit(A, F(1), F(0)), Fit(B, F(1), F(0)))

    def trials(sentinel: Fit) -> tuple[Observation, ...]:
        return tuple(
            observe(s)
            if s.stratum == "global"
            else Observation(s, (Outcome("small", (*null, sentinel)),))
            for s in m.studies
        )

    with pytest.raises(ValueError, match="INVALID_RESULT"):
        reconcile(m, trials(Fit(C, F(1, 1024), F(2), Status("unavailable"))))
    valid = reconcile(m, trials(Fit(C, None, None, "unavailable", "MISSING_MEASUREMENT")))
    partial = valid.strata[1]
    assert (partial.missing_fits, partial.no_calls, partial.bounds[2].numerator) == (
        10000,
        10000,
        0,
    )
    assert not valid.meets_targets


@pytest.mark.parametrize(
    "bad",
    [
        Status("unavailable"),
        Trap("estimated"),
        np.ma.masked,
        np.str_("estimated"),
        True,
        [],
        {},
        None,
        " ",
        1,
    ],
)
def test_fit_status_and_reason_before_dispatch(bad: Any) -> None:
    rows = (Fit(A, F(1), F(0)), Fit(B, F(1), F(0)))
    for fit in (Fit(C, F(1, 1024), F(2), bad), Fit(C, None, None, "failed", bad)):
        with pytest.raises(ValueError, match="INVALID_RESULT"):
            adjust(FAMILY, (*rows, fit), SLOT.allocation_ppb)


@pytest.mark.parametrize("bad", [" ", True, 1, [], None, np.ma.masked, Trap("timeout"), "\t"])
def test_slot_reason_and_status_are_native(bad: Any) -> None:
    m = plan(1)
    first, last = m.studies
    for out in (
        Outcome("small", (), "failure", bad),
        Outcome("small", (), "abstain", bad),
        Outcome("small", (), bad, "timeout"),
    ):
        with pytest.raises(ValueError, match="INVALID_RESULT"):
            reconcile(m, (Observation(first, (out,)), observe(last)))


def test_standalone_motor_panel_and_counts() -> None:
    first = Description("E9.5", 2, (("Gap43", 0), ("Ina", 2)))
    second = replace(first, stage="E10.5")

    def grade(value: Any) -> bool:
        return grade_motor(value, MotorReport(value, "ABSTAIN", "UNIT_UNVERIFIED"))

    assert grade((first, second))
    for bad in (
        first.detected[::-1],
        list(first.detected),
        (["Gap43", 0],),
        (("Gap43",),),
        ((Trap("Gap43"), 1),),
        (("Gap43", np.ma.masked),),
        np.ma.masked,
        None,
    ):
        assert not grade((replace(first, detected=cast(Any, bad)), second))
    for cells in (True, 2**53, np.int64(2), np.ma.masked):
        assert not grade((replace(first, cells=cast(Any, cells)), second))
    assert not grade([first, second])


def test_mask_and_matrix_types() -> None:
    case = CASE
    ref = enumerate_null(case.law, case.x, Pipeline("gene"), case.assignment)
    for mask in (True, 0.0, np.int64(0), np.ma.masked, -1, 256):
        point = replace(ref.support[0], mask=cast(Any, mask))
        with pytest.raises(ValueError):
            replace(ref, support=(point, *ref.support[1:])).finite(seed=1, draws=2)
    for flag in (1, np.bool_(True), np.ma.masked):
        with pytest.raises(ValueError):
            enumerate_null(
                case.law, case.x, Pipeline("gene", randomized=cast(Any, flag)), case.assignment
            )
    for value in (True, -1, 2**64, np.ma.masked, np.int64(1)):
        x = replace(case.x, values=((cast(Any, value),), *case.x.values[1:]))
        with pytest.raises(ValueError):
            realign(x, x.keys, x.features)


def test_invalid_summary_denominators_and_booleans() -> None:
    m = plan(2, intervals=True)
    result = reconcile(m, tuple(observe(s, interval=s.stratum == "partial") for s in m.studies))
    part = result.strata[1]
    for bad in (True, 0, -1, 2.0, np.int64(2), np.ma.masked):
        with pytest.raises(ValueError):
            _ = replace(part, trials=cast(Any, bad)).no_call_rate
        with pytest.raises(ValueError):
            _ = replace(part.bounds[0], denominator=cast(Any, bad)).passes
    with pytest.raises(ValueError):
        _ = replace(part, intervals_observed=False).conditional_coverage
    with pytest.raises(ValueError):
        _ = replace(part, bias_denominator=False).bias
    with pytest.raises(ValueError):
        _ = replace(result, clinical_release_allowed=cast(Any, 0)).meets_targets
    with pytest.raises(ValueError):
        _ = replace(part.bounds[0], upper=cast(Any, False)).passes


@pytest.mark.parametrize("bad", [np.int64(2), True, np.ma.masked, 2.0])
def test_stage_rejects_coerced_native_counts(bad: Any) -> None:
    with pytest.raises(ValueError):
        MotorStage(stage="E9.5", status="VERIFIED", cells=bad, detected=(("Gap43", 1),))


@pytest.mark.parametrize(
    "params",
    [
        {"stage": Status("E9.5")},
        {"status": Status("VERIFIED")},
        {"cells": 2.0},
        {"detected": ((Status("Gap43"), 1),)},
        {"detected": (("Gap43", True),)},
    ],
)
def test_stage_does_not_coerce_in_process_scalars(params: dict[str, Any]) -> None:
    values: dict[str, Any] = dict(
        stage="E9.5", status="VERIFIED", cells=2, detected=(("Gap43", 1),)
    )
    with pytest.raises(ValueError):
        MotorStage(**(values | params))


def test_validate_attempt_and_manifest_before_arithmetic() -> None:
    m = plan(1)
    data = tuple(observe(s) for s in m.studies)
    for bad in (True, np.ma.masked, np.int64(1), 1.0, "1"):
        with pytest.raises(ValueError):
            reconcile(replace(m, attempt=cast(Any, bad)), data)
        with pytest.raises(ValueError):
            _ = replace(m, attempt=cast(Any, bad)).error_per_bound
        with pytest.raises(ValueError):
            reconcile(replace(m, trials_per_stratum=cast(Any, bad)), data)
    with pytest.raises(ValueError):
        reconcile(replace(m, phase=Trap("calibration")), data)
    with pytest.raises(ValueError):
        reconcile(replace(m, coverage_control=cast(Any, 0)), data)


def test_canonical_failure_and_abstention_preserve_denominators() -> None:
    m = plan(2)
    data = tuple(
        Observation(
            s, (Outcome("small", (), "failure" if i % 2 else "abstain", "documented reason"),)
        )
        for i, s in enumerate(m.studies)
    )
    report = reconcile(m, data)
    assert not report.meets_targets
    for group in report.strata:
        assert (group.trials, group.failures, group.no_calls, group.missing_fits) == (2, 1, 2, 6)
        assert group.bounds[-1].numerator == 1 and group.bounds[-1].denominator == 2


def test_config_and_summary_boundaries() -> None:
    from evals.bounds import EvalBounds

    for value in (
        np.float64(0.5),
        np.ma.masked,
        True,
        "0.9",
        float("inf"),
        float("nan"),
        -0.1,
        1.1,
    ):
        with pytest.raises(ValueError):
            EvalBounds(min_power=cast(Any, value))
    with pytest.raises(ValueError):
        EvalBounds(clinical_release_allowed=cast(Any, 0))
    m = plan(1)
    report = reconcile(m, tuple(observe(s) for s in m.studies))
    bound = report.strata[0].bounds[0]
    for bad in (
        replace(bound, metric=Trap("program")),
        replace(bound, numerator=True),
        replace(bound, lower=cast(Any, np.ma.masked)),
        replace(bound, upper=float("nan")),
        replace(bound, spec=replace(bound.spec, side=cast(Any, Trap("upper")))),
    ):
        with pytest.raises(ValueError, match="INVALID_RESULT"):
            _ = bad.passes


def test_all_supported_reason_codes_and_missing_fields() -> None:
    for status, reasons in (
        ("failed", ("SINGULAR", "NONCONVERGENCE", "BUDGET_EXHAUSTED", "UNSUPPORTED")),
        ("filtered", ("FILTERED",)),
        ("unavailable", ("UNAVAILABLE", "MISSING_POPULATION", "MISSING_MEASUREMENT")),
    ):
        for reason in reasons:
            fit = Fit(C, None, None, status, reason)
            assert fit.padded() == 1
            for bad in (
                replace(fit, p=F(1)),
                replace(fit, estimate=F(0)),
                replace(fit, reason=None),
                replace(fit, reason=Status(reason)),
                replace(fit, status=Status(status)),
            ):
                with pytest.raises(ValueError, match="INVALID_RESULT"):
                    bad.padded()
