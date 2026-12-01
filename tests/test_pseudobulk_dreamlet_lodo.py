import json
import os
import subprocess
from hashlib import sha256

import anndata as ad
import h5py
import numpy as np
import pytest
from scipy import sparse

from devbench.core.expression_io import open_h5ad
from devbench.mcp.plot_sidecars import verify_plot_sidecar
from rna_kernels import scrna_pseudobulk_de as kernel
from tests.m2_wave3_runtime import available_image
from tests.pseudobulk_b1_calibration import cohort, run_docker


def test_full_b1_evidence_keeps_legacy_default_json_bound():
    from rna_kernels.canonical import MAX_JSON_BYTES, canonical_json
    from rna_kernels.m2_contract import B1_RESULT_MAX_BYTES

    payload = {"rows": ["x" * 1050] * 15_706}
    with pytest.raises(ValueError, match="16 MB"):
        canonical_json(payload)
    encoded = canonical_json(payload, max_bytes=B1_RESULT_MAX_BYTES)
    assert MAX_JSON_BYTES < len(encoded) < B1_RESULT_MAX_BYTES


def test_review_counts_csc_library_depth_without_row_transpose(tmp_path, monkeypatch):
    from devbench.mcp.registry_m2_b1 import _profile_inventory

    path = tmp_path / "paired.h5ad"
    params = kernel.Parameters(**cohort(path, "S-P"))
    source = ad.read_h5ad(path)
    with open_h5ad(path) as opened:
        expected = _profile_inventory(opened, params)
    source.X = sparse.csc_matrix(source.X)
    source.write_h5ad(path)
    with open_h5ad(path) as opened:

        def no_transpose():
            pytest.fail("Gate 1 should not transpose CSC for row library totals")

        monkeypatch.setattr(opened, "iter_rows", no_transpose)
        assert _profile_inventory(opened, params).equals(expected)


def test_local_rebuilt_worker_fits_paired_legacy_h5ad(tmp_path):
    image = os.environ.get("DEVBENCH_KANG_WORKER_TEST_IMAGE")
    if not image:
        pytest.skip("Local rebuilt Kang worker is unavailable")
    from devbench.core.execution_contracts import ResourceProfile
    from devbench.engine.mounted_worker_registry import BUILTIN_WORKERS

    BUILTIN_WORKERS.admit(
        "rna_kernels.mounted_m2", ResourceProfile(memory_mb=2048), image
    )
    inputs, outputs = tmp_path / "inputs", tmp_path / "outputs"
    inputs.mkdir()
    outputs.mkdir()
    modern = tmp_path / "synthetic.h5ad"
    params = cohort(modern, "S-P")
    dataset = ad.read_h5ad(modern)
    matrix = sparse.csc_matrix(dataset.X)
    text = h5py.string_dtype("utf-8")
    obs = np.empty(
        dataset.n_obs, dtype=[("index", text)] + [(name, "i4") for name in dataset.obs]
    )
    obs["index"] = dataset.obs_names
    genes = np.empty(dataset.n_vars, dtype=[("index", text)])
    genes["index"] = dataset.var_names
    source = inputs / "expression.h5ad"
    with h5py.File(source, "w") as handle:
        levels = handle.create_group("uns")
        for name in dataset.obs:
            codes = dataset.obs[name].astype("category")
            levels[name + "_categories"] = codes.cat.categories.to_list()
            obs[name] = codes.cat.codes
        handle["obs"], handle["var"] = obs, genes
        x = handle.create_group("X")
        x.attrs.update(h5sparse_format="csc", h5sparse_shape=matrix.shape)
        x["data"], x["indices"], x["indptr"] = (
            matrix.data,
            matrix.indices,
            matrix.indptr,
        )
    request = json.dumps(
        {
            "operation": "scrna_pseudobulk_dreamlet",
            "parameters": params,
            "epistemic_purpose": "exploratory",
            "primary_count_admitted": True,
            "inputs": {
                "expression": {
                    "filename": source.name,
                    "sha256": sha256(source.read_bytes()).hexdigest(),
                }
            },
        }
    ).encode()
    (inputs / "request.json").write_bytes(request)
    subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--pull=never",
            "--network",
            "none",
            "--read-only",
            "--cap-drop=ALL",
            "--cpus=2",
            "--memory=2g",
            "--tmpfs",
            "/tmp:rw,size=1g",
            "--user",
            f"{os.getuid()}:{os.getgid()}",
            "-v",
            f"{inputs}:/inputs:ro",
            "-v",
            f"{outputs}:/outputs",
            image,
            sha256(request).hexdigest(),
        ],
        check=True,
        timeout=120,
    )
    result = json.loads((outputs / "result.json").read_bytes())
    assert (result["status"], result["design"], result["method"]) == (
        "completed",
        "paired_fixed",
        "edger_v4",
    )
    estimated = [r for r in result["rows"] if r["estimate_status"] == "estimated"]
    assert estimated and all(r["lodo_refits"] == 6 for r in estimated)
    from devbench.mcp.registry_m2_b1 import verify_b1_source

    verify_b1_source(source, result)


