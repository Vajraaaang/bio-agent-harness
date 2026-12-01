"""Fixed mounted ports shared by the M2 forensic and droplet QC adapters."""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from pathlib import Path

from devbench.core._files import hash_bounded_file

B1_RESULT_MAX_BYTES = 32 * 1024**2


@dataclass(frozen=True)
class OutputPort:
    filename: str
    kind: str
    format: str
    representation: str = "derived_summary"


# Workers return the subset of these ports they actually produced. Successful
# ambient adjustment also requires the quarantined matrix and its receipt.
OUTPUTS = {
    "result": OutputPort("result.json", "table", "json"),
    "plot_sidecar": OutputPort("plot_sidecar.json", "plot_sidecar", "json"),
    "metrics": OutputPort("metrics.parquet", "table", "parquet"),
    "adjusted": OutputPort(
        "adjusted.h5ad", "expression_matrix", "h5ad", "ambient_adjusted_counts"
    ),
}
KERNEL_AXES = {
    "donor_forensics": "A1",
    "scrna_ambient_decontamination": "A2",
    "snrna_droplet_qc": "A2",
    "scrna_doublets": "A2",
}


def source_digest(path: Path) -> str:
    if not path.is_dir():
        return hash_bounded_file(path, 1 << 40)
    # Match the daemon's directory Merkle framing without importing its service.
    if path.resolve(strict=True) != path or not path.is_absolute():
        raise ValueError("Expected canonical directory")
    count = 0

    def branch(folder, depth):
        nonlocal count
        if depth > 32:
            raise ValueError("Directory nesting exceeds budget")
        h = hashlib.sha256(b"devbench.input-tree/1\0")
        entries = []
        for entry in folder.iterdir():
            count += 1
            if count > 200_000 or entry.is_symlink():
                raise ValueError("Unadmitted directory member")
            entries.append(entry)
        for entry in sorted(entries):
            if entry.is_dir():
                kind, digest = "dir", branch(entry, depth + 1)
            else:
                kind, digest = "file", hash_bounded_file(entry, 1 << 40)
            h.update(
                json.dumps([kind, entry.name, digest], separators=(",", ":")).encode()
                + b"\n"
            )
        return h.hexdigest()

    return branch(path, 0)


# Mounted wave-two adapters expose Parameters and run_m2(op, paths, params, outputs).
WAVE2_KERNELS = {
    "scrna_integrate_qualified": "rna_kernels.scrna_cross_species",
    "scrna_cross_species_integrate": "rna_kernels.scrna_cross_species",
    "scrna_annotate_cells": "rna_kernels.scrna_annotation",
    "scrna_clusterde": "rna_kernels.scrna_clusterde",
    "scrna_cadet": "rna_kernels.scrna_cadet",
    "scrna_nb_countsplit": "rna_kernels.scrna_nb_countsplit",
}
OUTPUTS["embedding"] = OutputPort(
    "embedding.h5ad", "expression_matrix", "h5ad", "integrated_latent_or_graph"
)

WAVE2_AXES = {
    "scrna_integrate_qualified": ("B7", "C2"),
    "scrna_cross_species_integrate": ("B7",),
    "scrna_annotate_cells": ("B2", "C2"),
    "scrna_clusterde": ("B2",),
    "scrna_cadet": ("B2",),
    "scrna_nb_countsplit": ("B2",),
}
KERNEL_AXES.update({name: axes[0] for name, axes in WAVE2_AXES.items()})
OUTPUTS.update(
    {
        "clustering_counts": OutputPort("clustering.h5ad", "expression_matrix", "h5ad"),
        "inference_counts": OutputPort("inference.h5ad", "expression_matrix", "h5ad"),
    }
)


def wave2_outputs(operation):
    ports = {"result", "plot_sidecar"}
    if operation in {"scrna_integrate_qualified", "scrna_cross_species_integrate"}:
        ports.add("embedding")
    if operation == "scrna_nb_countsplit":
        ports.update(("clustering_counts", "inference_counts"))
    return ports


# Wave-three adapters expose a per-operation parameter model and run_m2.
# Each adapter emits result.json and plot_sidecar.json. Receipts bind their
# input_sha256 mapping, operation, calibration_status and clinical release flag.
WAVE3_KERNELS = {
    "scrna_pseudobulk_dreamlet": "rna_kernels.scrna_pseudobulk_de",
    "scrna_nebula_glmm": "rna_kernels.scrna_pseudobulk_de",
    "scrna_lemur_de": "rna_kernels.scrna_pseudobulk_de",
    "scrna_milo_da": "rna_kernels.mounted_milo",
    "scrna_milode": "rna_kernels.mounted_milo",
    "scrna_sccoda": "rna_kernels.scrna_composition",
    "scrna_propeller": "rna_kernels.scrna_propeller",
}
WAVE3_AXES = {
    op: "B1" if module.endswith("scrna_pseudobulk_de") else "B3"
    for op, module in WAVE3_KERNELS.items()
}
KERNEL_AXES.update(WAVE3_AXES)


def wave3_purpose_allowed(name, params, purpose):
    if purpose == "confirmatory":
        return False
    if name == "scrna_milo_da" and params.get("method") == "pertpy":
        return purpose == "method_benchmark"
    return True


# Each wave-four adapter exposes PARAMETERS[operation] and
# run_m2(operation, paths, parameters, outputs, *, epistemic_purpose).
WAVE4_KERNELS = {
    **dict.fromkeys(
        (
            "fit_donor_trajectory",
            "scrna_cellrank2",
            "scrna_lamian",
            "scrna_condiments",
            "scrna_tradeseq",
            "scrna_palantir",
        ),
        "rna_kernels.scrna_trajectories",
    ),
    "rna_decoupler_consensus": "rna_kernels.pathways",
    "rna_scenic_plus": "rna_kernels.pathways",
    "scrna_ccc_liana": "rna_kernels.scrna_ccc_liana",
    "scrna_multinichenet": "rna_kernels.scrna_ccc_liana",
    **dict.fromkeys(
        ("scrna_sceptre", "scrna_mixscape", "scrna_cinema_ot"),
        "rna_kernels.scrna_perturbation",
    ),
}
WAVE4_AXES = {
    op: {
        "rna_kernels.scrna_trajectories": "B6",
        "rna_kernels.pathways": "B5",
        "rna_kernels.scrna_ccc_liana": "B9",
        "rna_kernels.scrna_perturbation": "B10",
    }[module]
    for op, module in WAVE4_KERNELS.items()
}
KERNEL_AXES.update(WAVE4_AXES)


def write_wave4_outputs(operation, paths, parameters, outputs, result, sidecar):
    """Seal the finite solver result and its companion plot data."""
    result = {
        "sample_count": sidecar["sample_count"],
        "donor_count": sidecar["donor_count"],
        **result,
        "plot_axis_labels": sidecar["axis_labels"],
        "plot_transformations": sidecar["transformations"],
        "operation": operation,
        "parameters": parameters,
        "input_sha256": {port: source_digest(path) for port, path in paths.items()},
        "calibration_status": "uncalibrated_L1",
        "claim_tier": "L1_execution_verified",
        "clinical_release_allowed": False,
    }
    files = {}
    for port, payload in (("result", result), ("plot_sidecar", sidecar)):
        path = outputs / OUTPUTS[port].filename
        with path.open("x", encoding="utf-8") as stream:
            json.dump(
                payload, stream, sort_keys=True, allow_nan=False, separators=(",", ":")
            )
        files[port] = path
    return files
