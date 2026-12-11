"""Single deterministic Matplotlib/Cairo publication figure exporter (SVG, PDF, PNG)."""

from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Literal

import matplotlib
import numpy as np
import pandas as pd
import pyarrow.ipc as pa_ipc
import pyarrow.parquet as pq

matplotlib.use("Agg")
from matplotlib.figure import Figure
from matplotlib.image import imread
from matplotlib.transforms import Affine2D

from devharness.bio.viz.palettes import (
    OKABE_ITO,
    diverging_bounds,
    matplotlib_colormap,
    resolve_continuous_palette,
)
from devharness.bio.viz.plot_spec import (
    KdeViolinProfile,
    PlotSpecV2,
    compute_kde_violin_profiles,
    natural_sort_key,
)
from devharness.bio.viz.plotly_builder import build_plotly_figure
from devharness.custody.canonical import (
    canonical_json_bytes,
    sha256_file,
    sha256_json,
)

ExportFormat = Literal["png", "svg", "pdf"]
_EXPORT_LOCK = threading.Lock()


def _configure_axes_rc(plot_id: str) -> None:
    matplotlib.rcParams["svg.fonttype"] = "none"
    matplotlib.rcParams["svg.hashsalt"] = plot_id
    matplotlib.rcParams["pdf.fonttype"] = 42
    matplotlib.rcParams["text.usetex"] = False
    matplotlib.rcParams["text.parse_math"] = False
    matplotlib.rcParams["axes.spines.top"] = False
    matplotlib.rcParams["axes.spines.right"] = False
    matplotlib.rcParams["font.size"] = 10


def _read_arrow_ipc(path: Path) -> pd.DataFrame:
    try:
        with pa_ipc.open_file(path) as reader:
            return reader.read_all().to_pandas()
    except Exception:
        with pa_ipc.open_stream(path) as reader:
            return reader.read_all().to_pandas()


def _load_plot_dataframe(
    spec: PlotSpecV2,
    data: Path | pd.DataFrame | None,
    *,
    verify_data_sha256: bool = True,
) -> pd.DataFrame:
    if isinstance(data, pd.DataFrame):
        return data
    if data is not None:
        p = Path(data)
        if verify_data_sha256:
            actual = sha256_file(p)
            if actual != spec.data_artifact_sha256:
                raise ValueError(
                    f"Data artifact SHA-256 mismatch for {p}: "
                    f"expected {spec.data_artifact_sha256}, got {actual}"
                )
        lower = p.name.lower()
        if lower.endswith((".parquet", ".pq")):
            return pq.read_table(p).to_pandas()
        if lower.endswith((".arrow", ".ipc")):
            return _read_arrow_ipc(p)
        if lower.endswith(".tsv"):
            return pd.read_csv(p, sep="\t")
        if lower.endswith(".csv"):
            return pd.read_csv(p)
        raise ValueError(f"Unsupported plot data file format: {p.name}")
    if spec.inline_rows:
        return pd.DataFrame([dict(r) for r in spec.inline_rows])
    return pd.DataFrame()


def _pick_col(df: pd.DataFrame, preferred: str | None, fallbacks: tuple[str, ...]) -> str:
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


def _render_spatial_underlay(ax: Any, spec: PlotSpecV2, spatial_image_path: Path | None) -> None:
    if spec.spatial_image is None:
        return
    if spatial_image_path is None:
        raise ValueError("PlotSpecV2.spatial_image requires spatial_image_path")
    img_path = Path(spatial_image_path)
    actual_sha = sha256_file(img_path)
    if actual_sha != spec.spatial_image.image_sha256:
        raise ValueError(
            f"Spatial image SHA-256 mismatch for {img_path}: "
            f"expected {spec.spatial_image.image_sha256}, got {actual_sha}"
        )
    arr = imread(str(img_path))
    if (
        arr.ndim < 2
        or int(arr.shape[1]) != spec.spatial_image.width
        or int(arr.shape[0]) != spec.spatial_image.height
    ):
        actual_w = int(arr.shape[1]) if arr.ndim >= 2 else 0
        actual_h = int(arr.shape[0]) if arr.ndim >= 1 else 0
        raise ValueError(
            f"Spatial image dimensions ({actual_w}, {actual_h}) do not match registration "
            f"({spec.spatial_image.width}, {spec.spatial_image.height})"
        )
    a, b, c, d, e, f = spec.spatial_image.pixel_to_data
    w = float(spec.spatial_image.width)
    h = float(spec.spatial_image.height)
    tx = Affine2D.from_values(a, d, b, e, c, f) + ax.transData
    im = ax.imshow(arr, origin="lower", extent=(0.0, w, 0.0, h), alpha=0.65, zorder=0)
    im.set_transform(tx)
    corners = np.array(
        [
            [c, f],
            [a * w + c, d * w + f],
            [b * h + c, e * h + f],
            [a * w + b * h + c, d * w + e * h + f],
        ],
        dtype=float,
    )
    ax.update_datalim(corners)


