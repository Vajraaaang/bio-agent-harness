"""Wave-four trajectory science contracts and mounted solver regression tests."""

import json

import anndata as ad
import numpy as np
import pandas as pd
import pytest

from devbench.mcp.plot_sidecars import verify_plot_sidecar
from rna_kernels.m2_contract import source_digest
from rna_kernels.scrna_trajectories import (
    PARAMETERS,
    _fate_rows,
    _guard,
    _r_inputs,
    run_m2,
    uses_velocity_axis,
)
from tests.test_p3_donor_trajectory import _cohort
from tests.test_tier_a_donor_trajectory import _candidate_evidence, _sources


def test_wave4_spline_matches_legacy_replicated_fit(workspace_tmp_path):
    sources, _ = _sources(workspace_tmp_path / "input", {"intent": "confirmatory"})
    model = json.loads(sources["trajectory_spec"].read_bytes())
    evidence = _candidate_evidence(sources)
    path = workspace_tmp_path / "trajectory_evidence.json"
    path.write_text(evidence.model_dump_json())
    ports = dict(
        expression=sources["trajectory_expression"],
        coordinates=sources["trajectory_coordinates"],
        trajectory_evidence=path,
    )
    params = dict(specification=model)
    PARAMETERS["fit_donor_trajectory"].model_validate(params)
    outputs = workspace_tmp_path / "output"
    outputs.mkdir()
    files = run_m2(
        "fit_donor_trajectory", ports, params, outputs, epistemic_purpose="confirmatory"
    )
    result = json.loads(files["result"].read_text())
    assert result["rows"][0]["q"] < 0.01
    assert result["n_donors"] == 8 and result["sample_count"] == 16
    assert result["claim_tier"] == "L1_execution_verified"
    verify_plot_sidecar(files["plot_sidecar"], "json")
    path.write_text(
        evidence.model_copy(update={"feature_axis_sha256": "b" * 64}).model_dump_json()
    )
    with pytest.raises(ValueError, match="feature_axis_changed"):
        run_m2(
            "fit_donor_trajectory",
            ports,
            params,
            outputs,
            epistemic_purpose="confirmatory",
        )


def test_observed_collection_age_keeps_original_scale(workspace_tmp_path):
    expression, coord, spec, _, _ = _cohort(workspace_tmp_path)
    frame = pd.read_csv(coord).rename(columns={"pseudotime": "collection_age"})
    frame["collection_age"] = 7 + frame["collection_age"] * 10
    frame.to_csv(coord, index=False)
    spec = spec.model_copy(
        update={
            "coordinates_sha256": source_digest(coord),
            "axis_kind": "collection_age",
            "intent": "exploratory",
        }
    )
    ports = dict(expression=expression, coordinates=coord)
    params = dict(
        specification=spec.model_dump(mode="json"),
        axis_source="experimental_time_series",
    )
    outputs = workspace_tmp_path / "results"
    outputs.mkdir()
    files = run_m2(
        "fit_donor_trajectory", ports, params, outputs, epistemic_purpose="exploratory"
    )
    result = json.loads(files["result"].read_bytes())
    assert result["axis_kind"] == "collection_age"
    assert result["support"]["collection_age_range"] == [7.625, 16.375]
    assert 7.625 <= result["support"]["effect_collection_age_bounds"][0] < 16.375
    assert all(row["p"] is None for row in result["rows"])


@pytest.mark.parametrize(
    "source,views,inherited",
    [
        ("inferred_pseudotime", ["pseudotime", "velocity"], False),
        ("velocity", ["pseudotime"], False),
        ("inferred_pseudotime", ["pseudotime"], True),
    ],
)
def test_velocity_lock_includes_descendants_and_mixed_views(
    workspace_tmp_path, source, views, inherited
):
    p = PARAMETERS["scrna_cellrank2"](
        terminal_cells={"a": "c1", "b": "c2"}, kernels=views, axis_source=source
    )
    data = workspace_tmp_path / "expression.h5ad"
    data.write_bytes(b"expression")
    ports = {"expression": data}
    assert (
        _guard("scrna_cellrank2", ports, p, "exploratory", inherited)[
            "evidence_ceiling"
        ]
        == "E2"
    )
    with pytest.raises(ValueError, match="uncorroborated_velocity"):
        _guard("scrna_cellrank2", ports, p, "method_benchmark", inherited)
    receipt = workspace_tmp_path / "corroboration.json"
    fields = dict(
        format="devbench.trajectory-corroboration/1",
        kind="lineage_tracing",
        expression_sha256=source_digest(data),
        coordinates_sha256=None,
        evidence_receipt_sha256="e" * 64,
    )
    receipt.write_text(json.dumps(fields))
    ports["orthogonal_corroboration"] = receipt
    bound = _guard("scrna_cellrank2", ports, p, "method_benchmark", inherited)
    assert bound["velocity_corroboration_status"] == "orthogonally_corroborated"
    receipt.write_text(json.dumps(dict(fields, expression_sha256="f" * 64)))
    with pytest.raises(ValueError, match="subject_mismatch"):
        _guard("scrna_cellrank2", ports, p, "method_benchmark", inherited)


