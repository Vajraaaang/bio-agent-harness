"""Release obligations for RNA execution and their verified fixture readback.

Answerability describes a question's prerequisites. It does not attest an
executor, approval, execution, output verification, or a Studio result. This
module accepts run observations only from the local release coordinator's
trusted reader. It is not an MCP input schema or a way to import an attestation.
"""

from __future__ import annotations

import hashlib
import math
import re
from collections import defaultdict
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
from itertools import product
from types import MappingProxyType
from typing import Literal

from devbench.core._hashing import decode_receipt_json
from devbench.core.rna_answerability import (
    RNA_ENTRY_POINTS,
    RNA_FAMILIES,
    RNA_QUESTIONS,
    Assay,
    EntryPoint,
    Measurement,
    QuestionContract,
)
from devbench.engine.scientific_authority import verify_frozen_plan
from devbench.engine.workflow_operations import OperationBlocked
from devbench.platform.plugin_jobs import digest

_DIGEST = re.compile(r"[0-9a-f]{64}")
_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_SESSION_ID = re.compile(r"[0-9a-f]{32}")
# The fusion prerequisite probe explicitly consumes junction calls alongside
# evidence of its original alignments. The calls themselves are not an entry
# measurement. Other unbound evidence kinds stay visible without a guessed entry.
_SUPPLEMENTAL_ENTRY: dict[str, EntryPoint] = {"fusion_evidence": "alignments"}


@dataclass(frozen=True, slots=True)
class ExecutionRoute:
    family_id: int
    question: str
    assay: Assay
    entry_point: EntryPoint | None
    measurements: tuple[Measurement, ...]
    operation_id: str | None


# Repository-scope P1/P2/P3 Tier 1 IDs frozen independently of fixture
# discovery, active images, and the live registry. Each version-1 binding is
# an obligation even if its fixture is deleted or never reaches collection.
# The groups are for reporting. Actual input formats and hashes come from the
# approved plan and verified execution, never from this manifest.
_TIER1_GROUPS: tuple[tuple[int, Assay, EntryPoint, tuple[str, ...]], ...] = (
    (1, "bulk_rna_seq", "count_matrix", ("bulk_de", "matrix_audit")),
    (1, "bulk_rna_seq", "normalized_expression", ("bulk_continuous_contrast",)),
    (
        1,
        "single_cell_rna_seq",
        "annotated_object",
        (
            "scrna_pseudobulk_dreamlet",
            "scrna_nebula_glmm",
            "scrna_lemur_de",
        ),
    ),
    (
        2,
        "single_cell_rna_seq",
        "annotated_object",
        (
            "donor_forensics",
            "scrna_ambient_decontamination",
            "scrna_doublets",
            "scrna_annotate_cells",
            "scrna_clusterde",
            "scrna_cadet",
            "scrna_nb_countsplit",
        ),
    ),
    (2, "single_nucleus_rna_seq", "annotated_object", ("snrna_droplet_qc",)),
    (
        3,
        "single_cell_rna_seq",
        "annotated_object",
        (
            "scrna_neighborhood_da",
            "scrna_milo_da",
            "scrna_milode",
            "scrna_sccoda",
            "scrna_propeller",
        ),
    ),
    (3, "bulk_rna_seq", "count_matrix", ("bulk_deconvolution",)),
    (4, "bulk_rna_seq", "transcript_quantification", ("bulk_dtu",)),
    (4, "bulk_rna_seq", "count_matrix", ("bulk_splicing",)),
    (5, "long_read_rna_seq", "alignments", ("longread_isoforms",)),
    (6, "bulk_rna_seq", "normalized_expression", ("rna_pathway_camera",)),
    (
        6,
        "bulk_rna_seq",
        "prior_results",
        ("network_regulon_enrichment", "network_motif_enrichment"),
    ),
    (6, "single_cell_rna_seq", "prior_results", ("rna_decoupler_consensus",)),
    (6, "linked_modalities", "annotated_object", ("rna_scenic_plus",)),
    (
        7,
        "single_cell_rna_seq",
        "annotated_object",
        (
            "fit_donor_trajectory",
            "scrna_cellrank2",
            "scrna_lamian",
            "scrna_condiments",
            "scrna_tradeseq",
            "scrna_palantir",
        ),
    ),
    (
        8,
        "single_cell_rna_seq",
        "annotated_object",
        (
            "scrna_integrate_qualified",
            "scrna_cross_species_integrate",
            "soma_slice",
        ),
    ),
    (
        9,
        "spatial_transcriptomics",
        "annotated_object",
        (
            "spatial_pattern",
            "spatial_svg",
            "spatial_banksy",
            "spatial_tissue_graph",
            "spatial_deconvolution",
            "spatial_giotto",
        ),
    ),
    (
        10,
        "single_cell_rna_seq",
        "annotated_object",
        (
            "scrna_ccc",
            "scrna_ccc_liana",
            "scrna_multinichenet",
        ),
    ),
    (
        11,
        "single_cell_rna_seq",
        "annotated_object",
        (
            "perturbation_response",
            "scrna_sceptre",
            "scrna_mixscape",
            "scrna_cinema_ot",
        ),
    ),
    (12, "bulk_rna_seq", "alignments", ("tensorqtl",)),
    (12, "bulk_rna_seq", "reads", ("ase_wasp2",)),
    (13, "other_expression", "prior_results", ("somatic_rna",)),
    (
        17,
        "linked_modalities",
        "annotated_object",
        ("multimodal_integration", "repertoire_expansion"),
    ),
    (18, "bulk_rna_seq", "count_matrix", ("phenotype_prediction",)),
    (19, "bulk_rna_seq", "prior_results", ("cohort_meta",)),
    (20, "bulk_rna_seq", "reads", ("nfcore_rnaseq",)),
    (20, "single_cell_rna_seq", "reads", ("nfcore_scrnaseq",)),
)