def _render_volcano_or_scatter(
    fig: Figure,
    spec: PlotSpecV2,
    df: pd.DataFrame,
    *,
    spatial_image_path: Path | None = None,
) -> None:
    ax = fig.add_subplot(111)
    if spec.chart_type == "spatial_scatter":
        _render_spatial_underlay(ax, spec, spatial_image_path)
    if spec.chart_type == "ma":
        x_col = _pick_col(df, spec.x_field, ("base_mean", "mean_expr", "mean", "ave_expr"))
        y_col = _pick_col(df, spec.y_field, ("effect", "log2FoldChange", "logfc"))
    elif spec.chart_type == "umap_scatter":
        x_col = _pick_col(df, spec.x_field, ("umap_1", "UMAP_1", "x"))
        y_col = _pick_col(df, spec.y_field, ("umap_2", "UMAP_2", "y"))
    elif spec.chart_type == "spatial_scatter":
        x_col = _pick_col(df, spec.x_field, ("x", "coord_x", "spatial_1"))
        y_col = _pick_col(df, spec.y_field, ("y", "coord_y", "spatial_2"))
    else:
        x_col = _pick_col(df, spec.x_field, ("effect", "log2FoldChange", "logfc"))
        y_col = _pick_col(df, spec.y_field, ("neg_log10_p", "p_value", "pvalue", "q_value"))

    x = pd.to_numeric(df[x_col], errors="coerce").to_numpy(dtype=float)
    y_raw = pd.to_numeric(df[y_col], errors="coerce").to_numpy(dtype=float)
    if spec.chart_type == "volcano" and y_col in ("p_value", "pvalue", "pval", "q_value", "qvalue"):
        y = np.full_like(y_raw, np.nan, dtype=float)
        valid_p = np.isfinite(y_raw) & (y_raw > 0.0) & (y_raw <= 1.0)
        y[valid_p] = -np.log10(np.maximum(y_raw[valid_p], 1e-300))
        sym = "q" if y_col.startswith("q") else "p"
        y_lbl = spec.y_label or f"-log10({sym})"
    else:
        y = y_raw
        y_lbl = spec.y_label or y_col
    mask = np.isfinite(x) & np.isfinite(y)
    x_fin, y_fin = x[mask], y[mask]

    if spec.color_field and spec.color_field in df.columns:
        c_series = df.loc[mask, spec.color_field]
        if pd.api.types.is_numeric_dtype(c_series) and not pd.api.types.is_bool_dtype(c_series):
            c_vals = pd.to_numeric(c_series, errors="coerce").to_numpy(dtype=float)
            pal = resolve_continuous_palette(spec.palette, default="viridis")
            cmap = matplotlib_colormap(pal)
            sc = ax.scatter(x_fin, y_fin, c=c_vals, cmap=cmap, s=8, alpha=0.8)
            fig.colorbar(sc, ax=ax, label=spec.color_field)
        else:
            cats = sorted(c_series.astype(str).unique())
            cat_arr = c_series.astype(str).to_numpy()
            for i, cat in enumerate(cats):
                sub = cat_arr == cat
                ax.scatter(
                    x_fin[sub],
                    y_fin[sub],
                    c=OKABE_ITO[i % len(OKABE_ITO)],
                    s=10,
                    alpha=0.8,
                    label=cat if len(cats) <= 12 else None,
                )
            if 0 < len(cats) <= 12:
                ax.legend(frameon=False, fontsize=8, loc="upper right")
    else:
        ax.scatter(x_fin, y_fin, c=OKABE_ITO[0], s=8, alpha=0.75)

    if spec.chart_type == "ma":
        ax.axhline(0.0, color="#666666", linestyle="--", linewidth=0.9)
    elif spec.chart_type == "volcano":
        ax.axvline(0.0, color="#888888", linestyle=":", linewidth=0.8)
    elif spec.chart_type in ("umap_scatter", "spatial_scatter"):
        ax.set_aspect("equal", adjustable="datalim")
    ax.set_xlabel(spec.x_label or x_col)
    ax.set_ylabel(y_lbl)


