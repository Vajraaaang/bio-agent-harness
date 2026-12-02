"""Plan admission and authenticated artifact exchange for mounted M4 extensions."""

from __future__ import annotations

import math
import re
import shutil
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

from devbench.core._files import read_bounded_json
from devbench.core._hashing import contract_json_bytes
from devbench.engine.workflow_operations import OperationBlocked
from devharness_core.provenance import copy_artifact
from rna_kernels.mounted_m4_extensions import (
    INPUT_LIMIT,
    MODULES,
    OUTPUT_LIMIT,
    fingerprint,
)

from ._sources import DirectoryInventory
from .schemas import BOOL, ID, array, enum, integer, obj

NAMES = frozenset(MODULES)
MODULE = "rna_kernels.mounted_m4_extensions"
LATENT = "integrated_latent_or_graph"
SUMMARY = "derived_summary"
PORTS = {
    "longread_isoforms": (
        {"reads_bam", "annotation_gtf", "genome_fasta"},
        {
            "reads_bai",
            "genome_fai",
            "junction_coverage",
            "cage_peaks",
            "polya_peaks",
            "polya_motifs",
        },
    ),
    "multimodal_integration": ({"mudata", "ancestry"}, set()),
    "repertoire_expansion": ({"mudata"}, set()),
    "tensorqtl": (
        {
            "donor_vcf",
            "donor_vcf_index",
            "rna_bams",
            "phenotype_bed",
            "genotype_pcs",
            "expression_covariates",
        },
        set(),
    ),
    "ase_wasp2": (
        {"read1", "read2", "star_index", "donor_vcf", "donor_vcf_index"},
        {"barcodes", "whitelist"},
    ),
    "somatic_rna": (
        set(),
        {
            "candidates",
            "tumor_bam",
            "allele_counts",
            "reference_expression",
            "matched_normal",
        },
    ),
    "soma_slice": ({"experiment"}, set()),
    "cohort_meta": ({"studies"}, set()),
}


def extension_kernels():
    from devbench.engine.m4_images import EXTENSION_PLATFORMS, installed_pins
    from rna_kernels.eqtl_ase_somatic import (
        ASEParameters,
        QTLParameters,
        SomaticParameters,
    )

    from .registry import Kernel

    soma = {
        "obs_value_filter": ID,
        "var_value_filter": ID,
        "obs_coords": array(integer(), 100000),
        "var_coords": array(integer(), 50000),
        "measurement": ID,
        "X_name": ID,
        "format": enum("zarr", "h5ad"),
        "max_obs": integer(1, 100000),
        "max_vars": integer(1, 50000),
        "max_entries": integer(1, 12500000),
    }
    tensor = QTLParameters.model_json_schema()
    tensor["properties"].update(method=enum("tensorQTL"), tier=enum(1))
    manifest = {
        "longread_isoforms": (
            ("B4",),
            ("raw_reads_or_droplets", "reference_only"),
            ("long_read_rna_seq", "long_read", "bulk_rnaseq"),
            obj(
                {
                    "engine": enum("bambu", "isoquant"),
                    "data_type": enum("nanopore", "pacbio_ccs"),
                    "threads": integer(1, 2),
                },
                (),
            ),
        ),
        "multimodal_integration": (
            ("A3",),
            ("metadata_only",),
            ("cite_seq", "multiome", "multimodal"),
            obj(
                {
                    "model": enum("totalVI", "MultiVI"),
                    "allow_cpu": BOOL,
                    "max_epochs": integer(1, 400),
                    "seed": integer(0, 2**32 - 1),
                },
                ("model",),
            ),
        ),
        "repertoire_expansion": (
            ("A3", "B3"),
            ("metadata_only",),
            ("vdj", "immune_repertoire", "multimodal"),
            obj({"contrast": array(ID, 2, 2), "lodo": BOOL}, ()),
        ),
        "cohort_meta": (
            ("C1",),
            (SUMMARY,),
            ("meta_analysis", "cross_cohort", "bulk_rnaseq"),
            obj(
                {
                    "gene_universe": enum("shared", "union"),
                    "estimator": enum("REML", "DL"),
                    "numerator": ID,
                    "denominator": ID,
                },
                ("gene_universe", "numerator", "denominator"),
            ),
        ),
        "soma_slice": (
            ("A0",),
            ("metadata_only",),
            ("tiledbsoma", "single_cell", "scrna_seq"),
            obj(soma, ()),
        ),
        "tensorqtl": (
            ("B11",),
            ("reference_only", "raw_reads_or_droplets"),
            ("bulk_rnaseq", "donor_pseudobulk", "eqtl"),
            tensor,
        ),
        "ase_wasp2": (
            ("B11",),
            ("reference_only", "raw_reads_or_droplets"),
            ("bulk_rnaseq", "scrna_seq", "ase"),
            ASEParameters.model_json_schema(),
        ),
        "somatic_rna": (
            ("B11",),
            (),
            ("tumor_rna", "bulk_rnaseq", "scrna_seq"),
            SomaticParameters.model_json_schema(),
        ),
    }
    return {
        name: Kernel(
            axes,
            reps,
            schema,
            frozenset(
                img
                for img, arch in EXTENSION_PLATFORMS.items()
                if name != "longread_isoforms" or arch == "linux/amd64"
            )
            | (
                installed_pins("multimodal_cuda")
                if name == "multimodal_integration"
                else frozenset()
            ),
            frozenset(assays),
        )
        for name, (axes, reps, assays, schema) in manifest.items()
    }


