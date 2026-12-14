"""Trusted, live fixture ports. No analytical input comes from a path or caller table."""

from dataclasses import dataclass
from hashlib import sha256
from struct import iter_unpack
from typing import Literal, Protocol

from devharness.bio.estimands.design.binding import DesignInputs
from devharness.bio.estimands.design.compiler import verify_consumption
from devharness.bio.estimands.design.inputs import Request, Snapshot, Source
from devharness.bio.estimands.evidence import distinct
from devharness.bio.measurement_v3.model import Frozen, Indices, Keys, Node, Plan, permutation
from devharness.bio.measurement_v3.verify import same_unit
from devharness.custody.v3.authority.identity import Registry
from devharness.custody.v3.codec import Codec, digest_key, require

type Algorithm = Literal["unintegrated", "batch_center", "pooled_centroid"]
ALGORITHMS: tuple[Algorithm, ...] = ("unintegrated", "batch_center", "pooled_centroid")
TOL = 1e-10


class Origin(Frozen):
    """The host resolves copies and all learned ancestors before exposing this graph."""

    artifact: str
    kind: Literal["observation", "reference", "learned", "copy", "unknown"]
    partitions: Keys
    parents: Keys = ()
    derivatives: Keys = ()
    prior: Keys = ()


class Truth(Frozen):
    key: str
    state: str
    exposure: int


class Panel(Frozen):
    request: str
    retained: str
    actual: str
    counts: str
    metadata: str
    features: str
    annotation: str
    test_truth: str
    fit_units: Keys
    labels: tuple[Truth, ...]


class Program(Frozen):
    reference: str
    members: Keys
    regulator: str
    targets: Keys
    motif_hits: Keys
    ligand: str
    receptor: str


class Study(Frozen):
    version: Literal["representations.fixture/1"]
    source: Literal["software_fixture"]
    panels: tuple[Panel, Panel]
    origins: tuple[Origin, ...]
    states: Keys
    program: Program
    normalization: Literal["fixed", "library"]
    fit: Literal["separate", "joint"]
    methods: tuple[str, str, str]
    compatibility: str
    budget: str
    split_seed: Literal[17]
    split_diagnostic: Literal[True]
    clinical_release_allowed: Literal[False]


class Host(Source, Protocol):
    def current(self) -> bytes:
        """Independently pinned Study and complete, current T02 scope or refusal."""
        ...

    def read(self, digest: str, size: int) -> bytes:
        """Read only the currently approved, immutable T06 fixture object."""
        ...


@dataclass(frozen=True, slots=True)
class Cell:
    key: str
    unit: str
    batch: str
    time: str | None
    state: str
    exposure: int
    counts: Indices


@dataclass(frozen=True, slots=True)
class Data:
    panel: Panel
    snapshot: Snapshot
    design: DesignInputs
    cells: tuple[Cell, ...]

    @property
    def partition(self) -> str:
        return self.snapshot.admission.cohort.partition_id


def _values(host: Host, node: Node, features: Keys) -> dict[str, Indices]:
    spec = node.matrix
    n, p = len(spec.observations), len(features)
    require(spec.format == "u64" and spec.size == 8 * (1 + n * p), "COUNT_ANCESTRY")
    columns = permutation(features, spec.features)
    raw = host.read(spec.content, spec.size)
    require(
        type(raw) is bytes
        and len(raw) == spec.size
        and sha256(raw).hexdigest() == spec.content
        and int.from_bytes(raw[:8], "little") == n,
        "INPUT_MISMATCH",
    )
    rows = iter_unpack(f"<{p}Q", raw[8:])
    return {
        key: tuple(row[j] for j in columns)
        for key, row in zip(spec.observations, rows, strict=True)
    }


