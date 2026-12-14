"""Rebuild T07 inputs and verify a current curator-signed, outcome-blind cohort mapping."""

from dataclasses import dataclass
from typing import Literal, Protocol

from devharness.bio.estimands.design.compiler import compile_design
from devharness.bio.estimands.design.inputs import Request, Snapshot, Source
from devharness.bio.estimands.design.realization import Candidate, compare
from devharness.bio.estimands.evidence import AuditTrail, Builder, Evidence, distinct
from devharness.bio.estimands.family import Comparison, Family, freeze_family
from devharness.bio.measurement_v3.model import Frozen, Keys, Plan
from devharness.custody.v3.authority.identity import Registry
from devharness.custody.v3.authority.trust import Trust
from devharness.custody.v3.codec import Codec, Record, digest_key, require, timestamp

from .pool import MAX_STUDIES, Direction, Fallback, Model


class Alias(Frozen):
    unit: str
    donor: str
    related: str


class Study(Frozen):
    study: str
    design: str
    role: Literal["discovery", "external"]
    sign: int
    tissue: str
    aliases: tuple[Alias, ...]
    influence: Keys


class Mapping(Frozen):
    version: Literal["cohorts.mapping/1"]
    source: Literal["software_fixture"]
    curator: str
    recorded_at: str
    selection: Literal["before_results", "after_inspection", "unknown"]
    independence: Literal["verified_disjoint", "overlap", "unknown"]
    overlap: str
    studies: tuple[Study, ...]
    features: Keys
    target: str
    estimator: Model
    fallback: Fallback
    pair: tuple[str, str] | None


@dataclass(frozen=True, slots=True)
class Signed:
    body: bytes
    attestation: bytes


@dataclass(frozen=True, slots=True)
class Design:
    request: bytes
    consumed: bytes


class Host(Source, Protocol):
    """Host-owned current facts. No caller can enroll a map, design, table or trust key."""

    def clock(self) -> str: ...
    def registration(self) -> Signed | None: ...
    def design(self, key: str) -> Design | None: ...
    def result(self, retained: str) -> str | None:
        """Digest of complete, independently verified fixture bytes for this prior freeze."""
        ...


class Basis(Frozen):
    study: str
    cohort: str
    design: str
    realization: str
    estimand: str
    contrast: str
    method: str
    environment: str
    family: str
    tissue: str
    sign: int
    n: int
    denominators: tuple[int, int]


class Freeze(Frozen):
    version: Literal["cohorts.freeze/1"] = "cohorts.freeze/1"
    signed_mapping: str
    mapping: str
    options: str
    parameters: str
    family: str
    sensitivity_family: str | None
    external_family: str | None
    direction: Direction
    studies: tuple[Basis, ...]
    features: Keys
    clinical_release_allowed: Literal[False] = False


@dataclass(frozen=True, slots=True)
class Checked:
    request: Request
    observed: Design
    snapshot: Snapshot
    candidate: Candidate
    basis: Basis


@dataclass(frozen=True, slots=True)
class Prepared:
    freeze: Freeze
    mapping: Mapping
    signed: Signed
    checked: tuple[Checked, ...]
    family: Family
    sensitivity: Family | None
    external_family: Family | None
    evidence: Evidence


def source_statement(wire: Builder, mapping: Mapping) -> str:
    # This is metadata. It never serves as an attestation of a count measurement.
    obj = wire.artifact("cohorts.mapping/1", mapping.encode())
    source = wire.add(
        "SourceRecord",
        source="fixture",
        original=obj,
        actor_id=mapping.curator,
        attribution="declared",
        recorded_at=mapping.recorded_at,
    )
    return wire.add(
        "SourceAttestation",
        source=source,
        object=obj,
        assay="cohort metadata",
        layer="cohorts.mapping/1",
        kind="unknown",
    )


def statement(codec: Codec, mapping: Mapping) -> Record:
    """Unsigned T00 subject for independent curator tooling."""
    wire = Builder(codec)
    key = source_statement(wire, mapping)
    return wire.records[key]


