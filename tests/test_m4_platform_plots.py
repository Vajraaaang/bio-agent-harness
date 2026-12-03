"""M4 regression tests for Companion Studio, Plotly validator, receipt/matrix plots, MCP UI & JS assets."""

from __future__ import annotations

import base64
import io
import json
import re
import shutil
import subprocess
from pathlib import Path

import numpy as np
import pytest
from PIL import Image

from devbench.analysis import plot_palettes
from devbench.platform import (
    plugin_mcp_ui,
    plugin_workflows,
    workbench_matrix_audit_plot,
    workbench_plotly,
    workbench_receipt_plots,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
ASSETS_DIR = REPO_ROOT / "src" / "devbench" / "analysis" / "assets"


# ---------------------------------------------------------------------------
# 1. workbench_plotly.py (v4.3.0 traces, strict finite JSON, WebGL hygiene, CSP)
# ---------------------------------------------------------------------------


def test_workbench_plotly_admits_all_18_safe_traces_and_rich_options():
    specs = [
        {"data": [{"type": "scatter", "mode": "lines+markers", "x": [1, 2], "y": [3, 4], "error_x": {"type": "data", "array": [0.1, 0.2], "visible": True}, "error_y": {"type": "data", "array": [0.2, 0.3], "arrayminus": [0.1, 0.1], "symmetric": False, "visible": True}, "line": {"color": "rgba(0, 114, 178, 0.8)", "width": 2, "dash": "dot", "shape": "spline"}, "marker": {"color": ["rgb(0,114,178)", "#D55E00"], "size": [6, 8], "symbol": ["circle", "diamond"]}, "customdata": [["G1", 0.01], ["G2", 0.05]], "hovertemplate": "%{customdata[0]}<br>%{y:.2f}<extra></extra>"}], "layout": {"title": {"text": "Scatter"}, "margin": {"l": 60, "r": 20, "t": 40, "b": 50}, "legend": {"orientation": "h"}, "hovermode": "closest", "uirevision": "v1", "annotations": [{"x": 1, "y": 3, "text": "Peak", "showarrow": False}], "shapes": [{"type": "line", "x0": 1, "x1": 2, "y0": 3.5, "y1": 3.5, "line": {"color": "#9E9E9E", "dash": "dash"}}]}},
        {"data": [{"type": "scattergl", "mode": "markers", "x": [0.1, 0.2], "y": [0.3, 0.4], "xaxis": "x2", "yaxis": "y2"}], "layout": {"xaxis2": {"title": "UMAP 1", "constrain": "domain"}, "yaxis2": {"title": "UMAP 2", "scaleanchor": "x2", "scaleratio": 1, "automargin": True}}},
        {"data": [{"type": "bar", "x": ["A", "B"], "y": [10, 20], "marker": {"color": "#009E73"}}], "layout": {"barmode": "group"}},
        {"data": [{"type": "box", "y": [1, 2, 3, 4], "boxpoints": "all", "boxmean": "sd"}], "layout": {"boxmode": "group"}},
        {"data": [{"type": "violin", "y": [1, 2, 3, 4], "box": {"visible": True}, "meanline": {"visible": True}}], "layout": {"violinmode": "group"}},
        {"data": [{"type": "heatmap", "x": ["S1", "S2"], "y": ["G1", "G2"], "z": [[-1.0, 1.0], [0.5, -0.5]], "colorscale": [[0.0, "#053061"], [0.5, "#f7f7f7"], [1.0, "#67001f"]], "zmid": 0, "zmin": -1, "zmax": 1, "showscale": True, "colorbar": {"title": "log2FC"}}], "layout": {}},
        {"data": [{"type": "histogram", "x": [0.01, 0.2, 0.5, 0.9], "nbinsx": 10}], "layout": {}},
        {"data": [{"type": "histogram2d", "x": [1, 2, 3], "y": [2, 3, 4], "colorscale": "Viridis"}], "layout": {}},
        {"data": [{"type": "histogram2dcontour", "x": [1, 2, 3], "y": [2, 3, 4], "colorscale": "Cividis"}], "layout": {}},
        {"data": [{"type": "contour", "z": [[1, 2], [3, 4]], "colorscale": "Viridis"}], "layout": {}},
        {"data": [{"type": "sankey", "node": {"label": ["Sender", "Ligand", "Receiver"]}, "link": {"source": [0, 1], "target": [1, 2], "value": [1.0, 0.8]}}], "layout": {}},
        {"data": [{"type": "pie", "labels": ["CD4", "CD8"], "values": [40, 60], "hole": 0.4}], "layout": {}},
        {"data": [{"type": "table", "header": {"values": ["Gene", "q"]}, "cells": {"values": [["G1", "G2"], [0.01, 0.04]]}}], "layout": {}},
        {"data": [{"type": "parcoords", "dimensions": [{"label": "A", "values": [1, 2]}, {"label": "B", "values": [3, 4]}]}], "layout": {}},
        {"data": [{"type": "splom", "dimensions": [{"label": "PC1", "values": [0.1, 0.2]}, {"label": "PC2", "values": [0.3, 0.4]}]}], "layout": {}},
        {"data": [{"type": "treemap", "labels": ["Root", "A", "B"], "parents": ["", "Root", "Root"], "values": [10, 4, 6]}], "layout": {}},
        {"data": [{"type": "sunburst", "labels": ["Root", "A", "B"], "parents": ["", "Root", "Root"], "values": [10, 4, 6]}], "layout": {}},
        {"data": [{"type": "scatterpolar", "r": [1, 2, 3], "theta": [0, 90, 180], "mode": "lines+markers"}], "layout": {}},
    ]
    for spec in specs:
        validated = workbench_plotly.validated_plotly_figure(json.dumps(spec, allow_nan=False).encode("utf-8"))
        assert validated["data"]


@pytest.mark.parametrize(
    "bad_payload",
    [
        b'{"data":[{"type":"scatter","x":[1,2],"y":[3,NaN]}],"layout":{}}',
        b'{"data":[{"type":"scatter","x":[1,2],"y":[3,4],"error_x":{"type":"data","array":[0.1,Infinity]}}],"layout":{}}',
        b'{"data":[{"type":"heatmap","z":[[1,2],[3,4]],"zmid":NaN}],"layout":{}}',
        b'{"data":[{"type":"scatter","x":[1],"y":[2]}],"layout":{"annotations":[{"x":1,"y":2,"text":"<script>x</script>"}]}}',
        b'{"data":[{"type":"scatter","x":[1],"y":[2]}],"layout":{"images":[{"source":"x.png"}]}}',
        b'{"data":[{"type":"scatter","x":[1],"y":[2]}],"config":{"editable":true}}',
    ],
)
def test_workbench_plotly_rejects_nested_nonfinite_xss_images_and_config(bad_payload: bytes):
    with pytest.raises(ValueError):
        workbench_plotly.validated_plotly_figure(bad_payload)


def test_motor_umap_routes_through_validator_and_frame_hygiene():
    csv_bytes = b"stage,state,umap_1,umap_2\ne09,Neuroblast,0.5,1.2\ne10,Neuron,-0.3,0.4\n"
    fig = workbench_plotly.motor_umap_figure(csv_bytes)
    assert fig["_stages"] == ["e09", "e10"]
    html, nonce = workbench_plotly.render_plotly_frame(fig, "light")
    text = html.decode("utf-8")
    assert f'<style nonce="{nonce}">' in text
    assert "Plotly.purge(chart)" in text
    assert "pagehide" in text
    assert "activeGlContexts.size >= 6" in text


# ---------------------------------------------------------------------------
# 2. workbench_receipt_plots.py (scCODA intervals, no [:16] slice, sidecars)
# ---------------------------------------------------------------------------


def test_sccoda_receipt_plots_intervals_and_incomplete_guard():
    # Incomplete interval column still returns None (preserving existing contract)
    incomplete = {
        "caption": "Composition effects",
        "columns": ["Cell type", "Covariate", "Coefficient", "Credible interval lower"],
        "rows": [["Neuron", "e11", -0.2, -0.5]],
    }
    assert workbench_receipt_plots.receipt_figure(incomplete) is None

    # Complete 24-cell-type scCODA table renders all 24 with error_x & Reference cell type
    rows = [
        [
            f"Type_{i:02d}",
            "treated",
            0.35 if i % 2 == 0 else -0.25,
            0.10 if i % 2 == 0 else -0.50,
            0.60 if i % 2 == 0 else -0.05,
            "Type_00",
        ]
        for i in range(24)
    ]
    complete = {
        "caption": "Composition effects",
        "columns": [
            "Cell type",
            "Covariate",
            "Coefficient",
            "Credible interval lower",
            "Credible interval upper",
            "Reference cell type",
        ],
        "rows": rows,
    }
    fig = workbench_receipt_plots.receipt_figure(complete)
    assert fig is not None
    assert len(fig["data"][0]["y"]) == 24
    assert "error_x" in fig["data"][0]
    assert "Type_00" in json.dumps(fig["layout"]["annotations"])
    assert "clinical_release_allowed = false" not in json.dumps(fig["layout"].get("annotations", []))


def test_sidecar_plotly_figure_across_kernel_families():
    sidecars = [
        {
            "plot_kind": "bulk_volcano",
            "chart_type": "scatter",
            "title": "Bulk DE Volcano",
            "epistemic_status": "descriptive",
            "evidence_level": "L1",
            "tested_universe_size": 12000,
            "columns": ["gene_symbol", "log2fc", "q_value"],
            "rows": [["GENE1", 2.1, 0.0], ["GENE2", -1.4, 0.01], ["GENE3", float("inf") if False else 0.3, None]],
        },
        {
            "plot_kind": "meta_forest",
            "chart_type": "interval",
            "title": "Cohort Meta Forest",
            "epistemic_status": "exploratory",
            "evidence_level": "L2",
            "columns": ["study_id", "effect", "ci_lower", "ci_upper"],
            "rows": [["StudyA", 0.5, 0.2, 0.8], ["StudyB", -0.1, -0.4, 0.2]],
        },
        {
            "plot_kind": "spatial_svg_comparison",
            "chart_type": "heatmap",
            "title": "Signed Pathway Matrix",
            "epistemic_status": "exploratory",
            "evidence_level": "L1",
            "columns": ["gene_symbol", "CondA", "CondB"],
            "rows": [["G1", -1.2, 3.4], ["G2", 0.4, -0.8]],
        },
        {
            "plot_kind": "celltype_annotation",
            "chart_type": "bar",
            "title": "Annotated Clusters",
            "epistemic_status": "exploratory",
            "evidence_level": "L1",
            "columns": ["cell_type", "count"],
            "rows": [[f"Cluster_{i:02d}", 100 - i] for i in range(12)],
        },
    ]
    for sc in sidecars:
        fig = workbench_receipt_plots.sidecar_plotly_figure(sc)
        assert fig is not None
        assert "clinical_release_allowed = false" not in json.dumps(fig["layout"].get("annotations", []))
    # Verify honest q=0 disclosure on bulk volcano sidecar
    volc = workbench_receipt_plots.sidecar_plotly_figure(sidecars[0])
    assert volc is not None
    assert "omitted from -log10" in json.dumps(volc["layout"]["annotations"])
    # Verify symmetric zero-centered heatmap bounds on diverging matrix
    hm = workbench_receipt_plots.sidecar_plotly_figure(sidecars[2])
    assert hm is not None
    assert hm["data"][0]["zmid"] == 0
    assert hm["data"][0]["zmin"] == pytest.approx(-3.4)
    assert hm["data"][0]["zmax"] == pytest.approx(3.4)


# ---------------------------------------------------------------------------
# 3. workbench_matrix_audit_plot.py (Okabe-Ito, >8 collapse, >500/100 projection)
# ---------------------------------------------------------------------------


def test_matrix_audit_plot_large_cohort_and_gt8_batches(tmp_path: Path):
    n_samples = 620
    n_genes = 140
    rng = np.random.default_rng(123)
    batch = {
        "column": "batch",
        "adjusted_for": [],
        "status": "descriptive",
        "pca": {
            "sample_ids": [f"S{i:04d}" for i in range(n_samples)],
            "coordinates": rng.normal(size=(n_samples, 2)).tolist(),
            "batch_labels": [f"Batch_{i % 12:02d}" for i in range(n_samples)],
            "variance_ratio": [0.35, 0.18],
        },
        "genes": [
            {"gene_id": f"G{j:04d}", "batch_partial_r2": float((j % 100) / 100.0)}
            for j in range(n_genes)
        ],
    }
    res = workbench_matrix_audit_plot.retain_matrix_audit_plot(tmp_path, "inv1", "aud1", batch)
    assert res["reason"] is None
    assert res["figure"] is not None
    sidecar = json.loads(
        workbench_matrix_audit_plot.read_matrix_plot_blob(tmp_path, res["numeric_sidecar"]["sha256"])
    )
    assert sidecar["sample_projection"] == {
        "n_shown": 500,
        "n_total": 620,
        "seed": 9445,
        "method": "stratified_by_batch",
    }
    assert sidecar["gene_projection"] == {
        "n_shown": 100,
        "n_total": 140,
        "method": "top_batch_partial_r2",
    }
    assert len(sidecar["pca"]["sample_ids"]) == 500
    assert len(sidecar["batch"]["genes"]) == 100
    png_bytes = workbench_matrix_audit_plot.read_matrix_plot_blob(tmp_path, res["figure"]["sha256"])
    with Image.open(io.BytesIO(png_bytes)) as img:
        assert img.format == "PNG"


# ---------------------------------------------------------------------------
# 4. plugin_mcp_ui.py & plugin_workflows.py (_matrix_preview)
# ---------------------------------------------------------------------------


def test_mcp_receipt_card_renders_epistemic_custody_and_truncation():
    node = shutil.which("node")
    assert node is not None
    html = plugin_mcp_ui.card_html("receipt-card")
    js = html.split("<script>", 1)[1].split("</script>", 1)[0]
    test_script = r"""
class Element {
  constructor(tag) { this.tagName = tag; this.children = []; this.attrs = {}; this.dataset = {}; }
  append(...items) { this.children.push(...items); }
  replaceChildren() { this.children = []; }
  addEventListener() {}
  setAttribute(k, v) { this.attrs[k] = v; }
  createTHead() { const t = new Element('thead'); t.insertRow = () => { const r = new Element('tr'); t.append(r); return r; }; this.append(t); return t; }
  createTBody() { const t = new Element('tbody'); t.insertRow = () => { const r = new Element('tr'); t.append(r); return r; }; this.append(t); return t; }
}
const main = new Element('main'), footerNode = new Element('footer');
const handlers = {};
globalThis.window = {parent: {postMessage(){}}, addEventListener: (t, fn) => handlers[t] = fn};
globalThis.document = {
  body: {dataset: {card: 'receipt-card'}},
  documentElement: {style: {}},
  createElement: tag => new Element(tag),
  querySelector: sel => sel === 'main' ? main : footerNode,
};
""" + js + r"""
const png = 'data:image/png;base64,' + Buffer.from([137,80,78,71,13,10,26,10]).toString('base64');
render({
  run_id: 'r1', operation: 'bulk_de', status: 'completed',
  epistemic_status: 'descriptive', evidence_level: 'L1',
  tested_universe_size: 15000, reference_group: 'ctrl',
  clinical_release_allowed: false,
  figure_artifacts: [{capability_id: 'bulk_volcano', verified: true, sha256: 'a'.repeat(64)}],
  summary_tables: [{caption: 'DE results', columns: ['Gene', 'q'], rows: Array.from({length: 30}, (_, i) => ['G'+i, 0.01])}],
  figure_preview: png,
});
function collectText(node) { return [node.textContent || '', ...node.children.flatMap(collectText)].join('\n'); }
const mainText = collectText(main), footText = collectText(footerNode);
if (!mainText.includes('showing 20 of 30 rows')) throw new Error('Missing truncation disclosure');
if (!mainText.includes('descriptive') || !mainText.includes('15000')) throw new Error('Missing epistemic facts');
if (!mainText.includes('clinical_release_allowed = false')) throw new Error('Missing figcaption custody');
if (!footText.includes('Clinical release disabled')) throw new Error('Missing disabled footer');
"""
    res = subprocess.run([node, "-e", test_script], text=True, capture_output=True, timeout=15)
    assert res.returncode == 0, res.stderr


def test_plugin_workflows_matrix_preview_downscales_large_png(tmp_path: Path):
    # Create a noisy PNG > 36_000 bytes via matrix audit vault
    from devbench.core.protected_partitions import PartitionVault

    rng = np.random.default_rng(7)
    arr = rng.integers(0, 255, size=(600, 1350, 3), dtype=np.uint8)
    buf = io.BytesIO()
    Image.fromarray(arr).save(buf, format="PNG")
    raw_png = buf.getvalue()
    assert len(raw_png) > 36_000

    vault = PartitionVault(tmp_path / "matrix-audit-artifacts", max_bytes=8 * 1024**2)
    sha = vault.put(raw_png)
    preview = plugin_workflows._matrix_preview(tmp_path, {"plot_artifacts": {"figure": {"sha256": sha}}})
    assert preview is not None
    assert preview.startswith("data:image/png;base64,")
    decoded = base64.b64decode(preview.split(",", 1)[1])
    assert len(decoded) <= 36_000
    assert decoded.startswith(b"\x89PNG\r\n\x1a\n")


# ---------------------------------------------------------------------------
# 5. Frontend JS & HTML assets
# ---------------------------------------------------------------------------


def test_js_palettes_match_python_luts_and_diverging_domains():
    node = shutil.which("node")
    assert node is not None
    script = (
        "const P = require(process.argv[1]);"
        "console.log(JSON.stringify({"
        "  luts: Object.fromEntries(['viridis','cividis','batlow','magma','vik','roma','RdBu_r','coolwarm'].map(k => [k, P.lut(k)])),"
        "  vikDiv: P.isDiverging('vik'), romaDiv: P.isDiverging('roma'),"
        "  vikDomain: P.domain('vik', [-1.2, 4.8]), romaDomain: P.domain('roma', [-3.0, 0.5])"
        "}));"
    )
    res = subprocess.run(
        [node, "-e", script, str(ASSETS_DIR / "scientific-palettes.js")],
        text=True,
        capture_output=True,
        timeout=15,
    )
    assert res.returncode == 0, res.stderr
    data = json.loads(res.stdout)
    assert data["vikDiv"] is True and data["romaDiv"] is True
    assert data["vikDomain"] == [-4.8, 4.8]
    assert data["romaDomain"] == [-3.0, 3.0]
    for name, js_lut in data["luts"].items():
        assert tuple(js_lut) == plot_palettes.LUT[name]


def test_scientific_figure_no_inline_style_attribute_and_studio_524kb_preview():
    sf_src = (ASSETS_DIR / "scientific-figure.js").read_text(encoding="utf-8")
    assert not re.search(r"""setAttribute\(['"]style['"]""", sf_src)
    assert "cividis" in sf_src and "batlow" in sf_src and "vik" in sf_src and "roma" in sf_src

    studio_src = (ASSETS_DIR / "workbench-studio.js").read_text(encoding="utf-8")
    assert "524288" in studio_src
    assert "{1,48000}" not in studio_src
    assert ".slice(0, 16)" not in studio_src

    ui_html = (ASSETS_DIR / "workbench-ui.html").read_text(encoding="utf-8")
    for fam in ("G19:", "G20:", "G21:", "G22:"):
        assert fam in ui_html
    assert "credentials:'same-origin'" in ui_html


def test_scientific_plot_panels_crameri_ci_spatial_and_other_grey():
    node = shutil.which("node")
    assert node is not None
    script = r"""
const P = require(process.argv[1]);
const ws = {
  format: 'devbench.scientific-plot-workspace/1',
  source: {sha256: 'a'.repeat(64), run_id: 'r1', kind: 'synthetic'},
  title: 'Panel M4 Check',
  entities: [],
  limitations: ['L1 only'],
  panels: [{
    id: 'p1', capability: 'spatial_tissue_overlay', title: 'Spatial & CI',
    entity_kind: 'spot',
    axes: {x: {label: 'X', unit: 'spatial_coordinate', transform: 'identity'}, y: {label: 'Y', unit: 'spatial_coordinate', transform: 'identity'}},
    x_categories: [], y_categories: [],
    color_scale: {label: 'Effect', unit: 'log2FC', palette: 'vik', domain: [-2, 2], center: 0},
    size_scale: null,
    reference_lines: [],
    annotations: [],
    availability: {status: 'available', reason: null},
    coverage: {source_rows: 8, coordinate_rows: 8, missing_rows: 0, mark_count: 8, truncated: false},
    epistemic_status: 'exploratory',
    evidence_level: 'L1',
    clinical_release_allowed: false,
    limitations: [],
    rows: [
      ...['A','B','C','D','E','F','G','Other'].map((g, i) => ({
        id: 'id'+i, key: 'k'+i, entity_kind: 'spot', x: i, y: i * 0.5, group: g, status: 'recorded', reason: null, warnings: [], details: {}, link: null,
      })),
    ],
    marks: [
      ...['A','B','C','D','E','F','G','Other'].map((g, i) => ({
        type: 'point', keys: ['k'+i], group: g, x: i, y: i * 0.5, radius: 3, value: (i - 3.5) * 0.4, clipped: i === 0, ci_lower: -0.5, ci_upper: 0.5,
      })),
    ],
  }],
};
const m = P.project(ws, 'p1');
if (!m.equalAspect) throw new Error('Expected equalAspect true for spatial_tissue_overlay');
if (m.epistemicStatus !== 'exploratory' || m.clinicalReleaseAllowed !== false) throw new Error('Missing epistemic projection');
const cats = P.legend(m, {}, 'complete').categories;
// With continuous vik color scale, check group color via non-continuous workspace
ws.panels[0].color_scale = null;
ws.panels[0].marks.forEach(mk => { delete mk.value; });
const m2 = P.project(ws, 'p1');
const otherColor = P.color(m2, {type: 'point', keys: ['k7'], group: 'Other', x: 7, y: 3.5, radius: 3});
if (otherColor.toUpperCase() !== '#9E9E9E') throw new Error('Expected #9E9E9E for Other, got ' + otherColor);

// Inverted CI must throw
const bad = JSON.parse(JSON.stringify(ws));
bad.panels[0].marks[0].ci_lower = 1.0;
bad.panels[0].marks[0].ci_upper = 0.2;
let threw = false;
try { P.prepareWorkspace(bad); } catch (_) { threw = true; }
if (!threw) throw new Error('Inverted CI should throw');

// No style="image-orientation:none" in svgMarks source
const fs = require('node:fs');
const src = fs.readFileSync(process.argv[1], 'utf8');
if (src.includes('style="image-orientation')) throw new Error('Inline style attribute remains in scientific-plot-panels.js');
console.log('OK');
"""
    res = subprocess.run(
        [node, "-e", script, str(ASSETS_DIR / "scientific-plot-panels.js")],
        text=True,
        capture_output=True,
        timeout=15,
    )
    assert res.returncode == 0, res.stderr


def test_workbench_ui_contrast_volcano_runtime_plots_all_positive_and_discloses_zero_q():
    node = shutil.which("node")
    assert node is not None
    html = (ASSETS_DIR / "workbench-ui.html").read_text(encoding="utf-8")
    start = html.index("function renderContrastFiguresCanvas(")
    end = html.index("let showDatasetStructure=false", start)
    fn_src = html[start:end]
    script = r"""
class El {
  constructor(tag) { this.tagName = tag; this.children = []; this.attrs = {}; this.style = {}; this.className = ''; this.textContent = ''; }
  append(...nodes) { for (const n of nodes) this.children.push(typeof n === 'string' ? {textContent: n, children: [], attrs: {}} : n); }
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
  setAttribute(k, v) { this.attrs[k] = v; }
  remove() {}
}
const els = { 'results-empty': new El('p') };
globalThis.document = {
  createElement: tag => new El(tag),
  createElementNS: (_, tag) => new El(tag),
  body: new El('body'),
};
const el = id => els[id] || (els[id] = new El('div'));
const investigationController = null;
""" + fn_src + r"""
const rows = [];
for (let i = 0; i < 120; i++) rows.push(['G' + i, 1.5 + (i % 5) * 0.2, 1e-4, 1e-3 + i * 1e-4, 'estimated']);
rows.push(['G_ZERO_1', 3.2, 0.0, 0.0, 'estimated']);
rows.push(['G_ZERO_2', -2.8, 0.0, 0.0, 'estimated']);
rows.push(['G_FAIL', null, null, null, 'failed']);
const host = new El('div');
renderContrastFiguresCanvas(host, [{
  caption: 'Exploratory gene preview · e11',
  columns: ['Gene', 'Log2 fold change', 'P value', 'BH q value', 'Estimate status'],
  rows,
}], null);
function walk(node) { return [node, ...(node.children || []).flatMap(walk)]; }
const allNodes = walk(host);
const circles = allNodes.filter(n => n.tagName === 'circle');
if (circles.length !== 120) throw new Error('Expected 120 plotted circles, got ' + circles.length);
const tableRows = allNodes.filter(n => n.tagName === 'tr');
// 1 header + 123 data rows
if (tableRows.length !== 124) throw new Error('Expected 124 table rows (no .slice(0,50)), got ' + tableRows.length);
const texts = allNodes.map(n => n.textContent || '').join('\n');
if (!texts.includes('120 plotted') || !texts.includes('2 with BH q = 0 omitted')) {
  throw new Error('Missing honest q=0 disclosure: ' + texts);
}
console.log('OK');
"""
    res = subprocess.run([node, "-e", script], text=True, capture_output=True, timeout=15)
    assert res.returncode == 0, res.stderr


# ---------------------------------------------------------------------------
# 6. M4 Iteration 2 Remediation Regression Tests
# ---------------------------------------------------------------------------


def test_workbench_plotly_admits_valid_rich_nested_trace_configs():
    specs = [
        {
            "data": [
                {
                    "type": "table",
                    "columnwidth": [1.5, 1.0],
                    "header": {
                        "values": ["Gene", "q"],
                        "fill": {"color": "#0072B2"},
                        "font": {"color": "#FFFFFF", "size": 12, "family": "system-ui"},
                        "align": ["left", "right"],
                        "line": {"color": "#CBD5E1", "width": 1},
                    },
                    "cells": {
                        "values": [["G1", "G2"], [0.01, 0.04]],
                        "fill": {"color": [["#FFFFFF", "#F8FAFC"], ["#FFFFFF", "#F8FAFC"]]},
                        "font": {"color": "#1E293B", "size": 11, "family": "sans-serif"},
                        "align": "center",
                        "line": {"color": "#E2E8F0", "width": [1, 1]},
                    },
                }
            ],
            "layout": {},
        },
        {
            "data": [
                {
                    "type": "parcoords",
                    "dimensions": [
                        {
                            "label": "Score",
                            "values": [0.1, 0.9],
                            "range": [0.0, 1.0],
                            "tickvals": [0.0, 0.5, 1.0],
                            "ticktext": ["Low", "Mid", "High"],
                        },
                        {"label": "Depth", "values": [100, 200], "range": [50, 250]},
                    ],
                }
            ],
            "layout": {},
        },
        {
            "data": [
                {
                    "type": "splom",
                    "diagonal": {"visible": False},
                    "showupperhalf": False,
                    "showlowerhalf": True,
                    "dimensions": [
                        {"label": "PC1", "values": [0.1, 0.2]},
                        {"label": "Group", "values": ["A", "B"]},
                    ],
                }
            ],
            "layout": {},
        },
        {
            "data": [
                {
                    "type": "violin",
                    "y": [1.0, 2.0, 3.0],
                    "box": {"visible": True, "width": 0.4, "fillcolor": "#E69F00", "line": {"color": "#000000", "width": 1.5}},
                    "meanline": {"visible": True, "color": "#D55E00", "width": 2},
                }
            ],
            "layout": {},
        },
        {
            "data": [
                {
                    "type": "histogram",
                    "x": [0.1, 0.2, 0.5],
                    "cumulative": {"enabled": True, "direction": "increasing", "currentbin": "include"},
                }
            ],
            "layout": {},
        },
        {
            "data": [
                {
                    "type": "sankey",
                    "arrangement": "snap",
                    "orientation": "h",
                    "valueformat": ".2f",
                    "valuesuffix": "%",
                    "node": {
                        "label": ["Sender", "Receiver"],
                        "customdata": [["S1"], ["R1"]],
                        "hovertemplate": "%{label}<extra></extra>",
                    },
                    "link": {
                        "source": [0],
                        "target": [1],
                        "value": [1.0],
                        "customdata": [["L1"]],
                        "hovertemplate": "%{value}<extra></extra>",
                    },
                }
            ],
            "layout": {},
        },
        {
            "data": [
                {
                    "type": "treemap",
                    "labels": ["Root", "A"],
                    "parents": ["", "Root"],
                    "values": [10, 10],
                    "branchvalues": "total",
                    "maxdepth": 2,
                }
            ],
            "layout": {},
        },
        {
            "data": [
                {
                    "type": "sunburst",
                    "labels": ["Root", "A"],
                    "parents": ["", "Root"],
                    "values": [10, 4],
                    "branchvalues": "remainder",
                    "maxdepth": -1,
                }
            ],
            "layout": {},
        },
        {
            "data": [
                {
                    "type": "scatterpolar",
                    "r": [1, 2, 1],
                    "theta": [0, 120, 240],
                    "fill": "toself",
                }
            ],
            "layout": {},
        },
    ]
    for spec in specs:
        validated = workbench_plotly.validated_plotly_figure(json.dumps(spec, allow_nan=False).encode("utf-8"))
        assert validated["data"]


@pytest.mark.parametrize(
    "bad_trace",
    [
        # 1. table.cells.font XSS
        {"type": "table", "header": {"values": ["G"]}, "cells": {"values": [["G1"]], "font": {"color": "<script>alert(1)</script>"}}},
        # 2. table.columnwidth XSS / invalid
        {"type": "table", "columnwidth": "javascript:alert(1)", "header": {"values": ["G"]}, "cells": {"values": [["G1"]]}},
        {"type": "table", "columnwidth": [1.0, -0.5], "header": {"values": ["G", "q"]}, "cells": {"values": [["G1"], [0.1]]}},
        # 3. table.header.align XSS
        {"type": "table", "header": {"values": ["G"], "align": "<script>x</script>"}, "cells": {"values": [["G1"]]}},
        # 4. table.cells.line & fill XSS
        {"type": "table", "header": {"values": ["G"]}, "cells": {"values": [["G1"]], "line": {"color": "javascript:alert(1)"}}},
        {"type": "table", "header": {"values": ["G"], "fill": {"color": "<img onerror=1>"}}, "cells": {"values": [["G1"]]}},
        {"type": "table", "header": {"values": ["G"]}, "cells": {"values": [["G1"]], "font": {"size": True}}},
        # 5. parcoords.dimensions ticktext/tickvals/range/values
        {"type": "parcoords", "dimensions": [{"label": "A", "values": [1, 2], "ticktext": ["<script>x</script>", "ok"]}]},
        {"type": "parcoords", "dimensions": [{"label": "A", "values": [1, 2], "tickvals": "<script>1</script>"}]},
        {"type": "parcoords", "dimensions": [{"label": "A", "values": [1, 2], "range": [5, 1]}]},
        {"type": "parcoords", "dimensions": [{"label": "A", "values": ["<script>x</script>", "ok"]}]},
        # 6. splom.diagonal / showupperhalf / showlowerhalf
        {"type": "splom", "diagonal": {"visible": "<script>x</script>"}, "dimensions": [{"label": "A", "values": [1, 2]}]},
        {"type": "splom", "showupperhalf": "bad", "dimensions": [{"label": "A", "values": [1, 2]}]},
        {"type": "splom", "showlowerhalf": 1, "dimensions": [{"label": "A", "values": [1, 2]}]},
        # 7. violin.box & violin.meanline
        {"type": "violin", "y": [1, 2, 3], "box": {"visible": True, "fillcolor": "<script>alert(1)</script>"}},
        {"type": "violin", "y": [1, 2, 3], "box": {"visible": True, "line": {"color": "javascript:alert(1)"}}},
        {"type": "violin", "y": [1, 2, 3], "meanline": {"visible": True, "color": "<script>x</script>"}},
        # 8. sankey unvalidated fields & self-loops
        {"type": "sankey", "node": {"label": ["A", "B"], "hovertemplate": "<script>x</script>"}, "link": {"source": [0], "target": [1], "value": [1.0]}},
        {"type": "sankey", "node": {"label": ["A", "B"]}, "link": {"source": [0], "target": [1], "value": [1.0], "hovertemplate": "<script>x</script>"}},
        {"type": "sankey", "node": {"label": ["A", "B"], "customdata": ["<script>x</script>"]}, "link": {"source": [0], "target": [1], "value": [1.0]}},
        {"type": "sankey", "node": {"label": ["A", "B"]}, "link": {"source": [0], "target": [1], "value": [1.0], "customdata": ["javascript:alert(1)"]}},
        {"type": "sankey", "arrangement": "<script>x</script>", "node": {"label": ["A", "B"]}, "link": {"source": [0], "target": [1], "value": [1.0]}},
        {"type": "sankey", "orientation": "diag", "node": {"label": ["A", "B"]}, "link": {"source": [0], "target": [1], "value": [1.0]}},
        {"type": "sankey", "valueformat": "<script>x</script>", "node": {"label": ["A", "B"]}, "link": {"source": [0], "target": [1], "value": [1.0]}},
        {"type": "sankey", "node": {"label": ["A", "B"]}, "link": {"source": [0], "target": [0], "value": [1.0]}},
        # 9. histogram.cumulative
        {"type": "histogram", "x": [1, 2, 3], "cumulative": {"enabled": "<script>alert(1)</script>"}},
        {"type": "histogram", "x": [1, 2, 3], "cumulative": {"direction": "sideways"}},
        # 10. treemap/sunburst branchvalues & maxdepth
        {"type": "treemap", "labels": ["R", "A"], "parents": ["", "R"], "branchvalues": "<script>x</script>"},
        {"type": "treemap", "labels": ["R", "A"], "parents": ["", "R"], "maxdepth": "bad"},
        {"type": "sunburst", "labels": ["R", "A"], "parents": ["", "R"], "maxdepth": True},
        {"type": "sunburst", "labels": ["R", "A"], "parents": ["", "R"], "maxdepth": 128},
        # 11. scatterpolar.fill
        {"type": "scatterpolar", "r": [1, 2], "theta": [0, 90], "fill": "<script>x</script>"},
    ],
)
def test_workbench_plotly_rejects_all_nested_xss_type_and_self_loop_probes(bad_trace: dict):
    payload = json.dumps({"data": [bad_trace], "layout": {}}, allow_nan=False).encode("utf-8")
    with pytest.raises(ValueError):
        workbench_plotly.validated_plotly_figure(payload)


def test_receipt_and_sidecar_reject_out_of_bounds_intervals_without_clamping():
    for bad_row in (
        ["BelowCI", "treated", 0.05, 0.20, 0.60, "Ref"],
        ["AboveCI", "treated", 0.90, 0.20, 0.60, "Ref"],
        ["InvertedCI", "treated", 0.40, 0.60, 0.20, "Ref"],
    ):
        comp = {
            "caption": "Composition effects",
            "columns": [
                "Cell type",
                "Covariate",
                "Coefficient",
                "Credible interval lower",
                "Credible interval upper",
                "Reference cell type",
            ],
            "rows": [["Valid", "treated", 0.40, 0.20, 0.60, "Ref"], bad_row],
        }
        assert workbench_receipt_plots.receipt_figure(comp) is None

        sidecar = {
            "plot_kind": "meta_forest",
            "chart_type": "interval",
            "title": "Interval Validation",
            "columns": ["study_id", "effect", "ci_lower", "ci_upper"],
            "rows": [["Valid", 0.40, 0.20, 0.60], [bad_row[0], bad_row[2], bad_row[3], bad_row[4]]],
        }
        assert workbench_receipt_plots.sidecar_plotly_figure(sidecar) is None


def test_sidecar_all_zero_q_volcano_emits_disclosed_summary_figure():
    sidecar = {
        "plot_kind": "bulk_volcano",
        "chart_type": "scatter",
        "title": "All Zero Q Volcano",
        "epistemic_status": "exploratory",
        "evidence_level": "L1",
        "tested_universe_size": 500,
        "columns": ["gene_symbol", "log2fc", "q_value"],
        "rows": [["GENE1", 2.4, 0.0], ["GENE2", -1.8, 0.0]],
    }
    fig = workbench_receipt_plots.sidecar_plotly_figure(sidecar)
    assert fig is not None
    assert fig["data"][0]["type"] == "bar"
    assert fig["data"][0]["y"] == [2]
    ann_text = json.dumps(fig["layout"].get("annotations", []))
    assert "All 2 genes have BH q = 0" in ann_text
    assert "no floor substituted" in ann_text
    assert "Exploratory L1" not in ann_text
    assert "clinical_release_allowed = false" not in ann_text


def test_sidecar_privacy_redaction_and_comparison_title_sanitization():
    base = {
        "plot_kind": "celltype_annotation",
        "chart_type": "bar",
        "title": "Cluster Counts",
        "columns": ["cell_type", "count"],
        "rows": [["Tcell", 10], ["Bcell", 20]],
    }
    for cls in ("private", "clinical", "private_clinical", "controlled_access"):
        assert workbench_receipt_plots.sidecar_plotly_figure({**base, "data_classification": cls}) is None

    assert workbench_receipt_plots.sidecar_plotly_figure({**base, "columns": ["patient_mrn", "count"], "rows": [["MRN_001", 10]]}) is None
    assert workbench_receipt_plots.sidecar_plotly_figure({**base, "title": "Clinical cohort summary"}) is None
    assert workbench_receipt_plots.sidecar_plotly_figure({**base, "rows": [["MRN_001", 10]]}) is None

    # Legitimate comparison characters in title work without weakening XSS rejection
    gt_fig = workbench_receipt_plots.sidecar_plotly_figure({**base, "title": ">8 categories"})
    assert gt_fig is not None
    lt_fig = workbench_receipt_plots.sidecar_plotly_figure({**base, "title": "FDR < 0.05 summary"})
    assert lt_fig is not None
    assert workbench_receipt_plots.sidecar_plotly_figure({**base, "title": "<script>alert(1)</script>"}) is None


def test_workbench_ui_contrast_volcano_treats_out_of_range_qv_consistently():
    node = shutil.which("node")
    assert node is not None
    html = (ASSETS_DIR / "workbench-ui.html").read_text(encoding="utf-8")
    start = html.index("function renderContrastFiguresCanvas(")
    end = html.index("let showDatasetStructure=false", start)
    fn_src = html[start:end]
    script = r"""
class El {
  constructor(tag) { this.tagName = tag; this.children = []; this.attrs = {}; this.style = {}; this.className = ''; this.textContent = ''; }
  append(...nodes) { for (const n of nodes) this.children.push(typeof n === 'string' ? {textContent: n, children: [], attrs: {}} : n); }
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
  setAttribute(k, v) { this.attrs[k] = v; }
  remove() {}
}
const els = { 'results-empty': new El('p') };
globalThis.document = {
  createElement: tag => new El(tag),
  createElementNS: (_, tag) => new El(tag),
  body: new El('body'),
};
const el = id => els[id] || (els[id] = new El('div'));
const investigationController = null;
""" + fn_src + r"""
const host = new El('div');
renderContrastFiguresCanvas(host, [{
  caption: 'Exploratory gene preview · e11',
  columns: ['Gene', 'Log2 fold change', 'P value', 'BH q value', 'Estimate status'],
  rows: [
    ['G_OK', 1.4, 1e-3, 0.02, 'estimated'],
    ['G_ZERO', 2.0, 0.0, 0.0, 'estimated'],
    ['G_FAIL', null, null, null, 'failed'],
    ['G_BAD_GT1', 1.2, 0.5, 1.5, 'estimated'],
    ['G_BAD_NEG', -1.1, 0.5, -0.1, 'estimated'],
  ],
}], null);
function walk(node) { return [node, ...(node.children || []).flatMap(walk)]; }
const allNodes = walk(host);
const circles = allNodes.filter(n => n.tagName === 'circle');
if (circles.length !== 1) throw new Error('Expected 1 plotted circle, got ' + circles.length);
const texts = allNodes.map(n => n.textContent || '').join('\n');
if (!texts.includes('1 plotted · 1 with BH q = 0 omitted') || !texts.includes('3 failed/withheld')) {
  throw new Error('withheldCount mismatch for out-of-range qv: ' + texts);
}
const pills = allNodes.filter(n => n.className === 'wc-status-pill').map(n => n.textContent);
if (pills.filter(p => p === 'Estimated').length !== 2) throw new Error('Out-of-range qv labeled Estimated: ' + JSON.stringify(pills));
if (pills.filter(p => p === 'Invalid q').length !== 2) throw new Error('Expected 2 Invalid q pills: ' + JSON.stringify(pills));
if (pills.filter(p => p === 'Withheld').length !== 1) throw new Error('Expected 1 Withheld pill: ' + JSON.stringify(pills));
console.log('OK');
"""
    res = subprocess.run([node, "-e", script], text=True, capture_output=True, timeout=15)
    assert res.returncode == 0, res.stderr


def test_plugin_workflows_matrix_preview_rejects_corrupt_small_png(tmp_path: Path):
    from devbench.core.protected_partitions import PartitionVault

    corrupt_png = b"\x89PNG\r\n\x1a\n" + b"corrupt_payload_under_36kb"
    vault = PartitionVault(tmp_path / "matrix-audit-artifacts", max_bytes=8 * 1024**2)
    sha = vault.put(corrupt_png)
    assert plugin_workflows._matrix_preview(tmp_path, {"plot_artifacts": {"figure": {"sha256": sha}}}) is None


def test_matrix_audit_plot_rejects_nonfinite_variance_ratio_before_render(tmp_path: Path):
    batch = {
        "column": "batch",
        "adjusted_for": [],
        "status": "descriptive",
        "pca": {
            "sample_ids": ["S1", "S2"],
            "coordinates": [[0.1, 0.2], [-0.1, -0.2]],
            "batch_labels": ["B1", "B2"],
            "variance_ratio": [0.5, float("nan")],
        },
        "genes": [{"gene_id": "G1", "batch_partial_r2": 0.2}],
    }
    res = workbench_matrix_audit_plot.retain_matrix_audit_plot(tmp_path, "inv_nan", "aud_nan", batch)
    assert res["reason"] == "pca_two_components_required"
    assert res["figure"] is None
    assert res["numeric_sidecar"] is None


def test_workbench_plotly_grid_subplots_accepts_valid_refs_and_rejects_markup_or_invalid_axes():
    valid_spec = {
        "data": [
            {"type": "scatter", "x": [1, 2], "y": [3, 4]},
            {"type": "scatter", "x": [1, 2], "y": [5, 6], "xaxis": "x2", "yaxis": "y"},
            {"type": "scatter", "x": [1, 2], "y": [7, 8], "xaxis": "x", "yaxis": "y2"},
        ],
        "layout": {
            "grid": {
                "rows": 2,
                "columns": 2,
                "pattern": "independent",
                "subplots": [["xy", "x2y"], ["", "xy2"]],
            }
        },
    }
    validated = workbench_plotly.validated_plotly_figure(
        json.dumps(valid_spec, allow_nan=False).encode("utf-8")
    )
    assert validated["layout"]["grid"]["subplots"] == [["xy", "x2y"], ["", "xy2"]]
    assert workbench_plotly._valid_grid(valid_spec["layout"]["grid"]) is True

    for bad_subplots in (
        [["<script>"]],
        [["<img/x>"]],
        [["bad"]],
        [["x9y9"]],
    ):
        assert workbench_plotly._valid_grid({"subplots": bad_subplots}) is False
        bad_payload = json.dumps(
            {
                "data": [{"type": "scatter", "x": [1], "y": [2]}],
                "layout": {"grid": {"subplots": bad_subplots}},
            },
            allow_nan=False,
        ).encode("utf-8")
        with pytest.raises(ValueError):
            workbench_plotly.validated_plotly_figure(bad_payload)


def test_t5_workbench_plotly_colorbar_len_and_table_column_consistency():
    valid_cb = {
        "data": [{"type": "heatmap", "x": ["S1"], "y": ["G1"], "z": [[1.0]], "colorbar": {"title": "val", "len": 0.8}}],
        "layout": {},
    }
    assert workbench_plotly.validated_plotly_figure(json.dumps(valid_cb).encode("utf-8"))["data"]

    for bad_len in (-0.5, 0.0, 1.5):
        bad_cb = {
            "data": [{"type": "heatmap", "x": ["S1"], "y": ["G1"], "z": [[1.0]], "colorbar": {"len": bad_len}}],
            "layout": {},
        }
        with pytest.raises(ValueError):
            workbench_plotly.validated_plotly_figure(json.dumps(bad_cb).encode("utf-8"))

    bad_tbl = {
        "data": [{"type": "table", "header": {"values": ["Gene", "q"]}, "cells": {"values": [["G1", "G2"]]}}],
        "layout": {},
    }
    with pytest.raises(ValueError, match="table"):
        workbench_plotly.validated_plotly_figure(json.dumps(bad_tbl).encode("utf-8"))


def test_t5_sidecar_plotly_figure_escapes_comparisons_and_blocks_forbidden_cols():
    # Escapes < / > in gene_symbol, reference_group, layer_or_unit, and axis column names
    volcano = {
        "plot_kind": "bulk_volcano",
        "chart_type": "scatter",
        "title": "FDR < 0.05 Volcano",
        "epistemic_status": "descriptive",
        "evidence_level": "L1",
        "reference_group": "ctrl > 0",
        "layer_or_unit": "donor >= 3",
        "columns": ["gene_symbol", "log2fc > 0", "q_value"],
        "rows": [["GENE<0.05", 2.1, 0.01], ["GENE>1", -1.4, 0.02]],
    }
    fig = workbench_receipt_plots.sidecar_plotly_figure(volcano)
    assert fig is not None
    serialized = json.dumps(fig)
    assert "&lt;" in serialized and "&gt;" in serialized

    # Bar and interval variants with < / > also render cleanly
    bar_sc = {
        "plot_kind": "celltype_annotation",
        "chart_type": "bar",
        "title": "Counts > 10",
        "columns": ["cell_type", "count > 0"],
        "rows": [["Cluster < 1", 15], ["Cluster > 2", 25]],
    }
    assert workbench_receipt_plots.sidecar_plotly_figure(bar_sc) is not None

    interval_sc = {
        "plot_kind": "meta_forest",
        "chart_type": "interval",
        "title": "Meta > 0",
        "reference_group": "base < 1",
        "columns": ["study_id", "effect > 0", "ci_lower", "ci_upper"],
        "rows": [["Study < 1", 0.5, 0.2, 0.8]],
    }
    assert workbench_receipt_plots.sidecar_plotly_figure(interval_sc) is not None

    # XSS tags in row/title/reference_group must still be rejected
    assert workbench_receipt_plots.sidecar_plotly_figure(
        {**volcano, "rows": [["<script>alert(1)</script>", 1.2, 0.01]]}
    ) is None
    assert workbench_receipt_plots.sidecar_plotly_figure(
        {**volcano, "reference_group": "<img src=x onerror=alert(1)>"}
    ) is None

    # Forbidden raw/identifying columns & private sentinel must be rejected even without data_classification
    for bad_col in ("raw_counts", "cell_id", "barcode", "patient_id", "subject_id", "feature_id", "ensembl_id", "RAW_COUNTS", "Cell_ID"):
        bad_sc = {
            "plot_kind": "celltype_annotation",
            "chart_type": "bar",
            "title": "Summary",
            "columns": [bad_col, "count"],
            "rows": [["ID1", 10]],
        }
        assert workbench_receipt_plots.sidecar_plotly_figure(bad_sc) is None
    assert workbench_receipt_plots.sidecar_plotly_figure(
        {
            "title": "private_data_local_studio_only",
            "columns": ["gene_symbol", "count"],
            "rows": [["TP53", 5]],
        }
    ) is None


def test_t5_studio_renders_plotly_paths_and_3col_composition():
    from tests.test_workbench_studio_thesis import _run

    _run(r"""
const listeners = new Set(), timers = new Map();
let nextTimer = 0;
globalThis.setTimeout = fn => { timers.set(++nextTimer, fn); return nextTimer; };
globalThis.clearTimeout = id => timers.delete(id);
globalThis.addEventListener = (_type, fn, opts) => {
  listeners.add(fn);
  opts?.signal?.addEventListener('abort', () => listeners.delete(fn), {once: true});
};
globalThis.removeEventListener = (_type, fn) => listeners.delete(fn);
Node.prototype.remove = function() {
  const parent = walk(container).find(node => node.children.includes(this));
  if (parent) parent.children = parent.children.filter(child => child !== this);
};

const runId = 'b'.repeat(32);
const sha = 'a'.repeat(64);
const compTable = {
  caption: 'Composition effects',
  columns: ['Cell type', 'Covariate', 'Coefficient'],
  rows: [['Neuron', 'e11', -0.25], ['Astrocyte', 'e11', 0.4]],
};
const deTable = {
  caption: 'Differential expression summary',
  columns: ['gene_symbol', 'log2fc', 'q_value'],
  rows: [['TP53', 1.8, 0.002], ['CD4', -1.1, 0.04]],
};
const qcTable = {
  caption: 'QC retention by group',
  columns: ['Group', 'Input', 'Retained'],
  rows: [['ctrl', 100, 90], ['stim', 100, 85]],
};
const view = {
  session_id: sessionId,
  plugin_session: {
    runs: [{
      status: 'completed',
      run_id: runId,
      replay_bundle_sha256: sha,
      summary_tables: [compTable, deTable, qcTable],
      plotly_paths: {
        '0': `/api/scientific/adaptive/${sessionId}/receipt-plot/${runId}/0/${sha}/plotly`,
        '1': `/api/scientific/adaptive/${sessionId}/receipt-plot/${runId}/1/${sha}/plotly`,
        '2': `/api/scientific/adaptive/${sessionId}/receipt-plot/${runId}/2/${sha}/plotly`,
      },
    }],
  },
};

// 1. With allowPlotly: true, all 3 tables (including 3-col Composition & DE summary) render iframes
WorkbenchStudio.renderSession(container, 'figures', view, {allowPlotly: true});
const frames = walk(container).filter(n => n.tagName === 'iframe');
assert.equal(frames.length, 3);
assert.ok(frames[0].src.includes('/receipt-plot/' + runId + '/0/'));
assert.ok(frames[1].src.includes('/receipt-plot/' + runId + '/1/'));
assert.ok(frames[2].src.includes('/receipt-plot/' + runId + '/2/'));

// 2. With allowPlotly: false (SVG fallback), 3-column Composition effects and QC retention render SVG charts
WorkbenchStudio.renderSession(container, 'figures', view, {allowPlotly: false});
const svgs = walk(container).filter(n => n.tagName === 'svg');
assert.equal(svgs.length, 2);
const titles = textIn(container);
assert.ok(titles.includes('scCODA relative log coefficients'));
assert.ok(titles.includes('Cell retention (%)'));
""")


def test_t5_round3_receipt_plots_token_boundary_forbidden_checks():
    base = {
        "plot_kind": "bulk_volcano",
        "chart_type": "scatter",
        "title": "NANOG & IFNG FDR < 0.05",
        "subtitle": "Control vs Stim",
        "axis_labels": {"x": "log2fc", "y": "-log10(q)"},
        "transformations": ["DESeq2"],
        "columns": ["gene_symbol", "log2fc", "q_value", "lower", "upper"],
        "uncertainty_columns": ["lower", "upper"],
        "rows": [["NANOG", 1.5, 0.01, 0.9, 2.1], ["INF2", -1.1, 0.04, -1.6, -0.6]],
    }
    assert workbench_receipt_plots.sidecar_plotly_figure(base) is not None

    for tok in (
        "cell_id=C1",
        "barcode=AACCTT",
        "patient_id=123",
        "subject_id=S1",
        "raw_counts",
        "feature_id=F1",
        "ensembl_id=ENSG1",
    ):
        assert workbench_receipt_plots.sidecar_plotly_figure(
            {**base, "rows": [[tok, 1.0, 0.05, 0.5, 1.5]]}
        ) is None
        assert workbench_receipt_plots.sidecar_plotly_figure(
            {**base, "columns": [tok, "log2fc", "q_value", "lower", "upper"]}
        ) is None
        assert workbench_receipt_plots.sidecar_plotly_figure(
            {**base, "axis_labels": {"x": tok, "y": "value"}}
        ) is None
        assert workbench_receipt_plots.sidecar_plotly_figure(
            {**base, "axis_labels": {tok: "x", "y": "value"}}
        ) is None
        assert workbench_receipt_plots.sidecar_plotly_figure(
            {**base, "title": f"Summary ({tok})"}
        ) is None
        assert workbench_receipt_plots.sidecar_plotly_figure(
            {**base, "subtitle": f"Note {tok}"}
        ) is None
        assert workbench_receipt_plots.sidecar_plotly_figure(
            {**base, "transformations": [tok]}
        ) is None
        assert workbench_receipt_plots.sidecar_plotly_figure(
            {**base, "uncertainty_columns": [tok]}
        ) is None


def test_t5_round4_sidecar_case_insensitive_classification_and_extra_metadata():
    base = {
        "plot_kind": "bulk_volcano",
        "chart_type": "scatter",
        "title": "NANOG & IFNG: DE < 0.05 & > 1",
        "subtitle": "Control vs Stim (ctrl < 10%, A > B)",
        "reference_group": "Control",
        "axis_labels": {"x": "log2fc", "y": "-log10(q)"},
        "transformations": ["DESeq2"],
        "columns": ["gene_symbol", "log2fc", "q_value", "lower", "upper"],
        "uncertainty_columns": ["lower", "upper"],
        "rows": [["NANOG", 1.5, 0.01, 0.9, 2.1], ["INF2", -1.1, 0.04, -1.6, -0.6]],
        "data_classification": "synthetic",
        "clinical_release_allowed": False,
    }
    assert workbench_receipt_plots.sidecar_plotly_figure(base) is not None

    for bad_extra in (
        {"Data_Classification": "private"},
        {"Data_Classification": "controlled_access"},
        {" data_classification ": " CLINICAL "},
        {"DATA_CLASSIFICATION": 123},
        {"notes": "patient_id=123"},
        {"notes": "barcode=AACCTT"},
        {"extra": {"nested": "cell_id=C1"}},
        {"extra": {"data_classification": "controlled_access"}},
        {"extra": {"clinical_release_allowed": True}},
        {"Clinical_Release_Allowed": False},
        {"clinical_release_allowed": None},
    ):
        assert workbench_receipt_plots.sidecar_plotly_figure({**base, **bad_extra}) is None


def test_t5_round5_sidecar_rows_padding_bypass_rejected_across_chart_types():
    chart_specs = [
        ("scatter", ["gene_symbol", "log2fc", "q_value"], [1.5, 0.001]),
        ("bar", ["cell_type", "count"], [10]),
        ("interval", ["study_id", "effect", "ci_lower", "ci_upper"], [1.5, 0.5, 2.5]),
        ("heatmap", ["gene_symbol", "CondA", "CondB"], [1.5, -0.5]),
    ]
    for chart_type, columns, tail_vals in chart_specs:
        # Positive control: padded with non-list items + valid row renders
        pos_padded = {
            "plot_kind": "test_plot",
            "chart_type": chart_type,
            "title": "Padding Check",
            "epistemic_status": "exploratory",
            "evidence_level": "L1",
            "columns": columns,
            "rows": [{}] * 2000 + [["GENE1", *tail_vals]],
        }
        assert workbench_receipt_plots.sidecar_plotly_figure(pos_padded) is not None

        for bad_tok in ("barcode=ACGT", "patient_id=99", "clinical(x)"):
            padded = {
                "plot_kind": "test_plot",
                "chart_type": chart_type,
                "title": "Padding Check",
                "epistemic_status": "exploratory",
                "evidence_level": "L1",
                "columns": columns,
                "rows": [{}] * 2000 + [[bad_tok, *tail_vals]],
            }
            assert workbench_receipt_plots.sidecar_plotly_figure(padded) is None

    # Also catch forbidden tokens past index 2000 when preceding rows are valid lists
    list_padded = {
        "plot_kind": "bulk_volcano",
        "chart_type": "scatter",
        "title": "List Padding Check",
        "epistemic_status": "exploratory",
        "evidence_level": "L1",
        "columns": ["gene_symbol", "log2fc", "q_value"],
        "rows": [["GENE1", 1.0, 0.05]] * 2000 + [["barcode=ACGT", 1.5, 0.001]],
    }
    assert workbench_receipt_plots.sidecar_plotly_figure(list_padded) is None


def test_t5_round6_receipt_plots_reject_ssn_and_allow_benign_words():
    base = {
        "plot_kind": "bulk_volcano",
        "chart_type": "scatter",
        "title": "Expression & compression summary",
        "subtitle": "Missing counts check",
        "axis_labels": {"x": "log2fc", "y": "-log10(q)"},
        "transformations": ["DESeq2"],
        "columns": ["gene_symbol", "log2fc", "q_value"],
        "rows": [["NANOG", 1.5, 0.01], ["expression", -0.8, 0.04]],
        "clinical_release_allowed": False,
    }
    assert workbench_receipt_plots.sidecar_plotly_figure(base) is not None

    for bad_ssn in ("ssn", "ssn=123-45-6789", "ssn123"):
        assert workbench_receipt_plots.sidecar_plotly_figure(
            {**base, "rows": [[bad_ssn, 1.5, 0.01]]}
        ) is None
        assert workbench_receipt_plots.sidecar_plotly_figure(
            {**base, "columns": [bad_ssn, "log2fc", "q_value"]}
        ) is None
        assert workbench_receipt_plots.sidecar_plotly_figure(
            {**base, "title": f"Summary {bad_ssn}"}
        ) is None
        assert workbench_receipt_plots.sidecar_plotly_figure(
            {**base, "rows": [["GENE1", 1.0, 0.05]] * 2000 + [[bad_ssn, 1.5, 0.01]]}
        ) is None



