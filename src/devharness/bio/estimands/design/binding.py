"""Immutable design bytes retained independently for consumption and result checks."""

from typing import Literal

from devharness.bio.measurement_v3.model import Frozen, Indices, Keys

from .matrix import Matrix


class DesignInputs(Frozen):
    version: Literal["design.inputs/1"] = "design.inputs/1"
    clinical_release_allowed: Literal[False] = False
    qualification: Literal["NOT_EVALUATED"] = "NOT_EVALUATED"
    request: str
    source: str
    measurement: str
    proof: str
    response: str
    layer: str
    method: str
    environment: str
    aim: str
    template: str
    realization: str
    parameters: str
    family: str
    selection: str | None
    observations: Keys
    source_rows: Indices
    units: Keys
    blocks: Keys
    arms: Keys
    membership: tuple[Keys, ...]
    excluded: Keys
    features: Keys
    source_columns: Indices
    included: Keys
    coefficients: Keys
    x: Matrix
    c: tuple[float, ...]
    log_offsets: tuple[float, ...] | None
    rank: int
    residual_df: int
    condition: float
    denominators: tuple[int, int]
