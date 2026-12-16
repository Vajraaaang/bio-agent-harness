"""Verify the sealed denominator, commitment openings and subsequent adjudication binding."""

from fractions import Fraction
from struct import unpack_from

from devharness.custody.v3.codec import Fields, Record, canonical, require

from .comparison import compare, differences, outward, reconcile_reference
from .graph import Graph
from .matrix import observation_order, scheduled
from .observations import commitment
from .openings import check_study
from .review import check_roster
from .wire import row_root, sha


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
    mode = check_study(g, truth, cell, scope, row, intent["plan"])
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
            # An alternative is a declared measured endpoint, even when the
            # custodian supplies a separate schedule commitment for each study.
            if mode != "STUDY" or cell["alternative"] is not None:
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
    prescribed = [
        all(schedule[i, f][0] == schedule[i, f][1] for i in range(len(names))) for f in features
    ]
    require(nulls == truth["nulls"] == prescribed and any(nulls), "INPUT_MISMATCH")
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
                and all(
                    feature[k] is None
                    for k in ("p", "q", "holm", "statistic", "extreme", "minimum", "hypothesis")
                ),
                "INPUT_MISMATCH",
            )
        else:
            require(
                feature["reason"] is None
                and all(
                    feature[k] is not None
                    for k in ("p", "q", "holm", "statistic", "extreme", "minimum", "hypothesis")
                ),
                "INPUT_MISMATCH",
            )
            require(n % Fraction(feature["statistic"]).denominator == 0, "INPUT_MISMATCH")
            p = Fraction(*feature["p"])
            minimum = Fraction(*feature["minimum"])
            require(
                0 < minimum <= p
                and minimum.numerator == 1
                and feature["support"] % minimum.denominator == 0,
                "INVALID_RESULT",
            )
            require(
                p == Fraction(feature["extreme"], feature["support"])
                and 0 < p <= Fraction(*feature["q"]) <= 1
                and p <= Fraction(*feature["holm"]) <= 1,
                "INPUT_MISMATCH",
            )

    if available:
        reconcile_reference(components)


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
    require(c["effect_error"] is None, "INAPPLICABLE")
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
            and comparison["missing_effect"] == "INAPPLICABLE"
            and comparison["features"] == compare(actual, rebuilt, threshold),
            "INPUT_MISMATCH",
        )
    else:
        require(
            not any(rejects)
            and comparison["missing_effect"] == "NO_ESTIMATE"
            and all(
                not v[k]
                for v in comparison["features"]
                for k in ("component", "diagnostic", "threshold", "family")
            )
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
    by_id = {
        cell["id"]: totals(cell["id"], rows[i * n : i * n + n])
        for i, cell in enumerate(observation_order(p))
    }
    expected = [by_id[cell["id"]] for cell in p["cells"]]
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
        defects = differences(comparison, g.value(c["reconstruction"]))
        reasons = [g.value(e["refusal"])["cause"]] if e["refusal"] else []
        require(
            g.value(j["discrepancies"])[i]["discrepancies"] == defects
            and g.value(j["failures"])[i]["reasons"] == reasons,
            "ORACLE_MISMATCH",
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
    ordered = observation_order(p)
    for pos, (cell, i, c) in enumerate(indexed):
        row = expected[pos]
        require((cell, i) == (row["cell"], row["index"]), "INPUT_MISMATCH")
        check_row(g, c, ordered[pos // p["n"]], row, g.rows[j["seal"]][pos])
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
    # At n=1, F(0) >= 4/5 for every supported gate, so the pass set is empty.
    # General binomial proofs and search are outside this interface.
    if plan["status"] == "UNRESOLVED":
        require(
            all(enclosure(g, x) == (Fraction(), Fraction(1)) for x in plan["misses"])
            and enclosure(g, plan["total"]) == (Fraction(), Fraction(len(plan["misses"]))),
            "INPUT_MISMATCH",
        )
        return
    require(plan["n"] == 1, "UNCERTIFIED_PLANNING")
    k = len(plan["misses"])
    require(
        plan["status"] == "INSUFFICIENT"
        and all(enclosure(g, x) == (Fraction(1), Fraction(1)) for x in plan["misses"])
        and enclosure(g, plan["total"]) == (Fraction(k), Fraction(k)),
        "INPUT_MISMATCH",
    )


def bound(g: Graph, gate: Fields, limit: Fields, total: Fields, p: Fields, plan: str) -> None:
    n = p["n"]
    metric: str = gate["metric"]
    value = total[{"power": "detected", "numerical_failure": "numerical"}.get(metric, metric)]
    exact = g.value(limit["exact_check"])
    lower = gate["side"] == "lower"
    bad = n - value if lower else value
    denom = (20 << p["attempt"]) * p["k"]
    require(
        gate["id"] == limit["gate"] == exact["gate"]
        and exact["plan"] == plan
        and exact["metric"] == metric
        and exact["k"] == p["k"]
        and exact["attempt"] == p["attempt"]
        and n == limit["denominator"] == exact["n"]
        and value == limit["numerator"]
        and exact["target"] == gate["target"]
        and exact["bad"] == bad
        and int.from_bytes(g.data(exact["delta_denominator"]), "little") == denom,
        "INPUT_MISMATCH",
    )
    require(
        not limit["pass"] and exact["cutoff"] is limit["cutoff"] is None and not exact["left"],
        "UNCERTIFIED_LIMIT",
    )
    endpoint = Fraction(0 if lower else 1)
    if exact["status"] == "PROVED":
        require(n == 1 and exact["right"], "UNCERTIFIED_LIMIT")
        target = Fraction(*gate["target"])
        cdf = target if lower else 1 - target
        lo, hi = enclosure(g, exact["right"])
        require(Fraction(1, denom) < lo <= cdf <= hi <= 1, "UNCERTIFIED_LIMIT")
        if not bad:
            endpoint = Fraction(1 if lower else denom - 1, denom)
    else:
        require(exact["right"] is None, "UNCERTIFIED_LIMIT")
    require(limit["bound"] == outward(endpoint, gate["side"]), "INPUT_MISMATCH")


def assessment(g: Graph, a: Fields) -> None:
    j = g.body(a["judgment"])
    seal = g.body(j["seal"])
    inv = g.body(seal["inventory"])
    p = g.body(a["plan"])
    diag = g.value(a["diagnostic_evidence"])
    plan = g.value(a["planning"])
    roster = g.value(a["roster"])
    require(
        inv["plan"] == a["plan"] == plan["plan"]
        and diag["judgment"] == a["judgment"]
        and roster["policy"] == g.body(p["scope"])["review_policy"]
        and len(a["limits"]) == len(plan["misses"]) == p["k"]
        and plan["searched_from"] <= p["n"] == plan["n"] <= plan["cap"],
        "INPUT_MISMATCH",
    )
    assurance(g, plan)
    totals_by_id = {t["cell"]: t for t in g.value(j["totals"])}
    for gate, limit in zip(p["gates"], a["limits"], strict=True):
        bound(g, gate, limit, totals_by_id[gate["challenge"]], p, a["plan"])

    check_roster(g, a, j, seal, roster)
    discrepancies = g.value(j["discrepancies"])
    missing = [
        x["opportunity"] for x in discrepancies if "MISSING_DIAGNOSTIC" in x["discrepancies"]
    ]
    violations = sorted(
        {v for row in discrepancies for v in row["discrepancies"]}
        | {v for row in g.value(j["failures"]) for v in row["reasons"]}
    )
    require(diag["missing"] == missing and diag["violations"] == violations, "INPUT_MISMATCH")
    hard = bool({"ORACLE_MISMATCH", "NUMERICAL_FAILURE"}.intersection(violations))
    require(a["decision"] == ("FAIL" if hard else "HOLD"), "UNQUALIFIED_METHODOLOGY")
