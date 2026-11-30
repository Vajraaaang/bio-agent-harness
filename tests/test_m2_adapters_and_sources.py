"""Unit tests for M2 domain adapters, source projectors, and public/epistemic gates."""
from __future__ import annotations

from copy import deepcopy
from pathlib import Path
import sys
from types import SimpleNamespace

import pytest

if str(Path(__file__).parent) not in sys.path:
    sys.path.insert(0, str(Path(__file__).parent))

from devbench.analysis.bulk_plot_data import (
    build_bulk_plot_workspace,
    numeric_plot_coverage,
    numeric_plot_data,
)
from devbench.analysis.bulk_plot_service import (
    _DESCRIPTIVE_PUBLIC_CAPABILITIES,
    _INFERENTIAL_PUBLIC_CAPABILITIES,
    _PUBLIC_CAPABILITIES,
    _prepared_scientific_workspace,
    _publish_packet,
)
from devbench.analysis.figure_catalog import scientific_plot_catalog
from devbench.analysis.plot_adapters_advanced import build_panels as build_advanced_panels
from devbench.analysis.plot_adapters_diagnostics import build_panels as build_diagnostics_panels
from devbench.analysis.plot_adapters_expression import build_panels as build_expression_panels
from devbench.analysis.plot_adapters_scrna_population import (
    build_panels as build_population_panels,
)
from devbench.analysis.plot_adapters_spatial import build_panels as build_spatial_panels
from devbench.analysis.plot_palettes import OKABE_ITO, OTHER_COLOR, OTHER_LABEL
from devbench.analysis.rna_comparison_outputs import _FIELDS, _PLOT_OUTPUT_KINDS
from devbench.analysis.scientific_plot_sources import (
    SIDECAR_FORMAT,
    TOOL_FORMAT,
    UnsupportedSavedPlotSource,
    prepare_plot_input_from_saved,
    prepare_plot_input_from_sidecar,
    saved_plot_capabilities,
)
from devbench.analysis.scientific_plot_suite import capability_catalog

from test_bulk_plot_data import result as bulk_result
from test_plot_adapters_advanced import packet as adv_packet
from test_plot_adapters_diagnostics import fixture_packets as diag_fixtures
from test_plot_adapters_scrna_population import fixture_packets as pop_fixtures
from test_plot_adapters_spatial import packet as spatial_packet
from test_scientific_plot_suite import fixtures as suite_fixtures


def _fixture_data(packets, capability):
    return deepcopy(next(p["data"] for p in packets if p["capability"] == capability))


def test_catalog_registers_all_87_capabilities_as_implemented():
    catalog = scientific_plot_catalog()
    by_id = {row["id"]: row for row in catalog}
    not_impl = [row["id"] for row in catalog if row["implementation_status"] != "implemented"]
    assert not_impl == []
    assert len(catalog) == 87
    suite_ids = {item["id"] for item in capability_catalog()}
    assert set(by_id) == suite_ids
    assert "scrna_clusterde" in by_id
    assert by_id["scrna_clusterde"]["canonical_ids"] == ["G14"]


def test_donor_forensics_concordance_and_contamination():
    data = _fixture_data(diag_fixtures(), "donor_forensics")
    panels = build_diagnostics_panels("donor_forensics", data)
    assert len(panels) == 2
    conc, contam = panels
    assert conc["id"] == "donor_forensics:concordance"
    assert conc["color_scale"]["palette"] == "viridis"
    assert contam["id"] == "donor_forensics:contamination"
    assert conc["epistemic_status"] == "descriptive"
    assert conc["biological_unit_count"] == 2
    assert contam["biological_unit_count"] == 2
    assert conc["clinical_release_allowed"] is False


def test_milo_and_sccoda_and_deconvolution_adapters():
    pops = pop_fixtures()

    swarm = build_population_panels("milo_beeswarm", _fixture_data(pops, "milo_beeswarm"))[0]
    assert swarm["biological_unit_count"] == 4
    assert swarm["epistemic_status"] == "confirmatory"

    graph = build_population_panels("milo_neighborhood_graph", _fixture_data(pops, "milo_neighborhood_graph"))[0]
    assert graph["axes"]["x"]["unit"] == "embedding_coordinate"
    assert graph["axes"]["y"]["unit"] == "embedding_coordinate"
    assert graph["color_scale"]["palette"] == "RdBu_r"
    assert graph["color_scale"]["domain"][0] == -graph["color_scale"]["domain"][1]

    sccoda_data = _fixture_data(pops, "sccoda_effects")
    sccoda = build_population_panels("sccoda_effects", sccoda_data)[0]
    assert sccoda["reference_group"] == "B_cell"
    assert any(m["type"] == "line" for m in sccoda["marks"])
    # JS compatibility: interval bounds stay in row details, never directly on marks
    assert all("ci_lower" not in m and "ci_upper" not in m for m in sccoda["marks"])

    deconv = build_population_panels("deconvolution_diagnostics", _fixture_data(pops, "deconvolution_diagnostics"))
    assert len(deconv) == 4


def test_b9_b12_c1_c2_adapters_and_meta_funnel_k10_gate():
    ccc_dot = build_advanced_panels("ccc_dotplot", adv_packet("ccc_dotplot"))[0]
    ccc_net = build_advanced_panels("ccc_network", adv_packet("ccc_network"))[0]
    assert ccc_dot["epistemic_status"] == "exploratory"
    assert ccc_net["epistemic_status"] == "exploratory"
    assert any("associat" in line.lower() for line in ccc_net["limitations"])

    # B12 prediction & KM
    roc_pr = build_advanced_panels("prediction_roc_pr", adv_packet("prediction_roc_pr"))
    assert len(roc_pr) == 2

    cal = build_advanced_panels("prediction_calibration", adv_packet("prediction_calibration"))[0]
    assert all("ci_lower" not in m and "ci_upper" not in m for m in cal["marks"])

    km = build_advanced_panels("survival_kaplan_meier", adv_packet("survival_kaplan_meier"))
    assert len(km) == 2
    assert km[1]["id"] == "survival_kaplan_meier:at_risk"
    assert any("20%" in note for note in km[0]["limitations"])

    # C1 meta-analysis: k < 10 must suppress funnel into unavailable panel
    funnel_k5_data = adv_packet("meta_funnel")
    funnel_k5_data["studies"] = funnel_k5_data["studies"][:5]
    funnel_k5 = build_advanced_panels("meta_funnel", funnel_k5_data)[0]
    assert funnel_k5["availability"]["status"] == "unavailable"
    assert funnel_k5["marks"] == []
    assert all(r["status"] == "excluded" for r in funnel_k5["rows"])
    assert "k" in funnel_k5["availability"]["reason"].lower()

    funnel_k12 = build_advanced_panels("meta_funnel", adv_packet("meta_funnel"))[0]
    assert funnel_k12["availability"]["status"] == "available"
    assert any(m["type"] == "polygon" for m in funnel_k12["marks"])

    forest = build_advanced_panels("meta_forest", adv_packet("meta_forest"))[0]
    assert any(m["type"] == "polygon" for m in forest["marks"])

    loso = build_advanced_panels("meta_loso", adv_packet("meta_loso"))[0]
    assert loso["availability"]["status"] == "available"

    # C2 benchmark_pareto
    pareto = build_advanced_panels("benchmark_pareto", adv_packet("benchmark_pareto"))[0]
    by_id = {r["id"]: r for r in pareto["rows"]}
    assert by_id["MethodA"]["group"] == "Pareto-optimal"
    assert by_id["MethodB"]["group"] == "Pareto-optimal"
    assert by_id["MethodC"]["group"] == "Dominated"


