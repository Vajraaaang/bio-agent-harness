"""Independent mandate to ordered paired-profile challenges and bound tuples."""

from fractions import Fraction
from uuid import UUID

from devharness.custody.v3.codec import SAFE, Fields, canonical, require

from .graph import Graph
from .review import directory
from .wire import original, sha

PURPOSES = ["parameters", "biology", "assignment", "nuisance", "measurement", "sentinel"]
ALLOCATIONS = [5_000_000, 10_000_000, 50_000_000]
METHOD = "devharness.paired-sharp-null"


def identity(*parts: object) -> str:
    raw = bytes.fromhex(sha(b"devharness.qualification.id/2\0" + canonical(list(parts))))
    return str(UUID(bytes=raw[:16], version=4))


def unique(items: list[str]) -> None:
    require(len(set(items)) == len(items), "DUPLICATE_ID")


def implementation(g: Graph, s: Fields, dep: Fields) -> None:
    impl = g.body(s["implementation"])
    code = g.body(impl["code"])
    require(g.body(code["format_schema"])["name"] == "expression-sources", "SCOPE_CHANGED")
    sources = original(g.fetch(code["content_sha256"]))
    expected = sorted([[c["name"], c["sha256"]] for c in dep["modules"]])
    require(
        type(sources) is list
        and all(type(x) is list and len(x) == 2 and all(type(v) is str for v in x) for x in sources)
        and sorted(sources) == expected,
        "SCOPE_CHANGED",
    )
    adapter = original(g.fetch(g.body(impl["adapter"])["content_sha256"]))
    require(adapter == [METHOD, impl["code"]], "SCOPE_CHANGED")
    require(not impl["native_dependencies"] and not impl["reference_data"], "UNSUPPORTED_DESIGN")
    policy = g.body(g.body(s["predicate"])["regimes"])
    require(
        (
            policy["minimum_units"],
            policy["maximum_units"],
            policy["minimum_df"],
            policy["maximum_condition"],
        )
        == (2, 16, 1, 1000),
        "SCOPE_CHANGED",
    )


def scope(g: Graph, s: Fields) -> None:
    m = g.body(s["method"])
    require(s["lineage"] == g.policy["lineage"], "SCOPE_CHANGED")
    require(
        m["method_id"] == METHOD
        and m["method_version"] == "1"
        and m["supported_assays"] == ["rna"]
        and g.body(s["claims"])["permitted"] == ["fisher_sharp_null"],
        "SCOPE_CHANGED",
    )
    for role, key in (
        ("implementation", "implementation_digest"),
        ("environment", "environment_digest"),
        ("predicate", "design_requirements"),
        ("assumptions", "statistical_assumptions"),
        ("diagnostics", "diagnostic_requirements"),
    ):
        require(m[key] == s[role], "SCOPE_CHANGED")
    policy = g.body(s["predicate"])
    require(
        policy["assumptions"] == s["assumptions"]
        and policy["sources"] == ["software_fixture"]
        and policy["measurements"] == m["measurement_requirements"]
        and g.body(policy["designs"])["kinds"] == ["paired"]
        and g.body(policy["measurements"])
        == dict(count_only=True, kinds=["raw_integer_counts"], evidence=["SOURCE_ATTESTED"]),
        "SCOPE_CHANGED",
    )
    env = g.body(s["environment"])
    require(
        env["numerical_policy"] == s["tolerance"]
        and g.body(s["tolerance"]) == dict(comparison="exact", absolute=0, relative=0),
        "SCOPE_CHANGED",
    )
    dep = g.value(s["closure"])
    require(
        all(dep[k] == s[k] for k in ("method", "implementation", "environment"))
        and all(dep[k] == env[k] for k in ("lock", "interpreter"))
        and g.body(s["implementation"])["adapter"] == m["adapter_digest"],
        "SCOPE_CHANGED",
    )
    implementation(g, s, dep)
    for key in ("modules", "native"):
        unique([x["name"] for x in dep[key]])
    if not g.view:
        require(g.value(s["stream_policy"])["components"] == PURPOSES, "SCOPE_CHANGED")
    review = g.value(s["review_policy"])
    unique([review["developer"], review["investigator"], *review["assessors"], *review["officers"]])
    require(len(review["assessors"]) >= 2, "ROLE_CONFLICT")
    directory(review)