def test_tradeseq_cell_level_cannot_issue_confirmatory_statistics(workspace_tmp_path):
    with pytest.raises(ValueError, match="confirmatory_donor_test"):
        run_m2(
            "scrna_tradeseq",
            {},
            {"numerator": "treated", "denominator": "control"},
            workspace_tmp_path,
            epistemic_purpose="confirmatory",
        )


def test_lamian_rejects_repeated_donor_as_independent_sample(workspace_tmp_path):
    obs = pd.DataFrame(
        {
            "donor_id": ["1", "2", "3"] * 2,
            "condition": ["a"] * 3 + ["b"] * 3,
            "lineage": ["L", "R"] * 3,
        },
        index=list("123456"),
    )
    data = ad.AnnData(np.ones((6, 3)), obs=obs)
    p = PARAMETERS["scrna_lamian"](test="topology", numerator="a", denominator="b")
    with pytest.raises(ValueError, match="independent_replicated_donors"):
        _r_inputs("scrna_lamian", data, p, workspace_tmp_path)


def test_palantir_retains_thresholded_probability_mass():
    data = ad.AnnData(np.eye(3))
    probs = np.array([[0.996, 0], [1, 0], [0.1, 0.9]])
    rows = _fate_rows(data, probs, ["L", "R"], np.arange(3) / 2)
    assert rows[0]["probability"] == 0.996
    assert rows[0]["thresholded_probability_mass"] == pytest.approx(0.004)
    with pytest.raises(ValueError, match="invalid_fate_probabilities"):
        _fate_rows(data, probs, ["L", "R"])
    probs[0] = [0.97, 0]
    with pytest.raises(ValueError, match="invalid_fate_probabilities"):
        _fate_rows(data, probs, ["L", "R"], np.arange(3) / 2)


def b6_scientific_fixture(root, operation, *, test=None):
    """Return public synthetic mounted ports and parameters for a B6 operation."""
    from scipy.sparse import csr_matrix

    root = root.resolve()
    root.mkdir(exist_ok=True, parents=True)
    if operation == "fit_donor_trajectory" and test == "tradeSeq":
        expression, coordinates, spec = _core_count_fixture(root, with_lineage=True)
        return {"expression": expression, "coordinates": coordinates}, {
            "specification": spec.model_dump(mode="json")
        }
    if operation == "fit_donor_trajectory":
        expression, coordinates, spec, _, _ = _cohort(root / "spline")
        params = {
            "specification": spec.model_copy(
                update={"intent": "exploratory"}
            ).model_dump(mode="json")
        }
        return {"expression": expression, "coordinates": coordinates}, params
    rng = np.random.default_rng(42)
    if operation == "scrna_lamian":
        # Distinct branch proportions within each group and smooth donor curves.
        donors = np.repeat(np.arange(6), 100)
        time = np.tile((np.arange(100) + 0.5) / 100, 6)
        mu = np.exp(
            2
            + np.outer(time, [0.8, -1.1, 0.6, 0.5])
            + np.outer(time * (donors > 2), [0.5, -0.7, 0.4, -0.3])
        )
        mu *= np.exp(rng.normal(0, 0.1, (6, 4)))[donors]
        branches = rng.random(len(donors)) + 0.06 * donors > 0.6
    else:
        donors = np.repeat(np.arange(6), 40)
        time = np.tile(np.repeat(np.linspace(0, 1, 20), 2), 6)
        branches = np.tile([0, 1], 120)
        mu = np.exp(
            0.4
            + time[:, None] * rng.normal(0.3, 0.6, (1, 96))
            + (time * branches)[:, None] * rng.normal(0.2, 1.1, (1, 96))
        )
    obs = pd.DataFrame(
        {
            "donor_id": donors.astype(str),
            "condition": np.where(donors < 3, "A", "B"),
            "pseudotime": time,
            "collection_age": np.round(time * 3),
            "lineage": np.where(branches, "right", "left"),
        },
        index=[f"c{i}" for i in range(len(donors))],
    )
    data = ad.AnnData(
        csr_matrix(rng.poisson(mu)),
        obs=obs,
        var=pd.DataFrame(index=[f"g{i}" for i in range(mu.shape[1])]),
    )
    data.layers["spliced"] = data.X.copy()
    data.layers["unspliced"] = csr_matrix(rng.poisson(mu * 0.8))
    path = root / "expression.h5ad"
    data.write_h5ad(path)
    if operation in {"scrna_cellrank2", "scrna_palantir"}:
        params = dict(
            terminal_cells={"left": "c38", "right": "c39"},
            n_components=8,
            n_neighbors=15,
        )
        if operation == "scrna_cellrank2":
            params["kernels"] = (
                ["real_time", "pseudotime", "cytotrace", "velocity"]
                if test == "all"
                else [test or "pseudotime"]
            )
        else:
            params.update(root_cell="c0", num_waypoints=80)
    else:
        params = {"numerator": "B", "denominator": "A"}
        if test is not None:
            params["test"] = test
    return {"expression": path}, params


