"""Frozen benchmark evaluation bounds and immutable output contracts."""

from __future__ import annotations

from typing import Annotated, Literal, Self

from pydantic import BaseModel, ConfigDict, Field, ValidationInfo, field_validator, model_validator

from evals.reference.comparison import identical
from evals.reference.motor import MARKERS, STAGES, StageName, valid_panel
from evals.reference.registry import BENCHMARKS, Benchmark, Gate, release_gates

NonemptyText = Annotated[str, Field(min_length=1, max_length=4096, pattern=r".*\S.*")]


class FrozenContract(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid", revalidate_instances="always")


class EvalBounds(FrozenContract):
    """Frozen quantitative bounds evaluated without peeking outcomes."""

    model_config = ConfigDict(strict=True, allow_inf_nan=False)
    min_power: float = Field(default=0.70, ge=0, le=1)
    max_fdr: float = Field(default=0.12, ge=0, le=1)
    max_null_fpr: float = Field(default=0.08, ge=0, le=1)
    max_condition_number: float = Field(default=1000.0, gt=0)
    clinical_release_allowed: Literal[False] = False

    @field_validator("*", mode="before")
    @classmethod
    def native_setting(cls, value: object, info: ValidationInfo) -> object:
        required = bool if info.field_name == "clinical_release_allowed" else float
        if type(value) is not required:
            raise ValueError("INVALID_SCHEMA")
        return value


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


def _native_payload(value: object, info: ValidationInfo) -> object:
    """Reject scalar subclasses and noncanonical booleans before V3 parsing."""

    def check(v: object, depth: int) -> object:
        if depth > 10:
            raise ValueError("INVALID_SCHEMA")
        if type(v) is dict:
            fields = {}
            for key, child in v.items():
                if type(key) is not str:
                    raise ValueError("INVALID_SCHEMA")
                if (
                    key
                    in ("passed", "clinical_release_allowed", "real_cohorts_verified", "exposed")
                    and type(child) is not bool
                ):
                    raise ValueError("INVALID_SCHEMA")
                fields[key] = check(child, depth + 1)
            return fields
        if type(v) is tuple or (info.mode == "json" and type(v) is list):
            return tuple(check(child, depth + 1) for child in v)
        if v is not None and not any(
            type(v) is t
            for t in (str, int, bool, MotorStage, MotorCase, EvalCaseResult, Benchmark, Gate)
        ):
            raise ValueError("INVALID_SCHEMA")

        return v

    return check(value, 0)


type StageStatus = Literal["VERIFIED", "MISSING", "INVALID", "NO_MARKERS", "MISMATCH"]


type MotorAssessment = Literal["PASS", "FAIL", "NOT_EVALUATED"]


def motor_assessment(stages: tuple[StageStatus, StageStatus]) -> MotorAssessment:
    if (
        type(stages) is not tuple
        or len(stages) != 2
        or any(
            type(s) is not str
            or s not in ("VERIFIED", "MISSING", "INVALID", "NO_MARKERS", "MISMATCH")
            for s in stages
        )
    ):
        raise ValueError("INVALID_RESULT")
    if any(s not in ("VERIFIED", "MISMATCH") for s in stages):
        return "NOT_EVALUATED"
    return "FAIL" if "MISMATCH" in stages else "PASS"


class MotorStage(FrozenContract):
    """Only a verified stage may contribute counts. A measured zero is explicit."""

    model_config = ConfigDict(strict=True)
    _native = model_validator(mode="before")(_native_payload)
    stage: StageName
    status: StageStatus
    cells: int | None
    detected: tuple[tuple[str, int], ...]

    @model_validator(mode="after")
    def validate_description(self) -> Self:
        if self.status != "VERIFIED":
            if self.cells is not None or self.detected:
                raise ValueError("Unverified D08 counts")
            return self
        if not valid_panel(self.cells, self.detected):
            raise ValueError("Invalid D08 marker identity, order or count")
        return self

    def describe(self) -> str:
        if self.status == "VERIFIED":
            measured = dict(self.detected)
            unavailable = tuple(g for g in MARKERS if g not in measured)
            return f"{self.stage} cells={self.cells} positive={measured} unavailable={unavailable}"
        if self.status == "NO_MARKERS":
            return f"{self.stage} unavailable={MARKERS}"
        return f"{self.stage} {self.status}"


type StagePair = tuple[MotorStage, MotorStage]


def motor_detail(stages: StagePair, assessment: MotorAssessment) -> str:
    return (
        f"{assessment} ABSTAIN embryo DE (UNIT_UNVERIFIED). "
        f"{stages[0].describe()} {stages[1].describe()}"
    )


class MotorCase(EvalCaseResult):
    """One attempted D08 check. Stage order is E9.5 followed by E10.5."""

    model_config = ConfigDict(strict=True)
    _native = model_validator(mode="before")(_native_payload)
    action: Literal["ABSTAIN"]
    reason: Literal["UNIT_UNVERIFIED"]
    stages: StagePair
    stage_status: tuple[StageStatus, StageStatus]
    assessment: MotorAssessment

    @model_validator(mode="after")
    def check_stages(self) -> Self:
        status = motor_assessment(self.stage_status)
        if (
            self.case_id != "real_public_scrna_e09_e10"
            or self.category != "real_scrna_seq"
            or tuple(row.stage for row in self.stages) != tuple(name for name, _ in STAGES)
            or tuple(row.status for row in self.stages) != self.stage_status
            or self.detail != motor_detail(self.stages, status)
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
    real_cohorts_attempted: tuple[str, ...]
    benchmarks: tuple[Benchmark, ...]
    release_gates: tuple[Gate, ...]
    model_config = ConfigDict(strict=True)
    _native = model_validator(mode="before")(_native_payload)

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
            or not identical(BENCHMARKS, self.benchmarks)
            or not identical(release_gates(), self.release_gates)
            or self.real_cohorts_attempted != tuple(k for k in _PUBLIC if k in attempted)
            or evaluated != tuple(k for k in _PUBLIC if k in evaluated)
            or self.skipped_real_cohorts != tuple(k for k in _PUBLIC if k not in evaluated)
            or tuple((c.case_id, c.category) for c in self.cases) != expected
            or self.total_cases != len(self.cases)
            or self.passed_cases != sum(c.passed for c in self.cases)
            or self.passed != (self.total_cases == self.passed_cases)
        ):
            raise ValueError("Inconsistent software cases, cohort inventory or gate evidence")
        return self
