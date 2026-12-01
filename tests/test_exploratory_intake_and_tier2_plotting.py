"""Regression tests for unclassified intake, E0->E2 Plan B, Tier 2 & plots."""

from __future__ import annotations

import base64
import json
import os
from pathlib import Path
from types import SimpleNamespace

import anndata as ad
import numpy as np
import pandas as pd
import psutil
import pytest
from scipy import sparse

from devbench.daemon import ipc
from devbench.engine.exploratory_images import (
    EXPLORATORY_IMAGE_ID,
    EXPLORATORY_IMAGES,
    EXPLORATORY_PINS,
)
from devbench.engine.workflow_operations import OperationBlocked
from devbench.mcp import (
    execution,
    kernel_figures,
    receipts,
    registry,
    review_evidence,
    runtime,
    script_runtime,
    server,
)
from devbench.mcp.context import ControlPlane
from devbench.platform import workbench_receipt_plots
from devbench.platform.plugin_jobs import JobStore, canonical
from tests.test_research_daemon import _stop_when_idle, _until

pytestmark = pytest.mark.wal


@pytest.fixture
def control(workspace_tmp_path: Path):
    inputs = workspace_tmp_path / "inputs"
    workspace = workspace_tmp_path / "workspace"
    inputs.mkdir(mode=0o700)
    workspace.mkdir(mode=0o700)
    plugin = SimpleNamespace(
        jobs=JobStore(workspace), input_root=inputs, mounted_image_id=None
    )
    return ControlPlane(
        plugin,
        config={"offline_only": True},
        studio_url="http://127.0.0.1:8765",
    )


def _write_stage_h5ad(path: Path, stage: str, values: list[list[float]]) -> Path:
    genes = ["Mnx1", "Isl1", "Lhx3", "Chat"]
    n_cells = len(values)
    obs = pd.DataFrame(
        {
            "stage": [stage] * n_cells,
            "cell_type": ["motor_neuron"] * n_cells,
        },
        index=[f"{stage}_c{i}" for i in range(n_cells)],
    )
    var = pd.DataFrame({"gene_symbol": genes}, index=genes)
    adata = ad.AnnData(
        X=sparse.csr_matrix(np.asarray(values, dtype=np.float32)),
        obs=obs,
        var=var,
    )
    adata.uns["log1p"] = {"base": None}
    adata.write_h5ad(path)
    return path


def _register_normalized(
    ctx: ControlPlane,
    path: Path,
    *,
    sid: str | None = None,
    revision: int | None = None,
    classification: str = "synthetic",
) -> dict:
    payload = {
        "session_id": sid,
        "expected_revision": revision,
        "input": {
            "path": str(path),
            "file_kind": "expression",
            "investigation_role": "primary_cohort",
            "data_classification": classification,
        },
        "representation_class": "size_factor_normalized",
        "provenance_declaration": {
            "origin": "user_declaration",
            "source": f"Synthetic log-normalized matrix {path.name}",
            "biological_unit": None,
            "count_provenance": (
                "log1p size-factor normalized expression; raw counts absent"
            ),
        },
    }
    reply = server.dispatch(ctx, "register_investigation_input", payload)
    assert not reply.isError, reply.structuredContent
    return reply.structuredContent


def test_unclassified_intake_remediation_fail_closed_and_sticky_taint(
    control: ControlPlane,
) -> None:
    sample = _write_stage_h5ad(
        control.input_root / "e09_motor.h5ad",
        "e09",
        [[1.2, 0.8, 0.5, 0.0], [2.4, 1.6, 1.1, 0.4]],
    )
    # 1. Omitted data_classification defaults to "unclassified" and stays fail-closed,
    #    with ask-once remediation and explicit no-bypass prohibition.
    omitted = server.dispatch(
        control,
        "inspect_inputs",
        {"inputs": [{"path": str(sample), "file_kind": "expression"}]},
    )
    assert omitted.isError
    err_omitted = omitted.structuredContent
    assert err_omitted["category"] == "private_data_local_studio_only"
    assert err_omitted["reason"] == "private_data_local_studio_only"
    assert "unclassified" in err_omitted["remediation"].casefold()
    assert "ask the user once" in err_omitted["remediation"].casefold()
    assert "never bypass" in err_omitted["remediation"].casefold()
    assert "e09_motor" not in json.dumps(err_omitted)
    assert err_omitted["studio_url"] is not None

    # 2. inspect_inputs refusal on unclassified did NOT taint the digest prematurely:
    #    after explicit user confirmation as synthetic/public, inspect_inputs succeeds.
    confirmed_public = server.dispatch(
        control,
        "inspect_inputs",
        {
            "inputs": [
                {
                    "path": str(sample),
                    "file_kind": "expression",
                    "data_classification": "synthetic",
                }
            ]
        },
    )
    assert not confirmed_public.isError, confirmed_public.structuredContent
    profile = confirmed_public.structuredContent["inputs"][0]
    assert profile["axes"]["observations"] == 2
    assert profile["count_1_forensics"]["suspected_transformed"] is True

    # 3. Confirmed private/clinical or clinical path gets confirmed-private remediation
    #    (NOT the ask-once unclassified prompt).
    clinical_path = _write_stage_h5ad(
        control.input_root / "patientID_42_SENTINEL.h5ad",
        "e09",
        [[1.0, 0.5, 0.2, 0.1]],
    )
    private_cases = (
        {
            "path": str(sample),
            "file_kind": "expression",
            "data_classification": "private",
        },
        {
            "path": str(sample),
            "file_kind": "expression",
            "data_classification": "clinical",
        },
        {"path": str(sample), "file_kind": "expression", "clinical_metadata": True},
        {"path": str(clinical_path), "file_kind": "expression"},
    )
    for entry in private_cases:
        denied = server.dispatch(control, "inspect_inputs", {"inputs": [entry]})
        assert denied.isError
        body = denied.structuredContent
        assert body["category"] == "private_data_local_studio_only"
        assert "confirmed private/clinical" in body["remediation"].casefold()
        assert "ask the user once" not in body["remediation"].casefold()
        assert "never bypass" in body["remediation"].casefold()
        assert "SENTINEL" not in json.dumps(body)

    # 4. Mixed batch (unclassified + private) must stay confirmed-private.
    mixed = server.dispatch(
        control,
        "inspect_inputs",
        {
            "inputs": [
                {"path": str(sample), "file_kind": "expression"},
                {
                    "path": str(sample),
                    "file_kind": "expression",
                    "data_classification": "private",
                },
            ]
        },
    )
    assert mixed.isError
    assert (
        "confirmed private/clinical"
        in mixed.structuredContent["remediation"].casefold()
    )

    # 5. Registering as unclassified stays fail-closed and sticky-taints the digest.
    unclassified_reg = server.dispatch(
        control,
        "register_investigation_input",
        {
            "input": {
                "path": str(sample),
                "file_kind": "expression",
                "investigation_role": "primary_cohort",
            },
            "representation_class": "size_factor_normalized",
            "provenance_declaration": {
                "origin": "user_declaration",
                "source": "Unlabeled matrix",
            },
        },
    )
    assert not unclassified_reg.isError, unclassified_reg.structuredContent
    grant = unclassified_reg.structuredContent
    assert grant["private_tainted"] is True
    assert grant["artifact"] is None
    assert grant["opaque_artifact"] is not None
    assert grant["category"] == "private_data_local_studio_only"
    assert "unclassified" in grant["remediation"].casefold()
    assert "never bypass" in grant["remediation"].casefold()

    # Sticky taint persists even if later retried as public.
    retry_public = server.dispatch(
        control,
        "inspect_inputs",
        {
            "inputs": [
                {
                    "path": str(sample),
                    "file_kind": "expression",
                    "data_classification": "public",
                }
            ]
        },
    )
    assert retry_public.isError
    assert (
        retry_public.structuredContent["category"] == "private_data_local_studio_only"
    )
    assert (
        "confirmed private/clinical"
        in retry_public.structuredContent["remediation"].casefold()
    )
    assert "never bypass" in server._REMEDIATION["awaiting_information"].casefold()

    # 6. Directory registered as unclassified containing a clinical filename or
    #    tainted member upgrades classification to confirmed private.
    clin_dir = control.input_root / "cohort_dir"
    clin_dir.mkdir(mode=0o700)
    (clin_dir / "patient_01.csv").write_text("gene,v\nMnx1,1.0\n", encoding="utf-8")
    dir_reg = server.dispatch(
        control,
        "register_investigation_input",
        {
            "input": {
                "path": str(clin_dir),
                "file_kind": "expression",
                "investigation_role": "primary_cohort",
            },
            "representation_class": "derived_summary",
            "provenance_declaration": {
                "origin": "user_declaration",
                "source": "Unlabeled directory",
            },
        },
    )
    assert not dir_reg.isError, dir_reg.structuredContent
    assert dir_reg.structuredContent["private_tainted"] is True
    assert (
        "confirmed private/clinical"
        in dir_reg.structuredContent["remediation"].casefold()
    )


