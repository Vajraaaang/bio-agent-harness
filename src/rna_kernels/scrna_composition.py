"""Pinned pertpy scCODA adapter and mounted composition worker."""

from __future__ import annotations

import argparse
import os
import re
import sys
import tempfile
from hashlib import sha256
from pathlib import Path
from typing import Literal

from devbench.core._files import read_bounded_file
from devbench.core.scientific_types import FrozenContract
from devbench.core.scrna_composition import (
    MAX_COMPOSITION_BYTES,
    CompositionInput,
    CompositionResult,
    CompositionSpec,
    Digest,
    ScCODARuntime,
    run_sccoda,
    write_composition_receipt,
)
from devbench.core.scrna_composition_solver import run_pertpy as run_pertpy
from rna_kernels.canonical import canonical_json
from rna_kernels.scrna_upstream_contract import MAX_SUMMARY_BYTES, SUMMARY_FORMAT

COMPOSITION_OPERATION = "scrna_sccoda"


class CompositionRequest(FrozenContract):
    format: Literal["devbench.mounted-sccoda/1"] = "devbench.mounted-sccoda/1"
    input_sha256: Digest
    spec_sha256: Digest
    runtime: ScCODARuntime


def _verified_bytes(path: Path, digest: str, limit: int) -> bytes:
    data = read_bounded_file(path, limit)
    if sha256(data).hexdigest() != digest:
        raise ValueError("Mounted composition input digest mismatch")
    return data


def run_mounted_composition(
    inputs: Path, outputs: Path, request_sha256: str
) -> CompositionResult:
    """Verify mounted inputs and publish a Bayesian receipt with artifact custody."""
    _check_mounts(inputs, outputs, request_sha256)
    raw = _verified_bytes(inputs / "request.json", request_sha256, 8192)
    request = CompositionRequest.model_validate_json(raw)
    if canonical_json(request.model_dump(mode="json")) != raw:
        raise ValueError("Composition request must use its canonical byte encoding")
    data_raw = _verified_bytes(
        inputs / "composition_input.json", request.input_sha256, MAX_COMPOSITION_BYTES
    )
    spec_raw = _verified_bytes(
        inputs / "composition_spec.json", request.spec_sha256, 8192
    )
    data = CompositionInput.model_validate_json(data_raw)
    spec = CompositionSpec.model_validate_json(spec_raw)
    if (
        canonical_json(data.model_dump(mode="json")) != data_raw
        or canonical_json(spec.model_dump(mode="json")) != spec_raw
    ):
        raise ValueError("Composition inputs must use their canonical byte encoding")
    result = run_sccoda(data, spec, runtime=request.runtime)
    _publish_composition(result, outputs, request_sha256)
    return result


def _check_mounts(inputs: Path, outputs: Path, request_sha256: str) -> None:
    if any(
        not path.is_absolute() or path != path.resolve() or not path.is_dir()
        for path in (inputs, outputs)
    ):
        raise ValueError("Expected canonical absolute composition mounts")
    if (
        inputs.is_relative_to(outputs)
        or outputs.is_relative_to(inputs)
        or any(outputs.iterdir())
        or not re.fullmatch(r"[a-f0-9]{64}", request_sha256)
    ):
        raise ValueError("Expected sibling mounts, empty output and request digest")


def _publish_composition(
    result: CompositionResult, outputs: Path, request_sha256: str
) -> None:
    with tempfile.TemporaryDirectory(prefix=".composition-", dir=outputs) as scratch:
        result_path = Path(scratch) / "composition_result.json"
        manifest_path = Path(scratch) / "summary.json"
        digest = write_composition_receipt(result_path, result)
        manifest = {
            "format": SUMMARY_FORMAT,
            "operation": COMPOSITION_OPERATION,
            "request_sha256": request_sha256,
            "claim_scope": "checked_observation",
            "status": "completed" if result.status == "succeeded" else result.status,
            "output_sha256": {result_path.name: digest},
        }
        if result.reason is not None:
            manifest["reason"] = result.reason
        payload = canonical_json(manifest)
        if len(payload) > MAX_SUMMARY_BYTES:
            raise ValueError("Composition worker summary exceeds its byte bound")
        manifest_path.write_bytes(payload)
        published = result_path.rename(outputs / result_path.name)
        try:
            manifest_path.rename(outputs / manifest_path.name)
        except OSError:
            published.unlink(missing_ok=True)
            raise


