"""Milestone M3 regression & integration tests for MCP plotting, sidecars, HTML, Thesis v2 & B_OPEN."""

from __future__ import annotations

import base64
import hashlib
import json
from pathlib import Path
from types import SimpleNamespace

import pyarrow as pa
import pyarrow.parquet as pq
import pytest
from jsonschema import Draft202012Validator

from devbench.core._hashing import contract_json_bytes
from devbench.engine import exploratory_plot_evidence, tier2_artifacts
from devbench.engine.workflow_operations import OperationBlocked
from devbench.mcp import (
    execution,
    kernel_figures,
    plot_sidecars,
    receipts,
    registry,
    research_package,
    review_evidence,
)
from devbench.mcp.context import ControlPlane
from devbench.mcp.schemas import PAYLOAD_BYTES, validator
from devbench.platform.plugin_jobs import JobStore, canonical


def test_enriched_plot_sidecar_schema_validation_and_privacy(tmp_path: Path) -> None:
    schema = plot_sidecars.plot_sidecar_schema()
    Draft202012Validator.check_schema(schema)
    for field in (
        "plot_kind",
        "capability_id",
        "chart_type",
        "title",
        "subtitle",
        "epistemic_status",
        "evidence_level",
        "tested_universe_size",
        "reference_group",
        "uncertainty_columns",
        "color_encoding",
        "layer_or_unit",
        "clinical_release_allowed",
    ):
        assert field in schema["properties"]

    enriched = {
        "axis_labels": {"x": "log2FC", "y": "-log10(q)"},
        "transformations": ["DESeq2 Wald", "BH FDR"],
        "sample_count": 6,
        "donor_count": 6,
        "columns": ["gene_symbol", "pathway_id", "cluster_label", "taxon_or_cluster", "log2fc", "q_value", "lower", "upper"],
        "rows": [["TP53", "P53_PATH", "C1", "Homo_sapiens", 1.8, 0.002, 1.1, 2.5]],
        "plot_kind": "bulk_volcano",
        "capability_id": "bulk_de",
        "chart_type": "scatter",
        "title": "Bulk DE Contrast",
        "subtitle": "Donor-replicated Wald test",
        "epistemic_status": "descriptive",
        "evidence_level": "L1",
        "tested_universe_size": 15000,
        "reference_group": "control",
        "uncertainty_columns": ["lower", "upper"],
        "color_encoding": "estimate_status",
        "layer_or_unit": "donor",
        "clinical_release_allowed": False,
    }
    assert Draft202012Validator(schema).is_valid(enriched)
    valid_path = tmp_path / "enriched.json"
    valid_path.write_bytes(contract_json_bytes(enriched))
    plot_sidecars.verify_plot_sidecar(valid_path, "json")

    bad_cases = [
        {**enriched, "clinical_release_allowed": True},
        {**enriched, "epistemic_status": "causal"},
        {**enriched, "evidence_level": "L4"},
        {**enriched, "tested_universe_size": -1},
        {**enriched, "tested_universe_size": True},
        {**enriched, "uncertainty_columns": ["missing_col"]},
        {**enriched, "title": "patientID summary"},
        {**enriched, "reference_group": "mrn_group"},
        {**enriched, "columns": ["feature_id", "log2fc"], "rows": [["ENSG1", 1.0]], "uncertainty_columns": []},
        {**enriched, "columns": ["ensembl_id", "log2fc"], "rows": [["ENSG1", 1.0]], "uncertainty_columns": []},
    ]
    for idx, bad in enumerate(bad_cases):
        p = tmp_path / f"bad_{idx}.json"
        p.write_text(json.dumps(bad), encoding="utf-8")
        with pytest.raises(OperationBlocked, match="scientific_refusal"):
            plot_sidecars.verify_plot_sidecar(p, "json")


def test_all_59_tier1_kernels_discovery_and_budget(monkeypatch) -> None:
    from devbench.mcp import runtime

    ctx = SimpleNamespace(plugin=SimpleNamespace(mounted_image_id=None))
    monkeypatch.setattr(registry, "workspace_kernels", lambda *_: {})
    monkeypatch.setattr(runtime, "available_images", lambda _, **kwargs: [])

    listing = registry.list_kernels_and_methods(ctx, {})
    assert len(listing["kernels"]) == 59
    assert all(k.get("supports_plot_sidecar") is True for k in listing["kernels"])
    assert validator("list_kernels_and_methods", output=True).is_valid(listing)

    detailed = registry.list_kernels_and_methods(
        ctx, {"include_parameter_schema": True, "kernel_limit": 20}
    )
    assert all(
        "plot_kind" in k["plot_sidecar_schema"]["properties"]
        for k in detailed["kernels"]
    )


def test_host_sidecar_builders_cover_m4_and_spatial_outputs(tmp_path: Path) -> None:
    fixtures = {
        "bulk_deconvolution": {
            "samples": [{"sample_id": "s1", "proportions": {"T_cell": 0.6, "B_cell": 0.4}, "reconstruction_rmse": 0.05}],
            "reference_donors_by_cell_type": {"T_cell": 3, "B_cell": 3},
        },
        "phenotype_prediction": {
            "metrics": {"auroc": 0.88, "brier_score": 0.12, "calibration_error": 0.04},
        },
        "spatial_svg": {
            "schema": "devbench.spatial-svg/1",
            "replication": {"n_spots": 50, "n_donors": 4},
            "sections": [
                {
                    "section_id": "sec1",
                    "sparkx_depth_conditioned": {"G1": {"p_value": 0.001, "q_value": 0.01}},
                    "sparkx_unadjusted": {"G1": {"p_value": 0.0005, "q_value": 0.005}},
                }
            ],
        },
        "cohort_meta": {
            "rows": [{"gene_id": "G1", "effect": 0.9, "se": 0.2, "p_value": 0.001, "q_value": 0.005}],
        },
        "nfcore_rnaseq": {
            "captures": [{"sample": "s1", "count": 1200}],
        },
    }
    for name, doc in fixtures.items():
        d = tmp_path / name
        d.mkdir()
        res_path = d / ("custody.json" if name == "nfcore_rnaseq" else "result.json")
        res_path.write_bytes(contract_json_bytes(doc))
        port = "custody" if name == "nfcore_rnaseq" else "result"
        files = {port: {"path": res_path, "kind": "table", "format": "json", "representation_class": "derived_summary"}}
        out_files, tables = kernel_figures.emit_kernel_figure_artifacts(
            name, d, files, run_id="1" * 32
        )
        assert "plot_sidecar" in out_files
        assert "figure" in out_files and out_files["figure"]["format"] == "png"
        assert "render_report" in out_files and out_files["render_report"]["format"] == "json"
        assert Path(out_files["figure"]["path"]).read_bytes().startswith(b"\x89PNG")
        assert tables and tables[0]["rows"]


def _admission(path: Path, *, file_kind: str, rep_class: str, role: str = "primary_cohort", extra_prov: dict | None = None) -> dict:
    raw = path.read_bytes()
    return {
        "input": {
            "path": str(path),
            "sha256": hashlib.sha256(raw).hexdigest(),
            "size_bytes": len(raw),
            "format": path.suffix.lstrip(".").lower(),
            "file_kind": file_kind,
            "data_classification": "synthetic",
            "investigation_role": role,
        },
        "representation_class": rep_class,
        "provenance_declaration": {
            "origin": "user_declaration",
            "source": "synthetic fixture",
            "count_provenance": "raw nonnegative integer counts" if rep_class == "count_1_raw_counts" else "derived",
            **(extra_prov or {}),
        },
    }


@pytest.mark.wal
def test_bulk_de_figure_parquet_replay_and_thesis_package(workspace_tmp_path: Path, monkeypatch) -> None:
    import os

    import psutil

    from devbench.mcp import registry_bulk, registry_execution, runtime
    from devbench.mcp.intake import register_investigation_input
    from devbench.mcp.planning import freeze_analysis_plan

    workspace = workspace_tmp_path / "work"
    inputs = workspace_tmp_path / "inputs"
    workspace.mkdir(mode=0o700)
    inputs.mkdir(mode=0o700)

    expr = inputs / "counts.csv"
    expr.write_text("gene,s0,s1,s2,s3\ng0,10,12,40,45\ng1,20,22,21,19\n", encoding="utf-8")
    meta = inputs / "meta.csv"
    meta.write_text(
        "sample_id,donor,condition\ns0,d0,ctrl\ns1,d1,ctrl\ns2,d2,case\ns3,d3,case\n",
        encoding="utf-8",
    )

    ctx = ControlPlane(
        SimpleNamespace(jobs=JobStore(workspace), input_root=inputs, mounted_image_id=None),
        config={"offline_only": True},
    )

    r_expr = register_investigation_input(
        ctx,
        _admission(
            expr,
            file_kind="expression",
            rep_class="count_1_raw_counts",
            extra_prov={"assay": "bulk_rnaseq", "biological_unit_column": "donor"},
        ),
    )
    sid = r_expr["session_id"]
    r_meta = register_investigation_input(
        ctx,
        {
            **_admission(meta, file_kind="metadata", rep_class="metadata_only"),
            "session_id": sid,
            "expected_revision": r_expr["revision"],
        },
    )
    image = sorted(registry.pins.routed_de_kernel_images())[0]
    monkeypatch.setattr(runtime, "available_images", lambda _, **kwargs: [{"image_id": image}])

    def _fake_dispatch(jobs, rid, plan, stage, request_bytes, module, img, *, observed=None, profile=None):
        req = json.loads(request_bytes)
        req_sha = hashlib.sha256(request_bytes).hexdigest()
        if observed is not None:
            observed.update(platform="linux/arm64", image_id=img)
        genes_tbl = pa.table(
            {
                "gene_id": ["g0", "g1"],
                "hypothesis_id": ["h0", "h1"],
                "estimate_status": ["estimated", "estimated"],
                "coordinate_ids": [["log2fc"], ["log2fc"]],
                "values": [[2.0], [-0.1]],
                "intervals": [[{"lower": 1.2, "upper": 2.8, "confidence_level": 0.95}], [{"lower": -0.5, "upper": 0.3, "confidence_level": 0.95}]],
                "effect": [2.0, -0.1],
                "p_value": [0.001, 0.8],
                "q_value": [0.002, 0.8],
                "missing_reason": pa.array([None, None], type=pa.string()),
            }
        )
        summary_doc = {
            "request_sha256": req_sha,
            "family_sha256": req["family_sha256"],
            "row_count": 2,
            "tested_count": 2,
            "status_counts": {"estimated": 2},
            "design_rank": 2,
            "residual_df": 2,
            "measurement": "raw_counts",
            "biological_unit": "donor",
            "metadata_sha256": req["metadata_sha256"],
            "model": {"units": "independent", "comparison": "coefficient"},
            "primary": True,
        }
        footer = {
            "row_count": 2,
            "tested_count": 2,
            "request_sha256": req_sha,
            "status_counts": {"estimated": 2},
            "family_sha256": req["family_sha256"],
            "family_id": "bulk-" + plan["plan_id"],
        }
        out = stage / "outputs"
        pq.write_table(
            genes_tbl.replace_schema_metadata({b"devbench.result": json.dumps(footer).encode()}),
            out / "genes.parquet",
        )
        summary_doc["genes_sha256"] = hashlib.sha256((out / "genes.parquet").read_bytes()).hexdigest()
        (out / "summary.json").write_bytes(contract_json_bytes(summary_doc))
        return req_sha

    monkeypatch.setattr(registry_execution, "_dispatch", _fake_dispatch)
    monkeypatch.setattr(registry_bulk, "verify_mounted_solver", lambda *args, **kwargs: None)

    frozen = freeze_analysis_plan(
        ctx,
        {
            "session_id": sid,
            "expected_revision": r_meta["revision"],
            "branch_id": "primary",
            "plan_kind": "tier1_kernel",
            "epistemic_purpose": "exploratory",
            "objective": "Bulk DE verification",
            "input_bindings": {
                "expression": {k: r_expr["artifact"][k] for k in ("artifact_id", "sha256")},
                "metadata": {k: r_meta["artifact"][k] for k in ("artifact_id", "sha256")},
            },
            "kernel": {
                "kernel_id": "bulk_de",
                "version": "1",
                "parameters": {
                    "biological_unit": "donor",
                    "biological_unit_column": "donor",
                    "condition_column": "condition",
                    "numerator": "case",
                    "denominator": "ctrl",
                },
            },
        },
    )
    plan_id, plan_sha = frozen["plan_id"], frozen["plan_sha256"]
    plan = ctx.jobs.plan(sid, plan_id)
    rid = "c" * 32
    with ctx.authority.daemon_transaction() as db:
        db.execute(
            """INSERT INTO scientific_daemon_runs(run_id,session_id,plan_id,plan_sha256,
            profile,pool,memory_mb,deadline_sec,status,pid,create_time,started_at,updated_at,cleanup_state)
            VALUES(?,?,?,?,'fixture','cpu',100,10,'running',?,?,1,2,'confirmed')""",
            (rid, sid, plan_id, plan_sha, os.getpid(), psutil.Process().create_time()),
        )
    out_dir = workspace / "runs" / rid / "control-plane" / "root"
    out_dir.mkdir(mode=0o700, parents=True)
    bindings = {p: ctx.artifact(sid, ref["artifact_id"], ref["sha256"]) for p, ref in plan["input_bindings"].items()}
    kernel_out = registry.execute_kernel(ctx.jobs, rid, plan, bindings, out_dir, ctx=ctx)
    collected = execution._collect(out_dir, kernel_out["files"], "")
    row = {"session_id": sid, "run_id": rid, "status": "completed", "plan_id": plan_id, "plan_sha256": plan_sha, "plan": plan}
    with ctx.authority.daemon_transaction() as db:
        db.execute("UPDATE scientific_daemon_runs SET status='completed' WHERE run_id=?", (rid,))
        published = receipts.publish(ctx, db, row, collected, kernel_out, out_dir.parent)
        db.execute("UPDATE scientific_daemon_runs SET receipt_json=? WHERE run_id=?", (canonical(published).decode(), rid))
        pairs = review_evidence.figures(ctx, db, published, published["outputs"]["statistics"])
        assert len(pairs) == 1 and pairs[0]["expected_numeric_sha256"] == published["outputs"]["plot_sidecar"]["sha256"]

    got = receipts.get_run_receipt(ctx, {"session_id": sid, "run_id": rid, "include_figure_preview": True})
    assert validator("get_run_receipt", output=True).is_valid(got)
    assert got["figure_preview"].startswith("data:image/png;base64,")
    assert base64.b64decode(got["figure_preview"].split(",", 1)[1]).startswith(b"\x89PNG")
    assert len(canonical(got)) <= PAYLOAD_BYTES

    with ctx.authority.daemon_transaction() as db:
        built = research_package.build(
            ctx,
            {"session_id": sid, "expected_revision": ctx.session(sid)["revision"], "spec": {"title": "Bulk DE Package"}},
            db,
        )
    from devbench.analysis import thesis_package_v2 as pkg

    root_sha = built["package_root_sha256"]
    manifest = json.loads((workspace / "research-packages" / sid / root_sha / pkg.MANIFEST).read_text())
    assert len(manifest["figures"]) == 1
    assert manifest["unavailable_figures"] == []
    assert manifest["clinical_release_allowed"] is False