def _render_kde_violins(fig: Figure, spec: PlotSpecV2, df: pd.DataFrame) -> None:
    ax = fig.add_subplot(111)
    profiles: tuple[KdeViolinProfile, ...] = spec.kde_profiles
    if not profiles and not df.empty:
        grp_col = _pick_col(df, spec.group_field, ("group", "cluster", "cell_type"))
        val_col = _pick_col(df, spec.y_field, ("value", "expression", "effect", "score"))
        try:
            profiles = compute_kde_violin_profiles(df, group_col=grp_col, value_col=val_col)
        except ValueError as exc:
            if "No valid groups found for KDE violin profiles" not in str(exc):
                raise
            profiles = ()
    if not profiles:
        ax.text(0.5, 0.5, "No KDE violin profiles available", ha="center", va="center")
        return
    for idx, prof in enumerate(profiles):
        dens = np.asarray(prof.density, dtype=float)
        peak = float(dens.max()) if dens.size and float(dens.max()) > 0.0 else 1.0
        half_w = 0.38 * (dens / peak)
        y = np.asarray(prof.grid_y, dtype=float)
        color = OKABE_ITO[idx % len(OKABE_ITO)]
        ax.fill_betweenx(y, idx - half_w, idx + half_w, color=color, alpha=0.55, linewidth=0.8)
        ax.plot([idx, idx], [prof.q1, prof.q3], color="#111111", linewidth=2.5)
        ax.scatter([idx], [prof.median], color="#ffffff", edgecolor="#111111", s=22, zorder=4)
    ax.set_xticks(range(len(profiles)))
    ax.set_xticklabels([p.group for p in profiles], rotation=35, ha="right", fontsize=8)
    ax.set_ylabel(spec.y_label or (spec.y_field or "Expression"))


def _render_dotplot(fig: Figure, spec: PlotSpecV2, df: pd.DataFrame) -> None:
    ax = fig.add_subplot(111)
    feat_col = _pick_col(df, spec.feature_field, ("feature", "gene", "gene_symbol", "feature_id"))
    grp_col = _pick_col(df, spec.group_field, ("group", "cluster", "cell_type"))
    val_col = _pick_col(
        df,
        spec.color_field or spec.x_field or spec.y_field,
        ("mean_expr", "effect", "value", "score"),
    )
    size_col: str | None = None
    for cand in ("pct_expressed", "fraction", "pct", "prop_expressed"):
        if cand in df.columns:
            size_col = cand
            break

    features = sorted(df[feat_col].astype(str).unique())
    groups = sorted(df[grp_col].astype(str).unique())
    feat_idx = {f: i for i, f in enumerate(features)}
    grp_idx = {g: i for i, g in enumerate(groups)}

    xs = df[grp_col].astype(str).map(grp_idx).to_numpy(dtype=float)
    ys = df[feat_col].astype(str).map(feat_idx).to_numpy(dtype=float)
    c_vals = pd.to_numeric(df[val_col], errors="coerce").to_numpy(dtype=float)
    if size_col is not None:
        raw_s = pd.to_numeric(df[size_col], errors="coerce").fillna(0.0).to_numpy(dtype=float)
        if np.nanmax(raw_s) > 1.0:
            raw_s = raw_s / 100.0
        sizes = 20.0 + 180.0 * np.clip(raw_s, 0.0, 1.0)
    else:
        sizes = np.full(len(df), 80.0, dtype=float)

    mask = np.isfinite(xs) & np.isfinite(ys) & np.isfinite(c_vals)
    pal = resolve_continuous_palette(spec.palette, default="viridis")
    sc = ax.scatter(
        xs[mask],
        ys[mask],
        s=sizes[mask],
        c=c_vals[mask],
        cmap=matplotlib_colormap(pal),
        edgecolor="#222222",
        linewidth=0.4,
    )
    fig.colorbar(sc, ax=ax, label=val_col)
    ax.set_xticks(range(len(groups)))
    ax.set_xticklabels(groups, rotation=35, ha="right", fontsize=8)
    ax.set_yticks(range(len(features)))
    ax.set_yticklabels(features, fontsize=8)
    ax.set_xlabel(spec.x_label or grp_col)
    ax.set_ylabel(spec.y_label or feat_col)


