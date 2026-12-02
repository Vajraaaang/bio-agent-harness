"""Tests for container failure diagnostics and input-aware resource sizing."""

from __future__ import annotations

import io
import json
import re
import subprocess
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from devbench.daemon.supervisor import Supervisor
from devbench.engine import mounted_kernel_oci as oci
from devbench.engine.exploratory_images import EXPLORATORY_IMAGE_ID
from devbench.engine.workflow_operations import OperationBlocked
from devbench.mcp import (
    approval_preflight,
    execution,
    receipts,
    registry_execution,
    schemas,
    server,
)
from devbench.mcp.context import ControlPlane
from devbench.mcp.failure_diagnostics import (
    BoundedStreamCapture,
    classify_container_failure,
    make_diagnostics,
    sanitize_text,
)
from devbench.mcp.resource_sizing import (
    resolve_plan_memory_mb,
    worker_memory_ceiling_mb,
)
from devbench.platform.control_plane_studio import control_plane_adaptive_view
from devbench.platform.plugin_jobs import JobStore, canonical
from devbench.platform.plugin_mcp_ui import card_html
from devharness_controlled.native_runtime import NativeRuntimeError


def _new_control(tmp_path: Path) -> tuple[ControlPlane, Path, Path]:
    workspace = (tmp_path / "ws").resolve()
    inputs = (tmp_path / "inputs").resolve()
    workspace.mkdir(mode=0o700, parents=True)
    inputs.mkdir(mode=0o700, parents=True)
    jobs = JobStore(workspace)
    ctx = ControlPlane(
        SimpleNamespace(jobs=jobs, input_root=inputs),
        config={"offline_only": True, "allow_external_input_files": True},
    )
    return ctx, workspace, inputs


def _admit_public_csv(ctx: ControlPlane, inputs: Path, name: str = "data.csv") -> dict:
    path = inputs / name
    path.write_text("gene,s1,s2\nG1,10,20\nG2,5,15\n", encoding="utf-8")
    reply = server.dispatch(
        ctx,
        "register_investigation_input",
        {
            "input": {
                "path": str(path),
                "file_kind": "expression",
                "data_classification": "public",
                "investigation_role": "primary_cohort",
            },
            "representation_class": "derived_summary",
            "provenance_declaration": {
                "origin": "user_declaration",
                "source": "Synthetic public test matrix",
            },
        },
    )
    assert not reply.isError, reply.structuredContent
    return reply.structuredContent


# ---------------------------------------------------------------------------
# 1. Failure classification & sanitization unit tests
# ---------------------------------------------------------------------------


def test_classify_container_failure_distinguishes_all_failure_modes(tmp_path: Path):
    ws = tmp_path / "workspace"

    # OOMKilled must NEVER become scientific_refusal
    code, diag = classify_container_failure(
        state={"Running": False, "OOMKilled": True, "ExitCode": 137, "Error": ""},
        stderr_text="",
        memory_limit_mb=2048,
        timeout_sec=300,
        elapsed_sec=2.4,
        lane="tier2_exploratory",
        language="python",
        workspace=ws,
    )
    assert code == "container_oom_killed"
    assert diag["failure_kind"] == "oom_killed"
    assert diag["oom_killed"] is True
    assert diag["exit_code"] == 137
    assert diag["memory_limit_mb"] == 2048
    assert "2048 MiB" in diag["summary"]
    assert "resource_override.memory_mb" in diag["remediation"]
    assert schemas.StrictValidator(schemas.FAILURE_DIAGNOSTICS).is_valid(diag)

    # GNU timeout --signal=KILL exits 137 near timeout_sec without OOMKilled
    code, diag = classify_container_failure(
        state={"Running": False, "OOMKilled": False, "ExitCode": 137, "Error": ""},
        stderr_text="",
        memory_limit_mb=4096,
        timeout_sec=60,
        elapsed_sec=60.1,
        lane="tier2_exploratory",
        language="python",
    )
    assert code == "container_timeout"
    assert diag["failure_kind"] == "timeout"
    assert diag["timed_out"] is True
    assert diag["oom_killed"] is False
    assert schemas.StrictValidator(schemas.FAILURE_DIAGNOSTICS).is_valid(diag)

    # Exit code 124 timeout
    code, diag = classify_container_failure(
        state={"Running": False, "OOMKilled": False, "ExitCode": 124, "Error": ""},
        timeout_sec=30,
        elapsed_sec=30.0,
    )
    assert code == "container_timeout"
    assert diag["timed_out"] is True

    # Host watchdog timeout
    code, diag = classify_container_failure(
        state={"Running": True, "OOMKilled": False, "ExitCode": 0, "Error": ""},
        timeout_sec=30,
        elapsed_sec=32.1,
        timed_out_by_host=True,
    )
    assert code == "container_timeout"
    assert diag["timed_out"] is True

    # SIGXFSZ file size limit (128 + 25 = 153)
    code, diag = classify_container_failure(
        state={"Running": False, "OOMKilled": False, "ExitCode": 153, "Error": ""},
        memory_limit_mb=2048,
        timeout_sec=300,
    )
    assert code == "resource_quota_exceeded"
    assert diag["failure_kind"] == "resource_quota_exceeded"
    assert diag["signal"] == "SIGXFSZ"

    # SIGSEGV (128 + 11 = 139)
    code, diag = classify_container_failure(
        state={"Running": False, "OOMKilled": False, "ExitCode": 139, "Error": ""},
        lane="tier2_exploratory",
    )
    assert code == "container_signal_killed"
    assert diag["failure_kind"] == "signal_killed"
    assert diag["signal"] == "SIGSEGV"

    # Python exception with traceback
    py_tb = (
        'Traceback (most recent call last):\n'
        '  File "/inputs/script.py", line 18, in <module>\n'
        '    raise ValueError("File-to-stage mapping disagrees with annotated age")\n'
        'ValueError: File-to-stage mapping disagrees with annotated age\n'
    )
    code, diag = classify_container_failure(
        state={"Running": False, "OOMKilled": False, "ExitCode": 1, "Error": ""},
        stderr_text=py_tb,
        memory_limit_mb=4096,
        timeout_sec=300,
        elapsed_sec=1.2,
        lane="tier2_exploratory",
        language="python",
    )
    assert code == "script_execution_failed"
    assert diag["failure_kind"] == "script_exception"
    assert diag["exception_type"] == "ValueError"
    assert "File-to-stage mapping disagrees" in diag["summary"]
    assert "/inputs/script.py" in diag["stderr_tail"]
    assert schemas.StrictValidator(schemas.FAILURE_DIAGNOSTICS).is_valid(diag)

    # Python ModuleNotFoundError gets package/image remediation
    code, diag = classify_container_failure(
        state={"Running": False, "OOMKilled": False, "ExitCode": 1},
        stderr_text="ModuleNotFoundError: No module named 'scanpy'\n",
        language="python",
    )
    assert code == "script_execution_failed"
    assert diag["exception_type"] == "ModuleNotFoundError"
    assert "list_kernels_and_methods" in diag["remediation"]

    # R script error
    r_err = "Error in load_stage(x) : column 'age' not found\nExecution halted\n"
    code, diag = classify_container_failure(
        state={"Running": False, "OOMKilled": False, "ExitCode": 1},
        stderr_text=r_err,
        lane="tier2_exploratory",
        language="r",
    )
    assert code == "script_execution_failed"
    assert diag["exception_type"] == "RError"
    assert "column 'age' not found" in diag["summary"]

    # Tier 1 mounted kernel failure (OOM vs exception)
    code, diag = classify_container_failure(
        state={"Running": False, "OOMKilled": True, "ExitCode": 137},
        memory_limit_mb=2048,
        lane="tier1_curated",
    )
    assert code == "container_oom_killed"
    assert diag["oom_killed"] is True

    code, diag = classify_container_failure(
        state={"Running": False, "OOMKilled": False, "ExitCode": 1},
        stderr_text="RuntimeError: singular design matrix\n",
        lane="tier1_curated",
    )
    assert code == "kernel_execution_failed"
    assert diag["failure_kind"] == "kernel_execution_failed"
    assert diag["exception_type"] == "RuntimeError"


