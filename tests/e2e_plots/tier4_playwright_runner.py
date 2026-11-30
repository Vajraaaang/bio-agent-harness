"""Tier 4 Playwright headless Chromium E2E runner for RNA-seq plotting surfaces.

Designed to execute under ``/opt/anaconda3/bin/python3`` (which has ``playwright``
and Chromium installed). When ``--studio-url`` is not provided, it launches a
``.venv/bin/python`` subprocess hosting a seeded ``WorkbenchService`` +
``make_server`` instance with ``offline_only=True`` and ``enable_scientific=True``,
generates a standalone HTML report and MCP ``ui://`` receipt-card HTML, runs
Chromium checks across all surfaces, saves screenshots + ``tier4_report.json``,
and tears down cleanly on exit.
"""

from __future__ import annotations

import argparse
import base64
import http.client
import io
import json
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Any

from PIL import Image, ImageStat
from playwright.sync_api import sync_playwright

REPO_ROOT = Path(__file__).resolve().parents[2]
VENV_PYTHON = REPO_ROOT / ".venv" / "bin" / "python"

# Embedded .venv server script: seeds local_analyst bulk DE scientific-plots,
# a completed plugin_session with receipt-plot + retained_comparison Plotly
# companion, standalone biology_dashboard HTML (with SVG figure), and MCP
# ui:// receipt-card HTML, then serves WorkbenchService via make_server(port=0).
_EMBEDDED_SERVER_SCRIPT = r'''
import base64
import csv
import hashlib
import io
import json
import shutil
import signal
import sys
import tempfile
import threading
import time
from pathlib import Path
from types import SimpleNamespace

from PIL import Image

from devbench.analysis.checkpoints import atomic_json, digest
from devbench.analysis.episode_agent import Selection
from devbench.analysis.evidence_access import AccessPolicy, EvidenceBroker
from devbench.analysis.workbench_ui import WorkbenchService, make_server
from devbench.engine.workflow_operations import LEDGER_NAME, WorkflowOperationLedger
from devbench.platform import plugin_workflows as mcp
from devbench.platform.adaptive_workflow import AdaptiveStep, AdaptiveWorkflow
from devbench.platform.plugin_jobs import JobStore, canonical
from devbench.platform.plugin_mcp_ui import card_html
from devbench.platform.workbench_adaptive import WorkbenchAdaptiveBinding
from devbench.platform.workbench_retained_comparison import retain_local_comparison
from devbench.study.biology import load_biology_catalog
from devbench.study.biology_dashboard import build_biology_dashboard
from devbench.study.biology_metrics import analyze_biology_attempts
from devbench.study.biology_planning import BiologyStudyPlan, default_biology_recipe
from devbench.study.contracts import content_sha256


class _ScriptedSelector:
    def __init__(self, actions):
        self._actions = iter(actions)

    def configuration(self):
        return {"backend": "offline_scripted_fixture"}

    def select(self, context, output, *, timeout_seconds, memory_mb, allow_model_execution=False):
        action = next(self._actions)
        return Selection(
            action=action,
            evidence={
                "backend": "offline_scripted_fixture",
                "model_sessions_attempted": 0,
                "tokens": None,
                "cost_usd": None,
                "actual_model": None,
            },
        )


def _make_png(width=64, height=48):
    img = Image.new("RGBA", (width, height), (0, 114, 178, 255))
    for x in range(10, width - 10):
        img.putpixel((x, height // 2), (230, 159, 0, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _seed_local_analyst_inputs(root: Path):
    source = root / "source"
    source.mkdir(parents=True, exist_ok=True)
    samples = [f"s{i}" for i in range(8)]
    meta_rows = [
        {
            "sample_id": s,
            "cell_id": s,
            "donor_id": f"d{i}",
            "specimen_id": f"p{i}",
            "library_id": f"l{i}",
            "condition": "A" if i < 4 else "B",
            "batch": "x",
        }
        for i, s in enumerate(samples)
    ]
    with (source / "metadata.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(meta_rows[0]))
        writer.writeheader()
        writer.writerows(meta_rows)
    genes = [f"g{i}" for i in range(16)]
    with (source / "expression.csv").open("w", newline="", encoding="utf-8") as handle:
        writer = csv.writer(handle)
        writer.writerow(["gene_id", *samples])
        for j, g in enumerate(genes):
            vals = [10 + (i * 3 + j * 5) % 9 + (j % 4 if i >= 4 else 0) for i in range(8)]
            writer.writerow([g, *vals])
    (source / "annotations.json").write_text("{}", encoding="utf-8")
    task = {
        "measurement": "raw_counts",
        "population_unit_label": "donor_id",
        "observation_id_label": "sample_id",
        "context": {"biological_unit": "donor", "condition_labels": ["A", "B"]},
        "analysis_columns": {
            "condition": "condition",
            "time": None,
            "dose": None,
            "covariate": None,
            "population_unit": "donor_id",
            "batches": ["batch"],
        },
        "questions": [
            {
                "target_id": "mean_contrast",
                "estimand": "Donor condition contrast",
                "units": "log2 count-rate contrast",
                "contrast": "B minus A",
                "reference_population": "declared independent donors",
                "prediction_reference": "observed donor population",
            }
        ],
        "gene_ids": genes,
    }
    spec = {
        "question": "Estimate B minus A in observed donors",
        "assay": "bulk",
        "public_task": task,
        "inputs": {
            "expression": str(source / "expression.csv"),
            "metadata": str(source / "metadata.csv"),
            "annotations": str(source / "annotations.json"),
        },
    }
    spec_path = root / "reviewed-spec.json"
    spec_path.write_text(json.dumps(spec), encoding="utf-8")
    return spec_path, source


def _seed_plugin_session_and_comparison(app: WorkbenchService, root: Path, methods_root: Path, sid: str):
    rid = "c" * 32
    pid = "b" * 32
    inv_id = "d" * 32
    root_sha_a = "f" * 64
    root_sha_b = "e" * 64
    result_ref = "a" * 64

    ledger = WorkflowOperationLedger(methods_root / LEDGER_NAME, scientific=True)
    binding_rec = {
        "kind": "binding",
        "record_id": "binding-a",
        **dict.fromkeys(
            (
                "cohort_sha256",
                "design_sha256",
                "procedure_sha256",
                "family_allocation_sha256",
                "exposure_basis_sha256",
                "policy_sha256",
            ),
            "a" * 64,
        ),
    }
    ledger.scientific.commit(sid, expected_revision=0, record=binding_rec)
    ledger.scientific.commit(
        sid,
        expected_revision=1,
        record={
            "kind": "grant",
            "record_id": "grant-a",
            "binding_id": "binding-a",
            "grant_sha256": "b" * 64,
        },
    )
    ledger.scientific.activate_execution(
        sid,
        expected_revision=2,
        binding_id="binding-a",
        grant_id="grant-a",
        max_jobs=8,
        authorize=lambda _basis: {
            "authorized": True,
            "authorization_sha256": "f" * 64,
            "expires_at": time.time() + 600,
        },
    )
    flow = AdaptiveWorkflow(ledger, sid)
    flow.insert(
        AdaptiveStep(
            step_id="qc-seed",
            branch_id="qc-seed",
            operation_id="synthetic",
            profile={
                "profile_id": "fixture",
                "version": 1,
                "operations": [
                    {
                        "operation_id": "synthetic",
                        "output_kinds": ["table"],
                        "max_memory_mb": 256,
                        "timeout_seconds": 30,
                    }
                ],
                "input_representations": ["table"],
                "biological_units": ["donor"],
                "permitted_claims": ["checked_observation", "exploratory_finding"],
            },
            environment_sha256=digest("runtime"),
            parameters_sha256=digest("qc-seed"),
            inputs=(),
            outputs=({"name": "out", "artifact_kind": "table"},),
            role="compute",
            basis=(),
            purpose="checked_observation",
        )
    )
    broker = EvidenceBroker(ledger.scientific)

    profiles = [
        {"sha256": root_sha_a, "size_bytes": 172, "filename": "e09.h5ad", "path": "e09.h5ad", "role": "expression", "observed": {"file_type": "h5ad"}},
        {"sha256": root_sha_b, "size_bytes": 294, "filename": "e10.h5ad", "path": "e10.h5ad", "role": "expression", "observed": {"file_type": "h5ad"}},
    ]
    plan = {
        "plan_id": pid,
        "session_id": sid,
        "data_classification": "private",
        "operation": "bulk_de",
        "objective": "Synthetic Tier 4 Studio Plotly verification",
        "design": {"parameters": {"biological_unit": "donor"}},
        "mounted_image_id": "sha256:" + "0" * 64,
        "profiles": profiles,
        "session_intake": {"source_sha256": root_sha_a, "design_sha256": "1" * 64},
    }
    jobs = JobStore(app.workspace)
    plan_id, plan_sha = jobs.freeze(plan)
    with jobs._write() as db:
        frozen_row = db.execute(
            "SELECT plan_json FROM plugin_plans WHERE session_id=? AND plan_id=?",
            (sid, plan_id),
        ).fetchone()
        frozen_plan = json.loads(frozen_row[0])

    # Bind adaptive controller + context_id = "plugin-scientist-" + sid
    policy = broker.register_policy(
        AccessPolicy("tier4-policy", 1, allowed_roots=(root_sha_a, root_sha_b), allow_outcomes=True, allow_statistics=True)
    )
    lineage = mcp._lineage(sid, frozen_plan)
    broker.register_context(
        lineage["context_id"],
        principal_id="scientist",
        lineage_id=sid,
        role="scientist",
        phase="readback",
        policy_sha256=policy,
    )
    broker.register_source(
        lineage["source_id"],
        content_sha256=lineage["intake_sha256"],
        classification="structural",
        roots=(root_sha_a, root_sha_b),
    )

    # Seed a completed receipt_plot run (synthetic public receipt for receipt-plot route)
    public_plan = {
        "plan_id": "2" * 32,
        "session_id": sid,
        "data_classification": "synthetic",
        "operation": "bulk_de",
        "objective": "Synthetic Tier 4 receipt plot",
        "design": {"parameters": {"biological_unit": "donor"}},
        "mounted_image_id": "sha256:" + "0" * 64,
        "profiles": profiles,
        "session_intake": {"source_sha256": root_sha_a, "design_sha256": "1" * 64},
    }
    pub_pid, pub_psha = jobs.freeze(public_plan)
    with jobs._write() as db:
        pub_frozen = json.loads(
            db.execute(
                "SELECT plan_json FROM plugin_plans WHERE session_id=? AND plan_id=?",
                (sid, pub_pid),
            ).fetchone()[0]
        )

    receipt_body = {
        "operation": "bulk_de",
        "session_id": sid,
        "run_id": rid,
        "metrics": {"genes_tested": 16, "donors": 8},
        "summary_tables": [
            {
                "caption": "QC retention by group",
                "columns": ["Group", "Input", "Retained"],
                "rows": [["Control", 100, 84], ["Treated", 120, 96]],
            }
        ],
        "limitations": ["Synthetic Tier 4 browser rendering fixture."],
        "clinical_release_allowed": False,
    }
    receipt_bytes = canonical(receipt_body)
    manifest_bytes = canonical(
        {"plan_sha256": pub_psha, "receipt_sha256": hashlib.sha256(receipt_bytes).hexdigest()}
    )
    replay_sha = hashlib.sha256(manifest_bytes).hexdigest()
    receipt = {**receipt_body, "replay_bundle_sha256": replay_sha}
    replay_dir = app.workspace / "runs" / rid / "replay_bundle"
    replay_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    (replay_dir / "plan.json").write_bytes(canonical(pub_frozen))
    (replay_dir / "receipt.json").write_bytes(receipt_bytes)
    (replay_dir / "manifest.json").write_bytes(manifest_bytes)

    pub_lineage = mcp._lineage(sid, pub_frozen)
    src_name = f"plugin-receipt-{rid}"
    broker.register_source(
        src_name,
        content_sha256=digest(receipt),
        classification="structural",
        roots=(root_sha_a, root_sha_b),
    )
    mcp._receipt_context(broker, pub_frozen, pub_lineage, ())

    with jobs._write() as db:
        db.execute(
            """INSERT INTO plugin_runs VALUES
               (?, ?, ?, ?, 'completed', ?, ?, NULL, NULL, 1, 2, 2)""",
            (rid, sid, pub_pid, pub_psha, json.dumps(receipt), replay_sha),
        )

    app.bind_adaptive_workflow(
        WorkbenchAdaptiveBinding(
            sid,
            broker.delivery(lineage["context_id"], lineage["source_id"]),
        )
    )

    # Seed retained_comparison with Plotly scatter companion
    bundle = root / "comparison_bundle"
    bundle.mkdir(mode=0o700, exist_ok=True)
    png_bytes = _make_png()
    (bundle / "comparison.png").write_bytes(png_bytes)
    png_sha = hashlib.sha256(png_bytes).hexdigest()
    plotly_fig = {
        "data": [
            {
                "type": "scatter",
                "mode": "markers",
                "name": "Motor-like",
                "x": [0.1, 0.4, 0.8, 1.2, 1.6],
                "y": [0.2, 0.7, 1.1, 0.9, 1.5],
            },
            {
                "type": "scatter",
                "mode": "markers",
                "name": "Control",
                "x": [-0.8, -0.4, 0.0, 0.2, 0.5],
                "y": [-0.3, 0.1, 0.3, -0.1, 0.2],
            },
        ],
        "layout": {
            "title": {"text": "Retained comparison synthetic embedding"},
            "xaxis": {"title": {"text": "Latent 1"}},
            "yaxis": {"title": {"text": "Latent 2"}},
        },
    }
    plotly_bytes = json.dumps(plotly_fig).encode("utf-8")
    plotly_sha = hashlib.sha256(plotly_bytes).hexdigest()
    (bundle / "comparison.figure.json").write_bytes(plotly_bytes)

    comp_manifest = {
        "format": "devbench.retained-comparison/1",
        "session_id": sid,
        "plan_id": plan_id,
        "plan_sha256": plan_sha,
        "investigation_id": inv_id,
        "result_ref": result_ref,
        "title": "Synthetic Tier 4 comparison",
        "states": [
            {"label": "State A", "counts": [40, 60]},
            {"label": "State B", "counts": [30, 80]},
        ],
        "figures": [
            {
                "title": "Retained comparison Plotly",
                "filename": "comparison.png",
                "sha256": png_sha,
                "plotly": {"filename": "comparison.figure.json", "sha256": plotly_sha},
            }
        ],
        "limitations": ["Synthetic comparison fixture for headless browser verification."],
    }
    comp_path = bundle / "comparison.json"
    comp_path.write_text(json.dumps(comp_manifest), encoding="utf-8")

    answer = {
        "binding": {"result_ref": result_ref},
        "completion": "completed",
        "tables": [
            {
                "source_ref": "motor_program_group_denominators",
                "rows": [["Day 9", "e09.h5ad", 100, "e9"], ["Day 10", "e10.h5ad", 200, "e10"]],
            },
            {
                "source_ref": "motor_program_group_proportions",
                "rows": [
                    ["Branchio-visceromotor-like", 25.0, 15.0, -10.0],
                    ["Somatic-motor-like", 10.0, 30.0, 20.0],
                ],
            },
            {
                "source_ref": "motor_program_marker_positive_observations",
                "rows": [
                    ["Day 9", "Branchio-visceromotor-like", 25],
                    ["Day 10", "Branchio-visceromotor-like", 30],
                    ["Day 9", "Somatic-motor-like", 10],
                    ["Day 10", "Somatic-motor-like", 60],
                ],
            },
        ],
    }
    inv_record = {
        "id": inv_id,
        "status": "completed",
        "request": {"motor_program_comparison": True},
        "description_operation": {"result_ref": result_ref, "worker_cleanup_verified": True},
        "source_profiles": list(profiles),
        "turns": [{"kind": "dataset_answer", "content": answer}],
    }
    orig_get = app.investigations.get
    app.investigations.get = lambda identity: inv_record if identity == inv_id else orig_get(identity)
    retain_local_comparison(app, comp_path)
    return sid, rid, plotly_sha


def main():
    meta_out = Path(sys.argv[1])
    ws_base = Path(sys.argv[2])
    ws_base.mkdir(mode=0o700, parents=True, exist_ok=True)
    root = Path(tempfile.mkdtemp(prefix="tier4_ws_", dir=str(ws_base)))
    root.chmod(0o700)

    spec_path, source_dir = _seed_local_analyst_inputs(root)
    service_dir = root / "service"
    methods_root = service_dir / "methods"
    service = WorkbenchService(
        service_dir,
        [source_dir],
        codex_model="gpt-6.1-sol",
        agent_workspaces=root / "actors",
        allow_model_execution=True,
        model_data_scope="public",
        allow_data_execution=True,
        enable_scientific=True,
        offline_only=False,
        local_analyst_spec=spec_path,
    )
    def _act(action_name, **fields):
        return service.scientific.action(
            {
                "action": action_name,
                "expected_revision": service.scientific.catalog()["revision"],
                **fields,
            }
        )

    _act("initialize")
    study = _act("create_study", name="Tier4 study", aim="Headless Chromium E2E")
    dataset = _act(
        "register_dataset",
        study_id=study["study_id"],
        name="Synthetic input",
        members={"dataset": {"path": str(source_dir / "expression.csv"), "artifact_type": "table"}},
        metadata={
            "observed": {"independent_samples": True},
            "inferred": {},
            "unknowns": [],
            "data_classification": "private",
        },
    )
    analysis = _act(
        "create_analysis",
        study_id=study["study_id"],
        name="Tier4 comparison",
        objective="Render verified figures in Chromium",
        computational_task="quality_control",
    )
    method_plan = _act(
        "create_plan",
        analysis_ref=analysis["ref"],
        dataset_ref=dataset["ref"],
    )
    sid = method_plan["session_id"]

    actions = [
        {"kind": "tool", "tool": name}
        for name in (
            "audit_expression_quality",
            "validate_biological_units",
            "validate_design_matrix",
            "mean_condition_analysis",
        )
    ] + [{"kind": "finish"}]
    service.local_analyst._selector = lambda _ep: _ScriptedSelector(actions)
    job = service.local_analyst.run(
        {
            "spec_sha256": service.local_analyst.configuration()["spec_sha256"],
            "allow_data_execution": True,
            "allow_model_execution": True,
        }
    )
    job_id = job["id"]
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        st = service.local_analyst.status(job_id)
        if not st.get("operation_pending"):
            break
        time.sleep(0.05)

    service.offline_only = True
    sid, rid, comp_plotly_sha = _seed_plugin_session_and_comparison(service, root, methods_root, sid)

    # Generate standalone biology_dashboard HTML (with synthetic figure-01.svg)
    catalog = load_biology_catalog()
    recipes = tuple(default_biology_recipe(t.cases[0].case_id) for t in catalog.templates[:2])
    bio_plan = BiologyStudyPlan(
        study_id="tier4-bio-report",
        blinding_nonce="e" * 64,
        catalog_sha256=content_sha256(catalog.model_dump(mode="json")),
        recipes=recipes,
    )
    analysis = analyze_biology_attempts([], bio_plan)
    analysis.update(status="observed_records", attempted_count=1)
    analysis["group_summaries"] = [
        {
            "template_id": recipes[0].template_id,
            "case_id": recipes[0].case_id,
            "target_id": catalog.templates[0].targets[0].target_id,
            "condition": "baseline",
            "source_kind": "synthetic",
            "actual_model": "observed",
            "actor_type": "model_participant",
            "model_identity_verified": True,
            "task_success_rate": 0.75,
            "attempted_count": 1,
            "primary_eligible_attempt_count": 1,
        },
        {
            "template_id": recipes[0].template_id,
            "case_id": recipes[0].case_id,
            "target_id": catalog.templates[0].targets[0].target_id,
            "condition": "enforced",
            "source_kind": "synthetic",
            "actual_model": "observed",
            "actor_type": "model_participant",
            "model_identity_verified": True,
            "task_success_rate": 0.90,
            "attempted_count": 1,
            "primary_eligible_attempt_count": 1,
        },
    ]
    bio_dir = (root / "bio_dashboard").resolve()
    bio_res = build_biology_dashboard(bio_plan, analysis, bio_dir, catalog=catalog, allow_result_reporting=True)

    # Generate MCP ui:// receipt-card HTML + tool-result payload
    mcp_card_file = root / "mcp_receipt_card.html"
    mcp_card_file.write_text(card_html("receipt-card"), encoding="utf-8")
    preview_b64 = base64.b64encode(_make_png(160, 100)).decode("ascii")

    server = make_server(service, port=0)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    port = server.server_port

    stop = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stop.set())
    signal.signal(signal.SIGINT, lambda *_: stop.set())

    info = {
        "studio_url": f"http://127.0.0.1:{port}",
        "daemon_token": server.daemon_token,
        "session_id": sid,
        "run_id": rid,
        "comparison_plotly_path": f"/api/scientific/adaptive/{sid}/comparison/{comp_plotly_sha}/plotly",
        "local_analyst_job_id": job_id,
        "html_path": bio_res["paths"]["html"],
        "mcp_card_html": str(mcp_card_file),
        "mcp_preview_data_url": f"data:image/png;base64,{preview_b64}",
        "workspace_root": str(root),
    }
    meta_out.write_text(json.dumps(info), encoding="utf-8")
    try:
        while not stop.is_set():
            time.sleep(0.1)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
        service.close()
        shutil.rmtree(root, ignore_errors=True)


if __name__ == "__main__":
    main()
'''