def test_check_answerability_surfaces_e2_exploratory_plan_b_before_and_after_e1(
    control: ControlPlane,
) -> None:
    # A. Before E1 registration: confirmatory is blocked (awaiting_information),
    #    AND exploratory Plan B routes through E1 registration -> E2 exploratory.
    pre_e1 = server.dispatch(
        control,
        "check_answerability",
        {
            "question_text": (
                "Analyze motor-neuron development across e09, e10, and e11."
            ),
            "requested_scope": "confirmatory",
            "axis_b_class": "B1",
            "assay": "single_cell_rna_seq",
            "entry_point": "normalized_expression",
        },
    )
    assert not pre_e1.isError, pre_e1.structuredContent
    before = pre_e1.structuredContent
    assert before["status"] == "awaiting_information"
    assert before["epistemic_state"] == "E0"
    assert any("count-1" in m.casefold() for m in before["missing_evidence"])
    assert before["assessment"]["confirmatory_status"] == "refused_or_awaiting_info"
    assert before["assessment"]["exploratory_status"] == "eligible"
    plan_b_pre = before["assessment"]["exploratory_plan_b"]
    assert plan_b_pre["epistemic_state"] == "E2"
    assert plan_b_pre["registration_required"] is True
    assert plan_b_pre["inferential_statistics_withheld"] is True
    assert plan_b_pre["p_value"] is None and plan_b_pre["q_value"] is None
    assert "register_investigation_input" in plan_b_pre["next_step"]

    # Unsupported assay must stay exploratory_status=ineligible (fail-closed).
    bad_assay = server.dispatch(
        control,
        "check_answerability",
        {
            "question_text": "Unsupported assay check",
            "requested_scope": "confirmatory",
            "axis_b_class": "B1",
            "assay": "unsupported_fake_assay",
            "entry_point": "annotated_object",
        },
    )
    assert not bad_assay.isError
    assert bad_assay.structuredContent["status"] == "awaiting_information"
    assert (
        bad_assay.structuredContent["assessment"]["exploratory_status"] == "ineligible"
    )

    # B. After E1 registration of normalized multi-timepoint .h5ad matrices lacking
    #    verified embryo/donor IDs and COUNT-1 raw-count provenance:
    p_e09 = _write_stage_h5ad(
        control.input_root / "e09.h5ad",
        "e09",
        [[1.1, 0.9, 0.4, 0.0], [1.4, 1.0, 0.6, 0.1]],
    )
    p_e10 = _write_stage_h5ad(
        control.input_root / "e10.h5ad",
        "e10",
        [[2.3, 1.8, 1.2, 0.6], [2.7, 2.0, 1.5, 0.8]],
    )
    p_e11 = _write_stage_h5ad(
        control.input_root / "e11.h5ad",
        "e11",
        [[1.6, 2.4, 0.9, 2.1], [1.8, 2.6, 1.0, 2.5]],
    )
    r09 = _register_normalized(control, p_e09)
    sid = r09["session_id"]
    r10 = _register_normalized(control, p_e10, sid=sid, revision=r09["revision"])
    r11 = _register_normalized(control, p_e11, sid=sid, revision=r10["revision"])
    aids = [r["artifact"]["artifact_id"] for r in (r09, r10, r11)]

    for axis in ("B1", "B6"):
        confirmatory = server.dispatch(
            control,
            "check_answerability",
            {
                "session_id": sid,
                "artifact_ids": aids,
                "question_text": (
                    "Compare motor-neuron markers across e09, e10, and e11."
                ),
                "requested_scope": "confirmatory",
                "axis_b_class": axis,
                "assay": "single_cell_rna_seq",
                "entry_point": "annotated_object",
            },
        )
        assert not confirmatory.isError, confirmatory.structuredContent
        post = confirmatory.structuredContent
        assert post["status"] == "awaiting_information"
        assert post["epistemic_state"] == "E0"
        assert post["recommended_kernels"] == []
        assert any("biological-unit" in m.casefold() for m in post["missing_evidence"])
        assert any("count-1" in m.casefold() for m in post["missing_evidence"])
        assert post["assessment"]["disposition"] == "awaiting_information"
        assert post["assessment"]["confirmatory_status"] == "refused_or_awaiting_info"
        assert post["assessment"]["exploratory_status"] == "eligible"
        plan_b = post["assessment"]["exploratory_plan_b"]
        assert plan_b["epistemic_state"] == "E2"
        assert plan_b["registration_required"] is False
        assert plan_b["inferential_statistics_withheld"] is True
        assert plan_b["p_value"] is None and plan_b["q_value"] is None
        assert "tier2_exploratory_code" in plan_b["next_step"]

    # C. Exploratory scope on registered normalized matrices promotes cleanly
    #    to E2 provisional_exploratory with p_value/q_value withheld.
    exploratory = server.dispatch(
        control,
        "check_answerability",
        {
            "session_id": sid,
            "artifact_ids": aids,
            "question_text": (
                "Describe motor-neuron marker shifts across e09, e10, and e11."
            ),
            "requested_scope": "exploratory",
            "axis_b_class": "B1",
            "assay": "single_cell_rna_seq",
            "entry_point": "annotated_object",
        },
    )
    assert not exploratory.isError, exploratory.structuredContent
    exp = exploratory.structuredContent
    assert exp["status"] == "tier2_exploratory_only"
    assert exp["epistemic_state"] == "E2"
    assert exp["assessment"]["disposition"] == "provisional_exploratory"
    assert (
        exp["assessment"]["p_value"] is None and exp["assessment"]["q_value"] is None
    )
    assert exp["assessment"]["exploratory_status"] == "eligible"

    # D. Data-integrity conflict (mislabeled count_1_raw_counts with float values)
    #    keeps exploratory_status ineligible (fail-closed on provenance conflicts).
    mislabeled = server.dispatch(
        control,
        "register_investigation_input",
        {
            "input": {
                "path": str(p_e09),
                "file_kind": "expression",
                "investigation_role": "primary_cohort",
                "data_classification": "synthetic",
            },
            "representation_class": "count_1_raw_counts",
            "provenance_declaration": {
                "origin": "user_declaration",
                "source": "Mislabeled float matrix",
                "count_provenance": "raw counts",
            },
        },
    )
    assert not mislabeled.isError
    bad_sid = mislabeled.structuredContent["session_id"]
    bad_aid = mislabeled.structuredContent["artifact"]["artifact_id"]
    conflict = server.dispatch(
        control,
        "check_answerability",
        {
            "session_id": bad_sid,
            "artifact_ids": [bad_aid],
            "question_text": "Compare conditions",
            "requested_scope": "confirmatory",
            "axis_b_class": "B1",
            "assay": "single_cell_rna_seq",
            "entry_point": "annotated_object",
        },
    )
    assert not conflict.isError
    assert conflict.structuredContent["status"] == "refused"
    assert (
        conflict.structuredContent["assessment"]["exploratory_status"] == "ineligible"
    )


