"""The only science preimage at seal time is computed from terminal observations."""

from devharness.custody.v3.codec import Fields, Record, canonical, require

from .capture import admission
from .causes import classify
from .graph import Graph
from .history import check_sealed_events, retry_guard
from .lifecycle import path_events, timing
from .lineage import admission_origin
from .matrix import observation_order, unique
from .review import role
from .wire import DESIGN_FIELDS, row_root, sha

SUPPORT = ("method_attempt", "admission", "proof", "realization", "consumed", "archive", "capture")
AMOUNTS = ("cpu_s", "wall_s", "peak_bytes", "read_bytes", "written_bytes")


def locate(g: Graph, debit: str, cell: str, index: int) -> tuple[Fields, Fields, Fields]:
    i = g.body(g.body(debit)["intent"])
    p = g.body(i["plan"])
    ordered = observation_order(p)
    cells = [c["id"] for c in ordered]
    require(cell in cells and index < p["n"], "INPUT_MISMATCH")
    position = cells.index(cell)
    return i, ordered[position], g.rows[i["inventory"]][position * p["n"] + index]


def start(g: Graph, s: Fields) -> None:
    i, cell, row = locate(g, s["debit"], s["cell"], s["index"])
    scope = g.body(g.body(i["plan"])["scope"])
    lease = g.value(s["lease"])
    req = g.value(s["request"])
    role(g, scope, s["worker"], "worker")
    require(
        lease["authority_revision"] == g.value(scope["review_policy"])["revision"]
        and lease["request"] == s["request"]
        and lease["target"] == s["opportunity"],
        "UNKNOWN_HISTORY",
    )
    retry_guard(g, s, lease, scope)
    receipt = g.value(g.body(s["debit"])["receipt"])
    require(
        receipt["instant"] <= lease["consumed"] < lease["expires"]
        and all(lease[k] == s[k] for k in ("worker", "epoch", "generation"))
        and s["opportunity"] == row["id"]
        and s["inputs"] == row["blind_input"] == req["input"]
        and req["method"] == scope["method"]
        and req["availability"] == g.value(row["units"])["availability"]
        and s["implementation"] == scope["implementation"]
        and s["environment"] == scope["environment"],
        "INPUT_MISMATCH",
    )


def prior(g: Graph, s: Fields, e: Fields) -> None:
    attempts = g.value(e["prior"]) if e["prior"] else ()
    require(len(attempts) == s["ordinal"] - 1, "UNKNOWN_HISTORY")
    for ordinal, key in enumerate(attempts, 1):
        old = g.body(key)
        a = g.body(old["start"])
        termination = old["usage"]["termination"]
        require(
            a["ordinal"] == ordinal
            and a["generation"] < s["generation"]
            and all(a[k] == s[k] for k in ("debit", "opportunity", "request", "inputs"))
            and old["outcome"] == "INTERRUPTED"
            and termination
            and g.value(termination)["status"] == "STOPPED"
            and g.value(old["refusal"])["instant"]
            <= g.value(termination)["instant"]
            <= g.value(s["lease"])["consumed"]
            and g.value(old["refusal"])["cause"] == "TRANSIENT",
            "UNKNOWN_HISTORY",
        )
        prefix = g.value(old["prior"]) if old["prior"] else ()
        require(prefix == attempts[: ordinal - 1], "UNKNOWN_HISTORY")


def execution(g: Graph, e: Fields) -> None:
    s = g.body(e["start"])
    i, cell, row = locate(g, s["debit"], s["cell"], s["index"])
    usage = e["usage"]
    prior(g, s, e)
    require(usage["reserved"] == i["ceiling"], "INPUT_MISMATCH")
    if e["outcome"] == "COMPLETED":
        require(
            all(usage[k] is None or usage[k] <= g.value(usage["reserved"])[k] for k in AMOUNTS),
            "RESOURCE_LIMIT",
        )
    if e["outcome"] in ("INTERRUPTED", "CANCELLED") and not usage["termination"]:
        require(any(usage[k] is None for k in AMOUNTS), "UNKNOWN_TERMINATION")
    if usage["termination"]:
        require(g.value(usage["termination"])["worker"] == s["worker"], "INPUT_MISMATCH")
    if e["outcome"] == "COMPLETED":
        require(g.value(s["request"])["availability"] == "READY", "INVALID_PROCEDURE")
        require(all(e[k] for k in SUPPORT) and not e["refusal"], "REFERENCE_MISSING")
        captured(g, s, e)
    else:
        require(e["refusal"], "REFERENCE_MISSING")
        refusal(g, s, e, cell)
    timing(g, e)


