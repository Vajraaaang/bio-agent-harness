"""Trusted synthetic roster, T06 vault and separately held ephemeral signing keys."""

from dataclasses import dataclass, replace
from hashlib import sha256
from itertools import product
from pathlib import Path
from struct import pack

from devharness.bio.estimands.design.blind import BlindRequest, BlindSnapshot
from devharness.bio.estimands.design.inputs import Admission
from devharness.bio.estimands.evidence import Builder
from devharness.bio.estimands.question import objective
from devharness.bio.measurement_v3.model import Plan
from devharness.bio.selection.policy import Influence, Program, Slot
from devharness.custody.v3.authority.exposure import hide, hide_object
from devharness.custody.v3.authority.identity import Cohort
from devharness.custody.v3.checkpoints.model import Version
from devharness.custody.v3.codec import Record, Refusal
from devharness.runtime.investigations.template import (
    Image,
    Scope,
    contracts,
    output_schema,
    protocol,
)
from devharness.runtime.storage.admission import fingerprint, reference

from ..contracts.make_vectors import uid
from ..contracts.schema import STAMP
from ..custody.fixtures import CODEC
from ..t03.fixtures import make
from ..t06.test_admission import Host, matrix
from ..t07.test_blind import raw_reference, setup_blind

IMAGE = Image(
    b"fixture code",
    b"handler 1",
    b"adapter",
    b"native",
    b"reference",
    b"locked",
    b"python",
    b"image",
    b"no random sampling",
)
SCOPE = Scope(
    uid(81),
    uid(82),
    uid(83),
    (uid(84), uid(85), uid(86)),
    (uid(87), uid(88)),
    (Version(entity_id=uid(99), revision=1),),
    1,
    uid(12),
    uid(13),
    uid(14),
    uid(20),
    uid(22),
    "f" * 64,
    300,
)
DISCOVERY = Cohort(uid(310), (uid(311),), (uid(312),), ("d" * 64,), "known")


def membership(snapshot: BlindSnapshot) -> tuple[Record, Record]:
    rows = snapshot.enrollment.rows
    units = CODEC.make(
        "Membership",
        dict(
            axis=CODEC.make("Axis", dict(keys=[r.key for r in rows])).digest,
            rows=[
                dict(
                    observation=r.key,
                    unit=r.unit,
                    block=r.block,
                    population=None,
                    role="repeated",
                    identity="1" * 64,
                )
                for r in rows
            ],
        ),
    )
    related = CODEC.make(
        "Relatedness",
        dict(blocks=[dict(block=r.block, members=[r.unit], evidence="1" * 64) for r in rows[::2]]),
    )
    return units, related


def law(snapshot: BlindSnapshot) -> Record:
    # Independent Cartesian-product support, using only the frozen pair order.
    rows = snapshot.enrollment.rows
    support = bytes(
        sum(bit << j for j, bit in enumerate(reversed(bits))) for bits in product((0, 1), repeat=8)
    )
    masses = pack("<Q", 256) + pack("<QQ", 1, 256) * 256
    return CODEC.make(
        "AssignmentLaw",
        dict(
            kind="paired_flip",
            units=CODEC.make("Axis", dict(keys=[r.unit for r in rows[::2]])).digest,
            blocks=membership(snapshot)[1].digest,
            arms=["control", "active"],
            mechanism="a" * 64,
            randomization="b" * 64,
            pairing_map=CODEC.make(
                "PairingMap",
                dict(
                    pairs=[
                        dict(unit=r.unit, first=r.key, second=rows[j + 1].key)
                        for j, r in enumerate(rows)
                        if j % 2 == 0
                    ]
                ),
            ).digest,
            support=raw_reference("paired-flips-lsb-8", pack("<Q", 256) + support, []),
            masses=raw_reference("assignment-mass", masses, ["numerator", "denominator"]),
        ),
    )


