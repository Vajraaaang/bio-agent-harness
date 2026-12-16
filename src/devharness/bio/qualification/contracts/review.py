"""Cross-role consistency of independently retained public model evidence only."""

from collections import defaultdict

from devharness.custody.v3.codec import Fields, canonical, require

from .graph import Graph
from .wire import sha


def directory(policy: Fields) -> dict[str, Fields]:
    actors: dict[str, Fields] = {}
    by_role: dict[str, list[str]] = defaultdict(list)
    keys: set[str] = set()
    accountable: set[str] = set()
    for v in policy["directory"]:
        role = v["duty"]
        kind = "SERVICE" if role in ("worker", "journal") else "HUMAN"
        require(
            kind == v["kind"] and v["accountable"] not in accountable and v["actor"] not in actors,
            "ROLE_CONFLICT",
        )
        require((v["key"] is not None) == (role in ("source", "assessor")), "ROLE_CONFLICT")
        if v["key"]:
            require(v["key"] not in keys, "ROLE_CONFLICT")
            keys.add(v["key"])
        actors[v["actor"]] = v
        accountable.add(v["accountable"])
        by_role[role].append(v["actor"])
    for v in actors.values():
        require(v["accountable"] == v["actor"] or v["accountable"] not in actors, "ROLE_CONFLICT")
    require(
        by_role["developer"] == [policy["developer"]]
        and by_role["investigator"] == [policy["investigator"]]
        and sorted(by_role["assessor"]) == policy["assessors"]
        and sorted(by_role["officer"]) == policy["officers"]
        and all(by_role[k] for k in ("worker", "journal", "source")),
        "ROLE_CONFLICT",
    )
    return actors


def role(g: Graph, scope: Fields, actor: str, kind: str, key: str | None = None) -> None:
    policy = g.value(scope["review_policy"])
    members = directory(policy)
    require(
        actor in members and members[actor]["duty"] == kind and members[actor]["key"] == key,
        "ROLE_CONFLICT",
    )


def review_prefix(g: Graph, roster: Fields, subject: Fields) -> str:
    judgment = g.body(roster["judgment"])
    seal = g.body(judgment["seal"])
    return sha(
        b"devharness.qualification.review/2\0"
        + canonical(
            [
                g.policy["domain"],
                g.policy["workspace"],
                g.policy["account"],
                g.body(seal["inventory"])["plan"],
                seal["debit"],
                judgment["seal"],
                roster["judgment"],
                roster["policy"],
                roster["purpose"],
                subject["actor"],
                subject["key"],
                subject["issued"],
                subject["admitted"],
            ]
        )
    )


def check_roster(g: Graph, a: Fields, j: Fields, seal: Fields, roster: Fields) -> None:
    scope = g.body(g.body(a["plan"])["scope"])
    receipt = g.value(g.body(seal["debit"])["receipt"])
    floor = g.floors[g.body(seal["debit"])["ordinal"]]
    review = g.value(scope["review_policy"])
    path = g.value(g.value(seal["accounting"])["path"])
    winners = [row["won"] for row in path if row["winner"]]
    require(winners, "UNKNOWN_HISTORY")
    reached = max(winners)
    require(
        roster["judgment"] == a["judgment"]
        and floor["review"] == a["roster"]["content"]
        and receipt["instant"] <= reached <= roster["instant"],
        "UNKNOWN_HISTORY",
    )
    subjects = roster["subjects"]
    expected = review["assessors"] if roster["status"] == "MODEL_ONLY" else []
    require([v["actor"] for v in subjects] == expected, "ROLE_CONFLICT")
    for v in subjects:
        role(g, scope, v["actor"], "assessor", g.body(v["key"])["key"])
        require(
            v["reviewed"] == a["judgment"]
            and v["prefix"] == review_prefix(g, roster, v)
            and reached <= v["issued"] <= v["admitted"] <= roster["instant"] < v["expires"],
            "UNKNOWN_HISTORY",
        )
        require(not v["revoked"] or v["revoked"] > roster["instant"], "REVOKED")


def at_closure(g: Graph, c: Fields, log: tuple[Fields, ...]) -> None:
    if not c["assessment"]:
        return
    a = g.body(c["assessment"])
    review = g.value(a["roster"])
    instants = {event["action"]: event["instant"] for event in log}
    require(
        instants["RECONSTRUCT"] <= review["instant"] <= instants["ASSESS"]
        and all(
            instants["RECONSTRUCT"] <= v["issued"]
            and instants["ASSESS"] < v["expires"]
            and (not v["revoked"] or instants["ASSESS"] < v["revoked"])
            for v in review["subjects"]
        ),
        "UNKNOWN_HISTORY",
    )
