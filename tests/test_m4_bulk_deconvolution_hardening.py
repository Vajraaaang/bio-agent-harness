from hashlib import sha256

import numpy as np
import pandas as pd
import pytest

from devbench.core._hashing import canonical_sha256
from devbench.core.bulk_deconvolution import (
    BulkDeconvolutionSpec,
    fit_bulk_deconvolution,
)


def _mixtures(root, donors=3, include_right=True):
    # Hidden cells have the same linear expression as equal numbers of A and B.
    # No hidden cells or labels appear in the supplied reference.
    a = np.array([70, 10, 10, 30, 20, 20])
    b = np.array([10, 70, 30, 10, 20, 20])
    hidden = (a + b) // 2
    genes = [f"g{i}" for i in range(len(a))]
    bulk = pd.DataFrame(
        {"gene_id": genes, "hidden_only": 4 * hidden, "mixed": 3 * a + b, "empty": 0}
    )
    ref = pd.DataFrame({"gene_id": genes})
    labels = []
    shift = (a - b) // 20
    for name, profile in [("A", a), ("B", b)]:
        if name == "B" and not include_right:
            continue
        for i in range(donors):
            cell = f"{name}{i}"
            ref[cell] = profile + shift * (2 * i - donors + 1)
            labels.append((cell, f"d{i}", name))
    meta = pd.DataFrame(labels, columns=["cell_id", "donor_id", "cell_type"])
    paths = [root / name for name in ("bulk.csv", "ref.csv", "meta.csv")]
    for frame, path in zip((bulk, ref, meta), paths, strict=True):
        frame.to_csv(path, index=False)
    return paths, BulkDeconvolutionSpec(
        format="devbench.bulk-deconvolution/2",
        bulk_sha256=sha256(paths[0].read_bytes()).hexdigest(),
        reference_sha256=sha256(paths[1].read_bytes()).hexdigest(),
        metadata_sha256=sha256(paths[2].read_bytes()).hexdigest(),
        bulk_measurement="counts",
        reference_measurement="raw_counts",
        min_shared_genes=4,
        variance_floor=1e-5,
    )


def test_missing_population_can_fit_exactly_and_risk_remains_disclosed(tmp_path):
    paths, spec = _mixtures(tmp_path)
    result = fit_bulk_deconvolution(*paths, spec)
    hidden = result["samples"][0]
    assert hidden["proportions"] == pytest.approx({"A": 0.5, "B": 0.5})
    assert hidden["rmse"] < 1e-12
    risk = result["omitted_cell_type_risk"]["by_sample"]["hidden_only"]
    assert risk["status"] == "omission_unresolved"
    assert risk["relative_outside_span_residual"] < 1e-12
    dropped = result["omitted_cell_type_sensitivity"]["hidden_only"]
    for omitted, kept in [("A", "B"), ("B", "A")]:
        assert dropped[omitted]["proportions"] == {kept: 1.0}
        assert dropped[omitted]["rmse_change"] > 0.0
        assert dropped[omitted]["max_retained_proportion_change"] == pytest.approx(0.5)
    assert result["clinical_release_allowed"] is False
    assert result["receipt_sha256"] == canonical_sha256(
        {k: v for k, v in result.items() if k != "receipt_sha256"}
    )


def test_cell_size_and_donor_uncertainty_follow_independent_units(tmp_path):
    paths, spec = _mixtures(tmp_path)
    result = fit_bulk_deconvolution(*paths, spec)
    size = result["cell_size_factor_sensitivity"]["mixed"]
    assert size["A"]["2.0"]["A"] == pytest.approx(0.6)
    assert size["B"]["0.5"]["A"] == pytest.approx(0.6)
    assert size["B"]["2.0"]["B"] == pytest.approx(1 / 7)
    assert "RNA content" in result["cell_size_identifiability_disclosure"]
    uncertainty = result["reference_donor_uncertainty"]["mixed"]
    assert uncertainty["status"] == "estimated"
    assert uncertainty["donors_refit"] == ["d0", "d1", "d2"]
    # Independently refit with each donor's cells removed throughout the reference.
    ref, meta = (pd.read_csv(p) for p in paths[1:])
    fits = []
    for donor in uncertainty["donors_refit"]:
        removed = meta.donor_id == donor
        ref.drop(columns=list(meta.loc[removed, "cell_id"])).to_csv(
            paths[1], index=False
        )
        meta.loc[~removed].to_csv(paths[2], index=False)
        trimmed = spec.model_copy(
            update={
                "format": "devbench.bulk-deconvolution/1",
                "reference_sha256": sha256(paths[1].read_bytes()).hexdigest(),
                "metadata_sha256": sha256(paths[2].read_bytes()).hexdigest(),
            }
        )
        fits.append(
            fit_bulk_deconvolution(*paths, trimmed)["samples"][1]["proportions"]
        )
    for name in ["A", "B"]:
        values = [fit[name] for fit in fits]
        assert max(values) - min(values) == pytest.approx(0.10)
        assert uncertainty["bounds"][name] == pytest.approx(
            {"lower": min(values), "upper": max(values)}
        )
    assert "confidence" in result["uncertainty_disclosure"]