COMMITTED_TIER1_CATALOGUE = MappingProxyType(
    {
        name: ExecutionRoute(family, name, assay, entry, (), name)
        for family, assay, entry, names in _TIER1_GROUPS
        for name in names
    }
)

# These four catalogue entries explicitly delegate execution to the legacy
# Workbench graph. The other entries require the versioned research kernel.
_WORKBENCH_BINDINGS = frozenset(
    {
        ExecutionRoute(
            10,
            "cell_communication",
            "single_cell_rna_seq",
            "normalized_expression",
            ("cell_type_expression", "ligand_receptor_reference"),
            "scrna_ccc",
        ),
        ExecutionRoute(
            3,
            "compositional_abundance",
            "single_cell_rna_seq",
            "annotated_object",
            ("latent_embedding",),
            "scrna_neighborhood_da",
        ),
        ExecutionRoute(
            9,
            "spatial_pattern",
            "spatial_transcriptomics",
            "count_matrix",
            ("gene_counts", "spatial_coordinates"),
            "spatial_pattern",
        ),
        ExecutionRoute(
            11,
            "perturbation_response",
            "single_cell_rna_seq",
            "count_matrix",
            ("gene_counts", "perturbation_assignments", "control_assignments"),
            "perturbation_response",
        ),
    }
)

# Separate obligations underneath the eight catalogue entries; no fixture or
# discovered result can reduce the set. Scirpy must reach its replicated fit.
COMMITTED_M4_VARIANTS = MappingProxyType(
    {
        "longread_isoforms": ("bambu", "isoquant"),
        "multimodal_integration": ("totalVI", "MultiVI"),
        "repertoire_expansion": ("scirpy_donor_replicated",),
        "tensorqtl": (
            "bulk.cis",
            "bulk.trans",
            "donor_pseudobulk.cis",
            "donor_pseudobulk.trans",
        ),
        "ase_wasp2": ("bulk.star_wasp", "bulk.wasp2", "single_cell.star_wasp"),
        "somatic_rna": (
            "fusions",
            "rna_editing",
            "expressed_variants",
            "inferred_cnvs",
            "tumor_only",
            "matched_normal",
        ),
        "soma_slice": ("soma_slice",),
        "cohort_meta": ("REML", "DL"),
    }
)


def committed_tier1_route(
    kernel_id: str, *, parameters: dict | None = None
) -> ExecutionRoute:
    """Catalogue route for a kernel and its physical entry, before execution."""
    route = COMMITTED_TIER1_CATALOGUE[kernel_id]
    params = parameters or {}
    if kernel_id == "somatic_rna" and params.get("kind") == "inferred_cnvs":
        return replace(route, assay="single_cell_rna_seq", entry_point="alignments")
    if kernel_id in {"tensorqtl", "ase_wasp2"} and params.get("assay") in {
        "donor_pseudobulk",
        "single_cell",
    }:
        return replace(route, assay="single_cell_rna_seq")
    return route


