"""Depth-null protocol custody, real per-section paired fits and bounded missingness."""

import hashlib
import json
import os
from pathlib import Path

import numpy as np
import pyarrow.parquet as pq
import pytest
from scipy.sparse import csr_matrix
from scipy.stats import beta, false_discovery_control

from rna_kernels.spatial_io import _generated_count_admission, stage_spatial_inputs
from rna_kernels.spatial_svg import run_spatial_svg

RECEIPTS = Path(__file__).resolve().parents[1] / "validation/m4-2"


@pytest.mark.skipif(not RECEIPTS.exists(), reason="archived receipts removed")
def test_frozen_null_protocol_and_study_level_bounds():
    output = json.loads((RECEIPTS / "depth-results.json").read_text())
    protocol_file = RECEIPTS / "depth-protocol-v2.json"
    protocol = json.loads(protocol_file.read_text())
    assert (
        protocol["supersedes_sha256"]
        == hashlib.sha256((RECEIPTS / "depth-protocol.json").read_bytes()).hexdigest()
    )
    assert (
        output["protocol_sha256"]
        == hashlib.sha256(protocol_file.read_bytes()).hexdigest()
    )
    table = RECEIPTS / "depth-study-results.parquet"
    assert (
        output["study_results_sha256"] == hashlib.sha256(table.read_bytes()).hexdigest()
    )
    assert sum(b["cross_gap_edges"] for b in output["batches"]) == 0
    for method, summary in output["methods"].items():
        df = pq.read_table(table, filters=[("method", "=", method)]).to_pandas()
        assert len(df) == 1200 * 32
        assert len(df.drop_duplicates(["study", "gene_id"])) == len(df)
        if summary["estimated_genes"] != len(df):
            assert summary["upper_confidence_bound"] is None
            continue
        hits = df.loc[df.q_value <= 0.05, "study"].nunique()
        expected = beta.ppf(1 - 0.025 / 4, hits + 1, 1200 - hits) if hits < 1200 else 1
        assert summary["upper_confidence_bound"] == pytest.approx(expected)
        assert summary["passes_depth_null_bound"] == bool(expected <= 0.075)


@pytest.mark.skipif(not RECEIPTS.exists(), reason="archived receipts removed")
def test_receipted_fits_preserve_calls_correlations_and_bh():
    raw = json.loads((RECEIPTS / "svg-study0.json").read_text())
    section = raw["sections"][0]
    tracks = [section[k] for k in ("sparkx_unadjusted", "sparkx_depth_conditioned")]
    assert (
        tracks[0].keys()
        == tracks[1].keys()
        == section["gene_depth_correlations"].keys()
    )
    for track in tracks:
        p = np.array([v["p_value"] for v in track.values()])
        q = np.array([v["q_value"] for v in track.values()])
        assert np.all((p >= 0) & (q >= p) & (q <= 1))
        np.testing.assert_allclose(q, false_discovery_control(p), atol=1e-14)
    collapsed = {
        g
        for g in tracks[0]
        if tracks[0][g]["q_value"] <= 0.05 < tracks[1][g]["q_value"]
    }
    assert set(section["collapsed_gene_ids"]) == collapsed
    assert section["capture_depth_confounded"] == any(
        abs(section["gene_depth_correlations"][g]) > 0.6 for g in collapsed
    )
    assert raw["clinical_release_allowed"] is False


def _fixture(tmp_path):
    xy = [(0, 0), (1, 0), (0, 1), (1, 1)]
    spots = [
        dict(
            spot_id=f"{d}-{i}",
            donor_id=d,
            section_id="same",
            tissue_mask_id="m",
            x=x,
            y=y,
        )
        for d in ["A", "B"]
        for i, (x, y) in enumerate(xy)
    ]
    masks = [
        dict(
            donor_id=d,
            section_id="same",
            tissue_mask_id="m",
            geometry={
                "type": "Polygon",
                "coordinates": [[[-1, -1], [2, -1], [2, 2], [-1, 2], [-1, -1]]],
            },
        )
        for d in ["A", "B"]
    ]
    mat = np.array([[0, 0], [1, 2], [3, 1], [5, 3]] * 2)
    return stage_spatial_inputs(
        tmp_path / "stage", spots, csr_matrix(mat), ["g", "h"], masks
    )


