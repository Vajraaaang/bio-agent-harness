import json

import numpy as np
import pytest
from scipy import sparse, stats

from devbench.core.spatial_reference_cohorts import write_synthetic_reference
from rna_kernels import spatial_domains_deconv as domain
from rna_kernels.spatial_io import _RawSpatialAdmission, stage_spatial_inputs


def _rows(donors=6, sections=2):
    spots, masks = [], []
    for d in range(donors):
        for s in range(sections):
            section = f"s{d}-{s}"
            unit = {"donor_id": f"d{d}", "section_id": section, "tissue_mask_id": "m"}
            masks.append(
                {
                    **unit,
                    "geometry": {
                        "type": "Polygon",
                        "coordinates": [[(-1, -1), (4, -1), (4, 3), (-1, 3), (-1, -1)]],
                    },
                }
            )
            for n in range(2 + s):
                spots.append(
                    {
                        **unit,
                        "spot_id": f"{section}-{n}",
                        "arm": "a" if d < 3 else "b",
                        "x": float(n),
                        "y": 0.0,
                        "histology_label": str(n % 2),
                    }
                )
    return spots, masks


def _stage(path, donors=6):
    spots, masks = _rows(donors)
    counts = sparse.csr_matrix(np.full((len(spots), 3), 50, dtype=int))
    return stage_spatial_inputs(path, spots, counts, ["a", "b", "c"], masks)


def test_uneven_sections_equal_donors_whole_donor_refits():
    spots, _ = _rows()
    profile = {}
    for r in spots:
        d = int(r["donor_id"][1:])
        s = int(r["section_id"][-1])
        profile[r["spot_id"]] = {"x": d / 8 + s / 8, "flat": 0.4}
    replication = domain.spatial_replication(spots)
    fit = domain._replicated_fit(
        spots, {"weights": profile}, replication, True, comparative=True
    )
    assert fit["donor_endpoints"]["d0"]["x"] == 1 / 16
    assert len(fit["lodo_refits"]) == 6
    for fold in fit["lodo_refits"]:
        omitted = fold["omitted_donor"]
        assert omitted not in fold["retained_donors"]
        assert len(fold["omitted_sections"]) == 2
        assert len(fold["retained_donors"]) == 5
    assert fit["group_effect"]["x"] == pytest.approx(3 / 8)
    stats_by_name = {r["endpoint"]: r for r in fit["group_fit"]}
    expected = stats.ttest_ind([0, 1, 2], [3, 4, 5], equal_var=False)
    assert stats_by_name["x"]["p"] == pytest.approx(expected.pvalue)
    assert stats_by_name["x"]["q"] == pytest.approx(min(1.0, 2 * expected.pvalue))
    assert stats_by_name["flat"]["p"] is None
    assert stats_by_name["flat"]["q"] is None
    json.dumps(fit, allow_nan=False)


def test_nesting_does_not_promote_serial_sections():
    spots, _ = _rows(1, 8)
    report = domain.spatial_replication(spots)
    assert report["n_sections"] == 8 and report["n_donors"] == 1
    assert report["claim_ceiling"] == "within_section_spatial_pattern"
    assert not report["group_comparison_eligible"] and not report["lodo_eligible"]
    with pytest.raises(ValueError, match="multiple donors"):
        domain.spatial_replication(
            [*spots, {**spots[0], "spot_id": "z", "donor_id": "other"}]
        )
    with pytest.raises(ValueError, match="inconsistent arm"):
        domain.spatial_replication(
            [*spots, {**spots[0], "spot_id": "z", "arm": "other"}]
        )
    assert not domain.spatial_replication(_rows(5)[0])["group_comparison_eligible"]


def test_banksy_checks_all_tied_neighbors_for_mask_coverage():
    spots, _ = _rows(1, 1)
    geometry = {
        "type": "MultiPolygon",
        "coordinates": [
            [[(-1, -1), (0.1, -1), (0.1, 1), (-1, 1), (-1, -1)]],
            [[(0.9, -1), (2, -1), (2, 1), (0.9, 1), (0.9, -1)]],
        ],
    }
    mask = {k: spots[0][k] for k in ("section_id", "donor_id", "tissue_mask_id")}
    with pytest.raises(ValueError, match="mask-safe"):
        domain._safe_neighbors(spots, [{**mask, "geometry": geometry}], 1)