@dataclass(frozen=True, slots=True)
class VariantEvidence:
    """Actual frozen plan and accepted result artifact bytes from the offline reader."""

    frozen_plan_json: bytes
    result_artifact_id: str
    result_json: bytes


@dataclass(frozen=True, slots=True)
class ExecutorBinding:
    """A versioned executor and its accepted file formats from trusted code."""

    route: ExecutionRoute
    operation_id: str
    version: str
    runtime_sha256: str
    executor_sha256: str
    input_formats: tuple[str, ...]
    method_contract_sha256: str | None = None


@dataclass(frozen=True, slots=True)
class ReceiptReadback:
    """Identities recovered from a verified current graph or Studio readback."""

    session_id: str
    plan_id: str
    plan_sha256: str
    step_id: str
    attempt_id: str
    accepted_record_id: str
    operation_id: str
    runtime_sha256: str
    executor_sha256: str
    receipt_sha256: str
    artifacts: tuple[tuple[str, str], ...]  # sorted (artifact version, byte digest)
    worker_request_sha256: str | None = None


@dataclass(frozen=True, slots=True)
class VerifiedRun:
    """Successful installed-plugin execution observed by a trusted test runner.

    The runner must verify the fixture/input manifest, actual installed MCP
    connection, exact approval, accepted graph receipt, current artifact bytes,
    and an independent response from Studio. Returning this record is a local
    capability of that runner, never a conclusion supplied by the tool caller.
    Dependency and resume identities come from observed execution history.
    """

    binding: ExecutorBinding
    installed_plugin_sha256: str
    fixture_sha256: str
    approved_plan_sha256: str
    approval_receipt_sha256: str
    graph: ReceiptReadback
    studio: ReceiptReadback
    scope: Literal["synthetic", "offline_private"]
    dependency_receipts: tuple[str, ...] = ()
    resumed_from_receipt_sha256: str | None = None
    variant_evidence: VariantEvidence | None = None


EvidenceReader = Callable[[ExecutorBinding], Iterable[VerifiedRun]]


@dataclass(frozen=True, slots=True)
class CoverageRow:
    route: ExecutionRoute
    binding: ExecutorBinding | None
    blocker: str | None
    receipt_sha256: str | None = None
    required: bool = False


@dataclass(frozen=True, slots=True)
class ExecutionCoverage:
    rows: tuple[CoverageRow, ...]
    offline_private_verified: bool
    multifamily_resume_verified: bool

    @property
    def completed(self) -> int:
        return sum(row.receipt_sha256 is not None for row in self.rows)

    @property
    def uncovered_questions(self) -> tuple[str, ...]:
        completed = {row.route.question for row in self.rows if row.receipt_sha256}
        return tuple(
            question for question in RNA_QUESTIONS if question not in completed
        )

    @property
    def uncovered_promises(self) -> tuple[ExecutionRoute, ...]:
        return tuple(
            dict.fromkeys(
                row.route
                for row in self.rows
                if row.required and not row.receipt_sha256
            )
        )

    @property
    def release_ready(self) -> bool:
        return (
            bool(self.rows)
            and not self.uncovered_questions
            and not self.uncovered_promises
            and self.offline_private_verified
            and self.multifamily_resume_verified
        )


def _variants(question: str, contract: QuestionContract, assay: Assay):
    if (
        question == "differential_expression"
        and assay in RNA_QUESTIONS["differential_cell_state"].assays
    ):
        contract = RNA_QUESTIONS["differential_cell_state"]
    if question == "compositional_abundance":
        yield replace(
            contract,
            measurements=(("latent_embedding",),),
            curated_operation="scrna_neighborhood_da",
            curated_alternatives=(),
        )
        contract = replace(contract, curated_alternatives=())
    if question == "pathway_enrichment":
        yield RNA_QUESTIONS["rna_pathway_camera"]
    yield contract


