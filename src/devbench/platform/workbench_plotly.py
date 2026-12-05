"""Offline Plotly frames for the Studio's checked figure artifacts."""

from __future__ import annotations

import csv
import gzip
import hashlib
import io
import json
import math
import re
import secrets
from functools import lru_cache
from pathlib import Path
from typing import Any

_MAX_POINTS = 100_000
_MAX_CUSTOM_BYTES = 4_000_000
_MAX_ANNOTATIONS = 64
_MAX_SHAPES = 64
_MAX_COLORSCALE_STOPS = 256
_BOX_QUANTILES = ("lowerfence", "q1", "median", "q3", "upperfence")
_STAGES = ("e09", "e10", "e11")
_COLORS = {"Neuroblast": "#147f8e", "Neuron": "#ac3f2d"}
_BUNDLE_BYTES = 5_185_335
_BUNDLE_SHA = "df71db19347acf7e283ced77d1c54d06f1f9583219952319d8a6fd749e3b3927"
_ASSETS = Path(__file__).resolve().parents[1] / "analysis" / "assets"
_Coordinates = dict[tuple[str, str], tuple[list[float], list[float]]]

_ALLOWED_TRACE_TYPES = frozenset({
    "scatter",
    "scattergl",
    "bar",
    "box",
    "violin",
    "heatmap",
    "histogram",
    "histogram2d",
    "histogram2dcontour",
    "contour",
    "sankey",
    "pie",
    "table",
    "parcoords",
    "splom",
    "treemap",
    "sunburst",
    "scatterpolar",
})

_NAMED_COLORSCALES = frozenset({
    "Viridis",
    "Cividis",
    "RdBu",
    "RdBu_r",
    "Magma",
    "Plasma",
    "Inferno",
    "Greys",
    "Blues",
    "Reds",
    "Greens",
    "YlGnBu",
    "YlOrRd",
    "Portland",
    "Electric",
    "Hot",
    "Picnic",
    "Blackbody",
    "Earth",
    "viridis",
    "cividis",
    "rdbu",
    "rdbu_r",
    "magma",
    "plasma",
    "inferno",
    "greys",
    "blues",
    "reds",
    "greens",
    "ylgnbu",
    "ylorrd",
})

_RGB_RE = re.compile(
    r"rgba?\(\s*(\d{1,3})\s*,\s*(\d{1,3})\s*,\s*(\d{1,3})"
    r"(?:\s*,\s*(0|1|0?\.\d+|1\.0+))?\s*\)"
)
_AXIS_REF_RE = re.compile(r"^[xy](?:[1-9]|1[0-2])?$")
_SUBPLOT_REF_RE = re.compile(r"^x[2-6]?y[2-6]?$")
_AXIS_NAMES = tuple(
    f"{axis}axis{suffix}" for axis in "xy" for suffix in ("", *range(2, 13))
)
_SAFE_TEMPLATE_TAGS_RE = re.compile(r"</?(?:br\s*/?|extra|b|i|sup|sub)>", re.I)
_SHARED_TRACE_KEYS = frozenset({
    "type",
    "name",
    "opacity",
    "showlegend",
    "legendgroup",
    "meta",
    "text",
    "hovertemplate",
    "hoverinfo",
    "customdata",
    "xaxis",
    "yaxis",
    "visible",
})
_AXIS_KEYS = frozenset({
    "title",
    "range",
    "type",
    "showgrid",
    "zeroline",
    "autorange",
    "constrain",
    "scaleanchor",
    "scaleratio",
    "categoryorder",
    "categoryarray",
    "tickangle",
    "tickvals",
    "ticktext",
    "rangemode",
    "fixedrange",
    "side",
    "domain",
    "anchor",
    "matches",
    "dtick",
    "tick0",
    "automargin",
    "zerolinecolor",
    "gridcolor",
    "tickfont",
    "titlefont",
    "showticklabels",
})
_LAYOUT_KEYS = frozenset({
    "title",
    *_AXIS_NAMES,
    "barmode",
    "boxmode",
    "violinmode",
    "bargap",
    "violingap",
    "showlegend",
    "legend",
    "margin",
    "hovermode",
    "uirevision",
    "annotations",
    "shapes",
    "width",
    "height",
    "autosize",
    "grid",
    "font",
    "paper_bgcolor",
    "plot_bgcolor",
})


def _motor_coordinates(content: bytes) -> _Coordinates:
    if not 0 < len(content) <= 32 * 1024**2:
        raise ValueError("Invalid interactive UMAP coordinate size")
    grouped: _Coordinates = {}
    try:
        source = csv.reader(
            io.StringIO(content.decode("utf-8-sig"), newline=""), strict=True
        )
        if next(source, None) != ["stage", "state", "umap_1", "umap_2"]:
            raise ValueError("Invalid interactive UMAP columns")
        for count, row in enumerate(source, 1):
            if count > _MAX_POINTS or len(row) != 4:
                raise ValueError("Invalid interactive UMAP coordinate row")
            stage, state, x_value, y_value = row
            if stage not in _STAGES or state not in _COLORS:
                raise ValueError("Invalid interactive UMAP cell label")
            x, y = float(x_value), float(y_value)
            if not (math.isfinite(x) and math.isfinite(y)):
                raise ValueError("Interactive UMAP coordinates must be finite")
            points = grouped.setdefault((stage, state), ([], []))
            points[0].append(x)
            points[1].append(y)
    except (UnicodeError, csv.Error) as error:
        raise ValueError("Invalid interactive UMAP coordinate CSV") from error
    if not grouped:
        raise ValueError("An interactive UMAP needs at least one point")
    return grouped


def motor_umap_figure(content: bytes) -> dict[str, Any]:
    grouped = _motor_coordinates(content)

    def extent(axis: int) -> list[float]:
        low = min(min(points[axis]) for points in grouped.values())
        high = max(max(points[axis]) for points in grouped.values())
        padding = max((high - low) * 0.035, 0.002)
        bounds = [low - padding, high + padding]
        if not all(map(math.isfinite, bounds)):
            raise ValueError("Invalid interactive UMAP extent")
        return bounds

    traces = []
    for (stage, state), (x, y) in sorted(grouped.items()):
        traces.append(
            {
                "type": "scattergl",
                "mode": "markers",
                "name": f"{stage} · {state}",
                "x": x,
                "y": y,
                "meta": stage,
                "marker": {"color": _COLORS[state], "size": 4, "opacity": 0.63},
                "hovertemplate": (
                    f"{stage} · {state}<br>UMAP 1 %{{x:.2f}}<br>"
                    "UMAP 2 %{y:.2f}<extra></extra>"
                ),
            }
        )
    figure = {
        "data": traces,
        "layout": {
            "xaxis": {
                "title": {"text": "UMAP 1"},
                "range": extent(0),
                "autorange": False,
                "constrain": "domain",
            },
            "yaxis": {
                "title": {"text": "UMAP 2"},
                "range": extent(1),
                "autorange": False,
                "constrain": "domain",
                "scaleanchor": "x",
                "scaleratio": 1,
            },
            "uirevision": "shared-umap",
        },
    }
    validated = validated_plotly_figure(json.dumps(figure, allow_nan=False).encode("utf-8"))
    return {
        **validated,
        "_stages": [
            stage for stage in _STAGES if any(key[0] == stage for key in grouped)
        ],
    }


def _reject_constant(token: str) -> Any:
    raise ValueError(f"JSON numbers must be finite: {token}")


def _keys(value: Any, allowed: set[str] | frozenset[str]) -> bool:
    return type(value) is dict and value.keys() <= allowed


def _label(value: Any) -> bool:
    return (
        isinstance(value, str)
        and len(value) <= 250
        and not re.search(
            r"[<>\x00-\x1f]|://|(?:javascript|data|blob):|^\s*//", value, re.I
        )
    )


def _hovertemplate(value: Any) -> bool:
    if not isinstance(value, str) or len(value) > 500:
        return False
    stripped = _SAFE_TEMPLATE_TAGS_RE.sub("", value)
    return not re.search(
        r"[<>\x00-\x1f]|://|(?:javascript|data|blob):|^\s*//", stripped, re.I
    )


def _number(value: Any) -> bool:
    return (
        type(value) in (int, float)
        and math.isfinite(value)
        and -1e300 <= value <= 1e300
    )


def _point(value: Any) -> bool:
    return value is None or _number(value) or _label(value)