def _required_ports(name, bound, params):
    required, optional = PORTS[name]
    if name == "somatic_rna":
        required = (
            {"tumor_bam", "allele_counts", "reference_expression"}
            if params["kind"] == "inferred_cnvs"
            else {"candidates"}
        )
        if params["kind"] == "tumor_vs_normal_de":
            raise OperationBlocked("scientific_refusal")
        optional = {"matched_normal"}
        if ("matched_normal" in bound) != params["matched_normal_present"]:
            raise OperationBlocked("scientific_refusal")
    if name == "multimodal_integration":
        extra = {
            port
            for port in bound
            if re.fullmatch(r"raw_(rna|prot|atac)_[a-z0-9_]{1,48}", port)
        }
        if not extra or any(
            not bound[port]["detail"].get("count_1_verified")
            or bound[port]["detail"].get("source_format") != "h5ad"
            for port in extra
        ):
            raise OperationBlocked("scientific_refusal")
        optional = optional | extra
    return required, optional


def validate(name, bound, params, purpose):
    required, optional = _required_ports(name, bound, params)
    if not required <= bound.keys() <= required | optional:
        raise OperationBlocked("awaiting_information")
    if purpose == "confirmatory":
        raise OperationBlocked("scientific_refusal")
    if name == "tensorqtl" and (
        params.get("method", "tensorQTL") != "tensorQTL" or params.get("tier", 1) != 1
    ):
        raise OperationBlocked("scientific_refusal")
    if "mudata" in bound and bound["mudata"]["detail"].get("source_format") not in {
        "h5mu",
        "mudata_zarr",
    }:
        raise OperationBlocked("scientific_refusal")
    if (
        name == "soma_slice"
        and bound["experiment"]["detail"].get("source_format") != "tiledbsoma"
    ):
        raise OperationBlocked("scientific_refusal")
    if name == "multimodal_integration":
        sha = bound["ancestry"]["detail"].get("source_sha256")
        if not sha or sha != bound["mudata"]["detail"].get("modality_ancestry_sha256"):
            raise OperationBlocked("scientific_refusal")


def admit_extension_plan(plan, kernel, bound):
    name = kernel.get("kernel_id")
    if name not in NAMES:
        return False
    for variant in (plan.get("sweep_spec") or {}).get("parameter_sets", [{}]):
        validate(
            name, bound, {**kernel["parameters"], **variant}, plan["epistemic_purpose"]
        )
    return True


def _stage_bindings(inputs, bound):
    sources, bindings = {}, {}
    for port, record in bound.items():
        path = Path(record["path"])
        if not re.fullmatch(r"[a-z][a-z0-9_]{0,63}", port):
            raise OperationBlocked("invalid_request")
        expected = record["detail"].get("source_sha256") or record["ref"]["sha256"]
        ext = "".join(path.suffixes[-2:]) if path.suffix == ".gz" else path.suffix
        target = inputs / (
            port + (ext if re.fullmatch(r"(\.[A-Za-z0-9]+){1,2}", ext) else "")
        )
        if (
            port == "experiment"
            and record["detail"].get("source_format") == "tiledbsoma"
        ):
            from .soma_snapshot import freeze_local_experiment

            freeze_local_experiment(path, target, record["ref"]["size_bytes"])
            if DirectoryInventory(target, math.inf).sha256 != expected:
                raise OperationBlocked("plan_identity_mismatch")
            bindings[port] = {
                "name": target.name,
                "sha256": expected,
                "storage": "immutable_soma_snapshot",
            }
            sources[port] = expected
            continue
        copied = copy_artifact(path, target, max_bytes=INPUT_LIMIT, max_entries=200000)
        identity = (
            DirectoryInventory(target, math.inf).sha256
            if target.is_dir()
            else copied["sha256"]
        )
        if identity != expected:
            raise OperationBlocked("plan_identity_mismatch")
        bindings[port] = {"name": target.name, "sha256": copied["sha256"]}
        sources[port] = expected
    return sources, bindings


