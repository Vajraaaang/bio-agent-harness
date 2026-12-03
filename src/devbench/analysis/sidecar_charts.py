"""Shared encodings for bounded RNA chart sidecars and their two renderers."""

from __future__ import annotations

import math
import re
import unicodedata
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from .plot_palettes import OKABE_ITO

Coordinate = float | str | None
Bounds = tuple[float, float]
Quantiles = tuple[float, float, float, float, float]

_GENES = (
    "gene",
    "gene_symbol",
    "gene_id",
    "marker",
    "program",
    "pathway",
    "feature_label",
)
_STAGES = ("timepoint", "stage", "age", "pseudotime", "step")
_GROUPS = ("group", "condition", "cell_type", "cluster", "category", "batch")
_LABELS = ("label", "name", "metric", "study_id", "study", *_GENES, *_GROUPS)
_EXPR = (
    "mean",
    "median",
    "mean_expression",
    "median_expression",
    "mean_expr",
    "expression",
)
_FRACTION = ("fraction", "fraction_expressing", "fraction_expressed", "proportion")
_PERCENT = ("percent", "percentage", "pct_expressing", "percent_expressing")
_MEASURES = (
    "value",
    "y",
    *_EXPR,
    "score",
    "estimate",
    "effect",
    "log2fc",
    *_FRACTION,
    *_PERCENT,
    "frequency",
    "count",
    "n",
    "total",
    "rate",
)
_EFFECT = ("log2fc", "logfc", "log2foldchange", "effect", "estimate", "coefficient")
_ABUNDANCE = (
    "base_mean",
    "basemean",
    "mean_expr",
    "mean_expression",
    "mean_normalized_count",
    "aveexpr",
    "logcpm",
)
_RAW_P = ("p_value", "pvalue", "pval")
_ADJUSTED_P = (
    "q_value",
    "qvalue",
    "padj",
    "fdr",
    "adj_p_val",
    "adj.p.val",
    "bh_q",
    "spatial_fdr",
)
_LOW = ("lower", "ci_lower", "ci_low", "credible interval lower")
_HIGH = ("upper", "ci_upper", "ci_high", "credible interval upper")
_QUANTILES = (
    ("min", "minimum", "lower", "p0", "whisker_low"),
    ("q1", "p25", "q25"),
    ("median", "q2", "p50", "q50"),
    ("q3", "p75", "q75"),
    ("max", "maximum", "upper", "p100", "whisker_high"),
)
CHART_TYPES = frozenset(
    {
        "dot",
        "dotplot",
        "heatmap",
        "box",
        "violin",
        "bar",
        "diverging_bar",
        "grouped_bar",
        "stacked_bar",
        "scatter",
        "scattergl",
        "line",
        "interval",
    }
)
FACET_CHART_TYPES = CHART_TYPES - {"heatmap", "box", "violin"}
MAX_FACETS = 12
MAX_REFERENCE_LINES = 4

# The same inert text grammar as Studio. Angle brackets in numeric comparisons
# are escaped only on the HTML-facing Plotly output.
_UNSAFE = re.compile(
    r"<[a-zA-Z/!?]|[\x00-\x1f]|://|(?:javascript|data|blob):|^\s*//", re.I
)
_CONTACT_IDENTIFIER = re.compile(
    r"(?<=[^\s@])@(?=[^\s@])|\b\d{3}[- ]\d{2}[- ]\d{4}\b|"
    r"(?<!\d)(?:\+?1[-. ]?)?\(?\d{3}\)?[-. ]\d{3}[-. ]\d{4}(?!\d)"
)


def has_contact_identifier(text: str) -> bool:
    return bool(_CONTACT_IDENTIFIER.search(unicodedata.normalize("NFKC", text)))


def _label(value: Any) -> str:
    if type(value) not in (str, int, float):
        raise ValueError("Chart category or axis label is missing")
    text = str(value).strip()
    escaped_length = len(text) + 3 * (text.count("<") + text.count(">"))
    if (
        not text
        or len(text) > 240
        or escaped_length > 250
        or _UNSAFE.search(text)
        or has_contact_identifier(text)
    ):
        raise ValueError("Invalid chart category or axis label")
    return text