def test_thesis_package_v2_svg_and_revisions_code_custody(workspace_tmp_path: Path) -> None:
    from devbench.analysis import scientific_plot_revisions as rev
    from devbench.analysis import thesis_package_v2 as pkg
    from devbench.analysis.thesis_synthesis import verify_thesis_package
    from devbench.analysis.thesis_synthesis_evidence import (
        FigureRef,
        verify_figure_bytes,
    )

    ident = rev.scientific_renderer_identity()
    assert "plot_palettes.py" in ident["code_sha256"]

    svg_bytes = b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"><circle cx="5" cy="5" r="3"/></svg>'
    verify_figure_bytes(".svg", svg_bytes)
    with pytest.raises(ValueError, match="document type"):
        verify_figure_bytes(".svg", b'<!DOCTYPE svg><svg xmlns="http://www.w3.org/2000/svg"/>')

    ref = FigureRef(
        step_id="step1",
        figure_port="fig",
        numeric_port="side",
        report_port="rep",
        figure_suffix=".svg",
        numeric_suffix=".json",
    )
    assert ref.figure_suffix == ".svg"

    side_bytes = canonical(
        {
            "axis_labels": {"x": "X", "y": "Y"},
            "transformations": ["identity"],
            "sample_count": 2,
            "donor_count": 2,
            "columns": ["gene_symbol", "x", "y"],
            "rows": [["G1", 1.0, 2.0]],
        }
    )
    package_dir = workspace_tmp_path / "thesis-svg"
    seal = pkg.write_snapshot_package(
        package_dir,
        manifest={
            "question": "SVG packaging check",
            "lineage_id": "svg-lineage",
            "adaptive_root_sha256": "a" * 64,
            "privacy_floor": "synthetic",
            "outcome": "completed",
            "ledger_revision": 1,
            "figures": [
                {
                    "image": "figures/figure-01.svg",
                    "numeric_sidecar": "figures/figure-01.json",
                    "image_sha256": hashlib.sha256(svg_bytes).hexdigest(),
                    "data_sha256": hashlib.sha256(side_bytes).hexdigest(),
                    "plot_state": {
                        "rendered": True,
                        "render_verified": True,
                        "image_accessible": True,
                        "scientific_assessment": "assessed",
                        "matched_threats": [],
                    },
                }
            ],
        },
        records={
            pkg.FINDINGS: {"findings": ["SVG figure check."]},
            pkg.PATHS["execution_dag_path"]: {"attempt_history": []},
            pkg.PATHS["data_inventory_path"]: {"observed": []},
            pkg.PATHS["aim_lifecycle_path"]: {"research_aims": []},
        },
        artifacts={"figures/figure-01.svg": svg_bytes, "figures/figure-01.json": side_bytes},
        revision_fence=lambda: None,
    )
    assert verify_thesis_package(package_dir, seal["root_sha256"])["valid"] is True