def _render_heatmap(fig: Figure, spec: PlotSpecV2, df: pd.DataFrame) -> None:
    ax = fig.add_subplot(111)
    feat_col = spec.feature_field or next(
        (c for c in ("feature_id", "feature", "gene", "gene_symbol") if c in df.columns),
        None,
    )
    grp_col = spec.group_field or ("group" if "group" in df.columns else None)
    val_col = spec.color_field or spec.y_field or spec.x_field

    if feat_col and grp_col and feat_col in df.columns and grp_col in df.columns:
        v_col = _pick_col(df, val_col, ("value", "effect", "mean_expr", "score"))
        piv = df.pivot_table(index=feat_col, columns=grp_col, values=v_col, aggfunc="mean")
        row_labels = [str(r) for r in piv.index]
        col_labels = [str(c) for c in piv.columns]
        mat = piv.to_numpy(dtype=float)
    else:
        num_cols = [
            c
            for c in df.columns
            if pd.api.types.is_numeric_dtype(df[c]) and not pd.api.types.is_bool_dtype(df[c])
        ]
        if not num_cols:
            raise ValueError("Heatmap requires numeric columns or (feature, group, value) rows")
        label_col = next(
            (c for c in ("feature_id", "feature", "gene", "gene_symbol", "id") if c in df.columns),
            None,
        )
        row_labels = (
            [str(v) for v in df[label_col]]
            if label_col is not None
            else [str(i) for i in range(len(df))]
        )
        col_labels = (
            sorted([str(c) for c in num_cols], key=natural_sort_key)
            if spec.sort_x != "as_is"
            else [str(c) for c in num_cols]
        )
        mat = df[col_labels].to_numpy(dtype=float)

    finite = mat[np.isfinite(mat)]
    if finite.size and float(np.min(finite)) < 0.0 < float(np.max(finite)):
        db = diverging_bounds(finite.tolist())
        vmin, vmax = float(db["zmin"]), float(db["zmax"])
        pal = resolve_continuous_palette(spec.palette, default="coolwarm")
    else:
        vmin = float(np.min(finite)) if finite.size else 0.0
        vmax = float(np.max(finite)) if finite.size else 1.0
        pal = resolve_continuous_palette(spec.palette, default="viridis")

    im = ax.imshow(mat, aspect="auto", cmap=matplotlib_colormap(pal), vmin=vmin, vmax=vmax)
    fig.colorbar(im, ax=ax, label=val_col or "Value")
    if len(row_labels) <= 18 and len(col_labels) <= 10:
        span = max(vmax - vmin, 1e-9)
        for ri in range(mat.shape[0]):
            for ci in range(mat.shape[1]):
                val = float(mat[ri, ci])
                if not np.isfinite(val):
                    continue
                norm_v = (val - vmin) / span
                txt_color = "#ffffff" if (norm_v < 0.35 or norm_v > 0.78) else "#111111"
                ax.text(ci, ri, f"{val:.1f}", ha="center", va="center", fontsize=7, color=txt_color)
    ax.set_xticks(range(len(col_labels)))
    ax.set_xticklabels(col_labels, rotation=35, ha="right", fontsize=8)
    ax.set_yticks(range(len(row_labels)))
    ax.set_yticklabels(row_labels, fontsize=8)
    ax.set_xlabel(spec.x_label or (grp_col or ""))
    ax.set_ylabel(spec.y_label or (feat_col or ""))


