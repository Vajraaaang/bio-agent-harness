"""The host and offline Studio use the same quantitative sidecar encodings."""

import json
from collections import Counter

import pytest

from devbench.engine.workflow_operations import OperationBlocked
from devbench.mcp.kernel_figures import _workspace_from_sidecar
from devbench.mcp.plot_sidecars import validate_plot_sidecar_json
from devbench.platform.workbench_plotly import validated_plotly_figure
from devbench.platform.workbench_receipt_plots import sidecar_plotly_figure


def sidecar(kind, columns, rows, **extra):
    return {
        "chart_type": kind,
        "title": "Bounded RNA summary",
        "axis_labels": {"x": "Horizontal", "y": "Vertical"},
        "transformations": [],
        "sample_count": 4,
        "donor_count": 0,
        "clinical_release_allowed": False,
        "columns": columns,
        "rows": rows,
        **extra,
    }


def render(document, axes=("Horizontal", "Vertical")):
    validate_plot_sidecar_json(document)
    panel = _workspace_from_sidecar("custom", document, "a" * 64, "run")["panels"][0]
    figure = sidecar_plotly_figure(document)
    assert figure is not None
    assert validated_plotly_figure(json.dumps(figure).encode()) == figure
    assert figure["layout"]["xaxis"]["title"]["text"] == axes[0]
    assert figure["layout"]["yaxis"]["title"]["text"] == axes[1]
    return panel, figure["data"]


def test_faceted_effects_preserve_order_values_and_baselines():
    doc = sidecar(
        "diverging_bar",
        ["panel", "category", "effect"],
        [["Second", "Mix", 0.38], ["First", "Mix", -0.24]],
    )
    validate_plot_sidecar_json(doc)
    panels = _workspace_from_sidecar("custom", doc, "a" * 64, "run")["panels"]
    figure = sidecar_plotly_figure(doc)
    assert [p["title"] for p in panels] == ["Second", "First"]
    assert [p["rows"][0]["y"] for p in panels] == [t["y"][0] for t in figure["data"]]
    assert [t["text"] for t in figure["data"]] == [["+0.38"], ["−0.24"]]
    assert all(s["y0"] == s["y1"] == 0 for s in figure["layout"]["shapes"])
    assert figure["layout"]["yaxis2"]["matches"] == "y"


def test_diverging_bar_ticks_truncate_before_escaping():
    labels = ["Category A value <2 ppm", "Category B value >2 ppm"]
    doc = sidecar(
        "diverging_bar", ["category", "effect"], [[labels[0], 1], [labels[1], -1]]
    )
    axis = sidecar_plotly_figure(doc)["layout"]["xaxis"]
    assert axis["tickvals"] == [
        "Category A value &lt;2 ppm", "Category B value &gt;2 ppm"
    ]
    assert axis["ticktext"] == ["Category A value &lt;2…", "Category B value &gt;2…"]


def test_reference_label_wraps_before_escaping():
    label = "A" * 48 + "<2" * 8
    doc = sidecar(
        "bar", ["category", "value"], [["A", 1]],
        reference_lines=[{"axis": "y", "value": 123456, "label": label}],
    )
    notes = [a["text"] for a in sidecar_plotly_figure(doc)["layout"]["annotations"]]
    assert "A" * 48 + "&lt;2" * 8 in " ".join(notes)


def test_violin_reference_line_keeps_numeric_ticks():
    doc = sidecar(
        "violin", ["group", "min", "q1", "median", "q3", "max"],
        [["A", 0, 1, 2, 3, 4], ["B", 1, 2, 3, 4, 5]],
        reference_lines=[{"axis": "y", "value": 2, "label": "Threshold"}],
    )
    axis = sidecar_plotly_figure(doc)["layout"]["xaxis"]
    assert axis["type"] == "linear"
    assert axis["tickvals"] == [0, 1]
    assert axis["ticktext"] == ["A", "B"]


