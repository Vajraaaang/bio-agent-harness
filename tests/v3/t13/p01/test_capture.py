"""Q33. This public upstream capture never supplies trial truth or authority."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from devharness.bio.estimands.design.inputs import object_reference
from devharness.bio.estimands.evidence import Builder
from devharness.bio.measurement_v3.model import Plan
from devharness.bio.methods.registry import Method
from devharness.bio.qualification.contracts import (
    Snapshot,
    detached,
    validate_artifact,
    validate_capture,
)
from devharness.custody.v3.codec import Refusal
from devharness.runtime.backends.expression.pins import pin
from devharness.runtime.backends.expression.worker import STREAM
from devharness.runtime.storage.admission import evidence

from ...custody.fixtures import CODEC
from ...custody.test_codec import CONTEXT, PIN
from ...t11.test_fisher import synthetic
from .test_baseline import records
from .vectors import HERE, Corpus, Row, text


def live(path: Path) -> tuple[Corpus, Row, tuple[tuple[int, str, bytes], ...]]:
    s = synthetic(path.resolve())
    s.evaluate()
    obs = s.source.observation
    assert obs and s.source.live and s.trial.premises
    host = s.source.live.host
    assert host.binding
    journal = tuple(host.store.domain_history(STREAM))
    (_, actor, _), (rev, _, end) = journal
    archive = json.loads(end)["archive"]
    cut = obs.admission
    wire = Builder(CODEC)
    wire.add("ClaimClasses", permitted=["fisher_sharp_null"])
    pins = pin(CODEC, Method.FISHER)
    original = records(wire.freeze(), pins.evidence, pins.registration.evidence)
    c = Corpus({k: v.encode() for k, v in original.items()})
    put = c.put
    node = Plan.read(cut.manifest).nodes[0]
    root = host.store.objects.path
    object_reference(wire, node.matrix)
    c.objects.update({k: v.encode() for k, v in records(wire.freeze()).items()})
    for raw in [host.key.public.raw, *host.binding.sources]:
        c.objects[CODEC.decode(raw).digest] = raw
    admission = put(
        "Admission",
        dict(
            revision=cut.revision,
            receipt=put("AdmissionReceipt", cut.receipt),
            manifest=put("Manifest", cut.manifest),
            proof=put("Proof", cut.proof),
            authority=put("Binding", evidence(host.binding)),
            source=node.source,
            key=host.key.public.digest,
            matrix=put("Counts", (root / node.matrix.content).read_bytes()),
        ),
    )
    consumed = put(
        "Consumption",
        dict(
            spend=obs.spend,
            freeze=obs.freeze,
            plan=obs.plan.decode(),
            family=obs.family.decode(),
            admission=admission,
            assignment_opening=obs.assignment_opening.decode(),
            object_opening=obs.object_opening.decode(),
            assignment=put("Mask", obs.assignment),
        ),
    )
    b = s.source.snapshot
    snap = {
        k: getattr(b, k).decode()
        for k in ("method", "law", "options", "commitment", "object_commitment", "validity")
    }
    family = put(
        "Family",
        dict(
            features=list("abcde"),
            population="observed",
            time="unrestricted",
            contrast="active_minus_control",
            direction="unspecified",
            namespace="genes",
            build="v1",
        ),
    )
    spec = json.loads(c.objects[c.cells[0]["definition"]["content"]])
    definition = put("Definition", dict(spec, pairs=8, mass=[1, 256]))
    schedule = [
        dict(
            unit=f"00000000-0000-4000-8000-{1000 + i:012d}",
            block=f"00000000-0000-4000-8000-{2000 + i:012d}",
            first=f"obs{i}0",
            second=f"obs{i}1",
        )
        for i in range(8)
    ]
    control = json.loads(c.objects[admission["content"]])
    facts = put(
        "Eligibility",
        dict(
            method=c.scope["method"],
            environment=c.scope["environment"],
            implementation=c.scope["implementation"],
            family=family,
            definition=definition,
            schedule=schedule,
            mask=2,
            design=put("Design", s.actual),
            **{k: control[k] for k in ("proof", "receipt", "matrix", "source", "key")},
        ),
    )
    cap = dict(
        facts=facts,
        version="expression.fixture.capture/1",
        scope=c.ids["Scope"],
        snapshot=snap,
        enrollment=put("Enrollment", b.enrollment.encode()),
        request=put("BlindRequest", s.raw),
        consumed=consumed,
        premises=put("Premises", s.trial.premises),
        actual=put("Design", s.actual),
        archive=put("Archive", (root / archive).read_bytes()),
        journal=dict(
            actor=actor,
            revision=rev - 1,
            start=put("Delta", journal[0][2]),
            terminal=put("Delta", end),
        ),
        detached=json.loads(
            (HERE.parents[3] / "docs/v3/tasks/T13/01/detached-eight.json").read_bytes()
        ),
        authority="NONE",
        clinical_release_allowed=False,
    )
    return c, cap, journal


def test_q33_original_fixture(tmp_path: Path) -> None:
    c, cap, journal = live(tmp_path)
    snap = Snapshot(CONTEXT, PIN, text(c.policy), tuple(c.objects.items()), journal)
    assert len(cap["detached"]) == 70 and cap["detached"] == detached(8)
    raw = text(cap)
    result = json.loads(validate_capture(raw, snap))
    assert len(result) == 5 and result[0]["p"] == 1 / 256 and result[0]["holm"] == 5 / 256
    assert [r["feature"] for r in result] == list("abcde")
    with pytest.raises(Refusal):
        validate_artifact(raw, snap, "Scope")
    with pytest.raises(Refusal):
        validate_capture(raw, replace(snap, journal=()))
    for mutation in (
        dict(cap, authority="GRANT"),
        dict(cap, detached=cap["detached"][:-1]),
        dict(cap, detached=list(reversed(cap["detached"]))),
    ):
        with pytest.raises(Refusal):
            validate_capture(text(mutation), snap)
    for role in ("Proof", "Counts", "Design", "Archive"):
        key = next(k for k, v in c.roles.items() if v == role)
        forged = tuple((k, v if k != key else b"X" + v[1:]) for k, v in snap.objects)
        with pytest.raises(Refusal):
            validate_capture(raw, replace(snap, objects=forged))
    consume = json.loads(c.objects[cap["consumed"]["content"]])
    plan = json.loads(consume["plan"])
    plan["payload"]["workflow"] = "d" * 64
    moved = c.put("Consumption", dict(consume, plan=text(plan).decode()))
    with pytest.raises(Refusal, match="INPUT_MISMATCH"):
        validate_capture(
            text(dict(cap, consumed=moved)), replace(snap, objects=tuple(c.objects.items()))
        )