def _color(value: Any) -> bool:
    if not isinstance(value, str):
        return False
    if re.fullmatch(r"#[0-9a-fA-F]{3,8}|[a-zA-Z]{1,24}", value):
        return True
    match = _RGB_RE.fullmatch(value.strip())
    if not match:
        return False
    r, g, b = int(match.group(1)), int(match.group(2)), int(match.group(3))
    alpha_str = match.group(4)
    has_alpha = value.strip().lower().startswith("rgba(")
    if has_alpha != (alpha_str is not None):
        return False
    if not (0 <= r <= 255 and 0 <= g <= 255 and 0 <= b <= 255):
        return False
    if alpha_str is not None and not (0.0 <= float(alpha_str) <= 1.0):
        return False
    return True


def _color_or_color_list(value: Any) -> bool:
    if _color(value):
        return True
    if not isinstance(value, list) or len(value) > _MAX_POINTS:
        return False
    total = 0
    for item in value:
        if _color(item):
            total += 1
        elif isinstance(item, list) and len(item) <= _MAX_POINTS and all(_color(c) for c in item):
            total += len(item)
        else:
            return False
        if total > _MAX_POINTS:
            return False
    return True


def _number_or_number_list(value: Any, *, lo: float, hi: float, allow_2d: bool = False) -> bool:
    if _number(value) and lo <= value <= hi:
        return True
    if not isinstance(value, list) or len(value) > _MAX_POINTS:
        return False
    total = 0
    for item in value:
        if _number(item) and lo <= item <= hi:
            total += 1
        elif (
            allow_2d
            and isinstance(item, list)
            and len(item) <= _MAX_POINTS
            and all(_number(v) and lo <= v <= hi for v in item)
        ):
            total += len(item)
        else:
            return False
        if total > _MAX_POINTS:
            return False
    return True


def _valid_table_section(section: Any) -> bool:
    if not _keys(section, {"values", "fill", "font", "align", "line"}):
        return False
    if "fill" in section:
        fill = section["fill"]
        if not _keys(fill, {"color"}):
            return False
        if "color" in fill and not _color_or_color_list(fill["color"]):
            return False
    if "font" in section:
        font = section["font"]
        if not _keys(font, {"family", "size", "color"}):
            return False
        if "family" in font:
            fam = font["family"]
            if isinstance(fam, list):
                if len(fam) > _MAX_POINTS or not all(_label(v) for v in fam):
                    return False
            elif not _label(fam):
                return False
        if "size" in font and not _number_or_number_list(font["size"], lo=1, hi=100):
            return False
        if "color" in font and not _color_or_color_list(font["color"]):
            return False
    if "align" in section:
        align = section["align"]
        if isinstance(align, list):
            if len(align) > 256 or not all(v in ("left", "center", "right") for v in align):
                return False
        elif align not in ("left", "center", "right"):
            return False
    if "line" in section:
        line = section["line"]
        if not _keys(line, {"color", "width"}):
            return False
        if "color" in line and not _color_or_color_list(line["color"]):
            return False
        if "width" in line and not _number_or_number_list(line["width"], lo=0, hi=100, allow_2d=True):
            return False
    return True


def _valid_violin_box(value: Any) -> bool:
    if not _keys(value, {"visible", "width", "fillcolor", "line"}):
        return False
    if "visible" in value and type(value["visible"]) is not bool:
        return False
    if "width" in value and (not _number(value["width"]) or not 0 <= value["width"] <= 100):
        return False
    if "fillcolor" in value and not _color(value["fillcolor"]):
        return False
    if "line" in value and not _valid_line(value["line"], allow_dash=False):
        return False
    return True


def _valid_meanline(value: Any) -> bool:
    if not _keys(value, {"visible", "color", "width"}):
        return False
    if "visible" in value and type(value["visible"]) is not bool:
        return False
    if "color" in value and not _color(value["color"]):
        return False
    if "width" in value and (not _number(value["width"]) or not 0 <= value["width"] <= 100):
        return False
    return True


def _valid_cumulative(value: Any) -> bool:
    if not _keys(value, {"enabled", "direction", "currentbin"}):
        return False
    if "enabled" in value and type(value["enabled"]) is not bool:
        return False
    if "direction" in value and value["direction"] not in ("increasing", "decreasing"):
        return False
    if "currentbin" in value and value["currentbin"] not in ("include", "exclude", "half"):
        return False
    return True


def _colorscale(value: Any) -> bool:
    if isinstance(value, str):
        return value in _NAMED_COLORSCALES
    if not isinstance(value, list) or not 2 <= len(value) <= _MAX_COLORSCALE_STOPS:
        return False
    prev = -1.0
    for stop in value:
        if not isinstance(stop, list) or len(stop) != 2:
            return False
        pos, col = stop
        if not _number(pos) or not 0.0 <= float(pos) <= 1.0 or float(pos) < prev:
            return False
        if not _color(col):
            return False
        prev = float(pos)
    return True


def _font(value: Any) -> bool:
    if not _keys(value, {"family", "size", "color"}):
        return False
    if "family" in value and not _label(value["family"]):
        return False
    if "size" in value and (not _number(value["size"]) or not 1 <= value["size"] <= 100):
        return False
    if "color" in value and not _color(value["color"]):
        return False
    return True


def _title(value: Any) -> bool:
    if _label(value):
        return True
    if not _keys(value, {"text", "font"}):
        return False
    return _label(value.get("text")) and (
        "font" not in value or _font(value["font"])
    )


def _colorbar(value: Any) -> bool:
    if not _keys(value, {"title", "len", "thickness", "x", "y", "tickvals", "ticktext", "ticks"}):
        return False
    if "title" in value and not _title(value["title"]):
        return False
    if "len" in value and (not _number(value["len"]) or not 0 < value["len"] <= 1):
        return False
    if "thickness" in value and (not _number(value["thickness"]) or value["thickness"] < 0):
        return False
    for key in ("x", "y"):
        if key in value and not _number(value[key]):
            return False
    if "tickvals" in value and (
        not isinstance(value["tickvals"], list)
        or len(value["tickvals"]) > 256
        or not all(_point(v) for v in value["tickvals"])
    ):
        return False
    if "ticktext" in value and (
        not isinstance(value["ticktext"], list)
        or len(value["ticktext"]) > 256
        or not all(_label(v) for v in value["ticktext"])
    ):
        return False
    if "ticks" in value and value["ticks"] not in ("outside", "inside", ""):
        return False
    return True


def _valid_line(value: Any, *, allow_dash: bool = True) -> bool:
    allowed = {"color", "width", "dash", "shape"} if allow_dash else {"color", "width"}
    if not _keys(value, allowed):
        return False
    if "color" in value and not _color(value["color"]):
        return False
    if "width" in value and (not _number(value["width"]) or not 0 <= value["width"] <= 100):
        return False
    if "dash" in value and not _label(value["dash"]):
        return False
    if "shape" in value and value["shape"] not in ("linear", "spline", "hv", "vh", "hvh", "vhv"):
        return False
    return True


def _valid_marker(value: Any, *, expected_len: int | None = None) -> bool:
    allowed = {
        "color",
        "size",
        "opacity",
        "colorscale",
        "cmin",
        "cmax",
        "cmid",
        "cauto",
        "reversescale",
        "colorbar",
        "showscale",
        "symbol",
        "line",
        "colors",
    }
    if not _keys(value, allowed):
        return False
    for key, item in value.items():
        if key == "color":
            if isinstance(item, list):
                if len(item) > _MAX_POINTS or (expected_len is not None and len(item) != expected_len):
                    return False
                if not all(v is None or _color(v) or _number(v) for v in item):
                    return False
            elif not _color(item):
                return False
        elif key == "colors":
            if not isinstance(item, list) or len(item) > _MAX_POINTS or not all(_color(v) for v in item):
                return False
        elif key == "size":
            if isinstance(item, list):
                if len(item) > _MAX_POINTS or (expected_len is not None and len(item) != expected_len):
                    return False
                if not all(_number(v) and 0 <= v <= 100 for v in item):
                    return False
            elif not (_number(item) and 0 <= item <= 100):
                return False
        elif key == "opacity":
            if isinstance(item, list):
                if len(item) > _MAX_POINTS or (expected_len is not None and len(item) != expected_len):
                    return False
                if not all(_number(v) and 0 <= v <= 1 for v in item):
                    return False
            elif not (_number(item) and 0 <= item <= 1):
                return False
        elif key == "symbol":
            if isinstance(item, list):
                if len(item) > _MAX_POINTS or (expected_len is not None and len(item) != expected_len):
                    return False
                if not all(_label(v) for v in item):
                    return False
            elif not _label(item):
                return False
        elif key == "colorscale":
            if not _colorscale(item):
                return False
        elif key in {"cmin", "cmax", "cmid"}:
            if not _number(item):
                return False
        elif key in {"cauto", "reversescale", "showscale"}:
            if type(item) is not bool:
                return False
        elif key == "colorbar":
            if not _colorbar(item):
                return False
        elif key == "line":
            if not _valid_line(item, allow_dash=False):
                return False
    return True


