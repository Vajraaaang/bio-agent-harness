"""End-to-end evidence through the daemon, stdio MCP, Docker and real Chromium."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from PIL import Image, ImageChops, ImageStat

from devbench.analysis.thesis_replay import replay_thesis_package
from devbench.daemon import auth
from devbench.mcp.approval import AUTO_METHOD
from devbench.mcp.schemas import PAYLOAD_BYTES
from devbench.platform.plugin_jobs import JobStore
from devbench.platform.plugin_jobs import digest as receipt_digest
from devbench.platform.workbench_ui import WorkbenchService
from tests.test_control_plane_studio import _serve
from tests.test_research_daemon import (
    _admission,
    _audit_plan,
    _cli,
    _rpc,
    _stdio_transport,
    _stop_when_idle,
    _tool,
)
from tests.test_scientific_workspace_http import call

from .chained_rna_fixture import (
    MARKER_CHARTS,
    QC_CHARTS,
    markers,
    program,
    qc,
    write_cohort,
)

pytestmark = pytest.mark.wal


def _unavailable(reason):
    if os.environ.get("DEVBENCH_REQUIRE_LIVE_RNA") == "1":
        pytest.fail(reason)
    pytest.skip(reason)


def _playwright_python():
    explicit = os.environ.get("DEVBENCH_PLAYWRIGHT_PYTHON")
    for candidate in (
        [explicit] if explicit else [sys.executable, "/opt/anaconda3/bin/python3"]
    ):
        python = shutil.which(candidate)
        if (
            python
            and subprocess.run(
                [python, "-c", "import playwright.sync_api"],
                capture_output=True,
                timeout=10,
            ).returncode
            == 0
        ):
            return python
    _unavailable("Install Playwright and Chromium or set DEVBENCH_PLAYWRIGHT_PYTHON.")


def _binding(ref):
    return {key: ref[key] for key in ("artifact_id", "sha256")}


def _identity(frozen):
    return {key: frozen[key] for key in ("session_id", "plan_id", "plan_sha256")}


async def _execute(client, plan):
    frozen = await _tool(client, "freeze_analysis_plan", plan)
    assert frozen["approval_required"] == "policy_check_at_submission"
    identity = _identity(frozen)
    queued = await _tool(client, "submit_reviewed_run", identity)
    run = {"session_id": frozen["session_id"], "run_id": queued["run_id"]}
    async with asyncio.timeout(180):
        while True:
            status = await _tool(client, "get_run_status", run)
            if status["status"] not in {"queued", "running"}:
                break
            await asyncio.sleep(0.25)
    assert status["status"] == "completed", status
    receipt = await _tool(client, "get_run_receipt", run)
    assert receipt["claim_tier"] == "L1_execution_verified"
    assert receipt["clinical_release_allowed"] is False
    assert receipt["probability_bounds_status"] == "not_evaluated"
    assert receipt["execution_lane"] == "tier2_exploratory"
    return frozen, receipt


async def _read_figures(client, receipt, names):
    run = {key: receipt[key] for key in ("session_id", "run_id")}
    refs = receipt["outputs"]
    pairs = receipt["figure_artifacts"]
    assert len(pairs) == len(names)
    images = {}
    for name in names:
        port = f"{name}_figure"
        sha = refs[port]["sha256"]
        side = refs[f"{name}_sidecar"]
        index = next(
            i for i, pair in enumerate(pairs) if pair["artifact"]["sha256"] == sha
        )
        assert pairs[index]["sidecar"]["sha256"] == side["sha256"]
        # Both selectors address the same sealed figure after MCP payload fitting.
        previews = []
        for selector in [{"figure_index": index}, {"figure_port": port}]:
            packet = await _rpc(
                client,
                "tools/call",
                {
                    "name": "get_run_receipt",
                    "arguments": {**run, **selector, "include_figure_preview": True},
                },
            )
            assert not packet.get("isError"), packet["structuredContent"]
            wire = json.dumps(packet, separators=(",", ":")).encode()
            assert len(wire) <= PAYLOAD_BYTES
            doc = packet["structuredContent"]
            assert (doc["figure_preview_index"], doc["figure_preview_port"]) == (
                index,
                port,
            )
            assert doc["figure_count"] == len(names)
            prefix, raw = doc["figure_preview"].split(",", 1)
            assert prefix == "data:image/png;base64"
            assert [
                (item["mimeType"], item["data"])
                for item in packet["content"]
                if item["type"] == "image"
            ] == [("image/png", raw)]
            previews.append(base64.b64decode(raw, validate=True))
        assert previews[0] == previews[1]
        rows = await _tool(
            client,
            "query_artifact_table",
            {
                "session_id": run["session_id"],
                "artifact_id": side["artifact_id"],
                "artifact_sha256": side["sha256"],
                "table_slot": "plot_sidecar",
            },
        )
        assert rows["returned_rows"] == rows["total_matching_rows"] > 0
        assert not {"p_value", "q_value"} & set(rows["columns"])
        images[sha] = (name, side["sha256"], previews[0], rows["rows"])
    assert len({v[2] for v in images.values()}) == len(names)
    return images


def _pixel_digest(image):
    # Read native-resolution scanlines across the entire host chart.
    digest = hashlib.sha256()
    for i in range(1, 13):
        y = image.height * i // 13
        row = image.crop((0, y, image.width, y + 1)).convert("RGBA")
        digest.update(row.tobytes())
    return digest.hexdigest()


def _verify_package(package, images):
    manifest = json.loads((package / "provenance_manifest.json").read_text())
    assert manifest["unavailable_figures"] == []
    assert len(manifest["figures"]) == len(images)
    assert {f["image_sha256"] for f in manifest["figures"]} == set(images)
    browser_figures = {}
    for figure in manifest["figures"]:
        name, side_hash, preview, rows = images[figure["image_sha256"]]
        side_bytes = (package / figure["numeric_sidecar"]).read_bytes()
        assert (
            hashlib.sha256(side_bytes).hexdigest() == side_hash == figure["data_sha256"]
        )
        side = json.loads(side_bytes)
        assert side["rows"] == rows
        png = (package / figure["image"]).read_bytes()
        assert hashlib.sha256(png).hexdigest() == figure["image_sha256"]
        with (
            Image.open(io.BytesIO(preview)) as small,
            Image.open(io.BytesIO(png)) as full,
        ):
            assert small.format == full.format == "PNG"
            assert max(ImageStat.Stat(small.convert("RGB")).stddev) > 5
            # A fitted thumbnail already has integer-rounded dimensions.
            aspect = full.width / full.height
            assert abs(small.height - small.width / aspect) <= 1
            expected = full.convert("RGB").resize(
                small.size, Image.Resampling.LANCZOS, reducing_gap=2.0
            )
            diff = ImageChops.difference(expected, small.convert("RGB"))
            assert max(ImageStat.Stat(diff).mean) < 4, f"Preview differs from {name}"
            pixel_digest = _pixel_digest(full)
        browser_figures[side["title"]] = {
            "name": name,
            "sha256": figure["image_sha256"],
            "bytes": len(png),
            "pixel_digest": pixel_digest,
        }
    assert len(browser_figures) == len(images)
    return browser_figures


async def _manual_gates(client, inputs, image):
    # Separate registrations keep the deliberate private taint out of the public study.
    synthetic = inputs / "confirmatory.csv"
    synthetic.write_text("gene,s1,s2\nA,1,3\nB,2,4\n")
    public = await _tool(client, "register_investigation_input", _admission(synthetic))
    plan = _audit_plan(public)
    plan["epistemic_purpose"] = "confirmatory"
    frozen = await _tool(client, "freeze_analysis_plan", plan)
    assert frozen["approval_required"] == "codex_native"
    refused = await _tool(
        client, "submit_reviewed_run", _identity(frozen), expect_error=True
    )
    assert refused["category"] == "awaiting_review"

    path = inputs / "offline_sentinel.csv"
    path.write_text("gene,s1,s2\nA,4,1\nB,5,3\n")
    private = await _tool(
        client, "register_investigation_input", _admission(path, "private")
    )
    assert private["private_tainted"] and private["artifact"] is None
    assert "offline_sentinel" not in json.dumps(private)
    plan = _audit_plan(private)
    del plan["kernel"]
    plan.update(
        objective="Offline sentinel exploration",
        plan_kind="tier2_exploratory_code",
        epistemic_purpose="exploratory",
        exploratory_code={
            "source_code": "print('fixture')\n",
            "base_image_id": image,
            "language": "python",
            "expected_outputs": [],
        },
    )
    protected = await _tool(client, "freeze_analysis_plan", plan)
    assert protected["status"] == "local_studio_only"
    assert protected["approval_required"] == "local_studio_or_cli"
    refused = await _tool(
        client, "submit_reviewed_run", _identity(protected), expect_error=True
    )
    assert refused["category"] == "private_data_local_studio_only"
    assert "offline_sentinel" not in json.dumps(refused)
    return _identity(frozen), _identity(protected)


async def _investigate(client, inputs):
    methods = await _tool(
        client,
        "list_kernels_and_methods",
        {
            "lane": "tier2_exploratory",
            "kernel_limit": 1,
        },
    )
    image = next(
        (
            r["image_id"]
            for r in methods["tier2_base_images"]
            if r["runtime_ready"]
            and r["language"] == "python"
            and "anndata" in r["packages_summary"]
        ),
        None,
    )
    if image is None:
        _unavailable("A local pinned scientific Docker image with AnnData is required.")
    cohort = inputs / "cohort.h5ad"
    write_cohort(cohort)
    req = _admission(cohort, "public")
    req.update(
        representation_class="size_factor_normalized",
        provenance_declaration={
            "source": "Publicly shareable synthetic software fixture",
            "count_provenance": "Synthetic normalized values",
            "origin": "user_declaration",
        },
    )
    inventory = await _tool(
        client,
        "inspect_inputs",
        {
            "inputs": [
                {k: v for k, v in req["input"].items() if k != "investigation_role"}
            ]
        },
    )
    assert inventory["inputs"][0]["axes"]["observations"] == 15
    admitted = await _tool(client, "register_investigation_input", req)
    sid = admitted["session_id"]

    async def manage(action, **fields):
        state = await _tool(
            client,
            "list_investigation_state",
            {
                "session_id": sid,
                "artifact_limit": 1,
            },
        )
        return await _tool(
            client,
            "manage_research_aim",
            {
                "session_id": sid,
                "action": action,
                "expected_revision": state["revision"],
                **fields,
            },
        )

    aim = "markers-after-qc"
    question = "Do stage-associated Chat shifts persist within retained cell types?"
    await manage(
        "propose_aim",
        definition={
            "aim_id": aim,
            "kind": "exploratory",
            "question": question,
            "estimand": "Marker means by stage in retained motor cells and precursors",
            "input_sha256s": [admitted["artifact"]["sha256"]],
        },
    )
    await manage(
        "approve_aim", aim_id=aim, rationale="Freeze the synthetic fixture question"
    )
    answer = await _tool(
        client,
        "check_answerability",
        {
            "session_id": sid,
            "artifact_ids": [admitted["artifact"]["artifact_id"]],
            "question_text": question,
            "requested_scope": "exploratory",
            "axis_b_class": "B1",
            "assay": "single_cell_rna_seq",
            "entry_point": "annotated_object",
        },
    )
    assert answer["epistemic_state"] == "E2"
    assert (
        answer["assessment"]["p_value"] is None
        and answer["assessment"]["q_value"] is None
    )
    plan = {
        "session_id": sid,
        "branch_id": "primary",
        "epistemic_purpose": "exploratory",
        "aim_id": aim,
        "plan_kind": "tier2_exploratory_code",
    }
    first, qc_receipt = await _execute(
        client,
        {
            **plan,
            "objective": "Describe composition after mitochondrial QC",
            "input_bindings": {"cohort": _binding(admitted["artifact"])},
            "exploratory_code": program(qc, image),
        },
    )
    filtered = qc_receipt["outputs"]["filtered"]
    images = await _read_figures(client, qc_receipt, QC_CHARTS)
    assert filtered["format"] == "h5ad"
    assert filtered["representation_class"] == "size_factor_normalized"
    assert filtered["sha256"] != admitted["artifact"]["sha256"]
    obs = await _tool(
        client,
        "query_artifact_table",
        {
            "session_id": sid,
            "artifact_id": filtered["artifact_id"],
            "artifact_sha256": filtered["sha256"],
            "table_slot": "obs",
            "columns": ["stage", "cell_type"],
        },
    )
    assert obs["total_matching_rows"] == 12
    assert obs["rows"].count(["early", "motor"]) == 3
    await manage(
        "fork_branch",
        branch_id="cell-type-check",
        branch_kind="sensitivity",
        parent_branch_id="primary",
        aim_id=aim,
    )
    second, marker_receipt = await _execute(
        client,
        {
            **plan,
            "objective": "Trace marker shifts and test their sensitivity to cell type",
            "branch_id": "cell-type-check",
            "epistemic_purpose": "sensitivity_probe",
            "input_bindings": {
                "filtered": _binding(filtered),
                "counts": _binding(qc_receipt["outputs"]["stage_counts"]),
                "mix": _binding(qc_receipt["outputs"]["composition_sidecar"]),
            },
            "depends_on": [{k: first[k] for k in ("plan_id", "plan_sha256")}],
            "exploratory_code": program(markers, image),
        },
    )
    images.update(await _read_figures(client, marker_receipt, MARKER_CHARTS))
    dot = marker_receipt["outputs"]["dot_sidecar"]
    chat = await _tool(
        client,
        "query_artifact_table",
        {
            "session_id": sid,
            "artifact_id": dot["artifact_id"],
            "artifact_sha256": dot["sha256"],
            "table_slot": "plot_sidecar",
            "filters": [{"column": "gene", "op": "eq", "value": "Chat"}],
        },
    )
    assert chat["rows"] == [
        ["Chat", "early", 0, 0],
        ["Chat", "middle", 0.75, 0.875],
        ["Chat", "late", 0.75, 1.75],
    ]
    table = marker_receipt["outputs"]["stratified"]
    strata = await _tool(
        client,
        "query_artifact_table",
        {
            "session_id": sid,
            "artifact_id": table["artifact_id"],
            "artifact_sha256": table["sha256"],
            "filters": [{"column": "cell_type", "op": "eq", "value": "motor"}],
        },
    )
    assert strata["rows"] == [
        ["early", "motor", 0],
        ["middle", "motor", 1],
        ["late", "motor", 2],
    ]
    state = await _tool(
        client, "list_investigation_state", {"session_id": sid, "artifact_limit": 1}
    )
    assert state["epistemic_aim_states"][0]["aim"]["epistemic_state"] == "E3"
    evidence = [
        {
            "step_id": "plugin-" + r["plan_id"],
            "receipt_sha256": r.get("execution_receipt_sha256") or receipt_digest(r),
            "artifact_sha256": r["outputs"][port]["sha256"],
        }
        for r, port in [
            (qc_receipt, "composition_sidecar"),
            (marker_receipt, "dot_sidecar"),
            (marker_receipt, "stratified"),
        ]
    ]
    await manage(
        "record_outcome",
        aim_id=aim,
        outcome={
            "status": "provisional_exploratory",
            "evidence": evidence,
            "rationale": (
                "Mean normalized Chat rose from 0 to 1.75 overall and from 0 to 2 "
                "within retained motor cells."
            ),
            "uncertainty": "The synthetic study has no independent biological units.",
        },
    )
    state = await _tool(
        client, "list_investigation_state", {"session_id": sid, "artifact_limit": 1}
    )
    assert state["epistemic_aim_states"][0]["aim"]["epistemic_state"] == "E6"
    package = await manage(
        "build_research_package",
        spec={
            "title": "Stage composition and marker profiles after filtering",
        },
    )
    held = await _manual_gates(client, inputs, image)
    return (
        package["package_root_sha256"],
        admitted,
        images,
        [first, second],
        [qc_receipt, marker_receipt],
        held,
    )


def test_daemon_studio_chained_rna(workspace_tmp_path):
    python = _playwright_python()
    root = workspace_tmp_path
    inputs, workspace = root / "inputs", root / "workspace"
    inputs.mkdir(mode=0o700)
    workspace.mkdir(mode=0o700)
    plugin = root / "devharness"
    configure = (
        Path(__file__).resolve().parents[2]
        / "integrations/codex/devharness/scripts/configure.py"
    )
    subprocess.run(
        [
            sys.executable,
            str(configure),
            "--python",
            sys.executable,
            "--input-root",
            str(inputs),
            "--workspace",
            str(workspace),
            "--output",
            str(plugin),
            "--catalog-images",
            "--auto-approve-tier2-public",
        ],
        check=True,
        capture_output=True,
        timeout=30,
    )
    binding = json.loads((plugin / "mcp.json").read_bytes())["mcpServers"]["devharness"]
    launch = [str(plugin / binding["command"]), *binding["args"]]
    try:
        daemon = json.loads(
            _cli(
                "daemon",
                "start",
                "--offline-only",
                "--auto-approve-tier2-public",
                "--workspace",
                workspace,
                "--input-root",
                inputs,
            ).stdout
        )
        assert daemon["offline_only"]

        async def run():
            with (root / "stdio.log").open("wb") as stderr:
                async with _stdio_transport(
                    launch, stderr, cwd=plugin, env={**os.environ, **binding["env"]}
                ) as client:
                    return await _investigate(client, inputs)

        digest, admitted, images, plans, receipts, (confirmatory, private) = (
            asyncio.run(run())
        )
        sid = admitted["session_id"]
        authority = JobStore(workspace).authority
        for plan in plans:
            grant = authority.plan_approval(**_identity(plan))
            assert (
                grant["surface"] == "daemon_policy"
                and grant["auth_method"] == AUTO_METHOD
            )
        for held in (confirmatory, private):
            assert authority.plan_approval(**held) is None
            assert (
                authority.daemon_read(
                    lambda db, plan_id=held["plan_id"]: db.execute(
                        "SELECT COUNT(*) FROM scientific_daemon_runs WHERE plan_id=?",
                        (plan_id,),
                    ).fetchone()[0]
                )
                == 0
            )
        package = workspace / "research-packages" / sid / digest
        figures = _verify_package(package, images)
        hydration = root / "hydration"
        hydration.mkdir(mode=0o700)
        shutil.copyfile(
            inputs / "cohort.h5ad", hydration / admitted["artifact"]["sha256"]
        )
        replay = replay_thesis_package(
            package,
            digest,
            output=root / "replay",
            input_root=hydration,
            allow_data_execution=True,
            exploratory_owner=workspace,
        )
        assert replay["mcp_steps"] == {
            "run-" + r["run_id"]: {
                "mode": "exact_match_same_arch",
                "outputs": {port: ref["sha256"] for port, ref in r["outputs"].items()},
            }
            for r in receipts
        }
        payload = {
            "origin": daemon["http_url"].rstrip("/"),
            "token": auth.read_token(workspace),
            "sid": sid,
            "private": private,
            "confirmatory": confirmatory,
            "figures": figures,
        }
        browser = subprocess.run(
            [python, str(Path(__file__).with_name("chained_rna_browser.py"))],
            input=json.dumps(payload),
            capture_output=True,
            text=True,
            timeout=300,
        )
        assert browser.returncode == 0, browser.stderr
        assert json.loads(browser.stdout) == {
            "layouts": 4,
            "figures_per_layout": len(figures),
        }

        # Exercise the online-mode listener over the same temporary ledger.
        _stop_when_idle(workspace)
        online = WorkbenchService(
            workspace,
            [inputs],
            enable_scientific=True,
            offline_only=False,
            allow_data_execution=False,
        )
        try:
            with _serve(online) as port:
                status, body, _ = call(port, "/api/scientific/sessions")
                assert status == 200 and b"offline_sentinel" not in body
                catalog_row = next(
                    row
                    for row in json.loads(body)["sessions"]
                    if row["session_id"] == private["session_id"]
                )
                assert catalog_row["objective"] == "Local-only investigation"
                assert catalog_row["dataset_label"] == ""
                status, body, _ = call(
                    port, f"/api/scientific/adaptive/{private['session_id']}"
                )
                assert status == 403 and b"Offline sentinel exploration" not in body
        finally:
            online.close()
    finally:
        _stop_when_idle(workspace)