def _public_label(value: Any) -> str:
    # These annotations are shown verbatim in public figure titles and keys.
    # Receipt intake independently checks regulated field names in every cell.
    text = _label(value)
    normalized = unicodedata.normalize("NFKC", text)
    if type(value) in (int, float):
        _number(value)
    if (
        len(text) > 64
        or re.search(r"@|[\\]|(?:^|\s)/", normalized)
        or re.fullmatch(r"[+-]?(?:nan|inf(?:inity)?)", normalized, flags=re.I)
        or any(unicodedata.category(c).startswith("C") for c in normalized)
    ):
        raise ValueError(
            "Facet and reference labels require short public aggregate names"
        )
    return text


def _number(value: Any) -> float | None:
    if value is None:
        return None
    if type(value) not in (int, float) or not -1e300 <= value <= 1e300:
        raise ValueError("Chart quantities must be finite bounded numbers or null")
    return float(value)


def _measure(row: dict, name: str) -> float | None:
    value = _number(row[name])
    maximum = 1 if name in _FRACTION else 100 if name in _PERCENT else None
    if maximum is not None and value is not None and not 0 <= value <= maximum:
        raise ValueError("Chart fraction or percentage outside its scale")
    return value


def _bounds(row: dict, low: str, high: str, value: float | None) -> Bounds | None:
    if not low and not high:
        return None
    if not low or not high:
        raise ValueError("Both lower and upper interval columns are required")
    a, b = _number(row[low]), _number(row[high])
    if a is None and b is None:
        return None
    if a is None or b is None or value is None or not a <= value <= b:
        raise ValueError("Finite interval bounds must contain their estimate")
    return a, b


@dataclass(frozen=True)
class ChartPoint:
    x: Coordinate
    y: Coordinate
    group: str = ""
    color: float | None = None
    fraction: float | None = None
    bounds: Bounds | None = None
    quantiles: Quantiles | None = None
    label: str = ""
    facet: str = ""
    source_index: int = -1


@dataclass
class Chart:
    kind: str
    x_label: str
    y_label: str
    points: list[ChartPoint] = field(default_factory=list)
    color_label: str = ""
    size_label: str = ""
    notes: list[str] = field(default_factory=list)
    display_transforms: tuple[str, str] | None = None
    facet_scales: str = "shared"
    reference_lines: list[dict] = field(default_factory=list)
    source: Chart | None = field(default=None, repr=False)

    def panels(self) -> list[tuple[str, Chart]]:
        if not self.points or not self.points[0].facet:
            return [("", self)]
        facets: dict[str, list[ChartPoint]] = {}
        for point in self.points:
            facets.setdefault(point.facet, []).append(point)
        return [
            (label, replace(self, points=points, source=self))
            for label, points in facets.items()
        ]

    def categories(self, axis: str) -> dict[str, int]:
        shared = self.source if axis == "x" or self.facet_scales == "shared" else None
        values = (getattr(point, axis) for point in (shared or self).points)
        ordered = dict.fromkeys(v for v in values if isinstance(v, str))
        return {label: i for i, label in enumerate(ordered)}

    def grouped(self) -> dict[str, list[tuple[int, ChartPoint]]]:
        groups: dict[str, list[tuple[int, ChartPoint]]] = defaultdict(list)
        for i, point in enumerate(self.points):
            groups[point.group].append(
                (i if point.source_index < 0 else point.source_index, point)
            )
        return groups

    def visible(self, point: ChartPoint) -> bool:
        return (
            point.x is not None
            and point.y is not None
            and (not self.color_label or point.color is not None)
            and (not self.size_label or point.fraction is not None)
        )

    def color_scale(self) -> dict[str, Any] | None:
        if not self.color_label:
            return None
        source = self.source or self
        values = [
            p.color for p in source.points if source.visible(p) and p.color is not None
        ]
        lo, hi = (min(values), max(values)) if values else (0.0, 1.0)
        diverging = lo < 0 < hi
        if diverging:
            hi = max(-lo, hi)
            lo = -hi
        return {
            "label": self.color_label,
            "unit": "recorded scale",
            "domain": [lo, hi],
            "palette": ("vik" if diverging else "batlow")
            if self.source
            else ("RdBu_r" if diverging else "viridis"),
            "center": 0 if diverging else None,
        }

    def ordered(
        self, items: list[tuple[int, ChartPoint]]
    ) -> list[tuple[int, ChartPoint]]:
        categories = self.categories("x")

        def key(item: tuple[int, ChartPoint]) -> float:
            value = item[1].x
            if isinstance(value, str):
                return categories[value]
            return math.inf if value is None else value

        return sorted(items, key=key)