def execution_inventory() -> tuple[ExecutionRoute, ...]:
    """Expand registered questions into explicit input and candidate runtimes.

    An unrestricted assay declaration is recorded as such across the registry's
    assay inventory. These are candidates from the scientific intake contract.
    Only concrete registered or explicitly promised combinations are required
    individually by the release gate.
    """
    routes: list[ExecutionRoute] = []
    for question, contract in RNA_QUESTIONS.items():
        assays = contract.assays or tuple(RNA_FAMILIES[contract.family_id].priorities)
        for assay in assays:
            for variant in _variants(question, contract, assay):
                operations = (variant.curated_operation, *variant.curated_alternatives)
                for selected in product(*variant.measurements):
                    entry_points = tuple(
                        entry
                        for entry, spec in RNA_ENTRY_POINTS.items()
                        if set(selected).intersection(spec.present_any_of)
                    ) or (_SUPPLEMENTAL_ENTRY.get(question),)
                    measurements = selected
                    if question == "differential_expression" and selected == (
                        "estimated_gene_counts",
                    ):
                        measurements += ("effective_lengths",)
                    routes.extend(
                        ExecutionRoute(
                            contract.family_id,
                            question,
                            assay,
                            entry,
                            measurements,
                            operation,
                        )
                        for entry, operation in product(entry_points, operations)
                    )
    return tuple(dict.fromkeys(routes))


def _binding_is_valid(
    binding: ExecutorBinding,
    routes: set[ExecutionRoute],
    scientific_scopes: set[ExecutionRoute],
) -> bool:
    route = binding.route
    contract = binding.method_contract_sha256
    curated = route in routes and binding.operation_id == route.operation_id
    # Register custom runtime coverage as a distinct row. It cannot certify a
    # promised curated implementation. Context-anchored entrypoints need the
    # registered method's additional input to be checked by the fixture reader.
    custom = (
        route.operation_id is None
        and contract is not None
        and (
            route in scientific_scopes
            or replace(route, entry_point=None) in scientific_scopes
        )
    )
    return (
        (curated or custom)
        and (contract is None or bool(_DIGEST.fullmatch(contract)))
        and route.entry_point in RNA_ENTRY_POINTS
        and bool(_ID.fullmatch(binding.operation_id) and _ID.fullmatch(binding.version))
        and bool(_DIGEST.fullmatch(binding.runtime_sha256))
        and bool(_DIGEST.fullmatch(binding.executor_sha256))
        and bool(binding.input_formats)
        and all(_ID.fullmatch(item) for item in binding.input_formats)
    )


def _matches_run(binding: ExecutorBinding, run: VerifiedRun) -> bool:
    graph = run.graph
    return (
        run.binding == binding
        and graph == run.studio
        and run.scope in {"synthetic", "offline_private"}
        and graph.plan_sha256 == run.approved_plan_sha256
        and graph.operation_id == binding.operation_id
        and graph.runtime_sha256 == binding.runtime_sha256
        and graph.executor_sha256 == binding.executor_sha256
        and bool(
            _SESSION_ID.fullmatch(graph.session_id)
            and _SESSION_ID.fullmatch(graph.plan_id)
        )
        and all(
            _ID.fullmatch(value)
            for value in (
                graph.step_id,
                graph.attempt_id,
                graph.accepted_record_id,
            )
        )
        and all(
            _DIGEST.fullmatch(value)
            for value in (
                run.installed_plugin_sha256,
                run.fixture_sha256,
                run.approval_receipt_sha256,
                graph.plan_sha256,
                graph.receipt_sha256,
                *run.dependency_receipts,
            )
        )
        and bool(graph.artifacts)
        and len(graph.artifacts) == len({identity for identity, _ in graph.artifacts})
        and all(
            _ID.fullmatch(identity) and _DIGEST.fullmatch(value)
            for identity, value in graph.artifacts
        )
        and (
            run.resumed_from_receipt_sha256 is None
            or run.resumed_from_receipt_sha256 in run.dependency_receipts
        )
    )


def _verified_reads(binding: ExecutorBinding, observe: EvidenceReader | None):
    if observe is None:
        return (), "installed_fixture_run_missing"
    try:
        observations = tuple(observe(binding))
        verified: dict[str, VerifiedRun] = {}
        for run in observations:
            if type(run) is not VerifiedRun or not _matches_run(binding, run):
                continue
            identity = run.graph.receipt_sha256
            if identity in verified and verified[identity] != run:
                return (), "execution_evidence_mismatch"
            verified[identity] = run
    except OperationBlocked as error:
        reason = (
            error.state
            if _ID.fullmatch(error.state)
            else "execution_evidence_unavailable"
        )
        return (), reason
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return (), "execution_evidence_unavailable"
    if verified:
        return tuple(verified.values()), None
    return (
        (),
        "execution_evidence_mismatch"
        if observations
        else "installed_fixture_run_missing",
    )


