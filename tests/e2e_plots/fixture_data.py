"""Frozen deterministic synthetic fixtures for the 4-tier E2E plotting suite.

All data are synthetic and deterministic. No files in ``src/`` are modified.
Public helpers and constants adhere to the frozen contract in ``TEST_INFRA.md``.
"""
from __future__ import annotations

import gzip
import hashlib
import importlib.util
import json
import math
import random
import re
import struct
import zlib
from copy import deepcopy
from pathlib import Path
from types import MappingProxyType
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
ASSETS_DIR = REPO_ROOT / "src" / "devbench" / "analysis" / "assets"
PLOTLY_BUNDLE_PATH = ASSETS_DIR / "plotly-strict.min.js.gz"

ALL_DOMAIN_AXES: tuple[str, ...] = (
    "A0",
    "A1",
    "A2",
    "A3",
    "B1",
    "B2",
    "B3",
    "B4",
    "B5",
    "B6",
    "B7",
    "B8",
    "B9",
    "B10",
    "B11",
    "B12",
    "C1",
    "C2",
    "B_OPEN",
)

# Exact 59 Tier 1 curated kernels matching COMMITTED_TIER1_CATALOGUE / mcp.registry.catalog().
CANONICAL_59_KERNELS: MappingProxyType[str, tuple[str, ...]] = MappingProxyType(
    {
        "ase_wasp2": ("B11",),
        "bulk_continuous_contrast": ("B1",),
        "bulk_de": ("B1",),
        "bulk_deconvolution": ("B3",),
        "bulk_dtu": ("B4",),
        "bulk_splicing": ("B4",),
        "cohort_meta": ("C1",),
        "donor_forensics": ("A1",),
        "fit_donor_trajectory": ("B6",),
        "longread_isoforms": ("B4",),
        "matrix_audit": ("A0", "A1", "A2"),
        "multimodal_integration": ("A3",),
        "network_motif_enrichment": ("B5",),
        "network_regulon_enrichment": ("B5",),
        "nfcore_rnaseq": ("A0",),
        "nfcore_scrnaseq": ("A0",),
        "perturbation_response": ("B10",),
        "phenotype_prediction": ("B12",),
        "repertoire_expansion": ("A3", "B3"),
        "rna_decoupler_consensus": ("B5",),
        "rna_pathway_camera": ("B5",),
        "rna_scenic_plus": ("B5",),
        "scrna_ambient_decontamination": ("A2",),
        "scrna_annotate_cells": ("B2", "C2"),
        "scrna_cadet": ("B2",),
        "scrna_ccc": ("B9",),
        "scrna_ccc_liana": ("B9",),
        "scrna_cellrank2": ("B6",),
        "scrna_cinema_ot": ("B10",),
        "scrna_clusterde": ("B2",),
        "scrna_condiments": ("B6",),
        "scrna_cross_species_integrate": ("B7",),
        "scrna_doublets": ("A2",),
        "scrna_integrate_qualified": ("B7", "C2"),
        "scrna_lamian": ("B6",),
        "scrna_lemur_de": ("B1",),
        "scrna_milo_da": ("B3",),
        "scrna_milode": ("B3",),
        "scrna_mixscape": ("B10",),
        "scrna_multinichenet": ("B9",),
        "scrna_nb_countsplit": ("B2",),
        "scrna_nebula_glmm": ("B1",),
        "scrna_neighborhood_da": ("B3",),
        "scrna_palantir": ("B6",),
        "scrna_propeller": ("B3",),
        "scrna_pseudobulk_dreamlet": ("B1",),
        "scrna_sccoda": ("B3",),
        "scrna_sceptre": ("B10",),
        "scrna_tradeseq": ("B6",),
        "snrna_droplet_qc": ("A2",),
        "soma_slice": ("A0",),
        "somatic_rna": ("B11",),
        "spatial_banksy": ("B8",),
        "spatial_deconvolution": ("B8",),
        "spatial_giotto": ("B8",),
        "spatial_pattern": ("B8",),
        "spatial_svg": ("B8",),
        "spatial_tissue_graph": ("B8",),
        "tensorqtl": ("B11",),
    }
)

STRICT_PLOTLY_V430_TRACES: tuple[str, ...] = (
    "scatter",
    "bar",
    "box",
    "heatmap",
    "histogram",
    "histogram2d",
    "histogram2dcontour",
    "contour",
    "scatterternary",
    "violin",
    "funnel",
    "waterfall",
    "image",
    "pie",
    "sunburst",
    "treemap",
    "icicle",
    "funnelarea",
    "scatter3d",
    "surface",
    "isosurface",
    "volume",
    "mesh3d",
    "cone",
    "streamtube",
    "scattergeo",
    "choropleth",
    "scattergl",
    "splom",
    "parcoords",
    "parcats",
    "scattermap",
    "choroplethmap",
    "densitymap",
    "sankey",
    "indicator",
    "table",
    "carpet",
    "scattercarpet",
    "contourcarpet",
    "ohlc",
    "candlestick",
    "scatterpolar",
    "scatterpolargl",
    "barpolar",
    "scattersmith",
    "quiver",
)