def _wide_cols(df: pd.DataFrame) -> tuple[str | None, list[str]]:
    non_num = [str(c) for c in df.columns if not pd.api.types.is_numeric_dtype(df[c])]
    label_col = next(
        (c for c in ("feature_id", "feature", "gene", "program", "stage", "group") if c in non_num),
        non_num[0] if non_num else None,
    )
    num_cols = [
        str(c)
        for c in df.columns
        if c != label_col
        and pd.api.types.is_numeric_dtype(df[c])
        and not pd.api.types.is_bool_dtype(df[c])
    ]
    return label_col, num_cols


def _render_line(fig: Figure, spec: PlotSpecV2, df: pd.DataFrame) -> None:
    ax = fig.add_subplot(111)
    label_col, num_cols = _wide_cols(df)
    if (
        spec.x_field is None
        and spec.y_field is None
        and label_col is not None
        and len(num_cols) >= 2
    ):
        x_cats = (
            sorted(num_cols, key=natural_sort_key) if spec.sort_x != "as_is" else list(num_cols)
        )
        xs = np.arange(len(x_cats), dtype=float)
        for idx, (_, row) in enumerate(df.iterrows()):
            ys = pd.to_numeric(pd.Series([row[c] for c in x_cats]), errors="coerce").to_numpy(
                dtype=float
            )
            ax.plot(
                xs,
                ys,
                marker="o",
                linewidth=2.0,
                color=OKABE_ITO[idx % len(OKABE_ITO)],
                label=str(row[label_col]),
            )
        ax.set_xticks(xs)
        ax.set_xticklabels(x_cats, fontsize=8)
        ax.set_xlabel(spec.x_label or "Stage")
        ax.set_ylabel(spec.y_label or "Value")
        if 0 < len(df) <= 12:
            ax.legend(frameon=False, fontsize=8, loc="best")
        return

    x_col = _pick_col(df, spec.x_field, ("stage", "age", "time", "x", str(df.columns[0])))
    y_col = _pick_col(
        df,
        spec.y_field,
        tuple(c for c in num_cols if c != x_col) or (str(df.columns[-1]),),
    )
    grp_col = spec.group_field or spec.color_field or spec.feature_field
    x_is_num = pd.api.types.is_numeric_dtype(df[x_col]) and not pd.api.types.is_bool_dtype(
        df[x_col]
    )
    if x_is_num:
        x_cats = []
    else:
        raw_cats = list(dict.fromkeys(df[x_col].astype(str).tolist()))
        x_cats = sorted(raw_cats, key=natural_sort_key) if spec.sort_x != "as_is" else raw_cats
        cat_pos = {c: i for i, c in enumerate(x_cats)}
    if grp_col and grp_col in df.columns:
        groups = sorted(df[grp_col].astype(str).unique().tolist(), key=natural_sort_key)
        for idx, gname in enumerate(groups):
            sub = df.loc[df[grp_col].astype(str) == gname]
            xs_arr = (
                pd.to_numeric(sub[x_col], errors="coerce").to_numpy(dtype=float)
                if x_is_num
                else np.asarray([cat_pos[s] for s in sub[x_col].astype(str)], dtype=float)
            )
            ys_arr = pd.to_numeric(sub[y_col], errors="coerce").to_numpy(dtype=float)
            order = np.argsort(xs_arr)
            ax.plot(
                xs_arr[order],
                ys_arr[order],
                marker="o",
                linewidth=2.0,
                color=OKABE_ITO[idx % len(OKABE_ITO)],
                label=gname if len(groups) <= 12 else None,
            )
        if 0 < len(groups) <= 12:
            ax.legend(frameon=False, fontsize=8, loc="best")
    else:
        xs_arr = (
            pd.to_numeric(df[x_col], errors="coerce").to_numpy(dtype=float)
            if x_is_num
            else np.asarray([cat_pos[s] for s in df[x_col].astype(str)], dtype=float)
        )
        ys_arr = pd.to_numeric(df[y_col], errors="coerce").to_numpy(dtype=float)
        order = np.argsort(xs_arr)
        ax.plot(xs_arr[order], ys_arr[order], marker="o", linewidth=2.0, color=OKABE_ITO[0])
    if x_cats:
        ax.set_xticks(range(len(x_cats)))
        ax.set_xticklabels(x_cats, rotation=30, ha="right", fontsize=8)
    ax.set_xlabel(spec.x_label or x_col)
    ax.set_ylabel(spec.y_label or y_col)