def captured(g: Graph, s: Fields, e: Fields) -> None:
    i, cell, row = locate(g, s["debit"], s["cell"], s["index"])
    require(all(e[k] for k in SUPPORT if k != "archive"), "REFERENCE_MISSING")
    cap = g.value(e["capture"])
    consumed = g.value(cap["consumed"])
    enrollment = g.value(cap["enrollment"])
    units = g.value(row["units"])["members"]
    admission_match(g, s, g.value(e["admission"]), cell)
    require(
        cap["scope"] == g.body(i["plan"])["scope"]
        and g.value(cap["facts"])["definition"] == cell["definition"]
        and g.value(cap["facts"])["family"] == cell["family"]
        and all(
            g.value(e["realization"])[field] == g.value(s["inputs"])[field]
            for field in ("features", "observations", "source_rows", "source_columns")
        )
        and cap["request"] == g.value(s["request"])["original"]
        and cap["consumed"] == e["consumed"]
        and cap["actual"] == e["realization"]
        and cap["archive"] == e["archive"]
        and consumed["admission"] == e["admission"]
        and g.value(e["admission"])["proof"] == e["proof"]
        and g.value(cap["journal"]["terminal"])["attempt"] == e["method_attempt"]
        and enrollment["allocation_ppb"] == cell["allocation_ppb"]
        and enrollment["slot_id"] == cell["slot"]
        and enrollment["partition"] == g.body(i["inventory"])["partition"]
        and enrollment["profile"]["method"] == g.value(s["request"])["method"]
        and g.value(e["admission"])["matrix"] == g.value(s["inputs"])["content"]
        and enrollment["pairs"]["pairs"]
        == [{k: m[k] for k in ("unit", "block", "first", "second")} for m in units],
        "INPUT_MISMATCH",
    )


def mapping(keys: list[str], positions: list[int]) -> dict[str, int]:
    unique(keys)
    require(sorted(positions) == list(range(len(keys))), "KEY_MISMATCH")
    return dict(zip(keys, positions, strict=True))


def admission_match(g: Graph, s: Fields, data: Fields, cell: Fields) -> None:
    i, _, row = locate(g, s["debit"], s["cell"], s["index"])
    manifest = g.value(data["manifest"])
    node = manifest["nodes"][0]
    family = g.value(cell["family"])
    blind = g.value(s["inputs"])
    alignment = g.value(data["proof"])["alignments"][0]
    require(
        manifest["partition"] == g.body(i["inventory"])["partition"]
        and all(node[k] == family[k] for k in ("namespace", "build", "unit", "assay"))
        and node["matrix"]["layer"] == family["layer"]
        and mapping(alignment["observations"], alignment["expression_rows"])
        == mapping(blind["observations"], blind["source_rows"])
        and mapping(alignment["features"], alignment["expression_columns"])
        == mapping(blind["features"], blind["source_columns"]),
        "SCOPE_CHANGED",
    )
    role(
        g,
        g.body(g.body(i["plan"])["scope"]),
        g.body(data["source"])["actor_id"],
        "source",
        g.body(data["key"])["key"],
    )
    keyed = {r["key"]: r for r in node["metadata"]}
    for m in g.value(row["units"])["members"]:
        pair = [keyed.get(m[k]) for k in ("first", "second")]
        require(
            all(
                r
                and r["unit"] == m["unit"]
                and r["block"] == m["block"]
                and r["time"] == family["time"]
                for r in pair
            )
            and {r["arm"] for r in pair if r} == {"active", "control"},
            "KEY_MISMATCH",
        )

    admission_origin(g, row, data, node)


