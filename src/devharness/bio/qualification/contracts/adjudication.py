"""Verify the sealed denominator, commitment openings and subsequent adjudication binding."""

from fractions import Fraction
from struct import unpack_from

from devharness.custody.v3.codec import Fields, Record, canonical, require

from .graph import Graph
from .matrix import scheduled, unique
from .observations import commitment
from .wire import row_root, sha


def draws(g: Graph, truth: Fields, cell: Fields, scope: Fields) -> None:
    seed = bytes.fromhex(g.value(scope["stream_policy"])["seed"])
    b = g.value(cell["definition"])["pairs"]
    for draw in truth["draws"]:
        # Verify the single precommitted counter block. Never search for a favorable draw.
        digest = sha(
            b"devharness.qualification.draw/1\0" + seed + bytes.fromhex(draw["key"]) + bytes(8)
        )
        word = int.from_bytes(bytes.fromhex(digest)[:4], "little")
        require(draw["counter"] == 0 and draw["words"] == [word], "INPUT_MISMATCH")
        if draw["purpose"] == "assignment":
            require(truth["mask"] == word % (1 << b), "INPUT_MISMATCH")
        if draw["purpose"] == "sentinel" and cell["alternative"]:
            choices = g.value(cell["sentinel_rule"])["features"]
            n = len(choices)
            require(
                word < (1 << 32) // n * n and truth["sentinel"] == choices[word % n],
                "INPUT_MISMATCH",
            )