def test_facet_and_reference_metadata_fail_closed():
    doc = sidecar(
        "diverging_bar",
        ["facet", "label", "effect"],
        [["A", "Mix", 1], ["B", "Mix", -1]],
    )
    for patch in (
        {"rows": [["A", "Mix", 1]]},
        {"rows": [[str(i), "Mix", i] for i in range(13)]},
        {"rows": [["patient_id=7", "Mix", 1], ["B", "Mix", -1]]},
        {"facet_scales": "free"},
        {
            "reference_lines": [
                {"axis": "y", "value": float("inf"), "label": "Threshold"}
            ]
        },
        {"reference_lines": [{"axis": "y", "value": 0, "label": "x@example.org"}]},
    ):
        with pytest.raises(OperationBlocked):
            validate_plot_sidecar_json({**doc, **patch})
        assert sidecar_plotly_figure({**doc, **patch}) is None


@pytest.mark.parametrize("kind", ["dot", "dotplot"])
def test_dot_area_and_expression_color(kind):
    panel, (dots,) = render(
        sidecar(
            kind,
            ["gene", "stage", "fraction", "mean"],
            [
                ["Isl1", "e09", 0.25, 1.0],
                ["Isl1", "e10", 1.0, 4.0],
                ["Chat", "e09", 0.0, 0.0],
            ],
        )
    )
    assert panel["x_categories"] == ["e09", "e10"]
    assert panel["y_categories"] == ["Isl1", "Chat"]
    assert [m["size_value"] for m in panel["marks"]] == [0.25, 1, 0]
    assert [m["value"] for m in panel["marks"]] == dots["marker"]["color"] == [1, 4, 0]
    small, large, zero = dots["marker"]["size"]
    assert zero == 0 and small**2 / large**2 == pytest.approx(0.25)


@pytest.mark.parametrize(
    "kind,mode", [("bar", None), ("stacked_bar", "stack"), ("grouped_bar", "group")]
)
def test_composition_rectangles_and_bases(kind, mode):
    document = sidecar(kind, ["stage", "count"], [["e09", 8], ["e10", 5]])
    if mode:
        document.update(
            columns=["stage", "cell_type", "count"],
            rows=[
                ["e09", "A", 2],
                ["e10", "A", 3],
                ["e09", "B", 6],
            ],
        )
    panel, traces = render(document)
    assert all(t["type"] == "bar" for t in traces)
    rects = [m for m in panel["marks"] if m["type"] == "rect"]
    assert len(rects) == len(document["rows"])
    if mode:
        assert [t["name"] for t in traces] == ["A", "B"]
        assert sidecar_plotly_figure(document)["layout"]["barmode"] == mode
        a, _, b = rects
        if mode == "stack":
            assert b["y"] == a["height"] and b["x"] == a["x"]
        else:
            assert a["x"] + a["width"] <= b["x"] + 1e-10


def test_heatmap_sparse_rectangles_preserve_missing_and_signed_scale():
    panel, (heat,) = render(
        sidecar(
            "heatmap",
            ["program", "stage", "value"],
            [
                ["A", "e09", -1],
                ["B", "e09", 0],
                ["A", "e10", 3],
            ],
        )
    )
    assert heat["type"] == "heatmap" and heat["z"] == [[-1, 3], [0, None]]
    assert heat["x"] == panel["x_categories"] == ["e09", "e10"]
    assert heat["y"] == panel["y_categories"] == ["A", "B"]
    assert panel["color_scale"]["domain"] == [heat["zmin"], heat["zmax"]] == [-3, 3]
    assert [m["value"] for m in panel["marks"]] == [-1, 0, 3]


def test_summary_boxes_and_violins_preserve_quantiles_and_ties():
    document = sidecar(
        "box",
        ["group", "min", "q1", "median", "q3", "max"],
        [
            ["A", 0, 1, 2, 4, 8],
            ["B", 2, 2, 2, 2, 2],
        ],
    )
    panel, (box,) = render(document)
    assert box["type"] == "box" and box["q1"] == [1, 2] and box["q3"] == [4, 2]
    assert box["lowerfence"] == [0, 2] and box["upperfence"] == [8, 2]
    assert box["median"] == [2, 2] and "y" not in box
    assert Counter(m["type"] for m in panel["marks"])["rect"] == 2
    document["chart_type"] = "violin"
    panel, traces = render(document)
    assert any(m["type"] == "polygon" for m in panel["marks"])
    assert any(t.get("fill") == "toself" for t in traces)
    assert "quartile" in " ".join(panel["annotations"]).lower()
    assert (
        "quartile"
        in str(sidecar_plotly_figure(document)["layout"]["annotations"]).lower()
    )


