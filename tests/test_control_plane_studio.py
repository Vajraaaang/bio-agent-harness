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
from devbench.engine.workflow_operations import OperationBlocked
from devbench.mcp.context import ControlPlane
from devbench.mcp.server import dispatch
from devbench.platform.control_plane_studio import control_plane_adaptive_view
from devbench.platform.plugin_jobs import JobStore, canonical, digest
from devbench.platform.public_exploration_batch import launch_batch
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
    host_rendered: bool = False,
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
        "columns": ["Gene", "mean_expression" if host_rendered else "Mean expression"],
        "rows": [["Mnx1", 4.2], ["Isl1", 3.1], ["Chat", 2.7]],
    }
    if host_rendered:
        sidecar.update(
            {
                "axis_labels": {"x": "Gene", "y": "Mean expression"},
                "transformations": ["log1p"],
                "sample_count": 3,
                "donor_count": 3,
                "clinical_release_allowed": False,
            }
        )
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
        fig_detail = (
            {"kind": "figure", "host_rendered": True}
            if host_rendered
            else {"kind": "figure"}
        )
        store_artifact(db, sid, fig_ref, png_path, classification, fig_detail, producer=run_id)
        store_artifact(db, sid, side_ref, sidecar_path, classification, {"kind": "plot_sidecar"}, producer=run_id)
        ctx._enroll_source(db, sid, fig_ref, classification, parents=parent_shas)
        ctx._enroll_source(db, sid, side_ref, classification, parents=parent_shas)

        outputs = {
            "figure": fig_ref,
            "plot_sidecar": side_ref,
        }
        if host_rendered:
            report_doc = {
                "plot": {
                    "status": "rendered",
                    "clinical_release_allowed": False,
                    "plot_state": {"render_verified": True},
                    "image_sha256": png_sha,
                    "data_sha256": sidecar_sha,
                    "source_table_sha256": sidecar_sha,
                }
            }
            report_bytes = json.dumps(report_doc).encode("utf-8")
            report_path = out_dir / "figure_render_report.json"
            report_path.write_bytes(report_bytes)
            report_sha = hashlib.sha256(report_bytes).hexdigest()
            report_ref = {
                "artifact_id": "4" * 32,
                "kind": "table",
                "format": "json",
                "representation_class": "derived_summary",
                "claim_tier": "L1_execution_verified",
                "sha256": report_sha,
                "size_bytes": len(report_bytes),
            }
            store_artifact(
                db,
                sid,
                report_ref,
                report_path,
                classification,
                {"kind": "table", "host_rendered": True},
                producer=run_id,
            )
            ctx._enroll_source(db, sid, report_ref, classification, parents=parent_shas)
            outputs["figure_render_report"] = report_ref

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
            "outputs": outputs,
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


@pytest.mark.parametrize("restriction", ["private", "confirmatory"])
def test_public_batch_excludes_private_and_confirmatory(
    workspace_tmp_path, restriction
):
    ctx, workspace, inputs = _new_control(workspace_tmp_path)
    admitted = _admit_csv(ctx, inputs)
    sid = admitted["session_id"]
    keys = ("session_id", "plan_id", "plan_sha256")
    frozen = [_freeze_tier2(ctx, admitted) for _ in range(2)]
    plans = [{k: p[k] for k in keys} for p in frozen]
    request = {**_audit_plan(admitted), "epistemic_purpose": "confirmatory"}
    confirm = _ok(ctx, "freeze_analysis_plan", request)
    with ctx.authority.daemon_transaction() as db:
        db.execute(
            "UPDATE mcp_sessions SET epistemic_state='E5' WHERE session_id=?", (sid,)
        )
    app = SimpleNamespace(
        workspace=workspace, offline_only=True, allow_data_execution=True
    )
    view = control_plane_adaptive_view(app, sid)["control_plane"]
    assert view["public_exploration_batch"] == plans
    selected = [plans[0], {k: confirm[k] for k in keys}]
    if restriction == "private":
        with ctx.authority.daemon_transaction() as db:
            db.execute(
                "UPDATE mcp_sessions SET classification='private' WHERE session_id=?",
                (sid,),
            )
        selected = plans
    with pytest.raises(OperationBlocked):
        launch_batch(
            app, sid, {"plans": selected, "allow_data_execution": True},
            actor_id="operator", auth_method="local_os_user",
        )
    assert all(ctx.authority.plan_approval(**p) is None for p in selected)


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
            assert (fig["figure_index"], fig["figure_port"]) == (0, "figure")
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
            from devbench.platform.workbench_receipt_plots import sidecar_plotly_figure

            sidecar = json.loads(run_info["sidecar_path"].read_bytes())
            plot = sidecar_plotly_figure(sidecar)
            plot_url = (
                f"/api/scientific/adaptive/{sid}/receipt-plot/"
                f"{run_info['run_id']}/0/{digest(plot)}/plotly"
            )
            assert call(port, plot_url)[0] == 403
            protected = dispatch(ctx, "get_run_receipt", {
                "session_id": sid, "run_id": run_info["run_id"],
                "include_figure_preview": True, "figure_port": "figure",
            })
            assert protected.isError
            assert protected.structuredContent["category"] == (
                "private_data_local_studio_only"
            )
            assert "figure_preview" not in protected.structuredContent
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
                control_plane_figure_png,
                control_plane_receipt_plotly,
            )

            offline_app.evidence_delivery = SimpleNamespace(context_id="external")
            with pytest.raises(PermissionError):
                control_plane_adaptive_view(offline_app, sid)
            with pytest.raises(PermissionError):
                control_plane_figure_png(
                    offline_app, sid, run_info["run_id"], fig["sha256"]
                )
            with pytest.raises(PermissionError):
                control_plane_receipt_plotly(
                    offline_app, sid, run_info["run_id"], 0, digest(plot)
                )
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
    host_rendered: true,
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
assert.ok(!joinedText(container).includes('clinical_release_allowed = false'));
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

// 10. Same-session re-select with fresh initialView updates Workflows panel,
// failed runs say "Error:" (not "Blocked:"), flagged holds say "Flagged review hold:",
// and oversized PNGs still render interactive Plotly + limit notice.
const updatedView = makeView();
updatedView.open_review_holds = [{hold_id: 'h1', status: 'flagged', scope: ['scientific_review', 'aim-1']}];
updatedView.control_plane.plans = [{
  ...planState, status: 'failed', blocker: null, error: 'worker_failed_ValueError',
  can_approve: false, can_run: false, receipt: null,
}];
await controller.select(sessionId, {initialView: updatedView, readOnly: true, projectReadOnly: false});
const failText = joinedText(container);
assert.ok(failText.includes('Flagged review hold: scientific_review'));
assert.ok(failText.includes('Error: worker failed ValueError'));
assert.ok(!failText.includes('Blocked: worker failed ValueError'));

