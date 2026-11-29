"""Offline M4 worker entry point. Only registered operations consume mounted inputs."""

from __future__ import annotations

import importlib
import json
import re
import sys
from pathlib import Path

from devbench.core._files import hash_bounded_file, read_bounded_json
from devharness_core.provenance import hash_artifact

MODULES = {
    "longread_isoforms": "longread_isoforms",
    "multimodal_integration": "multimodal_repertoire",
    "repertoire_expansion": "multimodal_repertoire",
    "tensorqtl": "eqtl_ase_somatic",
    "ase_wasp2": "eqtl_ase_somatic",
    "somatic_rna": "eqtl_ase_somatic",
    "soma_slice": "soma_intake",
    "cohort_meta": "meta_analysis",
}
INPUT_LIMIT = 16 << 30
OUTPUT_LIMIT = 512 << 20


def fingerprint(path, limit):
    return hash_artifact(path, max_bytes=limit, max_entries=200000)["sha256"]


def checked_mounts(inputs, req):
    mounts = {}
    for port, item in req["bindings"].items():
        name = item["name"]
        if (
            not re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9._-]{0,127}", name)
            or name == "request.json"
        ):
            raise ValueError("invalid input member")
        mount = inputs / name
        snapshot = item.get("storage") == "immutable_soma_snapshot"
        if snapshot:
            # Only the coordinator can construct this request and its read-only mount.
            if (
                req["operation"] != "soma_slice"
                or port != "experiment"
                or not mount.is_dir()
                or not re.fullmatch(r"[0-9a-f]{64}", item["sha256"])
                or item["sha256"] != req["source_sha256"][port]
            ):
                raise ValueError("invalid SOMA snapshot binding")
        elif fingerprint(mount, INPUT_LIMIT) != item["sha256"]:
            raise ValueError("mounted input digest mismatch")
        mounts[port] = mount
    if {p.name for p in inputs.iterdir()} != {
        "request.json",
        *(p.name for p in mounts.values()),
    }:
        raise ValueError("unexpected mounted input")
    return mounts


def run(inputs: Path, outputs: Path, identity: str):
    path = inputs / "request.json"
    if hash_bounded_file(path, 1 << 20) != identity or any(outputs.iterdir()):
        raise ValueError("invalid mounted request identity or output directory")
    req = read_bounded_json(path, 1 << 20)
    if set(req) != {"operation", "parameters", "bindings", "source_sha256"}:
        raise ValueError("invalid M4 request")
    mounts = checked_mounts(inputs, req)
    op = req["operation"]
    kernel = importlib.import_module("rna_kernels." + MODULES[op])
    result = kernel.execute(op, mounts, req["parameters"], outputs)
    if result.get("clinical_release_allowed") is not False:
        raise ValueError("missing clinical release boundary")
    # Keep an explicit deferral in the diagnostic output. It never completes a binding.
    status = result.get("status")
    result.update(
        operation=op, request_sha256=identity, source_sha256=req["source_sha256"]
    )
    if op == "soma_slice":
        result["source_experiment_sha256"] = req["source_sha256"]["experiment"]
    (outputs / "result.json").write_text(
        json.dumps(result, allow_nan=False, sort_keys=True)
    )
    members = {p.name: fingerprint(p, OUTPUT_LIMIT) for p in outputs.iterdir()}
    (outputs / "summary.json").write_text(
        json.dumps(
            {
                "request_sha256": identity,
                "output_sha256": members,
                "status": status,
            },
            allow_nan=False,
            sort_keys=True,
        )
    )


if __name__ == "__main__":
    run(Path("/inputs"), Path("/outputs"), sys.argv[1])
