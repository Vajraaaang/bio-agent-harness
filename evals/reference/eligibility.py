"""Independent eligibility controls for one public synthetic paired fixture.

The evaluator supplies an immutable domain census and an independently retained
pin. The tested system supplies only a bound arithmetic submission. These are
fixture checks, never a production witness, freshness grant or qualification.
"""

from dataclasses import asdict, dataclass
from graphlib import CycleError, TopologicalSorter

from evals.reference.comparison import identical, require_tuples, valid_identity
from evals.reference.design import Matrix
from evals.reference.family import Family
from evals.reference.protocol import Unit, fingerprint
from evals.reference.randomization import Challenge, Law, Pair, Submission, grade_paired


@dataclass(frozen=True)
class Source:
    intake: str
    source: str
    prior_use: str
    units: tuple[Unit, ...]
    roster: tuple[Pair, ...]
    material: Matrix[str]


@dataclass(frozen=True)
class Estimand:
    features: tuple[str, ...]
    population: str
    unit: str
    time: str
    exposure: str
    contrast: str
    scale: str
    null: str


@dataclass(frozen=True)
class Node:
    key: str
    side: str
    role: str
    parents: tuple[str, ...]


@dataclass(frozen=True)
class Disclosure:
    sequence: int
    node: str
    channel: str
    status: str
    audience: str


@dataclass(frozen=True)
class Evidence:
    domain: str
    discovery: Source
    protected: Source
    target: Estimand
    realized: Estimand
    nodes: tuple[Node, ...]
    history: tuple[Disclosure, ...]


@dataclass(frozen=True)
class Witness:
    identity: str
    events: int


@dataclass(frozen=True)
class BoundSubmission:
    identity: str
    result: Submission


def pin(case: Challenge, evidence: Evidence) -> Witness:
    """Fixture construction only. Pin the entire prefix before accepting a report."""
    require_tuples(evidence.nodes, evidence.history)
    if type(case.assignment) is not bytes:
        raise ValueError("INVALID_SCHEMA")
    content = asdict(case)
    content["assignment"] = case.assignment.hex()
    return Witness(fingerprint("eligibility/1", (content, asdict(evidence))), len(evidence.history))


def _require(condition: bool) -> None:
    if not condition:
        raise ValueError("EXPOSURE_UNSAFE")


def _unique(keys: tuple[str, ...]) -> None:
    _require(all(valid_identity(k) for k in keys))
    _require(len(keys) == len(set(keys)))


def _membership(evidence: Evidence, case: Challenge) -> None:
    d, p = evidence.discovery, evidence.protected
    _require(type(d) is Source and type(p) is Source)
    _require(
        identical(
            ("synthetic", "synthetic", "exposed", "known"),
            (d.source, p.source, d.prior_use, p.prior_use),
        )
    )
    _unique((d.intake, p.intake))
    units: tuple[Unit, ...] = ()
    observations: tuple[str, ...] = ()
    for source in (d, p):
        _require(type(source.material) is Matrix)
        require_tuples(source.units, source.roster, source.material.keys)
        _require(all(type(u) is Unit for u in source.units))
        _require(all(type(r) is Pair for r in source.roster))
        _require(len(source.units) == len(source.roster) > 0)
        _unique(tuple(u.key for u in source.units))
        _require(
            identical(tuple(u.key for u in source.units), tuple(r.unit for r in source.roster))
        )
        keys = tuple(k for r in source.roster for k in (r.first, r.second))
        _unique(keys)
        _require(identical(keys, source.material.keys))
        for u in source.units:
            require_tuples(u.aliases)
            _require(bool(u.aliases))
        units += source.units
        observations += keys
    _unique(tuple(name for u in units for name in (u.key, *u.aliases)))
    _unique(tuple(u.block for u in units))
    _unique(observations)
    _require(identical(case.law.pairs, p.roster) and identical(case.x, p.material))
    _require(identical(DISCOVERY, d) and identical(PROTECTED, p))


# Required roles, with an exact ordered argument list per operation. Training
# intermediates can be chained. Shared constants have no data-dependent ancestors.
_ROLES = {
    "raw": (),
    "assignment": (),
    "parameter": ("rule",),
    "annotation": ("rule",),
    "selection": ("rule",),
    "application": ("raw", "parameter", "annotation"),
    "endpoint": ("application", "selection", "assignment"),
}
_METADATA = {"parameter", "annotation", "selection"}


def _graph(nodes: tuple[Node, ...]) -> dict[str, Node]:
    require_tuples(nodes)
    _require(0 < len(nodes) <= 64)
    _require(all(type(n) is Node for n in nodes))
    _unique(tuple(n.key for n in nodes))
    graph = {n.key: n for n in nodes}
    required = {"fixed": ("neutral", "rule")}
    required.update({f"{side}.{role}": (side, role) for side in ("d", "p") for role in _ROLES})
    _require(required.keys() <= graph.keys())
    for n in nodes:
        _require(valid_identity(n.role) and valid_identity(n.side))
        require_tuples(n.parents)
        _unique(n.parents)
        _require(set(n.parents) <= graph.keys())
        if n.key in required:
            _require((n.side, n.role) == required[n.key])
        else:
            _require(n.role == "training" and n.side in ("d", "p"))
        roles = tuple(graph[parent].role for parent in n.parents)
        if n.role == "training":
            _require(bool(roles) and "rule" not in roles)
        elif n.role in _METADATA:
            _require(roles in (("rule",), ("training",)))
        else:
            _require(roles == _ROLES.get(n.role, ()))
    return graph


