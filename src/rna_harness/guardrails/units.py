"""Biological replication, verified sums and pre-annotated pseudobulk."""

from __future__ import annotations

import itertools
from collections import Counter
from collections.abc import Mapping, Sequence
from typing import TYPE_CHECKING, Any, Literal, Self

from pydantic import model_validator

from ..models import Model, Refusal, Text, require

if TYPE_CHECKING:
    from .counts import Counts, Keys


class Recovery(Model):
    """Separate, externally pinned cohort inventory. All counts refer to cells."""

    unit: str
    arm: str
    time: str | None
    population: str
    collected: int
    after_qc: int
    selected: int

    @model_validator(mode="after")
    def ordered(self) -> Self:
        require(0 <= self.selected <= self.after_qc <= self.collected, "INVALID_RECOVERY")
        pseudobulk_key(self)
        return self


class EmptyGroups(Model):
    """Administrative reasons for missing aggregates, never biological absence."""

    group: str
    not_collected: int
    zero_recovery: int
    no_selected_members: int

    @property
    def total(self) -> int:
        return self.not_collected + self.zero_recovery + self.no_selected_members


class RecoverySummary(Model):
    scope: Literal["inventory_only"] = "inventory_only"
    roster: str
    groups: tuple[EmptyGroups, ...]


class Roster(Model):
    name: Text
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

    @model_validator(mode="after")
    def distinct(self) -> Self:
        from .counts import unique

        unique(tuple(pseudobulk_key(g) for g in self.groups))
        return self

    def summary(self) -> RecoverySummary:
        return RecoverySummary(
            roster=self.name,
            groups=tuple(self.empty_groups(arm) for arm in sorted({r.arm for r in self.groups})),
        )


class Observation(Model):
    library: Text
    aliquot: Text | None = None
    specimen: Text
    unit: Text
    block: Text
    arm: Text
    barcode: Text | None = None
    population: Text | None = None
    time: Text | None = None
    batch: Text | None = None
    sample: Text | None = None
    pool: bool = False

    @property
    def key(self) -> str:
        return self.library if self.barcode is None else self.library + ":" + self.barcode


def _part(key: str) -> str:
    require(key and key.strip() == key and ":" not in key, "KEY_MISMATCH")
    return key


def pseudobulk_key(row: Observation | Recovery) -> str:
    require(row.population, "MISSING_POPULATION")
    return ":".join(
        (
            _part(row.unit),
            _part(row.arm),
            _part(row.population or ""),
            "" if row.time is None else _part(row.time),
        )
    )


def bind(mapping: dict[str, object], key: str, value: object) -> None:
    require(key.strip() and mapping.setdefault(key, value) == value, "UNIT_UNVERIFIED")


def check_units(rows: Sequence[Observation]) -> None:
    """Audit the complete leaf inventory before filtering or grouping."""
    units: dict[str, object] = {}
    blocks: dict[str, object] = {}
    specimens: dict[str, object] = {}
    aliquots: dict[str, object] = {}
    libraries: dict[str, object] = {}
    library_modes: dict[str, object] = {}
    seen: set[str] = set()
    bulk_units: set[tuple[str, str, str | None]] = set()
    require(len(rows) > 0, "UNIT_UNVERIFIED")
    for r in rows:
        require(not r.pool, "UNIT_UNVERIFIED")
        for key in (
            r.library,
            r.barcode,
            r.sample,
            r.aliquot,
            r.specimen,
            r.unit,
            r.block,
            r.arm,
            r.time,
            r.population,
            r.batch,
        ):
            if key is not None:
                _part(key)
        bind(units, r.unit, r.block)
        bind(blocks, r.block, r.unit)
        bind(specimens, r.specimen, r.unit)
        if r.aliquot is not None:
            bind(aliquots, r.aliquot, r.specimen)
        bind(libraries, r.library, (r.sample, r.aliquot, r.specimen, r.time, r.arm, r.batch))
        bind(library_modes, r.library, r.barcode is not None)
        require(r.key not in seen, "DUPLICATE_LIBRARY")
        seen.add(r.key)
        if r.barcode is None:
            biological = (r.unit, r.arm, r.time)
            require(biological not in bulk_units, "PSEUDOREPLICATION")
            bulk_units.add(biological)
    require(len(set(library_modes.values())) == 1, "MIXED_LIBRARY_MODES")


def _sum(membership: Any, x: Any) -> Any:
    """Sparse group indicators times observation rows. Never wrap a uint64 sum."""
    import numpy as np
    from scipy import sparse  # type: ignore[import-untyped]

    data = x.data if sparse.issparse(x) else x
    largest = int(np.diff(membership.indptr).max())
    if int(data.max(initial=0)) * largest >= 2**64:
        # The cheap upper bound was inconclusive. Sum low and high halves
        # separately so even a wrap to a large positive number is detected.
        require(largest < 2**32, "COUNT_OVERFLOW")
        low, high = x.copy(), x.copy()
        if sparse.issparse(x):
            low.data = data % 2**32
            high.data = data // 2**32
        else:
            low = data % 2**32
            high = data // 2**32
        lo, hi = membership @ low, membership @ high
        if sparse.issparse(lo):
            lo.data //= 2**32
            hi = hi + lo
        else:
            hi += lo // 2**32
        require(int(hi.max()) < 2**32, "COUNT_OVERFLOW")
    result = membership @ x
    if sparse.issparse(result):
        result.sort_indices()
    return result