def test_sanitize_text_and_bounded_stream_capture(tmp_path: Path):
    ws = tmp_path / "secret-ws"
    raw = (
        f"Failed at {ws}/runs/abc/file.txt and /Users/alice/private/patient.h5ad "
        f"while reading /inputs/e09 and writing /outputs/summary.json\x00\x07"
    )
    cleaned = sanitize_text(raw, workspace=ws)
    assert str(ws) not in cleaned
    assert "/Users/alice" not in cleaned
    assert "<host><host>" not in cleaned
    assert "<workspace>/file.txt" in cleaned
    assert "<host>/patient.h5ad" in cleaned
    assert "/inputs/e09" in cleaned
    assert "/outputs/summary.json" in cleaned
    assert "\x00" not in cleaned and "\x07" not in cleaned

    # Tail truncation preserves the final traceback lines
    huge = ("noise line\n" * 1000) + "KeyError: 'Mnx1'\n"
    tail = sanitize_text(huge, max_chars=256, keep_tail=True)
    assert len(tail) <= 256
    assert tail.startswith("...\n")
    assert "KeyError: 'Mnx1'" in tail

    # BoundedStreamCapture drains a 200 KiB stream keeping only the tail
    payload = b"A" * (180 * 1024) + b"\nValueError: exact tail marker\n"
    capture = BoundedStreamCapture(io.BytesIO(payload), max_bytes=4096)
    captured = capture.finish(timeout=2.0)
    assert len(captured.encode("utf-8")) <= 4096
    assert "ValueError: exact tail marker" in captured


# ---------------------------------------------------------------------------
# 2. Input-aware & engine-aware resource sizing unit tests
# ---------------------------------------------------------------------------


def test_resolve_plan_memory_mb_across_dataset_sizes_and_lanes():
    sci_plan = {
        "plan_kind": "tier2_exploratory_code",
        "exploratory_code": {
            "language": "python",
            "base_image_id": "sha256:" + "1" * 64,
        },
    }
    stdlib_plan = {
        "plan_kind": "tier2_exploratory_code",
        "exploratory_code": {
            "language": "python",
            "base_image_id": EXPLORATORY_IMAGE_ID,
        },
    }

    # Small inputs preserve historical defaults (2048 MiB scientific, 512 MiB stdlib)
    assert (
        resolve_plan_memory_mb(
            sci_plan,
            input_sizes_bytes=[37 * 1024**2],
            supervisor_budget_mb=32768,
            engine_memory_mb=24000,
        )
        == 2048
    )
    assert (
        resolve_plan_memory_mb(
            stdlib_plan,
            input_sizes_bytes=[1024],
            supervisor_budget_mb=32768,
            engine_memory_mb=24000,
        )
        == 512
    )

    # Multi-GB e09/e10/e11-scale inputs auto-scale cleanly on a 24 GiB Docker VM
    e_sizes = [2232964761, 3004000000, 2743000000]
    sized = resolve_plan_memory_mb(
        sci_plan,
        input_sizes_bytes=e_sizes,
        supervisor_budget_mb=36864,
        engine_memory_mb=24000,
    )
    assert 8192 <= sized <= 16384
    assert sized % 256 == 0

    # Constrained 8 GiB Docker VM clamps auto-sizing safely to 80% headroom
    constrained = resolve_plan_memory_mb(
        sci_plan,
        input_sizes_bytes=e_sizes,
        supervisor_budget_mb=36864,
        engine_memory_mb=8192,
    )
    assert constrained == 6400

    # Small supervisor budget clamps cleanly without exceeding pool capacity
    assert (
        resolve_plan_memory_mb(
            sci_plan,
            input_sizes_bytes=e_sizes,
            supervisor_budget_mb=1024,
            engine_memory_mb=24000,
        )
        == 1024
    )

    # Explicit resource_override.memory_mb is ALWAYS respected verbatim
    override_small = {**sci_plan, "resource_override": {"memory_mb": 512}}
    assert (
        resolve_plan_memory_mb(
            override_small,
            input_sizes_bytes=e_sizes,
            supervisor_budget_mb=36864,
            engine_memory_mb=24000,
        )
        == 512
    )

    # Tier 1 M2 Wave 3 / spatial / extensions stay within 4096 MiB ceiling
    wave3_plan = {
        "plan_kind": "tier1_kernel",
        "kernel": {"kernel_id": "scrna_pseudobulk_dreamlet"},
    }
    assert worker_memory_ceiling_mb(plan=wave3_plan) == 4096
    assert (
        resolve_plan_memory_mb(
            wave3_plan,
            input_sizes_bytes=e_sizes,
            supervisor_budget_mb=36864,
            engine_memory_mb=24000,
        )
        == 4096
    )

    # High-ceiling Tier 1 scRNA QC/integration kernels scale above 4096 MiB
    qc_plan = {
        "plan_kind": "tier1_kernel",
        "kernel": {"kernel_id": "snrna_droplet_qc"},
    }
    assert worker_memory_ceiling_mb(plan=qc_plan) > 4096
    assert (
        resolve_plan_memory_mb(
            qc_plan,
            input_sizes_bytes=e_sizes,
            supervisor_budget_mb=36864,
            engine_memory_mb=24000,
        )
        >= 8192
    )


def test_preflight_warns_on_undersized_override_or_large_h5ad():
    big_records = [
        {"ref": {"size_bytes": 2 * 1024**3, "kind": "expression_matrix"}, "detail": {}}
    ]
    small_override = {"resource_override": {"memory_mb": 1024}}
    warnings = approval_preflight.input_warnings(
        {"source_code": "import h5py\n"}, big_records, plan=small_override
    )
    assert any("1024 MiB" in w and "OOMKilled" in w for w in warnings)

    anndata_warnings = approval_preflight.input_warnings(
        {
            "source_code": (
                "import anndata as ad\n"
                "ads = ad.read_h5ad('/inputs/e09', backed='r')\n"
            )
        },
        big_records,
        plan={},
    )
    assert any("read_h5ad" in w and "h5py" in w for w in anndata_warnings)


# ---------------------------------------------------------------------------
# 3. Terminal receipt backwards compatibility + failure_diagnostics sealing
# ---------------------------------------------------------------------------


