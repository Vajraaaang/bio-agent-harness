"""Plotly defaults for the existing Studio receipt chart recipes and M3 sidecars."""

from __future__ import annotations

import math
import re
import textwrap
from typing import Any

from devbench.analysis.plot_palettes import (
    OKABE_ITO,
    OTHER_COLOR,
    collapse_categories,
    diverging_bounds,
    plotly_colorscale,
)
from devbench.analysis.sidecar_charts import has_contact_identifier, sidecar_plotly

from .plugin_jobs import canonical, digest
from .plugin_workflows import _clinical_name
from .workbench_plotly import validated_plotly_figure

_SHA = re.compile(r"[a-f0-9]{64}")
_ID = re.compile(r"[a-f0-9]{32}")
_MAX_ROWS = 2000
_PRIVATE_CLASSIFICATIONS = frozenset({
    "unclassified",
    "private",
    "clinical",
    "private_clinical",
    "controlled_access",
})
_FORBIDDEN_SIDECAR_COLS = frozenset({
    "raw_counts",
    "cell_id",
    "barcode",
    "patient_id",
    "subject_id",
    "feature_id",
    "ensembl_id",
    "ssn",
})
_FORBIDDEN_TOKEN_RE = re.compile(
    r"(?:^|[^a-z0-9])(?:cell_id|barcode|patient_id|subject_id|raw_counts|feature_id|ensembl_id)(?:[^a-z0-9]|$)"
    r"|(?:^|[^a-z])ssn(?:[^a-z]|$)",
    re.IGNORECASE,
)
_PRIVATE_SENTINEL = "private_data_local_studio_only"
_QUANTILES = {
    "nonzero_features_p25": "p25",
    "nonzero_features_median": "median",
    "nonzero_features_p75": "p75",
}


def _safe_raw_text(raw: Any, max_len: int = 240) -> str | None:
    text = str(raw).strip()
    if not text:
        return None
    if re.search(
        r"<[a-zA-Z/!?]|[\x00-\x1f]|://|(?:javascript|data|blob):|^\s*//",
        text,
        re.I,
    ):
        return None
    out: list[str] = []
    length = 0
    for ch in text:
        part_len = 4 if ch in "<>" else 1
        if length + part_len > max_len:
            break
        out.append(ch)
        length += part_len
    return "".join(out) or None


def _escape_html_bounded(text: str, max_len: int) -> str:
    out: list[str] = []
    length = 0
    for ch in text:
        part = "&lt;" if ch == "<" else ("&gt;" if ch == ">" else ch)
        if length + len(part) > max_len:
            if out and length + 1 <= max_len:
                out.append("…")
            elif out:
                out[-1] = "…"
            break
        out.append(part)
        length += len(part)
    return "".join(out)


def _safe_title_text(raw: Any, max_len: int = 240) -> str | None:
    safe = _safe_raw_text(raw, max_len)
    if safe is None:
        return None
    return safe.replace("<", "&lt;").replace(">", "&gt;")


def _safe_cell_text(raw: Any, max_len: int = 80, *, fallback: str) -> str | None:
    if raw is None:
        return fallback
    text = str(raw).strip()
    if not text:
        return fallback
    return _safe_title_text(text, max_len)


def _number(value: Any) -> bool:
    return type(value) in (int, float) and abs(value) <= 1e300 and math.isfinite(value)


def _custody_annotation(
    *,
    epistemic_status: str = "exploratory",
    evidence_level: str = "L1",
    extra: str | None = None,
) -> dict[str, Any]:
    parts = [f"{epistemic_status.capitalize()} {evidence_level}"]
    if extra:
        parts.append(extra)
    parts.append("clinical_release_allowed = false")
    return {
        "text": " · ".join(parts),
        "xref": "paper",
        "yref": "paper",
        "x": 0.0,
        "y": 1.06,
        "xanchor": "left",
        "yanchor": "bottom",
        "showarrow": False,
        "font": {"size": 11, "color": "#475569"},
    }


def _percentages(rows, *, doublets: bool):
    names, values = [], []
    for row in rows:
        if len(row) < (4 if doublets else 3):
            continue
        label, total, subset = row[:3]
        if not (
            isinstance(label, str) and type(total) is int and type(subset) is int
            and 0 <= subset <= total and total > 0
        ):
            continue
        rate = row[3] if doublets else subset / total
        if _number(rate) and 0 <= rate <= 1:
            names.append(label)
            values.append(100 * rate)
    return names, values


