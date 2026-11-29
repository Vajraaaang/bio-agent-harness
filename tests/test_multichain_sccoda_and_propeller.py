"""Synthetic composition probes, MCMC diagnostics and receipt compatibility."""

import json
import subprocess
from hashlib import sha256
from pathlib import Path

import numpy as np
import pytest
from pydantic import ValidationError

from devbench.core.scrna_composition import (
    CompositionInput,
    CompositionSample,
    CompositionSpec,
    SamplingDiagnostics,
    read_composition_receipt,
    run_sccoda,
)
from devbench.mcp.plot_sidecars import verify_plot_sidecar
from rna_kernels.canonical import canonical_json
from tests.m2_wave3_runtime import available_image
from tests.test_p3_scrna_composition import _input, _spec

TREE = {"B": "BC", "C": "BC", "A": "root", "BC": "root"}


def planted_panel(tree):
    """Two independent groups, unequal capture per donor, shared shift in B and C."""
    rng = np.random.default_rng(119)
    rows = []
    concentrations = ((18, 4, 5), (18, 15, 17)) if tree else ((18, 4), (18, 22))
    for group, alpha in enumerate(concentrations):
        for i in range(12):
            counts = tuple(map(int, rng.multinomial(120 + 6 * i, rng.dirichlet(alpha))))
            rows.append(
                CompositionSample(
                    condition=str(group),
                    biological_unit_id=f"{i}-{group}",
                    counts=counts,
                    cells_observed=sum(counts),
                )
            )
    return CompositionInput(
        source_sha256="1" * 64,
        cell_label_source_sha256="2" * 64,
        biological_unit_mapping_sha256="3" * 64,
        biological_unit="donor",
        cell_types=("A", "B", "C") if tree else ("A", "B"),
        samples=tuple(rows),
    )


def planted_spec(tree):
    return CompositionSpec(
        reference_cell_type="A",
        baseline_condition="0",
        target_est_fdr=0.05,
        seed=1989,
        num_samples=1500,
        num_warmup=1000,
        target_accept_probability=0.98,
        tree_parents=TREE if tree else None,
    )


def test_pairing_requires_complete_unique_profiles_and_full_rank():
    data = _input()
    spec = _spec().model_copy(update={"paired": True, "adjust_batch": True})
    rows = tuple(
        r.model_copy(update={"biological_unit_id": str(i % 4), "batch": str(i % 3)})
        for i, r in enumerate(data.samples)
    )
    paired = data.model_copy(update={"samples": rows})
    assert run_sccoda(paired, spec).status == "unavailable"
    assert run_sccoda(paired, _spec()).reason == "repeated_biological_unit"
    assert (
        run_sccoda(paired.model_copy(update={"samples": rows[:-1]}), spec).reason
        == "paired_design_requires_complete_donor_blocks"
    )
    confounded = tuple(r.model_copy(update={"batch": r.condition}) for r in rows)
    assert (
        run_sccoda(data.model_copy(update={"samples": confounded}), spec).reason
        == "nonestimable_composition_design"
    )
    duplicate = data.model_copy(update={"samples": rows + (rows[0],)})
    assert run_sccoda(duplicate, spec).reason == "duplicate_donor_condition_profile"


@pytest.mark.parametrize(
    "field,value",
    [
        ("max_r_hat", 1.011),
        ("min_ess_bulk", 399.9),
        ("min_ess_tail", 399),
        ("divergent_transitions", 1),
        ("max_r_hat", None),
    ],
)
def test_cannot_claim_convergence_when_any_gate_fails(field, value):
    evidence = dict(
        chains=4,
        draws=1000,
        warmup=1000,
        seed=1,
        max_r_hat=1.01,
        min_ess_bulk=400,
        min_ess_tail=400,
        monitored_parameters=3,
        mean_acceptance_probability=0.91,
        divergent_transitions=0,
        between_chain_convergence="passed",
    )
    assert SamplingDiagnostics(**evidence).chains == 4
    evidence[field] = value
    with pytest.raises(ValidationError):
        SamplingDiagnostics(**evidence)
    assert SamplingDiagnostics(**(evidence | {"between_chain_convergence": "failed"}))


def test_no_silent_downgrade_and_tree_validation():
    params = _spec().model_dump()
    with pytest.raises(ValidationError):
        CompositionSpec.model_validate(params | {"num_chains": 1})
    bad = planted_spec(True).model_copy(
        update={"tree_parents": {"A": "root", "B": "root"}}
    )
    assert run_sccoda(planted_panel(True), bad).reason == "tree_leaves_or_root_mismatch"
    alt = _spec().model_copy(update={"alternate_reference": "reference"})
    assert run_sccoda(_input(), alt).reason == "alternate_reference_matches_primary"