def test_tier2_scientific_images_catalog_alias_resolution_and_command_isolation(
    control: ControlPlane,
) -> None:
    # 1. tier2_base_images includes devharness-explore-py, devharness-explore-r,
    #    routed RNA kernel python/r, paired-pseudobulk/wave3, and legacy stdlib.
    listing = server.dispatch(
        control, "list_kernels_and_methods", {"lane": "tier2_exploratory"}
    )
    assert not listing.isError, listing.structuredContent
    images = listing.structuredContent["tier2_base_images"]
    assert all(isinstance(row.get("runtime_ready"), bool) for row in images)
    # Locally available images are prioritized before unavailable ones
    ready_flags = [row["runtime_ready"] for row in images]
    assert ready_flags == sorted(ready_flags, reverse=True)
    by_pair = {(row["image_id"], row["language"]): row for row in images}
    for pin in EXPLORATORY_PINS:
        assert (pin.image_id, pin.language) in by_pair
        summary = by_pair[(pin.image_id, pin.language)]["packages_summary"]
        if pin.language == "python":
            for pkg in ("anndata", "h5py", "numpy", "pandas", "scipy", "matplotlib"):
                assert pkg in summary
    assert (EXPLORATORY_IMAGE_ID, "python") in by_pair

    # registered_image_ids preserves per-arch platforms (arm64 & amd64)
    reg_ids = registry.registered_image_ids()
    for pin in EXPLORATORY_PINS:
        assert reg_ids[pin.image_id]["architecture"] == f"linux/{pin.architecture}"
        assert f"tier2_{pin.language}" in reg_ids[pin.image_id]["capabilities"]

    # 2. freeze_analysis_plan resolves "devharness-explore-py" alias to the exact pin
    #    and refuses language mismatch or reserved render_report ports.
    p_e09 = _write_stage_h5ad(
        control.input_root / "e09.h5ad", "e09", [[1.0, 2.0, 0.5, 0.0]]
    )
    reg = _register_normalized(control, p_e09)
    sid = reg["session_id"]
    ref = reg["artifact"]
    pin_py = EXPLORATORY_IMAGES["devharness-explore-py"]

    base_plan = {
        "session_id": sid,
        "branch_id": "primary",
        "epistemic_purpose": "exploratory",
        "objective": "Describe motor-neuron markers",
        "plan_kind": "tier2_exploratory_code",
        "input_bindings": {
            "e09": {"artifact_id": ref["artifact_id"], "sha256": ref["sha256"]}
        },
        "exploratory_code": {
            "base_image_id": "devharness-explore-py",
            "language": "python",
            "source_code": "print('ok')\n",
            "expected_outputs": ["plot_sidecar.json"],
        },
    }
    frozen = server.dispatch(control, "freeze_analysis_plan", base_plan)
    assert not frozen.isError, frozen.structuredContent
    assert (
        frozen.structuredContent["runtime_pin"]["oci_image_digest"] == pin_py.image_id
    )
    live = {item["image_id"] for item in runtime.available_images(control)}
    if pin_py.image_id not in live:
        assert (
            "tier2_runtime_prerequisite_missing"
            in frozen.structuredContent["static_preflight_warnings"]
        )
    saved = control.jobs.plan(sid, frozen.structuredContent["plan_id"])
    assert saved["exploratory_code"]["base_image_id"] == pin_py.image_id

    # Language mismatch fails closed
    bad_lang = {
        **base_plan,
        "exploratory_code": {
            **base_plan["exploratory_code"],
            "base_image_id": "devharness-explore-py",
            "language": "r",
            "source_code": "cat('hi')\n",
        },
    }
    assert (
        server.dispatch(control, "freeze_analysis_plan", bad_lang).structuredContent[
            "category"
        ]
        == "runtime_prerequisite_missing"
    )

    # Attempting to forge render_report/figure_report (any case/suffix) is rejected
    for forged_out in (
        "render_report.json",
        "RENDER_REPORT.JSON",
        {"port": "Render_Report", "path": "x.json"},
        {"port": "foo_figure_report", "path": "foo_figure_report.json"},
        {"port": "step1.render_report", "path": "step1.render_report.json"},
    ):
        forged_report = {
            **base_plan,
            "exploratory_code": {
                **base_plan["exploratory_code"],
                "expected_outputs": ["plot_sidecar.json", forged_out],
            },
        }
        assert (
            server.dispatch(
                control, "freeze_analysis_plan", forged_report
            ).structuredContent["category"]
            == "invalid_request"
        )
    # _declarations strips internal _host_rendered keys
    stripped = execution._declarations(
        [{"path": "plot_sidecar.json", "_host_rendered": True}],
        control.workspace,
    )
    assert "_host_rendered" not in stripped["plot_sidecar"]

    # 3. script_runtime._command uses python3.13 -P -s -B (preserving PYTHONPATH)
    #    + writable /tmp env vars for scientific images, and python3 -I -B for stdlib.
    stage = control.workspace / "stage-check"
    sci_cmd = script_runtime._command(
        stage,
        {"name": "c1", "request_sha256": "a" * 64, "image_id": pin_py.image_id},
        {},
        "linux/arm64",
        "python",
    )
    assert sci_cmd[-5:] == ["python3.13", "-P", "-s", "-B", "/inputs/script.py"]
    assert "MPLCONFIGDIR=/tmp/mpl" in sci_cmd
    assert "OPENBLAS_NUM_THREADS=1" in sci_cmd

    stdlib_cmd = script_runtime._command(
        stage,
        {"name": "c2", "request_sha256": "b" * 64, "image_id": EXPLORATORY_IMAGE_ID},
        {},
        "linux/arm64",
        "python",
    )
    assert stdlib_cmd[-4:] == ["python3", "-I", "-B", "/inputs/script.py"]


