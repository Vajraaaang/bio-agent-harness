"""ADR-41 exploratory routing and release accounting, using synthetic witnesses."""

import json
import runpy
from dataclasses import replace
from hashlib import sha256
from pathlib import Path
from types import SimpleNamespace

import pytest

from devbench.core.rna_answerability import (
    EXPLORATORY_A3_MODALITIES,
    AnswerabilityRequest,
    AttestedMeasurement,
    RuntimeEvidence,
    assess_answerability,
)
from devbench.platform.plugin_jobs import digest
from devbench.platform.rna_execution_coverage import (
    COMMITTED_M4_VARIANTS,
    COMMITTED_TIER1_CATALOGUE,
    ExecutorBinding,
    VariantEvidence,
    committed_tier1_route,
    evaluate_committed_execution_coverage,
)
from tests.test_rna_execution_coverage import _proof


def _digest(value):
    return sha256(value.encode()).hexdigest()


_PRIMITIVES = {
    "small_rna_expression": ("small_rna_counts",),
    "circular_rna_usage": ("backsplice_counts",),
    "repeat_rna_expression": ("repeat_counts", "repeat_multimapping_evidence"),
    "nascent_rna_expression": ("nascent_rna_measurements",),
    "rna_turnover": ("gene_counts", "nascent_rna_measurements", "turnover_time_points"),
    "rna_modification": ("modification_signal",),
    "translation_efficiency": ("gene_counts", "ribosome_footprint_counts"),
    "host_pathogen_expression": (
        "organism_resolved_summary",
        "dual_genome_assignments",
    ),
}


@pytest.mark.parametrize("question", _PRIMITIVES)
def test_a3_specific_physical_measurements_open_only_exploration(question):
    primitives = _PRIMITIVES[question]
    request = AnswerabilityRequest(
        question=question,
        assay="small_rna_seq" if question == "small_rna_expression" else "bulk_rna_seq",
        entry_point="annotated_object",
    )
    measurements = tuple(
        AttestedMeasurement(
            kind=name,
            artifact_sha256=_digest(name),
            receipt_sha256=_digest("attested-" + name),
        )
        for name in primitives
    )
    forged = RuntimeEvidence(
        question=question,
        tier="tier_a",
        operation_id="bulk_de",
        runtime_sha256=_digest("runtime"),
    )
    decision = assess_answerability(request, measurements=measurements, runtime=forged)
    assert (decision.status, decision.axis_b_class, decision.claim_tier) == (
        "tier2_exploratory_only",
        "B_OPEN",
        "L1_execution_verified",
    )
    assert decision.claim_scope == "exploratory_only"
    assert decision.claim_tier_ceiling == "L1_execution_verified"
    assert decision.route_disposition == "tier2_exploratory_route"
    assert decision.execution_route == "tier2_exploratory_route"
    assert decision.promotion_gate == "E4" and decision.runtime is None
    assert decision.clinical_release_allowed is False

    for measurement in measurements:
        partial = tuple(item for item in measurements if item != measurement)
        refusal = assess_answerability(request, measurements=partial, runtime=forged)
        assert refusal.reason == "scientific_refusal"
        assert refusal.epistemic_state == "E_ABSTAIN"
        assert refusal.route_disposition == "deferred_post_m4"
        assert refusal.claim_tier_ceiling == "none"
        assert len(refusal.missing_measurements) == 1
        assert measurement.kind in refusal.missing_measurements[0]
        assert refusal.execution_route is None and refusal.claim_tier == "none"


def _binding(name):
    return ExecutorBinding(
        committed_tier1_route(name), name, "1", "1" * 64, "2" * 64, ("h5ad",)
    )


def _evaluate(observed, registered=COMMITTED_TIER1_CATALOGUE):
    return evaluate_committed_execution_coverage(
        observed, observe=observed.__getitem__, registered_kernels=registered
    )


def test_frozen_obligations_survive_deletion_and_reject_custom_receipts():
    names = set(COMMITTED_TIER1_CATALOGUE)
    assert len(names) == 59
    assert set(_PRIMITIVES) == set(EXPLORATORY_A3_MODALITIES)
    assert not names.intersection(_PRIMITIVES)
    assert {
        "matrix_audit",
        "bulk_splicing",
        "scrna_cellrank2",
        "scrna_clusterde",
        "spatial_svg",
        "longread_isoforms",
        "multimodal_integration",
        "repertoire_expansion",
        "tensorqtl",
        "ase_wasp2",
        "somatic_rna",
        "soma_slice",
        "cohort_meta",
    } <= names
    binding = _binding("cohort_meta")
    custom = replace(binding, method_contract_sha256="8" * 64)
    incorrect_version = replace(binding, version="2")
    observed = {
        custom: (_proof(custom, step="custom", receipt="3" * 64),),
        incorrect_version: (_proof(incorrect_version, step="v2", receipt="4" * 64),),
    }
    result = _evaluate(observed, (names - {"soma_slice"}) | {"unfrozen_method"})
    assert not result.release_ready and not result.verified
    assert set(result.blockers) == names
    assert result.unregistered_kernels == ("soma_slice",)
    assert result.uncatalogued_kernels == ("unfrozen_method",)


