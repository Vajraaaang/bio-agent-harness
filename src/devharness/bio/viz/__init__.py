"""Visualization schemas, palettes, and deterministic figure exporter."""

from __future__ import annotations

from devharness.bio.viz.exporter import ExportFormat, export_publication_figure
from devharness.bio.viz.plot_spec import (
    ChartType,
    EpistemicPlotHeader,
    KdeViolinProfile,
    PlotSpecV2,
    SpatialImageRegistration,
    compute_kde_violin_profiles,
    natural_sort_key,
)
from devharness.bio.viz.plotly_builder import (
    TRIMMED_PLOTLY_CONFIG,
    build_plotly_figure,
    synthesize_plotly_from_table,
    validate_plotly_figure,
)

__all__ = [
    "ChartType",
    "EpistemicPlotHeader",
    "ExportFormat",
    "KdeViolinProfile",
    "PlotSpecV2",
    "SpatialImageRegistration",
    "TRIMMED_PLOTLY_CONFIG",
    "build_plotly_figure",
    "compute_kde_violin_profiles",
    "export_publication_figure",
    "natural_sort_key",
    "synthesize_plotly_from_table",
    "validate_plotly_figure",
]