def _composition(columns, rows):
    has_lower = "Credible interval lower" in columns
    has_upper = "Credible interval upper" in columns
    if has_lower != has_upper:
        return None
    required = ["Cell type", "Covariate", "Coefficient"]
    if not set(required) <= set(columns):
        return None
    pos_type = columns.index("Cell type")
    pos_cov = columns.index("Covariate")
    pos_est = columns.index("Coefficient")
    pos_lo = columns.index("Credible interval lower") if has_lower else None
    pos_hi = columns.index("Credible interval upper") if has_upper else None
    pos_pip = (
        columns.index("Posterior inclusion probability")
        if "Posterior inclusion probability" in columns
        else None
    )
    pos_sel = columns.index("Selected") if "Selected" in columns else None
    pos_ref = (
        columns.index("Reference cell type")
        if "Reference cell type" in columns
        else None
    )

    names: list[str] = []
    values: list[float] = []
    lowers: list[float] = []
    uppers: list[float] = []
    colors: list[str] = []
    hover_texts: list[str] = []
    references: list[str] = []
    needed_max = max(
        p for p in (pos_type, pos_cov, pos_est, pos_lo, pos_hi) if p is not None
    )

    for row in rows:
        if len(row) <= needed_max:
            continue
        kind, covariate, estimate = row[pos_type], row[pos_cov], row[pos_est]
        if not (isinstance(kind, str) and isinstance(covariate, str) and _number(estimate)):
            continue
        safe_kind = _safe_cell_text(kind, 80, fallback="")
        safe_cov = _safe_cell_text(covariate, 80, fallback="")
        if not safe_kind or not safe_cov:
            return None
        est = float(estimate)
        if has_lower and has_upper:
            assert pos_lo is not None and pos_hi is not None
            lo_raw, hi_raw = row[pos_lo], row[pos_hi]
            if not (_number(lo_raw) and _number(hi_raw)):
                continue
            lo, hi = float(lo_raw), float(hi_raw)
            if lo > hi or not (lo <= est <= hi):
                return None
            lowers.append(est - lo)
            uppers.append(hi - est)
            selected = row[pos_sel] if pos_sel is not None and len(row) > pos_sel else None
            credible_pos = lo > 0 or (selected is True and est > 0)
            credible_neg = hi < 0 or (selected is True and est < 0)
            if credible_pos:
                colors.append(OKABE_ITO[5])  # #D55E00 vermilion
            elif credible_neg:
                colors.append(OKABE_ITO[0])  # #0072B2 blue
            else:
                colors.append(OTHER_COLOR)   # #9E9E9E neutral
            pip_txt = ""
            if pos_pip is not None and len(row) > pos_pip and _number(row[pos_pip]):
                pip_txt = f" · PIP {float(row[pos_pip]):.2f}"
            hover_texts.append(
                f"{safe_kind} ({safe_cov}): {est:.3f} [95% CI {lo:.3f}, {hi:.3f}]{pip_txt}"
            )
            if pos_ref is not None and len(row) > pos_ref and isinstance(row[pos_ref], str) and row[pos_ref]:
                safe_ref = _safe_title_text(row[pos_ref], 80)
                if safe_ref is None:
                    return None
                if safe_ref not in references:
                    references.append(safe_ref)
        names.append(f"{safe_kind} · {safe_cov}")
        values.append(est)

    if not names:
        return None
    return {
        "names": names,
        "values": values,
        "has_intervals": has_lower and has_upper,
        "array": uppers,
        "arrayminus": lowers,
        "colors": colors,
        "hover_texts": hover_texts,
        "references": references,
    }


def _expression(rows):
    available = {
        row[0]: row[1] for row in rows
        if len(row) == 2 and isinstance(row[0], str)
        and row[0] in _QUANTILES and _number(row[1]) and row[1] >= 0
    }
    names, values = [], []
    for key, label in _QUANTILES.items():
        if key in available:
            names.append(label)
            values.append(available[key])
    return names, values


def _col_lookup(
    columns: list[str], candidates: tuple[str, ...], exclude: tuple[int, ...] = ()
) -> int | None:
    lowered = {str(col).strip().lower(): idx for idx, col in enumerate(columns)}
    for name in candidates:
        index = lowered.get(name.lower())
        if index is not None and index not in exclude:
            return index
    return None


def _line_value_column(columns, rows, x_col):
    value = _col_lookup(
        columns, ("y", "mean", "median", "value", "score", "estimate", "effect",
                  "log2fc", "logfc", "proportion", "fraction", "rate", "count",
                  "n", "activity"), (x_col,),
    )
    if value is not None:
        return value
    return next(
        (i for i in range(len(columns)) if i != x_col and
         any(len(row) > i and _number(row[i]) for row in rows[:_MAX_ROWS])),
        None,
    )


def _is_custody_boilerplate(text: str) -> bool:
    low = text.casefold()
    return any(
        token in low
        for token in (
            "clinical_release_allowed",
            "l1 execution evidence only",
            "exploratory script outputs carry execution evidence only",
            "descriptive l1",
            "exploratory l1",
        )
    )


def _add_sidecar_footer(layout, epistemic_status, evidence_level, notes):
    clean_notes = [n for n in notes if isinstance(n, str) and n.strip() and not _is_custody_boilerplate(n)]
    if not clean_notes:
        if "shapes" in layout:
            layout["margin"]["b"] = 64
        else:
            layout["margin"]["b"] = 56
        return
    detail = " · ".join(clean_notes)
    base_style = {
        "xref": "paper",
        "yref": "paper",
        "x": 0.0,
        "xanchor": "left",
        "showarrow": False,
        "font": {"size": 11, "color": "#475569"},
    }
    if "shapes" not in layout:
        layout["annotations"] = [
            {
                **base_style,
                "text": _escape_html_bounded(detail, 500),
                "y": 1.03,
                "yanchor": "bottom",
            }
        ]
        return
    wrapped = textwrap.wrap(detail, width=76)
    max_detail_lines = 16
    if len(wrapped) > max_detail_lines:
        wrapped = [
            *wrapped[: max_detail_lines - 1],
            wrapped[max_detail_lines - 1] + "…",
        ]
    layout["annotations"].extend(
        {
            **base_style,
            "text": _escape_html_bounded(line, 500),
            "y": 0,
            "yanchor": "top",
            "yshift": -88 - i * 16,
        }
        for i, line in enumerate(wrapped)
    )
    layout["margin"]["b"] = 104 + 16 * len(wrapped)


