"""Deterministic, validated interactive Plotly figure builder with rich hover tooltips."""

from __future__ import annotations

import html
import math
import re
from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np
import pandas as pd

from devharness.bio.viz.palettes import (
    OKABE_ITO,
    diverging_bounds,
    plotly_colorscale,
    resolve_continuous_palette,
)
from devharness.bio.viz.plot_spec import (
    ChartType,
    EpistemicPlotHeader,
    KdeViolinProfile,
    PlotSpecV2,
    compute_kde_violin_profiles,
    natural_sort_key,
)
from devharness.custody.canonical import canonical_json_bytes, check_finite_json_value

MAX_PLOTLY_BYTES = 4_000_000
MAX_PLOTLY_POINTS = 100_000
MAX_PLOTLY_ANNOTATIONS = 64
MAX_PLOTLY_SHAPES = 64
_WEBGL_THRESHOLD = 5_000

TRIMMED_MODEBAR_REMOVE: tuple[str, ...] = (
    "lasso2d",
    "select2d",
    "toImage",
    "sendChartToCloud",
    "sendDataToCloud",
)

TRIMMED_PLOTLY_CONFIG: dict[str, Any] = {
    "responsive": True,
    "displaylogo": False,
    "displayModeBar": True,
    "scrollZoom": False,
    "showSendToCloud": False,
    "modeBarButtonsToRemove": list(TRIMMED_MODEBAR_REMOVE),
}

_ALLOWED_TRACE_TYPES: frozenset[str] = frozenset(
    {
        "scatter",
        "scattergl",
        "bar",
        "box",
        "violin",
        "heatmap",
        "histogram",
        "histogram2d",
        "contour",
        "table",
    }
)

_SAFE_HOVER_TAG_RE = re.compile(r"</?(?:br\s*/?|extra|b|i|sup|sub)>", re.IGNORECASE)
_DISALLOWED_HTML_TAG_RE = re.compile(r"<(?:/\s*[a-zA-Z]|[a-zA-Z!?])|<!--")
_UNSAFE_URI_RE = re.compile(
    r"\b(?:javascript|vbscript)\s*:"
    r"|\bdata\s*:(?:[a-z0-9.+-]+/[a-z0-9.+-]+|;base64|,)"
    r"|\bblob\s*:\s*(?:https?://|null\b|/)"
    r"|\bon[a-z]+\s*=",
    re.IGNORECASE,
)
_STAGE_LIKE_RE = re.compile(r"^(?:e|d|day|week|wk|t|stage|p)[-_ ]?\d+(?:\.\d+)?$", re.IGNORECASE)

_OKABE_DARK: tuple[str, ...] = (
    "#38bdf8",
    "#fbbf24",
    "#34d399",
    "#f472b6",
    "#60a5fa",
    "#fb923c",
    "#facc15",
    "#e2e8f0",
)

_THEMES: dict[str, dict[str, str]] = {
    "light": {
        "paper": "#ffffff",
        "plot": "#ffffff",
        "ink": "#152c2c",
        "muted": "#475569",
        "grid": "#e2e8f0",
        "zero": "#94a3b8",
        "hover_bg": "#ffffff",
        "hover_border": "#cbd5e1",
    },
    "dark": {
        "paper": "#111827",
        "plot": "#111827",
        "ink": "#f1f5f9",
        "muted": "#94a3b8",
        "grid": "#334155",
        "zero": "#64748b",
        "hover_bg": "#1e293b",
        "hover_border": "#475569",
    },
}

_ALLOWED_LAYOUT_KEYS: frozenset[str] = frozenset(
    {
        "title",
        "xaxis",
        "yaxis",
        "barmode",
        "boxmode",
        "violinmode",
        "bargap",
        "violingap",
        "showlegend",
        "legend",
        "margin",
        "hovermode",
        "hoverlabel",
        "uirevision",
        "annotations",
        "shapes",
        "width",
        "height",
        "autosize",
        "font",
        "paper_bgcolor",
        "plot_bgcolor",
        "colorway",
        "meta",
    }
    | {f"{ax}axis{i}" for ax in ("x", "y") for i in range(2, 13)}
)


def _theme_tokens(theme: str) -> tuple[dict[str, str], tuple[str, ...]]:
    mode = "dark" if str(theme).strip().lower() == "dark" else "light"
    return _THEMES[mode], (_OKABE_DARK if mode == "dark" else OKABE_ITO)


def _esc(text: Any, *, max_len: int = 240) -> str:
    raw = str(text).strip()
    if len(raw) > max_len:
        raw = raw[: max_len - 1] + "…"
    return html.escape(raw, quote=False)


def _humanize_col(col: str) -> str:
    cleaned = col.replace("_", " ").strip()
    if cleaned.lower() in {"feature id", "feature", "gene symbol"}:
        return "Feature"
    if cleaned.lower() == "crude pp":
        return "Crude change (pp)"
    if cleaned.lower() == "matched neuroblast pp":
        return "Matched neuroblast change (pp)"
    if cleaned.lower() == "detected percent":
        return "Detection (%)"
    if cleaned.lower() == "q value":
        return "BH q-value"
    if cleaned.lower() == "p value":
        return "p-value"
    return cleaned[:1].upper() + cleaned[1:] if cleaned else col


