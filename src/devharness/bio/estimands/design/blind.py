"""Blind paired-flip fixture. This module never accepts a T06 response or an opening."""

from dataclasses import asdict, dataclass
from hashlib import sha256
from typing import Literal, Protocol

from devharness.bio.estimands.evidence import AuditTrail, Builder, Evidence, distinct
from devharness.bio.estimands.family import Comparison, Family, Slot, freeze_family
from devharness.bio.estimands.question import Objective, Question, objective
from devharness.bio.estimands.support import PairedLaw, assignment_law, check_roster, screen
from devharness.bio.measurement_v3.model import Frozen, Keys, Observation, permutation
from devharness.custody.v3.codec import Codec, Record, canonical, digest_key, require

from .inputs import Formula, Profile
from .matrix import layout
from .records import Template, method, relationships, template


class BlindRow(Frozen):
    key: str
    sample: str
    library: str
    aliquot: str | None
    specimen: str
    unit: str
    block: str
    time: str | None

    def assigned(self, arm: str) -> Observation:
        return Observation(**self.model_dump(), arm=arm)


class Enrollment(Frozen):
    profile: Profile
    partition: str
    partition_manifest: str
    intent: str
    slot_id: str
    allocation_ppb: int
    rows: tuple[BlindRow, ...]
    features: Keys
    source_observations: Keys
    source_features: Keys
    pairs: PairedLaw
    mechanism: str
    randomization: str
    selection_protocol: str


@dataclass(frozen=True, slots=True)
class BlindSnapshot:
    """Authenticated pre-randomization roster and externally registered T00 envelopes."""

    enrollment: Enrollment
    method: bytes
    law: bytes
    options: bytes
    commitment: bytes
    object_commitment: bytes
    validity: bytes

    def digest(self) -> str:
        return sha256(
            canonical(
                [
                    "paired.fixture/1",
                    self.enrollment.digest(),
                    *[
                        sha256(raw).hexdigest()
                        for raw in (
                            self.method,
                            self.law,
                            self.options,
                            self.commitment,
                            self.object_commitment,
                            self.validity,
                        )
                    ],
                ]
            )
        ).hexdigest()


class BlindSource(Protocol):
    def blind(self, key: str) -> BlindSnapshot | None:
        """Current certified blind ancestors only. Never resolve restricted openings."""
        ...


class BlindRequest(Frozen):
    version: Literal["paired.fixture/1"]
    source: str
    question: Question
    formula: Formula


@dataclass(frozen=True, slots=True)
class Preflight:
    request: BlindRequest
    snapshot: BlindSnapshot
    objective: Objective
    template: Template
    family: Family
    parameters: str
    law: str
    commitment: str
    object_commitment: str
    evidence: Evidence

    @property
    def digest(self) -> str:
        records = sha256()
        for record in self.evidence.records:
            records.update(
                sha256(
                    canonical([record.name, record.digest, sha256(record.raw).hexdigest()])
                ).digest()
            )
        objects = sha256()
        for value in self.evidence.objects:
            objects.update(sha256(value).digest())
        return sha256(
            canonical(
                [
                    "blind.design/2",
                    self.request.digest(),
                    self.snapshot.digest(),
                    asdict(self.objective),
                    asdict(self.template),
                    self.parameters,
                    self.law,
                    self.commitment,
                    self.object_commitment,
                    self.family.key,
                    list(self.family.ordered),
                    self.family.definition.name,
                    self.family.definition.digest,
                    sha256(self.family.definition.raw).hexdigest(),
                    asdict(self.family.resolution) if self.family.resolution else None,
                    records.hexdigest(),
                    objects.hexdigest(),
                ]
            )
        ).hexdigest()


def checked(codec: Codec, name: str, raw: bytes) -> Record:
    record = codec.decode(raw)
    require(record.name == name and record.raw == raw, "INPUT_MISMATCH")
    return record