FORBIDDEN_PLOTLY_TRACES: tuple[str, ...] = (
    "heatmapgl",
    "pointcloud",
    "scattermapbox",
    "choroplethmapbox",
    "densitymapbox",
)

OKABE_ITO_HEX: tuple[str, ...] = (
    "#E69F00",
    "#56B4E9",
    "#009E73",
    "#F0E442",
    "#0072B2",
    "#D55E00",
    "#CC79A7",
    "#000000",
)

_SYNTHETIC_SOURCE = {
    "sha256": "a" * 64,
    "run_id": "e2e-synthetic-plot-fixture",
    "kind": "synthetic",
}


def extract_strict_plotly_bundle_info() -> dict[str, Any]:
    """Inspect ``plotly-strict.min.js.gz`` in memory and return bundle metadata."""
    with gzip.open(PLOTLY_BUNDLE_PATH, "rb") as stream:
        raw = stream.read()
    text = raw.decode("utf-8", errors="replace")
    version_match = re.search(r"plotly\.js\s*\(strict\s*-\s*minified\)\s*v([0-9]+\.[0-9]+\.[0-9]+)", text[:512])
    traces = re.findall(r'moduleType:"trace",name:"([a-z0-9_]+)"', text)
    components = re.findall(r'moduleType:"component",name:"([a-z0-9_]+)"', text)
    return {
        "byte_length": len(raw),
        "sha256": hashlib.sha256(raw).hexdigest(),
        "version": version_match.group(1) if version_match else None,
        "trace_modules": traces,
        "components": components,
    }


def _load_existing_adapter_packets() -> dict[str, dict[str, Any]]:
    """Collect deterministic fixture packets from existing adapter test modules."""
    by_capability: dict[str, dict[str, Any]] = {}
    for name in ("bulk", "expression", "advanced", "spatial", "diagnostics", "scrna_population"):
        path = REPO_ROOT / "tests" / f"test_plot_adapters_{name}.py"
        if not path.is_file():
            continue
        spec = importlib.util.spec_from_file_location(f"e2e_adapter_fixture_{name}", path)
        if spec is None or spec.loader is None:
            continue
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        if hasattr(module, "fixture_packets"):
            for packet in module.fixture_packets():
                by_capability[packet["capability"]] = deepcopy(packet)
    return by_capability


def _fallback_domain_packets() -> dict[str, list[dict[str, Any]]]:
    """Synthetic plot requests for newly planned M2 domain adapters (B9, B12, C1)."""
    b9_data = {
        "interactions": [
            {
                "sender": "Macrophage",
                "receiver": "Fibroblast",
                "ligand": "TGFB1",
                "receptor": "TGFBR1",
                "magnitude_score": 0.82,
                "specificity_p": 0.004,
                "n_donors": 4,
            },
            {
                "sender": "Endothelial",
                "receiver": "Pericyte",
                "ligand": "PDGFB",
                "receptor": "PDGFRB",
                "magnitude_score": 0.67,
                "specificity_p": 0.012,
                "n_donors": 4,
            },
        ],
        "epistemic_status": "exploratory",
        "associative_only": True,
    }
    b12_data = {
        "outer_folds": [
            {"fold": 0, "auroc": 0.84, "auprc": 0.79, "brier": 0.14, "ece": 0.06},
            {"fold": 1, "auroc": 0.81, "auprc": 0.75, "brier": 0.16, "ece": 0.08},
        ],
        "roc_curve": [{"fpr": 0.0, "tpr": 0.0}, {"fpr": 0.2, "tpr": 0.78}, {"fpr": 1.0, "tpr": 1.0}],
        "pr_curve": [{"recall": 0.0, "precision": 1.0}, {"recall": 0.8, "precision": 0.76}, {"recall": 1.0, "precision": 0.45}],
        "calibration": [{"bin_mean_pred": 0.2, "observed_freq": 0.18, "n": 25}, {"bin_mean_pred": 0.8, "observed_freq": 0.79, "n": 25}],
    }
    c1_data = {
        "estimator": "REML",
        "ci_method": "HKSJ",
        "tau2": 0.042,
        "i2": 38.5,
        "q_stat": 6.51,
        "pooled_effect": 0.68,
        "pooled_ci": [0.35, 1.01],
        "prediction_interval": [0.05, 1.31],
        "studies": [
            {"study_id": f"Cohort_{i + 1}", "effect": 0.5 + 0.1 * i, "se": 0.15, "weight": 0.2}
            for i in range(5)
        ],
    }
    return {
        "B9": [
            {"capability": "ccc_dotplot", "data": deepcopy(b9_data)},
            {"capability": "ccc_network", "data": deepcopy(b9_data)},
            {"capability": "scrna_ccc_liana", "data": deepcopy(b9_data)},
        ],
        "B12": [
            {"capability": "prediction_roc_pr", "data": deepcopy(b12_data)},
            {"capability": "prediction_calibration", "data": deepcopy(b12_data)},
            {"capability": "survival_kaplan_meier", "data": deepcopy(b12_data)},
            {"capability": "phenotype_prediction", "data": deepcopy(b12_data)},
        ],
        "C1": [
            {"capability": "meta_forest", "data": deepcopy(c1_data)},
            {"capability": "meta_funnel", "data": deepcopy(c1_data)},
            {"capability": "meta_loso", "data": deepcopy(c1_data)},
            {"capability": "cohort_meta", "data": deepcopy(c1_data)},
        ],
    }


