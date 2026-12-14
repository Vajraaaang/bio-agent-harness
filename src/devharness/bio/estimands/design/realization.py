"""Estimator port. Actual consumption must reproduce every field of these canonical bytes."""

from dataclasses import dataclass
from typing import Literal

from devharness.bio.estimands.evidence import AuditTrail, Builder, Evidence
from devharness.bio.estimands.family import Family
from devharness.bio.estimands.question import Objective, Question
from devharness.bio.measurement_v3.model import Frozen, Indices, Keys, Plan, align
from devharness.custody.v3.codec import require

from .inputs import Profile
from .matrix import Layout, Matrix
from .records import Template, identities


class DesignInputs(Frozen):
    version: Literal["design.inputs/1"] = "design.inputs/1"
    clinical_release_allowed: Literal[False] = False
    qualification: Literal["NOT_EVALUATED"] = "NOT_EVALUATED"
    request: str
    source: str
    measurement: str
    proof: str
    response: str
    layer: str
    method: str
    environment: str
    aim: str
    template: str
    realization: str
    parameters: str
    family: str
    selection: str | None
    observations: Keys
    source_rows: Indices
    units: Keys
    blocks: Keys
    arms: Keys
    membership: tuple[Keys, ...]
    excluded: Keys
    features: Keys
    source_columns: Indices
    included: Keys
    coefficients: Keys
    x: Matrix
    c: tuple[float, ...]
    log_offsets: tuple[float, ...] | None
    rank: int
    residual_df: int
    condition: float
    denominators: tuple[int, int]


@dataclass(frozen=True, slots=True)
class Candidate:
    inputs: DesignInputs
    evidence: Evidence
    family: Family

    @property
    def digest(self) -> str:
        return self.inputs.digest()


def realization(
    wire: Builder,
    q: Question,
    profile: Profile,
    template: Template,
    design: Layout,
    features: Keys,
    included: Keys,
    offsets: tuple[float, ...] | None,
    audit: AuditTrail,
    pairs: str | None,
) -> str:
    axis = wire.axis([r.key for r in design.rows])
    matrix = wire.add(
        "Matrix",
        rows=axis,
        columns=wire.axis(design.columns),
        values=wire.values(design.columns, design.x),
    )
    offset_key = (
        None
        if offsets is None
        else wire.add(
            "Matrix",
            rows=axis,
            columns=wire.axis(["log_exposure"]),
            values=wire.values(["log_exposure"], [(v,) for v in offsets]),
        )
    )
    reason = (
        wire.add("Reason", category="scientific", explanation="blind incomplete pair", evidence=[])
        if audit.excluded
        else None
    )
    exclusions = wire.add(
        "Exclusions",
        entries=[
            dict(observation=k, rule=template.inclusion, reason=reason) for k in audit.excluded
        ],
    )
    counts = wire.add(
        "Denominators",
        groups=[
            dict(
                group=arm,
                independent_units=n,
                observations=n,
                absent_population=0,
                missing_measurement=0,
                observed_zero=0,
            )
            for arm, n in zip(q.arms, design.denominators, strict=True)
        ],
    )
    return wire.add(
        "DesignRealization",
        template=template.design,
        ordered_observations=axis,
        aggregation_membership=identities(wire, profile, q, pairs is not None, design.rows),
        full_feature_universe=wire.axis(features),
        included_features=wire.axis(included),
        excluded_observations=exclusions,
        group_denominators=counts,
        pairing_map=pairs,
        model_matrix=matrix,
        coefficient_names=list(design.columns),
        contrast_vector=template.weights,
        offsets=offset_key,
        normalization_parameters=wire.parameters(
            {"log_offsets": list(offsets) if offsets is not None else None}
        ),
        rank=design.rank,
        residual_df=design.residual_df,
        standardized_condition_number=design.condition,
        diagnostics=wire.add("Diagnostics", evidence=[profile.blind_evidence], warnings=[]),
    )


def candidate(
    wire: Builder,
    q: Question,
    profile: Profile,
    obj: Objective,
    template: Template,
    design: Layout,
    family: Family,
    parameters: str,
    selection: str | None,
    source: str,
    plan: Plan,
    proof: str,
    membership: dict[str, Keys],
    included: Keys,
    offsets: tuple[float, ...] | None,
    audit: AuditTrail,
    pairs: str | None,
) -> Candidate:
    node = plan.nodes[-1]
    alignment = align(node)
    idx = dict(zip(alignment.observations, alignment.expression_rows, strict=True))
    rows = design.rows
    keys = tuple(r.key for r in rows)
    realization_key = realization(
        wire, q, profile, template, design, alignment.features, included, offsets, audit, pairs
    )
    consumed = DesignInputs(
        request=audit.evidence,
        source=source,
        measurement=plan.digest(),
        proof=proof,
        response=node.matrix.content,
        layer=node.matrix.layer,
        method=profile.method,
        environment=profile.environment,
        aim=obj.aim,
        template=template.design,
        realization=realization_key,
        parameters=parameters,
        family=family.key,
        selection=selection,
        observations=keys,
        source_rows=tuple(idx[k] for k in keys),
        units=tuple(str(r.unit) for r in rows),
        blocks=tuple(str(r.block) for r in rows),
        arms=tuple(r.arm for r in rows),
        membership=tuple(membership[k] for k in keys),
        excluded=audit.excluded,
        features=alignment.features,
        source_columns=alignment.expression_columns,
        included=included,
        coefficients=design.columns,
        x=design.x,
        c=design.c,
        log_offsets=offsets,
        rank=design.rank,
        residual_df=design.residual_df,
        condition=design.condition,
        denominators=design.denominators,
    )
    consumed.encode()
    return Candidate(consumed, wire.freeze(), family)


def compare(expected: Candidate, retained: str, actual: bytes, audit: AuditTrail) -> DesignInputs:
    with audit.checking("retained design root and exact estimator input bytes"):
        require(expected.digest == retained, "INPUT_MISMATCH")
        require(type(actual) is bytes and actual == expected.inputs.encode(), "DESIGN_MISMATCH")
    return expected.inputs
