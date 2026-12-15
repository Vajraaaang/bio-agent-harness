"""Use the verified T07 all-cell layout with a distinct estimand, response and test family."""

from dataclasses import dataclass
from hashlib import sha256

from devharness.bio.estimands.design.compiler import compile_design
from devharness.bio.estimands.design.inputs import Profile, Request, Snapshot
from devharness.bio.estimands.design.realization import Candidate
from devharness.bio.estimands.design.records import method, rule
from devharness.bio.estimands.evidence import AuditTrail, Builder, DesignRefusal
from devharness.bio.estimands.family import Comparison, freeze_family
from devharness.custody.v3.codec import Codec, Record, digest_key, require

from .membership import reconcile, response
from .model import DonorRow, Host, Protocol, Reference, Submission

SCALE = "arcsine square root of retained-cell fraction (radians)"


@dataclass(frozen=True, slots=True)
class Prepared:
    candidate: Candidate
    reference: Reference
    snapshot: Snapshot
    arms: tuple[str, str]
    rows: tuple[DonorRow, ...]
    contrast: str
    wire: Builder

    def current(self, host: Host) -> None:
        ref = self.reference
        require(
            host.composition(ref.digest()) == ref
            and host.resolve(self.snapshot.digest()) == self.snapshot,
            "STALE_REVISION",
        )


def anchor(codec: Codec, host: Host, ref: Reference, audit: AuditTrail) -> Candidate:
    try:
        base = compile_design(codec, host, ref.request)
    except DesignRefusal as e:
        raise DesignRefusal(
            str(e), e.condition, audit.evidence, excluded=e.excluded, narrower=e.narrower
        ) from e
    require(base.digest == digest_key(ref.design), "INPUT_MISMATCH")
    return base


def controls(
    wire: Builder, ref: Reference, req: Request, snapshot: Snapshot, base: Candidate
) -> tuple[Profile, Record]:
    p = ref.protocol
    profile = snapshot.controls.profile
    q = req.question
    require(
        req.mode == "exploratory"
        and q.selector is not None
        and q.selector.mode == "all_cells"
        and q.direction == "two_sided"
        and not base.inputs.excluded
        and req.formula.incomplete == "refuse"
        and len(req.formula.batch_levels) <= 1,
        "UNSUPPORTED_DESIGN",
    )
    require(
        p.unit == q.unit_field
        and p.arm == q.exposure
        and p.paired == (req.formula.kind == "paired")
        and p.aim != profile.scope.aim,
        "DESIGN_MISMATCH",
    )
    require(snapshot.digest() == req.source == base.inputs.source, "INPUT_MISMATCH")
    registered = wire.codec.decode(ref.method)
    require(
        registered.name == "MethodIdentity"
        and registered.payload["method_id"] == "donor_arcsine_wald"
        and registered.payload["method_version"] == "1",
        "INVALID_PROCEDURE",
    )
    adapted = profile.model_copy(
        update=dict(
            method=registered.digest, implementation=registered.payload["implementation_digest"]
        )
    )
    return adapted, method(wire, adapted, ref.method)


def objective(
    wire: Builder, profile: Profile, req: Request, p: Protocol, contrast: str
) -> tuple[str, Comparison]:
    q = req.question
    population = wire.definition("study population", [q.population, "all_cells"])
    outcome = wire.definition(
        "retained cell partition",
        [
            p.denominator,
            p.annotation.column,
            p.annotation.lineage,
            [c.model_dump(mode="json") for c in p.categories],
            SCALE,
        ],
    )
    exposure = wire.definition("arm", [q.exposure, *q.arms])
    window = None if q.time is None else wire.definition("collection time", q.time)
    basis = [population, outcome, exposure, window, contrast, p.paired]
    null = wire.definition("equal mean transformed proportions", basis)
    assumptions = [
        wire.definition("sampling and retention", [p.sampling_evidence, p.retention_evidence]),
        wire.definition("fixed exclusive cell labels", p.annotation.lineage),
        wire.definition("independent donors", profile.identity_evidence),
        wire.definition(
            "approximate normality", "paired differences" if p.paired else "arm values"
        ),
    ]
    estimand = wire.add(
        "Estimand",
        population=population,
        independent_unit=p.unit,
        outcome=outcome,
        outcome_scale=SCALE,
        intervention_or_exposure=exposure,
        numerator=q.numerator,
        denominator=q.denominator,
        time_window=window,
        effect_measure="difference in radians",
        target_parameter="mean within-donor difference"
        if p.paired
        else "difference of donor means",
        null_hypothesis=null,
        alternative_hypothesis=wire.definition("unequal means", basis),
        direction="two_sided",
        identification_assumptions=sorted(assumptions),
        generalization_scope=wire.definition("scope", "relative recovery in observed donors only"),
    )
    aim = wire.add(
        "Aim",
        id=p.aim,
        revision=1,
        study_id=profile.scope.study,
        question="How do transformed retained-cell proportions differ by arm?",
        estimand=estimand,
        claim_type="exploratory_estimate",
        requirements=list(p.requirements),
        parent_aims=[],
        supersedes=None,
    )
    return aim, Comparison(
        estimand=estimand,
        null=null,
        contrast=contrast,
        population="all_cells",
        time=q.time or "unrestricted",
        direction="two_sided",
    )


