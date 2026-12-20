"""Typed Tier 1 kernel catalog with machine-discoverable input/output ports and schemas."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from devharness.bio.calibration import lookup_calibration_status
from devharness.bio.measurement import MeasurementClass


class PortSpec(BaseModel):
    """Typed port binding specification for an analytical kernel."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    required: bool = True
    formats: tuple[str, ...]
    measurement_classes: tuple[
        MeasurementClass | Literal["metadata_only", "derived_result", "any"], ...
    ]
    description: str


class BulkDEParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    formula: str = Field(default="~ condition", description="Patsy-style non-eval model formula")
    target_term: str = Field(default="condition", description="Primary contrast term")
    fdr: float = Field(default=0.05, gt=0.0, lt=1.0, description="BH FDR target")
    use_pydeseq2: bool = Field(
        default=False, description="Use PyDESeq2 parametric shrinkage dispersions"
    )
    rank_sensitivity: bool = Field(
        default=False, description="Compute Freedman-Lane permutation rank sensitivity"
    )
    numerator: str | None = Field(
        default=None, description="Optional target level for rank sensitivity"
    )
    denominator: str | None = Field(
        default=None, description="Optional reference level for rank sensitivity"
    )


class PseudobulkDEParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    condition_column: str = Field(default="condition", description="Metadata condition column")
    numerator: str = Field(description="Numerator condition level")
    denominator: str = Field(description="Denominator reference level")
    unit_column: str | None = Field(default=None, description="Donor / biological unit column")
    cell_type_column: str | None = Field(default=None, description="Cell type annotation column")
    target_cell_type: str | None = Field(default=None, description="Cell type subset to analyze")
    min_cells_per_donor: int = Field(default=5, ge=1, description="Minimum cells per donor")
    fdr: float = Field(default=0.05, gt=0.0, lt=1.0, description="BH FDR target")


class MatrixAuditParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    formula: str = Field(default="~ condition", description="Design formula to audit")
    target_column: str = Field(default="condition", description="Target column")
    batch_columns: tuple[str, ...] = Field(default=(), description="Declared batch columns")
    unit_column: str | None = Field(default=None, description="Biological unit column")


class CountSplitParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    fraction: float = Field(default=0.5, gt=0.0, lt=1.0, description="Fold 1 thinning fraction")
    seed: int = Field(default=42, ge=0, description="Deterministic RNG seed")
    theta: float = Field(default=10.0, gt=0.0, description="Negative-binomial dispersion theta")
    max_abs_cross_fold_corr: float | None = Field(
        default=0.25, gt=0.0, lt=1.0, description="Max allowed cross-fold residual correlation"
    )


class SpatialSVGParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    min_nonzero_spots: int = Field(default=5, ge=1, description="Minimum expressing spots")


class CCCParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    cell_type_column: str = Field(default="cell_type", description="Cell type column")
    condition_column: str = Field(default="condition", description="Condition column")
    numerator: str = Field(description="Target arm")
    denominator: str = Field(description="Baseline arm")
    normalization: Literal["library_size_log1p", "already_normalized"] = Field(
        default="library_size_log1p", description="Normalization mode applied to expression"
    )


class PropellerParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    numerator: str = Field(description="Target arm")
    denominator: str = Field(description="Baseline arm")
    transform: Literal["logit", "asin"] = Field(default="logit", description="Variance transform")


class MetaAnalysisParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    method: Literal["REML", "DL"] = Field(default="REML", description="Random-effects estimator")


class PathwayULMParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    min_set_size: int = Field(default=3, ge=1, description="Minimum genes per regulon")


class DatasetTransformParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    operation: Literal["qc_filter", "merge_cohorts", "normalize_log1p"] = Field(
        description="Declarative dataset transformation operation"
    )
    min_genes: int | None = Field(default=None, ge=0, description="Min nonzero genes per obs")
    max_genes: int | None = Field(default=None, ge=1, description="Max nonzero genes per obs")
    min_counts: float | None = Field(default=None, ge=0.0, description="Min total counts per obs")
    max_counts: float | None = Field(default=None, gt=0.0, description="Max total counts per obs")
    max_pct_mito: float | None = Field(default=None, gt=0.0, le=100.0, description="Max mito %")
    obs_in: dict[str, list[str]] | None = Field(default=None, description="Obs allowlist filter")
    obs_not_in: dict[str, list[str]] | None = Field(default=None, description="Obs denylist filter")
    min_cells_per_gene: int | None = Field(default=None, ge=1, description="Min cells per gene")
    min_gene_counts: float | None = Field(default=None, ge=0.0, description="Min counts per gene")
    group_column: str | None = Field(default=None, description="Summary grouping obs column")
    cohort_labels: list[str] | None = Field(default=None, description="Cohort labels for merge")
    cohort_column: str = Field(default="cohort", description="Obs column storing cohort label")
    gene_id_column: str | None = Field(default=None, description="Stable var gene ID column")
    target_sum: float = Field(default=10_000.0, gt=0.0, description="Target sum for normalize")