def _exploratory_motor_script() -> str:
    return """\
import json
from pathlib import Path
import anndata as ad
import numpy as np

bindings = json.loads(Path("/inputs/bindings.json").read_text(encoding="utf-8"))
rows = []
total_cells = 0
stage_counts = {}
for stage in ("e09", "e10", "e11"):
    adata = ad.read_h5ad(bindings[stage]["path"])
    matrix = adata.X.toarray() if hasattr(adata.X, "toarray") else np.asarray(adata.X)
    n_cells = int(adata.n_obs)
    total_cells += n_cells
    stage_counts[stage] = n_cells
    for col_idx, gene in enumerate(adata.var_names):
        vals = np.asarray(matrix[:, col_idx], dtype=np.float64)
        rows.append([
            str(gene),
            stage,
            round(float(np.mean(vals)), 4),
            round(float(np.mean(vals > 0.0)), 4),
        ])

summary = {
    "stages": ["e09", "e10", "e11"],
    "stage_cell_counts": stage_counts,
    "total_cells": total_cells,
    "inferential_statistics_withheld": True,
}
Path("/outputs/summary.json").write_text(
    json.dumps(summary, sort_keys=True, allow_nan=False), encoding="utf-8"
)
sidecar = {
    "title": "Motor-Neuron Marker Expression Across e09-e11",
    "subtitle": "Descriptive mean expression and fraction (inferential p/q withheld)",
    "plot_kind": "motor_neuron_stage_profile",
    "chart_type": "scatter",
    "epistemic_status": "descriptive",
    "evidence_level": "L1",
    "axis_labels": {"x": "Mean normalized expression", "y": "Expressing fraction"},
    "transformations": ["log1p size-factor normalized (descriptive only, no p/q)"],
    "sample_count": total_cells,
    "donor_count": 0,
    "columns": ["gene", "timepoint", "mean", "fraction"],
    "rows": rows,
    "clinical_release_allowed": False,
}
Path("/outputs/plot_sidecar.json").write_text(
    json.dumps(sidecar, sort_keys=True, allow_nan=False), encoding="utf-8"
)
"""