def build_domain_plot_packets() -> dict[str, dict[str, Any]]:
    """Build minimal valid plot input packets covering A0-A3, B1-B12, C1-C2, and B_OPEN."""
    from devbench.analysis import scientific_plot_suite

    by_cap = _load_existing_adapter_packets()
    fallbacks = _fallback_domain_packets()
    registered_ids = {item["id"] for item in scientific_plot_suite.capability_catalog()}

    domain_to_caps: dict[str, tuple[str, ...]] = {
        "A0": ("resource_curve", "execution_dag", "bulk_library_qc", "depth_histogram", "depth_ecdf"),
        "A1": ("donor_forensics", "bulk_design_diagnostics", "bulk_pca", "measurement_correlation", "scatter_marginals"),
        "A2": ("qc_joint_scatter", "qc_violins", "qc_ridges", "doublet_diagnostics", "ambient_rna_diagnostics", "batch_boxplot"),
        "A3": ("multimodal_features", "multimodal_heatmap", "repertoire_abundance", "repertoire_overlap", "repertoire_diversity"),
        "B1": ("bulk_ma_comparison", "bulk_volcano", "bulk_dispersion", "bulk_mean_variance", "bulk_pvalue_histogram", "bulk_paired_expression"),
        "B2": ("scrna_pca_scree", "saved_embedding", "feature_expression", "marker_dotplot", "expression_violins", "expression_heatmap"),
        "B3": (
            "sccoda_effects",
            "milo_beeswarm",
            "milo_neighborhood_graph",
            "deconvolution_diagnostics",
            "donor_composition",
            "batch_composition",
            "scrna_population_cell_counts",
            "scrna_population_contrast_support",
        ),
        "B4": ("splice_tracks", "genomic_effect"),
        "B5": ("gsea_running", "enrichment_dotplot", "motif_enrichment", "regulatory_network"),
        "B6": ("temporal_spline", "saved_temporal_curve", "temporal_model_comparison", "pseudotime_monotonicity", "lineage_schematic", "rna_velocity"),
        "B7": ("integration_diagnostics", "orthology_comparison"),
        "B8": ("spatial_expression", "spatial_tissue_overlay", "spatial_segmentation"),
        "B9": ("ccc_dotplot", "ccc_network", "scrna_ccc_liana"),
        "B10": ("perturbation_control",),
        "B11": ("genomic_effect",),
        "B12": (
            "prediction_roc_pr",
            "prediction_calibration",
            "survival_kaplan_meier",
            "phenotype_prediction",
            "roc_pr_calibration",
            "kaplan_meier",
        ),
        "C1": ("meta_forest", "meta_funnel", "meta_loso", "cohort_meta"),
        "C2": ("benchmark_pareto", "bulk_concordance", "bulk_upset_dispositions", "integration_diagnostics"),
        "B_OPEN": ("scatter_marginals",),
    }

    packets: dict[str, dict[str, Any]] = {}
    for domain in ALL_DOMAIN_AXES:
        caps = domain_to_caps[domain]
        selected_plots = [deepcopy(by_cap[c]) for c in caps if c in by_cap]
        if not selected_plots and domain in fallbacks:
            registered_fallbacks = [
                deepcopy(item) for item in fallbacks[domain] if item["capability"] in registered_ids
            ]
            selected_plots = registered_fallbacks if registered_fallbacks else [deepcopy(fallbacks[domain][0])]
        for idx, plot_req in enumerate(selected_plots):
            plot_req.setdefault("id", f"{domain.lower()}-{plot_req['capability']}-{idx}")
        limits = [f"Synthetic E2E fixture for domain {domain}; does not establish scientific validity."]
        if domain == "B_OPEN":
            limits.append("Tier 2 B_OPEN exploratory plot output; uncalibrated L1.")
        packets[domain] = {
            "format": "devbench.scientific-plot-input/1",
            "title": f"E2E synthetic plot packet ({domain})",
            "plots": selected_plots,
            "limitations": limits,
        }
    return packets


