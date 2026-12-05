"""Host-side enriched plot_sidecar builders and deterministic static figure emission."""

from __future__ import annotations

import csv
import math
from pathlib import Path
from typing import Any, TypeGuard

import pyarrow.parquet as pq

from devbench.analysis.scientific_plot_artifacts import (
    render_facet_grid,
    render_scientific_plot,
)
from devbench.analysis.scientific_plot_contract import (
    interval_marks,
    line_mark,
    panel,
    point_marks,
    validate_workspace,
)
from devbench.analysis.scientific_plot_contract import (
    row as plot_row,
)
from devbench.analysis.sidecar_chart_marks import panel_geometry
from devbench.analysis.sidecar_charts import (
    chart_from_sidecar,
    volcano_axis_labels,
    volcano_result_fields,
)
from devbench.core._files import hash_bounded_file, read_bounded_json
from devbench.core._hashing import contract_json_bytes

from ._sources import clinical
from .plot_sidecars import verify_plot_sidecar

_MAX_SIDECAR_ROWS = 4096
_MAX_FILE = 64 * 1024**2

_QUANTITIES = {
    "value",
    "mean",
    "median",
    "count",
    "fraction",
    "percent",
    "percentage",
    "effect",
    "estimate",
    "score",
    "frequency",
    "x",
    "y",
    "log2fc",
    "p_value",
    "q_value",
    "lower",
    "upper",
    "n",
    "total",
}
_UNCERTAINTY_CANDIDATES = (
    "lower",
    "upper",
    "ci_low",
    "ci_high",
    "se",
    "standard_error",
)
_FORBIDDEN_COLS = {"cell_id", "barcode", "raw_counts", "feature_id", "ensembl_id"}