def test_every_committed_binding_needs_matching_receipts_and_cross_fixture_gates():
    bindings = [_binding(name) for name in COMMITTED_TIER1_CATALOGUE]
    runs = {
        b: (
            replace(
                _proof(
                    b, step="step-" + b.operation_id, receipt=_digest(b.operation_id)
                ),
                scope="synthetic",
            ),
        )
        for b in bindings
    }
    report = _evaluate(runs)
    assert set(report.verified) == set(COMMITTED_TIER1_CATALOGUE) - set(
        COMMITTED_M4_VARIANTS
    )
    assert report.missing_variants == COMMITTED_M4_VARIANTS
    assert (
        not report.offline_private_verified and not report.multifamily_resume_verified
    )
    assert not report.release_ready
    # Unit-test evidence only. This cannot enter the installed-plugin release CLI.
    parent, child = _binding("matrix_audit"), _binding("network_motif_enrichment")
    parent_run = replace(runs[parent][0], scope="offline_private")
    runs[parent] = (parent_run,)
    receipt = parent_run.graph.receipt_sha256
    runs[child] = (
        replace(
            runs[child][0],
            scope="offline_private",
            dependency_receipts=(receipt,),
            resumed_from_receipt_sha256=receipt,
        ),
    )
    report = _evaluate(runs)
    assert report.offline_private_verified and report.multifamily_resume_verified
    assert not report.release_ready and report.missing_variants == COMMITTED_M4_VARIANTS
    runs[child] = (replace(runs[child][0], studio=parent_run.studio),)
    report = _evaluate(runs)
    assert not report.release_ready
    assert report.blockers[child.operation_id] == "execution_evidence_mismatch"


@pytest.mark.parametrize(
    "phase,outcome",
    [
        ("setup", "skipped"),
        ("call", "failed"),
        ("teardown", "failed"),
        ("call", "passed"),
    ],
)
def test_fixture_receipts_are_published_only_after_clean_teardown(phase, outcome):
    root = Path(__file__).resolve().parents[1]
    collector = runpy.run_path(str(root / "scripts/verify_rna_execution_release.py"))[
        "ReleaseObservations"
    ]()
    binding = _binding("longread_isoforms")
    proof = _proof(binding, step="longread", receipt="3" * 64)
    collector.pytest_runtest_logstart("case", None)
    collector.expect(binding)
    collector.record(binding, proof)
    for when in ("setup", "call", "teardown"):
        status = outcome if when == phase else "passed"
        collector.pytest_runtest_logreport(
            SimpleNamespace(
                nodeid="case", when=when, passed=status == "passed", outcome=status
            )
        )
    collector.pytest_runtest_logfinish("case", None)
    assert collector.observe(binding) == ((proof,) if outcome == "passed" else ())


def _variant_run(name, params, ports, output, products=(), *, route=None):
    # These are synthetic accounting records. The installed release runner
    # collects only its own workflow tests; it never imports this helper.
    route = route or committed_tier1_route(name, parameters=params)
    binding = replace(_binding(name), route=route)
    proof = _proof(binding, step=name, receipt=digest([name, params, output]))
    inputs = {p: {"artifact_id": p, "sha256": _digest(p)} for p in ports}
    plan = {
        "session_id": proof.graph.session_id,
        "plan_id": proof.graph.plan_id,
        "kernel": {"kernel_id": name, "version": "1", "parameters": params},
        "plan_kind": "tier1_kernel",
        "execution_lane": "tier1_curated",
        "runtime_pin": {"oci_image_digest": "sha256:" + binding.runtime_sha256},
        "input_bindings": inputs,
        "session_roots": [v["sha256"] for v in inputs.values()],
    }
    raw = json.dumps(
        {
            "status": "completed",
            "clinical_release_allowed": False,
            "operation": name,
            "request_sha256": _digest("dispatched"),
            "source_sha256": {p: v["sha256"] for p, v in inputs.items()},
            **output,
        }
    ).encode()
    result_hash = sha256(raw).hexdigest()
    artifacts = {port: _digest(port) for port in products} | {"result": result_hash}
    rid = _digest("run" + proof.graph.attempt_id)[:32]
    accepted = [
        ("out-" + digest([rid, port, sha]), sha) for port, sha in artifacts.items()
    ]
    readback = replace(
        proof.graph,
        plan_sha256=digest(plan),
        artifacts=tuple(accepted),
        accepted_record_id="mcp-receipt-" + rid + "-completed",
        step_id=rid,
        worker_request_sha256=_digest("dispatched"),
    )
    evidence = VariantEvidence(json.dumps(plan).encode(), accepted[-1][0], raw)
    return replace(
        proof,
        graph=readback,
        studio=readback,
        approved_plan_sha256=digest(plan),
        variant_evidence=evidence,
    )