const oversizedView = makeView();
oversizedView.plugin_session.runs[0].figures = [{
  ...oversizedView.plugin_session.runs[0].figures[0],
  download_path: null,
  png_oversized: true,
}];
WorkbenchStudio.renderSession(container, 'figures', oversizedView, {
  allowPlotly: false,
});
const overText = joinedText(container);
assert.ok(overText.includes('8 MiB inline preview limit'));
assert.ok(!overText.includes('Figure SHA-256'));
"""
    )


def test_confirmatory_gate1_and_blocked_basis_and_held_runs(workspace_tmp_path):
    from devbench.daemon.auth import local_actor
    from devbench.mcp import approval

    ctx, workspace, inputs = _new_control(workspace_tmp_path)
    admitted = _admit_csv(ctx, inputs, filename="confirmatory.csv")
    sid = admitted["session_id"]

    # 1. Confirmatory plan without Gate 1 critic review -> blocked from running, approvable.
    req = _audit_plan(admitted)
    req["epistemic_purpose"] = "confirmatory"
    frozen = _ok(ctx, "freeze_analysis_plan", req)
    pid, psha = frozen["plan_id"], frozen["plan_sha256"]

    # 2. Second plan with unmet depends_on -> blocked (awaiting_information).
    req_dep = _audit_plan(admitted)
    req_dep["depends_on"] = [{"plan_id": pid, "plan_sha256": psha}]
    dep_frozen = _ok(ctx, "freeze_analysis_plan", req_dep)
    dep_pid = dep_frozen["plan_id"]

    # 3. Record a flagged review hold on the session + corrupt extra row in mcp_frozen_plans.
    with ctx.authority.daemon_transaction() as db:
        db.execute(
            "INSERT INTO mcp_holds (session_id, hold_id, status, body) VALUES (?,?,?,?)",
            (
                sid,
                "hold-" + "f" * 32,
                "flagged",
                json.dumps({"kind": "scientific_review", "plan_id": pid}),
            ),
        )
        db.execute(
            "INSERT INTO mcp_frozen_plans (session_id, plan_id, plan_sha256, plan_json, execution_lane) "
            "VALUES (?,?,?,?,?)",
            (sid, "9" * 32, "9" * 64, "{not-valid-json", "tier1_curated"),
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
            status, body, _ = call(port, f"/api/scientific/adaptive/{sid}")
            assert status == 200, body
            view = json.loads(body)
            # Corrupt plan row skipped cleanly; flagged hold surfaced.
            assert any(
                h["hold_id"] == "hold-" + "f" * 32 and h["status"] == "flagged"
                for h in view["open_review_holds"]
            )
            plans_by_id = {p["plan_id"]: p for p in view["control_plane"]["plans"]}
            assert "9" * 32 not in plans_by_id
            assert plans_by_id[dep_pid]["status"] == "blocked"
            assert plans_by_id[dep_pid]["blocker"] == "awaiting_information"
            assert plans_by_id[dep_pid]["can_approve"] is False
            assert plans_by_id[dep_pid]["can_run"] is False

            # Confirmatory plan missing Gate 1: blocker set, can_run False, can_approve True.
            cp = plans_by_id[pid]
            assert cp["status"] == "awaiting_review"
            assert cp["blocker"] == "outcome_blind_critic_required"
            assert cp["can_run"] is False
            assert cp["can_approve"] is True

            # Record Gate 1 by SAME actor as local_actor -> STILL blocked from running as local_actor!
            jobs = JobStore(workspace)
            plan_obj = jobs.plan(sid, pid)
            subj_sha = digest(approval.gate1_subject(plan_obj))
            approval.record_gate1(
                jobs,
                {"session_id": sid, "plan_id": pid, "plan_sha256": psha},
                reviewer=local_actor(),
                subject_sha256=subj_sha,
                status="passed",
                rationale="Same actor review",
                offline=True,
            )
            # Clear the unrelated flagged hold so only Gate 1 actor separation applies.
            with ctx.authority.daemon_transaction() as db:
                db.execute("UPDATE mcp_holds SET status='passed' WHERE session_id=?", (sid,))
            status, body, _ = call(port, f"/api/scientific/adaptive/{sid}")
            cp_same = {p["plan_id"]: p for p in json.loads(body)["control_plane"]["plans"]}[pid]
            assert cp_same["blocker"] == "outcome_blind_critic_required"
            assert cp_same["can_run"] is False

            # Record Gate 1 PASSED by an independent reviewer -> unblocked BEFORE approval!
            approval.record_gate1(
                jobs,
                {"session_id": sid, "plan_id": pid, "plan_sha256": psha},
                reviewer="independent-critic-reviewer",
                subject_sha256=subj_sha,
                status="passed",
                rationale="Independent outcome-blind verification passed",
                offline=True,
            )
            status, body, _ = call(port, f"/api/scientific/adaptive/{sid}")
            cp_ok = {p["plan_id"]: p for p in json.loads(body)["control_plane"]["plans"]}[pid]
            assert cp_ok["status"] == "awaiting_review"
            assert cp_ok["blocker"] is None
            assert cp_ok["can_approve"] is True
            assert cp_ok["can_run"] is True

            # Policy-held run (awaiting_approval) remains approvable in Studio.
            with ctx.authority.daemon_transaction() as db:
                now = time.time()
                db.execute(
                    """INSERT INTO scientific_daemon_runs (
                        run_id, session_id, plan_id, plan_sha256, profile, pool,
                        memory_mb, deadline_sec, status, cleanup_state,
                        started_at, updated_at, error_text, stage_json
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                    (
                        "7" * 32,
                        sid,
                        pid,
                        psha,
                        "standard",
                        "cpu",
                        1024,
                        300,
                        "awaiting_approval",
                        "confirmed",
                        now,
                        now,
                        "explicit_plan_approval_required",
                        "{}",
                    ),
                )
            status, body, _ = call(port, f"/api/scientific/adaptive/{sid}")
            cp_held = {p["plan_id"]: p for p in json.loads(body)["control_plane"]["plans"]}[pid]
            assert cp_held["status"] == "awaiting_approval"
            assert cp_held["can_approve"] is True
            assert cp_held["can_run"] is True
    finally:
        app.close()


