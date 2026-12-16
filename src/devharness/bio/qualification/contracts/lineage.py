"""Finite model of independent source custody and discovery dependencies."""

from collections import defaultdict
from graphlib import CycleError, TopologicalSorter

from devharness.custody.v3.codec import Fields, Refusal, canonical, require

from .graph import Graph
from .wire import MAX_LINKS, descriptor, sha


def physical_id(namespace: str, kind: str, key: str) -> str:
    return sha(b"devharness.qualification.origin/2\0" + canonical([namespace, kind, key]))


class Dependencies:
    def __init__(self, nodes: list[Fields], shared: set[str]):
        self.edges: dict[str, list[str]] = {}
        self.learned: set[str] = set()
        for n in nodes:
            require(n["id"] not in shared, "EXPOSURE_UNSAFE")
            require(self.edges.setdefault(n["id"], n["parents"]) == n["parents"], "KEY_CONFLICT")
            if n["operation"] in ("learning", "annotation"):
                self.learned.add(n["id"])
        try:
            tuple(TopologicalSorter(self.edges).static_order())
        except CycleError as exc:
            raise Refusal("CYCLE") from exc
        self.shared = shared
        self.visits = 0

    def closure(self, roots: set[str]) -> set[str]:
        covered: set[str] = set()
        pending = list(roots)
        while pending:
            key = pending.pop()
            self.visits += 1
            require(self.visits <= MAX_LINKS * 4, "LOCAL_LIMIT")
            if key not in covered and key not in self.shared:
                covered.add(key)
                pending.extend(self.edges.get(key, ()))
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
            left["sample"] != right["sample"]
            and left["library"] != right["library"]
            and left["donor"] == right["donor"]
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


def material(g: Graph, value: object, keys: set[str], seen: set[str]) -> None:
    """Visit original bytes, typed descriptors, keyed row values and nested native records."""
    if isinstance(value, str):
        if len(value) == 64:
            keys.add(value)
        if value.startswith('{"clinical_release_allowed":false,') and '"schema_version":' in value:
            # Only records actually decoded by capture replay are indexed via the archive.
            keys.add(sha(value.encode()))
    elif isinstance(value, (list, tuple)):
        if value:
            if len(value) <= 4096:
                keys.add(sha(canonical(list(value))))
            for item in value:
                material(g, item, keys, seen)
    elif isinstance(value, dict):
        keys.add(sha(canonical(value)))
        if value.keys() == {"schema", "media", "bytes", "content"}:
            k = value["content"]
            keys.add(k)
            if k not in seen:
                seen.add(k)
                keys.update(g.archived.get(k, ()))
                material(g, g.value(value), keys, seen)
        else:
            for name, x in value.items():
                if name != "influences":
                    material(g, x, keys, seen)


def indexed_material(g: Graph) -> dict[str, set[str]]:
    """Scope data by logical opportunity. A digest is not a declaration of dependency."""
    out: dict[str, set[str]] = defaultdict(set)
    for key, origin in g.origins.items():
        material(g, origin, out[key], set())
    for rec in g.records.values():
        if rec.name not in ("Execution", "Start"):
            continue
        v = rec.payload
        start = g.body(v["start"]) if rec.name == "Execution" else v
        group = out[start["opportunity"]]
        group.add(rec.digest)
        material(g, v, group, set())
    for ref, role in g.roles.items():
        if role not in (
            "%Opportunities",
            "%Membership",
            "%Relatedness",
            "%PriorUse",
            "%Items",
            "%Checks",
        ):
            continue
        for row in g.files[ref]:
            group = out[row["id"] if role == "%Opportunities" else row["opportunity"]]
            group.add(ref[0])
            material(g, row, group, set())
    return out


def exclusive_keys(g: Graph, row: Fields) -> set[str]:
    units = g.identities[row["opportunity"]]
    roots = members(row, units)
    roots.update(
        [
            *units["latent"],
            row["innovation"],
            row["acquisition"],
            row["opportunity"],
            row["nuisance"],
            row["schedule"],
        ]
    )
    roots.update(v for m in units["members"] for v in (m["unit"], m["block"], *m["aliases"]))
    roots.update(s["key"] for s in units["streams"])
    roots.update(g.sources.get(row["opportunity"], ()))
    # Both representations used in the public history and lineage schemas.
    for value in tuple(roots):
        if len(value) == 36:
            roots.update((sha(canonical(value)), sha(value.encode())))
    return roots


def evaluate(g: Graph, links: list[Fields], common: set[str], discovery: set[str]) -> None:
    dag = Dependencies(links, common)
    pilot = dag.closure(discovery)
    require(not pilot.intersection(g.seen), "EXPOSURE_UNSAFE")
    exclusive_ids: set[str] = set()
    references: dict[str, set[str]] = defaultdict(set)
    inputs = indexed_material(g)
    for key, row in g.origins.items():
        roots = exclusive_keys(g, row)
        require(not roots.intersection(common), "EXPOSURE_UNSAFE")
        exclusive(exclusive_ids, roots)
        inputs[key].update(roots)
        for material_key in inputs[key]:
            references[material_key].add(key)

    # A common count digest alone carries no identity implication. Only declared
    # dependencies, including annotations of actual aggregate inputs, induce edges.
    global_keys = {
        k for (k, _), role in g.roles.items() if role not in ("%Lineage", "%Discovery", "%Review")
    }
    global_keys.update(references)
    global_keys.update(g.used)
    global_keys.update(sha(canonical(k)) for k in g.seen)
    require(not global_keys.intersection(pilot), "EXPOSURE_UNSAFE")
    used = dag.closure(set(dag.edges).intersection(global_keys))
    require(not used.intersection(dag.learned | pilot), "EXPOSURE_UNSAFE")
    assigned: set[str] = set()
    for key, row in g.origins.items():
        influence = set(row["influences"])
        for k in inputs[key].intersection(dag.edges):
            influence.update(dag.edges[k])
        ancestors = dag.closure(influence)
        require(not ancestors.intersection(pilot | dag.learned), "EXPOSURE_UNSAFE")
        for a in ancestors:
            require(a not in references or references[a] == {key}, "UNIT_UNVERIFIED")
        exclusive(assigned, ancestors)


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
    require(not common.intersection(g.seen), "EXPOSURE_UNSAFE")
    if links or discovery or any(r["influences"] for r in g.origins.values()):
        evaluate(g, links, common, discovery)
    else:
        taken: set[str] = set()
        for row in g.origins.values():
            roots = exclusive_keys(g, row)
            require(not roots.intersection(common), "EXPOSURE_UNSAFE")
            exclusive(taken, roots)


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
