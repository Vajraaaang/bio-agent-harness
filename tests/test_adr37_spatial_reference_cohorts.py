"""The scientific membership, custody, and synthetic-only boundaries of ADR-37."""

from __future__ import annotations

import hashlib
import json
import shutil
from collections import Counter
from pathlib import Path

import jsonschema
import numpy as np
import pyarrow.parquet as pq
import pytest
from scipy.io import mmread

from devbench.core.spatial_reference_cohorts import (
    reference_cohort,
    synthetic_mirror,
    synthetic_reference,
    verify_local_archive,
    write_synthetic_reference,
)

DATA = Path(__file__).resolve().parents[1] / "validation" / "m4-2"


def test_kuppe_replication_uses_spatial_patients() -> None:
    cohort = reference_cohort("kuppe_2022")
    donors = Counter(row["donor_id"] for row in cohort["sections"])
    assert len(cohort["sections"]) == 28
    assert cohort["study_total_donors"] == 23
    assert len(donors) == cohort["observed_spatial_donors"] == 20
    assert {donor: n for donor, n in donors.items() if n > 1} == {
        "P2": 3,
        "P3": 3,
        "P6": 2,
        "P9": 3,
        "P15": 2,
    }
    assert cohort["metadata"]["sha256"] == (
        "848e0f28e4e4296dce3d53b4f40442311568210a577cadde12b75e54edbc6ebd"
    )
    archives = {a["section_id"]: a for a in cohort["archives"] if "section_id" in a}
    assert archives.keys() == {row["section_id"] for row in cohort["sections"]}
    assert all(a["url"].endswith(f"_{s}.tar.gz") for s, a in archives.items())
    assert cohort["access"]["data_license"] == "CC-BY-4.0"


def test_dlpfc_resolves_native_capture_names_and_regions() -> None:
    cohort = reference_cohort("spatialDLPFC")
    sections = {
        row["section_id"]: (row["donor_id"], row["section_annotation"])
        for row in cohort["sections"]
    }
    assert cohort["metadata"]["sha256"] == (
        "84f27820c79aff05788974553bc3284f769ffe36dc501a7f143200f3cb5cfb10"
    )
    assert len(sections) == 30
    assert sections["Br2720_ant_2"] == ("Br2720", "anterior")
    assert sections["Br6432_ant_2"] == ("Br6432", "anterior")
    assert sections["Br8325_mid_2"] == ("Br8325", "middle")
    assert len(set(sections.values())) == 30
    assert set(Counter(donor for donor, _ in sections.values()).values()) == {3}
    assert set(region for _, region in sections.values()) == {
        "anterior",
        "middle",
        "posterior",
    }
    assert cohort["access"]["data_license"] is None
    assert cohort["access"]["software_license"] == "Artistic-2.0"


@pytest.mark.parametrize("cohort_id", ["kuppe_2022", "spatialDLPFC"])
def test_public_archives_are_distinct_from_verified_metadata(cohort_id: str) -> None:
    cohort = reference_cohort(cohort_id)
    for archive in cohort["archives"]:
        assert archive["url"].startswith("https://")
        assert archive["local_status"] == "not_downloaded"
        assert archive["locally_verified_sha256"] is None
    global_manifest = json.loads((DATA / "spatial_reference_cohorts.json").read_text())
    assert global_manifest["clinical_release_allowed"] is False
    assert (
        global_manifest["spatialdata_conversion"]["public_conversion_executed"] is False
    )
    assert global_manifest["spatialdata_conversion"]["public_store_sha256"] is None


@pytest.mark.parametrize("target", ["metadata", "sections"])
def test_cohort_refuses_modified_membership(tmp_path: Path, target: str) -> None:
    manifest_path = tmp_path / "spatial_reference_cohorts.json"
    shutil.copyfile(DATA / manifest_path.name, manifest_path)
    metadata_path = tmp_path / "spe_sample_info.csv"
    shutil.copyfile(DATA / metadata_path.name, metadata_path)
    if target == "metadata":
        metadata_path.write_bytes(
            metadata_path.read_bytes().replace(b"Br2743", b"Br9999")
        )
        expected = "SHA-256"
    else:
        manifest = json.loads(manifest_path.read_bytes())
        manifest["cohorts"]["spatialDLPFC"]["sections"][0]["donor_id"] = "wrong"
        manifest_path.write_text(json.dumps(manifest))
        expected = "section membership"
    with pytest.raises(ValueError, match=expected):
        synthetic_mirror("spatialDLPFC", manifest_directory=tmp_path)