def _render_bar_or_grouped(fig: Figure, spec: PlotSpecV2, df: pd.DataFrame) -> None:
    ax = fig.add_subplot(111)
    label_col, num_cols = _wide_cols(df)
    if (
        spec.chart_type == "grouped_bar"
        and spec.x_field is None
        and spec.y_field is None
        and label_col is not None
        and len(num_cols) >= 2
    ):
        cats = df[label_col].astype(str).tolist()
        xs = np.arange(len(cats), dtype=float)
        n_ser = len(num_cols)
        width = 0.78 / max(1, n_ser)
        for idx, col in enumerate(num_cols):
            vals = pd.to_numeric(df[col], errors="coerce").fillna(0.0).to_numpy(dtype=float)
            offset = (idx - (n_ser - 1) / 2.0) * width
            ax.bar(xs + offset, vals, width=width, color=OKABE_ITO[idx % len(OKABE_ITO)], label=col)
        ax.axhline(0.0, color="#666666", linewidth=0.8)
        ax.set_xticks(xs)
        ax.set_xticklabels(cats, rotation=30, ha="right", fontsize=8)
        ax.set_xlabel(spec.x_label or label_col)
        ax.set_ylabel(spec.y_label or "Value")
        ax.legend(frameon=False, fontsize=8, loc="best")
        return

    x_col = _pick_col(df, spec.x_field, (label_col or str(df.columns[0]),))
    y_col = _pick_col(
        df,
        spec.y_field,
        tuple(c for c in num_cols if c != x_col) or (str(df.columns[-1]),),
    )
    grp_col = spec.group_field or spec.color_field
    raw_cats = list(dict.fromkeys(df[x_col].astype(str).tolist()))
    cats = sorted(raw_cats, key=natural_sort_key) if spec.sort_x != "as_is" else raw_cats
    xs = np.arange(len(cats), dtype=float)
    if grp_col and grp_col in df.columns and grp_col != x_col:
        groups = sorted(df[grp_col].astype(str).unique().tolist(), key=natural_sort_key)
        width = 0.78 / max(1, len(groups))
        for idx, gname in enumerate(groups):
            sub = df.loc[df[grp_col].astype(str) == gname]
            val_map = {
                str(r[x_col]): float(pd.to_numeric(r[y_col], errors="coerce"))
                for _, r in sub.iterrows()
                if pd.notna(pd.to_numeric(r[y_col], errors="coerce"))
            }
            vals = np.asarray([val_map.get(c, 0.0) for c in cats], dtype=float)
            offset = (idx - (len(groups) - 1) / 2.0) * width
            ax.bar(
                xs + offset,
                vals,
                width=width,
                color=OKABE_ITO[idx % len(OKABE_ITO)],
                label=gname,
            )
        if 0 < len(groups) <= 12:
            ax.legend(frameon=False, fontsize=8, loc="best")
    else:
        val_map = {
            str(r[x_col]): float(pd.to_numeric(r[y_col], errors="coerce"))
            for _, r in df.iterrows()
            if pd.notna(pd.to_numeric(r[y_col], errors="coerce"))
        }
        vals = np.asarray([val_map.get(c, 0.0) for c in cats], dtype=float)
        ax.bar(xs, vals, color=OKABE_ITO[0])
    ax.set_xticks(xs)
    ax.set_xticklabels(cats, rotation=30, ha="right", fontsize=8)
    ax.set_xlabel(spec.x_label or x_col)
    ax.set_ylabel(spec.y_label or y_col)