def build_scientific_workspace_fixture(capabilities: list[str] | None = None) -> dict[str, Any]:
    """Produce a validated ``devbench.scientific-plot-workspace/1`` dict."""
    from devbench.analysis.scientific_plot_suite import (
        capability_catalog,
        prepare_scientific_plot_workspace,
    )

    by_cap = _load_existing_adapter_packets()
    registered_ids = {item["id"] for item in capability_catalog()}

    if capabilities is not None:
        chosen = list(capabilities)
    else:
        # Select representative registered capabilities across every covered domain
        # while staying within prepare_scientific_plot_workspace (<=64 plots) and
        # validate_workspace (<=128 panels) budgets.
        preferred = [
            "resource_curve",
            "execution_dag",
            "bulk_library_qc",
            "depth_histogram",
            "bulk_design_diagnostics",
            "bulk_pca",
            "measurement_correlation",
            "scatter_marginals",
            "qc_joint_scatter",
            "qc_violins",
            "doublet_diagnostics",
            "ambient_rna_diagnostics",
            "multimodal_features",
            "repertoire_abundance",
            "repertoire_diversity",
            "bulk_ma_comparison",
            "bulk_volcano",
            "bulk_dispersion",
            "bulk_mean_variance",
            "bulk_pvalue_histogram",
            "bulk_paired_expression",
            "scrna_pca_scree",
            "saved_embedding",
            "feature_expression",
            "marker_dotplot",
            "expression_violins",
            "expression_heatmap",
            "donor_composition",
            "batch_composition",
            "scrna_population_cell_counts",
            "splice_tracks",
            "genomic_effect",
            "gsea_running",
            "enrichment_dotplot",
            "motif_enrichment",
            "regulatory_network",
            "temporal_spline",
            "saved_temporal_curve",
            "lineage_schematic",
            "rna_velocity",
            "integration_diagnostics",
            "orthology_comparison",
            "spatial_expression",
            "spatial_tissue_overlay",
            "spatial_segmentation",
            "perturbation_control",
            "bulk_concordance",
            "bulk_upset_dispositions",
            "classifier_confidence_histogram",
            "hvg_scatter",
        ]
        chosen = [c for c in preferred if c in registered_ids and c in by_cap]
        for c in sorted(registered_ids & by_cap.keys()):
            if c not in chosen and len(chosen) < 56:
                chosen.append(c)

    plots = []
    for idx, cap in enumerate(chosen):
        if cap not in by_cap:
            raise ValueError(f"No synthetic packet available for capability: {cap}")
        req = deepcopy(by_cap[cap])
        req["id"] = f"e2e-{cap}-{idx}"
        plots.append(req)

    packet = {
        "format": "devbench.scientific-plot-input/1",
        "title": "E2E multi-domain synthetic scientific workspace",
        "plots": plots,
        "limitations": [
            "Synthetic multi-domain E2E verification workspace; not empirical evidence."
        ],
    }
    return prepare_scientific_plot_workspace(packet, source=deepcopy(_SYNTHETIC_SOURCE))