def verify_map(wire: Builder, trust: Trust, host: Host, signed: Signed, mapping: Mapping) -> str:
    now = host.clock()
    att = trust.verify(signed.attestation, "Attestation", "curator", now)
    subject = source_statement(wire, mapping)
    require(
        signed.attestation == att.raw
        and att.payload["purpose"] == "source"
        and att.payload["actor_id"] == mapping.curator
        and att.payload["subject"] == subject
        and timestamp(mapping.recorded_at) <= now,
        "INVALID_SIGNATURE",
    )
    wire.add("Attestation", **att.payload)
    return wire.add("SignedSource", statement=subject, attestation=att.digest)


def known(label: str) -> bool:
    return (
        bool(label.strip())
        and label == label.strip()
        and label.casefold()
        not in {
            "unknown",
            "unspecified",
            "unrestricted",
            "missing",
            "na",
            "n/a",
            "none",
            "null",
            "?",
        }
    )


def check_study(codec: Codec, host: Host, study: Study, target: str) -> Checked:
    observed = host.design(digest_key(study.design))
    require(observed is not None, "INPUT_UNAVAILABLE")
    assert observed is not None
    request = Request.read(observed.request)
    snapshot = host.resolve(digest_key(request.source))
    require(snapshot and snapshot.digest() == request.source, "INPUT_MISMATCH")
    assert snapshot is not None
    candidate = compile_design(codec, host, observed.request)
    data = compare(candidate, study.design, observed.consumed, AuditTrail(study.design))
    records = {r.digest: r for r in candidate.evidence.records}
    profile = snapshot.controls.profile
    q = request.question
    scope = profile.scope
    estimand = records[data.aim].payload["estimand"]
    template = records[data.template].payload
    require(
        request.mode == "exploratory"
        and q.target == "log_rate_ratio"
        and not data.excluded
        and q.time
        and all(
            map(
                known,
                (
                    q.time,
                    q.population,
                    q.testing_population,
                    q.exposure,
                    q.unit_field,
                    *q.arms,
                    scope.build,
                    scope.namespace,
                    scope.unit,
                    scope.assay,
                    scope.layer,
                    study.tissue,
                ),
            )
        )
        and study.study == scope.study
        and study.sign == 1
        and estimand == target,
        "DESIGN_MISMATCH",
    )
    basis = Basis(
        study=study.study,
        design=study.design,
        cohort=template["cohort"],
        realization=data.realization,
        estimand=estimand,
        contrast=template["contrast_rule"],
        method=data.method,
        environment=data.environment,
        family=data.family,
        tissue=study.tissue,
        sign=study.sign,
        n=len(set(data.units)),
        denominators=data.denominators,
    )
    return Checked(request, observed, snapshot, candidate, basis)


