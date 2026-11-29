"""Research protocol gates and a numerical M4 wave 3 execution."""

import json

import pytest

from devbench.mcp.registry_m4_extensions import NAMES
from devbench.mcp.server import dispatch
from tests.test_m4_soma_and_meta_analysis import studies
from tests.test_mcp_13_tool_control_plane import _ok, control
from tests.test_research_daemon import _admission

__all__ = ["control"]
pytestmark = pytest.mark.wal


def meta_input(path):
    path.write_text(json.dumps({"studies": studies()}))
    body = _admission(path)
    body["representation_class"] = "derived_summary"
    body["input"]["file_kind"] = "metadata"
    return body


def meta_plan(record):
    ref = record["artifact"]
    return {
        "session_id": record["session_id"],
        "branch_id": "primary",
        "plan_kind": "tier1_kernel",
        "epistemic_purpose": "exploratory",
        "objective": "Pool independent synthetic study effects",
        "kernel": {
            "kernel_id": "cohort_meta",
            "version": "1",
            "parameters": {
                "gene_universe": "shared",
                "numerator": "case",
                "denominator": "ctrl",
                "estimator": "REML",
            },
        },
        "input_bindings": {"studies": {k: ref[k] for k in ("artifact_id", "sha256")}},
    }


def test_extensions_discoverable_with_independent_parameters(control):
    rows = _ok(
        control,
        "list_kernels_and_methods",
        {"kernel_ids": sorted(NAMES), "include_parameter_schema": True},
    )["kernels"]
    assert {r["kernel_id"] for r in rows} == NAMES
    assert all(r["parameter_schema"]["additionalProperties"] is False for r in rows)
    assert next(r for r in rows if r["kernel_id"] == "multimodal_integration")[
        "output_representations"
    ] == ["integrated_latent_or_graph", "derived_summary"]


def test_meta_freeze_and_reject_confirmatory(control):
    record = _ok(
        control,
        "register_investigation_input",
        meta_input(control.input_root / "studies.json"),
    )
    plan = meta_plan(record)
    assert (
        _ok(control, "freeze_analysis_plan", plan)["claim_tier_ceiling"]
        == "L1_execution_verified"
    )
    packet = dispatch(
        control, "freeze_analysis_plan", {**plan, "epistemic_purpose": "confirmatory"}
    )
    assert packet.isError


@pytest.mark.parametrize(
    "uri",
    [
        "https://example.invalid/store",
        "s3://example.invalid/experiment",
        "census://human",
    ],
)
def test_remote_soma_preflight(control, uri):
    res = dispatch(
        control,
        "inspect_inputs",
        {
            "inputs": [
                {
                    "path": uri,
                    "file_kind": "expression",
                    "data_classification": "private",
                }
            ]
        },
    )
    assert (
        res.isError and res.structuredContent["reason"] == "soma_remote_egress_blocked"
    )


def test_meta_fit_through_control_plane(control):
    import time

    from devbench.daemon.supervisor import Supervisor

    meta = _ok(control, "list_kernels_and_methods", {"kernel_ids": ["cohort_meta"]})
    if not (meta["kernels"] and meta["kernels"][0]["runtime_ready"]):
        pytest.skip("Pinned M4 extension OCI image unavailable")
    reg = _ok(
        control,
        "register_investigation_input",
        meta_input(control.input_root / "study-effects.json"),
    )
    frozen = _ok(control, "freeze_analysis_plan", meta_plan(reg))
    keys = {k: frozen[k] for k in ("session_id", "plan_id", "plan_sha256")}
    control.jobs.approve(
        *keys.values(), actor_id="operator", surface="cli", auth_method="local_os_user"
    )
    supervisor = Supervisor(control.workspace, offline_only=True)
    supervisor.start()
    control.supervisor = supervisor
    try:
        launch = _ok(control, "submit_reviewed_run", keys)
        key = {"run_id": launch["run_id"], "session_id": reg["session_id"]}
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            state = _ok(control, "get_run_status", key)
            if state["status"] in {"completed", "failed", "cancelled"}:
                break
            time.sleep(0.2)
        receipt = _ok(control, "get_run_receipt", key)
        assert receipt["status"] == "completed", receipt
        assert receipt["clinical_release_allowed"] is False
        _assert_attempt_mismatch_refused(control, key, receipt)
        path = control.artifact(
            key["session_id"], receipt["outputs"]["result"]["artifact_id"]
        )["path"]
        from pathlib import Path

        assert json.loads(Path(path).read_bytes())["rows"][0]["k"] == 3
    finally:
        supervisor.close()


