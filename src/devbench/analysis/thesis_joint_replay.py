"""Replay a sealed pooled BH publication from exact mounted member results."""

from __future__ import annotations

import hashlib
import platform
import tempfile
from collections.abc import Mapping
from functools import partial
from importlib.metadata import version
from pathlib import Path
from typing import Any, BinaryIO

from pydantic import TypeAdapter

from devbench.core._files import read_bounded_file
from devbench.core.contrast_design import PipelineSpec
from devbench.core.joint_bh import JOINT_BH_INPUT, JointSpecification, adjust_joint_bh
from devbench.engine.joint_bh_parquet import encode_pooled_table, read_probabilities
from devbench.platform.adaptive_workflow_state import ArtifactVersion
from devbench.platform.thesis_joint_bh_release import JointBHRelease
from rna_kernels.canonical import canonical_json
from rna_kernels.mounted_bulk import MAX_PARQUET_BYTES


def coordinator_identity() -> dict[str, Any]:
    return {
        "architecture": platform.machine(),
        "packages": {name: version(name) for name in ("numpy", "pyarrow", "scipy")},
    }


def bind_mounted_releases(
    publications: Mapping[str, Any], recipes: Mapping[str, dict[str, Any]]
) -> dict[str, JointBHRelease]:
    current = {}
    for identity, raw in sorted(publications.items()):
        release = JointBHRelease.model_validate_json(canonical_json(raw))
        if (
            release.receipt_sha256() != identity
            or release.plan.sha256() != release.plan_sha256
            or tuple(item.aim_id for item in release.sources) != release.plan.aim_ids
            or release.outputs.keys() != set(release.plan.aim_ids)
        ):
            raise ValueError("Joint BH replay publication differs from its receipt")
        if not all(source.step_id in recipes for source in release.sources):
            continue
        for source, member in zip(release.sources, release.plan.members, strict=True):
            recipe = recipes[source.step_id]
            if (
                source.step_id != member.step_id
                or recipe["parameters_sha256"] != member.parameters_sha256
                or recipe["receipt_sha256"] != source.receipt_sha256
                or recipe["genes_sha256"] != source.artifact_sha256
            ):
                raise ValueError(
                    "Joint BH replay member differs from its source receipt"
                )
        current[identity] = release
    return current


def _read_plan(root: Path, recipe: dict[str, Any]) -> JointSpecification:
    relative = Path(recipe["plan_path"])
    if relative.is_absolute() or ".." in relative.parts:
        raise ValueError("Joint replay plan must be relative to its sealed package")
    raw = read_bounded_file(root / relative, 16_000_000)
    if hashlib.sha256(raw).hexdigest() != recipe["parameters_sha256"]:
        raise ValueError("Joint BH replay member plan differs from its captured digest")
    return TypeAdapter(JointSpecification).validate_json(raw)


def _open_fit(path: Path, _artifact: ArtifactVersion) -> BinaryIO:
    return path.open("rb")


def _arch_matches(step, source_sha, target_sha, comparisons):
    from rna_kernels.numerical_equivalence import CROSS_ARCH

    report = (comparisons or {}).get(step) or {}
    return (
        report.get("mode") == CROSS_ARCH
        and report.get("passed") is True
        and report.get("source_sha256") == source_sha
        and report.get("target_sha256") == target_sha
    )


def _pooled_comparison_rows(raw):
    import pyarrow as pa
    import pyarrow.parquet as pq

    with pq.ParquetFile(pa.BufferReader(raw)) as table:
        cols = table.schema_arrow.names
        key = next(k for k in ("hypothesis_id", "gene_id", "feature_id") if k in cols)
        effect = next((k for k in ("log2fc", "log2FC", "effect") if k in cols), None)
        return table.read(
            columns=[key, "p_value", "q_value", *([effect] if effect else [])]
        ).to_pylist()


def _same_probability(a, b):
    import math

    if a is None or b is None:
        return a is b
    return (
        0 <= a <= 1
        and 0 <= b <= 1
        and abs(a - b) <= 1e-5
        and abs(math.log10(max(a, 1e-300)) - math.log10(max(b, 1e-300))) <= 5e-4
    )


def _compare_adjusted_values(x, y, alpha):
    for key in x:
        a, b = x[key], y[key]
        if key in ("hypothesis_id", "gene_id", "feature_id"):
            if a != b:
                raise ValueError("Cross-architecture pooled hypothesis changed")
        elif key in ("p_value", "q_value"):
            if not _same_probability(a, b):
                raise ValueError("Cross-architecture pooled probability changed")
        elif (
            x["q_value"] is not None
            and min(x["q_value"], y["q_value"]) <= alpha
            and (a is None or b is None or (a > 0) - (a < 0) != (b > 0) - (b < 0))
        ):
            raise ValueError("Cross-architecture discovered effect direction changed")


