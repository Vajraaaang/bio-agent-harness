"""Q33. This public upstream capture never supplies trial truth or authority."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from devharness.bio.estimands.design.blind import BlindRow, compile_blind, complete_family
from devharness.bio.estimands.design.inputs import Admission, Controls, object_reference
from devharness.bio.estimands.design.inputs import Snapshot as InputSnapshot
from devharness.bio.estimands.design.opened import Consumed, realize_fixture
from devharness.bio.estimands.design.records import relationships
from devharness.bio.estimands.evidence import Builder
from devharness.bio.estimands.support import Pair, PairedLaw, assignment_law
from devharness.bio.measurement_v3.model import Node, Plan
from devharness.bio.methods.fisher.candidate import Premises
from devharness.bio.methods.registry import Method
from devharness.bio.qualification.contracts import (
    Snapshot,
    detached,
    restrict_seal,
    validate_artifact,
    validate_capture,
    validate_judgment,
)
from devharness.custody.v3.authority.identity import Cohort
from devharness.custody.v3.checkpoints.model import Admit, Asset
from devharness.custody.v3.codec import Refusal
from devharness.custody.v3.domain import ELIGIBILITY
from devharness.runtime.backends.expression.pins import Pins, pin
from devharness.runtime.backends.expression.worker import STREAM, FixtureWorker, Trial
from devharness.runtime.eligibility.service import Coordinator
from devharness.runtime.storage import Counts, Scope, Source
from devharness.runtime.storage.admission import evidence, reference, statement

from ...custody.fixtures import ACTOR, CODEC
from ...custody.test_codec import CONTEXT, PIN
from ...t02.test_paths import Policy, V, use
from ...t02.test_paths import key as fixture_key
from ...t03.fixtures import END, make
from ...t06.test_admission import Host
from ...t07.fixtures import Live
from ...t07.test_blind import plan, setup_blind
from ...t10.test_storage import current
from ...t11.fixtures import admitted, keyed
from ...t11.test_fisher import Sharp, synthetic
from ...t11.test_worker import diagnostic
from .test_baseline import records
from .vectors import HERE, Corpus, Row, h, text, uid


def nine(path: Path, c: Corpus, flip: bool, existing: Host | None = None, index: int = 0) -> Sharp:
    """One charged development control, exact first cell. All potential counts are one."""
    c.physical = True
    partition = uid(500 + c.ordinal - 1)
    c.policy["attempts"][-1]["partition"] = partition
    if not c.host_rows:
        c.cases()
        c.charge()
    origin = c.origins[index]["members"]
    mask = c.truth[index]["mask"] ^ int(flip)
    bits = mask.to_bytes(2, "little")
    rows = tuple(
        BlindRow(
            key=k,
            sample=origin[i]["sample"],
            library=origin[i]["library"],
            specimen=origin[i]["specimen"],
            aliquot=None,
            unit=origin[i]["unit"],
            block=origin[i]["block"],
            time=None,
        )
        for i, k in enumerate(c.names())
    )
    measured = tuple(
        r.assigned("active" if i % 2 == ((mask >> (i // 2)) & 1) else "control")
        for i, r in enumerate(rows)
    )
    host = existing or Host(path.resolve())
    features = ("a", "b")
    values = tuple(
        (1, 2 if c.order[index]["alternative"] and m.arm == "active" else 1) for m in measured
    )
    node = keyed(host, "fixture", measured, features, values, shuffle=c.reordered)
    # Equal count matrices can have distinct retained synthetic acquisition receipts.
    if c.offset or index:
        number = c.offset + index
        source_record = CODEC.make(
            "SourceRecord",
            dict(
                CODEC.decode(host.sources["fixture"]).payload,
                recorded_at=f"2029-12-31T23:59:59.{number:06d}Z",
            ),
        )
        host.sources["fixture"] = source_record.raw
        node = node.model_copy(update=dict(source=source_record.digest))
        att = host.key.sign(
            "Attestation",
            purpose="source",
            subject=statement(CODEC, node).digest,
            actor_id=host.key.pin.actor,
        )
        node = node.model_copy(update=dict(attestation=att.raw.decode()))
    pins = pin(CODEC, Method.FISHER)
    if c.ordinal == 1 and index == c.probe == 0:
        cut, worker = admitted(host, (node,), pins, units=9)
    else:
        cut, worker = admit_next(host, node, partition, pins, c.offset + index * 100)
    source, req, _, obj = setup_blind(
        features, content=reference(CODEC, node.matrix).digest, bits=bits
    )
    snap = source.snapshot
    e = snap.enrollment
    ident = pins.registration.identity
    profile = e.profile.model_copy(
        update=dict(
            method=ident.digest,
            environment=pins.environment,
            implementation=ident.payload["implementation_digest"],
        )
    )
    pairs = PairedLaw(
        pairs=tuple(
            Pair(unit=r.unit, block=r.block, first=r.key, second=rows[i + 1].key)
            for i, r in enumerate(rows)
            if i % 2 == 0
        )
    )
    e = e.model_copy(
        update=dict(
            profile=profile,
            rows=rows,
            pairs=pairs,
            source_features=node.matrix.features,
            partition=partition,
            intent=uid(c.offset + 88 + index),
            source_observations=node.matrix.observations,
            slot_id=c.order[index]["slot"],
            allocation_ppb=c.order[index]["allocation_ppb"],
        )
    )
    wire = Builder(CODEC)
    blocks = relationships(wire, profile, measured)
    law = assignment_law(
        wire, pairs, blocks=blocks, mechanism=e.mechanism, randomization=e.randomization
    )
    options = CODEC.make("FisherOptions", dict(CODEC.decode(snap.options).payload, law=law))
    opening = CODEC.make(
        "AssignmentOpening",
        dict(
            intent_id=e.intent,
            partition_id=e.partition,
            assignment_law=law,
            assignment=h(bits),
            secret="a3" * 32,
        ),
    )
    obj = CODEC.make("ProtectedObjectOpening", dict(obj.payload, partition_id=partition))
    source.snapshot = replace(
        snap,
        enrollment=e,
        object_commitment=CODEC.make("ProtectedObjectCommitment", dict(commitment=obj.digest)).raw,
        method=ident.raw,
        law=wire.records[law].raw,
        options=options.raw,
        commitment=CODEC.make("AssignmentCommitment", dict(commitment=opening.digest)).raw,
    )
    raw = req.model_copy(update=dict(source=source.snapshot.digest())).encode()
    pre = compile_blind(CODEC, source, raw)
    fixed = plan(pre)
    premises = Premises(
        law=law,
        validity=CODEC.decode(snap.validity).digest,
        endpoint="raw_gene_count",
        labels="fixed",
        normalization="none",
        inclusion="complete",
        interference="none",
        partial_null="endpoint_fixed_for_every_assignment",
    )
    controls = Controls(
        profile=profile,
        incomplete_units=(),
        exposures=(),
        annotation=None,
        included_features=features,
        minimum_cells=0,
    )
    source.live = Live(host, InputSnapshot(cut, controls, ident.raw))
    source.observation = Consumed(
        "c" * 64,
        pre.digest,
        fixed.raw,
        complete_family(CODEC, pre, fixed.raw).raw,
        cut,
        opening.raw,
        obj.raw,
        bits,
    )
    actual = realize_fixture(CODEC, source, raw, pre.digest)
    trial = Trial(Method.FISHER, actual.digest, preflight=pre.digest, premises=premises.encode())
    return Sharp(worker, source, trial, raw, actual.inputs.encode())


def live(
    path: Path,
    full: bool = False,
    flip: bool = False,
    forged_source: bool = False,
    *,
    previous: Corpus | None = None,
    existing: Host | None = None,
    reorder: bool = False,
    wrong_axis: str = "",
    fault: str = "",
    series: Corpus | None = None,
    all_completed: bool = False,
    index: int = 0,
) -> tuple[Corpus, Row, tuple[tuple[int, str, bytes], ...]]:
    wire = Builder(CODEC)
    wire.add("ClaimClasses", permitted=["fisher_sharp_null"])
    pins = pin(CODEC, Method.FISHER)
    original = records(wire.freeze(), pins.evidence, pins.registration.evidence)
    if not full:
        s = synthetic(path.resolve())
        assert s.source.live
        existing = s.source.live.host
    existing = existing or Host(path.resolve())
    c = series or Corpus(
        {k: v.encode() for k, v in original.items()}, source_key=existing.key.public.payload["key"]
    )
    if previous:
        c.advance(previous, uid(500 + previous.ordinal))
    if not all_completed and series is None:
        index = c.probe
    c.all_completed = all_completed or series is not None
    c.reordered = reorder
    c.wrong_axis = wrong_axis
    if full:
        s = nine(path, c, flip, existing, index)
    if fault:
        from unittest.mock import patch

        error = RuntimeError("power loss") if fault == "crash" else Refusal("INPUT_MISMATCH")
        with patch.object(existing.store, "stage", side_effect=error), pytest.raises(type(error)):
            s.evaluate()
        result = None
    else:
        result = s.evaluate()
    obs = s.source.observation
    assert obs and s.source.live and s.trial.premises
    host = s.source.live.host
    assert host.binding
    journal = tuple(host.store.domain_history(STREAM))[-2:]
    start_revision, actor, _ = journal[0]
    rev = start_revision + 1
    end = journal[1][2] if len(journal) == 2 else None
    archive = json.loads(end).get("archive") if end else None
    cut = obs.admission
    put = c.put
    node = Plan.read(cut.manifest).nodes[0]
    root = host.store.objects.path
    object_reference(wire, node.matrix)
    c.objects.update({k: v.encode() for k, v in records(wire.freeze()).items()})
    binding = host.binding
    if forged_source:
        # A valid fixture signature over the true u64 statement, yet the source claims f64.
        bad = object_reference(wire, node.matrix.model_copy(update=dict(format="f64")))
        source = CODEC.make(
            "SourceRecord", dict(CODEC.decode(binding.sources[0]).payload, original=bad)
        )
        node = node.model_copy(update=dict(source=source.digest))
        att = host.key.sign(
            "Attestation",
            purpose="source",
            subject=statement(CODEC, node).digest,
            actor_id=host.key.pin.actor,
        )
        node = node.model_copy(update=dict(attestation=att.raw.decode()))
        manifest = Plan.read(cut.manifest).model_copy(update=dict(nodes=(node,)))
        binding = replace(
            binding, manifest=manifest.digest(), sources=(source.raw,), scales=(node.digest(),)
        )
        signed = CODEC.make(
            "SignedSource", dict(statement=statement(CODEC, node).digest, attestation=att.digest)
        )
        proof = text(
            dict(
                json.loads(cut.proof),
                manifest=manifest.digest(),
                authority=h(evidence(binding)),
                signed_sources=[signed.digest],
            )
        )
        receipt = text(
            dict(
                json.loads(cut.receipt),
                manifest=manifest.digest(),
                proof=h(proof),
                length=len(proof),
                manifest_length=len(manifest.encode()),
            )
        )
        cut = replace(cut, manifest=manifest.encode(), proof=proof, receipt=receipt)
        c.objects.update({k: v.encode() for k, v in records(wire.freeze()).items()})
    for raw in [host.key.public.raw, *binding.sources]:
        c.objects[CODEC.decode(raw).digest] = raw
    admission = put(
        "Admission",
        dict(
            revision=cut.revision,
            receipt=put("AdmissionReceipt", cut.receipt),
            manifest=put("Manifest", cut.manifest),
            proof=put("Proof", cut.proof),
            authority=put("Binding", evidence(binding)),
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
            time=None,
            assay="rna",
            observations="bulk",
            unit="UMI",
            layer="X",
            unit_field="mouse_tag",
            exposure="arm",
            numerator="active",
            denominator="control",
            target="paired_sharp_null",
            contrast="active_minus_control",
            direction="unspecified",
            namespace="genes",
            build="v1",
        ),
    )
    spec = json.loads(c.objects[c.order[index]["definition"]["content"]])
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
    if full:
        family = c.order[index]["family"]
        definition = c.order[index]["definition"]
        schedule = [p.model_dump(mode="json") for p in b.enrollment.pairs.pairs]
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
            mask=int.from_bytes(obs.assignment, "little"),
            design=put("Design", s.actual),
            **{k: control[k] for k in ("proof", "receipt", "matrix", "source", "key")},
        ),
    )
    cap = dict(
        facts=facts,
        version="expression.fixture.capture/2",
        scope=c.ids["Scope"],
        snapshot=snap,
        enrollment=put("Enrollment", b.enrollment.encode()),
        request=put("BlindRequest", s.raw),
        consumed=consumed,
        premises=put("Premises", s.trial.premises),
        actual=put("Design", s.actual),
        archive=put("Archive", (root / archive).read_bytes()) if archive else None,
        journal=dict(
            actor=actor,
            revision=rev - 1,
            start=put("Delta", journal[0][2]),
            terminal=put("Delta", end) if end else None,
        ),
        detached=json.loads(
            (HERE.parents[3] / "docs/v3/tasks/T13/01/detached-eight.json").read_bytes()
        ),
        authority="NONE",
        clinical_release_allowed=False,
    )
    c.subject = text(
        dict(
            actor=actor,
            revision=rev - 1,
            subject=s.trial.subject(s.worker.scope),
            method=pins.registration.identity.digest,
            design=s.trial.design,
            preflight=s.trial.preflight,
            premises=h(s.trial.premises),
            admission_revision=cut.revision,
            receipt=h(cut.receipt),
            proof=h(cut.proof),
            assignment=h(obs.assignment),
        )
    )
    if full:
        cap["detached"] = detached(9)
        if not result:
            c.host_rows.extend(journal)
            c.host_subjects[start_revision] = c.subject
            return c, cap, journal
        observed = [
            dict(
                feature=r.payload["feature_id"],
                hypothesis=r.payload["hypothesis_digest"],
                status="estimated",
                effect=r.payload["effect"],
                p=r.payload["p_value"],
                q=r.payload["q_bh"],
                holm=r.payload["adjusted_p_holm"],
                convergence="exact",
                reason=None,
                diagnostic=diagnostic(result, i)["details"],
            )
            for i, r in enumerate(result.rows)
        ]
        raw = json.loads(s.actual)
        projection = json.loads(
            (HERE.parents[3] / "docs/v3/tasks/T13/01/v2/formats.json").read_bytes()
        )
        current = dict(
            request=cap["request"],
            rows=observed,
            projection={k: raw[k] for k in projection["design_projection"]},
            execution=dict(
                outcome="COMPLETED",
                method_attempt=result.attempt,
                admission=admission,
                proof=control["proof"],
                realization=cap["actual"],
                consumed=consumed,
                archive=cap["archive"],
                capture=put("Capture", cap),
                refusal=None,
            ),
        )
        if series is not None:
            c.actuals[index] = current
        else:
            c.actual = current
        c.host_rows.extend(journal)
        c.host_subjects[rev - 1] = c.subject
    return c, cap, journal


def test_q33_original_fixture(tmp_path: Path) -> None:
    c, cap, journal = live(tmp_path)
    snap = Snapshot(
        CONTEXT, PIN, text(c.policy), tuple(c.objects.items()), journal, subjects=(c.subject,)
    )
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


@pytest.mark.parametrize("flip", [False, True])
def test_completed_and_contradictory_mask(tmp_path: Path, flip: bool) -> None:
    c, cap, journal = live(tmp_path, True, flip)
    c.seal()

    def snapshot() -> Snapshot:
        return Snapshot(
            CONTEXT,
            PIN,
            text(c.policy),
            tuple(c.objects.items()),
            journal,
            floors=(text(c.floor()),),
            subjects=(c.subject,),
        )

    # Both physical fixtures are legitimate captures. Only one matches the hidden opening.
    seal = c.objects[c.ids["ObservationSeal"]]
    exposed = restrict_seal(seal, snapshot())
    validate_artifact(seal, exposed, "ObservationSeal")
    c.judge()

    def open_cut() -> tuple[bytes, tuple[tuple[str, bytes], ...]]:
        known = dict(exposed.objects)
        return c.objects[c.ids["Judgment"]], tuple(
            (k, v) for k, v in c.objects.items() if k not in known
        )

    if flip:
        with pytest.raises(Refusal, match="INPUT_MISMATCH"):
            validate_judgment(seal, exposed, open_cut)
    else:
        assert validate_judgment(seal, exposed, open_cut).digest == c.ids["Judgment"]
        c.assess()
        c.close()
        held = validate_artifact(c.objects[c.ids["Hold"]], snapshot(), "Hold")
        assert not held.payload["enabled"]


def test_original_object_reference_is_mandatory(tmp_path: Path) -> None:
    c, cap, journal = live(tmp_path, forged_source=True)
    snap = Snapshot(
        CONTEXT, PIN, text(c.policy), tuple(c.objects.items()), journal, subjects=(c.subject,)
    )
    with pytest.raises(Refusal, match="COUNT_ANCESTRY"):
        validate_capture(text(cap), snap)


def test_capture_against_independent_subject_and_endpoint(tmp_path: Path) -> None:
    c, cap, journal = live(tmp_path)
    start = journal[0]
    # A closed refusal double with the original subject, no fabricated output.
    refusal = text(dict(json.loads(start[2]), state="refused", reason="INVALID_RESULT"))
    failed = dict(cap, journal=dict(cap["journal"], terminal=c.put("Delta", refusal)), archive=None)
    log = (start, (start[0] + 1, start[1], refusal))

    def snapshot() -> Snapshot:
        return Snapshot(
            CONTEXT, PIN, text(c.policy), tuple(c.objects.items()), log, subjects=(c.subject,)
        )

    assert validate_capture(text(failed), snapshot()) == b"[]"
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        validate_capture(text(failed), replace(snapshot(), subjects=()))
    for k, v in (
        ("design", "a" * 64),
        ("admission_revision", 2),
        ("assignment", h(b"\x03")),
        ("method", "b" * 64),
        ("preflight", "e" * 64),
        ("subject", "f" * 64),
    ):
        binding = text(dict(json.loads(c.subject), **{k: v}))
        with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
            validate_capture(text(failed), replace(snapshot(), subjects=(binding,)))
    original = json.loads(c.objects[cap["consumed"]["content"]])
    prior = json.loads(c.objects[original["admission"]["content"]])
    changed = c.put("Admission", dict(prior, revision=prior["revision"] + 1))
    consumed = c.put("Consumption", dict(original, admission=changed))
    with pytest.raises(Refusal):
        validate_capture(text(dict(failed, consumed=consumed)), snapshot())
    enrollment = json.loads(c.objects[cap["enrollment"]["content"]])
    enrollment["profile"]["implementation"] = "f" * 64
    altered = c.put("Enrollment", enrollment)
    with pytest.raises(Refusal, match="INPUT_MISMATCH"):
        validate_capture(text(dict(failed, enrollment=altered)), snapshot())
    facts = json.loads(c.objects[cap["facts"]["content"]])
    family = json.loads(c.objects[facts["family"]["content"]])
    for key, value in (("unit", "reads"), ("layer", "Y"), ("exposure", "drug")):
        wrong = c.put("Family", dict(family, **{key: value}))
        facts_file = c.put("Eligibility", dict(facts, family=wrong))
        with pytest.raises(Refusal, match="SCOPE_CHANGED"):
            validate_capture(text(dict(failed, facts=facts_file)), snapshot())


def test_admission_only_same_bytes_different_roster(tmp_path: Path) -> None:
    from .vectors import CLOCK, payload

    c, _, journal = live(tmp_path, True)
    c.seal()
    matched = payload(c.objects, c.winners[c.probe])
    received = Corpus({k: c.objects[k] for k in c.original}, source_key=c.source_key)
    received.objects.update(c.objects)
    received.physical = True
    received.admission_only = True
    received.policy["attempts"][0]["partition"] = uid(500)
    received.cases()
    received.seal()
    c = received
    foreign = next(i for i in (2, 3) if not c.order[i]["alternative"])
    other = payload(c.objects, c.winners[foreign])
    assert c.rows[c.probe]["blind_input"] == c.rows[foreign]["blind_input"]
    assert c.rows[c.probe]["units"] != c.rows[foreign]["units"]
    cause = c.put(
        "Incident",
        dict(
            actor=uid(50),
            instant=CLOCK,
            stage="ADMISSION",
            cause="UNAVAILABLE",
            affected=["a", "b"],
            original=None,
            native=None,
            trace=None,
        ),
    )
    for same in (True, False):
        changed = dict(
            other,
            admission=matched["admission"],
            proof=matched["proof"],
            refusal=cause,
            start=payload(c.objects, c.winners[c.probe if same else foreign])["start"],
        )
        key = c.add("Execution", changed)
        snap = Snapshot(
            CONTEXT,
            PIN,
            text(c.policy),
            tuple(c.objects.items()),
            journal,
            floors=(text(c.floor()),),
            subjects=(),
        )
        if same:
            assert validate_artifact(c.objects[key], snap, "Execution").digest == key
        else:
            with pytest.raises(Refusal, match="KEY_MISMATCH"):
                validate_artifact(c.objects[key], snap, "Execution")


def admit_next(
    host: Host, node: Node, partition: str, pins: Pins, offset: int
) -> tuple[Admission, FixtureWorker]:
    """Fresh T06 fixture admission in the same original-context disposable store."""
    plan = host.approve(node).model_copy(
        update=dict(partition=partition, environment=pins.environment)
    )
    cohort = Cohort(
        partition,
        tuple(sorted({str(m.unit) for m in node.metadata})),
        tuple(sorted({str(m.block) for m in node.metadata})),
        (node.matrix.content,),
        "known",
    )
    assert host.binding
    host.binding = replace(
        host.binding, cohort=cohort, manifest=plan.digest(), environment=pins.environment
    )
    proof = host.api.admit(plan.encode(), END)
    assert proof.authority and proof.refusal is None
    rev, receipt = list(host.api.history())[-1]
    cut = Admission(rev, receipt.encode(), plan.encode(), proof.encode(), proof.authority, cohort)
    artifact = Source(
        id=uid(offset + 11),
        content=node.matrix.content,
        size=node.matrix.size,
        counts=Counts(revision=rev, manifest=plan.digest(), proof=proof.digest()),
    )
    if host.store.domain_read(ELIGIBILITY)[0]:
        coordinator = Coordinator(host.store, Policy())
        branch = make("Branch", id=uid(offset + 42), study_id=uid(offset + 21))
        digest = artifact.artifact(CODEC).digest
        coordinator.execute(
            ACTOR,
            uid(offset + 400),
            coordinator.revision,
            Admit(
                branch=branch.digest,
                admission=fixture_key(f"root-{offset}"),
                roots=(Asset(key=digest, versions=V),),
            ),
        )
        scope = Scope(branch=branch.raw.decode(), request=use(digest, branch.digest))
    else:
        coordinator, scope = current(host, artifact)
    return cut, FixtureWorker(coordinator, host.api, scope, artifact)
