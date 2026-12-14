"""A31/A35. Reconstruct the T00 law separately, including native mass and mask bytes."""

from dataclasses import dataclass, replace
from hashlib import sha256
from itertools import product
from pathlib import Path
from struct import pack

import pytest

from devharness.bio.estimands.design.blind import (
    BlindRequest,
    BlindRow,
    BlindSnapshot,
    Enrollment,
    Preflight,
    compile_blind,
    complete_family,
)
from devharness.bio.estimands.design.inputs import Formula
from devharness.bio.estimands.design.opened import Consumed, realize_fixture, verify_fixture
from devharness.bio.estimands.evidence import Builder, DesignRefusal
from devharness.bio.estimands.question import objective
from devharness.bio.estimands.support import Pair, PairedLaw
from devharness.bio.measurement_v3.model import Plan
from devharness.custody.v3.codec import Record, canonical
from devharness.runtime.storage.admission import reference

from ..contracts.make_vectors import uid
from ..custody.fixtures import CODEC
from ..t03.fixtures import PART, make
from .fixtures import Live, experiment, facts, question


def raw_reference(title: str, data: bytes, columns: list[str]) -> str:
    kind = "table" if columns else "binary"
    spec = canonical(["t07/1", title, kind, [[k, "uint64_le"] for k in columns]])
    schema = CODEC.make(
        "FormatSchema",
        dict(
            name=title,
            version="1",
            kind=kind,
            definition=sha256(spec).hexdigest(),
            columns=[dict(name=k, encoding="uint64_le", nullable=False) for k in columns],
        ),
    )
    return CODEC.make(
        "ObjectReference",
        dict(
            content_sha256=sha256(data).hexdigest(),
            byte_length=len(data),
            media_type="application/octet-stream",
            format_schema=schema.digest,
            tree_manifest=None,
        ),
    ).digest


def registered() -> Record:
    units = CODEC.make("Axis", dict(keys=[uid(1000 + i) for i in range(8)]))
    blocks = CODEC.make(
        "Relatedness",
        dict(
            blocks=[
                dict(block=uid(2000 + i), members=[uid(1000 + i)], evidence="1" * 64)
                for i in range(8)
            ]
        ),
    )
    pairs = CODEC.make(
        "PairingMap",
        dict(
            pairs=[dict(unit=uid(1000 + i), first=f"obs{i}0", second=f"obs{i}1") for i in range(8)]
        ),
    )
    masks = bytes(
        sum(2**i * bit for i, bit in enumerate(reversed(bits)))
        for bits in product((0, 1), repeat=8)
    )
    mass = pack("<Q", 256) + b"".join(pack("<QQ", 1, 256) for _ in masks)
    return CODEC.make(
        "AssignmentLaw",
        dict(
            kind="paired_flip",
            units=units.digest,
            blocks=blocks.digest,
            arms=["control", "active"],
            pairing_map=pairs.digest,
            mechanism="a" * 64,
            randomization="b" * 64,
            support=raw_reference("paired-flips-lsb-8", pack("<Q", 256) + masks, []),
            masses=raw_reference("assignment-mass", mass, ["numerator", "denominator"]),
        ),
    )


@dataclass
class Fixture:
    snapshot: BlindSnapshot
    observation: Consumed | None = None
    reads: int = 0
    live: Live | None = None

    def blind(self, key: str) -> BlindSnapshot | None:
        return self.snapshot if key == self.snapshot.digest() else None

    def consumed(self, freeze: str) -> Consumed | None:
        self.reads += 1
        if self.live is None or self.observation is None:
            return None
        current = self.live.resolve(self.live.snapshot.digest())
        if current is None or current.admission != self.observation.admission:
            return None
        return self.observation


