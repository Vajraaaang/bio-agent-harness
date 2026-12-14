"""T00 design records. Input facts, immutable method references and policies come from the host."""

from dataclasses import dataclass

from devharness.bio.estimands.evidence import Builder, distinct
from devharness.bio.estimands.question import Objective, Question
from devharness.bio.measurement_v3.model import Keys, Observation, permutation
from devharness.custody.v3.codec import Record, require

from .inputs import Benchmark, Formula, Profile
from .matrix import Layout


@dataclass(frozen=True, slots=True)
class Template:
    design: str
    contrast: str
    offsets: str
    inclusion: str
    weights: str


def method(wire: Builder, profile: Profile, raw: bytes) -> Record:
    record = wire.codec.decode(raw)
    require(
        record.name == "MethodIdentity"
        and record.digest == profile.method
        and record.raw == raw
        and record.payload["environment_digest"] == profile.environment
        and profile.scope.assay in record.payload["supported_assays"],
        "INVALID_PROCEDURE",
    )
    return record


def rule(wire: Builder, profile: Profile, name: str, value: object) -> str:
    return wire.add(
        "Rule",
        algorithm=profile.implementation,
        parameters=wire.parameters({name: value, "blind_evidence": profile.blind_evidence}),
        outcome_access="blind",
        justification=wire.definition("fixed design rule", name),
    )


def selection(wire: Builder, profile: Profile, criteria: Benchmark, parameters: str) -> str:
    distinct(criteria.candidates)
    require(
        len(criteria.settings) == len(criteria.candidates)
        and profile.method in criteria.candidates
        and criteria.settings[criteria.candidates.index(profile.method)] == parameters
        and criteria.maximum_error >= 0,
        "INVALID_PROCEDURE",
    )
    return wire.add(
        "SelectionProtocol",
        candidates=list(criteria.candidates),
        settings=list(criteria.settings),
        scores=[rule(wire, profile, "minimize", criteria.score)],
        thresholds=rule(wire, profile, "maximum_error", criteria.maximum_error),
        exclusions=rule(wire, profile, "exclusions", criteria.exclusions),
        ties=rule(wire, profile, "ties", criteria.ties),
        budget=criteria.budget,
        failures=wire.add("FailurePolicy", codes=["INVALID_RESULT"], action=criteria.failures),
    )


def observation_map(
    wire: Builder, profile: Profile, rows: tuple[Observation, ...], source: Keys, blind: bool
) -> str:
    prefix = "Blinded" if blind else ""
    keys = tuple(r.key for r in rows)
    ids = []
    for r in rows:
        facts: dict[str, object] = dict(
            observation_id=r.key,
            sample_id=r.sample,
            library_id=r.library,
            aliquot_id=r.aliquot,
            specimen_id=r.specimen,
            biological_unit_id=r.unit,
            relatedness_block_id=r.block,
            collection_time=r.time,
            batch_id=r.batch,
            tissue=None,
            section_id=None,
            coordinate_frame_id=None,
            identity_evidence=profile.identity_evidence,
        )
        if not blind:
            facts.update(treatment_group=r.arm, assignment_evidence=profile.assignment_evidence)
        ids.append(wire.add(prefix + "Observation", **facts))
    return wire.add(
        prefix + "ObservationMap",
        axis=wire.axis(keys),
        observations=ids,
        permutation=list(permutation(keys, source)),
    )


def identities(
    wire: Builder, profile: Profile, q: Question, paired: bool, rows: tuple[Observation, ...]
) -> str:
    return wire.add(
        "Membership",
        axis=wire.axis([r.key for r in rows]),
        rows=[
            dict(
                observation=r.key,
                unit=r.unit,
                block=r.block,
                population=None if q.selector is None else q.selector.population,
                role="repeated" if paired else "independent",
                identity=profile.identity_evidence,
            )
            for r in rows
        ],
    )


def relationships(wire: Builder, profile: Profile, rows: tuple[Observation, ...]) -> str:
    mapping = {r.block: r.unit for r in rows}
    return wire.add(
        "Relatedness",
        blocks=[
            dict(block=block, members=[unit], evidence=profile.identity_evidence)
            for block, unit in mapping.items()
        ],
    )


