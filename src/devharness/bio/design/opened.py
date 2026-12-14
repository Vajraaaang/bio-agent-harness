"""Internal reconstruction for disposable, already-consumed, public software fixtures."""

from dataclasses import dataclass
from hashlib import sha256
from typing import Protocol

from devharness.bio.estimands.evidence import AuditTrail, Builder
from devharness.bio.measurement_v3.model import Matrix, Observation, align
from devharness.custody.v3.authority.exposure import check_opening
from devharness.custody.v3.codec import Codec, canonical, digest_key, require

from .blind import BlindSource, Preflight, checked, compile_blind, complete_family
from .inputs import Admission, measurement, membership
from .matrix import layout
from .realization import Candidate, DesignInputs, candidate, compare


@dataclass(frozen=True, slots=True, repr=False)
class Consumed:
    """A trusted host observation. This is never an application request or a grant."""

    spend: str
    freeze: str
    plan: bytes
    family: bytes
    admission: Admission
    assignment_opening: bytes
    object_opening: bytes
    assignment: bytes


class FixtureSource(BlindSource, Protocol):
    def consumed(self, freeze: str) -> Consumed | None:
        """Only a current, already witnessed, fully committed fixture consumption."""
        ...


def object_reference(wire: Builder, matrix: Matrix) -> str:
    """Reconstruct T06's typed orientation, format, content and length."""
    definition = canonical(["measurement.matrix/1", matrix.format, "observation-by-feature"])
    schema = wire.add(
        "FormatSchema",
        name=matrix.format,
        version="1",
        kind="binary",
        definition=wire.raw(definition),
        columns=[],
    )
    return wire.add(
        "ObjectReference",
        content_sha256=matrix.content,
        byte_length=matrix.size,
        media_type="application/octet-stream",
        format_schema=schema,
        tree_manifest=None,
    )


def assigned(
    wire: Builder, pre: Preflight, observed: Consumed, matrix: Matrix
) -> tuple[Observation, ...]:
    e = pre.snapshot.enrollment
    bits = observed.assignment
    n = len(e.pairs.pairs)
    require(
        type(bits) is bytes
        and len(bits) == (n + 7) // 8
        and int.from_bytes(bits, "little") < 1 << n,
        "INVALID_PROCEDURE",
    )
    check_opening(
        wire.codec,
        pre.commitment,
        observed.assignment_opening,
        e.intent,
        e.partition,
        pre.law,
        bits,
    )
    opening = checked(wire.codec, "ProtectedObjectOpening", observed.object_opening)
    draw = checked(wire.codec, "AssignmentOpening", observed.assignment_opening)
    payload = opening.payload
    require(
        wire.codec.make("ProtectedObjectCommitment", dict(commitment=opening.digest)).digest
        == pre.object_commitment
        and payload["object"] == object_reference(wire, matrix)
        and payload["partition_id"] == e.partition
        and payload["secret"] != draw.payload["secret"],
        "INPUT_MISMATCH",
    )
    result = []
    for i, r in enumerate(e.rows):
        j = i // 2
        active = (bits[j // 8] >> (j % 8)) & 1
        result.append(r.assigned(e.pairs.arms[int(i % 2 == active)]))
    return tuple(result)


def reconstruct(
    codec: Codec, source: FixtureSource, raw: bytes, retained: str
) -> tuple[Candidate, AuditTrail]:
    """Repeat preflight before asking the fixture host for restricted observations."""
    pre = compile_blind(codec, source, raw)
    audit = AuditTrail(pre.request.digest())
    with audit.checking("retained freeze, completed family and prior consumption"):
        require(pre.digest == retained, "INPUT_MISMATCH")
        observed = source.consumed(retained)
        require(observed is not None, "SPEND_REQUIRED")
        assert observed is not None
        audit.spend = digest_key(observed.spend)
        require(observed.freeze == retained, "SPEND_CONFLICT")
        require(
            complete_family(codec, pre, observed.plan).raw == observed.family, "FAMILY_MISMATCH"
        )
    e = pre.snapshot.enrollment
    plan = observed.admission.read(codec, audit)
    wire = Builder(codec)
    node = plan.nodes[-1]
    with audit.checking("restricted openings and unchanged roster, response, features and arms"):
        measurement(plan, e.profile)
        require(plan.partition == e.partition and len(plan.nodes) == 1, "PARTITION_MISMATCH")
        rows = assigned(wire, pre, observed, node.matrix)
        aligned = align(node)
        require(
            node.matrix.observations == e.source_observations
            and node.matrix.features == e.source_features
            and aligned.features == e.features
            and {r.key: r for r in rows} == {r.key: r for r in node.metadata},
            "DESIGN_MISMATCH",
        )
        groups = membership(plan)
    request = pre.request
    design = layout(rows, request.question, request.formula, e.profile, (), audit)
    with audit.checking("restricted realized design and current consumption identity"):
        # Candidate evidence includes the blind records as well as the private realization.
        for record in pre.evidence.records:
            wire.add(record.name, **record.payload)
        for value in pre.evidence.objects:
            wire.raw(value)
        bound = sha256(
            canonical(
                [
                    "consumed.design/1",
                    retained,
                    observed.spend,
                    observed.admission.root(),
                    sha256(observed.plan).hexdigest(),
                    sha256(observed.family).hexdigest(),
                ]
            )
        ).hexdigest()
        result = candidate(
            wire,
            request.question,
            e.profile,
            pre.objective,
            pre.template,
            design,
            pre.family,
            pre.parameters,
            e.selection_protocol,
            bound,
            plan,
            sha256(observed.admission.proof).hexdigest(),
            groups,
            e.features,
            None,
            audit,
            e.pairs.roster(wire),
        )
        require(
            source.blind(request.source) == pre.snapshot and source.consumed(retained) == observed,
            "STALE_REVISION",
        )
    return result, audit


def realize_fixture(codec: Codec, source: FixtureSource, raw: bytes, retained: str) -> Candidate:
    """Return the restricted fixture design, never a permission or scientific result."""
    result, _ = reconstruct(codec, source, raw, retained)
    return result


def verify_fixture(
    codec: Codec, source: FixtureSource, raw: bytes, retained: str, realized: str, actual: bytes
) -> DesignInputs:
    expected, audit = reconstruct(codec, source, raw, retained)
    return compare(expected, realized, actual, audit)
