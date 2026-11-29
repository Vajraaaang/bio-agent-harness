"""Offline ADR-37 metadata custody and synthetic, section-nested spatial fixtures."""

from __future__ import annotations

import csv
import hashlib
import io
import json
import os
import re
import stat
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import numpy as np
import pyarrow as pa
import pyarrow.parquet as pq
from scipy import sparse
from scipy.io import mmwrite

_FIXTURES = Path(__file__).resolve().parents[3] / "validation" / "m4-2"
_SEEDS = {"kuppe_2022": 3701, "spatialDLPFC": 3702}
_TYPES = ("synthetic_A", "synthetic_B", "synthetic_C")
_GENES = tuple(f"SYN_gene_{i:03d}" for i in range(96))


def reference_cohort(
    cohort_id: str, *, manifest_directory: Path = _FIXTURES
) -> dict[str, Any]:
    """Read one metadata manifest, checking the provider's exact section membership."""
    if cohort_id not in _SEEDS:
        raise ValueError(f"Unknown spatial reference cohort: {cohort_id}")
    directory = Path(manifest_directory)
    manifest = json.loads((directory / "spatial_reference_cohorts.json").read_bytes())
    if (
        manifest.get("clinical_release_allowed") is not False
        or manifest.get("schema") != "devbench.spatial-reference-cohorts/1"
    ):
        raise ValueError("Invalid ADR-37 schema or clinical release flag")
    cohort = manifest["cohorts"][cohort_id]
    meta = cohort["metadata"]
    path = directory / meta["path"]
    if path.resolve().parent != directory.resolve() or path.stat().st_size > 64 * 1024:
        raise ValueError("Expected a small local cohort metadata file")
    raw = path.read_bytes()
    if (
        len(raw) != meta["size_bytes"]
        or hashlib.sha256(raw).hexdigest() != meta["sha256"]
    ):
        raise ValueError("Cohort metadata size or SHA-256 differs from manifest")
    rows = csv.DictReader(io.StringIO(raw.decode("utf-8"), newline=""))
    columns = meta["columns"]
    if (
        set(columns) != {"section_id", "donor_id", "section_annotation"}
        or len(set(columns.values())) != 3
        or any((rows.fieldnames or []).count(name) != 1 for name in columns.values())
    ):
        raise ValueError("Each cohort metadata column alias must resolve exactly once")
    sections = [
        {field: row[column] for field, column in meta["columns"].items()}
        for row in rows
    ]
    donors = Counter(row["donor_id"] for row in sections)
    if (
        sections != cohort["sections"]
        or len(sections) != cohort["observed_spatial_sections"]
        or len({row["section_id"] for row in sections}) != len(sections)
        or len(donors) != cohort["observed_spatial_donors"]
        or sum(n > 1 for n in donors.values()) != cohort["multi_section_donors"]
    ):
        raise ValueError("Cohort section membership differs from manifest")
    _verify_archive_membership(cohort_id, cohort)
    return cohort


def _verify_archive_membership(cohort_id: str, cohort: dict[str, Any]) -> None:
    archives = cohort["archives"]
    if len({a["url"] for a in archives}) != len(archives):
        raise ValueError("Archive URL must identify exactly one entry")
    roles = Counter(a["role"] for a in archives)
    if cohort_id == "kuppe_2022":
        expected = Counter(
            visium_section=28, study_snRNA_reference=1, study_snATAC_reference=1
        )
        section_archives = Counter(
            a.get("section_id") for a in archives if a["role"] == "visium_section"
        )
        if section_archives != Counter(s["section_id"] for s in cohort["sections"]):
            raise ValueError("Each Kuppe section must identify exactly one archive")
    else:
        expected = Counter(visium_spatialexperiment=1, snrna_singlecellexperiment=1)
    if roles != expected:
        raise ValueError("Archive role cardinalities differ from the reference cohort")


def _stat_identity(info: os.stat_result) -> tuple[int, ...]:
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns)