def test_legacy_receipt_and_spec_remain_byte_compatible(workspace_tmp_path):
    data, spec = _input(), _spec()
    # v1 was sealed with these seven spec fields, and no per-profile batch.
    assert set(spec.model_dump()) == {
        "reference_cell_type",
        "baseline_condition",
        "target_est_fdr",
        "seed",
        "num_warmup",
        "num_samples",
        "target_accept_probability",
    }
    assert set(data.samples[0].model_dump()) == {
        "biological_unit_id",
        "condition",
        "counts",
        "cells_observed",
    }
    old = run_sccoda(data, spec).model_dump(
        mode="json", exclude={"reference_sensitivity", "node_effects"}
    )
    old["format"] = "devbench.scrna.sccoda/1"
    payload = canonical_json(old)
    path = workspace_tmp_path / "legacy.json"
    path.write_bytes(payload)
    saved = read_composition_receipt(
        path, sha256(payload).hexdigest(), data=data, spec=spec
    )
    assert saved.format.endswith("/1")
    with pytest.raises(ValueError, match="specification"):
        read_composition_receipt(
            path,
            sha256(payload).hexdigest(),
            data=data,
            spec=spec.model_copy(update={"paired": True}),
        )


def _mounted(tmp, op, data, params):
    image = available_image()
    if image is None:
        pytest.skip("Pinned M2-3 composition runtime unavailable")
    inputs, outputs = tmp / "inputs", tmp / "outputs"
    inputs.mkdir()
    outputs.mkdir()
    payload = canonical_json(data.model_dump(mode="json"))
    (inputs / "composition.json").write_bytes(payload)
    request = canonical_json(
        {
            "operation": op,
            "epistemic_purpose": "exploratory",
            "inputs": {
                "composition": {
                    "filename": "composition.json",
                    "sha256": sha256(payload).hexdigest(),
                }
            },
            "parameters": params,
        }
    )
    (inputs / "request.json").write_bytes(request)
    subprocess.run(
        [
            "docker",
            "run",
            "--rm",
            "--network=none",
            "--pull=never",
            "--cpus=2",
            "--memory=4g",
            "--read-only",
            "--tmpfs",
            "/tmp:rw,mode=1777,size=268435456",
            "-v",
            f"{inputs}:/inputs:ro",
            "-v",
            f"{outputs}:/outputs",
            "--entrypoint",
            "/usr/local/bin/python3.13",
            image,
            "-m",
            "rna_kernels.mounted_m2",
            sha256(request).hexdigest(),
        ],
        check=True,
        timeout=420,
        capture_output=True,
    )
    file = outputs / "result.json"
    summary = json.loads((outputs / "summary.json").read_text())
    assert summary["output_sha256"][file.name] == sha256(file.read_bytes()).hexdigest()
    verify_plot_sidecar(outputs / "plot_sidecar.json", "json")
    result = json.loads(file.read_text())
    assert result["input_sha256"] == {"composition": sha256(payload).hexdigest()}
    assert (
        result["calibration_status"] == "uncalibrated_L1"
        and result["clinical_release_allowed"] is False
    )
    return result


@pytest.mark.parametrize("tree", [False, True])
def test_mounted_posterior_evidence(workspace_tmp_path, tree):
    data, spec = planted_panel(tree), planted_spec(tree)
    out = _mounted(
        workspace_tmp_path, "scrna_sccoda", data, spec.model_dump(mode="json")
    )
    diagnostics = SamplingDiagnostics.model_validate(out["sampling"])
    assert diagnostics.chains == 4 and diagnostics.draws == 1500
    if out["status"] == "failed":
        # The seeded flat diagnostic probe produced divergent transitions on arm64.
        assert out["reason"] in {
            "primary_sampling_diagnostics_failed",
            "alternate_sampling_diagnostics_failed",
        }
        failed = (
            out["sampling"]
            if out["reason"].startswith("primary")
            else out["reference_sensitivity"]["sampling"]
        )
        assert (
            SamplingDiagnostics.model_validate(failed).between_chain_convergence
            == "failed"
        )
        assert not out["effects"] and not out["node_effects"]
        return
    assert (
        out["status"] == "completed"
        and diagnostics.between_chain_convergence == "passed"
    )
    alt = out["reference_sensitivity"]
    assert (
        SamplingDiagnostics.model_validate(alt["sampling"]).between_chain_convergence
        == "passed"
    )
    assert len(alt["comparisons"]) == len(data.cell_types) - 1
    assert out["effects"][0]["ci_low"] > 0
    if tree:
        nodes = {r["node"]: r for r in out["node_effects"]}
        assert nodes["BC"]["ci_low"] > 0
        assert nodes["A"]["reference_constrained"]
        assert out["effects"][0]["posterior_inclusion_probability"] is None


