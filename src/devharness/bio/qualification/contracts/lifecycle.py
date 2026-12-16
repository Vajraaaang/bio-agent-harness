"""Cross-record arithmetic, ordered inventory and closed accounting evidence."""

from struct import unpack_from

from devharness.custody.v3.codec import Fields, Record, canonical, require

from . import history, lineage, review
from .graph import Graph
from .matrix import PURPOSES, observation_order, unique
from .wire import MAX_ROWS, row_root, sha


def mandate(g: Graph, r: Fields) -> Fields:
    plan = g.body(r["plan"])
    a: Fields = g.policy["attempts"][plan["attempt"] - 1]
    return a


def reservation(g: Graph, r: Fields) -> None:
    p = g.body(r["plan"])
    a = mandate(g, r)
    review = g.value(g.body(p["scope"])["review_policy"])
    approval = g.value(r["approval"])
    if r["previous"] and not g.view:
        previous = g.body(r["previous"])
        charge = g.value(previous["charges"])
        require(not charge["orphans"], "UNKNOWN_HISTORY")
        prior = g.value(previous["log"])
        require(prior[-1]["instant"] <= approval["instant"], "UNKNOWN_HISTORY")
    require(
        r["account"] == g.policy["account"]
        and r["id"] == a["reservation"]
        and r["predecessor"] == a["predecessor"]
        and r["attempt"] == p["attempt"]
        and r["previous"] == p["previous"]
        and r["amount"] == p["attempt_budget"],
        "UNKNOWN_HISTORY",
    )
    require(
        all(approval[k] == r[k] for k in ("plan", "account", "predecessor"))
        and approval["ordinal"] == r["attempt"]
        and approval["officer"] in review["officers"],
        "ROLE_CONFLICT",
    )


def remember(g: Graph, values: list[str]) -> None:
    for value in values:
        require(value not in g.seen, "DUPLICATE_ID")
        g.seen.add(value)


def opportunity(g: Graph, row: Fields, cell: Fields, plan: str) -> None:
    data = g.value(row["blind_input"])
    units = g.value(row["units"])
    members = units["members"]
    raw = g.data(data["content"])
    features = g.value(cell["family"])["features"]
    require(
        len(members) == g.value(cell["definition"])["pairs"]
        and data["features"] == features
        and sorted(data["source_rows"]) == list(range(2 * len(members)))
        and sorted(data["source_columns"]) == list(range(len(features)))
        and data["observations"] == [m[k] for m in members for k in ("first", "second")]
        and unpack_from("<Q", raw)[0] == 2 * len(members)
        and len(raw) == 8 + 16 * len(members) * len(features),
        "INPUT_MISMATCH",
    )
    unique(data["observations"])
    g.identities[row["id"]] = units
    remember(
        g, [row["id"], row["realization_commitment"], row["truth_commitment"], *units["latent"]]
    )
    for member in members:
        remember(g, [member["unit"], member["block"], *member["aliases"]])
    p = g.body(plan)
    prefix = [
        g.policy["domain"],
        g.policy["lineage"],
        p["phase"],
        p["attempt"],
        plan,
        row["cell"],
        row["index"],
    ]
    scope = g.body(p["scope"])
    version = scope["generator_version"] if g.view else g.value(scope["generator"])["version"]
    streams = [dict(purpose=t, key=sha(canonical([*prefix, t, version]))) for t in PURPOSES]
    require(units["streams"] == streams, "INPUT_MISMATCH")
    remember(g, [v["key"] for v in streams])