def _error_bar(value: Any, expected_len: int) -> bool:
    allowed = {"type", "array", "arrayminus", "symmetric", "visible", "color", "thickness", "width", "value", "valueminus"}
    if not _keys(value, allowed):
        return False
    bar_type = value.get("type", "data")
    if bar_type not in ("data", "percent", "constant"):
        return False
    for flag in ("symmetric", "visible"):
        if flag in value and type(value[flag]) is not bool:
            return False
    if "color" in value and not _color(value["color"]):
        return False
    for num_key in ("thickness", "width", "value", "valueminus"):
        if num_key in value and (not _number(value[num_key]) or value[num_key] < 0):
            return False
    for arr_key in ("array", "arrayminus"):
        if arr_key in value:
            arr = value[arr_key]
            if not isinstance(arr, list) or len(arr) != expected_len:
                return False
            if not all(v is None or (_number(v) and v >= 0) for v in arr):
                return False
    if bar_type == "data" and "array" not in value:
        return False
    return True


def _axis(value: Any) -> bool:
    if not _keys(value, _AXIS_KEYS):
        return False
    for key, item in value.items():
        if key == "title" and not _title(item):
            return False
        elif key == "range" and not (
            type(item) is list and len(item) == 2 and all(map(_number, item))
        ):
            return False
        elif key == "domain" and not (
            type(item) is list
            and len(item) == 2
            and all(map(_number, item))
            and 0.0 <= item[0] < item[1] <= 1.0
        ):
            return False
        elif key == "type" and item not in ("linear", "log", "date", "category", "-"):
            return False
        elif key in {"showgrid", "zeroline", "autorange", "fixedrange", "automargin", "showticklabels"} and type(item) is not bool:
            return False
        elif key == "constrain" and item not in ("domain", "range"):
            return False
        elif key in {"scaleanchor", "anchor", "matches"} and not (
            isinstance(item, str) and _AXIS_REF_RE.fullmatch(item) is not None
        ):
            return False
        elif key == "scaleratio" and not (_number(item) and item > 0):
            return False
        elif key == "categoryorder" and item not in (
            "trace",
            "category ascending",
            "category descending",
            "array",
            "total ascending",
            "total descending",
            "min ascending",
            "min descending",
            "max ascending",
            "max descending",
            "sum ascending",
            "sum descending",
            "mean ascending",
            "mean descending",
            "median ascending",
            "median descending",
        ):
            return False
        elif key in {"categoryarray", "ticktext"} and not (
            isinstance(item, list) and len(item) <= _MAX_POINTS and all(_label(v) for v in item)
        ):
            return False
        elif key == "tickvals" and not (
            isinstance(item, list) and len(item) <= _MAX_POINTS and all(_point(v) for v in item)
        ):
            return False
        elif key in {"tickangle", "dtick"} and not _number(item):
            return False
        elif key == "tick0" and not (_number(item) or _label(item)):
            return False
        elif key == "rangemode" and item not in ("normal", "tozero", "nonnegative"):
            return False
        elif key == "side" and item not in ("top", "bottom", "left", "right"):
            return False
        elif key in {"zerolinecolor", "gridcolor"} and not _color(item):
            return False
        elif key in {"tickfont", "titlefont"} and not _font(item):
            return False
    return True


def _heatmap_points(x: Any, y: Any, values: Any) -> int:
    if (
        not isinstance(values, list)
        or not values
        or not isinstance(values[0], list)
        or not values[0]
    ):
        raise ValueError("Plotly heatmap requires a rectangular matrix")
    width, height = len(values[0]), len(values)
    if width * height > _MAX_POINTS or any(
        not isinstance(row, list)
        or len(row) != width
        or any(value is not None and not _number(value) for value in row)
        for row in values
    ):
        raise ValueError("Invalid Plotly heatmap values")
    for axis, length in ((x, width), (y, height)):
        if axis is not None and (
            not isinstance(axis, list)
            or len(axis) != length
            or not all(map(_point, axis))
        ):
            raise ValueError("Invalid Plotly heatmap axes")
    return width * height


def _valid_meta(value: Any) -> bool:
    if _point(value):
        return True
    if isinstance(value, list) and len(value) <= 64:
        return all(_point(v) for v in value)
    if type(value) is dict and len(value) <= 32:
        return all(_label(k) and _point(v) for k, v in value.items())
    return False


def _valid_customdata(value: Any) -> bool:
    if not isinstance(value, list) or len(value) > _MAX_POINTS:
        return False
    for item in value:
        if _point(item):
            continue
        if isinstance(item, list) and len(item) <= 32 and all(_point(v) for v in item):
            continue
        if type(item) is dict and len(item) <= 32 and all(_label(k) and _point(v) for k, v in item.items()):
            continue
        return False
    return True


def _valid_bins(value: Any) -> bool:
    if not _keys(value, {"start", "end", "size"}):
        return False
    return all(_number(v) for v in value.values())


def _valid_contours(value: Any) -> bool:
    if not _keys(value, {"start", "end", "size", "coloring", "showlabels", "labelfont", "showlines"}):
        return False
    for key in ("start", "end", "size"):
        if key in value and not _number(value[key]):
            return False
    if "coloring" in value and value["coloring"] not in ("fill", "heatmap", "lines", "none"):
        return False
    for key in ("showlabels", "showlines"):
        if key in value and type(value[key]) is not bool:
            return False
    if "labelfont" in value and not _font(value["labelfont"]):
        return False
    return True


def _validate_shared_trace_fields(trace: dict[str, Any], kind: str) -> None:
    if "name" in trace and not _label(trace["name"]):
        raise ValueError("Invalid Plotly trace label")
    if "legendgroup" in trace and not _label(trace["legendgroup"]):
        raise ValueError("Invalid Plotly legendgroup")
    if "showlegend" in trace and type(trace["showlegend"]) is not bool:
        raise ValueError("Invalid Plotly showlegend")
    if "visible" in trace and trace["visible"] not in (True, False, "legendonly"):
        raise ValueError("Invalid Plotly visible flag")
    if "meta" in trace and not _valid_meta(trace["meta"]):
        raise ValueError("Invalid Plotly trace meta")
    if "opacity" in trace:
        opacity = trace["opacity"]
        if not _number(opacity) or not 0 <= opacity <= 1:
            raise ValueError("Invalid Plotly trace opacity")
    if "text" in trace:
        txt = trace["text"]
        if isinstance(txt, list):
            if len(txt) > _MAX_POINTS or not all(_point(v) for v in txt):
                raise ValueError("Invalid Plotly trace text list")
        elif not _label(txt):
            raise ValueError("Invalid Plotly trace text")
    if "hovertemplate" in trace:
        ht = trace["hovertemplate"]
        if isinstance(ht, list):
            if len(ht) > _MAX_POINTS or not all(_hovertemplate(v) for v in ht):
                raise ValueError("Invalid Plotly hovertemplate list")
        elif not _hovertemplate(ht):
            raise ValueError("Invalid Plotly hovertemplate")
    if "hoverinfo" in trace:
        hi = trace["hoverinfo"]
        if isinstance(hi, list):
            if len(hi) > _MAX_POINTS or not all(_label(v) for v in hi):
                raise ValueError("Invalid Plotly hoverinfo list")
        elif not _label(hi):
            raise ValueError("Invalid Plotly hoverinfo")
    if "customdata" in trace and not _valid_customdata(trace["customdata"]):
        raise ValueError("Invalid Plotly customdata")
    for axis_key in ("xaxis", "yaxis"):
        if axis_key in trace and not (
            isinstance(trace[axis_key], str) and _AXIS_REF_RE.fullmatch(trace[axis_key])
        ):
            raise ValueError("Invalid Plotly subplot axis reference")
    if "mode" in trace and not (
        kind in ("scatter", "scattergl", "scatterpolar")
        and trace["mode"]
        in (
            "markers",
            "lines",
            "lines+markers",
            "markers+lines",
            "text",
            "lines+text",
            "markers+text",
            "lines+markers+text",
            "none",
        )
    ):
        raise ValueError("Unsupported Plotly trace mode")