class _Table:
    def __init__(self, data: dict):
        columns, rows = data["columns"], data["rows"]
        if not 1 <= len(columns) <= 32 or not 1 <= len(rows) <= 4096:
            raise ValueError("Chart dimensions exceed the sidecar budget")
        self.names = {str(c).casefold(): str(c) for c in columns}
        if len(self.names) != len(columns):
            raise ValueError("Ambiguous chart column names")
        self.rows = [dict(zip(self.names, r, strict=True)) for r in rows]
        self.facet_column = _facet_column(data, self.names)
        if self.facet_column:
            self.names.pop(
                self.facet_column
            )  # A stratum cannot double as a measured axis.
        axes = data.get("axis_labels")
        self.axes = (
            {k: _label(v) for k, v in axes.items()} if isinstance(axes, dict) else {}
        )
        self.plot_kind = str(data.get("plot_kind") or "").casefold()
        self.capability = str(data.get("capability_id") or "")
        self.encoding = str(data.get("color_encoding") or "").casefold()

    def find(self, names: Sequence[str], *, exclude: str = "") -> str:
        return next((n for n in names if n in self.names and n != exclude), "")

    def label(self, role: str, col: str) -> str:
        return _label(self.axes.get(role, self.names.get(col, col)))

    def chart(self, kind: str, x: str, y: str) -> Chart:
        return Chart(kind, self.label("x", x), self.label("y", y))


def _grid(table: _Table, kind: str) -> Chart | None:
    y = table.find((*_GENES, "y", "label", "metric"))
    x = table.find((*_STAGES, *_GROUPS, "x"), exclude=y)
    measure = table.find((*_EXPR, "value", "score", "estimate", "z"), exclude=y)
    if kind == "heatmap" and y and not x:
        # Pre-existing wide summary receipts retain their column labels.
        fields = [n for n in table.names if n != y]
        if fields and all(
            row[n] is None or type(row[n]) in (int, float)
            for row in table.rows
            for n in fields
        ):
            chart = table.chart(kind, "Group", y)
            if len(table.rows) * len(fields) > 100_000:
                raise ValueError("Heatmap exceeds the bounded Plotly grid")
            chart.color_label = table.label("color", "value")
            chart.points = [
                ChartPoint(
                    _label(table.names[n]), _label(row[y]), color=_number(row[n])
                )
                for row in table.rows
                for n in fields
            ]
            return chart
        return None
    fraction = table.find((*_FRACTION, *_PERCENT))
    if not (x and y and measure) or (kind == "dotplot" and not fraction):
        raise ValueError(
            "Grid chart needs a feature, group and value; dots also require a fraction"
        )
    chart = table.chart(kind, x, y)
    chart.color_label = table.label("color", measure)
    chart.size_label = table.label("size", fraction) if kind == "dotplot" else ""
    for row in table.rows:
        size = _measure(row, fraction) if kind == "dotplot" else None
        if size is not None and fraction in _PERCENT:
            size /= 100
        chart.points.append(
            ChartPoint(
                _label(row[x]),
                _label(row[y]),
                color=_measure(row, measure),
                fraction=size,
            )
        )
    return chart


