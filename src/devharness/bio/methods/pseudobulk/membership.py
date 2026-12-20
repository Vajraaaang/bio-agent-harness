"""Rebuild aggregates from raw membership without materializing the cell matrix."""

from collections.abc import Callable, Iterator
from dataclasses import dataclass
from typing import Literal

import numpy as np

from devharness.bio.estimands.design.binding import DesignInputs
from devharness.bio.estimands.design.inputs import membership
from devharness.bio.measurement_v3.blocks import LIMIT, Block
from devharness.bio.measurement_v3.model import Frozen, Keys, Node, Plan, align
from devharness.bio.measurement_v3.verify import same_unit
from devharness.custody.v3.codec import SAFE, require

type Read = Callable[[Node], Iterator[Block]]
type Row = tuple[int, ...]


class Recovery(Frozen):
    """Separate, externally pinned cohort inventory. All counts refer to cells."""

    unit: str
    arm: str
    time: str | None
    population: str
    collected: int
    after_qc: int
    selected: int


class EmptyGroups(Frozen):
    """Administrative reasons for missing aggregates, never biological absence."""

    group: str
    not_collected: int
    zero_recovery: int
    no_selected_members: int

    @property
    def total(self) -> int:
        return self.not_collected + self.zero_recovery + self.no_selected_members


class RecoverySummary(Frozen):
    scope: Literal["inventory_only"] = "inventory_only"
    roster: str
    groups: tuple[EmptyGroups, EmptyGroups]


class Roster(Frozen):
    version: Literal["expression.recovery/1"] = "expression.recovery/1"
    groups: tuple[Recovery, ...]

    def empty_groups(self, arm: str) -> EmptyGroups:
        """Partition the validated zero-selection groups by the first empty stage."""
        empty = [g for g in self.groups if g.arm == arm and g.selected == 0]
        return EmptyGroups(
            group=arm,
            not_collected=sum(g.collected == 0 for g in empty),
            zero_recovery=sum(g.collected > 0 and g.after_qc == 0 for g in empty),
            no_selected_members=sum(g.after_qc > 0 for g in empty),
        )


@dataclass(frozen=True, slots=True)
class Projection:
    values: tuple[Row, ...]
    roster: Roster | None


def check_roster(
    roster: Roster,
    plan: Plan,
    data: DesignInputs,
    arms: tuple[str, str],
    time: str | None,
    population: str,
    pooled: bool,
) -> None:
    """Match all observed groups, and retain absent partners only under T07 blind exclusion."""
    rows = plan.nodes[-1].metadata
    keyed = {(r.unit, r.arm): r.key for r in rows}
    excluded = {r.unit for r in rows if r.key in data.excluded}
    require(len(keyed) == len(rows), "UNIT_UNVERIFIED")
    expected = membership(plan)
    seen = set()
    for item in Roster.read(roster.encode()).groups:
        key = (item.unit, item.arm)
        require(
            key not in seen
            and item.arm in arms
            and item.time == time
            and item.population == population
            and 0 <= item.selected <= item.after_qc <= item.collected
            and (not pooled or item.selected == item.after_qc),
            "DESIGN_MISMATCH",
        )
        seen.add(key)
        if key in keyed:
            require(len(expected[keyed[key]]) == item.selected, "COUNT_ANCESTRY")
        else:
            require(item.selected == 0 and item.unit in excluded, "PAIR_INCOMPLETE")
    missing = {(u, a) for u in excluded for a in arms}
    require(seen == set(keyed) | missing, "DESIGN_MISMATCH")


def _rows(node: Node, features: Keys, read: Read) -> Iterator[tuple[str, Row]]:
    alignment = align(node)
    require(alignment.features == features, "KEY_MISMATCH")
    n = 0
    for block in read(node):
        require(
            block.start == n
            and not block.transposed
            and not block.transformed
            and not block.aliased
            and block.values.dtype.kind in "iu"
            and np.all(block.values >= 0),
            "COUNT_ANCESTRY",
        )
        for i in range(block.stop - block.start):
            if block.indices is None:
                values = block.values[i]
            else:
                require(block.pointers is not None, "COUNT_ANCESTRY")
                assert block.pointers is not None
                lo, hi = block.pointers[i : i + 2]
                values = np.zeros(len(features), dtype=np.uint64)
                values[block.indices[lo:hi]] = block.values[lo:hi]
            require(
                len(values) == len(features) and n < len(node.matrix.observations), "KEY_MISMATCH"
            )
            yield (
                node.matrix.observations[n],
                tuple(int(values[j]) for j in alignment.expression_columns),
            )
            n += 1
    require(n == len(node.matrix.observations), "INPUT_MISMATCH")


def _totals(
    plan: Plan, features: Keys, groups: dict[str, Keys], read: Read
) -> dict[str, list[int]]:
    target = {r.key: r for r in plan.nodes[-1].metadata}
    owners = {member: output for output, keys in groups.items() for member in keys}
    totals = {key: [0] * len(features) for key in target}
    for node in plan.nodes:
        if node.operation != "root":
            continue
        meta = {r.key: r for r in node.metadata}
        for key, values in _rows(node, features, read):
            out = owners[key]
            require(same_unit(target[out], meta[key]), "UNIT_UNVERIFIED")
            for j, value in enumerate(values):
                totals[out][j] += value
                require(totals[out][j] < 2**64, "COUNT_OVERFLOW")
    return totals


def reconcile(plan: Plan, data: DesignInputs, read: Read, roster: Roster | None) -> Projection:
    """Require T06 verified blocks. Independently compare each output, even excluded rows."""
    target = plan.nodes[-1]
    require(
        plan.digest() == data.measurement
        and target.matrix.content == data.response
        and target.matrix.layer == data.layer,
        "INPUT_MISMATCH",
    )
    require(len(data.features) * len(target.metadata) <= LIMIT, "RESOURCE_LIMIT")
    groups = membership(plan)
    require(
        tuple(groups[k] for k in data.observations) == data.membership
        and set(data.observations).isdisjoint(data.excluded)
        and set(data.observations) | set(data.excluded) == set(groups),
        "DESIGN_MISMATCH",
    )
    totals = _totals(plan, data.features, groups, read)
    if target.operation != "root":
        for key, row in _rows(target, data.features, read):
            require(tuple(totals[key]) == row, "COUNT_ANCESTRY")
    matrix = tuple(tuple(totals[k]) for k in data.observations)
    require(all(x <= SAFE for row in matrix for x in row), "COUNT_OVERFLOW")
    return Projection(matrix, roster)