def _validate_box_quantiles(trace: dict, count: int) -> None:
    if not any(key in trace for key in _BOX_QUANTILES):
        return
    if trace.get("y") is not None or trace.get("orientation", "v") != "v":
        raise ValueError("Precomputed Plotly boxes require a categorical x axis")
    arrays = [trace.get(key) for key in _BOX_QUANTILES]
    if not all(
        isinstance(a, list) and len(a) == count and all(map(_number, a))
        for a in arrays
    ):
        raise ValueError("Invalid precomputed Plotly box quantiles")
    if any(list(q) != sorted(q) for q in zip(*arrays, strict=True)):
        raise ValueError("Precomputed Plotly box quantiles must be ordered")


def _trace_points(trace: Any) -> int:
    if type(trace) is not dict:
        raise ValueError("Plotly trace must be an object")
    kind = trace.get("type", "scatter")
    if kind not in _ALLOWED_TRACE_TYPES:
        raise ValueError("Unsupported Plotly trace type")
    _validate_shared_trace_fields(trace, kind)

    if kind in ("scatter", "scattergl"):
        allowed = _SHARED_TRACE_KEYS | {
            "x",
            "y",
            "mode",
            "marker",
            "line",
            "error_x",
            "error_y",
            "fill",
            "fillcolor",
            "textposition",
            "textfont",
        }
        if not trace.keys() <= allowed:
            raise ValueError("Unsupported Plotly trace field")
        x, y = trace.get("x"), trace.get("y")
        if (
            not isinstance(x, list)
            or not isinstance(y, list)
            or not 0 < len(x) == len(y) <= _MAX_POINTS
            or not all(map(_point, x))
            or not all(map(_point, y))
        ):
            raise ValueError("Plotly scatter traces require equally sized x and y data")
        n = len(x)
        if "marker" in trace and not _valid_marker(trace["marker"], expected_len=n):
            raise ValueError("Unsupported Plotly trace marker")
        if "line" in trace and not _valid_line(trace["line"], allow_dash=True):
            raise ValueError("Unsupported Plotly trace line")
        for err_key in ("error_x", "error_y"):
            if err_key in trace and not _error_bar(trace[err_key], n):
                raise ValueError(f"Unsupported Plotly {err_key}")
        if "fill" in trace and trace["fill"] not in ("none", "tozeroy", "tonexty", "tozerox", "tonextx", "toself"):
            raise ValueError("Unsupported Plotly fill mode")
        if "fillcolor" in trace and not _color(trace["fillcolor"]):
            raise ValueError("Invalid Plotly fillcolor")
        if "textposition" in trace and not _label(trace["textposition"]):
            raise ValueError("Invalid Plotly textposition")
        if "textfont" in trace and not _font(trace["textfont"]):
            raise ValueError("Invalid Plotly textfont")
        return n

    if kind == "bar":
        allowed = _SHARED_TRACE_KEYS | {
            "x",
            "y",
            "orientation",
            "marker",
            "error_x",
            "error_y",
            "base",
            "width",
            "textposition",
            "offset",
        }
        if not trace.keys() <= allowed:
            raise ValueError("Unsupported Plotly bar trace field")
        x, y = trace.get("x"), trace.get("y")
        if (
            not isinstance(x, list)
            or not isinstance(y, list)
            or not 0 < len(x) == len(y) <= _MAX_POINTS
            or not all(map(_point, x))
            or not all(map(_point, y))
        ):
            raise ValueError("Plotly bar traces require equally sized x and y data")
        n = len(x)
        if "orientation" in trace and trace["orientation"] not in ("v", "h"):
            raise ValueError("Invalid Plotly bar orientation")
        if "marker" in trace and not _valid_marker(trace["marker"], expected_len=n):
            raise ValueError("Unsupported Plotly bar marker")
        for err_key in ("error_x", "error_y"):
            if err_key in trace and not _error_bar(trace[err_key], n):
                raise ValueError(f"Unsupported Plotly {err_key}")
        for arr_or_num in ("base", "width", "offset"):
            if arr_or_num in trace:
                val = trace[arr_or_num]
                if isinstance(val, list):
                    if len(val) != n or not all(v is None or _number(v) for v in val):
                        raise ValueError(f"Invalid Plotly bar {arr_or_num}")
                elif not _number(val):
                    raise ValueError(f"Invalid Plotly bar {arr_or_num}")
        if "textposition" in trace and not _label(trace["textposition"]):
            raise ValueError("Invalid Plotly textposition")
        return n

    if kind in ("box", "violin"):
        allowed = _SHARED_TRACE_KEYS | {
            "x",
            "y",
            "orientation",
            "marker",
            "line",
            "fillcolor",
            "boxpoints",
            "points",
            "jitter",
            "pointpos",
            "boxmean",
            "notched",
            "box",
            "meanline",
            "side",
            "scalemode",
            "spanmode",
            "width",
        }
        allowed = allowed.union({"box": _BOX_QUANTILES}.get(kind, ()))
        if not trace.keys() <= allowed:
            raise ValueError(f"Unsupported Plotly {kind} trace field")
        x, y = trace.get("x"), trace.get("y")
        if x is None and y is None:
            raise ValueError(f"Plotly {kind} trace requires x or y data")
        for axis_vals in (x, y):
            if axis_vals is not None and (
                not isinstance(axis_vals, list)
                or not 0 < len(axis_vals) <= _MAX_POINTS
                or not all(map(_point, axis_vals))
            ):
                raise ValueError(f"Invalid Plotly {kind} data")
        if x is not None and y is not None and len(x) != len(y):
            raise ValueError(f"Plotly {kind} trace x and y lengths must match")
        if isinstance(y, list):
            n = len(y)
        else:
            assert isinstance(x, list)
            n = len(x)
        _validate_box_quantiles(trace, n)
        if "orientation" in trace and trace["orientation"] not in ("v", "h"):
            raise ValueError("Invalid Plotly orientation")
        if "marker" in trace and not _valid_marker(trace["marker"], expected_len=n):
            raise ValueError("Unsupported Plotly marker")
        if "line" in trace and not _valid_line(trace["line"], allow_dash=True):
            raise ValueError("Unsupported Plotly line")
        if "fillcolor" in trace and not _color(trace["fillcolor"]):
            raise ValueError("Invalid Plotly fillcolor")
        for pts_key in ("boxpoints", "points"):
            if pts_key in trace and trace[pts_key] not in ("all", "outliers", "suspectedoutliers", False):
                raise ValueError("Invalid Plotly box/violin points setting")
        if "jitter" in trace and (not _number(trace["jitter"]) or not 0 <= trace["jitter"] <= 1):
            raise ValueError("Invalid Plotly jitter")
        if "pointpos" in trace and (not _number(trace["pointpos"]) or not -2 <= trace["pointpos"] <= 2):
            raise ValueError("Invalid Plotly pointpos")
        if "boxmean" in trace and trace["boxmean"] not in (True, False, "sd"):
            raise ValueError("Invalid Plotly boxmean")
        if "notched" in trace and type(trace["notched"]) is not bool:
            raise ValueError("Invalid Plotly notched")
        if "box" in trace and not _valid_violin_box(trace["box"]):
            raise ValueError("Invalid Plotly violin box config")
        if "meanline" in trace and not _valid_meanline(trace["meanline"]):
            raise ValueError("Invalid Plotly meanline config")
        if "side" in trace and trace["side"] not in ("both", "positive", "negative"):
            raise ValueError("Invalid Plotly violin side")
        if "scalemode" in trace and trace["scalemode"] not in ("width", "count"):
            raise ValueError("Invalid Plotly violin scalemode")
        if "spanmode" in trace and trace["spanmode"] not in ("soft", "hard", "manual"):
            raise ValueError("Invalid Plotly violin spanmode")
        if "width" in trace and (not _number(trace["width"]) or trace["width"] < 0):
            raise ValueError("Invalid Plotly width")
        return n

    if kind == "histogram":
        allowed = _SHARED_TRACE_KEYS | {
            "x",
            "y",
            "nbinsx",
            "nbinsy",
            "xbins",
            "ybins",
            "histnorm",
            "histfunc",
            "cumulative",
            "marker",
            "orientation",
            "autobinx",
            "autobiny",
        }
        if not trace.keys() <= allowed:
            raise ValueError("Unsupported Plotly histogram trace field")
        x, y = trace.get("x"), trace.get("y")
        if x is None and y is None:
            raise ValueError("Plotly histogram trace requires x or y data")
        for axis_vals in (x, y):
            if axis_vals is not None and (
                not isinstance(axis_vals, list)
                or not 0 < len(axis_vals) <= _MAX_POINTS
                or not all(map(_point, axis_vals))
            ):
                raise ValueError("Invalid Plotly histogram data")
        if x is not None and y is not None and len(x) != len(y):
            raise ValueError("Plotly histogram x and y lengths must match")
        if isinstance(x, list):
            n = len(x)
        else:
            assert isinstance(y, list)
            n = len(y)
        for nb_key in ("nbinsx", "nbinsy"):
            if nb_key in trace and (type(trace[nb_key]) is not int or not 1 <= trace[nb_key] <= 1000):
                raise ValueError("Invalid Plotly histogram bin count")
        for b_key in ("xbins", "ybins"):
            if b_key in trace and not _valid_bins(trace[b_key]):
                raise ValueError("Invalid Plotly histogram bin bounds")
        if "histnorm" in trace and trace["histnorm"] not in ("", "percent", "probability", "density", "probability density"):
            raise ValueError("Invalid Plotly histnorm")
        if "histfunc" in trace and trace["histfunc"] not in ("count", "sum", "avg", "min", "max"):
            raise ValueError("Invalid Plotly histfunc")
        if "cumulative" in trace and not _valid_cumulative(trace["cumulative"]):
            raise ValueError("Invalid Plotly cumulative")
        if "marker" in trace and not _valid_marker(trace["marker"], expected_len=n):
            raise ValueError("Unsupported Plotly histogram marker")
        if "orientation" in trace and trace["orientation"] not in ("v", "h"):
            raise ValueError("Invalid Plotly histogram orientation")
        for ab_key in ("autobinx", "autobiny"):
            if ab_key in trace and type(trace[ab_key]) is not bool:
                raise ValueError("Invalid Plotly histogram autobin")
        return n

    if kind in ("histogram2d", "histogram2dcontour"):
        allowed = _SHARED_TRACE_KEYS | {
            "x",
            "y",
            "z",
            "nbinsx",
            "nbinsy",
            "xbins",
            "ybins",
            "colorscale",
            "zmin",
            "zmax",
            "zmid",
            "zauto",
            "showscale",
            "colorbar",
            "ncontours",
            "contours",
            "reversescale",
            "line",
        }
        if not trace.keys() <= allowed:
            raise ValueError(f"Unsupported Plotly {kind} trace field")
        x, y = trace.get("x"), trace.get("y")
        if (
            not isinstance(x, list)
            or not isinstance(y, list)
            or not 0 < len(x) == len(y) <= _MAX_POINTS
            or not all(map(_point, x))
            or not all(map(_point, y))
        ):
            raise ValueError(f"Plotly {kind} requires equally sized x and y data")
        n = len(x)
        if "z" in trace and (
            not isinstance(trace["z"], list)
            or len(trace["z"]) != n
            or not all(v is None or _number(v) for v in trace["z"])
        ):
            raise ValueError(f"Invalid Plotly {kind} z values")
        for nb_key in ("nbinsx", "nbinsy", "ncontours"):
            if nb_key in trace and (type(trace[nb_key]) is not int or not 1 <= trace[nb_key] <= 1000):
                raise ValueError("Invalid Plotly 2D bin/contour count")
        for b_key in ("xbins", "ybins"):
            if b_key in trace and not _valid_bins(trace[b_key]):
                raise ValueError("Invalid Plotly 2D bin bounds")
        if "colorscale" in trace and not _colorscale(trace["colorscale"]):
            raise ValueError("Invalid Plotly colorscale")
        for num_key in ("zmin", "zmax", "zmid"):
            if num_key in trace and not _number(trace[num_key]):
                raise ValueError("Invalid Plotly z bound")
        for bool_key in ("zauto", "showscale", "reversescale"):
            if bool_key in trace and type(trace[bool_key]) is not bool:
                raise ValueError("Invalid Plotly boolean setting")
        if "colorbar" in trace and not _colorbar(trace["colorbar"]):
            raise ValueError("Invalid Plotly colorbar")
        if "contours" in trace and not _valid_contours(trace["contours"]):
            raise ValueError("Invalid Plotly contours")
        if "line" in trace and not _valid_line(trace["line"], allow_dash=True):
            raise ValueError("Invalid Plotly contour line")
        return n

    if kind in ("heatmap", "contour"):
        allowed = _SHARED_TRACE_KEYS | {
            "x",
            "y",
            "z",
            "colorscale",
            "zmin",
            "zmax",
            "zmid",
            "zauto",
            "showscale",
            "colorbar",
            "reversescale",
            "xgap",
            "ygap",
            "hoverongaps",
            "ncontours",
            "contours",
            "line",
        }
        if not trace.keys() <= allowed:
            raise ValueError(f"Unsupported Plotly {kind} trace field")
        if "colorscale" in trace and not _colorscale(trace["colorscale"]):
            raise ValueError("Invalid Plotly colorscale")
        for num_key in ("zmin", "zmax", "zmid", "xgap", "ygap"):
            if num_key in trace and not _number(trace[num_key]):
                raise ValueError("Invalid Plotly heatmap numeric setting")
        for bool_key in ("zauto", "showscale", "reversescale", "hoverongaps"):
            if bool_key in trace and type(trace[bool_key]) is not bool:
                raise ValueError("Invalid Plotly heatmap boolean setting")
        if "colorbar" in trace and not _colorbar(trace["colorbar"]):
            raise ValueError("Invalid Plotly colorbar")
        if "ncontours" in trace and (type(trace["ncontours"]) is not int or not 1 <= trace["ncontours"] <= 1000):
            raise ValueError("Invalid Plotly ncontours")
        if "contours" in trace and not _valid_contours(trace["contours"]):
            raise ValueError("Invalid Plotly contours")
        if "line" in trace and not _valid_line(trace["line"], allow_dash=True):
            raise ValueError("Invalid Plotly contour line")
        return _heatmap_points(trace.get("x"), trace.get("y"), trace.get("z"))

    if kind == "sankey":
        allowed = _SHARED_TRACE_KEYS | {"node", "link", "arrangement", "orientation", "valueformat", "valuesuffix"}
        if not trace.keys() <= allowed:
            raise ValueError("Unsupported Plotly sankey trace field")
        if "arrangement" in trace and trace["arrangement"] not in ("snap", "perpendicular", "freeform", "fixed"):
            raise ValueError("Invalid Plotly sankey arrangement")
        if "orientation" in trace and trace["orientation"] not in ("v", "h"):
            raise ValueError("Invalid Plotly sankey orientation")
        for fmt_key in ("valueformat", "valuesuffix"):
            if fmt_key in trace and not _label(trace[fmt_key]):
                raise ValueError(f"Invalid Plotly sankey {fmt_key}")
        node = trace.get("node")
        link = trace.get("link")
        if not _keys(node, {"label", "color", "pad", "thickness", "line", "x", "y", "customdata", "hovertemplate"}):
            raise ValueError("Invalid Plotly sankey node config")
        assert isinstance(node, dict)
        labels = node.get("label")
        if not isinstance(labels, list) or not 1 <= len(labels) <= 1000 or not all(_label(v) for v in labels):
            raise ValueError("Plotly sankey nodes require 1..1000 valid labels")
        n_nodes = len(labels)
        if "color" in node:
            ncol = node["color"]
            if isinstance(ncol, list):
                if len(ncol) != n_nodes or not all(_color(v) for v in ncol):
                    raise ValueError("Invalid Plotly sankey node colors")
            elif not _color(ncol):
                raise ValueError("Invalid Plotly sankey node color")
        for num_key in ("pad", "thickness"):
            if num_key in node and (not _number(node[num_key]) or node[num_key] < 0):
                raise ValueError("Invalid Plotly sankey node geometry")
        if "line" in node and not _valid_line(node["line"], allow_dash=False):
            raise ValueError("Invalid Plotly sankey node line")
        for coord_key in ("x", "y"):
            if coord_key in node and (
                not isinstance(node[coord_key], list)
                or len(node[coord_key]) != n_nodes
                or not all(_number(v) for v in node[coord_key])
            ):
                raise ValueError("Invalid Plotly sankey node coordinates")
        if "customdata" in node and not _valid_customdata(node["customdata"]):
            raise ValueError("Invalid Plotly sankey node customdata")
        if "hovertemplate" in node:
            nht = node["hovertemplate"]
            if isinstance(nht, list):
                if len(nht) > _MAX_POINTS or not all(_hovertemplate(v) for v in nht):
                    raise ValueError("Invalid Plotly sankey node hovertemplate")
            elif not _hovertemplate(nht):
                raise ValueError("Invalid Plotly sankey node hovertemplate")
        if not _keys(link, {"source", "target", "value", "color", "label", "customdata", "hovertemplate"}):
            raise ValueError("Invalid Plotly sankey link config")
        assert isinstance(link, dict)
        src, tgt, vals = link.get("source"), link.get("target"), link.get("value")
        if (
            not isinstance(src, list)
            or not isinstance(tgt, list)
            or not isinstance(vals, list)
            or not 1 <= len(src) == len(tgt) == len(vals) <= _MAX_POINTS
        ):
            raise ValueError("Plotly sankey links require equal-length source, target, and value arrays")
        if any(type(i) is not int or not 0 <= i < n_nodes for i in src + tgt):
            raise ValueError("Plotly sankey link indices out of bounds")
        if any(s == t for s, t in zip(src, tgt, strict=True)):
            raise ValueError("Plotly sankey links cannot contain self-loops")
        if any(not _number(v) or v < 0 for v in vals):
            raise ValueError("Plotly sankey link values must be finite and non-negative")
        if "color" in link:
            lcol = link["color"]
            if isinstance(lcol, list):
                if len(lcol) != len(src) or not all(_color(v) for v in lcol):
                    raise ValueError("Invalid Plotly sankey link colors")
            elif not _color(lcol):
                raise ValueError("Invalid Plotly sankey link color")
        if "label" in link and (
            not isinstance(link["label"], list)
            or len(link["label"]) != len(src)
            or not all(_label(v) for v in link["label"])
        ):
            raise ValueError("Invalid Plotly sankey link labels")
        if "customdata" in link and not _valid_customdata(link["customdata"]):
            raise ValueError("Invalid Plotly sankey link customdata")
        if "hovertemplate" in link:
            lht = link["hovertemplate"]
            if isinstance(lht, list):
                if len(lht) > _MAX_POINTS or not all(_hovertemplate(v) for v in lht):
                    raise ValueError("Invalid Plotly sankey link hovertemplate")
            elif not _hovertemplate(lht):
                raise ValueError("Invalid Plotly sankey link hovertemplate")
        return n_nodes + len(src)

    if kind == "pie":
        allowed = _SHARED_TRACE_KEYS | {"labels", "values", "hole", "marker", "textinfo", "sort", "direction"}
        if not trace.keys() <= allowed:
            raise ValueError("Unsupported Plotly pie trace field")
        labels, vals = trace.get("labels"), trace.get("values")
        if (
            not isinstance(labels, list)
            or not isinstance(vals, list)
            or not 1 <= len(labels) == len(vals) <= _MAX_POINTS
            or not all(_label(v) for v in labels)
            or not all(_number(v) and v >= 0 for v in vals)
        ):
            raise ValueError("Plotly pie traces require equal-length labels and non-negative values")
        if "hole" in trace and (not _number(trace["hole"]) or not 0 <= trace["hole"] < 1):
            raise ValueError("Invalid Plotly pie hole")
        if "marker" in trace and not _valid_marker(trace["marker"], expected_len=len(labels)):
            raise ValueError("Invalid Plotly pie marker")
        if "textinfo" in trace and not _label(trace["textinfo"]):
            raise ValueError("Invalid Plotly pie textinfo")
        if "sort" in trace and type(trace["sort"]) is not bool:
            raise ValueError("Invalid Plotly pie sort")
        if "direction" in trace and trace["direction"] not in ("clockwise", "counterclockwise"):
            raise ValueError("Invalid Plotly pie direction")
        return len(labels)

    if kind == "table":
        allowed = _SHARED_TRACE_KEYS | {"header", "cells", "columnwidth"}
        if not trace.keys() <= allowed:
            raise ValueError("Unsupported Plotly table trace field")
        if "columnwidth" in trace:
            cw = trace["columnwidth"]
            if isinstance(cw, list):
                if not 1 <= len(cw) <= 256 or not all(_number(v) and v > 0 for v in cw):
                    raise ValueError("Invalid Plotly table columnwidth list")
            elif not (_number(cw) and cw > 0):
                raise ValueError("Invalid Plotly table columnwidth")
        header, cells = trace.get("header"), trace.get("cells")
        if not _valid_table_section(header) or not _valid_table_section(cells):
            raise ValueError("Invalid Plotly table header/cells")
        assert isinstance(header, dict) and isinstance(cells, dict)
        h_vals = header.get("values")
        c_vals = cells.get("values")
        if (
            not isinstance(h_vals, list)
            or not isinstance(c_vals, list)
            or not 1 <= len(h_vals) <= 256
            or len(c_vals) != len(h_vals)
        ):
            raise ValueError("Invalid Plotly table values")
        if not all(
            _point(v) or (isinstance(v, list) and len(v) <= 16 and all(_point(item) for item in v))
            for v in h_vals
        ):
            raise ValueError("Invalid Plotly table header values")
        total = 0
        for col in c_vals:
            if not isinstance(col, list) or len(col) > _MAX_POINTS or not all(_point(v) for v in col):
                raise ValueError("Invalid Plotly table cell column")
            total += len(col)
        if total == 0 or total > _MAX_POINTS:
            raise ValueError("Invalid Plotly table size")
        return total

    if kind in ("parcoords", "splom"):
        allowed = _SHARED_TRACE_KEYS | {"dimensions", "line", "marker", "diagonal", "showupperhalf", "showlowerhalf"}
        if not trace.keys() <= allowed:
            raise ValueError(f"Unsupported Plotly {kind} trace field")
        if "diagonal" in trace:
            diag = trace["diagonal"]
            if not _keys(diag, {"visible"}) or ("visible" in diag and type(diag["visible"]) is not bool):
                raise ValueError("Invalid Plotly splom diagonal config")
        for half_key in ("showupperhalf", "showlowerhalf"):
            if half_key in trace and type(trace[half_key]) is not bool:
                raise ValueError(f"Invalid Plotly {kind} {half_key}")
        dims = trace.get("dimensions")
        if not isinstance(dims, list) or not 1 <= len(dims) <= 64:
            raise ValueError(f"Plotly {kind} requires 1..64 dimensions")
        dim_len = None
        for dim in dims:
            if not _keys(dim, {"label", "values", "range", "tickvals", "ticktext"}) or not _label(dim.get("label")):
                raise ValueError("Invalid Plotly dimension")
            vals = dim.get("values")
            if not isinstance(vals, list) or not 1 <= len(vals) <= _MAX_POINTS:
                raise ValueError("Invalid Plotly dimension values")
            if kind == "parcoords":
                if not all(_number(v) for v in vals):
                    raise ValueError("Plotly parcoords dimension values must be finite numbers")
            else:
                if not all(_point(v) for v in vals):
                    raise ValueError("Invalid Plotly splom dimension values")
            if "range" in dim:
                drange = dim["range"]
                if (
                    type(drange) is not list
                    or len(drange) != 2
                    or not all(_number(v) for v in drange)
                    or drange[0] > drange[1]
                ):
                    raise ValueError("Invalid Plotly dimension range")
            if "tickvals" in dim:
                tv = dim["tickvals"]
                if not isinstance(tv, list) or len(tv) > 256 or not all(_number(v) for v in tv):
                    raise ValueError("Invalid Plotly dimension tickvals")
            if "ticktext" in dim:
                tt = dim["ticktext"]
                if not isinstance(tt, list) or len(tt) > 256 or not all(_label(v) for v in tt):
                    raise ValueError("Invalid Plotly dimension ticktext")
            if dim_len is None:
                dim_len = len(vals)
            elif len(vals) != dim_len:
                raise ValueError("Plotly dimensions must have equal length")
        assert dim_len is not None
        if "marker" in trace and not _valid_marker(trace["marker"], expected_len=dim_len):
            raise ValueError("Invalid Plotly marker")
        if "line" in trace and not _valid_marker(trace["line"], expected_len=dim_len):
            raise ValueError("Invalid Plotly parcoords line")
        return dim_len

    if kind in ("treemap", "sunburst"):
        allowed = _SHARED_TRACE_KEYS | {"labels", "parents", "values", "branchvalues", "marker", "maxdepth"}
        if not trace.keys() <= allowed:
            raise ValueError(f"Unsupported Plotly {kind} trace field")
        if "branchvalues" in trace and trace["branchvalues"] not in ("total", "remainder"):
            raise ValueError(f"Invalid Plotly {kind} branchvalues")
        if "maxdepth" in trace and (type(trace["maxdepth"]) is not int or not -1 <= trace["maxdepth"] <= 64):
            raise ValueError(f"Invalid Plotly {kind} maxdepth")
        labels, parents = trace.get("labels"), trace.get("parents")
        if (
            not isinstance(labels, list)
            or not isinstance(parents, list)
            or not 1 <= len(labels) == len(parents) <= _MAX_POINTS
            or not all(_label(v) for v in labels)
            or not all(_label(v) for v in parents)
        ):
            raise ValueError(f"Plotly {kind} requires equal-length labels and parents")
        if "values" in trace and (
            not isinstance(trace["values"], list)
            or len(trace["values"]) != len(labels)
            or not all(_number(v) and v >= 0 for v in trace["values"])
        ):
            raise ValueError(f"Invalid Plotly {kind} values")
        if "marker" in trace and not _valid_marker(trace["marker"], expected_len=len(labels)):
            raise ValueError("Invalid Plotly marker")
        return len(labels)

    if kind == "scatterpolar":
        allowed = _SHARED_TRACE_KEYS | {"r", "theta", "mode", "fill", "fillcolor", "marker", "line"}
        if not trace.keys() <= allowed:
            raise ValueError("Unsupported Plotly scatterpolar trace field")
        if "fill" in trace and trace["fill"] not in ("none", "toself", "tonext"):
            raise ValueError("Invalid Plotly scatterpolar fill")
        r_vals, theta_vals = trace.get("r"), trace.get("theta")
        if (
            not isinstance(r_vals, list)
            or not isinstance(theta_vals, list)
            or not 1 <= len(r_vals) == len(theta_vals) <= _MAX_POINTS
            or not all(_point(v) for v in r_vals)
            or not all(_point(v) for v in theta_vals)
        ):
            raise ValueError("Plotly scatterpolar requires equal-length r and theta")
        if "marker" in trace and not _valid_marker(trace["marker"], expected_len=len(r_vals)):
            raise ValueError("Invalid Plotly scatterpolar marker")
        if "line" in trace and not _valid_line(trace["line"], allow_dash=True):
            raise ValueError("Invalid Plotly scatterpolar line")
        if "fillcolor" in trace and not _color(trace["fillcolor"]):
            raise ValueError("Invalid Plotly fillcolor")
        return len(r_vals)

    raise ValueError("Unsupported Plotly trace type")


