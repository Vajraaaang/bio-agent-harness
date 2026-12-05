"""Tier 3 E2E tests: Cross-surface numeric parity, static/HTML/Thesis v2 packaging, and private/clinical redaction."""

from __future__ import annotations

import base64
import hashlib
import http.client
import importlib.util
import io
import json
import sys
import threading
import xml.etree.ElementTree as ET
from contextlib import contextmanager
from html.parser import HTMLParser
from pathlib import Path
from types import SimpleNamespace

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from PIL import Image

from devbench.analysis import thesis_package_v2 as pkg
from devbench.analysis.checkpoints import CheckpointStore
from devbench.analysis.checkpoints import sha256 as file_sha256
from devbench.analysis.html_report import verify_html, write_interactive_figures
from devbench.analysis.scientific_plot_artifacts import (
    export_coverage,
    render_scientific_plot,
)
from devbench.analysis.thesis_synthesis import verify_thesis_package
from devbench.analysis.workbench_ui import WorkbenchService, make_server
from devbench.engine.workflow_operations import OperationBlocked
from devbench.mcp import receipts, registry, review_evidence
from devbench.mcp.context import ControlPlane
from devbench.mcp.intake import inspect_inputs, register_investigation_input
from devbench.mcp.plot_sidecars import plot_sidecar_schema, verify_plot_sidecar
from devbench.mcp.query import query_artifact_table
from devbench.mcp.state import list_investigation_state
from devbench.platform.plugin_jobs import JobStore, canonical
from devbench.study.biology import load_biology_catalog
from devbench.study.biology_dashboard import build_biology_dashboard
from devbench.study.biology_planning import BiologyStudyPlan, default_biology_recipe
from devbench.study.contracts import content_sha256
from tests.e2e_plots.fixture_data import (
    build_html_report_store,
    build_private_clinical_fixture,
    build_scientific_workspace_fixture,
    build_sidecar_and_parquet_fixture,
)


def _resolve_path_from_fixture(bundle: dict, candidates: tuple[str, ...], suffix: str | None = None) -> Path:
    for key in candidates:
        value = bundle.get(key)
        if value is not None:
            path = Path(value)
            if path.exists():
                return path
    for value in bundle.values():
        if isinstance(value, (str, Path)):
            path = Path(value)
            if path.exists() and (suffix is None or path.suffix == suffix):
                return path
    raise KeyError(f"Could not resolve fixture path from keys {candidates} in {sorted(bundle)}")


def _make_png_bytes(width: int = 32, height: int = 24) -> bytes:
    img = Image.new("RGBA", (width, height), (0, 114, 178, 255))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def _admission_payload(
    path: Path,
    classification: str = "synthetic",
    role: str = "primary_cohort",
    *,
    file_kind: str | None = None,
    rep_class: str | None = None,
) -> dict:
    raw = path.read_bytes()
    fmt = path.suffix.lstrip(".").lower()
    if fmt == "gz" and len(path.suffixes) >= 2:
        fmt = path.suffixes[-2].lstrip(".").lower()
    resolved_kind = file_kind or ("expression" if role == "primary_cohort" else "reference")
    resolved_rep = rep_class or (
        "count_1_raw_counts"
        if resolved_kind == "expression"
        else "metadata_only"
        if resolved_kind == "metadata"
        else "reference_only"
    )
    return {
        "input": {
            "path": str(path),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "size_bytes": len(raw),
            "format": fmt,
            "file_kind": resolved_kind,
            "data_classification": classification,
            "investigation_role": role,
        },
        "representation_class": resolved_rep,
        "provenance_declaration": {
            "origin": "user_declaration",
            "source": "synthetic fixture",
            "count_provenance": "raw counts" if resolved_rep == "count_1_raw_counts" else "derived metadata",
        },
    }


def _seed_mcp_session(workspace: Path, input_root: Path, *, offline_only: bool = False) -> tuple[ControlPlane, str, dict]:
    counts = input_root / "counts.csv"
    counts.write_text("gene,s1,s2,s3,s4\ng1,10,12,40,45\ng2,20,22,18,19\n", encoding="utf-8")
    ctx = ControlPlane(
        SimpleNamespace(jobs=JobStore(workspace), input_root=input_root, mounted_image_id=None),
        config={"offline_only": offline_only},
        studio_url="http://127.0.0.1:8765" if offline_only else None,
    )
    reg = register_investigation_input(ctx, _admission_payload(counts, "synthetic"))
    return ctx, reg["session_id"], reg


@contextmanager
def _running_studio(service: WorkbenchService, **kwargs):
    server = make_server(service, port=0, **kwargs)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield server, server.server_port
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def _studio_http(port: int, path: str, *, token: str, method: str = "GET", body: dict | None = None, origin: str | None = None) -> tuple[int, bytes, dict]:
    headers = {
        "Host": f"127.0.0.1:{port}",
        "Authorization": f"Bearer {token}",
    }
    if origin is not None:
        headers["Origin"] = origin
    if body is not None:
        headers["Content-Type"] = "application/json"
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    try:
        conn.request(method, path, body=None if body is None else json.dumps(body), headers=headers)
        resp = conn.getresponse()
        return resp.status, resp.read(), dict(resp.getheaders())
    finally:
        conn.close()


class _RemoteAssetParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.external_urls: list[tuple[str, str]] = []
        self.scripts: int = 0
        self.svgs: int = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        if tag == "script":
            self.scripts += 1
        elif tag == "svg":
            self.svgs += 1
        for key in ("src", "href"):
            val = attr_map.get(key)
            if val and (val.startswith("http://") or val.startswith("https://") or val.startswith("//")):
                self.external_urls.append((tag, val))


# ---------------------------------------------------------------------------
# 1. Numeric Sidecar Parity & MCP Figure Receipt Wiring
# ---------------------------------------------------------------------------