def _bar_line(table: _Table, kind: str) -> Chart | None:
    x = table.find((*_STAGES, "x", "category", *_GROUPS, *_LABELS))
    y = table.find(_MEASURES, exclude=x)
    if kind == "diverging_bar":
        x = table.find(("category", "component", "contrast", "term", x))
        y = table.find(
            ("effect", "delta", "change", "signed_effect", "estimate", *_EFFECT, y)
        )
    series = table.find(
        (
            "series",
            *_GENES,
            "cell_type",
            "cluster",
            *_GROUPS,
            "track",
            "domain",
            "status",
            "batch",
            "mode",
            "role",
            "label",
        ),
        exclude=x,
    )
    if kind in {"stacked_bar", "grouped_bar"} and not (x and y and series):
        raise ValueError("Grouped and stacked bars need category, series and value")
    if kind == "diverging_bar" and not (x and y):
        raise ValueError("Diverging bars need a category and a signed numeric effect")
    if not (x and y):
        return None
    if kind in {"bar", "diverging_bar"}:
        series = ""
    chart = table.chart(kind, x, y)
    low, high = (table.find(_LOW), table.find(_HIGH)) if kind == "line" else ("", "")
    numeric_x = kind == "line" and any(
        type(row[x]) in (int, float) for row in table.rows
    )
    for row in table.rows:
        axis = _number(row[x]) if numeric_x else _label(row[x])
        val = _measure(row, y)
        chart.points.append(
            ChartPoint(
                axis,
                val,
                group=_label(row[series]) if series else "",
                bounds=_bounds(row, low, high, val),
            )
        )
    return chart


def _distribution(table: _Table, kind: str) -> Chart:
    x = table.find((*_STAGES, "group", "category", *_GROUPS, "label", "metric", "x"))
    fields = [table.find(aliases) for aliases in _QUANTILES]
    if not x or not all(fields):
        raise ValueError(
            "Summary box or violin needs group, min, q1, median, q3 and max"
        )
    chart = table.chart(kind, x, fields[2])
    for row in table.rows:
        q = [_number(row[n]) for n in fields]
        known = [v for v in q if v is not None]
        if known != sorted(known):
            raise ValueError("Chart quantiles must be nondecreasing")
        quantiles = (
            (known[0], known[1], known[2], known[3], known[4])
            if len(known) == 5
            else None
        )
        chart.points.append(
            ChartPoint(_label(row[x]), q[2] if quantiles else None, quantiles=quantiles)
        )
    if kind == "violin":
        chart.notes.append(
            "Width represents quartile mass per unit within each group. "
            "Ties are horizontal lines. Five-number summaries only."
        )
    return chart


def _interval(table: _Table) -> Chart | None:
    label, value = (
        table.find(_LABELS),
        table.find(("estimate", "effect", "coefficient", "value", "mean")),
    )
    low, high = table.find(_LOW), table.find(_HIGH)
    if not (label and value) or not (low or high):
        return None  # Legacy coefficient / SE recipes remain available.
    chart = table.chart("interval", value, label)
    condition = ""
    if (
        table.capability == "scrna_sccoda"
        and value == "effect"
        and {"condition", "cell_type"} <= table.names.keys()
    ):
        label, condition = "cell_type", "condition"
        chart = Chart(
            "interval",
            "Relative log coefficient",
            "Cell type",
            display_transforms=("identity", "categorical"),
        )
    for row in table.rows:
        estimate = _number(row[value])
        category = _label(row[label])
        group = _label(row[condition]) if condition else ""
        chart.points.append(
            ChartPoint(
                estimate,
                category,
                group=group,
                bounds=_bounds(row, low, high, estimate),
                label=f"{category} · {group}" if group else category,
            )
        )
    return chart


def _probability(row: dict, name: str, raw_p: str) -> float | None:
    p = _number(row[raw_p]) if raw_p else None
    value = _number(row[name])
    if any(n is not None and not 0 <= n <= 1 for n in (p, value)):
        raise ValueError("Probability outside [0,1]")
    if name in _ADJUSTED_P and value is not None and p is not None and value < p:
        raise ValueError("Adjusted probability below its unadjusted p-value")
    return value


