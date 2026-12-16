"""Regression cases from the first independent architecture and methods reviews."""

import json
from dataclasses import replace
from fractions import Fraction

import pytest

from devharness.bio.qualification.contracts import (
    decode_page,
    restrict_seal,
    validate_artifact,
    validate_plan,
)
from devharness.bio.qualification.contracts.graph import Graph
from devharness.custody.v3.codec import Refusal

from .test_controls import cut
from .vectors import CLOCK, Corpus, Row, h, payload, text, uid


def checked(c: Corpus, kind: str) -> None:
    key = c.ids[kind]
    snap = restrict_seal(c.objects[key], cut(c)) if kind == "ObservationSeal" else cut(c)
    assert validate_artifact(c.objects[key], snap, kind).digest == key


def page_rows(c: Corpus, body: Row, field: str) -> list[Row]:
    key = body[field]["content"]
    return list(decode_page(c.roles[key], c.objects[key]))


def complete() -> Corpus:
    c = Corpus()
    c.cases()
    c.seal()
    c.judge()
    c.assess()
    c.close()
    return c


@pytest.mark.parametrize(
    "change",
    [
        dict(reached=False, attempted=True),
        dict(complete=True),
        dict(attempted=True),
        dict(failed=9999, filtered=9999),
        dict(unavailable=99),
        dict(failed=1, unavailable=1),
        dict(no_call=False),
    ],
)
def test_census_is_derived_from_all_rows(change: Row) -> None:
    c = complete()
    j = payload(c.objects, c.ids["Judgment"])
    rows = page_rows(c, j, "reach")
    rows[0].update(change)
    c.add("Judgment", dict(j, reach=c.put("Reach", rows)))
    with pytest.raises(Refusal, match="INPUT_MISMATCH"):
        checked(c, "Judgment")


@pytest.mark.parametrize("attack", ["hidden", "draw", "sentinel"])
def test_recommitted_openings(attack: str) -> None:
    c = Corpus()
    c.cases(attack)
    c.seal()
    checked(c, "ObservationSeal")
    c.judge()
    with pytest.raises(Refusal, match="INPUT_MISMATCH"):
        checked(c, "Judgment")


def rewrite(c: Corpus, body: Row, events: list[Row], **changes: object) -> None:
    prev = "0" * 64
    for i, event in enumerate(events):
        event.update(sequence=i + 1, predecessor=prev)
        prev = h(b"event/2\0" + text(event))
    charges = json.loads(c.objects[body["charges"]["content"]])
    charges.update(changes, retained=prev)
    c.add("Closure", dict(body, log=c.put("Journal", events), charges=c.put("Charges", charges)))


@pytest.mark.parametrize(
    "change",
    [
        dict(cancelled=True),
        dict(generation=483),
        dict(epoch=3),
        dict(lease=uid(3)),
        dict(actor=uid(50)),
        dict(authority_revision=2),
        dict(evidence=["a" * 64]),
        dict(usage="replace"),
    ],
)
def test_rehashed_contradictory_access(change: Row) -> None:
    c = complete()
    closed = payload(c.objects, c.ids["Closure"])
    log = page_rows(c, closed, "log")
    if change.get("usage"):
        change["usage"] = payload(c.objects, c.ids["Execution"])["usage"]
    next(e for e in log if e["action"] == "ACCESS").update(change)
    rewrite(c, closed, log)
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        checked(c, "Closure")


def aborted(c: Corpus) -> Row:
    c.cases("abort")
    c.abort(pending=True)
    checked(c, "Plan")
    c.policy["attempts"].pop()
    checked(c, "Closure")
    return payload(c.objects, c.ids["Closure"])


def test_pending_issue_and_retention_order() -> None:
    c = Corpus()
    body = aborted(c)
    events = page_rows(c, body, "log")
    assert [r["action"] for r in events][:4] == ["RESERVE", "ISSUE", "RETAIN", "ISSUE"]
    rewrite(c, body, events[:3] + events[4:])
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        checked(c, "Closure")
    part = json.loads(c.objects[body["partial_inventory"]["content"]])
    part["pages"][0]["instant"] = "2031-01-01T00:00:00.000000Z"
    rewrite(c, dict(body, partial_inventory=c.put("Partial", part)), events)
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        checked(c, "Closure")


