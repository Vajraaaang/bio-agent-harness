"""Versioned wire contracts for prospective, study-level research evaluation."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, JsonValue, StringConstraints

Name = Annotated[
    str, StringConstraints(strip_whitespace=True, min_length=1, max_length=512)
]
Digest = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
Card = Literal[1, 2, 3, 4, 5, 6]
Tier = Literal["standard", "small_team", "solo"]
Mode = Literal["software_fixture", "locked_qualification"]
Claim = Literal[
    "none",
    "L1_execution_verified",
    "L2_statistically_calibrated",
    "L3_scientifically_supported",
    "uncalibrated_L1",
    "unmeasured",
]


class Record(BaseModel):
    model_config = ConfigDict(
        extra="forbid", strict=True, allow_inf_nan=False, frozen=True
    )


class Governance(Record):
    tier: Tier
    roles: dict[Name, list[Name]]
    truth_readers: list[Name]
    participants: list[Name]
    requested_level: Literal["L1", "L2", "L3"]


class DeltaClaim(Record):
    endpoint: Name
    card: Card
    kind: Literal["confirmatory", "nominal"]
    delta: float | None


class Bound(Record):
    method: Name
    n: Annotated[int, Field(gt=0)]
    mean: Annotated[float, Field(ge=0, le=1)]
    upper: Annotated[float, Field(ge=0, le=1)]
    delta: Annotated[float, Field(gt=0, lt=1)]


class Cell(Record):
    axis_a: Name
    axis_b: Name


class Assignment(Record):
    assignment_id: Name
    study_id: Name
    arm: Name
    attempt_ids: list[Name]


class AdmissionPolicy(Record):
    format: Literal["devbench.six-scorecard-policy/1"]
    mode: Mode
    governance: Governance
    protocol: dict[str, JsonValue]
    controls: dict[str, JsonValue]
    claims: list[DeltaClaim]
    assignments: list[Assignment]
    axes_a: list[Name]
    axes_b: list[Name]
    # Prospective designs bind each card’s opportunities and thresholds.
    designs: dict[str, dict[str, JsonValue]]


class CardInput(Record):
    mode: Mode
    design: dict[str, JsonValue]
    observations: dict[str, JsonValue]


class Stratum(Record):
    cell: Cell
    stratum: Name
    status: Literal["passed", "failed", "unmeasured"]
    metrics: dict[str, JsonValue]
    reasons: list[Name]


class CardResult(Record):
    card: Card
    strata: list[Stratum]


class PanelResult(Record):
    origin: Literal["human_expert_panel", "unverified"]
    mode: Mode
    reviewers: list[Name]
    alpha_ordinal: float | None
    alpha_interval: float | None
    quadratic_kappa: float | None
    reliable: bool
    adjudicated: bool


class EnvelopeCell(Record):
    cell: Cell
    claim: Claim
    strata: list[Stratum]


class CapabilityEnvelope(Record):
    format: Literal["devbench.qualified-capability-envelope/1"]
    mode: Mode
    policy_sha256: Digest
    scorecards: list[CardResult]
    cells: list[EnvelopeCell]
    protocol_gates: dict[str, JsonValue] = Field(default_factory=dict)
    burden: dict[str, JsonValue]
    clinical_release_allowed: Literal[False]
    clinically_validated_L4: Literal[False]