def _volcano(table: _Table, kind: str, x: str, prob: str) -> Chart:
    q = prob in _ADJUSTED_P
    metric = {"q_value": "BH q", "bh_q": "BH q"}.get(prob, table.names[prob])
    symbol = "q" if q else "p"
    raw_p = table.find(_RAW_P)
    chart = Chart(
        kind,
        *volcano_axis_labels(table.capability, table.names[x], table.names[prob]),
        display_transforms=("identity", "-log10"),
    )
    label = table.find(_LABELS)
    zeros = 0
    for row in table.rows:
        effect, v = _number(row[x]), _probability(row, prob, raw_p)
        zeros += int(v == 0 and effect is not None)
        chart.points.append(
            ChartPoint(
                effect,
                -math.log10(v) if v else None,
                label=_label(row[label]) if label and row[label] is not None else "",
            )
        )
    if (
        zeros
        and not table.facet_column
        and not any(chart.visible(p) for p in chart.points)
    ):
        chart = Chart(
            "bar",
            "Probability",
            "Gene count",
            [ChartPoint(f"{metric} = 0 (omitted from -log10({symbol}))", float(zeros))],
        )
        prefix = "All " if zeros == len(table.rows) else ""
        chart.notes.append(
            f"{prefix}{zeros} genes have {metric} = 0 "
            f"(no finite -log10({symbol}); no floor substituted)"
        )
    elif zeros:
        chart.notes.append(f"{zeros} with {prob}=0 omitted from -log10 (no floor)")
    return chart


def _scatter_color(table: _Table, x: str, y: str) -> tuple[str, bool]:
    continuous = (
        "expression",
        "gene_expression",
        "mean_expression",
        "color_value",
        "value",
        "score",
        *_EXPR,
    )
    discrete = (*_GROUPS, "stage", "timepoint", "status")
    candidates = (table.encoding, "color", *continuous, *discrete)
    color = table.find([n for n in candidates if n not in {x, y}])
    if not color or color in discrete:
        return color, False
    return color, color in continuous or any(
        type(r[color]) in (int, float) for r in table.rows
    )


def volcano_result_fields(columns: Sequence[str]) -> dict[str, str]:
    """Choose observed DE result fields without exposing unrelated source columns."""
    aliases = {
        "label": _GENES,
        "effect": _EFFECT,
        "p": _RAW_P,
        "q": _ADJUSTED_P,
        "status": ("estimate_status",),
    }
    names = {name.casefold(): name for name in columns}
    return {
        role: names[match]
        for role, choices in aliases.items()
        if (match := next((key for key in choices if key in names), ""))
    }


def volcano_axis_labels(
    capability: str, effect: str, probability: str
) -> tuple[str, str]:
    return _effect_label(capability, effect), f"-log10({_label(probability)})"


def _effect_label(capability: str, effect: str) -> str:
    if capability == "scrna_pseudobulk_dreamlet" and effect.casefold() == "effect":
        return "Log2 fold change"
    return _label(effect)


def _effect_column(table: _Table) -> str:
    # Older receipts sometimes append a comparison label to the saved field name.
    return table.find(_EFFECT) or next(
        (
            name
            for name in table.names
            if re.split(r"\s+[<>]=?\s*", name, maxsplit=1)[0] in _EFFECT
        ),
        "",
    )


def _de_coordinates(table: _Table) -> tuple[str, str, str] | None:
    fields = set(re.findall(r"[a-z0-9]+", table.plot_kind))
    volcano, ma = "volcano" in fields, bool(fields & {"ma", "maplot"})
    if volcano and ma:
        raise ValueError(
            "A scatter plot cannot declare both volcano and MA coordinates"
        )
    effect = _effect_column(table)
    prob, abundance = table.find((*_ADJUSTED_P, *_RAW_P)), table.find(_ABUNDANCE)
    if volcano:
        if not (effect and prob):
            raise ValueError("A volcano plot requires an effect and a probability")
        return "volcano", effect, prob
    if ma:
        if not (abundance and effect):
            raise ValueError("An MA plot requires abundance and effect")
        return "ma", abundance, effect
    x, y = (
        table.find(("x", "umap_1", "umap1", "pc1")),
        table.find(("y", "umap_2", "umap2", "pc2")),
    )
    if (x or abundance) and y:
        return "recorded", x or abundance, y
    if abundance and effect:
        return "ma", abundance, effect
    if x and effect:
        return "recorded", x, effect
    if effect and prob:
        return "volcano", effect, prob
    return None


