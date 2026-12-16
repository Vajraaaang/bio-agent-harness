"""Successor prefix checks at the last durable operation, including unfinished cuts."""

import json
from dataclasses import replace

import pytest

from devharness.bio.qualification.contracts import validate_artifact
from devharness.custody.v3.codec import Refusal

from .test_controls import cut
from .test_review import checked, complete, interrupted, page_rows, rewrite
from .vectors import CLOCK, Corpus, h, payload, text, uid


def unpaid(has_intent: bool) -> Corpus:
    c = complete()
    body = payload(c.objects, c.ids["Closure"])
    log = page_rows(c, body, "log")
    last = "INTENT" if has_intent else "ENROLL"
    pos = next(i for i, x in enumerate(log) if x["action"] == last)
    del c.path_file
    for kind in ("ObservationSeal", "Debit", "Assessment"):
        c.ids.pop(kind)
    c.review_key = None
    if not has_intent:
        c.ids.pop("Intent")
    receipt = c.put(
        "Incident",
        dict(
            actor=uid(33),
            instant=CLOCK,
            stage="CANCELLED",
            cause="CANCELLED",
            affected=[],
            native=None,
            trace=None,
            original=None,
        ),
    )
    changes = c.put("Interventions", [dict(subject=uid(40), incident=receipt)])
    end = [
        dict(log[-3], action="FENCE", subject=changes["content"], cancelled=True),
        dict(log[-2], action="FORFEIT", subject=c.ids["EnrollmentReservation"], cancelled=True),
        dict(log[-1], cancelled=True),
    ]
    inv = c.ids["CaseInventory"]
    prefix = (
        payload(c.objects, c.ids["Intent"])["predecessor"]
        if has_intent
        else h(text(["0" * 64, body["reservation"], inv, None]))
    )
    outcome = "DENIED" if has_intent else "NONE"
    negative = c.put(
        "NegativeReceipt",
        dict(
            account=uid(3),
            reservation=body["reservation"],
            inventory=inv,
            intent=c.ids.get("Intent"),
            officer=uid(33),
            instant=CLOCK,
            prefix=prefix,
            result=outcome,
            pages=[] if has_intent else c.events,
        ),
    )
    c.negative = negative["content"]
    body.update(
        intent=c.ids.get("Intent"),
        debit=None,
        assessment=None,
        interventions=changes,
        disposition="QUARANTINED",
    )
    rewrite(
        c,
        body,
        log[: pos + 1] + end,
        state="FORFEITED",
        acceptance=outcome,
        path=None,
        seal=None,
        nonacceptance=negative,
    )
    return c


@pytest.mark.parametrize("intent", [False, True])
def test_unpaid_enrollment_and_uncertain_append(intent: bool) -> None:
    c = unpaid(intent)
    checked(c, "Closure")
    snap = cut(c)
    raw = c.objects[c.ids["Closure"]]
    for change in (
        dict(disposition="PENDING"),
        dict(pending=True),
        dict(evidence=None),
        dict(inventory=None),
        dict(disposition="CONFIRMED"),
    ):
        with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
            validate_artifact(
                raw, replace(snap, floors=(text(dict(c.floor(), **change)),)), "Closure"
            )
    successor = Corpus()
    successor.advance(c, uid(666))
    check = replace(cut(successor), floors=snap.floors)
    assert validate_artifact(successor.objects[successor.ids["Plan"]], check, "Plan").payload[
        "attempt_budget"
    ] == [1, 80]