def _check_image_non_blank(png_bytes: bytes) -> dict[str, Any]:
    with Image.open(io.BytesIO(png_bytes)) as img:
        rgb = img.convert("RGB")
        stat = ImageStat.Stat(rgb)
        max_stddev = max(stat.stddev)
        extrema = rgb.getextrema()
        return {
            "width": img.width,
            "height": img.height,
            "max_channel_stddev": round(max_stddev, 3),
            "non_blank": max_stddev > 1.0 and any(hi > lo for lo, hi in extrema),
        }


def _http_probe(port: int, path: str, *, headers: dict[str, str]) -> tuple[int, dict[str, str], bytes]:
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
    try:
        conn.request("GET", path, headers=headers)
        resp = conn.getresponse()
        return resp.status, {k.lower(): v for k, v in resp.getheaders()}, resp.read()
    finally:
        conn.close()


def _attach_listeners(page, state: dict[str, Any], *, studio_url: str | None = None) -> None:
    page.add_init_script(
        """
        (() => {
          window.__cspViolations = window.__cspViolations || [];
          document.addEventListener('securitypolicyviolation', ev => {
            window.__cspViolations.push({
              violatedDirective: ev.violatedDirective,
              effectiveDirective: ev.effectiveDirective,
              blockedURI: ev.blockedURI,
              sourceFile: ev.sourceFile,
              lineNumber: ev.lineNumber,
              columnNumber: ev.columnNumber,
              sample: ev.sample || '',
            });
          });
        })();
        """
    )

    def _on_console(msg):
        if msg.type == "error":
            txt = msg.text
            if studio_url and "401" in txt and not state["authenticated"]:
                state["pre_auth_401_console"].append(txt)
                return
            state["console_errors"].append(txt)

    def _on_pageerror(err):
        state["page_errors"].append(str(err))

    def _on_requestfailed(req):
        state["request_failures"].append({"url": req.url, "failure": req.failure})

    def _on_response(resp):
        if studio_url and resp.url.endswith("/api/studio/session") and resp.status == 200:
            state["authenticated"] = True
            return
        if resp.status >= 400:
            if (
                studio_url
                and resp.status == 401
                and not state["authenticated"]
                and resp.url.rstrip("/") == studio_url.rstrip("/")
            ):
                state["pre_auth_401_responses"].append({"url": resp.url, "status": resp.status})
                return
            state["http_errors"].append({"url": resp.url, "status": resp.status})

    page.on("console", _on_console)
    page.on("pageerror", _on_pageerror)
    page.on("requestfailed", _on_requestfailed)
    page.on("response", _on_response)