def _scatter(table: _Table, kind: str) -> Chart | None:
    # Literal x/y columns already contain the coordinates to display. With DE
    # source columns, the requested family determines their mapping and units.
    if {"x", "y"} <= table.names.keys():
        view, x, y = "recorded", "x", "y"
    else:
        view, x, y = _de_coordinates(table) or (
            "recorded",
            table.find(_EXPR),
            table.find((*_FRACTION, *_PERCENT)),
        )
    if view == "volcano":
        return _volcano(table, kind, x, y)
    if not (x and y):
        return None
    color, numeric = _scatter_color(table, x, y)
    if view == "ma":
        chart = Chart(
            kind,
            _label(table.names[x]),
            _effect_label(table.capability, table.names[y]),
            display_transforms=("identity", "identity"),
        )
    else:
        chart = table.chart(kind, x, y)
    chart.color_label = table.label("color", color) if numeric else ""
    label = table.find(_GENES)
    for row in table.rows:
        group = (
            _label(row[color])
            if color and not numeric and row[color] is not None
            else ""
        )
        chart.points.append(
            ChartPoint(
                _measure(row, x),
                _measure(row, y),
                group=group,
                color=_number(row[color]) if numeric else None,
                label=_label(row[label]) if label and row[label] is not None else "",
            )
        )
    return chart


def _facet_column(data: dict, names: dict) -> str:
    declared = [data[k] for k in ("facet", "panel") if k in data]
    literal = [k for k in ("facet", "panel") if k in names]
    if len(declared) > 1 or len(literal) > 1:
        raise ValueError("Declare exactly one facet grouping column")
    if declared:
        value = declared[0]
        if not isinstance(value, str) or value.casefold() not in names:
            raise ValueError("Facet grouping column is absent")
        if literal and literal[0] != value.casefold():
            raise ValueError("Ambiguous facet grouping column")
        return value.casefold()
    return literal[0] if literal else ""


def _reference_lines(data: dict, chart: Chart) -> list[dict]:
    raw = data.get("reference_lines", [])
    if not isinstance(raw, list) or len(raw) > MAX_REFERENCE_LINES:
        raise ValueError("A chart supports at most four finite reference lines")
    lines = []
    for item in raw:
        if not isinstance(item, dict) or set(item) != {"axis", "value", "label"}:
            raise ValueError("Reference lines require axis, value and label")
        axis = item["axis"]
        if axis not in ("x", "y") or chart.categories(axis):
            raise ValueError("Reference lines require a numeric x or y axis")
        value = _number(item["value"])
        if value is None or not isinstance(item["label"], str):
            raise ValueError("Reference lines require a finite value and public label")
        lines.append(
            {"axis": axis, "value": value, "label": _public_label(item["label"])}
        )
    if chart.kind == "diverging_bar" and not any(
        g["axis"] == "y" and g["value"] == 0 for g in lines
    ):
        lines.insert(0, {"axis": "y", "value": 0.0, "label": "No change"})
    return lines


def _decode_chart(table: _Table, kind: str) -> Chart | None:
    if kind in {"dot", "dotplot", "heatmap"}:
        chart = _grid(table, "heatmap" if kind == "heatmap" else "dotplot")
    elif kind in {"box", "violin"}:
        chart = _distribution(table, kind)
    elif kind in {"scatter", "scattergl"}:
        chart = _scatter(table, kind)
    elif kind == "interval":
        chart = _interval(table)
    else:
        chart = _bar_line(table, kind)
    return chart