def _coordinate_refs(value: dict) -> bool:
    for axis in "xy":
        ref = value.get(axis + "ref", "paper")
        if ref != "paper" and not (
            isinstance(ref, str)
            and ref.startswith(axis)
            and _AXIS_REF_RE.fullmatch(ref)
        ):
            return False
    return True


def _valid_annotation(value: Any) -> bool:
    allowed = {
        "x",
        "y",
        "text",
        "xref",
        "yref",
        "showarrow",
        "ax",
        "ay",
        "xanchor",
        "yanchor",
        "align",
        "font",
        "bgcolor",
        "bordercolor",
        "borderwidth",
        "textangle",
        "yshift",
    }
    if not _keys(value, allowed) or not _hovertemplate(value.get("text")):
        return False
    for coord in ("x", "y"):
        if coord in value and not _point(value[coord]):
            return False
    if not _coordinate_refs(value):
        return False
    if "yshift" in value and not (
        _number(value["yshift"]) and abs(value["yshift"]) <= 500
    ):
        return False
    if "showarrow" in value and type(value["showarrow"]) is not bool:
        return False
    for num_key in ("ax", "ay", "borderwidth", "textangle"):
        if num_key in value and not _number(value[num_key]):
            return False
    if "xanchor" in value and value["xanchor"] not in ("auto", "left", "center", "right"):
        return False
    if "yanchor" in value and value["yanchor"] not in ("auto", "top", "middle", "bottom"):
        return False
    if "align" in value and value["align"] not in ("left", "center", "right"):
        return False
    if "font" in value and not _font(value["font"]):
        return False
    for col_key in ("bgcolor", "bordercolor"):
        if col_key in value and not _color(value[col_key]):
            return False
    return True