def opening(g: Graph, row: Fields, truth: Fields, cell: Fields, execution: Fields) -> None:
    require(
        truth["opportunity"] == row["id"]
        and commitment("truth", truth["nonce"], truth) == row["truth_commitment"]
        and commitment("realization", truth["realization_nonce"], row["blind_input"])
        == row["realization_commitment"],
        "INPUT_MISMATCH",
    )
    require(truth["nonce"] != truth["realization_nonce"], "DUPLICATE_ID")
    data = g.value(row["blind_input"])
    names = data["observations"]
    features = data["features"]
    b = len(names) // 2
    require(
        truth["mask"] < 1 << b
        and len(truth["nulls"]) == len(features)
        and [v["observation"] for v in truth["potential"]] == names,
        "INPUT_MISMATCH",
    )
    streams = g.value(row["units"])["streams"]
    require(
        [dict(key=v["key"], purpose=v["purpose"]) for v in truth["draws"]] == streams,
        "INPUT_MISMATCH",
    )
    start = g.body(execution["start"])
    intent = g.body(g.body(start["debit"])["intent"])
    scope = g.body(g.body(intent["plan"])["scope"])
    draws(g, truth, cell, scope)
    if execution["capture"]:
        facts = g.value(g.value(execution["capture"])["facts"])
        require(facts["mask"] == truth["mask"], "INPUT_MISMATCH")
    if execution["admission"]:
        manifest = g.value(g.value(execution["admission"])["manifest"])
        arms = {r["key"]: r["arm"] for r in manifest["nodes"][0]["metadata"]}
        require(
            all(
                (arms[k] == "active") == (((truth["mask"] >> (i // 2)) & 1) == i % 2)
                for i, k in enumerate(names)
            ),
            "INPUT_MISMATCH",
        )
    model = g.value(cell["alternative"] or cell["truth_rule"])
    schedule = scheduled(model, features, len(names))
    actual = g.data(data["content"])
    nulls = [True] * len(features)
    for i, member in enumerate(truth["potential"]):
        require(len(member["control"]) == len(features) == len(member["active"]))
        active = (truth["mask"] >> (i // 2)) & 1 == i % 2
        for j, value in enumerate(member["active"] if active else member["control"]):
            require(
                (member["control"][j], member["active"][j]) == schedule[i, features[j]],
                "INPUT_MISMATCH",
            )
            nulls[j] &= member["control"][j] == member["active"][j]
            require(
                unpack_from(
                    "<Q",
                    actual,
                    8 * (1 + data["source_rows"][i] * len(features) + data["source_columns"][j]),
                )[0]
                == value,
                "INPUT_MISMATCH",
            )
    require(nulls == truth["nulls"] and any(nulls), "INPUT_MISMATCH")
    if cell["alternative"]:
        require(
            truth["sentinel"] in g.value(cell["sentinel_rule"])["features"]
            and not nulls[features.index(truth["sentinel"])],
            "INPUT_MISMATCH",
        )
    else:
        require(all(nulls) and truth["sentinel"] is None, "INPUT_MISMATCH")


def trace(components: list[Fields], n: int, available: bool) -> None:
    for feature in components:
        require(feature["support"] == 1 << n, "INPUT_MISMATCH")
        if not available:
            require(
                feature["reason"]
                and all(feature[k] is None for k in ("p", "q", "holm", "statistic", "extreme")),
                "INPUT_MISMATCH",
            )
        else:
            require(
                feature["reason"] is None
                and all(feature[k] is not None for k in ("p", "q", "holm", "statistic", "extreme")),
                "INPUT_MISMATCH",
            )
            require(n % Fraction(feature["statistic"]).denominator == 0, "INPUT_MISMATCH")
            p = Fraction(*feature["p"])
            require(
                p == Fraction(feature["extreme"], feature["support"])
                and 0 < p <= Fraction(*feature["q"]) <= 1
                and p <= Fraction(*feature["holm"]) <= 1,
                "INPUT_MISMATCH",
            )


def check_row(g: Graph, c: Fields, cell: Fields, row: Fields, item: Fields) -> None:
    require(c["opportunity"] == row["id"] and c["execution"] == item["execution"], "INPUT_MISMATCH")
    truth = g.value(c["truth"])
    opening(g, row, truth, cell, g.body(item["execution"]))
    comparison = g.value(c["comparison"])
    rebuilt = g.value(c["reconstruction"])
    data = g.value(row["blind_input"])
    features = data["features"]
    require(
        comparison["opportunity"] == rebuilt["opportunity"] == row["id"]
        and rebuilt["mask"] == truth["mask"]
        and rebuilt["members"] == data["observations"]
        and [v["feature"] for v in comparison["features"]] == features
        and [v["feature"] for v in rebuilt["results"]] == features
        and Fraction(*comparison["threshold"]) == Fraction(cell["allocation_ppb"] * 4, 5 * 10**9),
        "FAMILY_MISMATCH",
    )
    trace(rebuilt["results"], len(data["observations"]) // 2, rebuilt["disposition"] == "REBUILT")
    rejects = [v["rejected"] for v in comparison["features"]]
    false = sum(x and y for x, y in zip(rejects, truth["nulls"], strict=True))
    detected = rejects[features.index(truth["sentinel"])] if cell["alternative"] else None
    require(
        c["false_count"] == false
        and c["program_false"] == c["slot_false"] == bool(false)
        and c["rejection_count"] == sum(rejects)
        and c["detected"] is detected
        and c["covered"] is None
        and (c["effect_error"] is None) == (comparison["missing_effect"] is not None),
        "INPUT_MISMATCH",
    )
    outcome = g.body(item["execution"])["outcome"]
    if outcome == "COMPLETED":
        actual = g.value(item["evidence"])["rows"]
        threshold = Fraction(*comparison["threshold"])
        require(
            not c["omissions"]
            and not c["exclusions"]
            and not c["no_call"]
            and not c["numerical_failure"]
            and rejects == [r["holm"] <= threshold for r in actual],
            "INPUT_MISMATCH",
        )
    else:
        require(
            not any(rejects)
            and c["no_call"]
            and c["omissions"] == len(features)
            and c["effect_error"] is None
            and c["numerical_failure"] == (outcome == "FAILED"),
            "INPUT_MISMATCH",
        )
    require(c["omissions"] + c["exclusions"] <= len(features), "INPUT_MISMATCH")


def totals(cell: str, rows: list[Fields]) -> Fields:
    def count(key: str) -> int:
        return sum(r[key] or 0 for r in rows)

    return dict(
        cell=cell,
        opportunities=len(rows),
        program=count("program_false"),
        slot=count("slot_false"),
        detected=count("detected"),
        covered=count("covered"),
        numerical=count("numerical_failure"),
        no_call=count("no_call"),
        omitted=count("omissions"),
        exclusions=count("exclusions"),
    )


def reach_row(g: Graph, item: Fields, c: Fields, reach: Fields) -> None:
    terminal = g.body(item["execution"])
    rows = g.value(item["evidence"])["rows"]
    statuses = [r["status"] for r in rows]
    unavailable = statuses.count("unavailable")
    failed = statuses.count("failed")
    filtered = statuses.count("filtered")
    require(
        reach["reached"]
        and reach["attempted"] == (terminal["method_attempt"] is not None)
        and reach["complete"] == (terminal["outcome"] == "COMPLETED")
        and reach["failed"] == failed
        and reach["unavailable"] == unavailable
        and reach["filtered"] == filtered == c["exclusions"]
        and failed + unavailable == c["omissions"]
        and len(rows) == statuses.count("estimated") + c["omissions"] + c["exclusions"],
        "INPUT_MISMATCH",
    )


def census(g: Graph, j: Fields, rows: list[Fields], p: Fields) -> None:
    n = p["n"]
    expected = [totals(cell["id"], rows[i * n : i * n + n]) for i, cell in enumerate(p["cells"])]
    require(list(g.value(j["totals"])) == expected, "INPUT_MISMATCH")
    for role in ("reach", "failures", "discrepancies"):
        require(
            [v["opportunity"] for v in g.value(j[role])] == [v["opportunity"] for v in rows],
            "INPUT_MISMATCH",
        )
    for i, c in enumerate(rows):
        reach = g.value(j["reach"])[i]
        reach_row(g, g.rows[j["seal"]][i], c, reach)
        require(
            reach["no_call"] == c["no_call"]
            and Fraction(*reach["fdp"]) == Fraction(c["false_count"], max(1, c["rejection_count"])),
            "INPUT_MISMATCH",
        )
        e = g.body(c["execution"])
        comparison = g.value(c["comparison"])
        if not all(
            all(v[k] for k in ("component", "diagnostic", "threshold", "family"))
            for v in comparison["features"]
        ):
            require(g.value(j["discrepancies"])[i]["discrepancies"], "INPUT_MISMATCH")
        if e["refusal"]:
            require(
                g.value(e["refusal"])["cause"] in g.value(j["failures"])[i]["reasons"]
                and not reach["complete"],
                "INPUT_MISMATCH",
            )


def judgment(g: Graph, record: Record) -> None:
    j = record.payload
    seal = g.body(j["seal"])
    inv = g.body(seal["inventory"])
    p = g.body(inv["plan"])
    scope = g.body(p["scope"])
    ind = g.value(j["independence"])
    require(
        j["oracle"] == scope["oracle"]
        and ind["generator"] == scope["generator"]
        and ind["inventory"] == seal["inventory"]
        and not ind["reused"]
        and all(ind[k] == inv[k] for k in ("membership", "relatedness", "prior_use")),
        "INPUT_MISMATCH",
    )
    indexed = g.indexed(j["checks"])
    expected = g.rows[seal["inventory"]]
    require(len(indexed) == len(expected), "INPUT_MISMATCH")
    for pos, (cell, i, c) in enumerate(indexed):
        row = expected[pos]
        require((cell, i) == (row["cell"], row["index"]), "INPUT_MISMATCH")
        check_row(g, c, p["cells"][pos // p["n"]], row, g.rows[j["seal"]][pos])
    rows = [c for _, _, c in indexed]
    census(g, j, rows, p)
    require(
        j["adjudication_root"]
        == row_root(
            "adjudication",
            len(rows),
            (
                dict(
                    observations_root=seal["observations_root"],
                    opening=c["truth"]["content"],
                    check=dict(
                        c,
                        execution=sha(
                            canonical([inv["plan"], row["cell"], row["index"], row["id"]])
                        ),
                    ),
                )
                for c, row in zip(rows, expected, strict=True)
            ),
        ),
        "INPUT_MISMATCH",
    )
    g.rows[record.digest] = rows


def enclosure(g: Graph, ref: Fields) -> tuple[Fraction, Fraction]:
    obj = g.value(ref)
    a, b, d = (int.from_bytes(g.data(obj[k]), "little") for k in ("low", "high", "denominator"))
    require(d and a <= b, "INPUT_MISMATCH")
    return Fraction(a, d), Fraction(b, d)


def assurance(g: Graph, plan: Fields) -> None:
    low = high = Fraction()
    for ref in plan["misses"]:
        a, b = enclosure(g, ref)
        require(b <= 1, "INPUT_MISMATCH")
        low += a
        high += b
        require(
            max(low.denominator.bit_length(), high.denominator.bit_length()) <= 524288,
            "RESOURCE_LIMIT",
        )
    a, b = enclosure(g, plan["total"])
    require(a <= low <= high <= b <= len(plan["misses"]), "INPUT_MISMATCH")
    if plan["status"] == "FEASIBLE":
        require(b <= Fraction(1, 10), "INPUT_MISMATCH")
    if plan["status"] == "INSUFFICIENT":
        require(a > Fraction(1, 10), "INPUT_MISMATCH")


def adjacent(g: Graph, exact: Fields, p: Fields) -> None:
    delta = Fraction(1, (20 << p["attempt"]) * p["k"])
    if exact["status"] == "UNRESOLVED":
        require(
            exact["cutoff"] is None and not exact["left"] and not exact["right"], "INPUT_MISMATCH"
        )
        return
    require(
        bool(exact["left"]) == (exact["cutoff"] is not None) and exact["right"], "INPUT_MISMATCH"
    )
    if exact["left"]:
        require(enclosure(g, exact["left"])[1] <= delta, "INPUT_MISMATCH")
    a, b = enclosure(g, exact["right"])
    require(delta < a <= b <= 1, "INPUT_MISMATCH")


def bound(g: Graph, gate: Fields, limit: Fields, total: Fields, p: Fields) -> None:
    n = p["n"]
    metric: str = gate["metric"]
    value = total[{"power": "detected", "numerical_failure": "numerical"}.get(metric, metric)]
    exact = g.value(limit["exact_check"])
    adjacent(g, exact, p)
    bad = n - value if gate["side"] == "lower" else value
    cutoff = limit["cutoff"]
    require(
        gate["id"] == limit["gate"] == exact["gate"]
        and n == limit["denominator"] == exact["n"]
        and value == limit["numerator"]
        and gate["target"] == exact["target"]
        and exact["bad"] == bad
        and exact["cutoff"] == cutoff
        and (cutoff is None or cutoff < n)
        and 0 <= limit["bound"] <= 1
        and int.from_bytes(g.data(exact["delta_denominator"]), "little")
        == (20 << p["attempt"]) * p["k"],
        "INPUT_MISMATCH",
    )
    lower = gate["side"] == "lower"
    shown = Fraction(limit["bound"])
    passed = exact["status"] == "PROVED" and cutoff is not None and bad <= cutoff
    target = Fraction(*gate["target"])
    require(
        limit["pass"] == passed and ((shown >= target if lower else shown <= target) == passed),
        "INPUT_MISMATCH",
    )
    if exact["status"] == "UNRESOLVED" or bad == n:
        require(shown == (0 if lower else 1), "INPUT_MISMATCH")
    else:
        require(
            shown <= Fraction(value, n) if lower else shown >= Fraction(value, n), "INPUT_MISMATCH"
        )


def assessment(g: Graph, a: Fields) -> None:
    j = g.body(a["judgment"])
    seal = g.body(j["seal"])
    inv = g.body(seal["inventory"])
    p = g.body(a["plan"])
    diag = g.value(a["diagnostic_evidence"])
    plan = g.value(a["planning"])
    roster = g.value(a["roster"])
    require(
        inv["plan"] == a["plan"]
        and diag["judgment"] == a["judgment"]
        and roster["policy"] == g.body(p["scope"])["review_policy"]
        and len(a["limits"]) == len(plan["misses"]) == p["k"]
        and plan["searched_from"] <= p["n"] == plan["n"] <= plan["cap"],
        "INPUT_MISMATCH",
    )
    assurance(g, plan)
    totals_by_id = {t["cell"]: t for t in g.value(j["totals"])}
    for gate, limit in zip(p["gates"], a["limits"], strict=True):
        bound(g, gate, limit, totals_by_id[gate["challenge"]], p)
    subjects = roster["subjects"]
    unique([g.body(s["key"])["key"] for s in subjects])
    require(
        [s["actor"] for s in subjects] == g.value(roster["policy"])["assessors"], "ROLE_CONFLICT"
    )
    if a["decision"] == "CONFORMANT":
        require(
            all(x["pass"] for x in a["limits"])
            and plan["status"] == "FEASIBLE"
            and roster["status"] == "MODEL_ONLY"
            and all(
                s["admitted"] <= roster["instant"] < s["expires"]
                and (not s["revoked"] or s["revoked"] > roster["instant"])
                for s in subjects
            )
            and all(
                g.value(x["reconstruction"])["disposition"] == "REBUILT"
                for x in g.rows[a["judgment"]]
            )
            and not diag["missing"]
            and not diag["violations"]
            and not g.value(seal["accounting"])["unknown"]
            and all(not x["discrepancies"] for x in g.value(j["discrepancies"]))
            and all(not x["reasons"] for x in g.value(j["failures"]))
            and all(
                g.body(x["execution"])["outcome"] == "COMPLETED"
                and not (x["omissions"] or x["exclusions"] or x["no_call"])
                for x in g.rows[a["judgment"]]
            ),
            "UNQUALIFIED_METHODOLOGY",
        )