def test_scrna_clusterde_unsplit_vs_split_and_category_collapse():
    unsplit = build_expression_panels(
        "scrna_clusterde",
        {
            "method": "wilcoxon",
            "countsplit_applied": False,
            "clusterde_applied": False,
            "clusters": ["C0"],
            "markers": [
                {"gene_id": "MS4A1", "cluster": "C0", "log2fc": 2.3, "p_value": 1e-9, "q_value": 1e-7},
            ],
        },
    )[0]
    assert unsplit["epistemic_status"] == "exploratory"
    assert any("double-dipping" in line.lower() for line in unsplit["annotations"])
    assert "p_value" not in unsplit["rows"][0]["details"]
    assert "q_value" not in unsplit["rows"][0]["details"]
    assert unsplit["rows"][0]["details"]["pq_significance_suppressed"] is True

    split = build_expression_panels(
        "scrna_clusterde",
        {
            "method": "ClusterDE",
            "countsplit_applied": True,
            "clusterde_applied": True,
            "epistemic_status": "confirmatory",
            "n_donors": 4,
            "clusters": ["C0"],
            "markers": [
                {"gene_id": "MS4A1", "cluster": "C0", "log2fc": 1.8, "p_value": 1e-5, "q_value": 1e-4},
            ],
        },
    )[0]
    assert split["epistemic_status"] == "confirmatory"
    assert split["rows"][0]["details"]["q_value"] == 1e-4

    # >8 categories collapse cleanly into OTHER_LABEL / OTHER_COLOR
    cells = [
        {
            "id": f"c-{i}",
            "x": float(i % 10),
            "y": float(i // 10),
            "group": f"Type_{i % 11}",
        }
        for i in range(40)
    ]
    emb = build_expression_panels(
        "saved_embedding",
        {
            "method": "UMAP",
            "representation": "PCA30",
            "configuration": {"n_neighbors": 15, "min_dist": 0.3, "random_state": 42},
            "cells": cells,
        },
    )[0]
    groups_in_rows = {r["group"] for r in emb["rows"]}
    assert OTHER_LABEL in groups_in_rows
    assert len(groups_in_rows) == 8
    assert any(m["group"] == OTHER_LABEL for m in emb["marks"])
    assert OTHER_COLOR == "#9E9E9E"


def test_large_scale_50k_stratified_subsampling_expression_and_spatial():
    cells = [
        {"id": f"cell-{i}", "x": float(i % 200), "y": float(i // 200), "group": f"G{i % 4}"}
        for i in range(60_000)
    ]
    panel_a = build_expression_panels(
        "saved_embedding",
        {
            "method": "UMAP",
            "representation": "PCA30",
            "configuration": {"n_neighbors": 15, "min_dist": 0.3, "random_state": 42},
            "cells": cells,
        },
    )[0]
    panel_b = build_expression_panels(
        "saved_embedding",
        {
            "method": "UMAP",
            "representation": "PCA30",
            "configuration": {"n_neighbors": 15, "min_dist": 0.3, "random_state": 42},
            "cells": deepcopy(cells),
        },
    )[0]
    disc = panel_a["subsampling_disclosure"]
    assert disc["n_total"] == 60_000
    assert disc["n_shown"] == 25_000
    assert disc["seed"] == 9445
    assert len(panel_a["rows"]) == 60_000
    assert len(panel_a["marks"]) == 25_000
    assert [m["keys"] for m in panel_a["marks"]] == [m["keys"] for m in panel_b["marks"]]

    small = build_expression_panels(
        "saved_embedding",
        {
            "method": "UMAP",
            "representation": "PCA30",
            "configuration": {"n_neighbors": 15, "min_dist": 0.3, "random_state": 42},
            "cells": cells[:100],
        },
    )[0]
    assert "subsampling_disclosure" not in small
    assert len(small["marks"]) == 100


def test_b8_spatial_tissue_mask_and_sparkx_depth_diagnostic():
    data = spatial_packet("spatial_tissue_overlay")
    data["spots"][0]["tissue_mask"] = True
    data["spots"][1]["tissue_mask"] = False
    data["tissue_mask"] = True
    data["sparkx_depth_diagnostic"] = [
        {"gene_id": "G1", "unadjusted_q": 1e-6, "depth_conditioned_q": 0.42},
        {"gene_id": "G2", "unadjusted_q": 1e-8, "depth_conditioned_q": 1e-5},
    ]
    sp_panels = build_spatial_panels("spatial_tissue_overlay", data)
    assert len(sp_panels) == 2
    assert sp_panels[0]["axes"]["x"]["unit"] == sp_panels[0]["axes"]["y"]["unit"] == "um"
    assert sp_panels[0]["epistemic_status"] == "descriptive"
    assert any("tissue mask" in line.lower() for line in sp_panels[0]["annotations"])
    assert sp_panels[1]["id"] == "spatial_tissue_overlay:sparkx_depth"
    assert sp_panels[1]["epistemic_status"] == "descriptive"


def test_rna_velocity_exploratory_banner_and_splicing_refusal():
    bad = adv_packet("rna_velocity")
    del bad["cells"][0]["spliced"]
    with pytest.raises(ValueError, match="spliced"):
        build_advanced_panels("rna_velocity", bad)
    vel = build_advanced_panels("rna_velocity", adv_packet("rna_velocity"))[0]
    assert vel["epistemic_status"] == "exploratory"
    assert vel["evidence_level"] == "L1"
    assert any("EXPLORATORY ONLY" in note for note in vel["annotations"])


def test_sidecar_and_saved_plot_sources():
    sidecar = {
        "format": SIDECAR_FORMAT,
        "capability_id": "sccoda_effects",
        "columns": ["cell_type", "effect", "lower", "upper", "condition"],
        "rows": [
            ["B_cell", 0.0, 0.0, 0.0, "treated"],
            ["CD8_T", 0.85, 0.25, 1.45, "treated"],
        ],
        "axis_labels": {"x": "logFC", "y": "Cell type"},
        "transformations": ["compositional logit"],
        "sample_count": 8,
        "donor_count": 8,
        "epistemic_status": "confirmatory",
    }
    pkt = prepare_plot_input_from_sidecar(sidecar, reference_group="B_cell")
    assert pkt["plots"][0]["capability"] == "sccoda_effects"
    assert "sccoda_effects" in saved_plot_capabilities(sidecar)

    bad_sidecar = {**sidecar, "columns": ["cell_type", "raw_counts", "lower", "upper", "condition"]}
    with pytest.raises(ValueError, match="raw_cell_or_count"):
        prepare_plot_input_from_sidecar(bad_sidecar)

    saved_b9 = adv_packet("ccc_dotplot")
    pkt_b9 = prepare_plot_input_from_saved(saved_b9)
    assert pkt_b9["plots"][0]["capability"] == "ccc_dotplot"


def test_bulk_plot_data_zero_q_and_epistemic_coverage():
    ws = build_bulk_plot_workspace(
        bulk_result(),
        source={"sha256": "a" * 64, "run_id": "run-1", "kind": "synthetic", "exploratory": True},
    )
    vol = numeric_plot_data(ws, "volcano")
    cov = numeric_plot_coverage(ws, "volcano")
    by_gene = {r["entity_id"]: r for r in vol["rows"]}
    assert by_gene["g0"]["y"]["status"] == "missing"
    assert by_gene["g0"]["y"]["value"] is None  # q == 0 never silently floored!
    assert cov["n_zero_q"] == 1
    assert cov["n_failed"] == 1
    assert "q=0" in cov["clipping_disclosure"]
    assert cov["epistemic_status"] == "exploratory"
    assert cov["evidence_level"] == "L1"
    assert cov["clinical_release_allowed"] is False


def test_bulk_plot_service_expanded_public_gates_and_redaction():
    assert {"milo_beeswarm", "sccoda_effects", "prediction_roc_pr", "meta_forest", "benchmark_pareto"} <= _PUBLIC_CAPABILITIES
    assert {"milo_beeswarm", "sccoda_effects", "meta_forest"} <= _INFERENTIAL_PUBLIC_CAPABILITIES

    pareto_data = adv_packet("benchmark_pareto")
    pareto_data["methods"][0].update({"p_value": 0.01, "raw_counts": [1, 2]})
    pkt = {
        "format": "devbench.scientific-plot-input/1",
        "plots": [{"id": "p1", "capability": "benchmark_pareto", "data": pareto_data}],
    }
    desc_no_stats = SimpleNamespace(allow_checked=True, allow_descriptive=True, allow_statistics=False)
    pub = _publish_packet(pkt, desc_no_stats)
    row_data = pub["plots"][0]["data"]["methods"][0]
    assert "raw_counts" not in row_data
    assert "p_value" not in row_data

    inf_pkt = {
        "format": "devbench.scientific-plot-input/1",
        "plots": [{"id": "p2", "capability": "meta_forest", "data": adv_packet("meta_forest")}],
    }
    with pytest.raises(UnsupportedSavedPlotSource, match="no_registered_public_plot_for_source"):
        _publish_packet(inf_pkt, desc_no_stats)

    clin_pkt = deepcopy(pkt)
    clin_pkt["plots"][0]["data"]["methods"][0]["patient_id"] = "PT-001"
    with pytest.raises(PermissionError, match="publication_plot_capability_withheld"):
        _publish_packet(clin_pkt, desc_no_stats)


def test_rna_comparison_outputs_plot_kinds_and_closed_fields():
    assert "format" in _FIELDS and "sets" in _FIELDS and "curves" in _FIELDS and "graphs" in _FIELDS
    assert len(_FIELDS) == 11
    assert {"ccc_dotplot", "meta_forest", "benchmark_pareto", "sccoda_effects", "milo_beeswarm", "donor_forensics"} <= _PLOT_OUTPUT_KINDS["sets"]
    assert {"prediction_roc_pr", "prediction_calibration", "survival_kaplan_meier", "meta_funnel"} <= _PLOT_OUTPUT_KINDS["curves"]
    assert {"ccc_network", "milo_neighborhood_graph"} <= _PLOT_OUTPUT_KINDS["graphs"]
    assert len(OKABE_ITO) >= 8


def test_sidecar_m3_enriched_metadata_routing_and_custody():
    from devbench.mcp.kernel_figures import _meta_for_kernel

    enriched_sccoda = {
        **_meta_for_kernel("scrna_sccoda"),
        "axis_labels": {"x": "logFC", "y": "Cell type"},
        "transformations": ["compositional logit"],
        "sample_count": 8,
        "donor_count": 8,
        "columns": ["cell_type", "effect", "lower", "upper", "condition"],
        "rows": [["B_cell", 0.0, 0.0, 0.0, "treated"], ["CD8_T", 0.85, 0.25, 1.45, "treated"]],
        "tested_universe_size": 2,
        "reference_group": "B_cell",
        "uncertainty_columns": ["lower", "upper"],
    }
    pkt = prepare_plot_input_from_sidecar(enriched_sccoda)
    assert pkt["title"] == enriched_sccoda["title"]
    assert pkt["plots"][0]["capability"] == "sccoda_effects"
    assert pkt["plots"][0]["data"]["reference_cell_type"] == "B_cell"
    assert any("tested_universe_size=2" in line for line in pkt["limitations"])
    assert prepare_plot_input_from_saved(enriched_sccoda)["plots"][0]["capability"] == "sccoda_effects"
    assert "sccoda_effects" in saved_plot_capabilities(enriched_sccoda)

    # Without plot_kind, kernel capability_id="scrna_sccoda" still routes via _KERNEL_TO_CAPABILITY
    no_pk = {k: v for k, v in enriched_sccoda.items() if k != "plot_kind"}
    pkt_no_pk = prepare_plot_input_from_sidecar(no_pk)
    assert pkt_no_pk["plots"][0]["capability"] == "sccoda_effects"

    # Explicit plot_kind="ccc_network" takes precedence over kernel capability_id="scrna_multinichenet"
    enriched_ccc = {
        **_meta_for_kernel("scrna_multinichenet"),
        "axis_labels": {"x": "Sender", "y": "Receiver"},
        "transformations": ["permutation"],
        "sample_count": 6,
        "donor_count": 6,
        "columns": ["sender", "receiver", "ligand", "receptor", "magnitude_score", "specificity_p"],
        "rows": [["Fibro", "Macro", "FN1", "ITGA5", 1.2, 0.01]],
    }
    assert prepare_plot_input_from_sidecar(enriched_ccc)["plots"][0]["capability"] == "ccc_network"

    # Reject invalid custody / M3 metadata values
    with pytest.raises(ValueError, match="clinical_release"):
        prepare_plot_input_from_sidecar({**enriched_sccoda, "clinical_release_allowed": True})
    with pytest.raises(ValueError, match="tested_universe_size"):
        prepare_plot_input_from_sidecar({**enriched_sccoda, "tested_universe_size": -1})
    with pytest.raises(ValueError, match="uncertainty_columns"):
        prepare_plot_input_from_sidecar({**enriched_sccoda, "uncertainty_columns": ["lower", "lower"]})
    with pytest.raises(ValueError, match="uncertainty_columns"):
        prepare_plot_input_from_sidecar({**enriched_sccoda, "uncertainty_columns": ["nonexistent_col"]})


def test_sidecar_rejects_clinical_and_private_tokens_across_all_fields():
    base = {
        "axis_labels": {"x": "PC1", "y": "PC2"},
        "transformations": ["PCA"],
        "sample_count": 4,
        "donor_count": 2,
        "columns": ["label", "pc1"],
        "rows": [["sample_a", 1.0]],
    }
    bad_variants = [
        {**base, "rows": [["patient_id=12345", 1.0]]},
        {**base, "rows": [["private_data_local_studio_only", 1.0]]},
        {**base, "source_label": "clinical(mrn_secret)"},
        {**base, "source_label": "private_data_local_studio_only"},
        {**base, "transformations": ["patient_id_norm"]},
        {**base, "plot_kind": "clinical_mrn_plot"},
        {**base, "capability_id": "patient_id_cap"},
        {**base, "operation": "mrn_op"},
        {**base, "title": "Patient MRN Summary"},
        {**base, "subtitle": "clinical(secret)"},
        {**base, "reference_group": "patient_id_ref"},
        {**base, "color_encoding": "dob_bucket"},
        {**base, "layer_or_unit": "private_data_local_studio_only"},
    ]
    for variant in bad_variants:
        with pytest.raises(ValueError):
            prepare_plot_input_from_sidecar(variant)


def test_bulk_plot_service_clusterde_and_private_sentinel_gates():
    from devbench.mcp._sources import PRIVATE

    assert "scrna_clusterde" in _INFERENTIAL_PUBLIC_CAPABILITIES
    clusterde_pkt = {
        "format": "devbench.scientific-plot-input/1",
        "plots": [{
            "id": "p-clusterde",
            "capability": "scrna_clusterde",
            "data": {
                "method": "ClusterDE",
                "countsplit_applied": True,
                "clusterde_applied": True,
                "epistemic_status": "confirmatory",
                "n_donors": 5,
                "clusters": ["C0"],
                "markers": [{"gene_id": "G1", "cluster": "C0", "log2fc": 1.4, "p_value": 1e-6, "q_value": 1e-4}],
            },
        }],
    }
    desc_no_stats = SimpleNamespace(allow_checked=True, allow_descriptive=True, allow_statistics=False)
    desc_stats = SimpleNamespace(allow_checked=True, allow_descriptive=True, allow_statistics=True)
    with pytest.raises(UnsupportedSavedPlotSource, match="no_registered_public_plot_for_source"):
        _publish_packet(clusterde_pkt, desc_no_stats)
    pub_stats = _publish_packet(clusterde_pkt, desc_stats)
    assert pub_stats["plots"][0]["capability"] == "scrna_clusterde"

    priv_pkt = {
        "format": "devbench.scientific-plot-input/1",
        "plots": [{
            "id": "p-ccc",
            "capability": "ccc_dotplot",
            "data": {**adv_packet("ccc_dotplot"), "source_label": PRIVATE},
        }],
    }
    with pytest.raises(PermissionError, match="publication_plot_capability_withheld"):
        _publish_packet(priv_pkt, desc_no_stats)


def test_calibration_and_survival_and_sccoda_and_forensics_validation_fixes():
    # 1. prediction_calibration brier_score and ece validation
    for bad_fields in [
        {"brier_score": float("nan")},
        {"brier_score": float("inf")},
        {"brier_score": -0.1},
        {"brier_score": 1.2},
        {"ece": float("nan")},
        {"ece": 1.5},
        {"ece": "not_a_number"},
    ]:
        bad_cal = {**adv_packet("prediction_calibration"), **bad_fields}
        with pytest.raises(ValueError):
            build_advanced_panels("prediction_calibration", bad_cal)

    # 2. survival_kaplan_meier cox_ci validation
    for bad_ci in [
        [float("nan"), 2.0],
        [float("inf"), 2.0],
        [0.0, 2.0],
        [-0.5, 2.0],
        [2.0, 1.0],
        [0.5],
        ["bad", 1.5],
    ]:
        bad_km = {**adv_packet("survival_kaplan_meier"), "cox_ci": bad_ci}
        with pytest.raises(ValueError):
            build_advanced_panels("survival_kaplan_meier", bad_km)

    # 3. survival_kaplan_meier pts[0] missing n_at_risk records excluded row cleanly
    km_missing_first = adv_packet("survival_kaplan_meier")
    km_missing_first["strata"][0]["points"][0]["n_at_risk"] = None
    km_missing_first["strata"][0]["points"][0]["reason"] = "missing_baseline_count"
    km_panels = build_advanced_panels("survival_kaplan_meier", km_missing_first)
    assert km_panels[0]["rows"][0]["status"] == "excluded"
    assert km_panels[0]["rows"][0]["reason"] == "missing_baseline_count"
    assert km_panels[0]["observation_count"] > 0

    # 4. sccoda_effects rejects nonzero log_fold_change for reference_cell_type
    bad_sccoda = _fixture_data(pop_fixtures(), "sccoda_effects")
    ref_ct = bad_sccoda["reference_cell_type"]
    bad_sccoda["effects"] = [
        eff for eff in bad_sccoda["effects"] if eff["cell_type"] != ref_ct
    ]
    bad_sccoda["effects"].insert(0, {
        "id": "ref-bad",
        "cell_type": ref_ct,
        "log_fold_change": 0.75,
        "ci_lower": 0.25,
        "ci_upper": 1.25,
    })
    with pytest.raises(ValueError, match="reference_cell_type"):
        build_population_panels("sccoda_effects", bad_sccoda)

    # 5. donor_forensics missing concordance entry excludes cleanly without dead marks
    forensics = _fixture_data(diag_fixtures(), "donor_forensics")
    forensics["concordance_matrix"][0][0] = None
    conc_panel = build_diagnostics_panels("donor_forensics", forensics)[0]
    assert any(r["status"] == "excluded" for r in conc_panel["rows"])
    assert all("style" not in m or m["style"].get("fill") is None for m in conc_panel["marks"])


def test_public_capabilities_sweep_and_withheld_raw_cell_capabilities():
    assert "bulk_ma_comparison" in _INFERENTIAL_PUBLIC_CAPABILITIES
    assert "bulk_ma_comparison" not in _DESCRIPTIVE_PUBLIC_CAPABILITIES
    for raw_cap in ("expression_boxplots", "expression_ridges", "expression_violins", "multimodal_features"):
        assert raw_cap not in _PUBLIC_CAPABILITIES

    all_pkts = {x["capability"]: x for x in suite_fixtures()}
    desc_no_stats = SimpleNamespace(allow_checked=True, allow_descriptive=True, allow_statistics=False)
    desc_stats = SimpleNamespace(allow_checked=True, allow_descriptive=True, allow_statistics=True)
    src = {"sha256": "a" * 64, "run_id": "r1", "kind": "retained"}

    # The 5 previously crashing capabilities must be cleanly withheld under allow_statistics=False
    for cap in ("bulk_ma_comparison", "expression_boxplots", "expression_ridges", "expression_violins", "multimodal_features"):
        pkt = {"format": "devbench.scientific-plot-input/1", "plots": [deepcopy(all_pkts[cap])]}
        with pytest.raises(UnsupportedSavedPlotSource, match="no_registered_public_plot_for_source"):
            _prepared_scientific_workspace(pkt, deepcopy(src), public=True, descriptor=desc_no_stats)

    # Every capability in _PUBLIC_CAPABILITIES must work cleanly without crashing on stripped keys
    for cap in sorted(_PUBLIC_CAPABILITIES):
        plot = deepcopy(all_pkts[cap])
        if isinstance(plot.get("data"), dict) and plot["data"].get("source_label") == "Synthetic geometry fixture; not biological or clinical validation.":
            plot["data"]["source_label"] = "Synthetic geometry fixture; not biological validation."
        pkt = {"format": "devbench.scientific-plot-input/1", "plots": [plot]}
        if cap in _DESCRIPTIVE_PUBLIC_CAPABILITIES:
            ws = _prepared_scientific_workspace(pkt, deepcopy(src), public=True, descriptor=desc_no_stats)
            assert ws["panels"]
        else:
            with pytest.raises(UnsupportedSavedPlotSource, match="no_registered_public_plot_for_source"):
                _prepared_scientific_workspace(pkt, deepcopy(src), public=True, descriptor=desc_no_stats)
        ws_stats = _prepared_scientific_workspace(pkt, deepcopy(src), public=True, descriptor=desc_stats)
        assert ws_stats["panels"]


def test_public_redaction_blocks_plot_id_and_case_varied_data_classification():
    all_pkts = {x["capability"]: x for x in suite_fixtures()}
    desc_stats = SimpleNamespace(allow_checked=True, allow_descriptive=True, allow_statistics=True)
    src = {"sha256": "a" * 64, "run_id": "r1", "kind": "retained"}

    for bad_id in ("patient_id_123", "private_data_local_studio_only"):
        pkt = {
            "format": "devbench.scientific-plot-input/1",
            "plots": [{**deepcopy(all_pkts["ccc_dotplot"]), "id": bad_id}],
        }
        with pytest.raises(PermissionError, match="publication_plot_capability_withheld"):
            _prepared_scientific_workspace(pkt, deepcopy(src), public=True, descriptor=desc_stats)

    for dc_val in ("PRIVATE", "Clinical", " private "):
        bp = deepcopy(all_pkts["benchmark_pareto"])
        bp["data"]["methods"][0]["data_classification"] = dc_val
        with pytest.raises(PermissionError, match="publication_plot_capability_withheld"):
            _publish_packet({"format": "devbench.scientific-plot-input/1", "plots": [bp]}, desc_stats)


def test_sidecar_result_context_and_survival_cox_hr_validation():
    sidecar_result = {
        "axis_labels": {"x": "PC1", "y": "PC2"},
        "transformations": ["PCA"],
        "sample_count": 4,
        "donor_count": 2,
        "columns": ["label", "pc1"],
        "rows": [["obs1", 1.0]],
    }
    for bad_op in ("patient_id=99999", "private_data_local_studio_only", "clinical(mrn)"):
        with pytest.raises(ValueError, match="result_context"):
            prepare_plot_input_from_saved({
                "format": TOOL_FORMAT,
                "tool_name": bad_op,
                "parameters": {},
                "result": deepcopy(sidecar_result),
            })
        with pytest.raises(ValueError, match="result_context"):
            prepare_plot_input_from_sidecar(
                deepcopy(sidecar_result),
                result_context={"operation": bad_op},
            )
    with pytest.raises(ValueError, match="result_context"):
        prepare_plot_input_from_sidecar(
            deepcopy(sidecar_result),
            result_context={"nested": [{"note": "private_data_local_studio_only"}]},
        )

    for bad_hr in (0.0, -0.5, float("nan"), float("inf")):
        bad_km = {**adv_packet("survival_kaplan_meier"), "cox_hr": bad_hr}
        with pytest.raises(ValueError):
            build_advanced_panels("survival_kaplan_meier", bad_km)


def test_public_source_metadata_redaction_and_container_hardening():
    all_pkts = {x["capability"]: x for x in suite_fixtures()}
    desc_stats = SimpleNamespace(allow_checked=True, allow_descriptive=True, allow_statistics=True)

    # Finding 1: Public source fields must enforce _has_clinical_value
    for field, bad_val in [
        ("run_id", "patient_id_123"),
        ("project_id", "private_data_local_studio_only"),
        ("artifact_id", "mrn_456"),
        ("producer_tool", "dob_1990"),
        ("receipt_root", "diagnosis_aml"),
        ("publication_subject_id", "patient_id_sub1"),
    ]:
        bad_src = {"sha256": "a" * 64, "run_id": "r1", "kind": "retained", field: bad_val}
        pkt = {"format": "devbench.scientific-plot-input/1", "plots": [deepcopy(all_pkts["ccc_dotplot"])]}
        with pytest.raises(PermissionError, match="publication_plot_label_withheld"):
            _prepared_scientific_workspace(pkt, bad_src, public=True, descriptor=desc_stats)

    # Finding 3 (_publish_packet & _sanitize_public_tree container/type hardening)
    bad_id_pkt = deepcopy(all_pkts["ccc_dotplot"])
    bad_id_pkt["id"] = ["patient_id_123"]
    with pytest.raises(PermissionError, match="publication_plot_capability_withheld"):
        _publish_packet({"format": "devbench.scientific-plot-input/1", "plots": [bad_id_pkt]}, desc_stats)

    bad_cap_pkt = deepcopy(all_pkts["ccc_dotplot"])
    bad_cap_pkt["capability"] = ["ccc_dotplot"]
    with pytest.raises(PermissionError, match="publication_plot_capability_withheld"):
        _publish_packet({"format": "devbench.scientific-plot-input/1", "plots": [bad_cap_pkt]}, desc_stats)

    for container_val in (
        ({"data_classification": "PRIVATE"}, "patient_id_tuple_leak"),
        {"patient_id_set_leak"},
        frozenset(["private_data_local_studio_only"]),
    ):
        bp = deepcopy(all_pkts["benchmark_pareto"])
        bp["data"]["extra_container"] = container_val
        with pytest.raises(PermissionError, match="publication_plot_capability_withheld"):
            _publish_packet({"format": "devbench.scientific-plot-input/1", "plots": [bp]}, desc_stats)


def test_tool_format_extended_domain_and_sidecar_ctx_container_redaction():
    all_pkts = {x["capability"]: x for x in suite_fixtures()}
    ccc_data = deepcopy(all_pkts["ccc_dotplot"]["data"])

    # Finding 2: TOOL_FORMAT -> _extended_saved_domain clinical/private token enforcement
    for bad_tool in ("patient_id=99999", "private_data_local_studio_only", "Clinical"):
        with pytest.raises(ValueError, match="saved_plot_sidecar_result_context_invalid"):
            prepare_plot_input_from_saved({
                "format": TOOL_FORMAT,
                "tool_name": bad_tool,
                "parameters": {"capability": "ccc_dotplot", "data": deepcopy(ccc_data)},
                "result": {},
            })

    bad_result = deepcopy(ccc_data)
    bad_result["interactions"][0]["sender"] = "patient_id=99999"
    with pytest.raises(ValueError, match="saved_plot_clinical_or_private_token_disallowed"):
        prepare_plot_input_from_saved({
            "format": TOOL_FORMAT,
            "tool_name": "scrna_ccc",
            "parameters": {},
            "result": bad_result,
        })

    bad_param_data = deepcopy(ccc_data)
    bad_param_data["source_label"] = "private_data_local_studio_only"
    with pytest.raises(ValueError, match="saved_plot_clinical_or_private_token_disallowed"):
        prepare_plot_input_from_saved({
            "format": TOOL_FORMAT,
            "tool_name": "scrna_ccc",
            "parameters": {"capability": "ccc_dotplot", "data": bad_param_data},
            "result": {},
        })

    # Finding 3 (_scan_ctx container hardening: set, frozenset, non-str dict keys)
    sidecar_min = {
        "axis_labels": {"x": "PC1", "y": "PC2"},
        "transformations": ["PCA"],
        "sample_count": 4,
        "donor_count": 2,
        "columns": ["label", "pc1"],
        "rows": [["obs1", 1.0]],
    }
    for bad_ctx in (
        {"tags": {"patient_id_123"}},
        {"tags": frozenset(["private_data_local_studio_only"])},
        {("patient_id",): "ok"},
    ):
        with pytest.raises(ValueError, match="saved_plot_sidecar_result_context_invalid"):
            prepare_plot_input_from_sidecar(deepcopy(sidecar_min), result_context=bad_ctx)


def test_t5_public_packet_redaction_legacy_and_extended_stat_keys():
    desc_no_stats = SimpleNamespace(allow_checked=True, allow_descriptive=True, allow_statistics=False)

    # 1. _LEGACY_PUBLIC_CAPABILITIES must assign sanitized copy (no raw_counts/gene_statistics/p_value leak)
    legacy_pkt = {
        "format": "devbench.scientific-plot-input/1",
        "plots": [
            {
                "id": "p-legacy-scatter",
                "capability": "scatter_marginals",
                "data": {
                    "x_measurement": {"id": "mx", "name": "Mean", "unit": "count", "declared_transform": "identity"},
                    "y_measurement": {"id": "my", "name": "Effect", "unit": "log2fc", "declared_transform": "identity"},
                    "rows": [
                        {
                            "id": "G1",
                            "key": "gene:G1",
                            "entity_kind": "gene",
                            "x": 2.0,
                            "y": 1.5,
                            "group": "estimated",
                            "status": "recorded",
                            "raw_counts": [10, 20],
                            "gene_statistics": {"p_value": 0.001},
                            "p_value": 0.001,
                            "p": 0.001,
                            "q": 0.002,
                            "padj": 0.002,
                            "ci_low": 0.8,
                            "ci_high": 2.2,
                            "se": 0.35,
                        }
                    ],
                    "x_bin_edges": [1.5, 2.5],
                    "y_bin_edges": [1.0, 2.0],
                    "histogram_scale": "count",
                },
            }
        ],
    }
    pub_legacy = _publish_packet(legacy_pkt, desc_no_stats)
    row_out = pub_legacy["plots"][0]["data"]["rows"][0]
    for leaked in ("raw_counts", "gene_statistics", "p_value", "p", "q", "padj", "ci_low", "ci_high", "se"):
        assert leaked not in row_out

    # 2. _DESCRIPTIVE_PUBLIC_CAPABILITIES must strip p, q, padj, ci_low, ci_high, se when allow_statistics=False
    pareto_data = adv_packet("benchmark_pareto")
    pareto_data["methods"][0].update(
        {"p": 0.01, "q": 0.02, "padj": 0.02, "ci_low": 0.1, "ci_high": 0.9, "se": 0.2}
    )
    desc_pkt = {
        "format": "devbench.scientific-plot-input/1",
        "plots": [{"id": "p-pareto", "capability": "benchmark_pareto", "data": pareto_data}],
    }
    pub_desc = _publish_packet(desc_pkt, desc_no_stats)
    method_out = pub_desc["plots"][0]["data"]["methods"][0]
    for leaked in ("p", "q", "padj", "ci_low", "ci_high", "se"):
        assert leaked not in method_out


def test_t5_sidecar_duplicate_empty_ids_and_nonfinite_strings():
    from devbench.analysis.scientific_plot_sources import _sidecar_scatter_projection
    from devbench.analysis.scientific_plot_suite import prepare_scientific_plot_workspace

    # Duplicate and empty/whitespace IDs must disambiguate deterministically without crashing
    sidecar_ids = {
        "axis_labels": {"x": "log2FC", "y": "-log10(q)"},
        "transformations": ["DESeq2"],
        "sample_count": 4,
        "donor_count": 4,
        "columns": ["gene_symbol", "log2fc", "q_value"],
        "rows": [
            ["TP53", 1.2, 0.01],
            ["TP53", -0.8, 0.05],
            ["TP53#2", 0.4, 0.2],
            ["", 0.3, 0.4],
            ["   ", -0.2, 0.5],
        ],
    }
    pkt = prepare_plot_input_from_sidecar(sidecar_ids)
    ids = [r["id"] for r in pkt["plots"][0]["data"]["rows"]]
    assert len(ids) == len(set(ids)) == 5
    assert all(isinstance(i, str) and i.strip() for i in ids)
    ws = prepare_scientific_plot_workspace(pkt, source={"sha256": "a" * 64, "run_id": "r1", "kind": "synthetic"})
    assert ws["panels"]

    # Non-volcano scatter fallback with duplicate/empty IDs also succeeds cleanly
    sidecar_xy = {
        "axis_labels": {"x": "PC1", "y": "PC2"},
        "transformations": ["PCA"],
        "sample_count": 4,
        "donor_count": 4,
        "columns": ["sample_id", "x", "y"],
        "rows": [["S1", 0.1, 0.2], ["S1", 0.3, 0.4], ["", 0.5, 0.6]],
    }
    pkt_xy = prepare_plot_input_from_sidecar(sidecar_xy)
    xy_ids = [r["id"] for r in pkt_xy["plots"][0]["data"]["rows"]]
    assert len(xy_ids) == len(set(xy_ids)) == 3

    # Stringified non-finite values rejected by prepare_plot_input_from_sidecar
    for bad_token in ("NaN", "+nan", "-nan", "Inf", "-Inf", "Infinity", "+Infinity", "-Infinity"):
        bad_sc = {
            **sidecar_ids,
            "rows": [["TP53", bad_token, 0.01]],
        }
        with pytest.raises(ValueError, match="nonfinite"):
            prepare_plot_input_from_sidecar(bad_sc)

    # Direct _sidecar_scatter_projection never treats string 'NaN' as 0 or a string coordinate
    direct = _sidecar_scatter_projection(
        ["gene_symbol", "log2fc", "q_value"],
        [["TP53", "NaN", "-Inf"], ["NANOG", 1.1, 0.02]],
        {"x": "log2FC", "y": "-log10(q)"},
        {"gene_symbol": 0, "log2fc": 1, "q_value": 2},
    )
    row0, row1 = direct["data"]["rows"]
    assert row0["x"] is None and row0["y"] is None and row0["status"] == "missing"
    assert row1["id"] == "NANOG" and row1["status"] == "recorded"


def test_t5_round3_bulk_plot_service_casefold_synonyms_controlled_access_and_plot_level():
    desc_no_stats = SimpleNamespace(allow_checked=True, allow_descriptive=True, allow_statistics=False)
    desc_stats = SimpleNamespace(allow_checked=True, allow_descriptive=True, allow_statistics=True)

    # 1. Case-insensitive & extended stat/private keys stripped when allow_statistics=False
    pkt = {
        "format": "devbench.scientific-plot-input/1",
        "plots": [
            {
                "id": "p1",
                "capability": "bulk_pca",
                "data": {
                    "samples": [
                        {
                            "sample_id": "S1",
                            "pc1": 0.1,
                            "pc2": -0.2,
                            "pval": 0.01,
                            "pvalue": 0.01,
                            "fdr": 0.02,
                            "adj_p_val": 0.03,
                            "stderr": 0.05,
                            "P_VALUE": 0.01,
                            "Q_VALUE": 0.02,
                            "RAW_COUNTS": [1, 2],
                            "subject_id": "SUBJ1",
                            "feature_id": "FEAT1",
                            "ensembl_id": "ENSG1",
                        }
                    ],
                    "clinical_release_allowed": False,
                },
            }
        ],
    }
    pub = _publish_packet(pkt, desc_no_stats)
    sample_out = pub["plots"][0]["data"]["samples"][0]
    for leaked in (
        "pval", "pvalue", "fdr", "adj_p_val", "stderr", "P_VALUE", "Q_VALUE",
        "RAW_COUNTS", "subject_id", "feature_id", "ensembl_id",
    ):
        assert leaked not in sample_out
    assert pub["plots"][0]["data"]["clinical_release_allowed"] is False

    # 2. controlled_access rejected in data_classification (case-insensitive)
    for bad_dc in ("controlled_access", "Controlled_Access", " private "):
        dc_pkt = {
            "format": "devbench.scientific-plot-input/1",
            "plots": [{"id": "p1", "capability": "bulk_pca", "data": {"data_classification": bad_dc}}],
        }
        with pytest.raises(PermissionError, match="publication_plot_capability_withheld"):
            _publish_packet(dc_pkt, desc_stats)

    # 3. Plot-level raw/identifying/stat keys must not leak via {**plot, "data": data}
    plot_with_patient = {
        "format": "devbench.scientific-plot-input/1",
        "plots": [
            {
                "id": "p1",
                "capability": "bulk_pca",
                "data": {"x": [1.0]},
                "patient_id": "P1",
            }
        ],
    }
    with pytest.raises(PermissionError, match="publication_plot_capability_withheld"):
        _publish_packet(plot_with_patient, desc_stats)

    plot_with_raw_and_p = {
        "format": "devbench.scientific-plot-input/1",
        "plots": [
            {
                "id": "p1",
                "capability": "bulk_pca",
                "data": {"x": [1.0]},
                "raw_counts": [1, 2],
                "p": 0.01,
                "pval": 0.01,
            }
        ],
    }
    pub_plot_sanitized = _publish_packet(plot_with_raw_and_p, desc_no_stats)
    assert "raw_counts" not in pub_plot_sanitized["plots"][0]
    assert "p" not in pub_plot_sanitized["plots"][0]
    assert "pval" not in pub_plot_sanitized["plots"][0]

    # 4. feature_expression retains required top-level feature_id while stripping nested feature_id
    all_pkts = {x["capability"]: x for x in suite_fixtures()}
    fe_plot = deepcopy(all_pkts["feature_expression"])
    fe_plot["data"]["cells"][0]["feature_id"] = "nested_secret_id"
    pub_fe = _publish_packet(
        {"format": "devbench.scientific-plot-input/1", "plots": [fe_plot]},
        desc_no_stats,
    )
    assert pub_fe["plots"][0]["data"]["feature_id"] == fe_plot["data"]["feature_id"]
    assert "feature_id" not in pub_fe["plots"][0]["data"]["cells"][0]


def test_t5_round4_bulk_plot_service_stat_synonyms_and_row_token_redaction():
    desc_no_stats = SimpleNamespace(allow_checked=True, allow_descriptive=True, allow_statistics=False)
    desc_stats = SimpleNamespace(allow_checked=True, allow_descriptive=True, allow_statistics=True)

    # 1. Strip canonical & hyphenated stat synonyms when allow_statistics=False
    stat_pkt = {
        "format": "devbench.scientific-plot-input/1",
        "plots": [
            {
                "id": "p1",
                "capability": "bulk_pca",
                "data": {
                    "samples": [
                        {
                            "sample_id": "sample_1",
                            "gene": "NANOG",
                            "marker": "IFNG",
                            "ctrl": "INF2",
                            "pc1": 1.0,
                            "standard_error": 0.1,
                            "adjusted_p_value": 0.02,
                            "spatial_fdr": 0.03,
                            "p-value": 0.01,
                            "q-value": 0.02,
                            "bh_q": 0.03,
                        }
                    ]
                },
            }
        ],
    }
    pub_stat = _publish_packet(stat_pkt, desc_no_stats)
    row = pub_stat["plots"][0]["data"]["samples"][0]
    assert row["sample_id"] == "sample_1"
    assert row["gene"] == "NANOG"
    assert row["marker"] == "IFNG"
    assert row["ctrl"] == "INF2"
    for leaked in ("standard_error", "adjusted_p_value", "spatial_fdr", "p-value", "q-value", "bh_q"):
        assert leaked not in row

    # 2. Reject _FORBIDDEN_ROW_TOKEN_RE in string values and compound keys
    for bad_val in (
        "barcode=ACGT",
        "cell_id=C1",
        "raw_counts",
        "subject_id=S1",
        "ensembl_id=ENSG1",
        "patient_id=123",
    ):
        bad_val_pkt = {
            "format": "devbench.scientific-plot-input/1",
            "plots": [
                {
                    "id": "p1",
                    "capability": "bulk_pca",
                    "data": {"samples": [{"sample_id": bad_val, "pc1": 1.0}]},
                }
            ],
        }
        with pytest.raises(PermissionError, match="publication_plot_capability_withheld"):
            _publish_packet(bad_val_pkt, desc_stats)

        bad_key_pkt = {
            "format": "devbench.scientific-plot-input/1",
            "plots": [
                {
                    "id": "p1",
                    "capability": "bulk_pca",
                    "data": {"samples": [{"sample_id": "sample_1", f"meta_{bad_val}": 1.0}]},
                }
            ],
        }
        with pytest.raises(PermissionError, match="publication_plot_capability_withheld"):
            _publish_packet(bad_key_pkt, desc_stats)

    # 3. multimodal_heatmap top-level paired_by="cell_id" stays valid while nested/other cell_id values are rejected
    all_pkts = {x["capability"]: x for x in suite_fixtures()}
    mm_plot = deepcopy(all_pkts["multimodal_heatmap"])
    pub_mm = _publish_packet({"format": "devbench.scientific-plot-input/1", "plots": [mm_plot]}, desc_no_stats)
    assert pub_mm["plots"][0]["data"]["paired_by"] == "cell_id"


def test_t5_round5_prepare_plot_input_from_saved_clinical_release_allowed():
    base_doc = {
        "format": TOOL_FORMAT,
        "tool_name": "scrna_ccc_liana",
        "parameters": {"clinical_release_allowed": False, "mode": "pseudobulk"},
        "result": {
            "clinical_release_allowed": False,
            "source_format": "devbench.scrna-population-pseudobulk/2",
            "interactions": adv_packet("ccc_dotplot")["interactions"],
        },
    }
    pkt = prepare_plot_input_from_saved(base_doc)
    assert pkt["plots"][0]["capability"] == "ccc_dotplot"

    for bad_result_extra in (
        {"clinical_release_allowed": True},
        {"clinical_release_allowed": None},
        {"Clinical_Release_Allowed": False},
        {"patient_id": "PT-01"},
        {"note": "mrn=12345"},
        {"note": "dob_year=1980"},
        {"note": "ssn=000"},
        {"note": "clinical(x)"},
        {"sentinel": "private_data_local_studio_only"},
    ):
        bad_doc = deepcopy(base_doc)
        bad_doc["result"].update(bad_result_extra)
        with pytest.raises(ValueError, match="saved_plot_clinical_or_private_token_disallowed"):
            prepare_plot_input_from_saved(bad_doc)

    bad_param_doc = deepcopy(base_doc)
    bad_param_doc["parameters"] = {"clinical_release_allowed": True}
    with pytest.raises(ValueError, match="saved_plot_clinical_or_private_token_disallowed"):
        prepare_plot_input_from_saved(bad_param_doc)


def test_t5_round5_publication_source_case_insensitive_and_clinical_guards():
    from devbench.analysis.bulk_plot_service import _publication_source

    ok = _publication_source({
        "sha256": "a" * 64,
        "Data_Classification": "synthetic",
        "clinical_release_allowed": False,
        "clinical_metadata": False,
    })
    assert ok["sha256"] == "a" * 64
    assert ok["publication_scope"] == "registered_descriptive_presentation"

    for bad_source in (
        {"sha256": "a" * 64, "Data_Classification": "private"},
        {"sha256": "a" * 64, " DATA_CLASSIFICATION ": "Controlled_Access"},
        {"sha256": "a" * 64, "data_classification": 123},
        {"sha256": "a" * 64, "data_classification": None},
        {"sha256": "a" * 64, "clinical_metadata": True},
        {"sha256": "a" * 64, "clinical_metadata": 1},
        {"sha256": "a" * 64, "clinical_metadata": "true"},
        {"sha256": "a" * 64, "clinical_release_allowed": True},
        {"sha256": "a" * 64, "clinical_release_allowed": None},
        {"sha256": "a" * 64, "Clinical_Release_Allowed": False},
    ):
        with pytest.raises(PermissionError, match="publication_plot_capability_withheld"):
            _publication_source(bad_source)


def test_t5_round6_bulk_plot_service_pseudobulk_public_and_clinical_boundaries(tmp_path):
    import json
    from devbench.analysis.bulk_plot_service import _publication_source
    from devbench.mcp.kernel_figures import emit_kernel_figure_artifacts

    # 1. _publication_source accepts pseudobulk labels & clinical_metadata in {False, None}
    for meta_val in (False, None):
        pub_src = _publication_source({
            "sha256": "a" * 64,
            "run_id": "run-pb",
            "kind": "retained",
            "producer_tool": "scrna_population_pseudobulk",
            "result_format": "devbench.scrna-population-pseudobulk/1",
            "clinical_metadata": meta_val,
            "clinical_release_allowed": False,
        })
        assert pub_src["producer_tool"] == "scrna_population_pseudobulk"
        assert pub_src["result_format"] == "devbench.scrna-population-pseudobulk/1"

    # Reject non-False/non-None clinical_metadata (including 1, 0, strings) and true clinical labels
    for bad_meta in (True, 1, 0, "yes", "false"):
        with pytest.raises(PermissionError, match="publication_plot_capability_withheld"):
            _publication_source({"sha256": "a" * 64, "clinical_metadata": bad_meta})
    for bad_label in ("dob", "dob_year", "dob123", "mrn_num", "ssn", "patient_id", "diagnosis", "clinical(x)"):
        with pytest.raises(PermissionError, match="publication_plot_label_withheld"):
            _publication_source({"sha256": "a" * 64, "producer_tool": bad_label})

    # 2. emit_kernel_figure_artifacts("scrna_pseudobulk_dreamlet", ...) -> prepare_plot_input_from_saved -> _publish_packet
    out_dir = tmp_path / "dreamlet"
    out_dir.mkdir()
    res_path = out_dir / "result.json"
    res_path.write_text(
        json.dumps(
            {
                "sample_count": 6,
                "donor_count": 4,
                "rows": [
                    {"gene_symbol": "NANOG", "log2fc": 1.4, "q_value": 0.01, "estimate_status": "estimated"},
                    {"gene_symbol": "IFNG", "log2fc": -0.9, "q_value": 0.04, "estimate_status": "estimated"},
                ],
            }
        ),
        encoding="utf-8",
    )
    updated_files, _ = emit_kernel_figure_artifacts(
        "scrna_pseudobulk_dreamlet",
        out_dir,
        {"result": {"path": res_path, "kind": "table", "format": "json"}},
        run_id="r-dreamlet",
    )
    sidecar_doc = json.loads(Path(updated_files["plot_sidecar"]["path"]).read_text(encoding="utf-8"))
    pkt = prepare_plot_input_from_saved(sidecar_doc)
    pub_pkt = _publish_packet(pkt, None)
    assert pub_pkt["plots"][0]["capability"] == "scatter_marginals"

    # 3. _prepared_scientific_workspace(..., producer_tool="scrna_population_pseudobulk", public=True)
    from test_plot_adapters_scrna_population import saved_population

    pop_doc = saved_population()
    pb_doc = {
        **pop_doc,
        "format": "devbench.scrna-population-pseudobulk/1",
        "groups": [
            {"population": "Progenitor", "stage": "E1", "biological_unit": "embryo-a", "counts": [10, 20]},
            {"population": "Neuron", "stage": "E1", "biological_unit": "embryo-a", "counts": [12, 18]},
        ],
    }
    ws = _prepared_scientific_workspace(
        pb_doc,
        {
            "sha256": "a" * 64,
            "run_id": "r1",
            "kind": "retained",
            "producer_tool": "scrna_population_pseudobulk",
            "clinical_release_allowed": False,
        },
        public=True,
        descriptor=None,
    )
    assert ws["panels"]
    assert ws["source"]["producer_tool"] == "scrna_population_pseudobulk"


def test_t5_round6_scientific_plot_sources_input_format_and_sidecar_row_tokens():
    from devbench.analysis.scientific_plot_sources import INPUT_FORMAT

    valid_scatter = {
        "x_measurement": {"id": "x", "name": "X", "unit": "unit", "declared_transform": "identity"},
        "y_measurement": {"id": "y", "name": "Y", "unit": "unit", "declared_transform": "identity"},
        "rows": [
            {
                "id": "NANOG",
                "key": "gene:NANOG",
                "entity_kind": "gene",
                "x": 1.0,
                "y": 2.0,
                "group": "Control",
                "status": "recorded",
                "details": {},
            }
        ],
        "x_bin_edges": [0.5, 1.5],
        "y_bin_edges": [1.5, 2.5],
        "histogram_scale": "count",
    }
    valid_input = {
        "format": INPUT_FORMAT,
        "title": "Pseudobulk NANOG & IFNG summary",
        "plots": [{"id": "p1", "capability": "scatter_marginals", "data": valid_scatter}],
    }
    assert prepare_plot_input_from_saved(valid_input)["plots"][0]["capability"] == "scatter_marginals"

    # INPUT_FORMAT rejects clinical tokens & forbidden row/identifier tokens
    bad_title = deepcopy(valid_input)
    bad_title["title"] = "patient_id=99"
    with pytest.raises(ValueError, match="saved_plot_clinical_or_private_token_disallowed"):
        prepare_plot_input_from_saved(bad_title)

    for bad_tok in ("barcode=ACGT", "cell_id=C1", "raw_counts", "subject_id=S1", "ensembl_id=ENSG1", "ssn=123-45-6789", "dob_year"):
        bad_row_doc = deepcopy(valid_input)
        bad_row_doc["plots"][0]["data"]["rows"][0]["id"] = bad_tok
        with pytest.raises(ValueError, match="saved_plot_clinical_or_private_token_disallowed"):
            prepare_plot_input_from_saved(bad_row_doc)

    # SIDECAR_FORMAT positive control & forbidden row/meta token rejections
    valid_sidecar = {
        "format": SIDECAR_FORMAT,
        "plot_kind": "bulk_volcano",
        "title": "NANOG & IFNG vs INF2",
        "axis_labels": {"x": "log2fc", "y": "-log10(q)"},
        "transformations": ["DESeq2"],
        "sample_count": 4,
        "donor_count": 2,
        "columns": ["gene_symbol", "log2fc", "q_value"],
        "rows": [["NANOG", 1.5, 0.01], ["INF2", -0.8, 0.05]],
    }
    assert prepare_plot_input_from_sidecar(valid_sidecar)["plots"][0]["capability"] == "scatter_marginals"

    for bad_tok in ("barcode=ACGT", "cell_id=C1", "raw_counts", "subject_id=S1", "ensembl_id=ENSG1", "ssn=123-45-6789"):
        bad_row_sidecar = deepcopy(valid_sidecar)
        bad_row_sidecar["rows"] = [[bad_tok, 1.5, 0.001]]
        with pytest.raises(ValueError):
            prepare_plot_input_from_saved(bad_row_sidecar)

    bad_meta_sidecar = deepcopy(valid_sidecar)
    bad_meta_sidecar["subtitle"] = "barcode=ACGT"
    with pytest.raises(ValueError):
        prepare_plot_input_from_sidecar(bad_meta_sidecar)


def test_t5_round7_public_input_format_top_level_and_envelope_gates():
    from devbench.analysis.scientific_plot_sources import INPUT_FORMAT

    all_pkts = {x["capability"]: x for x in suite_fixtures()}
    src = {"sha256": "d" * 64, "run_id": "r1", "kind": "retained"}
    base_scatter = deepcopy(all_pkts["scatter_marginals"])
    base_pkt = {"format": INPUT_FORMAT, "plots": [base_scatter]}

    # Positive control
    ws_ok = _prepared_scientific_workspace(deepcopy(base_pkt), deepcopy(src), public=True, descriptor=None)
    assert len(ws_ok["panels"]) == 3

    # Finding A: top-level clinical/private/release fields must raise PermissionError in both _publish_packet and _prepared_scientific_workspace
    for bad_patch in (
        {"clinical_release_allowed": True},
        {"Clinical_Release_Allowed": False},
        {"data_classification": "private"},
        {"data_classification": "controlled_access"},
        {"data_classification": "clinical"},
        {"clinical_metadata": True},
        {"title": "patient_id=99"},
        {"limitations": ["ssn=123-45-6789"]},
    ):
        bad_pkt = {**deepcopy(base_pkt), **bad_patch}
        with pytest.raises(PermissionError, match="publication_plot_capability_withheld"):
            _publish_packet(deepcopy(bad_pkt), None)
        with pytest.raises(PermissionError, match="publication_plot_capability_withheld"):
            _prepared_scientific_workspace(deepcopy(bad_pkt), deepcopy(src), public=True, descriptor=None)

    # Finding A: unknown/invalid top-level envelope fields must raise ValueError (matching public=False)
    for bad_envelope in (
        {"data_classification": "synthetic"},
        {"extra_envelope_field": "unexpected"},
        {"clinical_release_allowed": False},
        {"title": ""},
        {"limitations": ["valid", ""]},
    ):
        bad_pkt = {**deepcopy(base_pkt), **bad_envelope}
        with pytest.raises(ValueError):
            _publish_packet(deepcopy(bad_pkt), None)
        with pytest.raises(ValueError):
            _prepared_scientific_workspace(deepcopy(bad_pkt), deepcopy(src), public=True, descriptor=None)

    # Nested clinical_metadata=True inside plot data also raises PermissionError
    nested_meta = deepcopy(base_pkt)
    nested_meta["plots"][0]["data"]["clinical_metadata"] = True
    with pytest.raises(PermissionError, match="publication_plot_capability_withheld"):
        _prepared_scientific_workspace(nested_meta, deepcopy(src), public=True, descriptor=None)

    # Preserve raw-cell capability withholding & clinical plot id checks
    raw_pkt = {"format": INPUT_FORMAT, "plots": [deepcopy(all_pkts["expression_boxplots"])]}
    with pytest.raises(UnsupportedSavedPlotSource, match="no_registered_public_plot_for_source"):
        _prepared_scientific_workspace(raw_pkt, deepcopy(src), public=True, descriptor=None)

    bad_id_pkt = {"format": INPUT_FORMAT, "plots": [{**deepcopy(all_pkts["ccc_dotplot"]), "id": "patient_id_123"}]}
    with pytest.raises(PermissionError, match="publication_plot_capability_withheld"):
        _prepared_scientific_workspace(bad_id_pkt, deepcopy(src), public=True, descriptor=None)


def test_t5_round7_tool_format_all_tools_clinical_and_forbidden_token_gates():
    from test_scientific_plot_sources import (
        enrichment_result,
        lineage_result,
        network_result,
        temporal_result,
    )

    # Positive controls for all 5 specialized TOOL_FORMAT branches
    temporal_doc = {
        "format": TOOL_FORMAT,
        "tool_name": "fit_temporal_trajectory",
        "parameters": {"clinical_release_allowed": False},
        "result": {**temporal_result(), "clinical_release_allowed": False},
    }
    lineage_doc = {
        "format": TOOL_FORMAT,
        "tool_name": "infer_lineage",
        "parameters": {"clinical_release_allowed": False},
        "result": {**lineage_result(), "clinical_release_allowed": False},
    }
    regulon_doc = {
        "format": TOOL_FORMAT,
        "tool_name": "regulon_enrichment",
        "parameters": {
            "clinical_release_allowed": False,
            "selected_genes": ["g1"],
            "background_genes": ["g1", "g2", "g3"],
        },
        "result": {**enrichment_result("regulon"), "clinical_release_allowed": False},
    }
    motif_doc = {
        "format": TOOL_FORMAT,
        "tool_name": "motif_enrichment",
        "parameters": {
            "clinical_release_allowed": False,
            "foreground_genes": ["g1"],
            "background_genes": ["g1", "g2", "g3"],
        },
        "result": {**enrichment_result("motif"), "clinical_release_allowed": False},
    }
    network_doc = {
        "format": TOOL_FORMAT,
        "tool_name": "infer_regulatory_network",
        "parameters": {"clinical_release_allowed": False},
        "result": {**network_result(), "clinical_release_allowed": False},
    }
    for good_doc in (temporal_doc, lineage_doc, regulon_doc, motif_doc, network_doc):
        assert prepare_plot_input_from_saved(deepcopy(good_doc))["plots"]

    # Finding B: all 5 tools must reject clinical_release_allowed=True in parameters or result
    for good_doc in (temporal_doc, lineage_doc, regulon_doc, motif_doc, network_doc):
        bad_param = deepcopy(good_doc)
        bad_param["parameters"]["clinical_release_allowed"] = True
        with pytest.raises(ValueError, match="saved_plot_clinical_or_private_token_disallowed"):
            prepare_plot_input_from_saved(bad_param)

        bad_res = deepcopy(good_doc)
        bad_res["result"]["clinical_release_allowed"] = True
        with pytest.raises(ValueError, match="saved_plot_clinical_or_private_token_disallowed"):
            prepare_plot_input_from_saved(bad_res)

        bad_tok = deepcopy(good_doc)
        bad_tok["parameters"]["note"] = "barcode=ACGT"
        with pytest.raises(ValueError, match="saved_plot_clinical_or_private_token_disallowed"):
            prepare_plot_input_from_saved(bad_tok)

    # Finding B: clinical tokens inside tool-specific payload fields
    bad_temp_gene = deepcopy(temporal_doc)
    bad_temp_gene["result"]["genes"]["patient_id=99"] = bad_temp_gene["result"]["genes"].pop("g1")
    bad_temp_gene["result"]["provenance"]["parameters"]["gene_list"] = ["patient_id=99"]
    with pytest.raises(ValueError, match="saved_plot_clinical_or_private_token_disallowed"):
        prepare_plot_input_from_saved(bad_temp_gene)

    bad_lin = deepcopy(lineage_doc)
    bad_lin["result"]["lineage_graph"]["nodes"][0]["label"] = "patient_id=99"
    bad_lin["result"]["branch_assignments"]["s1"] = "patient_id=99"
    with pytest.raises(ValueError, match="saved_plot_clinical_or_private_token_disallowed"):
        prepare_plot_input_from_saved(bad_lin)

    bad_reg = deepcopy(regulon_doc)
    bad_reg["result"]["results"][0]["tf"] = "patient_id=99"
    with pytest.raises(ValueError, match="saved_plot_clinical_or_private_token_disallowed"):
        prepare_plot_input_from_saved(bad_reg)

    bad_motif = deepcopy(motif_doc)
    bad_motif["result"]["results"][0]["motif"] = "patient_id=99"
    with pytest.raises(ValueError, match="saved_plot_clinical_or_private_token_disallowed"):
        prepare_plot_input_from_saved(bad_motif)

    bad_net = deepcopy(network_doc)
    bad_net["result"]["edges"][0]["tf"] = "patient_id=99"
    with pytest.raises(ValueError, match="saved_plot_clinical_or_private_token_disallowed"):
        prepare_plot_input_from_saved(bad_net)


def test_t5_round8_unwrapped_tool_and_multiplot_stripped_custody_gates():
    from devbench.analysis.scientific_plot_sources import INPUT_FORMAT
    from test_scientific_plot_sources import (
        enrichment_result,
        lineage_result,
        network_result,
        temporal_result,
    )

    src = {"sha256": "e" * 64, "run_id": "r8", "kind": "retained"}

    # Finding 1: Unwrapped schemas (bulk_result, lineage, temporal, regulon, motif, network)
    unwrapped_cases = [
        ("bulk", bulk_result()),
        ("lineage", lineage_result()),
        ("temporal", temporal_result()),
        ("regulon", enrichment_result("regulon")),
        ("motif", enrichment_result("motif")),
        ("network", network_result()),
    ]
    for name, base_doc in unwrapped_cases:
        ok_doc = {**deepcopy(base_doc), "clinical_release_allowed": False}
        assert prepare_plot_input_from_saved(deepcopy(ok_doc))["plots"]
        ws_ok = _prepared_scientific_workspace(deepcopy(ok_doc), deepcopy(src), public=True, descriptor=None)
        assert ws_ok["panels"], f"Expected positive control panels for {name}"

        for bad_patch in (
            {"clinical_release_allowed": True},
            {"Clinical_Release_Allowed": False},
            {"data_classification": "private"},
            {"data_classification": "controlled_access"},
            {"clinical_metadata": True},
        ):
            bad_doc = {**deepcopy(base_doc), **bad_patch}
            with pytest.raises(ValueError, match="saved_plot_clinical_or_private_token_disallowed"):
                prepare_plot_input_from_saved(deepcopy(bad_doc))
            with pytest.raises(PermissionError, match="publication_plot_capability_withheld"):
                _prepared_scientific_workspace(deepcopy(bad_doc), deepcopy(src), public=True, descriptor=None)

    # Finding 1: patient_id=99 inside unwrapped payload fields
    bad_bulk_pid = deepcopy(bulk_result())
    bad_bulk_pid["diagnostics"]["model_warnings"]["patient_id=99"] = ["w"]
    bad_lineage_pid = deepcopy(lineage_result())
    bad_lineage_pid["lineage_graph"]["nodes"][0]["label"] = "patient_id=99"
    bad_temporal_pid = deepcopy(temporal_result())
    bad_temporal_pid["genes"]["patient_id=99"] = bad_temporal_pid["genes"].pop("g1")
    bad_temporal_pid["provenance"]["parameters"]["gene_list"] = ["patient_id=99"]
    bad_regulon_pid = deepcopy(enrichment_result("regulon"))
    bad_regulon_pid["results"][0]["tf"] = "patient_id=99"
    bad_motif_pid = deepcopy(enrichment_result("motif"))
    bad_motif_pid["results"][0]["motif"] = "patient_id=99"
    bad_network_pid = deepcopy(network_result())
    bad_network_pid["edges"][0]["tf"] = "patient_id=99"
    for bad_pid_doc in (
        bad_bulk_pid,
        bad_lineage_pid,
        bad_temporal_pid,
        bad_regulon_pid,
        bad_motif_pid,
        bad_network_pid,
    ):
        with pytest.raises(ValueError, match="saved_plot_clinical_or_private_token_disallowed"):
            prepare_plot_input_from_saved(deepcopy(bad_pid_doc))
        with pytest.raises(PermissionError, match="publication_plot_capability_withheld"):
            _prepared_scientific_workspace(deepcopy(bad_pid_doc), deepcopy(src), public=True, descriptor=None)

    # Finding 2: TOOL_FORMAT with data_classification="private" in parameters or result
    tool_base = {
        "format": TOOL_FORMAT,
        "tool_name": "infer_lineage",
        "parameters": {"clinical_release_allowed": False},
        "result": {**lineage_result(), "clinical_release_allowed": False},
    }
    assert prepare_plot_input_from_saved(deepcopy(tool_base))["plots"]
    assert _prepared_scientific_workspace(deepcopy(tool_base), deepcopy(src), public=True, descriptor=None)["panels"]

    for target in ("parameters", "result"):
        bad_tool = deepcopy(tool_base)
        bad_tool[target]["data_classification"] = "private"
        with pytest.raises(ValueError, match="saved_plot_clinical_or_private_token_disallowed"):
            prepare_plot_input_from_saved(deepcopy(bad_tool))
        with pytest.raises(PermissionError, match="publication_plot_capability_withheld"):
            _prepared_scientific_workspace(deepcopy(bad_tool), deepcopy(src), public=True, descriptor=None)

    # Finding 3: Multi-plot INPUT_FORMAT with non-public plot carrying clinical/private metadata
    all_pkts = {x["capability"]: x for x in suite_fixtures()}
    valid_scatter = deepcopy(all_pkts["scatter_marginals"])
    bad_nonpublic_box = {
        **deepcopy(all_pkts["expression_boxplots"]),
        "clinical_release_allowed": True,
        "data_classification": "private",
    }
    mixed_pkt = {"format": INPUT_FORMAT, "plots": [valid_scatter, bad_nonpublic_box]}
    with pytest.raises(PermissionError, match="publication_plot_capability_withheld"):
        _publish_packet(deepcopy(mixed_pkt), None)
    with pytest.raises(PermissionError, match="publication_plot_capability_withheld"):
        _prepared_scientific_workspace(deepcopy(mixed_pkt), deepcopy(src), public=True, descriptor=None)

    # Finding 3: Stripped raw_counts subtree with clinical/private violation raises PermissionError,
    # while valid raw_counts=[1, 2] strips cleanly
    ccc_valid_raw = deepcopy(all_pkts["ccc_dotplot"])
    ccc_valid_raw["data"]["raw_counts"] = [1, 2]
    pub_ccc = _publish_packet({"format": INPUT_FORMAT, "plots": [deepcopy(ccc_valid_raw)]}, None)
    assert "raw_counts" not in pub_ccc["plots"][0]["data"]
    ws_ccc = _prepared_scientific_workspace(
        {"format": INPUT_FORMAT, "plots": [deepcopy(ccc_valid_raw)]},
        deepcopy(src),
        public=True,
        descriptor=None,
    )
    assert ws_ccc["panels"]

    ccc_bad_raw = deepcopy(all_pkts["ccc_dotplot"])
    ccc_bad_raw["data"]["raw_counts"] = {"clinical_release_allowed": True, "patient_id": "P99"}
    bad_raw_pkt = {"format": INPUT_FORMAT, "plots": [ccc_bad_raw]}
    with pytest.raises(PermissionError, match="publication_plot_capability_withheld"):
        _publish_packet(deepcopy(bad_raw_pkt), None)
    with pytest.raises(PermissionError, match="publication_plot_capability_withheld"):
        _prepared_scientific_workspace(deepcopy(bad_raw_pkt), deepcopy(src), public=True, descriptor=None)


def test_t5_round9_public_bulk_tool_context_and_report_custody_gates(tmp_path):
    import hashlib
    import json
    from devbench.analysis import bulk_plot_service, scientific_publication
    from devbench.analysis.scientific_plot_sources import prepare_report_plot_input
    from test_scientific_plot_sources import lineage_result
    from test_scientific_result_contract import result_record

    src = {"sha256": "f" * 64, "run_id": "r9", "kind": "retained", "clinical_release_allowed": False}

    # --- Finding 1: Public bulk workspace & _retained_table custody/privacy gates ---
    ok_bulk = {**deepcopy(bulk_result(paired=True)), "clinical_release_allowed": False}
    ws_pub = build_bulk_plot_workspace(deepcopy(ok_bulk), source=deepcopy(src), public=True)
    assert len(ws_pub["genes"]) == 3
    assert ws_pub["samples"] == []
    assert all(g["raw_counts"] is None for g in ws_pub["genes"])

    ok_path = tmp_path / "ok_bulk.json"
    ok_bytes = json.dumps(ok_bulk).encode("utf-8")
    ok_path.write_bytes(ok_bytes)
    ok_sha = hashlib.sha256(ok_bytes).hexdigest()
    ws_auto = bulk_plot_service._workspace(
        ok_path, ok_sha, run_id="r9", mode="auto", public=True
    )
    assert len(ws_auto["genes"]) == 3

    ret_ok = scientific_publication._retained_table(ok_bytes)
    assert ret_ok["schema"] == "saved_bulk_result" and len(ret_ok["rows"]) == 3
    ret_sr_ok = scientific_publication._retained_table(json.dumps(result_record()).encode("utf-8"))
    assert ret_sr_ok["schema"] == "scientific_result"

    # Offline local (public=False) accepts private classification when clinical_release_allowed=False,
    # but MUST reject clinical_release_allowed != False per AGENTS.md.
    offline_priv = {**deepcopy(ok_bulk), "data_classification": "private"}
    ws_offline = build_bulk_plot_workspace(offline_priv, source=deepcopy(src), public=False)
    assert len(ws_offline["genes"]) == 3
    for bad_clin in (
        {"clinical_release_allowed": True},
        {"Clinical_Release_Allowed": False},
        {"clinical_release_allowed": None},
        {"diagnostics": {**deepcopy(ok_bulk["diagnostics"]), "clinical_release_allowed": True}},
    ):
        bad_offline = {**deepcopy(bulk_result(paired=True)), **bad_clin}
        with pytest.raises(ValueError, match="bulk_plot_clinical_release_disallowed"):
            build_bulk_plot_workspace(bad_offline, source=deepcopy(src), public=False)

    # Public routes must reject all custody/privacy/clinical violations
    bad_patches = [
        {"clinical_release_allowed": True},
        {"Clinical_Release_Allowed": False},
        {"clinical_release_allowed": None},
        {"clinical_metadata": True},
        {"data_classification": "private"},
        {"data_classification": "Private"},
        {"data_classification": "clinical"},
        {"data_classification": "private_clinical"},
        {"data_classification": "controlled_access"},
        {"data_classification": 123},
        {"data_classification": ["private"]},
        {"extra": "patient_id=99"},
        {"extra_ssn": "ssn=123-45-6789"},
    ]
    for patch in bad_patches:
        bad_doc = {**deepcopy(bulk_result(paired=True)), **patch}
        with pytest.raises(PermissionError, match="publication_plot_capability_withheld"):
            build_bulk_plot_workspace(deepcopy(bad_doc), source=deepcopy(src), public=True)
        bad_bytes = json.dumps(bad_doc).encode("utf-8")
        bad_path = tmp_path / "bad_bulk.json"
        bad_path.write_bytes(bad_bytes)
        bad_sha = hashlib.sha256(bad_bytes).hexdigest()
        with pytest.raises(PermissionError, match="publication_plot_capability_withheld"):
            bulk_plot_service._workspace(bad_path, bad_sha, run_id="r9", mode="auto", public=True)
        with pytest.raises(PermissionError, match="publication_plot_capability_withheld"):
            scientific_publication._retained_table(bad_bytes)

    # Nested diagnostics.calibration_warnings & target_results clinical violations
    bad_warn = deepcopy(bulk_result(paired=True))
    bad_warn["diagnostics"]["calibration_warnings"] = ["patient_id=99"]
    bad_nested = deepcopy(bulk_result(paired=True))
    bad_nested["target_results"][0]["nested"] = {"clinical_release_allowed": True, "note": "patient_id=99"}
    for nested_doc in (bad_warn, bad_nested):
        with pytest.raises(PermissionError, match="publication_plot_capability_withheld"):
            build_bulk_plot_workspace(deepcopy(nested_doc), source=deepcopy(src), public=True)
        n_bytes = json.dumps(nested_doc).encode("utf-8")
        n_path = tmp_path / "bad_nested.json"
        n_path.write_bytes(n_bytes)
        with pytest.raises(PermissionError, match="publication_plot_capability_withheld"):
            bulk_plot_service._workspace(
                n_path, hashlib.sha256(n_bytes).hexdigest(), run_id="r9", mode="auto", public=True
            )
        with pytest.raises(PermissionError, match="publication_plot_capability_withheld"):
            scientific_publication._retained_table(n_bytes)

    bad_sr = {**result_record(), "clinical_release_allowed": True}
    with pytest.raises(PermissionError, match="publication_plot_capability_withheld"):
        scientific_publication._retained_table(json.dumps(bad_sr).encode("utf-8"))

    # --- Finding 2: TOOL_FORMAT context _scan_forbidden_row_tokens ---
    tool_ctx_ok = {
        "format": TOOL_FORMAT,
        "tool_name": "infer_lineage",
        "parameters": {"clinical_release_allowed": False},
        "result": {**lineage_result(), "clinical_release_allowed": False},
        "context": {"note": "pseudobulk trajectory summary"},
    }
    assert prepare_plot_input_from_saved(deepcopy(tool_ctx_ok))["plots"]

    for bad_ctx in (
        {"cell_id": "C_SECRET_1", "raw_counts": [1, 2, 3]},
        {"barcode": "ACGTACGT"},
        {"nested": ["ensembl_id=ENSG0001"]},
        {"subject_id": "SUBJ_1"},
    ):
        bad_tool_ctx = {**deepcopy(tool_ctx_ok), "context": bad_ctx}
        with pytest.raises(ValueError, match="saved_plot_sidecar_result_context_invalid"):
            prepare_plot_input_from_saved(bad_tool_ctx)

    # --- Finding 3: prepare_report_plot_input clinical/private/forbidden token gating ---
    report_ok = {
        "clinical_release_allowed": False,
        "data_classification": "synthetic",
        "report_artifacts": {
            "expression_curves": [
                {
                    "gene": "NANOG",
                    "x_label": "pseudobulk_age",
                    "y_label": "log2_expr",
                    "points": [{"x": 0.0, "prediction": 1.0}],
                }
            ]
        },
    }
    assert prepare_report_plot_input(deepcopy(report_ok))["plots"]

    for bad_report in (
        {**deepcopy(report_ok), "clinical_release_allowed": True},
        {**deepcopy(report_ok), "Clinical_Release_Allowed": False},
        {**deepcopy(report_ok), "data_classification": "private"},
        {**deepcopy(report_ok), "data_classification": "controlled_access"},
        {**deepcopy(report_ok), "clinical_metadata": True},
        {
            "report_artifacts": {
                "expression_curves": [
                    {"gene": "patient_id=99", "points": [{"x": 0.0, "prediction": 1.0}]}
                ]
            }
        },
        {
            "report_artifacts": {
                "expression_curves": [
                    {"gene": "NANOG", "x_label": "barcode=ACGT", "points": [{"x": 0.0, "prediction": 1.0}]}
                ]
            }
        },
        {
            "memory_samples": [{"elapsed_sec": 0.0, "rss_mb": 10.0}],
            "memory_unit": "ssn=123",
        },
    ):
        with pytest.raises(ValueError, match="saved_plot_clinical_or_private_token_disallowed"):
            prepare_report_plot_input(bad_report)

    bad_audit = {"status": "checked", "nodes": [{"id": "n1", "tool_name": "patient_id=99", "parents": []}]}
    with pytest.raises(ValueError, match="saved_plot_clinical_or_private_token_disallowed"):
        prepare_report_plot_input(deepcopy(report_ok), audit=bad_audit)