def test_tier2_exploratory_ledger_bound_figures_host_pipeline_and_anti_forgery(
    control: ControlPlane, monkeypatch
) -> None:
    """End-to-end E1->E0->E2->ledger figure->receipt/query/parity pipeline test."""
    p_e09 = _write_stage_h5ad(
        control.input_root / "e09.h5ad",
        "e09",
        [[1.0, 0.8, 0.4, 0.0], [1.4, 1.0, 0.6, 0.2]],
    )
    p_e10 = _write_stage_h5ad(
        control.input_root / "e10.h5ad",
        "e10",
        [[2.4, 1.8, 1.2, 0.6], [2.6, 2.2, 1.6, 0.8]],
    )
    p_e11 = _write_stage_h5ad(
        control.input_root / "e11.h5ad",
        "e11",
        [[1.5, 2.5, 0.8, 2.0], [1.9, 2.7, 1.0, 2.4]],
    )
    r09 = _register_normalized(control, p_e09)
    sid = r09["session_id"]
    r10 = _register_normalized(control, p_e10, sid=sid, revision=r09["revision"])
    r11 = _register_normalized(control, p_e11, sid=sid, revision=r10["revision"])

    source = _exploratory_motor_script()
    pin_py = EXPLORATORY_IMAGES["devharness-explore-py"]
    frozen = server.dispatch(
        control,
        "freeze_analysis_plan",
        {
            "session_id": sid,
            "branch_id": "primary",
            "epistemic_purpose": "exploratory",
            "objective": "Descriptive motor-neuron marker trajectory across e09-e11",
            "plan_kind": "tier2_exploratory_code",
            "input_bindings": {
                "e09": {
                    "artifact_id": r09["artifact"]["artifact_id"],
                    "sha256": r09["artifact"]["sha256"],
                },
                "e10": {
                    "artifact_id": r10["artifact"]["artifact_id"],
                    "sha256": r10["artifact"]["sha256"],
                },
                "e11": {
                    "artifact_id": r11["artifact"]["artifact_id"],
                    "sha256": r11["artifact"]["sha256"],
                },
            },
            "exploratory_code": {
                "base_image_id": pin_py.image_id,
                "language": "python",
                "source_code": source,
                "expected_outputs": [
                    "summary.json",
                    {
                        "port": "plot_sidecar",
                        "path": "plot_sidecar.json",
                        "kind": "plot_sidecar",
                    },
                ],
            },
        },
    )
    assert not frozen.isError, frozen.structuredContent
    plan_id = frozen.structuredContent["plan_id"]
    plan_sha = frozen.structuredContent["plan_sha256"]
    plan = control.jobs.plan(sid, plan_id)

    def _simulated_run_script(ctx, jobs, rid, unit, bindings, directory):
        out = directory / "produced"
        out.mkdir(mode=0o700, parents=True, exist_ok=True)
        stage_in = directory / "sim-inputs"
        stage_in.mkdir(mode=0o700, parents=True, exist_ok=True)
        manifest = {port: {"path": rec["path"]} for port, rec in bindings.items()}
        (stage_in / "bindings.json").write_text(json.dumps(manifest), encoding="utf-8")
        rewritten = (
            unit["exploratory_code"]["source_code"]
            .replace("/inputs/", str(stage_in) + "/")
            .replace("/outputs/", str(out) + "/")
        )
        exec(compile(rewritten, "exploratory_sim.py", "exec"), {})
        return out

    monkeypatch.setattr(execution, "run_script", _simulated_run_script)

    run_id = "e" * 32
    run_dir = control.workspace / "runs" / run_id / "control-plane"
    run_dir.mkdir(mode=0o700, parents=True)
    with control.authority.daemon_transaction() as db:
        db.execute(
            """INSERT INTO scientific_daemon_runs(run_id,session_id,plan_id,plan_sha256,
            profile,pool,memory_mb,deadline_sec,status,started_at,updated_at,
            cleanup_state,pid,create_time)
            VALUES(?,?,?,?,'tier2','cpu',512,60,'running',1,2,'pending',?,?)""",
            (
                run_id,
                sid,
                plan_id,
                plan_sha,
                os.getpid(),
                psutil.Process().create_time(),
            ),
        )
    files, result = execution._execute_graph(
        control, control.jobs, run_id, plan, run_dir
    )
    row = {
        "session_id": sid,
        "run_id": run_id,
        "status": "completed",
        "plan_id": plan_id,
        "plan_sha256": plan_sha,
        "plan": plan,
    }
    with control.authority.daemon_transaction() as db:
        published = receipts.publish(control, db, row, files, result, run_dir)
        db.execute(
            "UPDATE scientific_daemon_runs SET status='completed',"
            "cleanup_state='confirmed',receipt_json=? WHERE run_id=?",
            (canonical(published).decode("utf-8"), run_id),
        )

    # 1. Verify get_run_receipt + include_figure_preview
    receipt_reply = server.dispatch(
        control,
        "get_run_receipt",
        {"session_id": sid, "run_id": run_id, "include_figure_preview": True},
    )
    assert not receipt_reply.isError, receipt_reply.structuredContent
    receipt = receipt_reply.structuredContent
    assert receipt["execution_lane"] == "tier2_exploratory"
    assert receipt["claim_tier"] == "L1_execution_verified"
    assert receipt["clinical_release_allowed"] is False
    assert receipt["probability_bounds_status"] == "not_evaluated"
    assert {"summary", "plot_sidecar", "figure", "render_report"} <= set(
        receipt["outputs"]
    )
    assert len(receipt["figure_artifacts"]) == 1
    assert receipt["figure_artifacts"][0]["artifact"] == receipt["outputs"]["figure"]
    assert (
        receipt["figure_artifacts"][0]["sidecar"] == receipt["outputs"]["plot_sidecar"]
    )
    preview = receipt["figure_preview"]
    assert preview and preview.startswith("data:image/png;base64,")
    assert base64.b64decode(preview.split(",", 1)[1]).startswith(b"\x89PNG")
    assert receipt["summary_tables"]
    assert receipt["summary_tables"][0]["columns"] == [
        "gene",
        "timepoint",
        "mean",
        "fraction",
    ]
    assert len(receipt["summary_tables"][0]["rows"]) == 12

    # 2. Verify query_artifact_table on plot_sidecar returns exact descriptive rows
    sidecar_ref = receipt["outputs"]["plot_sidecar"]
    queried = server.dispatch(
        control,
        "query_artifact_table",
        {
            "session_id": sid,
            "artifact_id": sidecar_ref["artifact_id"],
            "artifact_sha256": sidecar_ref["sha256"],
            "table_slot": "plot_sidecar",
            "filters": [{"column": "gene", "op": "eq", "value": "Mnx1"}],
            "order_by": [{"column": "timepoint", "descending": False}],
        },
    )
    assert not queried.isError, queried.structuredContent
    assert queried.structuredContent["columns"] == [
        "gene",
        "timepoint",
        "mean",
        "fraction",
    ]
    assert queried.structuredContent["rows"] == [
        ["Mnx1", "e09", 1.2, 1.0],
        ["Mnx1", "e10", 2.5, 1.0],
        ["Mnx1", "e11", 1.7, 1.0],
    ]

    # 3. Verify review_evidence.figures parity & Companion Studio Plotly builders
    pairs = control.authority.daemon_read(
        lambda db: review_evidence.figures(control, db, receipt)
    )
    assert len(pairs) == 1 and pairs[0]
    assert pairs[0]["expected_numeric_sha256"] == sidecar_ref["sha256"]
    sidecar_doc = json.loads(
        Path(control.artifact(sid, sidecar_ref["artifact_id"])["path"]).read_text()
    )
    assert workbench_receipt_plots.sidecar_plotly_figure(sidecar_doc) is not None
    assert (
        workbench_receipt_plots.receipt_figure(receipt["summary_tables"][0])
        is not None
    )

    # 4. Anti-forgery: exploratory sidecar claiming confirmatory or L2 is refused.
    bad_dir = control.workspace / "bad-claim"
    bad_dir.mkdir(mode=0o700)

    def _forged_claim_run(ctx, jobs, rid, unit, bindings, directory):
        out = directory / "produced"
        out.mkdir(mode=0o700, parents=True, exist_ok=True)
        (out / "summary.json").write_text('{"ok": true}', encoding="utf-8")
        (out / "plot_sidecar.json").write_text(
            json.dumps(
                {
                    **sidecar_doc,
                    "epistemic_status": "confirmatory",
                    "evidence_level": "L2",
                }
            ),
            encoding="utf-8",
        )
        return out

    monkeypatch.setattr(execution, "run_script", _forged_claim_run)
    with pytest.raises(OperationBlocked, match="scientific_refusal"):
        execution._script(control, control.jobs, "f" * 32, plan, {}, bad_dir)

    # 5. Anti-forgery: non-host-rendered Tier 2 figure fails review_evidence.figures.
    with control.authority.daemon_transaction() as db:
        fig_aid = receipt["outputs"]["figure"]["artifact_id"]
        detail = json.loads(
            db.execute(
                "SELECT detail_json FROM mcp_artifacts "
                "WHERE session_id=? AND artifact_id=?",
                (sid, fig_aid),
            ).fetchone()[0]
        )
        detail.pop("host_rendered", None)
        db.execute(
            "UPDATE mcp_artifacts SET detail_json=? "
            "WHERE session_id=? AND artifact_id=?",
            (canonical(detail).decode("utf-8"), sid, fig_aid),
        )
    vetoed = control.authority.daemon_read(
        lambda db: review_evidence.figures(control, db, receipt)
    )
    assert vetoed == [{}]


