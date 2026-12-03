"""Build deterministic publication marks from the same data used by Studio."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from .plot_palettes import OKABE_ITO
from .scientific_plot_contract import interval_marks, line_mark, row
from .sidecar_charts import (
    Chart,
    ChartPoint,
    Coordinate,
    effect_color,
    group_colors,
    signed_effect,
    violin_geometry,
    visible_effect_labels,
)


def _coordinate(value: Coordinate, categories: dict[str, int]) -> float | None:
    return float(categories[value]) if isinstance(value, str) else value


def _point(key: str, group: str, x: float, y: float, color: str | None = None) -> dict:
    mark: dict[str, Any] = {
        "type": "point",
        "keys": [key],
        "group": group,
        "x": x,
        "y": y,
        "radius": 3,
    }
    if color is not None:
        mark["style"] = {"fill": color, "stroke": color}
    return mark


def _rect(
    key: str, group: str, x: float, y: float, width: float, height: float
) -> dict:
    return {
        "type": "rect",
        "keys": [key],
        "group": group,
        "x": x,
        "y": y,
        "width": width,
        "height": height,
    }


def _line(
    key: str, group: str, x: float, y: float, x2: float, y2: float, color: str
) -> dict:
    return {
        "type": "line",
        "keys": [key],
        "group": group,
        "x1": x,
        "y1": y,
        "x2": x2,
        "y2": y2,
        "style": {"stroke": color, "stroke_width": 1.5},
    }


def _distribution_marks(kind: str, p: ChartPoint, x: float, key: str) -> list[dict]:
    assert p.quantiles
    low, q1, median, q3, high = p.quantiles
    color = OKABE_ITO[0]
    if kind == "violin":
        points, lines = violin_geometry(x, p.quantiles)
        marks = (
            [
                line_mark(
                    points,
                    kind="polygon",
                    keys=[key],
                    style={"fill": color, "stroke": color, "opacity": 0.45},
                )
            ]
            if points
            else []
        )
        return [
            *marks,
            *(_line(key, "", x - 0.36, y, x + 0.36, y, color) for y in lines),
        ]
    box = _rect(key, "", x - 0.25, q1, 0.5, q3 - q1)
    box["style"] = {"stroke": color, "fill": "#cce5ef"}
    return [
        _line(key, "", x, low, x, q1, color),
        _line(key, "", x, q3, x, high, color),
        _line(key, "", x - 0.14, low, x + 0.14, low, color),
        _line(key, "", x - 0.14, high, x + 0.14, high, color),
        box,
        _line(key, "", x - 0.25, median, x + 0.25, median, color),
    ]


def _line_segments(chart: Chart, colors: dict[str, str]) -> list[dict]:
    marks = []
    for group, items in chart.grouped().items():
        keys: list[str] = []
        points: list[tuple[float, float]] = []
        categories = chart.categories("x")
        for index, p in chart.ordered(items):
            x, y = _coordinate(p.x, categories), p.y
            if x is not None and isinstance(y, float):
                keys.append(f"r-{index}")
                points.append((x, y))
            else:
                if len(points) > 1:
                    marks.append(
                        line_mark(
                            points,
                            keys=keys,
                            group=group,
                            style={"stroke": colors[group]},
                        )
                    )
                keys, points = [], []
        if len(points) > 1:
            marks.append(
                line_mark(
                    points, keys=keys, group=group, style={"stroke": colors[group]}
                )
            )
    return marks


def _stack_bases(chart: Chart) -> dict[int, float]:
    bases: dict[int, float] = {}
    totals: dict[Coordinate, float] = defaultdict(float)
    if chart.kind == "stacked_bar":
        groups = chart.grouped()
        for name in group_colors(chart):
            points = groups.get(name, [])
            for index, point in points:
                if isinstance(point.y, float):
                    bases[index] = totals[point.x]
                    totals[point.x] += point.y
    return bases


def _bar_mark(
    kind: str,
    x: float,
    y: float,
    p: ChartPoint,
    key: str,
    colors: dict[str, str],
    group_order: dict[str, int],
    base: float,
) -> dict:
    width, center = 0.8, x
    if kind == "grouped_bar":
        width /= len(group_order)
        center += (group_order[p.group] + 0.5) * width - 0.4
    mark = _rect(key, p.group, center - width / 2, min(base, base + y), width, abs(y))
    color = effect_color(y) if kind == "diverging_bar" else colors[p.group]
    mark["style"] = {"fill": color, "stroke": color}
    return mark


def _datum_marks(
    chart: Chart,
    p: ChartPoint,
    key: str,
    x: float,
    y: float,
    colors: dict[str, str],
    group_order: dict[str, int],
    base: float,
) -> list[dict]:
    if chart.kind in {"bar", "grouped_bar", "stacked_bar", "diverging_bar"}:
        return [_bar_mark(chart.kind, x, y, p, key, colors, group_order, base)]
    if chart.kind == "heatmap":
        mark = _rect(key, "", x - 0.5, y - 0.5, 1, 1)
        mark.update(value=p.color, style={"stroke_width": 0})
        if p.color is None:
            mark["style"]["fill"] = "#ffffff"
        return [mark]
    if chart.kind in {"box", "violin"}:
        return _distribution_marks(chart.kind, p, x, key)
    if chart.kind == "dotplot":
        return [
            {
                **_point(key, "", x, y),
                "size_value": p.fraction,
                "value": p.color,
                "style": {"stroke_width": 0},
            }
        ]
    marks = []
    if p.bounds:
        orientation = "horizontal" if chart.kind == "interval" else "vertical"
        marks = interval_marks(
            x,
            y,
            *p.bounds,
            keys=[key],
            group=p.group,
            orientation=orientation,
            point_radius=0,
            color=colors[p.group],
        )
    mark = _point(key, p.group, x, y, None if chart.color_label else colors[p.group])
    if chart.color_label:
        mark["value"] = p.color
    return [*marks, mark]


def panel_geometry(chart: Chart, transform: str) -> tuple[list[dict], dict]:
    """Keep row custody even for missing quantities that cannot form marks."""
    xs, ys = chart.categories("x"), chart.categories("y")
    colors = group_colors(chart)
    group_order = {g: i for i, g in enumerate(colors)}
    stack_bases = _stack_bases(chart)
    rows = []
    marks = _line_segments(chart, colors) if chart.kind == "line" else []
    labeled = visible_effect_labels(chart) if chart.kind == "diverging_bar" else set()
    scale = chart.source if chart.facet_scales == "shared" and chart.source else chart
    effects = [p.y for p in scale.points if isinstance(p.y, float)] if labeled else []
    span = max(effects, default=0.0) - min(effects, default=0.0)
    label_offset = max(span, max(map(abs, effects), default=0.0)) or 1.0
    for i, p in enumerate(chart.points):
        index = p.source_index if p.source_index >= 0 else i
        key = f"r-{index}"
        x, y = _coordinate(p.x, xs), _coordinate(p.y, ys)
        observed = chart.visible(p)
        plottable = (
            (observed or chart.kind == "heatmap") and x is not None and y is not None
        )
        category = p.y if isinstance(p.y, str) else p.x
        identity = (
            p.label or p.group or (str(category) if category is not None else key)
        )
        rows.append(
            row(
                identity,
                x,
                y if plottable else None,
                key=key,
                group=p.group,
                entity_kind="group",
                reason=None if observed else "non_estimable_or_missing",
            )
        )
        if plottable:
            assert x is not None and y is not None
            marks.extend(
                _datum_marks(
                    chart,
                    p,
                    key,
                    x,
                    y,
                    colors,
                    group_order,
                    stack_bases.get(index, 0.0),
                )
            )
            if isinstance(p.x, str) and p.x in labeled:
                marks.append(
                    {
                        "type": "text",
                        "keys": [key],
                        "group": "",
                        "anchor": "middle",
                        "x": x,
                        "y": y + label_offset * (0.025 if y >= 0 else -0.055),
                        "text": signed_effect(y),
                        "style": {"fill": "#334155"},
                    }
                )
    axes = {
        axis: {
            "label": label,
            "unit": "category" if cats else "value",
            "transform": "categorical" if cats else transform,
        }
        for axis, label, cats in (("x", chart.x_label, xs), ("y", chart.y_label, ys))
    }
    if chart.display_transforms:
        for axis, display_transform in zip(
            ("x", "y"), chart.display_transforms, strict=True
        ):
            axes[axis]["transform"] = display_transform
    size = (
        {
            "label": chart.size_label,
            "unit": "fraction",
            "domain": [0, 1],
            "max_radius": 11,
        }
        if chart.size_label
        else None
    )
    return rows, {
        "marks": marks,
        "axes": axes,
        "x_categories": list(xs),
        "y_categories": list(ys),
        "annotations": chart.notes,
        "reference_lines": chart.reference_lines,
        "color_scale": chart.color_scale(),
        "size_scale": size,
        "n_failed": sum(r["status"] == "excluded" for r in rows),
    }