def formula(wire: Builder, spec: Formula, q: Question, design: Layout) -> tuple[str, str, str]:
    factors = []
    levels = []
    terms = []
    paired = spec.kind == "paired"
    if paired:
        factors.append(dict(field="unit", levels=list(design.units), encoding="indicator"))
        # All levels have an indicator, no unit is the reference.
        terms.append(dict(operator="main", factors=["unit"]))
    else:
        terms.append(dict(operator="intercept", factors=[]))
    if len(spec.batch_levels) > 1:
        factors.append(dict(field="batch", levels=list(spec.batch_levels), encoding="treatment"))
        levels.append(dict(field="batch", baseline=spec.batch_levels[0]))
        terms.append(dict(operator="main", factors=["batch"]))
    factors.append(
        dict(field="arm", levels=list(q.arms), encoding="sum" if paired else "treatment")
    )
    levels.append(dict(field="arm", baseline=spec.reference))
    terms.append(dict(operator="main", factors=["arm"]))
    return (
        wire.add("FactorEncoding", factors=factors),
        wire.add("ReferenceLevels", levels=levels),
        wire.add("Formula", terms=terms),
    )


def template(
    wire: Builder,
    profile: Profile,
    registered: Record,
    q: Question,
    spec: Formula,
    rows: tuple[Observation, ...],
    source: Keys,
    design: Layout,
    binding: str,
    *,
    law: str | None = None,
    commitment: str | None = None,
    partition_manifest: str | None = None,
) -> Template:
    blind = law is not None
    paired = spec.kind == "paired"
    mapping = observation_map(wire, profile, rows, source, blind)
    cohort = wire.add(
        "Cohort",
        id=profile.cohort_id,
        revision=profile.cohort_revision,
        observations=mapping,
        independent_unit_definition=q.unit_field,
        unit_membership=identities(wire, profile, q, paired, rows),
        relatedness_map=relationships(wire, profile, rows),
        overlap_evidence=profile.overlap_evidence,
        assignment_mechanism=law,
        prior_exposure_status="known" if blind else "exposed",
        partition_manifest=partition_manifest,
    )
    factors, levels, terms = formula(wire, spec, q, design)
    axis = wire.axis(design.columns)
    weights = wire.add(
        "Vector", axis=axis, values=wire.values(("weight",), [(v,) for v in design.c])
    )
    contrast = wire.add(
        "Contrast",
        numerator=q.numerator,
        denominator=q.denominator,
        coefficient_basis=axis,
        weights=weights,
    )
    offset = rule(wire, profile, "offsets", "none" if blind else "log_fixed_exposure")
    inclusion = rule(wire, profile, "inclusion", spec.incomplete)
    replication = wire.add(
        "ReplicationRule",
        units_per_arm=spec.minimum_per_arm,
        complete_pairs=paired,
        independent_blocks=spec.minimum_per_arm * (1 if paired else 2),
    )
    key = wire.add(
        "DesignTemplate",
        cohort=cohort,
        observation_mapping=mapping,
        allowed_observations=wire.axis([r.key for r in rows]),
        aggregation_rule=rule(wire, profile, "verified_membership", binding),
        inclusion_rule=inclusion,
        assignment_commitment=commitment,
        assignment_law=law,
        factor_encoding=factors,
        reference_levels=levels,
        formula_ast=terms,
        contrast_rule=contrast,
        offset_rule=offset,
        normalization_rule=rule(wire, profile, "normalization", "none" if blind else "fixed"),
        filtering_rule=rule(wire, profile, "fixed_mask", binding),
        nuisance_policy=rule(wire, profile, "nuisance", spec.model_dump(mode="json")),
        minimum_replication=replication,
        eligibility_constraints=registered.payload["design_requirements"],
    )
    return Template(key, contrast, offset, inclusion, weights)


def model_options(wire: Builder, obj: Objective, design: Template, minimum_cells: int) -> str:
    bulk = wire.add(
        "BulkOptions",
        normalization="fixed",
        dispersion="tagwise",
        offsets=design.offsets,
        test="wald",
    )
    if obj.selector is None:
        return bulk
    return wire.add(
        "PseudobulkOptions",
        model=bulk,
        selector=obj.selector,
        minimum_cells=minimum_cells,
        grouping=["unit", "arm", "time", "population"],
    )