# (plot_kind, capability_id, chart_type, title, subtitle,
#  epistemic_status, color_encoding, layer_or_unit)
_KERNEL_META: dict[str, tuple[str, str, str, str, str, str, str, str]] = {
    "matrix_audit": (
        "qc_matrix_audit",
        "matrix_audit",
        "bar",
        "Matrix Structural Audit",
        "Observed features and observation dimensions",
        "descriptive",
        "metric",
        "counts",
    ),
    "nfcore_rnaseq": (
        "upstream_rnaseq_qc",
        "nfcore_rnaseq",
        "bar",
        "nf-core/rnaseq Custody Summary",
        "Sample quantification and forensic status",
        "descriptive",
        "sample_id",
        "raw_reads",
    ),
    "nfcore_scrnaseq": (
        "upstream_scrnaseq_qc",
        "nfcore_scrnaseq",
        "bar",
        "nf-core/scrnaseq Capture Summary",
        "Capture droplet and count tier custody",
        "descriptive",
        "sample_id",
        "raw_reads",
    ),
    "soma_slice": (
        "soma_slice_summary",
        "soma_slice",
        "bar",
        "TileDB-SOMA Slice Summary",
        "Bounded observation and variable slice counts",
        "descriptive",
        "metric",
        "observations",
    ),
    "donor_forensics": (
        "donor_forensics",
        "donor_forensics",
        "scatter",
        "Donor Identity Forensics",
        "Cross-sample genotype/expression concordance",
        "descriptive",
        "status",
        "donor",
    ),
    "snrna_droplet_qc": (
        "snrna_droplet_qc",
        "snrna_droplet_qc",
        "scatter",
        "Droplet & Nucleus QC",
        "Library size, detected features, and nuclear fraction",
        "descriptive",
        "status",
        "droplet",
    ),
    "scrna_ambient_decontamination": (
        "ambient_decontamination",
        "scrna_ambient_decontamination",
        "scatter",
        "Ambient RNA Decontamination",
        "Raw vs ambient-adjusted expression shifts",
        "exploratory",
        "regime",
        "ambient_adjusted_counts",
    ),
    "scrna_doublets": (
        "doublet_diagnostics",
        "scrna_doublets",
        "scatter",
        "Doublet Scoring Diagnostics",
        "Per-batch doublet score and rate summary",
        "descriptive",
        "batch",
        "cell",
    ),
    "bulk_de": (
        "bulk_volcano",
        "bulk_de",
        "scatter",
        "Bulk Differential Expression (COUNT-1)",
        "Effect vs significance across tested gene family",
        "descriptive",
        "estimate_status",
        "donor",
    ),
    "bulk_continuous_contrast": (
        "bulk_volcano",
        "bulk_continuous_contrast",
        "scatter",
        "Bulk Continuous Contrast",
        "Effect vs significance on normalized scale",
        "descriptive",
        "estimate_status",
        "donor",
    ),
    "scrna_pseudobulk_dreamlet": (
        "pseudobulk_volcano",
        "scrna_pseudobulk_dreamlet",
        "scatter",
        "Pseudobulk DE (dreamlet)",
        "Donor-level pseudobulk effect and uncertainty",
        "descriptive",
        "estimate_status",
        "donor",
    ),
    "scrna_nebula_glmm": (
        "pseudobulk_glmm",
        "scrna_nebula_glmm",
        "scatter",
        "Pseudobulk GLMM (NEBULA)",
        "Donor-level mixed-model effect and uncertainty",
        "descriptive",
        "estimate_status",
        "donor",
    ),
    "scrna_lemur_de": (
        "lemur_latent_de",
        "scrna_lemur_de",
        "scatter",
        "Latent Multi-Condition DE (LEMUR)",
        "Donor-replicated latent contrast effect",
        "descriptive",
        "estimate_status",
        "donor",
    ),
    "scrna_integrate_qualified": (
        "integration_benchmark",
        "scrna_integrate_qualified",
        "scatter",
        "Integration Benchmark (scib-metrics)",
        "Bio-conservation vs batch-correction summary",
        "exploratory",
        "method",
        "integrated_latent",
    ),
    "scrna_cross_species_integrate": (
        "cross_species_integration",
        "scrna_cross_species_integrate",
        "scatter",
        "Cross-Species Integration",
        "Homology-constrained alignment diagnostics",
        "exploratory",
        "method",
        "integrated_latent",
    ),
    "scrna_annotate_cells": (
        "celltype_annotation",
        "scrna_annotate_cells",
        "bar",
        "Reference Cell-Type Annotation",
        "Assigned cell-type counts and confidence",
        "exploratory",
        "cell_type",
        "cell",
    ),
    "scrna_clusterde": (
        "clusterde_markers",
        "scrna_clusterde",
        "scatter",
        "Post-Clustering Markers (ClusterDE)",
        "Anti-circular null-calibrated marker scores",
        "exploratory",
        "status",
        "cell",
    ),
    "scrna_cadet": (
        "cadet_markers",
        "scrna_cadet",
        "scatter",
        "Post-Clustering Markers (CADET)",
        "Selective marker diagnostics",
        "exploratory",
        "status",
        "cell",
    ),
    "scrna_nb_countsplit": (
        "nb_countsplit_diagnostics",
        "scrna_nb_countsplit",
        "scatter",
        "NB Count-Splitting Diagnostics",
        "Split clustering vs inference count summary",
        "exploratory",
        "split",
        "count_1_counts",
    ),
    "scrna_milo_da": (
        "milo_beeswarm",
        "scrna_milo_da",
        "scatter",
        "Neighborhood Differential Abundance (Milo)",
        "Neighborhood logFC vs spatial FDR",
        "exploratory",
        "cell_type",
        "neighborhood",
    ),
    "scrna_milode": (
        "milode_differential",
        "scrna_milode",
        "scatter",
        "Neighborhood Differential Expression (miloDE)",
        "Neighborhood-level effect and FDR",
        "exploratory",
        "neighborhood",
        "neighborhood",
    ),
    "scrna_sccoda": (
        "sccoda_effects",
        "scrna_sccoda",
        "interval",
        "Compositional Effects (scCODA)",
        "Posterior median and 95% credible intervals",
        "exploratory",
        "condition",
        "donor",
    ),
    "scrna_propeller": (
        "propeller_composition",
        "scrna_propeller",
        "scatter",
        "Donor Proportion Shifts (propeller)",
        "Transformed cell-type proportion test",
        "exploratory",
        "cell_type",
        "donor",
    ),
    "bulk_dtu": (
        "dtu_switching",
        "bulk_dtu",
        "scatter",
        "Differential Transcript Usage",
        "Gene-level DTU significance and donor leverage",
        "exploratory",
        "status",
        "donor",
    ),
    "bulk_splicing": (
        "splicing_dpsi",
        "bulk_splicing",
        "scatter",
        "Differential Splicing",
        "Intron-cluster / junction delta-PSI summary",
        "exploratory",
        "status",
        "donor",
    ),
    "longread_isoforms": (
        "longread_sqanti3",
        "longread_isoforms",
        "bar",
        "Long-Read Isoform Classification (SQANTI3)",
        "FSM/ISM/NIC/NNC structural category counts",
        "exploratory",
        "category",
        "transcript",
    ),
    "bulk_deconvolution": (
        "deconvolution_diagnostics",
        "bulk_deconvolution",
        "bar",
        "Bulk Deconvolution Proportions",
        "Reference-conditioned cell-type proportions",
        "exploratory",
        "cell_type",
        "sample",
    ),
    "rna_pathway_camera": (
        "pathway_camera",
        "rna_pathway_camera",
        "scatter",
        "Competitive Gene Set Test (CAMERA)",
        "Gene-set score vs BH-adjusted q-value",
        "descriptive",
        "direction",
        "gene_set",
    ),
    "rna_decoupler_consensus": (
        "decoupler_activity",
        "rna_decoupler_consensus",
        "bar",
        "Consensus Pathway/TF Activity (decoupleR)",
        "TF/pathway activity score vs q-value",
        "descriptive",
        "source",
        "gene_set",
    ),
    "rna_scenic_plus": (
        "scenic_regulons",
        "rna_scenic_plus",
        "bar",
        "Associative Enhancer-Driven GRN (SCENIC+)",
        "Region-gene importance (associative only)",
        "exploratory",
        "tf",
        "regulon",
    ),
    "network_regulon_enrichment": (
        "regulon_ora",
        "network_regulon_enrichment",
        "scatter",
        "Curated Regulon Enrichment (ORA)",
        "Tested-universe enrichment (associative only)",
        "descriptive",
        "set_id",
        "regulon",
    ),
    "network_motif_enrichment": (
        "motif_ora",
        "network_motif_enrichment",
        "scatter",
        "Motif-Hit Enrichment (ORA)",
        "Tested-universe motif enrichment (associative only)",
        "descriptive",
        "set_id",
        "motif",
    ),
    "fit_donor_trajectory": (
        "donor_trajectory",
        "fit_donor_trajectory",
        "scatter",
        "Donor-Aware Trajectory Dynamics",
        "Gene dynamics across inferred pseudotime",
        "descriptive",
        "test",
        "donor",
    ),
    "scrna_cellrank2": (
        "cellrank2_fate",
        "scrna_cellrank2",
        "bar",
        "CellRank 2 Fate Probabilities",
        "Within-donor mean fate probability",
        "exploratory",
        "fate",
        "donor",
    ),
    "scrna_palantir": (
        "palantir_fate",
        "scrna_palantir",
        "bar",
        "Palantir Fate Probabilities",
        "Within-donor mean branch probability",
        "exploratory",
        "fate",
        "donor",
    ),
    "scrna_lamian": (
        "lamian_trajectory",
        "scrna_lamian",
        "scatter",
        "Lamian Trajectory Differential Test",
        "Donor-replicated trajectory gene test",
        "exploratory",
        "test",
        "donor",
    ),
    "scrna_condiments": (
        "condiments_trajectory",
        "scrna_condiments",
        "scatter",
        "condiments Trajectory Balance/Progression",
        "Condition progression and differential test",
        "exploratory",
        "test",
        "cell",
    ),
    "scrna_tradeseq": (
        "tradeseq_dynamics",
        "scrna_tradeseq",
        "scatter",
        "tradeSeq Gene Dynamics",
        "Condition-associated smoothed expression test",
        "exploratory",
        "test",
        "gene",
    ),
    "spatial_svg": (
        "spatial_svg_comparison",
        "spatial_svg",
        "scatter",
        "Spatially Variable Genes (SPARK-X / nnSVG)",
        "Unadjusted vs depth-conditioned spatial significance",
        "exploratory",
        "track",
        "spot",
    ),
    "spatial_banksy": (
        "spatial_banksy_domains",
        "spatial_banksy",
        "scatter",
        "BANKSY Spatial Domain Segmentation",
        "Spatial domain assignment and group comparison",
        "exploratory",
        "domain",
        "spot",
    ),
    "spatial_tissue_graph": (
        "spatial_tissue_graph",
        "spatial_tissue_graph",
        "scatter",
        "Spatial Tissue Neighborhood Graph",
        "Tissue coordinate graph degree and edge distances",
        "exploratory",
        "graph",
        "spot",
    ),
    "spatial_deconvolution": (
        "spatial_deconvolution",
        "spatial_deconvolution",
        "bar",
        "Spatial Spot Deconvolution",
        "Estimated cell-type composition across spots",
        "exploratory",
        "method",
        "spot",
    ),
    "spatial_giotto": (
        "spatial_giotto_domains",
        "spatial_giotto",
        "scatter",
        "Giotto Spatial Analysis",
        "Polygon-aware spatial domain and enrichment summary",
        "exploratory",
        "domain",
        "spot",
    ),
    "scrna_ccc_liana": (
        "ccc_dotplot",
        "scrna_ccc_liana",
        "scatter",
        "Cell-Cell Communication (LIANA+)",
        "Sender-receiver ligand-receptor magnitude (associative)",
        "exploratory",
        "sender",
        "donor",
    ),
    "scrna_multinichenet": (
        "ccc_network",
        "scrna_multinichenet",
        "scatter",
        "MultiNicheNet Prioritization",
        "Sender-receiver ligand-receptor-target score (associative)",
        "exploratory",
        "sender",
        "donor",
    ),
    "scrna_sceptre": (
        "sceptre_qq_discovery",
        "scrna_sceptre",
        "scatter",
        "Perturbation Screen (SCEPTRE)",
        "Perturbation effect vs BH q-value (NTC-calibrated)",
        "exploratory",
        "role",
        "guide_target",
    ),
    "scrna_mixscape": (
        "mixscape_perturbation",
        "scrna_mixscape",
        "bar",
        "Perturbation Classification (Mixscape)",
        "Perturbed vs non-perturbed cell classification counts",
        "exploratory",
        "classification",
        "donor",
    ),
    "scrna_cinema_ot": (
        "cinema_ot_shift",
        "scrna_cinema_ot",
        "scatter",
        "Optimal-Transport Perturbation Shift (CINEMA-OT)",
        "Treatment response effect across targets",
        "exploratory",
        "target",
        "donor",
    ),
    "tensorqtl": (
        "eqtl_manhattan",
        "tensorqtl",
        "scatter",
        "cis/trans-eQTL Mapping (tensorQTL)",
        "Lead variant-gene association significance",
        "exploratory",
        "mode",
        "donor",
    ),
    "ase_wasp2": (
        "ase_allelic_bias",
        "ase_wasp2",
        "scatter",
        "Allele-Specific Expression (WASP2)",
        "Allelic imbalance and reference-bias control",
        "exploratory",
        "mapping_bias_control",
        "donor",
    ),
    "somatic_rna": (
        "somatic_rna_variants",
        "somatic_rna",
        "scatter",
        "Somatic RNA Variant / CNV Summary",
        "Matched-normal-gated somatic RNA calls",
        "exploratory",
        "kind",
        "sample",
    ),
    "phenotype_prediction": (
        "prediction_roc_pr",
        "phenotype_prediction",
        "bar",
        "Phenotype Prediction & Calibration",
        "Nested-CV out-of-fold discrimination and calibration",
        "exploratory",
        "metric",
        "donor",
    ),
    "multimodal_integration": (
        "multimodal_latent",
        "multimodal_integration",
        "scatter",
        "Multimodal Joint Integration",
        "RNA+ADT/ATAC latent and modality diagnostics",
        "exploratory",
        "modality",
        "cell",
    ),
    "repertoire_expansion": (
        "repertoire_clonality",
        "repertoire_expansion",
        "bar",
        "Immune Repertoire Expansion (Scirpy)",
        "Donor-level clonal expansion and diversity",
        "exploratory",
        "contrast",
        "donor",
    ),
    "cohort_meta": (
        "meta_forest",
        "cohort_meta",
        "interval",
        "Cross-Cohort Random-Effects Meta-Analysis",
        "Pooled effect, 95% CI, and heterogeneity",
        "exploratory",
        "estimator",
        "study",
    ),
    "scrna_ccc": (
        "ccc_dotplot",
        "scrna_ccc",
        "scatter",
        "Cell-Cell Communication",
        "Associative sender-receiver signaling summary",
        "exploratory",
        "sender",
        "donor",
    ),
    "scrna_neighborhood_da": (
        "milo_beeswarm",
        "scrna_neighborhood_da",
        "scatter",
        "Neighborhood Differential Abundance",
        "Neighborhood logFC vs FDR",
        "exploratory",
        "neighborhood",
        "neighborhood",
    ),
    "spatial_pattern": (
        "spatial_svg_comparison",
        "spatial_pattern",
        "scatter",
        "Spatial Pattern Analysis",
        "Within-section spatial signal",
        "exploratory",
        "track",
        "spot",
    ),
    "perturbation_response": (
        "sceptre_qq_discovery",
        "perturbation_response",
        "scatter",
        "Perturbation Response",
        "Perturbation effect and significance",
        "exploratory",
        "target",
        "cell",
    ),
}
_TIER2_EXPLORATORY_META = (
    "tier2_exploratory",
    "tier2_exploratory",
    "scatter",
    "Exploratory Analysis Summary",
    "",
    "exploratory",
    "group",
    "derived_summary",
)