def chart_from_sidecar(data: dict) -> Chart | None:
    """Decode the receipt once before either renderer projects the data."""
    kind = str(data.get("chart_type") or "").strip().casefold()
    new_fields = any(
        k in data for k in ("facet", "panel", "facet_scales", "reference_lines")
    )
    if kind not in CHART_TYPES:
        if new_fields or any(
            str(c).casefold() in ("facet", "panel") for c in data.get("columns", [])
        ):
            raise ValueError(
                "Specify a supported chart type for facet or reference encodings"
            )
        return None
    table = _Table(data)
    if table.facet_column and kind not in FACET_CHART_TYPES:
        raise ValueError("Faceting is unsupported for this chart type")
    scales = data.get("facet_scales", "shared")
    if scales not in ("shared", "free_y") or (
        "facet_scales" in data and not table.facet_column
    ):
        raise ValueError("Facet scales require a grouping column and shared or free_y")
    chart = _decode_chart(table, kind)
    if chart is None:
        if new_fields or table.facet_column:
            raise ValueError("Declared chart encodings require a complete chart table")
        return None
    if table.facet_column:
        labels = [_public_label(r[table.facet_column]) for r in table.rows]
        if not 2 <= len(set(labels)) <= MAX_FACETS:
            raise ValueError("Provide 2–12 distinct facet labels in appearance order")
        chart.facet_scales = scales
        if scales == "free_y":
            chart.notes.append("Each panel uses its own y-axis scale.")
        chart.points = [
            replace(point, facet=label, source_index=i)
            for i, (point, label) in enumerate(zip(chart.points, labels, strict=True))
        ]
    chart.reference_lines = _reference_lines(data, chart)
    _check_chart_dimensions(chart)
    return chart


def _check_chart_dimensions(chart: Chart) -> None:
    if chart.kind in {
        "dotplot",
        "heatmap",
        "box",
        "violin",
        "stacked_bar",
        "grouped_bar",
        "line",
        "diverging_bar",
    }:
        cells = {
            (p.facet, p.x, p.y if chart.kind in {"dotplot", "heatmap"} else p.group)
            for p in chart.points
        }
        if len(cells) != len(chart.points):
            raise ValueError("Duplicate chart coordinate requires explicit aggregation")
    if (
        chart.kind == "heatmap"
        and len(chart.categories("x")) * len(chart.categories("y")) > 100_000
    ):
        raise ValueError("Heatmap exceeds the bounded Plotly grid")
    if len({(p.facet, p.group) for p in chart.points}) > 24:
        raise ValueError(
            "Chart exceeds the 24-series Plotly trace budget across panels"
        )
    missing = sum(not chart.visible(p) for p in chart.points)
    if missing:
        note = (
            "missing tiles"
            if chart.kind == "heatmap"
            else "missing or non-estimable rows omitted"
        )
        chart.notes.append(f"{missing} {note}")


def group_colors(chart: Chart) -> dict[str, str]:
    groups = (chart.source or chart).grouped()
    return {g: OKABE_ITO[i % len(OKABE_ITO)] for i, g in enumerate(groups)}


def effect_color(value: float) -> str:
    return OKABE_ITO[0] if value >= 0 else OKABE_ITO[5]


def signed_effect(value: float) -> str:
    if value == 0:
        return "0"
    precision = ".2f" if 0.005 <= abs(value) < 1000 else ".2g"
    return ("+" if value > 0 else "−") + format(abs(value), precision)


def visible_effect_labels(chart: Chart) -> set[str]:
    # Thin dense annotations only; the full precision of every estimate stays
    # in the receipt, the export metadata and the interactive hover.
    categories = list(chart.categories("x"))
    stride = max(1, math.ceil(len(categories) / (8 if chart.source else 16)))
    return set(categories[::stride])


def facet_grid(count: int) -> tuple[int, int]:
    columns = min(3, math.ceil(math.sqrt(count)))
    return math.ceil(count / columns), columns


def violin_geometry(
    x: float, quantiles: Quantiles
) -> tuple[list[tuple[float, float]], list[float]]:
    """Mirror equal quartile mass within the observed range."""
    intervals = list(zip(quantiles[:-1], quantiles[1:], strict=True))
    narrowest = min((b - a for a, b in intervals if a < b), default=0.0)
    right = [
        (x + 0.36 * (narrowest / (b - a)), v)
        for a, b in intervals
        if a < b
        for v in (a, b)
    ]
    left = [(2 * x - edge, v) for edge, v in reversed(right)]
    ties_and_median = list(
        dict.fromkeys([quantiles[2], *(a for a, b in intervals if a == b)])
    )
    return right + left, ties_and_median


def sidecar_plotly(sidecar: dict) -> tuple[list[dict], dict, list[str]] | None:
    from .sidecar_chart_plotly import plotly_parts

    chart = chart_from_sidecar(sidecar)
    return plotly_parts(chart) if chart is not None else None