def setup_blind(
    features: tuple[str, ...] = ("a", "b"), *, content: str = "3" * 64, bits: bytes = b"\x02"
) -> tuple[Fixture, BlindRequest, Record, Record]:
    profile, method = facts()
    profile = profile.model_copy(update={"assignment_evidence": None})
    pairs = PairedLaw(
        pairs=tuple(
            Pair(unit=uid(1000 + i), block=uid(2000 + i), first=f"obs{i}0", second=f"obs{i}1")
            for i in range(8)
        )
    )
    rows = tuple(
        BlindRow(
            key=k,
            sample=k,
            library=k,
            aliquot=None,
            specimen=k,
            unit=p.unit,
            block=p.block,
            time=None,
        )
        for p in pairs.pairs
        for k in (p.first, p.second)
    )
    e = Enrollment(
        profile=profile,
        partition=PART,
        partition_manifest="4" * 64,
        intent=uid(88),
        slot_id=uid(89),
        allocation_ppb=50_000_000,
        rows=rows,
        features=features,
        source_observations=tuple(r.key for r in reversed(rows)),
        source_features=features[::-1],
        pairs=pairs,
        mechanism="a" * 64,
        randomization="b" * 64,
        selection_protocol="e" * 64,
    )
    law = registered()
    options = CODEC.make(
        "FisherOptions",
        dict(
            statistic="paired_difference",
            sampling="exact",
            draws=0,
            tail="upper",
            ties_included=True,
            law=law.digest,
        ),
    )
    opening = CODEC.make(
        "AssignmentOpening",
        dict(
            intent_id=e.intent,
            partition_id=PART,
            assignment_law=law.digest,
            assignment=sha256(bits).hexdigest(),
            secret="a3" * 32,
        ),
    )
    obj = CODEC.make(
        "ProtectedObjectOpening", dict(partition_id=PART, object=content, secret="b2" * 32)
    )
    q = question().model_copy(update=dict(target="paired_sharp_null", direction="unspecified"))
    endpoint = objective(Builder(CODEC), profile.scope, q, "confirmatory")
    validity = make(
        "ValidityArgument", sharp_null=endpoint.null, endpoint="gene", randomization=e.mechanism
    )
    snapshot = BlindSnapshot(
        e,
        method,
        law.raw,
        options.raw,
        CODEC.make("AssignmentCommitment", dict(commitment=opening.digest)).raw,
        CODEC.make("ProtectedObjectCommitment", dict(commitment=obj.digest)).raw,
        validity.raw,
    )
    req = BlindRequest(
        version="paired.fixture/1",
        source=snapshot.digest(),
        question=q,
        formula=Formula(
            kind="paired",
            batch_levels=(),
            reference="control",
            incomplete="refuse",
            minimum_per_arm=2,
        ),
    )
    return Fixture(snapshot), req, opening, obj


def plan(pre: Preflight) -> Record:
    e = pre.snapshot.enrollment
    method = CODEC.decode(pre.snapshot.method).payload
    return make(
        "FrozenPlan",
        mode="confirmatory",
        aim=pre.objective.aim,
        estimand=pre.objective.estimand,
        design=pre.template.design,
        method=e.profile.method,
        environment_snapshot=e.profile.environment,
        implementation_snapshot=method["implementation_digest"],
        required_diagnostics=method["diagnostic_requirements"],
        testing_family=pre.family.key,
        parameter_manifest=pre.parameters,
        authorization_intent_id=e.intent,
        selection_protocol=e.selection_protocol,
        qualification_scope="d" * 64,
    )


def test_a35_before_consumption() -> None:
    source, req, _, _ = setup_blind(tuple(f"G{i:05}" for i in range(20_000)))
    with pytest.raises(DesignRefusal, match="RESOLUTION_UNATTAINABLE") as failure:
        realize_fixture(CODEC, source, req.encode(), "a" * 64)
    assert "1/256" in failure.value.condition and "1/500000" in failure.value.condition
    assert failure.value.spend is None and source.reads == 0


def test_a35_positive_and_plan_substitution() -> None:
    source, req, opening, obj = setup_blind(("A", "B", "C", "D", "E"))
    pre = compile_blind(CODEC, source, req.encode())
    records = {r.digest: r for r in pre.evidence.records}
    assert records[pre.family.key].name == "FamilyDefinition"
    assert not (
        {"AssignmentOpening", "ProtectedObjectOpening", "Observation", "DesignRealization"}
        & {r.name for r in records.values()}
    )
    assert len(pre.family.ordered) == 5
    for secret in (opening.payload["secret"], obj.payload["secret"], opening.payload["assignment"]):
        assert all(
            secret.encode() not in value
            for value in (*pre.evidence.objects, *(r.raw for r in records.values()))
        )
    assert source.reads == 0
    fixed = plan(pre)
    family = complete_family(CODEC, pre, fixed.raw)
    assert family.payload == records[pre.family.key].payload | {"plan_digest": fixed.digest}
    for field in ("design", "method", "parameter_manifest", "testing_family", "estimand", "aim"):
        other = CODEC.make("FrozenPlan", fixed.payload | {field: "9" * 64})
        with pytest.raises(DesignRefusal, match="FAMILY_MISMATCH"):
            complete_family(CODEC, pre, other.raw)
    with pytest.raises(DesignRefusal, match="SPEND_REQUIRED"):
        realize_fixture(CODEC, source, req.encode(), pre.digest)