def test_open_route_requires_observed_backsplice_counts(control):
    args = {
        "question_text": "Assess circular RNA usage",
        "question_id": "circular_rna_usage",
        "assay": "open",
        "entry_point": "prior_results",
    }
    absence = _ok(
        control,
        "check_answerability",
        {**args, "required_measurements": ["backsplice_counts"]},
    )
    assert absence["epistemic_state"] == "E_ABSTAIN"
    assert absence["missing_evidence"] == ["backsplice_counts"]
    path = control.input_root / "junctions.tsv"
    path.write_text(
        "chrom\tbacksplice_donor\tbacksplice_acceptor\tbacksplice_count\nchr1\t300\t100\t8\n"
    )
    body = _admission(path)
    body["input"]["file_kind"] = "metadata"
    body["representation_class"] = "derived_summary"
    reg = _ok(control, "register_investigation_input", body)
    answer = _ok(
        control,
        "check_answerability",
        {
            **args,
            "session_id": reg["session_id"],
            "artifact_ids": [reg["artifact"]["artifact_id"]],
        },
    )
    assert (
        answer["status"],
        answer["axis_b_class"],
        answer["route_disposition"],
        answer["claim_tier_ceiling"],
    ) == (
        "tier2_exploratory_only",
        "B_OPEN",
        "tier2_exploratory_route",
        "L1_execution_verified",
    )


def test_b11_discovery_exposes_comparators_at_e4(control):
    rows = _ok(
        control,
        "list_kernels_and_methods",
        {"axis_b_class": "B11", "lane": "tier2_exploratory"},
    )["method_assessments"]
    assert {r["method"] for r in rows} == {"jaxQTL", "SAIGE-QTL"}
    assert all(
        r["tier"] == 2 and r["epistemic_state"] == "E4" and not r["tier1_promoted"]
        for r in rows
    )


def test_soma_snapshot_clones_large_logical_fragments_or_defers(tmp_path):
    from devbench.engine.workflow_operations import OperationBlocked
    from devbench.mcp.soma_snapshot import freeze_local_experiment

    source = tmp_path / "experiment"
    source.mkdir()
    fragment = source / "fragment"
    with fragment.open("wb") as stream:
        stream.write(b"initial")
        stream.truncate(17 << 30)
    target = tmp_path / "projection"
    try:
        freeze_local_experiment(source, target, fragment.stat().st_size)
    except OperationBlocked as error:
        assert error.state == "soma_snapshot_volume_required" and not target.exists()
        return
    fragment.write_bytes(b"replacement")
    assert (target / "fragment").stat().st_size == 17 << 30
    with (target / "fragment").open("rb") as reader:
        assert reader.read(7) == b"initial"


def test_soma_snapshot_rejects_indirect_members(tmp_path):
    from devbench.engine.workflow_operations import OperationBlocked
    from devbench.mcp.soma_snapshot import freeze_local_experiment

    source = tmp_path / "experiment"
    source.mkdir()
    (source / "linked").symlink_to(tmp_path / "absent")
    target = tmp_path / "projection"
    with pytest.raises(OperationBlocked, match="input_scope_violation"):
        freeze_local_experiment(source, target, 0)
    assert not target.exists()


def _assert_attempt_mismatch_refused(control, key, receipt):
    """Replay a changed stage pointer against real, unchanged worker journals."""
    import sqlite3
    from contextlib import closing
    from uuid import uuid4

    from devbench.engine.workflow_operations import OperationBlocked
    from devbench.mcp.receipts import worker_execution_identity

    run = control.jobs.managed_run(key["run_id"])
    stage = json.loads(run["stage_json"])
    assert (
        stage["mounted_container"]["attempt_id"]
        == receipt["worker_execution"]["attempt_id"]
    )
    stage["mounted_container"]["attempt_id"] = uuid4().hex
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute(
            "CREATE TABLE scientific_daemon_runs("
            "session_id TEXT,run_id TEXT,stage_json TEXT)"
        )
        db.execute(
            "INSERT INTO scientific_daemon_runs VALUES(?,?,?)",
            (key["session_id"], key["run_id"], json.dumps(stage)),
        )
        plan = control.jobs.plan(key["session_id"], receipt["plan_id"])
        with pytest.raises(OperationBlocked, match="plan_identity_mismatch"):
            worker_execution_identity(control.workspace, db, key, plan)


