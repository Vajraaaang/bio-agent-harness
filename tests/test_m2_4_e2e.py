"""Exercise each wave-four method through the public MCP and immutable OCI adapters."""

import json

import pytest

from devbench.mcp.registry import pins
from devbench.mcp.registry_m2_wave4 import ports
from devbench.mcp.server import dispatch
from rna_kernels.m2_contract import WAVE4_AXES
from tests.test_m2_1_e2e import _plan, _result, _run
from tests.test_mcp_13_tool_control_plane import _ok
from tests.test_research_daemon import _admission

pytest_plugins = ["tests.test_m2_1_e2e"]
pytestmark = pytest.mark.wal


def register_port(plane, path, representation, sid=None):
    args = _admission(path)
    args["representation_class"] = representation
    if representation in {"reference_only", "metadata_only", "derived_summary"}:
        args["input"]["file_kind"] = (
            "reference" if representation == "reference_only" else "metadata"
        )
    if representation == "size_factor_normalized":
        args["provenance_declaration"]["count_provenance"] = (
            "normalized continuous measurement"
        )
    if sid:
        args["session_id"] = sid
    return _ok(plane, "register_investigation_input", args)


def binding(ref):
    return {k: ref[k] for k in ("artifact_id", "sha256")}


def wave4_plan(plane, name, paths, params):
    reg = None
    inputs = {}
    for port, (rep, _) in ports(name).items():
        rec = register_port(plane, paths[port], rep, reg["session_id"] if reg else None)
        reg = reg or rec
        inputs[port] = binding(rec["artifact"])
    plan = _plan(reg, name, params)
    plan.update(
        input_bindings=inputs,
        epistemic_purpose="exploratory",
        resource_override={"memory_mb": 4096},
    )
    return reg, plan


def fixture(root, name):
    from tests.test_pathways_decoupler_ccc_liana import (
        cellular_fixture,
        multinichenet_fixture,
        scenic_fixture,
    )
    from tests.test_perturbation_sceptre_ntc import make_screen
    from tests.test_trajectories_and_velocity_gate import b6_scientific_fixture

    if WAVE4_AXES[name] == "B6":
        return b6_scientific_fixture(
            root, name, test="all" if name == "scrna_cellrank2" else None
        )
    if name == "rna_scenic_plus":
        return scenic_fixture(root)
    if name == "scrna_ccc_liana":
        return cellular_fixture(root), {"permutations": 10}
    if name == "scrna_multinichenet":
        return multinichenet_fixture(root)
    make_screen(root, "clean")
    params = (
        {"moi": "low", "categorical_covariates": ["batch"]}
        if name == "scrna_sceptre"
        else {}
    )
    return {
        "expression": root / "expression.h5ad",
        "guides": root / "guides.json",
    }, params


def run_if_pinned(plane, reg, plan):
    name = plan["kernel"]["kernel_id"]
    installed = _ok(plane, "list_kernels_and_methods", {})
    if not next(r for r in installed["kernels"] if r["kernel_id"] == name)[
        "runtime_ready"
    ]:
        _ok(plane, "freeze_analysis_plan", plan)
        pytest.skip(f"{name} plan frozen; verified OCI image unavailable")
    receipt = _run(plane, plan)
    assert set(receipt["outputs"]) == {"plot_sidecar", "result", "figure", "render_report"}
    side = json.loads(_result(plane, reg, receipt, "plot_sidecar").read_bytes())
    result = json.loads(_result(plane, reg, receipt).read_bytes())
    assert side["rows"] and result["clinical_release_allowed"] is False
    if name == "scrna_cellrank2":
        for ref in receipt["outputs"].values():
            detail = plane.artifact(
                reg["session_id"], ref["artifact_id"], ref["sha256"]
            )["detail"]
            assert detail["exploratory_only"] and detail["velocity_derived"]
        directory = plane.workspace / "runs" / receipt["run_id"] / "control-plane"
        assert json.loads((directory / "manifest.json").read_bytes())[
            "exploratory_only"
        ]
        from copy import deepcopy

        from devbench.engine.workflow_operations import OperationBlocked
        from devbench.mcp.registry_m2_wave4 import verify_wave4

        req = {
            "inputs": {
                port: {"sha256": sha} for port, sha in result["input_sha256"].items()
            },
            "parameters": plan["kernel"]["parameters"],
            "epistemic_purpose": plan["epistemic_purpose"],
        }
        mock_sidecar = plane.input_root / "altered-sidecar.json"
        files = {"result": {}, "plot_sidecar": {"path": mock_sidecar}}
        for patch in (
            {"columns": ["mean"], "rows": [[r["mean"]] for r in result["rows"]]},
            {"sample_count": 9999},
            {"axis_labels": {"x": "Time in days", "y": "Count"}},
            {"transformations": ["Unverified transformation"]},
        ):
            mock_sidecar.write_text(json.dumps(side | patch))
            with pytest.raises(OperationBlocked):
                verify_wave4(name, result, req, files)
        mock_sidecar.write_text(json.dumps(side))
        promoted = deepcopy(result)
        promoted["evidence_ceiling"] = "E5"
        with pytest.raises(OperationBlocked):
            verify_wave4(name, promoted, req, files)
        followup = dict(
            plan,
            kernel={"kernel_id": "matrix_audit", "version": "1", "parameters": {}},
            input_bindings={"expression": binding(receipt["outputs"]["result"])},
            epistemic_purpose="method_benchmark",
        )
        packet = dispatch(plane, "freeze_analysis_plan", followup)
        assert (
            packet.isError
            and packet.structuredContent["category"] == "scientific_refusal"
        )
    return result


