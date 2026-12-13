"""Standalone V2 software suite and independent T05 references, never packaged."""

from pathlib import Path

from evals.bounds import EvalBounds, EvalCaseResult, EvalScorecard, SuiteScorecard

__all__ = ["EvalBounds", "EvalCaseResult", "EvalScorecard", "SuiteScorecard", "run_eval_suite"]


def run_eval_suite(
    bounds: EvalBounds | None = None, *, repo_root: Path | None = None
) -> SuiteScorecard:
    """Keep the V2 invocation path out of independent reference imports."""
    from evals.runner import run_eval_suite as execute

    return execute(bounds, repo_root=repo_root)