def _render_box(fig: Figure, spec: PlotSpecV2, df: pd.DataFrame) -> None:
    ax = fig.add_subplot(111)
    grp_col = _pick_col(df, spec.group_field or spec.x_field, ("group", "stage", "cell_type"))
    val_col = _pick_col(df, spec.y_field, ("value", "expression", "effect", "score"))
    raw_cats = list(dict.fromkeys(df[grp_col].astype(str).tolist()))
    cats = sorted(raw_cats, key=natural_sort_key) if spec.sort_x != "as_is" else raw_cats
    series = [
        pd.to_numeric(df.loc[df[grp_col].astype(str) == c, val_col], errors="coerce")
        .dropna()
        .to_numpy(dtype=float)
        for c in cats
    ]
    non_empty = [(c, s) for c, s in zip(cats, series, strict=True) if s.size > 0]
    if not non_empty:
        ax.text(0.5, 0.5, "No boxplot data available", ha="center", va="center")
        return
    ax.boxplot([s for _, s in non_empty], tick_labels=[c for c, _ in non_empty])
    ax.tick_params(axis="x", rotation=30, labelsize=8)
    ax.set_xlabel(spec.x_label or grp_col)
    ax.set_ylabel(spec.y_label or val_col)


def _render_forest_ci(fig: Figure, spec: PlotSpecV2, df: pd.DataFrame) -> None:
    ax = fig.add_subplot(111)
    label_col = _pick_col(
        df,
        spec.y_field or spec.feature_field or spec.group_field,
        ("feature_id", "label", "feature", "gene", "group", "contrast"),
    )
    est_col = _pick_col(df, spec.x_field, ("effect", "estimate", "log2FoldChange", "mean"))
    est = pd.to_numeric(df[est_col], errors="coerce").to_numpy(dtype=float)
    labels = df[label_col].astype(str).tolist()

    lo_col = spec.error_low_field or ("ci_low" if "ci_low" in df.columns else None)
    hi_col = spec.error_high_field or ("ci_high" if "ci_high" in df.columns else None)
    if lo_col and hi_col and lo_col in df.columns and hi_col in df.columns:
        lo = pd.to_numeric(df[lo_col], errors="coerce").to_numpy(dtype=float)
        hi = pd.to_numeric(df[hi_col], errors="coerce").to_numpy(dtype=float)
    elif "se" in df.columns:
        se = pd.to_numeric(df["se"], errors="coerce").to_numpy(dtype=float)
        lo = est - 1.96 * se
        hi = est + 1.96 * se
    else:
        lo = est
        hi = est

    y_pos = np.arange(len(labels), dtype=float)
    valid = np.isfinite(est) & np.isfinite(lo) & np.isfinite(hi)
    xerr = np.vstack(
        [
            np.maximum(0.0, est[valid] - lo[valid]),
            np.maximum(0.0, hi[valid] - est[valid]),
        ]
    )
    ax.errorbar(
        est[valid],
        y_pos[valid],
        xerr=xerr,
        fmt="o",
        color=OKABE_ITO[0],
        ecolor="#222222",
        elinewidth=1.4,
        capsize=3,
    )
    ax.axvline(0.0, color="#666666", linestyle="--", linewidth=0.9)
    ax.set_yticks(y_pos)
    ax.set_yticklabels(labels, fontsize=8)
    ax.invert_yaxis()
    ax.set_xlabel(spec.x_label or est_col)
    ax.set_ylabel(spec.y_label or label_col)


def _format_subtitle(spec: PlotSpecV2) -> str:
    hdr = spec.epistemic_header
    parts = [
        hdr.evidence_level,
        hdr.epistemic_status,
        f"units={hdr.biological_unit_count}",
        f"n={hdr.observation_count}",
        f"universe={hdr.tested_universe_size}",
        f"failed={hdr.n_failed}",
    ]
    if hdr.subsampling_disclosure:
        parts.append(f"subsample={hdr.subsampling_disclosure}")
    if hdr.clipping_disclosure:
        parts.append(f"clip={hdr.clipping_disclosure}")
    parts.append("clinical_release_allowed=false")
    return " | ".join(parts)


