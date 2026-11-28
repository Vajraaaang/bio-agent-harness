"""Live SCEPTRE calibration on pre-defined synthetic screen regimes."""

import json
import shutil
import subprocess
from hashlib import sha256

import anndata as ad
import numpy as np
import pandas as pd
import pytest

from devbench.core.perturbation_analysis import (
    PerturbationComparison,
    require_perturbation_comparison,
)
from rna_kernels.scrna_perturbation import ntc_diagnostics


# Fixed data and solver seeds across both regimes. The inflated panel changes
# the guide assignment mechanism alone and keeps the expression draws fixed.
def make_screen(directory, regime):
    rng = np.random.default_rng(20261127)
    n, g = 1600, 48
    genes = [f"gene{i}" for i in range(g)]
    group = rng.integers(0, 2, n)
    donors = rng.integers(0, 6, n)
    rates = rng.uniform(2.0, 8.0, g) * np.exp(rng.normal(0, 0.18, (n, 1)))
    rates *= np.where((group[:, None] == 1) == (np.arange(g) < g // 2), 1.8, 0.55)
    assigned = rng.integers(0, 8, n)
    target = rng.random(n) < 0.14
    if regime == "inflated":
        assigned = assigned % 4 + 4 * group
    assigned[target] = 8
    counts = rng.negative_binomial(12.0, 12.0 / (12.0 + rates)).astype("i4")
    counts[target, 0] = rng.binomial(counts[target, 0], 0.15)
    guide_ids = [f"guide{i}" for i in range(9)]
    guides = np.zeros((n, len(guide_ids)), dtype="i4")
    guides[np.arange(n), assigned] = rng.integers(10, 25, n)
    if regime == "high":
        more = rng.integers(0, len(guide_ids) - 1, n)
        guides[np.arange(n), more] += rng.integers(7, 18, n)
    obj = ad.AnnData(
        counts,
        obs=pd.DataFrame(
            {"donor": [f"d{k}" for k in donors], "batch": [f"b{k}" for k in group]},
            index=[f"c{i}" for i in range(n)],
        ),
        var=pd.DataFrame(index=genes),
    )
    obj.obsm["guide_counts"] = pd.DataFrame(
        guides, index=obj.obs_names, columns=guide_ids
    )
    obj.write_h5ad(directory / "expression.h5ad")
    (directory / "guides.json").write_text(
        json.dumps(
            dict(
                guide_ids=guide_ids,
                targets=["non-targeting"] * 8 + ["perturbation"],
                discovery_pairs=[["perturbation", "gene0"]],
            )
        )
    )


def _docker_runtime():
    from devharness_controlled import native_contracts as pins

    if not shutil.which("docker"):
        pytest.skip("Offline B10 kernel image unavailable")
    for image in pins.M2_WAVE4_IMAGES.values():
        if (
            subprocess.run(
                ["docker", "image", "inspect", image], capture_output=True
            ).returncode
            == 0
        ):
            return image
    pytest.skip("Pinned SCEPTRE 0.99.0 CPU image unavailable")


def _run_live(tmp_path, operation, parameters, purpose):
    image = _docker_runtime()
    (tmp_path / "outputs").mkdir()
    inputs = tmp_path / "inputs"
    inputs.mkdir()
    bindings = {}
    for filename in ("expression.h5ad", "guides.json"):
        path = (tmp_path / filename).rename(inputs / filename)
        bindings[path.stem] = dict(
            filename=filename, sha256=sha256(path.read_bytes()).hexdigest()
        )
    raw = json.dumps(
        dict(
            operation=operation,
            parameters=parameters,
            epistemic_purpose=purpose,
            primary_count_admitted=True,
            inputs=bindings,
        )
    ).encode()
    (inputs / "request.json").write_bytes(raw)
    from devbench.mcp.plot_sidecars import verify_plot_sidecar

    subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network",
            "none",
            "--cpus",
            "2",
            "--memory",
            "4g",
            "--env",
            "OPENBLAS_NUM_THREADS=1",
            "--env",
            "OMP_NUM_THREADS=1",
            "--env",
            "NUMBA_NUM_THREADS=2",
            "--env",
            "NUMBA_CACHE_DIR=/tmp/numba",
            "-v",
            f"{inputs}:/inputs:ro",
            "-v",
            f"{tmp_path / 'outputs'}:/outputs",
            "--entrypoint",
            "python3.13",
            image,
            "-m",
            "rna_kernels.mounted_m2",
            sha256(raw).hexdigest(),
        ],
        check=True,
        timeout=300,
    )
    output = tmp_path / "outputs"
    summary = json.loads((output / "summary.json").read_text())
    assert summary["request_sha256"] == sha256(raw).hexdigest()
    assert summary["output_sha256"] == {
        n: sha256((output / n).read_bytes()).hexdigest()
        for n in ("result.json", "plot_sidecar.json")
    }
    verify_plot_sidecar(output / "plot_sidecar.json", "json")
    return json.loads((output / "result.json").read_text())