def test_multimodal_cpu_deferral_is_visible_on_failed_receipt(control):
    import time

    from devbench.daemon.supervisor import Supervisor
    from tests.test_installed_plugin_m4_extensions_graph import _sources

    meta = _ok(
        control, "list_kernels_and_methods", {"kernel_ids": ["multimodal_integration"]}
    )
    if not (meta["kernels"] and meta["kernels"][0]["runtime_ready"]):
        pytest.skip("Pinned M4 extension OCI image unavailable")
    declarations, _ = _sources(control.input_root, "multimodal_integration")
    sid = None
    bound = {}
    for port, body in declarations.items():
        if sid:
            body["session_id"] = sid
        reg = _ok(control, "register_investigation_input", body)
        sid = reg["session_id"]
        bound[port] = {k: reg["artifact"][k] for k in ("artifact_id", "sha256")}
    plan = _ok(
        control,
        "freeze_analysis_plan",
        {
            "session_id": sid,
            "branch_id": "primary",
            "epistemic_purpose": "exploratory",
            "objective": "Check bounded CPU admission",
            "kernel": {
                "kernel_id": "multimodal_integration",
                "version": "1",
                "parameters": {"model": "totalVI", "allow_cpu": False},
            },
            "resource_override": {"gpu": False},
            "plan_kind": "tier1_kernel",
            "input_bindings": bound,
        },
    )
    keys = {k: plan[k] for k in ("session_id", "plan_id", "plan_sha256")}
    control.jobs.approve(
        *keys.values(), actor_id="operator", surface="cli", auth_method="local_os_user"
    )
    supervisor = Supervisor(control.workspace, offline_only=True)
    supervisor.start()
    control.supervisor = supervisor
    try:
        run = _ok(control, "submit_reviewed_run", keys)
        key = {"run_id": run["run_id"], "session_id": sid}
        until = time.monotonic() + 120
        while time.monotonic() < until and _ok(control, "get_run_status", key)[
            "status"
        ] in {"queued", "running"}:
            time.sleep(0.2)
        receipt = _ok(control, "get_run_receipt", key)
        assert receipt["status"] == "failed" and not receipt["outputs"]
        assert receipt["deferred_reason"] == "cuda_unavailable_cpu_not_enabled"
        assert receipt["clinical_release_allowed"] is False
    finally:
        supervisor.close()


def test_full_kernel_discovery_stays_bounded_and_pages_without_loss(control):
    from devbench.mcp.registry import catalog
    from devbench.mcp.schemas import PAYLOAD_BYTES

    packet = dispatch(control, "list_kernels_and_methods", {})
    assert not packet.isError
    listing = packet.structuredContent
    assert (
        len(packet.model_dump_json(by_alias=True, exclude_none=True).encode())
        <= PAYLOAD_BYTES
    )
    assert {row["kernel_id"] for row in listing["kernels"]} == set(catalog())
    for row in listing["kernels"]:
        profile = row["resource_profile"]
        if "$ref" in profile:
            profile = {**listing["resource_profiles"][profile["$ref"]], **profile}
        assert profile["default_memory_mb"] <= profile["max_memory_mb"]
    args = {"kernel_limit": 3}
    first = _ok(control, "list_kernels_and_methods", args)
    second = _ok(
        control,
        "list_kernels_and_methods",
        {**args, "kernel_offset": first["next_kernel_offset"]},
    )
    assert first["total_kernels"] == second["total_kernels"] == len(catalog())
    assert [r["kernel_id"] for r in first["kernels"] + second["kernels"]] == [
        r["kernel_id"] for r in listing["kernels"][:6]
    ]
