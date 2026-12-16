"""Independent mandate to ordered paired-profile challenges and bound tuples."""

from fractions import Fraction
from uuid import UUID

from devharness.custody.v3.codec import SAFE, Fields, canonical, require

from .graph import Graph
from .wire import sha

PURPOSES = ["parameters", "biology", "assignment", "nuisance", "measurement", "sentinel"]
ALLOCATIONS = [5_000_000, 10_000_000, 50_000_000]
METHOD = "devharness.paired-sharp-null"


def identity(*parts: object) -> str:
    raw = bytes.fromhex(sha(b"devharness.qualification.id/1\0" + canonical(list(parts))))
    return str(UUID(bytes=raw[:16], version=4))


def unique(items: list[str]) -> None:
    require(len(set(items)) == len(items), "DUPLICATE_ID")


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
    for key in ("modules", "native"):
        unique([x["name"] for x in dep[key]])
    require(g.value(s["stream_policy"])["components"] == PURPOSES, "SCOPE_CHANGED")
    review = g.value(s["review_policy"])
    unique([review["developer"], review["investigator"], *review["assessors"], *review["officers"]])
    require(len(review["assessors"]) >= 2, "ROLE_CONFLICT")


def challenge(g: Graph, s: Fields, r: Fields, p: Fields, option: Fields | None) -> Fields:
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


def bounds(cell: Fields, p: Fields) -> list[Fields]:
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
        rate = Fraction(*p[rule])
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
                planning_rate=p[rule],
            )
        )
    return result


def regime(g: Graph, s: Fields, r: Fields) -> None:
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
    unique([g.value(a["alternative"])["id"] for a in r["alternatives"]])
    for option in r["alternatives"]:
        effects = g.value(option["alternative"])["effects"]
        require([e["feature"] for e in effects] == features, "FAMILY_MISMATCH")
        changed = {e["feature"] for e in effects if e["control"] != e["active"]}
        rule = g.value(option["sentinel"])
        require(
            0 < len(changed) < len(features)
            and set(rule["features"]) <= changed
            and (rule["rule"] != "fixed" or len(rule["features"]) == 1),
            "UNSUPPORTED_DESIGN",
        )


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
        require(
            g.body(last["reservation"])["attempt"] == attempt - 1
            and g.value(last["charges"])["retained"] == a["predecessor"],
            "UNKNOWN_HISTORY",
        )
    cells: list[Fields] = []
    gates: list[Fields] = []
    programs: list[str] = []
    for r in g.value(s["support_matrix"])["regimes"]:
        regime(g, s, r)
        for program in r["programs"]:
            programs.extend([program["program"], program["slot"]])
            for option in [None, *r["alternatives"]]:
                require(len(cells) < len(p["cells"]), "FAMILY_MISMATCH")
                cell = challenge(g, s, r, program, option)
                cells.append(cell)
                gates.extend(bounds(cell, program))
    unique(programs)
    unique([x["id"] for x in cells + gates])
    require(
        cells == p["cells"]
        and gates == p["gates"]
        and len(gates) == p["k"]
        and p["n"] <= SAFE // len(cells),
        "FAMILY_MISMATCH",
    )
