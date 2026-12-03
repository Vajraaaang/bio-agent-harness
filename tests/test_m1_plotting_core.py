"""M1 unit tests for palettes, epistemic plot contract, catalog, bulk adapters, embedding, static renderer, and verification ledger."""
from __future__ import annotations

from copy import deepcopy
import json
from pathlib import Path
import shutil
import subprocess
import xml.etree.ElementTree as ET

import numpy as np
import pandas as pd
from PIL import Image
import pytest

ROOT = Path(__file__).resolve().parents[1]
SOURCE = {"sha256": "a" * 64, "run_id": "synthetic-m1", "kind": "synthetic"}
AXES = {
    "x": {"label": "Coordinate X", "unit": "log2_fold_change", "transform": "identity"},
    "y": {"label": "Coordinate Y", "unit": "score", "transform": "identity"},
}


def test_okabe_ito_order_and_crameri_lut_provenance_and_matplotlib_registration():
    from matplotlib import colormaps
    from matplotlib.colors import to_hex
    from devbench.analysis import plot_palettes as pp

    assert pp.OKABE_ITO[0] == "#0072B2"
    assert pp.OKABE_ITO[5] == "#D55E00"
    assert len(pp.OKABE_ITO) == 8
    assert pp.SEQUENTIAL_PALETTES == frozenset({"viridis", "cividis", "batlow", "magma"})
    assert pp.DIVERGING_PALETTES == frozenset({"vik", "roma", "RdBu_r", "coolwarm"})
    assert pp.PALETTES == set(pp.SEQUENTIAL_PALETTES | pp.DIVERGING_PALETTES)

    # Exact Crameri ScientificColourMaps v8.0 endpoints & lengths
    for name, start, end in (
        ("batlow", "#011959", "#faccfa"),
        ("vik", "#001261", "#590008"),
        ("roma", "#7e1700", "#033198"),
    ):
        table = pp.lut(name)
        assert len(table) == 256
        assert table[0] == start
        assert table[-1] == end
        assert name in colormaps
        assert to_hex(pp.matplotlib_colormap(name)(0.0)) == start

    # Idempotent re-registration
    pp.register_matplotlib_colormaps()
    assert len(pp.plotly_colorscale("batlow")) == 256
    assert pp.sample("cividis", 0.0) == to_hex(colormaps["cividis"](0.0))
    assert pp.sample("cividis", 1.0) == to_hex(colormaps["cividis"](1.0))

    with pytest.raises(ValueError, match="unsupported_scientific_palette"):
        pp.resolve_palette_name("jet")
    with pytest.raises(ValueError, match="unsupported_scientific_palette"):
        pp.resolve_palette_name("RdYlGn")


def test_collapse_categories_and_symmetric_diverging_bounds():
    from devbench.analysis import plot_palettes as pp

    # >8 categories -> top-7 mapped to OKABE_ITO[:7] (avoiding #000000) + Other (#9E9E9E)
    values = ["T_cell"] * 10 + ["B_cell"] * 9 + ["NK"] * 8 + ["Mono"] * 7 + ["DC"] * 6 + ["Mac"] * 5 + ["Endo"] * 4 + ["Fib"] * 3 + ["Plasma"] * 2 + [None]
    res = pp.collapse_categories(values, max_categories=8)
    assert len(res["kept_labels"]) == 7
    assert res["collapsed_labels"] == ["Fib", "Plasma"]
    assert res["collapsed_count"] == 2
    assert res["color_map"][pp.OTHER_LABEL] == pp.OTHER_COLOR
    assert "#000000" not in res["color_map"].values()
    assert res["mapped_values"][-1] is None
    assert res["mapped_values"].count(pp.OTHER_LABEL) == 5

    # Symmetric diverging bounds
    assert pp.continuous_domain("vik", -1.25, 3.5) == (-3.5, 3.5)
    assert pp.continuous_domain("roma", -4.0, 1.0) == (-4.0, 4.0)
    bounds = pp.diverging_bounds([-1.0, 2.0, None, -5.0], symmetric_cap=3.0)
    assert bounds["domain"] == [-3.0, 3.0]
    assert bounds["zmid"] == 0
    assert bounds["n_clipped"] == 1
    assert "1 value(s) clipped" in bounds["clipping_disclosure"]
    with pytest.raises(ValueError, match="finite"):
        pp.diverging_bounds([1.0, float("nan")])


