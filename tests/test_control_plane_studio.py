"""End-to-end HTTP and frontend tests for 13-tool MCP sessions in Companion Studio."""

from __future__ import annotations

import hashlib
import io
import json
import os
import struct
import threading
import time
import zipfile
import zlib
from contextlib import contextmanager
from pathlib import Path
from types import SimpleNamespace

import pytest

from devbench.analysis import workbench_ui
from devbench.analysis.workbench_ui import make_server
from devbench.mcp.context import ControlPlane
from devbench.mcp.server import dispatch
from devbench.platform.plugin_jobs import JobStore, canonical, digest
from devbench.platform.workbench_ui import WorkbenchService
from tests.test_research_daemon import _admission, _audit_plan
from tests.test_scientific_workspace_http import _TEST_STUDIO, call
from tests.test_workbench_studio_thesis import _run

pytestmark = pytest.mark.wal


@contextmanager
def _serve(app: WorkbenchService):
    server = make_server(app, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_address[1]
    token = getattr(server, "daemon_token", None)
    binding = _TEST_STUDIO.set((port, token)) if token else None
    try:
        yield port
    finally:
        if binding is not None:
            _TEST_STUDIO.reset(binding)
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _make_png() -> bytes:
    """Create a minimal valid 2x2 RGBA PNG."""
    raw = b"\x00" + b"\x11\x22\x33\xff" * 2 + b"\x00" + b"\x44\x55\x66\xff" * 2

    def chunk(tag: bytes, data: bytes) -> bytes:
        body = tag + data
        return (
            struct.pack(">I", len(data))
            + body
            + struct.pack(">I", zlib.crc32(body) & 0xFFFFFFFF)
        )

    ihdr = struct.pack(">IIBBBBB", 2, 2, 8, 6, 0, 0, 0)
    return (
        b"\x89PNG\r\n\x1a\n"
        + chunk(b"IHDR", ihdr)
        + chunk(b"IDAT", zlib.compress(raw))
        + chunk(b"IEND", b"")
    )


def _ok(ctx: ControlPlane, name: str, arguments: dict) -> dict:
    packet = dispatch(ctx, name, arguments)
    assert not packet.isError, packet.structuredContent
    return packet.structuredContent


def _new_control(tmp_path: Path, *, offline_only: bool = True) -> tuple[ControlPlane, Path, Path]:
    workspace = tmp_path / "workspace"
    inputs = tmp_path / "inputs"
    inputs.mkdir(parents=True, exist_ok=True)
    jobs = JobStore(workspace)
    ctx = ControlPlane(
        SimpleNamespace(jobs=jobs, input_root=inputs, mounted_image_id=None),
        config={"offline_only": offline_only},
        studio_url="http://127.0.0.1:4217",
    )
    return ctx, workspace, inputs


def _admit_csv(
    ctx: ControlPlane, inputs: Path, *, filename: str = "counts.csv", classification: str = "public"
) -> dict:
    path = inputs / filename
    path.write_text("gene_id,s1,s2,s3\nG1,10,12,15\nG2,5,8,6\n", encoding="utf-8")
    return _ok(ctx, "register_investigation_input", _admission(path, classification))


def _freeze_tier2(
    ctx: ControlPlane,
    admitted: dict,
    *,
    objective: str = "Inspect developmental marker trajectories across stages",
    source_code: str = "import json\nprint('hello from frozen tier2')\n",
) -> dict:
    req = _audit_plan(admitted)
    del req["kernel"]
    req.update(
        plan_kind="tier2_exploratory_code",
        epistemic_purpose="exploratory",
        objective=objective,
        exploratory_code={
            "language": "python",
            "base_image_id": "devharness-explore-py",
            "source_code": source_code,
            "expected_outputs": ["summary.json"],
            "parameters": {"top_n": 10},
        },
    )
    return _ok(ctx, "freeze_analysis_plan", req)


def _insert_completed_run(
    ctx: ControlPlane,
    workspace: Path,
    sid: str,
    plan_id: str,
    plan_sha: str,
    *,
    run_id: str = "1" * 32,
    classification: str = "public",
    joint_family_id: str | None = None,
) -> dict:
    """Create a cryptographically verified completed run + figure + sidecar."""
    from devbench.mcp.context import store_artifact

    run_dir = workspace / "runs" / run_id
    out_dir = run_dir / "outputs"
    cp_dir = run_dir / "control-plane"
    out_dir.mkdir(parents=True, exist_ok=True)
    cp_dir.mkdir(parents=True, exist_ok=True)

    png_bytes = _make_png()
    png_path = out_dir / "figure.png"
    png_path.write_bytes(png_bytes)
    png_sha = hashlib.sha256(png_bytes).hexdigest()

    sidecar = {
        "schema_version": "devbench.plot-sidecar/1",
        "title": "Expression Summary Plot",
        "subtitle": "Host-rendered figure sidecar",
        "chart_type": "bar",
        "epistemic_status": "exploratory",
        "evidence_level": "L1",
        "columns": ["Gene", "Mean expression"],
        "rows": [["Mnx1", 4.2], ["Isl1", 3.1], ["Chat", 2.7]],
    }
    sidecar_bytes = json.dumps(sidecar).encode("utf-8")
    sidecar_path = out_dir / "plot_sidecar.json"
    sidecar_path.write_bytes(sidecar_bytes)
    sidecar_sha = hashlib.sha256(sidecar_bytes).hexdigest()

    now = time.time()
    with ctx.authority.daemon_transaction() as db:
        plan_row = db.execute(
            "SELECT plan_json FROM mcp_frozen_plans WHERE session_id=? AND plan_id=?",
            (sid, plan_id),
        ).fetchone()
        plan = json.loads(plan_row["plan_json"])
        if joint_family_id is not None:
            plan = {**plan, "joint_family_id": joint_family_id}
            plan_sha = digest(plan)
            db.execute(
                "UPDATE mcp_frozen_plans SET plan_sha256=?, plan_json=? "
                "WHERE session_id=? AND plan_id=?",
                (plan_sha, canonical(plan).decode(), sid, plan_id),
            )
        parent_shas = list(plan.get("session_roots") or ())

        fig_ref = {
            "artifact_id": "2" * 32,
            "kind": "figure",
            "format": "png",
            "representation_class": "derived_summary",
            "claim_tier": "L1_execution_verified",
            "sha256": png_sha,
            "size_bytes": len(png_bytes),
        }
        side_ref = {
            "artifact_id": "3" * 32,
            "kind": "plot_sidecar",
            "format": "json",
            "representation_class": "derived_summary",
            "claim_tier": "L1_execution_verified",
            "sha256": sidecar_sha,
            "size_bytes": len(sidecar_bytes),
        }
        store_artifact(db, sid, fig_ref, png_path, classification, {"kind": "figure"}, producer=run_id)
        store_artifact(db, sid, side_ref, sidecar_path, classification, {"kind": "plot_sidecar"}, producer=run_id)
        ctx._enroll_source(db, sid, fig_ref, classification, parents=parent_shas)
        ctx._enroll_source(db, sid, side_ref, classification, parents=parent_shas)

        manifest_bytes = canonical({"run_id": run_id, "plan_sha256": plan_sha})
        manifest_path = cp_dir / "manifest.json"
        manifest_path.write_bytes(manifest_bytes)
        manifest_sha = hashlib.sha256(manifest_bytes).hexdigest()

        receipt = {
            "session_id": sid,
            "run_id": run_id,
            "plan_id": plan_id,
            "plan_sha256": plan_sha,
            "status": "completed",
            "execution_lane": plan["execution_lane"],
            "claim_tier": "L1_execution_verified",
            "replay_bundle_sha256": manifest_sha,
            "probability_bounds_status": "verified",
            "metrics": {"genes_evaluated": 3, "mean_signal": 3.33},
            "summary_tables": [
                {
                    "caption": "Expression Summary Plot",
                    "columns": ["Gene", "Mean expression"],
                    "rows": [["Mnx1", 4.2], ["Isl1", 3.1], ["Chat", 2.7]],
                },
                {
                    "caption": "QC retention by group",
                    "columns": ["Group", "Input", "Retained"],
                    "rows": [["e09", 100, 92], ["e10", 120, 114]],
                },
            ],
            "outputs": {
                "figure": fig_ref,
                "plot_sidecar": side_ref,
            },
            "figure_artifacts": [
                {
                    "artifact": fig_ref,
                    "sidecar": side_ref,
                    "verification_state": "verified",
                }
            ],
            "limitations": ["Exploratory output; independent validation required."],
            "clinical_release_allowed": False,
        }
        receipt_sha = digest(receipt)

        db.execute(
            """INSERT INTO scientific_daemon_runs (
                run_id, session_id, plan_id, plan_sha256, profile, pool, memory_mb,
                deadline_sec, status, pid, create_time, generation, cleanup_state,
                stage_json, receipt_json, error_text, started_at, updated_at, finished_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                run_id,
                sid,
                plan_id,
                plan_sha,
                "exploratory",
                "cpu",
                1024,
                300.0,
                "completed",
                None,
                None,
                "daemon-1",
                "confirmed",
                "{}",
                canonical(receipt).decode(),
                None,
                now - 2.0,
                now,
                now,
            ),
        )
        from devbench.mcp.receipts import _seal

        _seal(ctx.authority, db, receipt)
        ctx.event(
            db,
            sid,
            "mcp_outputs_accepted",
            {
                "run_id": run_id,
                "receipt_sha256": receipt_sha,
                "clinical_release_allowed": False,
            },
        )
    return {
        "run_id": run_id,
        "plan_sha256": plan_sha,
        "png_path": png_path,
        "png_sha256": png_sha,
        "png_bytes": png_bytes,
        "sidecar_path": sidecar_path,
        "sidecar_sha256": sidecar_sha,
        "manifest_path": manifest_path,
        "receipt_sha256": receipt_sha,
        "replay_bundle_sha256": manifest_sha,
    }


def _create_verified_v2_package(ctx: ControlPlane, sid: str) -> str:
    """Build an authentic v2 research package through the 13-tool MCP control plane."""
    proposed = _ok(
        ctx,
        "manage_research_aim",
        {
            "action": "propose_aim",
            "session_id": sid,
            "expected_revision": ctx.session(sid)["revision"],
            "definition": {
                "aim_id": "explore-markers",
                "kind": "exploratory",
                "question": "How do marker genes vary across stages?",
                "estimand": "Mean expression summary",
            },
        },
    )
    pkg = _ok(
        ctx,
        "manage_research_aim",
        {
            "action": "build_research_package",
            "session_id": sid,
            "expected_revision": proposed["revision"],
        },
    )
    return pkg["package_root_sha256"]


def test_public_tier2_control_plane_session_view_approve_and_launch_http(
    workspace_tmp_path, monkeypatch
):
    ctx, workspace, inputs = _new_control(workspace_tmp_path)
    admitted = _admit_csv(ctx, inputs)
    sid = admitted["session_id"]
    script = "import json\n# unique_script_marker_xyz\nprint('ok')\n"
    frozen = _freeze_tier2(ctx, admitted, source_code=script)
    pid, psha = frozen["plan_id"], frozen["plan_sha256"]

    # Confirm no legacy methods.sqlite3 exists (exact dogfood failure condition).
    assert not (workspace / "methods" / "methods.sqlite3").exists()
    # Remove any mirror row from plugin-jobs.sqlite3 to prove studio_launch reads mcp_frozen_plans.
    plugin_db_path = workspace / "plugin-jobs.sqlite3"
    if plugin_db_path.exists():
        plugin_db_path.unlink()

    submitted = []

    class FakeSupervisor:
        def submit(self, session_id, plan_id, plan_sha256, **kwargs):
            submitted.append((session_id, plan_id, plan_sha256))
            return {
                "session_id": session_id,
                "plan_id": plan_id,
                "run_id": "9" * 32,
                "status": "queued",
            }

    monkeypatch.setattr(
        "devbench.daemon.supervisor.local_supervisor",
        lambda ws: FakeSupervisor() if ws == workspace else None,
    )

    app = WorkbenchService(
        workspace,
        [inputs],
        enable_scientific=True,
        offline_only=True,
        allow_data_execution=True,
    )
    try:
        with _serve(app) as port:
            origin = f"http://127.0.0.1:{port}"

            # 1. Catalog lists the 13-tool MCP session even without methods.sqlite3.
            status, body, _ = call(port, "/api/scientific/sessions")
            assert status == 200
            catalog = json.loads(body)["sessions"]
            assert len(catalog) == 1
            assert catalog[0]["session_id"] == sid
            assert catalog[0]["origin"] == "plugin"
            assert catalog[0]["control_plane_session"] is True
            assert catalog[0]["status"] == "awaiting_review"
            assert "counts.csv" in catalog[0]["dataset_label"]

            # 2. Adaptive view succeeds (no invalid_request!) and preserves script source.
            status, body, _ = call(port, f"/api/scientific/adaptive/{sid}")
            assert status == 200, body
            view = json.loads(body)
            assert view["session_id"] == sid
            assert view["status"] == "available"
            assert view["control_plane_session"] is True
            cp = view["control_plane"]
            assert cp["private"] is False
            assert len(cp["inputs"]) == 1
            assert len(cp["plans"]) == 1
            plan_card = cp["plans"][0]
            assert plan_card["plan_id"] == pid
            assert plan_card["plan_sha256"] == psha
            assert plan_card["status"] == "awaiting_review"
            assert plan_card["can_approve"] is True
            assert plan_card["can_run"] is True
            assert "unique_script_marker_xyz" in plan_card["exploratory_code"]["source_code"]

            # Cursor is rejected cleanly on control-plane sessions.
            status, _, _ = call(port, f"/api/scientific/adaptive/{sid}?cursor=bad")
            assert status == 400

            # 3. Approve-only via POST /api/approve updates status to approved.
            status, body, _ = call(
                port,
                "/api/approve",
                body={"session_id": sid, "plan_id": pid, "plan_sha256": psha},
                origin=origin,
            )
            assert status == 201, body
            status, body, _ = call(port, f"/api/scientific/adaptive/{sid}")
            assert status == 200
            plan_after = json.loads(body)["control_plane"]["plans"][0]
            assert plan_after["status"] == "approved"
            assert plan_after["approved"] is True
            assert plan_after["approval"]["surface"] == "studio"
            assert plan_after["can_approve"] is False
            assert plan_after["can_run"] is True

            # 4. One-click launch via /plugin-execute succeeds without plugin-jobs mirror row.
            status, body, _ = call(
                port,
                f"/api/scientific/adaptive/{sid}/plugin-execute",
                body={
                    "plan_id": pid,
                    "plan_sha256": psha,
                    "allow_data_execution": True,
                },
                origin=origin,
            )
            assert status == 202, body
            launched = json.loads(body)
            assert launched == {
                "session_id": sid,
                "plan_id": pid,
                "run_id": "9" * 32,
                "status": "queued",
            }
            assert submitted == [(sid, pid, psha)]
    finally:
        app.close()


def test_completed_control_plane_run_serves_receipt_png_plotly_package_and_fails_on_tamper(
    workspace_tmp_path,
):
    ctx, workspace, inputs = _new_control(workspace_tmp_path)
    admitted = _admit_csv(ctx, inputs)
    sid = admitted["session_id"]
    frozen = _freeze_tier2(ctx, admitted)
    pid, psha = frozen["plan_id"], frozen["plan_sha256"]
    run_info = _insert_completed_run(ctx, workspace, sid, pid, psha)
    root_sha = _create_verified_v2_package(ctx, sid)

    app = WorkbenchService(
        workspace,
        [inputs],
        enable_scientific=True,
        offline_only=True,
        allow_data_execution=False,
    )
    try:
        with _serve(app) as port:
            status, body, _ = call(port, f"/api/scientific/adaptive/{sid}")
            assert status == 200, body
            view = json.loads(body)
            plan_card = view["control_plane"]["plans"][0]
            assert plan_card["status"] == "completed"
            rcpt = plan_card["receipt"]
            assert rcpt["receipt_sha256"] == run_info["receipt_sha256"]
            assert rcpt["replay_bundle_sha256"] == run_info["replay_bundle_sha256"]
            assert rcpt["probability_bounds_status"] == "verified"
            assert rcpt["metrics"]["genes_evaluated"] == 3
            assert len(rcpt["figures"]) == 1
            fig = rcpt["figures"][0]
            assert fig["title"] == "Expression Summary Plot"
            assert fig["sha256"] == run_info["png_sha256"]
            assert fig["plotly_path"] is not None
            assert fig["table_index"] == 0

            # Host-rendered PNG route returns exact verified bytes.
            status, raw_png, content_type = call(port, fig["download_path"])
            assert status == 200
            assert content_type == "image/png"
            assert raw_png == run_info["png_bytes"]

            # Wrong figure SHA returns 404.
            bad_fig = fig["download_path"].replace(run_info["png_sha256"], "f" * 64)
            assert call(port, bad_fig)[0] == 404

            # Interactive Plotly iframe route serves validated HTML with nonce.
            status, html_bytes, content_type = call(port, fig["plotly_path"] + "?theme=light")
            assert status == 200
            assert (content_type or "").startswith("text/html")
            assert b"studio-plotly-ready" in html_bytes
            assert b"Expression Summary Plot" in html_bytes

            # Wrong Plotly digest returns 404.
            parts = fig["plotly_path"].split("/")
            parts[-2] = "0" * 64
            assert call(port, "/".join(parts) + "?theme=light")[0] == 404

            # Second summary table ("QC retention by group") also has a valid Plotly slot!
            second_plotly = rcpt["plotly_paths"]["1"]
            status, html2, _ = call(port, second_plotly + "?theme=dark")
            assert status == 200
            assert b"Cell retention" in html2

            # Verified v2 research package is projected and downloadable as .zip!
            assert len(view["packages"]) == 1
            pkg = view["packages"][0]
            assert pkg["root_sha256"] == root_sha
            assert len(pkg["summary_md"]) > 0
            status, zip_bytes, content_type = call(port, pkg["download_path"])
            assert status == 200
            assert content_type == "application/zip"
            with zipfile.ZipFile(io.BytesIO(zip_bytes)) as archive:
                assert "summary.md" in archive.namelist()

            # Tamper PNG bytes -> figure fails closed and adaptive view marks run unavailable!
            run_info["png_path"].write_bytes(run_info["png_bytes"] + b"tamper")
            assert call(port, fig["download_path"])[0] in {400, 404, 409}
            status, body, _ = call(port, f"/api/scientific/adaptive/{sid}")
            assert status == 200
            tampered_plan = json.loads(body)["control_plane"]["plans"][0]
            assert tampered_plan["status"] == "unavailable"
            assert tampered_plan["error"] == "verified_receipt_unavailable"
            assert tampered_plan["receipt"] is None

            # Restore PNG, replace with a symlink -> still fails closed!
            other = workspace / "outside.png"
            other.write_bytes(run_info["png_bytes"])
            run_info["png_path"].unlink()
            os.symlink(other, run_info["png_path"])
            assert call(port, fig["download_path"])[0] in {400, 404, 409}
    finally:
        app.close()


def test_private_control_plane_session_fails_closed_online_and_works_offline(
    workspace_tmp_path,
):
    ctx, workspace, inputs = _new_control(workspace_tmp_path)
    admitted = _admit_csv(
        ctx, inputs, filename="patient_secret_cohort.csv", classification="private"
    )
    sid = admitted["session_id"]
    frozen = _freeze_tier2(
        ctx,
        admitted,
        objective="PRIVATE_SENTINEL_OBJECTIVE",
        source_code="print('PRIVATE_SENTINEL_SCRIPT')\n",
    )
    pid, psha = frozen["plan_id"], frozen["plan_sha256"]
    run_info = _insert_completed_run(
        ctx, workspace, sid, pid, psha, classification="private"
    )

    # Online mode: MUST fail closed and never leak private objective/filename.
    online_app = WorkbenchService(
        workspace,
        [inputs],
        enable_scientific=True,
        offline_only=False,
        allow_data_execution=False,
    )
    try:
        with _serve(online_app) as port:
            origin = f"http://127.0.0.1:{port}"
            status, body, _ = call(port, "/api/scientific/sessions")
            assert status == 200
            entries = json.loads(body)["sessions"]
            assert len(entries) == 1
            assert entries[0]["objective"] == "Local-only investigation"
            assert entries[0]["dataset_label"] == ""
            assert "PRIVATE_SENTINEL" not in body.decode()
            assert "patient_secret_cohort" not in body.decode()

            assert call(port, f"/api/scientific/adaptive/{sid}")[0] == 403
            fig_url = (
                f"/api/scientific/adaptive/{sid}/control-plane/figure/"
                f"{run_info['run_id']}/{run_info['png_sha256']}.png"
            )
            assert call(port, fig_url)[0] == 403
            # Private approval via online /api/approve is blocked.
            status, body, _ = call(
                port,
                "/api/approve",
                body={"session_id": sid, "plan_id": pid, "plan_sha256": psha},
                origin=origin,
            )
            assert status == 409
    finally:
        online_app.close()

    # Offline mode: private session opens cleanly and serves verified PNG + Plotly.
    offline_app = WorkbenchService(
        workspace,
        [inputs],
        enable_scientific=True,
        offline_only=True,
        allow_data_execution=True,
    )
    try:
        with _serve(offline_app) as port:
            status, body, _ = call(port, f"/api/scientific/adaptive/{sid}")
            assert status == 200, body
            view = json.loads(body)
            assert view["control_plane"]["private"] is True
            fig = view["control_plane"]["plans"][0]["receipt"]["figures"][0]
            assert call(port, fig["download_path"])[0] == 200
            assert call(port, fig["plotly_path"] + "?theme=light")[0] == 200

            # With an external evidence_delivery attached, private session STILL fails closed!
            from devbench.platform.control_plane_studio import (
                control_plane_adaptive_view,
            )

            offline_app.evidence_delivery = SimpleNamespace(context_id="external")
            with pytest.raises(PermissionError):
                control_plane_adaptive_view(offline_app, sid)
    finally:
        offline_app.close()


def test_mixed_workspace_zero_plan_session_and_embargoed_output(workspace_tmp_path):
    ctx, workspace, inputs = _new_control(workspace_tmp_path)
    # Session 1: 0-plan control-plane session.
    admitted1 = _admit_csv(ctx, inputs, filename="zero_plans.csv")
    sid1 = admitted1["session_id"]

    # Session 2: completed run whose figure output gets embargoed.
    admitted2 = _admit_csv(ctx, inputs, filename="embargo_test.csv")
    sid2 = admitted2["session_id"]
    frozen2 = _freeze_tier2(ctx, admitted2)
    run_info = _insert_completed_run(
        ctx, workspace, sid2, frozen2["plan_id"], frozen2["plan_sha256"], run_id="4" * 32
    )
    # Embargo the figure artifact in scientific_records.
    with ctx.authority.daemon_transaction() as db:
        embargo_state = {"sha256": run_info["png_sha256"]}
        ctx.authority._append_execution_record(
            db,
            sid2,
            {
                "kind": "execution_event",
                "record_id": f"embargo-{run_info['png_sha256']}",
                "event": "protected_artifact",
                "state": embargo_state,
                "state_sha256": digest(embargo_state),
            },
        )

    # Also initialize legacy methods.sqlite3 to prove mixed workspace catalog works
    # and does NOT crash on devbench.control-plan/1 rows in plugin_plans!
    app = WorkbenchService(
        workspace,
        [inputs],
        enable_scientific=True,
        offline_only=True,
        allow_data_execution=False,
    )
    app.scientific.action(
        {
            "action": "initialize",
            "expected_revision": app.scientific.catalog()["revision"],
        }
    )
    try:
        with _serve(app) as port:
            status, body, _ = call(port, "/api/scientific/sessions")
            assert status == 200
            sessions = {s["session_id"]: s for s in json.loads(body)["sessions"]}
            assert sid1 in sessions and sid2 in sessions
            assert sessions[sid1]["status"] == "planned"

            # Zero-plan session view renders cleanly with empty plans list.
            status, body, _ = call(port, f"/api/scientific/adaptive/{sid1}")
            assert status == 200
            v1 = json.loads(body)
            assert v1["control_plane"]["plans"] == []
            assert len(v1["control_plane"]["inputs"]) == 1

            # Embargoed run fails closed on both adaptive view and PNG route.
            status, body, _ = call(port, f"/api/scientific/adaptive/{sid2}")
            assert status == 200
            assert json.loads(body)["control_plane"]["plans"][0]["status"] == "unavailable"
            fig_url = (
                f"/api/scientific/adaptive/{sid2}/control-plane/figure/"
                f"{run_info['run_id']}/{run_info['png_sha256']}.png"
            )
            assert call(port, fig_url)[0] in {403, 409}
    finally:
        app.close()


def test_joint_bh_member_receipt_withholds_member_outputs_in_studio(workspace_tmp_path):
    ctx, workspace, inputs = _new_control(workspace_tmp_path)
    admitted = _admit_csv(ctx, inputs)
    sid = admitted["session_id"]
    frozen = _freeze_tier2(ctx, admitted)
    _insert_completed_run(
        ctx,
        workspace,
        sid,
        frozen["plan_id"],
        frozen["plan_sha256"],
        run_id="5" * 32,
        joint_family_id="fam-" + "a" * 16,
    )
    app = WorkbenchService(
        workspace,
        [inputs],
        enable_scientific=True,
        offline_only=True,
        allow_data_execution=False,
    )
    try:
        with _serve(app) as port:
            status, body, _ = call(port, f"/api/scientific/adaptive/{sid}")
            assert status == 200
            rcpt = json.loads(body)["control_plane"]["plans"][0]["receipt"]
            assert rcpt["metrics"] == {}
            assert rcpt["summary_tables"] == []
            assert rcpt["outputs"] == {}
            assert rcpt["figures"] == []
            assert any("sealed" in note.lower() for note in rcpt["limitations"])
    finally:
        app.close()


def test_frontend_control_plane_workflow_approval_figures_code_and_no_legacy_calls():
    module = workbench_ui.ASSET.parent / "workbench-investigations.js"
    _run(
        f"require({json.dumps(str(module))});\n"
        + r"""
const legacyCalls = [];
globalThis.WorkbenchResearch = {
  mount: () => ({
    select: (id) => { if (id) legacyCalls.push(id); },
  }),
};
const pendingTimers = new Map();
let tick = 0;
globalThis.setTimeout = cb => { pendingTimers.set(++tick, cb); return tick; };
globalThis.clearTimeout = id => pendingTimers.delete(id);
globalThis.addEventListener = () => {};
globalThis.removeEventListener = () => {};
globalThis.document.createTextNode = text => ({tagName: '#text', textContent: text, children: [], attrs: {}});

const planId = 'b'.repeat(32);
const planSha = 'c'.repeat(64);
const scriptSha = 'd'.repeat(64);
const runId = 'e'.repeat(32);
const figSha = '1'.repeat(64);
const rcptSha = '2'.repeat(64);
const replaySha = '3'.repeat(64);
const pkgSha = '4'.repeat(64);

const planState = {
  plan_id: planId,
  plan_sha256: planSha,
  plan_kind: 'tier2_exploratory_code',
  execution_lane: 'tier2_exploratory_code',
  operation: 'tier2_exploratory_code',
  objective: 'Compare motor neuron markers across e09-e11',
  epistemic_purpose: 'exploratory',
  status: 'awaiting_review',
  blocker: null,
  approved: false,
  approval: null,
  approval_required: true,
  can_approve: true,
  can_run: true,
  run_id: null,
  error: null,
  progress: null,
  receipt: null,
  inputs: [{port: 'e09', role: 'e09', name: 'e09.h5ad', format: 'h5ad', sha256: '5'.repeat(64)}],
  exploratory_code: {
    language: 'python',
    script_sha256: scriptSha,
    source_code: 'import anndata\nprint("hello motor markers")\n',
    expected_outputs: [{port: 'figure', path: 'figure.png', kind: 'figure'}],
    parameters: {min_cells: 10},
  },
  runtime_pin: {oci_image_digest: 'sha256:' + '6'.repeat(64)},
  depends_on: [],
};

const makeView = () => ({
  session_id: sessionId,
  mode: 'adaptive/1',
  status: 'available',
  graph_status: 'available',
  plugin_linked: true,
  control_plane_session: true,
  revision: 6,
  classification: 'public',
  epistemic_state: 'E1',
  open_review_holds: [],
  graph: {entries: []},
  plugin_session: {
    objective: planState.objective,
    dataset_label: 'e09.h5ad',
    mounted_image_id: 'sha256:' + '6'.repeat(64),
    plans: [{
      plan_id: planId, plan_sha256: planSha, operation: 'tier2_exploratory_code',
      inputs: planState.inputs, design_summary: {language: 'python'},
    }],
    runs: planState.receipt ? [{
      run_id: runId, plan_id: planId, plan_sha256: planSha, status: 'completed',
      operation: 'tier2_exploratory_code',
      receipt_sha256: rcptSha, replay_bundle_sha256: replaySha,
      metrics: planState.receipt.metrics,
      summary_tables: planState.receipt.summary_tables,
      outputs: planState.receipt.outputs,
      figures: planState.receipt.figures,
      plotly_paths: planState.receipt.plotly_paths,
      tool_receipts: [{step: 'tier2_exploratory_code', receipt_sha256: rcptSha}],
      limitations: ['Exploratory output'],
    }] : [],
  },
  control_plane: {
    session_id: sessionId,
    classification: 'public',
    epistemic_state: 'E1',
    private: false,
    can_execute: true,
    can_approve: true,
    inputs: [{artifact_id: '7'.repeat(32), name: 'e09.h5ad', format: 'h5ad', kind: 'expression_matrix', observations: 500, features: 2000, sha256: '5'.repeat(64)}],
    aims: [{aim_id: 'aim-1', status: 'active', question: 'Describe motor markers', epistemic_state: 'E1', claim_tier: 'L1_execution_verified'}],
    plans: [{...planState}],
  },
  packages: planState.receipt ? [{
    package_id: pkgSha, root_sha256: pkgSha, outcome: 'partial',
    summary_md: '# Summary\nVerified summary.',
    methods_md: '# Methods\nVerified methods.',
    download_path: '/api/scientific/adaptive/' + sessionId + '/package/' + pkgSha + '/zip',
    provenance_summary: {original_inputs: ['e09.h5ad'], derived_artifacts: ['figures/f.png']},
  }] : [],
});

const path = '/api/scientific/adaptive/' + sessionId;
const calls = [];
const navigated = [];
const controller = WorkbenchInvestigations.mountAdaptivePanel({
  host: container,
  onNavigate: tab => navigated.push(tab),
  request: async (route, body) => {
    calls.push([route, body]);
    if (route === '/api/approve') {
      planState.status = 'approved';
      planState.approved = true;
      planState.approval = {actor_id: 'operator', surface: 'studio'};
      planState.can_approve = false;
      return {status: 'approved'};
    }
    if (route === path + '/plugin-execute') {
      planState.status = 'queued';
      planState.can_approve = false;
      planState.can_run = false;
      planState.run_id = runId;
      return {session_id: sessionId, plan_id: planId, run_id: runId, status: 'queued'};
    }
    return makeView();
  },
});

// 1. handoffView stays on workflows while plan awaits review.
assert.equal(WorkbenchStudio.handoffView('workflows', makeView()), 'workflows');

// 2. Project read-only disables actions cleanly.
const joinedText = node => textIn(node).join(' ');
await controller.select(sessionId, {initialView: makeView(), readOnly: true, projectReadOnly: true});
assert.equal(legacyCalls.length, 0);
assert.ok(!findButton(container, 'Approve and run'));
assert.ok(!findButton(container, 'Approve only'));
assert.ok(joinedText(container).includes('read-only'));

// 3. Studio results viewer (readOnly: true, projectReadOnly: false) SHOWS one-click approval!
await controller.select(sessionId, {initialView: makeView(), readOnly: true, projectReadOnly: false});
assert.equal(legacyCalls.length, 0);
assert.ok(joinedText(container).includes('hello motor markers'));
assert.ok(joinedText(container).includes(planSha));
const scriptPre = walk(container).find(n => n.tagName === 'pre' && n.attrs.role === 'region');
assert.ok(scriptPre && scriptPre.tabIndex === 0);
assert.ok(findButton(container, 'Approve and run'));
const approveOnly = findButton(container, 'Approve only');
assert.ok(approveOnly);

// 4. Approve only posts to /api/approve and transitions UI to "Run approved plan".
await approveOnly.onclick();
assert.deepEqual(calls[0], ['/api/approve', {
  session_id: sessionId, plan_id: planId, plan_sha256: planSha,
  rationale: 'Approved frozen plan in Companion Studio',
}]);
const runApproved = findButton(container, 'Run approved plan');
assert.ok(runApproved);

// 5. Clicking "Run approved plan" launches via /plugin-execute and starts polling.
await runApproved.onclick();
assert.deepEqual(calls[2], [path + '/plugin-execute', {
  plan_id: planId, plan_sha256: planSha, allow_data_execution: true,
}]);
assert.equal(pendingTimers.size, 1);

// 6. Poll transitions to completed run receipt with figure + Plotly + package.
const figUrl = `/api/scientific/adaptive/${sessionId}/control-plane/figure/${runId}/${figSha}.png`;
const plotlyUrl = `/api/scientific/adaptive/${sessionId}/receipt-plot/${runId}/0/${'8'.repeat(64)}/plotly`;
planState.status = 'completed';
planState.receipt = {
  run_id: runId, status: 'completed',
  receipt_sha256: rcptSha, replay_bundle_sha256: replaySha,
  claim_tier: 'L1_execution_verified', probability_bounds_status: 'verified',
  metrics: {genes_evaluated: 3},
  summary_tables: [{
    caption: 'Expression Summary Plot',
    columns: ['Gene', 'Mean expression'],
    rows: [['Mnx1', 4.2], ['Isl1', 3.1]],
  }],
  outputs: {figure: {artifact_id: '2'.repeat(32), kind: 'figure', format: 'png', sha256: figSha, size_bytes: 120}},
  figures: [{
    title: 'Expression Summary Plot',
    sha256: figSha,
    sidecar_sha256: '9'.repeat(64),
    download_path: figUrl,
    plotly_path: plotlyUrl,
    table_index: 0,
    epistemic_status: 'exploratory',
    evidence_level: 'L1',
    table: {caption: 'Expression Summary Plot', columns: ['Gene', 'Mean expression'], rows: [['Mnx1', 4.2]]},
  }],
  plotly_paths: {'0': plotlyUrl},
  limitations: ['Exploratory output'],
  clinical_release_allowed: false,
};
await pendingTimers.get(tick)();
assert.equal(pendingTimers.size, 0);
assert.equal(legacyCalls.length, 0);
assert.ok(joinedText(container).includes(runId));
assert.ok(findButton(container, 'View figures'));
findButton(container, 'View figures').onclick();
assert.deepEqual(navigated, ['figures']);

// 7. Render Figures tab: Plotly iframe + fallback PNG + expandable Host-rendered PNG + dedup!
const completedView = makeView();
const fetchedArtifacts = [];
WorkbenchStudio.renderSession(container, 'figures', completedView, {
  allowPlotly: true,
  plotlyFrame: route => route + '?theme=light',
  artifact: async route => { fetchedArtifacts.push(route); return new Blob(['png']); },
});
const iframes = walk(container).filter(n => n.tagName === 'iframe');
assert.equal(iframes.length, 1);
assert.equal(iframes[0].src, plotlyUrl + '?theme=light');
assert.ok(joinedText(container).includes('Host-rendered figure (PNG)'));
assert.ok(joinedText(container).includes('clinical_release_allowed = false'));
// Fallback when allowPlotly is false renders verified PNG directly.
WorkbenchStudio.renderSession(container, 'figures', completedView, {
  allowPlotly: false,
  artifact: async route => { fetchedArtifacts.push(route); return new Blob(['png']); },
});
await flush();
assert.deepEqual(fetchedArtifacts, [figUrl]);
assert.equal(walk(container).filter(n => n.tagName === 'img').length, 1);

// 8. Render Code tab: uses submit_reviewed_run (NOT execute_reviewed_plan) + shows Tier 2 script!
WorkbenchStudio.renderSession(container, 'code', completedView, {});
const codeText = joinedText(container);
assert.ok(codeText.includes('submit_reviewed_run'));
assert.ok(!codeText.includes('execute_reviewed_plan'));
assert.ok(codeText.includes('hello motor markers'));

// 9. Render Evidence tab: shows package, receipt, and verified output artifacts!
WorkbenchStudio.renderSession(container, 'evidence', completedView, {});
const evText = joinedText(container);
assert.ok(evText.includes('Verified Research Packages'));
assert.ok(evText.includes('Tool execution receipts'));
assert.ok(evText.includes('Verified output artifacts'));
"""
    )