@pytest.mark.parametrize("kind", ["scatter", "scattergl"])
def test_embeddings_discrete_and_continuous_colors(kind):
    points = [[0, 2, 0.0], [3, 5, 1.25]]
    panel, (trace,) = render(
        sidecar(kind, ["x", "y", "expression"], points, color_encoding="expression")
    )
    assert trace["type"] == kind
    assert trace["marker"]["color"] == [m["value"] for m in panel["marks"]] == [0, 1.25]
    assert trace["marker"]["showscale"]
    panel, traces = render(
        sidecar(
            kind,
            ["x", "y", "group"],
            [[0, 2, "B"], [3, 5, "A"]],
            color_encoding="group",
        )
    )
    assert {t["name"]: t["x"] for t in traces} == {"B": [0], "A": [3]}
    assert {r["group"] for r in panel["rows"]} == {"B", "A"}


@pytest.mark.parametrize(
    "x_col,xs", [("x", ["e11", "e09", "e10"]), ("pseudotime", [1.2, 0.3, 0.7])]
)
def test_named_series_order_and_asymmetric_line_bounds(x_col, xs):
    records = [
        [x, s, i + 1, i + 0.75, i + 1.5] for s in ["P", "Q"] for i, x in enumerate(xs)
    ]
    panel, traces = render(
        sidecar("line", [x_col, "series", "value", "lower", "upper"], records)
    )
    assert [t["name"] for t in traces] == ["P", "Q"]
    expected = xs if x_col == "x" else sorted(xs)
    assert traces[0]["x"] == expected
    assert traces[0]["error_y"]["array"] == [0.5] * 3
    assert traces[0]["error_y"]["arrayminus"] == [0.25] * 3
    assert len([m for m in panel["marks"] if m["type"] == "polyline"]) == 2


def test_interval_uses_estimate_axis_and_named_rows():
    panel, (trace,) = render(
        sidecar(
            "interval",
            ["label", "estimate", "lower", "upper"],
            [
                ["A", -1, -3, 0.5],
                ["B", 2, 1, 4],
            ],
        )
    )
    assert panel["y_categories"] == trace["y"] == ["A", "B"]
    assert trace["x"] == [-1, 2] and trace["error_x"]["array"] == [1.5, 2]
    assert any(m.get("x1") == -3 and m.get("x2") == 0.5 for m in panel["marks"])


@pytest.mark.parametrize(
    "kind,columns,rows",
    [
        ("dot", ["gene", "group", "mean", "fraction"], [["A", "B", 0.4, 1.2]]),
        ("dot", ["gene", "group", "mean"], [["A", "B", 0.4]]),
        ("heatmap", ["gene", "group", "value"], [["A", "B", 0.4], ["A", "B", 0.7]]),
        ("grouped_bar", ["group", "value"], [["A", 0.4]]),
        (
            "violin",
            ["group", "min", "q1", "median", "q3", "max"],
            [["A", -1, 2, 0, 3, 4]],
        ),
        (
            "box",
            ["group", "min", "q1", "median", "q3", "max"],
            [["A", -1, 0, 0, True, 4]],
        ),
        ("line", ["stage", "mean", "lower", "upper"], [["A", 1, 2, 3]]),
        ("interval", ["label", "effect", "lower", "upper"], [["A", 2, 3, 1]]),
        ("scatter", ["x", "y", "expression"], [[0, 1, 0.5], [1, 2, "high"]]),
    ],
)
def test_invalid_chart_contract_rejected_during_evidence_intake(kind, columns, rows):
    with pytest.raises(OperationBlocked, match="scientific_refusal"):
        validate_plot_sidecar_json(sidecar(kind, columns, rows))


def test_sparse_cartesian_heatmap_cannot_expand_unboundedly():
    document = sidecar(
        "heatmap",
        ["gene", "group", "value"],
        [[f"G{i}", f"S{i}", i] for i in range(350)],
    )
    with pytest.raises(OperationBlocked, match="scientific_refusal"):
        validate_plot_sidecar_json(document)


def test_stacks_follow_plotly_trace_order_in_every_category():
    document = sidecar(
        "stacked_bar",
        ["stage", "series", "count"],
        [
            ["e09", "A", 1],
            ["e09", "B", 6],
            ["e10", "B", 4],
            ["e10", "A", 3],
        ],
    )
    panel, traces = render(document)
    assert [t["name"] for t in traces] == ["A", "B"]
    at_e10 = {m["group"]: m["y"] for m in panel["marks"] if m["x"] > 0}
    assert at_e10 == {"A": 0, "B": 3}