def main() -> None:
    from devbench.analysis.resources import configure_threads

    configure_threads()
    if sys.platform == "linux":
        # XLA sizes its pools using the visible CPUs within the sandbox quota.
        allowed_cpus = sorted(os.sched_getaffinity(0))
        os.sched_setaffinity(0, allowed_cpus[:2])
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request_sha256")
    args = parser.parse_args()
    run_mounted_composition(Path("/inputs"), Path("/outputs"), args.request_sha256)


if __name__ == "__main__":
    main()


PARAMETERS = {COMPOSITION_OPERATION: CompositionSpec}


def composition_files(op, path, outputs, data, report, sidecar):
    from pydantic_core import to_jsonable_python

    report = to_jsonable_python(report)
    report.update(
        operation=op,
        input_sha256={
            "composition": sha256(
                read_bounded_file(path, MAX_COMPOSITION_BYTES)
            ).hexdigest()
        },
        evidence_level="L1",
        calibration_status="uncalibrated_L1",
        clinical_release_allowed=False,
    )
    if not sidecar.get("rows"):
        sidecar = {
            "axis_labels": {"x": "Condition", "y": "Biological units"},
            "transformations": ["Unique declared units per condition."],
            "columns": ["condition", "count"],
            "rows": [
                [
                    group,
                    len(
                        {
                            r.biological_unit_id
                            for r in data.samples
                            if r.condition == group
                        }
                    ),
                ]
                for group in sorted({r.condition for r in data.samples})
            ],
        }
    sidecar.update(
        sample_count=len(data.samples),
        donor_count=len({r.biological_unit_id for r in data.samples}),
    )
    files = {
        "result": outputs / "result.json",
        "plot_sidecar": outputs / "plot_sidecar.json",
    }
    files["result"].write_bytes(canonical_json(report))
    files["plot_sidecar"].write_bytes(canonical_json(sidecar))
    return files


def run_m2(op, paths, params, outputs):
    from importlib.metadata import PackageNotFoundError, version

    from devbench.core.scrna_composition_solver import fit_summary

    if op != COMPOSITION_OPERATION:
        raise ValueError("Unexpected composition operation")
    spec = CompositionSpec.model_validate(params)
    path = paths["composition"]
    data = CompositionInput.model_validate_json(
        read_bounded_file(path, MAX_COMPOSITION_BYTES)
    )
    audit = run_sccoda(data, spec)
    report = audit.model_dump()
    report.pop("format")
    report.pop("runtime")
    report["parameters"] = spec.model_dump(mode="json")
    if audit.status != "refused":
        try:
            packages = {
                name: version(name)
                for name in (
                    "pertpy",
                    "numpyro",
                    "jax",
                    "jaxlib",
                    "arviz",
                    "arviz_stats",
                    "anndata",
                )
            }
            report["package_versions"] = packages
            if packages["pertpy"] != "1.5.0" or packages["numpyro"] != "0.21.0":
                report.update(status="unavailable", reason="scCODA_version_mismatch")
            else:
                report.update(fit_summary(data, spec))
        except (PackageNotFoundError, ImportError) as error:
            report.update(
                status="unavailable", reason=f"dependency_unavailable: {error}"
            )
    if report["status"] == "unavailable":
        report["status"] = "runtime_unavailable"
    if report["status"] == "succeeded":
        report["status"] = "completed"
    return composition_files(
        op,
        path,
        outputs,
        data,
        report,
        {
            "axis_labels": {"x": "Cell type", "y": "Relative log coefficient"},
            "transformations": [
                f"Posterior median and {spec.credible_interval_level:.1%} interval."
            ],
            "columns": ["condition", "cell_type", "effect", "lower", "upper"],
            "rows": [
                [r.condition, r.cell_type, r.posterior_median, r.ci_low, r.ci_high]
                for r in report["effects"]
            ],
        },
    )