def test_contract_crameri_epistemic_custody_and_finite_sanitization():
    from devbench.analysis.scientific_plot_contract import (
        count_nonfinite_or_missing,
        matrix_panel,
        panel,
        row,
        sanitize_finite,
        validate_panel,
    )

    assert sanitize_finite(float("nan")) is None
    assert sanitize_finite(float("inf")) is None
    cleaned, n_failed = count_nonfinite_or_missing([1.0, float("nan"), None, float("-inf"), 2.5])
    assert cleaned == [1.0, None, None, None, 2.5]
    assert n_failed == 3

    rows = [row("g1", 0.0, 1.0, group="A"), row("g2", None, None, group="A", reason="failed_fit")]
    # Diverging palettes must enforce center=0 and symmetric domain
    for div_pal in ("vik", "roma", "RdBu_r", "coolwarm"):
        with pytest.raises(ValueError, match="diverging"):
            panel("test_cap", "Test", rows, axes=deepcopy(AXES),
                  color_scale={"label": "LFC", "unit": "log2fc", "palette": div_pal, "domain": [-1.0, 2.0], "center": 0})
        with pytest.raises(ValueError, match="diverging"):
            panel("test_cap", "Test", rows, axes=deepcopy(AXES),
                  color_scale={"label": "LFC", "unit": "log2fc", "palette": div_pal, "domain": [-2.0, 2.0], "center": None})

    p = panel(
        "test_cap", "Test", rows, axes=deepcopy(AXES),
        color_scale={"label": "LFC", "unit": "log2fc", "palette": "vik", "domain": [-2.0, 2.0], "center": 0},
        epistemic_status="exploratory",
        evidence_level="L2",
        biological_unit_count=6,
        observation_count=120,
        tested_universe_size=15000,
        reference_group="Control",
        clinical_release_allowed=False,
        clipping_disclosure="No floor applied.",
        subsampling_disclosure={"n_shown": 100, "n_total": 120, "seed": 42, "method": "stratified"},
        n_failed=1,
    )
    assert p["clinical_release_allowed"] is False
    assert p["epistemic_status"] == "exploratory"
    assert json.dumps(p, allow_nan=False)

    # Reject clinical_release_allowed=True
    with pytest.raises(ValueError, match="clinical_release"):
        panel("test_cap", "Test", rows, axes=deepcopy(AXES), clinical_release_allowed=True)
    bad = deepcopy(p)
    bad["clinical_release_allowed"] = True
    with pytest.raises(ValueError, match="clinical_release"):
        validate_panel(bad)

    # matrix_panel defaults stay RdBu_r / viridis when palette is None, and support vik/batlow
    m_default = matrix_panel("mat", "Default", [[1.0, 2.0], [3.0, 4.0]], ["r1", "r2"], ["c1", "c2"], unit="expr")
    assert m_default["color_scale"]["palette"] == "viridis"
    m_vik = matrix_panel("mat", "Vik", [[-1.0, 3.0], [0.5, -0.5]], ["r1", "r2"], ["c1", "c2"], unit="lfc", palette="vik")
    assert m_vik["color_scale"]["palette"] == "vik"
    assert m_vik["color_scale"]["center"] == 0
    assert m_vik["color_scale"]["domain"] == [-3.0, 3.0]