def _local_digests(path: Path, provider_size: int | None) -> tuple[int, str, str]:
    """Stream a stable regular file once, refusing symlinks and changed file objects."""
    if path.is_symlink() or any(parent.is_symlink() for parent in path.parents):
        raise ValueError("Archive must be a regular file reached without symlinks")
    fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
    # Open the descriptor first, so a FIFO can be refused without blocking.
    try:
        before = os.fstat(fd)
        if not stat.S_ISREG(before.st_mode) or before.st_size == 0:
            raise ValueError("Archive must be a nonempty regular file")
        if provider_size is not None and provider_size != before.st_size:
            raise ValueError("Archive differs from provider size")
        sha = hashlib.sha256()
        md5 = hashlib.md5(usedforsecurity=False)
        nbytes = 0
        with os.fdopen(fd, "rb", closefd=False) as stream:
            while block := stream.read(1024 * 1024):
                sha.update(block)
                md5.update(block)
                nbytes += len(block)
        if (
            nbytes != before.st_size
            or _stat_identity(os.fstat(fd)) != _stat_identity(before)
            or _stat_identity(path.lstat()) != _stat_identity(before)
        ):
            raise ValueError("Archive changed during hashing")
        return nbytes, sha.hexdigest(), md5.hexdigest()
    finally:
        os.close(fd)


def verify_local_archive(
    cohort_id: str,
    archive_url: str,
    local_path: str | Path,
    *,
    manifest_directory: Path = _FIXTURES,
) -> dict[str, Any]:
    """Bind one operator-staged file to an official URL; return an offline receipt.

    A checksum match refers to the digest published by the provider. For a URL
    without that pin, the SHA-256 attests solely to the supplied local bytes.
    """
    cohort = reference_cohort(cohort_id, manifest_directory=manifest_directory)
    entry = next((a for a in cohort["archives"] if a["url"] == archive_url), None)
    if entry is None:
        raise ValueError("Unknown archive URL for this cohort")
    expected = entry["provider_checksum"]
    if expected is not None and not re.fullmatch(
        r"md5:[a-f0-9]{32}|sha256:[a-f0-9]{64}", expected
    ):
        raise ValueError("Unsupported or malformed provider checksum")
    nbytes, sha, md5 = _local_digests(
        Path(local_path).absolute(), entry.get("provider_size_bytes")
    )
    if expected is not None and expected not in {f"md5:{md5}", f"sha256:{sha}"}:
        raise ValueError("Archive differs from provider checksum")
    if entry["locally_verified_sha256"] not in {None, sha}:
        raise ValueError("Archive differs from pinned local SHA-256")
    return {
        "schema": "devbench.spatial-archive-receipt/1",
        "cohort_id": cohort_id,
        "role": entry["role"],
        "section_id": entry.get("section_id"),
        "url": archive_url,
        "local_status": (
            "upstream_checksum_verified" if expected else "locally_hashed_unpinned"
        ),
        "size_bytes": nbytes,
        "locally_verified_sha256": sha,
        "provider_size_bytes": entry.get("provider_size_bytes"),
        "provider_checksum": expected,
        "upstream_checksum_verified": expected is not None,
        "clinical_release_allowed": False,
    }


def _markers() -> np.ndarray:
    # A distinct block of marker genes for each simulated cell type.
    profiles = np.full((len(_TYPES), len(_GENES)), 0.018)
    for marker, gene_indices in enumerate(np.array_split(np.arange(len(_GENES)), 3)):
        profiles[marker, gene_indices] = np.linspace(32, 128, len(gene_indices))
    return profiles / profiles.sum(axis=1, keepdims=True)


def synthetic_reference(
    cohort_id: str,
) -> tuple[list[dict[str, str]], sparse.csr_matrix, list[str]]:
    """Simulate independent single-cell counts using the mirror's ordered gene IDs."""
    if cohort_id not in _SEEDS:
        raise ValueError(f"Unknown spatial reference cohort: {cohort_id}")
    rng = np.random.default_rng(_SEEDS[cohort_id] + 100)
    cells = [
        {"cell_id": f"{cohort_id}_syn_cell_{label}_{i:02d}", "cell_type": label}
        for label in _TYPES
        for i in range(40)
    ]
    profiles = _markers()
    counts = [
        rng.multinomial(rng.integers(2400, 5000), profile)
        for profile in profiles
        for _ in range(40)
    ]
    return cells, sparse.csr_matrix(np.stack(counts)), list(_GENES)