def _finite_float_or_none(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        fv = float(val)
    except (TypeError, ValueError):
        return None
    return fv if math.isfinite(fv) else None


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


def _ordered_categories(values: Sequence[Any], *, sort_mode: str = "natural") -> list[str]:
    seen = list(dict.fromkeys(str(v) for v in values))
    if sort_mode == "as_is":
        return seen
    return sorted(seen, key=natural_sort_key)


def _format_epistemic_subtitle(spec: PlotSpecV2) -> str:
    if spec.subtitle:
        return spec.subtitle
    hdr = spec.epistemic_header
    parts = [
        f"{hdr.evidence_level} ({hdr.epistemic_status})",
        f"n={hdr.observation_count}",
    ]
    if hdr.biological_unit_count > 0:
        parts.append(f"units={hdr.biological_unit_count}")
    if hdr.tested_universe_size > 0 and hdr.tested_universe_size != hdr.observation_count:
        parts.append(f"universe={hdr.tested_universe_size}")
    if hdr.n_failed > 0:
        parts.append(f"failed={hdr.n_failed}")
    if hdr.subsampling_disclosure:
        parts.append(f"subsample={hdr.subsampling_disclosure}")
    if hdr.clipping_disclosure:
        parts.append(f"clip={hdr.clipping_disclosure}")
    parts.append("clinical_release_allowed=false")
    return " · ".join(parts)


def _base_layout(
    *,
    title: str,
    subtitle: str,
    theme: str,
    x_title: str = "",
    y_title: str = "",
    height: int = 440,
) -> dict[str, Any]:
    tok, palette = _theme_tokens(theme)
    annotations: list[dict[str, Any]] = []
    if subtitle:
        annotations.append(
            {
                "text": _esc(subtitle, max_len=280),
                "xref": "paper",
                "yref": "paper",
                "x": 0.0,
                "y": 1.15,
                "xanchor": "left",
                "yanchor": "bottom",
                "showarrow": False,
                "font": {"size": 11, "color": tok["muted"]},
            }
        )
    return {
        "title": {
            "text": _esc(title, max_len=180),
            "x": 0.0,
            "xanchor": "left",
            "y": 0.97,
            "yref": "container",
            "yanchor": "top",
            "font": {"size": 15, "color": tok["ink"]},
        },
        "paper_bgcolor": tok["paper"],
        "plot_bgcolor": tok["plot"],
        "font": {
            "family": "system-ui, -apple-system, BlinkMacSystemFont, sans-serif",
            "size": 12,
            "color": tok["ink"],
        },
        "colorway": list(palette),
        "hovermode": "closest",
        "hoverlabel": {
            "bgcolor": tok["hover_bg"],
            "bordercolor": tok["hover_border"],
            "font": {"color": tok["ink"], "size": 12},
        },
        "xaxis": {
            "title": {"text": _esc(x_title, max_len=120)},
            "gridcolor": tok["grid"],
            "zerolinecolor": tok["zero"],
            "automargin": True,
        },
        "yaxis": {
            "title": {"text": _esc(y_title, max_len=120)},
            "gridcolor": tok["grid"],
            "zerolinecolor": tok["zero"],
            "automargin": True,
        },
        "margin": {"l": 68, "r": 28, "t": 108, "b": 60},
        "height": height,
        "autosize": True,
        "annotations": annotations,
        "shapes": [],
        "legend": {
            "orientation": "h",
            "yanchor": "bottom",
            "y": 1.02,
            "xanchor": "center",
            "x": 0.5,
        },
    }


def _extra_hover_rows(
    df_sub: pd.DataFrame, hover_fields: Sequence[str]
) -> tuple[list[list[str]], str]:
    valid_cols = [c for c in hover_fields if c in df_sub.columns][:6]
    if not valid_cols:
        return [], ""
    custom: list[list[str]] = []
    for _, row in df_sub.iterrows():
        entry: list[str] = []
        for col in valid_cols:
            v = row[col]
            fv = _finite_float_or_none(v)
            if fv is not None and not isinstance(v, str):
                entry.append(f"{fv:.4g}")
            else:
                entry.append(_esc("" if pd.isna(v) else v, max_len=80))
        custom.append(entry)
    suffix = "".join(
        f"<br>{_esc(_humanize_col(col), max_len=48)}: %{{customdata[{i}]}}"
        for i, col in enumerate(valid_cols)
    )
    return custom, suffix


def _build_volcano_or_ma(
    spec: PlotSpecV2, df: pd.DataFrame, *, theme: str
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    tok, palette = _theme_tokens(theme)
    is_ma = spec.chart_type == "ma"
    if is_ma:
        x_col = _pick_col(df, spec.x_field, ("base_mean", "mean_expr", "mean", "ave_expr"))
        y_col = _pick_col(df, spec.y_field, ("effect", "log2FoldChange", "logfc"))
    else:
        x_col = _pick_col(df, spec.x_field, ("effect", "log2FoldChange", "logfc"))
        y_col = _pick_col(df, spec.y_field, ("neg_log10_p", "p_value", "pvalue", "q_value"))

    feat_col = spec.feature_field or next(
        (c for c in ("feature_id", "gene", "gene_symbol", "feature") if c in df.columns),
        None,
    )
    x = pd.to_numeric(df[x_col], errors="coerce").to_numpy(dtype=float)
    y_raw = pd.to_numeric(df[y_col], errors="coerce").to_numpy(dtype=float)
    if not is_ma and y_col in ("p_value", "pvalue", "pval", "q_value", "qvalue"):
        y = np.full_like(y_raw, np.nan, dtype=float)
        valid_p = np.isfinite(y_raw) & (y_raw > 0.0) & (y_raw <= 1.0)
        y[valid_p] = -np.log10(np.maximum(y_raw[valid_p], 1e-300))
        sym = "q" if y_col.startswith("q") else "p"
        y_label = spec.y_label or f"-log10({sym})"
    else:
        y = y_raw
        y_label = spec.y_label or _humanize_col(y_col)
    x_label = spec.x_label or _humanize_col(x_col)

    mask = np.isfinite(x) & np.isfinite(y)
    sub = df.loc[mask].copy()
    x_fin = x[mask]
    y_fin = y[mask]
    trace_type = "scattergl" if len(sub) > _WEBGL_THRESHOLD else "scatter"

    labels = (
        [_esc(v, max_len=64) for v in sub[feat_col].astype(str).tolist()]
        if feat_col is not None
        else [f"Row {i + 1}" for i in range(len(sub))]
    )
    q_col = next((c for c in ("q_value", "qvalue", "padj") if c in sub.columns), None)
    p_col = next((c for c in ("p_value", "pvalue", "pval") if c in sub.columns), None)

    traces: list[dict[str, Any]] = []
    if not is_ma and q_col is not None and not spec.color_field:
        q_vals = pd.to_numeric(sub[q_col], errors="coerce").to_numpy(dtype=float)
        groups = [
            ("Up (q <= 0.05)", (q_vals <= 0.05) & (x_fin > 0.0), palette[5]),
            ("Down (q <= 0.05)", (q_vals <= 0.05) & (x_fin < 0.0), palette[0]),
            ("Not significant", ~((q_vals <= 0.05) & (x_fin != 0.0)), tok["muted"]),
        ]
        for gname, gmask, gcolor in groups:
            idxs = np.flatnonzero(gmask)
            if idxs.size == 0:
                continue
            cdata = [
                [
                    labels[i],
                    f"{q_vals[i]:.3e}" if np.isfinite(q_vals[i]) else "n/a",
                    (
                        f"{float(sub.iloc[i][p_col]):.3e}"
                        if p_col is not None
                        and _finite_float_or_none(sub.iloc[i][p_col]) is not None
                        else "n/a"
                    ),
                ]
                for i in idxs
            ]
            traces.append(
                {
                    "type": trace_type,
                    "mode": "markers",
                    "name": gname,
                    "x": [float(x_fin[i]) for i in idxs],
                    "y": [float(y_fin[i]) for i in idxs],
                    "customdata": cdata,
                    "marker": {"color": gcolor, "size": 6, "opacity": 0.82},
                    "hovertemplate": (
                        f"<b>%{{customdata[0]}}</b><br>{_esc(x_label)}: %{{x:.4g}}"
                        f"<br>{_esc(y_label)}: %{{y:.4g}}<br>q-value: %{{customdata[1]}}"
                        "<br>p-value: %{customdata[2]}<extra></extra>"
                    ),
                }
            )
    else:
        extra_cd, extra_tpl = _extra_hover_rows(sub, spec.hover_fields)
        cdata = (
            [[labels[i], *extra_cd[i]] for i in range(len(sub))]
            if extra_cd
            else [[labels[i]] for i in range(len(sub))]
        )
        shifted_tpl = extra_tpl
        if extra_cd:
            shifted_tpl = "".join(
                f"<br>{_esc(_humanize_col(c), max_len=48)}: %{{customdata[{i + 1}]}}"
                for i, c in enumerate([c for c in spec.hover_fields if c in sub.columns][:6])
            )
        traces.append(
            {
                "type": trace_type,
                "mode": "markers",
                "name": _esc(spec.title, max_len=48),
                "x": [float(v) for v in x_fin],
                "y": [float(v) for v in y_fin],
                "customdata": cdata,
                "marker": {"color": palette[0], "size": 6, "opacity": 0.8},
                "hovertemplate": (
                    f"<b>%{{customdata[0]}}</b><br>{_esc(x_label)}: %{{x:.4g}}"
                    f"<br>{_esc(y_label)}: %{{y:.4g}}{shifted_tpl}<extra></extra>"
                ),
            }
        )

    layout = _base_layout(
        title=spec.title,
        subtitle=_format_epistemic_subtitle(spec),
        theme=theme,
        x_title=x_label,
        y_title=y_label,
    )
    if is_ma:
        layout["shapes"].append(
            {
                "type": "line",
                "xref": "paper",
                "x0": 0.0,
                "x1": 1.0,
                "yref": "y",
                "y0": 0.0,
                "y1": 0.0,
                "line": {"color": tok["zero"], "width": 1, "dash": "dash"},
            }
        )
    else:
        layout["shapes"].append(
            {
                "type": "line",
                "xref": "x",
                "x0": 0.0,
                "x1": 0.0,
                "yref": "paper",
                "y0": 0.0,
                "y1": 1.0,
                "line": {"color": tok["zero"], "width": 1, "dash": "dot"},
            }
        )
    return traces, layout


def _build_scatter_or_embedding(
    spec: PlotSpecV2, df: pd.DataFrame, *, theme: str
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    _, palette = _theme_tokens(theme)
    if spec.chart_type == "umap_scatter":
        x_col = _pick_col(df, spec.x_field, ("umap_1", "UMAP_1", "x"))
        y_col = _pick_col(df, spec.y_field, ("umap_2", "UMAP_2", "y"))
    elif spec.chart_type == "spatial_scatter":
        x_col = _pick_col(df, spec.x_field, ("x", "coord_x", "spatial_1"))
        y_col = _pick_col(df, spec.y_field, ("y", "coord_y", "spatial_2"))
    else:
        num_cols = [
            str(c)
            for c in df.columns
            if pd.api.types.is_numeric_dtype(df[c]) and not pd.api.types.is_bool_dtype(df[c])
        ]
        x_col = _pick_col(df, spec.x_field, tuple(num_cols[:1]) or (str(df.columns[0]),))
        rem = tuple(c for c in num_cols if c != x_col)
        y_col = _pick_col(df, spec.y_field, rem[:1] or (x_col,))

    x_is_num = pd.api.types.is_numeric_dtype(df[x_col]) and not pd.api.types.is_bool_dtype(
        df[x_col]
    )
    y_num = pd.to_numeric(df[y_col], errors="coerce").to_numpy(dtype=float)
    if x_is_num:
        x_num = pd.to_numeric(df[x_col], errors="coerce").to_numpy(dtype=float)
        mask = np.isfinite(x_num) & np.isfinite(y_num)
    else:
        mask = np.isfinite(y_num)
    sub = df.loc[mask].copy()
    x_label = spec.x_label or _humanize_col(x_col)
    y_label = spec.y_label or _humanize_col(y_col)
    trace_type = "scattergl" if len(sub) > _WEBGL_THRESHOLD else "scatter"

    color_col = spec.color_field or spec.group_field
    traces: list[dict[str, Any]] = []
    if color_col and color_col in sub.columns:
        c_series = sub[color_col]
        if pd.api.types.is_numeric_dtype(c_series) and not pd.api.types.is_bool_dtype(c_series):
            c_vals = pd.to_numeric(c_series, errors="coerce").to_numpy(dtype=float)
            fin = np.isfinite(c_vals)
            sub_f = sub.loc[fin]
            xs = (
                pd.to_numeric(sub_f[x_col], errors="coerce").astype(float).tolist()
                if x_is_num
                else [_esc(v, max_len=120) for v in sub_f[x_col].astype(str).tolist()]
            )
            ys = pd.to_numeric(sub_f[y_col], errors="coerce").astype(float).tolist()
            pal = resolve_continuous_palette(spec.palette, default="viridis")
            traces.append(
                {
                    "type": trace_type,
                    "mode": "markers",
                    "name": _esc(_humanize_col(color_col), max_len=48),
                    "x": xs,
                    "y": ys,
                    "marker": {
                        "color": [float(v) for v in c_vals[fin]],
                        "colorscale": plotly_colorscale(pal),
                        "showscale": True,
                        "colorbar": {"title": {"text": _esc(_humanize_col(color_col), max_len=48)}},
                        "size": 7,
                        "opacity": 0.85,
                    },
                    "hovertemplate": (
                        f"{_esc(x_label)}: %{{x}}<br>{_esc(y_label)}: %{{y:.4g}}"
                        f"<br>{_esc(_humanize_col(color_col))}: "
                        "%{marker.color:.4g}<extra></extra>"
                    ),
                }
            )
        else:
            cats = _ordered_categories(c_series.astype(str).tolist(), sort_mode=spec.sort_x)
            for idx, cat in enumerate(cats):
                grp = sub.loc[c_series.astype(str) == cat]
                xs = (
                    pd.to_numeric(grp[x_col], errors="coerce").astype(float).tolist()
                    if x_is_num
                    else [_esc(v, max_len=120) for v in grp[x_col].astype(str).tolist()]
                )
                ys = pd.to_numeric(grp[y_col], errors="coerce").astype(float).tolist()
                cd, extra_tpl = _extra_hover_rows(grp, spec.hover_fields)
                trace: dict[str, Any] = {
                    "type": trace_type,
                    "mode": "markers",
                    "name": _esc(cat, max_len=64),
                    "x": xs,
                    "y": ys,
                    "marker": {
                        "color": palette[idx % len(palette)],
                        "size": 7,
                        "opacity": 0.84,
                    },
                    "hovertemplate": (
                        f"<b>{_esc(cat, max_len=64)}</b><br>{_esc(x_label)}: %{{x}}"
                        f"<br>{_esc(y_label)}: %{{y:.4g}}{extra_tpl}<extra></extra>"
                    ),
                }
                if cd:
                    trace["customdata"] = cd
                traces.append(trace)
    else:
        xs = (
            pd.to_numeric(sub[x_col], errors="coerce").astype(float).tolist()
            if x_is_num
            else [_esc(v, max_len=120) for v in sub[x_col].astype(str).tolist()]
        )
        ys = pd.to_numeric(sub[y_col], errors="coerce").astype(float).tolist()
        cd, extra_tpl = _extra_hover_rows(sub, spec.hover_fields)
        trace = {
            "type": trace_type,
            "mode": "markers",
            "name": _esc(spec.title, max_len=48),
            "x": xs,
            "y": ys,
            "marker": {"color": palette[0], "size": 7, "opacity": 0.82},
            "hovertemplate": (
                f"{_esc(x_label)}: %{{x}}<br>{_esc(y_label)}: %{{y:.4g}}{extra_tpl}<extra></extra>"
            ),
        }
        if cd:
            trace["customdata"] = cd
        traces.append(trace)

    layout = _base_layout(
        title=spec.title,
        subtitle=_format_epistemic_subtitle(spec),
        theme=theme,
        x_title=x_label,
        y_title=y_label,
    )
    if not x_is_num:
        cats_x = [
            _esc(c, max_len=120)
            for c in _ordered_categories(sub[x_col].astype(str).tolist(), sort_mode=spec.sort_x)
        ]
        layout["xaxis"].update(type="category", categoryorder="array", categoryarray=cats_x)
    if spec.chart_type in ("umap_scatter", "spatial_scatter"):
        layout["yaxis"].update(scaleanchor="x", scaleratio=1)
    return traces, layout


def _wide_matrix_columns(df: pd.DataFrame) -> tuple[str | None, list[str]]:
    label_col = next(
        (
            str(c)
            for c in (
                "feature_id",
                "feature",
                "gene",
                "gene_symbol",
                "program",
                "stage",
                "group",
                "label",
            )
            if c in df.columns and not pd.api.types.is_numeric_dtype(df[c])
        ),
        None,
    )
    if label_col is None:
        non_num = [str(c) for c in df.columns if not pd.api.types.is_numeric_dtype(df[c])]
        label_col = non_num[0] if non_num else None
    num_cols = [
        str(c)
        for c in df.columns
        if c != label_col
        and pd.api.types.is_numeric_dtype(df[c])
        and not pd.api.types.is_bool_dtype(df[c])
    ]
    return label_col, num_cols


def _build_line(
    spec: PlotSpecV2, df: pd.DataFrame, *, theme: str
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    _, palette = _theme_tokens(theme)
    traces: list[dict[str, Any]] = []
    markers = ("circle", "square", "diamond", "triangle-up", "cross", "x")
    label_col, num_cols = _wide_matrix_columns(df)

    # Wide format: rows are series (programs/genes) and numeric columns are stages/conditions.
    if (
        spec.x_field is None
        and spec.y_field is None
        and label_col is not None
        and len(num_cols) >= 2
    ):
        x_cats_raw = _ordered_categories(num_cols, sort_mode=spec.sort_x)
        x_cats = [_esc(c, max_len=120) for c in x_cats_raw]
        for idx, (_, row) in enumerate(df.iterrows()):
            sname = str(row[label_col])
            ys = [_finite_float_or_none(row[c]) for c in x_cats_raw]
            traces.append(
                {
                    "type": "scatter",
                    "mode": "lines+markers",
                    "name": _esc(sname, max_len=64),
                    "x": x_cats,
                    "y": ys,
                    "line": {"color": palette[idx % len(palette)], "width": 2.6},
                    "marker": {
                        "color": palette[idx % len(palette)],
                        "symbol": markers[idx % len(markers)],
                        "size": 8,
                    },
                    "hovertemplate": (
                        f"<b>{_esc(sname, max_len=64)}</b><br>"
                        f"{_esc(spec.x_label or 'Stage')}: %{{x}}<br>"
                        f"{_esc(spec.y_label or 'Value')}: %{{y:.4g}}<extra></extra>"
                    ),
                }
            )
        layout = _base_layout(
            title=spec.title,
            subtitle=_format_epistemic_subtitle(spec),
            theme=theme,
            x_title=spec.x_label or "Stage",
            y_title=spec.y_label or "Value",
        )
        layout["xaxis"].update(type="category", categoryorder="array", categoryarray=x_cats)
        return traces, layout

    x_col = _pick_col(df, spec.x_field, ("stage", "age", "time", "x", str(df.columns[0])))
    y_col = _pick_col(
        df,
        spec.y_field,
        tuple(c for c in num_cols if c != x_col) or (str(df.columns[-1]),),
    )
    grp_col = spec.group_field or spec.color_field or spec.feature_field
    x_label = spec.x_label or _humanize_col(x_col)
    y_label = spec.y_label or _humanize_col(y_col)
    x_is_num = pd.api.types.is_numeric_dtype(df[x_col]) and not pd.api.types.is_bool_dtype(
        df[x_col]
    )

    if grp_col and grp_col in df.columns:
        groups = _ordered_categories(df[grp_col].astype(str).tolist(), sort_mode=spec.sort_x)
        x_order = (
            None
            if x_is_num
            else [
                _esc(c, max_len=120)
                for c in _ordered_categories(df[x_col].astype(str).tolist(), sort_mode=spec.sort_x)
            ]
        )
        for idx, gname in enumerate(groups):
            sub = df.loc[df[grp_col].astype(str) == gname].copy()
            if x_is_num:
                sub = sub.sort_values(by=x_col)
            elif spec.sort_x != "as_is":
                sub = sub.iloc[
                    sorted(range(len(sub)), key=lambda i: natural_sort_key(sub[x_col].iloc[i]))
                ]
            xs: list[float | None] | list[str]
            if x_is_num:
                xs = [_finite_float_or_none(v) for v in sub[x_col].tolist()]
            else:
                xs = [_esc(v, max_len=120) for v in sub[x_col].astype(str).tolist()]
            ys = [_finite_float_or_none(v) for v in sub[y_col].tolist()]
            cd, extra_tpl = _extra_hover_rows(sub, spec.hover_fields)
            tr: dict[str, Any] = {
                "type": "scatter",
                "mode": "lines+markers",
                "name": _esc(gname, max_len=64),
                "x": xs,
                "y": ys,
                "line": {"color": palette[idx % len(palette)], "width": 2.6},
                "marker": {
                    "color": palette[idx % len(palette)],
                    "symbol": markers[idx % len(markers)],
                    "size": 8,
                },
                "hovertemplate": (
                    f"<b>{_esc(gname, max_len=64)}</b><br>{_esc(x_label)}: %{{x}}"
                    f"<br>{_esc(y_label)}: %{{y:.4g}}{extra_tpl}<extra></extra>"
                ),
            }
            if cd:
                tr["customdata"] = cd
            traces.append(tr)
    else:
        sub = df.copy()
        if x_is_num:
            sub = sub.sort_values(by=x_col)
            x_order = None
        else:
            x_order = [
                _esc(c, max_len=120)
                for c in _ordered_categories(sub[x_col].astype(str).tolist(), sort_mode=spec.sort_x)
            ]
            if spec.sort_x != "as_is":
                sub = sub.iloc[
                    sorted(range(len(sub)), key=lambda i: natural_sort_key(sub[x_col].iloc[i]))
                ]
        xs_single: list[float | None] | list[str]
        if x_is_num:
            xs_single = [_finite_float_or_none(v) for v in sub[x_col].tolist()]
        else:
            xs_single = [_esc(v, max_len=120) for v in sub[x_col].astype(str).tolist()]
        ys = [_finite_float_or_none(v) for v in sub[y_col].tolist()]
        traces.append(
            {
                "type": "scatter",
                "mode": "lines+markers",
                "name": _esc(y_label, max_len=64),
                "x": xs_single,
                "y": ys,
                "line": {"color": palette[0], "width": 2.6},
                "marker": {"color": palette[0], "size": 8},
                "hovertemplate": (
                    f"{_esc(x_label)}: %{{x}}<br>{_esc(y_label)}: %{{y:.4g}}<extra></extra>"
                ),
            }
        )

    layout = _base_layout(
        title=spec.title,
        subtitle=_format_epistemic_subtitle(spec),
        theme=theme,
        x_title=x_label,
        y_title=y_label,
    )
    if x_order is not None:
        layout["xaxis"].update(type="category", categoryorder="array", categoryarray=x_order)
    return traces, layout


def _build_bar_or_grouped(
    spec: PlotSpecV2, df: pd.DataFrame, *, theme: str
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    tok, palette = _theme_tokens(theme)
    label_col, num_cols = _wide_matrix_columns(df)
    traces: list[dict[str, Any]] = []

    if (
        spec.chart_type == "grouped_bar"
        and spec.x_field is None
        and spec.y_field is None
        and label_col is not None
        and len(num_cols) >= 2
    ):
        cats = [_esc(v, max_len=120) for v in df[label_col].astype(str).tolist()]
        for idx, col in enumerate(num_cols):
            vals = [_finite_float_or_none(v) for v in df[col].tolist()]
            traces.append(
                {
                    "type": "bar",
                    "name": _esc(_humanize_col(col), max_len=64),
                    "x": cats,
                    "y": vals,
                    "marker": {"color": palette[idx % len(palette)]},
                    "hovertemplate": (
                        f"<b>%{{x}}</b><br>{_esc(_humanize_col(col), max_len=64)}: %{{y:.4g}}"
                        "<extra></extra>"
                    ),
                }
            )
        layout = _base_layout(
            title=spec.title,
            subtitle=_format_epistemic_subtitle(spec),
            theme=theme,
            x_title=spec.x_label or _humanize_col(label_col),
            y_title=spec.y_label or "Value",
        )
        layout["barmode"] = "group"
        layout["xaxis"].update(type="category", categoryorder="array", categoryarray=cats)
        if any(v is not None and v < 0 for tr in traces for v in tr["y"]):
            layout["shapes"].append(
                {
                    "type": "line",
                    "xref": "paper",
                    "x0": 0.0,
                    "x1": 1.0,
                    "yref": "y",
                    "y0": 0.0,
                    "y1": 0.0,
                    "line": {"color": tok["zero"], "width": 1},
                }
            )
        return traces, layout

    x_col = _pick_col(df, spec.x_field, (label_col or str(df.columns[0]),))
    y_col = _pick_col(
        df,
        spec.y_field,
        tuple(c for c in num_cols if c != x_col) or (str(df.columns[-1]),),
    )
    grp_col = spec.group_field or spec.color_field
    x_label = spec.x_label or _humanize_col(x_col)
    y_label = spec.y_label or _humanize_col(y_col)
    x_cats = [
        _esc(c, max_len=120)
        for c in _ordered_categories(df[x_col].astype(str).tolist(), sort_mode=spec.sort_x)
    ]

    if grp_col and grp_col in df.columns and grp_col != x_col:
        groups = _ordered_categories(df[grp_col].astype(str).tolist(), sort_mode=spec.sort_x)
        for idx, gname in enumerate(groups):
            sub = df.loc[df[grp_col].astype(str) == gname]
            cd, extra_tpl = _extra_hover_rows(sub, spec.hover_fields)
            tr: dict[str, Any] = {
                "type": "bar",
                "name": _esc(gname, max_len=64),
                "x": [_esc(v, max_len=120) for v in sub[x_col].astype(str).tolist()],
                "y": [_finite_float_or_none(v) for v in sub[y_col].tolist()],
                "marker": {"color": palette[idx % len(palette)]},
                "hovertemplate": (
                    f"<b>{_esc(gname, max_len=64)}</b> · %{{x}}<br>"
                    f"{_esc(y_label)}: %{{y:.4g}}{extra_tpl}<extra></extra>"
                ),
            }
            if cd:
                tr["customdata"] = cd
            traces.append(tr)
    else:
        sub = df.copy()
        if spec.sort_x != "as_is":
            sub = sub.iloc[
                sorted(range(len(sub)), key=lambda i: natural_sort_key(sub[x_col].iloc[i]))
            ]
        cd, extra_tpl = _extra_hover_rows(sub, spec.hover_fields)
        tr = {
            "type": "bar",
            "name": _esc(y_label, max_len=64),
            "x": [_esc(v, max_len=120) for v in sub[x_col].astype(str).tolist()],
            "y": [_finite_float_or_none(v) for v in sub[y_col].tolist()],
            "marker": {"color": palette[0]},
            "hovertemplate": (
                f"<b>%{{x}}</b><br>{_esc(y_label)}: %{{y:.4g}}{extra_tpl}<extra></extra>"
            ),
        }
        if cd:
            tr["customdata"] = cd
        traces.append(tr)

    layout = _base_layout(
        title=spec.title,
        subtitle=_format_epistemic_subtitle(spec),
        theme=theme,
        x_title=x_label,
        y_title=y_label,
    )
    layout["barmode"] = "group"
    layout["xaxis"].update(type="category", categoryorder="array", categoryarray=x_cats)
    return traces, layout


def _build_box(
    spec: PlotSpecV2, df: pd.DataFrame, *, theme: str
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    _, palette = _theme_tokens(theme)
    grp_col = _pick_col(df, spec.group_field or spec.x_field, ("group", "stage", "cell_type"))
    val_col = _pick_col(df, spec.y_field, ("value", "expression", "effect", "score"))
    cats = _ordered_categories(df[grp_col].astype(str).tolist(), sort_mode=spec.sort_x)
    traces: list[dict[str, Any]] = []
    for idx, cat in enumerate(cats):
        vals = (
            pd.to_numeric(df.loc[df[grp_col].astype(str) == cat, val_col], errors="coerce")
            .dropna()
            .astype(float)
            .tolist()
        )
        if not vals:
            continue
        traces.append(
            {
                "type": "box",
                "name": _esc(cat, max_len=64),
                "y": vals,
                "boxpoints": "outliers",
                "marker": {"color": palette[idx % len(palette)]},
            }
        )
    layout = _base_layout(
        title=spec.title,
        subtitle=_format_epistemic_subtitle(spec),
        theme=theme,
        x_title=spec.x_label or _humanize_col(grp_col),
        y_title=spec.y_label or _humanize_col(val_col),
    )
    return traces, layout


def _build_kde_violins(
    spec: PlotSpecV2, df: pd.DataFrame, *, theme: str
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    tok, palette = _theme_tokens(theme)
    profiles: tuple[KdeViolinProfile, ...] = spec.kde_profiles
    if not profiles and not df.empty:
        grp_col = _pick_col(df, spec.group_field, ("group", "cluster", "cell_type"))
        val_col = _pick_col(df, spec.y_field, ("value", "expression", "effect", "score"))
        try:
            profiles = compute_kde_violin_profiles(df, group_col=grp_col, value_col=val_col)
        except ValueError:
            profiles = ()
    if not profiles:
        empty_traces: list[dict[str, Any]] = [
            {
                "type": "scatter",
                "mode": "text",
                "x": [0.5],
                "y": [0.5],
                "text": ["No finite KDE profiles"],
                "hoverinfo": "skip",
                "showlegend": False,
            }
        ]
        empty_layout = _base_layout(
            title=spec.title,
            subtitle=_format_epistemic_subtitle(spec),
            theme=theme,
            x_title=spec.x_label or (spec.group_field or "Group"),
            y_title=spec.y_label or (spec.y_field or "Value"),
        )
        return empty_traces, empty_layout
    traces: list[dict[str, Any]] = []
    for idx, prof in enumerate(profiles):
        dens = np.asarray(prof.density, dtype=float)
        peak = float(dens.max()) if dens.size and float(dens.max()) > 0.0 else 1.0
        half_w = 0.36 * (dens / peak)
        y_vals = [float(v) for v in prof.grid_y]
        x_poly = [float(idx - w) for w in half_w] + [float(idx + w) for w in reversed(half_w)]
        y_poly = y_vals + list(reversed(y_vals))
        summary = (
            f"<b>{_esc(prof.group, max_len=64)}</b> (n={prof.n_cells})"
            f"<br>Min: {prof.min_val:.4g} · Q1: {prof.q1:.4g}"
            f"<br>Median: {prof.median:.4g} · Q3: {prof.q3:.4g} · Max: {prof.max_val:.4g}"
        )
        color = palette[idx % len(palette)]
        traces.append(
            {
                "type": "scatter",
                "mode": "lines",
                "fill": "toself",
                "name": _esc(prof.group, max_len=64),
                "x": x_poly,
                "y": y_poly,
                "line": {"color": color, "width": 1.2},
                "opacity": 0.55,
                "hoverinfo": "skip",
                "showlegend": False,
            }
        )
        traces.append(
            {
                "type": "scatter",
                "mode": "markers+lines",
                "name": _esc(prof.group, max_len=64),
                "x": [float(idx), float(idx), float(idx)],
                "y": [float(prof.q1), float(prof.median), float(prof.q3)],
                "line": {"color": tok["ink"], "width": 3},
                "marker": {"color": [tok["ink"], color, tok["ink"]], "size": [5, 9, 5]},
                "text": [summary, summary, summary],
                "hovertemplate": "%{text}<extra></extra>",
            }
        )
    layout = _base_layout(
        title=spec.title,
        subtitle=_format_epistemic_subtitle(spec),
        theme=theme,
        x_title=spec.x_label or _humanize_col(spec.group_field or "Group"),
        y_title=spec.y_label or _humanize_col(spec.y_field or "Expression"),
    )
    layout["xaxis"].update(
        tickvals=list(range(len(profiles))),
        ticktext=[_esc(p.group, max_len=48) for p in profiles],
    )
    return traces, layout


def _build_dotplot(
    spec: PlotSpecV2, df: pd.DataFrame, *, theme: str
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    feat_col = _pick_col(df, spec.feature_field, ("feature", "gene", "gene_symbol", "feature_id"))
    grp_col = _pick_col(df, spec.group_field, ("group", "cluster", "cell_type", "stage"))
    val_col = _pick_col(
        df,
        spec.color_field or spec.x_field or spec.y_field,
        ("mean_expr", "effect", "value", "score"),
    )
    size_col = next(
        (c for c in ("pct_expressed", "fraction", "pct", "prop_expressed") if c in df.columns),
        None,
    )
    groups = [
        _esc(c, max_len=120)
        for c in _ordered_categories(df[grp_col].astype(str).tolist(), sort_mode=spec.sort_x)
    ]
    features = [
        _esc(c, max_len=120)
        for c in _ordered_categories(df[feat_col].astype(str).tolist(), sort_mode="as_is")
    ]
    c_vals = pd.to_numeric(df[val_col], errors="coerce").to_numpy(dtype=float)
    mask = np.isfinite(c_vals)
    sub = df.loc[mask]
    if size_col is not None:
        raw_s = pd.to_numeric(sub[size_col], errors="coerce").fillna(0.0).to_numpy(dtype=float)
        fracs = raw_s / 100.0 if (raw_s.size and float(np.nanmax(raw_s)) > 1.0) else raw_s
        fracs = np.clip(fracs, 0.0, 1.0)
        sizes = [round(6.0 + 18.0 * math.sqrt(float(f)), 2) for f in fracs]
        pct_strs = [f"{100.0 * float(f):.1f}%" for f in fracs]
    else:
        sizes = [12.0] * len(sub)
        pct_strs = ["n/a"] * len(sub)

    pal = resolve_continuous_palette(spec.palette, default="viridis")
    traces = [
        {
            "type": "scatter",
            "mode": "markers",
            "name": _esc(_humanize_col(val_col), max_len=48),
            "x": [_esc(v, max_len=120) for v in sub[grp_col].astype(str).tolist()],
            "y": [_esc(v, max_len=120) for v in sub[feat_col].astype(str).tolist()],
            "customdata": [[p] for p in pct_strs],
            "marker": {
                "size": sizes,
                "color": [float(v) for v in c_vals[mask]],
                "colorscale": plotly_colorscale(pal),
                "showscale": True,
                "colorbar": {"title": {"text": _esc(_humanize_col(val_col), max_len=48)}},
            },
            "hovertemplate": (
                f"<b>%{{y}}</b> · %{{x}}<br>{_esc(_humanize_col(val_col))}: %{{marker.color:.4g}}"
                "<br>Fraction expressing: %{customdata[0]}<extra></extra>"
            ),
        }
    ]
    layout = _base_layout(
        title=spec.title,
        subtitle=_format_epistemic_subtitle(spec),
        theme=theme,
        x_title=spec.x_label or _humanize_col(grp_col),
        y_title=spec.y_label or _humanize_col(feat_col),
        height=max(360, min(720, 140 + 26 * len(features))),
    )
    layout["xaxis"].update(type="category", categoryorder="array", categoryarray=groups)
    layout["yaxis"].update(type="category", categoryorder="array", categoryarray=features)
    return traces, layout


def _build_heatmap(
    spec: PlotSpecV2, df: pd.DataFrame, *, theme: str
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    feat_col = spec.feature_field or next(
        (c for c in ("feature_id", "feature", "gene", "gene_symbol", "program") if c in df.columns),
        None,
    )
    grp_col = spec.group_field or ("group" if "group" in df.columns else None)
    val_col = spec.color_field or spec.y_field or spec.x_field

    if feat_col and grp_col and feat_col in df.columns and grp_col in df.columns:
        v_col = _pick_col(df, val_col, ("value", "effect", "mean_expr", "score"))
        piv = df.pivot_table(index=feat_col, columns=grp_col, values=v_col, aggfunc="mean")
        col_labels = _ordered_categories([str(c) for c in piv.columns], sort_mode=spec.sort_x)
        piv = piv.reindex(columns=col_labels)
        row_labels = [str(r) for r in piv.index]
        mat = piv.to_numpy(dtype=float)
        cb_label = _humanize_col(v_col)
    else:
        label_col, num_cols = _wide_matrix_columns(df)
        if not num_cols:
            raise ValueError("Heatmap requires numeric columns or (feature, group, value) rows")
        col_labels = _ordered_categories(num_cols, sort_mode=spec.sort_x)
        row_labels = (
            [str(v) for v in df[label_col]]
            if label_col is not None
            else [str(i + 1) for i in range(len(df))]
        )
        mat = df[col_labels].to_numpy(dtype=float)
        cb_label = _humanize_col(val_col) if val_col else "Value"

    finite = mat[np.isfinite(mat)]
    z_kwargs: dict[str, Any] = {}
    if finite.size and float(np.min(finite)) < 0.0 < float(np.max(finite)):
        db = diverging_bounds(finite.tolist())
        z_kwargs["zmin"] = float(db["zmin"])
        z_kwargs["zmax"] = float(db["zmax"])
        z_kwargs["zmid"] = 0.0
        pal = resolve_continuous_palette(spec.palette, default="RdBu_r")
    else:
        z_kwargs["zmin"] = float(np.min(finite)) if finite.size else 0.0
        z_kwargs["zmax"] = float(np.max(finite)) if finite.size else 1.0
        pal = resolve_continuous_palette(spec.palette, default="viridis")

    col_labels_esc = [_esc(c, max_len=120) for c in col_labels]
    row_labels_esc = [_esc(r, max_len=120) for r in row_labels]
    z_rows: list[list[float | None]] = [
        [_finite_float_or_none(v) for v in row] for row in mat.tolist()
    ]
    traces = [
        {
            "type": "heatmap",
            "x": col_labels_esc,
            "y": row_labels_esc,
            "z": z_rows,
            "zsmooth": False,
            "xgap": 1,
            "ygap": 1,
            "colorscale": plotly_colorscale(pal),
            "showscale": True,
            "colorbar": {"title": {"text": _esc(cb_label, max_len=48)}},
            "hovertemplate": (
                f"<b>%{{y}}</b> · %{{x}}<br>{_esc(cb_label, max_len=48)}: %{{z:.4g}}<extra></extra>"
            ),
            **z_kwargs,
        }
    ]
    layout = _base_layout(
        title=spec.title,
        subtitle=_format_epistemic_subtitle(spec),
        theme=theme,
        x_title=spec.x_label or (_humanize_col(grp_col) if grp_col else ""),
        y_title=spec.y_label or (_humanize_col(feat_col) if feat_col else ""),
        height=max(340, min(760, 150 + 28 * len(row_labels))),
    )
    layout["xaxis"].update(type="category", categoryorder="array", categoryarray=col_labels_esc)
    layout["yaxis"].update(
        type="category", categoryorder="array", categoryarray=list(reversed(row_labels_esc))
    )
    return traces, layout


def _build_forest_ci(
    spec: PlotSpecV2, df: pd.DataFrame, *, theme: str
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    tok, palette = _theme_tokens(theme)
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

    valid = np.isfinite(est) & np.isfinite(lo) & np.isfinite(hi)
    idxs = np.flatnonzero(valid)
    xs = [float(est[i]) for i in idxs]
    ys = [_esc(labels[i], max_len=120) for i in idxs]
    arr_plus = [max(0.0, float(hi[i] - est[i])) for i in idxs]
    arr_minus = [max(0.0, float(est[i] - lo[i])) for i in idxs]
    cd = [[f"{lo[i]:.4g}", f"{hi[i]:.4g}"] for i in idxs]
    traces = [
        {
            "type": "scatter",
            "mode": "markers",
            "name": _esc(_humanize_col(est_col), max_len=48),
            "x": xs,
            "y": ys,
            "customdata": cd,
            "marker": {"color": palette[0], "size": 8},
            "error_x": {
                "type": "data",
                "symmetric": False,
                "array": arr_plus,
                "arrayminus": arr_minus,
                "visible": True,
                "color": tok["ink"],
                "thickness": 1.5,
            },
            "hovertemplate": (
                f"<b>%{{y}}</b><br>{_esc(_humanize_col(est_col))}: %{{x:.4g}}"
                "<br>95% CI: [%{customdata[0]}, %{customdata[1]}]<extra></extra>"
            ),
        }
    ]
    layout = _base_layout(
        title=spec.title,
        subtitle=_format_epistemic_subtitle(spec),
        theme=theme,
        x_title=spec.x_label or _humanize_col(est_col),
        y_title=spec.y_label or _humanize_col(label_col),
        height=max(340, min(720, 140 + 28 * len(ys))),
    )
    layout["shapes"].append(
        {
            "type": "line",
            "xref": "x",
            "x0": 0.0,
            "x1": 0.0,
            "yref": "paper",
            "y0": 0.0,
            "y1": 1.0,
            "line": {"color": tok["zero"], "width": 1, "dash": "dash"},
        }
    )
    return traces, layout


def _validate_hovertemplate(template: str) -> None:
    if len(template) > 640:
        raise ValueError("Plotly hovertemplate exceeds 640-char limit")
    if _UNSAFE_URI_RE.search(template):
        raise ValueError("Plotly hovertemplate contains unsafe URI or event handler")
    stripped = _SAFE_HOVER_TAG_RE.sub("", template)
    if "<" in stripped or ">" in stripped:
        raise ValueError("Plotly hovertemplate contains disallowed HTML tag")


def _count_trace_points(trace: Mapping[str, Any]) -> int:
    for key in ("x", "y", "values"):
        seq = trace.get(key)
        if isinstance(seq, list):
            return len(seq)
    z = trace.get("z")
    if isinstance(z, list):
        return sum(len(row) for row in z if isinstance(row, list))
    return 0


def _validate_plotly_traces(raw_data: Any) -> list[dict[str, Any]]:
    if not isinstance(raw_data, list) or not raw_data:
        raise ValueError("Plotly figure requires a non-empty 'data' list")
    total_points = 0
    clean_traces: list[dict[str, Any]] = []
    for trace in raw_data:
        if not isinstance(trace, Mapping):
            raise ValueError("Each Plotly trace must be a mapping")
        ttype = str(trace.get("type") or "scatter")
        if ttype not in _ALLOWED_TRACE_TYPES:
            raise ValueError(f"Disallowed Plotly trace type: {ttype!r}")
        if "hovertemplate" in trace and trace["hovertemplate"] is not None:
            if not isinstance(trace["hovertemplate"], str):
                raise ValueError("Plotly hovertemplate must be a string")
            _validate_hovertemplate(trace["hovertemplate"])
        total_points += _count_trace_points(trace)
        if total_points > MAX_PLOTLY_POINTS:
            raise ValueError(f"Plotly figure exceeds {MAX_PLOTLY_POINTS} point budget")
        clean_traces.append({**dict(trace), "type": ttype})
    return clean_traces


def _validate_plotly_layout(raw_layout: Any) -> dict[str, Any]:
    if not isinstance(raw_layout, Mapping):
        raise ValueError("Plotly figure 'layout' must be a mapping")
    unknown_layout = set(raw_layout.keys()) - _ALLOWED_LAYOUT_KEYS
    if unknown_layout:
        raise ValueError(f"Disallowed Plotly layout keys: {sorted(unknown_layout)}")
    annotations = raw_layout.get("annotations") or []
    if not isinstance(annotations, list) or len(annotations) > MAX_PLOTLY_ANNOTATIONS:
        raise ValueError(f"Plotly annotations exceed limit ({MAX_PLOTLY_ANNOTATIONS})")
    shapes = raw_layout.get("shapes") or []
    if not isinstance(shapes, list) or len(shapes) > MAX_PLOTLY_SHAPES:
        raise ValueError(f"Plotly shapes exceed limit ({MAX_PLOTLY_SHAPES})")
    return dict(raw_layout)


def _normalize_plotly_config(raw_cfg: Any) -> dict[str, Any]:
    cfg: dict[str, Any] = dict(TRIMMED_PLOTLY_CONFIG)
    if isinstance(raw_cfg, Mapping):
        existing_remove = raw_cfg.get("modeBarButtonsToRemove")
        merged_remove = list(TRIMMED_MODEBAR_REMOVE)
        if isinstance(existing_remove, list):
            for btn in existing_remove:
                s = str(btn)
                if s not in merged_remove:
                    merged_remove.append(s)
        cfg["modeBarButtonsToRemove"] = merged_remove
    return cfg


def _validate_plotly_strings(value: Any, *, key: str | None = None) -> None:
    """Recursively reject unsafe URIs, event handlers, and disallowed HTML tags in strings."""
    if isinstance(value, str):
        if key == "hovertemplate":
            return
        if _UNSAFE_URI_RE.search(value):
            raise ValueError("Plotly figure contains unsafe URI or event handler string")
        stripped = _SAFE_HOVER_TAG_RE.sub("", value)
        if _DISALLOWED_HTML_TAG_RE.search(stripped):
            raise ValueError("Plotly figure contains disallowed HTML tag")
        return
    if isinstance(value, Mapping):
        for k, v in value.items():
            if not isinstance(k, str):
                continue
            _validate_plotly_strings(v, key=k)
        return
    if isinstance(value, (list, tuple)):
        for item in value:
            _validate_plotly_strings(item)


def validate_plotly_figure(fig: Mapping[str, Any]) -> dict[str, Any]:
    """Validate and normalize an inert Plotly figure dict (finite JSON, safe hover, trimmed bar)."""
    if not isinstance(fig, Mapping):
        raise ValueError("Plotly figure must be a mapping")
    clean_traces = _validate_plotly_traces(fig.get("data"))
    clean_layout = _validate_plotly_layout(fig.get("layout", {}))
    cfg = _normalize_plotly_config(fig.get("config"))
    normalized: dict[str, Any] = {
        "schema_version": "devharness.plotly-figure/1",
        "data": clean_traces,
        "layout": clean_layout,
        "config": cfg,
        "clinical_release_allowed": False,
    }
    check_finite_json_value(normalized)
    encoded = canonical_json_bytes(normalized)
    if len(encoded) > MAX_PLOTLY_BYTES:
        raise ValueError(f"Plotly figure exceeds {MAX_PLOTLY_BYTES} byte limit")
    _validate_plotly_strings(normalized)
    return normalized


def build_plotly_figure(
    spec: PlotSpecV2,
    df: pd.DataFrame,
    *,
    theme: str = "light",
) -> dict[str, Any]:
    """Build and validate a rich interactive Plotly figure from a PlotSpecV2 + DataFrame."""
    if spec.chart_type == "violin_kde":
        traces, layout = _build_kde_violins(spec, df, theme=theme)
    elif df.empty:
        traces = [
            {
                "type": "scatter",
                "mode": "text",
                "x": [0.5],
                "y": [0.5],
                "text": ["No plot rows available"],
                "hoverinfo": "skip",
                "showlegend": False,
            }
        ]
        layout = _base_layout(
            title=spec.title,
            subtitle=_format_epistemic_subtitle(spec),
            theme=theme,
        )
    elif spec.chart_type in ("volcano", "ma"):
        traces, layout = _build_volcano_or_ma(spec, df, theme=theme)
    elif spec.chart_type in ("umap_scatter", "spatial_scatter", "scatter"):
        traces, layout = _build_scatter_or_embedding(spec, df, theme=theme)
    elif spec.chart_type == "line":
        traces, layout = _build_line(spec, df, theme=theme)
    elif spec.chart_type in ("bar", "grouped_bar"):
        traces, layout = _build_bar_or_grouped(spec, df, theme=theme)
    elif spec.chart_type == "box":
        traces, layout = _build_box(spec, df, theme=theme)
    elif spec.chart_type == "dotplot":
        traces, layout = _build_dotplot(spec, df, theme=theme)
    elif spec.chart_type == "heatmap":
        traces, layout = _build_heatmap(spec, df, theme=theme)
    elif spec.chart_type == "forest_ci":
        traces, layout = _build_forest_ci(spec, df, theme=theme)
    else:  # pragma: no cover
        raise ValueError(f"Unsupported chart_type: {spec.chart_type}")

    return validate_plotly_figure(
        {
            "data": traces,
            "layout": layout,
            "config": dict(TRIMMED_PLOTLY_CONFIG),
        }
    )


def _detect_tidy_stage_column(df: pd.DataFrame) -> str | None:
    non_num = [str(c) for c in df.columns if not pd.api.types.is_numeric_dtype(df[c])]
    for col in non_num:
        vals = [str(v).strip() for v in df[col].dropna().unique().tolist() if str(v).strip()]
        if len(vals) >= 2 and all(_STAGE_LIKE_RE.fullmatch(v) for v in vals):
            return col
    return None


def _infer_chart_type(df: pd.DataFrame, chart_hint: str | None) -> ChartType:
    valid_charts: set[str] = {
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
    }
    cols = {str(c) for c in df.columns}
    label_col, num_cols = _wide_matrix_columns(df)
    all_stage_cols = (
        bool(num_cols)
        and len(num_cols) >= 2
        and all(_STAGE_LIKE_RE.fullmatch(c.strip()) for c in num_cols)
    )
    tidy_stage_col = _detect_tidy_stage_column(df)
    # Upgrade legacy generic heatmaps when the table is clearly a small stage progression or
    # 2-metric contrast comparison (e.g. crude_pp vs matched_neuroblast_pp).
    if chart_hint == "heatmap" and label_col is not None:
        if (all_stage_cols and len(df) <= 8) or (tidy_stage_col is not None and len(num_cols) == 1):
            return "line"
        if len(num_cols) == 2 and len(df) <= 12:
            return "grouped_bar"

    if chart_hint and chart_hint in valid_charts:
        return chart_hint  # type: ignore[return-value]

    if {"effect", "p_value"}.issubset(cols) or {"effect", "q_value"}.issubset(cols):
        if {"ci_low", "ci_high"}.issubset(cols) and len(df) <= 30:
            return "forest_ci"
        return "volcano"
    if {"umap_1", "umap_2"}.issubset(cols) or {"UMAP_1", "UMAP_2"}.issubset(cols):
        return "umap_scatter"
    if (label_col is not None and all_stage_cols and len(df) <= 8) or (
        tidy_stage_col is not None and len(num_cols) == 1
    ):
        return "line"
    if label_col is not None and 2 <= len(num_cols) <= 3 and len(df) <= 12:
        return "grouped_bar"
    if label_col is not None and len(num_cols) >= 3:
        return "heatmap"
    if label_col is not None and len(num_cols) == 1:
        return "bar"
    return "scatter"


def synthesize_plotly_from_table(
    df: pd.DataFrame,
    *,
    title: str,
    caption: str = "",
    chart_hint: str | None = None,
    epistemic_subtitle: str = "",
    theme: str = "light",
) -> dict[str, Any]:
    """Synthesize a validated interactive Plotly figure from a verified tabular artifact."""
    chosen = _infer_chart_type(df, chart_hint)
    x_field: str | None = None
    y_field: str | None = None
    group_field: str | None = None
    if chosen == "line":
        tidy_stage = _detect_tidy_stage_column(df)
        _, num_cols = _wide_matrix_columns(df)
        if tidy_stage is not None and len(num_cols) == 1:
            x_field = tidy_stage
            y_field = num_cols[0]
            non_num = [str(c) for c in df.columns if not pd.api.types.is_numeric_dtype(df[c])]
            other_cats = [c for c in non_num if c != tidy_stage]
            group_field = other_cats[0] if other_cats else None
    y_label = ""
    if any("percent" in str(c).lower() for c in df.columns) or "%" in title:
        y_label = "Detection (%)"
    elif (
        any(str(c).lower().endswith("_pp") for c in df.columns)
        or "percentage point" in title.lower()
    ):
        y_label = "Difference (percentage points)"
    spec = PlotSpecV2(
        plot_id="synth_plotly",
        chart_type=chosen,
        title=title.strip() or "Interactive research figure",
        data_artifact_sha256="0" * 64,
        subtitle=epistemic_subtitle,
        caption=caption,
        x_field=x_field,
        y_field=y_field,
        group_field=group_field,
        y_label=y_label,
        epistemic_header=EpistemicPlotHeader(
            evidence_level="L1",
            epistemic_status="exploratory",
            biological_unit_count=0,
            observation_count=int(len(df)),
            tested_universe_size=int(len(df)),
        ),
    )
    return build_plotly_figure(spec, df, theme=theme)
