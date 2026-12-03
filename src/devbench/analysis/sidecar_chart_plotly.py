"""Translate checked sidecar coordinates into inert, bounded Studio traces."""

from __future__ import annotations

import math
import textwrap
from typing import Any

from .plot_palettes import OKABE_ITO, plotly_colorscale
from .scientific_plot_artifacts import facet_bounds
from .sidecar_chart_marks import panel_geometry
from .sidecar_charts import (
    Chart,
    ChartPoint,
    Coordinate,
    effect_color,
    facet_grid,
    group_colors,
    signed_effect,
    violin_geometry,
    visible_effect_labels,
)


def _text(text: str) -> str:
    return text.replace("<", "&lt;").replace(">", "&gt;")


def _value(value: Coordinate) -> Coordinate:
    return _text(value) if isinstance(value, str) else value


def _axis(title: str, categories: dict[str, int]) -> dict[str, Any]:
    axis: dict[str, Any] = {"title": {"text": _text(title)}, "automargin": True}
    if categories:
        axis.update(
            type="category",
            categoryorder="array",
            categoryarray=[_text(c) for c in categories],
        )
    return axis


def _colorscale(chart: Chart, prefix: str) -> dict[str, Any]:
    scale = chart.color_scale()
    assert scale
    lo, hi = scale["domain"]
    result = {
        f"{prefix}min": lo,
        f"{prefix}max": hi,
        f"{prefix}auto": False,
        "colorscale": plotly_colorscale(scale["palette"]),
        "showscale": True,
        "colorbar": {"title": {"text": _text(chart.color_label)}},
    }
    if scale["center"] == 0:
        result[f"{prefix}mid"] = 0
    return result


def _heatmap(chart: Chart) -> dict:
    xs, ys = chart.categories("x"), chart.categories("y")
    values: list[list[float | None]] = [[None] * len(xs) for _ in ys]
    for p in chart.points:
        assert isinstance(p.x, str) and isinstance(p.y, str)
        values[ys[p.y]][xs[p.x]] = p.color
    return {
        "type": "heatmap",
        "x": [_text(x) for x in xs],
        "y": [_text(y) for y in ys],
        "z": values,
        "hovertemplate": f"<b>%{{y}}</b> · %{{x}}<br>{_text(chart.color_label)}: %{{z:.4g}}<extra></extra>",
        **_colorscale(chart, "z"),
    }


def _dot(chart: Chart, points: list[ChartPoint]) -> dict:
    return {
        "type": "scatter",
        "mode": "markers",
        "name": "Expression",
        "x": [_value(p.x) for p in points],
        "y": [_value(p.y) for p in points],
        "customdata": [[p.fraction, f"{100.0 * (p.fraction or 0.0):.1f}%"] for p in points],
        "hovertemplate": f"<b>%{{y}}</b> · %{{x}}<br>Fraction expressing: %{{customdata[1]}}"
        f"<br>{_text(chart.color_label)}: %{{marker.color:.4g}}<extra></extra>",
        "marker": {
            "color": [p.color for p in points],
            "size": [22 * math.sqrt(p.fraction or 0.0) for p in points],
            **_colorscale(chart, "c"),
        },
    }


def _box(points: list[ChartPoint]) -> dict:
    q = [p.quantiles for p in points if p.quantiles is not None]
    return {
        "type": "box",
        "name": "Five-number summary",
        "orientation": "v",
        "x": [_value(p.x) for p in points],
        "boxpoints": False,
        **{
            key: [v[i] for v in q]
            for i, key in enumerate(("lowerfence", "q1", "median", "q3", "upperfence"))
        },
    }


