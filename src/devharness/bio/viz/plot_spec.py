"""devharness.plot-spec/2 contract: Parquet/Arrow custody, true KDE violins, affine images."""

from __future__ import annotations

import math
import re
from typing import Any, Literal

import numpy as np
import pandas as pd
from pydantic import Field, model_validator
from scipy.stats import gaussian_kde

from devharness.custody.canonical import (
    Digest,
    FrozenContract,
    NonemptyText,
    check_finite_json_value,
)
from devharness.custody.v2_scope import RETIRED as RETIRED_AUTHORITY

ChartType = Literal[
    "volcano",
    "ma",
    "violin_kde",
    "umap_scatter",
    "spatial_scatter",
    "dotplot",
    "heatmap",
    "forest_ci",
    "line",
    "bar",
    "grouped_bar",
    "scatter",
    "box",
]

_NAT_SORT_TOKEN_RE = re.compile(r"(\d+)")


def natural_sort_key(value: Any) -> tuple[tuple[int, int | str], ...]:
    """Chronological/natural sort key so E9 < E10 < E11 and cluster_2 < cluster_10."""
    text = str(value).strip()
    parts = _NAT_SORT_TOKEN_RE.split(text)
    out: list[tuple[int, int | str]] = []
    for part in parts:
        if not part:
            continue
        if part.isdigit():
            out.append((0, int(part)))
        else:
            out.append((1, part.casefold()))
    return tuple(out)


class EpistemicPlotHeader(FrozenContract):
    """Mandatory scientific custody header displayed alongside every Studio/exported plot."""

    evidence_level: Literal["L1", "L2", "L3"]
    epistemic_status: Literal["exploratory", "confirmatory", "descriptive"]
    biological_unit_count: int = Field(ge=0)
    observation_count: int = Field(ge=0)
    tested_universe_size: int = Field(ge=0)
    n_failed: int = Field(default=0, ge=0)
    subsampling_disclosure: str | None = None
    clipping_disclosure: str | None = None
    clinical_release_allowed: Literal[False] = False

    @model_validator(mode="after")
    def current_evidence(self) -> EpistemicPlotHeader:
        if self.evidence_level != "L1" or self.epistemic_status == "confirmatory":
            raise ValueError(RETIRED_AUTHORITY)
        return self


class KdeViolinProfile(FrozenContract):
    """True Gaussian KDE density profile plus summary quartiles for one group."""

    group: str = Field(min_length=1, max_length=256)
    n_cells: int = Field(ge=1)
    min_val: float
    q1: float
    median: float
    q3: float
    max_val: float
    grid_y: tuple[float, ...]
    density: tuple[float, ...]

    @model_validator(mode="after")
    def aligned_finite(self) -> KdeViolinProfile:
        if len(self.grid_y) != len(self.density) or len(self.grid_y) < 8:
            raise ValueError("KDE violin profile requires >= 8 aligned grid/density points")
        for val in (self.min_val, self.q1, self.median, self.q3, self.max_val):
            if not math.isfinite(val):
                raise ValueError("KDE quartiles must be finite")
        if any(not math.isfinite(v) for v in self.grid_y) or any(
            not math.isfinite(v) or v < 0.0 for v in self.density
        ):
            raise ValueError("KDE curve values must be finite and nonnegative")
        return self


class SpatialImageRegistration(FrozenContract):
    """Affine pixel-to-data registration metadata for tissue overlay plots."""

    image_sha256: Digest
    width: int = Field(gt=0, le=16_384)
    height: int = Field(gt=0, le=16_384)
    pixel_to_data: tuple[float, float, float, float, float, float]
    coordinate_unit: Literal["micrometer", "millimeter", "pixel"]

    @model_validator(mode="after")
    def nonsingular_affine(self) -> SpatialImageRegistration:
        a, b, c, d, e, f = self.pixel_to_data
        if any(not math.isfinite(v) for v in (a, b, c, d, e, f)):
            raise ValueError("Affine transform must be finite")
        if a * e - b * d == 0.0:
            raise ValueError("Affine matrix must be nonsingular")
        return self


