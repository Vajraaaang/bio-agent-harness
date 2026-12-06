"""Single deterministic Matplotlib/Cairo publication figure exporter (SVG, PDF, PNG)."""

from __future__ import annotations

from pathlib import Path
from typing import Any, Literal

import matplotlib
import numpy as np
import pandas as pd
import pyarrow.parquet as pq

matplotlib.use("Agg")
from matplotlib.figure import Figure  # noqa: E402

from devharness.bio.viz.palettes import (  # noqa: E402
    OKABE_ITO,
    matplotlib_colormap,
    resolve_palette_name,
)
from devharness.bio.viz.plot_spec import PlotSpecV2  # noqa: E402
from devharness.custody.canonical import (  # noqa: E402
    canonical_json_bytes,
    sha256_file,
    sha256_json,
)

ExportFormat = Literal["png", "svg", "pdf"]


def _configure_axes_rc() -> None:
    matplotlib.rcParams["svg.fonttype"] = "none"
    matplotlib.rcParams["pdf.fonttype"] = 42
    matplotlib.rcParams["text.parse_math"] = True
    matplotlib.rcParams["axes.spines.top"] = False
    matplotlib.rcParams["axes.spines.right"] = False
    matplotlib.rcParams["font.size"] = 10


def _load_plot_dataframe(spec: PlotSpecV2, data: Path | pd.DataFrame | None) -> pd.DataFrame:
    if isinstance(data, pd.DataFrame):
        return data
    if data is not None:
        p = Path(data)
        if p.name.lower().endswith((".parquet", ".pq")):
            return pq.read_table(p).to_pandas()
        if p.name.lower().endswith(".tsv"):
            return pd.read_csv(p, sep="\t")
        if p.name.lower().endswith(".csv"):
            return pd.read_csv(p)
    if spec.inline_rows:
        return pd.DataFrame([dict(r) for r in spec.inline_rows])
    return pd.DataFrame()


def _render_volcano_or_scatter(fig: Figure, spec: PlotSpecV2, df: pd.DataFrame) -> None:
    ax = fig.add_subplot(111)
    x_col = spec.x_field or "effect"
    y_col = spec.y_field or ("neg_log10_p" if "neg_log10_p" in df.columns else "p_value")
    x = pd.to_numeric(df[x_col], errors="coerce").to_numpy(dtype=float)
    y_raw = pd.to_numeric(df[y_col], errors="coerce").to_numpy(dtype=float)
    if y_col in ("p_value", "pvalue", "pval", "q_value", "qvalue") and y_col != "neg_log10_p":
        y = -np.log10(np.clip(y_raw, 1e-300, 1.0))
        sym = "q" if y_col.startswith("q") else "p"
        y_lbl = spec.y_label or rf"$-\log_{{10}}({sym})$"
    else:
        y = y_raw
        y_lbl = spec.y_label or y_col
    mask = np.isfinite(x) & np.isfinite(y)
    x, y = x[mask], y[mask]

    if spec.color_field and spec.color_field in df.columns:
        c_series = df.loc[mask, spec.color_field]
        if pd.api.types.is_numeric_dtype(c_series):
            pal = resolve_palette_name(spec.palette if spec.palette != "OkabeIto" else "viridis")
            cmap = matplotlib_colormap(pal)
            sc = ax.scatter(x, y, c=c_series.to_numpy(dtype=float), cmap=cmap, s=8, alpha=0.8)
            fig.colorbar(sc, ax=ax, label=spec.color_field)
        else:
            cats = sorted(c_series.astype(str).unique())
            for i, cat in enumerate(cats):
                sub = c_series.astype(str).to_numpy() == cat
                ax.scatter(
                    x[sub],
                    y[sub],
                    c=OKABE_ITO[i % len(OKABE_ITO)],
                    s=10,
                    alpha=0.8,
                    label=cat if len(cats) <= 12 else None,
                )
            if len(cats) <= 12:
                ax.legend(frameon=False, fontsize=8, loc="upper right")
    else:
        ax.scatter(x, y, c=OKABE_ITO[0], s=8, alpha=0.75)

    if spec.chart_type in ("umap_scatter", "spatial_scatter"):
        ax.set_aspect("equal", adjustable="datalim")
    ax.set_xlabel(spec.x_label or x_col)
    ax.set_ylabel(y_lbl)