def test_v2_package_blocks_symlink_escape_cross_session_and_embargoed_inputs(
    workspace_tmp_path,
):
    import shutil

    ctx_a, ws_a, inputs_a = _new_control(workspace_tmp_path / "a")
    admitted_a = _admit_csv(ctx_a, inputs_a, filename="cohort_a.csv")
    sid_a = admitted_a["session_id"]
    input_sha = admitted_a["artifact"]["sha256"]
    frozen_a = _ok(ctx_a, "freeze_analysis_plan", _audit_plan(admitted_a))
    _insert_completed_run(ctx_a, ws_a, sid_a, frozen_a["plan_id"], frozen_a["plan_sha256"])
    root_sha = _create_verified_v2_package(ctx_a, sid_a)

    # First verify valid v2 package exposes non-empty original_inputs and adaptive_root_sha256.
    app_a = WorkbenchService(
        ws_a, [inputs_a], enable_scientific=True, offline_only=True, allow_data_execution=False
    )
    try:
        with _serve(app_a) as port:
            status, body, _ = call(port, f"/api/scientific/adaptive/{sid_a}")
            assert status == 200
            pkgs = json.loads(body)["packages"]
            assert len(pkgs) == 1
            prov = pkgs[0]["provenance_summary"]
            assert len(prov["original_inputs"]) >= 1
            assert prov["adaptive_root_sha256"] is not None

            # Embargo the admitted input -> v2 package disappears and zip route returns 403!
            with ctx_a.authority.daemon_transaction() as db:
                state = {"sha256": input_sha}
                ctx_a.authority._append_execution_record(
                    db,
                    sid_a,
                    {
                        "kind": "execution_event",
                        "record_id": f"embargo-{input_sha}",
                        "event": "protected_artifact",
                        "state": state,
                        "state_sha256": digest(state),
                    },
                )
            status, body, _ = call(port, f"/api/scientific/adaptive/{sid_a}")
            assert status == 200
            assert json.loads(body)["packages"] == []
            assert call(port, f"/api/scientific/adaptive/{sid_a}/package/{root_sha}/zip")[0] == 403
    finally:
        app_a.close()

    # Session B: test (1) symlink escape on research-packages root -> 403,
    # and (2) cross-session package copy (wrong lineage_id) -> hidden & 404.
    ctx_b, ws_b, inputs_b = _new_control(workspace_tmp_path / "b")
    admitted_b = _admit_csv(ctx_b, inputs_b, filename="cohort_b.csv")
    sid_b = admitted_b["session_id"]
    outside = workspace_tmp_path / "outside_packages"
    (outside / sid_b).mkdir(parents=True)
    shutil.copytree(ws_a / "research-packages" / sid_a / root_sha, outside / sid_b / root_sha)

    app_b = WorkbenchService(
        ws_b, [inputs_b], enable_scientific=True, offline_only=True, allow_data_execution=False
    )
    try:
        os.symlink(outside, ws_b / "research-packages")
        with _serve(app_b) as port:
            assert call(port, f"/api/scientific/adaptive/{sid_b}/package/{root_sha}/zip")[0] == 403
            status, body, _ = call(port, f"/api/scientific/adaptive/{sid_b}")
            assert status == 200
            assert json.loads(body)["packages"] == []

            # Replace symlink with real directory holding session A's package under session B.
            os.unlink(ws_b / "research-packages")
            (ws_b / "research-packages" / sid_b).mkdir(parents=True)
            shutil.copytree(
                ws_a / "research-packages" / sid_a / root_sha,
                ws_b / "research-packages" / sid_b / root_sha,
            )
            assert call(port, f"/api/scientific/adaptive/{sid_b}/package/{root_sha}/zip")[0] == 404
            status, body, _ = call(port, f"/api/scientific/adaptive/{sid_b}")
            assert status == 200
            assert json.loads(body)["packages"] == []
    finally:
        app_b.close()


def test_mismatched_figure_caption_and_missing_run_files_and_real_supervisor_submit(
    workspace_tmp_path, monkeypatch
):
    from devbench.daemon.supervisor import Supervisor
    from devbench.platform.control_plane_studio import (
        _match_sidecar_to_tables,
        _run_plot_figures,
    )

    # 1. Mismatched figure title vs summary table does NOT hijack PNG or drop table.
    tables = [
        {
            "caption": "QC retention by group",
            "columns": ["Group", "Input", "Retained"],
            "rows": [["ctrl", 100, 92], ["stim", 100, 88]],
        }
    ]
    figs = [
        {
            "artifact": {"artifact_id": "f1", "format": "png", "sha256": "a" * 64, "size_bytes": 100},
            "sidecar": {"artifact_id": "s1", "format": "json", "sha256": "b" * 64, "size_bytes": 100},
            "sidecar_doc": {"title": "Custom Tier 2 UMAP"},
        }
    ]
    fig_to_table, _ = _match_sidecar_to_tables(tables, figs)
    assert fig_to_table == {}
    slots, fig_to_slot, _ = _run_plot_figures(
        {"summary_tables": tables, "replay_bundle_sha256": "c" * 64}, figs
    )
    assert len(slots) == 2
    assert slots[0][0] is not None  # Summary table keeps its own chart.
    assert fig_to_slot == {0: 1}
    assert slots[1][0] is None  # Custom PNG falls back to host-rendered PNG.

    # 2. Missing run directory on disk returns 409 (OperationBlocked), not 400.
    ctx, workspace, inputs = _new_control(workspace_tmp_path / "live")
    admitted = _admit_csv(ctx, inputs, filename="live.csv")
    sid = admitted["session_id"]
    frozen1 = _freeze_tier2(ctx, admitted, objective="Completed then deleted")
    run_info = _insert_completed_run(
        ctx, workspace, sid, frozen1["plan_id"], frozen1["plan_sha256"], run_id="8" * 32
    )
    run_info["png_path"].unlink()

    # 3. Second pending Tier 2 plan launched through REAL Supervisor.submit (no worker spawn).
    frozen2 = _freeze_tier2(ctx, admitted, objective="Launch via real Supervisor")
    pid2, psha2 = frozen2["plan_id"], frozen2["plan_sha256"]

    monkeypatch.setattr("devbench.mcp.planning.require_runtime_pins", lambda *a, **kw: None)
    sup = Supervisor(workspace, offline_only=True, allow_external_input_files=False)
    # Register supervisor locally without running background worker loop so queued row stays inspectable.
    from devbench.daemon import supervisor as sup_mod

    with sup_mod._LOCAL_LOCK:
        sup_mod._LOCAL[workspace] = sup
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
            fig_url = (
                f"/api/scientific/adaptive/{sid}/control-plane/figure/"
                f"{run_info['run_id']}/{run_info['png_sha256']}.png"
            )
            assert call(port, fig_url)[0] == 409

            status, body, _ = call(
                port,
                f"/api/scientific/adaptive/{sid}/plugin-execute",
                body={
                    "plan_id": pid2,
                    "plan_sha256": psha2,
                    "allow_data_execution": True,
                },
                origin=origin,
            )
            assert status == 202, body
            launched = json.loads(body)
            assert launched["plan_id"] == pid2
            assert launched["status"] == "queued"

            # Adaptive view now projects the queued run from scientific_daemon_runs!
            status, body, _ = call(port, f"/api/scientific/adaptive/{sid}")
            assert status == 200
            plans = {p["plan_id"]: p for p in json.loads(body)["control_plane"]["plans"]}
            assert plans[pid2]["status"] == "queued"
            assert plans[pid2]["run_id"] == launched["run_id"]
            assert plans[pid2]["approved"] is True
    finally:
        app.close()
        with sup_mod._LOCAL_LOCK:
            if sup_mod._LOCAL.get(workspace) is sup:
                sup_mod._LOCAL.pop(workspace, None)