@pytest.mark.parametrize(
    ("cohort_id", "sections", "donors", "domains"),
    [("kuppe_2022", 28, 20, 3), ("spatialDLPFC", 30, 10, 7)],
)
def test_synthetic_data_preserve_only_declared_membership(
    cohort_id: str, sections: int, donors: int, domains: int
) -> None:
    spots, counts, genes, masks = synthetic_mirror(cohort_id)
    replay_spots, replay_counts, replay_genes, replay_masks = synthetic_mirror(
        cohort_id
    )
    assert (spots, genes, masks) == (replay_spots, replay_genes, replay_masks)
    assert (counts != replay_counts).nnz == 0
    assert counts.shape == (42 * sections, len(genes))
    assert counts.dtype.kind == "i" and np.all(counts.data > 0)
    assert len(spots) == len({s["spot_id"] for s in spots}) == counts.shape[0]
    assert len({s["donor_id"] for s in spots}) == donors
    prefix = f"synthetic_{cohort_id}_"
    assert {(s["section_id"], s["donor_id"]) for s in spots} == {
        (prefix + row["section_id"], prefix + row["donor_id"])
        for row in reference_cohort(cohort_id)["sections"]
    }
    assert len(masks) == sections
    assert all(m["geometry"]["type"] == "MultiPolygon" for m in masks)
    assert {s["tissue_mask_id"] for s in spots} == {m["tissue_mask_id"] for m in masks}
    assert all(s["evidence_source"] == "synthetic" for s in spots)
    assert len({s["histology_label"] for s in spots}) == domains
    arms = {(s["donor_id"], s["arm"]) for s in spots}
    assert len(arms) == donors
    expected_arms = (
        {"control": 4, "infarction": 16}
        if cohort_id == "kuppe_2022"
        else {"control": 10}
    )
    assert Counter(arm for _, arm in arms) == expected_arms


@pytest.mark.parametrize("cohort_id", ["kuppe_2022", "spatialDLPFC"])
def test_reference_bridge_returns_exact_gene_by_cell_counts(
    tmp_path: Path, cohort_id: str
) -> None:
    cells, counts, genes = synthetic_reference(cohort_id)
    path = write_synthetic_reference(tmp_path / "reference", cohort_id)
    assert pq.read_table(path / "genes.parquet").column("gene_id").to_pylist() == genes
    assert pq.read_table(path / "cells.parquet").to_pylist() == cells
    restored = mmread(path / "counts.mtx").tocsr()
    assert restored.shape == (96, 120)
    assert (restored != counts.T).nnz == 0
    assert all(n == 40 for n in Counter(c["cell_type"] for c in cells).values())
    assert np.asarray(counts.sum(axis=1)).min() >= 2400
    spots, _, spatial_genes, _ = synthetic_mirror(cohort_id)
    assert genes == spatial_genes
    truth_columns = tuple(
        f"truth_fraction_{t}" for t in {c["cell_type"] for c in cells}
    )
    assert all(np.isclose(sum(s[k] for k in truth_columns), 1.0) for s in spots)


def test_reference_publish_preserves_existing_files(tmp_path: Path) -> None:
    (tmp_path / "counts.mtx").write_bytes(b"existing")
    with pytest.raises(OSError):
        write_synthetic_reference(tmp_path, "spatialDLPFC")
    assert (tmp_path / "counts.mtx").read_bytes() == b"existing"


def test_unknown_cohort_fails_before_staging(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="Unknown spatial reference"):
        synthetic_mirror("HumanPilot", manifest_directory=tmp_path)


@pytest.mark.parametrize("cohort_id", ["kuppe_2022", "spatialDLPFC"])
def test_mirror_roundtrips_through_verified_spatial_stage(
    cohort_id: str, tmp_path: Path
) -> None:
    pytest.importorskip("shapely", minversion="2.0")
    from rna_kernels.spatial_io import (
        read_spatial_inputs,
        stage_spatial_inputs,
        verify_spatial_stage,
    )

    spots, counts, genes, masks = synthetic_mirror(cohort_id)
    stage = stage_spatial_inputs(
        tmp_path / "stage",
        spots,
        counts,
        genes,
        masks,
        provenance={"kind": "synthetic", "cohort": cohort_id},
    )
    metadata = verify_spatial_stage(stage)
    assert metadata["provenance"] == {"kind": "synthetic", "cohort": cohort_id}
    got_spots, got_counts, got_genes, got_masks = read_spatial_inputs(stage)
    assert got_spots == spots
    assert got_genes == genes
    assert (counts != got_counts).nnz == 0
    assert [m["tissue_mask_id"] for m in got_masks] == [
        m["tissue_mask_id"] for m in masks
    ]