def _resume_verified(runs: dict[str, VerifiedRun]) -> bool:
    for consumer in runs.values():
        parent = runs.get(consumer.resumed_from_receipt_sha256 or "")
        if (
            parent is not None
            and parent.graph.session_id == consumer.graph.session_id
            and parent.graph.step_id != consumer.graph.step_id
            and parent.binding.route.family_id != consumer.binding.route.family_id
            and parent.installed_plugin_sha256 == consumer.installed_plugin_sha256
            and parent.fixture_sha256 == consumer.fixture_sha256
            and parent.scope == consumer.scope
        ):
            return True
    return False


def evaluate_execution_coverage(
    bindings: Iterable[ExecutorBinding] = (),
    *,
    observe: EvidenceReader | None = None,
    promised_routes: Iterable[ExecutionRoute] = (),
) -> ExecutionCoverage:
    """Count only observed, scope-matched verified completions for release.

    Pass requires coverage for every registered question as well as each
    concrete binding and explicit promise from the trusted release manifest.
    The default has no installed-plugin observations and cannot pass.
    """
    inventory = execution_inventory()
    known = set(inventory)
    scientific_scopes = {replace(route, operation_id=None) for route in inventory}
    applied = defaultdict(set)
    for binding in bindings:
        if type(binding) is not ExecutorBinding or not _binding_is_valid(
            binding, known, scientific_scopes
        ):
            raise ValueError("Invalid registered RNA executor binding")
        applied[binding.route].add(binding)
    promised = set(promised_routes)
    if not promised <= known.union(applied):
        raise ValueError("RNA execution promise is outside the question registry")
    custom_routes = sorted(set(applied) - known, key=repr)
    rows: list[CoverageRow] = []
    runs: dict[str, VerifiedRun] = {}
    for route in (*inventory, *custom_routes):
        if route not in applied:
            if route.entry_point is None:
                reason = "entry_format_unregistered"
            elif route.operation_id is None:
                reason = "runtime_unavailable"
            else:
                reason = "graph_executor_unbound"
            rows.append(CoverageRow(route, None, reason, required=route in promised))
            continue
        for binding in sorted(
            applied[route],
            key=lambda value: (
                value.operation_id,
                value.version,
                value.runtime_sha256,
                value.executor_sha256,
                value.input_formats,
                value.method_contract_sha256 or "",
            ),
        ):
            verified, reason = _verified_reads(binding, observe)
            conflict = any(
                run.graph.receipt_sha256 in runs
                and runs[run.graph.receipt_sha256] != run
                for run in verified
            )
            if conflict:
                rows.append(
                    CoverageRow(
                        route,
                        binding,
                        "execution_evidence_mismatch",
                        required=True,
                    )
                )
                continue
            runs.update((run.graph.receipt_sha256, run) for run in verified)
            receipt = (
                None
                if not verified
                else min(run.graph.receipt_sha256 for run in verified)
            )
            rows.append(CoverageRow(route, binding, reason, receipt, required=True))
    return ExecutionCoverage(
        tuple(rows),
        any(run.scope == "offline_private" for run in runs.values()),
        _resume_verified(runs),
    )


def require_execution_coverage(
    bindings: Iterable[ExecutorBinding] = (),
    *,
    observe: EvidenceReader | None = None,
    promised_routes: Iterable[ExecutionRoute] = (),
) -> ExecutionCoverage:
    report = evaluate_execution_coverage(
        bindings,
        observe=observe,
        promised_routes=promised_routes,
    )
    if not report.release_ready:
        raise OperationBlocked("rna_execution_coverage_incomplete")
    return report


def _registered_product(run, port, checksum=None):
    for identity, value in run.graph.artifacts:
        expected = "out-" + digest([run.graph.step_id, port, value])
        if identity == expected and (checksum is None or checksum == value):
            return True
    return False


def _finite(value):
    return type(value) in {int, float} and math.isfinite(value)