def refusal(g: Graph, s: Fields, e: Fields, cell: Fields) -> None:
    incident = g.value(e["refusal"])
    rule = g.value(cell["failure_rule"])
    causes = rule["abstention"] if e["outcome"] == "ABSTAINED" else rule["numerical"]
    if e["outcome"] == "INTERRUPTED":
        causes = ["INTERRUPTED", "TRANSIENT"]
        if incident["stage"] == "STARTED" and incident["native"]:
            causes = [classify(incident["native"]).reason]
    if e["outcome"] == "CANCELLED":
        causes = ["CANCELLED"]
    require(
        incident["cause"] in causes
        and incident["actor"] == s["worker"]
        and incident["affected"] == g.value(cell["family"])["features"]
        and incident["instant"] >= g.value(s["lease"])["consumed"],
        "INPUT_MISMATCH",
    )
    stage = incident["stage"]
    predicate = g.value(s["request"])["availability"]
    if e["outcome"] == "FAILED" and stage == "PREPARE":
        require(incident["trace"], "MISSING_DIAGNOSTIC")
        trace = g.value(incident["trace"])
        require(
            trace["request"] == s["request"] and trace["iterations"] == trace["maximum"],
            "INVALID_PROCEDURE",
        )
    else:
        require(incident["trace"] is None, "INVALID_PROCEDURE")
    if e["outcome"] in ("FAILED", "ABSTAINED"):
        if stage == "PREPARE":
            require(
                predicate == ("EXHAUSTED" if e["outcome"] == "FAILED" else "UNAVAILABLE"),
                "INVALID_PROCEDURE",
            )
        else:
            require(
                stage == "STARTED"
                or stage == "ADMISSION"
                and e["outcome"] == "ABSTAINED"
                and predicate == "UNAVAILABLE",
                "INVALID_PROCEDURE",
            )
    if stage != "STARTED":
        require(incident["native"] is None)
    else:
        require(incident["native"], "REFERENCE_MISSING")
        mapped = classify(incident["native"])
        require(
            mapped.reason == incident["cause"]
            and e["outcome"] == ("FAILED" if mapped.disposition == "FAILED" else "INTERRUPTED"),
            "INVALID_PROCEDURE",
        )
    if stage == "STARTED":
        captured(g, s, e)
        cap = g.value(e["capture"])
        require(
            e["archive"] is None
            and incident["original"] == cap["journal"]["terminal"]
            and g.value(incident["original"])["reason"] == incident["native"],
            "INPUT_MISMATCH",
        )
    elif stage == "ADMISSION":
        require(
            e["admission"]
            and e["proof"] == g.value(e["admission"])["proof"]
            and all(not e[k] for k in SUPPORT if k not in ("admission", "proof"))
            and not incident["original"],
            "INPUT_MISMATCH",
        )
        data = g.value(e["admission"])
        admission(g, data)
        admission_match(g, s, data, cell)
        require(
            data["matrix"] == g.value(s["inputs"])["content"]
            and g.value(data["manifest"])["environment"] == s["environment"],
            "INPUT_MISMATCH",
        )
    else:
        require(
            stage in ("PREPARE", "CANCELLED")
            and not any(e[k] for k in SUPPORT)
            and incident["original"] is None,
            "INPUT_MISMATCH",
        )


def science(g: Graph, plan: str, s: Fields, e: Fields, observation: Fields) -> Fields:
    data = g.value(observation["input"])
    require(
        observation["input"] == s["inputs"]
        and observation["design"] == e["realization"]
        and [r["feature"] for r in observation["rows"]] == data["features"],
        "INPUT_MISMATCH",
    )
    design = None
    if e["realization"]:
        actual = g.value(e["realization"])
        design = {k: actual[k] for k in DESIGN_FIELDS}
    if e["outcome"] == "COMPLETED":
        require(observation["rows"] == g.rows[e["capture"]["content"]], "INPUT_MISMATCH")
    else:
        reason = g.value(e["refusal"])["cause"]
        for r in observation["rows"]:
            require(
                r["status"] == ("failed" if e["outcome"] == "FAILED" else "unavailable")
                and r["reason"] == reason
                and r["hypothesis"] is None
                and r["convergence"] == ("failed" if e["outcome"] == "FAILED" else "not_run")
                and all(r[k] is None for k in ("effect", "p", "q", "holm", "diagnostic")),
                "INPUT_MISMATCH",
            )
    return dict(
        plan=plan,
        cell=s["cell"],
        index=s["index"],
        input=data,
        design=design,
        outcome=e["outcome"],
        rows=observation["rows"],
    )