def test_plot_sidecar_schema_and_verification_contract(tmp_path: Path) -> None:
    schema = plot_sidecar_schema()
    assert schema["type"] == "object"
    for req in ("axis_labels", "transformations", "sample_count", "donor_count", "columns", "rows"):
        assert req in schema["required"]
    props = schema["properties"]
    # M3 schema enrichment contract (PROJECT.md § Interface Contracts M2 <-> M3)
    for m3_prop in ("plot_kind", "epistemic_status", "tested_universe_size", "uncertainty_columns"):
        assert m3_prop in props, f"plot_sidecar_schema missing M3 property {m3_prop!r}"

    fixture = build_sidecar_and_parquet_fixture(tmp_path)
    valid_json = _resolve_path_from_fixture(
        fixture, ("sidecar_json", "sidecar_path", "valid_sidecar_json", "plot_sidecar_path"), ".json"
    )
    verify_plot_sidecar(valid_json, "json")

    # Parquet sidecar with embedded devbench.plot_sidecar Arrow metadata
    sidecar_meta = {
        "axis_labels": {"x": "Gene", "y": "log2FC"},
        "transformations": ["DESeq2 Wald"],
        "sample_count": 6,
        "donor_count": 6,
        "columns": ["gene_symbol", "log2fc", "p_value", "q_value", "lower", "upper"],
        "rows": [
            ["G1", 1.5, 0.001, 0.01, 0.9, 2.1],
            ["G2", -0.8, 0.05, 0.1, -1.4, -0.2],
        ],
    }
    pq_path = tmp_path / "valid_sidecar.parquet"
    table = pa.table(
        {
            "gene_symbol": ["G1", "G2"],
            "log2fc": [1.5, -0.8],
            "p_value": [0.001, 0.05],
            "q_value": [0.01, 0.1],
            "lower": [0.9, -1.4],
            "upper": [2.1, -0.2],
        }
    )
    existing_meta = dict(table.schema.metadata or {})
    existing_meta[b"devbench.plot_sidecar"] = json.dumps(sidecar_meta, allow_nan=False).encode("utf-8")
    pq.write_table(table.replace_schema_metadata(existing_meta), pq_path)
    verify_plot_sidecar(pq_path, "parquet")

    # Adversarial rejections
    invalid_cases = [
        {**sidecar_meta, "rows": [["G1", float("nan"), 0.01, 0.02, 0.0, 1.0]]},
        {**sidecar_meta, "columns": ["patientID", "log2fc"], "rows": [["P1", 1.0]]},
        {**sidecar_meta, "columns": ["cell_id", "log2fc"], "rows": [["C1", 1.0]]},
        {**sidecar_meta, "columns": ["barcode", "log2fc"], "rows": [["AAAC", 1.0]]},
        {**sidecar_meta, "columns": ["raw_counts", "log2fc"], "rows": [[12, 1.0]]},
        {**sidecar_meta, "donor_count": 8, "sample_count": 6},
        {**sidecar_meta, "columns": ["gene_symbol", "label"], "rows": [["G1", "up"]]},
        {**sidecar_meta, "rows": []},
    ]
    for idx, bad in enumerate(invalid_cases):
        bad_path = tmp_path / f"bad_{idx}.json"
        bad_path.write_text(json.dumps(bad), encoding="utf-8")
        if idx == 0:
            with pytest.raises((OperationBlocked, ValueError)):
                verify_plot_sidecar(bad_path, "json")
        else:
            with pytest.raises(OperationBlocked, match="scientific_refusal"):
                verify_plot_sidecar(bad_path, "json")