def retry(c: Corpus, attack: str, start_next: bool) -> None:
    body = interrupted(c, "START")
    first = payload(c.objects, c.winners[0])
    start = payload(c.objects, first["start"])
    lease = json.loads(c.objects[start["lease"]["content"]])
    incident = json.loads(c.objects[first["refusal"]["content"]])
    failure = "CANCELLED" if attack == "cancel" else "INTERRUPTED"
    cause = c.put(
        "Incident",
        dict(incident, cause="TRANSIENT" if attack not in ("cancel", "cause") else failure),
    )
    stop = c.put(
        "Termination",
        dict(
            worker=start["worker"],
            instant=CLOCK,
            status="UNKNOWN" if attack == "stop" else "STOPPED",
            incident=cause,
        ),
    )
    old = c.add(
        "Execution",
        dict(first, outcome=failure, refusal=cause, usage=dict(first["usage"], termination=stop)),
    )
    proof = c.put(
        "Retry",
        dict(
            terminal=old,
            officer=uid(55 if attack == "actor" else 33),
            request=start["request"],
            issued=CLOCK,
        ),
    )
    lease.update(
        access=uid(7100),
        generation=1 if attack == "generation" else 2,
        authority_revision=2 if attack == "authority" else 1,
        retry=None if attack == "missing" else proof,
    )
    if attack == "inputs":
        lease["request"] = payload(c.objects, payload(c.objects, c.winners[1])["start"])["request"]
    second = c.put("Lease", lease)
    renewed = (
        c.add(
            "Start",
            dict(
                start,
                ordinal=2,
                id=uid(7200),
                lease=second,
                generation=lease["generation"],
                request=lease["request"],
            ),
        )
        if start_next
        else None
    )
    path = [
        dict(c.path[0], terminal=old, winner=False, won=None),
        dict(c.path[0], start=renewed, lease=second, terminal=None, winner=False, won=None),
    ]
    c.path_file = c.put("Path", path)
    log = page_rows(c, body, "log")
    steps = [dict(log[-4], id=uid(7300), action="ACCESS", subject=h(text(lease["access"])))]
    if renewed:
        steps.append(dict(log[-4], id=uid(7301), action="START", subject=renewed))
    rewrite(c, body, [*log[:-2], *steps, *log[-2:]], path=c.path_file)


@pytest.mark.parametrize("started", [False, True])
@pytest.mark.parametrize(
    "attack",
    ["", "stop", "cancel", "missing", "actor", "generation", "authority", "cause", "inputs"],
)
def test_retry_without_new_terminal(attack: str, started: bool) -> None:
    c = complete()
    retry(c, attack, started)
    if attack:
        with pytest.raises(
            Refusal, match="UNKNOWN_HISTORY|INPUT_MISMATCH|ROLE_CONFLICT|INVALID_PROCEDURE"
        ):
            checked(c, "Closure")
    else:
        checked(c, "Closure")


@pytest.mark.parametrize("bad", ["late", "foreign", "cancelled"])
def test_intervention_integrity(bad: str) -> None:
    c = complete()
    body = payload(c.objects, c.ids["Closure"])
    incident = c.put(
        "Incident",
        dict(
            actor=uid(33),
            instant=CLOCK.replace("2030", "2031") if bad == "late" else CLOCK,
            stage="CANCELLED",
            cause="CANCELLED",
            affected=[],
            original=None,
            native=None,
            trace=None,
        ),
    )
    log = c.put(
        "Interventions", [dict(subject=uid(7777 if bad == "foreign" else 40), incident=incident)]
    )
    c.add("Closure", dict(body, interventions=log))
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        checked(c, "Closure")


def quarantine() -> Corpus:
    c = complete()
    body = interrupted(c, "CHARGE")
    entries = []
    for i in (1, 2):
        e = payload(c.objects, c.winners[i])
        subject = h(text(["host", i]))
        delta = dict(
            version="expression.attempt/1",
            attempt=h(text(["offline.expression.fixtures.v1", i, subject])),
            subject=subject,
            started=CLOCK,
            state="started",
            clinical_release_allowed=False,
        )
        c.host_rows.append((i, uid(51), text(delta)))
        c.host_subjects[i] = text(
            dict(
                actor=uid(51),
                revision=i,
                subject=subject,
                method=c.scope["method"],
                design=h(b"design"),
                preflight=h(b"freeze"),
                premises=h(b"premises"),
                admission_revision=i,
                receipt=h(b"receipt"),
                proof=h(b"proof"),
                assignment=h(b"assigned"),
            )
        )
        stage = terminal = None
        if i == 2:
            stage = c.put("Archive", b"unverified staged evidence")
            end = text(dict(delta, state="recorded", archive=stage["content"]))
            c.host_rows.append((3, uid(51), end))
            terminal = c.put("Delta", end)
        entries.append(
            dict(
                revision=i,
                start=e["start"],
                delta=c.put("Delta", text(delta)),
                terminal=terminal,
                stage=stage,
                usage=dict(e["usage"], peak_bytes=None),
                disposition="QUARANTINED",
            )
        )
    log = page_rows(c, body, "log")
    rewrite(c, dict(body, disposition="QUARANTINED"), log, orphans=c.put("Orphans", entries))
    return c