def shard(g: Graph, record: Record) -> None:
    h = record.payload
    items = g.value(h["items"])
    costs = g.value(h["resource_log"])
    require(h["count"] == len(items) == len(costs), "INPUT_MISMATCH")
    rows = []
    for offset, (item, cost) in enumerate(zip(items, costs, strict=True)):
        e = g.body(item["execution"])
        require(e["outcome"] not in ("INTERRUPTED", "CANCELLED"), "UNKNOWN_HISTORY")
        s = g.body(e["start"])
        history = g.value(item["history"])
        require(
            s["debit"] == h["debit"]
            and s["cell"] == h["cell"]
            and s["index"] == h["start"] + offset
            and item["opportunity"] == s["opportunity"]
            and item["execution"] == cost["execution"] == history["execution"]
            and cost["usage"] == e["usage"]
            and history["start"] == e["start"]
            and history["access"] == g.value(s["lease"])["access"]
            and history["retained"] == sha(canonical([e["start"], item["execution"]]))
            and history["prior"] == e["prior"],
            "INPUT_MISMATCH",
        )
        plan = g.body(g.body(s["debit"])["intent"])["plan"]
        ceiling = g.value(e["usage"]["reserved"])
        if e["outcome"] == "COMPLETED":
            require(
                cost["scratch_bytes"] <= ceiling["scratch_bytes"]
                and cost["wal_bytes"] <= ceiling["wal_bytes"],
                "RESOURCE_LIMIT",
            )
        rows.append(science(g, plan, s, e, g.value(item["evidence"])))
    g.rows[record.digest] = rows
    require(
        row_root("observations", len(rows), rows) == h["observation_root"]
        and row_root(
            "history",
            len(rows),
            (
                dict(plan=row["plan"], cell=row["cell"], index=row["index"], item=item)
                for row, item in zip(rows, items, strict=True)
            ),
        )
        == h["history_root"],
        "INPUT_MISMATCH",
    )


def accounting(g: Graph, items: list[Fields], log: Fields) -> None:
    winners = [item["execution"] for item in items]
    keys = [
        v
        for key in winners
        for v in (*(g.value(g.body(key)["prior"]) if g.body(key)["prior"] else ()), key)
    ]
    starts = [g.body(k)["start"] for k in keys]
    path = g.value(log["path"])
    require(
        log["winners"] == winners
        and sorted(log["starts"]) == sorted(starts)
        and log["starts"] == [r["start"] for r in path]
        and all(r["terminal"] for r in path)
        and sorted(keys) == sorted(r["terminal"] for r in path)
        and sorted(winners) == sorted(r["terminal"] for r in path if r["winner"]),
        "UNKNOWN_HISTORY",
    )
    unique([g.body(k)["id"] for k in starts])
    unique([g.body(k)["method_attempt"] for k in keys if g.body(k)["method_attempt"]])
    unique([g.value(g.body(k)["lease"])["access"] for k in starts])
    unique([g.value(x["history"])["winner"] for x in items])
    uses = [g.body(v)["usage"] for v in keys]
    require(
        all(g.body(v)["outcome"] not in ("INTERRUPTED", "CANCELLED") for v in winners),
        "UNKNOWN_HISTORY",
    )
    unknown = sum(
        any(u[k] is None for k in AMOUNTS)
        or bool(u["termination"] and g.value(u["termination"])["status"] == "UNKNOWN")
        for u in uses
    )
    require(log["unknown"] == unknown, "UNKNOWN_HISTORY")
    for k in AMOUNTS:
        amounts = [u[k] or 0 for u in uses]
        require(log[k] == (max(amounts) if k == "peak_bytes" else sum(amounts)), "INPUT_MISMATCH")


def seal(g: Graph, record: Record) -> None:
    v = record.payload
    i = g.body(g.body(v["debit"])["intent"])
    require(i["inventory"] == v["inventory"], "INPUT_MISMATCH")
    planned = g.rows[v["inventory"]]
    items: list[Fields] = []
    rows: list[Fields] = []
    for _, _, key in g.indexed(v["shard_index"]):
        shard = g.body(key)
        require(
            shard["debit"] == v["debit"] and len(rows) + shard["count"] <= len(planned),
            "INPUT_MISMATCH",
        )
        items.extend(g.value(shard["items"]))
        rows.extend(g.rows[key])
    require([item["opportunity"] for item in items] == [r["id"] for r in planned], "INPUT_MISMATCH")
    path_events(g, v["debit"], g.value(v["accounting"])["path"])
    accounting(g, items, g.value(v["accounting"]))
    check_sealed_events(g, i, g.value(v["accounting"]))
    history = (
        dict(plan=i["plan"], cell=r["cell"], index=r["index"], item=item)
        for r, item in zip(planned, items, strict=True)
    )
    require(
        row_root("observations", len(rows), rows) == v["observations_root"]
        and row_root("history", len(items), history) == v["history_root"],
        "INPUT_MISMATCH",
    )
    g.rows[record.digest] = items


def commitment(purpose: str, nonce: str, value: Fields) -> str:
    require(purpose in ("truth", "realization"), "WRONG_DOMAIN")
    return sha(
        b"devharness.qualification."
        + purpose.encode()
        + b"/2\0"
        + bytes.fromhex(nonce)
        + canonical(value)
    )