def _sidecar_to_plotly(
    *,
    sidecar: dict[str, Any],
    title: str,
    columns: list[str],
    rows: list[list[Any]],
    chart_type: str | None = None,
    epistemic_status: str = "exploratory",
    evidence_level: str = "L1",
    tested_universe_size: int | None = None,
    reference_group: str | None = None,
    uncertainty_columns: list[str] | tuple[str, ...] | None = None,
    color_encoding: str | None = None,
    layer_or_unit: str | None = None,
) -> dict[str, Any] | None:
    if not columns or not rows:
        return None

    col_label = _col_lookup(
        columns,
        (
            "gene_symbol",
            "gene_id",
            "feature_label",
            "pathway_id",
            "cell_type",
            "taxon_or_cluster",
            "study_id",
            "study",
            "label",
            "name",
            "metric",
            "category",
            "group",
            "sample_id",
            "target",
            "sender",
            "domain",
        ),
    )
    if col_label is None:
        col_label = 0

    col_effect = _col_lookup(
        columns,
        (
            "log2fc",
            "logfc",
            "effect",
            "coefficient",
            "estimate",
            "score",
            "value",
            "mean",
            "proportion",
            "fraction",
            "auroc",
            "auprc",
            "rate",
            "count",
            "n",
            "delta_psi",
            "activity",
        ),
    )
    col_q = _col_lookup(columns, ("q_value", "fdr", "adj_p_val", "bh_q", "spatial_fdr"))
    col_p = _col_lookup(columns, ("p_value", "pvalue", "pval"))
    col_lo = _col_lookup(columns, ("ci_lower", "ci_low", "lower", "credible interval lower"))
    col_hi = _col_lookup(columns, ("ci_upper", "ci_high", "upper", "credible interval upper"))
    col_se = _col_lookup(columns, ("se", "standard_error", "stderr"))
    col_x = _col_lookup(columns, ("x", "umap_1", "pc1", "mean_expr", "base_mean"))
    col_y = _col_lookup(columns, ("y", "umap_2", "pc2"))

    if chart_type is not None and not isinstance(chart_type, str):
        return None
    effective_kind = (chart_type or "").lower().strip()
    if not effective_kind:
        if col_lo is not None and col_hi is not None and col_effect is not None:
            effective_kind = "interval"
        elif col_effect is not None and (col_q is not None or col_p is not None):
            effective_kind = "scatter"
        elif col_x is not None and col_y is not None:
            effective_kind = "scatter"
        else:
            effective_kind = "bar"

    extra_notes: list[str] = []
    if tested_universe_size is not None:
        extra_notes.append(f"universe={tested_universe_size}")
    if reference_group:
        safe_ref = _safe_raw_text(reference_group, 128)
        if safe_ref is None:
            return None
        extra_notes.append(f"ref={safe_ref}")
    if layer_or_unit:
        safe_unit = _safe_raw_text(layer_or_unit, 128)
        if safe_unit is None:
            return None
        extra_notes.append(f"unit={safe_unit}")

    safe_title = _safe_title_text(title, 240)
    safe_name = _safe_title_text(title, 80)
    if safe_title is None or safe_name is None:
        return None
    if epistemic_status not in {"exploratory", "confirmatory", "descriptive"}:
        epistemic_status = "exploratory"
    if evidence_level not in {"L1", "L2", "L3"}:
        evidence_level = "L1"

    n_failed = 0
    traces: list[dict[str, Any]] = []
    layout: dict[str, Any] = {
        "title": {"text": safe_title},
        "hovermode": "closest",
        "margin": {"l": 70, "r": 30, "t": 74, "b": 60},
    }

    try:
        native = sidecar_plotly({**sidecar, "rows": rows})
    except (TypeError, ValueError):
        return None
    if native is not None:
        traces, axes, notes = native
        layout.update(axes)
        extra_notes.extend(notes)
    elif effective_kind == "interval" and col_effect is not None:
        eff_col_label = _safe_cell_text(columns[col_effect], 200, fallback="Effect")
        if eff_col_label is None:
            return None
        labels: list[str] = []
        effects: list[float] = []
        err_plus: list[float] = []
        err_minus: list[float] = []
        colors: list[str] = []
        texts: list[str] = []
        for row in rows[:_MAX_ROWS]:
            if len(row) <= col_effect:
                n_failed += 1
                continue
            raw_lbl = row[col_label] if len(row) > col_label else None
            lbl = _safe_cell_text(raw_lbl, 80, fallback=f"item_{len(labels)}")
            if lbl is None:
                return None
            eff_raw = row[col_effect]
            if not _number(eff_raw):
                n_failed += 1
                continue
            eff = float(eff_raw)
            if (
                col_lo is not None
                and col_hi is not None
                and len(row) > max(col_lo, col_hi)
                and (row[col_lo] is not None or row[col_hi] is not None)
            ):
                lo_raw, hi_raw = row[col_lo], row[col_hi]
                if not (_number(lo_raw) and _number(hi_raw)):
                    n_failed += 1
                    continue
                lo, hi = float(lo_raw), float(hi_raw)
                if lo > hi or not (lo <= eff <= hi):
                    return None
                err_minus.append(eff - lo)
                err_plus.append(hi - eff)
                colors.append(OKABE_ITO[5] if lo > 0 else (OKABE_ITO[0] if hi < 0 else OTHER_COLOR))
                texts.append(f"{lbl}: {eff:.3f} [{lo:.3f}, {hi:.3f}]")
            elif col_se is not None and len(row) > col_se and _number(row[col_se]) and float(row[col_se]) >= 0:
                delta = 1.96 * float(row[col_se])
                err_minus.append(delta)
                err_plus.append(delta)
                colors.append(OKABE_ITO[5] if eff - delta > 0 else (OKABE_ITO[0] if eff + delta < 0 else OTHER_COLOR))
                texts.append(f"{lbl}: {eff:.3f} ± {delta:.3f}")
            else:
                err_minus.append(0.0)
                err_plus.append(0.0)
                colors.append(OKABE_ITO[0])
                texts.append(f"{lbl}: {eff:.3f}")
            labels.append(lbl)
            effects.append(eff)
        if not labels:
            return None
        trace: dict[str, Any] = {
            "type": "scatter",
            "mode": "markers",
            "name": "Effect (95% interval)",
            "x": effects,
            "y": labels,
            "text": texts,
            "marker": {"color": colors, "size": 9},
            "hovertemplate": "%{text}<extra></extra>",
        }
        if any(err_plus) or any(err_minus):
            trace["error_x"] = {
                "type": "data",
                "symmetric": False,
                "array": err_plus,
                "arrayminus": err_minus,
                "visible": True,
                "color": OKABE_ITO[7],
                "thickness": 1.5,
            }
        traces.append(trace)
        layout["xaxis"] = {"title": {"text": eff_col_label}, "zeroline": True}
        layout["yaxis"] = {"automargin": True}

    elif effective_kind == "heatmap":
        numeric_cols = [
            idx for idx in range(len(columns))
            if idx != col_label
            and any(len(r) > idx and _number(r[idx]) for r in rows[:_MAX_ROWS])
        ]
        if not numeric_cols:
            return None
        y_labels: list[str] = []
        for i, r in enumerate(rows[:200]):
            raw_y = r[col_label] if len(r) > col_label else None
            safe_y = _safe_cell_text(raw_y, 80, fallback=f"r{i}")
            if safe_y is None:
                return None
            y_labels.append(safe_y)
        x_labels: list[str] = []
        for idx in numeric_cols[:100]:
            safe_x = _safe_cell_text(columns[idx], 80, fallback=f"c{idx}")
            if safe_x is None:
                return None
            x_labels.append(safe_x)
        z_rows: list[list[float | None]] = []
        flat_vals: list[float] = []
        for r in rows[:200]:
            z_row: list[float | None] = []
            for idx in numeric_cols[:100]:
                v = r[idx] if len(r) > idx else None
                if _number(v):
                    assert v is not None
                    fv = float(v)
                    z_row.append(fv)
                    flat_vals.append(fv)
                else:
                    z_row.append(None)
            z_rows.append(z_row)
        if not flat_vals:
            return None
        is_signed = any(v < 0 for v in flat_vals)
        if is_signed:
            bounds = diverging_bounds(flat_vals)
            traces.append({
                "type": "heatmap",
                "x": x_labels,
                "y": y_labels,
                "z": z_rows,
                "colorscale": plotly_colorscale("RdBu_r"),
                "zmid": 0,
                "zmin": bounds["zmin"],
                "zmax": bounds["zmax"],
                "hovertemplate": "<b>%{y}</b> · %{x}<br>Value: %{z:.4g}<extra></extra>",
            })
        else:
            traces.append({
                "type": "heatmap",
                "x": x_labels,
                "y": y_labels,
                "z": z_rows,
                "colorscale": plotly_colorscale("viridis"),
                "hovertemplate": "<b>%{y}</b> · %{x}<br>Value: %{z:.4g}<extra></extra>",
            })

    elif effective_kind in ("scatter", "scattergl") and col_effect is not None and (col_q is not None or col_p is not None):
        prob_col = col_q if col_q is not None else col_p
        assert prob_col is not None
        eff_col_raw = _safe_raw_text(columns[col_effect], 80) or "effect"
        prob_col_raw = _safe_raw_text(columns[prob_col], 80) or "q_value"
        eff_col_label = _safe_cell_text(columns[col_effect], 80, fallback="effect")
        prob_col_label = _safe_cell_text(columns[prob_col], 80, fallback="q_value")
        if eff_col_label is None or prob_col_label is None:
            return None
        xs: list[float] = []
        ys: list[float] = []
        texts_s: list[str] = []
        colors_s: list[str] = []
        n_zero_p = 0
        for row in rows[:_MAX_ROWS]:
            if len(row) <= max(col_effect, prob_col):
                n_failed += 1
                continue
            eff_raw, p_raw = row[col_effect], row[prob_col]
            if not (_number(eff_raw) and _number(p_raw)):
                n_failed += 1
                continue
            p_val = float(p_raw)
            if p_val < 0 or p_val > 1:
                n_failed += 1
                continue
            if p_val == 0.0:
                n_zero_p += 1
                continue
            eff = float(eff_raw)
            neg_log10 = -math.log10(p_val)
            raw_lbl = row[col_label] if len(row) > col_label else None
            lbl = (
                _safe_raw_text(raw_lbl, 80)
                if raw_lbl is not None and str(raw_lbl).strip()
                else ""
            )
            if lbl is None:
                return None
            xs.append(eff)
            ys.append(neg_log10)
            texts_s.append(
                _escape_html_bounded(
                    f"{lbl}: {eff_col_raw}={eff:.3f}, {prob_col_raw}={p_val:.2e}",
                    240,
                )
            )
            if p_val <= 0.05:
                colors_s.append(OKABE_ITO[5] if eff > 0 else OKABE_ITO[0])
            else:
                colors_s.append(OTHER_COLOR)
        if n_zero_p:
            extra_notes.append(
                f"{n_zero_p} with {prob_col_raw}=0 omitted from -log10 (no floor)"
            )
        if not xs:
            if n_zero_p == 0:
                return None
            metric_label = "BH q" if prob_col == col_q else "p"
            prob_sym = "q" if prob_col == col_q else "p"
            traces.append({
                "type": "bar",
                "name": safe_name,
                "x": [f"{metric_label} = 0 (omitted from -log10({prob_sym}))"],
                "y": [n_zero_p],
                "marker": {"color": [OTHER_COLOR]},
                "text": [
                    f"All {n_zero_p} genes have {metric_label} = 0 (no finite -log10({prob_sym}); no floor substituted)"
                ],
                "hovertemplate": "%{text}<extra></extra>",
            })
            layout["xaxis"] = {"automargin": True}
            layout["yaxis"] = {"title": {"text": "Gene count"}, "automargin": True}
            extra_notes = [note for note in extra_notes if "omitted from -log10" not in note]
            extra_notes.append(
                f"All {n_zero_p} genes have {metric_label} = 0 (no finite -log10({prob_sym}); no floor substituted)"
            )
        else:
            trace_type = "scattergl" if len(xs) > 5000 else "scatter"
            traces.append({
                "type": trace_type,
                "mode": "markers",
                "name": safe_name,
                "x": xs,
                "y": ys,
                "text": texts_s,
                "marker": {"color": colors_s, "size": 6, "opacity": 0.8},
                "hovertemplate": "%{text}<extra></extra>",
            })
            layout["xaxis"] = {"title": {"text": eff_col_label}, "zeroline": True}
            layout["yaxis"] = {"title": {"text": f"-log10({prob_col_label})"}}

    elif effective_kind in ("scatter", "scattergl") and col_x is not None and col_y is not None:
        x_col_label = _safe_cell_text(columns[col_x], 200, fallback="x")
        y_col_label = _safe_cell_text(columns[col_y], 200, fallback="y")
        if x_col_label is None or y_col_label is None:
            return None
        xs, ys, texts_xy = [], [], []
        for row in rows[:_MAX_ROWS]:
            if len(row) <= max(col_x, col_y) or not (_number(row[col_x]) and _number(row[col_y])):
                n_failed += 1
                continue
            xs.append(float(row[col_x]))
            ys.append(float(row[col_y]))
            raw_lbl = row[col_label] if len(row) > col_label else None
            lbl = _safe_cell_text(raw_lbl, 80, fallback="")
            if lbl is None:
                return None
            texts_xy.append(lbl or f"({row[col_x]}, {row[col_y]})")
        if not xs:
            return None
        traces.append({
            "type": "scattergl" if len(xs) > 5000 else "scatter",
            "mode": "markers",
            "name": safe_name,
            "x": xs,
            "y": ys,
            "text": texts_xy,
            "marker": {"color": OKABE_ITO[0], "size": 6, "opacity": 0.8},
            "hovertemplate": "<b>%{text}</b><br>(%{x:.4g}, %{y:.4g})<extra></extra>",
        })
        layout["xaxis"] = {"title": {"text": x_col_label}}
        layout["yaxis"] = {"title": {"text": y_col_label}}

    elif effective_kind == "line":
        x_col = _col_lookup(
            columns,
            ("timepoint", "stage", "age", "pseudotime", "step", "x"),
        )
        if x_col is None:
            x_col = col_label
        y_col = _line_value_column(columns, rows, x_col)
        if y_col is None:
            return None
        series_col = _col_lookup(
            columns,
            ("gene", "gene_symbol", "gene_id", "marker", "feature_label", "cell_type",
             "cluster", "program", "condition", "group", "pathway_id", "target",
             "domain", "label", "name"),
            (x_col, y_col),
        )
        x_col_label = _safe_cell_text(columns[x_col], 200, fallback="x")
        y_col_label = _safe_cell_text(columns[y_col], 200, fallback="value")
        if x_col_label is None or y_col_label is None:
            return None
        grouped: dict[str, tuple[list[Any], list[float]]] = {}
        for row in rows[:_MAX_ROWS]:
            if len(row) <= max(x_col, y_col) or not _number(row[y_col]):
                n_failed += 1
                continue
            raw_x = row[x_col]
            if _number(raw_x):
                x_item: Any = float(raw_x)
            else:
                safe_x = _safe_cell_text(raw_x, 80, fallback="")
                if not safe_x:
                    return None
                x_item = safe_x
            if series_col is not None and len(row) > series_col:
                s_name = _safe_cell_text(row[series_col], 80, fallback=safe_name)
                if s_name is None:
                    return None
            else:
                s_name = safe_name
            xs_s, ys_s = grouped.setdefault(s_name, ([], []))
            xs_s.append(x_item)
            ys_s.append(float(row[y_col]))
        if not grouped:
            return None
        series_names = list(grouped)
        if len(series_names) > 12:
            extra_notes.append(f"showing 12 of {len(series_names)} series")
            series_names = series_names[:12]
        for s_idx, s_name in enumerate(series_names):
            xs_s, ys_s = grouped[s_name]
            color = OKABE_ITO[s_idx] if s_idx < len(OKABE_ITO) else OTHER_COLOR
            traces.append({
                "type": "scatter",
                "mode": "lines+markers",
                "name": s_name,
                "x": xs_s,
                "y": ys_s,
                "line": {"color": color, "width": 2},
                "marker": {"color": color, "size": 6},
                "hovertemplate": f"<b>{s_name}</b><br>{x_col_label}: %{{x}}<br>{y_col_label}: %{{y:.4g}}<extra></extra>",
            })
        layout["xaxis"] = {"title": {"text": x_col_label}, "automargin": True}
        layout["yaxis"] = {"title": {"text": y_col_label}, "automargin": True}

    else:
        # Bar summary fallback (numeric value column or first numeric column != col_label)
        val_col = col_effect
        if val_col is None:
            for idx in range(len(columns)):
                if idx != col_label and any(len(r) > idx and _number(r[idx]) for r in rows[:_MAX_ROWS]):
                    val_col = idx
                    break
        if val_col is None:
            return None
        val_col_name = _safe_cell_text(columns[val_col], 80, fallback="value")
        val_col_title = _safe_cell_text(columns[val_col], 200, fallback="value")
        if val_col_name is None or val_col_title is None:
            return None
        cats: list[str] = []
        vals: list[float] = []
        for row in rows[:_MAX_ROWS]:
            if len(row) <= val_col or not _number(row[val_col]):
                n_failed += 1
                continue
            raw_lbl = row[col_label] if len(row) > col_label else None
            lbl = _safe_cell_text(raw_lbl, 80, fallback=f"row_{len(cats)}")
            if lbl is None:
                return None
            cats.append(lbl)
            vals.append(float(row[val_col]))
        if not cats:
            return None
        if len(set(cats)) > 8:
            collapsed = collapse_categories(cats, max_categories=8)
            bar_colors = [collapsed["color_map"][c] for c in collapsed["mapped_values"]]
        else:
            bar_colors = [OKABE_ITO[i % len(OKABE_ITO)] for i in range(len(cats))]
        traces.append({
            "type": "bar",
            "name": val_col_name,
            "x": cats,
            "y": vals,
            "marker": {"color": bar_colors},
            "hovertemplate": f"<b>%{{x}}</b><br>{val_col_title}: %{{y:.4g}}<extra></extra>",
        })
        layout["xaxis"] = {"automargin": True}
        layout["yaxis"] = {"title": {"text": val_col_title}, "automargin": True}

    if n_failed:
        extra_notes.append(f"{n_failed} non-finite/failed omitted")
    _add_sidecar_footer(layout, epistemic_status, evidence_level, extra_notes)
    try:
        return validated_plotly_figure(canonical({"data": traces, "layout": layout}))
    except (TypeError, ValueError):
        return None