def _valid_shape(value: Any) -> bool:
    allowed = {"type", "x0", "x1", "y0", "y1", "xref", "yref", "line", "fillcolor", "opacity", "layer"}
    if not _keys(value, allowed):
        return False
    if value.get("type") not in ("line", "rect", "circle"):
        return False
    for coord in ("x0", "x1", "y0", "y1"):
        if coord in value and not _point(value[coord]):
            return False
    if not _coordinate_refs(value):
        return False
    if "line" in value and not _valid_line(value["line"], allow_dash=True):
        return False
    if "fillcolor" in value and not _color(value["fillcolor"]):
        return False
    if "opacity" in value and (not _number(value["opacity"]) or not 0 <= value["opacity"] <= 1):
        return False
    if "layer" in value and value["layer"] not in ("above", "below"):
        return False
    return True


def _valid_margin(value: Any) -> bool:
    if not _keys(value, {"l", "r", "t", "b", "pad"}):
        return False
    return all(_number(v) and 0 <= v <= 500 for v in value.values())


def _valid_legend(value: Any) -> bool:
    allowed = {"orientation", "x", "y", "xanchor", "yanchor", "title", "font", "bgcolor", "bordercolor", "borderwidth", "traceorder"}
    if not _keys(value, allowed):
        return False
    if "orientation" in value and value["orientation"] not in ("v", "h"):
        return False
    for coord in ("x", "y", "borderwidth"):
        if coord in value and not _number(value[coord]):
            return False
    if "xanchor" in value and value["xanchor"] not in ("auto", "left", "center", "right"):
        return False
    if "yanchor" in value and value["yanchor"] not in ("auto", "top", "middle", "bottom"):
        return False
    if "title" in value and not _title(value["title"]):
        return False
    if "font" in value and not _font(value["font"]):
        return False
    for col in ("bgcolor", "bordercolor"):
        if col in value and not _color(value[col]):
            return False
    if "traceorder" in value and not _label(value["traceorder"]):
        return False
    return True