def observation_order(p: Fields) -> list[Fields]:
    """Canonical pre-opening order independent of the confidential regime classification."""
    return sorted(p["cells"], key=lambda cell: (cell["allocation_ppb"], cell["id"]))


def challenge(s: Fields, r: Fields, p: Fields, option: Fields | None) -> Fields:
    core = {
        k: r[k] for k in ("definition", "family", "truth_rule", "failure_rule", "selection_rule")
    }
    size = p["allocation_ppb"]
    alt = option["alternative"] if option else None
    key = identity(s["lineage"], core, p["program"], p["slot"], size, alt)
    return dict(
        core,
        id=key,
        program=p["program"],
        program_ppb=50_000_000,
        slot=p["slot"],
        allocation_ppb=size,
        alternative=alt,
        sentinel_rule=option["sentinel"] if option else None,
    )


def bounds(cell: Fields, p: Fields, option_index: int) -> list[Fields]:
    result = []
    slot = Fraction(p["allocation_ppb"], 10**9)
    metrics = [
        ("program", Fraction(1, 20), "risk"),
        ("slot", slot, "risk"),
        ("numerical_failure", Fraction(1, 100), "numerical"),
    ]
    if cell["alternative"]:
        metrics.append(("power", Fraction(4, 5), "power"))
    for metric, target, rule in metrics:
        lower = metric == "power"
        planning = p["powers"][option_index - 1]["rate"] if lower else p[rule]
        rate = Fraction(*planning)
        require(target < rate <= 1 if lower else rate < target, "SCOPE_CHANGED")
        result.append(
            dict(
                id=identity(cell["id"], metric),
                challenge=cell["id"],
                metric=metric,
                slot=cell["slot"] if metric == "slot" else None,
                alternative=cell["alternative"] if lower else None,
                side="lower" if lower else "upper",
                target=[target.numerator, target.denominator],
                planning_rate=planning,
            )
        )
    return result


def scheduled(
    model: Fields, features: list[str], members: int
) -> dict[tuple[int, str], tuple[int, int]]:
    """Finite declared values only. Feature defaults and ordered member overrides."""
    require([e["feature"] for e in model["effects"]] == features, "FAMILY_MISMATCH")
    defaults = {v["feature"]: (v["control"], v["active"]) for v in model["effects"]}
    require(model.get("mechanism") != "constant" or not model["changes"], "INVALID_PROCEDURE")
    changes: dict[tuple[int, str], tuple[int, int]] = {}
    for v in model["changes"]:
        k = (v["member"], v["feature"])
        require(k[0] < members and k[1] in defaults and k not in changes, "FAMILY_MISMATCH")
        changes[k] = (v["control"], v["active"])
    require(list(changes) == sorted(changes), "FAMILY_MISMATCH")
    return {(i, f): changes.get((i, f), defaults[f]) for i in range(members) for f in features}


