"""Reconcile a donor table to the complete cell partition before testing any endpoint."""

from collections import Counter
from math import atan2, sqrt
from struct import pack

from devharness.bio.estimands.design.binding import DesignInputs
from devharness.bio.estimands.evidence import Builder, distinct
from devharness.bio.measurement_v3.model import permutation
from devharness.custody.v3.codec import canonical, digest_key, require

from .model import DonorRow, Missing, Protocol, Table

type Gaps = dict[tuple[str, str], Missing]


def roles(protocol: Protocol, table: Table) -> None:
    distinct(protocol.requirements)
    names = protocol.populations
    roles = (
        protocol.observation,
        protocol.unit,
        protocol.arm,
        protocol.denominator,
        *protocol.metadata,
        *protocol.other_totals,
        *names,
    )
    distinct(roles, "DESIGN_MISMATCH")
    require(len(names) >= 2 and tuple(sorted(names, key=canonical)) == names, "DESIGN_MISMATCH")
    distinct(table.columns)
    require(set(table.columns) == set(roles), "KEY_MISMATCH")
    require(all(len(r) == len(roles) for r in table.rows), "KEY_MISMATCH")
    for digest in (
        protocol.sampling_evidence,
        protocol.retention_evidence,
        protocol.annotation.lineage,
    ):
        digest_key(digest)


def partition(protocol: Protocol, design: DesignInputs) -> dict[str, str]:
    annotation = protocol.annotation
    distinct((annotation.column,), "DESIGN_MISMATCH")
    distinct([k for k, _ in annotation.labels])
    categories: dict[str, str] = {}
    for c in protocol.categories:
        distinct(c.labels, "DESIGN_MISMATCH")
        for label in c.labels:
            require(label not in categories, "DESIGN_MISMATCH")
            categories[label] = c.name
    cells = tuple(k for group in design.membership for k in group)
    distinct(cells)
    require(set(dict(annotation.labels)) == set(cells), "KEY_MISMATCH")
    require(all(label in categories for _, label in annotation.labels), "DESIGN_MISMATCH")
    # Technical libraries can resample the same cells. Do not pool their barcodes.
    libraries = [{k.partition(":")[0] for k in group} for group in design.membership]
    require(all(len(group) == 1 for group in libraries), "UNIT_UNVERIFIED")
    distinct([next(iter(group)) for group in libraries], "UNIT_UNVERIFIED")
    return {k: categories[label] for k, label in annotation.labels}


def missing(protocol: Protocol, design: DesignInputs) -> Gaps:
    result: Gaps = {}
    observations = set(design.observations)
    populations = set(protocol.populations)
    for gap in protocol.gaps:
        key = gap.observation, gap.population
        require(
            gap.observation in observations and gap.population in populations and key not in result,
            "KEY_MISMATCH",
        )
        result[key] = gap.reason
    return result


def reconcile(
    wire: Builder, protocol: Protocol, table: Table, design: DesignInputs, identity: str
) -> tuple[tuple[DonorRow, ...], str]:
    roles(protocol, table)
    population = partition(protocol, design)
    gaps = missing(protocol, design)
    idx = {name: i for i, name in enumerate(table.columns)}
    keys = tuple(r[idx[protocol.observation]] for r in table.rows)
    order = permutation(design.observations, tuple(k for k in keys if isinstance(k, str)))
    require(len(order) == len(table.rows), "KEY_MISMATCH")
    rows = []
    for i, j in enumerate(order):
        key = design.observations[i]
        values = table.rows[j]
        require(values[idx[protocol.unit]] == design.units[i], "UNIT_UNVERIFIED")
        require(values[idx[protocol.arm]] == design.arms[i], "DESIGN_MISMATCH")
        members = design.membership[i]
        n = len(members)
        for column in (protocol.denominator, *protocol.other_totals):
            total = values[idx[column]]
            require(type(total) is int and total == n > 0, "COUNT_ANCESTRY")
        counts = Counter(population[k] for k in members)
        reasons = tuple(gaps.get((key, name)) for name in protocol.populations)
        checked: list[int | None] = []
        for name, reason in zip(protocol.populations, reasons, strict=True):
            value = values[idx[name]]
            if reason is None:
                require(type(value) is int and value == counts[name], "COUNT_ANCESTRY")
                checked.append(counts[name])
            else:
                require(value is None, "COUNT_ANCESTRY")
                require(reason != "MISSING_POPULATION" or counts[name] == 0, "DESIGN_MISMATCH")
                checked.append(None)
        rows.append(
            DonorRow(
                observation=key,
                unit=design.units[i],
                arm=design.arms[i],
                denominator=n,
                counts=tuple(checked),
                reasons=reasons,
                proportions=tuple(None if x is None else x / n for x in checked),
                transformed=tuple(
                    None if x is None else atan2(sqrt(x), sqrt(n - x)) for x in checked
                ),
            )
        )
    membership = wire.add(
        "Membership",
        axis=wire.axis([k for group in design.membership for k in group]),
        rows=[
            dict(
                observation=k,
                unit=design.units[i],
                block=design.blocks[i],
                population=population[k],
                role="technical",
                identity=identity,
            )
            for i, group in enumerate(design.membership)
            for k in group
        ],
    )
    return tuple(rows), membership


def response(wire: Builder, rows: tuple[DonorRow, ...], protocol: Protocol) -> tuple[str, str]:
    """Native T00 table in realized order, nullable counts then the non-null denominator."""
    columns = [dict(name=k, encoding="uint64_le", nullable=True) for k in protocol.populations]
    columns.append(dict(name=protocol.denominator, encoding="uint64_le", nullable=False))
    body = bytearray(pack("<Q", len(rows)))
    for row in rows:
        for count in row.counts:
            body.extend(b"\0" if count is None else pack("<BQ", 1, count))
        body.extend(pack("<Q", row.denominator))
    content = wire.raw(bytes(body))
    schema = wire.add(
        "FormatSchema",
        kind="table",
        name="retained-cell-counts",
        version="1",
        columns=columns,
        definition=wire.raw(canonical(["composition.counts/1", columns])),
    )
    obj = wire.add(
        "ObjectReference",
        content_sha256=content,
        byte_length=len(body),
        format_schema=schema,
        media_type="application/octet-stream",
        tree_manifest=None,
    )
    return content, obj