@pytest.mark.parametrize("name", sorted(set(WAVE4_AXES) - {"rna_decoupler_consensus"}))
def test_wave4_solver_through_mcp(plane, name):
    paths, params = fixture(plane.input_root, name)
    reg, plan = wave4_plan(plane, name, paths, params)
    if name == "scrna_cellrank2":
        rejected = dispatch(
            plane, "freeze_analysis_plan", dict(plan, epistemic_purpose="confirmatory")
        )
        assert (
            rejected.isError
            and rejected.structuredContent["category"] == "scientific_refusal"
        )
    result = run_if_pinned(plane, reg, plan)
    assert result["operation"] == name
    if name == "scrna_cellrank2":
        assert (
            result["velocity_corroboration_status"] == "uncorroborated_exploratory_only"
        )
        assert result["epistemic_purpose"] == "exploratory"
    if name == "scrna_sceptre":
        assert result["ntc_calibration_status"] == "calibrated"
        assert result["ntc_rejections"] == sum(
            r["p_value"] <= 0.05 for r in result["rows"] if r["role"] == "ntc"
        )


def test_decoupler_requires_upstream_de(plane):
    from tests.test_pathways_decoupler_ccc_liana import inputs

    paths = inputs(plane.input_root)
    reg, plan = wave4_plan(plane, "rna_decoupler_consensus", paths, {})
    rejected = dispatch(plane, "freeze_analysis_plan", plan)
    assert (
        rejected.isError
        and rejected.structuredContent["category"] == "input_scope_violation"
    )


def test_de_receipt_to_decoupler_and_network_ora(plane):
    from tests.test_mcp_kernel_registry import _inputs

    bindings, params = _inputs(plane.input_root)
    table = register_port(
        plane, bindings["expression"]["path"], "size_factor_normalized"
    )
    sid = table["session_id"]
    meta = register_port(plane, bindings["metadata"]["path"], "metadata_only", sid)
    de = _plan(
        table,
        "bulk_continuous_contrast",
        {
            **{
                k: v
                for k, v in params.items()
                if k
                in {
                    "numerator",
                    "denominator",
                    "condition_column",
                    "biological_unit_column",
                }
            },
            "biological_unit": "donor",
        },
    )
    de["input_bindings"]["metadata"] = binding(meta["artifact"])
    capabilities = _ok(
        plane, "inspect_runtime_capabilities", {"include_packages": False}
    )
    if not set(pins.routed_de_kernel_images()) & {
        r["image_id"] for r in capabilities["available_images"]
    }:
        pytest.skip("Pinned upstream DE image unavailable")
    receipt = _run(plane, de)
    stats = binding(receipt["outputs"]["statistics"])
    root = plane.input_root
    reference = root / "network.json"
    reference.write_text(
        json.dumps(
            {
                "species": "human",
                "version": "fixture",
                "edges": [
                    {"source": source, "target": f"g{i}", "weight": 1 if i % 3 else -1}
                    for source, start in (("A", 0), ("B", 9), ("C", 16))
                    for i in range(start, start + 12)
                ],
            }
        )
    )
    ref = register_port(plane, reference, "reference_only", sid)
    analysis = _plan(table, "rna_decoupler_consensus", {"min_targets": 3})
    analysis["epistemic_purpose"] = "exploratory"
    analysis["input_bindings"] = {
        "statistics": stats,
        "reference": binding(ref["artifact"]),
    }
    result = run_if_pinned(plane, table, analysis)
    assert result["rows"] and "tested_universe" in result["input_sha256"]

    edges = root / "regulons.tsv"
    edges.write_text("tf\ttarget\n" + "".join(f"signal\tg{i}\n" for i in range(10)))
    ref = register_port(plane, edges, "reference_only", sid)
    ora = _plan(
        table,
        "network_regulon_enrichment",
        {"tested_step_id": receipt["run_id"], "foreground_q_max": 0.05},
    )
    ora["input_bindings"] = {"statistics": stats, "reference": binding(ref["artifact"])}
    verified = run_if_pinned(plane, table, ora)
    assert verified["method"] == "ora" and verified["tested_gene_count"] == 36