def regime(g: Graph, s: Fields, r: Fields) -> None:
    failure = g.value(r["failure_rule"])
    require(
        failure["numerical"] == ["NUMERICAL_FAILURE"] and failure["abstention"] == ["UNAVAILABLE"],
        "INVALID_PROCEDURE",
    )
    definition = g.value(r["definition"])
    b = definition["pairs"]
    features = g.value(r["family"])["features"]
    unique(features)
    require(
        2 <= b <= 16 and definition["mass"] == [1, 1 << b] and len(features) >= 2,
        "UNSUPPORTED_DESIGN",
    )
    require(g.value(r["selection_rule"])["candidates"] == [s["method"]], "SCOPE_CHANGED")
    require([p["allocation_ppb"] for p in r["programs"]] == ALLOCATIONS, "FAMILY_MISMATCH")
    ids = [g.value(a["alternative"])["id"] for a in r["alternatives"]]
    unique(ids)
    for program in r["programs"]:
        require([x["alternative"] for x in program["powers"]] == ids, "FAMILY_MISMATCH")
    effective: list[str] = []
    require(len(features) * 5 * 10**9 <= 4 * ALLOCATIONS[0] * (1 << b), "RESOLUTION_UNATTAINABLE")
    base = scheduled(g.value(r["truth_rule"]), features, 2 * b)
    require(all(a == b0 for a, b0 in base.values()), "INVALID_PROCEDURE")
    for option in r["alternatives"]:
        schedule = scheduled(g.value(option["alternative"]), features, 2 * b)
        changed = {f for (_, f), (a, b0) in schedule.items() if a != b0}
        rule = g.value(option["sentinel"])
        # Uniform and fixed singletons induce exactly the same measure.
        effective.append(sha(canonical([[list(x) for x in schedule.values()], rule["features"]])))
        require(
            0 < len(changed) < len(features)
            and set(rule["features"]) <= changed
            and (rule["rule"] != "fixed" or len(rule["features"]) == 1),
            "UNSUPPORTED_DESIGN",
        )

    unique(effective)


def proposal(g: Graph, p: Fields) -> None:
    attempt = p["attempt"]
    require(
        1 <= attempt <= p["max_attempts"] <= 48 and attempt <= len(g.policy["attempts"]),
        "UNKNOWN_HISTORY",
    )
    a = g.policy["attempts"][attempt - 1]
    s = g.body(p["scope"])
    require(
        all(a[k] == p[k] for k in ("scope", "phase", "n", "max_attempts"))
        and a["matrix"] == s["support_matrix"]["content"]
        and a["protocol"] == p["protocol_rules"]["content"],
        "SCOPE_CHANGED",
    )
    require(
        p["attempt_budget"] == [1, 20 << attempt]
        and p["assurance_target"] == [9, 10]
        and g.value(p["protocol_rules"])["min_release"] == 10_000,
        "SCOPE_CHANGED",
    )
    require((p["previous"] is None) == (attempt == 1), "UNKNOWN_HISTORY")
    if p["previous"]:
        last = g.body(p["previous"])
        require(not g.value(last["charges"])["orphans"], "UNKNOWN_HISTORY")
        require(
            g.body(last["reservation"])["attempt"] == attempt - 1
            and g.value(last["charges"])["retained"] == a["predecessor"],
            "UNKNOWN_HISTORY",
        )
    generator = g.value(s["generator"])
    expected = "committed-table" if generator["mode"] == "STUDY" else "public schedule"
    require(
        generator["algorithm"] == expected and generator["order"] == PURPOSES,
        "UNSUPPORTED_GENERATION",
    )
    cells: list[Fields] = []
    gates: list[Fields] = []
    programs: list[str] = []
    regimes = g.value(s["support_matrix"])["regimes"]
    unique([sha(canonical([r["definition"], r["family"], r["selection_rule"]])) for r in regimes])
    for r in regimes:
        regime(g, s, r)
        for program in r["programs"]:
            programs.extend([program["program"], program["slot"]])
            for index, option in enumerate([None, *r["alternatives"]]):
                require(len(cells) < len(p["cells"]), "FAMILY_MISMATCH")
                cell = challenge(s, r, program, option)
                cells.append(cell)
                gates.extend(bounds(cell, program, index))
    unique(programs)
    unique([x["id"] for x in cells + gates])
    require(
        cells == p["cells"]
        and gates == p["gates"]
        and len(gates) == p["k"]
        and p["n"] <= SAFE // len(cells),
        "FAMILY_MISMATCH",
    )