def test_package_report_sections_figure_route_and_sidecar_title(workspace_tmp_path):
    ctx, workspace, inputs = _new_control(workspace_tmp_path)
    admitted = _admit_csv(ctx, inputs)
    sid = admitted["session_id"]
    frozen = _freeze_tier2(ctx, admitted, objective="Compare motor markers across stages")
    run_info = _insert_completed_run(
        ctx,
        workspace,
        sid,
        frozen["plan_id"],
        frozen["plan_sha256"],
        run_id="6" * 32,
        host_rendered=True,
    )
    proposed = _ok(
        ctx,
        "manage_research_aim",
        {
            "action": "propose_aim",
            "session_id": sid,
            "expected_revision": ctx.session(sid)["revision"],
            "definition": {
                "aim_id": "motor-markers",
                "kind": "exploratory",
                "question": "How do motor markers vary across stages?",
                "estimand": "Stage marker profile",
            },
        },
    )
    bad = dispatch(
        ctx,
        "manage_research_aim",
        {
            "action": "build_research_package",
            "session_id": sid,
            "expected_revision": proposed["revision"],
            "spec": {
                "question": "How do motor markers vary across stages?",
                "outcome": "partial",
                "report_sections": [
                    {
                        "title": "Unverified ref",
                        "figure_refs": [
                            {
                                "run_id": run_info["run_id"],
                                "image_sha256": "0" * 64,
                                "data_sha256": run_info["sidecar_sha256"],
                            }
                        ],
                    }
                ],
            },
        },
    )
    assert bad.isError
    pkg = _ok(
        ctx,
        "manage_research_aim",
        {
            "action": "build_research_package",
            "session_id": sid,
            "expected_revision": proposed["revision"],
            "spec": {
                "question": "How do motor markers vary across stages?",
                "outcome": "partial",
                "report_sections": [
                    {
                        "title": "Marker summary & <2 ppm checks",
                        "figure_refs": [
                            {
                                "run_id": run_info["run_id"],
                                "image_sha256": run_info["png_sha256"],
                                "data_sha256": run_info["sidecar_sha256"],
                            }
                        ],
                    }
                ],
            },
        },
    )
    root_sha = pkg["package_root_sha256"]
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
            packages = json.loads(body)["packages"]
            assert len(packages) == 1
            assert packages[0]["claim_tier"] == "L1_execution_verified"
            orig_inputs = packages[0]["provenance_summary"]["original_inputs"]
            assert orig_inputs and orig_inputs[0]["name"] == "counts.csv"
            sections = packages[0]["report_sections"]
            assert len(sections) == 1
            assert sections[0]["title"] == "Marker summary & <2 ppm checks"
            fig = sections[0]["figures"][0]
            assert fig["title"] == "Expression Summary Plot"
            expected_path = (
                f"/api/scientific/adaptive/{sid}/package/{root_sha}/figure/"
                f"{run_info['png_sha256']}/{run_info['sidecar_sha256']}.png"
            )
            assert fig["download_path"] == expected_path
            status, png_bytes, content_type = call(port, expected_path)
            assert status == 200
            assert content_type.startswith("image/png")
            assert hashlib.sha256(png_bytes).hexdigest() == run_info["png_sha256"]
    finally:
        app.close()