@pytest.mark.wal
def test_review_evidence_parquet_to_sidecar_replay_and_veto(workspace_tmp_path: Path) -> None:
    workspace = workspace_tmp_path / "work"
    inputs = workspace_tmp_path / "inputs"
    workspace.mkdir(mode=0o700)
    inputs.mkdir(mode=0o700)

    fixture = build_sidecar_and_parquet_fixture(workspace_tmp_path / "fx")
    ctx, sid, reg = _seed_mcp_session(workspace, inputs, offline_only=True)

    # Build an explicit sealed Parquet DE table + matching plot_sidecar + PNG + render_report
    # Stored under ctx.workspace so review_evidence._figure_pair scoped artifact readback succeeds
    de_rows = [
        {"gene_id": "G1", "log2fc": 2.0, "p_value": 0.001, "q_value": 0.005},
        {"gene_id": "G2", "log2fc": -1.5, "p_value": 0.02, "q_value": 0.04},
    ]
    pq_file = workspace / "fx_de.parquet"
    pq.write_table(
        pa.table(
            {
                "gene_id": [r["gene_id"] for r in de_rows],
                "log2fc": [r["log2fc"] for r in de_rows],
                "p_value": [r["p_value"] for r in de_rows],
                "q_value": [r["q_value"] for r in de_rows],
            }
        ),
        pq_file,
    )
    pq_sha = file_sha256(pq_file)

    sidecar_payload = {
        "axis_labels": {"x": "log2 fold change", "y": "-log10(q)"},
        "transformations": ["DESeq2 Wald", "BH FDR"],
        "sample_count": 6,
        "donor_count": 6,
        "columns": ["gene_id", "log2fc", "p_value", "q_value"],
        "rows": [[r["gene_id"], r["log2fc"], r["p_value"], r["q_value"]] for r in de_rows],
    }
    sidecar_file = workspace / "fx_sidecar.json"
    sidecar_file.write_bytes(canonical(sidecar_payload))
    verify_plot_sidecar(sidecar_file, "json")

    png_file = workspace / "fx_volcano.png"
    png_bytes = _make_png_bytes()
    png_file.write_bytes(png_bytes)

    report_file = workspace / "fx_render_report.json"
    report_file.write_bytes(canonical({"plot": {"source_table_sha256": pq_sha}}))

    def _publish_run(run_id: str, sidecar_path: Path, render_report_path: Path) -> tuple[dict, dict]:
        plan_obj = {
            "session_id": sid,
            "branch_id": "primary",
            "plan_id": run_id,
            "plan_kind": "tier1_kernel",
            "execution_lane": "tier1_curated",
            "epistemic_purpose": "exploratory",
            "exploratory_only": True,
            "data_classification": "synthetic",
            "session_roots": [reg["artifact"]["sha256"]],
            "input_bindings": {"expression": reg["artifact"]},
            "kernel": {"kernel_id": "bulk_de", "version": "1", "parameters": {}},
            "runtime_pin": {"steps": {"root": {"oci_image_digest": "sha256:" + "0" * 64}}},
        }
        plan_id, plan_sha = ctx.jobs.freeze(plan_obj)
        row = {
            "session_id": sid,
            "run_id": run_id,
            "status": "completed",
            "plan_id": plan_id,
            "plan_sha256": plan_sha,
            "plan": {**plan_obj, "plan_id": plan_id},
        }
        run_dir = workspace / "runs" / run_id / "control-plane"
        run_dir.mkdir(parents=True, exist_ok=True)
        files = {
            "statistics": (
                {
                    "sha256": pq_sha,
                    "size_bytes": pq_file.stat().st_size,
                    "kind": "table",
                    "format": "parquet",
                    "representation_class": "derived_summary",
                    "claim_tier": "L1_execution_verified",
                },
                pq_file,
                {},
            ),
            "volcano": (
                {
                    "sha256": file_sha256(png_file),
                    "size_bytes": png_file.stat().st_size,
                    "kind": "figure",
                    "format": "png",
                    "representation_class": "derived_summary",
                    "claim_tier": "L1_execution_verified",
                },
                png_file,
                {"sidecar_port": "volcano_sidecar"},
            ),
            "volcano_sidecar": (
                {
                    "sha256": file_sha256(sidecar_path),
                    "size_bytes": sidecar_path.stat().st_size,
                    "kind": "plot_sidecar",
                    "format": "json",
                    "representation_class": "derived_summary",
                    "claim_tier": "L1_execution_verified",
                },
                sidecar_path,
                {},
            ),
            "render_report": (
                {
                    "sha256": file_sha256(render_report_path),
                    "size_bytes": render_report_path.stat().st_size,
                    "kind": "table",
                    "format": "json",
                    "representation_class": "derived_summary",
                    "claim_tier": "L1_execution_verified",
                },
                render_report_path,
                {},
            ),
        }
        result = {"metrics": {"genes": 2}, "tables": [], "limitations": ["Synthetic test fixture."]}
        with ctx.authority.daemon_transaction() as db:
            db.execute(
                """INSERT INTO scientific_daemon_runs(run_id,session_id,plan_id,plan_sha256,
                profile,pool,memory_mb,deadline_sec,status,started_at,updated_at,cleanup_state)
                VALUES(?,?,?,?,'fixture','cpu',100,10,'completed',1,2,'confirmed')""",
                (run_id, sid, plan_id, plan_sha),
            )
            published = receipts.publish(ctx, db, row, files, result, run_dir)
            db.execute(
                "UPDATE scientific_daemon_runs SET receipt_json=? WHERE run_id=?",
                (canonical(published).decode("utf-8"), run_id),
            )
        return published, files["statistics"][0]

    receipt_ok, table_ref = _publish_run("1" * 32, sidecar_file, report_file)
    assert len(receipt_ok["figure_artifacts"]) == 1
    pairs = ctx.authority.daemon_read(
        lambda db: review_evidence.figures(ctx, db, receipt_ok, receipt_ok["outputs"]["statistics"])
    )
    assert len(pairs) == 1 and pairs[0], "Expected valid figure pair descriptor"
    pair = pairs[0]
    assert pair["expected_numeric_sha256"] == receipt_ok["outputs"]["volcano_sidecar"]["sha256"]
    assert pair["opener"](pair["figure"]).read() == png_bytes

    # Tampered sidecar rows must fail Parquet replay parity (expected_numeric_sha256 is None)
    bad_sidecar = workspace / "fx_sidecar_mismatch.json"
    bad_sidecar.write_bytes(
        canonical({**sidecar_payload, "rows": [["G1", 99.0, 0.001, 0.005], ["G2", -1.5, 0.02, 0.04]]})
    )
    receipt_mismatch, _ = _publish_run("2" * 32, bad_sidecar, report_file)
    mismatch_pairs = ctx.authority.daemon_read(
        lambda db: review_evidence.figures(ctx, db, receipt_mismatch, receipt_mismatch["outputs"]["statistics"])
    )
    assert len(mismatch_pairs) == 1
    assert mismatch_pairs[0].get("expected_numeric_sha256") is None

    # Mismatched source_table_sha256 in render_report must veto the figure pair ({})
    bad_report = workspace / "fx_bad_report.json"
    bad_report.write_bytes(canonical({"plot": {"source_table_sha256": "f" * 64}}))
    receipt_vetoed, _ = _publish_run("3" * 32, sidecar_file, bad_report)
    vetoed_pairs = ctx.authority.daemon_read(
        lambda db: review_evidence.figures(ctx, db, receipt_vetoed, receipt_vetoed["outputs"]["statistics"])
    )
    assert vetoed_pairs == [{}]

    # Keep fixture helper exercised on its own render_report if present
    assert fixture is not None