def _violins(chart: Chart, layout: dict, points: list[ChartPoint]) -> list[dict]:
    categories = chart.categories("x")
    layout["xaxis"] = {
        "title": {"text": _text(chart.x_label)},
        "type": "linear",
        "tickvals": list(categories.values()),
        "ticktext": [_text(x) for x in categories],
        "automargin": True,
    }
    polygon_x: list[float | None] = []
    polygon_y: list[float | None] = []
    line_x: list[float | None] = []
    line_y: list[float | None] = []
    line_texts: list[str] = []
    for p in points:
        assert isinstance(p.x, str) and p.quantiles is not None
        x = categories[p.x]
        outline, lines = violin_geometry(x, p.quantiles)
        if outline:
            polygon_x.extend([*(a for a, _ in outline), outline[0][0], None])
            polygon_y.extend([*(b for _, b in outline), outline[0][1], None])
        q = p.quantiles
        summary = (
            f"{_text(p.x)} — Min: {q[0]:.4g} · Q1: {q[1]:.4g} · "
            f"Median: {q[2]:.4g} · Q3: {q[3]:.4g} · Max: {q[4]:.4g}"
        )
        for value in lines:
            line_x.extend([x - 0.36, x + 0.36, None])
            line_y.extend([value, value, None])
            line_texts.extend([summary, summary, ""])
    traces = []
    if polygon_x:
        traces.append(
            {
                "type": "scatter",
                "mode": "lines",
                "name": "Quartile mass",
                "fill": "toself",
                "x": polygon_x,
                "y": polygon_y,
                "line": {"color": OKABE_ITO[0], "width": 1},
                "fillcolor": "rgba(0,114,178,0.45)",
                "hoverinfo": "skip",
            }
        )
    traces.append(
        {
            "type": "scatter",
            "mode": "lines",
            "name": "Medians and ties",
            "x": line_x,
            "y": line_y,
            "text": line_texts,
            "hovertemplate": "%{text}<extra></extra>",
            "line": {"color": OKABE_ITO[0], "width": 2},
        }
    )
    return traces


def _interval_errors(points: list[ChartPoint], axis: str) -> dict:
    if not any(p.bounds for p in points):
        return {}
    estimates = [getattr(p, axis) for p in points]
    return {
        f"error_{axis}": {
            "type": "data",
            "symmetric": False,
            "visible": True,
            "array": [
                p.bounds[1] - v if p.bounds else None
                for p, v in zip(points, estimates, strict=True)
            ],
            "arrayminus": [
                v - p.bounds[0] if p.bounds else None
                for p, v in zip(points, estimates, strict=True)
            ],
        }
    }


def _series(chart: Chart, group: str, points: list[ChartPoint], color: str) -> dict:
    trace: dict[str, Any] = {
        "name": _text(group or chart.y_label),
        "x": [_value(p.x) for p in points],
        "y": [_value(p.y) for p in points],
    }
    if chart.kind == "diverging_bar":
        values = [p.y for p in points if isinstance(p.y, float)]
        labels = visible_effect_labels(chart)
        trace.update(
            type="bar",
            marker={"color": [effect_color(v) for v in values]},
            text=[
                signed_effect(v) if p.x in labels else ""
                for p, v in zip(points, values, strict=True)
            ],
            textposition="outside",
            hovertemplate=f"<b>%{{x}}</b><br>{_text(chart.y_label)}: %{{y:+.4g}}<extra></extra>",
        )
    elif chart.kind in {"bar", "stacked_bar", "grouped_bar"}:
        series_lbl = _text(group) if group else _text(chart.y_label)
        trace.update(
            type="bar",
            marker={"color": color},
            hovertemplate=f"<b>%{{x}}</b><br>{series_lbl}: %{{y:.4g}}<extra></extra>",
        )
    elif chart.kind == "line":
        series_lbl = _text(group or chart.y_label)
        has_all_bounds = all(p.bounds is not None for p in points)
        extra_hover: dict[str, Any] = {}
        if has_all_bounds:
            extra_hover["customdata"] = [[p.bounds[0], p.bounds[1]] for p in points if p.bounds is not None]
            extra_hover["hovertemplate"] = (
                f"<b>{series_lbl}</b><br>{_text(chart.x_label)}: %{{x}}"
                f"<br>{_text(chart.y_label)}: %{{y:.4g}} [%{{customdata[0]:.4g}}, %{{customdata[1]:.4g}}]<extra></extra>"
            )
        else:
            extra_hover["hovertemplate"] = (
                f"<b>{series_lbl}</b><br>{_text(chart.x_label)}: %{{x}}"
                f"<br>{_text(chart.y_label)}: %{{y:.4g}}<extra></extra>"
            )
        trace.update(
            type="scatter",
            mode="lines+markers",
            line={"color": color},
            marker={"color": color},
            **_interval_errors(points, "y"),
            **extra_hover,
        )
    elif chart.kind == "interval":
        has_all_bounds = all(p.bounds is not None for p in points)
        extra_hover = {}
        if has_all_bounds:
            extra_hover["customdata"] = [[p.bounds[0], p.bounds[1]] for p in points if p.bounds is not None]
            extra_hover["hovertemplate"] = (
                f"<b>%{{y}}</b><br>{_text(chart.x_label)}: %{{x:.4g}} "
                "[%{customdata[0]:.4g}, %{customdata[1]:.4g}]<extra></extra>"
            )
        else:
            extra_hover["hovertemplate"] = (
                f"<b>%{{y}}</b><br>{_text(chart.x_label)}: %{{x:.4g}}<extra></extra>"
            )
        trace.update(
            type="scatter",
            mode="markers",
            marker={"color": color, "size": 8},
            **_interval_errors(points, "x"),
            **extra_hover,
        )
    else:
        marker: dict[str, Any] = {"size": 6, "color": color}
        if chart.color_label:
            marker.update(color=[p.color for p in points], **_colorscale(chart, "c"))
        trace.update(type=chart.kind, mode="markers", marker=marker)
        has_labels = any(p.label for p in points)
        if has_labels:
            trace["text"] = [_text(p.label or "") for p in points]
        prefix = "<b>%{text}</b><br>" if has_labels else (f"<b>{_text(group)}</b><br>" if group else "")
        color_line = (
            f"<br>{_text(chart.color_label)}: %{{marker.color:.4g}}"
            if chart.color_label
            else ""
        )
        trace["hovertemplate"] = (
            f"{prefix}{_text(chart.x_label)}: %{{x:.4g}}"
            f"<br>{_text(chart.y_label)}: %{{y:.4g}}{color_line}<extra></extra>"
        )
    return trace