def test_two_longread_methods_need_distinct_approved_and_accepted_outputs():
    def run(method, output=None, status="completed"):
        return _variant_run(
            "longread_isoforms",
            {"engine": method},
            ("reads_bam", "annotation_gtf", "genome_fasta"),
            {
                "engine": output or method,
                "status": status,
                "sqanti3_version": "6.1",
                "isoform_dispositions": {"FSM": 1},
            },
            ("isoforms", "classification"),
        )

    bambu, isoquant = run("bambu"), run("isoquant")
    mismatch = run("isoquant", output="bambu")
    for alternative in (bambu, mismatch, run("isoquant", status="abstained")):
        report = _evaluate({bambu.binding: (bambu, alternative)})
        assert report.missing_variants["longread_isoforms"] == ("isoquant",)
        assert "longread_isoforms" not in report.verified
    assert "longread_isoforms" in _evaluate({bambu.binding: (bambu, isoquant)}).verified
    for altered in (
        replace(
            isoquant.variant_evidence,
            frozen_plan_json=bambu.variant_evidence.frozen_plan_json,
        ),
        replace(
            isoquant.variant_evidence, result_json=bambu.variant_evidence.result_json
        ),
        replace(
            isoquant.variant_evidence,
            result_artifact_id=bambu.variant_evidence.result_artifact_id,
        ),
    ):
        forged = replace(isoquant, variant_evidence=altered)
        assert _evaluate({bambu.binding: (bambu, forged)}).missing_variants[
            "longread_isoforms"
        ] == ("isoquant",)


def test_qtl_needs_right_bam_assay_and_a_fitted_probability():
    params = {"mode": "trans", "assay": "donor_pseudobulk"}
    ports = (
        "rna_bams",
        "donor_vcf",
        "donor_vcf_index",
        "phenotype_bed",
        "genotype_pcs",
        "expression_covariates",
    )
    output = {
        "method": "tensorQTL",
        "tier": 1,
        **params,
        "donor_matches": {"D1": "D1"},
        "rows": [{"fit_status": "fitted", "p_value": 0.12}],
    }
    accepted = _variant_run("tensorqtl", params, ports, output)
    assert (
        accepted.binding.route.entry_point == "alignments"
        and accepted.binding.route.assay == "single_cell_rna_seq"
    )
    assert (
        "donor_pseudobulk.trans"
        in _evaluate({accepted.binding: (accepted,)}).verified_variants["tensorqtl"]
    )
    for bad in (
        _variant_run("tensorqtl", params, ports, {**output, "rows": []}),
        _variant_run(
            "tensorqtl", params, ports, output, route=committed_tier1_route("tensorqtl")
        ),
        _variant_run("tensorqtl", params, set(ports) - {"rna_bams"}, output),
    ):
        assert not _evaluate({bad.binding: (bad,)}).verified_variants["tensorqtl"]


def test_skips_and_xfails_survive_empty_reason_and_deselection():
    collector = runpy.run_path(
        str(
            Path(__file__).resolve().parents[1]
            / "scripts/verify_rna_execution_release.py"
        )
    )["ReleaseObservations"]()
    collector.pytest_runtest_logstart("required_item", None)
    collector.pytest_runtest_logreport(
        SimpleNamespace(
            nodeid="required_item",
            when="call",
            passed=True,
            outcome="passed",
            wasxfail="",
        )
    )
    collector.pytest_deselected([SimpleNamespace(nodeid="deselected_item")])
    assert collector.incomplete_items == {
        "required_item": "xpass",
        "deselected_item": "deselected",
    }


