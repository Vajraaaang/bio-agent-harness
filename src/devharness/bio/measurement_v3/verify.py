"""Pure fixture checks. No scientific verdict or independent sample size is inferred."""

from collections.abc import Iterator
from typing import BinaryIO, Protocol

import numpy as np
from pydantic import Field

from devharness.custody.v3.authority.identity import Cohort
from devharness.custody.v3.codec import require

from .blocks import LIMIT, Block, blocks
from .logical import numeric
from .model import Frozen, Matrix, Node, Observation, Plan, unique

INTEGER_TYPES = {f"{kind}{bits}" for kind in ("int", "uint") for bits in (8, 16, 32, 64)}


class Audit(Frozen):
    inspected: int
    integer: bool
    nonnegative: bool
    finite: bool
    overflow: bool
    exact_storage: bool
    positive: bool
    transposed: bool
    transformed: bool
    # Keep canonical historical proofs byte-identical when the finding is absent.
    aliased: bool = Field(default=False, exclude_if=lambda value: not value)

    logical_dtype: str | None = Field(default=None, exclude_if=lambda value: value is None)

    def count_storage(self) -> bool:
        """Necessary storage evidence only. Legacy audits lack a verified logical dtype."""
        return (
            self.compatible()
            and self.exact_storage
            and self.logical_dtype in INTEGER_TYPES
            and not self.transformed
            and not self.aliased
        )

    def compatible(self) -> bool:
        return self.integer and self.nonnegative and self.finite and not self.overflow


def scan(file: BinaryIO, spec: Matrix, *, lengths: bool = False) -> Audit:
    integer = nonnegative = finite = exact = positive = True
    overflow = col = transformed = aliased = False
    offset = 0
    logical_dtype = None
    for block in blocks(file, spec, lengths=lengths):
        require(block.start == offset)
        offset = block.stop
        col = block.transposed
        transformed |= block.transformed
        aliased |= block.aliased
        values = block.values
        numeric(values.dtype)
        require(logical_dtype is None or logical_dtype == values.dtype.name)
        logical_dtype = values.dtype.name
        finite &= bool(np.isfinite(values).all())
        nonnegative &= bool((values >= 0).all())
        positive &= bool((values > 0).all()) and (
            block.indices is None
            or len(values)
            == (block.stop - block.start) * len(spec.observations if col else spec.features)
        )
        if values.dtype.kind == "f":
            exact = False
            integer &= bool((values == np.trunc(values)).all())
            overflow |= bool((values.astype(np.float64) >= 2**64).any())
    require(offset == len(spec.features if col else spec.observations))
    return Audit(
        inspected=len(spec.features) * len(spec.observations),
        integer=integer,
        nonnegative=nonnegative,
        finite=finite,
        overflow=overflow,
        exact_storage=exact,
        logical_dtype=logical_dtype,
        positive=positive,
        transposed=col,
        transformed=transformed,
        aliased=aliased,
    )


def bind(mapping: dict[str, object], key: str, value: object) -> None:
    require(key.strip() and mapping.setdefault(key, value) == value, "UNIT_UNVERIFIED")


def identity(plan: Plan, cohort: Cohort) -> None:
    units: dict[str, object] = {}
    specimens: dict[str, object] = {}
    aliquots: dict[str, object] = {}
    libraries: dict[str, object] = {}
    sources: set[str] = set()
    root_members: set[tuple[str, str | None]] = set()
    library_modes: dict[str, object] = {}
    for node in plan.nodes:
        if node.operation == "root":
            sources.add(node.matrix.content)
        barcodes: set[tuple[str, str | None]] = set()
        for row in node.metadata:
            require(
                row.unit and row.block and not row.pool and row.arm.strip() and row.sample.strip(),
                "UNIT_UNVERIFIED",
            )
            assert row.unit is not None
            bind(units, row.unit, row.block)
            bind(specimens, row.specimen, row.unit)
            if row.aliquot is not None:
                bind(aliquots, row.aliquot, row.specimen)
            bind(
                libraries,
                row.library,
                (row.sample, row.aliquot, row.specimen, row.time, row.arm, row.batch),
            )
            if row.barcode is not None:
                require(
                    row.barcode.strip()
                    and ":" not in row.library
                    and row.key == row.library + ":" + row.barcode,
                    "KEY_MISMATCH",
                )
            key = row.library, row.barcode
            require(key not in barcodes, "KEY_MISMATCH")
            barcodes.add(key)
            bind(library_modes, row.library, row.barcode is not None)
            if node.operation == "root":
                require(key not in root_members, "COUNT_ANCESTRY")
                root_members.add(key)
    require(
        set(units) == set(cohort.units)
        and set(units.values()) == set(cohort.relationships)
        and sources == set(cohort.provenance)
        and plan.partition == cohort.partition_id,
        "UNIT_UNVERIFIED",
    )