def _longread_variants(params, result, ports, run):
    engine = params.get("engine", "bambu")
    if (
        {"reads_bam", "genome_fasta", "annotation_gtf"} <= ports
        and result["engine"] == engine
        and result["sqanti3_version"].startswith("6.")
        and sum(result["isoform_dispositions"].values()) > 0
        and _registered_product(run, "isoforms")
        and _registered_product(run, "classification")
    ):
        return (engine,)
    return ()


def _integration_variants(params, result, ports, run):
    model = params.get("model", "totalVI")
    if (
        {"mudata", "ancestry"} <= ports
        and {"rna", "prot" if model == "totalVI" else "atac"}
        <= set(result["modalities"])
        and all(
            any(port.startswith("raw_" + modality + "_") for port in ports)
            for modality in result["modalities"]
        )
        and result["model"] == model
        and result["representation"] == "R4"
        and result["count_inference_allowed"] is False
        and _registered_product(run, "latent")
        and _registered_product(run, "modality-offsets")
    ):
        return (model,)
    return ()


def _repertoire_variants(params, result, ports, run):
    if (
        ports == {"mudata"}
        and result["engine"] == "Scirpy"
        and result["inference"] == "donor_level_permutation"
        and len(result["contrast"]) == 2
        and result["contrast"] == params.get("contrast")
        and set(result["donors_per_arm"]) == set(result["contrast"])
        and min(result["donors_per_arm"].values()) >= 3
        and _finite(result["p_value"])
        and _registered_product(run, "donor-expansion")
    ):
        return ("scirpy_donor_replicated",)
    return ()


def _tensor_variants(params, result, ports, run):
    assay, mode = params.get("assay", "bulk"), params.get("mode", "cis")
    if (
        {
            "rna_bams",
            "donor_vcf",
            "phenotype_bed",
            "genotype_pcs",
            "expression_covariates",
        }
        <= ports
        and params.get("method", "tensorQTL") == result["method"] == "tensorQTL"
        and result["tier"] == 1
        and result["mode"] == mode
        and result["assay"] == assay
        and result["donor_matches"]
        and any(
            row["fit_status"] == "fitted" and _finite(row["p_value"])
            for row in result["rows"]
        )
    ):
        return (f"{assay}.{mode}",)
    return ()


def _ase_variants(params, result, ports, run):
    assay = params.get("assay", "bulk")
    mapper = params.get("mapping_bias_control", "star_wasp")
    expected = {"read1", "read2", "star_index", "donor_vcf", "donor_vcf_index"}
    if assay == "single_cell":
        expected.update(("whitelist", "barcodes"))
    swap = result["allele_swapping"]
    verified_mapper = (
        swap.get("star_option") == "--waspOutputMode SAMtag"
        and swap.get("passed_alignments", 0) > 0
        if mapper == "star_wasp"
        else bool(_DIGEST.fullmatch(swap.get("wasp2_map_sha256", "")))
        and swap.get("incomplete_haplotype_sets") == 0
    )
    if (
        ports == expected
        and verified_mapper
        and result["method"] == mapper
        and result["assay"] == assay
        and result["claim_scope"] == "within_sample_allelic_imbalance"
        and not result["findings"]
        and result["multiplicity"]["fitted"] > 0
        and result["imbalance_results"] == "imbalance.tsv"
        and _registered_product(run, "imbalance")
        and _registered_product(run, "counts")
    ):
        return (f"{assay}.{mapper}",)
    return ()


def _somatic_variants(params, result, ports, run):
    kind, matched = params["kind"], params["matched_normal_present"]
    if (
        result["kind"] != kind
        or type(matched) is not bool
        or result["matched_normal_present"] is not matched
        or ("matched_normal" in ports) != matched
        or result["somatic_origin_confirmed"] is not False
    ):
        return ()
    expected = (
        "declared_matched_normal_supplied_somatic_origin_unconfirmed"
        if matched
        else "tumor_only_RNA_somatic_origin_unconfirmed"
    )
    if result["origin_disclosure"] != expected:
        return ()
    sources = ports - {"matched_normal"}
    if kind == "inferred_cnvs":
        accepted = (
            sources == {"tumor_bam", "allele_counts", "reference_expression"}
            and result["method"] == "Numbat"
            and result["segment_count"] > 0
            and re.fullmatch(r"segs_consensus_\d+\.tsv", result["consensus_segments"])
            and _registered_product(
                run, result["consensus_segments"].removesuffix(".tsv")
            )
        )
    else:
        accepted = (
            kind in {"fusions", "rna_editing", "expressed_variants"}
            and sources == {"candidates"}
            and result["method"] == "supplied_candidate_review"
            and result["candidate_count"] > 0
        )
    return (kind, "matched_normal" if matched else "tumor_only") if accepted else ()


