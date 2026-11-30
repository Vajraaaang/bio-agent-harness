"""Tier 2 E2E tests: Corner cases, palettes, large-scale subsampling, scCODA CIs, and epistemic custody.

Opaque-box assertions derived strictly from PROJECT.md, TEST_INFRA.md,
ORIGINAL_REQUEST.md, and AGENTS.md. Pre-M1..M4 gaps fail strictly without
xfail/skip.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
from copy import deepcopy
from pathlib import Path

import pytest

from devbench.analysis import (
    plot_palettes,
    scientific_plot_contract,
    scientific_plot_suite,
)
from devbench.analysis.bulk_plot_data import build_bulk_plot_workspace
from devbench.analysis.scientific_plot_verification import verified_capability_catalog
from devbench.engine.workflow_operations import OperationBlocked
from devbench.mcp.plot_sidecars import verify_plot_sidecar
from devbench.platform import workbench_receipt_plots
from tests.e2e_plots.fixture_data import (
    ASSETS_DIR,
    OKABE_ITO_HEX,
    REPO_ROOT,
    build_corner_case_inputs,
    build_scientific_workspace_fixture,
    build_sidecar_and_parquet_fixture,
)

# ---------------------------------------------------------------------------
# 1. NaN / ±Inf Rejection & Failed-Row Preservation (Never Coerced to 0)
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("bad_val", [float("nan"), float("inf"), float("-inf"), True, False, "1.0"])
def test_contract_rejects_nonfinite_and_boolean_values(bad_val):
    """scientific_plot_contract rejects NaN, ±Inf, booleans, and non-numeric strings."""
    with pytest.raises(ValueError):
        scientific_plot_contract.finite_number(bad_val)
    with pytest.raises(ValueError):
        scientific_plot_contract.row("G1", bad_val, 1.0)


def test_failed_and_nonfinite_rows_preserved_as_null_with_reason_never_zeroed():
    """Failed rows in bulk/contract/sidecars are preserved as None/null with reason, never coerced to 0."""
    cc = build_corner_case_inputs()
    rows = cc["nan_inf_rows"]

    # Contract row construction: finite rows keep coordinates; failed/nonfinite rows are mapped to None + reason
    contract_rows = []
    for item in rows:
        is_failed = item["status"] != "estimated"
        x_val = None if is_failed else item["mean"]
        y_val = None if is_failed else item["log2fc"]
        r = scientific_plot_contract.row(
            item["gene_id"],
            x_val,
            y_val,
            group=item["status"],
            reason=item.get("reason") if is_failed else None,
            details={"source_status": item["status"]},
        )
        contract_rows.append(r)

    axes = {
        "x": {"label": "Mean", "unit": "count", "transform": "identity"},
        "y": {"label": "Log2FC", "unit": "log2_fold_change", "transform": "identity"},
    }
    panel = scientific_plot_contract.panel("bulk_ma_comparison", "MA with failed rows", contract_rows, axes=axes)
    assert panel["coverage"]["source_rows"] == 5
    assert panel["coverage"]["missing_rows"] == 4
    assert panel["coverage"]["coordinate_rows"] == 1
    failed_panel_rows = [r for r in panel["rows"] if r["status"] == "excluded"]
    assert len(failed_panel_rows) == 4
    assert all(r["y"] is None and r["reason"] for r in failed_panel_rows)

    # Bulk plot workspace preserves failed rows as null without coercing to 0
    result_doc = {
        "kind": "effects",
        "biological_unit": "donor",
        "computed_contrast": {
            "operation": "comparison_minus_reference",
            "reference_condition": "ctrl",
            "comparison_condition": "treat",
            "effect_scale": "log2_relative_expression",
            "normalization": "RLE_library_size_offsets",
        },
        "gene_statistics": [
            {
                "gene_id": "G_FINITE_1",
                "hypothesis_id": "H1",
                "values": [1.45],
                "intervals": [],
                "p_value": 0.002,
                "q_value": 0.015,
                "estimate_status": "estimated",
                "missing_reason": None,
                "warnings": [],
            },
            {
                "gene_id": "G_FAILED_NULL",
                "hypothesis_id": "H2",
                "values": [],
                "intervals": [],
                "p_value": None,
                "q_value": None,
                "estimate_status": "failed",
                "missing_reason": "convergence_failed",
                "warnings": [],
            },
        ],
    }
    ws = build_bulk_plot_workspace(
        result_doc,
        source={"sha256": "b" * 64, "run_id": "tier2-failed-null", "kind": "synthetic"},
    )
    failed_gene = next(g for g in ws["genes"] if g["gene_id"] == "G_FAILED_NULL")
    assert failed_gene["effect"] is None
    assert failed_gene["p_value"] is None
    assert failed_gene["q_value"] is None
    assert failed_gene["missing_reason"] == "convergence_failed"

    # Non-finite input to build_bulk_plot_workspace must raise ValueError
    bad_result = deepcopy(result_doc)
    bad_result["gene_statistics"][0]["values"] = [float("nan")]
    with pytest.raises(ValueError):
        build_bulk_plot_workspace(
            bad_result,
            source={"sha256": "b" * 64, "run_id": "tier2-nan-reject", "kind": "synthetic"},
        )


def test_plot_sidecar_rejects_nan_and_clinical_while_preserving_null_failed_rows(tmp_path: Path):
    """verify_plot_sidecar rejects NaN and clinical tokens, and accepts None in failed aggregate rows."""
    fx = build_sidecar_and_parquet_fixture(tmp_path)
    verify_plot_sidecar(fx["sidecar_json_path"], "json")
    verify_plot_sidecar(fx["sidecar_parquet_path"], "parquet")

    with pytest.raises((OperationBlocked, ValueError)):
        verify_plot_sidecar(fx["invalid_nan_path"], "json")
    with pytest.raises(OperationBlocked):
        verify_plot_sidecar(fx["invalid_clinical_path"], "json")


# ---------------------------------------------------------------------------
# 2. q=0 Honest Clipping / Missingness Disclosure & No 40-Point Truncation
# ---------------------------------------------------------------------------


def test_workbench_ui_contrast_volcano_no_silent_min_value_floor_or_40_truncation():
    """workbench-ui.html must not silently floor q=0 with Number.MIN_VALUE or slice volcano points at 40."""
    html = (ASSETS_DIR / "workbench-ui.html").read_text(encoding="utf-8")
    assert "Number.MIN_VALUE" not in html, (
        "workbench-ui.html still uses Number.MIN_VALUE to silently floor q=0"
    )
    assert ".slice(0,40)" not in html and ".slice(0, 40)" not in html, (
        "workbench-ui.html still truncates contrast volcano points with .slice(0, 40)"
    )


def test_zero_q_de_preserves_all_120_genes_and_discloses_zero_probability_clipping():
    """120 significant genes including q=0 are retained untruncated in bulk_plot_data and disclosed in bulk_volcano."""
    cc = build_corner_case_inputs()
    zero_q_rows = cc["zero_q_de"]
    assert len(zero_q_rows) == 120

    result_doc = {
        "kind": "effects",
        "biological_unit": "donor",
        "computed_contrast": {
            "operation": "comparison_minus_reference",
            "reference_condition": "control",
            "comparison_condition": "treated",
            "effect_scale": "log2_relative_expression",
            "normalization": "RLE_library_size_offsets",
        },
        "gene_statistics": [
            {
                "gene_id": r["gene_id"],
                "hypothesis_id": f"H_{i:03d}",
                "values": [r["log2fc"]],
                "intervals": [],
                "p_value": r["p_value"],
                "q_value": r["q_value"],
                "estimate_status": "estimated",
                "missing_reason": None,
                "warnings": [],
            }
            for i, r in enumerate(zero_q_rows)
        ],
    }
    ws = build_bulk_plot_workspace(
        result_doc,
        source={"sha256": "c" * 64, "run_id": "tier2-120-genes", "kind": "synthetic"},
    )
    assert len(ws["genes"]) == 120
    assert ws["coverage"]["truncated"] is False
    assert sum(1 for g in ws["genes"] if g["q_value"] == 0.0) == 10

    # Also test bulk_volcano adapter with q=0
    adapter_data = {
        "population_unit": "gene",
        "binding": {
            "cohort_id": "tier2-zero-q",
            "contrast_id": "treated-control",
            "gene_id_namespace": "synthetic",
            "effect_unit": "log2_fold_change",
        },
        "estimators": {
            "raw": {"id": "mle", "uncertainty_type": "standard_error", "uncertainty_unit": "log2_fold_change"},
            "shrunken": {"id": "apeglm", "uncertainty_type": "posterior_sd", "uncertainty_unit": "log2_fold_change"},
        },
        "probability_mode": "q",
        "genes": [
            {
                "gene_id": r["gene_id"],
                "base_mean": 50.0,
                "raw_lfc": r["log2fc"],
                "shrunken_lfc": r["log2fc"] * 0.85,
                "raw_uncertainty": 0.25,
                "shrunken_uncertainty": 0.15,
                "p_value": r["p_value"],
                "q_value": r["q_value"],
                "boundary_warning": False,
                "filter_status": "retained",
            }
            for r in zero_q_rows
        ],
    }
    pkt = {
        "format": "devbench.scientific-plot-input/1",
        "title": "Zero-q volcano check",
        "plots": [{"id": "volcano-120", "capability": "bulk_volcano", "data": adapter_data}],
    }
    volcano_ws = scientific_plot_suite.prepare_scientific_plot_workspace(
        pkt,
        source={"sha256": "c" * 64, "run_id": "tier2-volcano-120", "kind": "synthetic"},
    )
    for panel in volcano_ws["panels"]:
        assert len(panel["rows"]) == 120
        assert panel["coverage"]["truncated"] is False
        zero_rows = [r for r in panel["rows"] if r["details"].get("q_value") == 0.0]
        assert len(zero_rows) == 10
        assert all(r["y"] is None and r["reason"] for r in zero_rows)


# ---------------------------------------------------------------------------
# 3. C1 Meta-Analysis (cohort_meta): k < 10 Funnel Suppression & REML+HKSJ
# ---------------------------------------------------------------------------


def test_c1_cohort_meta_k5_suppresses_funnel_and_k12_emits_contour_funnel_with_reml_hksj():
    """cohort_meta / meta_forest / meta_funnel suppress funnel for k < 10, emit contour funnel for k >= 10, and include REML+HKSJ/PI/I2/tau2/Q."""
    cc = build_corner_case_inputs()
    registered = {item["id"] for item in scientific_plot_suite.capability_catalog()}
    meta_caps = [c for c in ("cohort_meta", "meta_forest", "meta_funnel") if c in registered]
    assert meta_caps, "No C1 meta-analysis capability (cohort_meta/meta_forest/meta_funnel) registered in scientific_plot_suite"

    primary_cap = next((c for c in ("cohort_meta", "meta_forest") if c in registered), meta_caps[0])
    src = {"sha256": "d" * 64, "run_id": "tier2-meta", "kind": "synthetic"}

    ws_k5 = scientific_plot_suite.prepare_scientific_plot_workspace(
        {"format": "devbench.scientific-plot-input/1", "plots": [{"id": "meta-k5", "capability": primary_cap, "data": cc["meta_k5"]}]},
        source=src,
    )
    panel_text_k5 = json.dumps(ws_k5["panels"]).lower()
    assert "reml" in panel_text_k5 and "hksj" in panel_text_k5
    assert "i2" in panel_text_k5 or "i^2" in panel_text_k5 or "i²" in panel_text_k5
    assert "tau2" in panel_text_k5 or "tau^2" in panel_text_k5 or "τ²" in panel_text_k5
    funnel_k5 = [p for p in ws_k5["panels"] if "funnel" in p["id"].lower() or "funnel" in p["title"].lower()]
    if funnel_k5:
        assert all(p["availability"]["status"] == "unavailable" for p in funnel_k5), (
            "Funnel plot must be suppressed/unavailable when k < 10"
        )
    else:
        assert "funnel" in panel_text_k5 and ("10" in panel_text_k5 or "suppress" in panel_text_k5)

    ws_k12 = scientific_plot_suite.prepare_scientific_plot_workspace(
        {"format": "devbench.scientific-plot-input/1", "plots": [{"id": "meta-k12", "capability": primary_cap, "data": cc["meta_k12"]}]},
        source=src,
    )
    if "meta_funnel" in registered and primary_cap != "meta_funnel":
        # When meta_funnel is a dedicated subtype alongside meta_forest, test meta_funnel directly
        try:
            ws_funnel_k5 = scientific_plot_suite.prepare_scientific_plot_workspace(
                {"format": "devbench.scientific-plot-input/1", "plots": [{"id": "meta-funnel-k5", "capability": "meta_funnel", "data": cc["meta_k5"]}]},
                source=src,
            )
            assert ws_funnel_k5["panels"] and all(
                p["availability"]["status"] == "unavailable" for p in ws_funnel_k5["panels"]
            ), "meta_funnel must be unavailable/suppressed when k < 10"
        except ValueError as exc:
            assert "10" in str(exc) or "funnel" in str(exc).lower()

        ws_funnel_k12 = scientific_plot_suite.prepare_scientific_plot_workspace(
            {"format": "devbench.scientific-plot-input/1", "plots": [{"id": "meta-funnel-k12", "capability": "meta_funnel", "data": cc["meta_k12"]}]},
            source=src,
        )
        funnel_panels = ws_funnel_k12["panels"]
        assert funnel_panels and any(p["availability"]["status"] == "available" for p in funnel_panels), (
            "meta_funnel must emit an available contour-enhanced funnel plot when k >= 10"
        )
    else:
        funnel_k12 = [p for p in ws_k12["panels"] if "funnel" in p["id"].lower() or "funnel" in p["title"].lower()]
        assert funnel_k12 and any(p["availability"]["status"] == "available" for p in funnel_k12), (
            "Contour-enhanced funnel plot must be emitted when k >= 10"
        )


# ---------------------------------------------------------------------------
# 4. Epistemic Gating: Unsplit Post-Clustering DE & RNA Velocity
# ---------------------------------------------------------------------------


def test_unsplit_post_clustering_de_suppresses_confirmatory_pq_badges():
    """Unsplit post-clustering DE must be labeled exploratory and suppress confirmatory p/q significance badges."""
    cc = build_corner_case_inputs()
    payload = cc["unsplit_cluster_de"]
    assert payload["countsplit_applied"] is False
    assert payload["clusterde_applied"] is False

    registered = {item["id"] for item in scientific_plot_suite.capability_catalog()}
    assert "scrna_clusterde" in registered, (
        "scrna_clusterde must be registered in scientific_plot_suite to enforce unsplit post-clustering DE epistemic gating"
    )
    ws = scientific_plot_suite.prepare_scientific_plot_workspace(
        {"format": "devbench.scientific-plot-input/1", "plots": [{"id": "unsplit-de", "capability": "scrna_clusterde", "data": payload}]},
        source={"sha256": "e" * 64, "run_id": "tier2-unsplit", "kind": "synthetic"},
    )
    assert ws["panels"], "scrna_clusterde produced zero panels for unsplit post-clustering DE"
    for p in ws["panels"]:
        assert p.get("epistemic_status") == "exploratory", (
            f"Unsplit post-clustering DE panel must have epistemic_status=='exploratory', got {p.get('epistemic_status')!r}"
        )
        serialized = json.dumps(p).lower()
        assert "confirmatory" not in serialized, (
            "Unsplit post-clustering DE panel must not emit confirmatory badges or status"
        )


def test_rna_velocity_requires_spliced_unspliced_and_always_labeled_exploratory():
    """RNA velocity refuses missing spliced/unspliced layers and always labels valid output exploratory."""
    cc = build_corner_case_inputs()
    missing = cc["velocity_missing_layers"]
    valid = cc["velocity_valid_layers"]

    # Missing spliced/unspliced layers must be suppressed/rejected
    bad_packet = {
        "embedding_unit": "umap",
        "vector_unit": "umap/h",
        "time_unit": "h",
        "time_step": 1.0,
        "projection_method": "scvelo_stochastic",
        "count_unit": "counts",
        "cells": [
            {"id": c["id"], "x": c["x"], "y": c["y"], "velocity_x": c["vx"], "velocity_y": c["vy"]}
            for c in missing["cells"]
        ],
    }
    with pytest.raises(ValueError):
        scientific_plot_suite.prepare_scientific_plot_workspace(
            {"format": "devbench.scientific-plot-input/1", "plots": [{"id": "vel-missing", "capability": "rna_velocity", "data": bad_packet}]},
            source={"sha256": "e" * 64, "run_id": "tier2-vel-missing", "kind": "synthetic"},
        )

    # Valid spliced/unspliced input builds panel AND must explicitly disclose 'exploratory'
    good_packet = {
        "embedding_unit": "umap",
        "vector_unit": "umap/h",
        "time_unit": "h",
        "time_step": 1.0,
        "projection_method": "scvelo_stochastic",
        "count_unit": "counts",
        "cells": [
            {
                "id": c["id"],
                "x": c["x"],
                "y": c["y"],
                "spliced": c["spliced"],
                "unspliced": c["unspliced"],
                "velocity_x": c["vx"],
                "velocity_y": c["vy"],
                "group": c["group"],
            }
            for c in valid["cells"]
        ],
    }
    ws = scientific_plot_suite.prepare_scientific_plot_workspace(
        {"format": "devbench.scientific-plot-input/1", "plots": [{"id": "vel-valid", "capability": "rna_velocity", "data": good_packet}]},
        source={"sha256": "e" * 64, "run_id": "tier2-vel-valid", "kind": "synthetic"},
    )
    p = ws["panels"][0]
    text_blob = json.dumps(p).lower()
    assert p.get("epistemic_status") == "exploratory" or "exploratory" in text_blob, (
        "RNA velocity panel must be explicitly labeled 'exploratory'"
    )


# ---------------------------------------------------------------------------
# 5. Palettes (Okabe-Ito, Crameri, cividis), No tab20/jet, >8 Cat, zmid=0
# ---------------------------------------------------------------------------


def test_palettes_support_okabe_ito_crameri_and_cividis_in_python_and_js():
    """Okabe-Ito, Crameri (batlow, vik, roma), and cividis are supported in Python and JS."""
    assert {c.upper() for c in plot_palettes.OKABE_ITO} == {c.upper() for c in OKABE_ITO_HEX}
    for required_palette in ("viridis", "cividis", "batlow", "magma", "vik", "roma", "RdBu_r"):
        assert required_palette in plot_palettes.PALETTES, (
            f"plot_palettes.PALETTES missing {required_palette!r}"
        )

    # JS ScientificPalettes check via node
    node = shutil.which("node")
    assert node is not None, "node is required to verify JS palette asset"
    script = (
        "const P = require(process.argv[1]);"
        "for (const name of ['viridis', 'cividis', 'batlow', 'magma', 'vik', 'roma', 'RdBu_r']) {"
        "  const c = P.sample(name, 0.5);"
        "  if (!/^#[0-9a-f]{6}$/i.test(c)) throw new Error('Bad color for ' + name + ': ' + c);"
        "}"
        "console.log(JSON.stringify({okabe: P.okabeIto}));"
    )
    res = subprocess.run(
        [node, "-e", script, str(ASSETS_DIR / "scientific-palettes.js")],
        text=True,
        capture_output=True,
        timeout=15,
    )
    assert res.returncode == 0, f"JS scientific-palettes.js failed Crameri/cividis check: {res.stderr}"
    js_okabe = json.loads(res.stdout)["okabe"]
    assert {c.upper() for c in js_okabe} == {c.upper() for c in OKABE_ITO_HEX}


def test_no_tab20_jet_rainbow_in_production_emitters():
    """Production emitters (embedding.py, workbench_matrix_audit_plot.py, plot_adapters_bulk.py) never use tab20/jet/rainbow."""
    targets = [
        REPO_ROOT / "src" / "devbench" / "analysis" / "embedding.py",
        REPO_ROOT / "src" / "devbench" / "platform" / "workbench_matrix_audit_plot.py",
        REPO_ROOT / "src" / "devbench" / "analysis" / "plot_adapters_bulk.py",
    ]
    violations = []
    for path in targets:
        text = path.read_text(encoding="utf-8")
        for bad in ("tab20", "jet", "rainbow"):
            if re.search(rf"""['"]{bad}['"]""", text):
                violations.append((str(path.relative_to(REPO_ROOT)), bad))
    assert not violations, f"Forbidden colormap(s) in production emitters: {violations}"