def _meta_for_kernel(kernel_id: str, plan: dict | None = None) -> dict[str, Any]:
    default = (
        _TIER2_EXPLORATORY_META
        if kernel_id == "tier2_exploratory"
        else (
            f"{kernel_id}_summary",
            kernel_id,
            "scatter",
            f"{kernel_id} Summary",
            "Bounded Tier 1 L1 execution summary",
            "exploratory",
            "group",
            "derived_summary",
        )
    )
    plot_kind, cap_id, chart_type, title, subtitle, epistemic, color_enc, unit = (
        _KERNEL_META.get(kernel_id, default)
    )
    if plan and (
        plan.get("epistemic_purpose") == "exploratory" or plan.get("exploratory_only")
    ):
        if epistemic != "descriptive":
            epistemic = "exploratory"
    return {
        "plot_kind": plot_kind,
        "capability_id": cap_id,
        "chart_type": chart_type,
        "title": title,
        "subtitle": subtitle,
        "epistemic_status": epistemic,
        "evidence_level": "L1",
        "color_encoding": color_enc,
        "layer_or_unit": unit,
        "clinical_release_allowed": False,
    }


def _safe_str(value: Any, limit: int = 128) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned or len(cleaned) > limit or clinical(cleaned):
        return None
    return cleaned


def _reference_group(plan: dict | None) -> str | None:
    if not isinstance(plan, dict):
        return None
    params = (plan.get("kernel") or {}).get("parameters") or {}
    for key in ("denominator", "reference", "baseline_condition"):
        val = _safe_str(params.get(key))
        if val is not None:
            return val
    return None


def enrich_sidecar(
    sidecar: dict[str, Any],
    kernel_id: str,
    *,
    plan: dict | None = None,
    tested_universe_size: int | None = None,
) -> dict[str, Any]:
    """Attach M3 plot/epistemic metadata to a sidecar without mutating base values."""
    enriched = dict(sidecar)
    meta = _meta_for_kernel(kernel_id, plan=plan)
    for key, val in meta.items():
        if key not in enriched and not (key == "subtitle" and val == ""):
            enriched[key] = val
    enriched["clinical_release_allowed"] = False
    cols = enriched.get("columns") or []
    if "uncertainty_columns" not in enriched:
        enriched["uncertainty_columns"] = [
            c for c in cols if c in _UNCERTAINTY_CANDIDATES
        ]
    if "reference_group" not in enriched:
        ref = _reference_group(plan)
        if ref is not None:
            enriched["reference_group"] = ref
    if "tested_universe_size" not in enriched:
        if (
            isinstance(tested_universe_size, int)
            and not isinstance(tested_universe_size, bool)
            and tested_universe_size >= 0
        ):
            enriched["tested_universe_size"] = tested_universe_size
        elif isinstance(enriched.get("rows"), list):
            enriched["tested_universe_size"] = len(enriched["rows"])
    return enriched


def _finite_or_none(value: Any) -> int | float | None:
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, (int, float)):
        return value if math.isfinite(float(value)) else None
    return None


def _safe_col_name(name: str, fallback: str) -> str:
    cleaned = str(name).strip()[:120]
    if not cleaned or cleaned.casefold() in _FORBIDDEN_COLS or clinical(cleaned):
        return fallback
    return cleaned


def _bulk_sidecar(
    kernel_id: str,
    files: dict,
    metrics: dict | None,
    plan: dict | None,
    extra: dict | None,
) -> dict[str, Any]:
    stats_path = Path(files["statistics"]["path"])
    cols = ["gene_id", "estimate_status", "effect", "p_value", "q_value"]
    with stats_path.open("rb") as stream:
        pf = pq.ParquetFile(
            stream,
            thrift_string_size_limit=65536,
            thrift_container_size_limit=16384,
            arrow_extensions_enabled=False,
        )
        batch = next(pf.iter_batches(batch_size=_MAX_SIDECAR_ROWS, columns=cols), None)
        rows = (
            [
                [
                    _finite_or_none(r[c])
                    if c in {"effect", "p_value", "q_value"}
                    else r[c]
                    for c in cols
                ]
                for r in batch.to_pylist()
            ]
            if batch is not None
            else []
        )
    if not rows:
        rows = [["no_features", "filtered", None, None, None]]
    sample_count = int((extra or {}).get("sample_count", 0))
    donor_count = int((extra or {}).get("donor_count", 0))
    if donor_count > sample_count:
        donor_count = sample_count
    tested = (metrics or {}).get("tested")
    tx = (
        ["Negative-binomial / quasi-likelihood count fit", "Benjamini-Hochberg FDR"]
        if kernel_id == "bulk_de"
        else ["Normalized continuous contrast fit", "Benjamini-Hochberg FDR"]
    )
    return enrich_sidecar(
        {
            "axis_labels": {"x": "Effect (log2FC)", "y": "-log10(q_value)"},
            "transformations": tx,
            "sample_count": max(0, sample_count),
            "donor_count": max(0, donor_count),
            "columns": cols,
            "rows": rows[:_MAX_SIDECAR_ROWS],
        },
        kernel_id,
        plan=plan,
        tested_universe_size=tested if isinstance(tested, int) else len(rows),
    )