def _cells(host: Host, panel: Panel, design: DesignInputs, plan: Plan) -> tuple[Cell, ...]:
    root, target = plan.nodes
    require(
        root.operation == "root"
        and target.operation == "sum"
        and target.parents == (root.name,)
        and (root.assay, root.unit, root.namespace, root.build, root.matrix.layer)
        == (target.assay, target.unit, target.namespace, target.build, design.layer),
        "COUNT_ANCESTRY",
    )
    keys = root.matrix.observations
    permutation(keys, tuple(t.key for t in panel.labels))
    metadata = {r.key: r for r in root.metadata}
    parents = {r.key: r for r in target.metadata}
    labels = {t.key: t for t in panel.labels}
    values = _values(host, root, design.features)
    totals = _values(host, target, design.features)
    cells = []
    for group, members in zip(design.observations, design.membership, strict=True):
        for key in members:
            r, t, x = metadata[key], labels[key], values[key]
            require(same_unit(parents[group], r) and r.unit and r.batch, "UNIT_UNVERIFIED")
            assert r.unit is not None and r.batch is not None
            require(t.exposure > 0 and t.state.strip() == t.state and t.state, "DESIGN_MISMATCH")
            # Exact totals and binomial diagnostics stay inside the wire's safe integer range.
            require(max(x) <= 2**31 - 1, "COUNT_OVERFLOW")
            cells.append(Cell(key, r.unit, r.batch, r.time, t.state, t.exposure, x))
        actual = tuple(sum(values[k][j] for k in members) for j in range(len(design.features)))
        require(actual == totals[group], "COUNT_ANCESTRY")
    return tuple(sorted(cells, key=lambda r: r.key))


def _admitted(codec: Codec, host: Host, panel: Panel) -> Data:
    raw = panel.request.encode()
    request = Request.read(raw)
    require(
        request.mode == "exploratory"
        and request.question.selector is not None
        and request.formula.kind == "independent"
        and len(request.formula.batch_levels) == 2,
        "UNSUPPORTED_DESIGN",
    )
    design = verify_consumption(codec, host, raw, panel.retained, panel.actual.encode())
    snapshot = host.resolve(design.source)
    require(snapshot is not None and snapshot.digest() == design.source, "STALE_REVISION")
    assert snapshot is not None
    plan = Plan.read(snapshot.admission.manifest)
    require(
        len(plan.nodes) == 2
        and len(plan.nodes[0].metadata) <= 128
        and len(design.units) <= 16
        and len(design.features) <= 32,
        "RESOURCE_LIMIT",
    )
    distinct(panel.fit_units)
    require(set(panel.fit_units) < set(design.units) and not design.excluded, "DESIGN_MISMATCH")
    return Data(panel, snapshot, design, _cells(host, panel, design, plan))


def _program(study: Study, universe: Keys) -> None:
    program = study.program
    distinct(study.states)
    require(2 <= len(study.states) <= 3, "UNSUPPORTED_DESIGN")
    for terms in (program.members, program.targets, program.motif_hits):
        distinct(terms)
        require(set(terms) <= set(universe), "KEY_MISMATCH")
    require({program.ligand, program.receptor, program.regulator} <= set(universe), "KEY_MISMATCH")


def load(codec: Codec, host: Host, study: Study) -> tuple[Data, Data]:
    left, right = (_admitted(codec, host, panel) for panel in study.panels)
    Registry(codec, (left.snapshot.admission.cohort, right.snapshot.admission.cohort))
    a, b = left.design, right.design
    x, y = (Request.read(p.request.encode()) for p in study.panels)
    require(
        x.question == y.question
        and x.formula == y.formula
        and left.snapshot.controls.profile.scope == right.snapshot.controls.profile.scope
        and (a.method, a.environment, a.features, a.included, a.aim)
        == (b.method, b.environment, b.features, b.included, b.aim),
        "DESIGN_MISMATCH",
    )
    _program(study, a.included)
    distinct([c.key for d in (left, right) for c in d.cells])
    for data in (left, right):
        require(all(c.state in study.states for c in data.cells), "KEY_MISMATCH")
    return left, right


def current(host: Host, study: Study) -> None:
    require(host.current() == study.encode(), "STALE_REVISION")
    for panel in study.panels:
        key = digest_key(Request.read(panel.request.encode()).source)
        live = host.resolve(key)
        require(live is not None and live.digest() == key, "STALE_REVISION")
