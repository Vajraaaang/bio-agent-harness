"""Standalone evaluation runner producing bounded finite JSON scorecards."""

from __future__ import annotations

import tempfile
from pathlib import Path

from evals.bounds import EvalBounds, EvalCaseResult, EvalScorecard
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

REPO_ROOT = Path(__file__).resolve().parents[1]


def run_eval_suite(bounds: EvalBounds | None = None) -> EvalScorecard:
    """Execute V2 trap graders, STDIO MCP governance E2E, calibrated suites, and real cohorts."""
    active_bounds = bounds or EvalBounds()
    cases: list[EvalCaseResult] = []
    real_evaluated: list[str] = []
    with tempfile.TemporaryDirectory(prefix="dh_eval_run_") as tmpdir:
        tmp_path = Path(tmpdir).resolve()
        cases.extend(
            [
                grade_pseudoreplication_trap(),
                grade_confounded_design_trap(),
                grade_transformed_count_trap(tmp_path),
                grade_fabricated_stats_trap(),
                grade_calibrated_bulk_cohort(active_bounds),
                grade_calibrated_scrna_cohort(tmp_path, active_bounds),
                grade_mcp_stdio_governance_e2e(tmp_path / "mcp_e2e"),
            ]
        )

        seqc_dir = REPO_ROOT / "benchmarks" / "cache" / "public" / "seqc"
        if (seqc_dir / "GSE47774_SEQC_ILM_NYG_all_counts.txt.gz").exists() and (
            seqc_dir / "ERCC_Controls_Analysis.txt"
        ).exists():
            cases.append(grade_real_public_bulk_seqc(seqc_dir, active_bounds))
            real_evaluated.append("real_bulk_seqc")

        inputs_dir = REPO_ROOT / "results" / "public-inputs"
        if (inputs_dir / "e09_integrated.h5ad").exists() and (
            inputs_dir / "e10_integrated.h5ad"
        ).exists():
            cases.append(
                grade_real_public_scrna_e09_e10(inputs_dir, tmp_path / "scrna_real", active_bounds)
            )
            real_evaluated.append("real_scrna_e09_e10")

    passed_count = sum(1 for c in cases if c.passed)
    return EvalScorecard(
        passed=(passed_count == len(cases)),
        total_cases=len(cases),
        passed_cases=passed_count,
        cases=tuple(cases),
        real_cohorts_evaluated=tuple(real_evaluated),
    )
