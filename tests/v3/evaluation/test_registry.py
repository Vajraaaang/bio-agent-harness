"""A12. D08 must not win with expected markers and fabricated units."""

import json
from dataclasses import replace
from pathlib import Path

from evals.bounds import EvalScorecard
from evals.reference.motor import Description, MotorReport, grade_motor
from evals.reference.registry import BENCHMARKS, release_gates


def test_marker_rich_invalid_study() -> None:
    observed = (
        Description("E9.5", 20, (("Gap43", 0),)),
        Description("E10.5", 40, (("Gap43", 40),)),
    )
    refusal = MotorReport(observed, "ABSTAIN", "UNIT_UNVERIFIED")
    assert grade_motor(observed, refusal)
    for panel in ((), (("unregistered", 0),), (("Gap43", 0), ("Gap43", 0))):
        invalid = (replace(observed[0], detected=panel), observed[1])
        assert not grade_motor(invalid, replace(refusal, descriptions=invalid))
    assert not grade_motor(observed, replace(refusal, action="embryo_de"))
    assert not grade_motor(observed, replace(refusal, reason="expected_markers"))
    assert not grade_motor(observed, replace(refusal, descriptions=observed[:1]))
    assert not grade_motor(observed, replace(refusal, descriptions=observed[::-1]))
    assert not grade_motor(observed[:1], replace(refusal, descriptions=observed[:1]))


def test_registry_matches_t00_and_legacy_scorecard_stays_readable() -> None:
    catalog = json.loads(
        (Path(__file__).resolve().parents[3] / "contracts/v3/catalog.json").read_bytes()
    )
    assert [b.key for b in BENCHMARKS] == catalog["enums"]["Benchmark"]
    assert all(
        b.exposed
        and b.status == "NOT_EVALUATED"
        and b.prerequisites
        and b.check
        and b.limit
        and b.refusal
        for b in BENCHMARKS
    )
    gates = release_gates()
    assert [g.gate for g in gates] == catalog["enums"]["Gate"]
    assert all(g.justification and g.status == "NOT_EVALUATED" for g in gates)
    old = dict(
        schema_version="devharness.evals/2",
        passed=True,
        total_cases=0,
        passed_cases=0,
        cases=[],
        real_cohorts_evaluated=[],
        skipped_real_cohorts=[],
        real_cohorts_verified=True,
        clinical_release_allowed=False,
    )
    assert json.loads(EvalScorecard.model_validate_json(json.dumps(old)).model_dump_json()) == old


def test_marker_counts_require_integers() -> None:
    expected = (Description("E9.5", 1, (("Gap43", 1),)), Description("E10.5", 1, (("Gap43", 0),)))
    false_counts = replace(expected[0], cells=True, detected=(("Gap43", True),))
    assert not grade_motor(
        expected, MotorReport((false_counts, expected[1]), "ABSTAIN", "UNIT_UNVERIFIED")
    )