@pytest.mark.parametrize(
    "name,params,ports,output,products,variants",
    [
        (
            "repertoire_expansion",
            {"contrast": ["A", "B"]},
            ("mudata",),
            {
                "engine": "Scirpy",
                "donors_per_arm": {"A": 3, "B": 3},
                "contrast": ["A", "B"],
                "inference": "donor_level_permutation",
                "p_value": 0.5,
            },
            ("donor-expansion",),
            {"scirpy_donor_replicated"},
        ),
        (
            "multimodal_integration",
            {"model": "MultiVI"},
            ("mudata", "ancestry", "raw_rna_a", "raw_atac_b"),
            {
                "model": "MultiVI",
                "representation": "R4",
                "count_inference_allowed": False,
                "modalities": ["rna", "atac"],
            },
            ("latent", "modality-offsets"),
            {"MultiVI"},
        ),
        (
            "somatic_rna",
            {"kind": "inferred_cnvs", "matched_normal_present": False},
            ("tumor_bam", "reference_expression", "allele_counts"),
            {
                "kind": "inferred_cnvs",
                "method": "Numbat",
                "segment_count": 3,
                "consensus_segments": "segs_consensus_2.tsv",
                "somatic_origin_confirmed": False,
                "matched_normal_present": False,
                "origin_disclosure": "tumor_only_RNA_somatic_origin_unconfirmed",
            },
            ("segs_consensus_2",),
            {"inferred_cnvs", "tumor_only"},
        ),
        (
            "somatic_rna",
            {"kind": "rna_editing", "matched_normal_present": True},
            ("candidates", "matched_normal"),
            {
                "kind": "rna_editing",
                "method": "supplied_candidate_review",
                "candidate_count": 2,
                "somatic_origin_confirmed": False,
                "matched_normal_present": True,
                "origin_disclosure": (
                    "declared_matched_normal_supplied_somatic_origin_unconfirmed"
                ),
            },
            (),
            {"rna_editing", "matched_normal"},
        ),
        (
            "soma_slice",
            {},
            ("experiment",),
            {
                "n_obs": 2,
                "n_vars": 3,
                "artifact": "slice.h5ad",
                "slice_sha256": _digest("slice"),
                "offline_only": True,
            },
            ("slice",),
            {"soma_slice"},
        ),
        (
            "ase_wasp2",
            {"assay": "bulk", "mapping_bias_control": "wasp2"},
            ("read1", "read2", "star_index", "donor_vcf", "donor_vcf_index"),
            {
                "method": "wasp2",
                "assay": "bulk",
                "allele_swapping": {
                    "wasp2_map_sha256": "a" * 64,
                    "incomplete_haplotype_sets": 0,
                },
                "claim_scope": "within_sample_allelic_imbalance",
                "findings": [],
                "multiplicity": {"fitted": 1},
                "imbalance_results": "imbalance.tsv",
            },
            ("imbalance", "counts"),
            {"bulk.wasp2"},
        ),
    ],
)
def test_accepted_outputs_only_cover_the_methods_and_physical_inputs_exercised(
    name, params, ports, output, products, variants
):
    run = _variant_run(name, params, ports, output, products)
    report = _evaluate({run.binding: (run,)})
    assert set(report.verified_variants[name]) == variants
    deferred = _variant_run(
        name, params, ports, {**output, "status": "abstained"}, products
    )
    assert _evaluate({deferred.binding: (deferred,)}).verified_variants[name] == {}


def test_verified_c1_binds_both_fits_from_the_actual_worker_output(tmp_path):
    from rna_kernels.meta_analysis import execute
    from tests.test_m4_soma_and_meta_analysis import studies

    path = tmp_path / "studies.json"
    path.write_text(json.dumps({"studies": studies()}))
    params = {"numerator": "case", "denominator": "ctrl", "gene_universe": "shared"}
    output = execute("cohort_meta", {"studies": path}, params, tmp_path)
    run = _variant_run("cohort_meta", params, ["studies"], output)
    assert set(_evaluate({run.binding: (run,)}).verified_variants["cohort_meta"]) == {
        "REML",
        "DL",
    }
    blank = _variant_run("cohort_meta", params, ["studies"], {**output, "rows": []})
    assert not _evaluate({blank.binding: (blank,)}).verified_variants["cohort_meta"]


def test_workbench_compatibility_checks_exact_operation_version_and_route():
    from devbench.platform.rna_execution_coverage import execution_inventory

    expected = next(
        row
        for row in execution_inventory()
        if row.operation_id == "spatial_pattern"
        and row.entry_point == "count_matrix"
        and row.measurements == ("gene_counts", "spatial_coordinates")
    )
    binding = replace(_binding("spatial_pattern"), route=expected)
    for value, expected_credit in (
        (binding, True),
        (replace(binding, version="2"), False),
        (
            replace(binding, route=replace(expected, entry_point="annotated_object")),
            False,
        ),
    ):
        proof = _proof(value, step="spatial", receipt="3" * 64)
        result = _evaluate({value: (proof,)})
        assert ("spatial_pattern" in result.verified) == expected_credit
        assert result.offline_private_verified == expected_credit