def interrupted(c: Corpus, stage: str) -> Row:
    body = payload(c.objects, c.ids["Closure"])
    events = page_rows(c, body, "log")
    position = next(i for i, e in enumerate(events) if e["action"] == stage)
    incident = c.put(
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
    changes = c.put("Interventions", [dict(subject=uid(40), incident=incident)])
    fence = dict(events[-2], action="FENCE", subject=changes["content"], cancelled=True)
    log = [*events[: position + 1], fence, dict(events[-1], cancelled=True)]
    c.review_key = None
    if stage != "SEAL":
        c.ids.pop("ObservationSeal")
        if stage == "CHARGE":
            del c.path_file
        else:
            prefix = dict(c.path[0], terminal=None, winner=False, won=None)
            if stage == "ACCESS":
                prefix["start"] = None
            c.path_file = c.put("Path", [prefix])
    rewrite(
        c,
        dict(body, assessment=None, interventions=changes),
        log,
        path=getattr(c, "path_file", None),
        seal=c.ids.get("ObservationSeal"),
    )
    return payload(c.objects, c.ids["Closure"])


@pytest.mark.parametrize("stage", ["CHARGE", "ACCESS", "START", "SEAL"])
def test_unassessed_charged_prefix(stage: str) -> None:
    c = complete()
    body = interrupted(c, stage)
    checked(c, "Closure")
    floor = c.floor()
    retained = cut(c)
    if stage == "CHARGE":
        forged = dict(floor, seal="b" * 64)
        with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
            validate_artifact(
                c.objects[c.ids["Closure"]], replace(retained, floors=(text(forged),)), "Closure"
            )
        return
    # Rehash the local chain including the new closure and accounting prefix.
    events = page_rows(c, body, "log")
    i = next(i for i, e in enumerate(events) if e["action"] == "ACCESS")
    rewrite(c, body, events[:i] + events[-2:], path=None, seal=None)
    forged = dict(floor, closed=c.ids["Closure"], retained=c.floor()["retained"])
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        validate_artifact(
            c.objects[c.ids["Closure"]], replace(cut(c), floors=(text(forged),)), "Closure"
        )


def test_immutable_ceiling() -> None:
    c = Corpus()
    c.reserve()
    c.abort(zero=True)
    c.policy["attempts"][0]["max_attempts"] = 1
    c.policy["attempts"][1]["max_attempts"] = 2
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        checked(c, "Plan")


def test_discovery_partition_cannot_be_fresh() -> None:
    c = Corpus()
    partition = c.policy["attempts"][0]["partition"]
    history = c.put("Discovery", dict(partition=partition, lineage=["c" * 64], used_for="features"))
    rule = c.put(
        "Selection",
        dict(candidates=[c.scope["method"]], rule="fixed", exclusion="none", discovery=[history]),
    )
    matrix = json.loads(c.objects[c.scope["support_matrix"]["content"]])
    matrix["regimes"][0]["selection_rule"] = rule
    scope = c.add("Scope", dict(c.scope, support_matrix=c.put("Matrix", matrix)))
    c.policy["attempts"][0].update(scope=scope)
    with pytest.raises(Refusal, match="EXPOSURE_UNSAFE"):
        checked(c, "Scope")


def test_shared_file_bytes_are_checked_for_each_role() -> None:
    c = Corpus()
    data = bytes.fromhex("4803")
    integer = c.put("Integer", data)
    mask = c.put("Mask", data)
    assert integer["content"] == mask["content"] and integer["schema"] != mask["schema"]
    for a, b in (((integer, "Integer"), (mask, "Mask")), ((mask, "Mask"), (integer, "Integer"))):
        g = Graph(cut(c))
        assert g.file(*a) == g.file(*b) == data
        with pytest.raises(Refusal, match="WRONG_DOMAIN"):
            g.file(a[0], b[1])
    too_long = c.put("Integer", b"abc")
    g = Graph(cut(c))
    g.file(too_long, "Integer")
    with pytest.raises(Refusal, match="RESOURCE_LIMIT"):
        g.file(c.put("Mask", b"abc"), "Mask")


@pytest.mark.parametrize("duplicate", ["distinct", "overrides", "singleton"])
def test_separate_power_assumptions(duplicate: str) -> None:
    c = Corpus()
    support = json.loads(c.objects[c.scope["support_matrix"]["content"]])
    r = support["regimes"][0]
    a = dict(json.loads(c.objects[r["alternatives"][0]["alternative"]["content"]]), id=uid(26))
    a["effects"][1]["active"] = 2 if duplicate == "singleton" else 3
    a["nonce"] = h(b"distinct-opening")
    if duplicate == "overrides":
        a["mechanism"] = "heterogeneous"
        a["changes"] = [dict(feature="b", member=i, control=1, active=2) for i in range(18)]
    alt = c.put("Alternative", a)
    second = c.put("Sentinel", dict(nonce=h(b"second"), rule="uniform", features=["b"]))
    r["alternatives"].append(dict(sentinel=second, alternative=alt))
    for program in r["programs"]:
        program["powers"].append(dict(alternative=uid(26), rate=[9, 10]))
    support_file = c.put("Matrix", support)
    scope = c.add("Scope", dict(c.scope, support_matrix=support_file))
    c.policy["attempts"][0].update(scope=scope, matrix=support_file["content"])
    cells = []
    gates = []
    from .vectors import logical

    for i, program in enumerate(r["programs"]):
        cells.extend(c.cells[2 * i : 2 * i + 2])
        gates.extend(c.gates[7 * i : 7 * i + 7])
        core = {
            k: r[k]
            for k in ("definition", "family", "truth_rule", "failure_rule", "selection_rule")
        }
        key = logical(
            uid(4), core, program["program"], program["slot"], program["allocation_ppb"], alt
        )
        cells.append(dict(cells[-1], id=key, alternative=alt, sentinel_rule=second))
        for gate in gates[-4:]:
            new = dict(gate, id=logical(key, gate["metric"]), challenge=key)
            if gate["metric"] == "power":
                new.update(alternative=alt, planning_rate=[9, 10])
            gates.append(new)
    proposal = dict(c.plan, scope=scope, cells=cells, gates=gates, k=33)
    key = c.add("Plan", proposal)
    c.approve_view(key)
    if duplicate != "distinct":
        with pytest.raises(Refusal, match="DUPLICATE_ID"):
            validate_plan(c.objects[key], cut(c))
        return
    assert validate_plan(c.objects[key], cut(c)).delta == Fraction(1, 1320)
    gates[-1]["planning_rate"] = [41, 50]
    c.add("Plan", proposal)
    with pytest.raises(Refusal, match="FAMILY_MISMATCH"):
        checked(c, "Plan")


def test_failed_lower_limit_cannot_show_one() -> None:
    c = complete()
    assessment = payload(c.objects, c.ids["Assessment"])
    power = assessment["limits"][6]
    exact = json.loads(c.objects[power["exact_check"]["content"]])
    one = c.put("Integer", b"\x04")
    den = c.put("Integer", b"\x05")
    right = c.put("Enclosure", dict(low=one, high=one, denominator=den))
    power["exact_check"] = c.put("Exact", dict(exact, status="PROVED", right=right))
    c.add("Assessment", assessment)
    checked(c, "Assessment")
    power["bound"] = 1
    c.add("Assessment", assessment)
    with pytest.raises(Refusal, match="INPUT_MISMATCH"):
        checked(c, "Assessment")


def test_exact_signed_statistics() -> None:
    c = complete()
    key = next(k for k, v in c.roles.items() if v == "Reconstruction")
    obj = json.loads(c.objects[key])
    for statistic in ("-1/9", "0", "-17", "144115188075855871/9"):
        obj["results"][0]["statistic"] = statistic
        f = c.put("Reconstruction", obj)
        assert Graph(cut(c)).file(f, "Reconstruction")["results"][0]["statistic"] == statistic
    for malformed in (1, -0.5, "-2/18", "3/0", "-0", "1.5"):
        obj["results"][0]["statistic"] = malformed
        f = c.put("Reconstruction", obj)
        with pytest.raises(Refusal):
            Graph(cut(c)).file(f, "Reconstruction")


@pytest.mark.parametrize("year", [2030, 2031])
def test_termination_precedes_retry(year: int) -> None:
    c = Corpus()
    c.cases()
    c.seal()
    first = payload(c.objects, c.winners[0])
    start = payload(c.objects, first["start"])
    lease = json.loads(c.objects[start["lease"]["content"]])
    incident = json.loads(c.objects[first["refusal"]["content"]])
    cause = c.put("Incident", dict(incident, cause="TRANSIENT"))
    stop = c.put(
        "Termination",
        dict(
            worker=start["worker"],
            instant=CLOCK.replace("2030", str(year)),
            status="STOPPED",
            incident=cause,
        ),
    )
    old = c.add(
        "Execution",
        dict(
            first,
            outcome="INTERRUPTED",
            refusal=cause,
            usage=dict(first["usage"], termination=stop),
        ),
    )
    evidence = c.put(
        "Retry", dict(terminal=old, request=start["request"], officer=uid(33), issued=CLOCK)
    )
    retry = c.put("Lease", dict(lease, access=uid(3011), generation=2, retry=evidence))
    next_start = c.add("Start", dict(start, id=uid(3012), ordinal=2, generation=2, lease=retry))
    c.add("Execution", dict(first, start=next_start, prior=c.put("Attempts", [old])))
    if year == 2030:
        checked(c, "Execution")
    else:
        with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
            checked(c, "Execution")


def test_invalid_winner_after_expiry() -> None:
    c = Corpus()
    c.cases()
    c.seal()
    checked(c, "ObservationSeal")
    seal = payload(c.objects, c.ids["ObservationSeal"])
    accounting = json.loads(c.objects[seal["accounting"]["content"]])
    c.path[-1]["won"] = "2030-01-01T00:00:01.000000Z"
    c.path_file = c.put("Path", c.path)
    c.add(
        "ObservationSeal",
        dict(seal, accounting=c.put("Accounting", dict(accounting, path=c.path_file))),
    )
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        checked(c, "ObservationSeal")


@pytest.mark.parametrize("when", ["2030-01-01T00:00:00.000000Z", "2031-01-01T00:00:00.000000Z"])
def test_no_winner_must_close_after_incident(when: str) -> None:
    c = complete()
    body = interrupted(c, "START")
    events = page_rows(c, body, "log")
    first = payload(c.objects, c.winners[0])
    incident = json.loads(c.objects[first["refusal"]["content"]])
    refusal = c.put("Incident", dict(incident, instant=when, cause="CANCELLED"))
    cancelled = c.add(
        "Execution",
        dict(first, outcome="CANCELLED", refusal=refusal, usage=dict(first["usage"], wall_s=None)),
    )
    c.path_file = c.put("Path", [dict(c.path[0], terminal=cancelled, winner=False, won=None)])
    rewrite(c, body, events, path=c.path_file)
    if when == CLOCK:
        checked(c, "Closure")
    else:
        with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
            checked(c, "Closure")


def test_rehashed_late_refusal_cannot_precede_winner() -> None:
    c = complete()
    body = payload(c.objects, c.ids["Closure"])
    log = page_rows(c, body, "log")
    original = payload(c.objects, c.winners[0])
    incident = json.loads(c.objects[original["refusal"]["content"]])
    late = c.put("Incident", dict(incident, instant="2031-01-01T00:00:00.000000Z"))
    c.path[0]["terminal"] = c.add("Execution", dict(original, refusal=late))
    c.path_file = c.put("Path", c.path)
    rewrite(c, body, log, path=c.path_file)
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        checked(c, "Closure")
