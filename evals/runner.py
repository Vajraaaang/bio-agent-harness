"""Standalone evaluation runner producing bounded finite JSON scorecards."""

from __future__ import annotations

import tempfile
from pathlib import Path

from evals.bounds import EvalBounds, EvalScorecard
from evals.graders import (
    grade_calibrated_bulk_cohort,
    grade_confounded_design_trap,
    grade_fabricated_stats_trap,
    grade_pseudoreplication_trap,
    grade_transformed_count_trap,
)


def run_eval_suite(bounds: EvalBounds | None = None) -> EvalScorecard:
    """Execute all V2 adversarial trap graders and calibrated DE benchmark checks."""
    active_bounds = bounds or EvalBounds()
    with tempfile.TemporaryDirectory(prefix="dh_eval_run_") as tmpdir:
        cases = (
            grade_pseudoreplication_trap(),
            grade_confounded_design_trap(),
            grade_transformed_count_trap(Path(tmpdir).resolve()),
            grade_fabricated_stats_trap(),
            grade_calibrated_bulk_cohort(active_bounds),
        )
    passed_count = sum(1 for c in cases if c.passed)
    return EvalScorecard(
        passed=(passed_count == len(cases)),
        total_cases=len(cases),
        passed_cases=passed_count,
        cases=cases,
    )