def test_tier2_exploratory_multi_sidecar_non_colliding_figures(
    workspace_tmp_path: Path,
) -> None:
    out = workspace_tmp_path / "multi-sidecar"
    out.mkdir(mode=0o700)
    s1 = out / "markers_sidecar.json"
    s2 = out / "stages_sidecar.json"
    s1.write_text(
        json.dumps(
            {
                "title": "Marker Means",
                "axis_labels": {"x": "Gene", "y": "Mean"},
                "transformations": ["log1p"],
                "sample_count": 6,
                "donor_count": 0,
                "columns": ["gene", "mean"],
                "rows": [["Mnx1", 1.8], ["Isl1", 2.1]],
            }
        ),
        encoding="utf-8",
    )
    s2.write_text(
        json.dumps(
            {
                "title": "Stage Cell Counts",
                "axis_labels": {"x": "Stage", "y": "Count"},
                "transformations": ["cell count"],
                "sample_count": 6,
                "donor_count": 0,
                "columns": ["stage", "count"],
                "rows": [["e09", 2], ["e10", 2], ["e11", 2]],
            }
        ),
        encoding="utf-8",
    )
    files = {
        "markers_sidecar": {
            "path": s1,
            "kind": "plot_sidecar",
            "format": "json",
            "representation_class": "derived_summary",
        },
        "stages_sidecar": {
            "path": s2,
            "kind": "plot_sidecar",
            "format": "json",
            "representation_class": "derived_summary",
        },
    }
    updated, tables = kernel_figures.emit_exploratory_figure_artifacts(
        out,
        files,
        sidecar_ports=["markers_sidecar", "stages_sidecar"],
        run_id="a" * 32,
        plan={"data_classification": "synthetic", "epistemic_purpose": "exploratory"},
    )
    assert {
        "markers_sidecar",
        "stages_sidecar",
        "markers_figure",
        "markers_figure_render_report",
        "stages_figure",
        "stages_figure_render_report",
    } <= set(updated)
    assert len(tables) == 2
    for fig_port in ("markers_figure", "stages_figure"):
        assert Path(updated[fig_port]["path"]).read_bytes().startswith(b"\x89PNG")
        assert updated[fig_port]["_host_rendered"] is True


def test_e2e_governed_exploratory_h5ad_run_on_real_oci_sandbox(
    control: ControlPlane,
) -> None:
    """Live OCI sandbox run on normalized multi-timepoint e09/e10/e11 .h5ad files."""
    live = {item["image_id"] for item in runtime.available_images(control)}
    scientific_python_images = [
        row["image_id"]
        for row in registry.tier2_base_images()
        if row["language"] == "python"
        and row["image_id"] != EXPLORATORY_IMAGE_ID
        and "anndata" in row["packages_summary"]
        and row["image_id"] in live
    ]
    if not scientific_python_images:
        pytest.skip("No pinned scientific Python OCI image with anndata is available")
    image_id = scientific_python_images[0]

    p_e09 = _write_stage_h5ad(
        control.input_root / "e09.h5ad",
        "e09",
        [[1.0, 0.8, 0.4, 0.0], [1.4, 1.0, 0.6, 0.2]],
    )
    p_e10 = _write_stage_h5ad(
        control.input_root / "e10.h5ad",
        "e10",
        [[2.4, 1.8, 1.2, 0.6], [2.6, 2.2, 1.6, 0.8]],
    )
    p_e11 = _write_stage_h5ad(
        control.input_root / "e11.h5ad",
        "e11",
        [[1.5, 2.5, 0.8, 2.0], [1.9, 2.7, 1.0, 2.4]],
    )

    # E1: register normalized multi-timepoint .h5ad files
    r09 = _register_normalized(control, p_e09)
    sid = r09["session_id"]
    r10 = _register_normalized(control, p_e10, sid=sid, revision=r09["revision"])
    r11 = _register_normalized(control, p_e11, sid=sid, revision=r10["revision"])

    # E0: confirm confirmatory is blocked while E2 exploratory is eligible
    ans = server.dispatch(
        control,
        "check_answerability",
        {
            "session_id": sid,
            "artifact_ids": [r["artifact"]["artifact_id"] for r in (r09, r10, r11)],
            "question_text": (
                "Analyze motor-neuron development across e09, e10, and e11."
            ),
            "requested_scope": "confirmatory",
            "axis_b_class": "B1",
            "assay": "single_cell_rna_seq",
            "entry_point": "annotated_object",
        },
    )
    assert not ans.isError
    assert ans.structuredContent["status"] == "awaiting_information"
    assert ans.structuredContent["assessment"]["exploratory_status"] == "eligible"

    # E2: freeze, approve, and execute inside the real offline OCI sandbox
    try:
        ipc.start_daemon(
            control.workspace, input_root=control.input_root, offline_only=True
        )
        frozen = server.dispatch(
            control,
            "freeze_analysis_plan",
            {
                "session_id": sid,
                "branch_id": "primary",
                "epistemic_purpose": "exploratory",
                "objective": "Descriptive e09-e11 motor-neuron marker summary",
                "plan_kind": "tier2_exploratory_code",
                "input_bindings": {
                    "e09": {
                        "artifact_id": r09["artifact"]["artifact_id"],
                        "sha256": r09["artifact"]["sha256"],
                    },
                    "e10": {
                        "artifact_id": r10["artifact"]["artifact_id"],
                        "sha256": r10["artifact"]["sha256"],
                    },
                    "e11": {
                        "artifact_id": r11["artifact"]["artifact_id"],
                        "sha256": r11["artifact"]["sha256"],
                    },
                },
                "exploratory_code": {
                    "base_image_id": image_id,
                    "language": "python",
                    "source_code": _exploratory_motor_script(),
                    "expected_outputs": ["summary.json", "plot_sidecar.json"],
                },
            },
        )
        assert not frozen.isError, frozen.structuredContent
        keys = {
            k: frozen.structuredContent[k]
            for k in ("session_id", "plan_id", "plan_sha256")
        }
        control.jobs.approve(
            keys["session_id"],
            keys["plan_id"],
            keys["plan_sha256"],
            actor_id="test-operator",
            surface="cli",
            auth_method="local_os_user",
        )
        rid = ipc.request(control.workspace, "submit", **keys)["run_id"]

        def _done():
            row = control.jobs.managed_run(rid)
            if row["cleanup_state"] == "confirmed" and row["status"] in {
                "completed",
                "failed",
                "cancelled",
            }:
                return row
            return None

        final = _until(_done, timeout=60)
        assert final["status"] == "completed", final["error_text"]

        # Read back receipt + preview + sidecar query
        receipt_reply = server.dispatch(
            control,
            "get_run_receipt",
            {"session_id": sid, "run_id": rid, "include_figure_preview": True},
        )
        assert not receipt_reply.isError, receipt_reply.structuredContent
        receipt = receipt_reply.structuredContent
        assert receipt["execution_lane"] == "tier2_exploratory"
        assert receipt["claim_tier"] == "L1_execution_verified"
        assert receipt["clinical_release_allowed"] is False
        assert receipt["probability_bounds_status"] == "not_evaluated"
        assert {"summary", "plot_sidecar", "figure", "render_report"} <= set(
            receipt["outputs"]
        )
        assert len(receipt["figure_artifacts"]) == 1
        assert receipt["figure_preview"].startswith("data:image/png;base64,")

        sidecar_ref = receipt["outputs"]["plot_sidecar"]
        page = server.dispatch(
            control,
            "query_artifact_table",
            {
                "session_id": sid,
                "artifact_id": sidecar_ref["artifact_id"],
                "artifact_sha256": sidecar_ref["sha256"],
                "table_slot": "plot_sidecar",
                "filters": [{"column": "gene", "op": "eq", "value": "Chat"}],
                "order_by": [{"column": "timepoint", "descending": False}],
            },
        )
        assert not page.isError, page.structuredContent
        assert page.structuredContent["rows"] == [
            ["Chat", "e09", 0.1, 0.5],
            ["Chat", "e10", 0.7, 1.0],
            ["Chat", "e11", 2.2, 1.0],
        ]

        # Build sealed research package and confirm host-rendered Tier 2 figure parity.
        pkg = server.dispatch(
            control,
            "manage_research_aim",
            {
                "action": "build_research_package",
                "session_id": sid,
                "expected_revision": control.session(sid)["revision"],
                "spec": {"title": "Exploratory Motor-Neuron Stage Summary"},
            },
        )
        assert not pkg.isError, pkg.structuredContent
        root_sha = pkg.structuredContent["package_root_sha256"]
        pkg_dir = control.workspace / "research-packages" / sid / root_sha
        manifest = json.loads(
            (pkg_dir / "provenance_manifest.json").read_text(encoding="utf-8")
        )
        assert len(manifest["figures"]) == 1
        assert not manifest["unavailable_figures"]
        assert (
            manifest["figures"][0]["image_sha256"]
            == receipt["outputs"]["figure"]["sha256"]
        )
        assert (
            manifest["figures"][0]["data_sha256"]
            == receipt["outputs"]["plot_sidecar"]["sha256"]
        )

        # Replay inside the real OCI sandbox to verify bit-for-bit determinism.
        from devbench.analysis.thesis_replay import replay_thesis_package

        hydration = control.workspace.parent / "hydration"
        hydration.mkdir(mode=0o700)
        for src, reg in ((p_e09, r09), (p_e10, r10), (p_e11, r11)):
            (hydration / reg["artifact"]["sha256"]).write_bytes(src.read_bytes())
        replay = replay_thesis_package(
            pkg_dir,
            root_sha,
            output=control.workspace.parent / "replay-out",
            input_root=hydration,
            allow_data_execution=True,
            exploratory_owner=control.workspace,
        )
        assert replay["mcp_steps"]["run-" + rid]["outputs"] == {
            name: item["sha256"] for name, item in receipt["outputs"].items()
        }
    finally:
        _stop_when_idle(control.workspace)