def _is_clinical_or_private(text: str) -> bool:
    return _clinical_name(text) or _PRIVATE_SENTINEL in text.casefold()


def _is_forbidden_sidecar_text(text: str) -> bool:
    norm = text.strip().casefold()
    return (
        _is_clinical_or_private(text)
        or has_contact_identifier(text)
        or norm in _FORBIDDEN_SIDECAR_COLS
        or bool(_FORBIDDEN_TOKEN_RE.search(text))
    )


def _has_forbidden_sidecar_value(value: Any) -> bool:
    if isinstance(value, dict):
        for k, v in value.items():
            if not isinstance(k, str):
                return True
            k_norm = k.strip().casefold()
            if k_norm == "clinical_release_allowed":
                if k != "clinical_release_allowed" or v is not False:
                    return True
                continue
            if k_norm == "clinical_metadata":
                if v is not False and v is not None:
                    return True
                continue
            if _is_forbidden_sidecar_text(k):
                return True
            if (
                k_norm == "data_classification"
                and v is not None
                and (
                    not isinstance(v, str)
                    or v.strip().casefold() in _PRIVATE_CLASSIFICATIONS
                )
            ):
                return True
            if _has_forbidden_sidecar_value(v):
                return True
        return False
    if isinstance(value, (list, tuple, set, frozenset)):
        return any(_has_forbidden_sidecar_value(item) for item in value)
    if isinstance(value, str):
        return _is_forbidden_sidecar_text(value)
    return False


