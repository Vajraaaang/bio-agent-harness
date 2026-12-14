"""Bounded public fixture inputs. The host supplies current, independently pinned facts."""

import typing
from dataclasses import dataclass
from hashlib import sha256
from typing import Literal

from devharness.bio.estimands.design.inputs import Annotation, Source
from devharness.bio.measurement_v3.model import Frozen, Keys
from devharness.custody.v3.codec import canonical

type Missing = Literal["MISSING_POPULATION", "MISSING_MEASUREMENT"]
type Counts = tuple[int | None, ...]
type Values = tuple[float | None, ...]


class Category(Frozen):
    name: str
    labels: Keys


class Gap(Frozen):
    observation: str
    population: str
    reason: Missing


class Protocol(Frozen):
    """Explicit column roles, exhaustive annotation and curator-established missingness."""

    aim: str
    requirements: Keys
    observation: str
    arm: str
    unit: str
    paired: bool
    denominator: str
    other_totals: Keys
    metadata: Keys
    categories: tuple[Category, ...]
    annotation: Annotation
    gaps: tuple[Gap, ...]
    sampling_evidence: str
    retention_evidence: str

    @property
    def populations(self) -> Keys:
        return tuple(c.name for c in self.categories)


class Table(Frozen):
    columns: Keys
    rows: tuple[tuple[str | int | None, ...], ...]


class Submission(Frozen):
    version: Literal["composition.fixture/1"]
    source: str
    table: Table


@dataclass(frozen=True, slots=True)
class Reference:
    """T07 all-cell design request and retained digest, plus separate composition evidence."""

    request: bytes
    design: str
    protocol: Protocol
    method: bytes
    table: str

    def digest(self) -> str:
        return sha256(
            canonical(
                [
                    "composition.reference/1",
                    sha256(self.request).hexdigest(),
                    self.design,
                    self.protocol.digest(),
                    sha256(self.method).hexdigest(),
                    self.table,
                ]
            )
        ).hexdigest()


class Host(Source, typing.Protocol):
    def composition(self, key: str) -> Reference | None:
        """Resolve only current, authorized, public software fixtures and verified evidence."""
        ...


class DonorRow(Frozen):
    observation: str
    unit: str
    arm: str
    denominator: int
    counts: Counts
    reasons: tuple[Missing | None, ...]
    proportions: Values
    transformed: Values


class Group(Frozen):
    arm: str
    units: int
    retained_cells: int
    totals: Counts
    fitted_units: tuple[int, ...]