@dataclass
class Fixture:
    request: BlindRequest
    snapshot: BlindSnapshot
    assignment: bytes
    opening: bytes
    object_opening: bytes
    data: bytes
    cohort: Cohort

    def blind(self, key: str) -> BlindSnapshot | None:
        return self.snapshot if self.snapshot.digest() == key else None

    def admit(self, root: Path) -> Admission:
        # Actual T06 typed source attestation, all rows and the full count audit.
        e = self.snapshot.enrollment
        host = Host(root)
        m = matrix(self.data, e.source_observations, e.source_features)
        node = host.signed_matrix("root", self.data, m)
        rows = tuple(
            r.assigned(e.pairs.arms[int(i % 2 == ((self.assignment[0] >> (i // 2)) & 1))])
            for i, r in enumerate(e.rows)
        )
        node = node.model_copy(update=dict(metadata=rows, features=e.features))
        plan = Plan(
            version="measurement.fixture/1",
            environment=e.profile.environment,
            partition=e.partition,
            nodes=(node,),
        )
        host.approve(node)
        assert host.binding
        host.binding = replace(
            host.binding, manifest=plan.digest(), environment=plan.environment, cohort=self.cohort
        )
        proof = host.api.admit(plan.encode(), "2031-01-01T00:00:00.000000Z")
        if proof.refusal is not None:
            raise Refusal(proof.refusal)
        assert (
            proof.refusal is None
            and proof.authority
            and proof.authority == fingerprint(host.binding)
        )
        rev, receipt = next(host.api.history())
        return Admission(
            rev,
            receipt.encode(),
            plan.encode(),
            proof.encode(),
            proof.authority,
            self.cohort,
        )


def candidate(index: int, count: int, features: tuple[str, ...] = ("a", "b")) -> Fixture:
    source, request, _, _ = setup_blind(features)
    wire = Builder(CODEC)
    implementation, environment, _ = IMAGE.bind(wire)
    original = source.snapshot
    e = original.enrollment
    method = make(
        "MethodIdentity",
        supported_assays=["rna"],
        environment_digest=environment,
        implementation_digest=implementation,
        adapter_digest=wire.records[implementation].payload["adapter"],
        input_contracts=[output_schema(wire, name) for name in ("descriptor", "decision")],
        output_contracts=list(contracts(wire)[1]),
    )
    pairs = tuple(
        p.model_copy(
            update=dict(
                unit=uid(1000 + index * 10 + i),
                block=uid(2000 + index * 10 + i),
                first=f"{index}a{i}",
                second=f"{index}b{i}",
            )
        )
        for i, p in enumerate(e.pairs.pairs)
    )
    rows = tuple(
        r.model_copy(
            update=dict(unit=p.unit, block=p.block, key=k, specimen=k, library=k, sample=k)
        )
        for j, r in enumerate(e.rows)
        for p in (pairs[j // 2],)
        for k in ((p.first, p.second)[j % 2],)
    )
    e = e.model_copy(
        update=dict(
            pairs=e.pairs.model_copy(update=dict(pairs=pairs)),
            rows=rows,
            source_observations=tuple(r.key for r in rows[::-1]),
            partition=uid(500 + index),
            intent=uid(600 + index),
            slot_id=uid(650 + index),
            allocation_ppb=50_000_000 // count,
            profile=e.profile.model_copy(
                update=dict(
                    method=method.digest,
                    environment=environment,
                    implementation=implementation,
                    cohort_id=uid(402 + index),
                )
            ),
        )
    )
    registered = law(replace(original, enrollment=e))
    options = CODEC.make(
        "FisherOptions", CODEC.decode(original.options).payload | dict(law=registered.digest)
    )
    selection = protocol(
        wire, implementation, method.digest, wire.parameters({}, options=options.digest)
    )
    e = e.model_copy(update=dict(selection_protocol=selection))
    # Independent of score and treatment assignment. No information about the draw in the roster.
    values = tuple(range(1 + index, 1 + index + 16 * len(features)))
    data = pack(f"<{1 + len(values)}Q", 16, *values)
    obj = reference(CODEC, matrix(data, e.source_observations, e.source_features))
    protection, protected = hide_object(CODEC, e.partition, obj.raw)
    bits = bytes([2 + index])
    commitment, opening = hide(CODEC, e.intent, e.partition, registered.digest, bits)
    snapshot = BlindSnapshot(
        e,
        method.raw,
        registered.raw,
        options.raw,
        commitment.raw,
        protection.raw,
        original.validity,
    )
    cohort = Cohort(
        e.partition,
        tuple(p.unit for p in pairs),
        tuple(p.block for p in pairs),
        (sha256(data).hexdigest(),),
        "known",
    )
    return Fixture(request, snapshot, bits, opening.raw, protected.raw, data, cohort)


def enrollment(
    count: int = 1, features: tuple[str, ...] = ("a", "b")
) -> tuple[Program, list[Fixture]]:
    fixtures = [candidate(i, count, features) for i in range(count)]
    slots = []
    original = make(
        "Partition", id=DISCOVERY.partition_id, prior_use="known", source="software_fixture"
    )
    for item in fixtures:
        units, related = membership(item.snapshot)
        e = item.snapshot.enrollment
        partition = make(
            "Partition",
            id=e.partition,
            units=units.digest,
            relatedness=related.digest,
            overlap=e.profile.overlap_evidence,
            prior_use="known",
            source="software_fixture",
        )
        slots.append(Slot(e.slot_id, e.allocation_ppb, partition.raw, "screen", ()))
    program = Program(
        uid(680),
        uid(700),
        STAMP,
        "e" * 64,
        IMAGE.bind(Builder(CODEC))[0],
        50_000_000,
        original.raw,
        (DISCOVERY, *(item.cohort for item in fixtures)),
        (
            Influence("discovery", DISCOVERY.partition_id),
            Influence("screen", DISCOVERY.partition_id, features=("discovery",)),
            *(Influence(f"fresh{i}", item.cohort.partition_id) for i, item in enumerate(fixtures)),
        ),
        tuple(slots),
    )
    manifest = program.manifest(CODEC)
    for i, item in enumerate(fixtures):
        e = item.snapshot.enrollment.model_copy(update=dict(partition_manifest=manifest.digest))
        item.snapshot = replace(item.snapshot, enrollment=e)
        item.request = item.request.model_copy(update=dict(source=item.snapshot.digest()))
        second = alternative(item)
        slots[i] = replace(slots[i], alternatives=(item.request.digest(), second.request.digest()))
    return replace(program, slots=tuple(slots)), fixtures


def alternative(item: Fixture) -> Fixture:
    # A different, predeclared population interpretation of the paired endpoint.
    # Both populations contain the same complete roster in this synthetic example.
    question = item.request.question.model_copy(
        update=dict(
            population="baseline-positive animals",
            question="Sharp null within baseline-positive animals?",
        )
    )
    target = objective(
        Builder(CODEC), item.snapshot.enrollment.profile.scope, question, "confirmatory"
    )
    argument = CODEC.make(
        "ValidityArgument",
        CODEC.decode(item.snapshot.validity).payload | dict(sharp_null=target.null),
    )
    snapshot = replace(item.snapshot, validity=argument.raw)
    request = item.request.model_copy(update=dict(source=snapshot.digest(), question=question))
    return replace(item, snapshot=snapshot, request=request)