def _valid_grid(value: Any) -> bool:
    if not _keys(value, {"rows", "columns", "pattern", "subplots"}):
        return False
    for dim in ("rows", "columns"):
        if dim in value and (type(value[dim]) is not int or not 1 <= value[dim] <= 6):
            return False
    if "pattern" in value and value["pattern"] not in ("independent", "coupled"):
        return False
    if "subplots" in value:
        subs = value["subplots"]
        if not isinstance(subs, list) or len(subs) > 6:
            return False
        for row in subs:
            if (
                not isinstance(row, list)
                or len(row) > 6
                or not all(
                    isinstance(cell, str)
                    and (cell == "" or _SUBPLOT_REF_RE.fullmatch(cell) is not None)
                    for cell in row
                )
            ):
                return False
    return True


def validated_plotly_figure(content: bytes) -> dict[str, Any]:
    """Allow bounded numeric and categorical data with inert appearance fields."""
    if not 0 < len(content) <= _MAX_CUSTOM_BYTES:
        raise ValueError("Invalid Plotly JSON size")
    try:
        value = json.loads(content.decode("utf-8"), parse_constant=_reject_constant)
    except (UnicodeError, RecursionError, json.JSONDecodeError) as error:
        raise ValueError("Invalid Plotly JSON") from error
    if not _keys(value, {"data", "layout"}):
        raise ValueError("Unsupported Plotly figure fields")
    data = value.get("data")
    if not isinstance(data, list) or not 0 < len(data) <= 24:
        raise ValueError("Invalid number of Plotly traces")
    if sum(_trace_points(trace) for trace in data) > _MAX_POINTS:
        raise ValueError("Plotly figure exceeds the point budget")
    layout = value.get("layout", {})
    if not _keys(layout, _LAYOUT_KEYS):
        raise ValueError("Unsupported Plotly layout fields")
    if (
        ("title" in layout and not _title(layout["title"]))
        or any(axis in layout and not _axis(layout[axis]) for axis in _AXIS_NAMES)
        or ("showlegend" in layout and type(layout["showlegend"]) is not bool)
        or ("autosize" in layout and type(layout["autosize"]) is not bool)
        or (
            "barmode" in layout
            and layout["barmode"] not in ("group", "stack", "relative", "overlay")
        )
        or ("boxmode" in layout and layout["boxmode"] not in ("group", "overlay"))
        or ("violinmode" in layout and layout["violinmode"] not in ("group", "overlay"))
        or ("bargap" in layout and (not _number(layout["bargap"]) or not 0 <= layout["bargap"] <= 1))
        or ("violingap" in layout and (not _number(layout["violingap"]) or not 0 <= layout["violingap"] <= 1))
        or ("width" in layout and (not _number(layout["width"]) or not 100 <= layout["width"] <= 4096))
        or ("height" in layout and (not _number(layout["height"]) or not 100 <= layout["height"] <= 4096))
        or ("margin" in layout and not _valid_margin(layout["margin"]))
        or ("legend" in layout and not _valid_legend(layout["legend"]))
        or ("font" in layout and not _font(layout["font"]))
        or ("hovermode" in layout and layout["hovermode"] not in ("x", "y", "closest", False, "x unified", "y unified"))
        or ("uirevision" in layout and not (_label(layout["uirevision"]) or _number(layout["uirevision"]) or type(layout["uirevision"]) is bool))
        or ("paper_bgcolor" in layout and not _color(layout["paper_bgcolor"]))
        or ("plot_bgcolor" in layout and not _color(layout["plot_bgcolor"]))
        or ("grid" in layout and not _valid_grid(layout["grid"]))
    ):
        raise ValueError("Invalid Plotly layout")
    if "annotations" in layout:
        anns = layout["annotations"]
        if not isinstance(anns, list) or len(anns) > _MAX_ANNOTATIONS or not all(_valid_annotation(a) for a in anns):
            raise ValueError("Invalid Plotly layout annotations")
    if "shapes" in layout:
        shapes = layout["shapes"]
        if not isinstance(shapes, list) or len(shapes) > _MAX_SHAPES or not all(_valid_shape(s) for s in shapes):
            raise ValueError("Invalid Plotly layout shapes")
    try:
        json.dumps(value, allow_nan=False)
    except (TypeError, ValueError) as error:
        raise ValueError("Plotly figure must be strict finite JSON") from error
    return value


