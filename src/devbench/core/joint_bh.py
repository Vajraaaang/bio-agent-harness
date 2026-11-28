"""Prospectively frozen cross-aim inventories and multiplicity adjustments."""

from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import (
    BeforeValidator,
    ConfigDict,
    Field,
    model_serializer,
    model_validator,
)

from ._hashing import canonical_sha256
from .contrast_design import PipelineSpec
from .scientific_types import FrozenContract, Sha256

PlanID = Annotated[str, Field(pattern=r"^[A-Za-z0-9_.:-]{1,128}$")]


# MCP decodes JSON arrays before calling model_validate in strict Python mode.
def _json_array(value: object) -> object:
    return tuple(value) if isinstance(value, list) else value


FeatureID = Annotated[str, Field(min_length=1, max_length=512)]
AnalysisFamily = Literal[
    "B1", "B2", "B3", "B4", "B5", "B6", "B7", "B8", "B9", "B10", "B11", "B12"
]
Procedure = Literal["BH", "BY", "holm", "stageR_OFDR"]
JOINT_BH_INPUT = "joint_bh_unadjusted_parquet"
JOINT_BH_OUTPUT_PREFIX = "joint-bh-pooled-"


class JointBHSpecification(FrozenContract):
    """Compiled inventory binding an operation, its parameters and tested features."""

    model_config = ConfigDict(revalidate_instances="always")

    format: Literal["devbench.joint-member/1"] = "devbench.joint-member/1"
    operation_id: PlanID
    analysis_family: AnalysisFamily
    source_parameters_sha256: Sha256
    output_port: PlanID = "result"
    feature_ids: Annotated[tuple[FeatureID, ...], BeforeValidator(_json_array)] = Field(
        min_length=1, max_length=100_000
    )

    @model_validator(mode="after")
    def distinct_features(self) -> "JointBHSpecification":
        if len(set(self.feature_ids)) != len(self.feature_ids):
            raise ValueError("Joint member feature identities must be unique")
        return self

    @property
    def family_sha256(self) -> str:
        return canonical_sha256(
            {
                "analysis_family": self.analysis_family,
                "feature_ids": list(self.feature_ids),
            }
        )


JointSpecification = JointBHSpecification | PipelineSpec


class JointBHMember(FrozenContract):
    model_config = ConfigDict(revalidate_instances="always")

    aim_id: PlanID
    parameters_sha256: Sha256
    family_sha256: Sha256
    feature_count: int = Field(ge=1, le=100_000)
    step_id: PlanID | None = None
    analysis_family: AnalysisFamily | None = None
    output_port: PlanID | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    source_parameters_sha256: Sha256 | None = Field(
        default=None, exclude_if=lambda value: value is None
    )

    @model_serializer(mode="wrap")
    def retain_legacy_encoding(self, handler):
        data = handler(self)
        if self.analysis_family is None:
            data.pop("analysis_family", None)
        return data

    @classmethod
    def from_pipeline(
        cls,
        aim_id: str,
        specification: PipelineSpec,
        *,
        step_id: str | None = None,
        analysis_family: AnalysisFamily | None = None,
    ) -> "JointBHMember":
        specification = PipelineSpec.model_validate(specification)
        if analysis_family is not None and analysis_family != "B1":
            raise ValueError("Bulk pipeline requires analysis family B1")
        return cls(
            aim_id=aim_id,
            parameters_sha256=canonical_sha256(specification.model_dump(mode="json")),
            family_sha256=canonical_sha256(
                specification.family.model_dump(mode="json")
            ),
            feature_count=len(specification.family.feature_ids),
            step_id=step_id,
            analysis_family=analysis_family,
        )

    @classmethod
    def from_specification(
        cls,
        aim_id: str,
        specification: JointSpecification,
        *,
        step_id: str | None = None,
        analysis_family: AnalysisFamily | None = None,
    ) -> "JointBHMember":
        if isinstance(specification, PipelineSpec):
            return cls.from_pipeline(
                aim_id, specification, step_id=step_id, analysis_family=analysis_family
            )
        specification = JointBHSpecification.model_validate(specification)
        if (
            analysis_family is not None
            and analysis_family != specification.analysis_family
        ):
            raise ValueError("Joint member differs from its compiled analysis family")
        return cls(
            aim_id=aim_id,
            step_id=step_id,
            analysis_family=specification.analysis_family,
            output_port=specification.output_port,
            source_parameters_sha256=specification.source_parameters_sha256,
            parameters_sha256=canonical_sha256(specification.model_dump(mode="json")),
            family_sha256=specification.family_sha256,
            feature_count=len(specification.feature_ids),
        )