def test_many_categories_gt8_collapse_with_other_neutral_grey():
    """When >8 categories exist, plot_palettes.collapse_categories keeps top-7 + '#9E9E9E' ('Other')."""
    cc = build_corner_case_inputs()
    cats = cc["many_categories_20"]["categories"]
    assert len(cats) == 20
    point_groups = [pt["group"] for pt in cc["many_categories_20"]["points"]]

    collapsed = plot_palettes.collapse_categories(point_groups)
    assert len(collapsed["kept_labels"]) == 7
    assert collapsed["collapsed_count"] == 13
    assert len(collapsed["collapsed_labels"]) == 13
    assert "Other" in collapsed["color_map"]
    assert collapsed["color_map"]["Other"].upper() == "#9E9E9E"
    assert len(collapsed["color_map"]) == 8
    okabe_upper = {c.upper() for c in OKABE_ITO_HEX}
    for label in collapsed["kept_labels"]:
        assert collapsed["color_map"][label].upper() in okabe_upper
    assert set(collapsed["mapped_values"]) == set(collapsed["kept_labels"]) | {"Other"}


def test_diverging_scales_enforce_zero_center_and_symmetric_domain():
    """Asymmetric diverging matrix [-1.2, +4.8] enforces symmetric [-4.8, +4.8] domain centered at 0."""
    cc = build_corner_case_inputs()
    mat = cc["asymmetric_diverging"]

    lo, hi = plot_palettes.continuous_domain("RdBu_r", -1.2, 4.8)
    assert lo == pytest.approx(-4.8)
    assert hi == pytest.approx(4.8)

    panel = scientific_plot_contract.matrix_panel(
        "expression_heatmap",
        "Asymmetric diverging matrix",
        mat["values"],
        mat["row_ids"],
        mat["column_ids"],
        unit=mat["unit"],
        diverging=True,
    )
    cs = panel["color_scale"]
    assert cs["center"] == 0
    assert cs["domain"] == pytest.approx([-4.8, 4.8])

    # Non-symmetric diverging domain must be rejected by validate_panel
    bad_panel = deepcopy(panel)
    bad_panel["color_scale"]["domain"] = [-1.2, 4.8]
    with pytest.raises(ValueError):
        scientific_plot_contract.validate_panel(bad_panel)