class PseudobulkAggregateParams(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    condition_column: str = Field(default="condition", description="Metadata condition column")
    unit_column: str | None = Field(default=None, description="Donor / biological unit column")
    cell_type_column: str | None = Field(default=None, description="Cell type annotation column")
    target_cell_type: str | None = Field(default=None, description="Optional cell type subset")
    min_cells_per_donor: int = Field(default=5, ge=1, description="Minimum cells per donor")


@dataclass(frozen=True)
class KernelSpec:
    """Single source of truth for kernel metadata, ports, parameters, and execution capability."""

    kernel_id: str
    title: str
    assay: str
    design_regime: str
    input_ports: tuple[PortSpec, ...]
    output_ports: tuple[str, ...]
    parameter_model: type[BaseModel]
    supported_backends: tuple[Literal["local_python", "oci"], ...]
    supports_confirmatory: bool

    def to_catalog_entry(self, *, oci_available: bool = False) -> dict[str, Any]:
        cal_status = lookup_calibration_status(
            kernel_id=self.kernel_id,
            design_regime=self.design_regime,
        )
        runtime_ready = ("local_python" in self.supported_backends) or (
            oci_available and "oci" in self.supported_backends
        )
        return {
            "kernel_id": self.kernel_id,
            "title": self.title,
            "assay": self.assay,
            "design_regime": self.design_regime,
            "input_ports": [p.model_dump(mode="json") for p in self.input_ports],
            "output_ports": list(self.output_ports),
            "parameter_schema": self.parameter_model.model_json_schema(),
            "supported_backends": list(self.supported_backends),
            "supports_confirmatory": self.supports_confirmatory,
            "calibration_status": cal_status,
            "maximum_evidence_tier": "L1",
            "runtime_ready": runtime_ready,
        }


_KERNELS: tuple[KernelSpec, ...] = (
    KernelSpec(
        kernel_id="matrix_audit",
        title="Streaming Matrix & Design Custody Audit",
        assay="bulk_or_scrna",
        design_regime="any_design_audit",
        input_ports=(
            PortSpec(
                name="expression",
                formats=("csv", "tsv", "parquet", "h5ad", "zarr", "mtx"),
                measurement_classes=(
                    "raw_integer_counts",
                    "length_scaled_expected_counts",
                    "ambient_adjusted_counts",
                    "continuous_normalized",
                ),
                description="Expression matrix to inspect for COUNT-1, sparsity, and units",
            ),
            PortSpec(
                name="metadata",
                required=False,
                formats=("csv", "tsv", "parquet"),
                measurement_classes=("metadata_only",),
                description="Optional external sample metadata table",
            ),
        ),
        output_ports=("audit_json",),
        parameter_model=MatrixAuditParams,
        supported_backends=("local_python",),
        supports_confirmatory=False,
    ),
    KernelSpec(
        kernel_id="bulk_de",
        title="Bulk RNA-seq Differential Expression (NB-IRLS / tximport / OLS)",
        assay="bulk_rnaseq",
        design_regime="two_arm_independent_counts",
        input_ports=(
            PortSpec(
                name="expression",
                formats=("csv", "tsv", "parquet", "h5ad"),
                measurement_classes=(
                    "raw_integer_counts",
                    "length_scaled_expected_counts",
                    "continuous_normalized",
                ),
                description="Gene-by-sample bulk expression matrix",
            ),
            PortSpec(
                name="metadata",
                formats=("csv", "tsv", "parquet"),
                measurement_classes=("metadata_only",),
                description="Sample design metadata with biological unit IDs",
            ),
            PortSpec(
                name="effective_lengths",
                required=False,
                formats=("csv", "tsv", "parquet"),
                measurement_classes=("any",),
                description="Required effective lengths matrix for length_scaled_expected_counts",
            ),
        ),
        output_ports=("de_table", "plot_volcano"),
        parameter_model=BulkDEParams,
        supported_backends=("local_python",),
        supports_confirmatory=True,
    ),
    KernelSpec(
        kernel_id="scrna_pseudobulk_dreamlet",
        title="Single-Cell Donor Pseudobulk Differential Expression (NB-IRLS)",
        assay="scrna_seq",
        design_regime="two_arm_donor_pseudobulk",
        input_ports=(
            PortSpec(
                name="expression",
                formats=("h5ad", "zarr", "mtx"),
                measurement_classes=("raw_integer_counts",),
                description="Raw integer single-cell count matrix (X or layers/counts)",
            ),
        ),
        output_ports=("de_table", "plot_volcano", "lodo_summary"),
        parameter_model=PseudobulkDEParams,
        supported_backends=("local_python",),
        supports_confirmatory=True,
    ),
    KernelSpec(
        kernel_id="scrna_nb_countsplit",
        title="Beta-Binomial Negative Binomial Count Splitting",
        assay="scrna_seq",
        design_regime="count_thinning",
        input_ports=(
            PortSpec(
                name="expression",
                formats=("h5ad", "zarr", "mtx"),
                measurement_classes=("raw_integer_counts",),
                description="Raw nonnegative integer single-cell counts",
            ),
        ),
        output_ports=("fold_1", "fold_2", "diagnostics"),
        parameter_model=CountSplitParams,
        supported_backends=("local_python",),
        supports_confirmatory=False,
    ),
    KernelSpec(
        kernel_id="spatial_svg",
        title="Sparse Spatial Variable Gene Detection (Section-Aware Moran's I)",
        assay="spatial",
        design_regime="spatial_autocorrelation",
        input_ports=(
            PortSpec(
                name="expression",
                formats=("h5ad", "zarr"),
                measurement_classes=("raw_integer_counts", "continuous_normalized"),
                description="Spatial expression matrix with spot coordinates",
            ),
        ),
        output_ports=("svg_table", "plot_spatial"),
        parameter_model=SpatialSVGParams,
        supported_backends=("local_python",),
        supports_confirmatory=False,
    ),
    KernelSpec(
        kernel_id="scrna_ccc",
        title="Donor-Replicated Cell-Cell Communication",
        assay="scrna_seq",
        design_regime="donor_ccc",
        input_ports=(
            PortSpec(
                name="expression",
                formats=("h5ad", "zarr"),
                measurement_classes=("raw_integer_counts", "continuous_normalized"),
                description="Single-cell expression with cell_type and donor metadata",
            ),
        ),
        output_ports=("ccc_table",),
        parameter_model=CCCParams,
        supported_backends=("local_python",),
        supports_confirmatory=False,
    ),
    KernelSpec(
        kernel_id="scrna_propeller",
        title="Donor-Level Cell-Type Composition Analysis (Propeller)",
        assay="scrna_seq",
        design_regime="donor_composition",
        input_ports=(
            PortSpec(
                name="counts_table",
                formats=("csv", "tsv", "parquet"),
                measurement_classes=("metadata_only", "raw_integer_counts"),
                description="Donor-by-cluster cell count table",
            ),
        ),
        output_ports=("composition_table",),
        parameter_model=PropellerParams,
        supported_backends=("local_python",),
        supports_confirmatory=False,
    ),
    KernelSpec(
        kernel_id="meta_analysis",
        title="Cross-Cohort Random-Effects Meta-Analysis (Modified HKSJ)",
        assay="bulk_or_scrna",
        design_regime="cohort_meta_analysis",
        input_ports=(
            PortSpec(
                name="study_tables",
                formats=("parquet", "csv", "json"),
                measurement_classes=("derived_result",),
                description="Per-study effect and SE tables across shared universes",
            ),
        ),
        output_ports=("meta_table",),
        parameter_model=MetaAnalysisParams,
        supported_backends=("local_python",),
        supports_confirmatory=False,
    ),
    KernelSpec(
        kernel_id="pathways_ulm",
        title="Univariate Linear Model Pathway / Regulon Activity",
        assay="bulk_or_scrna",
        design_regime="pathway_ulm",
        input_ports=(
            PortSpec(
                name="table_id",
                formats=("parquet", "csv", "tsv"),
                measurement_classes=("derived_result",),
                description="DE result table with effect and feature_id columns",
            ),
        ),
        output_ports=("ulm_table",),
        parameter_model=PathwayULMParams,
        supported_backends=("local_python",),
        supports_confirmatory=False,
    ),
    KernelSpec(
        kernel_id="dataset_transform",
        title="Count-Ancestry-Preserving Dataset Transform (QC Filter / Merge / Normalize)",
        assay="bulk_or_scrna",
        design_regime="dataset_transformation",
        input_ports=(
            PortSpec(
                name="expression",
                required=False,
                formats=("h5ad", "zarr", "mtx", "csv", "tsv", "parquet"),
                measurement_classes=(
                    "raw_integer_counts",
                    "length_scaled_expected_counts",
                    "ambient_adjusted_counts",
                    "continuous_normalized",
                ),
                description="Primary input expression artifact_id or path",
            ),
            PortSpec(
                name="expressions",
                required=False,
                formats=("h5ad", "zarr"),
                measurement_classes=(
                    "raw_integer_counts",
                    "continuous_normalized",
                ),
                description="List of input expression artifact_ids or paths for merge_cohorts",
            ),
        ),
        output_ports=("transformed_dataset", "transform_summary"),
        parameter_model=DatasetTransformParams,
        supported_backends=("local_python",),
        supports_confirmatory=False,
    ),
    KernelSpec(
        kernel_id="pseudobulk_aggregate",
        title="Count-Preserving Single-Cell Donor Pseudobulk Aggregation",
        assay="scrna_seq",
        design_regime="pseudobulk_aggregation",
        input_ports=(
            PortSpec(
                name="expression",
                formats=("h5ad", "zarr", "mtx"),
                measurement_classes=("raw_integer_counts",),
                description="Raw integer single-cell count artifact_id or path",
            ),
        ),
        output_ports=("pseudobulk_counts", "pseudobulk_metadata", "cell_counts_table"),
        parameter_model=PseudobulkAggregateParams,
        supported_backends=("local_python",),
        supports_confirmatory=False,
    ),
)

KERNEL_CATALOG: dict[str, KernelSpec] = {k.kernel_id: k for k in _KERNELS}


def list_kernels(*, oci_available: bool = False) -> list[dict[str, Any]]:
    """Return full machine-discoverable catalog entries with input_ports and parameter schemas."""
    return [spec.to_catalog_entry(oci_available=oci_available) for spec in _KERNELS]


def get_kernel(kernel_id: str) -> KernelSpec:
    """Look up a KernelSpec by ID or raise KeyError."""
    if kernel_id not in KERNEL_CATALOG:
        raise KeyError(f"Unknown kernel_id: {kernel_id}")
    return KERNEL_CATALOG[kernel_id]