def _has_clinical_tokens(sidecar: dict[str, Any]) -> bool:
    for k, v in sidecar.items():
        if not isinstance(k, str):
            return True
        k_norm = k.strip().casefold()
        if k_norm == "clinical_release_allowed":
            if k != "clinical_release_allowed" or v is not False:
                return True
            continue
        if k_norm == "clinical_metadata":
            if v is not False and v is not None:
                return True
            continue
        if _is_forbidden_sidecar_text(k):
            return True
        if (
            k_norm == "data_classification"
            and v is not None
            and (
                not isinstance(v, str)
                or v.strip().casefold() in _PRIVATE_CLASSIFICATIONS
            )
        ):
            return True
        if _has_forbidden_sidecar_value(v):
            return True
    return False


def _is_custody_blocked(obj: dict[str, Any]) -> bool:
    if not isinstance(obj, dict):
        return True
    for k, v in obj.items():
        if not isinstance(k, str):
            return True
        k_norm = k.strip().casefold()
        if k_norm == "data_classification" and (
            v is not None
            and (
                not isinstance(v, str)
                or v.strip().casefold() in _PRIVATE_CLASSIFICATIONS
            )
        ):
            return True
        if k_norm == "clinical_metadata" and v is not False and v is not None:
            return True
        if k_norm == "clinical_release_allowed" and (
            k != "clinical_release_allowed" or v is not False
        ):
            return True
    return _has_clinical_tokens(obj)