# ---------------------------------------------------------------------------
# 6. Large Scale (>50k Points): Deterministic Subsampling / Density Fallback
# ---------------------------------------------------------------------------


def test_large_scale_60k_points_uses_deterministic_subsampling_or_density_with_disclosure():
    """60,000-point embeddings apply deterministic stratified subsampling or 2D density fallback with n_shown/n_total/seed disclosure."""
    cc = build_corner_case_inputs()
    data = cc["large_scale_60k"]
    assert data["n_total"] == 60_000

    # Check saved_embedding adapter or workbench_plotly / scientific_plot_contract for large-scale handling
    from devbench.analysis import plot_adapters_expression

    # Build a 60k saved_embedding request using the exact saved_embedding input contract
    req_data = {
        "cells": [
            {
                "id": f"cell-{i:05d}",
                "x": data["x"][i],
                "y": data["y"][i],
                "group": data["cell_type"][i],
                "sample": data["donor"][i],
                "cell_type": data["cell_type"][i],
            }
            for i in range(data["n_total"])
        ],
        "method": "UMAP",
        "representation": "X_pca",
        "configuration": {"n_neighbors": 15, "min_dist": 0.3},
    }
    # Verify whether saved_embedding handles >50k deterministically with subsampling/density disclosure
    panels = plot_adapters_expression.build_panels("saved_embedding", req_data)
    blob = json.dumps(panels[0]).lower()
    assert "60000" in blob or "60,000" in blob
    assert any(
        token in blob for token in ("subsampl", "density", "hexbin", "histogram2d", "n_shown", "seed")
    ), "Large-scale (>50k) embedding must disclose subsampling/density fallback (n_shown/n_total, seed)"