def _collect_csp_violations(page) -> list[dict[str, Any]]:
    violations: list[dict[str, Any]] = []
    for frame in page.frames:
        try:
            items = frame.evaluate("() => window.__cspViolations || []")
            for item in items:
                violations.append({"frame_url": frame.url, **item})
        except Exception:
            pass
    return violations


def run_tier4(
    output_dir: Path,
    *,
    studio_url: str | None = None,
    daemon_token: str | None = None,
    html_path: Path | None = None,
    mcp_card_html: Path | None = None,
) -> dict[str, Any]:
    output_dir.mkdir(parents=True, exist_ok=True)
    server_proc: subprocess.Popen | None = None
    server_script_file: Path | None = None
    meta_file: Path | None = None
    server_info: dict[str, Any] = {}

    try:
        if not studio_url:
            if not VENV_PYTHON.exists():
                raise RuntimeError(f"Expected .venv python at {VENV_PYTHON}")
            ws_base = REPO_ROOT / ".pytest-workspaces"
            ws_base.mkdir(mode=0o700, parents=True, exist_ok=True)
            server_script_file = output_dir / "_tier4_server.py"
            server_script_file.write_text(_EMBEDDED_SERVER_SCRIPT, encoding="utf-8")
            meta_file = output_dir / "_tier4_server_meta.json"
            if meta_file.exists():
                meta_file.unlink()
            server_proc = subprocess.Popen(
                [str(VENV_PYTHON), str(server_script_file), str(meta_file), str(ws_base)],
                cwd=str(REPO_ROOT),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            deadline = time.monotonic() + 45
            while time.monotonic() < deadline:
                if meta_file.exists() and meta_file.stat().st_size > 0:
                    server_info = json.loads(meta_file.read_text(encoding="utf-8"))
                    break
                if server_proc.poll() is not None:
                    out, err = server_proc.communicate(timeout=5)
                    raise RuntimeError(f"Studio server exited early ({server_proc.returncode}):\n{out}\n{err}")
                time.sleep(0.1)
            else:
                raise TimeoutError("Timed out waiting for Studio server metadata")

            studio_url = server_info["studio_url"]
            daemon_token = server_info["daemon_token"]
            if html_path is None:
                html_path = Path(server_info["html_path"])
            if mcp_card_html is None:
                mcp_card_html = Path(server_info["mcp_card_html"])

        assert studio_url
        parsed_port = int(studio_url.rsplit(":", 1)[1].split("/", 1)[0])
        host_header = f"127.0.0.1:{parsed_port}"

        report: dict[str, Any] = {
            "studio_url": studio_url,
            "checks": {},
            "screenshots": {},
            "passed": False,
        }

        # 0. Header / Host / CSP probes via direct HTTP client
        header_checks: dict[str, Any] = {}
        bad_host_status, _, _ = _http_probe(parsed_port, "/", headers={"Host": "evil.invalid"})
        header_checks["invalid_host_rejected_403"] = bad_host_status == 403
        if daemon_token:
            st_home, hdr_home, _ = _http_probe(
                parsed_port,
                "/",
                headers={"Host": host_header, "Authorization": f"Bearer {daemon_token}"},
            )
            csp_home = hdr_home.get("content-security-policy", "")
            header_checks["home_status_200"] = st_home == 200
            header_checks["home_x_frame_options_deny"] = hdr_home.get("x-frame-options") == "DENY"
            header_checks["home_csp_nonce_scripts_and_styles"] = (
                "script-src 'nonce-" in csp_home
                and "style-src 'nonce-" in csp_home
                and "'unsafe-inline'" not in csp_home
                and "'unsafe-eval'" not in csp_home
            )
            plotly_path = server_info.get("comparison_plotly_path")
            if plotly_path:
                st_pl, hdr_pl, _ = _http_probe(
                    parsed_port,
                    f"{plotly_path}?theme=light",
                    headers={"Host": host_header, "Authorization": f"Bearer {daemon_token}"},
                )
                csp_pl = hdr_pl.get("content-security-policy", "")
                header_checks["plotly_status_200"] = st_pl == 200
                header_checks["plotly_x_frame_options_sameorigin"] = hdr_pl.get("x-frame-options") == "SAMEORIGIN"
                header_checks["plotly_csp_sandbox_nonce"] = (
                    "sandbox allow-scripts" in csp_pl
                    and "script-src 'nonce-" in csp_pl
                    and "'unsafe-eval'" not in csp_pl
                )
        report["checks"]["http_headers"] = header_checks

        with sync_playwright() as pw:
            browser = pw.chromium.launch(headless=True)
            try:
                # ---------------------------------------------------------------
                # Surface (a): Live Companion Studio Main UI + Scientific Plots
                # ---------------------------------------------------------------
                context = browser.new_context(viewport={"width": 1440, "height": 960})
                page = context.new_page()
                studio_state = {
                    "authenticated": False,
                    "console_errors": [],
                    "page_errors": [],
                    "request_failures": [],
                    "http_errors": [],
                    "pre_auth_401_console": [],
                    "pre_auth_401_responses": [],
                }
                _attach_listeners(page, studio_state, studio_url=studio_url)

                app_visible = False
                try:
                    page.goto(studio_url + "/", wait_until="domcontentloaded")
                    if daemon_token:
                        token_input = page.locator('input[name="token"]')
                        token_input.wait_for(state="visible", timeout=10000)
                        token_input.fill(daemon_token)
                        with page.expect_navigation(wait_until="networkidle", timeout=15000):
                            page.locator("form#login button").click()
                        studio_state["authenticated"] = True
                    else:
                        studio_state["authenticated"] = True

                    # Wait for #app to become visible and local-analyst downloads to appear
                    page.locator("#app").wait_for(state="visible", timeout=15000)
                    app_visible = True
                except Exception as exc:
                    startup_msg = ""
                    try:
                        startup_msg = page.locator("#startup-message").inner_text()
                    except Exception:
                        pass
                    studio_state["startup_timeout_error"] = f"{exc} | startup-message={startup_msg!r}"

                studio_main_metrics: dict[str, Any] = {"app_visible": app_visible}
                if not app_visible:
                    studio_main_metrics["startup_message"] = studio_state.get("startup_timeout_error")
                try:
                    more_diag_btn = page.get_by_role("button", name="More saved diagnostics")
                    if app_visible and more_diag_btn.count() > 0:
                        more_diag_btn.first.click()
                        canvas_loc = page.locator("#local-analyst-plots canvas[role='img']").first
                        canvas_loc.wait_for(state="visible", timeout=15000)
                        # Let WebGL/2D draw finish a frame
                        page.wait_for_timeout(300)
                        box = canvas_loc.bounding_box()
                        assert box and box["width"] > 0 and box["height"] > 0, f"Invalid canvas box: {box}"
                        canvas_img = canvas_loc.screenshot()
                        img_check = _check_image_non_blank(canvas_img)
                        studio_main_metrics["canvas_bbox"] = box
                        studio_main_metrics["canvas_visual"] = img_check

                        # Interactive hover + plot select switching
                        page.mouse.move(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                        page.wait_for_timeout(150)
                        plot_select = page.locator("#local-analyst-plots select[aria-label='Scientific plot']")
                        if plot_select.count() > 0:
                            options = plot_select.locator("option").all()
                            studio_main_metrics["plot_option_count"] = len(options)
                            if len(options) > 1:
                                val = options[1].get_attribute("value")
                                if val:
                                    plot_select.select_option(val)
                                    page.wait_for_timeout(200)
                                    studio_main_metrics["switched_panel_value"] = val
                except Exception as exc:
                    studio_main_metrics["error"] = str(exc)

                studio_main_png = output_dir / "studio_main.png"
                page.screenshot(path=str(studio_main_png), full_page=True)
                report["screenshots"]["studio_main"] = str(studio_main_png)

                # Navigate to adaptive/plugin figures view with .studio-plotly-frame iframe
                iframe_metrics: dict[str, Any] = {}
                if app_visible and server_info.get("session_id"):
                    sid = server_info["session_id"]
                    try:
                        page.goto(f"{studio_url}/?session_id={sid}&view=figures", wait_until="domcontentloaded")
                        iframe_loc = page.locator("iframe.studio-plotly-frame").first
                        iframe_loc.wait_for(state="attached", timeout=20000)
                        page.locator("iframe.studio-plotly-frame[data-state='ready']").first.wait_for(
                            state="visible", timeout=20000
                        )
                        iframe_box = iframe_loc.bounding_box()
                        assert iframe_box and iframe_box["width"] > 0 and iframe_box["height"] > 0, (
                            f"Invalid iframe box: {iframe_box}"
                        )
                        frame_loc = page.frame_locator("iframe.studio-plotly-frame").first
                        plotly_root = frame_loc.locator(".js-plotly-plot").first
                        plotly_root.wait_for(state="visible", timeout=15000)
                        plotly_box = plotly_root.bounding_box()
                        assert plotly_box and plotly_box["width"] > 0 and plotly_box["height"] > 0, (
                            f"Invalid .js-plotly-plot box: {plotly_box}"
                        )
                        svg_or_canvas = frame_loc.locator(".js-plotly-plot svg.main-svg, .js-plotly-plot canvas").first
                        svg_box = svg_or_canvas.bounding_box()
                        assert svg_box and svg_box["width"] > 0 and svg_box["height"] > 0, (
                            f"Invalid Plotly SVG/Canvas box: {svg_box}"
                        )
                        page.mouse.move(plotly_box["x"] + plotly_box["width"] / 2, plotly_box["y"] + plotly_box["height"] / 2)
                        page.wait_for_timeout(150)

                        iframe_shot = output_dir / "studio_plotly_iframe.png"
                        iframe_shot.write_bytes(iframe_loc.screenshot())
                        plotly_elem_img = plotly_root.screenshot()
                        iframe_metrics = {
                            "iframe_bbox": iframe_box,
                            "plotly_bbox": plotly_box,
                            "plotly_visual": _check_image_non_blank(plotly_elem_img),
                            "studio_plotly_ready": True,
                        }
                        report["screenshots"]["studio_plotly_iframe"] = str(iframe_shot)
                    except Exception as exc:
                        iframe_metrics = {
                            "studio_plotly_ready": False,
                            "plotly_visual": {"non_blank": False, "width": 0, "height": 0, "max_channel_stddev": 0.0},
                            "error": str(exc),
                        }
                elif server_info.get("comparison_plotly_path") and daemon_token:
                    # Direct iframe diagnostics probe using Bearer header when main UI auth failed
                    pl_ctx = browser.new_context(
                        viewport={"width": 1000, "height": 700},
                        extra_http_headers={"Authorization": f"Bearer {daemon_token}"},
                    )
                    pl_page = pl_ctx.new_page()
                    pl_state = {
                        "authenticated": True,
                        "console_errors": [],
                        "page_errors": [],
                        "request_failures": [],
                        "http_errors": [],
                    }
                    _attach_listeners(pl_page, pl_state)
                    iframe_shot = output_dir / "studio_plotly_iframe.png"
                    try:
                        pl_page.goto(f"{studio_url}{server_info['comparison_plotly_path']}?theme=light", wait_until="load")
                        plotly_root = pl_page.locator(".js-plotly-plot").first
                        plotly_root.wait_for(state="visible", timeout=15000)
                        plotly_box = plotly_root.bounding_box()
                        assert plotly_box and plotly_box["width"] > 0 and plotly_box["height"] > 0, (
                            f"Invalid .js-plotly-plot box: {plotly_box}"
                        )
                        pl_page.screenshot(path=str(iframe_shot))
                        plotly_elem_img = plotly_root.screenshot()
                        iframe_metrics = {
                            "direct_probe": True,
                            "plotly_bbox": plotly_box,
                            "plotly_visual": _check_image_non_blank(plotly_elem_img),
                            "console_errors": pl_state["console_errors"],
                            "page_errors": pl_state["page_errors"],
                            "request_failures": pl_state["request_failures"],
                            "http_errors": pl_state["http_errors"],
                            "csp_violations": _collect_csp_violations(pl_page),
                        }
                        report["screenshots"]["studio_plotly_iframe"] = str(iframe_shot)
                    except Exception as exc:
                        try:
                            pl_page.screenshot(path=str(iframe_shot))
                            report["screenshots"]["studio_plotly_iframe"] = str(iframe_shot)
                        except Exception:
                            pass
                        iframe_metrics = {
                            "direct_probe": True,
                            "plotly_bbox": None,
                            "plotly_visual": {"non_blank": False, "width": 0, "height": 0, "max_channel_stddev": 0.0},
                            "error": str(exc),
                            "console_errors": pl_state["console_errors"],
                            "page_errors": pl_state["page_errors"],
                            "request_failures": pl_state["request_failures"],
                            "http_errors": pl_state["http_errors"],
                            "csp_violations": _collect_csp_violations(pl_page),
                        }
                    finally:
                        pl_ctx.close()

                studio_csp = _collect_csp_violations(page)
                report["checks"]["studio"] = {
                    "main": studio_main_metrics,
                    "plotly_iframe": iframe_metrics,
                    "console_errors": studio_state["console_errors"],
                    "page_errors": studio_state["page_errors"],
                    "request_failures": studio_state["request_failures"],
                    "http_errors": studio_state["http_errors"],
                    "csp_violations": studio_csp,
                }
                context.close()

                # ---------------------------------------------------------------
                # Surface (b): Standalone HTML Report
                # ---------------------------------------------------------------
                if html_path and html_path.exists():
                    html_ctx = browser.new_context(viewport={"width": 1280, "height": 900})
                    html_page = html_ctx.new_page()
                    html_state = {
                        "authenticated": True,
                        "console_errors": [],
                        "page_errors": [],
                        "request_failures": [],
                        "http_errors": [],
                    }
                    _attach_listeners(html_page, html_state)
                    standalone_png = output_dir / "standalone_html.png"
                    hbox = None
                    select_tested = False
                    visual_check = {"non_blank": False, "width": 0, "height": 0, "max_channel_stddev": 0.0}
                    try:
                        html_page.goto(html_path.resolve().as_uri(), wait_until="load")
                        html_page.wait_for_timeout(200)

                        plot_loc = html_page.locator(".js-plotly-plot, svg, canvas").first
                        plot_loc.wait_for(state="visible", timeout=10000)
                        hbox = plot_loc.bounding_box()
                        assert hbox and hbox["width"] > 0 and hbox["height"] > 0, f"Invalid standalone plot box: {hbox}"

                        # Exercise select filter if present and scroll to SVG figure if present
                        selects = html_page.locator("select").all()
                        for sel in selects:
                            opts = sel.locator("option").all()
                            if len(opts) > 1:
                                val = opts[1].get_attribute("value")
                                if val is not None:
                                    sel.select_option(val)
                                    select_tested = True
                                    break
                        plot_loc.scroll_into_view_if_needed()
                        html_page.wait_for_timeout(150)

                        html_page.screenshot(path=str(standalone_png), full_page=False)
                        plot_elem_bytes = plot_loc.screenshot()
                        visual_check = _check_image_non_blank(plot_elem_bytes)
                    except Exception as exc:
                        html_state["error"] = str(exc)
                        try:
                            html_page.screenshot(path=str(standalone_png), full_page=False)
                        except Exception:
                            pass
                    finally:
                        if standalone_png.exists():
                            report["screenshots"]["standalone_html"] = str(standalone_png)
                        report["checks"]["standalone_html"] = {
                            "plot_bbox": hbox,
                            "visual": visual_check,
                            "select_filter_tested": select_tested,
                            "error": html_state.get("error"),
                            "console_errors": html_state["console_errors"],
                            "page_errors": html_state["page_errors"],
                            "request_failures": html_state["request_failures"],
                            "http_errors": html_state["http_errors"],
                            "csp_violations": _collect_csp_violations(html_page),
                        }
                        html_ctx.close()

                # ---------------------------------------------------------------
                # Surface (c): MCP ui:// receipt-card
                # ---------------------------------------------------------------
                if mcp_card_html and mcp_card_html.exists():
                    mcp_ctx = browser.new_context(viewport={"width": 860, "height": 900})
                    mcp_page = mcp_ctx.new_page()
                    mcp_state = {
                        "authenticated": True,
                        "console_errors": [],
                        "page_errors": [],
                        "request_failures": [],
                        "http_errors": [],
                    }
                    _attach_listeners(mcp_page, mcp_state)

                    card_srcdoc = mcp_card_html.read_text(encoding="utf-8")
                    preview_url = server_info.get("mcp_preview_data_url")
                    if not preview_url:
                        buf = io.BytesIO()
                        fallback_img = Image.new("RGBA", (120, 80), (0, 114, 178, 255))
                        for x in range(10, 110):
                            fallback_img.putpixel((x, 40), (230, 159, 0, 255))
                        fallback_img.save(buf, format="PNG")
                        preview_url = "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode("ascii")

                    tool_result_payload = {
                        "run_id": "c" * 32,
                        "operation": "bulk_de",
                        "status": "completed",
                        "revision": 1,
                        "package_root_sha256": "a" * 64,
                        "probability_bounds_status": "verified",
                        "replay_bundle_sha256": "b" * 64,
                        "metrics": {"genes_tested": 16, "donors": 8},
                        "summary_tables": [
                            {
                                "caption": "DE Summary",
                                "columns": ["Gene", "log2FC", "q_value"],
                                "rows": [["g1", 2.1, 0.001], ["g2", -1.4, 0.02]],
                            }
                        ],
                        "figure_preview": preview_url,
                        "studio_url": f"http://127.0.0.1:{parsed_port}/?session_id={'a' * 32}&view=figures",
                        "limitations": ["Synthetic MCP receipt-card check."],
                    }
                    escaped_card = json.dumps(card_srcdoc).replace("<", "\\u003c")
                    host_html = (
                        "<!doctype html><html><body>"
                        "<iframe id='mcp-card-frame' style='width:100%;height:840px;border:0'></iframe>"
                        "<script>"
                        "const frame = document.getElementById('mcp-card-frame');"
                        f"const payload = {json.dumps(tool_result_payload)};"
                        "window.addEventListener('message', ev => {"
                        "  const msg = ev.data || {};"
                        "  if (msg.method === 'ui/initialize') {"
                        "    frame.contentWindow.postMessage({jsonrpc:'2.0', id: msg.id, result: {hostContext:{theme:'light'}}}, '*');"
                        "    frame.contentWindow.postMessage({jsonrpc:'2.0', method:'ui/notifications/tool-result', params:{structuredContent: payload}}, '*');"
                        "  }"
                        "});"
                        f"frame.srcdoc = {escaped_card};"
                        "</script></body></html>"
                    )
                    mcp_png = output_dir / "mcp_receipt_card.png"
                    mcp_ok = False
                    img_box = None
                    footer_text = ""
                    mcp_visual = {"non_blank": False, "width": 0, "height": 0, "max_channel_stddev": 0.0}
                    try:
                        mcp_page.set_content(host_html, wait_until="load")
                        card_frame = mcp_page.frame_locator("#mcp-card-frame")
                        img_loc = card_frame.locator("figure img").first
                        img_loc.wait_for(state="visible", timeout=10000)
                        img_box = img_loc.bounding_box()
                        footer_text = card_frame.locator("footer").inner_text()
                        assert img_box and img_box["width"] > 0 and img_box["height"] > 0, f"Invalid MCP figure box: {img_box}"
                        img_elem_bytes = img_loc.screenshot()
                        mcp_visual = _check_image_non_blank(img_elem_bytes)
                        mcp_ok = "Clinical release disabled" in footer_text
                    except Exception as exc:
                        mcp_state["error"] = str(exc)
                    finally:
                        try:
                            mcp_page.screenshot(path=str(mcp_png))
                            report["screenshots"]["mcp_receipt_card"] = str(mcp_png)
                        except Exception:
                            pass
                        report["checks"]["mcp_receipt_card"] = {
                            "rendered": mcp_ok,
                            "figure_bbox": img_box,
                            "visual": mcp_visual,
                            "clinical_release_disabled_footer": "Clinical release disabled" in footer_text,
                            "error": mcp_state.get("error"),
                            "console_errors": mcp_state["console_errors"],
                            "page_errors": mcp_state["page_errors"],
                            "request_failures": mcp_state["request_failures"],
                            "http_errors": mcp_state["http_errors"],
                            "csp_violations": _collect_csp_violations(mcp_page),
                        }
                        mcp_ctx.close()
            finally:
                browser.close()

        # Evaluate strict overall pass/fail
        failures: list[str] = []
        for k, v in report["checks"].get("http_headers", {}).items():
            if not v:
                failures.append(f"http_headers.{k}=False")

        for section in ("studio", "standalone_html", "mcp_receipt_card"):
            sec = report["checks"].get(section)
            if not sec:
                continue
            for err_key in ("console_errors", "page_errors", "request_failures", "http_errors", "csp_violations"):
                if sec.get(err_key):
                    failures.append(f"{section}.{err_key}: {sec[err_key]}")

        st = report["checks"].get("studio", {})
        if not st.get("main", {}).get("app_visible"):
            failures.append(f"studio.main #app did not become visible: {st.get('main', {}).get('startup_message')}")
        if st.get("main", {}).get("error"):
            failures.append(f"studio.main.error: {st['main']['error']}")
        if st.get("main") and st["main"].get("app_visible") and not st["main"].get("canvas_visual", {}).get("non_blank"):
            failures.append("studio.main canvas is blank")

        pi = st.get("plotly_iframe") or {}
        if pi:
            for err_key in ("console_errors", "page_errors", "request_failures", "http_errors", "csp_violations"):
                if pi.get(err_key):
                    failures.append(f"studio.plotly_iframe.{err_key}: {pi[err_key]}")
            if pi.get("error"):
                failures.append(f"studio.plotly_iframe.error: {pi['error']}")
            elif not pi.get("plotly_visual", {}).get("non_blank"):
                failures.append("studio.plotly_iframe is blank")

        sh = report["checks"].get("standalone_html")
        if sh:
            if sh.get("error"):
                failures.append(f"standalone_html.error: {sh['error']}")
            elif not sh.get("visual", {}).get("non_blank"):
                failures.append("standalone_html is blank")

        mc = report["checks"].get("mcp_receipt_card")
        if mc and (not mc.get("rendered") or not mc.get("visual", {}).get("non_blank")):
            failures.append(f"mcp_receipt_card failed: {mc.get('error') or 'blank'}")

        report["failures"] = failures
        report["passed"] = len(failures) == 0
        (output_dir / "tier4_report.json").write_text(json.dumps(report, indent=2), encoding="utf-8")
        return report
    finally:
        if server_proc is not None:
            server_proc.terminate()
            try:
                server_proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                server_proc.kill()
                server_proc.wait(timeout=5)
        if server_script_file and server_script_file.exists():
            server_script_file.unlink()
        if meta_file and meta_file.exists():
            meta_file.unlink()


def main() -> int:
    parser = argparse.ArgumentParser(description="Tier 4 Playwright headless Chromium E2E runner.")
    parser.add_argument("--output-dir", type=Path, default=None, help="Directory for screenshots and tier4_report.json")
    parser.add_argument("--studio-url", type=str, default=None, help="Optional existing Studio URL")
    parser.add_argument("--daemon-token", type=str, default=None, help="Optional Studio daemon token")
    parser.add_argument("--html-path", type=Path, default=None, help="Optional standalone HTML report path")
    parser.add_argument("--mcp-card-html", type=Path, default=None, help="Optional MCP receipt-card HTML path")
    args = parser.parse_args()

    tmp_ctx = None
    out_dir = args.output_dir
    if out_dir is None:
        tmp_ctx = tempfile.TemporaryDirectory(prefix="tier4_e2e_")
        out_dir = Path(tmp_ctx.name)

    try:
        report = run_tier4(
            out_dir.resolve(),
            studio_url=args.studio_url,
            daemon_token=args.daemon_token,
            html_path=args.html_path,
            mcp_card_html=args.mcp_card_html,
        )
        print(json.dumps(report, indent=2))
        return 0 if report["passed"] else 1
    finally:
        if tmp_ctx is not None:
            tmp_ctx.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