def inventory_rows(g: Graph, index: Fields, res: Fields, n: int) -> list[Fields]:
    p = g.body(res["plan"])
    require(n <= min(MAX_ROWS, p["n"] * len(p["cells"])), "RESOURCE_LIMIT")
    rows = g.indexed(index)
    require(len(rows) == n, "INPUT_MISMATCH")
    ordered = observation_order(p)
    for ordinal, (cell, i, row) in enumerate(rows):
        expected = ordered[ordinal // p["n"]]
        require(
            cell == row["cell"] == expected["id"] and i == row["index"] == ordinal % p["n"],
            "INPUT_MISMATCH",
        )
        opportunity(g, row, expected, res["plan"])
    return [v for _, _, v in rows]


def inventory(g: Graph, record: Record) -> None:
    inv = record.payload
    res = g.body(inv["reservation"])
    p = g.body(inv["plan"])
    n = inv["length"]
    require(
        inv["plan"] == res["plan"]
        and inv["partition"] == mandate(g, res)["partition"]
        and n == len(p["cells"]) * p["n"],
        "INPUT_MISMATCH",
    )
    rows = inventory_rows(g, inv["page_index"], res, n)
    g.rows[record.digest] = rows
    lineage.bind(g, inv["reservation"], rows)
    require(
        inv["root"]
        == row_root("inventory", n, (dict(plan=inv["plan"], opportunity=v) for v in rows)),
        "INPUT_MISMATCH",
    )
    for key in ("membership", "relatedness", "prior_use"):
        require(len(g.value(inv[key])) == n, "INPUT_MISMATCH")
    for i, row in enumerate(rows):
        units = g.value(row["units"])
        members = units["members"]
        common = dict(opportunity=row["id"])
        require(
            g.value(inv["membership"])[i] == dict(common, members=members)
            and g.value(inv["relatedness"])[i]
            == dict(
                common, blocks=[m["block"] for m in members], latent=units["latent"], related=[]
            )
            and g.value(inv["prior_use"])[i]
            == dict(common, partition=inv["partition"], prior="fresh"),
            "UNKNOWN_HISTORY",
        )


def progress(g: Graph, res: Fields, events: list[Fields], index: Fields | None) -> None:
    ranges = g.value(index) if index else []
    require(len(events) == len(ranges), "UNKNOWN_HISTORY")
    last = g.value(res["approval"])["instant"]
    ids = []
    for i, (event, entry) in enumerate(zip(events, ranges, strict=True)):
        require(
            event["ordinal"] == i + 1
            and event["page"] == entry["data"]["content"]
            and event["instant"] >= last,
            "UNKNOWN_HISTORY",
        )
        last = event["instant"]
        ids.extend([event["issued"], event["retained"]])
    unique(ids)


def intent(g: Graph, v: Fields) -> None:
    res = g.body(v["reservation"])
    inv = g.body(v["inventory"])
    scope = g.body(g.body(v["plan"])["scope"])
    log = g.value(v["policy"])
    require(
        all(v[k] == res[k] for k in ("plan", "account", "attempt"))
        and v["reservation"] == inv["reservation"] == log["reservation"]
        and v["inventory"] == log["inventory"]
        and log["predecessor"] == res["predecessor"]
        and v["predecessor"] == sha(b"enrolled/2\0" + g.data(v["policy"]))
        and v["officers"] == scope["review_policy"]
        and v["ceiling"] == scope["resources"],
        "UNKNOWN_HISTORY",
    )
    progress(g, res, log["pages"], inv["page_index"])


def debit(g: Graph, v: Fields) -> None:
    i = g.body(v["intent"])
    r = g.body(i["reservation"])
    receipt = g.value(v["receipt"])
    require(
        v["ordinal"] == i["attempt"] == receipt["ordinal"]
        and v["amount"] == r["amount"] == receipt["amount"]
        and v["intent"] == receipt["intent"]
        and receipt["predecessor"] == i["predecessor"]
        and receipt["account"] == i["account"]
        and receipt["officer"] in g.value(i["officers"])["officers"]
        and receipt["instant"] >= g.value(i["policy"])["pages"][-1]["instant"]
        and v["prefix"] == sha(b"charged/2\0" + g.data(v["receipt"])),
        "UNKNOWN_HISTORY",
    )


def partial(g: Graph, c: Fields, r: Fields) -> None:
    require(c["partial_inventory"] and c["disposition"] == "QUARANTINED", "UNKNOWN_HISTORY")
    part = g.value(c["partial_inventory"])
    require(
        part["reservation"] == c["reservation"]
        and part["partition"] == mandate(g, r)["partition"]
        and bool(part["index"]) == bool(part["generated"]),
        "UNKNOWN_HISTORY",
    )
    if part["index"]:
        rows = inventory_rows(g, part["index"], r, part["generated"])
        lineage.bind(g, c["reservation"], rows)
    progress(g, r, part["pages"], part["index"])
    unique(
        [
            *part["pending"],
            *(p["issued"] for p in part["pages"]),
            *(p["retained"] for p in part["pages"]),
        ]
    )


def timing(g: Graph, e: Fields) -> tuple[str, str]:
    """First and last evidenced operations within a start, without inventing an end."""
    lease = g.value(g.body(e["start"])["lease"])
    first = lease["consumed"]
    latest = first
    if e["capture"]:
        capture = g.value(e["capture"])
        first = g.value(capture["journal"]["start"])["started"]
        require(lease["consumed"] <= first < lease["expires"], "UNKNOWN_HISTORY")
        latest = g.reported[e["archive"]["content"]] if e["archive"] else first
    if e["refusal"]:
        instant = g.value(e["refusal"])["instant"]
        require(latest <= instant, "UNKNOWN_HISTORY")
        latest = instant
        if not e["capture"]:
            first = instant
    if e["admission"]:
        original = g.body(g.value(e["admission"])["source"])["recorded_at"]
        require(original <= first, "UNKNOWN_HISTORY")
    termination = e["usage"]["termination"]
    if termination:
        stop = g.value(termination)
        require(latest <= stop["instant"], "UNKNOWN_HISTORY")
        if stop["incident"]:
            require(
                lease["consumed"] <= g.value(stop["incident"])["instant"] <= stop["instant"],
                "UNKNOWN_HISTORY",
            )
        latest = stop["instant"]
    return first, latest


def path_events(g: Graph, debit_key: str, path: Fields) -> list[tuple[str, str]]:
    """Reconcile an independently retained serial prefix, including an unfinished final access."""
    d = g.body(debit_key)
    inv = g.body(d["intent"])["inventory"]
    roster = {r["id"]: r["blind_input"] for r in g.rows[inv]}
    last = g.value(d["receipt"])["instant"]
    done: set[str] = set()
    ids = []
    events = []
    rows = g.value(path)
    previous: dict[str, list[str]] = {}
    last_revision = 0
    for index, row in enumerate(rows):
        opportunity = row["opportunity"]
        lease = g.value(row["lease"])
        require(
            row["debit"] == debit_key
            and opportunity in roster
            and opportunity not in done
            and last <= lease["consumed"] < lease["expires"],
            "UNKNOWN_HISTORY",
        )
        request = g.value(lease["request"])
        require(
            request["availability"] == g.identities[opportunity]["availability"],
            "INVALID_PROCEDURE",
        )
        require(request["input"] == roster[opportunity], "INPUT_MISMATCH")
        history.access(g, row, previous.get(opportunity, []), request, g.body(inv))
        last = lease["consumed"]
        ids.append(lease["access"])
        events.append(("ACCESS", sha(canonical(lease["access"]))))
        require(row["winner"] == (row["won"] is not None), "UNKNOWN_HISTORY")
        if row["start"]:
            start = g.body(row["start"])
            require(
                start["debit"] == debit_key
                and start["lease"] == row["lease"]
                and start["opportunity"] == opportunity
                and start["ordinal"] == len(previous.get(opportunity, [])) + 1,
                "UNKNOWN_HISTORY",
            )
            ids.append(start["id"])
            events.append(("START", row["start"]))
        if row["terminal"]:
            e = g.body(row["terminal"])
            prior = g.value(e["prior"]) if e["prior"] else ()
            require(
                e["start"] == row["start"] and list(prior) == previous.get(opportunity, []),
                "UNKNOWN_HISTORY",
            )
            previous.setdefault(opportunity, []).append(row["terminal"])
            _, last = timing(g, e)
            if e["capture"]:
                rev = g.value(e["capture"])["journal"]["revision"]
                require(rev > last_revision, "UNKNOWN_HISTORY")
                last_revision = rev + 1
            if row["winner"]:
                require(
                    e["outcome"] in ("COMPLETED", "FAILED", "ABSTAINED")
                    and last <= row["won"] < lease["expires"],
                    "UNKNOWN_HISTORY",
                )
                last = row["won"]
                events.append(("WINNER", row["terminal"]))
                done.add(opportunity)
            else:
                require(e["outcome"] in ("INTERRUPTED", "CANCELLED"), "UNKNOWN_HISTORY")
                if e["outcome"] == "CANCELLED":
                    require(index == len(rows) - 1, "UNKNOWN_HISTORY")
        else:
            require(index == len(rows) - 1 and not row["winner"], "UNKNOWN_HISTORY")
    unique(ids)
    return events


def charged(g: Graph, c: Fields) -> list[tuple[str, str]]:
    d = g.body(c["debit"])
    require(d["intent"] == c["intent"], "UNKNOWN_HISTORY")
    charges = g.value(c["charges"])
    require(not charges["nonacceptance"], "UNKNOWN_HISTORY")
    history.orphan_entries(g, c)
    steps = [("PENDING", c["intent"]), ("CONFIRM", d["receipt"]["content"]), ("CHARGE", c["debit"])]
    if charges["path"]:
        steps.extend(path_events(g, c["debit"], charges["path"]))
        for entry in g.value(charges["path"]):
            if entry["terminal"]:
                e = g.body(entry["terminal"])
                if e["outcome"] == "INTERRUPTED" and e["capture"]:
                    require(
                        c["disposition"] == "QUARANTINED"
                        and not c["assessment"]
                        and not charges["seal"],
                        "UNKNOWN_HISTORY",
                    )
    if charges["seal"]:
        seal = g.body(charges["seal"])
        require(
            seal["debit"] == c["debit"] and g.value(seal["accounting"])["path"] == charges["path"],
            "UNKNOWN_HISTORY",
        )
        steps.append(("SEAL", charges["seal"]))
    if c["assessment"]:
        a = g.body(c["assessment"])
        j = g.body(a["judgment"])
        require(
            j["seal"] == charges["seal"] and a["decision"] == c["disposition"], "UNKNOWN_HISTORY"
        )
        steps.extend([("RECONSTRUCT", a["judgment"]), ("ASSESS", c["assessment"])])
    else:
        require(
            c["disposition"] in ("FAIL", "HOLD", "QUARANTINED") and g.value(c["interventions"]),
            "UNKNOWN_HISTORY",
        )
        steps.append(("FENCE", c["interventions"]["content"]))
    return steps


def closure_steps(g: Graph, c: Fields, r: Fields) -> list[tuple[str, str]]:
    steps = [("RESERVE", c["reservation"])]
    pending = []
    if c["intent"]:
        i = g.body(c["intent"])
        require(
            i["reservation"] == c["reservation"] and c["partial_inventory"] is None,
            "UNKNOWN_HISTORY",
        )
        pages = g.value(i["policy"])["pages"]
    elif c["partial_inventory"]:
        partial(g, c, r)
        part = g.value(c["partial_inventory"])
        pages = part["pages"]
        pending = part["pending"]
    else:
        proof = history.nonacceptance(g, c, r)
        require(
            proof["inventory"]
            and g.body(proof["inventory"])["reservation"] == c["reservation"]
            and c["disposition"] == "QUARANTINED",
            "UNKNOWN_HISTORY",
        )
        pages = proof["pages"]
        progress(g, r, pages, g.body(proof["inventory"])["page_index"])
    for event in pages:
        steps.extend([("ISSUE", sha(canonical(event["issued"]))), ("RETAIN", event["page"])])
    steps.extend(("ISSUE", sha(canonical(key))) for key in pending)
    if c["intent"]:
        steps.extend([("ENROLL", i["inventory"]), ("INTENT", c["intent"])])
    elif not c["partial_inventory"]:
        steps.append(("ENROLL", proof["inventory"]))
    if c["debit"]:
        steps.extend(charged(g, c))
    else:
        charge = g.value(c["charges"])
        require(
            not charge["seal"]
            and not charge["path"]
            and not c["assessment"]
            and c["disposition"] in ("QUARANTINED", "HOLD", "FAIL")
            and g.value(c["interventions"]),
            "UNKNOWN_HISTORY",
        )
        steps.extend([("FENCE", c["interventions"]["content"]), ("FORFEIT", c["reservation"])])
    return [*steps, ("CLOSE", c["reservation"])]


def chronology(g: Graph, c: Fields, r: Fields, log: tuple[Fields, ...]) -> None:
    approval = g.value(r["approval"])
    p = g.body(r["plan"])
    review = g.value(g.body(p["scope"])["review_policy"])
    path = g.value(c["charges"])["path"]
    accesses = iter(g.value(path) if path else ())
    starts = iter(row for row in (g.value(path) if path else ()) if row["start"])
    winners = iter(row for row in (g.value(path) if path else ()) if row["winner"])
    if c["intent"]:
        pages = g.value(g.body(c["intent"])["policy"])["pages"]
    elif c["partial_inventory"]:
        pages = g.value(c["partial_inventory"])["pages"]
    else:
        pages = history.nonacceptance(g, c, r)["pages"]
    retained = iter(pages)
    fenced = False
    last = approval["instant"]
    for event in log:
        action = event["action"]
        instant = event["instant"]
        if action == "FENCE":
            fenced = True
            require(
                all(
                    approval["instant"] <= g.value(x["incident"])["instant"] <= instant
                    for x in g.value(c["interventions"])
                ),
                "UNKNOWN_HISTORY",
            )
        if action == "RETAIN":
            require(next(retained)["instant"] == instant, "UNKNOWN_HISTORY")
        if action == "ACCESS":
            require(g.value(next(accesses)["lease"])["consumed"] == instant, "UNKNOWN_HISTORY")
        if action == "START":
            row = next(starts)
            lease = g.value(row["lease"])
            require(lease["consumed"] <= instant < lease["expires"], "UNKNOWN_HISTORY")
            if row["terminal"]:
                first, end = timing(g, g.body(row["terminal"]))
                require(instant <= first and end <= log[-1]["instant"], "UNKNOWN_HISTORY")
                if not row["winner"]:
                    require(end <= log[event["sequence"]]["instant"], "UNKNOWN_HISTORY")
        if action == "WINNER":
            require(next(winners)["won"] == instant, "UNKNOWN_HISTORY")
        if action == "CONFIRM":
            require(g.value(g.body(c["debit"])["receipt"])["instant"] == instant, "UNKNOWN_HISTORY")
        require(
            instant >= last
            and (action != "RESERVE" or instant == last)
            and event["actor"] == approval["officer"]
            and event["cancelled"] == fenced
            and event["authority_revision"] == review["revision"]
            and event["epoch"] == event["generation"] == 0
            and event["lease"] is None
            and event["usage"] is None
            and event["evidence"] == [],
            "UNKNOWN_HISTORY",
        )
        last = instant


def closure(g: Graph, c: Fields) -> None:
    r = g.body(c["reservation"])
    charge = g.value(c["charges"])
    require(
        c["previous"] == r["previous"]
        and charge["ordinal"] == r["attempt"]
        and charge["amount"] == r["amount"]
        and charge["account"] == r["account"]
        and charge["state"] == ("CHARGED" if c["debit"] else "FORFEITED")
        and charge["acceptance"]
        == ("CONFIRMED" if c["debit"] else "DENIED" if c["intent"] else "NONE"),
        "UNKNOWN_HISTORY",
    )
    steps = closure_steps(g, c, r)
    log = g.value(c["log"])
    unique([x["id"] for x in log])
    predecessor = r["predecessor"]
    last = g.value(r["approval"])["instant"]
    require(len(log) == len(steps), "UNKNOWN_HISTORY")
    for i, (event, expected) in enumerate(zip(log, steps, strict=True)):
        require(
            event["account"] == r["account"]
            and event["attempt"] == r["attempt"]
            and (event["action"], event["subject"]) == expected
            and event["instant"] >= last
            and event["sequence"] == i + 1
            and event["predecessor"] == predecessor,
            "UNKNOWN_HISTORY",
        )
        last = event["instant"]
        predecessor = sha(b"event/2\0" + canonical(event))
    require(charge["retained"] == predecessor, "UNKNOWN_HISTORY")
    chronology(g, c, r, log)
    history.interventions(g, c, r, log)
    if not c["debit"]:
        proof = history.nonacceptance(g, c, r)
        require(
            proof["instant"] >= log[-3]["instant"]
            and (not c["partial_inventory"] or not proof["inventory"])
            and (not (c["partial_inventory"] or c["intent"]) or not proof["pages"]),
            "UNKNOWN_HISTORY",
        )
    review.at_closure(g, c, log)