def _core_count_fixture(root, *, with_lineage):
    from devbench.core.scrna_donor_trajectory import DonorTrajectorySpec

    ports, _ = b6_scientific_fixture(root, "scrna_tradeseq")
    expression = ports["expression"]
    data = ad.read_h5ad(expression)
    columns = ["donor_id", "condition", "pseudotime"]
    if with_lineage:
        columns.append("lineage")
    coords = root / "coordinates.csv"
    data.obs[columns].to_csv(coords, index_label="cell_id")
    spec = DonorTrajectorySpec(
        expression_sha256=source_digest(expression),
        coordinates_sha256=source_digest(coords),
        original_counts_sha256=source_digest(expression),
        normalization_receipt_sha256="d" * 64,
        axis_receipt_sha256="c" * 64,
        measurement="raw_counts",
        method="tradeSeq",
        intent="exploratory",
        axis_kind="inferred_pseudotime",
        axis_selection="same_expression",
        design="independent",
        knot_count=4,
        bin_count=8,
        min_cells_per_bin=1,
        numerator="B",
        denominator="A",
    )
    return expression, coords, spec


@pytest.mark.parametrize("with_lineage", [False, True])
def test_core_routes_tradeseq_and_adjusts_each_frozen_family(
    workspace_tmp_path, monkeypatch, with_lineage
):
    from pathlib import Path
    from subprocess import CompletedProcess

    from devbench.core.scrna_donor_trajectory import fit_donor_trajectory

    path, coords, spec = _core_count_fixture(
        workspace_tmp_path, with_lineage=with_lineage
    )

    def frozen_r_result(command, **kwargs):
        root = Path(command[-1])
        cfg = json.loads((root / "config.json").read_text())
        assert cfg["operation"] == "scrna_tradeseq" and cfg["knots"] == 4
        samples = pd.read_csv(root / "metadata.csv")
        assert len(samples) == 240 and samples.lineage.nunique() == (
            2 if with_lineage else 1
        )
        assert (root / "counts.mtx").is_file()
        rows = [
            {"index": i, "test": test, "p_value": prob if i == 1 else None}
            for test, prob in (("association", 0.001), ("condition", 0.005))
            for i in range(1, 97)
        ]
        (root / "fit.json").write_text(
            json.dumps(dict(rows=rows, package_versions={}, transformations=[]))
        )
        return CompletedProcess(command, 0)

    monkeypatch.setattr(
        "rna_kernels.scrna_trajectories.subprocess.run", frozen_r_result
    )
    result = fit_donor_trajectory(
        path, coords, spec, verify_counts=lambda frozen: frozen == spec
    )
    assert result["format"] == "devbench.tradeseq-trajectory-result/1"
    assert result["claim_scope"] == "exploratory_only" and result["test_unit"] == "cell"
    assert result["lineages"] == (
        ["left", "right"] if with_lineage else ["shared_lineage"]
    )
    assert result["bh_families"] == {"association": 96, "condition": 96}
    assert [
        r["q_value"] for r in result["rows"] if r["estimate_status"] == "estimated"
    ] == pytest.approx([0.096, 0.48])