def test_terminal_receipt_preserves_historical_digest_and_seals_new_diagnostics(
    workspace_tmp_path: Path,
):
    ctx, workspace, inputs = _new_control(workspace_tmp_path)
    admitted = _admit_public_csv(ctx, inputs)
    sid = admitted["session_id"]
    art = admitted["artifact"]

    # Freeze a simple Tier 2 plan
    frozen = server.dispatch(
        ctx,
        "freeze_analysis_plan",
        {
            "session_id": sid,
            "branch_id": "primary",
            "epistemic_purpose": "exploratory",
            "objective": "Verify historical and diagnostic terminal receipts",
            "plan_kind": "tier2_exploratory_code",
            "input_bindings": {
                "data": {"artifact_id": art["artifact_id"], "sha256": art["sha256"]}
            },
            "exploratory_code": {
                "base_image_id": EXPLORATORY_IMAGE_ID,
                "language": "python",
                "source_code": "print('hi')\n",
                "expected_outputs": ["summary.json"],
            },
        },
    )
    assert not frozen.isError, frozen.structuredContent
    pid = frozen.structuredContent["plan_id"]
    psha = frozen.structuredContent["plan_sha256"]

    # A. Historical failed run (NO failure_diagnostics in stage_json):
    # Must match the exact pre-change digest and verify cleanly!
    legacy_rid = "1" * 32
    now = time.time()
    legacy_row = {
        "session_id": sid,
        "run_id": legacy_rid,
        "plan_id": pid,
        "plan_sha256": psha,
        "status": "failed",
        "cleanup_state": "confirmed",
        "error_text": "scientific_refusal",
        "stage_json": json.dumps({"step": "executing", "completed": 0, "total": 1}),
    }
    legacy_receipt = receipts._terminal_receipt(legacy_row, "tier2_exploratory")
    assert "failure_diagnostics" not in legacy_receipt
    assert legacy_receipt["limitations"] == [
        "The run produced no accepted scientific output."
    ]
    assert schemas.validator("get_run_receipt", output=True).is_valid(legacy_receipt)

    # B. New failed run WITH failure_diagnostics in stage_json:
    diag = make_diagnostics(
        error_code="container_oom_killed",
        failure_kind="oom_killed",
        summary=(
            "Container exceeded its 2048 MiB memory limit and was killed "
            "(OOMKilled, exit code 137)."
        ),
        remediation="Increase resource_override.memory_mb or stream via h5py.",
        exit_code=137,
        oom_killed=True,
        timed_out=False,
        signal="SIGKILL",
        memory_limit_mb=2048,
        timeout_sec=300,
    )
    new_rid = "2" * 32
    new_stage = canonical(
        {"step": "executing", "completed": 0, "total": 1, "failure_diagnostics": diag}
    ).decode()
    with ctx.authority.daemon_transaction() as db:
        db.execute(
            "INSERT INTO scientific_daemon_runs(run_id,session_id,plan_id,plan_sha256,"
            "profile,pool,memory_mb,deadline_sec,status,started_at,updated_at,finished_at,"
            "stage_json,receipt_json,error_text,cleanup_state,generation) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                new_rid,
                sid,
                pid,
                psha,
                "standard",
                "cpu",
                2048,
                300.0,
                "failed",
                now - 5,
                now,
                now,
                new_stage,
                None,
                "container_oom_killed",
                "confirmed",
                "g" * 32,
            ),
        )
        row = dict(
            db.execute(
                "SELECT * FROM scientific_daemon_runs WHERE run_id=?", (new_rid,)
            ).fetchone()
        )
        receipts.seal_terminal(ctx.authority, db, row)

    got_receipt = server.dispatch(
        ctx, "get_run_receipt", {"session_id": sid, "run_id": new_rid}
    )
    assert not got_receipt.isError, got_receipt.structuredContent
    rbody = got_receipt.structuredContent
    assert rbody["status"] == "failed"
    assert rbody["failure_diagnostics"]["error_code"] == "container_oom_killed"
    assert rbody["failure_diagnostics"]["oom_killed"] is True
    assert rbody["failure_diagnostics"]["exit_code"] == 137
    assert any("2048 MiB" in lim for lim in rbody["limitations"])

    got_status = server.dispatch(
        ctx, "get_run_status", {"session_id": sid, "run_id": new_rid}
    )
    assert not got_status.isError, got_status.structuredContent
    sbody = got_status.structuredContent
    assert sbody["status"] == "failed"
    assert sbody["error_code"] == "container_oom_killed"
    assert sbody["failure_diagnostics"]["oom_killed"] is True

    inv = server.dispatch(ctx, "list_investigation_state", {"session_id": sid})
    assert not inv.isError, inv.structuredContent
    run_entry = next(r for r in inv.structuredContent["runs"] if r["run_id"] == new_rid)
    assert run_entry["error_code"] == "container_oom_killed"

    # Companion Studio projection exposes failure_diagnostics on both plan and run
    app = SimpleNamespace(
        workspace=workspace, scientific=SimpleNamespace(root=workspace / "methods")
    )
    view = control_plane_adaptive_view(app, sid)
    plan_card = next(p for p in view["control_plane"]["plans"] if p["plan_id"] == pid)
    assert plan_card["error"] == "container_oom_killed"
    assert plan_card["failure_diagnostics"]["oom_killed"] is True
    assert plan_card["failure_diagnostics"]["exit_code"] == 137
    run_proj = next(r for r in view["plugin_session"]["runs"] if r["run_id"] == new_rid)
    assert run_proj["failure_diagnostics"]["error_code"] == "container_oom_killed"


# ---------------------------------------------------------------------------
# 4. Privacy redaction for failed private sessions
# ---------------------------------------------------------------------------


def test_private_session_redacts_failure_diagnostics_over_mcp(workspace_tmp_path: Path):
    ctx, workspace, inputs = _new_control(workspace_tmp_path)
    secret = "PATIENT_SENTINEL_XYZ_98765"
    p = inputs / "clinical.csv"
    p.write_text(f"gene,{secret}\nG1,10\n", encoding="utf-8")
    reg = server.dispatch(
        ctx,
        "register_investigation_input",
        {
            "input": {
                "path": str(p),
                "file_kind": "expression",
                "data_classification": "private",
                "investigation_role": "primary_cohort",
            },
            "representation_class": "derived_summary",
            "provenance_declaration": {
                "origin": "user_declaration",
                "source": "Private clinical fixture",
            },
        },
    )
    assert not reg.isError, reg.structuredContent
    sid = reg.structuredContent["session_id"]
    opaque = reg.structuredContent["opaque_artifact"]

    frozen = server.dispatch(
        ctx,
        "freeze_analysis_plan",
        {
            "session_id": sid,
            "branch_id": "primary",
            "epistemic_purpose": "exploratory",
            "objective": "Private exploratory script",
            "plan_kind": "tier2_exploratory_code",
            "input_bindings": {"data": opaque},
            "exploratory_code": {
                "base_image_id": EXPLORATORY_IMAGE_ID,
                "language": "python",
                "source_code": "print(1)\n",
                "expected_outputs": ["summary.json"],
            },
        },
    )
    assert not frozen.isError
    pid = frozen.structuredContent["plan_id"]
    psha = frozen.structuredContent["plan_sha256"]

    rid = "3" * 32
    now = time.time()
    diag = make_diagnostics(
        error_code="script_execution_failed",
        failure_kind="script_exception",
        summary=f"KeyError: {secret}",
        stderr_tail=f"KeyError: {secret}",
        exit_code=1,
    )
    with ctx.authority.daemon_transaction() as db:
        db.execute(
            "INSERT INTO scientific_daemon_runs(run_id,session_id,plan_id,plan_sha256,"
            "profile,pool,memory_mb,deadline_sec,status,started_at,updated_at,finished_at,"
            "stage_json,receipt_json,error_text,cleanup_state,generation) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                rid,
                sid,
                pid,
                psha,
                "standard",
                "cpu",
                512,
                300.0,
                "failed",
                now - 1,
                now,
                now,
                canonical({"failure_diagnostics": diag}).decode(),
                None,
                "script_execution_failed",
                "confirmed",
                "g" * 32,
            ),
        )
        row = dict(
            db.execute(
                "SELECT * FROM scientific_daemon_runs WHERE run_id=?", (rid,)
            ).fetchone()
        )
        receipts.seal_terminal(ctx.authority, db, row)

    # MCP status & investigation state MUST redact error_code and failure_diagnostics
    st = server.dispatch(ctx, "get_run_status", {"session_id": sid, "run_id": rid})
    assert not st.isError
    assert "failure_diagnostics" not in st.structuredContent
    assert "error_code" not in st.structuredContent
    assert secret not in json.dumps(st.structuredContent)

    inv = server.dispatch(ctx, "list_investigation_state", {"session_id": sid})
    assert not inv.isError
    assert secret not in json.dumps(inv.structuredContent)
    assert all("error_code" not in r for r in inv.structuredContent["runs"])

    # MCP get_run_receipt MUST reject private sessions
    rec = server.dispatch(ctx, "get_run_receipt", {"session_id": sid, "run_id": rid})
    assert rec.isError
    assert rec.structuredContent["category"] == "private_data_local_studio_only"
    assert secret not in json.dumps(rec.structuredContent)


# ---------------------------------------------------------------------------
# 5. Post-run output contract & sidecar diagnostics in execution._script
# ---------------------------------------------------------------------------