def test_roster_absence_and_zero(tmp_path):
    path = tmp_path / "source.h5ad"
    params = cohort(path)
    a = ad.read_h5ad(path)
    a.obs["population"] = np.where(a.obs.donor == "D0", "other", "T")
    a.X[a.obs.donor == "D1"] = 0
    a.write_h5ad(path)
    p = kernel.Parameters(
        **(params | {"population_key": "population", "population": "T"})
    )
    with open_h5ad(path) as s:
        cfg, _, inventory, _ = kernel._prepare(
            s, p, "scrna_pseudobulk_dreamlet", tmp_path
        )
    assert (
        inventory.set_index("donor").loc["D0", "profile_status"] == "absent_population"
    )
    assert inventory.set_index("donor").loc["D1", "profile_status"] == "measured_zero"
    assert cfg["method"] == "dreamlet"


@pytest.mark.parametrize(
    "regime,method",
    [
        ("S-I", "edger_v4"),
        ("S-P", "edger_v4"),
        ("P-P", "edger_v4"),
        ("unbalanced", "dreamlet"),
    ],
)
def test_real_fits(tmp_path, monkeypatch, regime, method):
    image = os.environ.get("M23_B1_R_IMAGE") or available_image()
    if not image:
        pytest.skip("Pinned M2 wave-three image is unavailable locally")
    monkeypatch.setenv("M23_B1_R_IMAGE", image)
    monkeypatch.setattr(kernel, "run_r", run_docker)
    path = tmp_path / "expression.h5ad"
    params = cohort(path, regime)
    files = kernel.run_m2(
        "scrna_pseudobulk_dreamlet", {"expression": path}, params, tmp_path
    )
    result = json.loads(files["result"].read_bytes())
    assert result["method"] == method and result["status"] == "completed"
    assert result["calibration_status"] == "uncalibrated_L1"
    verify_plot_sidecar(files["plot_sidecar"], "json")
    fits = [r for r in result["rows"] if r["estimate_status"] == "estimated"]
    assert len(fits) >= 40 and fits[0]["effect"] > 0 and fits[4]["effect"] < 0
    assert all(
        r["ci_low"] <= r["effect"] <= r["ci_high"] and r["standard_error"] > 0
        for r in fits
    )
    assert all(0 <= r["p_value"] <= r["q_value"] <= 1 for r in fits)
    assert np.mean([r["lodo_refits"] == result["donor_count"] for r in fits]) > 0.8
    assert all(r["most_influential_donor"] for r in fits)


def test_reject_fractional_and_confounding_metadata(tmp_path):
    path = tmp_path / "source.h5ad"
    params = cohort(path)
    data = ad.read_h5ad(path)
    data.X = data.X.astype(float)
    data.X[0, 0] = 0.25
    data.write_h5ad(path)
    with (
        open_h5ad(path) as source,
        pytest.raises(ValueError, match="raw_counts_required"),
    ):
        kernel._prepare(
            source, kernel.Parameters(**params), "scrna_pseudobulk_dreamlet", tmp_path
        )


@pytest.mark.parametrize("operation", ["scrna_nebula_glmm", "scrna_lemur_de"])
def test_real_cell_level(tmp_path, monkeypatch, operation):
    image = os.environ.get("M23_B1_CELL_IMAGE") or available_image()
    if not image:
        pytest.skip("Pinned M2 wave-three image is unavailable locally")
    monkeypatch.setenv("M23_B1_R_IMAGE", image)
    monkeypatch.setattr(kernel, "run_r", run_docker)
    path = tmp_path / "expression.h5ad"
    p = cohort(path, regime="S-P", genes=64)
    files = kernel.run_m2(operation, {"expression": path}, p, tmp_path)
    info = json.loads(files["result"].read_bytes())
    estimates = [r for r in info["rows"] if r["estimate_status"] == "estimated"]
    assert estimates and any(r["ci_low"] is not None for r in estimates)
    assert any(r["lodo_refits"] == 6 for r in estimates)