def test_tier2_exploratory_auxiliary_tables_and_line_chart_parity(
    control: ControlPlane, monkeypatch
) -> None:
    """Auxiliary tables must not break Tier 2 parity, and line charts stay lines."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    p_e09 = _write_stage_h5ad(
        control.input_root / "e09.h5ad", "e09", [[1.0, 0.8, 0.4, 0.0]]
    )
    reg = _register_normalized(control, p_e09)
    sid, ref = reg["session_id"], reg["artifact"]
    pin_py = EXPLORATORY_IMAGES["devharness-explore-py"]

    frozen = server.dispatch(
        control,
        "freeze_analysis_plan",
        {
            "session_id": sid,
            "branch_id": "primary",
            "epistemic_purpose": "exploratory",
            "objective": "Motor-neuron line profile with auxiliary tables",
            "plan_kind": "tier2_exploratory_code",
            "input_bindings": {
                "e09": {"artifact_id": ref["artifact_id"], "sha256": ref["sha256"]}
            },
            "exploratory_code": {
                "base_image_id": pin_py.image_id,
                "language": "python",
                "source_code": "print('sim')\n",
                "expected_outputs": [
                    "stage_counts.parquet",
                    "summary.json",
                    "plot_sidecar.json",
                ],
            },
        },
    )
    assert not frozen.isError, frozen.structuredContent
    pid, psha = (
        frozen.structuredContent["plan_id"],
        frozen.structuredContent["plan_sha256"],
    )
    plan = control.jobs.plan(sid, pid)

    line_sidecar = {
        "title": "Motor-Neuron Stage Trajectory",
        "chart_type": "line",
        "epistemic_status": "descriptive",
        "evidence_level": "L1",
        "axis_labels": {"x": "Developmental Stage", "y": "Mean Expression"},
        "transformations": ["log1p size-factor normalized (descriptive only)"],
        "sample_count": 6,
        "donor_count": 0,
        "columns": ["gene", "timepoint", "mean", "fraction"],
        "rows": [
            ["Mnx1", "e09", 1.2, 0.8],
            ["Mnx1", "e10", 2.5, 1.0],
            ["Mnx1", "e11", 1.7, 0.9],
            ["Chat", "e09", 0.1, 0.5],
            ["Chat", "e10", 0.7, 1.0],
            ["Chat", "e11", 2.2, 1.0],
        ],
        "clinical_release_allowed": False,
    }

    # Verify host workspace uses ordered x_categories + polyline marks per gene
    ws = kernel_figures._workspace_from_sidecar(
        "tier2_exploratory", line_sidecar, "0" * 64, "r1"
    )
    panel_doc = ws["panels"][0]
    assert panel_doc["x_categories"] == ["e09", "e10", "e11"]
    polylines = [m for m in panel_doc["marks"] if m["type"] == "polyline"]
    assert {m["group"] for m in polylines} == {"Mnx1", "Chat"}

    def _sim_run(ctx_, jobs_, rid_, unit_, bindings_, directory_):
        out = directory_ / "produced"
        out.mkdir(mode=0o700, parents=True, exist_ok=True)
        pq.write_table(
            pa.table({"stage": ["e09", "e10", "e11"], "n_cells": [2, 2, 2]}),
            out / "stage_counts.parquet",
        )
        (out / "summary.json").write_text(
            json.dumps(
                {
                    "rows": [
                        {"gene": "Mnx1", "timepoint": "e09", "mean": 1.2},
                        {"gene": "Isl1", "timepoint": "e09", "mean": 0.9},
                    ]
                }
            ),
            encoding="utf-8",
        )
        (out / "plot_sidecar.json").write_text(
            json.dumps(line_sidecar, sort_keys=True, allow_nan=False),
            encoding="utf-8",
        )
        return out

    monkeypatch.setattr(execution, "run_script", _sim_run)
    rid = "c" * 32
    rdir = control.workspace / "runs" / rid / "control-plane"
    rdir.mkdir(mode=0o700, parents=True)
    with control.authority.daemon_transaction() as db:
        db.execute(
            """INSERT INTO scientific_daemon_runs(run_id,session_id,plan_id,plan_sha256,
            profile,pool,memory_mb,deadline_sec,status,started_at,updated_at,
            cleanup_state,pid,create_time)
            VALUES(?,?,?,?,'tier2','cpu',512,60,'running',1,2,'pending',?,?)""",
            (rid, sid, pid, psha, os.getpid(), psutil.Process().create_time()),
        )
    files, result = execution._execute_graph(control, control.jobs, rid, plan, rdir)
    row = {
        "session_id": sid,
        "run_id": rid,
        "status": "completed",
        "plan_id": pid,
        "plan_sha256": psha,
        "plan": plan,
    }
    with control.authority.daemon_transaction() as db:
        published = receipts.publish(control, db, row, files, result, rdir)
        db.execute(
            "UPDATE scientific_daemon_runs SET status='completed',"
            "cleanup_state='confirmed',receipt_json=? WHERE run_id=?",
            (canonical(published).decode("utf-8"), rid),
        )

    # Studio Plotly builds multi-series line traces from sidecar & summary_table
    assert published["summary_tables"][0]["chart_type"] == "line"
    for fig in (
        workbench_receipt_plots.sidecar_plotly_figure(line_sidecar),
        workbench_receipt_plots.receipt_figure(published["summary_tables"][0]),
    ):
        assert fig is not None
        assert len(fig["data"]) == 2
        assert all(
            t["type"] == "scatter"
            and t["mode"] == "lines+markers"
            and t["x"] == ["e09", "e10", "e11"]
            for t in fig["data"]
        )
        assert {t["name"] for t in fig["data"]} == {"Mnx1", "Chat"}

    # review_evidence.figures and build_research_package succeed with extra tables
    pairs = control.authority.daemon_read(
        lambda db: review_evidence.figures(control, db, published)
    )
    assert len(pairs) == 1 and pairs[0]
    assert (
        pairs[0]["expected_numeric_sha256"]
        == published["outputs"]["plot_sidecar"]["sha256"]
    )
    pkg = server.dispatch(
        control,
        "manage_research_aim",
        {
            "action": "build_research_package",
            "session_id": sid,
            "expected_revision": control.session(sid)["revision"],
            "spec": {"title": "Exploratory Line Profile"},
        },
    )
    assert not pkg.isError, pkg.structuredContent
    root_sha = pkg.structuredContent["package_root_sha256"]
    manifest = json.loads(
        (
            control.workspace
            / "research-packages"
            / sid
            / root_sha
            / "provenance_manifest.json"
        ).read_text(encoding="utf-8")
    )
    assert len(manifest["figures"]) == 1
    assert manifest["unavailable_figures"] == []


def test_e2e_governed_exploratory_r_script_on_real_oci_sandbox(
    control: ControlPlane,
) -> None:
    """Live OCI R run emitting a verified multi-series line plot_sidecar + PNG."""
    listing = server.dispatch(
        control, "list_kernels_and_methods", {"lane": "tier2_exploratory"}
    ).structuredContent
    ready_r = [
        row["image_id"]
        for row in listing["tier2_base_images"]
        if row["language"] == "r" and row["runtime_ready"]
    ]
    if not ready_r:
        pytest.skip("No locally installed Tier 2 R OCI image is available")
    image_id = ready_r[0]

    csv_path = control.input_root / "motor_markers.csv"
    csv_path.write_text(
        "gene,e09,e10,e11\nMnx1,1.2,2.5,1.7\nChat,0.1,0.7,2.2\n", encoding="utf-8"
    )
    reg = server.dispatch(
        control,
        "register_investigation_input",
        {
            "input": {
                "path": str(csv_path),
                "file_kind": "expression",
                "investigation_role": "primary_cohort",
                "data_classification": "synthetic",
            },
            "representation_class": "size_factor_normalized",
            "provenance_declaration": {
                "origin": "user_declaration",
                "source": "Synthetic normalized motor-neuron marker table",
            },
        },
    )
    assert not reg.isError, reg.structuredContent
    sid, ref = reg.structuredContent["session_id"], reg.structuredContent["artifact"]

    r_source = """\