def _soma_variants(params, result, ports, run):
    if (
        ports == {"experiment"}
        and result["offline_only"] is True
        and result["n_obs"] > 0
        and result["n_vars"] > 0
        and result["artifact"] == "slice." + params.get("format", "h5ad")
        and _registered_product(run, "slice", result["slice_sha256"])
    ):
        return ("soma_slice",)
    return ()


def _meta_variants(params, result, ports, run):
    primary = params.get("estimator", "REML")
    if ports != {"studies"} or result["estimator"] != primary:
        return ()
    for row in result["rows"]:
        if (
            row["status"] != "fitted"
            or row["k"] < 3
            or row["selected_model"] != primary
            or len(row["leave_one_study_out"]) != row["k"]
        ):
            continue
        return tuple(
            method
            for method in ("REML", "DL")
            if row["models"].get(method, {}).get("method") == method
            and row["models"][method]["interval_method"] == "HKSJ"
            and _finite(row["models"][method]["pooled_effect"])
            and _finite(row["models"][method]["p_value"])
        )
    return ()


_VARIANT_READERS = {
    "longread_isoforms": _longread_variants,
    "multimodal_integration": _integration_variants,
    "repertoire_expansion": _repertoire_variants,
    "tensorqtl": _tensor_variants,
    "ase_wasp2": _ase_variants,
    "somatic_rna": _somatic_variants,
    "soma_slice": _soma_variants,
    "cohort_meta": _meta_variants,
}


def _accepted_variants(run):
    evidence = run.variant_evidence
    if (
        type(evidence) is not VariantEvidence
        or type(evidence.result_json) is not bytes
        or type(evidence.frozen_plan_json) is not bytes
        or len(evidence.frozen_plan_json) > 4 << 20
        or len(evidence.result_json) > 32 << 20
    ):
        return ()
    result_sha = hashlib.sha256(evidence.result_json).hexdigest()
    result_pair = (evidence.result_artifact_id, result_sha)
    if (
        result_pair not in run.graph.artifacts
        or evidence.result_artifact_id
        != "out-" + digest([run.graph.step_id, "result", result_sha])
    ):
        return ()
    try:
        plan = decode_receipt_json(evidence.frozen_plan_json)
        verify_frozen_plan(
            plan, run.graph.session_id, run.graph.plan_id, run.approved_plan_sha256
        )
        result = decode_receipt_json(evidence.result_json)
        kernel = plan["kernel"]
        name, params = kernel["kernel_id"], kernel["parameters"]
        ports = set(plan["input_bindings"])
        if not (
            run.graph.accepted_record_id
            == "mcp-receipt-" + run.graph.step_id + "-completed"
            and _SESSION_ID.fullmatch(run.graph.step_id)
            and _DIGEST.fullmatch(run.graph.worker_request_sha256 or "")
            and result["request_sha256"] == run.graph.worker_request_sha256
            and plan["plan_kind"] == "tier1_kernel"
            and plan["execution_lane"] == "tier1_curated"
            and plan["runtime_pin"]["oci_image_digest"]
            == "sha256:" + run.graph.runtime_sha256
            and name == result["operation"] == run.binding.operation_id
            and kernel["version"] == run.binding.version
            and committed_tier1_route(name, parameters=params) == run.binding.route
            and result["status"] == "completed"
            and result["clinical_release_allowed"] is False
            and set(result["source_sha256"]) == ports
            and set(result["source_sha256"].values()) <= set(plan["session_roots"])
        ):
            return ()
        return tuple(
            v
            for v in _VARIANT_READERS[name](params, result, ports, run)
            if v in COMMITTED_M4_VARIANTS[name]
        )
    except (
        OperationBlocked,
        ValueError,
        TypeError,
        KeyError,
        AttributeError,
        OverflowError,
        RecursionError,
    ):
        return ()