def test_numeric_cluster_ids_are_discrete_and_expression_is_numeric():
    panel, traces = render(
        sidecar(
            "scatter",
            ["x", "y", "cluster"],
            [
                [0, 2, 0],
                [1, 1, 3],
            ],
            color_encoding="cluster",
        )
    )
    assert panel["color_scale"] is None
    assert [t["name"] for t in traces] == ["0", "3"]
    with pytest.raises(OperationBlocked):
        validate_plot_sidecar_json(
            sidecar("scatter", ["x", "y", "expression"], [[1, 2, "bad"]])
        )


def test_standalone_tier1_summary_receipt_preserves_custom_encoding(tmp_path):
    from devbench.mcp.kernel_figures import emit_kernel_figure_artifacts
    from devbench.platform.workbench_receipt_plots import receipt_figure

    document = sidecar(
        "dotplot",
        ["gene", "group", "fraction", "mean"],
        [
            ["Chat", "early", 0.25, 2.4],
            ["Chat", "late", 1, 4.3],
        ],
    )
    path = tmp_path / "plot_sidecar.json"
    path.write_text(json.dumps(document))
    files, tables = emit_kernel_figure_artifacts(
        "test_kernel",
        tmp_path,
        {"plot_sidecar": {"kind": "plot_sidecar", "path": path}},
    )
    assert files["figure"]["path"].read_bytes().startswith(b"\x89PNG")
    assert tables[0]["chart_type"] == "dotplot"
    assert tables[0]["axis_labels"] == document["axis_labels"]
    assert receipt_figure(tables[0])["data"][0]["marker"]["color"] == [2.4, 4.3]


def test_explicit_missing_heatmap_tile_keeps_its_position_without_inventing_a_value():
    doc = sidecar(
        "heatmap",
        ["program", "group", "value"],
        [
            ["A", "early", 2],
            ["B", "late", None],
        ],
    )
    panel, (trace,) = render(doc)
    assert trace["z"] == [[2, None], [None, None]]
    missing = next(mark for mark in panel["marks"] if mark["keys"] == ["r-1"])
    assert missing["value"] is None and missing["type"] == "rect"
    assert panel["coverage"]["missing_rows"] == 1


def test_unclassified_chart_metadata_fails_closed_across_artifact_checks():
    from devbench.engine.tier2_artifacts import _check_sidecar

    doc = sidecar(
        "bar",
        ["group", "value"],
        [["A", 1]],
        context={"data_classification": "unclassified"},
    )
    with pytest.raises(OperationBlocked):
        validate_plot_sidecar_json(doc)
    with pytest.raises(ValueError):
        _check_sidecar(doc)


def test_duplicate_line_stages_require_one_aggregate_per_series():
    doc = sidecar(
        "line",
        ["stage", "series", "value"],
        [
            ["early", "A", 2],
            ["early", "A", 3],
        ],
    )
    with pytest.raises(OperationBlocked):
        validate_plot_sidecar_json(doc)


@pytest.mark.parametrize(
    "update",
    [
        {"q3": [0.1]},
        {"median": [None]},
        {"q1": []},
        {"lowerfence": [True]},
        {"y": [2]},
        {"upperfence": ["<script>"]},
        {"orientation": "h"},
    ],
)
def test_summary_box_strict_plotly_limits(update):
    trace = {
        "type": "box",
        "x": ["A"],
        "lowerfence": [0],
        "q1": [1],
        "median": [2],
        "q3": [3],
        "upperfence": [4],
        **update,
    }
    with pytest.raises(ValueError):
        validated_plotly_figure(json.dumps({"data": [trace]}).encode())


def test_ma_uses_mean_abundance_and_signed_effect_at_both_views():
    panel, (ma,) = render(
        sidecar(
            "scatter",
            ["gene", "baseMean", "log2FoldChange"],
            [
                ["A", 240, -1.5],
                ["B", 18, 2.2],
            ],
        ),
        axes=("baseMean", "log2FoldChange"),
    )
    assert ma["x"] == [r["x"] for r in panel["rows"]] == [240, 18]
    assert ma["y"] == [r["y"] for r in panel["rows"]] == [-1.5, 2.2]