def _matrix_audit_sidecar(files: dict, plan: dict | None) -> dict[str, Any]:
    summary = read_bounded_json(Path(files["summary"]["path"]), 65536)
    genes = int(summary.get("genes", 0))
    obs = int(summary.get("observations", 0))
    return enrich_sidecar(
        {
            "axis_labels": {"x": "Matrix axis", "y": "Count"},
            "transformations": ["Structural matrix dimension audit"],
            "sample_count": max(0, obs),
            "donor_count": 0,
            "columns": ["metric", "count"],
            "rows": [["genes", max(0, genes)], ["observations", max(0, obs)]],
        },
        "matrix_audit",
        plan=plan,
        tested_universe_size=max(0, genes),
    )


def _result_columns(
    records: list[dict], preferred: tuple[str, ...], volcano: bool
) -> tuple[list[str], set[str]]:
    quantities = _QUANTITIES
    keys = list(records[0])
    if volcano:
        # A failed first fit can omit fields present on later fitted genes.
        keys = list(dict.fromkeys(k for record in records for k in record))
        roles = volcano_result_fields(keys)
        preferred = tuple(dict.fromkeys((*roles.values(), *preferred)))
        quantities = quantities | {
            name.casefold()
            for role, name in roles.items()
            if role in {"effect", "p", "q"}
        }
    cols = [
        k
        for k in preferred
        if k in keys and k.casefold() not in _FORBIDDEN_COLS and not clinical(k)
    ]
    if not any(c.casefold() in quantities for c in cols):
        extra = next(
            (k for k in keys if k.casefold() in quantities and not clinical(k)), None
        )
        if extra:
            cols.append(extra)
    return cols, quantities


def _extract_dict_rows(
    records: list[dict],
    preferred: tuple[str, ...],
    limit: int = _MAX_SIDECAR_ROWS,
    *,
    volcano: bool = False,
) -> tuple[list[str], list[list[Any]]] | None:
    records = records[:limit]
    if not records or not all(isinstance(r, dict) for r in records):
        return None
    cols, quantities = _result_columns(records, preferred, volcano)
    if not cols or not any(c.casefold() in quantities for c in cols):
        return None
    rows: list[list[Any]] = []
    measure_idx = [i for i, c in enumerate(cols) if c.casefold() in quantities]
    for rec in records:
        row: list[Any] = []
        valid = True
        for i, c in enumerate(cols):
            val = rec.get(c)
            if i in measure_idx:
                num = _finite_or_none(val)
                if (
                    val is not None
                    and num is None
                    and not isinstance(val, (int, float))
                ):
                    valid = False
                    break
                row.append(num)
            elif val is None or isinstance(val, (str, int, float, bool)):
                row.append(
                    val if not isinstance(val, float) or math.isfinite(val) else None
                )
            else:
                row.append(str(val)[:120])
        if valid:
            rows.append(row)
    return (cols, rows) if rows else None


_GENERIC_CONTAINER_KEYS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (
        "rows",
        (
            "gene_id",
            "feature_label",
            "set_id",
            "study_id",
            "category",
            "cell_type",
            "domain",
            "metric",
            "effect",
            "score",
            "estimate",
            "mean",
            "median",
            "value",
            "fraction",
            "count",
            "p_value",
            "q_value",
            "lower",
            "upper",
            "se",
        ),
    ),
    (
        "results",
        (
            "gene_id",
            "set_id",
            "transcript_id",
            "isoform_id",
            "category",
            "metric",
            "effect",
            "score",
            "value",
            "p_value",
            "q_value",
        ),
    ),
    ("genes", ("gene_id", "gene_p", "gene_q", "p_value", "q_value", "effect", "score")),
    (
        "samples",
        ("sample_id", "status", "rmse", "reconstruction_rmse", "value", "count"),
    ),
    (
        "effects",
        (
            "cell_type",
            "condition",
            "study_id",
            "effect",
            "posterior_median",
            "estimate",
            "lower",
            "upper",
            "ci_low",
            "ci_high",
            "p_value",
            "q_value",
        ),
    ),
    (
        "group_fit",
        (
            "domain",
            "cell_type",
            "group",
            "effect",
            "estimate",
            "p",
            "q",
            "p_value",
            "q_value",
        ),
    ),
    ("captures", ("sample", "sample_id", "capture", "count", "n", "value")),
    ("forensics", ("sample", "status", "value", "count")),
)

_SKIPPED_FLAT_KEYS = frozenset(
    {
        "clinical_release_allowed",
        "request_sha256",
        "receipt_sha256",
        "specification_sha256",
    }
)


def _normalize_generic_item(item: dict[str, Any]) -> dict[str, Any]:
    mapped = dict(item)
    for target, src in (
        ("p_value", "p"),
        ("q_value", "q"),
        ("p_value", "gene_p"),
        ("q_value", "gene_q"),
        ("value", "rmse"),
        ("value", "reconstruction_rmse"),
    ):
        if target not in mapped and src in mapped:
            mapped[target] = mapped[src]
    props = mapped.get("proportions")
    if "fraction" not in mapped and isinstance(props, dict):
        first_k = next(iter(props), None)
        if first_k is not None:
            mapped["cell_type"] = str(first_k)
            mapped["fraction"] = props[first_k]
    return mapped


def _extract_container_rows(
    doc: dict[str, Any], *, volcano: bool = False
) -> tuple[list[str], list[list[Any]]] | None:
    for key, preferred in _GENERIC_CONTAINER_KEYS:
        val = doc.get(key)
        if isinstance(val, list) and val and isinstance(val[0], dict):
            normalized = [
                _normalize_generic_item(item) for item in val[:_MAX_SIDECAR_ROWS]
            ]
            extracted = _extract_dict_rows(normalized, preferred, volcano=volcano)
            if extracted:
                return extracted
    return None


def _extract_spatial_svg_rows(
    doc: dict[str, Any],
) -> tuple[list[str], list[list[Any]]] | None:
    if doc.get("schema") != "devbench.spatial-svg/1":
        return None
    sections = doc.get("sections")
    if not isinstance(sections, list):
        return None
    svg_rows = []
    for sec in sections:
        sec_id = str(sec.get("section_id", "section"))
        for track in ("sparkx_depth_conditioned", "sparkx_unadjusted", "nnsvg"):
            entries = sec.get(track)
            if not isinstance(entries, dict):
                continue
            for gene, stat in entries.items():
                if isinstance(stat, dict):
                    svg_rows.append(
                        [
                            sec_id,
                            track,
                            str(gene),
                            _finite_or_none(stat.get("p_value")),
                            _finite_or_none(stat.get("q_value")),
                        ]
                    )
    if not svg_rows:
        return None
    return (
        ["section_id", "track", "gene_symbol", "p_value", "q_value"],
        svg_rows[:_MAX_SIDECAR_ROWS],
    )


