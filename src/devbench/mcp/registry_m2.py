"""Bind forensic and QC inputs to the immutable single-cell worker."""

from __future__ import annotations

from pathlib import Path

from devbench.core._files import hash_bounded_file, read_bounded_json
from devbench.engine.workflow_operations import OperationBlocked
from rna_kernels.m2_contract import (
    KERNEL_AXES,
    OUTPUTS,
    WAVE2_KERNELS,
    WAVE3_KERNELS,
    WAVE4_KERNELS,
    wave2_outputs,
)

from ._sources import canonical

RAW = "raw_reads_or_droplets"
COUNTS = "count_1_raw_counts"
WORKER = "rna_kernels.mounted_m2"

# Only named data ports are staged. No tool path, command line or arbitrary
# reference directory is ever read from a kernel parameter.
GENETIC_INPUTS = {
    "bam": (RAW, {"bam"}),
    "bam_index": ("reference_only", {"bai"}),
    "barcodes": ("metadata_only", {"tsv", "txt"}),
    "reference_fasta": ("reference_only", {"fa", "fasta"}),
    "reference_fai": ("reference_only", {"fai"}),
    "donor_vcf": ("reference_only", {"vcf"}),
    "donor_vcf_index": ("reference_only", {"tbi", "csi"}),
    "cell_vcf": (RAW, {"vcf"}),
    "svd_ud": ("reference_only", {"ud"}),
    "svd_mu": ("reference_only", {"mu"}),
    "svd_bed": ("reference_only", {"bed"}),
}


def m2_kernels(cell_assays, images):
    from devbench.core.donor_forensics import DonorForensicsParameters
    from rna_kernels.scrna_upstream_contract import M2_QC_PARAMETERS

    from .registry import Kernel

    models = {"donor_forensics": DonorForensicsParameters, **M2_QC_PARAMETERS}
    return {
        name: Kernel(
            (axis,),
            (COUNTS,),
            models[name].model_json_schema(),
            images,
            cell_assays,
        )
        for name, axis in KERNEL_AXES.items()
        if name not in WAVE2_KERNELS
        and name not in WAVE3_KERNELS
        and name not in WAVE4_KERNELS
    }


def _admitted_ports(name, bindings, params, purpose):
    from devbench.core.donor_forensics import GENETIC_PORTS

    if name == "donor_forensics":
        if purpose == "confirmatory":
            raise OperationBlocked("scientific_refusal")
        method = params.get("genetic_method", "expression_only")
        required = set(GENETIC_PORTS.get(method, ()))
        optional = {p: GENETIC_INPUTS[p] for p in required}
    elif name == "scrna_ambient_decontamination":
        required = set()
        optional = {"raw_droplets": (RAW, {"h5", "h5ad"})}
        if purpose == "confirmatory":
            raise OperationBlocked("scientific_refusal")
        if "raw_droplets" not in bindings and params.get("requested_method") in {
            "cellbender",
            "soupx",
        }:
            raise OperationBlocked("missing_raw_droplet_matrix")
    elif name == "snrna_droplet_qc":
        required = set()
        optional = {"bam_summary": ("metadata_only", {"csv"})}
    else:
        required = set()
        optional = {"qc_metrics": ("derived_summary", {"parquet"})}
    formats = {"h5ad", "zarr"} if name == "donor_forensics" else {"h5ad"}
    allowed = {"expression": (COUNTS, formats), **optional}
    return required, allowed


def validate_bindings(name, bindings, params, purpose):
    if name in WAVE4_KERNELS:
        from .registry_m2_wave4 import validate_wave4

        return validate_wave4(name, bindings, params, purpose)
    if name in WAVE3_KERNELS:
        from .registry_m2_wave3 import validate_wave3

        return validate_wave3(name, bindings, params, purpose)
    if name in WAVE2_KERNELS:
        from .registry_m2_wave2 import validate_wave2

        return validate_wave2(name, bindings, params, purpose)
    return _validate_qc(name, bindings, params, purpose)


