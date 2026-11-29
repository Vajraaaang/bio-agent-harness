"""Offline paired, section-local SPARK-X fits from the verified Parquet/MTX handoff."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

from .spatial_io import require_admitted_stage, verify_spatial_stage

SCRIPT = Path(__file__).with_name("r") / "spatial_sparkx_nnsvg.R"
TRACKS = ("sparkx_unadjusted", "sparkx_depth_conditioned", "nnsvg")


def run_spatial_svg(
    stage: str | Path,
    *,
    include_nnsvg: bool = False,
    admission: Any = None,
    allow_projection_recovery: bool = False,
    image: str | None = None,
    rscript: str = "Rscript",
    timeout_seconds: int = 300,
) -> dict[str, Any]:
    """Return paired p/BH q values, missing reasons and depth correlations by section.

    An image must be an already-staged sha256 image ID. A local Rscript is
    supported for offline workers already running inside their reviewed image.
    """
    verify_spatial_stage(stage)
    stage = Path(stage).resolve()
    if image and not re.fullmatch(r"sha256:[a-f0-9]{64}", image):
        raise ValueError("spatial_svg_requires_pinned_image")
    require_admitted_stage(stage, admission)
    threads = dict.fromkeys(
        (
            "OMP_NUM_THREADS",
            "OPENBLAS_NUM_THREADS",
            "MKL_NUM_THREADS",
            "BLIS_NUM_THREADS",
            "VECLIB_MAXIMUM_THREADS",
        ),
        "1",
    )
    with TemporaryDirectory() as temp:
        out = Path(temp) / "result.json"
        args = [rscript, "--vanilla", str(SCRIPT), str(stage), str(out)]
        if image:
            args = [
                "docker",
                "run",
                "--rm",
                "--pull",
                "never",
                "--network",
                "none",
                "--cap-drop",
                "ALL",
                "--security-opt",
                "no-new-privileges",
                "--read-only",
                "--tmpfs",
                "/tmp:rw,nosuid,nodev,size=512m",
                "--memory",
                "3g",
                "--pids-limit",
                "128",
                "-v",
                f"{stage}:/stage:ro",
                "-v",
                f"{SCRIPT}:/code/worker.R:ro",
                "-v",
                f"{temp}:/out:rw",
            ]
            for name, value in threads.items():
                args.extend(["-e", f"{name}={value}"])
            args.extend(
                [
                    "--entrypoint",
                    "Rscript",
                    image,
                    "--vanilla",
                    "/code/worker.R",
                    "/stage",
                    "/out/result.json",
                ]
            )
        args.append("yes" if include_nnsvg else "no")
        args.append("allow_projection" if allow_projection_recovery else "mixture_only")
        try:
            result = subprocess.run(
                args,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                text=True,
                timeout=timeout_seconds,
                env={**os.environ, **threads},
                check=False,
            )
            if result.returncode:
                raise RuntimeError(
                    "spatial_svg_worker_failed: " + result.stderr[-1200:]
                )
        except FileNotFoundError as exc:
            raise RuntimeError(f"spatial_svg_worker_unavailable: {args[0]}") from exc
        if out.stat().st_size > (128 << 20):
            raise ValueError("spatial_svg_result_exceeds_output_budget")
        payload = json.loads(out.read_bytes())
    sections = payload["sections"]
    rho = [
        s["depth_correlation_rho"]
        for s in sections
        if s["depth_correlation_rho"] is not None
    ]
    paired = [
        value for s in sections for track in TRACKS[:2] for value in s[track].values()
    ]
    estimated = sum(v["p_value"] is not None for v in paired)
    return {
        "schema": "devbench.spatial-svg/1",
        "status": "completed"
        if estimated and estimated == len(paired)
        else ("partial" if estimated else "unavailable"),
        "claim_scope": "within_section_spatial_pattern",
        "calibration_status": "uncalibrated_L1",
        "count_1_verified": True,
        "count_source_roots": admission.source_roots,
        "stage_manifest_sha256": hashlib.sha256(
            (stage / "manifest.json").read_bytes()
        ).hexdigest(),
        "worker_sha256": hashlib.sha256(SCRIPT.read_bytes()).hexdigest(),
        "image_id": image,
        "clinical_release_allowed": False,
        "depth_correlation_rho": max(rho, key=abs) if rho else None,
        "capture_depth_confounded": any(
            s["capture_depth_confounded"] for s in sections
        ),
        **payload,
    }