def _panel_parts(chart: Chart) -> tuple[list[dict], dict, list[str]]:
    layout: dict[str, Any] = {
        "xaxis": _axis(chart.x_label, chart.categories("x")),
        "yaxis": _axis(chart.y_label, chart.categories("y")),
    }
    points = [p for p in chart.points if chart.visible(p)]
    if chart.kind == "heatmap":
        return [_heatmap(chart)], layout, chart.notes
    if not points:
        if chart.source:
            return (
                [
                    {
                        "type": "scatter",
                        "x": [None],
                        "y": [None],
                        "mode": "markers",
                        "showlegend": False,
                        "hoverinfo": "skip",
                    }
                ],
                layout,
                chart.notes,
            )
        raise ValueError("No observed chart values")
    if chart.kind == "dotplot":
        return (
            [_dot(chart, points)],
            layout,
            [
                *chart.notes,
                "Marker area shows fraction expressing. "
                "0% is invisible. A 25% dot has half the diameter of a 100% dot.",
            ],
        )
    if chart.kind == "box":
        return [_box(points)], layout, chart.notes
    if chart.kind == "violin":
        return _violins(chart, layout, points), layout, chart.notes
    barmode = {"stacked_bar": "stack", "grouped_bar": "group"}.get(chart.kind)
    if barmode:
        layout["barmode"] = barmode
    return _series_traces(chart), layout, chart.notes


def _series_traces(chart: Chart) -> list[dict]:
    traces = []
    colors = group_colors(chart)
    groups = chart.grouped()
    for i, (group, color) in enumerate(colors.items()):
        indexed = groups.get(group, [])
        if chart.kind == "line":
            # Keep null y values in chronological order to show gaps.
            pts = [p for _, p in chart.ordered(indexed) if p.x is not None]
        else:
            pts = [p for _, p in indexed if chart.visible(p)]
        if pts:
            trace = _series(chart, group, pts, color)
            if chart.kind == "grouped_bar" and chart.source:
                width = 0.8 / len(colors)
                trace.update(width=width, offset=-0.4 + i * width)
            traces.append(trace)
    return traces


def _domain(index: int, count: int, padding: float) -> list[float]:
    gap = padding / count
    width = (1 - (count - 1) * gap) / count
    start = index * (width + gap)
    return [max(0.0, start), min(1.0, start + width)]


