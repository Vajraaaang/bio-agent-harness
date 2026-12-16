"""Retained prefix checks for the non-authorizing engineering ledger."""

from devharness.custody.v3.codec import Fields, canonical, require

from .graph import Graph
from .review import role
from .wire import sha


def access(g: Graph, row: Fields, prior: list[str], request: Fields, inv: Fields) -> None:
    lease = g.value(row["lease"])
    scope = g.body(g.body(inv["plan"])["scope"])
    policy = g.value(scope["review_policy"])
    role(g, scope, lease["worker"], "worker")
    require(
        lease["authority_revision"] == policy["revision"]
        and lease["target"] == row["opportunity"]
        and request["method"] == scope["method"],
        "ROLE_CONFLICT",
    )
    if row["start"]:
        require(g.body(row["start"])["request"] == lease["request"], "INPUT_MISMATCH")
    if not prior:
        require(not lease["retry"] and lease["generation"] == 1, "UNKNOWN_HISTORY")
        return
    require(lease["retry"], "UNKNOWN_HISTORY")
    retry = g.value(lease["retry"])
    prev = g.body(prior[-1])
    s = g.body(prev["start"])
    stop = prev["usage"]["termination"]
    require(
        prev["outcome"] == "INTERRUPTED"
        and g.value(prev["refusal"])["cause"] == "TRANSIENT"
        and stop
        and g.value(stop)["status"] == "STOPPED"
        and g.value(stop)["incident"] == prev["refusal"]
        and g.value(stop)["instant"] <= retry["issued"] <= lease["consumed"]
        and s["generation"] + 1 == lease["generation"]
        and lease["epoch"] >= s["epoch"]
        and retry["terminal"] == prior[-1]
        and retry["request"] == s["request"] == lease["request"]
        and retry["officer"] in policy["officers"],
        "UNKNOWN_HISTORY",
    )


def nonacceptance(g: Graph, c: Fields, r: Fields) -> Fields:
    charge = g.value(c["charges"])
    floor = g.floors[r["attempt"]]
    require(
        charge["nonacceptance"]
        and floor["evidence"] == charge["nonacceptance"]["content"]
        and not charge["orphans"],
        "UNKNOWN_HISTORY",
    )
    proof: Fields = g.value(charge["nonacceptance"])
    expected = (
        g.body(c["intent"])["predecessor"]
        if c["intent"]
        else sha(
            canonical(
                [r["predecessor"], c["reservation"], proof["inventory"], c["partial_inventory"]]
            )
        )
    )
    policy = g.value(g.body(g.body(r["plan"])["scope"])["review_policy"])
    require(
        proof["result"] == floor["disposition"] == charge["acceptance"]
        and proof["reservation"] == c["reservation"]
        and proof["account"] == r["account"]
        and proof["prefix"] == expected
        and proof["officer"] in policy["officers"]
        and proof["intent"] == c["intent"]
        and proof["inventory"] == floor["inventory"]
        and g.value(r["approval"])["instant"]
        <= proof["instant"]
        <= g.value(c["log"])[-2]["instant"],
        "UNKNOWN_HISTORY",
    )
    return proof