def build_corner_case_inputs() -> dict[str, Any]:
    """Return deterministic adversarial corner-case inputs per TEST_INFRA.md."""
    rng = random.Random(9445)

    nan_inf_rows = [
        {"gene_id": "G_FINITE_1", "log2fc": 1.45, "p_value": 0.002, "q_value": 0.015, "mean": 120.0, "status": "estimated"},
        {"gene_id": "G_NAN_EFFECT", "log2fc": float("nan"), "p_value": 0.25, "q_value": 0.50, "mean": 45.0, "status": "failed", "reason": "nonfinite_effect"},
        {"gene_id": "G_POS_INF", "log2fc": float("inf"), "p_value": 0.01, "q_value": 0.05, "mean": 18.0, "status": "failed", "reason": "infinite_effect"},
        {"gene_id": "G_NEG_INF", "log2fc": float("-inf"), "p_value": float("nan"), "q_value": float("inf"), "mean": 12.0, "status": "failed", "reason": "nonfinite_fit"},
        {"gene_id": "G_FAILED_NULL", "log2fc": None, "p_value": None, "q_value": None, "mean": 3.0, "status": "failed", "reason": "convergence_failed"},
    ]

    zero_q_de_rows = []
    for i in range(120):
        q_val = 0.0 if i < 10 else round(min(0.049, 0.0002 * (i + 1)), 6)
        p_val = 0.0 if i < 5 else round(q_val * 0.25, 7)
        fc = round((1.5 + 0.02 * i) * (1 if i % 2 == 0 else -1), 4)
        zero_q_de_rows.append(
            {
                "gene_id": f"SIG_GENE_{i:03d}",
                "log2fc": fc,
                "p_value": p_val,
                "q_value": q_val,
                "estimate_status": "estimated",
            }
        )

    def _meta_studies(k: int) -> dict[str, Any]:
        studies = []
        for idx in range(k):
            eff = round(0.45 + 0.12 * math.sin(idx * 1.1), 4)
            se = round(0.11 + 0.03 * (idx % 4), 4)
            studies.append(
                {
                    "study_id": f"Study_{idx + 1:02d}",
                    "effect": eff,
                    "se": se,
                    "ci_lower": round(eff - 1.96 * se, 4),
                    "ci_upper": round(eff + 1.96 * se, 4),
                    "n_donors": 8 + (idx % 5) * 2,
                }
            )
        return {
            "estimator": "REML",
            "ci_method": "HKSJ",
            "k": k,
            "tau2": 0.031,
            "i2": 42.0 if k >= 10 else 28.0,
            "q_stat": 18.4 if k >= 10 else 5.6,
            "pooled_effect": 0.48,
            "pooled_ci": [0.29, 0.67],
            "prediction_interval": [0.08, 0.88],
            "studies": studies,
        }

    unsplit_cluster_de = {
        "method": "wilcoxon_post_clustering",
        "countsplit_applied": False,
        "clusterde_applied": False,
        "epistemic_status": "exploratory",
        "clusters": ["Cluster_0", "Cluster_1"],
        "markers": [
            {"gene_id": "MS4A1", "cluster": "Cluster_0", "log2fc": 2.4, "p_value": 1e-12, "q_value": 1e-10},
            {"gene_id": "CD3D", "cluster": "Cluster_1", "log2fc": 2.1, "p_value": 1e-10, "q_value": 1e-8},
        ],
    }

    velocity_missing_layers = {
        "cells": [
            {"id": f"cell-{i}", "x": float(i), "y": float(i % 3), "vx": 0.1, "vy": 0.2, "group": "A" if i < 3 else "B"}
            for i in range(6)
        ],
        "layers_present": ["counts", "log1p"],
        "has_spliced": False,
        "has_unspliced": False,
        "epistemic_status": "exploratory",
    }

    velocity_valid_layers = {
        "cells": [
            {
                "id": f"cell-{i}",
                "x": float(i),
                "y": float(i % 3),
                "vx": 0.15,
                "vy": -0.05,
                "spliced": 12.0 + i,
                "unspliced": 4.0 + (i % 3),
                "group": "A" if i < 3 else "B",
            }
            for i in range(6)
        ],
        "layers_present": ["counts", "spliced", "unspliced"],
        "has_spliced": True,
        "has_unspliced": True,
        "velocity_method": "scvelo_stochastic",
        "epistemic_status": "exploratory",
    }

    many_categories_20 = {
        "categories": [f"CellType_{i:02d}" for i in range(20)],
        "points": [
            {
                "id": f"pt-{i:03d}",
                "x": round(rng.uniform(-5.0, 5.0), 4),
                "y": round(rng.uniform(-5.0, 5.0), 4),
                "group": f"CellType_{i % 20:02d}",
                "count": 200 - (i % 20) * 5,
            }
            for i in range(200)
        ],
    }

    asymmetric_diverging = {
        "row_ids": ["GENE_A", "GENE_B", "GENE_C"],
        "column_ids": ["Cond_1", "Cond_2", "Cond_3"],
        "values": [
            [-1.2, 0.0, 4.8],
            [-0.4, 1.8, 3.6],
            [0.2, 2.5, 4.1],
        ],
        "unit": "log2_fold_change",
    }

    donors = [f"Donor_{d}" for d in range(6)]
    cell_types = [f"Type_{t}" for t in range(5)]
    large_scale_60k = {
        "n_total": 60_000,
        "seed": 9445,
        "x": [round(rng.gauss(i % 5, 0.5), 4) for i in range(60_000)],
        "y": [round(rng.gauss(i % 6, 0.5), 4) for i in range(60_000)],
        "donor": [donors[i % 6] for i in range(60_000)],
        "cell_type": [cell_types[i % 5] for i in range(60_000)],
    }

    sccoda_with_intervals = {
        "caption": "Composition effects",
        "columns": [
            "Cell type",
            "Covariate",
            "Coefficient",
            "Credible interval lower",
            "Credible interval upper",
            "Reference cell type",
        ],
        "rows": [
            [
                f"Population_{i:02d}",
                "disease",
                round(-0.8 + 0.07 * i, 3),
                round(-1.1 + 0.07 * i, 3),
                round(-0.5 + 0.07 * i, 3),
                "Population_00",
            ]
            for i in range(24)
        ],
    }

    return {
        "nan_inf_rows": nan_inf_rows,
        "zero_q_de": zero_q_de_rows,
        "meta_k5": _meta_studies(5),
        "meta_k12": _meta_studies(12),
        "unsplit_cluster_de": unsplit_cluster_de,
        "velocity_missing_layers": velocity_missing_layers,
        "velocity_valid_layers": velocity_valid_layers,
        "many_categories_20": many_categories_20,
        "asymmetric_diverging": asymmetric_diverging,
        "large_scale_60k": large_scale_60k,
        "sccoda_with_intervals": sccoda_with_intervals,
    }


def _minimal_png_bytes(width: int = 8, height: int = 8) -> bytes:
    """Create a deterministic valid 8x8 RGBA PNG image."""
    raw_rows = b"".join(
        b"\x00" + bytes([0, 114, 178, 255] * width)
        for _ in range(height)
    )

    def _chunk(tag: bytes, data: bytes) -> bytes:
        crc = zlib.crc32(tag + data) & 0xFFFFFFFF
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", crc)

    ihdr = struct.pack(">IIBBBBB", width, height, 8, 6, 0, 0, 0)
    idat = zlib.compress(raw_rows)
    return b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", ihdr) + _chunk(b"IDAT", idat) + _chunk(b"IEND", b"")