def disjoint(
    codec: Codec,
    mapping: Mapping,
    checks: tuple[Checked, ...],
    *,
    outcomes: tuple[frozenset[str], ...] | None = None,
) -> None:
    """Union each study's observed outcomes with its inputs before comparing studies."""
    # Check local admission identities together, then reconcile the cross-study aliases.
    cohorts = tuple(c.snapshot.admission.cohort for c in checks)
    Registry(codec, cohorts)
    seen: set[str] = set()
    if outcomes is None:
        outcomes = (frozenset(),) * len(checks)
    require(len(outcomes) == len(checks), "INPUT_MISMATCH")
    for study, checked, cohort, results in zip(
        mapping.studies, checks, cohorts, outcomes, strict=True
    ):
        distinct([a.unit for a in study.aliases], "UNIT_UNVERIFIED")
        require(set(a.unit for a in study.aliases) == set(cohort.units), "UNIT_UNVERIFIED")
        distinct([x for a in study.aliases for x in (a.donor, a.related)], "UNIT_OVERLAP")
        distinct(study.influence, "INCOMPLETE_CLOSURE")
        closure = {cohort.partition_id, *cohort.units, *cohort.relationships, *cohort.provenance}
        data = checked.candidate.inputs
        blocks = dict(zip(data.units, data.blocks, strict=True))
        for a in study.aliases:
            for key, local in ((a.donor, a.unit), (a.related, blocks[a.unit])):
                codec.validate("I", key)
                require(key == local or key not in closure, "UNIT_OVERLAP")
                closure.add(key)
        # An input to a learned step may itself be a result of another cohort.
        closure.update(
            (
                checked.snapshot.admission.root(),
                checked.basis.design,
                checked.basis.cohort,
                data.source,
                data.measurement,
                data.proof,
                data.template,
                data.realization,
                data.aim,
            )
        )
        annotation = checked.snapshot.controls.annotation
        if annotation:
            closure.add(digest_key(annotation.lineage))
        plan = Plan.read(checked.snapshot.admission.manifest)
        closure.update(node.matrix.content for node in plan.nodes)
        closure.update(node.source for node in plan.nodes if node.source)
        closure.update(map(digest_key, study.influence))
        closure.update(results)
        require(seen.isdisjoint(closure), "UNIT_OVERLAP")
        seen.update(closure)


def compatible(wire: Builder, mapping: Mapping, checks: tuple[Checked, ...]) -> None:
    first = checks[0]
    distinct([c.snapshot.controls.profile.cohort_id for c in checks], "DUPLICATE_ID")
    distinct([c.snapshot.controls.profile.scope.aim for c in checks], "DUPLICATE_ID")
    require(
        all(
            c.basis.tissue == first.basis.tissue
            and c.request.formula == first.request.formula
            and c.basis.method == first.basis.method
            and c.basis.environment == first.basis.environment
            and c.snapshot.controls.minimum_cells == first.snapshot.controls.minimum_cells
            for c in checks
        ),
        "DESIGN_MISMATCH",
    )
    union = {feature for c in checks for feature in c.candidate.inputs.features}
    require(tuple(sorted(union)) == mapping.features, "FAMILY_MISMATCH")
    require(len(union) * len(checks) <= 256, "RESOURCE_LIMIT")
    disjoint(wire.codec, mapping, checks)


def hypotheses(
    wire: Builder,
    mapping: Mapping,
    first: Checked,
    *,
    external: bool = False,
    sensitivity: bool = False,
) -> Family:
    # Keep cohort contrasts and the two synthesis targets in separate digest domains.
    q = first.request.question
    assert q.time is not None and q.direction != "unspecified"
    original = next(
        r.payload for r in first.candidate.evidence.records if r.digest == mapping.target
    )
    scope = [mapping.digest(), mapping.target]
    if external:
        target = "minimum log rate ratio" if q.direction == "positive" else "maximum log rate ratio"
        null = wire.definition("at least one component null", [*scope, list(mapping.pair or ())])
        alternative = wire.definition("both component alternatives", scope)
    else:
        target = (
            "common log rate ratio"
            if mapping.estimator == "fixed" or sensitivity
            else "mean log rate ratio"
        )
        null = wire.definition("pooled null", [*scope, target, original["null_hypothesis"]])
        alternative = wire.definition("pooled alternative", [*scope, target, q.direction])
    estimand = wire.add(
        "Estimand",
        **(
            original
            | dict(
                target_parameter=target, null_hypothesis=null, alternative_hypothesis=alternative
            )
        ),
    )
    axis = wire.axis([target])
    contrast = wire.add(
        "Contrast",
        numerator=q.numerator,
        denominator=q.denominator,
        coefficient_basis=axis,
        weights=wire.add("Vector", axis=axis, values=wire.values(("weight",), [(1.0,)])),
    )
    panel = Comparison(
        estimand=estimand,
        null=null,
        contrast=contrast,
        population=q.testing_population,
        time=q.time,
        direction=q.direction,
    )
    return freeze_family(wire, mapping.features, (panel,))


