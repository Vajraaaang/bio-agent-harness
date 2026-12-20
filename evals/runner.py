"""Standalone evaluation runner producing bounded finite JSON scorecards."""

from __future__ import annotations

import tempfile
from collections.abc import Callable
from pathlib import Path

from evals.bounds import _REQUIRED, EvalBounds, EvalCaseResult, SuiteScorecard
from evals.graders import (
    grade_calibrated_bulk_cohort,
    grade_calibrated_scrna_cohort,
    grade_confounded_design_trap,
    grade_fabricated_stats_trap,
    grade_mcp_stdio_governance_e2e,
    grade_pseudoreplication_trap,
    grade_real_public_bulk_seqc,
    grade_real_public_scrna_e09_e10,
    grade_transformed_count_trap,
)
from evals.reference.motor import STAGES
from evals.reference.registry import BENCHMARKS, release_gates

REPO_ROOT = Path(__file__).resolve().parents[1]


def run_eval_suite(
    bounds: EvalBounds | None = None, *, repo_root: Path | None = None
) -> SuiteScorecard:
    """Execute V2 trap graders, STDIO MCP governance E2E, calibrated suites, and real cohorts."""
    if bounds is not None and type(bounds) is not EvalBounds:
        raise ValueError("INVALID_SCHEMA")
    active_bounds = EvalBounds() if bounds is None else EvalBounds.model_validate(bounds)
    root = repo_root or REPO_ROOT
    cases: list[EvalCaseResult] = []
    attempted: list[str] = []
    real_evaluated: list[str] = []
    skipped_real: list[str] = []
    with tempfile.TemporaryDirectory(prefix="dh_eval_run_") as tmpdir:
        tmp_path = Path(tmpdir).resolve()
        checks: tuple[Callable[[], EvalCaseResult], ...] = (
            grade_pseudoreplication_trap,
            grade_confounded_design_trap,
            lambda: grade_transformed_count_trap(tmp_path),
            grade_fabricated_stats_trap,
            lambda: grade_calibrated_bulk_cohort(active_bounds),
            lambda: grade_calibrated_scrna_cohort(tmp_path, active_bounds),
            lambda: grade_mcp_stdio_governance_e2e(tmp_path / "mcp_e2e"),
        )
        for (case_id, category), check in zip(_REQUIRED, checks, strict=True):
            try:
                result = check()
            except Exception as error:
                # A failed grader cannot remove itself or later cases from the scorecard.
                # Preserve the failure class without exposing private inputs or paths.
                result = EvalCaseResult.model_validate(
                    dict(
                        case_id=case_id,
                        category=category,
                        passed=False,
                        detail=f"Grader failed at {type(error).__name__}",
                    )
                )
            cases.append(result)

        seqc_dir = root / "benchmarks" / "cache" / "public" / "seqc"
        if (seqc_dir / "GSE47774_SEQC_ILM_NYG_all_counts.txt.gz").exists() and (
            seqc_dir / "ERCC_Controls_Analysis.txt"
        ).exists():
            attempted.append("real_bulk_seqc")
            cases.append(grade_real_public_bulk_seqc(seqc_dir, active_bounds))
            real_evaluated.append("real_bulk_seqc")
        else:
            skipped_real.append("real_bulk_seqc")

        inputs_dir = root / "results" / "public-inputs"
        if any((inputs_dir / name).exists() for _, name in STAGES):
            attempted.append("real_scrna_e09_e10")
            motor = grade_real_public_scrna_e09_e10(
                inputs_dir, tmp_path / "scrna_real", active_bounds
            )
            cases.append(motor)
            if motor.assessment == "NOT_EVALUATED":
                skipped_real.append("real_scrna_e09_e10")
            else:
                real_evaluated.append("real_scrna_e09_e10")
        else:
            skipped_real.append("real_scrna_e09_e10")

    passed_count = sum(1 for c in cases if c.passed)
    return SuiteScorecard(
        passed=(passed_count == len(cases)),
        total_cases=len(cases),
        passed_cases=passed_count,
        cases=tuple(cases),
        real_cohorts_attempted=tuple(attempted),
        real_cohorts_evaluated=tuple(real_evaluated),
        skipped_real_cohorts=tuple(skipped_real),
        # A public description can pass without an independently verified embryo map.
        real_cohorts_verified=False,
        benchmarks=BENCHMARKS,
        release_gates=release_gates(),
    )