def test_b_open_tier2_svg_and_columns_rows_sidecar(workspace_tmp_path: Path) -> None:
    from devbench.core.protected_partitions import PartitionVault

    port_dir = workspace_tmp_path / "ports"
    port_dir.mkdir(mode=0o700)
    svg_bytes = b'<svg xmlns="http://www.w3.org/2000/svg" width="20" height="20"><rect width="10" height="10"/></svg>'
    svg_path = port_dir / "chart.svg"
    svg_path.write_bytes(svg_bytes)
    sidecar_path = port_dir / "plot_sidecar.json"
    sidecar_path.write_text(
        json.dumps(
            {
                "axis_labels": {"x": "Condition", "y": "Score"},
                "sample_count": 4,
                "donor_count": 4,
                "transformations": ["log1p"],
                "columns": ["gene_symbol", "score"],
                "rows": [["G1", 1.5]],
            },
            allow_nan=False,
        ),
        encoding="utf-8",
    )
    contract = {
        "outputs": {
            "figure": {"artifact_type": "file", "path": "/outputs/chart.svg", "required": True},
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
    hashes = tier2_artifacts.validate_ports(contract, step, {"figure": svg_path, "plot_sidecar": sidecar_path})
    assert set(hashes) == {"chart.svg", "plot_sidecar.json"}

    # Reject forbidden clinical columns inside columns+rows Tier 2 sidecar
    sidecar_path.write_text(
        json.dumps(
            {
                "axis_labels": {"x": "Condition", "y": "Score"},
                "sample_count": 4,
                "donor_count": 4,
                "transformations": ["log1p"],
                "columns": ["patientID", "score"],
                "rows": [["P1", 1.5]],
            },
            allow_nan=False,
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        tier2_artifacts.validate_ports(contract, step, {"figure": svg_path, "plot_sidecar": sidecar_path})

    vault = PartitionVault(workspace_tmp_path / "vault")
    svg_sha = vault.put(svg_bytes)
    bad_svg_sha = vault.put(b'<!DOCTYPE svg><svg xmlns="http://www.w3.org/2000/svg"/>')
    fake_exec = SimpleNamespace(training=vault)
    fig_art = SimpleNamespace(sha256=svg_sha, version_id="v1", kind="figure", representation="figure")
    bad_art = SimpleNamespace(sha256=bad_svg_sha, version_id="v1", kind="figure", representation="figure")

    proof = exploratory_plot_evidence._figure_check(fake_exec, fig_art, {"path": "/outputs/chart.svg", "artifact_type": "file"})
    assert proof["status"] == "verified_svg"
    proj = exploratory_plot_evidence._projection(proof, {"status": "verified", "row_count": 1, "column_count": 2})
    assert proj["diagnostic_plot_state"]["render_verified"] is True
    assert proj["diagnostic_plot_state"]["scientific_assessment"] == "pending"

    bad_proof = exploratory_plot_evidence._figure_check(fake_exec, bad_art, {"path": "/outputs/chart.svg", "artifact_type": "file"})
    assert bad_proof["status"] == "invalid_or_unavailable"


@pytest.mark.wal
def test_non_de_kernel_thesis_package_and_preview_budget_drop(workspace_tmp_path: Path, monkeypatch) -> None:
    import os

    import psutil

    from devbench.mcp import registry_execution, runtime
    from devbench.mcp.intake import register_investigation_input
    from devbench.mcp.planning import freeze_analysis_plan

    workspace = workspace_tmp_path / "work"
    inputs = workspace_tmp_path / "inputs"
    workspace.mkdir(mode=0o700)
    inputs.mkdir(mode=0o700)

    samples = [f"s{i}" for i in range(6)]
    genes = [f"g{i}" for i in range(10)]
    expr = inputs / "expr.csv"
    expr.write_text(
        "gene," + ",".join(samples) + "\n" + "".join(f"{g}," + ",".join("4.0" for _ in samples) + "\n" for g in genes),
        encoding="utf-8",
    )
    meta = inputs / "meta.csv"
    meta.write_text(
        "sample_id,unit,condition\n" + "".join(f"{s},donor-{i},{'a' if i < 3 else 'b'}\n" for i, s in enumerate(samples)),
        encoding="utf-8",
    )
    ref_file = inputs / "sets.json"
    ref_file.write_text(json.dumps({"SetA": genes[:5], "SetB": genes[5:]}), encoding="utf-8")

    ctx = ControlPlane(
        SimpleNamespace(jobs=JobStore(workspace), input_root=inputs, mounted_image_id=None),
        config={"offline_only": True},
    )
    r1 = register_investigation_input(
        ctx,
        _admission(
            expr,
            file_kind="expression",
            rep_class="size_factor_normalized",
            extra_prov={"assay": "bulk_rnaseq", "count_provenance": "normalized"},
        ),
    )
    sid = r1["session_id"]
    r2 = register_investigation_input(
        ctx,
        {
            **_admission(meta, file_kind="metadata", rep_class="metadata_only"),
            "session_id": sid,
            "expected_revision": r1["revision"],
        },
    )
    r3 = register_investigation_input(
        ctx,
        {
            **_admission(ref_file, file_kind="reference", rep_class="reference_only", role="gene_set_collection"),
            "session_id": sid,
            "expected_revision": r2["revision"],
        },
    )
    image = sorted(registry.pins.pathway_kernel_images())[0]
    monkeypatch.setattr(runtime, "available_images", lambda _, **kwargs: [{"image_id": image}])

    def _fake_container(stage: Path, **kwargs):
        req_sha = kwargs["request_sha"]
        doc = {
            "format": "devbench.rna-pathway-result/1",
            "status": "completed",
            "method": "camera",
            "request_sha256": req_sha,
            "tested_gene_count": 10,
            "attempted_set_count": 2,
            "tested_set_count": 2,
            "assumptions": ["Synthetic fixture."],
            "claim_scope": "receipt_bound_enrichment",
            "causal_binding_evidence": "unassessed",
            "clinical_release_allowed": False,
            "results": [
                {"set_id": "SetA", "tested_members": 5, "status": "estimated", "direction": "up", "p_value": 0.01, "q_value": 0.02, "score": 2.0},
                {"set_id": "SetB", "tested_members": 5, "status": "estimated", "direction": "down", "p_value": 0.4, "q_value": 0.4, "score": -0.3},
            ],
        }
        raw = json.dumps(doc).encode()
        (stage / "outputs" / "results.json").write_bytes(raw)
        (stage / "outputs" / "summary.json").write_bytes(
            json.dumps({"status": "completed", "request_sha256": req_sha, "output_sha256": {"results.json": hashlib.sha256(raw).hexdigest()}}).encode()
        )
        return {"cleanup_confirmed": True, "error_type": None, "platform": "linux/arm64"}

    monkeypatch.setattr(registry_execution, "run_mounted_container", _fake_container)
    frozen = freeze_analysis_plan(
        ctx,
        {
            "session_id": sid,
            "expected_revision": r3["revision"],
            "branch_id": "primary",
            "plan_kind": "tier1_kernel",
            "epistemic_purpose": "exploratory",
            "objective": "Pathway enrichment check",
            "input_bindings": {
                "expression": {k: r1["artifact"][k] for k in ("artifact_id", "sha256")},
                "metadata": {k: r2["artifact"][k] for k in ("artifact_id", "sha256")},
                "reference": {k: r3["artifact"][k] for k in ("artifact_id", "sha256")},
            },
            "kernel": {
                "kernel_id": "rna_pathway_camera",
                "version": "1",
                "parameters": {"condition_column": "condition", "biological_unit_column": "unit", "numerator": "b", "denominator": "a"},
            },
        },
    )
    plan_id, plan_sha = frozen["plan_id"], frozen["plan_sha256"]
    plan = ctx.jobs.plan(sid, plan_id)
    rid = "e" * 32
    with ctx.authority.daemon_transaction() as db:
        db.execute(
            """INSERT INTO scientific_daemon_runs(run_id,session_id,plan_id,plan_sha256,
            profile,pool,memory_mb,deadline_sec,status,pid,create_time,started_at,updated_at,cleanup_state)
            VALUES(?,?,?,?,'fixture','cpu',100,10,'running',?,?,1,2,'confirmed')""",
            (rid, sid, plan_id, plan_sha, os.getpid(), psutil.Process().create_time()),
        )
    out_dir = workspace / "runs" / rid / "control-plane" / "root"
    out_dir.mkdir(mode=0o700, parents=True)
    bindings = {p: ctx.artifact(sid, ref["artifact_id"], ref["sha256"]) for p, ref in plan["input_bindings"].items()}
    kernel_out = registry.execute_kernel(ctx.jobs, rid, plan, bindings, out_dir, ctx=ctx)
    collected = execution._collect(out_dir, kernel_out["files"], "")
    row = {"session_id": sid, "run_id": rid, "status": "completed", "plan_id": plan_id, "plan_sha256": plan_sha, "plan": plan}
    with ctx.authority.daemon_transaction() as db:
        db.execute("UPDATE scientific_daemon_runs SET status='completed' WHERE run_id=?", (rid,))
        published = receipts.publish(ctx, db, row, collected, kernel_out, out_dir.parent)
        db.execute("UPDATE scientific_daemon_runs SET receipt_json=? WHERE run_id=?", (canonical(published).decode(), rid))

    # Build Thesis Package v2 on non-DE kernel (no p_value/q_value primary_table)
    with ctx.authority.daemon_transaction() as db:
        built = research_package.build(
            ctx,
            {"session_id": sid, "expected_revision": ctx.session(sid)["revision"], "spec": {"title": "Pathway Package"}},
            db,
        )
    from devbench.analysis import thesis_package_v2 as pkg

    manifest = json.loads((workspace / "research-packages" / sid / built["package_root_sha256"] / pkg.MANIFEST).read_text())
    assert len(manifest["figures"]) == 1
    assert manifest["unavailable_figures"] == []

    # Verify Pillow thumbnail downscaling + payload budget enforcement on large receipt
    got = receipts.get_run_receipt(ctx, {"session_id": sid, "run_id": rid, "include_figure_preview": True})
    assert got["figure_preview"].startswith("data:image/png;base64,")
    assert len(base64.b64decode(got["figure_preview"].split(",", 1)[1])) <= 36_000
    assert len(canonical(got)) <= PAYLOAD_BYTES
    assert validator("get_run_receipt", output=True).is_valid(got)


def test_encode_figure_preview_downscales_large_png_and_matrix_audit_emits_figure(tmp_path: Path, monkeypatch) -> None:
    import numpy as np
    from PIL import Image

    # Create a noisy high-entropy PNG > 40 KB to exercise Pillow thumbnail downscaling
    rng = np.random.default_rng(7)
    arr = rng.integers(0, 255, size=(320, 320, 3), dtype=np.uint8)
    big_png = tmp_path / "noisy.png"
    Image.fromarray(arr, mode="RGB").save(big_png, format="PNG")
    assert big_png.stat().st_size > 36_000
    sha = hashlib.sha256(big_png.read_bytes()).hexdigest()

    fake_ctx = SimpleNamespace(
        artifact=lambda sid, aid, s, db: {"path": str(big_png)},
    )
    uri = receipts._encode_figure_preview(
        fake_ctx,
        None,
        "0" * 32,
        [{"artifact": {"artifact_id": "a1", "sha256": sha, "format": "png"}}],
        max_bytes=36_000,
    )
    assert uri is not None and uri.startswith("data:image/png;base64,")
    decoded = base64.b64decode(uri.split(",", 1)[1])
    assert decoded.startswith(b"\x89PNG") and len(decoded) <= 36_000

    # Exercise matrix_audit _matrix execution path
    script_src = Path("src/devbench/mcp/matrix_audit.py").read_text()
    script_sha = hashlib.sha256(script_src.encode()).hexdigest()
    work_dir = tmp_path / "matrix_work"
    work_dir.mkdir()

    def _fake_run_script(ctx, jobs, rid, script, bindings, directory):
        out = directory / "script_out"
        out.mkdir(parents=True, exist_ok=True)
        (out / "summary.json").write_text(json.dumps({"genes": 120, "observations": 48}))
        return out

    monkeypatch.setattr(execution, "run_script", _fake_run_script)
    plan = {
        "session_id": "a" * 32,
        "plan_id": "p" * 32,
        "data_classification": "synthetic",
        "kernel": {"kernel_id": "matrix_audit", "version": "1", "parameters": {}},
        "runtime_pin": {"script_sha256": script_sha, "oci_image_digest": "sha256:" + "1" * 64},
    }
    res = execution._matrix(fake_ctx, None, "r" * 32, plan, {"expression": {}}, work_dir)
    assert {"summary", "plot_sidecar", "figure", "render_report"} <= set(res["files"])
    assert Path(res["files"]["figure"]["path"]).read_bytes().startswith(b"\x89PNG")
    assert res["tables"] and res["tables"][0]["rows"] == [["genes", 120], ["observations", 48]]


def test_plot_sidecar_parquet_non_measure_nan_inf_and_transformations_clinical_rejected(
    tmp_path: Path,
) -> None:
    base_meta = {
        "axis_labels": {"x": "Effect", "y": "Mean"},
        "transformations": ["log2 fold-change"],
        "sample_count": 4,
        "donor_count": 2,
    }
    good_tbl = pa.table(
        {
            "gene_symbol": ["TP53"],
            "mean": [1.5],
            "se": [0.2],
            "ci_low": [1.1],
            "ci_high": [1.9],
        }
    ).replace_schema_metadata({b"devbench.plot_sidecar": json.dumps(base_meta).encode()})
    good_pq = tmp_path / "good.parquet"
    pq.write_table(good_tbl, good_pq)
    plot_sidecars.verify_plot_sidecar(good_pq, "parquet")

    for bad_val in (float("nan"), float("inf"), float("-inf")):
        bad_tbl = pa.table(
            {
                "gene_symbol": ["TP53"],
                "mean": [1.5],
                "se": [bad_val],
            }
        ).replace_schema_metadata({b"devbench.plot_sidecar": json.dumps(base_meta).encode()})
        bad_pq = tmp_path / f"bad_{bad_val}.parquet"
        pq.write_table(bad_tbl, bad_pq)
        with pytest.raises(OperationBlocked, match="scientific_refusal"):
            plot_sidecars.verify_plot_sidecar(bad_pq, "parquet")

    clinical_meta = {
        **base_meta,
        "transformations": ["adjusted for patient_id and diagnosis_code"],
    }
    clin_pq = tmp_path / "clin.parquet"
    pq.write_table(
        pa.table({"gene_symbol": ["TP53"], "mean": [1.5]}).replace_schema_metadata(
            {b"devbench.plot_sidecar": json.dumps(clinical_meta).encode()}
        ),
        clin_pq,
    )
    with pytest.raises(OperationBlocked, match="scientific_refusal"):
        plot_sidecars.verify_plot_sidecar(clin_pq, "parquet")

    clin_json = tmp_path / "clin.json"
    clin_json.write_bytes(
        contract_json_bytes(
            {
                **clinical_meta,
                "columns": ["gene_symbol", "mean"],
                "rows": [["TP53", 1.5]],
            }
        )
    )
    with pytest.raises(OperationBlocked, match="scientific_refusal"):
        plot_sidecars.verify_plot_sidecar(clin_json, "json")


def test_bulk_sidecar_sanitizes_nan_inf_effect_and_review_evidence_replays(
    workspace_tmp_path: Path,
) -> None:
    d = workspace_tmp_path / "bulk_nan"
    d.mkdir(mode=0o700)
    genes_pq = d / "genes.parquet"
    pq.write_table(
        pa.table(
            {
                "gene_id": ["G1", "G2", "G3"],
                "estimate_status": ["estimated", "failed", "failed"],
                "effect": [1.5, float("nan"), float("inf")],
                "p_value": [0.01, None, None],
                "q_value": [0.02, None, None],
                "missing_reason": pa.array([None, "low_count", "singular"], type=pa.string()),
            }
        ),
        genes_pq,
    )
    files = {
        "statistics": {
            "path": genes_pq,
            "kind": "table",
            "format": "parquet",
            "representation_class": "derived_summary",
        }
    }
    out_files, tables = kernel_figures.emit_kernel_figure_artifacts(
        "bulk_de",
        d,
        files,
        run_id="b" * 32,
        metrics={"tested": 1},
        extra={"sample_count": 4, "donor_count": 4},
    )
    sidecar = json.loads(Path(out_files["plot_sidecar"]["path"]).read_text())
    assert sidecar["rows"] == [
        ["G1", "estimated", 1.5, 0.01, 0.02],
        ["G2", "failed", None, None, None],
        ["G3", "failed", None, None, None],
    ]
    assert Path(out_files["figure"]["path"]).read_bytes().startswith(b"\x89PNG")
    assert tables and len(tables[0]["rows"]) == 3

    # Verify review_evidence._figure_pair Parquet replay accepts sanitized null effects
    work = workspace_tmp_path / "work_nan"
    inp = workspace_tmp_path / "inp_nan"
    work.mkdir(mode=0o700)
    inp.mkdir(mode=0o700)
    expr = inp / "c.csv"
    expr.write_text("gene,s0,s1\nG1,10,20\n", encoding="utf-8")
    ctx = ControlPlane(
        SimpleNamespace(jobs=JobStore(work), input_root=inp, mounted_image_id=None),
        config={"offline_only": True},
    )
    from devbench.mcp.intake import register_investigation_input

    reg = register_investigation_input(
        ctx,
        _admission(
            expr,
            file_kind="expression",
            rep_class="count_1_raw_counts",
            extra_prov={"assay": "bulk_rnaseq", "biological_unit_column": "donor"},
        ),
    )
    sid = reg["session_id"]
    plan_obj = {
        "session_id": sid,
        "branch_id": "primary",
        "plan_id": "n" * 32,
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
    rid = "b" * 32
    run_dir = work / "runs" / rid / "control-plane"
    out_dir = run_dir / "root"
    out_dir.mkdir(mode=0o700, parents=True)
    for spec in out_files.values():
        dst = out_dir / Path(spec["path"]).name
        dst.write_bytes(Path(spec["path"]).read_bytes())
        spec["path"] = dst
    collected = execution._collect(out_dir, out_files, "")
    row = {
        "session_id": sid,
        "run_id": rid,
        "status": "completed",
        "plan_id": plan_id,
        "plan_sha256": plan_sha,
        "plan": {**plan_obj, "plan_id": plan_id},
    }
    with ctx.authority.daemon_transaction() as db:
        import os

        import psutil

        db.execute(
            """INSERT INTO scientific_daemon_runs(run_id,session_id,plan_id,plan_sha256,
            profile,pool,memory_mb,deadline_sec,status,pid,create_time,started_at,updated_at,cleanup_state)
            VALUES(?,?,?,?,'fixture','cpu',100,10,'completed',?,?,1,2,'confirmed')""",
            (rid, sid, plan_id, plan_sha, os.getpid(), psutil.Process().create_time()),
        )
        published = receipts.publish(
            ctx,
            db,
            row,
            collected,
            {"metrics": {"tested": 1}, "tables": tables, "limitations": ["Synthetic."]},
            run_dir,
        )
        pairs = review_evidence.figures(
            ctx, db, published, published["outputs"]["statistics"]
        )
        assert len(pairs) == 1
        assert (
            pairs[0]["expected_numeric_sha256"]
            == published["outputs"]["plot_sidecar"]["sha256"]
        )


def test_tier2_sidecar_rejects_clinical_release_and_clinical_plotted_statistics_metadata(
    workspace_tmp_path: Path,
) -> None:
    port_dir = workspace_tmp_path / "tier2_ports"
    port_dir.mkdir(mode=0o700)
    svg_path = port_dir / "chart.svg"
    svg_path.write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>')
    sidecar_path = port_dir / "plot_sidecar.json"
    contract = {
        "outputs": {
            "figure": {"artifact_type": "file", "path": "/outputs/chart.svg", "required": True},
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
    bad_sidecars = [
        {
            "axis_labels": {"x": "X", "y": "Y"},
            "sample_count": 4,
            "donor_count": 2,
            "transformations": ["log1p"],
            "columns": ["gene_symbol", "score"],
            "rows": [["G1", 1.5]],
            "clinical_release_allowed": True,
        },
        {
            "axis_labels": {"x": "X", "y": "Y"},
            "sample_count": 4,
            "donor_count": 2,
            "transformations": ["log1p"],
            "plotted_statistics": [{"a": 1}],
            "clinical_release_allowed": True,
        },
        {
            "axis_labels": {"x": "patient_id", "y": "Y"},
            "sample_count": 4,
            "donor_count": 2,
            "transformations": ["log1p"],
            "plotted_statistics": [{"a": 1}],
        },
        {
            "axis_labels": {"x": "X", "y": "Y"},
            "sample_count": 4,
            "donor_count": 2,
            "transformations": ["adjusted for diagnosis_code"],
            "plotted_statistics": [{"a": 1}],
        },
    ]
    for payload in bad_sidecars:
        sidecar_path.write_text(json.dumps(payload, allow_nan=False), encoding="utf-8")
        with pytest.raises(ValueError):
            tier2_artifacts.validate_ports(
                contract, step, {"figure": svg_path, "plot_sidecar": sidecar_path}
            )


@pytest.mark.wal
def test_get_run_receipt_high_entropy_png_preview_fits_packet_budget(
    workspace_tmp_path: Path,
) -> None:
    import os

    import numpy as np
    import psutil
    from PIL import Image

    from devbench.mcp.intake import register_investigation_input
    from devbench.mcp.server import _packet

    workspace = workspace_tmp_path / "work"
    inputs = workspace_tmp_path / "inputs"
    workspace.mkdir(mode=0o700)
    inputs.mkdir(mode=0o700)

    expr = inputs / "counts.csv"
    expr.write_text("gene,s0,s1\ng0,10,20\n", encoding="utf-8")
    ctx = ControlPlane(
        SimpleNamespace(jobs=JobStore(workspace), input_root=inputs, mounted_image_id=None),
        config={"offline_only": True},
    )
    reg = register_investigation_input(
        ctx,
        _admission(
            expr,
            file_kind="expression",
            rep_class="count_1_raw_counts",
            extra_prov={"assay": "bulk_rnaseq", "biological_unit_column": "donor"},
        ),
    )
    sid = reg["session_id"]

    # High-entropy 600x600 noisy PNG whose 240x180 exceeds 2x packet budget,
    # while 160x120 quantized (~15 KB) or 120x90 fits cleanly inside PAYLOAD_BYTES - 128.
    rng = np.random.default_rng(42)
    noisy_arr = rng.integers(0, 255, size=(600, 600, 3), dtype=np.uint8)
    run_dir = workspace / "runs" / ("f" * 32) / "control-plane"
    out_dir = run_dir / "root"
    out_dir.mkdir(mode=0o700, parents=True)
    png_path = out_dir / "figure.png"
    Image.fromarray(noisy_arr, mode="RGB").save(png_path, format="PNG")
    side_path = out_dir / "plot_sidecar.json"
    side_path.write_bytes(
        contract_json_bytes(
            {
                "axis_labels": {"x": "X", "y": "Y"},
                "transformations": ["identity"],
                "sample_count": 2,
                "donor_count": 2,
                "columns": ["gene_symbol", "value"],
                "rows": [["g0", 10]],
            }
        )
    )
    rep_path = out_dir / "render_report.json"
    rep_path.write_bytes(
        contract_json_bytes({"plot": {"source_table_sha256": reg["artifact"]["sha256"]}})
    )

    plan_obj = {
        "session_id": sid,
        "branch_id": "primary",
        "plan_id": "p" * 32,
        "plan_kind": "tier1_kernel",
        "execution_lane": "tier1_curated",
        "epistemic_purpose": "exploratory",
        "exploratory_only": True,
        "data_classification": "synthetic",
        "session_roots": [reg["artifact"]["sha256"]],
        "input_bindings": {"expression": reg["artifact"]},
        "kernel": {"kernel_id": "matrix_audit", "version": "1", "parameters": {}},
        "runtime_pin": {"steps": {"root": {"oci_image_digest": "sha256:" + "0" * 64}}},
    }
    plan_id, plan_sha = ctx.jobs.freeze(plan_obj)
    rid = "f" * 32
    files = execution._collect(
        out_dir,
        {
            "figure": {
                "path": png_path,
                "kind": "figure",
                "format": "png",
                "sidecar_port": "plot_sidecar",
            },
            "plot_sidecar": {"path": side_path, "kind": "plot_sidecar", "format": "json"},
            "render_report": {"path": rep_path, "kind": "table", "format": "json"},
        },
        "",
    )
    row = {
        "session_id": sid,
        "run_id": rid,
        "status": "completed",
        "plan_id": plan_id,
        "plan_sha256": plan_sha,
        "plan": {**plan_obj, "plan_id": plan_id},
    }
    with ctx.authority.daemon_transaction() as db:
        db.execute(
            """INSERT INTO scientific_daemon_runs(run_id,session_id,plan_id,plan_sha256,
            profile,pool,memory_mb,deadline_sec,status,pid,create_time,started_at,updated_at,cleanup_state)
            VALUES(?,?,?,?,'fixture','cpu',100,10,'completed',?,?,1,2,'confirmed')""",
            (rid, sid, plan_id, plan_sha, os.getpid(), psutil.Process().create_time()),
        )
        published = receipts.publish(
            ctx,
            db,
            row,
            files,
            {"metrics": {"genes": 1}, "tables": [], "limitations": ["Synthetic."]},
            run_dir,
        )
        db.execute(
            "UPDATE scientific_daemon_runs SET receipt_json=? WHERE run_id=?",
            (canonical(published).decode(), rid),
        )

    got = receipts.get_run_receipt(
        ctx, {"session_id": sid, "run_id": rid, "include_figure_preview": True}
    )
    assert isinstance(got.get("figure_preview"), str)
    assert got["figure_preview"].startswith("data:image/png;base64,")
    assert base64.b64decode(got["figure_preview"].split(",", 1)[1]).startswith(b"\x89PNG")
    packet_bytes = len(
        _packet(got).model_dump_json(by_alias=True, exclude_none=True).encode()
    )
    assert packet_bytes <= PAYLOAD_BYTES - 128

    # Refit the selected PNG once oversized summary tables have been compacted.
    rid_big = "d" * 32
    plan_obj_big = {**plan_obj, "plan_id": "q" * 32, "objective": "big summary"}
    plan_id_big, plan_sha_big = ctx.jobs.freeze(plan_obj_big)
    run_dir_big = workspace / "runs" / rid_big / "control-plane"
    out_dir_big = run_dir_big / "root"
    out_dir_big.mkdir(mode=0o700, parents=True)
    png_big = out_dir_big / "figure.png"
    png_big.write_bytes(png_path.read_bytes())
    side_big = out_dir_big / "plot_sidecar.json"
    side_big.write_bytes(side_path.read_bytes())
    rep_big = out_dir_big / "render_report.json"
    rep_big.write_bytes(rep_path.read_bytes())
    files_big = execution._collect(
        out_dir_big,
        {
            "figure": {
                "path": png_big,
                "kind": "figure",
                "format": "png",
                "sidecar_port": "plot_sidecar",
            },
            "plot_sidecar": {"path": side_big, "kind": "plot_sidecar", "format": "json"},
            "render_report": {"path": rep_big, "kind": "table", "format": "json"},
        },
        "",
    )
    with ctx.authority.daemon_transaction() as db:
        row_big = {
            **row,
            "run_id": rid_big,
            "plan_id": plan_id_big,
            "plan_sha256": plan_sha_big,
            "plan": {**plan_obj_big, "plan_id": plan_id_big},
        }
        db.execute(
            """INSERT INTO scientific_daemon_runs(run_id,session_id,plan_id,plan_sha256,
            profile,pool,memory_mb,deadline_sec,status,pid,create_time,started_at,updated_at,cleanup_state)
            VALUES(?,?,?,?,'fixture','cpu',100,10,'completed',?,?,1,2,'confirmed')""",
            (rid_big, sid, plan_id_big, plan_sha_big, os.getpid(), psutil.Process().create_time()),
        )
        published_big = receipts.publish(
            ctx,
            db,
            row_big,
            files_big,
            {
                "metrics": {"genes": 1},
                "tables": [
                    {"caption": "Big", "columns": ["c"], "rows": [["x" * 200] for _ in range(140)]}
                ],
                "limitations": ["Synthetic."],
            },
            run_dir_big,
        )
        db.execute(
            "UPDATE scientific_daemon_runs SET receipt_json=? WHERE run_id=?",
            (canonical(published_big).decode(), rid_big),
        )
    got_big = receipts.get_run_receipt(
        ctx, {"session_id": sid, "run_id": rid_big, "include_figure_preview": True}
    )
    assert got_big["projection_truncated"]
    assert got_big["figure_preview"].startswith("data:image/png;base64,")
    assert (
        len(_packet(got_big).model_dump_json(by_alias=True, exclude_none=True).encode())
        <= PAYLOAD_BYTES - 128
    )


def test_html_report_filters_nonfinite_embedding_coordinates(
    workspace_tmp_path: Path,
) -> None:
    import pandas as pd

    from devbench.analysis.checkpoints import CheckpointStore, atomic_json, sha256
    from devbench.analysis.html_report import write_interactive_figures

    root = workspace_tmp_path / "analysis"
    root.mkdir()
    parameters = {
        "data_sha256": "a" * 64,
        "source_sha256": "b" * 64,
        "counts_layer": "counts",
        "batch_key": "batch",
        "min_genes": 3,
        "mad_limit": None,
        "max_mito_percent": None,
        "seed": 128,
        "n_neighbors": 3,
        "resolution": 0.5,
    }
    identity = {
        "data_sha256": parameters["data_sha256"],
        "source_sha256": parameters["source_sha256"],
        "parameters": parameters,
        "packages": {},
        "python_minor": [3, 13],
    }
    atomic_json(root / "parameters.json", parameters)
    atomic_json(root / "checkpoint-identity.json", identity)
    store = CheckpointStore(root / "checkpoints", identity)
    metrics = pd.DataFrame(
        {
            "log1p_total_counts": [0.0, 1.0, 2.0, 3.0],
            "log1p_n_genes_by_counts": [0.0, 2.0, 4.0, 6.0],
            "pct_counts_mt": [0.0, 12.0, 5.0, 9.0],
            "qc_pass": [True, True, True, False],
            "batch": ["B", "A", "B", "C"],
            "total_counts": [0.0, 4.0, 8.0, 12.0],
        },
        index=["001", "NA", "cell3", "filtered"],
    )
    reference = pd.DataFrame(
        {
            "total_counts": [8.0, 0.0, 12.0, 4.0],
            "celltypes": ["type-B", "type-A", "type-C", "type-B"],
            "conf_score": [0.8, 0.1, 0.9, 0.4],
        },
        index=["cell3", "001", "filtered", "NA"],
    )
    emb = pd.DataFrame(
        {
            "UMAP_1": [10.0, float("nan"), 30.0],
            "UMAP_2": [1.0, 2.0, float("inf")],
            "batch": ["B", "A", "B"],
            "leiden": ["1", "0", "1"],
        },
        index=["001", "NA", "cell3"],
    )
    for stage_name, stage_tables in {
        "qc": {"metrics.csv": metrics, "external-reference.csv": reference},
        "uncorrected_graph": {"embedding.csv": emb},
    }.items():
        folder = store.path(stage_name)
        folder.mkdir()
        for filename, frame in stage_tables.items():
            frame.to_csv(folder / filename)
        atomic_json(
            folder / "receipt.json",
            {
                "format": "devbench.analysis.checkpoint/1",
                "stage": stage_name,
                "identity_sha256": store.identity,
                "dependencies": {},
                "artifacts": {
                    filename: sha256(folder / filename) for filename in stage_tables
                },
                "measurement": {},
                "metadata": {},
            },
        )
    conditions = {"uncorrected": "pca"}

    out = root / "figures"
    out.mkdir()
    write_interactive_figures(store, conditions, out, batch_key="batch")
    figures = json.loads((out / "interactive-data.json").read_text(encoding="utf-8"))
    emb_traces = [
        t for t in figures["embedding"]["data"] if t["meta"]["condition"] == "uncorrected"
    ]
    assert emb_traces
    assert any(t["meta"]["excluded_nonfinite_coords"] >= 1 for t in emb_traces)
    for t in emb_traces:
        assert len(t["x"]) == len(t["y"]) == len(t["customdata"])
        assert "NA" not in t["customdata"] and "cell3" not in t["customdata"]


@pytest.mark.wal
def test_review_evidence_multistep_prefixed_render_report_lookup_and_uniqueness_veto(
    workspace_tmp_path: Path,
) -> None:
    import os

    import psutil
    from PIL import Image

    from devbench.mcp.intake import register_investigation_input

    workspace = workspace_tmp_path / "work"
    inputs = workspace_tmp_path / "inputs"
    workspace.mkdir(mode=0o700)
    inputs.mkdir(mode=0o700)

    expr = inputs / "counts.csv"
    expr.write_text("gene,s0,s1\ng0,10,20\n", encoding="utf-8")
    ctx = ControlPlane(
        SimpleNamespace(jobs=JobStore(workspace), input_root=inputs, mounted_image_id=None),
        config={"offline_only": True},
    )
    reg = register_investigation_input(
        ctx,
        _admission(
            expr,
            file_kind="expression",
            rep_class="count_1_raw_counts",
            extra_prov={"assay": "bulk_rnaseq", "biological_unit_column": "donor"},
        ),
    )
    sid = reg["session_id"]

    rid = "9" * 32
    run_dir = workspace / "runs" / rid / "control-plane"
    step0_dir = run_dir / "0-root"
    step1_dir = run_dir / "1-step2"
    step0_dir.mkdir(mode=0o700, parents=True)
    step1_dir.mkdir(mode=0o700, parents=True)

    def _make_step_files(d: Path, prefix: str) -> dict:
        step_pq = d / "genes.parquet"
        pq.write_table(
            pa.table(
                {
                    "gene_id": ["G1"],
                    "estimate_status": ["estimated"],
                    "effect": [1.2],
                    "p_value": [0.01],
                    "q_value": [0.02],
                }
            ),
            step_pq,
        )
        src_sha = hashlib.sha256(step_pq.read_bytes()).hexdigest()
        png = d / "figure.png"
        Image.new("RGB", (32, 32), (20, 40, 60)).save(png, format="PNG")
        side = d / "plot_sidecar.json"
        side.write_bytes(
            contract_json_bytes(
                {
                    "axis_labels": {"x": "Effect", "y": "q"},
                    "transformations": ["BH"],
                    "sample_count": 2,
                    "donor_count": 2,
                    "columns": ["gene_id", "estimate_status", "effect", "p_value", "q_value"],
                    "rows": [["G1", "estimated", 1.2, 0.01, 0.02]],
                }
            )
        )
        rep = d / "render_report.json"
        rep.write_bytes(contract_json_bytes({"plot": {"source_table_sha256": src_sha}}))
        return execution._collect(
            d,
            {
                "statistics": {"path": step_pq, "kind": "table", "format": "parquet"},
                "figure": {
                    "path": png,
                    "kind": "figure",
                    "format": "png",
                    "sidecar_port": "plot_sidecar",
                },
                "plot_sidecar": {"path": side, "kind": "plot_sidecar", "format": "json"},
                "render_report": {"path": rep, "kind": "table", "format": "json"},
            },
            prefix,
        )

    files0 = _make_step_files(step0_dir, "0-root.")
    files1 = _make_step_files(step1_dir, "1-step2.")
    collected = {**files0, **files1}

    plan_obj = {
        "session_id": sid,
        "branch_id": "primary",
        "plan_id": "s" * 32,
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
        "run_id": rid,
        "status": "completed",
        "plan_id": plan_id,
        "plan_sha256": plan_sha,
        "plan": {**plan_obj, "plan_id": plan_id},
    }
    with ctx.authority.daemon_transaction() as db:
        db.execute(
            """INSERT INTO scientific_daemon_runs(run_id,session_id,plan_id,plan_sha256,
            profile,pool,memory_mb,deadline_sec,status,pid,create_time,started_at,updated_at,cleanup_state)
            VALUES(?,?,?,?,'fixture','cpu',100,10,'completed',?,?,1,2,'confirmed')""",
            (rid, sid, plan_id, plan_sha, os.getpid(), psutil.Process().create_time()),
        )
        published = receipts.publish(
            ctx,
            db,
            row,
            collected,
            {"metrics": {}, "tables": [], "limitations": ["Sweep."]},
            run_dir,
        )
        pairs = review_evidence.figures(
            ctx, db, published, published["outputs"]["0-root.statistics"]
        )
        assert len(pairs) == 2
        assert (
            pairs[0]["expected_numeric_sha256"]
            == published["outputs"]["0-root.plot_sidecar"]["sha256"]
        )
        assert (
            pairs[1]["expected_numeric_sha256"]
            == published["outputs"]["1-step2.plot_sidecar"]["sha256"]
        )

        # Uniqueness veto must still reject duplicate report ports within the same step
        dup_receipt = {
            **published,
            "outputs": {
                **published["outputs"],
                "0-root.figure_report": published["outputs"]["0-root.render_report"],
            },
        }
        dup_pairs = review_evidence.figures(
            ctx, db, dup_receipt, dup_receipt["outputs"]["0-root.statistics"]
        )
        assert dup_pairs[0] == {}


@pytest.mark.wal
def test_research_package_figures_handles_distinct_sweep_steps_and_preserves_vetoes(
    workspace_tmp_path: Path,
) -> None:
    import os

    import psutil

    from devbench.mcp.intake import register_investigation_input

    workspace = workspace_tmp_path / "work"
    inputs = workspace_tmp_path / "inputs"
    workspace.mkdir(mode=0o700)
    inputs.mkdir(mode=0o700)

    expr = inputs / "counts.csv"
    expr.write_text("gene,s0,s1\ng0,10,20\n", encoding="utf-8")
    ctx = ControlPlane(
        SimpleNamespace(jobs=JobStore(workspace), input_root=inputs, mounted_image_id=None),
        config={"offline_only": True},
    )
    reg = register_investigation_input(
        ctx,
        _admission(
            expr,
            file_kind="expression",
            rep_class="count_1_raw_counts",
            extra_prov={"assay": "bulk_rnaseq", "biological_unit_column": "donor"},
        ),
    )
    sid = reg["session_id"]

    def _publish_sweep(rid: str, effect0: float, effect1: float, *, tamper_report1: bool = False):
        run_dir = workspace / "runs" / rid / "control-plane"
        step0_dir = run_dir / "0-root"
        step1_dir = run_dir / "1-root"
        step0_dir.mkdir(mode=0o700, parents=True)
        step1_dir.mkdir(mode=0o700, parents=True)

        def _make_step(d: Path, prefix: str, effect: float, *, tamper: bool = False) -> dict:
            step_pq = d / "genes.parquet"
            pq.write_table(
                pa.table(
                    {
                        "gene_id": ["G1"],
                        "estimate_status": ["estimated"],
                        "effect": [effect],
                        "p_value": [0.01],
                        "q_value": [0.02],
                    }
                ),
                step_pq,
            )
            step_files, _ = kernel_figures.emit_kernel_figure_artifacts(
                "bulk_de",
                d,
                {
                    "statistics": {
                        "path": step_pq,
                        "kind": "table",
                        "format": "parquet",
                        "representation_class": "derived_summary",
                    }
                },
                run_id=rid,
                metrics={"tested": 1},
                extra={"sample_count": 2, "donor_count": 2},
            )
            if tamper:
                rep = Path(step_files["render_report"]["path"])
                rep_doc = json.loads(rep.read_text(encoding="utf-8"))
                rep_doc["plot"]["source_table_sha256"] = "f" * 64
                rep.write_bytes(contract_json_bytes(rep_doc))
            return execution._collect(d, step_files, prefix)

        collected = {
            **_make_step(step0_dir, "0-root.", effect0),
            **_make_step(step1_dir, "1-root.", effect1, tamper=tamper_report1),
        }
        plan_obj = {
            "session_id": sid,
            "branch_id": "primary",
            "plan_id": rid,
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
            "run_id": rid,
            "status": "completed",
            "plan_id": plan_id,
            "plan_sha256": plan_sha,
            "plan": {**plan_obj, "plan_id": plan_id},
        }
        with ctx.authority.daemon_transaction() as db:
            db.execute(
                """INSERT INTO scientific_daemon_runs(run_id,session_id,plan_id,plan_sha256,
                profile,pool,memory_mb,deadline_sec,status,pid,create_time,started_at,updated_at,cleanup_state)
                VALUES(?,?,?,?,'fixture','cpu',100,10,'completed',?,?,1,2,'confirmed')""",
                (rid, sid, plan_id, plan_sha, os.getpid(), psutil.Process().create_time()),
            )
            pub = receipts.publish(
                ctx,
                db,
                row,
                collected,
                {"metrics": {}, "tables": [], "limitations": ["Sweep."]},
                run_dir,
            )
            db.execute(
                "UPDATE scientific_daemon_runs SET receipt_json=? WHERE run_id=?",
                (canonical(pub).decode(), rid),
            )
            return pub

    pub_distinct = _publish_sweep("a" * 32, 1.2, 2.4)
    pub_identical = _publish_sweep("b" * 32, 1.2, 1.2)
    pub_tampered = _publish_sweep("c" * 32, 1.2, 2.4, tamper_report1=True)

    with ctx.authority.daemon_transaction() as db:
        binaries_d: dict[str, bytes] = {}
        ver_d, miss_d = research_package._figures(ctx, db, [pub_distinct], binaries_d)
        assert len(ver_d) == 2 and miss_d == []
        assert {v["image"] for v in ver_d} == {"figures/figure-01.png", "figures/figure-02.png"}

        binaries_i: dict[str, bytes] = {}
        ver_i, miss_i = research_package._figures(ctx, db, [pub_identical], binaries_i)
        assert len(ver_i) == 2 and miss_i == []

        # Tampered step 1 render_report must be rejected while step 0 still verifies
        binaries_t: dict[str, bytes] = {}
        ver_t, miss_t = research_package._figures(ctx, db, [pub_tampered], binaries_t)
        assert len(ver_t) == 1
        assert miss_t == [{"run_id": "c" * 32, "reason": "unverified_rendering_or_sidecar"}]

        # Duplicate report port within a step must still trigger uniqueness veto
        dup_pub = {
            **pub_distinct,
            "outputs": {
                **pub_distinct["outputs"],
                "1-root.figure_report": pub_distinct["outputs"]["1-root.render_report"],
            },
        }
        ver_dup, miss_dup = research_package._figures(ctx, db, [dup_pub], {})
        assert len(ver_dup) == 1
        assert miss_dup == [{"run_id": "a" * 32, "reason": "unverified_rendering_or_sidecar"}]


def test_tier2_sidecar_inner_plotted_statistics_privacy_and_raw_id_guard(
    workspace_tmp_path: Path,
) -> None:
    port_dir = workspace_tmp_path / "tier2_stats_guard"
    port_dir.mkdir(mode=0o700)
    svg_path = port_dir / "chart.svg"
    svg_path.write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>')
    sidecar_path = port_dir / "plot_sidecar.json"
    contract = {
        "outputs": {
            "figure": {"artifact_type": "file", "path": "/outputs/chart.svg", "required": True},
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

    valid_payloads = [
        {
            "axis_labels": {"x": "Condition", "y": "Median"},
            "sample_count": 4,
            "donor_count": 2,
            "transformations": ["log1p"],
            "plotted_statistics": [{"group": "A", "val": 1.0}],
            "clinical_release_allowed": False,
        },
        {
            "axis_labels": ["index", "z"],
            "sample_count": 2,
            "donor_count": 2,
            "transformations": [],
            "statistics": {"rgb": [5, 15, 25]},
        },
    ]
    for payload in valid_payloads:
        sidecar_path.write_text(json.dumps(payload, allow_nan=False), encoding="utf-8")
        hashes = tier2_artifacts.validate_ports(
            contract, step, {"figure": svg_path, "plot_sidecar": sidecar_path}
        )
        assert set(hashes) == {"chart.svg", "plot_sidecar.json"}

    bad_stats_entries = [
        ("plotted_statistics", [{"patient_id": "P1", "val": 1.0}]),
        ("plotted_statistics", [{"cell_id": "C1", "val": 1.0}]),
        ("plotted_statistics", [{"BARCODE": "ACGT", "val": 1.0}]),
        ("plotted_statistics", [{"raw_counts": 42}]),
        ("plotted_statistics", [{"feature_id": "F1", "val": 1.0}]),
        ("plotted_statistics", [{"ensembl_id": "ENSG0001", "val": 1.0}]),
        ("plotted_statistics", [{"diagnosis_code": "ICD10", "val": 1.0}]),
        ("plotted_statistics", [{"mrn": "M1", "val": 1.0}]),
        ("plotted_statistics", {"nested": {"columns": ["cell_id", "val"], "values": [1.0]}}),
        ("statistics", [{"patient_id": "P1", "val": 1.0}]),
        ("statistics", [{"cell_id": "C1", "val": 1.0}]),
    ]
    for key, stats_val in bad_stats_entries:
        payload = {
            "axis_labels": {"x": "X", "y": "Y"},
            "sample_count": 4,
            "donor_count": 2,
            "transformations": ["log1p"],
            key: stats_val,
            "clinical_release_allowed": False,
        }
        sidecar_path.write_text(json.dumps(payload, allow_nan=False), encoding="utf-8")
        with pytest.raises(ValueError):
            tier2_artifacts.validate_ports(
                contract, step, {"figure": svg_path, "plot_sidecar": sidecar_path}
            )


def test_tier2_parquet_plot_sidecar_privacy_clinical_and_finiteness_checks(
    workspace_tmp_path: Path,
) -> None:
    port_dir = workspace_tmp_path / "tier2_parquet_sidecar"
    port_dir.mkdir(mode=0o700)
    svg_path = port_dir / "chart.svg"
    svg_path.write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>')
    pq_path = port_dir / "plot_sidecar.parquet"
    contract = {
        "outputs": {
            "figure": {"artifact_type": "file", "path": "/outputs/chart.svg", "required": True},
            "plot_sidecar": {
                "artifact_type": "file",
                "path": "/outputs/plot_sidecar.parquet",
                "required": True,
            },
        },
        "execution": {"max_output_bytes": 100_000},
    }
    step = SimpleNamespace(
        outputs=[
            SimpleNamespace(name="figure", artifact_kind="figure"),
            SimpleNamespace(name="plot_sidecar", artifact_kind="table"),
        ]
    )

    # 1. Valid columnar Tier 2 Parquet plot_sidecar
    pq.write_table(
        pa.table(
            {
                "plotted_statistics": [1.25],
                "sample_count": [4],
                "donor_count": [2],
                "axis_labels": [["Condition", "Score"]],
                "transformations": [["log1p"]],
                "clinical_release_allowed": [False],
            }
        ),
        pq_path,
    )
    hashes = tier2_artifacts.validate_ports(
        contract, step, {"figure": svg_path, "plot_sidecar": pq_path}
    )
    assert set(hashes) == {"chart.svg", "plot_sidecar.parquet"}

    # Rejects clinical column, raw ID column, non-finite value, clinical_release_allowed=True, clinical transform
    bad_columnar_tables = [
        pa.table(
            {
                "plotted_statistics": [1.25],
                "sample_count": [4],
                "donor_count": [2],
                "axis_labels": [["Condition", "Score"]],
                "transformations": [["log1p"]],
                "patient_id": ["P1"],
            }
        ),
        pa.table(
            {
                "plotted_statistics": [1.25],
                "sample_count": [4],
                "donor_count": [2],
                "axis_labels": [["Condition", "Score"]],
                "transformations": [["log1p"]],
                "cell_id": ["C1"],
            }
        ),
        pa.table(
            {
                "plotted_statistics": [float("nan")],
                "sample_count": [4],
                "donor_count": [2],
                "axis_labels": [["Condition", "Score"]],
                "transformations": [["log1p"]],
            }
        ),
        pa.table(
            {
                "plotted_statistics": [1.25],
                "sample_count": [4],
                "donor_count": [2],
                "axis_labels": [["Condition", "Score"]],
                "transformations": [["log1p"]],
                "clinical_release_allowed": [True],
            }
        ),
        pa.table(
            {
                "plotted_statistics": [1.25],
                "sample_count": [4],
                "donor_count": [2],
                "axis_labels": [["Condition", "Score"]],
                "transformations": [["adjusted for diagnosis_code"]],
            }
        ),
    ]
    for tbl in bad_columnar_tables:
        pq.write_table(tbl, pq_path)
        with pytest.raises(ValueError):
            tier2_artifacts.validate_ports(
                contract, step, {"figure": svg_path, "plot_sidecar": pq_path}
            )

    # 2. Metadata-embedded devbench.plot_sidecar Parquet sidecar
    meta_ok = {
        "axis_labels": {"x": "Gene", "y": "Mean"},
        "transformations": ["log1p"],
        "sample_count": 4,
        "donor_count": 2,
        "clinical_release_allowed": False,
    }
    pq.write_table(
        pa.table({"gene_symbol": ["TP53"], "mean": [1.5]}).replace_schema_metadata(
            {b"devbench.plot_sidecar": json.dumps(meta_ok).encode()}
        ),
        pq_path,
    )
    hashes_meta = tier2_artifacts.validate_ports(
        contract, step, {"figure": svg_path, "plot_sidecar": pq_path}
    )
    assert set(hashes_meta) == {"chart.svg", "plot_sidecar.parquet"}

    # Metadata clinical_release_allowed=True and non-finite Parquet cells must fail
    pq.write_table(
        pa.table({"gene_symbol": ["TP53"], "mean": [1.5]}).replace_schema_metadata(
            {
                b"devbench.plot_sidecar": json.dumps(
                    {**meta_ok, "clinical_release_allowed": True}
                ).encode()
            }
        ),
        pq_path,
    )
    with pytest.raises(ValueError):
        tier2_artifacts.validate_ports(
            contract, step, {"figure": svg_path, "plot_sidecar": pq_path}
        )

    pq.write_table(
        pa.table({"gene_symbol": ["TP53"], "mean": [float("inf")]}).replace_schema_metadata(
            {b"devbench.plot_sidecar": json.dumps(meta_ok).encode()}
        ),
        pq_path,
    )
    with pytest.raises(ValueError):
        tier2_artifacts.validate_ports(
            contract, step, {"figure": svg_path, "plot_sidecar": pq_path}
        )


def test_tier2_sidecar_rejects_string_nonfinite_and_columnar_parquet_list_axis_and_extra_col_leaks(
    workspace_tmp_path: Path,
) -> None:
    port_dir = workspace_tmp_path / "tier2_r4_regression"
    port_dir.mkdir(mode=0o700)
    svg_path = port_dir / "chart.svg"
    svg_path.write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>')
    json_path = port_dir / "plot_sidecar.json"
    pq_path = port_dir / "plot_sidecar.parquet"

    json_contract = {
        "outputs": {
            "figure": {"artifact_type": "file", "path": "/outputs/chart.svg", "required": True},
            "plot_sidecar": {"artifact_type": "json", "path": "/outputs/plot_sidecar.json", "required": True},
        },
        "execution": {"max_output_bytes": 100_000},
    }
    pq_contract = {
        "outputs": {
            "figure": {"artifact_type": "file", "path": "/outputs/chart.svg", "required": True},
            "plot_sidecar": {
                "artifact_type": "file",
                "path": "/outputs/plot_sidecar.parquet",
                "required": True,
            },
        },
        "execution": {"max_output_bytes": 100_000},
    }
    step = SimpleNamespace(
        outputs=[
            SimpleNamespace(name="figure", artifact_kind="figure"),
            SimpleNamespace(name="plot_sidecar", artifact_kind="table"),
        ]
    )

    nonfinite_tokens = ("NaN", "Inf", "-Infinity", "+Inf", " nan ")
    for stats_key in ("plotted_statistics", "statistics"):
        for token in nonfinite_tokens:
            payload = {
                "axis_labels": {"x": "X", "y": "Y"},
                "sample_count": 4,
                "donor_count": 2,
                "transformations": ["log1p"],
                stats_key: {"deep": [{"val": token}]},
                "clinical_release_allowed": False,
            }
            json_path.write_text(json.dumps(payload, allow_nan=False), encoding="utf-8")
            with pytest.raises(ValueError):
                tier2_artifacts.validate_ports(
                    json_contract, step, {"figure": svg_path, "plot_sidecar": json_path}
                )

        bad_key_payload = {
            "axis_labels": {"x": "X", "y": "Y"},
            "sample_count": 4,
            "donor_count": 2,
            "transformations": ["log1p"],
            stats_key: {"deep": [{"NaN": 1.0}]},
            "clinical_release_allowed": False,
        }
        json_path.write_text(json.dumps(bad_key_payload, allow_nan=False), encoding="utf-8")
        with pytest.raises(ValueError):
            tier2_artifacts.validate_ports(
                json_contract, step, {"figure": svg_path, "plot_sidecar": json_path}
            )

    # Parquet plotted_statistics / statistics with stringified non-finite tokens or "NaN" dict key
    for stats_col in ("plotted_statistics", "statistics"):
        for token in nonfinite_tokens:
            token_cols: dict[str, object] = {
                "plotted_statistics": [1.0],
                "sample_count": [4],
                "donor_count": [2],
                "axis_labels": [["Condition", "Score"]],
                "transformations": [["log1p"]],
            }
            token_cols[stats_col] = [token]
            pq.write_table(pa.table(token_cols), pq_path)
            with pytest.raises(ValueError):
                tier2_artifacts.validate_ports(
                    pq_contract, step, {"figure": svg_path, "plot_sidecar": pq_path}
                )

        bad_key_cols: dict[str, object] = {
            "plotted_statistics": [1.0],
            "sample_count": [4],
            "donor_count": [2],
            "axis_labels": [["Condition", "Score"]],
            "transformations": [["log1p"]],
        }
        bad_key_cols[stats_col] = [{"NaN": 1.0}]
        pq.write_table(pa.table(bad_key_cols), pq_path)
        with pytest.raises(ValueError):
            tier2_artifacts.validate_ports(
                pq_contract, step, {"figure": svg_path, "plot_sidecar": pq_path}
            )

    # Columnar Parquet list axis_labels & extra column string checks
    bad_columnar = [
        pa.table(
            {
                "plotted_statistics": [1.0],
                "sample_count": [4],
                "donor_count": [2],
                "axis_labels": [["cell_id", "Y"]],
                "transformations": [["log1p"]],
            }
        ),
        pa.table(
            {
                "plotted_statistics": [1.0],
                "sample_count": [4],
                "donor_count": [2],
                "axis_labels": [["NaN", "Y"]],
                "transformations": [["log1p"]],
            }
        ),
        pa.table(
            {
                "plotted_statistics": [1.0],
                "sample_count": [4],
                "donor_count": [2],
                "axis_labels": [["Condition", "Score"]],
                "transformations": [["log1p"]],
                "notes": ["patient_id"],
            }
        ),
        pa.table(
            {
                "plotted_statistics": [1.0],
                "sample_count": [4],
                "donor_count": [2],
                "axis_labels": [["Condition", "Score"]],
                "transformations": [["log1p"]],
                "notes": ["cell_id"],
            }
        ),
        pa.table(
            {
                "plotted_statistics": [1.0],
                "sample_count": [4],
                "donor_count": [2],
                "axis_labels": [["Condition", "Score"]],
                "transformations": [["log1p"]],
                "notes": ["NaN"],
            }
        ),
    ]
    for tbl in bad_columnar:
        pq.write_table(tbl, pq_path)
        with pytest.raises(ValueError):
            tier2_artifacts.validate_ports(
                pq_contract, step, {"figure": svg_path, "plot_sidecar": pq_path}
            )

    # Legitimate aggregate strings in extra columns must pass
    for ok_note in ("aggregate summary", "ok", "TP53", "treated"):
        ok_tbl = pa.table(
            {
                "plotted_statistics": [1.0],
                "sample_count": [4],
                "donor_count": [2],
                "axis_labels": [["Condition", "Score"]],
                "transformations": [["log1p"]],
                "notes": [ok_note],
            }
        )
        pq.write_table(ok_tbl, pq_path)
        hashes = tier2_artifacts.validate_ports(
            pq_contract, step, {"figure": svg_path, "plot_sidecar": pq_path}
        )
        assert set(hashes) == {"chart.svg", "plot_sidecar.parquet"}


def test_tier2_sidecar_m5_hardening_signed_nan_axes_transforms_and_extra_metadata(
    workspace_tmp_path: Path,
) -> None:
    port_dir = workspace_tmp_path / "tier2_m5_hardening"
    port_dir.mkdir(mode=0o700)
    svg_path = port_dir / "chart.svg"
    svg_path.write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>')
    json_path = port_dir / "plot_sidecar.json"
    pq_path = port_dir / "plot_sidecar.parquet"

    json_contract = {
        "outputs": {
            "figure": {"artifact_type": "file", "path": "/outputs/chart.svg", "required": True},
            "plot_sidecar": {"artifact_type": "json", "path": "/outputs/plot_sidecar.json", "required": True},
        },
        "execution": {"max_output_bytes": 100_000},
    }
    pq_contract = {
        "outputs": {
            "figure": {"artifact_type": "file", "path": "/outputs/chart.svg", "required": True},
            "plot_sidecar": {
                "artifact_type": "file",
                "path": "/outputs/plot_sidecar.parquet",
                "required": True,
            },
        },
        "execution": {"max_output_bytes": 100_000},
    }
    step = SimpleNamespace(
        outputs=[
            SimpleNamespace(name="figure", artifact_kind="figure"),
            SimpleNamespace(name="plot_sidecar", artifact_kind="table"),
        ]
    )

    base_json = {
        "axis_labels": {"x": "Condition", "y": "Score"},
        "sample_count": 4,
        "donor_count": 2,
        "transformations": ["log1p"],
        "plotted_statistics": [{"group": "A", "val": 1.25}],
        "clinical_release_allowed": False,
    }
    json_path.write_text(json.dumps(base_json, allow_nan=False), encoding="utf-8")
    assert set(
        tier2_artifacts.validate_ports(
            json_contract, step, {"figure": svg_path, "plot_sidecar": json_path}
        )
    ) == {"chart.svg", "plot_sidecar.json"}

    bad_json_payloads = [
        {**base_json, "plotted_statistics": [{"group": "A", "val": "-nan"}]},
        {**base_json, "plotted_statistics": [{"group": "A", "val": "+nan"}]},
        {**base_json, "axis_labels": ["cell_id", "Y"]},
        {**base_json, "axis_labels": ["NaN", "Y"]},
        {**base_json, "axis_labels": {"x": "cell_id", "y": "Score"}},
        {**base_json, "axis_labels": {"x": "-nan", "y": "Score"}},
        {**base_json, "axis_labels": {"+nan": "Condition", "y": "Score"}},
        {**base_json, "axes": {"bad": "patient_id"}},
        {**base_json, "transformations": ["cell_id"]},
        {**base_json, "transformations": ["NaN"]},
        {**base_json, "transformations": ["-nan"]},
        {**base_json, "notes": "patient_id"},
        {**base_json, "extra": {"val": "NaN"}},
        {**base_json, "extra": {"val": "+nan"}},
        {**base_json, "columns": ["cell_id"]},
        {**base_json, "rows": [["patient_id", 1.0]]},
    ]
    for bad_payload in bad_json_payloads:
        json_path.write_text(json.dumps(bad_payload, allow_nan=False), encoding="utf-8")
        with pytest.raises(ValueError):
            tier2_artifacts.validate_ports(
                json_contract, step, {"figure": svg_path, "plot_sidecar": json_path}
            )

    # Paired columns + rows with clinical_release_allowed=False passes; extra clinical metadata fails
    table_json = {
        "axis_labels": {"x": "Gene", "y": "Score"},
        "sample_count": 4,
        "donor_count": 2,
        "transformations": ["log1p"],
        "columns": ["gene", "value"],
        "rows": [["TP53", 1.5]],
        "clinical_release_allowed": False,
    }
    json_path.write_text(json.dumps(table_json, allow_nan=False), encoding="utf-8")
    assert set(
        tier2_artifacts.validate_ports(
            json_contract, step, {"figure": svg_path, "plot_sidecar": json_path}
        )
    ) == {"chart.svg", "plot_sidecar.json"}
    json_path.write_text(
        json.dumps({**table_json, "notes": "patient_id"}, allow_nan=False),
        encoding="utf-8",
    )
    with pytest.raises(ValueError):
        tier2_artifacts.validate_ports(
            json_contract, step, {"figure": svg_path, "plot_sidecar": json_path}
        )

    # Signed NaN strings in columnar Parquet sidecar
    for bad_token in ("-nan", "+nan"):
        pq.write_table(
            pa.table(
                {
                    "plotted_statistics": [bad_token],
                    "sample_count": [4],
                    "donor_count": [2],
                    "axis_labels": [["Condition", "Score"]],
                    "transformations": [["log1p"]],
                }
            ),
            pq_path,
        )
        with pytest.raises(ValueError):
            tier2_artifacts.validate_ports(
                pq_contract, step, {"figure": svg_path, "plot_sidecar": pq_path}
            )

    # Metadata-embedded devbench.plot_sidecar Parquet sidecar: valid clinical_release_allowed=False passes,
    # while extra metadata keys with clinical/forbidden/non-finite tokens fail.
    meta_ok = {
        "axis_labels": {"x": "Gene", "y": "Mean"},
        "transformations": ["log1p"],
        "sample_count": 4,
        "donor_count": 2,
        "clinical_release_allowed": False,
    }
    base_tbl = pa.table({"gene_symbol": ["TP53"], "mean": [1.5]})
    pq.write_table(
        base_tbl.replace_schema_metadata(
            {b"devbench.plot_sidecar": json.dumps(meta_ok).encode()}
        ),
        pq_path,
    )
    assert set(
        tier2_artifacts.validate_ports(
            pq_contract, step, {"figure": svg_path, "plot_sidecar": pq_path}
        )
    ) == {"chart.svg", "plot_sidecar.parquet"}

    for bad_extra in (
        {"plotted_statistics": {"val": "NaN"}},
        {"plotted_statistics": {"val": "-nan"}},
        {"notes": "patient_id"},
        {"extra": {"val": "+nan"}},
        {"extra": {"barcode": "ACGT"}},
    ):
        pq.write_table(
            base_tbl.replace_schema_metadata(
                {b"devbench.plot_sidecar": json.dumps({**meta_ok, **bad_extra}).encode()}
            ),
            pq_path,
        )
        with pytest.raises(ValueError):
            tier2_artifacts.validate_ports(
                pq_contract, step, {"figure": svg_path, "plot_sidecar": pq_path}
            )


def test_t5_sidecar_row_privacy_nonfinite_strings_and_kernel_counts_bool(
    workspace_tmp_path: Path,
) -> None:
    port_dir = workspace_tmp_path / "t5_sidecar_rows"
    port_dir.mkdir(mode=0o700)
    svg_path = port_dir / "chart.svg"
    svg_path.write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>')
    json_path = port_dir / "plot_sidecar.json"
    pq_path = port_dir / "plot_sidecar.parquet"

    json_contract = {
        "outputs": {
            "figure": {"artifact_type": "file", "path": "/outputs/chart.svg", "required": True},
            "plot_sidecar": {"artifact_type": "json", "path": "/outputs/plot_sidecar.json", "required": True},
        },
        "execution": {"max_output_bytes": 100_000},
    }
    pq_contract = {
        "outputs": {
            "figure": {"artifact_type": "file", "path": "/outputs/chart.svg", "required": True},
            "plot_sidecar": {"artifact_type": "file", "path": "/outputs/plot_sidecar.parquet", "required": True},
        },
        "execution": {"max_output_bytes": 100_000},
    }
    step = SimpleNamespace(
        outputs=[
            SimpleNamespace(name="figure", artifact_kind="figure"),
            SimpleNamespace(name="plot_sidecar", artifact_kind="table"),
        ]
    )

    base_meta = {
        "axis_labels": {"x": "Gene", "y": "Mean"},
        "transformations": ["log1p"],
        "sample_count": 4,
        "donor_count": 2,
        "clinical_release_allowed": False,
    }

    # Valid gene symbols like NANOG, IFNG, INF2 must pass both JSON and Parquet checks
    ok_json = {
        **base_meta,
        "columns": ["gene_symbol", "note", "mean"],
        "rows": [["NANOG", "IFNG", 1.5], ["INF2", "treated", 2.0]],
    }
    json_path.write_text(json.dumps(ok_json, allow_nan=False), encoding="utf-8")
    plot_sidecars.verify_plot_sidecar(json_path, "json")
    tier2_artifacts.validate_ports(json_contract, step, {"figure": svg_path, "plot_sidecar": json_path})

    ok_pq_tbl = pa.table(
        {"gene_symbol": ["NANOG", "INF2"], "note": ["IFNG", "treated"], "mean": [1.5, 2.0]}
    ).replace_schema_metadata({b"devbench.plot_sidecar": json.dumps(base_meta).encode()})
    pq.write_table(ok_pq_tbl, pq_path)
    plot_sidecars.verify_plot_sidecar(pq_path, "parquet")
    tier2_artifacts.validate_ports(pq_contract, step, {"figure": svg_path, "plot_sidecar": pq_path})

    # Stringified non-finite & privacy/identifying tokens inside rows must be rejected in BOTH MCP and Tier 2
    bad_row_tokens = (
        "NaN",
        "+nan",
        "-nan",
        "Inf",
        "-Inf",
        "Infinity",
        "patient_id",
        "subject_id",
        "clinical(123)",
        "cell_id",
        "barcode",
        "raw_counts",
        "private_data_local_studio_only",
    )
    for token in bad_row_tokens:
        bad_json = {
            **base_meta,
            "columns": ["gene_symbol", "note", "mean"],
            "rows": [["TP53", token, 1.5]],
        }
        json_path.write_text(json.dumps(bad_json, allow_nan=False), encoding="utf-8")
        with pytest.raises(OperationBlocked, match="scientific_refusal"):
            plot_sidecars.verify_plot_sidecar(json_path, "json")
        with pytest.raises(ValueError):
            tier2_artifacts.validate_ports(
                json_contract, step, {"figure": svg_path, "plot_sidecar": json_path}
            )

        bad_pq_tbl = pa.table(
            {"gene_symbol": ["TP53"], "note": [token], "mean": [1.5]}
        ).replace_schema_metadata({b"devbench.plot_sidecar": json.dumps(base_meta).encode()})
        pq.write_table(bad_pq_tbl, pq_path)
        with pytest.raises(OperationBlocked, match="scientific_refusal"):
            plot_sidecars.verify_plot_sidecar(pq_path, "parquet")
        with pytest.raises(ValueError):
            tier2_artifacts.validate_ports(
                pq_contract, step, {"figure": svg_path, "plot_sidecar": pq_path}
            )

    # Minor hardening: kernel_figures._counts_from_doc rejects bool counts
    counts = kernel_figures._counts_from_doc(
        {"sample_count": True, "donor_count": False}, {}, None
    )
    assert counts == (0, 0)
    assert all(type(c) is int for c in counts)
    counts_extra = kernel_figures._counts_from_doc(
        {}, {}, {"sample_count": True, "donor_count": True}
    )
    assert counts_extra == (0, 0)
    assert all(type(c) is int for c in counts_extra)


def test_t5_round3_sidecar_barcode_row_and_metadata_custody_scans(
    workspace_tmp_path: Path,
) -> None:
    port_dir = workspace_tmp_path / "t5_round3_sidecars"
    port_dir.mkdir(mode=0o700)
    svg_path = port_dir / "chart.svg"
    svg_path.write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>')
    json_path = port_dir / "plot_sidecar.json"
    pq_path = port_dir / "plot_sidecar.parquet"

    json_contract = {
        "outputs": {
            "figure": {"artifact_type": "file", "path": "/outputs/chart.svg", "required": True},
            "plot_sidecar": {"artifact_type": "json", "path": "/outputs/plot_sidecar.json", "required": True},
        },
        "execution": {"max_output_bytes": 100_000},
    }
    pq_contract = {
        "outputs": {
            "figure": {"artifact_type": "file", "path": "/outputs/chart.svg", "required": True},
            "plot_sidecar": {"artifact_type": "file", "path": "/outputs/plot_sidecar.parquet", "required": True},
        },
        "execution": {"max_output_bytes": 100_000},
    }
    step = SimpleNamespace(
        outputs=[
            SimpleNamespace(name="figure", artifact_kind="figure"),
            SimpleNamespace(name="plot_sidecar", artifact_kind="table"),
        ]
    )

    legit_meta = {
        "axis_labels": {"x": "Gene", "y": "Mean"},
        "transformations": ["log1p"],
        "sample_count": 4,
        "donor_count": 2,
        "plot_kind": "bulk_volcano",
        "title": "NANOG & IFNG vs INF2",
        "reference_group": "Control",
        "data_classification": "synthetic",
        "clinical_release_allowed": False,
    }
    legit_json = {
        **legit_meta,
        "columns": ["gene_symbol", "note", "mean"],
        "rows": [["NANOG", "IFNG", 1.5], ["INF2", "Control", 2.0]],
    }
    json_path.write_text(json.dumps(legit_json, allow_nan=False), encoding="utf-8")
    plot_sidecars.verify_plot_sidecar(json_path, "json")
    tier2_artifacts.validate_ports(json_contract, step, {"figure": svg_path, "plot_sidecar": json_path})

    legit_pq = pa.table(
        {"gene_symbol": ["NANOG", "INF2"], "note": ["IFNG", "Control"], "mean": [1.5, 2.0]}
    ).replace_schema_metadata({b"devbench.plot_sidecar": json.dumps(legit_meta).encode()})
    pq.write_table(legit_pq, pq_path)
    plot_sidecars.verify_plot_sidecar(pq_path, "parquet")
    tier2_artifacts.validate_ports(pq_contract, step, {"figure": svg_path, "plot_sidecar": pq_path})

    # 1. barcode=AACCTT in JSON/Parquet rows must be rejected in BOTH MCP and Tier 2
    bad_barcode_json = {**legit_json, "rows": [["barcode=AACCTT", "ok", 1.0]]}
    json_path.write_text(json.dumps(bad_barcode_json, allow_nan=False), encoding="utf-8")
    with pytest.raises(OperationBlocked, match="scientific_refusal"):
        plot_sidecars.verify_plot_sidecar(json_path, "json")
    with pytest.raises(ValueError):
        tier2_artifacts.validate_ports(json_contract, step, {"figure": svg_path, "plot_sidecar": json_path})

    bad_barcode_pq = pa.table(
        {"gene_symbol": ["barcode=AACCTT"], "note": ["ok"], "mean": [1.0]}
    ).replace_schema_metadata({b"devbench.plot_sidecar": json.dumps(legit_meta).encode()})
    pq.write_table(bad_barcode_pq, pq_path)
    with pytest.raises(OperationBlocked, match="scientific_refusal"):
        plot_sidecars.verify_plot_sidecar(pq_path, "parquet")
    with pytest.raises(ValueError):
        tier2_artifacts.validate_ports(pq_contract, step, {"figure": svg_path, "plot_sidecar": pq_path})

    # 2. Arbitrary/nested metadata bypasses and private data_classification rejected in JSON & Parquet
    bad_meta_extras = [
        {"notes": "patient_id=123"},
        {"notes": "barcode=AACCTT"},
        {"notes": "clinical(abc)"},
        {"notes": "private_data_local_studio_only"},
        {"extra": {"nested": " +NaN "}},
        {"barcode": "ACGT"},
        {"data_classification": "private"},
        {"data_classification": "CLINICAL"},
        {"data_classification": "private_clinical"},
        {"data_classification": "controlled_access"},
        {"extra": {"data_classification": "controlled_access"}},
        {"extra": {"clinical_release_allowed": True}},
    ]
    base_pq = pa.table({"gene_symbol": ["NANOG"], "note": ["IFNG"], "mean": [1.5]})
    for extra in bad_meta_extras:
        bad_json = {**legit_json, **extra}
        json_path.write_text(json.dumps(bad_json, allow_nan=False), encoding="utf-8")
        with pytest.raises(OperationBlocked, match="scientific_refusal"):
            plot_sidecars.verify_plot_sidecar(json_path, "json")
        with pytest.raises(ValueError):
            tier2_artifacts.validate_ports(json_contract, step, {"figure": svg_path, "plot_sidecar": json_path})

        bad_pq = base_pq.replace_schema_metadata(
            {b"devbench.plot_sidecar": json.dumps({**legit_meta, **extra}).encode()}
        )
        pq.write_table(bad_pq, pq_path)
        with pytest.raises(OperationBlocked, match="scientific_refusal"):
            plot_sidecars.verify_plot_sidecar(pq_path, "parquet")
        with pytest.raises(ValueError):
            tier2_artifacts.validate_ports(pq_contract, step, {"figure": svg_path, "plot_sidecar": pq_path})


def test_t5_round4_legacy_columnar_parquet_rejects_forbidden_column_tokens(
    workspace_tmp_path: Path,
) -> None:
    port_dir = workspace_tmp_path / "t5_round4_legacy_pq"
    port_dir.mkdir(mode=0o700)
    svg_path = port_dir / "chart.svg"
    svg_path.write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>')
    pq_path = port_dir / "legacy_sidecar.parquet"

    pq_contract = {
        "outputs": {
            "figure": {"artifact_type": "file", "path": "/outputs/chart.svg", "required": True},
            "plot_sidecar": {"artifact_type": "file", "path": "/outputs/legacy_sidecar.parquet", "required": True},
        },
        "execution": {"max_output_bytes": 100_000},
    }
    step = SimpleNamespace(
        outputs=[
            SimpleNamespace(name="figure", artifact_kind="figure"),
            SimpleNamespace(name="plot_sidecar", artifact_kind="table"),
        ]
    )

    valid_legacy = pa.table(
        {
            "plotted_statistics": [{"gene": "NANOG", "mean": 1.5}],
            "sample_count": [4],
            "donor_count": [2],
            "axis_labels": [{"x": "Gene", "y": "Mean"}],
            "transformations": [["log1p"]],
            "clinical_release_allowed": [False],
            "note": ["IFNG vs INF2"],
        }
    )
    pq.write_table(valid_legacy, pq_path)
    hashes = tier2_artifacts.validate_ports(
        pq_contract, step, {"figure": svg_path, "plot_sidecar": pq_path}
    )
    assert set(hashes) == {"chart.svg", "legacy_sidecar.parquet"}

    for bad_col in (
        "barcode=AACCTT",
        "cell_id=1",
        "subject_id=S1",
        "ensembl_id=ENSG1",
        "patient_id=1",
        "feature_id=F1",
        "raw_counts=1",
        "private_data_local_studio_only",
        "note_private_data_local_studio_only",
    ):
        bad_legacy = pa.table(
            {
                "plotted_statistics": [{"gene": "NANOG", "mean": 1.5}],
                "sample_count": [4],
                "donor_count": [2],
                "axis_labels": [{"x": "Gene", "y": "Mean"}],
                "transformations": [["log1p"]],
                bad_col: ["redacted"],
            }
        )
        pq.write_table(bad_legacy, pq_path)
        with pytest.raises(ValueError, match="Invalid Parquet plot_sidecar column"):
            tier2_artifacts.validate_ports(
                pq_contract, step, {"figure": svg_path, "plot_sidecar": pq_path}
            )


def test_t5_round5_all_59_kernel_meta_pass_sidecar_and_plotly_validators() -> None:
    from devbench.platform import workbench_receipt_plots

    assert len(kernel_figures._KERNEL_META) == 59
    for kernel_id, meta_tuple in kernel_figures._KERNEL_META.items():
        chart_type = meta_tuple[2]
        if chart_type == "interval":
            columns = ["gene_symbol", "effect", "lower", "upper"]
            rows = [["G1", 0.5, 0.1, 0.9], ["G2", -0.2, -0.5, 0.1]]
            uncertainty_columns = ["lower", "upper"]
        elif chart_type == "scatter":
            columns = ["gene_symbol", "effect", "q_value"]
            rows = [["G1", 1.2, 0.01], ["G2", -0.8, 0.05]]
            uncertainty_columns = []
        else:
            columns = ["gene_symbol", "value"]
            rows = [["G1", 1.2], ["G2", 0.8]]
            uncertainty_columns = []
        base = {
            "axis_labels": {"x": "Metric", "y": "Value"},
            "transformations": ["identity"],
            "sample_count": 4,
            "donor_count": 2,
            "columns": columns,
            "rows": rows,
            "uncertainty_columns": uncertainty_columns,
        }
        enriched = kernel_figures.enrich_sidecar(base, kernel_id)
        plot_sidecars._metadata(enriched, enriched["columns"])
        tier2_artifacts._check_sidecar(enriched)
        fig = workbench_receipt_plots.sidecar_plotly_figure(enriched)
        assert fig is not None, f"{kernel_id} failed sidecar_plotly_figure"


def test_t5_round6_sidecar_and_tier2_reject_ssn_allow_benign_words(
    workspace_tmp_path: Path,
) -> None:
    port_dir = workspace_tmp_path / "t5_round6_ssn"
    port_dir.mkdir(mode=0o700)
    svg_path = port_dir / "chart.svg"
    svg_path.write_bytes(b'<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>')
    json_path = port_dir / "plot_sidecar.json"
    pq_path = port_dir / "plot_sidecar.parquet"

    json_contract = {
        "outputs": {
            "figure": {"artifact_type": "file", "path": "/outputs/chart.svg", "required": True},
            "plot_sidecar": {"artifact_type": "json", "path": "/outputs/plot_sidecar.json", "required": True},
        },
        "execution": {"max_output_bytes": 100_000},
    }
    pq_contract = {
        "outputs": {
            "figure": {"artifact_type": "file", "path": "/outputs/chart.svg", "required": True},
            "plot_sidecar": {"artifact_type": "file", "path": "/outputs/plot_sidecar.parquet", "required": True},
        },
        "execution": {"max_output_bytes": 100_000},
    }
    step = SimpleNamespace(
        outputs=[
            SimpleNamespace(name="figure", artifact_kind="figure"),
            SimpleNamespace(name="plot_sidecar", artifact_kind="table"),
        ]
    )

    legit_meta = {
        "axis_labels": {"x": "Gene expression", "y": "Mean"},
        "transformations": ["compression-free missing check"],
        "sample_count": 4,
        "donor_count": 2,
        "title": "Expression & compression summary",
        "clinical_release_allowed": False,
    }
    legit_json = {
        **legit_meta,
        "columns": ["gene_symbol", "note", "mean"],
        "rows": [["NANOG", "expression missing", 1.5]],
    }
    json_path.write_text(json.dumps(legit_json, allow_nan=False), encoding="utf-8")
    plot_sidecars.verify_plot_sidecar(json_path, "json")
    tier2_artifacts.validate_ports(json_contract, step, {"figure": svg_path, "plot_sidecar": json_path})

    for bad_ssn in ("ssn", "ssn=123-45-6789", "ssn123"):
        bad_json = {**legit_json, "rows": [[bad_ssn, "ok", 1.5]]}
        json_path.write_text(json.dumps(bad_json, allow_nan=False), encoding="utf-8")
        with pytest.raises(OperationBlocked, match="scientific_refusal"):
            plot_sidecars.verify_plot_sidecar(json_path, "json")
        with pytest.raises(ValueError):
            tier2_artifacts.validate_ports(json_contract, step, {"figure": svg_path, "plot_sidecar": json_path})

        bad_meta_json = {**legit_json, "title": f"Summary ({bad_ssn})"}
        json_path.write_text(json.dumps(bad_meta_json, allow_nan=False), encoding="utf-8")
        with pytest.raises(OperationBlocked, match="scientific_refusal"):
            plot_sidecars.verify_plot_sidecar(json_path, "json")
        with pytest.raises(ValueError):
            tier2_artifacts.validate_ports(json_contract, step, {"figure": svg_path, "plot_sidecar": json_path})

        bad_pq = pa.table(
            {"gene_symbol": [bad_ssn], "note": ["ok"], "mean": [1.5]}
        ).replace_schema_metadata({b"devbench.plot_sidecar": json.dumps(legit_meta).encode()})
        pq.write_table(bad_pq, pq_path)
        with pytest.raises(OperationBlocked, match="scientific_refusal"):
            plot_sidecars.verify_plot_sidecar(pq_path, "parquet")
        with pytest.raises(ValueError):
            tier2_artifacts.validate_ports(pq_contract, step, {"figure": svg_path, "plot_sidecar": pq_path})