class JointBHFitScope(FrozenContract):
    family_id: PlanID
    plan_sha256: Sha256
    member: JointBHMember


class JointBHHypothesis(FrozenContract):
    aim_id: PlanID
    feature_id: FeatureID


class JointBHParent(FrozenContract):
    parent_id: PlanID
    omnibus: JointBHHypothesis
    children: Annotated[tuple[JointBHHypothesis, ...], BeforeValidator(_json_array)] = (
        Field(min_length=1, max_length=100_000)
    )


class JointBHPlan(FrozenContract):
    model_config = ConfigDict(revalidate_instances="always")

    format: Literal["devbench.thesis-joint-bh/1", "devbench.thesis-joint-bh/2"] = (
        "devbench.thesis-joint-bh/1"
    )
    family_id: PlanID
    fdr: float = Field(gt=0, lt=1)
    members: Annotated[tuple[JointBHMember, ...], BeforeValidator(_json_array)] = Field(
        min_length=2, max_length=256
    )
    dependence: Literal[
        "independence", "positive_regression_dependence", "arbitrary_or_negative"
    ]
    dependence_rationale: str = Field(min_length=1, max_length=2048)
    procedure: Procedure | None = None
    parents: (
        Annotated[tuple[JointBHParent, ...], BeforeValidator(_json_array)] | None
    ) = Field(default=None, min_length=1)

    @model_serializer(mode="wrap")
    def retain_legacy_encoding(self, handler):
        data = handler(self)
        if self.procedure is None:
            data.pop("procedure", None)
        if self.parents is None:
            data.pop("parents", None)
        return data

    @model_validator(mode="after")
    def canonical_members(self) -> "JointBHPlan":
        steps = {member.step_id for member in self.members}
        if (
            len(set(self.aim_ids)) != len(self.members)
            or len({member.parameters_sha256 for member in self.members})
            != len(self.members)
            or not self.dependence_rationale.strip()
        ):
            raise ValueError("Joint BH requires distinct aims and planned analyses")
        if steps != {None} and (None in steps or len(steps) != len(self.members)):
            raise ValueError("Joint BH requires a distinct frozen step for each aim")
        if self.format == "devbench.thesis-joint-bh/1":
            if (
                self.procedure is not None
                or self.parents is not None
                or self.dependence == "arbitrary_or_negative"
                or len(self.members) > 32
                or any(
                    m.analysis_family is not None
                    or m.output_port is not None
                    or m.source_parameters_sha256 is not None
                    for m in self.members
                )
            ):
                raise ValueError("Invalid legacy joint BH declaration")
        else:
            if self.procedure is None or any(
                m.analysis_family is None or m.step_id is None for m in self.members
            ):
                raise ValueError(
                    "A v2 plan requires a procedure, analysis family and frozen step"
                )
            if self.procedure == "BH" and self.dependence == "arbitrary_or_negative":
                raise ValueError(
                    "Arbitrary or negative dependence requires BY for FDR control"
                )
            if (
                self.procedure == "holm"
                and sum(m.feature_count for m in self.members) > 20
            ):
                raise ValueError(
                    "Primary Holm panels are limited to 20 attempted hypotheses"
                )
            if (self.procedure == "stageR_OFDR") != (self.parents is not None):
                raise ValueError(
                    "Only stageR_OFDR requires a prespecified parent hierarchy"
                )
            if self.parents is not None:
                self._check_hierarchy()
        object.__setattr__(
            self, "members", tuple(sorted(self.members, key=lambda item: item.aim_id))
        )
        return self

    def _check_hierarchy(self) -> None:
        assert self.parents is not None
        if len({p.parent_id for p in self.parents}) != len(self.parents):
            raise ValueError("Parent identities must be unique")
        rows = [
            row for parent in self.parents for row in (parent.omnibus, *parent.children)
        ]
        if len(set(rows)) != len(rows) or Counter(r.aim_id for r in rows) != {
            m.aim_id: m.feature_count for m in self.members
        }:
            raise ValueError(
                "Each attempted row must have exactly one parent or child role"
            )

    @property
    def aim_ids(self) -> tuple[str, ...]:
        return tuple(member.aim_id for member in self.members)

    def sha256(self) -> str:
        return canonical_sha256(self.model_dump(mode="json", exclude_none=True))


