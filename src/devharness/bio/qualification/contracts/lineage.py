"""Finite model of independent source custody and discovery dependencies."""

from graphlib import CycleError, TopologicalSorter

from devharness.custody.v3.codec import Fields, Refusal, canonical, require

from .graph import Graph
from .wire import MAX_LINKS, descriptor, sha


def physical_id(namespace: str, kind: str, key: str) -> str:
    return sha(b"devharness.qualification.origin/2\0" + canonical([namespace, kind, key]))


def dependencies(nodes: list[Fields], roots: set[str], shared: set[str]) -> set[str]:
    edges = {n["id"]: n["parents"] for n in nodes}
    require(len(edges) == len(nodes) and not shared.intersection(edges), "KEY_CONFLICT")
    try:
        tuple(TopologicalSorter(edges).static_order())
    except CycleError as exc:
        raise Refusal("CYCLE") from exc
    covered = set()
    pending = list(roots)
    count = 0
    while pending:
        key = pending.pop()
        count += 1
        require(count <= MAX_LINKS, "LOCAL_LIMIT")
        if key not in covered and key not in shared:
            covered.add(key)
            pending.extend(edges.get(key, ()))
    return covered


def exclusive(taken: set[str], values: set[str]) -> None:
    require(not taken.intersection(values), "UNIT_UNVERIFIED")
    taken.update(values)


def members(origin: Fields, units: Fields) -> set[str]:
    namespace = origin["namespace"]
    rows = origin["members"]
    pairs = units["members"]
    require(len(rows) == 2 * len(pairs), "UNIT_UNVERIFIED")
    taken = {physical_id(namespace, "acquisition", origin["acquisition"])}
    for i, m in enumerate(pairs):
        left, right = rows[2 * i : 2 * i + 2]
        require(
            left["donor"] == right["donor"]
            and (left["observation"], right["observation"]) == (m["first"], m["second"]),
            "UNIT_UNVERIFIED",
        )
        current = {physical_id(namespace, "donor", left["donor"])}
        for row in (left, right):
            require(row["unit"] == m["unit"] and row["block"] == m["block"], "UNIT_UNVERIFIED")
            for k in ("specimen", "sample", "library", "aliquot"):
                if row[k] is not None:
                    current.add(physical_id(namespace, k, row[k]))
        exclusive(taken, current)
    return taken


def bind(g: Graph, rec: str, rows: list[Fields]) -> None:
    """A retained, nonce-bearing origin map is withheld from the observation reader."""
    r = g.body(rec)
    floor = g.floors.get(r["attempt"])
    require(floor and floor["lineage"], "PROVENANCE_MISSING")
    if g.view:
        return
    assert floor
    key = floor["lineage"]
    lineage = g.file(descriptor("Lineage", g.fetch(key)), "Lineage")
    policy = g.value(g.body(g.body(r["plan"])["scope"])["review_policy"])
    require(
        lineage["reservation"] == rec
        and lineage["partition"] == g.policy["attempts"][r["attempt"] - 1]["partition"]
        and len(lineage["rows"]) == len(rows),
        "PROVENANCE_MISSING",
    )
    for original, row in zip(lineage["rows"], rows, strict=True):
        units = g.value(row["units"])
        require(
            original["opportunity"] == row["id"]
            and original["plan"] == r["plan"]
            and original["namespace"] == policy["namespace"]
            and original["latent"] == units["latent"]
            and original["innovation"] in units["latent"],
            "UNIT_UNVERIFIED",
        )
        require(row["id"] not in g.origins, "DUPLICATE_ID")
        g.origins[row["id"]] = original


def influence(g: Graph) -> None:
    if g.view:
        return
    links: list[Fields] = []
    partition_ids = {a["partition"] for a in g.policy["attempts"]}
    shared: set[str] | None = None
    discovery: set[str] = set()
    namespaces = set()
    for identity, role in g.roles.items():
        if role == "%Lineage":
            links.extend(g.files[identity]["links"])
        if role == "%Review":
            fixed = set(g.files[identity]["shared"])
            namespaces.add(g.files[identity]["namespace"])
            require(shared is None or fixed == shared, "EXPOSURE_UNSAFE")
            shared = fixed
        if role == "%Discovery":
            d = g.files[identity]
            require(
                d["partition"] not in partition_ids and d["used_for"] != "labels", "EXPOSURE_UNSAFE"
            )
            discovery.update([d["partition"], *d["lineage"]])
    require(len(namespaces) <= 1, "UNIT_UNVERIFIED")
    common = shared or set()
    require(not common.intersection(discovery | g.seen), "EXPOSURE_UNSAFE")
    reached = dependencies(links, discovery, common)
    used: set[str] = set()
    for row in g.origins.values():
        units = g.identities[row["opportunity"]]
        roots = members(row, units)
        roots.update([*units["latent"], row["innovation"], row["acquisition"], row["opportunity"]])
        roots.update(m["unit"] for m in units["members"])
        roots.update(v for m in units["members"] for v in (m["block"], *m["aliases"]))
        roots.update(s["key"] for s in units["streams"])
        roots.add(row["nuisance"])
        roots.update(g.sources.get(row["opportunity"], ()))
        require(not roots.intersection(common), "EXPOSURE_UNSAFE")
        ancestors = dependencies(links, roots | set(row["influences"]), common)
        require(not ancestors.intersection(reached), "EXPOSURE_UNSAFE")
        exclusive(used, ancestors)
    require(
        not any(x["operation"] in ("learning", "annotation") and x["id"] in used for x in links),
        "EXPOSURE_UNSAFE",
    )


def admission_origin(g: Graph, row: Fields, data: Fields, node: Fields) -> None:
    if g.view:
        return
    origin = g.origins[row["id"]]
    by_key = {x["key"]: x for x in node["metadata"]}
    for member in origin["members"]:
        require(
            all(
                by_key[member["observation"]][k] == member[k]
                for k in ("specimen", "sample", "library", "aliquot")
            ),
            "UNIT_UNVERIFIED",
        )
    g.sources.setdefault(row["id"], set()).update(
        (data["source"], data["manifest"]["content"], data["proof"]["content"])
    )