@pytest.mark.parametrize("regime", ["clean", "inflated", "high", "unmodeled_batch"])
def test_sceptre_on_observed_guide_and_response_counts(tmp_path, regime):
    make_screen(tmp_path, regime)
    params = {"moi": "high" if regime == "high" else "low"}
    if regime == "clean":
        params["categorical_covariates"] = ["batch"]
    result = _run_live(tmp_path, "scrna_sceptre", params, "confirmatory")
    from rna_kernels.scrna_perturbation import verify_sceptre_result

    verify_sceptre_result(
        result, params, "confirmatory", guides_path=tmp_path / "inputs/guides.json"
    )
    if regime == "clean":
        with pytest.raises(ValueError):
            verify_sceptre_result(
                dict(result, ntc_rejections=0), params, "confirmatory"
            )
        bad = [dict(r) for r in result["rows"]]
        next(r for r in bad if r["role"] == "discovery")["q_value"] = 1.0
        with pytest.raises(ValueError):
            verify_sceptre_result(dict(result, rows=bad), params, "confirmatory")
    recalculated = ntc_diagnostics(result["rows"])
    assert result["ntc_rejections"] == recalculated["ntc_rejections"]
    if regime != "high":
        assert result["ntc_calibration_status"] == (
            "calibrated" if regime == "clean" else "miscalibrated_inflated"
        )
    else:
        assert result["assignment"]["n_multi_assigned"] > 0
        assert result["ntc_calibration_status"] == "calibrated"
        assert result["ntc_qq_support"] == "informative"
    [target] = [r for r in result["rows"] if r["role"] == "discovery"]
    assert 0 <= target["p_value"] <= target["q_value"] <= 0.05 and target["effect"] < 0
    assert result["clinical_release_allowed"] is result["e5_promoted"] is False
    assert result["calibration_status"] == "uncalibrated_L1"
    assert result["n_ntc_pairs"] >= 64
    print(
        regime,
        {
            k: result[k]
            for k in (
                "ntc_calibration_status",
                "n_ntc_pairs",
                "ntc_rejections",
                "ntc_rejection_rate",
                "ntc_lambda",
            )
        },
        target,
    )


def test_insufficient_ntc_and_duplicate_pairs_fail_closed():
    row = dict(role="ntc", guide_target="ntc1", gene="gene1", p_value=0.61)
    assert ntc_diagnostics([row])["ntc_calibration_status"] == "insufficient_ntc_pairs"
    with pytest.raises(ValueError, match="Duplicated"):
        ntc_diagnostics([row, row])


@pytest.mark.parametrize(
    ("values", "status", "support"),
    [
        (np.ones(64), "insufficient_ntc_pairs", "uninformative_p_value_dispersion"),
        (
            np.linspace(0.49, 0.51, 64),
            "insufficient_ntc_pairs",
            "uninformative_p_value_dispersion",
        ),
        (
            np.linspace(0.60, 1.0, 64),
            "insufficient_ntc_pairs",
            "strongly_conservative_qq_shift",
        ),
        (np.tile([0.25, 0.50, 0.75, 1.0], 16), "calibrated", "informative"),
        (np.zeros(64), "miscalibrated_inflated", "uninformative_p_value_dispersion"),
    ],
)
def test_ntc_shape_gate(values, status, support):
    rows = [
        dict(
            role="ntc",
            guide_target=f"guide{i // 8}",
            gene=f"gene{i % 8}",
            p_value=float(p),
        )
        for i, p in enumerate(values)
    ]
    diagnostics = ntc_diagnostics(rows)
    assert diagnostics["ntc_calibration_status"] == status
    assert diagnostics["ntc_qq_support"] == support