def retain_layout(wire: Builder, base: Candidate) -> None:
    """Carry just the T07 records and binary objects referenced by the new design."""
    records = {r.digest: r for r in base.evidence.records}
    objects = {sha256(b).hexdigest(): b for b in base.evidence.objects}
    pending = list(wire.records.values())
    while pending:
        for link in wire.codec.links(pending.pop()):
            if link.raw_kind and link.key in objects:
                wire.raw(objects[link.key])
            if link.targets and link.key not in wire.records and link.key in records:
                record = records[link.key]
                require(record.name in link.targets, "WRONG_DOMAIN")
                wire.add(record.name, **record.payload)
                pending.append(record)


def specialize(
    wire: Builder,
    base: Candidate,
    profile: Profile,
    registered: Record,
    protocol: Protocol,
    obj: str,
    membership: str,
) -> tuple[str, str, str]:
    """Retain the original T07 coefficient basis and verified membership, never the DE model."""
    records = {r.digest: r for r in base.evidence.records}
    original = records[base.inputs.template].payload
    names = protocol.populations
    template = wire.add(
        "DesignTemplate",
        **(
            original
            | dict(
                aggregation_rule=rule(
                    wire,
                    profile,
                    "partition",
                    [
                        protocol.annotation.column,
                        protocol.denominator,
                        [c.model_dump(mode="json") for c in protocol.categories],
                    ],
                ),
                inclusion_rule=rule(wire, profile, "retain", "all donor rows"),
                offset_rule=rule(wire, profile, "offsets", "none"),
                normalization_rule=rule(wire, profile, "transform", SCALE),
                filtering_rule=rule(wire, profile, "retain populations", list(names)),
                nuisance_policy=rule(wire, profile, "block by donor", protocol.paired),
                eligibility_constraints=registered.payload["design_requirements"],
            )
        ),
    )
    # The response artifact and denominator mask are part of the realization.
    realization = wire.add(
        "DesignRealization",
        **(
            records[base.inputs.realization].payload
            | dict(
                template=template,
                full_feature_universe=wire.axis(names),
                included_features=wire.axis(names),
                offsets=None,
                normalization_parameters=wire.parameters(
                    {
                        "counts": obj,
                        "membership": membership,
                        "missingness": [g.model_dump(mode="json") for g in protocol.gaps],
                        "denominator": protocol.denominator,
                        "scale": SCALE,
                    }
                ),
            )
        ),
    )
    retain_layout(wire, base)
    return template, realization, original["contrast_rule"]


def build(
    wire: Builder,
    req: Request,
    base: Candidate,
    ref: Reference,
    snapshot: Snapshot,
    sub: Submission,
    audit: AuditTrail,
) -> Prepared:
    p = Protocol.read(ref.protocol.encode())
    profile, registered = controls(wire, ref, req, snapshot, base)
    with audit.checking("explicit columns, donor membership, annotation and retained totals"):
        rows, membership = reconcile(wire, p, sub.table, base.inputs, profile.identity_evidence)
        require(sub.table.digest() == digest_key(ref.table), "INPUT_MISMATCH")
    content, obj = response(wire, rows, p)
    template, realization, contrast = specialize(
        wire, base, profile, registered, p, obj, membership
    )
    aim, panel = objective(wire, profile, req, p, contrast)
    family = freeze_family(wire, p.populations, (panel,))
    options = wire.add(
        "CompositionOptions",
        populations=list(p.populations),
        denominator=p.denominator,
        unit_field=p.unit,
        paired=p.paired,
    )
    parameters = wire.parameters(
        {
            "annotation": p.annotation.lineage,
            "design": base.digest,
            "protocol": p.digest(),
            "scale": SCALE,
            "test": "paired_t" if p.paired else "welch_t",
        },
        options=options,
        adjustment=family.key,
    )
    # The native table is projected into design order. The original submitted order
    # and the independent T06 permutations remain in the retained source records.
    inputs = base.inputs.model_copy(
        update=dict(
            request=audit.evidence,
            source=sub.source,
            response=content,
            layer="retained_cells",
            method=registered.digest,
            aim=aim,
            template=template,
            realization=realization,
            parameters=parameters,
            family=family.key,
            source_rows=tuple(range(len(rows))),
            features=p.populations,
            included=p.populations,
            source_columns=tuple(range(len(p.populations))),
            log_offsets=None,
        )
    )
    inputs.encode()
    return Prepared(
        Candidate(inputs, wire.freeze(), family),
        ref,
        snapshot,
        req.question.arms,
        rows,
        contrast,
        wire,
    )


def prepare(codec: Codec, host: Host, raw: bytes) -> Prepared:
    audit = AuditTrail(sha256(raw).hexdigest())
    with audit.checking("canonical public fixture and independently retained T07 reference"):
        wire = Builder(codec)
        sub = Submission.read(raw)
        ref = host.composition(digest_key(sub.source))
        require(ref is not None and ref.digest() == sub.source, "INPUT_MISMATCH")
        assert ref is not None
        req = Request.read(ref.request)
        base = anchor(codec, host, ref, audit)
        snapshot = host.resolve(req.source)
        require(snapshot is not None, "STALE_REVISION")
        assert snapshot is not None
    with audit.checking("all-cell design, explicit composition target and complete family"):
        prepared = build(wire, req, base, ref, snapshot, sub, audit)
    with audit.checking("current reference and measurement authority"):
        prepared.current(host)
    return prepared


def compile_composition(codec: Codec, host: Host, raw: bytes) -> Candidate:
    """Freeze the exploratory composition design for independent retention."""
    return prepare(codec, host, raw).candidate