def test_deletion_flags_name_the_donor_and_quantify_leverage():
    import pandas as pd

    base = pd.Series(
        dict(
            status="estimated",
            effect=1.0,
            se=0.25,
            lower=0.5,
            upper=1.5,
            p_value=0.001,
            q_value=0.02,
        )
    )
    refits = pd.DataFrame(
        dict(fit_id=[1, 2, 3], effect=[-0.1, 0.9, 1.1], q_value=[0.4, 0.03, 0.02])
    )
    row = kernel._gene_result("x", base, refits, ["one", "two", "three"], 3, "edger_v4")
    assert (
        row["lodo_sign_flip_donors"]
        == row["lodo_significance_change_donors"]
        == ["one"]
    )
    assert row["most_influential_donor"] == "one"
    assert row["max_abs_effect_change"] == pytest.approx(1.1)
    assert row["influence_flags"] == [
        "sign_flip",
        "significance_change",
        "shift_exceeds_full_fit_se",
    ]


def test_paired_population_roster_includes_absent_arm(tmp_path):
    path = tmp_path / "expression.h5ad"
    params = cohort(path, "P-P")
    a = ad.read_h5ad(path)
    a = a[~((a.obs.donor == "D0") & (a.obs.population == "B"))].copy()
    a.write_h5ad(path)
    with open_h5ad(path) as source:
        cfg, _, units, _ = kernel._prepare(
            source, kernel.Parameters(**params), "scrna_pseudobulk_dreamlet", tmp_path
        )
    assert cfg["design"] == "mixed"
    absent = units[units.profile_status == "absent_population"]
    assert absent[["donor", "sample", "condition"]].values.tolist() == [
        ["D0", "D0", "B"]
    ]


def test_planted_endpoint_bound_and_cp_separation():
    from devbench.analysis.rna_release_evaluation import exact_global_null_upper
    from tests.pseudobulk_b1_calibration import DELTA, planted_upper

    assert exact_global_null_upper(0, 1, delta=DELTA) > 0.99
    assert planted_upper([0.0]) == 1.0
    assert 0 < planted_upper([0.03] * 600) < 0.07
    assert planted_upper([1.0] * 600) == 1.0


def test_heterogeneous_independent_route_uses_quality_weights(tmp_path, monkeypatch):
    image = os.environ.get("M23_B1_R_IMAGE") or available_image()
    if not image:
        pytest.skip("Pinned M2 wave-three image is unavailable locally")
    monkeypatch.setenv("M23_B1_R_IMAGE", image)
    monkeypatch.setattr(kernel, "run_r", run_docker)
    path = tmp_path / "expression.h5ad"
    params = cohort(path, "S-I") | {"heterogeneous_independent": True}
    result = kernel.run_m2(
        "scrna_pseudobulk_dreamlet", {"expression": path}, params, tmp_path
    )
    report = json.loads(result["result"].read_bytes())
    assert report["method"] == "limma_voom_qw"
    assert {r["solver"] for r in report["sensitivity"]} == {"edger_v4"}
    assert all(r["ci_low"] <= r["effect"] <= r["ci_high"] for r in report["rows"])
    assert all(r["lodo_refits"] == 12 for r in report["rows"])


def test_raw_count_outlier_is_identified_by_real_donor_deletions(tmp_path, monkeypatch):
    image = os.environ.get("M23_B1_R_IMAGE") or available_image()
    if not image:
        pytest.skip("Pinned M2 wave-three image is unavailable locally")
    monkeypatch.setenv("M23_B1_R_IMAGE", image)
    monkeypatch.setattr(kernel, "run_r", run_docker)
    path = tmp_path / "expression.h5ad"
    params = cohort(path, "S-P", seed=217863, effect=0.0)
    data = ad.read_h5ad(path)
    # Fixed, 16 cells per donor-arm: five donors show a mild decrease.
    # D0 has a planted 20-fold increase in this gene only.
    target = data.var_names.get_loc("g10")
    case = (data.obs.condition == "B").to_numpy()
    outlier = (data.obs.donor == "D0").to_numpy()
    data.X[:, target] = np.where(case, np.where(outlier, 200, 8), 10)
    data.write_h5ad(path)
    files = kernel.run_m2(
        "scrna_pseudobulk_dreamlet", {"expression": path}, params, tmp_path
    )
    result = json.loads(files["result"].read_bytes())
    row = next(r for r in result["rows"] if r["gene_id"] == "g10")
    assert row["estimate_status"] == "estimated" and row["lodo_refits"] == 6
    assert row["most_influential_donor"] == "D0"
    assert "D0" in row["lodo_sign_flip_donors"]
    assert row["max_abs_effect_change"] > row["effect"] > 0