def topology(plan: Plan) -> None:
    names = tuple(n.name for n in plan.nodes)
    unique(names)
    require(len(names) <= 64, "RESOURCE_LIMIT")
    seen: set[str] = set()
    used: set[str] = set()
    for node in plan.nodes:
        require(all(x.strip() for x in (node.assay, node.unit, node.namespace, node.build)))
        if node.operation == "root":
            require(not node.parents and not node.groups, "COUNT_ANCESTRY")
        else:
            unique(node.parents)
            require(
                set(node.parents) <= seen and node.source is node.attestation is None,
                "COUNT_ANCESTRY",
            )
            used.update(node.parents)
        seen.add(node.name)
    require(seen - used == {names[-1]}, "COUNT_ANCESTRY")


type Leaf = tuple[str, str, int]
type Trace = dict[tuple[str, str], set[Leaf]]


class Reader(Protocol):
    def __call__(self, node: Node, index: int) -> Block: ...


def row_values(node: Node, index: int, read: Reader) -> Iterator[tuple[str, int]]:
    block = read(node, index)
    block.require_counts()
    require(not block.transposed, "UNKNOWN_VERSION")
    keys = node.matrix.features
    if block.indices is None:
        for key, num in zip(keys, block.values[0], strict=True):
            if num:
                yield key, int(num)
    else:
        for i, num in zip(block.indices, block.values, strict=True):
            if num:
                yield keys[int(i)], int(num)


def same_unit(a: Observation, b: Observation) -> bool:
    """An aggregate may omit finer identities, never invent or reassign them."""
    if a.aliquot is not None and a.aliquot != b.aliquot:
        return False
    if a.barcode is not None and (a.library, a.barcode) != (b.library, b.barcode):
        return False
    return (a.unit, a.block, a.arm, a.time, a.specimen, a.batch) == (
        b.unit,
        b.block,
        b.arm,
        b.time,
        b.specimen,
        b.batch,
    )


def compatible(parent: Node, node: Node) -> None:
    require(
        (parent.assay, parent.unit, parent.namespace, parent.build)
        == (node.assay, node.unit, node.namespace, node.build),
        "COUNT_ANCESTRY",
    )
    if node.operation == "subset":
        require(set(node.features) <= set(parent.features), "KEY_MISMATCH")
    else:
        require(set(node.features) == set(parent.features), "KEY_MISMATCH")


def reconstruct(plan: Plan, read: Reader) -> None:
    """Check each observation once per edge, accumulating at most one sparse row."""
    nodes = {n.name: n for n in plan.nodes}
    rows = {(n.name, r.key): r for n in plan.nodes for r in n.metadata}
    positions = {(n.name, k): i for n in plan.nodes for i, k in enumerate(n.matrix.observations)}
    trace: Trace = {}
    for node in plan.nodes:
        if node.operation == "root":
            for i, k in enumerate(node.matrix.observations):
                trace[node.name, k] = {(node.matrix.content, node.matrix.layer, i)}
            continue
        for parent in node.parents:
            compatible(nodes[parent], node)
        verify_groups(node, rows, positions, nodes, trace, read)


def verify_groups(
    node: Node,
    rows: dict[tuple[str, str], Observation],
    positions: dict[tuple[str, str], int],
    nodes: dict[str, Node],
    trace: Trace,
    read: Reader,
) -> None:
    require(tuple(g.output for g in node.groups) == node.matrix.observations, "KEY_MISMATCH")
    expected = {(p, k) for p in node.parents for k in nodes[p].matrix.observations}
    if node.operation in ("copy", "subset"):
        require(len(node.parents) == 1, "COUNT_ANCESTRY")
    if node.operation == "merge":
        require(len(node.parents) > 1, "COUNT_ANCESTRY")
    used: set[Leaf] = set()
    features = set(node.features)
    for index, group in enumerate(node.groups):
        require(
            group.members and (node.operation == "sum" or len(group.members) == 1), "COUNT_ANCESTRY"
        )
        out = node.name, group.output
        leaves: set[Leaf] = set()
        values: dict[str, int] = {}
        for member in group.members:
            key = member.parent, member.observation
            require(key in expected and used.isdisjoint(trace[key]), "COUNT_ANCESTRY")
            expected.remove(key)
            used.update(trace[key])
            leaves.update(trace[key])
            require(same_unit(rows[out], rows[key]), "UNIT_UNVERIFIED")
            if node.operation != "sum":
                require(rows[out] == rows[key], "UNIT_UNVERIFIED")
            for feature, value in row_values(nodes[member.parent], positions[key], read):
                if feature in features:
                    values[feature] = values.get(feature, 0) + value
                    require(values[feature] < 2**64, "COUNT_OVERFLOW")
                    require(len(values) <= LIMIT, "RESOURCE_LIMIT")
        require(values == dict(row_values(node, index, read)), "COUNT_ANCESTRY")
        trace[out] = leaves
    require(not expected or node.operation == "subset", "COUNT_ANCESTRY")