def test_illegal_law_or_test() -> None:
    source, req, _, _ = setup_blind()
    snap = source.snapshot
    e = snap.enrollment
    for field in (
        "units",
        "blocks",
        "support",
        "masses",
        "pairing_map",
        "mechanism",
        "randomization",
    ):
        source.snapshot = replace(
            snap, law=CODEC.make("AssignmentLaw", registered().payload | {field: "7" * 64}).raw
        )
        changed = req.model_copy(update=dict(source=source.snapshot.digest()))
        with pytest.raises(DesignRefusal, match="INVALID_PROCEDURE"):
            compile_blind(CODEC, source, changed.encode())
    bad_options = CODEC.make(
        "FisherOptions",
        CODEC.decode(snap.options).payload | dict(sampling="uniform_plus_one", draws=999999),
    )
    for update in (
        dict(options=bad_options.raw),
        dict(enrollment=e.model_copy(update=dict(rows=e.rows[::-1]))),
        dict(enrollment=e.model_copy(update=dict(rows=e.rows[1:]))),
        dict(enrollment=e.model_copy(update=dict(features=("a", "a")))),
        dict(validity=make("ValidityArgument", sharp_null="8" * 64).raw),
    ):
        source.snapshot = replace(snap, **update)
        with pytest.raises(DesignRefusal):
            compile_blind(
                CODEC, source, req.model_copy(update=dict(source=source.snapshot.digest())).encode()
            )
    assert source.reads == 0


def consumed(
    tmp_path: Path, bits: bytes = b"\x02"
) -> tuple[Fixture, BlindRequest, Preflight, Consumed]:
    host, _ = experiment(tmp_path, paired=True, mask=2)
    admitted = host.snapshot.admission
    matrix = Plan.read(admitted.manifest).nodes[-1].matrix
    source, req, opening, obj = setup_blind(content=reference(CODEC, matrix).digest, bits=bits)
    pre = compile_blind(CODEC, source, req.encode())
    fixed = plan(pre)
    source.live = host
    source.observation = Consumed(
        "c" * 64,
        pre.digest,
        fixed.raw,
        complete_family(CODEC, pre, fixed.raw).raw,
        admitted,
        opening.raw,
        obj.raw,
        bits,
    )
    return source, req, pre, source.observation


def test_reconstruction_after_spend(tmp_path: Path) -> None:
    source, req, pre, obs = consumed(tmp_path / "first")
    result = realize_fixture(CODEC, source, req.encode(), pre.digest)
    data = result.inputs
    expected = ("active", "control", "control", "active") + ("active", "control") * 6
    assert data.arms == expected and data.log_offsets is None
    assert data.x == tuple(
        (*[float(i // 2 == j) for j in range(8)], 0.5 if arm == "active" else -0.5)
        for i, arm in enumerate(expected)
    )
    assert data.observations == tuple(r.key for r in source.snapshot.enrollment.rows)
    assert (
        verify_fixture(CODEC, source, req.encode(), pre.digest, result.digest, data.encode())
        == data
    )
    with pytest.raises(DesignRefusal) as failure:
        verify_fixture(CODEC, source, req.encode(), pre.digest, result.digest, b"{}")
    assert failure.value.spend == obs.spend
    other, _ = experiment(tmp_path / "second", paired=True, mask=2, size=4)
    prior = source.live
    for changed in (
        replace(obs, assignment=b"\x03"),
        replace(obs, assignment=b"\x02\x00"),
        replace(obs, admission=other.snapshot.admission),
        replace(obs, family=obs.plan),
        replace(obs, plan=obs.family),
        replace(obs, object_opening=obs.assignment_opening),
    ):
        source.live = prior if changed.admission == obs.admission else other
        source.observation = changed
        with pytest.raises(DesignRefusal) as failure:
            realize_fixture(CODEC, source, req.encode(), pre.digest)
        assert failure.value.spend == obs.spend


def test_assignment_opening_must_agree_with_actual_arms(tmp_path: Path) -> None:
    source, req, pre, obs = consumed(tmp_path, b"\x03")
    with pytest.raises(DesignRefusal, match="DESIGN_MISMATCH") as failure:
        realize_fixture(CODEC, source, req.encode(), pre.digest)
    assert failure.value.spend == obs.spend


@pytest.mark.parametrize("axis", ["source_observations", "source_features"])
def test_admitted_permutation_must_be_prespecified(tmp_path: Path, axis: str) -> None:
    source, req, _, obs = consumed(tmp_path)
    e = source.snapshot.enrollment
    e = e.model_copy(update={axis: getattr(e, axis)[::-1]})
    source.snapshot = replace(source.snapshot, enrollment=e)
    req = req.model_copy(update=dict(source=source.snapshot.digest()))
    pre = compile_blind(CODEC, source, req.encode())
    fixed = plan(pre)
    source.observation = replace(
        obs, freeze=pre.digest, plan=fixed.raw, family=complete_family(CODEC, pre, fixed.raw).raw
    )
    with pytest.raises(DesignRefusal, match="DESIGN_MISMATCH"):
        realize_fixture(CODEC, source, req.encode(), pre.digest)