def test_composable_mark_builders_pass_python_and_js_validation_and_static_export():
    from devbench.analysis.scientific_plot_artifacts import render_scientific_plot, export_coverage
    from devbench.analysis.scientific_plot_contract import (
        beeswarm_marks,
        forest_marks,
        interval_marks,
        panel,
        row,
        sankey_flow_marks,
        validate_panel,
    )

    rows = [
        row("study1", 0.5, 1.0, group="cohort"),
        row("study2", -0.3, 2.0, group="cohort"),
        row("pooled", 0.1, 0.0, group="pooled"),
    ]
    marks = (
        forest_marks(1.0, 0.5, 0.1, 0.9, keys=["study1"], group="cohort", weight=0.6)
        + forest_marks(2.0, -0.3, -0.8, 0.2, keys=["study2"], group="cohort", weight=0.4)
        + forest_marks(0.0, 0.1, -0.2, 0.4, keys=["pooled"], group="pooled", is_pooled=True, color="#D55E00")
        + interval_marks(0.5, 1.0, 0.7, 1.3, keys=["study1"], group="cohort")
        + beeswarm_marks([{"x": 0.0, "y": 0.2, "keys": ["study1"], "group": "cohort"}, {"x": 0.0, "y": 0.21, "keys": ["study2"], "group": "cohort"}])
        + sankey_flow_marks(
            [{"id": "S1", "x": -1.5, "y": 0.0, "width": 0.2, "height": 1.0, "label": "Sender", "keys": ["study1"]},
             {"id": "R1", "x": 1.5, "y": 0.5, "width": 0.2, "height": 1.0, "label": "Receiver", "keys": ["study2"]}],
            [{"source": "S1", "target": "R1", "source_y0": 0.1, "source_y1": 0.9, "target_y0": 0.6, "target_y1": 1.4, "keys": ["study1", "study2"]}],
        )
    )
    # Mark-level optional CI/clipped fields also validate in Python
    marks[0]["clipped"] = False
    marks[0]["ci_lower"] = 0.1
    marks[0]["ci_upper"] = 0.9
    p = panel("meta_forest_test", "Composable geometry", rows, axes=deepcopy(AXES), marks=marks)
    validate_panel(p)

    # Without JS-disallowed optional mark keys, composable marks pass Node JS renderer too
    js_marks = [{k: v for k, v in m.items() if k not in {"clipped", "ci_lower", "ci_upper"}} for m in marks]
    p_js = panel("meta_forest_test", "Composable geometry", rows, axes=deepcopy(AXES), marks=js_marks,
                 epistemic_status="confirmatory", evidence_level="L2", biological_unit_count=2, tested_universe_size=2)
    ws = {"format": "devbench.scientific-plot-workspace/1", "title": "Composable", "source": deepcopy(SOURCE),
          "panels": [p_js], "entities": [], "limitations": ["Synthetic test."]}

    svg = render_scientific_plot(ws, {"panel_id": p_js["id"], "scope": "complete"}, format="svg")
    pdf = render_scientific_plot(ws, {"panel_id": p_js["id"], "scope": "complete"}, format="pdf")
    info = export_coverage(ws, {"panel_id": p_js["id"], "scope": "complete"})
    assert b"<svg" in svg
    assert pdf.startswith(b"%PDF-")
    assert info["epistemic"]["evidence_level"] == "L2"
    assert info["epistemic"]["clinical_release_allowed"] is False

    node = shutil.which("node")
    if node:
        script = "const f=require(process.argv[1]);const w=JSON.parse(require('fs').readFileSync(0,'utf8'));const m=f.project(w,w.panels[0].id);console.log(m.scientificPanel.marks.length);"
        proc = subprocess.run([node, "-e", script, str(ROOT / "src/devbench/analysis/assets/scientific-plot-panels.js")],
                              input=json.dumps(ws), text=True, capture_output=True, timeout=30)
        assert proc.returncode == 0, proc.stderr
        assert int(proc.stdout.strip()) == len(js_marks)


def test_figure_catalog_g19_to_g22_and_new_domain_subtypes():
    from devbench.analysis.figure_catalog import figure_catalog, scientific_plot_catalog

    families = {row["id"]: row for row in figure_catalog()}
    assert [f"G{i:02d}" for i in range(1, 23)] == list(families.keys())
    for gid in ("G19", "G20", "G21", "G22"):
        assert families[gid]["legacy_producer_status"] != "unavailable"

    expected_new = {
        "donor_forensics", "milo_beeswarm", "milo_neighborhood_graph", "sccoda_effects",
        "deconvolution_diagnostics", "ccc_dotplot", "ccc_network",
        "prediction_roc_pr", "prediction_calibration", "survival_kaplan_meier",
        "meta_forest", "meta_funnel", "meta_loso", "benchmark_pareto",
    }
    subtypes = {row["id"]: row for row in scientific_plot_catalog()}
    assert expected_new <= set(subtypes)
    for name in expected_new:
        row = subtypes[name]
        assert row["description"] and row["description"] != "No registered saved-data plotting adapter."
        assert row["domain_tags"]
        assert row["extensions"]
        assert row["canonical_ids"] or row["extension_ids"]
        assert row["implementation_status"] == "implemented"