def sidecar_plotly_figure(sidecar: dict[str, Any]) -> dict[str, Any] | None:
    """Project an enriched M3 plot_sidecar.json dictionary into a validated strict-Plotly figure."""
    if not isinstance(sidecar, dict) or _is_custody_blocked(sidecar):
        return None
    columns = sidecar.get("columns")
    rows = sidecar.get("rows")
    if not isinstance(columns, list) or not isinstance(rows, list):
        return None
    list_rows = [r for r in rows if isinstance(r, list)]
    if len(list_rows) != len(rows) and (
        sidecar.get("chart_type") == "diverging_bar"
        or any(
            k in sidecar for k in ("facet", "panel", "facet_scales", "reference_lines")
        )
        or any(str(c).casefold() in ("facet", "panel") for c in columns)
    ):
        return None
    title = str(sidecar.get("title") or sidecar.get("plot_kind") or sidecar.get("capability_id") or "Analysis summary")
    epistemic = str(sidecar.get("epistemic_status") or "exploratory")
    if epistemic not in {"exploratory", "confirmatory", "descriptive"}:
        epistemic = "exploratory"
    evidence = str(sidecar.get("evidence_level") or "L1")
    if evidence not in {"L1", "L2", "L3"}:
        evidence = "L1"
    tested_universe = sidecar.get("tested_universe_size")
    ref_group = sidecar.get("reference_group")
    return _sidecar_to_plotly(
        sidecar=sidecar,
        title=title,
        columns=[str(c) for c in columns],
        rows=list_rows,
        chart_type=sidecar.get("chart_type"),
        epistemic_status=epistemic,
        evidence_level=evidence,
        tested_universe_size=tested_universe if type(tested_universe) is int else None,
        reference_group=str(ref_group) if isinstance(ref_group, str) and ref_group else None,
        uncertainty_columns=sidecar.get("uncertainty_columns"),
        color_encoding=sidecar.get("color_encoding"),
        layer_or_unit=sidecar.get("layer_or_unit"),
    )


