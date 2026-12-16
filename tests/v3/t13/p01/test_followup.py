"""Rehashed C04/C05 controls. No mutable host state is retained by the code under test."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from devharness.bio.qualification.contracts import (
    validate_artifact,
    validate_plan,
)
from devharness.custody.v3.codec import Refusal

from .portable import snapshot
from .test_capture import live
from .test_controls import cut
from .test_review import checked, complete, page_rows
from .vectors import CLOCK, Corpus, Row, h, payload, text, uid


def reclose(c: Corpus, body: Row, steps: list[tuple[str, str]]) -> None:
    events = []
    prior = c.prefix
    fenced = False
    for i, (action, subject) in enumerate(steps):
        fenced = fenced or action == "FENCE"
        event = dict(
            id=uid(4200 + i),
            actor=uid(33),
            sequence=i + 1,
            predecessor=prior,
            instant=CLOCK,
            account=uid(3),
            attempt=1,
            action=action,
            subject=subject,
            authority_revision=1,
            epoch=0,
            generation=0,
            lease=None,
            cancelled=fenced,
            usage=None,
            evidence=[],
        )
        events.append(event)
        prior = h(b"event/2\0" + text(event))
    body["charges"] = c.put("Charges", dict(body["charges"], retained=prior))
    c.add("Closure", dict(body, log=c.put("Journal", events)))


def ungraded_cut(c: Corpus, cap: Row, crash: bool) -> None:
    r = c.ids["EnrollmentReservation"]
    row = c.rows[c.probe]
    request = c.put(
        "Request",
        dict(
            method=c.scope["method"],
            input=row["blind_input"],
            disposition="FIXTURE",
            availability="READY",
            original=cap["request"],
        ),
    )
    lease = c.put(
        "Lease",
        dict(
            worker=uid(50),
            epoch=1,
            generation=1,
            authority_revision=1,
            consumed=CLOCK,
            expires="2030-01-01T00:00:01.000000Z",
            access=uid(222),
            target=row["id"],
            request=request,
            retry=None,
        ),
    )
    start = c.add(
        "Start",
        dict(
            worker=uid(50),
            epoch=1,
            generation=1,
            id=uid(333),
            ordinal=1,
            request=request,
            lease=lease,
            cell=row["cell"],
            index=0,
            opportunity=row["id"],
            inputs=row["blind_input"],
            debit=c.ids["Debit"],
            implementation=c.scope["implementation"],
            environment=c.scope["environment"],
        ),
    )
    usage = dict(
        cpu_s=None,
        wall_s=None,
        peak_bytes=None,
        read_bytes=None,
        written_bytes=None,
        termination=None,
        reserved=c.scope["resources"],
    )
    terminal = None
    orphans = None
    if crash:
        orphans = c.put(
            "Orphans",
            [
                dict(
                    start=start,
                    revision=1,
                    delta=cap["journal"]["start"],
                    stage=None,
                    terminal=None,
                    usage=usage,
                    disposition="QUARANTINED",
                )
            ],
        )
    else:
        original = json.loads(c.host_rows[1][2])
        assert original["state"] == "refused" and original["reason"] == "INPUT_MISMATCH"
        incident = c.put(
            "Incident",
            dict(
                actor=uid(50),
                instant=CLOCK,
                stage="STARTED",
                cause="INPUT_MISMATCH",
                native="INPUT_MISMATCH",
                original=cap["journal"]["terminal"],
                trace=None,
                affected=["a", "b"],
            ),
        )
        consumed = json.loads(c.objects[cap["consumed"]["content"]])
        facts = json.loads(c.objects[cap["facts"]["content"]])
        terminal = c.add(
            "Execution",
            dict(
                start=start,
                outcome="INTERRUPTED",
                method_attempt=original["attempt"],
                admission=consumed["admission"],
                proof=facts["proof"],
                realization=cap["actual"],
                consumed=cap["consumed"],
                archive=None,
                capture=c.put("Capture", cap),
                refusal=incident,
                usage=usage,
                prior=None,
            ),
        )
    c.path_file = c.put(
        "Path",
        [
            dict(
                debit=c.ids["Debit"],
                opportunity=row["id"],
                lease=lease,
                start=start,
                terminal=terminal,
                won=None,
                winner=False,
            )
        ],
    )
    cause = c.put(
        "Incident",
        dict(
            actor=uid(33),
            instant=CLOCK,
            stage="CANCELLED",
            cause="CANCELLED",
            affected=[],
            original=None,
            native=None,
            trace=None,
        ),
    )
    changes = c.put("Interventions", [dict(subject=uid(40), incident=cause)])
    steps = [("RESERVE", r)]
    for event in c.events:
        steps.extend([("ISSUE", h(text(event["issued"]))), ("RETAIN", event["page"])])
    steps.extend(
        [
            ("ENROLL", c.ids["CaseInventory"]),
            ("INTENT", c.ids["Intent"]),
            ("PENDING", c.ids["Intent"]),
            ("CONFIRM", payload(c.objects, c.ids["Debit"])["receipt"]["content"]),
            ("CHARGE", c.ids["Debit"]),
            ("ACCESS", h(text(uid(222)))),
            ("START", start),
            ("FENCE", changes["content"]),
            ("CLOSE", r),
        ]
    )
    charges = dict(
        account=uid(3),
        ordinal=1,
        amount=[1, 40],
        state="CHARGED",
        acceptance="CONFIRMED",
        nonacceptance=None,
        path=c.path_file,
        seal=None,
        orphans=orphans,
    )
    reclose(
        c,
        dict(
            reservation=r,
            intent=c.ids["Intent"],
            debit=c.ids["Debit"],
            assessment=None,
            charges=charges,
            interventions=changes,
            disposition="QUARANTINED",
            partial_inventory=None,
            previous=None,
        ),
        steps,
    )


@pytest.mark.parametrize("fault", ["crash", "refusal"])
def test_actual_interruption_preserves_start_and_no_winner(tmp_path: Path, fault: str) -> None:
    c, cap, journal = live(tmp_path, True, fault=fault)
    assert len(journal) == (1 if fault == "crash" else 2)
    ungraded_cut(c, cap, fault == "crash")
    snap = snapshot(c)
    raw = c.objects[c.ids["Closure"]]
    assert validate_artifact(raw, snap, "Closure").payload["disposition"] == "QUARANTINED"
    with pytest.raises(Refusal):
        validate_artifact(raw, replace(snap, journal=()), "Closure")
    assert not page_rows(c, payload(c.objects, c.ids["Closure"]), "log")[-2]["usage"]


@pytest.mark.parametrize(
    "key",
    [
        "membership",
        "relatedness",
        "units",
        "blind_input",
        "realization",
        "assignment",
        "schedule",
        "selection",
        "measurement",
        "uuid",
    ],
)
def test_implicit_material_links(key: str) -> None:
    c = Corpus()
    c.cases()
    inv = payload(c.objects, c.ids["CaseInventory"])
    a, b = c.origins[:2]
    row = c.rows[0]
    signatures = {
        "membership": inv["membership"]["content"],
        "relatedness": inv["relatedness"]["content"],
        "units": row["units"]["content"],
        "blind_input": row["blind_input"]["content"],
        "realization": row["realization_commitment"],
        "schedule": a["schedule"],
        "selection": c.cells[0]["selection_rule"]["content"],
        "assignment": json.loads(c.objects[row["units"]["content"]])["streams"][2]["key"],
        "measurement": json.loads(c.objects[row["blind_input"]["content"]])["content"]["content"],
        "uuid": h(text(json.loads(c.objects[row["units"]["content"]])["members"][0]["aliases"][0])),
    }
    c.retain_lineage([dict(id=signatures[key], operation="learning", parents=[h(b"pilot")])])
    with pytest.raises(Refusal, match="EXPOSURE_UNSAFE"):
        checked(c, "CaseInventory")
    c.retain_lineage([dict(id=h(b"indirect"), operation="view", parents=[a["schedule"]])])
    b["influences"] = [h(b"indirect")]
    c.retain_lineage([dict(id=h(b"indirect"), operation="view", parents=[a["schedule"]])])
    with pytest.raises(Refusal, match="UNIT_UNVERIFIED"):
        checked(c, "CaseInventory")
    for origin in c.origins:
        origin["influences"] = [h(b"fixed reference")]
    c.retain_lineage()
    checked(c, "CaseInventory")


def test_successor_does_not_bypass_prior_span() -> None:
    previous = complete()
    c = Corpus()
    c.advance(previous, uid(600))
    snapshot = replace(cut(c), floors=(text(previous.floor()),))
    assert validate_plan(c.objects[c.ids["Plan"]], snapshot)
    span = dict(previous.span(), last=1)
    changed = replace(snapshot, floors=(text(dict(previous.floor(), span=span)),))
    with pytest.raises(Refusal, match="JOURNAL_GAP"):
        validate_plan(c.objects[c.ids["Plan"]], changed)
    c.reserve()
    both = replace(cut(c), floors=(*changed.floors, text(c.floor())))
    with pytest.raises(Refusal, match="JOURNAL_GAP"):
        validate_artifact(c.objects[c.ids["EnrollmentReservation"]], both, "EnrollmentReservation")


@pytest.mark.parametrize("mutation", ["none", "q", "holm", "duplicate"])
def test_reference_on_unavailable_candidate(mutation: str) -> None:
    from .vectors import root

    c = complete()
    j = payload(c.objects, c.ids["Judgment"])
    index = page_rows(c, j, "checks")
    checks = [page_rows(c, entry, "data")[0] for entry in index]
    pos = next(i for i, row in enumerate(checks) if row["detected"] is False)
    check = checks[pos]
    trace = json.loads(c.objects[check["reconstruction"]["content"]])
    trace["disposition"] = "REBUILT"
    a, b = trace["results"]
    a.update(
        statistic="0",
        p=[1, 1],
        minimum=[1, 1],
        extreme=512,
        q=[1, 1],
        holm=[1, 1],
        hypothesis=h(b"a"),
        reason=None,
    )
    b.update(
        statistic="1",
        p=[1, 512],
        minimum=[1, 512],
        extreme=1,
        q=[1, 256],
        holm=[1, 256],
        hypothesis=h(b"b"),
        reason=None,
    )
    if mutation == "q":
        b["q"] = [1, 512]
    if mutation == "holm":
        b["holm"] = [1, 1]
    if mutation == "duplicate":
        b["hypothesis"] = a["hypothesis"]
    check["reconstruction"] = c.put("Reconstruction", trace)
    index[pos]["data"] = c.put("Checks", [check])
    j["checks"] = c.put("CheckIndex", index)
    observed = payload(c.objects, c.ids["ObservationSeal"])["observations_root"]
    j["adjudication_root"] = root(
        "adjudication",
        [
            dict(
                observations_root=observed,
                opening=v["truth"]["content"],
                check=dict(v, execution=h(text([c.ids["Plan"], row["cell"], 0, v["opportunity"]]))),
            )
            for row, v in zip(index, checks, strict=True)
        ],
    )
    c.add("Judgment", j)
    if mutation == "none":
        checked(c, "Judgment")
        assert page_rows(c, j, "discrepancies")[pos]["discrepancies"] == ["MISSING_DIAGNOSTIC"]
    else:
        with pytest.raises(Refusal, match="ORACLE_MISMATCH|FAMILY_MISMATCH"):
            checked(c, "Judgment")


def revised_seal(c: Corpus, reason: str) -> Row:
    body = payload(c.objects, c.ids["ObservationSeal"])
    acc = json.loads(c.objects[body["accounting"]["content"]])
    cancelled = reason == "CANCELLED"
    if cancelled:
        c.path[-1]["won"] = "2030-01-01T00:00:00.500000Z"
        c.path_file = c.put("Path", c.path)
    incident = c.put(
        "Incident",
        dict(
            actor=uid(33),
            stage="CANCELLED" if cancelled else "PREPARE",
            instant="2030-01-01T00:00:00.250000Z" if cancelled else CLOCK,
            cause=reason,
            affected=[],
            native=None,
            trace=None,
            original=None,
        ),
    )
    row = dict(subject=uid(40), incident=incident)
    acc.update(path=c.path_file, interventions=c.put("Interventions", [row]))
    c.add("ObservationSeal", dict(body, accounting=c.put("Accounting", acc)))
    return row


def test_sealed_cancellation_blocks_reader() -> None:
    from devharness.bio.qualification.contracts import restrict_seal, validate_judgment

    c = Corpus()
    c.cases()
    c.seal()
    seal = c.objects[c.ids["ObservationSeal"]]
    visible = restrict_seal(seal, cut(c))
    old = set(c.objects)
    revised_seal(c, "CANCELLED")
    extra = tuple((k, b) for k, b in c.objects.items() if k not in old)
    revised = replace(visible, objects=visible.objects + extra, floors=(text(c.floor()),))

    def forbidden() -> tuple[bytes, tuple[tuple[str, bytes], ...]]:
        raise AssertionError("opening invoked")

    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        validate_judgment(c.objects[c.ids["ObservationSeal"]], revised, forbidden)


def test_unassessed_closure_preserves_interventions() -> None:
    from .test_review import interrupted, rewrite

    c = Corpus()
    c.cases()
    c.seal()
    note = revised_seal(c, "TRANSIENT")
    c.judge()
    c.assess()
    c.close()
    body = interrupted(c, "SEAL")
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        checked(c, "Closure")
    changes = c.put("Interventions", [note, *page_rows(c, body, "interventions")])
    events = page_rows(c, body, "log")
    events[-2]["subject"] = changes["content"]
    rewrite(c, dict(body, interventions=changes), events)
    checked(c, "Closure")