def test_plot_adapters_bulk_okabe_ito_and_epistemic_metadata():
    from devbench.analysis.plot_adapters_bulk import build_panels
    from tests.test_plot_adapters_bulk import fixture_packets

    legacy_hexes = {"#dc2626", "#2563eb", "#b45309"}
    for packet in fixture_packets():
        panels = build_panels(packet["capability"], packet["data"])
        serialized = json.dumps(panels, allow_nan=False).lower()
        for bad_hex in legacy_hexes:
            assert bad_hex not in serialized, f"{packet['capability']} still contains {bad_hex}"
        for p in panels:
            assert p["clinical_release_allowed"] is False
            assert p["epistemic_status"] == "descriptive"
            assert p["evidence_level"] == "L1"
            assert "n_failed" in p and type(p["n_failed"]) is int


def test_embedding_uses_okabe_ito_top7_other_and_distortion_caveat(tmp_path):
    from devbench.analysis.embedding import render_integration_embedding

    rng = np.random.default_rng(7)
    n_cells = 60
    batches = [f"batch_{i % 12:02d}" for i in range(n_cells)]
    df = pd.DataFrame({
        "cell_id": [f"cell_{i}" for i in range(n_cells)],
        "UMAP_1": rng.normal(size=n_cells),
        "UMAP_2": rng.normal(size=n_cells),
        "leiden": ["0"] * n_cells,
        "batch": batches,
    })
    csv_path = tmp_path / "embedding.csv"
    png_path = tmp_path / "embedding.png"
    df.to_csv(csv_path, index=False)

    res = render_integration_embedding(csv_path, png_path, batch_key="batch", condition="harmony")
    assert res["status"] == "rendered"
    assert res["plotted_cells"] == n_cells
    assert res["legend_displayed"] is True
    assert res["palette"] == "OkabeIto"
    assert res["distortion_caveat_displayed"] is True
    assert res["clinical_release_allowed"] is False
    assert set(res["plot_state"]) == {
        "rendered", "render_verified", "image_accessible",
        "scientific_assessment", "matched_threats",
        "reference_or_topology_validity_established_by_rendering",
    }
    with Image.open(png_path) as img:
        assert img.format == "PNG"

    # Also ensure tab20 is not referenced in embedding.py
    assert "tab20" not in (ROOT / "src/devbench/analysis/embedding.py").read_text()