def roster(codec: Codec, enrollment: Enrollment) -> tuple[Observation, ...]:
    """A fixed reference assignment suffices for the orthogonal paired basis.

    Every legal exchange simply permutes the two rows within its block.
    The reference X is never exposed as an observed realization.
    """
    law = enrollment.pairs
    check_roster(law)
    rows = enrollment.rows
    require(len(rows) == 2 * len(law.pairs), "PAIR_INCOMPLETE")
    require(enrollment.profile.assignment_evidence is None, "EXPOSURE_UNSAFE")
    for identity in (enrollment.partition, enrollment.intent, enrollment.slot_id):
        codec.validate("I", identity)
    digest_key(enrollment.selection_protocol)
    distinct([r.library for r in rows])
    permutation(enrollment.features, enrollment.source_features)
    permutation(tuple(r.key for r in rows), enrollment.source_observations)
    require(tuple(sorted(enrollment.features)) == enrollment.features, "KEY_MISMATCH")
    specimens: dict[str, str] = {}
    aliquots: dict[str, str] = {}
    for i, r in enumerate(rows):
        pair = law.pairs[i // 2]
        require(
            (r.unit, r.block, r.key) == (pair.unit, pair.block, (pair.first, pair.second)[i % 2]),
            "PAIR_INCOMPLETE",
        )
        codec.validate("I", r.unit)
        codec.validate("I", r.block)
        require(
            r.sample.strip()
            and r.specimen.strip()
            and specimens.setdefault(r.specimen, r.unit) == r.unit,
            "UNIT_UNVERIFIED",
        )
        if r.aliquot is not None:
            require(
                r.aliquot.strip() and aliquots.setdefault(r.aliquot, r.specimen) == r.specimen,
                "UNIT_UNVERIFIED",
            )
    return tuple(row.assigned(law.arms[i % 2]) for i, row in enumerate(rows))


def paired_options(
    wire: Builder, snapshot: BlindSnapshot, rows: tuple[Observation, ...], obj: Objective
) -> tuple[Slot, str]:
    e = snapshot.enrollment
    blocks = relationships(wire, e.profile, rows)
    law = assignment_law(
        wire, e.pairs, blocks=blocks, mechanism=e.mechanism, randomization=e.randomization
    )
    require(wire.records[law].raw == snapshot.law, "INVALID_PROCEDURE")
    options = wire.add(
        "FisherOptions",
        statistic="paired_difference",
        tail="upper",
        sampling="exact",
        draws=0,
        ties_included=True,
        law=law,
    )
    require(wire.records[options].raw == snapshot.options, "INVALID_PROCEDURE")
    argument = checked(wire.codec, "ValidityArgument", snapshot.validity)
    body = argument.payload
    require(
        body["sharp_null"] == obj.null
        and body["endpoint"] == "gene"
        and body["randomization"] == e.mechanism,
        "INVALID_PROCEDURE",
    )
    # Exactly one contrast, population, time and unspecified direction per gene.
    # Check resolution before allocating the individual hypothesis records.
    resolution = screen(e.pairs, e.allocation_ppb, len(e.features))
    return Slot(e.slot_id, law, argument.digest, resolution), wire.parameters({}, options=options)


def compile_blind(codec: Codec, source: BlindSource, raw: bytes) -> Preflight:
    """Necessary design checks only. No qualification, authorization, opening or spend."""
    audit = AuditTrail(sha256(raw).hexdigest())
    with audit.checking("closed blind request and current independent roster"):
        require(codec.context.workspace_mode == "public_only", "PRIVATE_DENIED")
        request = BlindRequest.read(raw)
        snapshot = source.blind(digest_key(request.source))
        require(snapshot is not None, "INPUT_MISMATCH")
        assert snapshot is not None
        result = rebuild(codec, request, snapshot, audit)
        require(source.blind(request.source) == snapshot, "STALE_REVISION")
        return result


def rebuild(
    codec: Codec, request: BlindRequest, snapshot: BlindSnapshot, audit: AuditTrail
) -> Preflight:
    """Derive all output fields from canonical request and independent input records."""
    with audit.checking("canonical blind snapshot and registered method"):
        wire = Builder(codec)
        require(snapshot.digest() == request.source, "INPUT_MISMATCH")
        e = Enrollment.read(snapshot.enrollment.encode())
        rows = roster(codec, e)
        registered = method(wire, e.profile, snapshot.method)
    q = request.question
    spec = request.formula
    with audit.checking("paired sharp null, fixed roster, no attrition or nuisance substitution"):
        require(
            spec.kind == "paired"
            and spec.incomplete == "refuse"
            and not spec.batch_levels
            and q.arms == e.profile.arms,
            "UNSUPPORTED_DESIGN",
        )
        obj = objective(wire, e.profile.scope, q, "confirmatory")
    design = layout(rows, q, spec, e.profile, (), audit)
    with audit.checking("registered lawful support, exact test and endpoint validity references"):
        slot, parameters = paired_options(wire, snapshot, rows, obj)
        commitment = checked(codec, "AssignmentCommitment", snapshot.commitment)
        protected = checked(codec, "ProtectedObjectCommitment", snapshot.object_commitment)
        require(
            commitment.payload["commitment"] != protected.payload["commitment"], "EXPOSURE_UNSAFE"
        )
    with audit.checking("blind template and frozen family definition"):
        frozen = template(
            wire,
            e.profile,
            registered,
            q,
            spec,
            rows,
            e.source_observations,
            design,
            request.source,
            law=slot.law,
            commitment=commitment.digest,
            partition_manifest=e.partition_manifest,
        )
        panel = Comparison(
            estimand=obj.estimand,
            null=obj.null,
            contrast=frozen.contrast,
            population=q.testing_population,
            time=q.time or "unrestricted",
            direction=q.direction,
        )
        family = freeze_family(wire, e.features, (panel,), slot=slot)
    return Preflight(
        request,
        snapshot,
        obj,
        frozen,
        family,
        parameters,
        slot.law,
        commitment.digest,
        protected.digest,
        wire.freeze(),
    )


def complete_family(codec: Codec, preflight: Preflight, plan: bytes) -> Record:
    """Construct the nonrecursive reverse link. T08 owns all plan and grant decisions."""
    with AuditTrail(preflight.digest).checking("exact plan, objective, options and family binding"):
        request = BlindRequest.read(preflight.request.encode())
        rebuilt = rebuild(codec, request, preflight.snapshot, AuditTrail(request.digest()))
        require(rebuilt == preflight and rebuilt.digest == preflight.digest, "FAMILY_MISMATCH")
        record = checked(codec, "FrozenPlan", plan)
        e = preflight.snapshot.enrollment
        method_record = checked(codec, "MethodIdentity", preflight.snapshot.method)
        fields = dict(
            mode="confirmatory",
            aim=preflight.objective.aim,
            estimand=preflight.objective.estimand,
            design=preflight.template.design,
            method=method_record.digest,
            environment_snapshot=e.profile.environment,
            implementation_snapshot=method_record.payload["implementation_digest"],
            required_diagnostics=method_record.payload["diagnostic_requirements"],
            authorization_intent_id=e.intent,
            parameter_manifest=preflight.parameters,
            testing_family=preflight.family.key,
            selection_protocol=e.selection_protocol,
        )
        body = record.payload
        require(all(body[k] == v for k, v in fields.items()), "FAMILY_MISMATCH")
        preflight.family.verify(codec, body["testing_family"])
        definitions = [r for r in preflight.evidence.records if r.digest == preflight.family.key]
        require(len(definitions) == 1, "FAMILY_MISMATCH")
        definition = checked(codec, "FamilyDefinition", definitions[0].raw)
        require(definition.digest == preflight.family.key, "FAMILY_MISMATCH")
        return codec.make("TestingFamily", definition.payload | dict(plan_digest=record.digest))