def test_core_count_route_enforces_admission_and_custody(workspace_tmp_path):
    from devbench.core.scrna_donor_trajectory import fit_donor_trajectory

    path, coords, spec = _core_count_fixture(workspace_tmp_path, with_lineage=False)
    with pytest.raises(ValueError, match="verified_count_ancestry"):
        fit_donor_trajectory(path, coords, spec)
    with pytest.raises(ValueError, match="cell_level_tradeSeq_refused"):
        fit_donor_trajectory(
            path,
            coords,
            spec.model_copy(update={"intent": "confirmatory"}),
            verify_counts=lambda _: True,
            verify_inference=lambda _: True,
        )
    with pytest.raises(ValueError, match="coordinates_digest_mismatch"):
        fit_donor_trajectory(
            path,
            coords,
            spec.model_copy(update={"coordinates_sha256": "c" * 64}),
            verify_counts=lambda _: True,
        )


@pytest.mark.parametrize(
    "op, params",
    [
        ("scrna_cellrank2", {"pseudotime_key": "velocity_pseudotime"}),
        (
            "scrna_cellrank2",
            {"kernels": ["real_time"], "time_key": "scVelo.Latent-Time"},
        ),
        ("scrna_tradeseq", {"pseudotime_key": "latent_time"}),
        ("scrna_tradeseq", {"lineage_key": "velocity_fate"}),
        ("scrna_lamian", {"test": "topology", "branch_key": "velocity_branch"}),
        ("scrna_condiments", {"pseudotime_key": "replicate_velocity_pseudotime"}),
        (
            "fit_donor_trajectory",
            {"specification": {"technical_factors": ["latent_time_bin"]}},
        ),
    ],
)
def test_named_velocity_axes_cannot_be_redeclared_independent(op, params):
    assert uses_velocity_axis(op, {**params, "axis_source": "inferred_pseudotime"})


def test_implicit_velocity_gate_blocks_before_fitting_and_preserves_ancestry():
    params = {
        "numerator": "B",
        "denominator": "A",
        "pseudotime_key": "velocity_pseudotime",
    }
    with pytest.raises(ValueError, match="uncorroborated_velocity"):
        run_m2("scrna_tradeseq", {}, params, None, epistemic_purpose="method_benchmark")
    p = PARAMETERS["scrna_tradeseq"].model_validate(params)
    result = _guard("scrna_tradeseq", {}, p, "exploratory")
    assert result["velocity_derived"] is True and result["evidence_ceiling"] == "E2"
    assert not uses_velocity_axis(
        "scrna_cellrank2",
        {
            "kernels": ["cytotrace"],
            "pseudotime_key": "latent_time",
            "terminal_cells": {"velocity_branch": "velocity_pseudotime"},
        },
    )
    assert not uses_velocity_axis(
        "scrna_palantir", {"root_cell": "velocity_pseudotime"}
    )
    assert not uses_velocity_axis(
        "scrna_tradeseq", {"pseudotime_key": "diffusion_pseudotime"}
    )