def test_requires_verified_stage_and_pinned_images(tmp_path):
    stage = _fixture(tmp_path)
    with pytest.raises(ValueError, match="pinned_image"):
        run_spatial_svg(stage, image="latest")
    with pytest.raises(ValueError, match="raw_count_stage_binding"):
        run_spatial_svg(stage)
    with (stage / "counts.mtx").open("ab") as out:
        out.write(b" ")
    with pytest.raises(ValueError, match="hash_mismatch"):
        run_spatial_svg(stage)


@pytest.mark.skipif(
    not os.getenv("DEVHARNESS_M42_SVG_IMAGE"),
    reason="pinned offline spatial R image required",
)
def test_real_r_nested_sections_and_missing_fits(tmp_path):
    stage = _fixture(tmp_path)
    result = run_spatial_svg(
        stage,
        admission=_generated_count_admission(
            stage,
            csr_matrix([[0, 0], [1, 2], [3, 1], [5, 3]] * 2),
            generator="test_fixture",
        ),
        image=os.environ["DEVHARNESS_M42_SVG_IMAGE"],
        include_nnsvg=True,
    )
    assert result["status"] == "unavailable"
    assert len(result["sections"]) == 2
    for section in result["sections"]:
        assert section["section_id"] == "same"
        assert section["n_fitted_spots"] == 3
        assert section["zero_library_spot_ids"] == [f"{section['donor_id']}-0"]
        assert not section["capture_depth_confounded"]
        assert section["depth_correlation_rho"] is None
        for k in ["sparkx_unadjusted", "sparkx_depth_conditioned", "nnsvg"]:
            assert set(section[k]) == {"g", "h"}
            assert all(
                row
                == {
                    "p_value": None,
                    "q_value": None,
                    "missing_reason": "fewer_than_four_nonempty_spots",
                }
                for row in section[k].values()
            )


@pytest.mark.skipif(not RECEIPTS.exists(), reason="archived receipts removed")
def test_release_replay_and_mixture_mode_custody():
    replay = json.loads((RECEIPTS / "svg-parity.json").read_text())
    release = json.loads((RECEIPTS / "depth-results.json").read_text())
    for track in ("sparkx_unadjusted", "sparkx_depth_conditioned"):
        assert replay["same_arch"][track]["passed"]
        checks = replay["cross_arch"][track]
        assert checks["passed"] and checks["checks"]["p_value.log10"]["compared"] == 32
        assert not checks["violations"]
    assert sum(b["kernel_modes"]["mixture"] for b in release["batches"]) == 1200
    expected_hash = hashlib.sha256(
        (RECEIPTS.parents[1] / "src/rna_kernels/r/spatial_sparkx_nnsvg.R").read_bytes()
    ).hexdigest()
    assert {b["worker_sha256"] for b in release["batches"]} == {expected_hash}


@pytest.mark.skipif(not RECEIPTS.exists(), reason="archived receipts removed")
def test_preserve_failed_mixture_and_explicit_grid_recovery():
    failed = json.loads((RECEIPTS / "svg-mixture-grid-failure.json").read_text())
    recovered = json.loads((RECEIPTS / "svg-mirrors.json").read_text())
    for label, record in (
        ("svg-mixture-grid-failure", failed),
        ("svg-mirror-families", recovered),
    ):
        assert (
            record["families_sha256"]
            == hashlib.sha256((RECEIPTS / f"{label}.parquet").read_bytes()).hexdigest()
        )
    for cohort, n in (("kuppe_2022", 28), ("spatialDLPFC", 30)):
        first = failed["cohorts"][cohort]
        second = recovered["cohorts"][cohort]
        assert first["stage_manifest_sha256"] == second["stage_manifest_sha256"]
        assert second["sections"] == n
        assert second["claim_scope"] == "within_section_spatial_pattern"
        for track in ("sparkx_unadjusted", "sparkx_depth_conditioned"):
            assert first["tracks"][track]["estimated"] == 0
            assert second["tracks"][track]["estimated"] == 96 * n