def interventions(g: Graph, c: Fields, r: Fields, events: tuple[Fields, ...]) -> None:
    changes = g.value(c["interventions"])
    charge = g.value(c["charges"])
    policy = g.value(g.body(g.body(r["plan"])["scope"])["review_policy"])
    subjects = {r["id"]: events[0]["instant"]}
    if c["intent"]:
        subjects[g.body(c["intent"])["id"]] = next(
            e["instant"] for e in events if e["action"] == "INTENT"
        )
    if charge["path"]:
        for entry in g.value(charge["path"]):
            lease = g.value(entry["lease"])
            subjects[entry["opportunity"]] = lease["consumed"]
            if entry["start"]:
                subjects[g.body(entry["start"])["id"]] = lease["consumed"]
    last = events[0]["instant"]
    seen = set()
    for row in changes:
        incident = g.value(row["incident"])
        subject = row["subject"]
        require(
            subject in subjects
            and incident["actor"] in policy["officers"]
            and last <= incident["instant"] <= events[-1]["instant"]
            and subjects[subject] <= incident["instant"]
            and row["incident"]["content"] not in seen
            and not incident["native"]
            and not incident["original"]
            and not incident["trace"],
            "UNKNOWN_HISTORY",
        )
        last = incident["instant"]
        seen.add(row["incident"]["content"])
        if incident["cause"] in ("CANCELLED", "INTERRUPTED"):
            require(
                not c["assessment"]
                and incident["stage"] == "CANCELLED"
                and not any(
                    e["action"] in ("ACCESS", "START", "WINNER", "ASSESS") and e["instant"] > last
                    for e in events
                ),
                "UNKNOWN_HISTORY",
            )
    if c["assessment"]:
        seal = g.body(charge["seal"])
        require(
            g.value(seal["accounting"])["interventions"] == c["interventions"], "UNKNOWN_HISTORY"
        )


def prefix(g: Graph, ordinal: int) -> None:
    floor = g.floors[ordinal]
    span = floor["span"]
    prev = g.floors[ordinal - 1]["span"] if ordinal > 1 else {"head": "0" * 64, "last": 0}
    require(
        span["previous"] == prev["head"]
        and span["first"] == prev["last"] + 1
        and prev["last"] <= span["last"] <= prev["last"] + 4096,
        "JOURNAL_GAP",
    )
    head = span["previous"]
    for rev in range(span["first"], span["last"] + 1):
        require(rev in g.journal, "JOURNAL_GAP")
        actor, raw = g.journal[rev]
        head = sha(
            b"devharness.qualification.journal/2\0"
            + canonical(
                [
                    head,
                    g.policy["domain"],
                    g.policy["workspace"],
                    ordinal,
                    rev,
                    actor,
                    sha(raw),
                    g.subjects.get(rev),
                ]
            )
        )
    require(head == span["head"], "JOURNAL_GAP")


def orphan_entries(g: Graph, c: Fields) -> list[tuple[int, int]]:
    """Reconcile retained raw evidence without offering an orphan as a result."""
    charge = g.value(c["charges"])
    if not charge["orphans"]:
        return []
    require(
        c["debit"]
        and not charge["seal"]
        and not c["assessment"]
        and c["disposition"] == "QUARANTINED",
        "UNKNOWN_HISTORY",
    )
    inv = g.body(g.body(g.body(c["debit"])["intent"])["inventory"])
    scope = g.body(g.body(inv["plan"])["scope"])
    path = g.value(charge["path"]) if charge["path"] else ()
    used = {x["start"] for x in path}
    result = []
    for row in g.value(charge["orphans"]):
        rev = row["revision"]
        start = g.body(row["start"])
        delta = g.value(row["delta"])
        host = g.subjects.get(rev)
        require(
            row["start"] not in used
            and start["debit"] == c["debit"]
            and host
            and delta["state"] == "started"
            and host["subject"] == delta["subject"]
            and g.journal.get(rev) == (host["actor"], g.data(row["delta"]))
            and host["method"] == scope["method"]
            and row["usage"]["reserved"] == scope["resources"]
            and delta["attempt"]
            == sha(canonical(["offline.expression.fixtures.v1", rev, delta["subject"]])),
            "UNKNOWN_HISTORY",
        )
        assert host
        role(g, scope, host["actor"], "journal")
        used.add(row["start"])
        end = rev
        if row["terminal"]:
            end += 1
            terminal = g.value(row["terminal"])
            require(
                g.journal.get(end) == (host["actor"], g.data(row["terminal"]))
                and all(terminal[k] == delta[k] for k in ("subject", "attempt", "started"))
                and terminal["state"] in ("recorded", "refused")
                and terminal.get("archive") == (row["stage"]["content"] if row["stage"] else None),
                "UNKNOWN_HISTORY",
            )
        result.append((rev, end))
    return result