@lru_cache(maxsize=1)
def _plotly_bundle() -> bytes:
    try:
        with gzip.open(_ASSETS / "plotly-strict.min.js.gz", "rb") as stream:
            source = stream.read(_BUNDLE_BYTES + 1)
    except (OSError, EOFError) as error:
        raise ValueError("Local Plotly bundle is unavailable") from error
    if (
        len(source) != _BUNDLE_BYTES
        or hashlib.sha256(source).hexdigest() != _BUNDLE_SHA
    ):
        raise ValueError("Local Plotly bundle failed its integrity check")
    return source


_FRAME_JS = b"""
const payload = JSON.parse(document.getElementById('figure-data').textContent);
const chart = document.getElementById('plot');
const status = document.getElementById('plot-status');
const stageFilter = document.getElementById('stage-filter');
const stages = payload.figure._stages || [];
const {data} = payload.figure;
const css = getComputedStyle(document.documentElement);
const ink = css.getPropertyValue('--ink').trim();
const paper = css.getPropertyValue('--paper').trim();
const grid = css.getPropertyValue('--grid').trim();
const figLayout = payload.figure.layout || {};
const defaultMargin = {t: figLayout.title ? 52 : 20, b: 54, l: 60, r: 30};
const layout = Object.assign({
  autosize: true, paper_bgcolor: paper, plot_bgcolor: paper,
  font: {family: 'system-ui, -apple-system, sans-serif', size: 12, color: ink},
  legend: {orientation: 'h', y: -0.24},
  hovermode: 'closest',
  hoverlabel: {bgcolor: paper, bordercolor: grid, font: {color: ink, size: 12}},
}, figLayout, {
  margin: Object.assign({}, defaultMargin, figLayout.margin || {}),
});
for (const prefix of ['xaxis', 'yaxis']) {
  for (let panel = 1; panel <= 12; panel++) {
    const axis = panel === 1 ? prefix : prefix + panel;
    if (panel > 1 && !layout[axis]) continue;
    layout[axis] = Object.assign({
      gridcolor: grid, zerolinecolor: grid, automargin: true,
    }, layout[axis] || {});
  }
}
const panelColumns = new Set(
  Object.entries(layout).filter(([key, axis]) =>
    /^xaxis(?:[2-9]|1[0-2])?$/.test(key) && Array.isArray(axis.domain)
  ).map(([, axis]) => axis.domain[0])
);
if (panelColumns.size > 1) {
  chart.style.minWidth = (250 * panelColumns.size + 110) + 'px';
}
function webglAvailable() {
  try {
    const canvas = document.createElement('canvas');
    const context = canvas.getContext('webgl2') || canvas.getContext('webgl');
    if (!context) return false;
    context.getExtension('WEBGL_lose_context')?.loseContext();
    return true;
  } catch (_) { return false; }
}
const hasWebGL = webglAvailable();
const activeGlContexts = new Set();
for (const trace of data) {
  if (trace.type !== 'scattergl') continue;
  const ctxKey = (trace.xaxis || 'x') + '|' + (trace.yaxis || 'y');
  if (!hasWebGL || (!activeGlContexts.has(ctxKey) && activeGlContexts.size >= 6)) {
    trace.type = 'scatter';
  } else {
    activeGlContexts.add(ctxKey);
  }
}
for (const stage of stages) {
  const option = document.createElement('option');
  option.value = stage;
  option.textContent = stage;
  stageFilter.append(option);
}
const config = {
  responsive: true, displaylogo: false, displayModeBar: true, scrollZoom: false,
  showSendToCloud: false,
  modeBarButtonsToRemove: ['lasso2d', 'select2d', 'toImage', 'sendChartToCloud'],
};
function report(type, extra) { window.parent.postMessage(Object.assign({type}, extra || {}), '*'); }
function failure() {
  status.hidden = false;
  status.textContent = 'The interactive plot could not be rendered.';
  report('studio-plotly-error');
}
window.addEventListener('pagehide', () => {
  try { if (window.Plotly && chart.data) Plotly.purge(chart); } catch (_) {}
});
(async () => {
  try {
    if (!window.Plotly || typeof Plotly.newPlot !== 'function') { failure(); return; }
    if (chart.data) Plotly.purge(chart);
    await Plotly.newPlot(chart, data, layout, config);
    status.hidden = true;
    document.getElementById('stage-control').hidden = stages.length === 0;
    stageFilter.addEventListener('change', () => {
      const selected = stageFilter.value;
      Plotly.restyle(chart, {visible: data.map(trace =>
        selected === 'all' || trace.meta === selected
      )});
    });
    report('studio-plotly-ready', {height: Number.isFinite(layout.height) ? layout.height : null});
  } catch (_) { failure(); }
})();
"""


def render_plotly_frame(figure: dict[str, Any], theme: str) -> tuple[bytes, str]:
    """Make the complete frame from checked data, with no remote dependencies."""
    mode = theme if theme in {"light", "dark"} else "light"
    nonce = secrets.token_urlsafe(24)
    payload = json.dumps({"figure": figure}, allow_nan=False, ensure_ascii=True)
    payload = (
        payload.replace("<", r"\u003c").replace(">", r"\u003e").replace("&", r"\u0026")
    )
    start = f"""<!doctype html>
<html lang="en" data-theme="{mode}"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Interactive research figure</title>
<style nonce="{nonce}">
:root{{--ink:#1c1c1e;--paper:#fff;--grid:#ddd;color-scheme:light}}
:root[data-theme=dark]{{--ink:#ececf0;--paper:#1e1e1e;--grid:#444;color-scheme:dark}}
body{{margin:0;background:var(--paper);color:var(--ink);font:13px/1.4 system-ui,-apple-system,sans-serif;height:100vh;display:flex;flex-direction:column;overflow:auto}}
#stage-control{{padding:6px 12px;background:var(--paper);border-bottom:1px solid var(--grid);flex:none}}
#stage-control[hidden]{{display:none}}
select{{font:inherit;margin-inline-start:6px}}
#plot{{width:100%;flex:1 1 auto;min-height:260px}}
#plot-status{{padding:8px 12px}}
</style></head>
<body><label id="stage-control" hidden>Stage
<select id="stage-filter" aria-label="Stage">
<option value="all">All stages</option></select>
</label><div id="plot" aria-label="Interactive research figure"></div>
<p id="plot-status" role="status">Loading interactive figure…</p>
<script id="figure-data" type="application/json" nonce="{nonce}">{payload}</script>
<script nonce="{nonce}">""".encode()
    body = b"".join(
        (
            start,
            _plotly_bundle(),
            f'\n</script><script nonce="{nonce}">'.encode(),
            _FRAME_JS,
            b"\n</script></body></html>",
        )
    )
    return body, nonce