def test_core_tradeseq_dispatch_through_mcp(plane):
    from tests.test_trajectories_and_velocity_gate import b6_scientific_fixture

    name = "fit_donor_trajectory"
    paths, params = b6_scientific_fixture(plane.input_root, name, test="tradeSeq")
    reg = register_port(plane, paths["expression"], "count_1_raw_counts")
    coord = register_port(
        plane, paths["coordinates"], "metadata_only", reg["session_id"]
    )
    plan = _plan(reg, name, params)
    plan["input_bindings"]["coordinates"] = binding(coord["artifact"])
    plan["epistemic_purpose"] = "exploratory"
    result = run_if_pinned(plane, reg, plan)
    assert result["format"] == "devbench.tradeseq-trajectory-result/1"
    assert len({row["test"] for row in result["rows"]}) == 2


def test_velocity_cannot_promote_using_self_declared_corroboration(plane):
    from rna_kernels.m2_contract import source_digest
    from tests.test_trajectories_and_velocity_gate import b6_scientific_fixture

    name = "scrna_cellrank2"
    paths, params = b6_scientific_fixture(plane.input_root, name, test="velocity")
    reg, plan = wave4_plan(plane, name, paths, params)
    path = plane.input_root / "self-declared.json"
    path.write_text(
        json.dumps(
            {
                "format": "devbench.trajectory-corroboration/1",
                "kind": "lineage_tracing",
                "expression_sha256": source_digest(paths["expression"]),
                "coordinates_sha256": None,
                "evidence_receipt_sha256": "1" * 64,
            }
        )
    )
    rec = register_port(plane, path, "derived_summary", reg["session_id"])
    plan["input_bindings"]["orthogonal_corroboration"] = binding(rec["artifact"])
    # Exercise attestation checking even below E5. A hash of an uploaded
    # claim alone cannot pass the evidence check.
    plan["epistemic_purpose"] = "method_benchmark"
    rejected = dispatch(plane, "freeze_analysis_plan", plan)
    assert (
        rejected.isError
        and rejected.structuredContent["category"] == "scientific_refusal"
    )


def test_failed_ntcs_retain_e2_after_reviewed_confirmatory_run(plane):
    import time

    from devbench.mcp import approval
    from devbench.platform.plugin_jobs import digest
    from tests.test_perturbation_sceptre_ntc import make_screen

    make_screen(plane.input_root, "inflated")
    paths = {
        p: plane.input_root / f
        for p, f in (("expression", "expression.h5ad"), ("guides", "guides.json"))
    }
    reg, plan = wave4_plan(plane, "scrna_sceptre", paths, {"moi": "low"})
    plan["epistemic_purpose"] = "confirmatory"
    frozen = _ok(plane, "freeze_analysis_plan", plan)
    ident = {k: frozen[k] for k in ("session_id", "plan_id", "plan_sha256")}
    sid = ident["session_id"]
    assert plane.jobs.approve(
        *ident.values(),
        actor_id="operator",
        surface="cli",
        auth_method="local_os_user",
        rationale="Review synthetic calibration",
    )
    approval.record_gate1(
        plane.jobs,
        ident,
        reviewer="independent-reviewer",
        subject_sha256=digest(
            approval.gate1_subject(plane.jobs.plan(sid, ident["plan_id"]))
        ),
        status="passed",
        rationale="Review frozen synthetic null screen",
        offline=True,
    )
    if not next(
        r
        for r in _ok(
            plane, "list_kernels_and_methods", {"kernel_ids": ["scrna_sceptre"]}
        )["kernels"]
    )["runtime_ready"]:
        pytest.skip("Pinned wave-four SCEPTRE image unavailable")
    run = _ok(plane, "submit_reviewed_run", ident)
    key = {"session_id": sid, "run_id": run["run_id"]}
    until = time.monotonic() + 240
    while _ok(plane, "get_run_status", key)["status"] in {"queued", "running"}:
        assert time.monotonic() < until
        time.sleep(0.2)
    receipt = _ok(plane, "get_run_receipt", key)
    out = _result(plane, reg, receipt)
    assert (
        json.loads(out.read_bytes())["ntc_calibration_status"]
        == "miscalibrated_inflated"
    )
    ref = receipt["outputs"]["result"]
    detail = plane.artifact(sid, ref["artifact_id"], ref["sha256"])["detail"]
    assert detail["exploratory_only"] and detail["failed_ntc_calibration"]
    assert plane.session(sid)["epistemic_state"] == "E2"
