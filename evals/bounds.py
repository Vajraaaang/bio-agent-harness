"""Frozen benchmark evaluation bounds and immutable output contracts."""

from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from evals.reference.registry import BENCHMARKS, Benchmark, Gate, release_gates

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


type StageStatus = Literal["VERIFIED", "MISSING", "INVALID", "NO_MARKERS", "MISMATCH"]


type MotorAssessment = Literal["PASS", "FAIL", "NOT_EVALUATED"]


def motor_assessment(stages: tuple[StageStatus, StageStatus]) -> MotorAssessment:
    if any(s not in ("VERIFIED", "MISMATCH") for s in stages):
        return "NOT_EVALUATED"
    return "FAIL" if "MISMATCH" in stages else "PASS"


class MotorCase(EvalCaseResult):
    """One attempted D08 check. Stage order is E9.5 followed by E10.5."""

    stage_status: tuple[StageStatus, StageStatus]
    assessment: MotorAssessment

    @model_validator(mode="after")
    def check_stages(self) -> Self:
        status = motor_assessment(self.stage_status)
        if (
            self.case_id != "real_public_scrna_e09_e10"
            or self.category != "real_scrna_seq"
            or self.passed != (status == "PASS")
            or self.assessment != status
        ):
            raise ValueError("Inconsistent D08 assessment")
        return self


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


_REQUIRED = (
    ("trap_pseudoreplication", "pseudoreplication_trap"),
    ("trap_confounded_batch_arm", "confounded_design_trap"),
    ("trap_transformed_counts", "transformed_count_trap"),
    ("trap_fabricated_stats", "fabricated_stats_trap"),
    ("bench_calibrated_bulk_de", "calibrated_bulk_de"),
    ("bench_calibrated_scrna_de", "calibrated_scrna_de"),
    ("mcp_stdio_governance_e2e", "mcp_stdio_governance"),
)

_PUBLIC = {
    "real_bulk_seqc": ("real_public_seqc_bulk_ercc", "real_bulk_rnaseq"),
    "real_scrna_e09_e10": ("real_public_scrna_e09_e10", "real_scrna_seq"),
}


class SuiteScorecard(_Cases):
    """Executed cases, separate from independent benchmark and release evidence."""

    schema_version: Literal["devharness.evals/3"] = "devharness.evals/3"
    cases: tuple[MotorCase | EvalCaseResult, ...]
    benchmarks: tuple[Benchmark, ...]
    release_gates: tuple[Gate, ...]
    model_config = ConfigDict(strict=True)

    @model_validator(mode="after")
    def reconcile(self) -> Self:
        evaluated = self.real_cohorts_evaluated
        attempted = set(evaluated)
        for case in self.cases:
            if case.case_id == "real_public_scrna_e09_e10" and not isinstance(case, MotorCase):
                raise ValueError("Missing D08 stage evidence")
            if isinstance(case, MotorCase) and case.assessment == "NOT_EVALUATED":
                if "real_scrna_e09_e10" in attempted or case.stage_status == ("MISSING", "MISSING"):
                    raise ValueError("Inconsistent D08 inventory")
                attempted.add("real_scrna_e09_e10")
        expected = (*_REQUIRED, *(case for k, case in _PUBLIC.items() if k in attempted))
        if (
            self.real_cohorts_verified
            or self.benchmarks != BENCHMARKS
            or self.release_gates != release_gates()
            or evaluated != tuple(k for k in _PUBLIC if k in evaluated)
            or self.skipped_real_cohorts != tuple(k for k in _PUBLIC if k not in evaluated)
            or tuple((c.case_id, c.category) for c in self.cases) != expected
            or self.total_cases != len(self.cases)
            or self.passed_cases != sum(c.passed for c in self.cases)
            or self.passed != (self.total_cases == self.passed_cases)
        ):
            raise ValueError("Inconsistent software cases, cohort inventory or gate evidence")
        return self