def _compare_pooled_rows(original, regenerated, alpha):
    left, right = (
        _pooled_comparison_rows(original),
        _pooled_comparison_rows(regenerated),
    )
    if len(left) != len(right):
        raise ValueError("Cross-architecture pooled inventory changed")
    for x, y in zip(left, right, strict=True):
        if x.keys() != y.keys():
            raise ValueError("Cross-architecture pooled columns changed")
        _compare_adjusted_values(x, y, alpha)
        if x["q_value"] is None:
            continue
        if (
            not x["p_value"] <= x["q_value"]
            or not y["p_value"] <= y["q_value"]
            or (x["q_value"] <= alpha) != (y["q_value"] <= alpha)
            and max(abs(x["q_value"] - alpha), abs(y["q_value"] - alpha)) > 2e-5
        ):
            raise ValueError("Cross-architecture pooled discovery agreement failed")


def replay_mounted_release(
    release: JointBHRelease,
    root: Path,
    destination: Path,
    recipes: Mapping[str, dict[str, Any]],
    fitted_files: Mapping[str, Path],
    *,
    comparisons=None,
    input_root=None,
) -> dict[str, str]:
    if release.receipt_sha256() not in bind_mounted_releases(
        {release.receipt_sha256(): release.model_dump(mode="json")}, recipes
    ):
        raise ValueError("Joint replay requires every bound member fit")
    specifications = {}
    measurements = {}
    artifacts = {}
    paths = {}
    calibrated = False
    for source in release.sources:
        aim_id = source.aim_id
        specification = _read_plan(root, recipes[source.step_id])
        specifications[aim_id] = specification
        path = fitted_files[source.step_id]
        paths[aim_id] = path
        from devbench.core._files import hash_bounded_file

        target_sha = hash_bounded_file(path, MAX_PARQUET_BYTES)
        if target_sha != source.artifact_sha256:
            if not _arch_matches(
                source.step_id, source.artifact_sha256, target_sha, comparisons
            ):
                raise ValueError(
                    "Joint fit differs without a verified ADR-16 comparison"
                )
            calibrated = True
        artifact = release.outputs[aim_id].model_copy(
            update={
                "representation": JOINT_BH_INPUT,
                "sha256": target_sha,
                "permitted_uses": (),
            }
        )
        artifacts[aim_id] = artifact
        measurements[aim_id] = read_probabilities(
            artifact,
            partial(_open_fit, path),
            family_sha256=specification.family_sha256,
            generic=not isinstance(specification, PipelineSpec),
        )

    pooled = adjust_joint_bh(
        release.plan, specifications=specifications, measurements=measurements
    )
    output = destination / ("joint-bh-" + release.receipt_sha256())
    with tempfile.TemporaryDirectory(dir=destination) as temporary:
        staging = Path(temporary) / "release"
        staging.mkdir(mode=0o700)
        digests = {}
        for ordinal, aim_id in enumerate(release.plan.aim_ids, start=1):
            path = paths[aim_id]
            raw = encode_pooled_table(
                artifacts[aim_id],
                partial(_open_fit, path),
                pooled[aim_id],
                publication_sha256=release.publication_sha256,
                generic=not isinstance(specifications[aim_id], PipelineSpec),
                **(
                    {"procedure": release.plan.procedure}
                    if release.plan.procedure is not None
                    else {}
                ),
            )
            identity = hashlib.sha256(raw).hexdigest()
            _check_pooled_identity(
                raw,
                identity,
                release.outputs[aim_id].sha256,
                root,
                input_root,
                calibrated,
                release.fdr,
            )
            (staging / f"aim-{ordinal:02d}.parquet").write_bytes(raw)
            digests[aim_id] = identity
        staging.rename(output)
    return digests


def _check_pooled_identity(
    raw, identity, expected, root, input_root, calibrated, alpha
):
    if len(raw) > MAX_PARQUET_BYTES:
        raise ValueError("Joint replay exceeds its byte budget")
    if identity != expected:
        if not calibrated:
            raise ValueError(
                "Joint BH replay did not reproduce the exact pooled Parquet"
            )
        reference = root / "results/cross_aim_bh" / (expected + ".parquet")
        if not reference.is_file() and input_root is not None:
            reference = input_root / expected
        original = read_bounded_file(reference, MAX_PARQUET_BYTES)
        if hashlib.sha256(original).hexdigest() != expected:
            raise ValueError("Original pooled artifact changed")
        _compare_pooled_rows(original, raw, alpha)