def test_volcano_uses_adjusted_probability_and_never_floors_zero():
    doc = sidecar(
        "scatter",
        ["gene", "log2FoldChange", "pvalue", "padj"],
        [
            ["A", 1.2, 0.001, 0.01],
            ["B", -0.8, 0, 0],
        ],
    )
    panel, (volcano,) = render(doc, axes=("log2FoldChange", "-log10(padj)"))
    assert volcano["x"] == [1.2] and volcano["y"] == [2]
    assert [m["y"] for m in panel["marks"]] == [2]
    assert any("omitted from -log10" in note for note in panel["annotations"])
    doc["rows"] = [["A", 1.2, 0.7, 0.1]]
    with pytest.raises(OperationBlocked):
        validate_plot_sidecar_json(doc)


@pytest.mark.parametrize(
    "kind,expected,labels,transforms",
    [
        (
            "bulk_volcano",
            (-2, 2),
            ("log2FoldChange", "-log10(padj)"),
            ("identity", "-log10"),
        ),
        (
            "bulk_ma_comparison",
            (240, -2),
            ("baseMean", "log2FoldChange"),
            ("identity", "identity"),
        ),
    ],
)
def test_declared_de_plot_kind_selects_and_labels_the_right_coordinates(
    kind, expected, labels, transforms
):
    doc = sidecar(
        "scatter",
        ["gene", "baseMean", "log2FoldChange", "pvalue", "padj"],
        [["A", 240, -2, 0.001, 0.01]],
        plot_kind=kind,
        axis_labels={"x": "Gene", "y": "Legacy fit summary"},
        transformations=["Source model fit"],
    )
    panel, (trace,) = render(doc, axes=labels)
    assert (panel["marks"][0]["x"], panel["marks"][0]["y"]) == expected
    assert (trace["x"][0], trace["y"][0]) == expected
    assert tuple(panel["axes"][a]["label"] for a in "xy") == labels
    assert tuple(panel["axes"][a]["transform"] for a in "xy") == transforms


def test_dreamlet_legacy_axes_follow_the_emitted_volcano_and_receipt(tmp_path):
    from devbench.mcp.kernel_figures import emit_kernel_figure_artifacts
    from devbench.platform.workbench_receipt_plots import receipt_figure

    doc = sidecar(
        "scatter",
        [
            "gene_id",
            "effect",
            "standard_error",
            "ci_low",
            "ci_high",
            "p_value",
            "q_value",
        ],
        [["A", -1.8, 0.3, -2.2, -1.1, 0.001, 0.01]],
        axis_labels={"x": "Gene", "y": "Log2 fold change"},
        transformations=[
            "Log2 fold change and 95% intervals, first 4096 genes in input order"
        ],
    )
    del doc[
        "chart_type"
    ]  # The original curated producer emits a table with these two axes.
    path = tmp_path / "plot_sidecar.json"
    path.write_text(json.dumps(doc))
    files, tables = emit_kernel_figure_artifacts(
        "scrna_pseudobulk_dreamlet",
        tmp_path,
        {"plot_sidecar": {"kind": "plot_sidecar", "path": path}},
    )
    assert files["figure"]["path"].read_bytes().startswith(b"\x89PNG")
    enriched = json.loads(path.read_bytes())
    panel, (trace,) = render(enriched, axes=("Log2 fold change", "-log10(q_value)"))
    assert [m["x"] for m in panel["marks"]] == trace["x"] == [-1.8]
    assert [m["y"] for m in panel["marks"]] == trace["y"] == [2]
    assert panel["axes"]["y"]["transform"] == "-log10"
    compact = receipt_figure(tables[0])
    assert compact["layout"]["xaxis"]["title"]["text"] == "Log2 fold change"
    assert compact["layout"]["yaxis"]["title"]["text"] == "-log10(q_value)"


def test_saved_explicit_xy_are_never_recomputed():
    doc = sidecar(
        "scatter",
        ["x", "y", "effect", "q_value", "baseMean"],
        [[-0.25, 3.0, 1.0, 0.01, 240]],
        plot_kind="bulk_volcano",
    )
    panel, (trace,) = render(doc)
    assert [m["x"] for m in panel["marks"]] == trace["x"] == [-0.25]
    assert [m["y"] for m in panel["marks"]] == trace["y"] == [3.0]