@dataclass(frozen=True, slots=True)
class JointBHRow:
    gene_id: str
    p_value: float | None
    q_value: float | None


def adjust_joint_bh(
    plan: JointBHPlan,
    *,
    specifications: Mapping[str, JointSpecification],
    measurements: Mapping[str, Sequence[tuple[str, float | None]]],
) -> dict[str, tuple[JointBHRow, ...]]:
    """Adjust every attempted row, after checking its frozen parameters and order."""
    plan = JointBHPlan.model_validate(plan)
    if set(plan.aim_ids) != specifications.keys() or (
        specifications.keys() != measurements.keys()
    ):
        raise ValueError("Every frozen aim must supply its complete attempted family")
    probabilities = []
    for member in plan.members:
        spec = specifications[member.aim_id]
        rows = measurements[member.aim_id]
        planned = JointBHMember.from_specification(
            member.aim_id,
            spec,
            step_id=member.step_id,
            analysis_family=member.analysis_family,
        )
        features = (
            spec.family.feature_ids
            if isinstance(spec, PipelineSpec)
            else spec.feature_ids
        )
        if planned != member or tuple(gene for gene, _ in rows) != features:
            raise ValueError("Measurements differ from the frozen ordered family")
        probabilities.extend(_arithmetic_probabilities(rows))
    if plan.procedure == "stageR_OFDR":
        adjusted = _two_stage(plan, measurements, probabilities)
    else:
        adjusted = _adjust_flat(probabilities, plan.procedure or "BH")
    ordered = iter(adjusted)
    return {
        aim_id: _project_rows(measurements[aim_id], ordered) for aim_id in plan.aim_ids
    }


def _adjust_flat(probabilities: list[float], method: str) -> list[float]:
    import numpy as np
    from scipy.stats import false_discovery_control

    if method in {"BH", "BY"}:
        return list(
            map(
                float,
                false_discovery_control(
                    np.asarray(probabilities, dtype=float), method=method.lower()
                ),
            )
        )
    if method != "holm":
        raise ValueError("Unknown flat multiplicity procedure")
    total = len(probabilities)
    result = [0.0] * total
    previous = 0.0
    for rank, index in enumerate(sorted(range(total), key=probabilities.__getitem__)):
        previous = min(1.0, max(previous, (total - rank) * probabilities[index]))
        result[index] = previous
    return result


def _two_stage(
    plan: JointBHPlan,
    measurements: Mapping[str, Sequence[tuple[str, float | None]]],
    probabilities: list[float],
) -> list[float]:
    assert plan.parents is not None
    positions = {
        row: index
        for index, row in enumerate(
            (aim, feature) for aim in plan.aim_ids for feature, _ in measurements[aim]
        )
    }

    def position(ref: JointBHHypothesis) -> int:
        try:
            return positions[ref.aim_id, ref.feature_id]
        except KeyError as error:
            raise ValueError(
                "Hierarchy differs from the frozen ordered family"
            ) from error

    omnibus = [position(parent.omnibus) for parent in plan.parents]
    screen = "BY" if plan.dependence == "arbitrary_or_negative" else "BH"
    parent_q = _adjust_flat([probabilities[i] for i in omnibus], screen)
    selected = sum(q <= plan.fdr for q in parent_q)
    total = len(plan.parents)
    adjusted = [1.0] * len(probabilities)
    for parent, own, q in zip(plan.parents, omnibus, parent_q, strict=True):
        adjusted[own] = q
        children = [position(child) for child in parent.children]
        if q <= plan.fdr:
            within = _adjust_flat([probabilities[i] for i in children], "holm")
            for i, adjusted_child in zip(children, within, strict=True):
                adjusted[i] = max(q, min(1.0, adjusted_child * total / selected))
    return adjusted


def _arithmetic_probabilities(
    rows: Sequence[tuple[str, float | None]],
) -> list[float]:
    values = []
    for _, p in rows:
        if p is None:
            values.append(1.0)
        elif type(p) in (int, float) and 0 <= p <= 1:
            values.append(float(p))
        else:
            raise ValueError("Joint BH probabilities must be finite or null")
    return values


def _project_rows(
    rows: Sequence[tuple[str, float | None]],
    adjusted: Iterator[float],
) -> tuple[JointBHRow, ...]:
    result = []
    for gene_id, p in rows:
        q = next(adjusted)
        result.append(JointBHRow(gene_id, p, max(p, q) if p is not None else None))
    return tuple(result)