library(jsonlite)
bindings <- fromJSON("/inputs/bindings.json")
df <- read.csv(bindings$expr$path, stringsAsFactors = FALSE)
rows <- list()
for (i in seq_len(nrow(df))) {
  for (stage in c("e09", "e10", "e11")) {
    rows[[length(rows) + 1]] <- list(df$gene[i], stage, as.numeric(df[[stage]][i]))
  }
}
sidecar <- list(
  title = "R Motor-Neuron Marker Trajectory",
  chart_type = "line",
  epistemic_status = "descriptive",
  evidence_level = "L1",
  axis_labels = list(x = "Stage", y = "Mean Expression"),
  transformations = list("log1p normalized (descriptive only, no p/q)"),
  sample_count = 3L,
  donor_count = 0L,
  columns = list("gene", "timepoint", "mean"),
  rows = rows,
  clinical_release_allowed = FALSE
)
write_json(sidecar, "/outputs/plot_sidecar.json", auto_unbox = TRUE)
"""
    try:
        ipc.start_daemon(
            control.workspace, input_root=control.input_root, offline_only=True
        )
        frozen = server.dispatch(
            control,
            "freeze_analysis_plan",
            {
                "session_id": sid,
                "branch_id": "primary",
                "epistemic_purpose": "exploratory",
                "objective": "R descriptive e09-e11 marker trajectory",
                "plan_kind": "tier2_exploratory_code",
                "input_bindings": {
                    "expr": {
                        "artifact_id": ref["artifact_id"],
                        "sha256": ref["sha256"],
                    }
                },
                "exploratory_code": {
                    "base_image_id": image_id,
                    "language": "r",
                    "source_code": r_source,
                    "expected_outputs": ["plot_sidecar.json"],
                },
            },
        )
        assert not frozen.isError, frozen.structuredContent
        assert (
            "tier2_runtime_prerequisite_missing"
            not in frozen.structuredContent["static_preflight_warnings"]
        )
        keys = {
            k: frozen.structuredContent[k]
            for k in ("session_id", "plan_id", "plan_sha256")
        }
        control.jobs.approve(
            keys["session_id"],
            keys["plan_id"],
            keys["plan_sha256"],
            actor_id="test-operator",
            surface="cli",
            auth_method="local_os_user",
        )
        rid = ipc.request(control.workspace, "submit", **keys)["run_id"]

        def _done():
            row = control.jobs.managed_run(rid)
            if row["cleanup_state"] == "confirmed" and row["status"] in {
                "completed",
                "failed",
                "cancelled",
            }:
                return row
            return None

        final = _until(_done, timeout=60)
        assert final["status"] == "completed", final["error_text"]

        rec = server.dispatch(
            control,
            "get_run_receipt",
            {"session_id": sid, "run_id": rid, "include_figure_preview": True},
        )
        assert not rec.isError, rec.structuredContent
        receipt = rec.structuredContent
        assert {"plot_sidecar", "figure", "render_report"} <= set(receipt["outputs"])
        assert receipt["figure_preview"].startswith("data:image/png;base64,")
        fig = workbench_receipt_plots.receipt_figure(receipt["summary_tables"][0])
        assert fig is not None and len(fig["data"]) == 2
        assert all(t["mode"] == "lines+markers" for t in fig["data"])
    finally:
        _stop_when_idle(control.workspace)