def build_sidecar_and_parquet_fixture(tmp_path: Path) -> dict[str, Any]:
    """Write a synthetic DE Parquet table, matching JSON/Parquet sidecars, invalid variants, render report, and PNG."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    root = Path(tmp_path).resolve()
    root.mkdir(parents=True, exist_ok=True)

    columns = ["gene_symbol", "log2fc", "p_value", "q_value", "mean"]
    rows = [
        ["GENE1", 1.75, 0.0005, 0.005, 142.5],
        ["GENE2", -1.25, 0.0030, 0.015, 88.0],
        ["GENE3", 0.15, 0.6200, 0.780, 31.2],
        ["GENE4", None, None, None, 2.0],
    ]
    table = pa.table(
        {
            "gene_symbol": [r[0] for r in rows],
            "log2fc": pa.array([r[1] for r in rows], type=pa.float64()),
            "p_value": pa.array([r[2] for r in rows], type=pa.float64()),
            "q_value": pa.array([r[3] for r in rows], type=pa.float64()),
            "mean": pa.array([r[4] for r in rows], type=pa.float64()),
        }
    )
    de_parquet_path = root / "de_results.parquet"
    pq.write_table(table, de_parquet_path)
    source_table_sha256 = hashlib.sha256(de_parquet_path.read_bytes()).hexdigest()

    sidecar_payload = {
        "axis_labels": {"x": "Mean normalized expression", "y": "Log2 fold change"},
        "transformations": ["DESeq2 RLE size-factor normalization", "BH FDR adjustment"],
        "sample_count": 8,
        "donor_count": 4,
        "columns": columns,
        "rows": rows,
    }
    sidecar_json_path = root / "plot_sidecar.json"
    sidecar_json_path.write_text(json.dumps(sidecar_payload, allow_nan=False, indent=2), encoding="utf-8")

    # Parquet sidecar with devbench.plot_sidecar Arrow schema metadata
    meta = {k: v for k, v in sidecar_payload.items() if k not in {"columns", "rows"}}
    sidecar_pq_table = table.replace_schema_metadata(
        {b"devbench.plot_sidecar": json.dumps(meta, allow_nan=False).encode("utf-8")}
    )
    sidecar_parquet_path = root / "plot_sidecar.parquet"
    pq.write_table(sidecar_pq_table, sidecar_parquet_path)

    # Invalid sidecar variants (NaN and clinical token)
    invalid_nan_path = root / "invalid_nan_sidecar.json"
    invalid_nan_payload = deepcopy(sidecar_payload)
    invalid_nan_payload["rows"][0][1] = float("nan")
    invalid_nan_path.write_text(json.dumps(invalid_nan_payload, allow_nan=True), encoding="utf-8")

    invalid_clinical_path = root / "invalid_clinical_sidecar.json"
    invalid_clinical_payload = deepcopy(sidecar_payload)
    invalid_clinical_payload["columns"] = ["patient_mrn", "log2fc", "p_value", "q_value", "mean"]
    invalid_clinical_path.write_text(json.dumps(invalid_clinical_payload, allow_nan=False), encoding="utf-8")

    figure_png_bytes = _minimal_png_bytes(16, 16)
    figure_png_path = root / "figure.png"
    figure_png_path.write_bytes(figure_png_bytes)

    render_report = {
        "format": "devbench.figure-render-report/1",
        "plot": {
            "source_table_sha256": source_table_sha256,
            "figure_sha256": hashlib.sha256(figure_png_bytes).hexdigest(),
            "sidecar_sha256": hashlib.sha256(sidecar_json_path.read_bytes()).hexdigest(),
            "clinical_release_allowed": False,
        },
    }
    render_report_path = root / "render_report.json"
    render_report_path.write_text(json.dumps(render_report, allow_nan=False, indent=2), encoding="utf-8")

    return {
        "de_parquet_path": de_parquet_path,
        "source_table_sha256": source_table_sha256,
        "sidecar_json_path": sidecar_json_path,
        "sidecar_parquet_path": sidecar_parquet_path,
        "sidecar_payload": sidecar_payload,
        "invalid_nan_path": invalid_nan_path,
        "invalid_clinical_path": invalid_clinical_path,
        "figure_png_path": figure_png_path,
        "figure_png_bytes": figure_png_bytes,
        "render_report_path": render_report_path,
        "render_report": render_report,
    }


def build_private_clinical_fixture(
    tmp_path: Path,
    sentinel: str = "SENTINEL_PHI_DO_NOT_LEAK_9445",
) -> dict[str, Any]:
    """Write synthetic private/clinical CSV & JSON artifacts with clinical tokens and sentinels."""
    root = Path(tmp_path).resolve()
    root.mkdir(parents=True, exist_ok=True)

    clinical_csv = root / "clinical_cohort_observations.csv"
    clinical_csv.write_text(
        "sample_id,patientID,mrn,condition,diagnosis,gene_expr\n"
        f"S1,PT_{sentinel}_01,MRN_{sentinel}_01,case,stage_II,12.5\n"
        f"S2,PT_{sentinel}_02,MRN_{sentinel}_02,control,healthy,4.2\n",
        encoding="utf-8",
    )

    clinical_json = root / "patient_metadata.json"
    clinical_payload = {
        "data_classification": "clinical",
        "patientID": f"PT_{sentinel}",
        "mrn": f"MRN_{sentinel}",
        "diagnosis": f"DX_{sentinel}",
        "samples": [
            {"sample_id": "S1", "patientID": f"PT_{sentinel}_01", "mrn": f"MRN_{sentinel}_01"},
            {"sample_id": "S2", "patientID": f"PT_{sentinel}_02", "mrn": f"MRN_{sentinel}_02"},
        ],
    }
    clinical_json.write_text(json.dumps(clinical_payload, allow_nan=False, indent=2), encoding="utf-8")

    return {
        "root": root,
        "sentinel": sentinel,
        "clinical_csv": clinical_csv,
        "clinical_json": clinical_json,
        "clinical_columns": ("patientID", "mrn", "diagnosis"),
    }


def build_html_report_store(tmp_path: Path) -> Path:
    """Build synthetic checkpoint store with qc/metrics.csv, qc/external-reference.csv, and ctrl_graph/embedding.csv."""
    import pandas as pd

    from devbench.analysis.checkpoints import CheckpointStore, atomic_json, sha256

    root = Path(tmp_path).resolve() / "html_report_analysis"
    root.mkdir(parents=True, exist_ok=True)

    parameters = {
        "data_sha256": "a" * 64,
        "source_sha256": "b" * 64,
        "counts_layer": "counts",
        "batch_key": "batch",
        "min_genes": 3,
        "mad_limit": None,
        "max_mito_percent": None,
        "seed": 9445,
        "n_neighbors": 3,
        "resolution": 0.5,
    }
    identity = {
        "data_sha256": parameters["data_sha256"],
        "source_sha256": parameters["source_sha256"],
        "parameters": parameters,
        "packages": {},
        "python_minor": [3, 13],
    }
    atomic_json(root / "parameters.json", parameters)
    atomic_json(root / "checkpoint-identity.json", identity)

    store = CheckpointStore(root / "checkpoints", identity)
    cell_ids = ["c001", "c002", "c003", "c004", "c005", "c006"]
    metrics = pd.DataFrame(
        {
            "total_counts": [120.0, 240.0, 180.0, 310.0, 95.0, 60.0],
            "n_genes_by_counts": [40.0, 75.0, 55.0, 90.0, 32.0, 12.0],
            "log1p_total_counts": [4.79, 5.48, 5.19, 5.74, 4.56, 4.11],
            "log1p_n_genes_by_counts": [3.71, 4.33, 4.02, 4.51, 3.49, 2.56],
            "pct_counts_mt": [1.5, 3.2, 4.0, 2.1, 6.5, 18.0],
            "pct_counts_in_top_20_genes": [18.0, 21.0, 19.5, 17.0, 22.0, 35.0],
            "qc_pass": [True, True, True, True, True, False],
            "batch": ["B1", "B1", "B2", "B2", "B1", "B2"],
        },
        index=cell_ids,
    )
    reference = pd.DataFrame(
        {
            "total_counts": [120.0, 240.0, 180.0, 310.0, 95.0, 60.0],
            "n_genes_by_counts": [40.0, 75.0, 55.0, 90.0, 32.0, 12.0],
            "log1p_total_counts": [4.79, 5.48, 5.19, 5.74, 4.56, 4.11],
            "log1p_n_genes_by_counts": [3.71, 4.33, 4.02, 4.51, 3.49, 2.56],
            "pct_counts_mt": [1.5, 3.2, 4.0, 2.1, 6.5, 18.0],
            "pct_counts_in_top_20_genes": [18.0, 21.0, 19.5, 17.0, 22.0, 35.0],
            "celltypes": ["TypeA", "TypeA", "TypeB", "TypeB", "TypeA", "TypeB"],
            "conf_score": [0.92, 0.88, 0.76, 0.95, 0.81, 0.34],
        },
        index=cell_ids,
    )
    embedding = pd.DataFrame(
        {
            "UMAP_1": [0.5, 1.2, -1.0, -1.6, 0.9],
            "UMAP_2": [0.2, 0.8, -0.7, -1.1, 0.4],
            "batch": ["B1", "B1", "B2", "B2", "B1"],
            "leiden": ["0", "0", "1", "1", "0"],
        },
        index=cell_ids[:5],
    )

    for stage, files in {
        "qc": {"metrics.csv": metrics, "external-reference.csv": reference},
        "ctrl_graph": {"embedding.csv": embedding},
    }.items():
        folder = store.path(stage)
        folder.mkdir(parents=True, exist_ok=True)
        for fname, frame in files.items():
            frame.to_csv(folder / fname)
        atomic_json(
            folder / "receipt.json",
            {
                "format": "devbench.analysis.checkpoint/1",
                "stage": stage,
                "identity_sha256": store.identity,
                "dependencies": {},
                "artifacts": {fname: sha256(folder / fname) for fname in files},
                "measurement": {},
                "metadata": {},
            },
        )
    return root


def build_plotly_test_specs() -> dict[str, dict[str, Any]]:
    """Return Plotly figure specs covering modern 2D/statistical traces in strict-Plotly v4.3.0."""
    return {
        "scatter": {
            "data": [
                {
                    "type": "scatter",
                    "mode": "markers",
                    "name": "Group A",
                    "x": [0.0, 1.0, 2.0],
                    "y": [1.5, 2.5, 3.5],
                    "marker": {"color": "#0072B2", "size": 6, "opacity": 0.8},
                }
            ],
            "layout": {"title": {"text": "Scatter check"}, "xaxis": {"title": "X"}, "yaxis": {"title": "Y"}},
        },
        "scattergl": {
            "data": [
                {
                    "type": "scattergl",
                    "mode": "markers",
                    "name": "Large embedding",
                    "x": [0.1, 0.2, -0.3, 0.4],
                    "y": [0.5, -0.2, 0.1, -0.4],
                    "marker": {"color": "#E69F00", "size": 5, "opacity": 0.7},
                }
            ],
            "layout": {
                "title": {"text": "ScatterGL embedding"},
                "xaxis": {"title": "UMAP 1"},
                "yaxis": {"title": "UMAP 2", "scaleanchor": "x", "scaleratio": 1},
            },
        },
        "bar": {
            "data": [
                {
                    "type": "bar",
                    "name": "Retention",
                    "x": ["Donor 1", "Donor 2", "Donor 3"],
                    "y": [82.5, 91.0, 76.2],
                    "marker": {"color": "#009E73"},
                }
            ],
            "layout": {"title": {"text": "Bar check"}, "yaxis": {"range": [0, 100]}},
        },
        "box": {
            "data": [
                {
                    "type": "box",
                    "name": "Control",
                    "y": [1.2, 1.5, 1.8, 2.1, 2.4],
                    "marker": {"color": "#0072B2"},
                },
                {
                    "type": "box",
                    "name": "Treated",
                    "y": [2.2, 2.6, 2.9, 3.1, 3.5],
                    "marker": {"color": "#D55E00"},
                },
            ],
            "layout": {"title": {"text": "Box distribution"}, "yaxis": {"title": "Expression"}},
        },
        "violin": {
            "data": [
                {
                    "type": "violin",
                    "name": "Cluster 0",
                    "y": [0.5, 1.1, 1.3, 1.6, 2.0, 2.2],
                    "box": {"visible": True},
                    "marker": {"color": "#56B4E9"},
                }
            ],
            "layout": {"title": {"text": "Violin distribution"}, "yaxis": {"title": "Log1p counts"}},
        },
        "heatmap": {
            "data": [
                {
                    "type": "heatmap",
                    "x": ["S1", "S2", "S3"],
                    "y": ["GeneA", "GeneB"],
                    "z": [[-1.5, 0.0, 1.5], [0.5, -0.5, 0.2]],
                    "colorscale": "RdBu",
                    "zmid": 0,
                    "zmin": -1.5,
                    "zmax": 1.5,
                }
            ],
            "layout": {"title": {"text": "Diverging zmid=0 heatmap"}},
        },
        "histogram": {
            "data": [
                {
                    "type": "histogram",
                    "name": "P-value distribution",
                    "x": [0.01, 0.03, 0.12, 0.34, 0.56, 0.78, 0.91],
                    "marker": {"color": "#0072B2"},
                }
            ],
            "layout": {"title": {"text": "Histogram"}, "xaxis": {"title": "p-value"}, "yaxis": {"title": "Count"}},
        },
        "histogram2d": {
            "data": [
                {
                    "type": "histogram2d",
                    "x": [0.1, 0.2, 0.3, 1.1, 1.2, 1.3],
                    "y": [0.2, 0.3, 0.4, 1.4, 1.5, 1.6],
                    "colorscale": "Viridis",
                }
            ],
            "layout": {"title": {"text": "2D Density Histogram"}},
        },
        "contour": {
            "data": [
                {
                    "type": "contour",
                    "z": [[1.0, 2.0, 1.0], [2.0, 4.0, 2.0], [1.0, 2.0, 1.0]],
                    "colorscale": "Viridis",
                }
            ],
            "layout": {"title": {"text": "Contour density"}},
        },
        "sankey": {
            "data": [
                {
                    "type": "sankey",
                    "node": {"label": ["Macrophage", "TGFB1", "TGFBR1", "Fibroblast"]},
                    "link": {"source": [0, 1, 2], "target": [1, 2, 3], "value": [0.8, 0.8, 0.8]},
                }
            ],
            "layout": {"title": {"text": "Ligand-Receptor Sankey"}},
        },
        "scatter_error_y_equal_aspect": {
            "data": [
                {
                    "type": "scatter",
                    "mode": "markers",
                    "name": "Effect + 95% CI",
                    "x": [0.45, -0.32, 0.78],
                    "y": ["CellType_A", "CellType_B", "CellType_C"],
                    "error_x": {"type": "data", "array": [0.18, 0.21, 0.24], "visible": True},
                    "error_y": {"type": "data", "array": [0.0, 0.0, 0.0], "visible": False},
                    "marker": {"color": "#0072B2", "size": 8},
                }
            ],
            "layout": {
                "title": {"text": "Effect intervals with annotations"},
                "xaxis": {"title": "Effect", "zeroline": True},
                "yaxis": {"title": "Population", "scaleanchor": "x", "scaleratio": 1},
                "annotations": [
                    {"x": 0.45, "y": "CellType_A", "text": "Ref: CellType_0", "showarrow": False}
                ],
            },
        },
    }