def export_publication_figure(
    spec: PlotSpecV2,
    *,
    output_path: Path,
    fmt: ExportFormat = "png",
    data: Path | pd.DataFrame | None = None,
    dpi: int = 300,
    verify_data_sha256: bool = True,
    spatial_image_path: Path | None = None,
) -> dict[str, Any]:
    """Export a deterministic SVG/PDF/PNG figure with compact SHA-256 provenance sidecar."""
    out = Path(output_path)
    out.parent.mkdir(parents=True, exist_ok=True)
    df = _load_plot_dataframe(spec, data, verify_data_sha256=verify_data_sha256)
    if spec.spatial_image is not None and spec.chart_type != "spatial_scatter":
        raise ValueError("spatial_image requires chart_type='spatial_scatter'")

    with _EXPORT_LOCK, matplotlib.rc_context():
        _configure_axes_rc(spec.plot_id)
        fig = Figure(figsize=(7.2, 4.8), dpi=dpi)
        if spec.chart_type == "violin_kde":
            _render_kde_violins(fig, spec, df)
        elif df.empty:
            ax = fig.add_subplot(111)
            ax.text(0.5, 0.5, "No plot rows available", ha="center", va="center")
        elif spec.chart_type in ("volcano", "ma", "umap_scatter", "spatial_scatter", "scatter"):
            _render_volcano_or_scatter(fig, spec, df, spatial_image_path=spatial_image_path)
        elif spec.chart_type == "line":
            _render_line(fig, spec, df)
        elif spec.chart_type in ("bar", "grouped_bar"):
            _render_bar_or_grouped(fig, spec, df)
        elif spec.chart_type == "box":
            _render_box(fig, spec, df)
        elif spec.chart_type == "dotplot":
            _render_dotplot(fig, spec, df)
        elif spec.chart_type == "heatmap":
            _render_heatmap(fig, spec, df)
        elif spec.chart_type == "forest_ci":
            _render_forest_ci(fig, spec, df)
        else:  # pragma: no cover - defensive exhaustiveness
            raise ValueError(f"Unsupported chart_type: {spec.chart_type}")

        fig.suptitle(spec.title, fontsize=11, fontweight="bold")
        fig.text(0.5, 0.915, _format_subtitle(spec), ha="center", fontsize=7.5, color="#444444")
        fig.tight_layout(rect=(0.0, 0.0, 1.0, 0.88))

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
    plotly_spec = build_plotly_figure(spec, df, theme="light")
    plotly_bytes = canonical_json_bytes(plotly_spec)
    plotly_path = out.with_suffix(".plotly.json")
    plotly_path.write_bytes(plotly_bytes)
    plotly_sha = sha256_file(plotly_path)
    provenance_core = {
        "schema_version": "devharness.figure-provenance/2",
        "plot_id": spec.plot_id,
        "title": spec.title,
        "caption": spec.caption,
        "chart_type": spec.chart_type,
        "format": fmt,
        "x_field": spec.x_field,
        "y_field": spec.y_field,
        "group_field": spec.group_field,
        "color_field": spec.color_field,
        "x_label": spec.x_label,
        "y_label": spec.y_label,
        "source_artifact_id": spec.source_artifact_id,
        "figure_sha256": fig_sha,
        "plotly_spec_sha256": plotly_sha,
        "spec_sha256": sha256_json(spec.model_dump(mode="json", exclude={"inline_rows"})),
        "data_artifact_sha256": spec.data_artifact_sha256,
        "spatial_image_sha256": spec.spatial_image.image_sha256 if spec.spatial_image else None,
        "epistemic_header": spec.epistemic_header.model_dump(mode="json"),
        "clinical_release_allowed": False,
    }
    provenance_sha = sha256_json(provenance_core)
    sidecar = {**provenance_core, "provenance_sha256": provenance_sha}
    sidecar_path = out.with_suffix(out.suffix + ".provenance.json")
    sidecar_path.write_bytes(canonical_json_bytes(sidecar))
    return {
        "output_path": str(out),
        "sidecar_path": str(sidecar_path),
        "plotly_path": str(plotly_path),
        "figure_sha256": fig_sha,
        "plotly_sha256": plotly_sha,
        "provenance_sha256": provenance_sha,
        "format": fmt,
        "clinical_release_allowed": False,
    }