def test_dispatch_domains_contingency(tmp_path, monkeypatch):
    stage = _stage(tmp_path / "stage")
    spots, _ = _rows()

    def assignment_adapter(got_stage, cfg):
        assert got_stage == stage
        assert cfg["k_neighbors"] == 1
        return {
            "assignments": {
                r["spot_id"]: "domain" + r["histology_label"] for r in spots
            }
        }

    monkeypatch.setattr(domain, "_r_fit", assignment_adapter)
    receipt = domain.run_spatial_domains_deconv(
        stage,
        admission=_RawSpatialAdmission(stage, {"counts": "test_raw_counts"}),
        run_lodo=True,
    )
    assert receipt["annotation_agreement"]["ari"] == 1
    assert receipt["annotation_agreement"]["nmi"] == 1
    assert receipt["contingency"]["1"]["domain1"] == 12
    assert len(receipt["lodo_refits"]) == 6
    assert receipt["clinical_release_allowed"] is False


@pytest.mark.parametrize("mode", ["full", "doublet", "multi"])
def test_cpu_multi_section_routes_to_rctd(tmp_path, monkeypatch, mode):
    stage = _stage(tmp_path / "stage", 1)
    ref = write_synthetic_reference(tmp_path / "ref", "kuppe_2022")
    monkeypatch.setattr(domain, "_cuda_available", lambda: False)

    def fit(got_stage, config):
        assert config["method"] == "rctd" and config["rctd_mode"] == mode
        raise RuntimeError("native dependency unavailable")

    monkeypatch.setattr(domain, "_r_fit", fit)
    result = domain.run_spatial_domains_deconv(
        stage,
        admission=_RawSpatialAdmission(
            stage, {"counts": "test_raw_counts", "reference": "test_fixture"}, ref
        ),
        method="cell2location",
        reference=ref,
        allow_cpu_cell2location=True,
        rctd_mode=mode,
    )
    assert result["method"] == "rctd"
    assert result["status"] == "unavailable"
    assert "bounded single-section" in result["cell2location_deferred_reason"]
    assert result["weights"] == {}


def test_bad_reference_header_refused_before_fit(tmp_path):
    ref = write_synthetic_reference(tmp_path / "ref", "kuppe_2022")
    (ref / "counts.mtx").write_text(
        "%%MatrixMarket matrix coordinate integer general\n3 600000 0\n"
    )
    with pytest.raises(ValueError, match="reference header"):
        domain._reference(ref)


def test_ambiguous_domain_alignment_is_unassessed():
    primary = dict(zip("abcd", "AABB", strict=True))
    refit = dict(zip("abcd", "XYXY", strict=True))
    assert domain._aligned_assignments(primary, refit) is None


def test_descriptive_never_fits_group_comparison():
    spots, _ = _rows()
    rep = domain.spatial_replication(spots)
    weights = {r["spot_id"]: {"T": 0.5} for r in spots}
    result = domain._replicated_fit(spots, {"weights": weights}, rep, True)
    assert "group_fit" not in result
    assert all("group_fit" not in refit for refit in result["lodo_refits"])


@pytest.mark.parametrize(
    "payload,status",
    [
        (
            {
                "group_fit": [{"p": 0.05, "q": 0.1}],
                "lodo_refits": [{"group_fit": [{"p": 0, "q": 1}]}],
            },
            "verified",
        ),
        ({"lodo_refits": [{"group_fit": [{"p": 0.1, "q": 0.2}]}]}, "verified"),
        ({}, "not_evaluated"),
        ({"group_fit": [{"p": None, "q": None}], "lodo_refits": [{}]}, "not_evaluated"),
        ({"group_fit": [{"p": 0.8, "q": 0.1}]}, "failed"),
        (
            {
                "group_fit": [{"p": 0.1, "q": 0.2}],
                "lodo_refits": [{"group_fit": [{"p": 0.1, "q": None}]}],
            },
            "failed",
        ),
        ({"lodo_refits": [{"group_fit": [{"p": None, "q": 0.2}]}]}, "failed"),
        ({"group_fit": [{"p": 0}]}, "failed"),
        ({"group_fit": [{"p": -1, "q": 1}]}, "failed"),
        ({"group_fit": [{"p": 0, "q": 2}]}, "failed"),
        ({"lodo_refits": {}}, "failed"),
        ({"lodo_refits": [None]}, "failed"),
        ({"group_fit": False}, "failed"),
        ({"group_fit": [False]}, "failed"),
    ],
)
def test_spatial_probability_bounds(tmp_path, payload, status):
    from devbench.mcp.receipts import _probability_bounds

    path = tmp_path / "result.json"
    path.write_text(
        json.dumps({"schema": "devbench.spatial-domains-deconv/1", **payload})
    )
    files = {"result": ({"kind": "table", "format": "json"}, path, {})}
    assert _probability_bounds(files) == status