@dataclass(frozen=True, slots=True)
class CommittedExecutionCoverage:
    """M0–M4 release result. Only catalogue bindings enter its denominator."""

    verified: dict[str, VerifiedRun]
    blockers: dict[str, str]
    verified_variants: dict[str, dict[str, VerifiedRun]]
    missing_variants: dict[str, tuple[str, ...]]
    offline_private_verified: bool
    multifamily_resume_verified: bool
    uncatalogued_kernels: tuple[str, ...]
    unregistered_kernels: tuple[str, ...]

    @property
    def release_ready(self) -> bool:
        return (
            len(self.verified) == len(COMMITTED_TIER1_CATALOGUE)
            and not self.blockers
            and not self.missing_variants
            and self.offline_private_verified
            and self.multifamily_resume_verified
            and not self.uncatalogued_kernels
            and not self.unregistered_kernels
        )


def _collect_binding(name, proofs, reason, verified, variants, blockers, runs):
    for run in proofs:
        if name in COMMITTED_M4_VARIANTS:
            observed = _accepted_variants(run)
            if not observed:
                continue
            for variant in observed:
                variants[name].setdefault(variant, run)
        prior_receipt = runs.setdefault(run.graph.receipt_sha256, run)
        if prior_receipt != run:
            raise ValueError("Conflicting identities for a verified execution receipt")
        prior = verified.get(name)
        if prior is None or run.graph.receipt_sha256 < prior.graph.receipt_sha256:
            verified[name] = run
        blockers.pop(name, None)
    if name not in verified:
        blockers[name] = reason or "method_or_entry_witness_missing"


def evaluate_committed_execution_coverage(
    bindings: Iterable[ExecutorBinding],
    *,
    observe: EvidenceReader,
    registered_kernels: Iterable[str],
) -> CommittedExecutionCoverage:
    """Check the release manifest against the live catalogue and installed runs.

    The broader question-inventory diagnostic above includes exploratory methods.
    It cannot authorize this release. A physical intake or a Tier 2 method with
    the same operation name supplies no Tier 1 evidence.
    """
    registered = set(registered_kernels)
    frozen = set(COMMITTED_TIER1_CATALOGUE)
    inventory = set(execution_inventory())
    catalogue_routes = set(COMMITTED_TIER1_CATALOGUE.values()) | {
        committed_tier1_route("somatic_rna", parameters={"kind": "inferred_cnvs"}),
        committed_tier1_route("tensorqtl", parameters={"assay": "donor_pseudobulk"}),
        committed_tier1_route("ase_wasp2", parameters={"assay": "single_cell"}),
    }
    known = inventory | catalogue_routes
    runs: dict[str, VerifiedRun] = {}
    verified: dict[str, VerifiedRun] = {}
    variants: dict[str, dict[str, VerifiedRun]] = defaultdict(dict)
    blockers = dict.fromkeys(sorted(frozen), "installed_fixture_run_missing")
    for binding in bindings:
        if type(binding) is not ExecutorBinding:
            raise ValueError("Invalid registered RNA executor binding")
        if (
            binding.route.operation_id is None
            or binding.method_contract_sha256 is not None
        ):
            continue
        if not _binding_is_valid(binding, known, set()):
            raise ValueError("Invalid registered RNA executor binding")
        proofs, reason = _verified_reads(binding, observe)
        name = binding.operation_id
        eligible = (
            name in registered
            and binding.version == "1"
            and binding.route in catalogue_routes | _WORKBENCH_BINDINGS
        )
        if eligible:
            _collect_binding(name, proofs, reason, verified, variants, blockers, runs)
    missing = {
        name: tuple(v for v in required if v not in variants[name])
        for name, required in COMMITTED_M4_VARIANTS.items()
    }
    missing = {name: required for name, required in missing.items() if required}
    for name in missing:
        verified.pop(name, None)
        blockers.setdefault(name, "method_or_entry_witness_missing")
    return CommittedExecutionCoverage(
        verified=verified,
        blockers=blockers,
        verified_variants=dict(variants),
        missing_variants=missing,
        offline_private_verified=any(
            run.scope == "offline_private" for run in runs.values()
        ),
        multifamily_resume_verified=_resume_verified(runs),
        uncatalogued_kernels=tuple(sorted(registered - frozen)),
        unregistered_kernels=tuple(sorted(frozen - registered)),
    )