def _extract_deconv_proportion_rows(
    doc: dict[str, Any],
) -> tuple[list[str], list[list[Any]]] | None:
    samples = doc.get("samples")
    if not (isinstance(samples, list) and samples and isinstance(samples[0], dict)):
        return None
    prop_rows = []
    for sample in samples:
        sid = str(sample.get("sample_id", "sample"))
        props = sample.get("proportions")
        if not isinstance(props, dict):
            continue
        for ctype, frac in props.items():
            num = _finite_or_none(frac)
            if num is not None:
                prop_rows.append([sid, str(ctype), num])
    if not prop_rows:
        return None
    return ["sample_id", "cell_type", "fraction"], prop_rows[:_MAX_SIDECAR_ROWS]


def _extract_metrics_rows(
    doc: dict[str, Any],
) -> tuple[list[str], list[list[Any]]] | None:
    metrics = doc.get("metrics")
    if not isinstance(metrics, dict):
        return None
    m_rows = []
    for k, v in metrics.items():
        num = _finite_or_none(v)
        if num is not None and not clinical(str(k)):
            m_rows.append([str(k), num])
    return (["metric", "value"], m_rows[:_MAX_SIDECAR_ROWS]) if m_rows else None


def _flat_number(value: Any) -> int | float | None:
    if (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(float(value))
    ):
        return float(value) if isinstance(value, float) else int(value)
    return None


def _append_nested_flat_rows(
    flat_rows: list[list[Any]], prefix: str, mapping: dict[Any, Any]
) -> None:
    for sk, sv in mapping.items():
        sub_num = _flat_number(sv)
        if sub_num is None:
            continue
        label = f"{prefix}.{sk}"
        if not clinical(label):
            flat_rows.append([label[:120], sub_num])


def _extract_flat_numeric_rows(
    doc: dict[str, Any], extra_metrics: dict | None = None
) -> tuple[list[str], list[list[Any]]] | None:
    flat_rows: list[list[Any]] = []
    for k, v in doc.items():
        if k in _SKIPPED_FLAT_KEYS:
            continue
        num = _flat_number(v)
        if num is not None and not clinical(str(k)):
            flat_rows.append([str(k), num])
        elif isinstance(v, dict):
            _append_nested_flat_rows(flat_rows, str(k), v)
    for k, v in (extra_metrics or {}).items():
        num = _flat_number(v)
        if num is not None and not clinical(str(k)):
            flat_rows.append([str(k), num])
    return (["metric", "value"], flat_rows[:_MAX_SIDECAR_ROWS]) if flat_rows else None


def _generic_json_rows(
    doc: dict[str, Any], *, extra_metrics: dict | None = None, volcano: bool = False
) -> tuple[list[str], list[list[Any]]]:
    for extracted in (
        _extract_container_rows(doc, volcano=volcano),
        _extract_spatial_svg_rows(doc),
        _extract_deconv_proportion_rows(doc),
        _extract_metrics_rows(doc),
        _extract_flat_numeric_rows(doc, extra_metrics),
    ):
        if extracted is not None:
            return extracted
    return ["metric", "count"], [["status_completed", 1]]


