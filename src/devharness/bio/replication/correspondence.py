"""Keep sign counts and the directional conjunction separate from pooled estimates."""

from typing import Literal

from devharness.bio.estimands.family import Family
from devharness.bio.measurement_v3.model import Frozen, Keys
from devharness.bio.multiplicity import adjust_probabilities
from devharness.custody.v3.codec import require

type Status = Literal["estimated", "filtered", "failed", "unavailable"]


class Component(Frozen):
    study: str
    feature: str
    hypothesis: str | None
    status: Status
    reason: str | None
    diagnostics: str | None
    n: int | None
    denominators: tuple[int, int] | None
    effect: float | None
    se: float | None
    p: float | None
    bh: float | None
    holm: float | None


type Components = tuple[Component, ...]


class Correspondence(Frozen):
    total: int
    matching: int
    opposite: int
    zeros: int
    incomplete: int


class External(Frozen):
    feature: str
    hypothesis: str | None
    p: float | None
    bh: float | None
    holm: float | None
    reason: str
    replication_allowed: Literal[False] = False


def correspondence(rows: tuple[Components, ...]) -> Correspondence:
    """Require complete observation for an all-roster sign comparison."""
    matching = opposite = zeros = incomplete = 0
    for row in rows:
        values = [r.effect for r in row if r.effect is not None]
        if len(values) != len(row):
            incomplete += 1
        elif 0 in values:
            zeros += 1
        elif min(values) < 0 < max(values):
            opposite += 1
        else:
            matching += 1
    return Correspondence(
        total=len(rows), matching=matching, opposite=opposite, zeros=zeros, incomplete=incomplete
    )


def correction(
    family: Family, probabilities: list[float | None]
) -> tuple[list[float | None], list[float | None]]:
    require(len(family.ordered) == len(probabilities), "FAMILY_MISMATCH")
    return (
        adjust_probabilities(probabilities, method="BH"),
        adjust_probabilities(probabilities, method="holm"),
    )


def external_diagnostic(
    features: Keys,
    rows: tuple[Components, ...],
    pair: tuple[str, str] | None,
    family: Family | None,
) -> tuple[External, ...]:
    """The adapter supplies a separate family only for frozen one-sided external fixtures."""
    if family is None:
        return tuple(
            External(
                feature=f,
                hypothesis=None,
                p=None,
                bh=None,
                holm=None,
                reason="NO_EXTERNAL_PAIR" if pair is None else "TWO_SIDED",
            )
            for f in features
        )
    require(pair and pair[0] != pair[1], "INVALID_PROCEDURE")
    assert pair is not None
    probabilities: list[float | None] = []
    for f, row in zip(features, rows, strict=True):
        by_study = {c.study: c for c in row}
        require(
            len(by_study) == len(row)
            and set(pair) <= by_study.keys()
            and all(c.feature == f for c in row),
            "FAMILY_MISMATCH",
        )
        left, right = (by_study[k].p for k in pair)
        probabilities.append(None if left is None or right is None else max(left, right))
    bh, holm = correction(family, probabilities)
    return tuple(
        External(
            feature=f,
            hypothesis=family.ordered[i],
            p=p,
            bh=bh[i],
            holm=holm[i],
            reason="MISSING_COMPONENT" if p is None else "UNQUALIFIED_SOFTWARE_FIXTURE",
        )
        for i, (f, p) in enumerate(zip(features, probabilities, strict=True))
    )