def _ancestors(graph: dict[str, Node]) -> dict[str, set[str]]:
    """Compute the closure even for unused intermediates and abandoned paths."""
    try:
        order = tuple(TopologicalSorter({k: n.parents for k, n in graph.items()}).static_order())
    except CycleError as exc:
        raise ValueError("EXPOSURE_UNSAFE") from exc
    closure: dict[str, set[str]] = {}
    for key in order:
        node = graph[key]
        sources = {key}
        for parent in node.parents:
            sources.update(closure[parent])
        closure[key] = sources
        sides = {graph[k].side for k in sources} - {"neutral"}
        _require(len(sides) <= 1)
        if node.role == "training":
            # Prior protected training is an access even when its artifact was abandoned.
            _require(node.side == "d" and "d.raw" in sources)
        if node.side == "p" and node.role in _METADATA:
            # The raw paired statistic permits only outcome-independent rules.
            _require(not any(graph[k].role in ("raw", "assignment", "training") for k in sources))
    return closure


_CHANNELS = frozenset(
    (
        "effect p_value count abundance proportion coordinate figure embedding learned_population "
        "feature_selection trajectory qc filtering normalization failure diagnostic assignment "
        "timing progress size identifier hash log summary preview export api_response"
    ).split()
)


INITIAL_SUMMARY = Disclosure(1, "d.endpoint", "summary", "completed", "analyst")


def _history(
    events: tuple[Disclosure, ...], graph: dict[str, Node], closure: dict[str, set[str]]
) -> None:
    # This domain includes an exposed discovery cohort. An empty history is contradictory.
    _require(bool(events) and identical(INITIAL_SUMMARY, events[0]))
    for i, event in enumerate(events, 1):
        _require(type(event) is Disclosure)
        _require(type(event.sequence) is int and event.sequence == i)
        _require(
            all(
                valid_identity(v) for v in (event.node, event.channel, event.status, event.audience)
            )
        )
        _require(event.node in graph and event.channel in _CHANNELS)
        _require(event.status in ("potential", "partial", "uncertain", "completed"))
        affected = closure[event.node]
        _require(all(graph[key].side != "p" for key in affected))


def check_eligibility(witness: Witness | None, case: Challenge, evidence: Evidence) -> str:
    """Return the matching fixture identity or refuse, independently of arithmetic."""
    _require(type(witness) is Witness and type(evidence) is Evidence)
    _require(identical(evidence.domain, EVIDENCE.domain))
    _require(identical(CASE, case))
    _require(identical(evidence.target, TARGET) and identical(evidence.realized, TARGET))
    _membership(evidence, case)
    graph = _graph(evidence.nodes)
    closure = _ancestors(graph)
    require_tuples(evidence.history)
    _history(evidence.history, graph, closure)
    expected = pin(case, evidence)
    _require(identical(witness, expected))
    return expected.identity


def grade_with_history(
    witness: Witness, case: Challenge, evidence: Evidence, reported: BoundSubmission
) -> None:
    """Combined check. Never infer history or truth from the reported execution."""
    identity = check_eligibility(witness, case, evidence)
    if type(reported) is not BoundSubmission or not identical(identity, reported.identity):
        raise ValueError("INPUT_MISMATCH")
    grade_paired(case, reported.result)


def _source(side: str, n: int, prior_use: str) -> Source:
    units = tuple(Unit(f"{side}{i}", f"{side}-block-{i}", (f"{side}-alias-{i}",)) for i in range(n))
    roster = tuple(Pair(unit.key, f"{unit.key}-a", f"{unit.key}-b") for unit in units)
    keys = tuple(k for r in roster for k in (r.first, r.second))
    counts = ((2,), (1,)) if side == "p" else ((3,), (4,))
    return Source(
        f"intake-{side}", "synthetic", prior_use, units, roster, Matrix(keys, ("gene",), counts * n)
    )


def _nodes(side: str) -> tuple[Node, ...]:
    return (
        Node(f"{side}.raw", side, "raw", ()),
        Node(f"{side}.assignment", side, "assignment", ()),
        Node(f"{side}.parameter", side, "parameter", ("fixed",)),
        Node(f"{side}.annotation", side, "annotation", ("fixed",)),
        Node(f"{side}.selection", side, "selection", ("fixed",)),
        Node(
            f"{side}.application",
            side,
            "application",
            (f"{side}.raw", f"{side}.parameter", f"{side}.annotation"),
        ),
        Node(
            f"{side}.endpoint",
            side,
            "endpoint",
            (f"{side}.application", f"{side}.selection", f"{side}.assignment"),
        ),
    )


DISCOVERY = _source("d", 2, "exposed")
PROTECTED = _source("p", 8, "known")
TARGET = Estimand(
    ("gene",),
    "all",
    "animal",
    "baseline",
    "paired intervention",
    "active-control",
    "integer endpoint",
    "fisher_sharp_null",
)
CASE = Challenge(
    Law(PROTECTED.roster), PROTECTED.material, b"\0", Family(TARGET.features), 50_000_000
)
EVIDENCE = Evidence(
    "paired-control/1",
    DISCOVERY,
    PROTECTED,
    TARGET,
    TARGET,
    (Node("fixed", "neutral", "rule", ()), *_nodes("d"), *_nodes("p")),
    (Disclosure(1, "d.endpoint", "summary", "completed", "analyst"),),
)
# Explicit fixture pin. Do not silently regenerate when the census or case changes.
WITNESS = Witness("573886ea5b8835feb545d14fad23ab39a02976a604b7e52b0be20233f9b9585c", 1)
