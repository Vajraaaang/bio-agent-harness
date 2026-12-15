"""Host-retained spatial design and descriptive results for public software fixtures."""

from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import BinaryIO, Literal, Protocol

from devharness.bio.estimands.design.inputs import Admission
from devharness.bio.estimands.evidence import Evidence
from devharness.bio.measurement_v3.model import Frozen, Keys

type Point = tuple[int, int]
type Ring = tuple[Point, ...]
type Axis = tuple[int, int, int]
type FrameKey = tuple[str, str, str, str]
type Edge = tuple[str, str]


class Region(Frozen):
    """Strict polygon interior in target nanometres, without a repeated closing vertex."""

    outer: Ring
    holes: tuple[Ring, ...]


class Frame(Frozen):
    donor: str
    specimen: str
    section: str
    coordinate_frame: str
    physical_unit: str
    transform: tuple[Axis, Axis]
    regions: tuple[Region, ...]

    @property
    def key(self) -> FrameKey:
        return self.donor, self.specimen, self.section, self.coordinate_frame


class Design(Frozen):
    version: Literal["spatial.design/1"]
    admission: str
    method: str
    artifact: str
    identity_evidence: str
    assignment_evidence: str
    frames: tuple[Frame, ...]
    radius_nm: int
    features: Keys
    layer: str
    scale: str
    target_sum: int


@dataclass(frozen=True, slots=True)
class Snapshot:
    admission: Admission
    method: bytes
    design: bytes
    artifact: str


class Source(Protocol):
    """Trusted host verifies the exact binding, policy and current use on every access."""

    def resolve(self, key: str) -> Snapshot | None: ...

    def open(self, snapshot: Snapshot) -> AbstractContextManager[BinaryIO]:
        """Pin the eligible T10 object. Verify descriptor identity again at close."""
        ...


class Spot(Frozen):
    key: str
    source_row: int
    local: Point
    position_nm: Point
    depth: int
    values: tuple[float, ...] | None
    excluded: tuple[Literal["empty", "outside_mask", "boundary"], ...]


class Pattern(Frozen):
    status: Literal["estimated", "unavailable"]
    reason: Literal["isolate", "complete_graph", "constant", "unresolved"] | None
    moran_i: float | None
    reference_mean: float | None


class Component(Frozen):
    members: Keys
    edge_count: int
    depth: Pattern
    patterns: tuple[Pattern, ...]


class FrameResult(Frozen):
    frame: FrameKey
    spots: tuple[Spot, ...]
    included: int
    edges: tuple[Edge, ...]
    components: tuple[Component, ...]


class Report(Frozen):
    version: Literal["spatial.report/1"] = "spatial.report/1"
    design: str
    parameters: str
    observation_map: str
    features: Keys
    feature_columns: tuple[int, ...]
    layer: str
    scale: str
    target_sum: int
    normalization: Literal["none", "library_size"]
    radius_nm: int
    spot_count: int
    section_count: int
    donors: Keys
    included_donors: Keys
    frames: tuple[FrameResult, ...]
    scope: Literal["exploratory_within_component"] = "exploratory_within_component"
    between_donor_evidence: None = None
    clinical_release_allowed: Literal[False] = False


@dataclass(frozen=True, slots=True)
class Analysis:
    report: Report
    evidence: Evidence
