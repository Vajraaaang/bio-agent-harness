"""Translate checked sidecar coordinates into inert, bounded Studio traces."""

from __future__ import annotations

import math
from typing import Any

from .plot_palettes import OKABE_ITO, plotly_colorscale
from .sidecar_charts import Chart, ChartPoint, Coordinate, group_colors, violin_geometry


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
        **_colorscale(chart, "z"),
    }


def _dot(chart: Chart, points: list[ChartPoint]) -> dict:
    return {
        "type": "scatter",
        "mode": "markers",
        "name": "Expression",
        "x": [_value(p.x) for p in points],
        "y": [_value(p.y) for p in points],
        "customdata": [p.fraction for p in points],
        "hovertemplate": "%{y} · %{x}<br>Fraction expressing: %{customdata}"
        "<br>Color: %{marker.color:.4g}<extra></extra>",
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
    for p in points:
        assert isinstance(p.x, str) and p.quantiles is not None
        x = categories[p.x]
        outline, lines = violin_geometry(x, p.quantiles)
        if outline:
            polygon_x.extend([*(a for a, _ in outline), outline[0][0], None])
            polygon_y.extend([*(b for _, b in outline), outline[0][1], None])
        for value in lines:
            line_x.extend([x - 0.36, x + 0.36, None])
            line_y.extend([value, value, None])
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
    if chart.kind in {"bar", "stacked_bar", "grouped_bar"}:
        trace.update(type="bar", marker={"color": color})
    elif chart.kind == "line":
        trace.update(
            type="scatter",
            mode="lines+markers",
            line={"color": color},
            marker={"color": color},
            **_interval_errors(points, "y"),
        )
    elif chart.kind == "interval":
        trace.update(
            type="scatter",
            mode="markers",
            marker={"color": color, "size": 8},
            **_interval_errors(points, "x"),
        )
    else:
        marker: dict[str, Any] = {"size": 6, "color": color}
        if chart.color_label:
            marker.update(color=[p.color for p in points], **_colorscale(chart, "c"))
        trace.update(type=chart.kind, mode="markers", marker=marker)
        if any(p.label for p in points):
            trace["text"] = [_text(p.label) for p in points]
    return trace


def plotly_parts(chart: Chart) -> tuple[list[dict], dict, list[str]]:
    layout: dict[str, Any] = {
        "xaxis": _axis(chart.x_label, chart.categories("x")),
        "yaxis": _axis(chart.y_label, chart.categories("y")),
    }
    points = [p for p in chart.points if chart.visible(p)]
    if chart.kind == "heatmap":
        return [_heatmap(chart)], layout, chart.notes
    if not points:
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
    traces = []
    colors = group_colors(chart)
    for group, indexed in chart.grouped().items():
        if chart.kind == "line":
            # Keep null y values in chronological order to show gaps.
            pts = [p for _, p in chart.ordered(indexed) if p.x is not None]
        else:
            pts = [p for _, p in indexed if chart.visible(p)]
        if pts:
            traces.append(_series(chart, group, pts, colors[group]))
    return traces, layout, chart.notes