@pytest.mark.wal
def test_tier1_kernel_emits_figure_artifacts_and_include_figure_preview(workspace_tmp_path: Path, monkeypatch) -> None:
    from devbench.mcp import execution, registry_execution

    workspace = workspace_tmp_path / "work"
    inputs = workspace_tmp_path / "inputs"
    workspace.mkdir(mode=0o700)
    inputs.mkdir(mode=0o700)

    samples = [f"s{i}" for i in range(6)]
    genes = [f"g{i}" for i in range(12)]
    expr = inputs / "expr.csv"
    expr.write_text(
        "gene," + ",".join(samples) + "\n"
        + "".join(f"{g}," + ",".join("5.0" for _ in samples) + "\n" for g in genes),
        encoding="utf-8",
    )
    meta = inputs / "meta.csv"
    meta.write_text(
        "sample_id,unit,condition\n"
        + "".join(f"{s},donor-{i},{'a' if i < 3 else 'b'}\n" for i, s in enumerate(samples)),
        encoding="utf-8",
    )
    ref_file = inputs / "sets.json"
    ref_file.write_text(json.dumps({"SetA": genes[:6], "SetB": genes[6:]}), encoding="utf-8")

    ctx = ControlPlane(
        SimpleNamespace(jobs=JobStore(workspace), input_root=inputs, mounted_image_id=None),
        config={"offline_only": False},
    )
    p_expr = _admission_payload(expr, "synthetic", "primary_cohort")
    p_expr["representation_class"] = "size_factor_normalized"
    p_expr["provenance_declaration"]["count_provenance"] = "size-factor normalized expression"
    r1 = register_investigation_input(ctx, p_expr)
    sid = r1["session_id"]

    p_meta = _admission_payload(meta, "synthetic", "primary_cohort", file_kind="metadata", rep_class="metadata_only")
    p_meta["session_id"] = sid
    p_meta["expected_revision"] = r1["revision"]
    r2 = register_investigation_input(ctx, p_meta)

    p_ref = _admission_payload(ref_file, "synthetic", "gene_set_collection")
    p_ref["session_id"] = sid
    p_ref["expected_revision"] = r2["revision"]
    r3 = register_investigation_input(ctx, p_ref)

    image = sorted(registry.pins.pathway_kernel_images())[0]

    def _fake_mounted_container(stage: Path, **kwargs):
        req_sha = kwargs["request_sha"]
        pathway_res = {
            "format": "devbench.rna-pathway-result/1",
            "status": "completed",
            "method": "camera",
            "request_sha256": req_sha,
            "tested_gene_count": 12,
            "attempted_set_count": 2,
            "tested_set_count": 2,
            "assumptions": ["Synthetic pathway fixture."],
            "claim_scope": "receipt_bound_enrichment",
            "causal_binding_evidence": "unassessed",
            "clinical_release_allowed": False,
            "results": [
                {
                    "set_id": "SetA",
                    "tested_members": 6,
                    "status": "estimated",
                    "direction": "up",
                    "p_value": 0.01,
                    "q_value": 0.02,
                    "score": 2.4,
                },
                {
                    "set_id": "SetB",
                    "tested_members": 6,
                    "status": "estimated",
                    "direction": "down",
                    "p_value": 0.25,
                    "q_value": 0.25,
                    "score": -0.8,
                },
            ],
        }
        raw = json.dumps(pathway_res).encode("utf-8")
        (stage / "outputs" / "results.json").write_bytes(raw)
        (stage / "outputs" / "summary.json").write_bytes(
            json.dumps(
                {
                    "status": "completed",
                    "request_sha256": req_sha,
                    "output_sha256": {"results.json": hashlib.sha256(raw).hexdigest()},
                }
            ).encode("utf-8")
        )
        return {"cleanup_confirmed": True, "error_type": None, "platform": "linux/arm64"}

    monkeypatch.setattr(registry_execution, "run_mounted_container", _fake_mounted_container)

    plan = {
        "session_id": sid,
        "branch_id": "primary",
        "plan_id": "k" * 32,
        "plan_kind": "tier1_kernel",
        "execution_lane": "tier1_curated",
        "epistemic_purpose": "exploratory",
        "exploratory_only": True,
        "data_classification": "synthetic",
        "input_root": str(inputs),
        "session_roots": [r1["artifact"]["sha256"], r2["artifact"]["sha256"], r3["artifact"]["sha256"]],
        "input_bindings": {
            "expression": r1["artifact"],
            "metadata": r2["artifact"],
            "reference": r3["artifact"],
        },
        "kernel": {
            "kernel_id": "rna_pathway_camera",
            "version": "1",
            "parameters": {
                "condition_column": "condition",
                "biological_unit_column": "unit",
                "numerator": "b",
                "denominator": "a",
            },
        },
        "runtime_pin": {
            "oci_image_digest": image,
            "steps": {"root": {"oci_image_digest": image}},
            "required_representations": ["size_factor_normalized", "metadata_only", "reference_only"],
        },
    }
    plan_id, plan_sha = ctx.jobs.freeze(plan)
    plan["plan_id"] = plan_id
    rid = "9" * 32
    import os

    import psutil

    with ctx.authority.daemon_transaction() as db:
        db.execute(
            """INSERT INTO scientific_daemon_runs(run_id,session_id,plan_id,plan_sha256,
            profile,pool,memory_mb,deadline_sec,status,pid,create_time,started_at,updated_at,cleanup_state)
            VALUES(?,?,?,?,'fixture','cpu',100,10,'running',?,?,1,2,'confirmed')""",
            (rid, sid, plan_id, plan_sha, os.getpid(), psutil.Process().create_time()),
        )
    out_dir = workspace / "runs" / rid / "control-plane" / "root"
    out_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    bindings = {
        port: ctx.artifact(sid, ref["artifact_id"], ref["sha256"])
        for port, ref in plan["input_bindings"].items()
    }
    kernel_out = registry.execute_kernel(ctx.jobs, rid, plan, bindings, out_dir, ctx=ctx)
    collected = execution._collect(out_dir, kernel_out["files"], "")
    row = {
        "session_id": sid,
        "run_id": rid,
        "status": "completed",
        "plan_id": plan_id,
        "plan_sha256": plan_sha,
        "plan": plan,
    }
    with ctx.authority.daemon_transaction() as db:
        db.execute("UPDATE scientific_daemon_runs SET status='completed' WHERE run_id=?", (rid,))
        published = receipts.publish(ctx, db, row, collected, kernel_out, out_dir.parent)
        db.execute(
            "UPDATE scientific_daemon_runs SET receipt_json=? WHERE run_id=?",
            (canonical(published).decode("utf-8"), rid),
        )

    assert published["figure_artifacts"], "Tier 1 kernel receipt must emit non-empty figure_artifacts"
    receipt_without_preview = receipts.get_run_receipt(ctx, {"session_id": sid, "run_id": rid})
    assert receipt_without_preview["figure_artifacts"]
    assert "figure_preview" not in receipt_without_preview or receipt_without_preview["figure_preview"] is None

    receipt_with_preview = receipts.get_run_receipt(
        ctx, {"session_id": sid, "run_id": rid, "include_figure_preview": True}
    )
    preview = receipt_with_preview.get("figure_preview")
    assert isinstance(preview, str) and preview.startswith("data:image/png;base64,"), (
        "get_run_receipt(..., include_figure_preview=True) must attach base64 PNG figure_preview"
    )
    decoded = base64.b64decode(preview.split(",", 1)[1])
    assert decoded.startswith(b"\x89PNG")