def _recipe(caption, columns, rows):
    axis = None
    if caption == "QC retention by group" and columns[:3] == [
        "Group", "Input", "Retained",
    ]:
        names, values = _percentages(rows, doublets=False)
        return {"kind": "legacy", "title": "Cell retention (%)", "names": names, "values": values, "axis": [0, 100], "caption": caption}
    if caption == "Doublet predictions" and columns[:4] == [
        "Capture", "Cells", "Predictions", "Rate",
    ]:
        names, values = _percentages(rows, doublets=True)
        return {"kind": "legacy", "title": "Predicted doublets (%)", "names": names, "values": values, "axis": [0, 100], "caption": caption}
    if caption == "Expression audit" and columns == ["Metric", "Value"]:
        names, values = _expression(rows)
        return {"kind": "legacy", "title": "Nonzero features per profile", "names": names, "values": values, "axis": axis, "caption": caption}
    if caption == "Composition effects":
        comp = _composition(columns, rows)
        if comp is None:
            return None
        return {"kind": "composition", "title": "scCODA relative log coefficients", **comp}
    return None


def receipt_figure(table):
    if not isinstance(table, dict) or _is_custody_blocked(table):
        return None
    caption, columns = table.get("caption"), table.get("columns")
    incoming = table.get("rows")
    if not isinstance(columns, list) or not isinstance(incoming, list):
        return None
    rows = [row for row in incoming if isinstance(row, list)][:_MAX_ROWS]
    recipe = _recipe(caption, columns, rows)
    if recipe is None:
        if caption in {
            "QC retention by group",
            "Doublet predictions",
            "Expression audit",
            "Composition effects",
        }:
            return None
        return sidecar_plotly_figure({**table, "title": caption or "Receipt summary"})

    if recipe["kind"] == "composition":
        trace: dict[str, Any] = {
            "type": "scatter",
            "mode": "markers",
            "x": recipe["values"],
            "y": recipe["names"],
        }
        layout: dict[str, Any] = {
            "title": {"text": recipe["title"]},
            "hovermode": "closest",
            "xaxis": {"title": {"text": "Relative log coefficient"}, "zeroline": True},
        }
        if recipe["has_intervals"]:
            trace["name"] = "Posterior effect (95% CI)"
            trace["marker"] = {"color": recipe["colors"], "size": 9}
            trace["text"] = recipe["hover_texts"]
            trace["hovertemplate"] = "%{text}<extra></extra>"
            trace["error_x"] = {
                "type": "data",
                "symmetric": False,
                "array": recipe["array"],
                "arrayminus": recipe["arrayminus"],
                "visible": True,
                "color": OKABE_ITO[7],
                "thickness": 1.5,
            }
            layout["yaxis"] = {"automargin": True}
            layout["margin"] = {"l": 160, "r": 30, "t": 74, "b": 54}
            if recipe["references"]:
                layout["annotations"] = [
                    {
                        "text": _escape_html_bounded(
                            f"Reference cell type: {', '.join(recipe['references'])}", 500
                        ),
                        "xref": "paper",
                        "yref": "paper",
                        "x": 0.0,
                        "y": 1.03,
                        "xanchor": "left",
                        "yanchor": "bottom",
                        "showarrow": False,
                        "font": {"size": 11, "color": "#475569"},
                    }
                ]
        try:
            return validated_plotly_figure(canonical({"data": [trace], "layout": layout}))
        except (TypeError, ValueError):
            return None

    names, values, axis = recipe["names"], recipe["values"], recipe["axis"]
    if not names:
        return None
    trace = {
        "type": "bar",
        "x": names,
        "y": values,
        "hovertemplate": f"<b>%{{x}}</b><br>{_escape_html_bounded(recipe['title'], 80)}: %{{y:.4g}}<extra></extra>",
    }
    layout = {"title": {"text": recipe["title"]}, "hovermode": "closest"}
    if axis:
        layout["yaxis"] = {"title": {"text": recipe["title"]}, "range": axis}
    try:
        return validated_plotly_figure(canonical({"data": [trace], "layout": layout}))
    except (TypeError, ValueError):
        return None