class PlotSpecV2(FrozenContract):
    """Unified declarative visualization spec without 4096-row truncation or ensembl_id bans."""

    schema_version: Literal["devharness.plot-spec/2"] = "devharness.plot-spec/2"
    plot_id: NonemptyText
    chart_type: ChartType
    title: NonemptyText
    data_artifact_sha256: Digest
    data_format: Literal["parquet", "arrow", "inline_table"] = "parquet"
    x_field: str | None = None
    y_field: str | None = None
    color_field: str | None = None
    feature_field: str | None = None
    group_field: str | None = None
    palette: str = "OkabeIto"
    x_label: str = ""
    y_label: str = ""
    subtitle: str = ""
    caption: str = ""
    hover_fields: tuple[str, ...] = ()
    facet_field: str | None = None
    error_low_field: str | None = None
    error_high_field: str | None = None
    sort_x: Literal["auto", "natural", "as_is"] = "natural"
    source_artifact_id: str | None = None
    epistemic_header: EpistemicPlotHeader
    kde_profiles: tuple[KdeViolinProfile, ...] = ()
    spatial_image: SpatialImageRegistration | None = None
    inline_rows: tuple[dict[str, Any], ...] = ()

    @model_validator(mode="after")
    def validate_contents(self) -> PlotSpecV2:
        EpistemicPlotHeader.model_validate(self.epistemic_header.model_dump())
        if self.inline_rows:
            check_finite_json_value([dict(r) for r in self.inline_rows])
        if (
            self.chart_type == "violin_kde"
            and self.data_format == "inline_table"
            and not self.kde_profiles
            and not self.inline_rows
        ):
            raise ValueError("violin_kde requires kde_profiles or data rows")
        return self


def compute_kde_violin_profiles(
    df: pd.DataFrame,
    *,
    group_col: str,
    value_col: str,
    n_points: int = 64,
) -> tuple[KdeViolinProfile, ...]:
    """Compute true Gaussian KDE density curves across any number of clusters (>24 supported)."""
    if group_col not in df.columns or value_col not in df.columns:
        raise KeyError(f"Columns ({group_col}, {value_col}) required for KDE violins")
    profiles: list[KdeViolinProfile] = []
    for grp, sub in df.groupby(group_col, sort=True):
        vals = pd.to_numeric(sub[value_col], errors="raise").to_numpy(dtype=float)
        vals = vals[np.isfinite(vals)]
        if vals.size == 0:
            continue
        q1, med, q3 = [float(x) for x in np.percentile(vals, [25.0, 50.0, 75.0])]
        lo, hi = float(vals.min()), float(vals.max())
        if vals.size >= 2 and np.ptp(vals) > 1e-12:
            span = max(1e-6, hi - lo)
            grid = np.linspace(lo - 0.05 * span, hi + 0.05 * span, n_points)
            kde = gaussian_kde(vals)
            dens = np.maximum(0.0, kde(grid))
        else:
            # Degenerate zero-variance group: narrow Gaussian spike around constant value.
            center = lo
            grid = np.linspace(center - 0.5, center + 0.5, n_points)
            dens = np.exp(-0.5 * ((grid - center) / 0.08) ** 2)
        profiles.append(
            KdeViolinProfile(
                group=str(grp),
                n_cells=int(vals.size),
                min_val=lo,
                q1=q1,
                median=med,
                q3=q3,
                max_val=hi,
                grid_y=tuple(float(v) for v in grid),
                density=tuple(float(d) for d in dens),
            )
        )
    if not profiles:
        raise ValueError("No valid groups found for KDE violin profiles")
    return tuple(profiles)


def pick_plot_column(df: pd.DataFrame, preferred: str | None, fallbacks: tuple[str, ...]) -> str:
    """Resolve an explicit plot column or the first matching fallback column."""
    if preferred and preferred in df.columns:
        return preferred
    for cand in fallbacks:
        if cand in df.columns:
            return cand
    if preferred is not None:
        raise KeyError(f"Missing column {preferred!r} in plot dataframe")
    if len(df.columns) == 0:
        raise ValueError("Plot dataframe has no columns")
    return str(df.columns[0])