@pytest.mark.parametrize("palette,diverging", [
    ("batlow", False),
    ("cividis", False),
    ("vik", True),
    ("roma", True),
])
def test_static_renderer_crameri_cividis_and_sidebar_cap_and_epistemic_footer(palette, diverging):
    from devbench.analysis.scientific_plot_artifacts import export_coverage, render_scientific_plot
    from devbench.analysis.scientific_plot_contract import panel, row

    rows = [row(f"g{i}", float(i), float(i % 5 - 2), group=f"Group_{i:02d}") for i in range(45)]
    p = panel(
        "synthetic_crameri",
        "Long title " * 3,
        rows,
        axes={
            "x": {"label": "Very long x axis label " * 4, "unit": "log2_fold_change", "transform": "identity"},
            "y": {"label": "Response", "unit": "score", "transform": "identity"},
        },
        color_scale={
            "label": "Effect",
            "unit": "log2fc",
            "palette": palette,
            "domain": [-2.0, 2.0] if diverging else [0.0, 44.0],
            "center": 0 if diverging else None,
        },
        epistemic_status="exploratory",
        evidence_level="L2",
        biological_unit_count=8,
        observation_count=45,
        tested_universe_size=1000,
        reference_group="WT",
        clipping_disclosure="No values clipped.",
        n_failed=0,
    )
    for i, mark in enumerate(p["marks"]):
        mark["value"] = float(i % 5 - 2) if diverging else float(i)
    ws = {"format": "devbench.scientific-plot-workspace/1", "title": "Crameri test", "source": deepcopy(SOURCE),
          "panels": [p], "entities": [], "limitations": ["Synthetic test."]}

    svg_bytes = render_scientific_plot(ws, {"panel_id": p["id"], "scope": "complete"}, format="svg")
    pdf_bytes = render_scientific_plot(ws, {"panel_id": p["id"], "scope": "complete"}, format="pdf")
    png_bytes = render_scientific_plot(ws, {"panel_id": p["id"], "scope": "complete"}, format="png")
    assert b"<svg" in svg_bytes and pdf_bytes.startswith(b"%PDF-") and png_bytes.startswith(b"\x89PNG")

    root = ET.fromstring(svg_bytes)
    desc = json.loads(root.find(".//{http://purl.org/dc/elements/1.1/}description").text)
    assert desc["publication_layout"]["decoration_overflow"] == []
    assert desc["publication_layout"]["categorical_tick_overlaps"] == []
    assert desc["epistemic"]["clinical_release_allowed"] is False
    assert desc["epistemic"]["evidence_level"] == "L2"

    # Sidebar visual cap at 36 entries while preserving all 45 in metadata
    info = export_coverage(ws, {"panel_id": p["id"], "scope": "complete"})
    assert info["epistemic"]["biological_unit_count"] == 8
    text = " ".join(e.text or "" for e in root.iter())
    assert "clinical_release_allowed = false" not in text
    assert "+9 more categories" in text


def test_verification_ledger_includes_plot_palettes_and_binds_live_ledger():
    from devbench.analysis import scientific_plot_verification as spv

    assert "plot_palettes.py" in spv._SOURCES
    catalog = spv.verified_capability_catalog()
    assert catalog["verification_status"] == "local_software_evidence_bound"
    assert catalog["scientific_validity_established"] is False
    implemented = [row for row in catalog["capabilities"] if row["implementation_status"] == "implemented"]
    assert len(implemented) >= 72
    assert all(row["verification_status"] == "verified" for row in implemented)


def test_collapsed_other_gets_neutral_gray_without_leaving_alphabetical_gap():
    from devbench.analysis import plot_palettes as pp
    from devbench.analysis.scientific_plot_artifacts import _categories, render_scientific_plot
    from devbench.analysis.scientific_plot_contract import panel, row

    # 9 categories -> top-7 (including "Zebra", which sorts after "Other") + "Other" = 8 groups
    raw_groups = (
        ["Alpha"] * 10
        + ["Beta"] * 9
        + ["Delta"] * 8
        + ["Epsilon"] * 7
        + ["Gamma"] * 6
        + ["Sigma"] * 5
        + ["Zebra"] * 4
        + ["RareA"] * 2
        + ["RareB"] * 1
    )
    collapsed = pp.collapse_categories(raw_groups, max_categories=8)
    assert len(set(collapsed["mapped_values"])) == 8

    rows = [row(f"r{i}", float(i), float(i % 5), group=g) for i, g in enumerate(collapsed["mapped_values"])]
    p = panel("bulk_volcano", "Collapsed Other Palette", rows, axes=deepcopy(AXES))
    cats = _categories(p)

    assert cats[pp.OTHER_LABEL]["color"] == pp.OTHER_COLOR
    assert cats[pp.OTHER_LABEL]["shape"] == "square"
    non_other_colors = [cats[name]["color"] for name in sorted(cats) if name != pp.OTHER_LABEL]
    assert non_other_colors == list(pp.OKABE_ITO[:7])
    assert "#000000" not in {entry["color"] for entry in cats.values()}
    assert cats["Zebra"]["color"] == pp.OKABE_ITO[6]

    ws = {"format": "devbench.scientific-plot-workspace/1", "title": "Collapsed Other", "source": deepcopy(SOURCE),
          "panels": [p], "entities": [], "limitations": ["Synthetic test."]}
    svg_bytes = render_scientific_plot(ws, {"panel_id": p["id"], "scope": "complete"}, format="svg")
    root = ET.fromstring(svg_bytes)
    desc = root.find(".//{http://purl.org/dc/elements/1.1/}description")
    assert desc is not None and desc.text is not None
    info = json.loads(desc.text)
    other_entry = next(e for e in info["legend_entries"] if e["group"] == pp.OTHER_LABEL)
    assert other_entry["styles"][0]["fill"] == pp.OTHER_COLOR
    assert other_entry["styles"][0]["shape"] == "square"

    other_idx = next(i for i, m in enumerate(p["marks"]) if m["group"] == pp.OTHER_LABEL)
    other_elem = root.find(f".//*[@id='scientific-mark-{other_idx}-point']")
    assert other_elem is not None
    other_styles = " ".join(e.get("style", "") for e in other_elem.iter()).lower()
    assert pp.OTHER_COLOR.lower() in other_styles
    assert "#000000" not in other_styles