def test_orphan_prefix_requires_all_deltas() -> None:
    c = quarantine()
    raw = c.objects[c.ids["Closure"]]
    s = replace(cut(c), journal=tuple(c.host_rows), subjects=tuple(c.host_subjects.values()))
    assert validate_artifact(raw, s, "Closure").payload["disposition"] == "QUARANTINED"
    for forged in (
        replace(s, journal=s.journal[1:]),
        replace(s, journal=s.journal[:-1]),
        replace(s, subjects=s.subjects[1:]),
        replace(s, floors=(text(dict(c.floor(), span=dict(c.span(), first=2))),)),
    ):
        with pytest.raises(Refusal, match="JOURNAL_GAP|UNKNOWN_HISTORY"):
            validate_artifact(raw, forged, "Closure")


@pytest.mark.parametrize("label", ["RESERVED", "ENROLLED", "INTENT", "PENDING"])
def test_retained_state_matches_all_present_fields(label: str) -> None:
    c = Corpus()
    c.cases()
    c.charge()
    c.ids.pop("Debit")
    snap = replace(cut(c), floors=(text(dict(c.floor(), disposition=label)),))
    raw = c.objects[c.ids["Intent"]]
    if label == "INTENT":
        assert validate_artifact(raw, snap, "Intent").raw == raw
    else:
        with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
            validate_artifact(raw, snap, "Intent")


@pytest.mark.parametrize("material", ["sample", "library", "specimen"])
def test_same_pair_physical_identity(material: str) -> None:
    c = Corpus()
    c.cases()
    pair = c.origins[0]["members"]
    assert pair[0]["donor"] == pair[1]["donor"]
    pair[1][material] = pair[0][material]
    c.retain_lineage()
    if material == "specimen":
        checked(c, "CaseInventory")
    else:
        with pytest.raises(Refusal, match="UNIT_UNVERIFIED"):
            checked(c, "CaseInventory")


@pytest.mark.parametrize("active", [0, 2])
def test_precommitted_constant_cannot_reverse_effect(active: int) -> None:
    c = Corpus(mode="STUDY", constant_active=active)
    c.cases()
    c.seal()
    c.judge()
    if active == 2:
        checked(c, "Judgment")
    else:
        with pytest.raises(Refusal, match="INPUT_MISMATCH"):
            checked(c, "Judgment")


def test_assessment_must_follow_all_winners() -> None:
    c = Corpus()
    c.cases()
    c.seal()
    seal = payload(c.objects, c.ids["ObservationSeal"])
    accounting = json.loads(c.objects[seal["accounting"]["content"]])
    c.path[-1]["won"] = "2030-01-01T00:00:00.500000Z"
    c.path_file = c.put("Path", c.path)
    c.add(
        "ObservationSeal",
        dict(seal, accounting=c.put("Accounting", dict(accounting, path=c.path_file))),
    )
    c.judge()
    c.assess()
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        checked(c, "Assessment")
    assessment = payload(c.objects, c.ids["Assessment"])
    roster = json.loads(c.objects[assessment["roster"]["content"]])
    roster["instant"] = c.path[-1]["won"]
    assessment["roster"] = c.put("Roster", roster)
    c.review_key = assessment["roster"]["content"]
    c.add("Assessment", assessment)
    checked(c, "Assessment")