def _validate_qc(name, bindings, params, purpose):
    required, allowed = _admitted_ports(name, bindings, params, purpose)
    if (
        not {"expression", *required} <= bindings.keys()
        or bindings.keys() - allowed.keys()
    ):
        raise OperationBlocked("awaiting_information")
    for port, record in bindings.items():
        rep, fmts = allowed[port]
        if (
            record["ref"]["representation_class"] != rep
            or record["detail"].get("source_format", record["ref"]["format"])
            not in fmts
        ):
            raise OperationBlocked("scientific_refusal")
    if name != "donor_forensics" and not bindings["expression"]["detail"].get(
        "count_1_verified"
    ):
        raise OperationBlocked("scientific_refusal")
    if "raw_droplets" in bindings:
        raw = bindings["raw_droplets"]["detail"]
        if not raw.get("raw_unfiltered_declared") or raw.get(
            "count_1_forensics", {}
        ).get("suspected_transformed"):
            raise OperationBlocked("scientific_refusal")
    if "qc_metrics" in bindings:
        qc = bindings["qc_metrics"]
        if (
            not qc["producer_step_id"]
            or qc["detail"].get("qc_expression_sha256")
            != bindings["expression"]["ref"]["sha256"]
        ):
            raise OperationBlocked("input_scope_violation")


def execute_m2(ctx, jobs, rid, plan, bindings, directory, stage, image):
    from .registry_execution import _dispatch
    from .script_runtime import _stage_inputs

    kernel = plan["kernel"]
    name, params = kernel["kernel_id"], kernel["parameters"]
    validate_bindings(name, bindings, params, plan["epistemic_purpose"])
    filenames = {}
    for port, rec in bindings.items():
        fmt = rec["detail"].get("source_format", rec["ref"]["format"])
        extension = "." + fmt
        if Path(rec["path"]).suffix == ".gz":
            extension += ".gz"
        filenames[port] = port + extension
    _stage_inputs(ctx, {filenames[k]: r for k, r in bindings.items()}, stage / "inputs")
    request = {
        "operation": name,
        "parameters": params,
        "primary_count_admitted": bool(
            "expression" in bindings
            and bindings["expression"]["detail"].get("count_1_verified")
            and not bindings["expression"]["detail"].get("donor_conflict_halted")
        ),
        "inputs": {
            port: {
                "filename": filenames[port],
                "sha256": rec["detail"].get("source_sha256") or rec["ref"]["sha256"],
            }
            for port, rec in bindings.items()
        },
    }
    if name in WAVE3_KERNELS or name in WAVE4_KERNELS:
        request["epistemic_purpose"] = plan["epistemic_purpose"]
    if name in WAVE4_KERNELS:
        from .registry_m2_wave4 import bind_wave4_evidence

        bind_wave4_evidence(ctx, plan, bindings, stage, request)
    request_sha = _dispatch(jobs, rid, plan, stage, canonical(request), WORKER, image)
    files = _collect_m2(stage / "outputs", directory, name, request_sha)
    if name == "scrna_cross_species_integrate":
        from .registry_m2_wave2 import verify_homology

        verify_homology(stage / "inputs", filenames, files, params)
    outcome = _outcome(directory, name, params, request, files)
    if name == "scrna_sceptre":
        from rna_kernels.scrna_perturbation import verify_sceptre_result

        verify_sceptre_result(
            read_bounded_json(directory / "result.json", 16 * 1024**2),
            params,
            request["epistemic_purpose"],
            guides_path=stage / "inputs" / filenames["guides"],
        )
    if name in WAVE3_KERNELS and KERNEL_AXES[name] == "B1":
        from rna_kernels.m2_contract import B1_RESULT_MAX_BYTES

        from .registry_m2_b1 import verify_b1_source

        verify_b1_source(
            stage / "inputs" / filenames["expression"],
            read_bounded_json(directory / "result.json", B1_RESULT_MAX_BYTES),
        )

    if name in {"scrna_clusterde", "scrna_cadet"}:
        from devbench.engine.nb_marker_confirmation import verify_m2_marker_execution

        result = read_bounded_json(directory / "result.json", 16 * 1024**2)
        if result.get("method") != name.removeprefix("scrna_"):
            raise OperationBlocked("plan_identity_mismatch")
        evidence = verify_m2_marker_execution(
            result,
            expression_sha256=request["inputs"]["expression"]["sha256"],
            parameters=params,
            request_sha256=request_sha,
            runtime_sha256=image,
            reference_sha256=request["inputs"].get("reference", {}).get("sha256"),
        )
        proof = directory / "marker_proof.json"
        proof.write_bytes(canonical(evidence))
        files["marker_proof"] = {
            "path": proof,
            "kind": "table",
            "format": "json",
            "representation_class": "derived_summary",
        }
        outcome["metrics"]["output_artifacts"] = len(files)
    from .kernel_figures import emit_kernel_figure_artifacts

    files, outcome["tables"] = emit_kernel_figure_artifacts(
        name,
        directory,
        files,
        run_id=rid,
        metrics=outcome["metrics"],
        plan=plan,
        tables=outcome["tables"],
        limitations=outcome["limitations"],
    )
    outcome["files"] = files
    outcome["metrics"]["output_artifacts"] = len(files)
    return outcome