def test_execution_script_attaches_diagnostics_for_output_and_sidecar_failures(
    workspace_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    ctx, workspace, inputs = _new_control(workspace_tmp_path)
    plan = {
        "session_id": "a" * 32,
        "plan_id": "b" * 32,
        "plan_kind": "tier2_exploratory_code",
        "execution_lane": "tier2_exploratory",
        "epistemic_purpose": "exploratory",
        "exploratory_only": True,
        "exploratory_code": {
            "base_image_id": EXPLORATORY_IMAGE_ID,
            "language": "python",
            "source_code": "pass\n",
            "expected_outputs": ["summary.json", "plot_sidecar.json"],
        },
    }

    # Case 1: Missing expected output + unexpected file
    def _missing_outputs(_ctx, _jobs, _rid, _plan, _bindings, directory):
        out = directory / "produced"
        out.mkdir(parents=True, exist_ok=True)
        (out / "summary.json").write_text("{}", encoding="utf-8")
        (out / "extra.csv").write_text("a,b\n1,2\n", encoding="utf-8")
        return out

    monkeypatch.setattr(execution, "run_script", _missing_outputs)
    with pytest.raises(OperationBlocked) as exc_info:
        execution._script(ctx, ctx.jobs, "c" * 32, plan, {}, workspace / "d1")
    assert exc_info.value.state == "scientific_refusal"
    diag = exc_info.value.diagnostics
    assert diag is not None
    assert diag["failure_kind"] == "output_contract_violation"
    assert diag["expected_outputs"] == ["plot_sidecar.json", "summary.json"]
    assert diag["observed_outputs"] == ["extra.csv", "summary.json"]
    assert "missing plot_sidecar.json" in diag["summary"]
    assert "unexpected extra.csv" in diag["summary"]

    # Case 2: Malformed plot_sidecar.json surfaces exact validation reason
    def _bad_sidecar(_ctx, _jobs, _rid, _plan, _bindings, directory):
        out = directory / "produced"
        out.mkdir(parents=True, exist_ok=True)
        (out / "summary.json").write_text("{}", encoding="utf-8")
        (out / "plot_sidecar.json").write_text(
            json.dumps({"title": "Missing required fields"}), encoding="utf-8"
        )
        return out

    monkeypatch.setattr(execution, "run_script", _bad_sidecar)
    with pytest.raises(OperationBlocked) as exc_info2:
        execution._script(ctx, ctx.jobs, "d" * 32, plan, {}, workspace / "d2")
    assert exc_info2.value.state == "scientific_refusal"
    diag2 = exc_info2.value.diagnostics
    assert diag2 is not None
    assert diag2["failure_kind"] == "output_contract_violation"
    assert "columns must be 1-32 valid" in diag2["summary"]


# ---------------------------------------------------------------------------
# 6. Tier 1 mounted_kernel_oci & registry_execution._dispatch failure handling
# ---------------------------------------------------------------------------


def test_mounted_kernel_dispatch_classifies_oom_and_kernel_exception(
    workspace_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    ctx, workspace, _ = _new_control(workspace_tmp_path)
    stage = workspace / "runs" / ("a" * 32) / "k1" / "stage"
    (stage / "inputs").mkdir(parents=True)
    (stage / "outputs").mkdir(parents=True)

    fake_jobs = SimpleNamespace(
        workspace=workspace,
        stage=lambda *a, **kw: None,
    )
    plan = {
        "plan_kind": "tier1_kernel",
        "kernel": {"kernel_id": "snrna_droplet_qc", "version": "1", "parameters": {}},
        "data_classification": "public",
        "epistemic_purpose": "qc_diagnostic",
    }
    image = "sha256:" + "9" * 64

    # OOM inside Tier 1 kernel -> container_oom_killed
    monkeypatch.setattr(
        registry_execution,
        "run_mounted_container",
        lambda *a, **kw: {
            "cleanup_confirmed": True,
            "platform": "linux/arm64",
            "error_type": "NativeRuntimeError",
            "container_failure": {
                "state": {"Running": False, "OOMKilled": True, "ExitCode": 137},
                "stderr_tail": "",
                "memory_limit_mb": 2048,
                "timeout_sec": 14400,
                "elapsed_sec": 3.5,
                "timed_out_by_host": False,
            },
        },
    )
    with pytest.raises(OperationBlocked) as oom_exc:
        registry_execution._dispatch(
            fake_jobs, "a" * 32, plan, stage, b"{}", "rna_kernels.mounted_m2", image
        )
    assert oom_exc.value.state == "container_oom_killed"
    assert oom_exc.value.diagnostics["oom_killed"] is True
    assert oom_exc.value.diagnostics["exit_code"] == 137

    # Unhandled R/Python error inside Tier 1 kernel -> kernel_execution_failed
    (stage / "inputs" / "request.json").unlink()
    monkeypatch.setattr(
        registry_execution,
        "run_mounted_container",
        lambda *a, **kw: {
            "cleanup_confirmed": True,
            "platform": "linux/arm64",
            "error_type": "NativeRuntimeError",
            "container_failure": {
                "state": {"Running": False, "OOMKilled": False, "ExitCode": 1},
                "stderr_tail": (
                    "Error in edgeR::glmQLFit : rank deficient design\n"
                    "Execution halted\n"
                ),
                "memory_limit_mb": 2048,
                "timeout_sec": 14400,
                "elapsed_sec": 2.1,
                "timed_out_by_host": False,
            },
        },
    )
    with pytest.raises(OperationBlocked) as k_exc:
        registry_execution._dispatch(
            fake_jobs, "a" * 32, plan, stage, b"{}", "rna_kernels.mounted_m2", image
        )
    assert k_exc.value.state == "kernel_execution_failed"
    assert k_exc.value.diagnostics["exception_type"] == "RError"
    assert "rank deficient design" in k_exc.value.diagnostics["summary"]

    # Pre-start infrastructure error -> still runtime_prerequisite_missing
    (stage / "inputs" / "request.json").unlink()
    monkeypatch.setattr(
        registry_execution,
        "run_mounted_container",
        lambda *a, **kw: {
            "cleanup_confirmed": True,
            "platform": "linux/arm64",
            "error_type": "NativeRuntimeError",
        },
    )
    with pytest.raises(OperationBlocked) as infra_exc:
        registry_execution._dispatch(
            fake_jobs, "a" * 32, plan, stage, b"{}", "rna_kernels.mounted_m2", image
        )
    assert infra_exc.value.state == "runtime_prerequisite_missing"
    assert infra_exc.value.diagnostics["failure_kind"] == "runtime_error"


def test_mounted_oci_start_container_captures_state_and_stderr_on_nonzero_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    stage = (tmp_path / "attempt" / "stage").resolve()
    (stage / "inputs").mkdir(parents=True)
    (stage / "outputs").mkdir(parents=True)
    cid = "a" * 64
    intent = {
        "name": "devbench-rna-tier-a-" + "b" * 32,
        "image_id": "sha256:" + "c" * 64,
        "request_sha256": "d" * 64,
        "isolation_backend": "docker",
    }
    inspect_calls = {"n": 0}

    class FakeRuntime:
        def _call(self, args, **_kw):
            if args[:2] == ["start", "--attach"]:
                raise NativeRuntimeError(
                    "Docker start failed: Traceback (most recent call last):\n"
                    "ValueError: missing required count layer\n"
                )
            raise AssertionError(f"Unexpected call: {args}")

    def fake_owned(_runtime, _name, _image, _sha, _cid):
        inspect_calls["n"] += 1
        return {
            "Id": cid,
            "State": {
                "Running": False,
                "OOMKilled": False,
                "ExitCode": 1 if inspect_calls["n"] > 1 else 0,
            },
        }

    monkeypatch.setattr(oci, "_owned", fake_owned)
    monkeypatch.setattr(oci, "_verify_mounts", lambda *_a: None)
    monkeypatch.setattr(oci, "_verify_launch_config", lambda *_a: None)

    profile = oci.ResourceProfile(memory_mb=2048, timeout_sec=60)
    failure_info: dict = {}
    with pytest.raises(NativeRuntimeError):
        oci._start_container(
            FakeRuntime(),
            stage,
            intent,
            cid,
            profile,
            ["python3.13", "-m", "rna_kernels.mounted_m2"],
            failure_info=failure_info,
        )
    assert failure_info["state"]["ExitCode"] == 1
    assert failure_info["state"]["OOMKilled"] is False
    assert "ValueError: missing required count layer" in failure_info["stderr_tail"]
    assert failure_info["memory_limit_mb"] == 2048


# ---------------------------------------------------------------------------
# 7. UI rendering tests (Companion Studio JS + MCP UI cards)
# ---------------------------------------------------------------------------


def test_studio_and_mcp_ui_render_failure_diagnostics_safely():
    studio_js = (
        Path(__file__).resolve().parents[1]
        / "src/devbench/analysis/assets/workbench-studio.js"
    ).read_text(encoding="utf-8")
    receipt_html = card_html("receipt-card")
    run_html = card_html("run-card")
    assert "renderFailureDiagnostics" in receipt_html
    assert "renderFailureDiagnostics" in run_html

    script = r"""
const assert = require('node:assert/strict');
class Node {
  constructor(tag) {
    this.tagName = tag.toUpperCase();
    this.children = [];
    this.attrs = {};
    this.dataset = {};
    this.className = '';
    this._text = '';
  }
  set textContent(v) { this._text = String(v); this.children = []; }
  get textContent() {
    return this._text + this.children.map(c => c.textContent).join(' ');
  }
  append(...nodes) {
    for (const n of nodes) {
      if (n != null) {
        this.children.push(
          typeof n === 'string'
            ? {textContent: n, children: [], tagName: '#TEXT'}
            : n
        );
      }
    }
  }
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  addEventListener() {}
}
global.document = {
  createElement: tag => new Node(tag),
  createDocumentFragment: () => new Node('fragment'),
};
global.window = {
  document: global.document,
  location: {origin: 'http://127.0.0.1:1234', search: '', hash: ''},
  matchMedia: () => ({matches: false, addEventListener: () => {}}),
  addEventListener: () => {},
};
global.URL = URL;
""" + studio_js + r"""
const host = document.createElement('div');
const view = {
  control_plane: {
    session_id: 'a'.repeat(32),
    classification: 'public',
    epistemic_state: 'E1',
    revision: 7,
    inputs: [],
    plans: [{
      plan_id: 'ad6a14eb95ef481ba62f380aca4f3276',
      plan_sha256: 'b'.repeat(64),
      operation: 'tier2_exploratory_code',
      execution_lane: 'tier2_exploratory',
      epistemic_purpose: 'exploratory',
      branch_id: 'primary',
      status: 'failed',
      objective: 'Describe markers',
      error: 'container_oom_killed',
      failure_diagnostics: {
        error_code: 'container_oom_killed',
        failure_kind: 'oom_killed',
        summary: 'Container exceeded its 2048 MiB memory limit (OOMKilled).',
        remediation: 'Increase resource_override.memory_mb or stream via h5py.',
        exit_code: 137,
        oom_killed: true,
        memory_limit_mb: 2048,
        stderr_tail: '<img src=x onerror=alert(1)> Traceback: MemoryError',
      },
      can_approve: false,
      can_run: false,
    }],
  },
  plugin_session: {runs: []},
  open_review_holds: [],
};
window.WorkbenchStudio.controlPlaneWorkflow(host, view, {});
const txt = host.textContent;
assert.ok(txt.includes('Error: container oom killed'));
assert.ok(txt.includes('OOMKilled: true'));
assert.ok(txt.includes('Exit code: 137'));
assert.ok(txt.includes('Memory limit: 2048 MiB'));
assert.ok(txt.includes('Container stderr excerpt'));
assert.ok(txt.includes('<img src=x onerror=alert(1)>'));
function walk(n) { return [n, ...(n.children || []).flatMap(walk)]; }
assert.equal(walk(host).filter(n => n.tagName === 'IMG').length, 0);
"""
    res = subprocess.run(
        ["node", "-e", script], capture_output=True, text=True, check=False
    )
    assert res.returncode == 0, res.stderr

    # Also execute the actual embedded JS inside plugin_mcp_ui receipt-card & run-card!

    for card_name, html_doc in (("receipt-card", receipt_html), ("run-card", run_html)):
        m = re.search(r"<script>(.*)</script>", html_doc, re.S)
        assert m is not None
        card_js = m.group(1)
        card_test = (
            r"""
const assert = require('node:assert/strict');
class Node {
  constructor(tag) {
    this.tagName = tag.toUpperCase();
    this.children = [];
    this.attrs = {};
    this.className = '';
    this._text = '';
    this.style = {setProperty() {}};
  }
  set textContent(v) { this._text = String(v); this.children = []; }
  get textContent() {
    return this._text + this.children.map(c => c.textContent).join(' ');
  }
  append(...nodes) {
    for (const n of nodes) {
      if (n != null) {
        this.children.push(
          typeof n === 'string'
            ? {textContent: n, children: [], tagName: '#TEXT'}
            : n
        );
      }
    }
  }
  replaceChildren(...nodes) { this.children = []; this.append(...nodes); }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  addEventListener() {}
  select() {}
}
const rootEl = new Node('main');
const footerEl = new Node('footer');
const docEl = new Node('html');
global.document = {
  documentElement: docEl,
  body: {dataset: {card: """
            + json.dumps(card_name)
            + r"""}},
  querySelector: sel => sel === 'main' ? rootEl : footerEl,
  getElementById: id => id === 'body' ? rootEl : footerEl,
  createElement: tag => new Node(tag),
};
let messageHandler = null;
global.window = {
  parent: {postMessage() {}},
  addEventListener: (ev, fn) => { if (ev === 'message') messageHandler = fn; },
};
global.URL = URL;
"""
            + card_js
            + r"""
assert.ok(typeof messageHandler === 'function');
messageHandler({
  source: window.parent,
  origin: 'http://127.0.0.1:1234',
  data: {
    jsonrpc: '2.0',
    method: 'ui/notifications/tool-result',
    params: {
      structuredContent: {
        run_id: 'a'.repeat(32),
        status: 'failed',
        clinical_release_allowed: false,
        limitations: ['The run produced no accepted scientific output.'],
        failure_diagnostics: {
          error_code: 'container_oom_killed',
          failure_kind: 'oom_killed',
          summary: 'Container exceeded its 2048 MiB memory limit (OOMKilled).',
          remediation: 'Increase resource_override.memory_mb.',
          exit_code: 137,
          oom_killed: true,
          memory_limit_mb: 2048,
          stderr_tail: '<script>alert(1)</script> killed',
        },
      },
    },
  },
});
const out = rootEl.textContent;
assert.ok(out.includes('Container exceeded its 2048 MiB memory limit'));
assert.ok(out.includes('container_oom_killed'));
assert.ok(out.includes('2048 MiB'));
assert.ok(out.includes('Container stderr excerpt'));
assert.ok(out.includes('<script>alert(1)</script> killed'));
function walk(n) { return [n, ...(n.children || []).flatMap(walk)]; }
assert.equal(walk(rootEl).filter(n => n.tagName === 'SCRIPT').length, 0);
"""
        )
        r2 = subprocess.run(
            ["node", "-e", card_test], capture_output=True, text=True, check=False
        )
        assert r2.returncode == 0, r2.stderr


# ---------------------------------------------------------------------------
# 8. Real Docker end-to-end execution tests (OOM, Python exception, R error)
# ---------------------------------------------------------------------------


def _docker_available_images() -> set[str]:
    try:
        out = subprocess.check_output(
            ["docker", "image", "ls", "--no-trunc", "--quiet"],
            text=True,
            timeout=5,
            stderr=subprocess.DEVNULL,
        )
        return {line.strip() for line in out.splitlines() if line.strip()}
    except Exception:
        return set()


def _pick_installed_tier2_image(language: str) -> str | None:
    from devbench.mcp.registry import tier2_base_images

    live = _docker_available_images()
    for row in tier2_base_images():
        if row["language"] == language and row["image_id"] in live:
            return row["image_id"]
    return None


def _run_tier2_e2e(
    tmp_path: Path,
    *,
    language: str,
    image_id: str,
    source_code: str,
    expected_outputs: list[str],
    resource_override: dict | None = None,
) -> tuple[dict, dict, dict]:
    ctx, workspace, inputs = _new_control(tmp_path)
    admitted = _admit_public_csv(ctx, inputs)
    sid = admitted["session_id"]
    art = admitted["artifact"]
    sup = Supervisor(
        workspace,
        offline_only=True,
        allow_external_input_files=True,
    )
    ctx.supervisor = sup
    sup.start()
    try:
        req = {
            "session_id": sid,
            "branch_id": "primary",
            "epistemic_purpose": "exploratory",
            "objective": "Real OCI failure diagnostics E2E check",
            "plan_kind": "tier2_exploratory_code",
            "input_bindings": {
                "data": {"artifact_id": art["artifact_id"], "sha256": art["sha256"]}
            },
            "exploratory_code": {
                "base_image_id": image_id,
                "language": language,
                "source_code": source_code,
                "expected_outputs": expected_outputs,
            },
        }
        if resource_override:
            req["resource_override"] = resource_override
        frozen = server.dispatch(ctx, "freeze_analysis_plan", req)
        assert not frozen.isError, frozen.structuredContent
        pid = frozen.structuredContent["plan_id"]
        psha = frozen.structuredContent["plan_sha256"]
        plan = ctx.jobs.plan(sid, pid)
        ctx.authority.record_plan_approval(
            session_id=sid,
            plan_id=pid,
            plan_sha256=psha,
            frozen_plan=plan,
            public_plan_policy=ctx.jobs.frozen_policy(sid, pid, psha),
            actor_id="tester",
            surface="studio",
            auth_method="session_cookie",
            rationale="Approve E2E failure diagnostics test",
            offline_approval=True,
        )
        sub = server.dispatch(
            ctx,
            "submit_reviewed_run",
            {"session_id": sid, "plan_id": pid, "plan_sha256": psha},
        )
        assert not sub.isError, sub.structuredContent
        rid = sub.structuredContent["run_id"]
        deadline = time.monotonic() + 45.0
        status_doc = sub.structuredContent
        while time.monotonic() < deadline and status_doc["status"] in {
            "queued",
            "running",
        }:
            time.sleep(0.25)
            status_doc = server.dispatch(
                ctx, "get_run_status", {"session_id": sid, "run_id": rid}
            ).structuredContent
        assert status_doc["status"] in {"completed", "failed"}, status_doc
        receipt_reply = server.dispatch(
            ctx, "get_run_receipt", {"session_id": sid, "run_id": rid}
        )
        assert not receipt_reply.isError, receipt_reply.structuredContent
        managed = ctx.jobs.managed_run(rid)
        return status_doc, receipt_reply.structuredContent, managed
    finally:
        sup.close()


def test_real_docker_python_exception_reports_traceback_not_scientific_refusal(
    workspace_tmp_path: Path,
):
    image_id = _pick_installed_tier2_image("python")
    if image_id is None:
        pytest.skip("No installed Tier 2 Python image available")
    status_doc, receipt_doc, managed = _run_tier2_e2e(
        workspace_tmp_path,
        language="python",
        image_id=image_id,
        source_code='raise ValueError("exact_marker_missing_Mnx1")\n',
        expected_outputs=["summary.json"],
    )
    assert status_doc["status"] == "failed"
    assert managed["error_text"] == "script_execution_failed"
    assert managed["error_text"] != "scientific_refusal"
    for doc in (status_doc, receipt_doc):
        diag = doc["failure_diagnostics"]
        assert diag["error_code"] == "script_execution_failed"
        assert diag["failure_kind"] == "script_exception"
        assert diag["exit_code"] == 1
        assert diag["oom_killed"] is False
        assert diag["exception_type"] == "ValueError"
        assert "exact_marker_missing_Mnx1" in diag["summary"]
        assert "exact_marker_missing_Mnx1" in diag["stderr_tail"]


def test_real_docker_oom_reports_container_oom_killed_not_scientific_refusal(
    workspace_tmp_path: Path,
):
    image_id = _pick_installed_tier2_image("python")
    if image_id is None:
        pytest.skip("No installed Tier 2 Python image available")
    # Allocate ~450 MiB under an explicit 256 MiB limit to trigger cgroup OOM.
    oom_code = (
        "blocks = []\n"
        "for _ in range(450):\n"
        "    blocks.append(bytearray(1024 * 1024))\n"
        "    blocks[-1][0] = 1\n"
    )
    status_doc, receipt_doc, managed = _run_tier2_e2e(
        workspace_tmp_path,
        language="python",
        image_id=image_id,
        source_code=oom_code,
        expected_outputs=["summary.json"],
        resource_override={"memory_mb": 256},
    )
    assert status_doc["status"] == "failed"
    assert managed["error_text"] == "container_oom_killed"
    assert managed["error_text"] != "scientific_refusal"
    for doc in (status_doc, receipt_doc):
        diag = doc["failure_diagnostics"]
        assert diag["error_code"] == "container_oom_killed"
        assert diag["failure_kind"] == "oom_killed"
        assert diag["oom_killed"] is True
        assert diag["exit_code"] == 137
        assert diag["memory_limit_mb"] == 256
        assert "256 MiB" in diag["summary"]


def test_real_docker_r_exception_reports_r_error_diagnostics(workspace_tmp_path: Path):
    image_id = _pick_installed_tier2_image("r")
    if image_id is None:
        pytest.skip("No installed Tier 2 R image available")
    status_doc, receipt_doc, managed = _run_tier2_e2e(
        workspace_tmp_path,
        language="r",
        image_id=image_id,
        source_code='stop("missing_motor_neuron_cluster")\n',
        expected_outputs=["summary.json"],
    )
    assert status_doc["status"] == "failed"
    assert managed["error_text"] == "script_execution_failed"
    diag = receipt_doc["failure_diagnostics"]
    assert diag["failure_kind"] == "script_exception"
    assert diag["exit_code"] == 1
    assert diag["exception_type"] == "RError"
    assert "missing_motor_neuron_cluster" in diag["stderr_tail"]


def test_real_docker_missing_expected_output_reports_output_contract_diagnostics(
    workspace_tmp_path: Path,
):
    image_id = _pick_installed_tier2_image("python")
    if image_id is None:
        pytest.skip("No installed Tier 2 Python image available")
    status_doc, receipt_doc, managed = _run_tier2_e2e(
        workspace_tmp_path,
        language="python",
        image_id=image_id,
        source_code=(
            "from pathlib import Path\n"
            "Path('/outputs/summary.json').write_text('{}', encoding='utf-8')\n"
        ),
        expected_outputs=["summary.json", "plot_sidecar.json"],
    )
    assert status_doc["status"] == "failed"
    assert managed["error_text"] == "scientific_refusal"
    diag = receipt_doc["failure_diagnostics"]
    assert diag["failure_kind"] == "output_contract_violation"
    assert diag["expected_outputs"] == ["plot_sidecar.json", "summary.json"]
    assert diag["observed_outputs"] == ["summary.json"]
    assert "missing plot_sidecar.json" in diag["summary"]


# ---------------------------------------------------------------------------
# 9. Hardening: start-failure, payload-budget truncation, Podman/Apptainer,
#    and live multi-step graph_steps / sweep_spec attribution & checkpoints
# ---------------------------------------------------------------------------


def test_start_bounded_rejects_created_zero_exit_when_attach_fails(
    workspace_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from contextlib import nullcontext

    from devbench.mcp import script_runtime

    stage = workspace_tmp_path / "stage"
    (stage / "outputs").mkdir(parents=True)

    class FailingAttachProc:
        returncode = 125

        def __init__(self):
            self.stderr = io.BytesIO(
                b"Error response from daemon: OCI runtime create failed: cgroup error\n"
            )

        def poll(self):
            return self.returncode

        def wait(self, timeout=None):
            return self.returncode

        def terminate(self):
            pass

        def kill(self):
            pass

    class FakeRuntime:
        env = {"PATH": "/usr/bin"}

        def command(self, args):
            return ["docker", *args]

        def _call(self, args, **_kw):
            if args[:2] == ["container", "inspect"]:
                return {
                    "Status": "created",
                    "Running": False,
                    "OOMKilled": False,
                    "ExitCode": 0,
                    "Error": "",
                    "StartedAt": "0001-01-01T00:00:00Z",
                }
            raise AssertionError(f"Unexpected call: {args}")

    monkeypatch.setattr(
        script_runtime.subprocess, "Popen", lambda *a, **kw: FailingAttachProc()
    )
    fake_jobs = SimpleNamespace(
        workspace=workspace_tmp_path,
        worker_admission=lambda _rid: nullcontext(),
    )

    with pytest.raises(OperationBlocked) as exc_info:
        script_runtime._start_bounded(
            fake_jobs,
            "a" * 32,
            FakeRuntime(),
            "c" * 64,
            stage,
            timeout=30,
            memory_limit_mb=2048,
            language="python",
            lane="tier2_exploratory",
        )
    assert exc_info.value.state == "runtime_prerequisite_missing"
    diag = exc_info.value.diagnostics
    assert diag is not None
    assert diag["failure_kind"] == "runtime_error"
    assert diag["exit_code"] == 125
    assert "failed to start" in diag["summary"].lower()
    assert "cgroup error" in diag["stderr_tail"]
    assert schemas.StrictValidator(schemas.FAILURE_DIAGNOSTICS).is_valid(diag)


def test_start_bounded_waits_when_container_slow_to_leave_created(
    workspace_tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from contextlib import nullcontext

    from devbench.mcp import script_runtime

    stage = workspace_tmp_path / "stage"
    (stage / "outputs").mkdir(parents=True)

    states = iter(
        [
            # Still created after _launch_attached exits its short accept window
            {
                "Status": "created",
                "Running": False,
                "OOMKilled": False,
                "ExitCode": 0,
                "Error": "",
                "StartedAt": "0001-01-01T00:00:00Z",
            },
            {
                "Status": "running",
                "Running": True,
                "OOMKilled": False,
                "ExitCode": 0,
                "Error": "",
                "StartedAt": "2026-12-01T00:00:00Z",
            },
            {
                "Status": "exited",
                "Running": False,
                "OOMKilled": False,
                "ExitCode": 0,
                "Error": "",
                "StartedAt": "2026-12-01T00:00:00Z",
            },
        ]
    )

    class SlowAttachProc:
        def __init__(self):
            self.stderr = io.BytesIO(b"")
            self.done = False

        def poll(self):
            return 0 if self.done else None

        def wait(self, timeout=None):
            self.done = True
            return 0

        def terminate(self):
            self.done = True

        def kill(self):
            self.done = True

    proc = SlowAttachProc()

    class FakeRuntime:
        env = {"PATH": "/usr/bin"}

        def command(self, args):
            return ["docker", *args]

        def _call(self, args, **_kw):
            if args[:2] == ["container", "inspect"]:
                st = next(states)
                if st["Status"] == "exited":
                    proc.done = True
                return st
            raise AssertionError(f"Unexpected call: {args}")

    monkeypatch.setattr(
        script_runtime,
        "_launch_attached",
        lambda _rt, _cid: (proc, BoundedStreamCapture(proc.stderr)),
    )
    fake_jobs = SimpleNamespace(
        workspace=workspace_tmp_path,
        worker_admission=lambda _rid: nullcontext(),
    )

    # Must NOT fail or prematurely kill attach_proc while container transitions
    script_runtime._start_bounded(
        fake_jobs,
        "a" * 32,
        FakeRuntime(),
        "c" * 64,
        stage,
        timeout=30,
        memory_limit_mb=2048,
        language="python",
        lane="tier2_exploratory",
    )
    assert proc.done is True


def test_receipt_and_status_truncate_oversized_failure_diagnostics_within_budget(
    workspace_tmp_path: Path,
):
    ctx, workspace, inputs = _new_control(workspace_tmp_path)
    admitted = _admit_public_csv(ctx, inputs)
    sid = admitted["session_id"]
    art = admitted["artifact"]

    frozen = server.dispatch(
        ctx,
        "freeze_analysis_plan",
        {
            "session_id": sid,
            "branch_id": "primary",
            "epistemic_purpose": "exploratory",
            "objective": "Verify payload truncation for oversized failure_diagnostics",
            "plan_kind": "tier2_exploratory_code",
            "input_bindings": {
                "data": {"artifact_id": art["artifact_id"], "sha256": art["sha256"]}
            },
            "exploratory_code": {
                "base_image_id": EXPLORATORY_IMAGE_ID,
                "language": "python",
                "source_code": "print(1)\n",
                "expected_outputs": ["summary.json"],
            },
        },
    )
    assert not frozen.isError
    pid = frozen.structuredContent["plan_id"]
    psha = frozen.structuredContent["plan_sha256"]

    # Construct maximum-size schema-valid failure_diagnostics using multibyte UTF-8
    # and quote-heavy stderr_tail so double-serialization in _packet exceeds 64 KiB!
    long_expected = [f"expected_{i:02d}_" + ("α" * 140) + ".json" for i in range(64)]
    long_observed = [f"observed_{i:02d}_" + ("β" * 140) + ".json" for i in range(64)]
    heavy_stderr = ('"\\n' + ("λ" * 60) + '"\n') * 32 + 'ValueError: final_marker\n'
    diag = make_diagnostics(
        error_code="scientific_refusal",
        failure_kind="output_contract_violation",
        summary="Output contract failed with many missing and unexpected files.",
        remediation="Write only the declared expected_outputs.",
        expected_outputs=long_expected,
        observed_outputs=long_observed,
        stderr_tail=heavy_stderr,
        elapsed_sec=float("inf"),  # Must be ignored, never serialize Infinity
    )
    assert "elapsed_sec" not in diag
    assert schemas.StrictValidator(schemas.FAILURE_DIAGNOSTICS).is_valid(diag)
    # Confirm raw packet genuinely exceeds PAYLOAD_BYTES - 128 before truncation!
    raw_size = len(
        server._packet({"failure_diagnostics": diag})
        .model_dump_json(by_alias=True, exclude_none=True)
        .encode()
    )
    assert raw_size > schemas.PAYLOAD_BYTES - 128

    rid = "4" * 32
    now = time.time()
    with ctx.authority.daemon_transaction() as db:
        db.execute(
            "INSERT INTO scientific_daemon_runs(run_id,session_id,plan_id,plan_sha256,"
            "profile,pool,memory_mb,deadline_sec,status,started_at,updated_at,finished_at,"
            "stage_json,receipt_json,error_text,cleanup_state,generation) "
            "VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                rid,
                sid,
                pid,
                psha,
                "standard",
                "cpu",
                512,
                300.0,
                "failed",
                now - 1,
                now,
                now,
                canonical({"failure_diagnostics": diag}).decode(),
                None,
                "scientific_refusal",
                "confirmed",
                "g" * 32,
            ),
        )
        row = dict(
            db.execute(
                "SELECT * FROM scientific_daemon_runs WHERE run_id=?", (rid,)
            ).fetchone()
        )
        receipts.seal_terminal(ctx.authority, db, row)

    # Both get_run_receipt and get_run_status must succeed within 64 KiB budget!
    got_receipt = server.dispatch(
        ctx, "get_run_receipt", {"session_id": sid, "run_id": rid}
    )
    assert not got_receipt.isError, got_receipt.structuredContent
    rbody = got_receipt.structuredContent
    assert rbody["projection_truncated"] is True
    assert "execution_receipt_sha256" in rbody
    assert rbody["failure_diagnostics"]["error_code"] == "scientific_refusal"
    assert rbody["failure_diagnostics"]["failure_kind"] == "output_contract_violation"
    assert schemas.validator("get_run_receipt", output=True).is_valid(rbody)
    assert (
        len(got_receipt.model_dump_json(by_alias=True, exclude_none=True).encode())
        <= schemas.PAYLOAD_BYTES - 128
    )

    got_status = server.dispatch(
        ctx, "get_run_status", {"session_id": sid, "run_id": rid}
    )
    assert not got_status.isError, got_status.structuredContent
    sbody = got_status.structuredContent
    assert sbody["failure_diagnostics"]["error_code"] == "scientific_refusal"
    assert schemas.validator("get_run_status", output=True).is_valid(sbody)
    assert (
        len(got_status.model_dump_json(by_alias=True, exclude_none=True).encode())
        <= schemas.PAYLOAD_BYTES - 128
    )


def test_podman_and_apptainer_capture_bounded_stderr_and_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    from devbench.engine import container_backend as cb

    # 1. _podman_start_attach captures bounded stderr on nonzero exit
    class FailingPodmanProc:
        def __init__(self):
            self.stderr = io.BytesIO(b"RuntimeError: podman_kernel_boom\n")

        def wait(self, timeout=None):
            return 1

        def kill(self):
            pass

    monkeypatch.setattr(cb.subprocess, "Popen", lambda *a, **kw: FailingPodmanProc())
    with pytest.raises(NativeRuntimeError) as pod_err:
        cb._podman_start_attach(
            ["podman", "--remote=false", "start", "--attach", "cid"],
            env={},
            timeout=10,
        )
    assert str(pod_err.value).startswith("Podman start failed: ")
    assert "podman_kernel_boom" in str(pod_err.value)
    parsed_err, parsed_to = oci._parse_start_error(pod_err.value)
    assert parsed_to is False
    assert "podman_kernel_boom" in parsed_err

    # 2. _podman_start_attach marks timeout cleanly with cause preserved
    class HangingPodmanProc:
        def __init__(self):
            self.stderr = io.BytesIO(b"partial progress before hang\n")
            self.killed = False

        def wait(self, timeout=None):
            if not self.killed:
                raise subprocess.TimeoutExpired(["podman"], timeout or 1)
            return -9

        def kill(self):
            self.killed = True

    monkeypatch.setattr(cb.subprocess, "Popen", lambda *a, **kw: HangingPodmanProc())
    with pytest.raises(NativeRuntimeError) as pod_to:
        cb._podman_start_attach(
            ["podman", "--remote=false", "start", "--attach", "cid"],
            env={},
            timeout=1,
        )
    parsed_to_err, is_timeout = oci._parse_start_error(pod_to.value)
    assert is_timeout is True
    assert "partial progress before hang" in parsed_to_err

    # 3. _build_local_failure_info classifies OOM, signal, and exit codes cleanly
    profile = cb.ResourceProfile(memory_mb=1024, timeout_sec=30)
    oom_info = cb._build_local_failure_info(
        1,
        {"oom_killed": True, "error": "Local worker exceeded memory limit"},
        "",
        profile,
        2.5,
    )
    code, diag = classify_container_failure(
        state=oom_info["state"],
        stderr_text=oom_info["stderr_tail"],
        memory_limit_mb=oom_info["memory_limit_mb"],
        timeout_sec=oom_info["timeout_sec"],
        elapsed_sec=oom_info["elapsed_sec"],
        lane="tier1_curated",
        timed_out_by_host=oom_info["timed_out_by_host"],
    )
    assert code == "container_oom_killed"
    assert diag["oom_killed"] is True

    # 4. Apptainer isolation preflight failure maps to runtime_prerequisite_missing
    code_iso, diag_iso = classify_container_failure(
        state={
            "Status": "created",
            "Running": False,
            "OOMKilled": False,
            "ExitCode": 0,
            "Error": "Apptainer isolation preflight failed",
        },
        lane="tier1_curated",
    )
    assert code_iso == "runtime_prerequisite_missing"
    assert diag_iso["failure_kind"] == "runtime_error"
    assert "Apptainer isolation preflight failed" in diag_iso["summary"]


def _run_plan_e2e(tmp_path: Path, plan_req_builder) -> tuple[dict, dict, dict]:
    ctx, workspace, inputs = _new_control(tmp_path)
    admitted = _admit_public_csv(ctx, inputs)
    sid = admitted["session_id"]
    art = admitted["artifact"]
    sup = Supervisor(
        workspace,
        offline_only=True,
        allow_external_input_files=True,
    )
    ctx.supervisor = sup
    sup.start()
    try:
        req = plan_req_builder(sid, art)
        frozen = server.dispatch(ctx, "freeze_analysis_plan", req)
        assert not frozen.isError, frozen.structuredContent
        pid = frozen.structuredContent["plan_id"]
        psha = frozen.structuredContent["plan_sha256"]
        plan = ctx.jobs.plan(sid, pid)
        ctx.authority.record_plan_approval(
            session_id=sid,
            plan_id=pid,
            plan_sha256=psha,
            frozen_plan=plan,
            public_plan_policy=ctx.jobs.frozen_policy(sid, pid, psha),
            actor_id="tester",
            surface="studio",
            auth_method="session_cookie",
            rationale="Approve multi-unit E2E failure diagnostics test",
            offline_approval=True,
        )
        sub = server.dispatch(
            ctx,
            "submit_reviewed_run",
            {"session_id": sid, "plan_id": pid, "plan_sha256": psha},
        )
        assert not sub.isError, sub.structuredContent
        rid = sub.structuredContent["run_id"]
        deadline = time.monotonic() + 60.0
        status_doc = sub.structuredContent
        while time.monotonic() < deadline and status_doc["status"] in {
            "queued",
            "running",
        }:
            time.sleep(0.25)
            status_doc = server.dispatch(
                ctx, "get_run_status", {"session_id": sid, "run_id": rid}
            ).structuredContent
        assert status_doc["status"] in {"completed", "failed"}, status_doc
        receipt_reply = server.dispatch(
            ctx, "get_run_receipt", {"session_id": sid, "run_id": rid}
        )
        assert not receipt_reply.isError, receipt_reply.structuredContent
        managed = ctx.jobs.managed_run(rid)
        return status_doc, receipt_reply.structuredContent, managed
    finally:
        sup.close()


def test_real_docker_graph_steps_failure_attributes_unit_key_and_preserves_checkpoint(
    workspace_tmp_path: Path,
):
    image_id = _pick_installed_tier2_image("python")
    if image_id is None:
        pytest.skip("No installed Tier 2 Python image available")
    step0_code = (
        "from pathlib import Path\n"
        "Path('/outputs/step0.json').write_text('{\"ok\": true}', encoding='utf-8')\n"
    )
    step1_code = 'raise RuntimeError("graph_step2_marker_boom")\n'

    def _build(sid, art):
        binding = {"data": {"artifact_id": art["artifact_id"], "sha256": art["sha256"]}}
        return {
            "session_id": sid,
            "branch_id": "primary",
            "epistemic_purpose": "exploratory",
            "objective": "Verify multi-step graph_steps unit_key and checkpoint",
            "plan_kind": "tier2_exploratory_code",
            "input_bindings": binding,
            "exploratory_code": {
                "base_image_id": image_id,
                "language": "python",
                "source_code": step0_code,
                "expected_outputs": ["step0.json"],
            },
            "graph_steps": [
                {
                    "step_key": "step2",
                    "plan_kind": "tier2_exploratory_code",
                    "input_bindings": binding,
                    "exploratory_code": {
                        "base_image_id": image_id,
                        "language": "python",
                        "source_code": step1_code,
                        "expected_outputs": ["step2.json"],
                    },
                }
            ],
        }

    status_doc, receipt_doc, managed = _run_plan_e2e(workspace_tmp_path, _build)
    assert status_doc["status"] == "failed"
    assert status_doc["checkpoint_available"] is True
    assert managed["checkpoint_sha256"] is not None
    assert managed["error_text"] == "script_execution_failed"
    for doc in (status_doc, receipt_doc):
        diag = doc["failure_diagnostics"]
        assert diag["unit_key"] == "0-step2"
        assert diag["exception_type"] == "RuntimeError"
        assert "graph_step2_marker_boom" in diag["stderr_tail"]


def test_real_docker_sweep_spec_failure_attributes_variant_unit_key_and_checkpoint(
    workspace_tmp_path: Path,
):
    image_id = _pick_installed_tier2_image("python")
    if image_id is None:
        pytest.skip("No installed Tier 2 Python image available")
    sweep_code = (
        "import json\n"
        "from pathlib import Path\n"
        "params = json.loads(Path('/inputs/parameters.json').read_text())\n"
        "if params.get('fail'):\n"
        "    raise KeyError('sweep_variant_1_failed')\n"
        "Path('/outputs/summary.json').write_text('{\"ok\": true}', encoding='utf-8')\n"
    )

    def _build(sid, art):
        return {
            "session_id": sid,
            "branch_id": "primary",
            "epistemic_purpose": "exploratory",
            "objective": "Verify sweep_spec unit_key attribution and checkpoint",
            "plan_kind": "tier2_exploratory_code",
            "input_bindings": {
                "data": {"artifact_id": art["artifact_id"], "sha256": art["sha256"]}
            },
            "exploratory_code": {
                "base_image_id": image_id,
                "language": "python",
                "source_code": sweep_code,
                "expected_outputs": ["summary.json"],
            },
            "sweep_spec": {
                "kind": "parameter_grid",
                "parameter_sets": [{"fail": False}, {"fail": True}],
            },
        }

    status_doc, receipt_doc, managed = _run_plan_e2e(workspace_tmp_path, _build)
    assert status_doc["status"] == "failed"
    assert status_doc["checkpoint_available"] is True
    assert managed["checkpoint_sha256"] is not None
    assert managed["error_text"] == "script_execution_failed"
    for doc in (status_doc, receipt_doc):
        diag = doc["failure_diagnostics"]
        assert diag["unit_key"] == "1-root"
        assert diag["exception_type"] == "KeyError"
        assert "sweep_variant_1_failed" in diag["stderr_tail"]