def test_frontend_report_first_overview_markdown_citations_and_quiet_custody():
    _run(
        r"""
const sessionId = 'a'.repeat(32);
const runId = 'b'.repeat(32);
const planId = 'c'.repeat(32);
const planSha = 'd'.repeat(64);
const imgSha = 'e'.repeat(64);
const sideSha = 'f'.repeat(64);
const pkgSha = '1'.repeat(64);
const rcptSha = '2'.repeat(64);
const aidOne = `a-${'1'.repeat(64)}`;
const aidTwo = `a-${'2'.repeat(64)}`;
const figRoute = `/api/scientific/adaptive/${sessionId}/package/${pkgSha}/figure/${imgSha}/${sideSha}.png`;
const makeView = () => ({
  session_id: sessionId,
  mode: 'adaptive/1',
  status: 'available',
  plugin_linked: true,
  control_plane_session: true,
  revision: 9,
  classification: 'public',
  epistemic_state: 'DONE',
  open_review_holds: [],
  graph: {entries: []},
  plugin_session: {
    objective: 'Characterize motor-neuron maturation',
    dataset_label: 'e09.h5ad',
    plans: [{plan_id: planId, plan_sha256: planSha, operation: 'tier2_exploratory_code', inputs: [{name: 'e09.h5ad'}]}],
    runs: [{
      run_id: runId, plan_id: planId, plan_sha256: planSha, status: 'completed',
      operation: 'tier2_exploratory_code', receipt_sha256: rcptSha,
      metrics: {cells_retained: 4200},
      summary_tables: [{caption: 'Subtype breakdown', columns: ['Subtype', 'Cells'], rows: [['MN1', 1200]]}],
      figures: [{title: 'Subtype panel', sha256: imgSha, sidecar_sha256: sideSha, download_path: `/api/scientific/adaptive/${sessionId}/control-plane/figure/${runId}/${imgSha}.png`}],
    }],
  },
  control_plane: {
    session_id: sessionId,
    classification: 'public',
    epistemic_state: 'DONE',
    private: false,
    can_execute: true,
    can_approve: true,
    inputs: [],
    aims: [],
    plans: [{
      plan_id: planId, plan_sha256: planSha, status: 'completed',
      operation: 'tier2_exploratory_code',
      objective: 'Decompose motor-neuron subtypes across E9.5-E11.5',
      execution_lane: 'tier2_exploratory', epistemic_purpose: 'exploratory',
      branch_id: 'main',
      receipt: {
        run_id: runId, status: 'completed', receipt_sha256: rcptSha,
        claim_tier: 'L1_execution_verified',
        probability_bounds_status: 'not_evaluated',
        metrics: {cells_retained: 4200},
        summary_tables: [{caption: 'Subtype breakdown', columns: ['Subtype', 'Cells'], rows: [['MN1', 1200]]}],
        figures: [{title: 'Subtype panel', sha256: imgSha, sidecar_sha256: sideSha}],
        outputs: {}, limitations: ['Exploratory only'],
      },
    }],
  },
  packages: [{
    package_id: pkgSha, root_sha256: pkgSha, outcome: 'completed',
    summary_md: [
      '# RNA-seq thesis research package',
      '',
      '## What data do I have?',
      '',
      `- Observed. table ${aidOne} in csv format, 128 bytes (current).`,
      `- Observed. table ${aidTwo} in h5ad format, 4096 bytes (current).`,
      '',
      '## What happened?',
      '',
      'The [versioned methods](methods.md) describe **Mnx1** and *Isl1* (`L1_execution_verified`).',
      'Escaped text: L1\\_execution\\_verified, A &amp; B &lt; 2, literal \\*not italic\\*.',
      '',
      '| Subtype | Count |',
      '| --- | --- |',
      '| MN1 | 1200 |',
      '',
      '1. First finding',
      '2. Second finding',
      '',
      '### Subtype &amp; maturation',
      '',
      '- [Verified figure](figures/figure-01.png) and [numeric sidecar](figures/figure-01.json). Scientific assessment is preliminary\\_exploratory.',
      '',
      '## References',
      '- Legacy markdown reference',
    ].join('\n'),
    report_sections: [{
      title: 'Subtype & maturation',
      figures: [{
        run_id: runId,
        image: 'figures/figure-01.png',
        numeric_sidecar: 'figures/figure-01.json',
        image_sha256: imgSha,
        data_sha256: sideSha,
        title: 'Subtype composition panel',
        download_path: figRoute,
      }],
    }],
    citation_note: 'Citation custody is recorded. Semantic entailment remains unverified.',
    references: [
      {title: 'Valid DOI study', year: 2022, doi: '10.1000/a(b)', pmid: '12345', url: 'https://doi.org/10.1000/a%28b%29'},
      {title: 'Valid PMID study', year: 2021, doi: null, pmid: '67890', url: 'https://pubmed.ncbi.nlm.nih.gov/67890/'},
      {title: 'Bad scheme', doi: '10.1000/x', url: 'http://doi.org/10.1000/x'},
      {title: 'Bad host', doi: '10.1000/x', url: 'https://evil.example/10.1000/x'},
      {title: 'Bad port', doi: '10.1000/x', url: 'https://doi.org:8443/10.1000/x'},
      {title: 'Bad query', doi: '10.1000/x', url: 'https://doi.org/10.1000/x?a=1'},
      {title: 'Bad traversal', doi: '10.1000/../evil', url: 'https://doi.org/10.1000/%2e%2e/evil'},
      {title: 'Bad mismatch', doi: '10.1000/other', url: 'https://doi.org/10.1000/x'},
      {title: 'Bad pmid', pmid: '67890', url: 'https://pubmed.ncbi.nlm.nih.gov/99999/'},
    ],
  }],
});

// 1. Report-first Overview ordering + Markdown rendering + paired figure + strict citations.
const fetched = [];
WorkbenchStudio.renderSession(container, 'overview', makeView(), {
  artifact: async route => { fetched.push(route); return new Blob(['png']); },
});
await flush();
const topTags = container.children.map(n => n.tagName);
const topHeadings = container.children.map(n => textIn(n)[0] || '');
assert.equal(topHeadings[0], 'Research summary');
assert.equal(topHeadings[1], 'References');
assert.equal(topTags[2], 'details');
assert.ok(textIn(container.children[2]).includes('Latest run summary'));
const overviewText = textIn(container).join(' ');
assert.ok(overviewText.includes('L1_execution_verified'));
assert.ok(!overviewText.includes('L1\\_execution\\_verified'));
assert.ok(overviewText.includes('A & B < 2'));
assert.ok(overviewText.includes('literal *not italic*'));
assert.ok(!overviewText.includes('[versioned methods](methods.md)'));
assert.ok(overviewText.includes('preliminary_exploratory'));
assert.ok(!overviewText.includes('preliminary\\_exploratory'));
assert.ok(overviewText.includes('Subtype composition panel'));
assert.ok(walk(container).some(n => n.tagName === 'strong' && textIn(n).join('') === 'Mnx1'));
assert.ok(walk(container).some(n => n.tagName === 'em' && textIn(n).join('') === 'Isl1'));
assert.ok(walk(container).some(n => n.tagName === 'ol' && textIn(n).join(' ').includes('First finding')));
assert.ok(walk(container).some(n => n.tagName === 'table' && textIn(n).join(' ').includes('MN1')));
const topLevelMarkdown = container.children[0].children.filter(n => n.className === 'studio-markdown');
assert.ok(!topLevelMarkdown.some(n => textIn(n).join(' ').includes(aidOne)));
assert.ok(!overviewText.includes('Data inventory & artifact IDs'));
assert.ok(!overviewText.includes(aidOne));
assert.ok(!overviewText.includes(aidTwo));
assert.ok(overviewText.includes('Input provenance digests are available in the Evidence tab.'));
assert.deepEqual(fetched, [figRoute]);
const links = walk(container).filter(n => n.tagName === 'a');
assert.equal(links.length, 2);
assert.equal(links[0].href, 'https://doi.org/10.1000/a%28b%29');
assert.equal(links[1].href, 'https://pubmed.ncbi.nlm.nih.gov/67890/');

// 2. Quiet custody on Plan & Run workflow cards.
container.replaceChildren();
WorkbenchStudio.controlPlaneWorkflow(container, makeView(), {});
const h3s = walk(container).filter(n => n.tagName === 'h3').map(n => textIn(n).join(''));
assert.ok(h3s.includes('Decompose motor-neuron subtypes across E9.5-E11.5'));
assert.ok(!h3s.some(t => t.includes('Tier2 exploratory code')));
const wfText = textIn(container).join(' ');
assert.ok(wfText.includes('Completed'));
assert.ok(wfText.includes('Verification & receipt custody'));
assert.ok(!wfText.includes('not evaluated'));
"""
    )