def test_numeric_looking_and_na_categorical_levels_remain_distinct(
    tmp_path, monkeypatch
):
    image = os.environ.get("M23_B1_R_IMAGE") or available_image()
    if not image:
        pytest.skip("Pinned M2 wave-three image is unavailable locally")
    monkeypatch.setenv("M23_B1_R_IMAGE", image)
    monkeypatch.setattr(kernel, "run_r", run_docker)
    path = tmp_path / "expression.h5ad"
    params = cohort(path, "S-I") | {"categorical_covariates": ["batch"]}
    a = ad.read_h5ad(path)
    labels = np.array(["01", "1", "NA"])
    a.obs["batch"] = labels[np.array([int(d[1:]) for d in a.obs.donor]) % 3]
    a.write_h5ad(path)
    files = kernel.run_m2(
        "scrna_pseudobulk_dreamlet", {"expression": path}, params, tmp_path
    )
    result = json.loads(files["result"].read_bytes())
    assert result["diagnostics"]["design_rank"] == 4
    assert result["categorical_levels"]["cat0"] == {
        "source_column": "batch",
        "levels_by_model_id": {"1": "01", "2": "1", "3": "NA"},
    }
    assert all(r["lodo_refits"] == 12 for r in result["rows"])


def test_repeated_single_population_specimen_cannot_supply_pairing(tmp_path):
    path = tmp_path / "expression.h5ad"
    params = cohort(path, "S-I") | {
        "contrast_axis": "population",
        "population_key": "population",
    }
    a = ad.read_h5ad(path)
    a.obs["population"] = a.obs.condition.astype(str)
    a.obs["condition"] = "fixed"
    a.obs["specimen"] = a.obs.specimen.astype(str)
    # Split D0's technical aliquots, both containing only population A.
    idx = np.flatnonzero(a.obs.donor == "D0")
    a.obs.loc[a.obs_names[idx[:8]], "specimen"] = "D0_second"
    a.write_h5ad(path)
    with (
        open_h5ad(path) as source,
        pytest.raises(ValueError, match="three donors must have both"),
    ):
        kernel._prepare(
            source, kernel.Parameters(**params), "scrna_pseudobulk_dreamlet", tmp_path
        )


def test_paired_population_lodo_holds_deletions_below_pair_floor(tmp_path, monkeypatch):
    image = os.environ.get("M23_B1_R_IMAGE") or available_image()
    if not image:
        pytest.skip("Pinned M2 wave-three image is unavailable locally")
    monkeypatch.setenv("M23_B1_R_IMAGE", image)
    monkeypatch.setattr(kernel, "run_r", run_docker)
    path = tmp_path / "expression.h5ad"
    params = cohort(path, "P-P")
    a = ad.read_h5ad(path)
    remove = (a.obs.donor.isin(["D3", "D4"]) & (a.obs.population == "B")) | (
        (a.obs.donor == "D5") & (a.obs.population == "A")
    )
    a[~remove].copy().write_h5ad(path)
    files = kernel.run_m2(
        "scrna_pseudobulk_dreamlet", {"expression": path}, params, tmp_path
    )
    report = json.loads(files["result"].read_bytes())
    assert report["method"] == "dreamlet" and report["donor_count"] == 6
    failures = report["diagnostics"]["lodo_failures"]
    assert {f["donor"] for f in failures} == {"D0", "D1", "D2"}
    assert {f["reason"] for f in failures} == {
        "fewer_than_three_complete_population_pairs_after_donor_deletion"
    }
    assert all(
        r["lodo_refits"] == 3 and "incomplete_lodo" in r["influence_flags"]
        for r in report["rows"]
        if r["estimate_status"] == "estimated"
    )


def test_planted_bound_preserves_failed_study_position():
    from tests.pseudobulk_b1_batch import _aggregate
    from tests.pseudobulk_b1_calibration import planted_upper

    studied = {
        "solver": "edger_v4",
        "discoveries": 100,
        "false_discoveries": 3,
        "correct_direction_true_discoveries": 1,
        "fitted": 48,
        "failed_genes": 0,
        "ci_covered": 45,
        "versions": {},
    }
    # This contrast in ordering is measurable only above the trivial U=1 bound.
    cases = {f"s{k:03d}": dict(studied) for k in range(600)}
    cases["s001"] = {"failure": "non_estimable"}
    values = [1.0 if "failure" in case else 0.03 for case in cases.values()]
    observed = _aggregate(cases, 1.0)
    assert observed["upper"] == planted_upper(values)
    assert observed["failures"] == [["s001", "non_estimable"]]
    assert not observed["endpoint_gate_met"]