def receipt_plot_paths(session_id, run):
    if (
        not isinstance(run, dict)
        or run.get("status") != "completed"
        or not _ID.fullmatch(run.get("run_id") or "")
        or not _SHA.fullmatch(run.get("replay_bundle_sha256") or "")
    ):
        return {}
    run_meta = {k: v for k, v in run.items() if k != "summary_tables"}
    if _is_custody_blocked(run_meta):
        return {}
    paths = {}
    for index, table in enumerate(run.get("summary_tables", ())):
        figure = receipt_figure(table)
        if figure:
            path = f"/api/scientific/adaptive/{session_id}/receipt-plot/{run['run_id']}"
            paths[str(index)] = f"{path}/{index}/{digest(figure)}/plotly"
    return paths


def receipt_plotly(app, session_id, run_id, index, identity):
    figure, checksum, _ = receipt_plotly_response(
        app, session_id, run_id, index, identity
    )
    return figure, checksum


def receipt_plotly_response(app, session_id, run_id, index, identity):
    from .control_plane_studio import control_plane_receipt_plotly
    from .workbench_adaptive import _plugin_projection
    from .workbench_interactive import ensure_adaptive_binding

    cp_plot = control_plane_receipt_plotly(app, session_id, run_id, index, identity)
    if cp_plot is not None:
        return cp_plot
    if getattr(app, "offline_only", False) is not True:
        raise PermissionError("Interactive figures require offline Studio")

    binding = ensure_adaptive_binding(app, session_id)
    if (
        binding is None
        or binding.delivery.context_id != f"plugin-scientist-{session_id}"
    ):
        raise PermissionError("A current Plugin readback is required for receipt plots")
    projection = _plugin_projection(app, binding)
    if projection is None:
        raise PermissionError("The Plugin receipt is not available")
    run = next((item for item in projection["runs"] if item["run_id"] == run_id), None)
    expected = (
        f"/api/scientific/adaptive/{session_id}/receipt-plot/{run_id}"
        f"/{index}/{identity}/plotly"
    )
    if run is None or run.get("plotly_paths", {}).get(str(index)) != expected:
        raise KeyError("Unknown verified receipt plot")
    figure = receipt_figure(run["summary_tables"][index])
    return figure, run["replay_bundle_sha256"], False