# ---------------------------------------------------------------------------
# 2. Static Exports & Thesis Package v2
# ---------------------------------------------------------------------------


def test_static_plot_exports_png_pdf_svg_have_finite_metadata() -> None:
    workspace = build_scientific_workspace_fixture()
    panel = workspace["panels"][0]
    req = {"panel_id": panel["id"], "scope": "complete"}
    cov = export_coverage(workspace, req)
    assert cov["format"] == "devbench.scientific-plot-export/1"

    png_bytes = render_scientific_plot(workspace, req, format="png")
    assert png_bytes.startswith(b"\x89PNG")
    with Image.open(io.BytesIO(png_bytes)) as img:
        meta_png = json.loads(img.info["Description"], parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
    assert meta_png["axes"] == panel["axes"]
    assert json.dumps(meta_png, allow_nan=False)

    pdf_bytes = render_scientific_plot(workspace, req, format="pdf")
    assert pdf_bytes.startswith(b"%PDF-") and pdf_bytes.rstrip().endswith(b"%%EOF")

    svg_bytes = render_scientific_plot(workspace, req, format="svg")
    svg_root = ET.fromstring(svg_bytes)
    desc = svg_root.find(".//{http://purl.org/dc/elements/1.1/}description")
    assert desc is not None and desc.text
    meta_svg = json.loads(desc.text, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
    assert meta_svg["source_rows"] == panel["rows"]
    assert json.dumps(meta_svg, allow_nan=False)


@pytest.mark.wal
def test_thesis_package_v2_figure_pairing_and_clinical_release_false(workspace_tmp_path: Path) -> None:
    workspace = build_scientific_workspace_fixture()
    panel = workspace["panels"][0]
    png_bytes = render_scientific_plot(workspace, {"panel_id": panel["id"], "scope": "complete"}, format="png")
    sidecar_payload = {
        "axis_labels": {"x": panel["axes"]["x"]["label"], "y": panel["axes"]["y"]["label"]},
        "transformations": [panel["axes"]["x"]["transform"], panel["axes"]["y"]["transform"]],
        "sample_count": 4,
        "donor_count": 4,
        "columns": ["feature_label", "x", "y"],
        "rows": [[r["id"], r["x"], r["y"]] for r in panel["rows"] if r["x"] is not None and r["y"] is not None][:20],
    }
    sidecar_bytes = canonical(sidecar_payload)

    manifest_in = {
        "question": "Does expression differ between synthetic conditions?",
        "lineage_id": "tier3-thesis-study",
        "adaptive_root_sha256": "a" * 64,
        "privacy_floor": "synthetic",
        "outcome": "completed",
        "ledger_revision": 1,
        "figures": [
            {
                "image": "figures/figure-01.png",
                "numeric_sidecar": "figures/figure-01.json",
                "image_sha256": hashlib.sha256(png_bytes).hexdigest(),
                "data_sha256": hashlib.sha256(sidecar_bytes).hexdigest(),
                "plot_state": {
                    "rendered": True,
                    "render_verified": True,
                    "image_accessible": True,
                    "scientific_assessment": "assessed",
                    "matched_threats": [],
                },
            }
        ],
    }
    records = {
        pkg.FINDINGS: {"findings": ["Synthetic differential contrast completed."]},
        pkg.PATHS["execution_dag_path"]: {"attempt_history": [{"step_id": "fit", "status": "completed"}]},
        pkg.PATHS["data_inventory_path"]: {"observed": ["4 synthetic donors"]},
        pkg.PATHS["aim_lifecycle_path"]: {"research_aims": []},
    }
    artifacts = {
        "figures/figure-01.png": png_bytes,
        "figures/figure-01.json": sidecar_bytes,
    }
    package_dir = workspace_tmp_path / "thesis-v2"
    seal = pkg.write_snapshot_package(
        package_dir,
        manifest=manifest_in,
        records=records,
        artifacts=artifacts,
        revision_fence=lambda: None,
    )
    verified = verify_thesis_package(package_dir, seal["root_sha256"])
    assert verified["valid"] is True

    written_manifest = json.loads((package_dir / pkg.MANIFEST).read_text(encoding="utf-8"))
    assert written_manifest["clinical_release_allowed"] is False
    assert written_manifest["figures"][0]["plot_state"]["render_verified"] is True
    assert (package_dir / "figures/figure-01.png").is_file()
    assert (package_dir / "figures/figure-01.json").is_file()

    # Unpaired figure file in figures/ must be rejected
    (package_dir / "figures/figure-99.png").write_bytes(png_bytes)
    with pytest.raises(ValueError):
        verify_thesis_package(package_dir, seal["root_sha256"])


# ---------------------------------------------------------------------------
# 3. Standalone HTML Report & Biology Dashboard
# ---------------------------------------------------------------------------


def test_standalone_html_report_runs_offline_without_plotly_pkg(tmp_path: Path) -> None:
    # Verify .venv truly lacks external plotly pip package (M3 must use repo plotly-strict.min.js.gz)
    assert importlib.util.find_spec("plotly") is None
    assert "plotly" not in sys.modules

    returned = build_html_report_store(tmp_path / "html-store")
    if (returned / "identity.json").exists():
        store_root = returned
    elif (returned / "checkpoints" / "identity.json").exists():
        store_root = returned / "checkpoints"
    else:
        raise AssertionError(f"Unexpected store layout returned by build_html_report_store: {returned}")
    identity = json.loads((store_root / "identity.json").read_text(encoding="utf-8"))["identity"]
    store = CheckpointStore(store_root, identity)

    out_dir = (tmp_path / "html-out").resolve()
    summary = write_interactive_figures(store, ["ctrl"], out_dir, batch_key="batch", include_kde=True)
    assert summary["plotly_javascript"] == "embedded_inline"
    assert (out_dir / "interactive.html").is_file()
    assert (out_dir / "interactive-data.json").is_file()

    # Ensure strict finite JSON
    interactive_data = json.loads(
        (out_dir / "interactive-data.json").read_text(encoding="utf-8"),
        parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)),
    )
    assert set(interactive_data) >= {"embedding", "QC", "confidence", "qc_distributions"}

    html_text = (out_dir / "interactive.html").read_text(encoding="utf-8")
    assert "Plotly.newPlot" in html_text
    assert "showSendToCloud:false" in html_text
    assert 'modeBarButtonsToRemove:["toImage","sendChartToCloud"]' in html_text
    assert "devbench-plot-data" in html_text
    parser = _RemoteAssetParser()
    parser.feed(html_text)
    assert parser.external_urls == []

    # Pair with minimal embedded notebook.html + figures/interactive-data.json to verify verify_html()
    nb_root = (tmp_path / "nb-root").resolve()
    (nb_root / "figures").mkdir(parents=True)
    (nb_root / "notebook.ipynb").write_text("{}", encoding="utf-8")
    (nb_root / "figures" / "interactive-data.json").write_text(
        (out_dir / "interactive-data.json").read_text(encoding="utf-8"),
        encoding="utf-8",
    )
    tiny_png_b64 = base64.b64encode(_make_png_bytes(8, 8)).decode("ascii")
    (nb_root / "notebook.html").write_text(
        f"<!doctype html><html><body><img src='data:image/png;base64,{tiny_png_b64}'>{html_text}</body></html>",
        encoding="utf-8",
    )
    html_check = verify_html(nb_root)
    assert html_check["passed"] is True, html_check