def test_curated_sccoda_forest_names_each_cell_type_and_effect_axis():
    from devbench.mcp.kernel_figures import enrich_sidecar

    doc = enrich_sidecar(
        sidecar(
            "interval",
            ["condition", "cell_type", "effect", "lower", "upper"],
            [["treated", "T", 0.4, 0.1, 0.8], ["treated", "B", -0.1, -0.2, 0]],
            axis_labels={"x": "Cell type", "y": "Relative log coefficient"},
        ),
        "scrna_sccoda",
    )
    panel, (trace,) = render(doc, axes=("Relative log coefficient", "Cell type"))
    assert trace["y"] == panel["y_categories"] == ["T", "B"]
    assert trace["name"] == "treated" and trace["x"] == [0.4, -0.1]


@pytest.mark.parametrize(
    "kind,columns",
    [
        ("bulk_volcano", ["baseMean", "log2FoldChange"]),
        ("bulk_ma_comparison", ["log2FoldChange", "q_value"]),
    ],
)
def test_declared_de_kind_cannot_fall_back_to_a_different_scientific_view(
    kind, columns
):
    doc = sidecar("scatter", columns, [[2, 0.1]], plot_kind=kind)
    with pytest.raises(OperationBlocked):
        validate_plot_sidecar_json(doc)


def test_host_volcano_result_keeps_named_fit_and_failure_rows(tmp_path):
    from devbench.mcp.kernel_figures import build_host_plot_sidecar

    path = tmp_path / "result.json"
    path.write_text(
        json.dumps(
            {
                "sample_count": 6,
                "donor_count": 4,
                "rows": [
                    {"gene_symbol": "G0", "estimate_status": "failed"},
                    {
                        "gene_symbol": "G1",
                        "estimate_status": "estimated",
                        "log2FoldChange": -2,
                        "pvalue": 0.001,
                        "padj": 0.01,
                        "raw_counts": [1, 2],
                    },
                ],
            }
        )
    )
    side_path = build_host_plot_sidecar(
        "scrna_pseudobulk_dreamlet",
        tmp_path,
        {"result": {"path": path, "kind": "table"}},
    )
    doc = json.loads(side_path.read_bytes())
    assert set(doc["columns"]) == {
        "gene_symbol",
        "estimate_status",
        "log2FoldChange",
        "pvalue",
        "padj",
    }
    first, second = (dict(zip(doc["columns"], row, strict=True)) for row in doc["rows"])
    assert first["gene_symbol"] == "G0" and first["estimate_status"] == "failed"
    assert first["log2FoldChange"] is None and first["padj"] is None
    assert second["gene_symbol"] == "G1" and second["padj"] == 0.01
    assert doc["sample_count"] == 6 and doc["donor_count"] == 4
    assert doc["clinical_release_allowed"] is False
    assert doc["axis_labels"] == {"x": "log2FoldChange", "y": "-log10(padj)"}
    trace = sidecar_plotly_figure(doc)["data"][0]
    assert trace["x"] == [-2] and trace["y"] == [2]


@pytest.mark.parametrize(
    ("kind", "columns", "rows"),
    [
        (
            "interval",
            ["cell_type", "coefficient", "ci_lower", "ci_upper"],
            [["T", 0.4, 0.1, 0.8], ["B", -0.2, -0.5, 0.1]],
        ),
        (
            "interval",
            [
                "cell_type",
                "estimate",
                "credible interval lower",
                "credible interval upper",
            ],
            [["T", 0.4, 0.1, 0.8]],
        ),
        (
            "scatter",
            ["gene", "logfc", "fdr"],
            [["Mnx1", 1.8, 0.001], ["Isl1", -1.2, 0.04]],
        ),
        (
            "box",
            ["stage", "min", "q1", "median", "q3", "max"],
            [["e09", 0.0, 0.5, 1.0, 2.0, 3.0]],
        ),
    ],
)
def test_sidecar_validation_accepts_canonical_quantity_aliases(kind, columns, rows):
    from devbench.analysis.sidecar_charts import chart_from_sidecar

    doc = sidecar(kind, columns, rows)
    validate_plot_sidecar_json(doc)
    assert chart_from_sidecar(doc).kind == kind