def execute_extension(jobs, rid, plan, bound, directory, stage, image):
    from .registry_execution import _dispatch
    from .registry_m4_bulk import _file

    name = plan["kernel"]["kernel_id"]
    params = dict(plan["kernel"]["parameters"])
    validate(name, bound, params, plan["epistemic_purpose"])
    sources, bindings = _stage_bindings(stage / "inputs", bound)
    if name == "soma_slice":
        from .soma_snapshot import control_rss

        peak = control_rss()
        params.update(
            classification=plan["data_classification"],
            offline_only=True,
            control_peak_rss_bytes=peak,
            source_soma_uri=Path(bound["experiment"]["path"]).as_uri(),
        )
    req = {
        "operation": name,
        "source_sha256": sources,
        "bindings": bindings,
        "parameters": params,
    }
    override = {
        k: v
        for k, v in (plan.get("resource_override") or {}).items()
        if v is not None
    }
    profile = {
        "cpus": override.get("cpus", 2),
        "memory_mb": override.get("memory_mb", 2048),
        "pids_limit": 256,
        "scratch_mb": 1024,
        "timeout_sec": override.get("timeout_sec", 14400),
        "gpu": override.get("gpu", False),
    }
    identity = _dispatch(
        jobs, rid, plan, stage, contract_json_bytes(req), MODULE, image, profile=profile
    )
    out = stage / "outputs"
    summary = _check_outputs(out, name, identity, sources)
    files = _publish_products(out, directory, summary["output_sha256"])
    replay = directory / "replay.json"
    replay.write_bytes(contract_json_bytes({"request": req, "summary": summary}))
    files["replay"] = _file(replay)
    if name in {
        "longread_isoforms",
        "repertoire_expansion",
        "multimodal_integration",
        "somatic_rna",
        "ase_wasp2",
    }:
        # Standalone imports of archived products retain the same scientific ceiling.
        files["replay"]["m4_exploratory_members"] = list(
            summary["output_sha256"].values()
        )
        for artifact in files.values():
            artifact["exploratory_ceiling"] = True
            artifact["m4_exploratory_only"] = True
    limits = ["L1 execution in the observed assay and bound inputs."]
    from .kernel_figures import emit_kernel_figure_artifacts

    files, tables = emit_kernel_figure_artifacts(
        name,
        directory,
        files,
        run_id=rid,
        metrics={"output_artifacts": len(files)},
        plan=plan,
        limitations=limits,
    )
    return {
        "files": files,
        "tables": tables,
        "metrics": {"output_artifacts": len(files)},
        "limitations": limits,
    }


def _check_outputs(out, name, identity, sources):
    summary = read_bounded_json(out / "summary.json", 65536)
    members = summary["output_sha256"]
    if summary["request_sha256"] != identity or set(members) | {"summary.json"} != {
        p.name for p in out.iterdir()
    }:
        raise OperationBlocked("plan_identity_mismatch")
    for member, sha in members.items():
        if (
            not re.fullmatch(r"[a-zA-Z0-9_][a-zA-Z0-9_.-]{0,127}", member)
            or fingerprint(out / member, OUTPUT_LIMIT) != sha
        ):
            raise OperationBlocked("plan_identity_mismatch")
    result = read_bounded_json(out / "result.json", 32 << 20)
    if (
        result["request_sha256"] != identity
        or result["source_sha256"] != sources
        or result["operation"] != name
        or result["clinical_release_allowed"] is not False
        or "result.json" not in members
    ):
        raise OperationBlocked("plan_identity_mismatch")
    if (
        name == "multimodal_integration"
        and summary["status"] == result["status"] == "deferred"
    ):
        from .schemas import MULTIMODAL_DEFERRALS

        if result.get("deferred_reason") in MULTIMODAL_DEFERRALS:
            raise OperationBlocked(result["deferred_reason"])
    if summary["status"] != "completed" or result["status"] != "completed":
        raise OperationBlocked("scientific_refusal")
    return summary


def _publish_products(out, directory, members):
    from .registry_m4_bulk import _file

    files = {}
    with ZipFile(directory / "products.zip", "x", compression=ZIP_DEFLATED) as archive:
        for member in sorted(members):
            path = out / member
            if path.is_dir():
                for child in sorted(path.rglob("*")):
                    if child.is_file():
                        archive.write(child, child.relative_to(out))
            elif path.suffix in {".tsv", ".h5ad", ".json", ".parquet"}:
                dest = directory / member
                shutil.copyfile(path, dest)
                files[path.stem] = _file(
                    dest, path.suffix[1:], LATENT if member == "latent.tsv" else SUMMARY
                )
            else:
                archive.write(path, member)
    if (directory / "products.zip").stat().st_size > 22:
        files["products"] = _file(
            directory / "products.zip", "zip", SUMMARY, "replay_package"
        )
    else:
        (directory / "products.zip").unlink()
    return files