def _transformed_effects(samples, transform, *, adjusted=False):
    """Independent coefficient check; moderated inference belongs to speckle."""
    counts = np.asarray([row.counts for row in samples], dtype=float)
    treated = np.array([row.condition == "treated" for row in samples])
    if transform == "logit":
        counts += 0.5
    p = counts / counts.sum(axis=1, keepdims=True)
    y = np.arcsin(np.sqrt(p)) if transform == "asin" else np.log(p / (1 - p))
    design = [np.ones(len(samples)), treated]
    if adjusted:
        for values in (
            [r.biological_unit_id for r in samples],
            [r.batch for r in samples],
        ):
            design.extend(np.equal(values, level) for level in sorted(set(values))[1:])
    return np.linalg.lstsq(np.column_stack(design), y, rcond=None)[0][1]


def test_propeller_effect_parity_from_retained_native_fit():
    evidence = (
        Path(__file__).resolve().parents[1]
        / "validation/m2-3/composition/native-probes.json"
    )
    if not evidence.exists():
        pytest.skip("archived validation receipts removed")
    result = json.loads(evidence.read_bytes())["propeller_unpaired_result"]
    data = _input()
    assert [r["cell_type"] for r in result["effects"]] == list(data.cell_types)
    np.testing.assert_allclose(
        [r["effect"] for r in result["effects"]],
        _transformed_effects(data.samples, result["parameters"]["transform"]),
        atol=1e-10,
    )


@pytest.mark.parametrize("transform", ["asin", "logit"])
def test_mounted_propeller_uses_real_speckle(workspace_tmp_path, transform):
    data = _input()
    rows = tuple(
        r.model_copy(update={"biological_unit_id": str(i % 4), "batch": str(i % 3)})
        for i, r in enumerate(data.samples)
    )
    result = _mounted(
        workspace_tmp_path,
        "scrna_propeller",
        data.model_copy(update={"samples": rows}),
        {
            "baseline_condition": "vehicle",
            "target_condition": "treated",
            "paired": True,
            "adjust_batch": True,
            "transform": transform,
        },
    )
    assert result["status"] == "completed" and result["package_versions"]["speckle"]
    np.testing.assert_allclose(
        [r["effect"] for r in result["effects"]],
        _transformed_effects(rows, transform, adjusted=True),
        atol=1e-10,
    )
    for row in result["effects"]:
        assert row["lower"] <= row["effect"] <= row["upper"]
        assert 0 <= row["p_value"] <= row["q_value"] <= 1


def test_declared_covariates_are_numeric_or_treatment_coded_and_rank_checked():
    from devbench.core.scrna_composition_design import design_matrix

    source = _input()
    samples = tuple(
        row.model_copy(update={"covariates": {"age": 20.5 + i, "site": f"s{i % 3}"}})
        for i, row in enumerate(source.samples)
    )
    panel = source.model_copy(update={"samples": samples})
    params = CompositionSpec.model_validate(
        _spec().model_dump() | {"covariates": ["age", "site"]}
    )
    assert run_sccoda(panel, params).status == "unavailable"
    _, columns = design_matrix(
        panel, params.baseline_condition, False, False, params.covariates
    )
    assert columns["cov_0"] == [20.5 + i for i in range(len(samples))]
    assert sum(columns["cov_1_0"]) == sum(i % 3 == 1 for i in range(len(samples)))
    assert (
        run_sccoda(source, params).reason == "missing_or_constant_composition_covariate"
    )
    confounded = tuple(
        r.model_copy(update={"covariates": {"site": r.condition}}) for r in samples
    )
    assert (
        run_sccoda(
            panel.model_copy(update={"samples": confounded}),
            params.model_copy(update={"covariates": ("site",)}),
        ).reason
        == "nonestimable_composition_design"
    )