def _collect_m2(outputs, directory, name, request_sha):
    summary = read_bounded_json(outputs / "summary.json", 65536)
    hashes = summary["output_sha256"]
    allowed = {p.filename for p in OUTPUTS.values()}
    if (
        summary["request_sha256"] != request_sha
        or summary["operation"] != name
        or not {"result.json"} <= hashes.keys() <= allowed
        or {p.name for p in outputs.iterdir()} != {"summary.json", *hashes}
    ):
        raise OperationBlocked("plan_identity_mismatch")
    files = {}
    for port, spec in OUTPUTS.items():
        if spec.filename not in hashes:
            continue
        path = outputs / spec.filename
        if (
            path.stat().st_nlink != 1
            or hash_bounded_file(path, 64 * 1024**2) != hashes[spec.filename]
        ):
            raise OperationBlocked("plan_identity_mismatch")
        target = path.rename(directory / spec.filename)
        files[port] = {
            "path": target,
            "kind": spec.kind,
            "format": spec.format,
            "representation_class": spec.representation,
        }
    return files


def _verify_wave2(name, result, request, files):
    if set(files) != wave2_outputs(name) or result.get("status") != "completed":
        raise OperationBlocked("scientific_refusal")
    if name == "scrna_nb_countsplit":
        if (
            result["counts_sha256"] != request["inputs"]["expression"]["sha256"]
            or result["dispersion_manifest_sha256"]
            != request["inputs"]["split_dispersion"]["sha256"]
            or any(
                result[p + "_sha256"]
                != hash_bounded_file(files[p]["path"], 64 * 1024**2)
                for p in ("clustering_counts", "inference_counts")
            )
        ):
            raise OperationBlocked("plan_identity_mismatch")
    if result.get("clinical_release_allowed") is not False:
        raise OperationBlocked("scientific_refusal")
    if name == "scrna_annotate_cells" and (
        result.get("e5_promoted") is not False
        or result.get("input_sha256")
        != {p: v["sha256"] for p, v in request["inputs"].items()}
    ):
        raise OperationBlocked("plan_identity_mismatch")
    if (
        "embedding" in files
        and result.get("representation_class") != "integrated_latent_or_graph"
    ):
        raise OperationBlocked("scientific_refusal")
    if not isinstance(
        read_bounded_json(files["plot_sidecar"]["path"], 64 * 1024**2), dict
    ):
        raise OperationBlocked("plan_identity_mismatch")


def _outcome(directory, name, params, request, files):
    from rna_kernels.m2_contract import B1_RESULT_MAX_BYTES

    limit = (
        B1_RESULT_MAX_BYTES
        if name in WAVE3_KERNELS and KERNEL_AXES[name] == "B1"
        else 16 * 1024**2
    )
    result = read_bounded_json(directory / "result.json", limit)
    limits = []
    metrics = {"output_artifacts": len(files)}
    if name in WAVE4_KERNELS:
        from .registry_m2_wave4 import verify_wave4_outcome

        limits.extend(verify_wave4_outcome(name, result, request, files))
    if name in WAVE3_KERNELS:
        from .registry_m2_wave3 import diagnostic_only, verify_wave3

        verify_wave3(name, result, request, files)
        if KERNEL_AXES[name] == "B1":
            rows = result["rows"]
            fitted = [row for row in rows if row["estimate_status"] == "estimated"]
            metrics.update(
                method=result["method"],
                design=result["design"],
                donors=result["donor_count"],
                genes_in_family=len(rows),
                genes_estimated=len(fitted),
                genes_q_at_most_0_05=sum(row["q_value"] <= 0.05 for row in fitted),
                genes_with_complete_lodo=sum(
                    row["lodo_refits"] == row["lodo_expected"] for row in fitted
                ),
                genes_with_lodo_sign_flips=sum(
                    bool(row["lodo_sign_flip_donors"]) for row in fitted
                ),
                top_genes=[
                    {
                        key: row[key]
                        for key in ("gene_id", "effect", "p_value", "q_value")
                    }
                    for row in sorted(
                        fitted,
                        key=lambda row: (
                            row["q_value"],
                            row["p_value"],
                            row["gene_id"],
                        ),
                    )[:5]
                ],
            )
        if diagnostic_only(name, result):
            limits.append("Model diagnostics failed. No effects are available.")
        limits.append("This method has L1 execution evidence in this regime.")
    if name in WAVE2_KERNELS:
        _verify_wave2(name, result, request, files)
    if name == "donor_forensics":
        limits.append(_verify_forensics(result, params, request, files))
    elif result.get("status") == "runtime_unavailable":
        raise OperationBlocked("runtime_prerequisite_missing")
    elif name not in WAVE3_KERNELS and result.get("status") not in {
        "completed",
        "partial",
    }:
        raise OperationBlocked("scientific_refusal")
    if name == "scrna_ambient_decontamination":
        _verify_ambient(result, files, request)
        limits.append(
            "The adjusted sibling supports exploratory ambient sensitivity only."
        )
    return {
        "metrics": metrics,
        "files": files,
        "tables": [],
        "limitations": limits,
    }