def test_ntc_qq_requires_effective_guide_support():
    rows = [
        dict(
            role="ntc",
            guide_target=f"guide{i % 4}" if i < 4 else "guide0",
            gene=f"gene{i}",
            p_value=(i + 1) / 64,
        )
        for i in range(64)
    ]
    diagnostics = ntc_diagnostics(rows)
    assert diagnostics["ntc_calibration_status"] == "insufficient_ntc_pairs"
    assert diagnostics["ntc_qq_support"] == "insufficient_effective_control_support"


def test_deep_predictor_cannot_self_certify():
    fields = dict(
        stage="E4",
        model_id="GEARS",
        input_sha256="a" * 64,
        frozen_plan_sha256="b" * 64,
        predictor_run_sha256="c" * 64,
        additive_linear_run_sha256="d" * 64,
        control_mean_run_sha256="e" * 64,
        evaluation_sha256="f" * 64,
        split_unit="donor",
        training_units=("a", "b"),
        evaluation_units=("c",),
        metric="rmse",
        predictor_score=0.55,
        additive_linear_score=0.44,
        control_mean_score=0.75,
    )
    check = dict(purpose="confirmatory", model_id="GEARS", input_sha256="a" * 64)
    with pytest.raises(ValueError, match="Verified executed"):
        require_perturbation_comparison(**check)
    comparison = PerturbationComparison(**fields)
    with pytest.raises(ValueError, match="Verified executed"):
        require_perturbation_comparison(**check, comparison=comparison)
    with pytest.raises(ValueError, match="disjoint"):
        PerturbationComparison(**{**fields, "evaluation_units": ("b",)})
    from devbench.core.scientific_types import content_sha256

    protocol = dict(
        stage="E4",
        input_sha256=fields["input_sha256"],
        candidates=["GEARS", "additive_linear", "control_mean"],
        split_unit="donor",
        training_units=["a", "b"],
        evaluation_units=["c"],
        metric="rmse",
    )
    plan_sha = content_sha256(protocol)
    records = {plan_sha: protocol}
    runs = {}
    for method in protocol["candidates"]:
        execution = dict(
            method=method,
            status="completed",
            plan_sha256=plan_sha,
            input_sha256=protocol["input_sha256"],
        )
        run_sha = content_sha256(execution)
        runs[method] = run_sha
        records[run_sha] = execution
    evaluation = dict(
        status="completed",
        plan_sha256=plan_sha,
        executions=runs,
        metric="rmse",
        scores={"GEARS": 0.55, "additive_linear": 0.44, "control_mean": 0.75},
    )
    eval_sha = content_sha256(evaluation)
    records[eval_sha] = evaluation
    comparison = PerturbationComparison(
        **(
            fields
            | dict(
                frozen_plan_sha256=plan_sha,
                predictor_run_sha256=runs["GEARS"],
                additive_linear_run_sha256=runs["additive_linear"],
                control_mean_run_sha256=runs["control_mean"],
                evaluation_sha256=eval_sha,
            )
        )
    )
    require_perturbation_comparison(
        **check, comparison=comparison, resolve_record=records.get
    )
    with pytest.raises(ValueError, match="Unverified"):
        require_perturbation_comparison(
            **check, comparison=comparison, resolve_record=lambda _: True
        )
    records[runs["additive_linear"]]["status"] = "failed"
    with pytest.raises(ValueError, match="Unverified"):
        require_perturbation_comparison(
            **check, comparison=comparison, resolve_record=records.get
        )


@pytest.mark.parametrize("operation", ["scrna_mixscape", "scrna_cinema_ot"])
def test_live_pertpy_classification_and_counterfactual(tmp_path, operation):
    make_screen(tmp_path, "clean")
    result = _run_live(tmp_path, operation, {}, "exploratory")
    assert result["e5_promoted"] is False and result["rows"]
    if operation == "scrna_mixscape":
        assert sum(r["count"] for r in result["rows"]) == 1600
        assert {r["classification"] for r in result["rows"]} <= {
            "KO",
            "NP",
            "non-targeting",
        }
    else:
        assert len(result["rows"]) == 48 * 6
        assert all(np.isfinite(r["effect"]) for r in result["rows"])