def write_synthetic_reference(directory: Path, cohort_id: str) -> Path:
    """Publish an intact synthetic Arrow/Matrix Market reference to a new/empty dir."""
    cells, counts, genes = synthetic_reference(cohort_id)
    directory = Path(directory)
    directory.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(dir=directory.parent) as temp:
        prepared = Path(temp) / "reference"
        prepared.mkdir()
        pq.write_table(pa.Table.from_pylist(cells), prepared / "cells.parquet")
        pq.write_table(pa.table({"gene_id": genes}), prepared / "genes.parquet")
        mmwrite(prepared / "counts.mtx", counts.T, symmetry="general")
        prepared.rename(directory)
    return directory


def _island(x: int) -> list[list[tuple[float, float]]]:
    left, right = x - 0.5, x + 2.5
    return [[(left, -0.5), (right, -0.5), (right, 6.5), (left, 6.5), (left, -0.5)]]


def synthetic_mirror(
    cohort_id: str, *, manifest_directory: Path = _FIXTURES
) -> tuple[list[dict[str, Any]], sparse.csr_matrix, list[str], list[dict[str, Any]]]:
    """Generate stage_spatial_inputs arguments from verified donor/section nesting.

    Only sample membership and section-level metadata come from the cohort.
    Coordinates (synthetic units), tissue fragments, histology labels, cell mixtures
    and count draws are generated independently of any human molecular observations.
    """
    cohort = reference_cohort(cohort_id, manifest_directory=manifest_directory)
    rng = np.random.default_rng(_SEEDS[cohort_id])
    cardiac = cohort_id == "kuppe_2022"
    labels = (
        ("zone_1", "zone_2", "zone_3")
        if cardiac
        else ("layer_1", "layer_2", "layer_3", "layer_4", "layer_5", "layer_6", "WM")
    )
    fractions = np.array(
        [
            [0.90, 0.10, 0.00],
            [0.00, 0.90, 0.10],
            [0.10, 0.00, 0.90],
            [0.55, 0.45, 0.00],
            [0.00, 0.55, 0.45],
            [0.45, 0.00, 0.55],
            [0.34, 0.33, 0.33],
        ]
    )
    profiles = fractions @ _markers()
    spots: list[dict[str, Any]] = []
    masks: list[dict[str, Any]] = []
    counts: list[np.ndarray] = []
    for section in cohort["sections"]:
        section_id = f"synthetic_{cohort_id}_{section['section_id']}"
        identity = {
            "donor_id": f"synthetic_{cohort_id}_{section['donor_id']}",
            "section_id": section_id,
            "tissue_mask_id": f"{section_id}_tissue",
        }
        masks.append(
            {
                **identity,
                "geometry": {
                    "type": "MultiPolygon",
                    "coordinates": [_island(0), _island(5)],
                },
            }
        )
        arm = "control"
        if cardiac and section["section_annotation"] != "CTRL":
            arm = "infarction"
        for y in range(7):
            domain = min(y // 2, 2) if cardiac else y
            label = f"synthetic_{labels[domain]}"
            for x in (0, 1, 2, 5, 6, 7):
                counts.append(
                    rng.multinomial(rng.integers(1500, 3500), profiles[domain])
                )
                spots.append(
                    {
                        **identity,
                        "spot_id": f"{section_id}_x{x}_y{y}",
                        "x": float(x),
                        "y": float(y),
                        "arm": arm,
                        "source_section_annotation": section["section_annotation"],
                        "histology_label": label,
                        "domain_truth": label,
                        **{
                            f"truth_fraction_{cell_type}": float(weight)
                            for cell_type, weight in zip(
                                _TYPES, fractions[domain], strict=True
                            )
                        },
                        "evidence_source": "synthetic",
                    }
                )
    return spots, sparse.csr_matrix(np.stack(counts)), list(_GENES), masks