def _verify_ambient(result, files, request):
    import h5py

    from devbench.core.hdf5_custody import validate_hdf5_tree
    from rna_kernels.scrna_droplets import AmbientRoute, cellbender_supported

    inputs = request["inputs"]
    tier = "R0" if "raw_droplets" in inputs else "R1"
    expected = {
        "r1_sha256": inputs["expression"]["sha256"],
        "primary_de_representation": COUNTS,
        "representation_class": "ambient_adjusted_counts",
        "epistemic_purpose": "E3",
        "input_matrix_tier": tier,
    }
    if tier == "R0":
        expected["r0_sha256"] = inputs["raw_droplets"]["sha256"]
    if (
        any(result.get(k) != v for k, v in expected.items())
        or result.get("count_1_eligible") is not False
    ):
        raise OperationBlocked("plan_identity_mismatch")
    route = AmbientRoute(**{k: result[k] for k in AmbientRoute.__dataclass_fields__})
    methods = {
        ("R0", "r0_cellbender"): {"cellbender"},
        ("R0", "r0_cpu_soupx_decontx"): {"soupx", "decontx"},
        ("R1", "r1_filtered_only_decontx_heuristic"): {"decontx"},
    }
    if route.ambient_method not in methods.get(
        (tier, route.decontamination_regime), set()
    ):
        raise OperationBlocked("scientific_refusal")
    if route.ambient_method == "cellbender":
        if not cellbender_supported(
            route.cellbender_version
        ) or route.hardware_backend not in {"cpu", "cuda"}:
            raise OperationBlocked("scientific_refusal")
        if route.hardware_backend == "cpu" and not request["parameters"].get(
            "allow_cellbender_cpu"
        ):
            raise OperationBlocked("scientific_refusal")
    elif route.hardware_backend != "cpu" or not route.cellbender_deferred_reason:
        raise OperationBlocked("scientific_refusal")
    with h5py.File(files["adjusted"]["path"], "r") as handle:
        validate_hdf5_tree(handle)
        attrs = {k: result[k] or "" for k in AmbientRoute.__dataclass_fields__}
        attrs["r1_sha256"] = expected["r1_sha256"]
        if tier == "R0":
            attrs["r0_sha256"] = expected["r0_sha256"]
        if (
            any(handle.attrs.get(k) != v for k, v in attrs.items())
            or handle["X"].attrs.get("representation") != "ambient_adjusted_counts"
        ):
            raise OperationBlocked("plan_identity_mismatch")


def _verify_forensics(result, params, request, files):
    from devbench.core._hashing import canonical_sha256
    from devbench.core.donor_forensics import (
        DonorForensicsParameters,
        DonorForensicsReceipt,
    )

    receipt = DonorForensicsReceipt.model_validate(result)
    validated = DonorForensicsParameters.model_validate(params)
    if receipt.input_sha256 != {
        p: v["sha256"] for p, v in request["inputs"].items()
    } or receipt.parameters_sha256 != canonical_sha256(
        validated.model_dump(mode="json")
    ):
        raise OperationBlocked("plan_identity_mismatch")
    if receipt.status == "conflict_halted":
        files["result"]["forensic_conflict_sha256"] = request["inputs"]["expression"][
            "sha256"
        ]
    return receipt.caveat