def _is_strict_int(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _counts_from_doc(
    doc: dict[str, Any], files: dict, extra: dict | None
) -> tuple[int, int]:
    sample_count = (extra or {}).get("sample_count")
    donor_count = (extra or {}).get("donor_count")
    if _is_strict_int(sample_count) and _is_strict_int(donor_count):
        return max(0, sample_count), max(0, min(donor_count, sample_count))
    if _is_strict_int(doc.get("sample_count")) and _is_strict_int(
        doc.get("donor_count")
    ):
        sc = max(0, doc["sample_count"])
        return sc, max(0, min(doc["donor_count"], sc))
    rep = doc.get("replication")
    if isinstance(rep, dict):
        spots = rep.get("n_spots", rep.get("n_samples", 0))
        donors = rep.get("n_donors", 0)
        if _is_strict_int(spots) and _is_strict_int(donors):
            sc = max(0, spots)
            return sc, max(0, min(donors, sc))
    for key in ("samples", "captures"):
        val = doc.get(key)
        if isinstance(val, list):
            sc = len(val)
            return sc, sc
    donors_by_type = doc.get("reference_donors_by_cell_type")
    if isinstance(donors_by_type, dict):
        d = sum(v for v in donors_by_type.values() if _is_strict_int(v))
        return d, d
    return 0, 0


def build_host_plot_sidecar(
    kernel_id: str,
    directory: Path,
    files: dict[str, dict],
    *,
    metrics: dict | None = None,
    plan: dict | None = None,
    extra: dict | None = None,
) -> Path:
    """Create and verify an enriched plot_sidecar.json from real kernel outputs."""
    if kernel_id in {"bulk_de", "bulk_continuous_contrast"}:
        side = _bulk_sidecar(kernel_id, files, metrics, plan, extra)
    elif kernel_id == "matrix_audit":
        side = _matrix_audit_sidecar(files, plan)
    else:
        from rna_kernels.m2_contract import B1_RESULT_MAX_BYTES, WAVE3_AXES

        doc: dict[str, Any] = {}
        for port in ("result", "custody", "summary"):
            if port in files and Path(files[port]["path"]).suffix == ".json":
                limit = (
                    B1_RESULT_MAX_BYTES
                    if port == "result" and WAVE3_AXES.get(kernel_id) == "B1"
                    else 16 * 1024**2
                )
                loaded = read_bounded_json(Path(files[port]["path"]), limit)
                if isinstance(loaded, dict):
                    doc = loaded
                    break
        meta = _meta_for_kernel(kernel_id, plan=plan)
        volcano = meta["plot_kind"].endswith("volcano")
        cols, rows = _generic_json_rows(doc, extra_metrics=metrics, volcano=volcano)
        sample_count, donor_count = _counts_from_doc(doc, files, extra)
        x_label = _safe_col_name(cols[0], "feature")
        y_label = _safe_col_name(
            next((c for c in cols if c.casefold() in _QUANTITIES), cols[-1]),
            "value",
        )
        if volcano:
            roles = volcano_result_fields(cols)
            probability = roles.get("q") or roles.get("p")
            if roles.get("effect") and probability:
                x_label, y_label = volcano_axis_labels(
                    kernel_id, roles["effect"], probability
                )
        side = enrich_sidecar(
            {
                "axis_labels": {"x": x_label, "y": y_label},
                "transformations": [f"{meta['title']} ({kernel_id})"],
                "sample_count": sample_count,
                "donor_count": donor_count,
                "columns": cols,
                "rows": rows[:_MAX_SIDECAR_ROWS],
            },
            kernel_id,
            plan=plan,
            tested_universe_size=len(rows),
        )
    side_path = directory / "plot_sidecar.json"
    side_path.write_bytes(contract_json_bytes(side))
    verify_plot_sidecar(side_path, "json")
    return side_path


def _primary_source_table(files: dict[str, dict]) -> tuple[str, Path]:
    for port in ("statistics", "result", "custody", "summary", "plot_sidecar"):
        spec = files.get(port)
        if spec and spec.get("kind") in {"table", "plot_sidecar"}:
            return port, Path(spec["path"])
    for port, spec in files.items():
        if spec.get("kind") == "table" and port not in {
            "render_report",
            "figure_report",
            "replay",
        }:
            return port, Path(spec["path"])
    return "plot_sidecar", Path(files["plot_sidecar"]["path"])


_LEGACY_Y_CANDIDATES: tuple[str, ...] = (
    "y",
    "mean",
    "median",
    "value",
    "score",
    "estimate",
    "effect",
    "log2fc",
    "fraction",
    "percent",
    "percentage",
    "frequency",
    "count",
    "n",
    "total",
)

_LINE_GROUP_CANDIDATES: tuple[str, ...] = (
    "gene",
    "gene_symbol",
    "marker",
    "cell_type",
    "cluster",
    "program",
    "condition",
    "group",
    "track",
    "domain",
    "status",
    "batch",
    "mode",
    "role",
)

_SCATTER_GROUP_CANDIDATES: tuple[str, ...] = (
    "estimate_status",
    "status",
    "condition",
    "batch",
    "track",
    "domain",
    "cell_type",
    "direction",
    "role",
    "classification",
    "mode",
    "timepoint",
    "stage",
    "group",
    "gene",
    "gene_symbol",
    "marker",
    "cluster",
    "program",
)


def _col_idx(lower_cols: list[str], *candidates: str) -> int | None:
    for cand in candidates:
        if cand in lower_cols:
            return lower_cols.index(cand)
    return None


def _select_line_columns(
    lower_cols: list[str], rows_raw: list[list[Any]]
) -> tuple[int | None, int, int | None, int | None, list[str], dict[str, float]]:
    x_idx = _col_idx(lower_cols, "timepoint", "stage", "age", "pseudotime", "step", "x")
    if x_idx is None:
        x_idx = next(
            (i for i, c in enumerate(lower_cols) if c not in _QUANTITIES), None
        )
    y_idx = _col_idx(lower_cols, *_LEGACY_Y_CANDIDATES)
    if y_idx is None or y_idx == x_idx:
        y_idx = next(
            (i for i, c in enumerate(lower_cols) if c in _QUANTITIES and i != x_idx),
            0,
        )
    group_idx = next(
        (
            idx
            for cand in _LINE_GROUP_CANDIDATES
            if (idx := _col_idx(lower_cols, cand)) is not None
            and idx not in {x_idx, y_idx}
        ),
        None,
    )
    if group_idx is None:
        group_idx = next(
            (
                i
                for i, c in enumerate(lower_cols)
                if c not in _QUANTITIES and i not in {x_idx, y_idx}
            ),
            None,
        )
    label_idx = group_idx if group_idx is not None else x_idx
    x_categories: list[str] = []
    x_cat_map: dict[str, float] = {}
    if x_idx is not None and not all(
        raw[x_idx] is None or _finite_or_none(raw[x_idx]) is not None
        for raw in rows_raw
    ):
        for raw in rows_raw:
            cell = str(raw[x_idx]).strip()[:40] if raw[x_idx] is not None else ""
            cat = cell or "missing"
            if cat not in x_cat_map:
                x_cat_map[cat] = float(len(x_categories))
                x_categories.append(cat)
    return x_idx, y_idx, label_idx, group_idx, x_categories, x_cat_map


def _select_scatter_columns(
    lower_cols: list[str],
) -> tuple[int | None, int, int | None, int | None]:
    x_idx = _col_idx(
        lower_cols, "x", "log2fc", "effect", "estimate", "score", "mean", "median"
    )
    y_idx = _col_idx(
        lower_cols,
        "y",
        "q_value",
        "p_value",
        "fraction",
        "percent",
        "percentage",
        "frequency",
        "count",
        "value",
        "n",
        "total",
    )
    if y_idx is None:
        y_idx = next((i for i, c in enumerate(lower_cols) if c in _QUANTITIES), 0)
    if x_idx == y_idx:
        x_idx = None
    label_idx = next(
        (i for i, c in enumerate(lower_cols) if c not in _QUANTITIES), None
    )
    group_idx = _col_idx(lower_cols, *_SCATTER_GROUP_CANDIDATES)
    return x_idx, y_idx, label_idx, group_idx


def _legacy_x_value(
    raw: list[Any], idx: int, x_idx: int | None, x_cat_map: dict[str, float]
) -> int | float | None:
    if x_idx is None:
        return float(idx)
    if x_cat_map:
        cell = str(raw[x_idx]).strip()[:40] if raw[x_idx] is not None else ""
        return x_cat_map[cell or "missing"]
    return _finite_or_none(raw[x_idx])


def _legacy_y_value(
    y_raw: int | float | None, *, use_neg_log10: bool
) -> tuple[int | float | None, bool]:
    if not (use_neg_log10 and y_raw is not None):
        return y_raw, False
    if y_raw <= 0:
        return 300.0, True
    return -math.log10(max(float(y_raw), 1e-300)), False


def _build_legacy_plot_points(
    rows_raw: list[list[Any]],
    *,
    x_idx: int | None,
    y_idx: int,
    label_idx: int | None,
    group_idx: int | None,
    low_idx: int | None,
    high_idx: int | None,
    x_cat_map: dict[str, float],
    is_line: bool,
    use_neg_log10: bool,
) -> tuple[
    list[dict[str, Any]],
    dict[str, list[tuple[float, float, str]]],
    list[tuple[dict[str, Any], float, float]],
    int,
]:
    n_clipped = 0
    plot_rows: list[dict[str, Any]] = []
    intervals: list[tuple[dict[str, Any], float, float]] = []
    series_points: dict[str, list[tuple[float, float, str]]] = {}
    for idx, raw in enumerate(rows_raw):
        raw_label = raw[label_idx] if label_idx is not None else None
        identity = (
            str(raw_label)[:160] if raw_label is not None else ""
        ) or f"row-{idx}"
        if not identity.strip():
            identity = f"row-{idx}"
        raw_group = raw[group_idx] if group_idx is not None else None
        group = str(raw_group)[:40] if raw_group is not None else ""
        x_val = _legacy_x_value(raw, idx, x_idx, x_cat_map)
        y_val, clipped = _legacy_y_value(
            _finite_or_none(raw[y_idx]), use_neg_log10=use_neg_log10
        )
        n_clipped += int(clipped)
        key = f"r-{idx}"
        reason = (
            None
            if (x_val is not None and y_val is not None)
            else "non_estimable_or_missing"
        )
        r_obj = plot_row(
            identity,
            x=x_val,
            y=y_val,
            entity_kind="feature",
            group=group,
            reason=reason,
            key=key,
        )
        plot_rows.append(r_obj)
        if is_line and x_val is not None and y_val is not None:
            series_points.setdefault(group, []).append(
                (float(x_val), float(y_val), key)
            )
        if (
            x_val is not None
            and y_val is not None
            and low_idx is not None
            and high_idx is not None
        ):
            lo = _finite_or_none(raw[low_idx])
            hi = _finite_or_none(raw[high_idx])
            if lo is not None and hi is not None and lo <= hi:
                intervals.append((r_obj, float(lo), float(hi)))
    return plot_rows, series_points, intervals, n_clipped


def _build_legacy_marks(
    plot_rows: list[dict[str, Any]],
    series_points: dict[str, list[tuple[float, float, str]]],
    intervals: list[tuple[dict[str, Any], float, float]],
    *,
    is_line: bool,
    x_idx: int | None,
) -> list[dict[str, Any]]:
    marks = point_marks(plot_rows)
    if is_line:
        line_marks = [
            line_mark(
                [(px, py) for px, py, _ in ordered],
                keys=[pk for _, _, pk in ordered],
                group=grp,
            )
            for grp, pts in series_points.items()
            if len(ordered := sorted(pts, key=lambda item: item[0])) >= 2
        ]
        marks = line_marks + marks
    if intervals:
        orient = "vertical" if (is_line or x_idx is None) else "horizontal"
        iv_marks = [
            m
            for r_obj, lo, hi in intervals
            for m in interval_marks(
                r_obj["x"],
                r_obj["y"],
                lo,
                hi,
                keys=[r_obj["key"]],
                group=r_obj["group"],
                orientation=orient,
                point_radius=0.0,
            )
        ]
        marks = iv_marks + marks
    return marks


def _legacy_sidecar_geometry(sidecar: dict[str, Any]) -> tuple[list[dict], dict]:
    cols = sidecar["columns"]
    rows_raw = sidecar["rows"]
    lower_cols = [c.casefold() for c in cols]
    chart_type = str(sidecar.get("chart_type") or "").casefold().strip()
    is_line = chart_type == "line"
    if is_line:
        x_idx, y_idx, label_idx, group_idx, x_categories, x_cat_map = (
            _select_line_columns(lower_cols, rows_raw)
        )
    else:
        x_categories = []
        x_cat_map = {}
        x_idx, y_idx, label_idx, group_idx = _select_scatter_columns(lower_cols)
    low_idx = _col_idx(lower_cols, "lower", "ci_low")
    high_idx = _col_idx(lower_cols, "upper", "ci_high")
    use_neg_log10 = (
        not is_line
        and lower_cols[y_idx] in {"q_value", "p_value"}
        and x_idx is not None
    )
    plot_rows, series_points, intervals, n_clipped = _build_legacy_plot_points(
        rows_raw,
        x_idx=x_idx,
        y_idx=y_idx,
        label_idx=label_idx,
        group_idx=group_idx,
        low_idx=low_idx,
        high_idx=high_idx,
        x_cat_map=x_cat_map,
        is_line=is_line,
        use_neg_log10=use_neg_log10,
    )
    marks = _build_legacy_marks(
        plot_rows, series_points, intervals, is_line=is_line, x_idx=x_idx
    )

    axis_labels = sidecar["axis_labels"]
    x_text = str(axis_labels.get("x", cols[x_idx] if x_idx is not None else "Index"))[
        :80
    ]
    y_text = str(axis_labels.get("y", "-log10(q)" if use_neg_log10 else cols[y_idx]))[
        :80
    ]
    tx = (
        sidecar["transformations"][0][:80] if sidecar["transformations"] else "observed"
    )
    x_unit = (
        "category" if x_categories else ("index" if x_idx is None else "model_unit")
    )
    axes = {
        "x": {
            "label": x_text,
            "unit": x_unit,
            "transform": "identity" if (x_idx is None or x_categories) else tx,
        },
        "y": {
            "label": y_text,
            "unit": "-log10(q)" if use_neg_log10 else "value",
            "transform": "-log10" if use_neg_log10 else tx,
        },
    }
    n_failed = sum(1 for r in plot_rows if r["status"] == "excluded")
    panel_kwargs: dict[str, Any] = {
        "axes": axes,
        "marks": marks,
        "x_categories": x_categories,
        "n_failed": n_failed,
    }
    if n_clipped:
        panel_kwargs["clipping_disclosure"] = {
            "n_clipped": n_clipped,
            "floor": 1e-300,
            "note": (
                f"{n_clipped} zero probability values floored at 1e-300 "
                "for -log10 display"
            ),
        }
    return plot_rows, panel_kwargs


def _workspace_from_sidecar(
    kernel_id: str,
    sidecar: dict[str, Any],
    source_sha256: str,
    run_id: str,
    *,
    plan: dict | None = None,
    limitations: list[str] | None = None,
) -> dict[str, Any]:
    chart = chart_from_sidecar(sidecar)
    title = str(sidecar.get("title", f"{kernel_id} Summary"))[:120]
    if chart is None:
        plot_rows, panel_kwargs = _legacy_sidecar_geometry(sidecar)
        geometry = [(title, plot_rows, panel_kwargs)]
    else:
        transformations = sidecar.get("transformations") or []
        transform = str(transformations[0])[:80] if transformations else "observed"
        geometry = [
            (label or title, *panel_geometry(view, transform))
            for label, view in chart.panels()
        ]
    custody = {
        "limitations": [
            str(note)[:200]
            for note in (
                limitations
                or ["L1 execution evidence only; clinical_release_allowed = false."]
            )[:4]
        ],
        "epistemic_status": sidecar.get("epistemic_status", "descriptive"),
        "evidence_level": sidecar.get("evidence_level", "L1"),
        "biological_unit_count": sidecar.get("donor_count"),
        "observation_count": sidecar.get("sample_count"),
        "tested_universe_size": sidecar.get("tested_universe_size"),
        "reference_group": sidecar.get("reference_group"),
        "clinical_release_allowed": False,
    }
    panels = [
        panel(
            kernel_id,
            label,
            rows,
            panel_id=f"{kernel_id}_panel" + (f"_{i + 1}" if len(geometry) > 1 else ""),
            **options,
            **custody,
        )
        for i, (label, rows, options) in enumerate(geometry)
    ]
    source_kind = (
        "synthetic"
        if (plan or {}).get("data_classification") == "synthetic"
        else "retained"
    )
    workspace = {
        "format": "devbench.scientific-plot-workspace/1",
        "source": {
            "sha256": source_sha256,
            "run_id": str(run_id or "kernel-run"),
            "kind": source_kind,
        },
        "title": title,
        "panels": panels,
        "entities": [],
        "limitations": [
            "L1 execution evidence only; clinical_release_allowed = false."
        ],
    }
    validate_workspace(workspace)
    return workspace


def _sidecar_png(workspace: dict, sidecar: dict) -> bytes:
    panels = workspace["panels"]
    if len(panels) > 1:
        return render_facet_grid(workspace, sidecar.get("facet_scales", "shared"))
    return render_scientific_plot(
        workspace, {"panel_id": panels[0]["id"], "scope": "complete"}, format="png"
    )


def emit_kernel_figure_artifacts(
    kernel_id: str,
    directory: Path,
    files: dict[str, dict],
    *,
    run_id: str = "kernel-run",
    metrics: dict | None = None,
    plan: dict | None = None,
    extra: dict | None = None,
    tables: list[dict] | None = None,
    limitations: list[str] | None = None,
) -> tuple[dict[str, dict], list[dict]]:
    """Verify plot_sidecar.json and emit figure.png, render_report.json, and tables."""
    updated_files = dict(files)
    if "plot_sidecar" not in updated_files:
        side_path = build_host_plot_sidecar(
            kernel_id, directory, updated_files, metrics=metrics, plan=plan, extra=extra
        )
        updated_files["plot_sidecar"] = {
            "path": side_path,
            "kind": "plot_sidecar",
            "format": "json",
            "representation_class": "derived_summary",
        }
    else:
        side_path = Path(updated_files["plot_sidecar"]["path"])
        current = read_bounded_json(side_path, 4 * 1024**2)
        tested = (metrics or {}).get("tested")
        enriched = enrich_sidecar(
            current,
            kernel_id,
            plan=plan,
            tested_universe_size=tested if isinstance(tested, int) else None,
        )
        if enriched != current:
            side_path.write_bytes(contract_json_bytes(enriched))
        verify_plot_sidecar(side_path, "json")

    sidecar = read_bounded_json(side_path, 4 * 1024**2)
    _, source_table_path = _primary_source_table(updated_files)
    source_table_sha256 = hash_bounded_file(source_table_path, _MAX_FILE)
    sidecar_sha256 = hash_bounded_file(side_path, _MAX_FILE)

    workspace = _workspace_from_sidecar(
        kernel_id,
        sidecar,
        source_table_sha256,
        run_id,
        plan=plan,
        limitations=limitations,
    )
    png_bytes = _sidecar_png(workspace, sidecar)
    figure_path = directory / "figure.png"
    figure_path.write_bytes(png_bytes)
    image_sha256 = hash_bounded_file(figure_path, _MAX_FILE)

    render_report = {
        "format": "devbench.plot-render/1",
        "clinical_release_allowed": False,
        "plot": {
            "format": "devbench.plot-render/1",
            "status": "rendered",
            "source_table_sha256": source_table_sha256,
            "image_sha256": image_sha256,
            "data_sha256": sidecar_sha256,
            "clinical_release_allowed": False,
            "plot_state": {
                "rendered": True,
                "render_verified": True,
                "image_accessible": False,
                "scientific_assessment": "pending",
                "matched_threats": [],
                "reference_or_topology_validity_established_by_rendering": False,
            },
        },
    }
    report_path = directory / "render_report.json"
    report_path.write_bytes(contract_json_bytes(render_report))

    custody_flags: dict[str, Any] = {}
    ref_spec = updated_files.get("result") or updated_files.get("plot_sidecar") or {}
    for flag in (
        "exploratory_ceiling",
        "m4_exploratory_only",
        "velocity_derived",
        "failed_ntc_calibration",
    ):
        if flag in ref_spec:
            custody_flags[flag] = ref_spec[flag]

    updated_files["figure"] = {
        "path": figure_path,
        "kind": "figure",
        "format": "png",
        "representation_class": "derived_summary",
        "sidecar_port": "plot_sidecar",
        "_host_rendered": True,
        **custody_flags,
    }
    updated_files["render_report"] = {
        "path": report_path,
        "kind": "table",
        "format": "json",
        "representation_class": "derived_summary",
        "_host_rendered": True,
        **custody_flags,
    }

    existing_tables = list(tables or [])
    existing_tables.append(_summary_table(sidecar))
    return updated_files, existing_tables


def _summary_table(sidecar: dict[str, Any]) -> dict[str, Any]:
    return {
        "caption": sidecar["title"][:120],
        "columns": sidecar["columns"],
        "rows": sidecar["rows"][:20],
        **{
            key: sidecar[key]
            for key in (
                "chart_type",
                "plot_kind",
                "capability_id",
                "axis_labels",
                "color_encoding",
                "facet",
                "panel",
                "facet_scales",
                "reference_lines",
                "epistemic_status",
                "evidence_level",
            )
            if key in sidecar
        },
    }


def _allocate_exploratory_figure_ports(
    directory: Path,
    updated_files: dict[str, dict],
    sport: str,
    idx: int,
    single: bool,
) -> tuple[str, str, str, str]:
    if (
        single
        and "figure" not in updated_files
        and "render_report" not in updated_files
        and not (directory / "figure.png").exists()
        and not (directory / "render_report.json").exists()
    ):
        return "figure", "figure.png", "render_report", "render_report.json"
    stem = sport.removesuffix("_sidecar") or sport
    candidates = [f"{stem}_figure", f"host_{sport}_figure"]
    suffix = idx
    while True:
        candidate = candidates.pop(0) if candidates else f"host_{sport}_{suffix}_figure"
        rep = f"{candidate}_render_report"
        if (
            candidate not in updated_files
            and rep not in updated_files
            and not (directory / f"{candidate}.png").exists()
            and not (directory / f"{rep}.json").exists()
        ):
            return candidate, f"{candidate}.png", rep, f"{rep}.json"
        if not candidates:
            suffix += 1


def emit_exploratory_figure_artifacts(
    directory: Path,
    files: dict[str, dict],
    *,
    sidecar_ports: list[str],
    run_id: str = "exploratory-run",
    plan: dict | None = None,
    tables: list[dict] | None = None,
    limitations: list[str] | None = None,
) -> tuple[dict[str, dict], list[dict]]:
    """Enrich verified Tier 2 plot_sidecars and emit host-rendered PNGs."""
    updated_files = dict(files)
    existing_tables = list(tables or [])
    single = len(sidecar_ports) == 1
    for idx, sport in enumerate(sidecar_ports):
        side_path = Path(updated_files[sport]["path"])
        verify_plot_sidecar(side_path, "json")
        current = read_bounded_json(side_path, 4 * 1024**2)
        enriched = enrich_sidecar(current, "tier2_exploratory", plan=plan)
        enriched["evidence_level"] = "L1"
        enriched["clinical_release_allowed"] = False
        if enriched.get("epistemic_status") not in {"exploratory", "descriptive"}:
            enriched["epistemic_status"] = "exploratory"
        if enriched != current:
            side_path.write_bytes(contract_json_bytes(enriched))
        verify_plot_sidecar(side_path, "json")

        sidecar = read_bounded_json(side_path, 4 * 1024**2)
        sidecar_sha256 = hash_bounded_file(side_path, _MAX_FILE)
        source_table_sha256 = sidecar_sha256

        cap_id = str(sidecar.get("capability_id") or "tier2_exploratory")
        workspace = _workspace_from_sidecar(
            cap_id,
            sidecar,
            source_table_sha256,
            run_id,
            plan=plan,
            limitations=limitations,
        )
        png_bytes = _sidecar_png(workspace, sidecar)
        fig_port, fig_name, rep_port, rep_name = _allocate_exploratory_figure_ports(
            directory, updated_files, sport, idx, single
        )
        figure_path = directory / fig_name
        figure_path.write_bytes(png_bytes)
        image_sha256 = hash_bounded_file(figure_path, _MAX_FILE)

        render_report = {
            "format": "devbench.plot-render/1",
            "clinical_release_allowed": False,
            "plot": {
                "format": "devbench.plot-render/1",
                "status": "rendered",
                "source_table_sha256": source_table_sha256,
                "image_sha256": image_sha256,
                "data_sha256": sidecar_sha256,
                "clinical_release_allowed": False,
                "plot_state": {
                    "rendered": True,
                    "render_verified": True,
                    "image_accessible": False,
                    "scientific_assessment": "pending",
                    "matched_threats": [],
                    "reference_or_topology_validity_established_by_rendering": False,
                },
            },
        }
        report_path = directory / rep_name
        report_path.write_bytes(contract_json_bytes(render_report))

        updated_files[fig_port] = {
            "path": figure_path,
            "kind": "figure",
            "format": "png",
            "representation_class": "derived_summary",
            "sidecar_port": sport,
            "exploratory_ceiling": True,
            "_host_rendered": True,
        }
        updated_files[rep_port] = {
            "path": report_path,
            "kind": "table",
            "format": "json",
            "representation_class": "derived_summary",
            "exploratory_ceiling": True,
            "_host_rendered": True,
        }
        existing_tables.append(_summary_table(sidecar))
    return updated_files, existing_tables


def sample_donor_counts_from_csv(path: Path, unit_col: str) -> tuple[int, int]:
    """Read bounded sample and unique biological-unit counts from metadata CSV/TSV."""
    delim = "\t" if path.suffix == ".tsv" else ","
    with path.open(encoding="utf-8", newline="") as stream:
        reader = csv.DictReader(stream, delimiter=delim)
        samples = 0
        donors: set[str] = set()
        for row in reader:
            samples += 1
            unit = row.get(unit_col)
            if unit:
                donors.add(unit)
            if samples >= 100_000:
                break
    return samples, min(len(donors), samples)