def parameters(
    wire: Builder, mapping: Mapping, signed: str, checks: tuple[Checked, ...]
) -> tuple[str, Family, Family | None, Family | None, str]:
    source = wire.records[wire.records[signed].payload["statement"]].payload["source"]
    evidence = wire.add(
        "Evidence",
        fact="declared",
        source=source,
        artifact=wire.artifact("cohorts.mapping/1", mapping.encode()),
        verified_by=mapping.curator,
    )
    options = wire.add(
        "MultiCohortOptions",
        cohorts=sorted(c.basis.cohort for c in checks),
        estimator=mapping.estimator,
        fallback=mapping.fallback,
        harmonization=evidence,
        overlap=mapping.overlap,
    )
    family = hypotheses(wire, mapping, checks[0], external=False)
    sensitivity = None
    if mapping.fallback == "exploratory_declared":
        sensitivity = hypotheses(wire, mapping, checks[0], sensitivity=True)
    external = None
    if mapping.pair and checks[0].request.question.direction != "two_sided":
        external = hypotheses(wire, mapping, checks[0], external=True)
    params = wire.parameters(
        {
            "signed_mapping": signed,
            "protocol": "cohorts.pool/1",
            "fixed_sensitivity_family": sensitivity.key if sensitivity else None,
            "external_diagnostic_family": external.key if external else None,
        },
        options=options,
        adjustment=family.key,
    )
    return options, family, sensitivity, external, params


def current(trust: Trust, host: Host, prepared: Prepared) -> None:
    for study in prepared.checked:
        require(
            host.design(study.basis.design) == study.observed
            and host.resolve(study.request.source) == study.snapshot,
            "STALE_REVISION",
        )
    require(host.registration() == prepared.signed, "STALE_REVISION")
    trust.verify(prepared.signed.attestation, "Attestation", "curator", host.clock())


def prepare(trust: Trust, host: Host) -> Prepared:
    """Retain freeze.digest() independently before opening a single outcome table."""
    wire = Builder(trust.codec)
    registered = host.registration()
    require(registered is not None, "PLAN_REQUIRED")
    assert registered is not None
    mapping = Mapping.read(registered.body)
    audit = AuditTrail(mapping.digest())
    with audit.checking("current signed mapping, prior roster, selection and overlap review"):
        signed = verify_map(wire, trust, host, registered, mapping)
        require(2 <= len(mapping.studies) <= MAX_STUDIES, "UNSUPPORTED_DESIGN")
        require(mapping.selection == "before_results", "EXPOSURE_UNSAFE")
        require(mapping.independence == "verified_disjoint", "OVERLAP_UNRESOLVED")
        require(mapping.estimator == "random" or mapping.fallback == "none", "INVALID_PROCEDURE")
        distinct([s.study for s in mapping.studies], "DUPLICATE_ID")
        if mapping.pair:
            distinct(mapping.pair, "INVALID_PROCEDURE")
            require(
                set(mapping.pair) <= {s.study for s in mapping.studies if s.role == "external"},
                "EXPOSURE_UNSAFE",
            )
    with audit.checking("current T07 designs, target, orientation, axes and curator closures"):
        checks = tuple(check_study(wire.codec, host, s, mapping.target) for s in mapping.studies)
        compatible(wire, mapping, checks)
        options, family, sensitivity, external, params = parameters(wire, mapping, signed, checks)
        direction = checks[0].request.question.direction
        assert direction != "unspecified"
        frozen = Freeze(
            signed_mapping=signed,
            mapping=mapping.digest(),
            options=options,
            parameters=params,
            direction=direction,
            family=family.key,
            sensitivity_family=sensitivity.key if sensitivity else None,
            external_family=external.key if external else None,
            features=mapping.features,
            studies=tuple(c.basis for c in checks),
        )
        prepared = Prepared(
            frozen, mapping, registered, checks, family, sensitivity, external, wire.freeze()
        )
        current(trust, host, prepared)
    return prepared