def test_insufficient_donors_failed_samples_and_single_reference_type(tmp_path):
    paths, spec = _mixtures(tmp_path, donors=2, include_right=False)
    result = fit_bulk_deconvolution(*paths, spec)
    interval = result["reference_donor_uncertainty"]["hidden_only"]
    assert interval["status"] == "not_estimable"
    assert interval["bounds"] is None
    assert (
        interval["missing_reason"] == "insufficient_donors_after_reference_donor_drop"
    )
    drop = result["omitted_cell_type_sensitivity"]["hidden_only"]["A"]
    assert drop["status"] == "not_estimable" and drop["proportions"] is None
    assert result["cell_size_factor_sensitivity"]["empty"] is None
    unsupported = result["reference_donor_uncertainty"]["mixed"]
    assert unsupported["status"] == "not_estimable"
    assert unsupported["bounds"] is None
    assert (
        unsupported["missing_reason"]
        == "insufficient_donors_after_reference_donor_drop"
    )
    assert unsupported["donors_refit"] == []
    assert result["reference_donor_uncertainty"]["empty"]["bounds"] is None
    assert result["omitted_cell_type_sensitivity"]["empty"]["A"]["rmse_change"] is None


def test_v1_stays_compatible_and_v2_samples_preserve_point_fit(tmp_path):
    paths, spec = _mixtures(tmp_path)
    legacy = BulkDeconvolutionSpec.model_validate(spec.model_dump(exclude={"format"}))
    v1 = fit_bulk_deconvolution(*paths, legacy)
    v2 = fit_bulk_deconvolution(*paths, spec)
    assert v1["format"] == "devbench.bulk-deconvolution-result/1"
    assert "reference_donor_uncertainty" not in v1
    assert v2["format"] == "devbench.bulk-deconvolution-result/2"
    assert v2["samples"] == v1["samples"]


def test_incomplete_donor_refits_withhold_bounds(tmp_path):
    paths, spec = _mixtures(tmp_path)
    ref = pd.read_csv(paths[1]).drop(columns="A2")
    meta = pd.read_csv(paths[2])
    meta.loc[meta.cell_id != "A2"].to_csv(paths[2], index=False)
    ref.to_csv(paths[1], index=False)
    changed = spec.model_copy(
        update={
            "reference_sha256": sha256(paths[1].read_bytes()).hexdigest(),
            "metadata_sha256": sha256(paths[2].read_bytes()).hexdigest(),
        }
    )
    result = fit_bulk_deconvolution(*paths, changed)
    row = result["reference_donor_uncertainty"]["mixed"]
    assert row["donors_refit"] == ["d2"]
    assert set(row["failed_refits"]) == {"d0", "d1"}
    assert row["status"] == "not_estimable"
    assert row["bounds"] is None


def test_distinct_missing_type_flags_outside_span_against_matched_control(tmp_path):
    paths, spec = _mixtures(tmp_path)
    bulk = pd.read_csv(paths[0])
    # Equal numbers of cells and equal RNA mass per cell in both samples.
    # Replace the B cells of the represented A:A:A:B mixture with C cells.
    a = np.array([70, 10, 10, 30, 20, 20])
    c = np.array([0, 0, 0, 0, 160, 0])
    bulk["distinct_hidden"] = 3 * a + c
    bulk.to_csv(paths[0], index=False)
    spec = spec.model_copy(
        update={"bulk_sha256": sha256(paths[0].read_bytes()).hexdigest()}
    )
    result = fit_bulk_deconvolution(*paths, spec)
    risks = result["omitted_cell_type_risk"]
    missing = risks["by_sample"]["distinct_hidden"]
    control = risks["by_sample"]["mixed"]
    assert missing["status"] == "elevated_unexplained_expression"
    assert missing["relative_outside_span_residual"] > risks["relative_l2_threshold"]
    assert control["status"] == "omission_unresolved"
    assert control["relative_outside_span_residual"] < 1e-12
    # The represented control can also be sensitive to dropping a *known* type.
    assert control["worst_drop_cell_type"] == "A"
    assert control["max_drop_relative_rmse_increase"] > risks["relative_l2_threshold"]
    assert control["drop_sensitive"] is True
    assert risks["by_sample"]["empty"]["status"] == "not_estimable"
