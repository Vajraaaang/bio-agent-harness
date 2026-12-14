"""Verify complete T07 result axes before computing any pooled feature."""

from fractions import Fraction
from hashlib import sha256
from math import isclose
from typing import Literal

from devharness.bio.estimands.evidence import distinct
from devharness.bio.estimands.family import Probability, adjust
from devharness.bio.measurement_v3.model import Frozen
from devharness.bio.replication.correspondence import Component, Components, Status
from devharness.custody.v3.codec import Codec, canonical, digest_key, require

from .alignment import Checked, Prepared, disjoint
from .pool import Direction, tail


class Row(Frozen):
    feature: str
    status: Status
    reason: str | None
    effect: float | None
    se: float | None
    p: float | None
    diagnostics: str


class Table(Frozen):
    study: str
    publication: str
    design: str
    realization: str
    contrast: str
    numerator: str
    denominator: str
    scale: Literal["ln_rate_ratio"]
    n: int
    denominators: tuple[int, int]
    rows: tuple[Row, ...]


class Batch(Frozen):
    version: Literal["cohorts.results/1"]
    freeze: str
    tables: tuple[Table, ...]


def validate(row: Row, direction: Direction) -> None:
    digest_key(row.diagnostics)
    if row.status == "estimated":
        y, se, p = row.effect, row.se, row.p
        require(
            y is not None
            and se is not None
            and se > 0
            and p is not None
            and 0 < p <= 1
            and row.reason is None
            and isclose(tail(y / se, direction), p, rel_tol=1e-10),
            "INVALID_RESULT",
        )
        return
    reasons = {
        "failed": ("NONCONVERGENCE", "SINGULAR", "UNSUPPORTED", "BUDGET_EXHAUSTED"),
        "filtered": ("FILTERED",),
        "unavailable": ("MISSING_POPULATION", "MISSING_MEASUREMENT", "UNAVAILABLE", "UNSUPPORTED"),
    }
    require(
        row.reason in reasons[row.status] and row.effect is row.se is row.p is None,
        "INVALID_RESULT",
    )


def reconcile(
    codec: Codec, checked: Checked, table: Table, direction: Direction
) -> dict[str, Component]:
    basis = checked.basis
    candidate = checked.candidate
    data = candidate.inputs
    require(
        table.study == basis.study
        and table.design == basis.design
        and table.realization == basis.realization
        and table.contrast == basis.contrast
        and (table.denominator, table.numerator) == checked.request.question.arms
        and table.n == basis.n
        and table.denominators == basis.denominators,
        "DESIGN_MISMATCH",
    )
    keyed = {r.feature: r for r in table.rows}
    require(len(keyed) == len(table.rows) and keyed.keys() == set(data.features), "FAMILY_MISMATCH")
    rows = tuple(keyed[f] for f in data.features)
    for row in rows:
        validate(row, direction)
    probabilities = tuple(
        Probability(
            h,
            r.status,
            None if r.p is None else Fraction(r.p),
            r.reason,
            realization=data.realization,
        )
        for h, r in zip(candidate.family.ordered, rows, strict=True)
    )
    adjusted = adjust(
        codec, basis.design, candidate.family, probabilities, inputs=checked.observed.consumed
    )
    return {
        r.feature: Component(
            study=basis.study,
            hypothesis=a.row.hypothesis,
            n=basis.n if r.status == "estimated" else None,
            denominators=basis.denominators if r.status == "estimated" else None,
            bh=float(a.bh) if a.bh is not None else None,
            holm=float(a.holm) if a.holm is not None else None,
            **r.model_dump(),
        )
        for r, a in zip(rows, adjusted, strict=True)
    }


def unavailable(study: str, feature: str) -> Component:
    return Component(
        study=study,
        feature=feature,
        hypothesis=None,
        status="unavailable",
        reason="OUTSIDE_AXIS",
        diagnostics=None,
        n=None,
        denominators=None,
        effect=None,
        se=None,
        p=None,
        bh=None,
        holm=None,
    )


def components(codec: Codec, prepared: Prepared, batch: Batch) -> tuple[Components, ...]:
    require(
        batch.freeze == prepared.freeze.digest() and len(batch.tables) == len(prepared.checked),
        "INPUT_MISMATCH",
    )
    distinct([digest_key(t.publication) for t in batch.tables], "DUPLICATE_ID")
    # Preflight cannot yet know these references. Include diagnostics from every
    # attempted row, even where no estimate survived. Shared method, environment
    # and design definitions are not study outcomes.
    outcomes = tuple(
        frozenset(
            (
                t.publication,
                t.digest(),
                *(digest_key(r.diagnostics) for r in t.rows),
                *(r.digest() for r in t.rows),
            )
        )
        for t in batch.tables
    )
    disjoint(codec, prepared.mapping, prepared.checked, outcomes=outcomes)
    tables = []
    seen: set[str] = set()
    for checked, table in zip(prepared.checked, batch.tables, strict=True):
        results = reconcile(codec, checked, table, prepared.freeze.direction)
        # Omit labels, diagnostic IDs, p rounding and unavailable padding from the numerical
        # fingerprint. Equal keyed contributions quarantine a possible clone.
        fitted = [[k, c.effect, c.se] for k, c in results.items() if c.status == "estimated"]
        if fitted:
            key = sha256(canonical(fitted)).hexdigest()
            require(key not in seen, "UNIT_OVERLAP")
            seen.add(key)
        tables.append(results)
    return tuple(
        tuple(
            t[f] if f in t else unavailable(s.study, f)
            for s, t in zip(prepared.freeze.studies, tables, strict=True)
        )
        for f in prepared.freeze.features
    )