def _facet_axis(
    axis: dict, domain: list[float], anchor: str, limits: list[float], match: str,
    raw_labels: list[str],
) -> dict:
    axis.update(domain=domain, anchor=anchor, range=limits)
    if match:
        axis["matches"] = match
    if axis.get("categoryarray") and raw_labels:
        horizontal = anchor.startswith("y")
        stride = max(1, math.ceil(len(raw_labels) / (6 if horizontal else 10)))
        ticks = raw_labels[::stride]
        axis.update(
            tickvals=[_text(v) for v in ticks],
            ticktext=[_text(v if len(v) <= 20 else v[:19] + "…") for v in ticks],
            tickangle=-35 if horizontal else 0,
        )
    return axis


def _reference_shapes(lines, xref, yref, xdomain, ydomain):
    shapes = []
    for guide in lines:
        value = guide["value"]
        if guide["axis"] == "y":
            geometry = dict(
                xref="paper",
                x0=xdomain[0],
                x1=xdomain[1],
                yref=yref,
                y0=value,
                y1=value,
            )
        else:
            geometry = dict(
                xref=xref,
                x0=value,
                x1=value,
                yref="paper",
                y0=ydomain[0],
                y1=ydomain[1],
            )
        shapes.append(
            {
                **geometry,
                "type": "line",
                "layer": "above",
                "line": {"color": "#64748B", "width": 1, "dash": "dash"},
            }
        )
    return shapes


def plotly_parts(chart: Chart) -> tuple[list[dict], dict, list[str]]:
    panels = chart.panels()
    if len(panels) == 1 and not chart.reference_lines:
        return _panel_parts(chart)
    geometries = []
    for _, view in panels:
        rows, geometry = panel_geometry(view, "observed")
        geometries.append({"rows": rows, **geometry})
    limits = facet_bounds(geometries, chart.facet_scales)
    nrows, ncols = facet_grid(len(panels))
    layout: dict[str, Any] = {
        "annotations": [],
        "shapes": [],
        "legend": {"orientation": "v", "x": 1.03, "y": 1},
        "margin": {"l": 72, "r": 54, "t": 92, "b": 114},
    }
    if len(panels) > 1:
        layout["height"] = 195 + 295 * nrows
    traces, notes = [], []
    legends: set[str] = set()
    group_names = {_text(group) for group in group_colors(chart) if group}
    colorbar_shown = False
    for i, ((label, view), bounds) in enumerate(zip(panels, limits, strict=True)):
        local, axes, info = _panel_parts(view)
        notes.extend(info)
        row, col = divmod(i, ncols)
        xdom, ydom = _domain(col, ncols, 0.28), _domain(nrows - row - 1, nrows, 0.44)
        suffix = str(i + 1) if i else ""
        xr, yr = "x" + suffix, "y" + suffix
        layout["xaxis" + suffix] = _facet_axis(
            axes.pop("xaxis"), xdom, yr, bounds[:2], "x" if i else "",
            list(view.categories("x")),
        )
        layout["yaxis" + suffix] = _facet_axis(
            axes.pop("yaxis"),
            ydom,
            xr,
            bounds[2:],
            "y" if i and chart.facet_scales == "shared" else "",
            list(view.categories("y")),
        )
        layout.update(axes)
        if label:
            layout["annotations"].append(
                {
                    "x": sum(xdom) / 2,
                    "y": ydom[1],
                    "xref": "paper",
                    "yref": "paper",
                    "xanchor": "center",
                    "yanchor": "bottom",
                    "showarrow": False,
                    "text": "<br>".join(_text(s) for s in textwrap.wrap(label, 23)),
                }
            )
        layout["shapes"].extend(
            _reference_shapes(chart.reference_lines, xr, yr, xdom, ydom)
        )
        for trace in local:
            name = trace.get("name", "")
            marker = trace.get("marker", {})
            if marker.get("showscale"):
                marker["showscale"] = not colorbar_shown
                colorbar_shown = True
            if label and isinstance(trace.get("hovertemplate"), str):
                prefixed = f"<b>{_text(label)}</b><br>{trace['hovertemplate']}"
                if len(prefixed) <= 480:
                    trace["hovertemplate"] = prefixed
            trace.update(
                xaxis=xr,
                yaxis=yr,
                legendgroup=name,
                showlegend=name in group_names and name not in legends,
            )
            legends.add(name)
        traces.extend(local)
    notes.extend(
        f"{g['label']} ({g['axis']} = {g['value']:g})"
        for g in chart.reference_lines
    )
    return traces, layout, list(dict.fromkeys(notes))