def test_single_panel_sidecar_footer_escapes_angle_brackets():
    from devbench.platform.workbench_receipt_plots import _add_sidecar_footer

    layout = {}
    _add_sidecar_footer(layout, "exploratory", "L1", ["FDR < 0.05", "FC > 1"])
    text = layout["annotations"][0]["text"]
    assert "FDR &lt; 0.05 · FC &gt; 1" in text
    assert "<" not in text and ">" not in text


def test_reference_group_with_angle_brackets_wraps_without_splitting_entities():
    ref_group = "B" * 70 + "<2"
    doc = sidecar(
        "bar",
        ["category", "value"],
        [["A", 1]],
        reference_group=ref_group,
        reference_lines=[{"axis": "y", "value": 1, "label": "Threshold > 0"}],
    )
    figure = sidecar_plotly_figure(doc)
    assert figure is not None
    joined = " ".join(a["text"] for a in figure["layout"]["annotations"])
    assert "ref=" + "B" * 70 + "&lt;2" in joined
    assert "Threshold &gt; 0" in joined
    assert "&l " not in joined and " t;" not in joined


def test_single_panel_long_footer_stays_within_plotly_budget_and_escapes():
    doc = sidecar(
        "dotplot",
        ["gene", "stage", "mean", "fraction"],
        [["Mnx1", "e09", 2.0, 0.5]],
        reference_group="Ref < 1 " + "R" * 115,
        layer_or_unit="Unit > 0 " + "U" * 115,
        tested_universe_size=12345,
    )
    figure = sidecar_plotly_figure(doc)
    assert figure is not None
    text = figure["layout"]["annotations"][0]["text"]
    assert len(text) <= 500
    assert "<" not in text and ">" not in text
    assert "&lt;" in text and "&gt;" in text


def test_hovertemplates_and_no_canvas_custody_footer(tmp_path):
    from PIL import Image
    import io
    from devbench.analysis.scientific_plot_artifacts import render_facet_grid

    cases = [
        sidecar("bar", ["stage", "count"], [["e09", 10], ["e10", 20]]),
        sidecar("grouped_bar", ["stage", "series", "count"], [["e09", "A", 10], ["e10", "B", 20]]),
        sidecar("diverging_bar", ["facet", "category", "effect"], [["Panel 1", "Score", 0.5], ["Panel 2", "Score", -0.2]]),
        sidecar("heatmap", ["gene", "stage", "value"], [["Mnx1", "e09", 1.2], ["Isl1", "e10", -0.8]]),
        sidecar("line", ["stage", "series", "value", "lower", "upper"], [["e09", "A", 1.0, 0.8, 1.2], ["e10", "A", 1.5, 1.2, 1.8]]),
        sidecar("interval", ["label", "estimate", "lower", "upper"], [["EffectA", 0.3, 0.1, 0.5]]),
        sidecar("scatter", ["x", "y", "expression"], [[0.1, 0.2, 1.4], [0.5, 0.6, 2.8]], color_encoding="expression"),
        sidecar("dotplot", ["gene", "stage", "fraction", "mean"], [["Mnx1", "e09", 0.5, 2.1]]),
        sidecar("violin", ["group", "min", "q1", "median", "q3", "max"], [["A", 0.0, 1.0, 2.0, 3.0, 4.0]]),
    ]
    for doc in cases:
        fig = sidecar_plotly_figure(doc)
        assert fig is not None
        assert any(isinstance(t.get("hovertemplate"), str) and "<extra>" in t["hovertemplate"] for t in fig["data"])
        assert "Descriptive L1" not in json.dumps(fig["layout"].get("annotations", []))
        assert "clinical_release_allowed = false" not in json.dumps(fig["layout"].get("annotations", []))

    # Faceted PNG omits visual custody wall while keeping metadata clinical_release_allowed == False
    facet_ws = _workspace_from_sidecar(
        "custom",
        sidecar(
            "diverging_bar",
            ["facet", "category", "effect"],
            [["Panel 1", "Score", 0.5], ["Panel 2", "Score", -0.2]],
        ),
        "b" * 64,
        "run-1",
    )
    png_bytes = render_facet_grid(facet_ws, "shared")
    with Image.open(io.BytesIO(png_bytes)) as img:
        desc = json.loads(img.info["Description"])
        assert desc["clinical_release_allowed"] is False
        assert desc["source"]["sha256"] == "b" * 64