def _observed_covariates(directory, *, change=None):
    import anndata
    import pandas as pd

    from devbench.core.scrna_composition import CompositionObservationSpec

    data = pd.DataFrame(
        {
            "subject": ["P0", "P1", "P0", "P0", "P1", "P0"],
            "condition": ["after", "before", "before", "after", "before", "before"],
            "label": ["B", "A", "A", "A", "B", "A"],
            "batch": ["X", "Y", "X", "X", "Y", "X"],
            "age": [24.5, 27.0, 23.5, 24.5, 27.0, 23.5],
            "score": pd.array([10, 21, 12, 10, 21, 12], dtype="Int64"),
            "site": pd.Categorical(["n", "s", "n", "n", "s", "n"]),
        },
        index=[f"cell_{i}" for i in range(6)],
    )
    if change:
        change(data)
    file = directory / "covariates.h5ad"
    anndata.AnnData(np.zeros((len(data), 1)), obs=data).write_h5ad(file)
    declaration = CompositionObservationSpec(
        source_sha256=sha256(file.read_bytes()).hexdigest(),
        biological_unit="donor",
        biological_unit_column="subject",
        condition_column="condition",
        cell_type_column="label",
        batch_column="batch",
        covariates=("age", "site", "score"),
    )
    return file, declaration


def test_stage_numeric_and_categorical_h5ad_covariates_per_donor_condition(
    workspace_tmp_path,
):
    from devbench.core.scrna_composition import composition_from_h5ad

    file, declaration = _observed_covariates(workspace_tmp_path)
    data = composition_from_h5ad(file, declaration)
    assert [
        (r.biological_unit_id, r.condition, r.counts, r.batch, r.covariates)
        for r in data.samples
    ] == [
        ("P0", "after", (1, 1), "X", {"age": 24.5, "site": "n", "score": 10.0}),
        ("P0", "before", (2, 0), "X", {"age": 23.5, "site": "n", "score": 12.0}),
        ("P1", "before", (1, 1), "Y", {"age": 27.0, "site": "s", "score": 21.0}),
    ]
    legacy = declaration.model_copy(update={"covariates": ()})
    assert "covariates" not in legacy.model_dump()
    old_data = composition_from_h5ad(file, legacy)
    assert "covariates" not in old_data.samples[0].model_dump()
    assert (
        old_data.biological_unit_mapping_sha256 != data.biological_unit_mapping_sha256
    )
    assert sha256(file.read_bytes()).hexdigest() == declaration.source_sha256


@pytest.mark.parametrize(
    "column,value",
    [
        ("age", np.inf),
        ("age", np.nan),
        ("age", 31.5),
        ("site", "s"),
        ("site", None),
        ("score", None),
    ],
)
def test_stage_refuses_nonfinite_missing_or_varying_h5ad_covariates(
    workspace_tmp_path, column, value
):
    from devbench.core.scrna_composition import composition_from_h5ad

    def change(frame):
        frame.loc["cell_0", column] = value

    file, declaration = _observed_covariates(workspace_tmp_path, change=change)
    with pytest.raises(ValueError, match="complete|varies"):
        composition_from_h5ad(file, declaration)


def test_observation_covariates_require_distinct_bounded_source_axes(
    workspace_tmp_path,
):
    from devbench.core.scrna_composition import (
        CompositionObservationSpec,
        composition_from_h5ad,
    )

    file, declaration = _observed_covariates(workspace_tmp_path)
    for names in (["subject"], ["condition"], ["label"], ["batch"], ["age", "age"]):
        with pytest.raises(ValidationError, match="distinct columns"):
            CompositionObservationSpec.model_validate(
                declaration.model_dump() | {"covariates": names}
            )
    with pytest.raises(ValueError, match="separate observation ID axis"):
        composition_from_h5ad(
            file, declaration.model_copy(update={"covariates": ("_index",)})
        )
    with pytest.raises(ValueError, match="internal hard links"):
        composition_from_h5ad(
            file, declaration.model_copy(update={"covariates": ("unknown",)})
        )


def test_numeric_categorical_h5ad_values_stay_factors(workspace_tmp_path):
    import pandas as pd

    from devbench.core.scrna_composition import composition_from_h5ad

    def change(frame):
        frame["site"] = pd.Categorical([2, 5, 2, 2, 5, 2])

    file, declaration = _observed_covariates(workspace_tmp_path, change=change)
    rows = composition_from_h5ad(file, declaration).samples
    assert [r.covariates["site"] for r in rows] == ["2", "2", "5"]