def test_manifest_matches_draft_2020_schema_and_rejects_inconsistent_evidence() -> None:
    manifest = json.loads((DATA / "spatial_reference_cohorts.json").read_bytes())
    schema = json.loads((DATA / "spatial_reference_cohorts.schema.json").read_bytes())
    jsonschema.Draft202012Validator.check_schema(schema)
    validator = jsonschema.Draft202012Validator(schema)
    validator.validate(manifest)
    manifest["clinical_release_allowed"] = True
    assert not validator.is_valid(manifest)
    manifest["clinical_release_allowed"] = False
    manifest["spatialdata_conversion"]["public_conversion_executed"] = True
    assert not validator.is_valid(manifest)
    manifest["spatialdata_conversion"]["public_conversion_executed"] = False
    entry = manifest["cohorts"]["spatialDLPFC"]["archives"][0]
    entry["local_status"] = "upstream_checksum_verified"
    entry["locally_verified_sha256"] = "0" * 64
    assert not validator.is_valid(manifest)
    entry["local_status"] = "locally_hashed_unpinned"
    validator.validate(manifest)
    entry["local_status"] = "not_downloaded"
    assert not validator.is_valid(manifest)


@pytest.mark.parametrize(
    "change", ["release", "aliases", "archive_url", "role", "section"]
)
def test_loader_refuses_invalid_aliases_and_cardinalities(
    change: str, tmp_path: Path
) -> None:
    manifest = json.loads((DATA / "spatial_reference_cohorts.json").read_bytes())
    cohort = manifest["cohorts"]["kuppe_2022"]
    archives = cohort["archives"]
    if change == "release":
        manifest["clinical_release_allowed"] = True
    elif change == "aliases":
        cohort["metadata"]["columns"]["donor_id"] = "hca_sample_id"
    elif change == "archive_url":
        archives[0]["url"] = archives[1]["url"]
    elif change == "role":
        archives[-1]["role"] = archives[-2]["role"]
    else:
        archives[0]["section_id"] = archives[1]["section_id"]
    (tmp_path / "spatial_reference_cohorts.json").write_text(json.dumps(manifest))
    shutil.copyfile(DATA / "metadata-Visium.csv", tmp_path / "metadata-Visium.csv")
    with pytest.raises(ValueError):
        reference_cohort("kuppe_2022", manifest_directory=tmp_path)


@pytest.mark.parametrize("provider", ["md5", "sha256", None])
def test_archive_receipt_binds_only_the_available_pins(
    tmp_path: Path, provider: str | None
) -> None:
    # Use the real metadata for membership and a private test copy for mock file pins.
    payload = b"synthetic fixture bytes" * 55_000
    local_file = tmp_path / "synthetic-archive.bin"
    local_file.write_bytes(payload)
    manifest = json.loads((DATA / "spatial_reference_cohorts.json").read_bytes())
    cohort_id = "kuppe_2022" if provider else "spatialDLPFC"
    cohort = manifest["cohorts"][cohort_id]
    entry = cohort["archives"][0]
    if provider:
        entry["provider_checksum"] = (
            f"{provider}:{hashlib.new(provider, payload).hexdigest()}"
        )
        entry["provider_size_bytes"] = len(payload)
    metadata = cohort["metadata"]["path"]
    shutil.copyfile(DATA / metadata, tmp_path / metadata)
    original = json.dumps(manifest).encode()
    manifest_path = tmp_path / "spatial_reference_cohorts.json"
    manifest_path.write_bytes(original)
    result = verify_local_archive(
        cohort_id, entry["url"], local_file, manifest_directory=tmp_path
    )
    assert result["locally_verified_sha256"] == hashlib.sha256(payload).hexdigest()
    assert result["size_bytes"] == len(payload)
    assert result["clinical_release_allowed"] is False
    assert result["upstream_checksum_verified"] is bool(provider)
    assert result["local_status"] == (
        "upstream_checksum_verified" if provider else "locally_hashed_unpinned"
    )
    assert manifest_path.read_bytes() == original
    if provider:
        local_file.write_bytes(payload[:-1])
        with pytest.raises(ValueError, match="provider size"):
            verify_local_archive(
                cohort_id, entry["url"], local_file, manifest_directory=tmp_path
            )
        local_file.write_bytes(payload[:-1] + b"x")
        with pytest.raises(ValueError, match="provider checksum"):
            verify_local_archive(
                cohort_id, entry["url"], local_file, manifest_directory=tmp_path
            )


def test_archive_refuses_symlinks_unknown_urls_and_empty_files(tmp_path: Path) -> None:
    cohort_id = "spatialDLPFC"
    url = reference_cohort(cohort_id)["archives"][0]["url"]
    local = tmp_path / "fixture.bin"
    local.write_bytes(b"synthetic")
    link = tmp_path / "link.bin"
    link.symlink_to(local)
    with pytest.raises(ValueError, match="symlink"):
        verify_local_archive(cohort_id, url, link)
    alias = tmp_path / "alias"
    alias.symlink_to(tmp_path, target_is_directory=True)
    with pytest.raises(ValueError, match="symlink"):
        verify_local_archive(cohort_id, url, alias / local.name)
    with pytest.raises(ValueError, match="Unknown archive URL"):
        verify_local_archive(cohort_id, url + "#wrong", local)
    local.write_bytes(b"")
    with pytest.raises(ValueError, match="nonempty"):
        verify_local_archive(cohort_id, url, local)