# ---------------------------------------------------------------------------
# 7. scCODA Receipt Plots (workbench_receipt_plots.py)
# ---------------------------------------------------------------------------


def test_sccoda_receipt_plot_preserves_credible_intervals_and_all_24_cell_types():
    """scCODA receipt_figure renders interval-bearing tables with error bars and without [:16] truncation."""
    cc = build_corner_case_inputs()
    table = cc["sccoda_with_intervals"]
    assert len(table["rows"]) == 24

    fig = workbench_receipt_plots.receipt_figure(table)
    assert fig is not None, (
        "workbench_receipt_plots.receipt_figure returned None for interval-bearing scCODA table"
    )
    trace = fig["data"][0]
    assert len(trace.get("y", trace.get("x", []))) == 24, (
        f"scCODA receipt_figure truncated rows (expected 24, got {len(trace.get('y', []))})"
    )
    assert "error_x" in trace or "error_y" in trace, (
        "scCODA receipt_figure must include error_x/error_y credible interval whiskers"
    )
    # Reference cell type should be disclosed in layout/title/annotations/trace
    fig_text = json.dumps(fig)
    assert "Population_00" in fig_text, "scCODA receipt_figure must disclose Reference cell type"


# ---------------------------------------------------------------------------
# 8. Epistemic Custody Fields (AGENTS.md & PROJECT.md)
# ---------------------------------------------------------------------------


def test_epistemic_custody_fields_and_clinical_release_always_false():
    """Workspace/panel/catalog metadata preserves custody fields and clinical_release_allowed == False."""
    ws = build_scientific_workspace_fixture()
    cat = verified_capability_catalog(ws)
    assert cat["scientific_validity_established"] is False

    # Verify standardized epistemic metadata fields on upgraded panels (M1 contract)
    sample_panel = ws["panels"][0]
    required_epistemic_keys = {
        "epistemic_status",
        "evidence_level",
        "biological_unit_count",
        "observation_count",
        "clinical_release_allowed",
    }
    missing = required_epistemic_keys - set(sample_panel)
    assert not missing, (
        f"Panel missing M1 epistemic/custody metadata keys {sorted(missing)}"
    )
    assert sample_panel["epistemic_status"] in {"exploratory", "confirmatory", "descriptive"}
    assert sample_panel["evidence_level"] in {"L1", "L2", "L3"}
    assert sample_panel["clinical_release_allowed"] is False
