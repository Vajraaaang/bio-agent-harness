"""Cross-record arithmetic, ordered inventory and closed accounting evidence."""

from struct import unpack_from

from devharness.custody.v3.codec import Fields, Record, canonical, require

from .graph import Graph
from .matrix import PURPOSES, unique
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
    generator = g.value(g.body(p["scope"])["generator"])
    streams = [
        dict(purpose=t, key=sha(canonical([*prefix, t, generator["version"]]))) for t in PURPOSES
    ]
    require(units["streams"] == streams, "INPUT_MISMATCH")
    remember(g, [v["key"] for v in streams])


def inventory_rows(g: Graph, index: Fields, res: Fields, n: int) -> list[Fields]:
    p = g.body(res["plan"])
    require(n <= min(MAX_ROWS, p["n"] * len(p["cells"])), "RESOURCE_LIMIT")
    rows = g.indexed(index)
    require(len(rows) == n, "INPUT_MISMATCH")
    for ordinal, (cell, i, row) in enumerate(rows):
        expected = p["cells"][ordinal // p["n"]]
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
        and v["predecessor"] == sha(b"enrolled/1\0" + g.data(v["policy"]))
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
        and v["prefix"] == sha(b"charged/1\0" + g.data(v["receipt"])),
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
        inventory_rows(g, part["index"], r, part["generated"])
    progress(g, r, part["pages"], part["index"])
    unique([*part["pending"], *(p["issued"] for p in part["pages"])])


def closure_steps(g: Graph, c: Fields, r: Fields) -> list[tuple[str, str]]:
    steps = [("RESERVE", c["reservation"])]
    if c["intent"]:
        i = g.body(c["intent"])
        require(
            i["reservation"] == c["reservation"] and c["partial_inventory"] is None,
            "UNKNOWN_HISTORY",
        )
        pages = g.value(i["policy"])["pages"]
    else:
        partial(g, c, r)
        pages = g.value(c["partial_inventory"])["pages"]
    for event in pages:
        steps.extend([("ISSUE", sha(canonical(event["issued"]))), ("RETAIN", event["page"])])
    if c["intent"]:
        steps.extend([("ENROLL", i["inventory"]), ("INTENT", c["intent"])])
    if not c["debit"]:
        require(
            not c["assessment"]
            and c["disposition"] in ("QUARANTINED", "HOLD", "FAIL")
            and g.value(c["interventions"]),
            "UNKNOWN_HISTORY",
        )
        steps.extend([("FENCE", c["interventions"]["content"]), ("FORFEIT", c["reservation"])])
    else:
        d = g.body(c["debit"])
        require(d["intent"] == c["intent"], "UNKNOWN_HISTORY")
        steps.extend(
            [("PENDING", c["intent"]), ("CONFIRM", d["receipt"]["content"]), ("CHARGE", c["debit"])]
        )
        if c["assessment"]:
            a = g.body(c["assessment"])
            j = g.body(a["judgment"])
            seal = g.body(j["seal"])
            require(
                seal["debit"] == c["debit"] and a["decision"] == c["disposition"], "UNKNOWN_HISTORY"
            )
            for start in g.value(seal["accounting"])["starts"]:
                lease = g.value(g.body(start)["lease"])
                steps.extend([("ACCESS", sha(canonical(lease["access"]))), ("START", start)])
            steps.extend(("WINNER", key) for key in g.value(seal["accounting"])["winners"])
            steps.extend(
                [("SEAL", j["seal"]), ("RECONSTRUCT", a["judgment"]), ("ASSESS", c["assessment"])]
            )
        else:
            require(
                c["disposition"] in ("FAIL", "HOLD", "QUARANTINED") and g.value(c["interventions"]),
                "UNKNOWN_HISTORY",
            )
            steps.append(("FENCE", c["interventions"]["content"]))
    return [*steps, ("CLOSE", c["reservation"])]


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
        predecessor = sha(b"event/1\0" + canonical(event))
    require(charge["retained"] == predecessor, "UNKNOWN_HISTORY")
    if not c["debit"]:
        require(
            all(event["cancelled"] for event in log[-3:])
            and all(not event["cancelled"] for event in log[:-3]),
            "UNKNOWN_HISTORY",
        )
