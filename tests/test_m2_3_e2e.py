"""Freeze and run donor-level M2 differential analyses through public MCP tools."""

import json

import numpy as np
import pytest

from devbench.mcp.registry import pins
from devbench.mcp.server import dispatch
from rna_kernels.m2_contract import WAVE3_AXES
from tests.test_m2_1_e2e import _brain, _plan, _result, _run
from tests.test_mcp_13_tool_control_plane import _ok
from tests.test_p3_scrna_composition import _input, _spec
from tests.test_research_daemon import _admission

pytest_plugins = ["tests.test_m2_1_e2e"]
pytestmark = pytest.mark.wal


def _matrix(plane):
    data = _brain()
    # Four independent donors per arm leave three for each deletion fit.
    donor = np.repeat(np.arange(8), len(data) // 8)
    data.obs["donor"] = ["d" + str(i) for i in donor]
    data.obs["condition"] = np.where(donor < 4, "control", "case")
    data.obsm["X_pca"] = np.random.default_rng(61321).normal(size=(len(data), 5))
    path = plane.input_root / "cells.h5ad"
    data.write_h5ad(path)
    return _ok(plane, "register_investigation_input", _admission(path))


def _composition(plane, data=None):
    path = plane.input_root / "composition.json"
    path.write_text((data or _input()).model_dump_json())
    args = _admission(path)
    args["input"]["file_kind"] = "metadata"
    args["representation_class"] = "derived_summary"
    return _ok(plane, "register_investigation_input", args)


def _requested(reg, name, params, port):
    plan = _plan(reg, name, params)
    plan["input_bindings"] = {port: plan["input_bindings"]["expression"]}
    plan["resource_override"] = {"memory_mb": 4096}
    return plan


def test_discovery_and_anti_gaming(plane):
    found = _ok(plane, "list_kernels_and_methods", {"assay": "snrna_seq"})
    rows = {r["kernel_id"]: r for r in found["kernels"]}
    for name, axis in WAVE3_AXES.items():
        assert rows[name]["capability_axes"] == [axis]
        assert rows[name]["supports_plot_sidecar"]
        assert rows[name]["calibration_status"] == "uncalibrated_L1"
    reg = _matrix(plane)
    params = {"reference": "control", "test": "case", "d": 5}
    for method, reason in (
        ("Normal-Wald", "invalid_request"),
        ("pertpy", "scientific_refusal"),
    ):
        packet = dispatch(
            plane,
            "freeze_analysis_plan",
            _requested(reg, "scrna_milo_da", dict(params, method=method), "embedding"),
        )
        assert packet.isError and packet.structuredContent["category"] == reason
    reg = _composition(plane)
    for field in ("chains", "num_chains"):
        params = _spec().model_dump(mode="json") | {field: 1}
        packet = dispatch(
            plane,
            "freeze_analysis_plan",
            _requested(reg, "scrna_sccoda", params, "composition"),
        )
        assert (
            packet.isError and packet.structuredContent["category"] == "invalid_request"
        )
    _ok(
        plane,
        "freeze_analysis_plan",
        _requested(
            reg,
            "scrna_sccoda",
            _spec().model_dump(mode="json") | {"chains": 4},
            "composition",
        ),
    )


@pytest.mark.parametrize(
    "name",
    ["scrna_pseudobulk_dreamlet", "scrna_milo_da", "scrna_sccoda", "scrna_propeller"],
)
def test_wave3_pinned_solver_through_mcp(plane, name):
    runtime = _ok(plane, "inspect_runtime_capabilities", {"include_packages": False})
    if not set(pins.M2_WAVE3_IMAGES.values()).intersection(
        r["image_id"] for r in runtime["available_images"]
    ):
        pytest.skip("Pinned M2-3 worker image unavailable")
    if name in {"scrna_sccoda", "scrna_propeller"}:
        reg, port = _composition(plane), "composition"
        params = (
            _spec().model_dump(mode="json")
            if name == "scrna_sccoda"
            else {
                "baseline_condition": "vehicle",
                "target_condition": "treated",
                "transform": "asin",
            }
        )
    else:
        reg = _matrix(plane)
        if name == "scrna_milo_da":
            port = "embedding"
            params = {"reference": "control", "test": "case", "d": 5, "k": 20}
        else:
            port = "expression"
            params = {"numerator": "case", "denominator": "control"}
    receipt = _run(plane, _requested(reg, name, params, port))
    result = json.loads(_result(plane, reg, receipt).read_bytes())
    side = json.loads(_result(plane, reg, receipt, "plot_sidecar").read_bytes())
    assert result["operation"] == name
    if name == "scrna_sccoda":
        assert result["sampling"]["chains"] >= 4
        if result["status"] == "failed":
            assert result["reason"] in {
                "primary_sampling_diagnostics_failed",
                "alternate_sampling_diagnostics_failed",
            }
            assert not result["effects"] and not result["node_effects"]
        else:
            assert result["status"] == "completed" and result["effects"]
            assert result["sampling"]["max_r_hat"] <= 1.01
    else:
        assert result["status"] == "completed"
    assert result["calibration_status"] == "uncalibrated_L1" and side["rows"]
    if name == "scrna_pseudobulk_dreamlet":
        estimated = [r for r in result["rows"] if r["estimate_status"] == "estimated"]
        assert estimated and result["profile_inventory"]
        assert all(r["ci_low"] <= r["effect"] <= r["ci_high"] for r in estimated)
        assert any(r["lodo_refits"] for r in estimated)
        from copy import deepcopy

        from devbench.engine.workflow_operations import OperationBlocked
        from devbench.mcp.registry_m2_b1 import verify_b1_source, verify_b1_statistics

        tampered = deepcopy(result)
        missing_p = next(
            r for r in tampered["rows"] if r["estimate_status"] == "estimated"
        )
        missing_p.update(p_value=None, q_value=None)
        with pytest.raises(OperationBlocked):
            verify_b1_statistics(tampered, tampered["rows"])
        tampered = deepcopy(result)
        tampered["rows"][0]["lodo_expected"] = 0
        with pytest.raises(OperationBlocked):
            verify_b1_statistics(tampered, tampered["rows"])
        tampered = deepcopy(result)
        failed = tampered["rows"][0]
        failed["estimate_status"] = "failed"
        with pytest.raises(OperationBlocked):
            verify_b1_statistics(tampered, tampered["rows"])
        tampered = deepcopy(result)
        for row in tampered["rows"]:
            if row["estimate_status"] == "estimated":
                row.update(p_value=0.04, q_value=0.04)
        selected = next(
            row for row in tampered["rows"] if row["estimate_status"] == "estimated"
        )
        selected.update(p_value=0.0001, q_value=0.0001)
        with pytest.raises(OperationBlocked):
            verify_b1_statistics(tampered, tampered["rows"])
        tampered = deepcopy(result)
        assert tampered["sensitivity"]
        tampered["sensitivity"] = []
        with pytest.raises(OperationBlocked):
            verify_b1_source(plane.input_root / "cells.h5ad", tampered)
        tampered = deepcopy(result)
        tampered["profile_inventory"][0]["cell_count"] += 1
        with pytest.raises(OperationBlocked):
            verify_b1_source(plane.input_root / "cells.h5ad", tampered)
    elif name == "scrna_milo_da":
        assert result["n_donors"] == 8 and result["n_nhoods"] > 0


def test_tasccoda_tree_effects_through_mcp(plane):
    from tests.m2_wave3_runtime import available_image
    from tests.test_multichain_sccoda_and_propeller import planted_panel, planted_spec

    if not available_image():
        pytest.skip("Pinned M2-3 worker image unavailable")
    reg = _composition(plane, planted_panel(tree=True))
    plan = _requested(
        reg,
        "scrna_sccoda",
        planted_spec(tree=True).model_dump(mode="json"),
        "composition",
    )
    receipt = _run(plane, plan)
    result = json.loads(_result(plane, reg, receipt).read_bytes())
    assert result["method"] == "tascCODA" and result["status"] == "completed"
    assert result["node_effects"] and result["reference_sensitivity"]["comparisons"]
    for diagnostics in (
        result["sampling"],
        result["reference_sensitivity"]["sampling"],
    ):
        assert diagnostics["chains"] >= 4 and diagnostics["divergent_transitions"] == 0
        assert diagnostics["max_r_hat"] <= 1.01
        assert min(diagnostics["min_ess_bulk"], diagnostics["min_ess_tail"]) >= 400


def test_completed_sccoda_requires_passing_primary_diagnostics(tmp_path):
    from devbench.core._hashing import canonical_sha256
    from devbench.engine.workflow_operations import OperationBlocked
    from devbench.mcp.registry_m2_wave3 import verify_wave3

    spec = _spec()
    params = spec.model_dump(mode="json")
    sha = "a" * 64
    request = {"parameters": params, "inputs": {"composition": {"sha256": sha}}}
    sidecar = tmp_path / "plot_sidecar.json"
    sidecar.write_text(
        json.dumps(
            dict(
                axis_labels={"x": "Condition", "y": "Donors"},
                transformations=[],
                sample_count=4,
                donor_count=4,
                columns=["condition", "count"],
                rows=[["vehicle", 4]],
            )
        )
    )
    files = {"plot_sidecar": {"path": sidecar}, "result": {}}
    result = dict(
        operation="scrna_sccoda",
        status="failed",
        reason="primary_sampling_diagnostics_failed",
        calibration_status="uncalibrated_L1",
        clinical_release_allowed=False,
        input_sha256={"composition": sha},
        spec_sha256=canonical_sha256(params),
        method="scCODA",
        sampling=dict(
            chains=spec.num_chains,
            warmup=spec.num_warmup,
            draws=spec.num_samples,
            seed=spec.seed,
            divergent_transitions=1,
            mean_acceptance_probability=0.9,
            max_r_hat=1.02,
            min_ess_bulk=300,
            min_ess_tail=300,
            monitored_parameters=2,
            between_chain_convergence="failed",
        ),
        effects=[],
    )
    verify_wave3("scrna_sccoda", result, request, files)
    result.update(status="completed", effects=[{"cell_type": "state A"}])
    for reason in ("primary_sampling_diagnostics_failed", None):
        with pytest.raises(OperationBlocked) as blocked:
            verify_wave3("scrna_sccoda", dict(result, reason=reason), request, files)
        assert blocked.value.state == "scientific_refusal"