def test_public_plotly_routes_work_when_online_while_private_stays_blocked(
    workspace_tmp_path,
):
    from devbench.platform.workbench_receipt_plots import sidecar_plotly_figure

    ctx, workspace, inputs = _new_control(workspace_tmp_path)
    admitted = _admit_csv(ctx, inputs)
    sid = admitted["session_id"]
    frozen = _freeze_tier2(
        ctx, admitted, objective="Compare motor markers across stages"
    )
    run_info = _insert_completed_run(
        ctx,
        workspace,
        sid,
        frozen["plan_id"],
        frozen["plan_sha256"],
        run_id="7" * 32,
        host_rendered=True,
    )
    frozen_fail = _freeze_tier2(
        ctx,
        admitted,
        objective="Failed preliminary probe",
        source_code="print('failed probe')\n",
    )
    with ctx.authority.daemon_transaction() as db:
        now = time.time()
        db.execute(
            """INSERT INTO scientific_daemon_runs (
                run_id, session_id, plan_id, plan_sha256, profile, pool, memory_mb,
                deadline_sec, status, pid, create_time, generation, cleanup_state,
                stage_json, receipt_json, error_text, started_at, updated_at, finished_at
            ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
            (
                "9" * 32,
                sid,
                frozen_fail["plan_id"],
                frozen_fail["plan_sha256"],
                "exploratory",
                "cpu",
                1024,
                300.0,
                "failed",
                None,
                None,
                "daemon-1",
                "confirmed",
                json.dumps(
                    {
                        "failure_diagnostics": {
                            "error_code": "script_execution_failed",
                            "summary": "Python script exited with code 1: ValueError: Out of range float values are not JSON compliant: nan",
                            "remediation": "Inspect failure_diagnostics.stderr_tail, fix assumptions.",
                        }
                    }
                ),
                None,
                "worker_failed",
                now - 2.0,
                now,
                now,
            ),
        )
        from devbench.mcp.receipts import _seal, _terminal_receipt

        fail_row = db.execute(
            "SELECT * FROM scientific_daemon_runs WHERE run_id=? AND session_id=?",
            ("9" * 32, sid),
        ).fetchone()
        _seal(ctx.authority, db, _terminal_receipt(fail_row, "tier2_exploratory"))
    proposed = _ok(
        ctx,
        "manage_research_aim",
        {
            "action": "propose_aim",
            "session_id": sid,
            "expected_revision": ctx.session(sid)["revision"],
            "definition": {
                "aim_id": "motor-markers",
                "kind": "exploratory",
                "question": "How do motor markers vary across E9.5-E11.5?",
                "estimand": "Stage marker profile",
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
            "spec": {
                "question": "How do motor markers vary across E9.5-E11.5?",
                "outcome": "partial",
                "report_sections": [
                    {
                        "title": "Marker summary",
                        "figure_refs": [
                            {
                                "run_id": run_info["run_id"],
                                "image_sha256": run_info["png_sha256"],
                                "data_sha256": run_info["sidecar_sha256"],
                            }
                        ],
                    }
                ],
            },
        },
    )
    pkg_dir = (
        workspace / "research-packages" / sid / pkg["package_root_sha256"]
    )
    findings = json.loads((pkg_dir / "results/research_findings.json").read_text())
    assert "The run produced no accepted scientific output." not in findings["limitations"]
    assert not any("Out of range float values" in item for item in findings["limitations"])
    assert any(m["rationale"] for m in findings["methods"])

    # Serve public workspace with offline_only=False (e.g., public workspace + literature provider enabled)
    app = WorkbenchService(
        workspace,
        [inputs],
        enable_scientific=True,
        offline_only=False,
        allow_data_execution=False,
    )
    try:
        with _serve(app) as port:
            status, body, _ = call(port, f"/api/scientific/adaptive/{sid}")
            assert status == 200
            view = json.loads(body)
            assert view["plugin_session"]["objective"] == "How do motor markers vary across E9.5-E11.5?"
            assert view["packages"][0]["aim_outcomes"][0]["question"] == "How do motor markers vary across E9.5-E11.5?"
            ok_run = next(
                r for r in view["plugin_session"]["runs"] if r["run_id"] == run_info["run_id"]
            )
            run_fig = ok_run["figures"][0]
            assert run_fig["plotly_path"]
            pkg_fig = view["packages"][0]["report_sections"][0]["figures"][0]
            assert pkg_fig["plotly_path"]
            assert pkg_fig["table"]["rows"]

            st_run, html_run, _ = call(port, run_fig["plotly_path"])
            assert st_run == 200
            assert b"Plotly" in html_run and b"toImage" in html_run

            st_pkg, html_pkg, _ = call(port, pkg_fig["plotly_path"])
            assert st_pkg == 200
            assert b"Plotly" in html_pkg
    finally:
        app.close()

    # Private session remains strictly blocked when offline_only=False.
    priv_root = workspace_tmp_path / "private"
    priv_root.mkdir(parents=True, exist_ok=True)
    priv_ctx, priv_workspace, priv_inputs = _new_control(priv_root)
    priv_path = priv_inputs / "patient_private_panel.csv"
    priv_path.write_text("gene_id,p1,p2,p3\nG_PRIV,101,102,103\n", encoding="utf-8")
    priv_admitted = _ok(
        priv_ctx, "register_investigation_input", _admission(priv_path, "private")
    )
    priv_sid = priv_admitted["session_id"]
    priv_frozen = _freeze_tier2(
        priv_ctx, priv_admitted, objective="PRIVATE_PLOTLY_GUARD"
    )
    priv_run = _insert_completed_run(
        priv_ctx,
        priv_workspace,
        priv_sid,
        priv_frozen["plan_id"],
        priv_frozen["plan_sha256"],
        run_id="8" * 32,
        classification="private",
        host_rendered=True,
    )
    priv_plot = sidecar_plotly_figure(json.loads(priv_run["sidecar_path"].read_bytes()))
    priv_plot_url = (
        f"/api/scientific/adaptive/{priv_sid}/receipt-plot/"
        f"{priv_run['run_id']}/0/{digest(priv_plot)}/plotly"
    )
    priv_app = WorkbenchService(
        priv_workspace,
        [priv_inputs],
        enable_scientific=True,
        offline_only=False,
        allow_data_execution=False,
    )
    try:
        with _serve(priv_app) as port:
            assert call(port, f"/api/scientific/adaptive/{priv_sid}")[0] == 403
            assert call(port, priv_plot_url)[0] == 403
    finally:
        priv_app.close()


def test_host_rendered_figure_reports_pending_not_unavailable(workspace_tmp_path):
    from devbench.mcp.kernel_figures import emit_kernel_figure_artifacts

    result_path = workspace_tmp_path / "result.json"
    result_path.write_bytes(
        json.dumps({"rows": [{"group": "E9.5", "value": 1.2}, {"group": "E11.5", "value": 4.5}]}).encode("utf-8")
    )
    sidecar_path = workspace_tmp_path / "plot_sidecar.json"
    sidecar_path.write_bytes(
        json.dumps(
            {
                "schema_version": "devbench.plot-sidecar/1",
                "title": "Marker panel",
                "chart_type": "bar",
                "epistemic_status": "exploratory",
                "evidence_level": "L1",
                "columns": ["group", "value"],
                "rows": [["E9.5", 1.2], ["E11.5", 4.5]],
                "axis_labels": {"x": "Stage", "y": "Value"},
                "transformations": ["identity"],
                "sample_count": 2,
                "donor_count": 2,
                "clinical_release_allowed": False,
            }
        ).encode("utf-8")
    )
    updated, _ = emit_kernel_figure_artifacts(
        "tier2_exploratory",
        workspace_tmp_path,
        {
            "result": {
                "path": result_path,
                "kind": "table",
                "format": "json",
                "representation_class": "derived_summary",
            },
            "plot_sidecar": {
                "path": sidecar_path,
                "kind": "plot_sidecar",
                "format": "json",
                "representation_class": "derived_summary",
            },
        },
        run_id="r" * 32,
    )
    report = json.loads(Path(updated["render_report"]["path"]).read_text())
    assert report["plot"]["plot_state"]["render_verified"] is True
    assert report["plot"]["plot_state"]["scientific_assessment"] == "pending"


def test_frontend_cleans_legacy_package_slop_and_renders_interactive_tables():
    _run(
        r"""
globalThis.setTimeout = () => 1;
globalThis.clearTimeout = () => {};
const sessionId = 'a'.repeat(32);
const runOk = 'b'.repeat(32);
const runFail = 'c'.repeat(32);
const pkgSha = '1'.repeat(64);
const imgSha = 'e'.repeat(64);
const sideSha = 'f'.repeat(64);
const plotlyPkgRoute = `/api/scientific/adaptive/${sessionId}/package/${pkgSha}/figure/${imgSha}/${sideSha}/plotly`;
const aid = `a-${'7'.repeat(64)}`;
const rows24 = Array.from({length: 24}, (_, i) => [`Panel ${i < 12 ? 1 : 2}`, `G${i}`, i * 0.123456]);
const view = {
  session_id: sessionId,
  mode: 'adaptive/1',
  status: 'available',
  plugin_linked: true,
  control_plane_session: true,
  revision: 12,
  classification: 'public',
  epistemic_state: 'DONE',
  plugin_session: {
    objective: 'Main question',
    dataset_label: 'e09.h5ad',
    plans: [
      {plan_id: '1'.repeat(32), plan_sha256: '2'.repeat(64), operation: 'tier2_exploratory_code', design_summary: {parameters: {seed: 20261202}}},
      {plan_id: '3'.repeat(32), plan_sha256: '4'.repeat(64), operation: 'tier2_exploratory_code', design_summary: {parameters: {seed: 20261202}}},
    ],
    runs: [
      {
        run_id: runOk, plan_id: '1'.repeat(32), plan_sha256: '2'.repeat(64), status: 'completed',
        operation: 'tier2_exploratory_code', receipt_sha256: '5'.repeat(64),
        summary_tables: [{caption: 'Leading patterns', columns: ['facet', 'gene', 'value'], rows: rows24, total_rows: 24}],
        figures: [{title: 'Leading patterns', sha256: imgSha, sidecar_sha256: sideSha, plotly_path: `/api/scientific/adaptive/${sessionId}/receipt-plot/${runOk}/0/${'6'.repeat(64)}/plotly`}],
      },
      {
        run_id: runFail, plan_id: '3'.repeat(32), plan_sha256: '4'.repeat(64), status: 'failed',
        operation: 'tier2_exploratory_code',
        failure_diagnostics: {summary: 'Python script exited with code 1: ValueError: Out of range float values are not JSON compliant: nan'},
        limitations: ['The run produced no accepted scientific output.'],
      },
    ],
  },
  control_plane: {
    session_id: sessionId,
    classification: 'public',
    epistemic_state: 'DONE',
    private: false,
    inputs: [{name: 'e09.h5ad', format: 'h5ad', kind: 'input', observations: 5000, features: 20000, sha256: '7'.repeat(64)}],
    aims: [{aim_id: 'aim-main', status: 'outcome_recorded', question: 'Main question', epistemic_state: 'DONE', claim_tier: 'L1_execution_verified'}],
    plans: [
      {
        plan_id: '3'.repeat(32), plan_sha256: '4'.repeat(64), status: 'failed', operation: 'tier2_exploratory_code',
        objective: 'Initial failed probe', error: 'script_execution_failed',
        failure_diagnostics: {summary: 'ValueError: nan'},
        exploratory_code: {language: 'python', script_sha256: 'a'.repeat(64), source_code: 'raise ValueError("nan")\n'},
      },
      {
        plan_id: '8'.repeat(32), plan_sha256: '9'.repeat(64), status: 'completed', operation: 'tier2_exploratory_code',
        objective: 'Compute downstream sensitivity checks', execution_lane: 'tier2_exploratory',
        exploratory_code: {language: 'python', script_sha256: 'b'.repeat(64), source_code: 'print("step 2 sensitivity")\n'},
        receipt: {run_id: 'd'.repeat(32), status: 'completed', receipt_sha256: 'c'.repeat(64), outputs: {}},
      },
      {
        plan_id: '1'.repeat(32), plan_sha256: '2'.repeat(64), status: 'completed', operation: 'tier2_exploratory_code',
        objective: 'Decompose subtypes across stages', execution_lane: 'tier2_exploratory',
        kernel: {parameters: {seed: 20261202}},
        exploratory_code: {language: 'python', script_sha256: 'e'.repeat(64), source_code: 'print("step 1 decompose")\n'},
        receipt: {run_id: runOk, status: 'completed', receipt_sha256: '5'.repeat(64), outputs: {}},
      },
    ],
  },
  packages: [{
    package_id: pkgSha, root_sha256: pkgSha, outcome: 'completed',
    claim_tier: 'L1_execution_verified',
    methods_md: '# Versioned methods\nUse `--tier-b-owner` for approval replay.',
    replay_script: 'from devbench.analysis.thesis_replay import main\nmain()\n',
    provenance_summary: {
      original_inputs: [{artifact_id: aid, name: 'e09.h5ad', file_kind: 'expression', classification: 'public', sha256: '7'.repeat(64)}],
      runtime: ['sha256:' + '6'.repeat(64)],
      derived_artifacts: ['figures/figure-01.png'],
    },
    aim_outcomes: [{
      aim_id: 'aim-main',
      question: 'Main question',
      estimand: 'Stage-stratified marker positivity across E9.5-E11.5',
      status: 'provisional_exploratory',
      claim_tier: 'L1_execution_verified',
      rationale: 'Cholinergic markers rose strongly between E9.5 and E11.5 across comparable states.',
      uncertainty: 'Captures are nested within embryonic stage and embryos are unrecorded.',
      competing_explanations: [{explanation: 'Stage composition shift', discriminating_check: 'Within-state comparison'}],
    }],
    summary_md: [
      '# RNA-seq thesis research package',
      '## What data do I have?',
      `- Observed. expression\\_matrix ${aid} in h5ad format, 2232964761 bytes (current).`,
      '## What question am I investigating?',
      'Main question',
      '- aim-main. Main question',
      '## Which methods are appropriate, and why?',
      'The [versioned methods](methods.md) describe the recorded procedures.',
      '- Compare matched technical strata.',
      '## What happened?',
      '- Cholinergic markers rose strongly between E9.5 and E11.5 across comparable states.',
      '- Aim aim-main recorded provisional\\_exploratory.',
      '  Cholinergic markers rose strongly between E9.5 and E11.5 across comparable states.',
      `- plugin-${runFail} recorded failed. daemon\\_run\\_failed`,
      '### Leading patterns',
      `- [Verified figure](figures/figure-01.png) and [numeric sidecar](figures/figure-01.json). Scientific assessment is unavailable.`,
      '## What can I conclude, and what remains uncertain?',
      'The investigation recorded completed. Its highest supported evidence tier is L1\\_execution\\_verified.',
      '- The run produced no accepted scientific output.',
      '- Python script exited with code 1: ValueError: Out of range float values are not JSON compliant: nan',
      '- Inspect failure_diagnostics.stderr_tail, fix assumptions.',
      'Clinical release is held.',
    ].join('\n'),
    report_sections: [{
      title: 'Leading patterns',
      figures: [{
        run_id: runOk, image: 'figures/figure-01.png', numeric_sidecar: 'figures/figure-01.json',
        image_sha256: imgSha, data_sha256: sideSha, title: 'Leading patterns',
        download_path: `/api/scientific/adaptive/${sessionId}/package/${pkgSha}/figure/${imgSha}/${sideSha}.png`,
        plotly_path: plotlyPkgRoute,
        table: {caption: 'Leading patterns', columns: ['facet', 'gene', 'value'], rows: rows24, total_rows: 24},
      }],
    }],
  }],
};

WorkbenchStudio.renderSession(container, 'overview', view, {allowPlotly: true, plotlyFrame: p => p + '?theme=dark'});
const iframes = walk(container).filter(n => n.tagName === 'iframe');
assert.equal(iframes.length, 1);
assert.equal(iframes[0].src, plotlyPkgRoute + '?theme=dark');
const ovText = textIn(container).join(' ');
assert.ok(!ovText.includes('Scientific assessment is unavailable'));
assert.ok(!ovText.includes('Out of range float values'));
assert.ok(!ovText.includes('The run produced no accepted scientific output'));
assert.ok(!ovText.includes('daemon_run_failed'));
assert.ok(!ovText.includes('provisional_exploratory'));
assert.ok(!ovText.includes('Data inventory & artifact IDs'));
assert.ok(!ovText.includes(aid));
assert.ok(!ovText.includes('describe the recorded procedures.'));
assert.ok(!ovText.includes('Aims and competing explanations'));
assert.ok(!ovText.includes('Gate 1'));
assert.ok(ovText.includes('2.08 GB') || ovText.includes('2.23 GB'));
assert.ok(ovText.includes('Data & Design'));
assert.ok(ovText.includes('Print / Save PDF'));
assert.ok(ovText.includes('Expand'));
assert.ok(ovText.includes('Download PNG'));
assert.ok(!walk(container).some(n => n.tagName === 'button' && textIn(n).join('').startsWith('Receipt ·')));
assert.ok(ovText.includes('Key biological conclusions'));
assert.ok(ovText.includes('Captures are nested within embryonic stage'));
assert.ok(ovText.includes('Exploratory (L1 of 4)'));
assert.ok(ovText.includes('prespecified confirmatory analysis'));
const tierLegend = walk(container).find(n => n.tagName === 'details' && textIn(n).join(' ').includes('About evidence levels (L1–L4)'));
assert.ok(tierLegend && !tierLegend.open);
// Duplicated finding paragraph appears only once
assert.equal(ovText.split('Cholinergic markers rose strongly between E9.5 and E11.5').length - 1, 1);

// Findings: 24 rows, searchable/sortable + Download CSV & Download TSV, NO failed attempts disclosure
WorkbenchStudio.renderSession(container, 'findings', view, {});
const fText = textIn(container).join(' ');
assert.ok(fText.includes('24 rows'));
assert.ok(fText.includes('Download CSV'));
assert.ok(fText.includes('Download TSV'));
assert.ok(!fText.includes('Failed attempts and diagnostics'));
assert.ok(!fText.includes('ValueError'));

// Workflows: completed visible, exact seed without 20,261,200 rounding, failed collapsed by default
WorkbenchStudio.controlPlaneWorkflow(container, view, {});
const wText = textIn(container).join(' ');
assert.ok(wText.includes('20261202'));
assert.ok(!wText.includes('20,261,200'));
const failDisclosure = walk(container).find(n => n.tagName === 'details' && textIn(n).join(' ').includes('Failed attempts & diagnostics (1)'));
assert.ok(failDisclosure && !failDisclosure.open);

// Figures: no Figure SHA-256 button on figure cards
WorkbenchStudio.renderSession(container, 'figures', view, {allowPlotly: true, plotlyFrame: p => p + '?theme=dark'});
const figTabText = textIn(container).join(' ');
assert.ok(!figTabText.includes('Figure SHA-256'));
assert.ok(figTabText.includes('Expand'));

// Code: chronological Analysis scripts, Script SHA-256 moved into collapsed Execution metadata & hashes
WorkbenchStudio.renderSession(container, 'code', view, {});
const cText = textIn(container).join(' ');
assert.ok(cText.includes('Analysis scripts'));
assert.ok(!cText.includes('Recorded executions'));
assert.ok(!cText.includes('Frozen plans'));
assert.ok(!cText.includes('Download replay script'));
const step1Card = walk(container).find(n => n.tagName === 'details' && textIn(n).join(' ').includes('Step 1: Decompose subtypes across stages'));
assert.ok(step1Card);
const step1Toolbars = walk(step1Card).filter(n => n.className === 'studio-result-actions');
const mainScriptToolbar = step1Toolbars[0];
assert.ok(mainScriptToolbar);
assert.ok(textIn(mainScriptToolbar).join(' ').includes('Copy script'));
assert.ok(textIn(mainScriptToolbar).join(' ').includes('Download script'));
assert.ok(!textIn(mainScriptToolbar).join(' ').includes('Script SHA-256'));
const step1MetaDisclosure = walk(step1Card).find(n => n !== step1Card && n.tagName === 'details' && textIn(n).join(' ').includes('Execution metadata & hashes'));
assert.ok(step1MetaDisclosure && !step1MetaDisclosure.open);
assert.ok(textIn(step1MetaDisclosure).join(' ').includes('Script SHA-256'));
const step1Pos = cText.indexOf('Step 1: Decompose subtypes across stages');
const step2Pos = cText.indexOf('Step 2: Compute downstream sensitivity checks');
assert.ok(step1Pos >= 0 && step2Pos > step1Pos);
assert.ok(cText.includes('submit_reviewed_run'));
assert.ok(cText.includes('--expected-root ' + pkgSha));
const failedCodeDisclosure = walk(container).find(n => n.tagName === 'details' && textIn(n).join(' ').includes('Failed script attempts (1)'));
assert.ok(failedCodeDisclosure && !failedCodeDisclosure.open);
const replayEnvDisclosure = walk(container).find(n => n.tagName === 'details' && textIn(n).join(' ').includes('Package replay & runtime environment'));
assert.ok(replayEnvDisclosure && !replayEnvDisclosure.open);

// Evidence: real input filename (not a-<hash>), SHA-256 explanation note, collapsed replay CLI
WorkbenchStudio.renderSession(container, 'evidence', view, {});
const origTable = walk(container).find(n => n.tagName === 'table' && n.attrs['aria-label'] === 'Original inputs');
assert.ok(origTable && textIn(origTable).includes('e09.h5ad') && !textIn(origTable).includes(aid));
const replayDisclosure = walk(container).find(n => n.tagName === 'details' && textIn(n).join(' ').includes('Replay CLI & raw methods.md'));
assert.ok(replayDisclosure && !replayDisclosure.open);
"""
    )