def test_biology_dashboard_self_contained_index_html(tmp_path: Path) -> None:
    catalog = load_biology_catalog()
    recipes = tuple(default_biology_recipe(t.cases[0].case_id) for t in catalog.templates[:2])
    plan = BiologyStudyPlan(
        study_id="tier3-bio-dashboard",
        blinding_nonce="b" * 64,
        catalog_sha256=content_sha256(catalog.model_dump(mode="json")),
        recipes=recipes,
    )
    dash_dir = (tmp_path / "bio-dash").resolve()
    dash_res = build_biology_dashboard(plan, None, dash_dir, catalog=catalog)
    index_html = Path(dash_res["paths"]["html"]).read_text(encoding="utf-8")
    dash_parser = _RemoteAssetParser()
    dash_parser.feed(index_html)
    assert dash_parser.external_urls == []
    dash_summary = json.loads(
        Path(dash_res["paths"]["summary"]).read_text(encoding="utf-8"),
        parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)),
    )
    assert dash_summary["privacy_status"] == "public_summary"


# ---------------------------------------------------------------------------
# 4. Private / Clinical Redaction Across MCP vs Offline Companion Studio
# ---------------------------------------------------------------------------


@pytest.mark.wal
def test_private_clinical_redacted_over_mcp_even_offline_and_gated_in_studio(
    workspace_tmp_path: Path, monkeypatch
) -> None:
    sentinel = "SENTINEL_PHI_DO_NOT_LEAK_9445"
    priv_dir = workspace_tmp_path / "private-inputs"
    priv_dir.mkdir(mode=0o700)
    fixture = build_private_clinical_fixture(priv_dir, sentinel=sentinel)

    # Resolve CSV/JSON input files from fixture
    csv_path = _resolve_path_from_fixture(fixture, ("csv_path", "counts_path", "clinical_csv", "metadata_path"), ".csv")
    sidecar_bad = workspace_tmp_path / "clinical_sidecar.json"
    sidecar_bad.write_text(
        json.dumps(
            {
                "axis_labels": {"x": "patientID", "y": "mean"},
                "transformations": ["raw"],
                "sample_count": 2,
                "donor_count": 2,
                "columns": ["patientID", "mean"],
                "rows": [[sentinel, 1.5]],
            }
        ),
        encoding="utf-8",
    )
    with pytest.raises(OperationBlocked, match="scientific_refusal"):
        verify_plot_sidecar(sidecar_bad, "json")

    work = workspace_tmp_path / "mcp-work"
    work.mkdir(mode=0o700)
    # Even when ctx.offline_only=True, MCP external tools must block private/clinical data
    ctx = ControlPlane(
        SimpleNamespace(jobs=JobStore(work), input_root=priv_dir, mounted_image_id=None),
        config={"offline_only": True},
        studio_url="http://127.0.0.1:8765",
    )

    adm = _admission_payload(csv_path, "clinical", "primary_cohort")
    with pytest.raises(OperationBlocked, match="private_data_local_studio_only") as exc_inspect:
        inspect_inputs(ctx, {"inputs": [{k: v for k, v in adm["input"].items() if k != "investigation_role"}]})
    assert sentinel not in str(exc_inspect.value)

    reg = register_investigation_input(ctx, adm)
    assert reg["private_tainted"] is True
    assert reg["artifact"] is None
    assert sentinel not in json.dumps(reg)
    sid = reg["session_id"]

    state = list_investigation_state(ctx, {"session_id": sid})
    assert state["redacted"] is True
    assert sentinel not in json.dumps(state)

    opaque = reg["opaque_artifact"]
    with pytest.raises(OperationBlocked, match="private_data_local_studio_only") as exc_query:
        query_artifact_table(
            ctx,
            {"session_id": sid, "artifact_id": opaque["artifact_id"], "artifact_sha256": opaque["sha256"]},
        )
    assert sentinel not in str(exc_query.value)

    with pytest.raises(OperationBlocked, match="private_data_local_studio_only") as exc_receipt:
        receipts.get_run_receipt(ctx, {"session_id": sid, "run_id": "a" * 32, "include_figure_preview": True})
    assert sentinel not in str(exc_receipt.value)

    # Studio offline_only=False vs offline_only=True route gate
    studio_work = workspace_tmp_path / "studio"
    studio_inputs = workspace_tmp_path / "studio-in"
    studio_inputs.mkdir(mode=0o700)
    app = WorkbenchService(studio_work, [studio_inputs], enable_scientific=True, offline_only=False)
    try:
        with _running_studio(app) as (server, port):
            # Non-offline Studio must block private/local Plotly & motor-umap routes (403)
            for path in (
                f"/api/scientific/adaptive/{'a' * 32}/motor-umap/{'b' * 64}/plotly",
                f"/api/scientific/adaptive/{'a' * 32}/comparison/{'b' * 64}/plotly",
                f"/api/scientific/adaptive/{'a' * 32}/receipt-plot/{'c' * 32}/0/{'b' * 64}/plotly",
            ):
                status, body, _ = _studio_http(port, path, token=server.daemon_token)
                assert status == 403, (path, status, body)
                assert sentinel.encode() not in body

            # Seed a real private retained_comparison Plotly companion on Studio
            from devbench.platform.workbench_retained_comparison import (
                retain_local_comparison,
            )

            comp_sid = "1" * 32
            comp_pid = "2" * 32
            comp_inv_id = "3" * 32
            comp_result_ref = "a" * 64
            comp_profiles = [
                {"sha256": "f" * 64, "size_bytes": 172, "filename": "e09.h5ad"},
                {"sha256": "c" * 64, "size_bytes": 294, "filename": "e10.h5ad"},
            ]
            comp_plan = {
                "session_id": comp_sid,
                "plan_id": comp_pid,
                "data_classification": "private",
                "profiles": comp_profiles,
            }
            _, comp_psha = JobStore(studio_work).freeze(comp_plan)
            monkeypatch.setattr(
                "devbench.platform.workbench_retained_comparison.ensure_adaptive_binding",
                lambda _app, req_sid: SimpleNamespace(
                    delivery=SimpleNamespace(context_id=f"plugin-scientist-{comp_sid}"),
                    require_owner=lambda _scientific: (comp_plan, None),
                )
                if req_sid == comp_sid
                else None,
            )
            comp_answer = {
                "binding": {"result_ref": comp_result_ref},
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
            comp_record = {
                "id": comp_inv_id,
                "status": "completed",
                "request": {"motor_program_comparison": True},
                "description_operation": {"result_ref": comp_result_ref, "worker_cleanup_verified": True},
                "source_profiles": list(comp_profiles),
                "turns": [{"kind": "dataset_answer", "content": comp_answer}],
            }
            orig_get = app.investigations.get
            app.investigations.get = lambda identity: comp_record if identity == comp_inv_id else orig_get(identity)

            bundle = workspace_tmp_path / "comp-bundle"
            bundle.mkdir(mode=0o700)
            comp_png = _make_png_bytes(16, 16)
            (bundle / "comparison.png").write_bytes(comp_png)
            comp_fig_bytes = json.dumps(
                {"data": [{"type": "scatter", "mode": "markers", "x": [1.0, 2.0], "y": [3.0, 4.0]}]}
            ).encode("utf-8")
            comp_fig_sha = hashlib.sha256(comp_fig_bytes).hexdigest()
            (bundle / "comparison.figure.json").write_bytes(comp_fig_bytes)
            comp_manifest = {
                "format": "devbench.retained-comparison/1",
                "session_id": comp_sid,
                "plan_id": comp_pid,
                "plan_sha256": comp_psha,
                "investigation_id": comp_inv_id,
                "result_ref": comp_result_ref,
                "title": "Private local comparison",
                "states": [{"label": "State A", "counts": [15, 30]}, {"label": "State B", "counts": [5, 70]}],
                "figures": [
                    {
                        "title": "Private scatter",
                        "filename": "comparison.png",
                        "sha256": hashlib.sha256(comp_png).hexdigest(),
                        "plotly": {"filename": "comparison.figure.json", "sha256": comp_fig_sha},
                    }
                ],
                "limitations": ["Private offline Studio check."],
            }
            comp_manifest_path = bundle / "comparison.json"
            comp_manifest_path.write_text(json.dumps(comp_manifest), encoding="utf-8")
            app.offline_only = True
            retain_local_comparison(app, comp_manifest_path)

            seeded_plotly_path = f"/api/scientific/adaptive/{comp_sid}/comparison/{comp_fig_sha}/plotly"
            app.offline_only = False
            st_non_offline, body_non_offline, _ = _studio_http(
                port, seeded_plotly_path, token=server.daemon_token
            )
            assert st_non_offline == 403, (seeded_plotly_path, st_non_offline, body_non_offline)
            assert sentinel.encode() not in body_non_offline

            # Offline local Companion Studio (offline_only=True) permits local graph/Plotly route evaluation
            # (unseeded session returns explicit 404 KeyError rather than 403/500; seeded private figure returns 200)
            app.offline_only = True
            st_off, body_off, _ = _studio_http(
                port,
                f"/api/scientific/adaptive/{'a' * 32}/motor-umap/{'b' * 64}/plotly",
                token=server.daemon_token,
            )
            assert st_off == 404, (st_off, body_off)
            assert json.loads(body_off)["error"] == "KeyError"

            st_seeded, body_seeded, _ = _studio_http(
                port, seeded_plotly_path, token=server.daemon_token
            )
            assert st_seeded == 200, (seeded_plotly_path, st_seeded, body_seeded)
            assert b"Plotly" in body_seeded
            assert sentinel.encode() not in body_seeded
    finally:
        app.close()


def test_b_open_tier2_exploratory_plot_evidence_and_lane_tags(workspace_tmp_path: Path) -> None:
    """B_OPEN Tier 2 verifies exploratory_plot_evidence (devbench.exploratory-plot-data/1 + PNG) and tier2_artifacts."""
    from devbench.core.protected_partitions import PartitionVault
    from devbench.engine import exploratory_plot_evidence, tier2_artifacts

    # 1. Verify Tier 2 lane tags keep exploratory lane and clinical_release_allowed == False
    assert tier2_artifacts.LANE_TAGS["execution_lane"] == "tier2_exploratory"
    assert tier2_artifacts.LANE_TAGS["exploratory_only"] is True
    assert tier2_artifacts.LANE_TAGS["clinical_release_allowed"] is False

    # 2. Verify tier2_artifacts.validate_ports requires structured plot_sidecar for PNG figure outputs
    port_dir = workspace_tmp_path / "b-open-ports"
    port_dir.mkdir(mode=0o700)
    png_bytes = _make_png_bytes(24, 16)
    png_path = port_dir / "exploratory.png"
    png_path.write_bytes(png_bytes)
    sidecar_path = port_dir / "plot_sidecar.json"
    sidecar_path.write_text(
        json.dumps(
            {
                "plotted_statistics": [{"group": "A", "median": 1.25}],
                "axis_labels": {"x": "Condition", "y": "Expression"},
                "sample_count": 4,
                "donor_count": 4,
                "transformations": ["log1p"],
            },
            allow_nan=False,
        ),
        encoding="utf-8",
    )
    contract = {
        "outputs": {
            "figure": {"artifact_type": "file", "path": "/outputs/exploratory.png", "required": True},
            "plot_sidecar": {"artifact_type": "json", "path": "/outputs/plot_sidecar.json", "required": True},
        },
        "execution": {"max_output_bytes": 100_000},
    }
    step = SimpleNamespace(
        outputs=[
            SimpleNamespace(name="figure", artifact_kind="figure"),
            SimpleNamespace(name="plot_sidecar", artifact_kind="table"),
        ]
    )
    with pytest.raises(ValueError, match="manifest"):
        tier2_artifacts.validate_ports(contract, step, {"figure": png_path})
    hashes = tier2_artifacts.validate_ports(contract, step, {"figure": png_path, "plot_sidecar": sidecar_path})
    assert set(hashes) == {"exploratory.png", "plot_sidecar.json"}

    # 3. Verify exploratory_plot_evidence (devbench.exploratory-plot-data/1 + PNG pairing + rejections)
    vault = PartitionVault(workspace_tmp_path / "vault")
    fig_sha = vault.put(png_bytes)
    valid_data = {
        "format": "devbench.exploratory-plot-data/1",
        "figure_sha256": fig_sha,
        "columns": ["x", "y"],
        "rows": [[0.0, 1.25], [1.0, 2.50]],
    }
    num_sha = vault.put(json.dumps(valid_data, allow_nan=False).encode("utf-8"))
    fake_exec = SimpleNamespace(training=vault)
    fig_art = SimpleNamespace(sha256=fig_sha, version_id="v1", kind="figure", representation="figure")
    num_art = SimpleNamespace(sha256=num_sha, version_id="v1", kind="table", representation="table")

    fig_proof = exploratory_plot_evidence._figure_check(
        fake_exec, fig_art, {"path": "/outputs/exploratory.png", "artifact_type": "file"}
    )
    assert fig_proof["status"] == "verified_png_decode"
    assert fig_proof["width"] == 24 and fig_proof["height"] == 16

    num_proof = exploratory_plot_evidence._numeric_check(
        fake_exec, num_art, {"path": "/outputs/plot_data.json"}, fig_sha
    )
    assert num_proof["status"] == "verified"
    assert num_proof["row_count"] == 2 and num_proof["column_count"] == 2

    proj = exploratory_plot_evidence._projection(fig_proof, num_proof, receipt_sha256="r" * 64)
    assert proj["format"] == "devbench.exploratory-plot-inspection/1"
    assert proj["claimed_scope"] == "exploratory_only"
    assert proj["diagnostic_plot_state"]["render_verified"] is True
    assert proj["diagnostic_plot_state"]["scientific_assessment"] == "pending"

    # Rejection cases: mismatched figure_sha256, NaN, non-numeric row, wrong format, invalid PNG
    bad_sidecars = [
        {**valid_data, "figure_sha256": "0" * 64},
        {**valid_data, "rows": [[0.0, float("nan")]]},
        {**valid_data, "rows": [["not-a-number", 1.0]]},
        {**valid_data, "format": "devbench.wrong-format/1"},
        {**valid_data, "rows": []},
    ]
    for bad in bad_sidecars:
        bad_bytes = json.dumps(bad, allow_nan=True).encode("utf-8")
        with pytest.raises(ValueError):
            exploratory_plot_evidence._numeric_shape(bad_bytes, ".json", fig_sha)
        bad_sha = vault.put(bad_bytes)
        bad_art = SimpleNamespace(sha256=bad_sha, version_id="v1", kind="table", representation="table")
        bad_num = exploratory_plot_evidence._numeric_check(
            fake_exec, bad_art, {"path": "/outputs/bad_data.json"}, fig_sha
        )
        assert bad_num["status"] == "invalid"
        bad_proj = exploratory_plot_evidence._projection(fig_proof, bad_num)
        assert bad_proj["diagnostic_plot_state"]["scientific_assessment"] == "unavailable"

    bad_png_sha = vault.put(b"NOT_A_PNG")
    bad_fig_art = SimpleNamespace(sha256=bad_png_sha, version_id="v1", kind="figure", representation="figure")
    bad_fig = exploratory_plot_evidence._figure_check(
        fake_exec, bad_fig_art, {"path": "/outputs/bad.png", "artifact_type": "file"}
    )
    assert bad_fig["status"] == "invalid_or_unavailable"