# Each projection is a measured table with the listed physical fields.
# The file digest, checked slot and declared assay remain visible in its provenance.
PRIMITIVES = {
    "small_rna_counts": ("mirna_id", "small_rna_count"),
    "backsplice_counts": (
        "chrom",
        "backsplice_donor",
        "backsplice_acceptor",
        "backsplice_count",
    ),
    "repeat_counts": ("repeat_family", "repeat_count"),
    "repeat_multimapping_evidence": ("repeat_family", "multimapped_reads"),
    "nascent_rna_measurements": ("gene_id", "nascent_count"),
    "turnover_time_points": ("sample_id", "label_time"),
    "modification_signal": (
        "chrom",
        "position",
        "modification",
        "modified_reads",
        "total_reads",
    ),
    "ribosome_footprint_counts": ("gene_id", "footprint_count"),
    "organism_resolved_summary": ("organism", "gene_id", "assigned_reads"),
    "dual_genome_assignments": (
        "read_id",
        "host_alignment_score",
        "pathogen_alignment_score",
    ),
}


_LABELS = {
    "mirna_id",
    "chrom",
    "repeat_family",
    "gene_id",
    "sample_id",
    "modification",
    "organism",
    "read_id",
}


def _valid_physical_row(key, row):
    try:
        for field in PRIMITIVES[key]:
            value = row[field]
            if not value or not value.strip():
                return False
            if field in _LABELS:
                continue
            numeric = float(value)
            if (
                not math.isfinite(numeric)
                or numeric < 0
                or (field != "label_time" and not numeric.is_integer())
            ):
                return False
        if key == "modification_signal":
            return float(row["total_reads"]) > 0 and float(
                row["modified_reads"]
            ) <= float(row["total_reads"])
        if key == "backsplice_counts":
            return int(row["backsplice_acceptor"]) != int(row["backsplice_donor"])
    except (ValueError, TypeError):
        return False
    return True


def _scan_physical_rows(rows, candidates, until):
    from ._sources import check_time

    distinct = {
        "organism_resolved_summary": ("organism", set()),
        "turnover_time_points": ("label_time", set()),
    }
    n = 0
    for row in rows:
        check_time(until)
        n += 1
        if None in row:
            return []
        candidates = {k for k in candidates if _valid_physical_row(k, row)}
        if not candidates:
            return []
        for k, (field, seen) in distinct.items():
            if k in candidates and len(seen) < 2:
                seen.add(float(row[field]) if field == "label_time" else row[field])
    return (
        sorted(k for k in candidates if k not in distinct or len(distinct[k][1]) >= 2)
        if n
        else []
    )


def physical_slots(path, fmt, sha, until):
    """Validate measurements against the complete bounded registered table."""
    import csv

    from ._sources import pinned_file, text_input

    if fmt not in {"csv", "tsv"}:
        return []
    with pinned_file(path, until, expected=sha) as (stream, _, size):
        if size > 32 << 20:
            return []
        with text_input(stream, path.suffix == ".gz") as handle:
            rows = csv.DictReader(handle, delimiter="," if fmt == "csv" else "\t")
            names = rows.fieldnames or []
            if len(set(names)) != len(names):
                return []
            candidates = {
                k for k, cols in PRIMITIVES.items() if set(cols) <= set(names)
            }
            return _scan_physical_rows(rows, candidates, until) if candidates else []


def comparator_methods(args):
    from rna_kernels.eqtl_ase_somatic import COMPARATORS

    if args.get("axis_b_class") != "B11" or args.get("lane") == "tier1_curated":
        return []
    return [
        {
            "method": name,
            "doi": doi,
            "tier": 2,
            "epistemic_state": "E4",
            "tier1_promoted": False,
            "qualification_required": [
                "ADR-17 donor-permutation U <= 0.075",
                "ADR-16 parity",
            ],
        }
        for name, doi in COMPARATORS.items()
        if not args.get("kernel_ids") or name in args["kernel_ids"]
    ]


def route_multimodal_device(ctx, plan, request, kernel):
    if request["kernel_id"] != "multimodal_integration" or plan.get("graph_steps"):
        return
    override = plan.get("resource_override") or {}
    slots = getattr(getattr(ctx, "supervisor", None), "slots", {})
    if (
        "gpu" not in override
        and slots.get("gpu", 0) > 0
        and kernel["resource_profile"].get("gpu_supported")
    ):
        plan["resource_override"] = {**override, "gpu": True}