def verify_sum(
    parents: Sequence[Counts], groups: Mapping[str, Keys], *, observed: Counts | None = None
) -> Counts:
    """Verify arithmetic on unqualified IDs, retaining the original leaves.

    A caller-supplied partition has no biological evidence to change a
    library:barcode or pseudobulk identity. Only the roster-checked path
    below may collapse cells into biological groups.
    """
    for output, members in groups.items():
        if ":" in output or any(":" in member for member in members):
            require(members == (output,), "UNIT_UNVERIFIED")
    return _reconstruct(parents, groups, observed)


def _reconstruct(
    parents: Sequence[Counts], groups: Mapping[str, Keys], observed: Counts | None = None
) -> Counts:
    """Reconstruct a complete partition, carrying original leaf IDs across sums."""
    import numpy as np
    from scipy import sparse

    from .counts import Counts, align, permutation, unique

    require(len(parents) > 0 and len(groups) > 0, "COUNT_ANCESTRY")
    features = parents[0].features
    rows = tuple(k for p in parents for k in p.observations)
    unique(rows)
    leaves = [s for p in parents for s in p.leaves]
    seen: set[str] = set()
    for s in leaves:
        require(s and seen.isdisjoint(s), "COUNT_ANCESTRY")
        seen.update(s)
    outputs = tuple(groups)
    unique(outputs)
    require(all(groups.values()), "COUNT_ANCESTRY")
    members = tuple(k for keys in groups.values() for k in keys)
    indices = permutation(members, rows)
    offsets = np.r_[0, np.cumsum([len(g) for g in groups.values()])]
    membership = sparse.csr_matrix(
        (np.ones(len(rows), dtype=np.uint64), indices, offsets), shape=(len(outputs), len(rows))
    )
    blocks = [
        p.raw() if p.features == features else p.raw()[:, list(permutation(features, p.features))]
        for p in parents
    ]
    if len(blocks) == 1:
        x = blocks[0]
    elif any(sparse.issparse(b) for b in blocks):
        x = sparse.vstack([sparse.csr_matrix(b) for b in blocks], format="csr")
    else:
        x = np.vstack(blocks)
    result = _sum(membership, x)
    if observed is not None:
        order, cols = align(outputs, features, observed.observations, observed.features)
        other = observed.raw()[list(order)][:, list(cols)]
        require((sparse.csr_matrix(result) != sparse.csr_matrix(other)).nnz == 0, "COUNT_ANCESTRY")
    audit = parents[0].audit.model_copy(
        update={
            "storage": "uint64",
            "flags": tuple(sorted({f for p in parents for f in p.audit.flags})),
            "provenance": "declared_raw"
            if any(p.audit.provenance == "declared_raw" for p in parents)
            else "verified_raw",
        }
    )
    ancestry = tuple(
        frozenset(leaf for i in indices[a:b] for leaf in leaves[i])
        for a, b in itertools.pairwise(offsets)
    )
    return Counts(
        matrix=result, observations=outputs, features=features, audit=audit, leaves=ancestry
    )


def aggregate_pseudobulk(
    counts: Counts,
    rows: Sequence[Observation],
    roster: Roster,
    *,
    barcode_library: str | None = None,
) -> tuple[Counts, RecoverySummary]:
    """Aggregate selected cells only. Never fabricate a row for a missing group.

    For bare AnnData or 10x barcodes, explicitly supply their one library.
    Match by exact barcode, retaining the source IDs in the leaf sets.
    """
    check_units(rows)
    require(
        all(
            leaves == {key} for key, leaves in zip(counts.observations, counts.leaves, strict=True)
        ),
        "UNIT_UNVERIFIED",
    )
    groups: dict[str, list[str]] = {}
    origins: dict[str, object] = {}
    for row in rows:
        if row.barcode is None:
            raise Refusal("BARCODE_REQUIRED")
        group = pseudobulk_key(row)
        bind(origins, group, (row.specimen, row.batch))
        key = row.key
        if barcode_library is not None:
            require(row.library == barcode_library, "KEY_MISMATCH")
            key = row.barcode
        groups.setdefault(group, []).append(key)
    expected = Counter({pseudobulk_key(g): g.selected for g in roster.groups})
    require(expected == Counter({k: len(v) for k, v in groups.items()}), "RECOVERY_MISMATCH")
    return _reconstruct([counts], {k: tuple(v) for k, v in groups.items()}), roster.summary()