def test_literal_other_in_top7_is_disjoint_and_embedding_does_not_double_plot(tmp_path, monkeypatch):
    from matplotlib.axes import Axes
    from devbench.analysis import plot_palettes as pp
    from devbench.analysis.embedding import render_integration_embedding

    batches = ["Other"] * 20 + [f"Rare_{i:02d}" for i in range(10) for _ in range(10 - i)]
    res = pp.collapse_categories(batches, max_categories=8)
    assert pp.OTHER_LABEL not in res["kept_labels"]
    assert len(res["kept_labels"]) == 7
    assert pp.OTHER_LABEL in res["collapsed_labels"]
    assert res["color_map"][pp.OTHER_LABEL] == pp.OTHER_COLOR
    assert len(res["color_map"]) == 8

    rng = np.random.default_rng(11)
    n_cells = len(batches)
    df = pd.DataFrame({
        "cell_id": [f"cell_{i}" for i in range(n_cells)],
        "UMAP_1": rng.normal(size=n_cells),
        "UMAP_2": rng.normal(size=n_cells),
        "leiden": ["0"] * n_cells,
        "batch": batches,
    })
    csv_path = tmp_path / "embedding_literal_other.csv"
    png_path = tmp_path / "embedding_literal_other.png"
    df.to_csv(csv_path, index=False)

    scatter_counts = []
    orig_scatter = Axes.scatter

    def _spy_scatter(self, *args, **kwargs):
        artist = orig_scatter(self, *args, **kwargs)
        scatter_counts.append(len(artist.get_offsets()))
        return artist

    monkeypatch.setattr(Axes, "scatter", _spy_scatter)
    out = render_integration_embedding(csv_path, png_path, batch_key="batch", condition="harmony")
    assert out["status"] == "rendered"
    assert out["plotted_cells"] == n_cells
    assert len(scatter_counts) == 8
    assert sum(scatter_counts) == n_cells


def test_bool_rejection_for_diverging_center_and_sankey_steps():
    from devbench.analysis.scientific_plot_contract import panel, row, sankey_flow_marks

    rows = [row("g1", 0.0, 1.0, group="A")]
    for bad_center in (False, True):
        with pytest.raises(ValueError, match="diverging"):
            panel(
                "test_cap",
                "Bool center rejected",
                rows,
                axes=deepcopy(AXES),
                color_scale={"label": "LFC", "unit": "log2fc", "palette": "vik", "domain": [-1.0, 1.0], "center": bad_center},
            )

    nodes = [{"id": "A", "x": 0.0, "y": 0.0, "width": 0.2, "height": 1.0}]
    flows = [{"source": "A", "target": "A", "source_y0": 0.0, "source_y1": 1.0, "target_y0": 0.0, "target_y1": 1.0}]
    for bad_steps in (True, False, 4.5, "16"):
        with pytest.raises(ValueError, match="plot_sankey_steps_must_be_int"):
            sankey_flow_marks(nodes, flows, steps=bad_steps)
