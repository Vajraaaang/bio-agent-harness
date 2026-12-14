"""Freeze ordered hypotheses independently of the rows surviving an analysis."""

from dataclasses import dataclass, field
from fractions import Fraction
from math import prod
from typing import Literal

from devharness.bio.measurement_v3.model import Frozen, Keys
from devharness.custody.v3.codec import Codec, Record, require
from devharness.custody.v3.graph import MAX_RECORDS

from .design.binding import DesignInputs
from .evidence import Builder, distinct
from .support import Resolution


class Comparison(Frozen):
    estimand: str
    null: str
    contrast: str
    population: str
    time: str
    direction: Literal["two_sided", "positive", "negative", "unspecified"]

    @property
    def dimensions(self) -> Keys:
        return self.contrast, self.population, self.time, self.direction


@dataclass(frozen=True, slots=True)
class Slot:
    slot_id: str
    law: str
    validity: str
    resolution: Resolution


@dataclass(frozen=True, slots=True)
class Family:
    key: str
    ordered: Keys
    definition: Record
    resolution: Resolution | None

    def verify(self, codec: Codec, retained: str) -> None:
        record = codec.decode(self.definition.raw)
        body = record.payload
        require(
            record == self.definition
            and record.digest == self.key == retained
            and record.name
            == ("AdjustmentFamily" if self.resolution is None else "FamilyDefinition")
            and body["hypothesis_count"] == len(self.ordered)
            and body["frozen_hypotheses"]
            == codec.make("Hypotheses", dict(ordered=list(self.ordered))).digest,
            "FAMILY_MISMATCH",
        )
        if self.resolution is not None:
            require(
                self.resolution.record(Builder(codec)) == body["minimum_attainable_p"],
                "FAMILY_MISMATCH",
            )


def freeze_family(
    wire: Builder,
    features: Keys,
    comparisons: tuple[Comparison, ...],
    *,
    slot: Slot | None = None,
) -> Family:
    """Feature-major rectangle. No fitted mask or selected subset determines m."""
    distinct(features, "FAMILY_MISMATCH")
    dimensions = [c.dimensions for c in comparisons]
    require(dimensions and len(set(dimensions)) == len(dimensions), "FAMILY_MISMATCH")
    axes = [features, *(tuple(dict.fromkeys(d)) for d in zip(*dimensions, strict=True))]
    count = prod(map(len, axes))
    require(count == len(features) * len(comparisons), "FAMILY_MISMATCH")
    if slot:
        require(
            len(comparisons) == 1
            and comparisons[0].direction == "unspecified"
            and slot.resolution.family_size == count
            and slot.resolution.minimum <= slot.resolution.cutoff,
            "FAMILY_MISMATCH",
        )
    require(count <= MAX_RECORDS - len(wire.records), "RESOURCE_LIMIT")
    keys = tuple(
        wire.add("Hypothesis", feature=f, **c.model_dump()) for f in features for c in comparisons
    )
    distinct(keys, "FAMILY_MISMATCH")
    identities = [wire.axis(axis) for axis in axes]
    common = dict(
        frozen_hypotheses=wire.add("Hypotheses", ordered=list(keys)),
        feature_universe=identities[0],
        multiplier_dimensions=wire.add("Dimensions", axes=identities, count=count),
        hypothesis_count=count,
    )
    if slot:
        definition = wire.add(
            "FamilyDefinition",
            **common,
            slot_id=slot.slot_id,
            assignment_law=slot.law,
            validity_argument=slot.validity,
            minimum_attainable_p=slot.resolution.record(wire),
            correction="holm",
        )
        return Family(definition, keys, wire.records[definition], slot.resolution)
    adjustment = wire.add("AdjustmentFamily", **common, correction="bh_and_holm")
    return Family(adjustment, keys, wire.records[adjustment], None)


@dataclass(frozen=True, slots=True)
class Probability:
    hypothesis: str
    status: Literal["estimated", "filtered", "failed", "unavailable"]
    p: Fraction | None
    reason: str | None = None
    realization: str = field(kw_only=True)


@dataclass(frozen=True, slots=True)
class Adjusted:
    row: Probability
    bh: Fraction | None
    holm: Fraction | None


def adjust(
    codec: Codec, retained: str, family: Family, rows: tuple[Probability, ...], *, inputs: bytes
) -> tuple[Adjusted, ...]:
    """Require the retained design digest, its realized mask and one row per hypothesis."""
    data = DesignInputs.read(inputs)
    require(data.digest() == retained, "INPUT_MISMATCH")
    family.verify(codec, data.family)
    require(
        len(data.features) == len(family.ordered)
        and codec.make("Axis", dict(keys=list(data.features))).digest
        == family.definition.payload["feature_universe"],
        "FAMILY_MISMATCH",
    )
    kept = set(data.included)
    require(
        data.included and tuple(k for k in data.features if k in kept) == data.included,
        "DESIGN_MISMATCH",
    )
    features = dict(zip(family.ordered, data.features, strict=True))
    distinct(family.ordered, "FAMILY_MISMATCH")
    by_key = {r.hypothesis: r for r in rows}
    m = len(family.ordered)
    require(len(rows) == m and set(by_key) == set(family.ordered), "FAMILY_MISMATCH")
    padded: list[tuple[Fraction, str]] = []
    for r in rows:
        require(r.realization == data.realization, "DESIGN_MISMATCH")
        require((r.status == "filtered") == (features[r.hypothesis] not in kept), "INVALID_RESULT")
        if r.status == "estimated":
            require(type(r.p) is Fraction and 0 <= r.p <= 1 and r.reason is None, "INVALID_RESULT")
            if family.resolution is not None:
                assert r.p is not None
                mass = family.resolution.minimum
                require(r.p >= mass and (r.p / mass).denominator == 1, "INVALID_RESULT")
        else:
            require(
                r.status in ("filtered", "failed", "unavailable")
                and r.p is None
                and type(r.reason) is str
                and r.reason.strip(),
                "INVALID_RESULT",
            )
        padded.append((Fraction(1) if r.p is None else r.p, r.hypothesis))
    padded.sort()
    bh: dict[str, Fraction] = {}
    holm: dict[str, Fraction] = {}
    q = Fraction(1)
    h = Fraction(0)
    for i, (p, k) in enumerate(padded):
        h = holm[k] = min(Fraction(1), max(h, (m - i) * p))
        rev, key = padded[m - i - 1]
        q = bh[key] = min(q, rev * m / (m - i))
    return tuple(
        Adjusted(by_key[k], bh[k], holm[k])
        if by_key[k].p is not None
        else Adjusted(by_key[k], None, None)
        for k in family.ordered
    )