@pytest.fixture
def trajectory_review(workspace_tmp_path):
    from functools import partial
    from types import SimpleNamespace

    from devbench.core.rna_answerability import (
        AnswerabilityRequest,
        AttestedMeasurement,
        DesignEvidence,
        RuntimeEvidence,
    )
    from devbench.mcp.registry_m2_wave4 import verify_trajectory_evidence
    from devbench.platform.thesis_aims import ThesisAimLifecycle
    from devbench.platform.thesis_workflow import ThesisWorkflow
    from devharness_controlled.native_contracts import TRAJECTORY_KERNEL_IMAGES
    from tests.test_thesis_aims import _aim, _approve
    from tests.test_tier_a_donor_trajectory import _trajectory_step

    sources, _ = _sources(workspace_tmp_path / "dataset", {"intent": "confirmatory"})
    flow, executor, step, pins = _trajectory_step(
        workspace_tmp_path, TRAJECTORY_KERNEL_IMAGES["linux/arm64"], sources
    )
    evidence = _candidate_evidence(sources)
    orthogonal = workspace_tmp_path / "corroboration.json"
    orthogonal.write_text(
        json.dumps(
            {
                "format": "devbench.trajectory-corroboration/1",
                "kind": "lineage_tracing",
                "expression_sha256": evidence.normalized_expression_sha256,
                "coordinates_sha256": evidence.coordinates_sha256,
                "evidence_receipt_sha256": evidence.independence_receipt_sha256,
            }
        )
    )
    evidence = evidence.model_copy(
        update={"independence_receipt_sha256": source_digest(orthogonal)}
    )
    review = workspace_tmp_path / "trajectory-evidence.json"
    review.write_text(evidence.model_dump_json())
    paths = {
        "expression": sources["trajectory_expression"],
        "coordinates": sources["trajectory_coordinates"],
        "trajectory_evidence": review,
        "orthogonal_corroboration": orthogonal,
    }
    measurements = (
        AttestedMeasurement(
            kind="normalized_expression",
            artifact_sha256=evidence.normalized_expression_sha256,
            receipt_sha256=evidence.normalization_receipt_sha256,
            feature_axis_sha256=evidence.feature_axis_sha256,
            observation_axis_sha256="a" * 64,
        ),
        AttestedMeasurement(
            kind="inferred_pseudotime",
            artifact_sha256=evidence.coordinates_sha256,
            receipt_sha256=evidence.axis_receipt_sha256,
            observation_axis_sha256="a" * 64,
        ),
    )
    design = DesignEvidence(
        biological_unit="donor",
        receipt_sha256=evidence.design_receipt_sha256,
        observation_axis_sha256="a" * 64,
        estimability="estimable",
        independent_units_per_group=(8, 8),
    )
    runtime = RuntimeEvidence(
        question="donor_trajectory",
        tier="tier_a",
        operation_id="fit_donor_trajectory",
        runtime_sha256=executor.environment_sha256,
    )
    lifecycle = ThesisWorkflow(
        flow.ledger,
        flow.lineage_id,
        verify_attestation=lambda db, item: item
        in (*measurements, design, runtime, evidence),
    )
    bind = partial(
        lifecycle.bind_step,
        step,
        aim_id="trajectory",
        request=AnswerabilityRequest(
            family_id=7,
            question="donor_trajectory",
            assay="single_nucleus_rna_seq",
            entry_point="annotated_object",
        ),
        measurements=measurements,
        design=design,
        runtime=runtime,
        trajectory_evidence=evidence,
        backend_id=executor.backend_id,
    )
    definition = _aim(
        "trajectory",
        kind="confirmatory",
        input_sha256s=tuple(pins.values()),
        evaluation_sha256s=[evidence.normalized_expression_sha256],
        multiplicity={
            "family_id": "trajectory-testing",
            "aim_ids": ["trajectory"],
            "hypotheses_sha256": evidence.hypotheses_sha256(),
            "fdr": 0.05,
        },
    )
    aims = ThesisAimLifecycle(
        flow.ledger,
        flow.lineage_id,
        authorize_operator=lambda actor: actor == "researcher",
    )
    aims.propose(definition)
    _approve(aims, "trajectory")
    bind()

    def verify():
        bindings = {
            port: {"path": path, "detail": {}, "ref": {"sha256": source_digest(path)}}
            for port, path in paths.items()
        }
        with flow._read_connection() as db:
            verify_trajectory_evidence(
                SimpleNamespace(authority=flow.authority), db, flow.lineage_id, bindings
            )

    return aims, definition, bind, verify, orthogonal


@pytest.mark.wal
def test_trajectory_review_uses_current_aim_proof(trajectory_review):
    from devbench.engine.workflow_operations import OperationBlocked
    from tests.test_thesis_aims import _approve

    aims, definition, bind, verify, _ = trajectory_review
    verify()
    aims.revise(
        definition.model_copy(update={"question": "Do paired donor curves differ?"}),
        actor="researcher",
        rationale="Clarify the frozen comparison",
    )
    _approve(aims, "trajectory")
    with pytest.raises(OperationBlocked, match="scientific_refusal$"):
        verify()
    bind()
    verify()


@pytest.mark.wal
@pytest.mark.parametrize("document", [[1, 2, 3], None])
def test_trajectory_review_rejects_nonobject_corroboration(trajectory_review, document):
    from devbench.engine.workflow_operations import OperationBlocked

    _, _, _, verify, orthogonal = trajectory_review
    orthogonal.write_text(json.dumps(document))
    with pytest.raises(OperationBlocked, match="scientific_refusal$"):
        verify()