def _render_kde_violins(fig: Figure, spec: PlotSpecV2) -> None:
    ax = fig.add_subplot(111)
    profiles = spec.kde_profiles
    for idx, prof in enumerate(profiles):
        dens = np.asarray(prof.density, dtype=float)
        peak = float(dens.max()) if dens.size and dens.max() > 0 else 1.0
        half_w = 0.38 * (dens / peak)
        y = np.asarray(prof.grid_y, dtype=float)
        color = OKABE_ITO[idx % len(OKABE_ITO)]
        ax.fill_betweenx(y, idx - half_w, idx + half_w, color=color, alpha=0.55, linewidth=0.8)
        ax.plot([idx, idx], [prof.q1, prof.q3], color="#111111", linewidth=2.5)
        ax.scatter([idx], [prof.median], color="#ffffff", edgecolor="#111111", s=22, zorder=4)
    ax.set_xticks(range(len(profiles)))
    ax.set_xticklabels([p.group for p in profiles], rotation=35, ha="right", fontsize=8)
    ax.set_ylabel(spec.y_label or (spec.y_field or "Expression"))


def export_publication_figure(
    spec: PlotSpecV2,
    *,
    output_path: Path,
    fmt: ExportFormat = "png",
    data: Path | pd.DataFrame | None = None,
    dpi: int = 300,
) -> dict[str, Any]:
    """Export a deterministic SVG/PDF/PNG figure with compact SHA-256 provenance sidecar."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    df = _load_plot_dataframe(spec, data)

    _configure_axes_rc()
    with matplotlib.rc_context():
        fig = Figure(figsize=(7.2, 4.8), dpi=dpi)
        if spec.chart_type == "violin_kde":
            _render_kde_violins(fig, spec)
        elif not df.empty:
            _render_volcano_or_scatter(fig, spec, df)
        else:
            ax = fig.add_subplot(111)
            ax.text(0.5, 0.5, "No plot rows available", ha="center", va="center")

        hdr = spec.epistemic_header
        subtitle = (
            f"{hdr.evidence_level} | {hdr.epistemic_status} | "
            f"units={hdr.biological_unit_count} | n={hdr.observation_count} | "
            f"universe={hdr.tested_universe_size} | clinical_release_allowed=false"
        )
        fig.suptitle(spec.title, fontsize=11, fontweight="bold")
        fig.text(0.5, 0.915, subtitle, ha="center", fontsize=8, color="#444444")
        fig.tight_layout(rect=(0.0, 0.0, 1.0, 0.89))

        save_kwargs: dict[str, Any] = {"format": fmt}
        if fmt == "png":
            save_kwargs["dpi"] = dpi
            save_kwargs["metadata"] = {"Software": "devharness-v2"}
        elif fmt == "svg":
            save_kwargs["metadata"] = {"Creator": "devharness-v2", "Date": None}
        elif fmt == "pdf":
            save_kwargs["metadata"] = {"Creator": "devharness-v2", "CreationDate": None}
        fig.savefig(out, **save_kwargs)

    fig_sha = sha256_file(out)
    sidecar = {
        "schema_version": "devharness.figure-provenance/2",
        "plot_id": spec.plot_id,
        "format": fmt,
        "figure_sha256": fig_sha,
        "spec_sha256": sha256_json(spec.model_dump(mode="json", exclude={"inline_rows"})),
        "data_artifact_sha256": spec.data_artifact_sha256,
        "epistemic_header": spec.epistemic_header.model_dump(mode="json"),
        "clinical_release_allowed": False,
    }
    sidecar_path = out.with_suffix(out.suffix + ".provenance.json")
    sidecar_path.write_bytes(canonical_json_bytes(sidecar))
    return {
        "output_path": str(out),
        "sidecar_path": str(sidecar_path),
        "figure_sha256": fig_sha,
        "format": fmt,
        "clinical_release_allowed": False,
    }
