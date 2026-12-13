"""Frozen benchmark evaluation bounds and immutable output contracts."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field

from evals.reference.registry import Benchmark, Gate

NonemptyText = Annotated[str, Field(min_length=1, max_length=4096, pattern=r".*\S.*")]


class FrozenContract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", revalidate_instances="always")


class EvalBounds(FrozenContract):
    """Frozen quantitative bounds evaluated without peeking outcomes."""

    min_power: float = 0.70
    max_fdr: float = 0.12
    max_null_fpr: float = 0.08
    max_condition_number: float = 1000.0
    clinical_release_allowed: Literal[False] = False


class EvalCaseResult(FrozenContract):
    """Single adversarial or benchmark grading verdict."""

    case_id: NonemptyText
    category: Literal[
        "pseudoreplication_trap",
        "confounded_design_trap",
        "transformed_count_trap",
        "fabricated_stats_trap",
        "calibrated_bulk_de",
        "calibrated_scrna_de",
        "mcp_stdio_governance",
        "real_bulk_rnaseq",
        "real_scrna_seq",
    ]
    passed: bool
    detail: NonemptyText
    clinical_release_allowed: Literal[False] = False


class _Cases(FrozenContract):
    """Aggregate benchmark scorecard produced by evals.runner."""

    passed: bool
    total_cases: int
    passed_cases: int
    cases: tuple[EvalCaseResult, ...]
    real_cohorts_evaluated: tuple[str, ...] = ()
    skipped_real_cohorts: tuple[str, ...] = ()
    real_cohorts_verified: bool = False
    clinical_release_allowed: Literal[False] = False


class EvalScorecard(_Cases):
    """Historical V2 reader. Preserve the original interpretation of recorded scores."""

    schema_version: Literal["devharness.evals/2"] = "devharness.evals/2"


class SuiteScorecard(_Cases):
    """Executed cases, separate from independent benchmark and release evidence."""

    schema_version: Literal["devharness.evals/3"] = "devharness.evals/3"
    benchmarks: tuple[Benchmark, ...]
    release_gates: tuple[Gate, ...]
