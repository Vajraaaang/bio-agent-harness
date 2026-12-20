"""Studio report projection, offline Plotly, branch backtracking, and package export tests."""

from __future__ import annotations

import gzip
import hashlib
import io
import json
import os
import tempfile
import zipfile
from pathlib import Path
from typing import Any, Literal

import anndata as ad
import numpy as np
import pandas as pd
import scipy.sparse as sp
from starlette.testclient import TestClient

from devharness.bio.viz.exporter import export_publication_figure
from devharness.bio.viz.plot_spec import EpistemicPlotHeader, PlotSpecV2
from devharness.bio.viz.plotly_builder import build_plotly_figure
from devharness.custody.canonical import canonical_json_str, sha256_bytes, sha256_file, sha256_json
from devharness.custody.dag import ExecutionDAG
from devharness.custody.epistemic import propose_aim, transition_aim
from devharness.custody.ledger import CustodyLedger
from devharness.custody.policy import init_workspace_policy
from devharness.interfaces.studio_api import StudioRuntime, create_studio_app
from devharness.interfaces.studio_report import load_vendored_plotly_bytes
from devharness.interfaces.workspace_ops import WorkspaceKernelService

_REPO_ROOT = Path(__file__).resolve().parents[1]
_REF_MOTOR_NEURON_WS = _REPO_ROOT / "results" / "codex-public-v2-20261206"
_PLOTLY_EXPECTED_JS_SHA256 = "df71db19347acf7e283ced77d1c54d06f1f9583219952319d8a6fd749e3b3927"


def _bootstrap_client(rt: StudioRuntime, base_url: str = "http://127.0.0.1:8765") -> TestClient:
    app = create_studio_app(rt)
    client = TestClient(app, base_url=base_url)
    code = rt.issue_bootstrap_code(base_url)
    resp = client.post(
        "/api/bootstrap",
        json={"code": code},
        headers={"Origin": base_url},
    )
    assert resp.status_code == 200
    return client


def _write_h5ad(path: Path, *, seed: int, n_cells: int = 12) -> None:
    rng = np.random.default_rng(seed)
    counts = sp.csr_matrix(rng.integers(0, 20, size=(n_cells, 6), dtype=np.int32))
    obs = pd.DataFrame(
        {
            "batch": ["B1", "B2"] * (n_cells // 2),
            "celltypes": ["MotorNeuron", "Progenitor", "Interneuron"] * (n_cells // 3),
            "stage": ["E9", "E10", "E11"] * (n_cells // 3),
        },
        index=[f"cell_{seed}_{i}" for i in range(n_cells)],
    )
    var = pd.DataFrame(index=[f"Gene{i}" for i in range(6)])
    adata = ad.AnnData(
        X=counts.astype(np.float32),
        obs=obs,
        var=var,
        layers={"counts": counts},
        obsm={
            "X_umap": rng.normal(size=(n_cells, 2)).astype(np.float32),
            "X_pca": rng.normal(size=(n_cells, 4)).astype(np.float32),
        },
    )
    adata.write_h5ad(path)


def _seed_rich_session(
    ws: Path,
    *,
    mode: Literal["public_only", "private_offline"] = "public_only",
    session_id: str = "s_rich",
) -> Path:
    init_workspace_policy(ws, mode)
    state = ws / ".devharness-daemon"
    data_dir = ws / "data"
    out_dir = state / "outputs"
    state.mkdir(mode=0o700, parents=True, exist_ok=True)
    os.chmod(state, 0o700)
    data_dir.mkdir(parents=True, exist_ok=True)
    out_dir.mkdir(parents=True, exist_ok=True)

    privacy_class: Any = "public" if mode == "public_only" else "private"
    ledger = CustodyLedger(state / "devharness.sqlite3", workspace_mode=mode)
    dag = ExecutionDAG(state / "dag")
    ops = WorkspaceKernelService(
        workspace=ws,
        ledger=ledger,
        dag=dag,
        outputs_dir=out_dir,
        privacy_class=privacy_class,
    )

    ledger.create_session(
        session_id=session_id,
        title="Mouse Motor Neuron E9-E11",
        workspace_mode=mode,
    )

    # Seed 3 H5AD intake datasets OUT OF ORDER (E10, E09, E11) with unverified layers/counts
    for idx, fname in enumerate(("motor_e10.h5ad", "motor_e09.h5ad", "motor_e11.h5ad")):
        h5_path = data_dir / fname
        _write_h5ad(h5_path, seed=10 + idx)
        ledger.register_artifact(
            artifact_id=f"in_{fname[:-5]}",
            session_id=session_id,
            relative_path=f"data/{fname}",
            sha256=sha256_file(h5_path),
            fmt="h5ad",
            measurement_class="continuous_normalized",
            count_1_verified=False,
            tainted_noncount=True,
            privacy_class=privacy_class,
            source_lane="intake",
            metadata={
                "n_obs": 12,
                "n_vars": 6,
                "selected_layer": "layers/counts",
                "count_1_verified": False,
                "obsm_keys": ["X_umap", "X_pca"],
            },
        )

    # Seed long (>500 char) aim question + estimand + design details + PII sentinel
    long_question = (
        "Characterize embryonic mouse spinal motor neuron maturation from E9.5 through E10.5 "
        "to E11.5 across progenitor (Olig2/Nkx6-1/Sox2) and post-mitotic motor neuron "
        "(Mnx1/Isl1/Isl2/Chat) transcriptional programs, explicitly separating biological "
        "maturation shifts from developmental cell-type composition changes and sensitivity "
        "to subsampling, depth normalization, and embryo-level biological replication limits. "
        "Confirm that exploratory L1 outputs cannot be promoted to confirmatory L2/L3 claims "
        "without independent embryo identifiers. Note internal path /Users/secretuser/priv.h5ad "
        "and patient_id=MRN-99887766 should never leak verbatim."
    )
    propose_aim(
        ledger,
        session_id=session_id,
        aim_id="aim_mn",
        kind="exploratory",
        question=long_question,
        estimand=(
            "Exploratory stage-wise detection percentage and composition-matched log2 fold "
            "change across embryonic stages E9, E10, and E11 (single pooled cohort per stage; "
            "no independent embryo biological replicates). Quantifies both crude stage-level "
            "shifts and within-label maturation changes across Mnx1, Isl1, Isl2, Chat, and "
            "Olig2 programs while assessing sensitivity to capture-drop perturbations, "
            "sequencing depth downsampling, and cell-type composition rebalancing under "
            "strict exploratory L1 scope boundaries."
        ),
        claim_type="developmental_trajectory",
        definition={
            "biological_unit": "embryo (unverified; 1 pooled library per stage)",
            "stages": ["E9", "E10", "E11"],
            "confounders": ["cell-type composition", "library depth"],
            "competing_explanations": [
                "Stage-specific dissociation bias altering progenitor survival",
                "Single-embryo pooling prevents separating stage from batch effects",
            ],
        },
    )
    transition_aim(ledger, session_id=session_id, aim_id="aim_mn", target_state="E1")
    transition_aim(ledger, session_id=session_id, aim_id="aim_mn", target_state="E2")
    propose_aim(
        ledger,
        session_id=session_id,
        aim_id="aim_conf",
        kind="confirmatory",
        question="Confirm embryo-level motor neuron induction across independent replicates?",
        estimand="Embryo-replicated log2 fold change across E9-E11.",
        claim_type="differential_expression",
        definition={"biological_unit": "embryo"},
    )
    transition_aim(
        ledger,
        session_id=session_id,
        aim_id="aim_conf",
        target_state="E_ABSTAIN",
        outcome={"blocking_gates": ["Embryo biological unit identifiers unavailable"]},
    )

    # Seed prioritized derived tables
    findings_csv = out_dir / "research_findings.csv"
    findings_rows = [
        {
            "metric": "Mnx1 post-mitotic MN detection",
            "value": "4.2% -> 28.5% -> 61.8%",
            "detail": "Strong E9 to E11 induction across motor neuron lineage",
        },
        {
            "metric": "Isl1 post-mitotic MN detection",
            "value": "6.1% -> 34.0% -> 66.4%",
            "detail": "Concordant post-mitotic maturation trajectory",
        },
        {
            "metric": "Olig2 progenitor detection",
            "value": "48.2% -> 29.1% -> 9.4%",
            "detail": "Progressive depletion of pMN progenitor state",
        },
        {
            "metric": "Composition-matched log2FC split",
            "value": "74% within-label / 26% composition",
            "detail": "Within-label maturation remains dominant after matching",
        },
        {
            "metric": "Depth-matched sensitivity check",
            "value": "Spearman r=0.96",
            "detail": "Matched downsampling preserves rank ordering",
        },
        {
            "metric": "Median detected genes QC",
            "value": "2,150 -> 2,410 -> 2,380",
            "detail": "Stable sequencing depth across E9-E11",
        },
        {
            "metric": "Claim scope boundary",
            "value": "Exploratory L1 only",
            "detail": "Rank deficient for embryo-level confirmatory inference",
        },
    ]
    pd.DataFrame(findings_rows).to_csv(findings_csv, index=False)
    ops.register_derived_artifact(
        artifact_id="tbl_findings",
        session_id=session_id,
        path=findings_csv,
        fmt="csv",
        source_lane="tier2_exploratory",
        measurement_class="derived_result",
        metadata={"run_id": "run_step2"},
    )

    verif_csv = out_dir / "independent_verification.csv"
    pd.DataFrame(
        [
            {"check": "COUNT-1 ancestry audit", "status": "pass", "detail": "Unverified flagged"},
            {"check": "Stage natural order", "status": "pass", "detail": "E9 < E10 < E11"},
            {"check": "Embryo replication", "status": "warn", "detail": "n=1 pooled per stage"},
        ]
    ).to_csv(verif_csv, index=False)
    ops.register_derived_artifact(
        artifact_id="tbl_verif",
        session_id=session_id,
        path=verif_csv,
        fmt="csv",
        source_lane="tier2_exploratory",
        measurement_class="derived_result",
        metadata={"run_id": "run_step2"},
    )

    # Stage summary out of order (E10, E9, E11) to test natural sort
    stage_csv = out_dir / "stage_summary.csv"
    pd.DataFrame(
        [
            {"stage": "E10", "n_cells": 4200, "median_umis": 5400, "median_genes": 2410},
            {"stage": "E9", "n_cells": 3100, "median_umis": 4900, "median_genes": 2150},
            {"stage": "E11", "n_cells": 5100, "median_umis": 5250, "median_genes": 2380},
        ]
    ).to_csv(stage_csv, index=False)
    ops.register_derived_artifact(
        artifact_id="tbl_stage",
        session_id=session_id,
        path=stage_csv,
        fmt="csv",
        source_lane="tier2_exploratory",
        measurement_class="derived_result",
        metadata={"run_id": "run_step2"},
    )

    prog_csv = out_dir / "program_detection_percent.csv"
    prog_df = pd.DataFrame(
        [
            {"stage": "E10", "Mnx1": 28.5, "Isl1": 34.0, "Olig2": 29.1},
            {"stage": "E9", "Mnx1": 4.2, "Isl1": 6.1, "Olig2": 48.2},
            {"stage": "E11", "Mnx1": 61.8, "Isl1": 66.4, "Olig2": 9.4},
        ]
    )
    prog_df.to_csv(prog_csv, index=False)
    prog_sha = sha256_file(prog_csv)
    ops.register_derived_artifact(
        artifact_id="tbl_prog",
        session_id=session_id,
        path=prog_csv,
        fmt="csv",
        source_lane="tier2_exploratory",
        measurement_class="derived_result",
        metadata={"run_id": "run_step2"},
    )

    # Low-priority capture dump to verify preview prioritization
    cap_csv = out_dir / "capture_summary.csv"
    pd.DataFrame([{"key": "k1", "raw_val": 1}]).to_csv(cap_csv, index=False)
    ops.register_derived_artifact(
        artifact_id="tbl_capture",
        session_id=session_id,
        path=cap_csv,
        fmt="csv",
        source_lane="tier2_exploratory",
        measurement_class="derived_result",
        metadata={"run_id": "run_step2"},
    )

    # DE result table + Figure B with stored Plotly JSON sidecar
    de_csv = out_dir / "de_results.csv"
    de_df = pd.DataFrame(
        {
            "feature_id": ["Mnx1", "Isl1", "Olig2", "Sox2", "Chat", "Gapdh"],
            "effect": [3.4, 2.9, -2.5, -1.9, 2.2, 0.1],
            "se": [0.3, 0.25, 0.28, 0.31, 0.35, 0.2],
            "p_value": [1e-6, 5e-6, 1e-4, 2e-3, 4e-4, 0.72],
            "q_value": [6e-6, 1.5e-5, 2e-4, 2.4e-3, 6e-4, 0.72],
        }
    )
    de_df.to_csv(de_csv, index=False)
    de_sha = sha256_file(de_csv)
    ops.register_derived_artifact(
        artifact_id="tbl_de",
        session_id=session_id,
        path=de_csv,
        fmt="csv",
        source_lane="tier2_exploratory",
        measurement_class="derived_result",
        metadata={"run_id": "run_step3"},
    )

    # Analysis summary JSON & Python analysis script for code/metadata packaging + /text
    summary_json = out_dir / "analysis_summary.json"
    summary_json.write_text(
        json.dumps(
            {
                "conclusions": (
                    "Post-mitotic motor neuron markers increase robustly from E9 to E11 while "
                    "pMN progenitor markers decline, remaining exploratory L1 due to pooled stages."
                ),
                "design_notes": "Three embryonic timepoints E9, E10, E11 (single pool each).",
            },
            indent=2,
        ),
        encoding="utf-8",
    )
    ops.register_derived_artifact(
        artifact_id="meta_summary",
        session_id=session_id,
        path=summary_json,
        fmt="json",
        source_lane="tier2_exploratory",
        measurement_class="derived_result",
        metadata={"run_id": "run_step2"},
    )

    script_py = out_dir / "analyze_programs.py"
    script_py.write_text(
        '"""Compute E9-E11 motor neuron detection percentages."""\n'
        'INPUT = "/inputs/motor_e09.h5ad"\n'
        'OUTPUT = "/outputs/program_detection_percent.csv"\n'
        "# Internal host note /Users/secretuser/work/local.py MRN-99887766\n"
        "import pandas as pd\n"
        "print('program detection complete')\n",
        encoding="utf-8",
    )
    ops.register_derived_artifact(
        artifact_id="code_analyze",
        session_id=session_id,
        path=script_py,
        fmt="py",
        source_lane="tier2_exploratory",
        measurement_class="derived_result",
        metadata={"run_id": "run_step2"},
    )

    # Figure A: PNG without stored .plotly.json (forces on-the-fly Plotly synthesis from prog_csv)
    hdr = EpistemicPlotHeader(
        evidence_level="L1",
        epistemic_status="exploratory",
        biological_unit_count=0,
        observation_count=3,
        tested_universe_size=3,
    )
    fig_a_path = out_dir / "plt_prog_fig.png"
    spec_a = PlotSpecV2(
        plot_id="plt_prog_fig",
        chart_type="line",
        title="Program Detection Across E9-E11",
        caption="Detection percentages across embryonic stages (exploratory L1).",
        data_artifact_sha256=prog_sha,
        x_field="stage",
        y_field="Mnx1",
        epistemic_header=hdr,
    )
    export_publication_figure(
        spec_a, output_path=fig_a_path, fmt="png", data=prog_csv, dpi=120, verify_data_sha256=True
    )
    # Remove any auto-generated .plotly.json sidecar so we explicitly exercise CSV synthesis
    plotly_a_sidecar = fig_a_path.with_suffix(".plotly.json")
    if plotly_a_sidecar.exists():
        plotly_a_sidecar.unlink()
    ops.register_derived_artifact(
        artifact_id="plt_prog_fig",
        session_id=session_id,
        path=fig_a_path,
        fmt="png",
        source_lane="export",
        measurement_class="plot_spec",
        metadata={"run_id": "run_step2", "chart_type": "line"},
    )

    # Figure B: PNG WITH stored .plotly.json sidecar (volcano from de_csv)
    fig_b_path = out_dir / "plt_volcano_fig.png"
    spec_b = PlotSpecV2(
        plot_id="plt_volcano_fig",
        chart_type="volcano",
        title="E11 vs E9 Exploratory Volcano",
        caption="Gene-level fold change vs significance (exploratory L1).",
        data_artifact_sha256=de_sha,
        epistemic_header=hdr,
    )
    export_publication_figure(
        spec_b, output_path=fig_b_path, fmt="png", data=de_csv, dpi=120, verify_data_sha256=True
    )
    plotly_b_doc = build_plotly_figure(spec_b, de_df)
    fig_b_path.with_suffix(".plotly.json").write_text(json.dumps(plotly_b_doc), encoding="utf-8")
    ops.register_derived_artifact(
        artifact_id="plt_volcano_fig",
        session_id=session_id,
        path=fig_b_path,
        fmt="png",
        source_lane="export",
        measurement_class="plot_spec",
        metadata={"run_id": "run_step3", "chart_type": "volcano"},
    )

    # Seed 3 runs in plans+runs+events: failed attempt, primary step 2, chained step 3
    long_code = (
        '"""Quantify motor neuron vs progenitor detection across E9, E10, and E11."""\n'
        "import pandas as pd\n"
        "# Sensitive path /Users/secretuser/raw.h5ad and MRN-99887766 must be scrubbed\n"
        + "\n".join(
            f"metric_{i} = {i} * 1.25  # stage summary computation line {i}" for i in range(18)
        )
        + "\nprint('done')\n"
    )
    assert len(long_code) > 600
    run_specs: list[tuple[str, str, str, str, dict[str, Any], dict[str, Any]]] = [
        (
            "run_step1_fail",
            "plan_step1",
            "failed",
            "2026-12-06T10:00:01Z",
            {
                "plan_id": "plan_step1",
                "session_id": session_id,
                "aim_id": "aim_mn",
                "branch_id": f"{session_id}:main",
                "purpose": "exploratory",
                "execution_lane": "tier2_exploratory",
                "kernel_id": "tier2_exploratory",
                "inline_code": "raise KeyError('missing_col')",
                "language": "python",
            },
            {
                "run_id": "run_step1_fail",
                "plan_id": "plan_step1",
                "session_id": session_id,
                "branch_id": f"{session_id}:main",
                "status": "failed",
                "evidence_tier": "L1",
                "calibration_status": "uncalibrated_L1",
                "error": "KeyError: 'missing_col' at /Users/secretuser/fail.py",
                "clinical_release_allowed": False,
            },
        ),
        (
            "run_step2",
            "plan_step2",
            "completed",
            "2026-12-06T10:00:02Z",
            {
                "plan_id": "plan_step2",
                "session_id": session_id,
                "aim_id": "aim_mn",
                "branch_id": f"{session_id}:main",
                "purpose": "exploratory",
                "execution_lane": "tier2_exploratory",
                "kernel_id": "tier2_exploratory",
                "inline_code": long_code,
                "language": "python",
                "input_artifact_ids": ["in_motor_e09", "in_motor_e10", "in_motor_e11"],
            },
            {
                "run_id": "run_step2",
                "plan_id": "plan_step2",
                "session_id": session_id,
                "branch_id": f"{session_id}:main",
                "status": "completed",
                "evidence_tier": "L1",
                "calibration_status": "uncalibrated_L1",
                "input_artifact_ids": ["in_motor_e09", "in_motor_e10", "in_motor_e11"],
                "clinical_release_allowed": False,
            },
        ),
        (
            "run_step3",
            "plan_step3",
            "completed",
            "2026-12-06T10:00:03Z",
            {
                "plan_id": "plan_step3",
                "session_id": session_id,
                "aim_id": "aim_mn",
                "branch_id": f"{session_id}:main",
                "purpose": "exploratory",
                "parent_run_id": "run_step2",
                "step_name": "Differential Expression Sensitivity",
                "execution_lane": "tier2_exploratory",
                "kernel_id": "tier2_exploratory",
                "inline_code": "print('step 3 sensitivity')",
                "language": "python",
                "input_artifact_ids": ["tbl_prog"],
            },
            {
                "run_id": "run_step3",
                "plan_id": "plan_step3",
                "session_id": session_id,
                "branch_id": f"{session_id}:main",
                "parent_run_id": "run_step2",
                "step_name": "Differential Expression Sensitivity",
                "status": "completed",
                "evidence_tier": "L1",
                "calibration_status": "uncalibrated_L1",
                "input_artifact_ids": ["tbl_prog"],
                "clinical_release_allowed": False,
            },
        ),
    ]
    with ledger.transaction() as conn:
        for run_id, plan_id, status, ts, plan_doc, receipt_doc in run_specs:
            policy = "devharness.v2.retirement/1"
            plan_doc.update(retirement_policy=policy, operator_acknowledged_l1=False)
            p_json = canonical_json_str(plan_doc)
            p_sha = sha256_json(plan_doc)
            receipt_doc.update(
                retirement_policy=policy,
                plan_sha256=p_sha,
                execution_lane=plan_doc["execution_lane"],
                kernel_id=plan_doc["kernel_id"],
                purpose=plan_doc["purpose"],
                evidence_tier="L1" if status == "completed" else "none",
            )
            r_json = canonical_json_str(receipt_doc)
            r_sha = sha256_json(receipt_doc)
            conn.execute(
                "INSERT INTO plans(plan_id, session_id, aim_id, branch_id, purpose, "
                "execution_lane, kernel_id, calibration_status, plan_json, plan_sha256, "
                "clinical_release_allowed, created_at) "
                "VALUES (?, ?, ?, ?, 'exploratory', 'tier2_exploratory', 'tier2_exploratory', "
                "'uncalibrated_L1', ?, ?, 0, ?)",
                (plan_id, session_id, "aim_mn", f"{session_id}:main", p_json, p_sha, ts),
            )
            ledger.append_event(
                conn,
                session_id=session_id,
                kind="plan_auto_recorded",
                payload={
                    "retirement_policy": policy,
                    "branch_id": plan_doc["branch_id"],
                    "plan_id": plan_id,
                    "plan_sha256": p_sha,
                    "aim_id": "aim_mn",
                    "kernel_id": "tier2_exploratory",
                    "purpose": "exploratory",
                    "calibration_status": "uncalibrated_L1",
                },
            )
            conn.execute(
                "INSERT INTO runs(run_id, session_id, plan_id, plan_sha256, status, backend, "
                "tasks_json, receipt_json, receipt_sha256, evidence_tier, "
                "clinical_release_allowed, created_at, updated_at) "
                "VALUES (?, ?, ?, ?, ?, 'oci', '[]', ?, ?, ?, 0, ?, ?)",
                (
                    run_id,
                    session_id,
                    plan_id,
                    p_sha,
                    status,
                    r_json,
                    r_sha,
                    receipt_doc["evidence_tier"],
                    ts,
                    ts,
                ),
            )
            ev_kind = "run_failed" if status == "failed" else "run_completed"
            ledger.append_event(
                conn,
                session_id=session_id,
                kind=ev_kind,
                payload={
                    **receipt_doc,
                    "plan_sha256": p_sha,
                    "receipt_sha256": r_sha,
                },
            )
        ledger.append_event(
            conn,
            session_id=session_id,
            kind="literature_search",
            payload={
                "provider": "europepmc",
                "query": "spinal motor neuron E9.5 E11.5",
                "results": [
                    {
                        "title": "Embryonic Mouse Spinal Cord Atlas",
                        "doi": "10.1000/mn-atlas",
                        "year": "2024",
                    }
                ],
            },
        )

    return ws


def test_report_projection_rich_findings_sorting_untruncated_and_pii_scrubbed() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_st_rep_") as tmpdir:
        ws = _seed_rich_session(Path(tmpdir).resolve() / "ws", mode="public_only")
        rt = StudioRuntime(workspace=ws, read_only=True)
        try:
            client = _bootstrap_client(rt)
            r = client.get("/api/sessions/s_rich/report")
            assert r.status_code == 200
            rep = r.json()
            raw_json = json.dumps(rep)

            assert rep["clinical_release_allowed"] is False
            assert rep["read_only"] is True
            # PII & host paths MUST still be scrubbed
            assert "MRN-99887766" not in raw_json
            assert "/Users/secretuser" not in raw_json

            # Natural chronological ordering of intake datasets + truthful representation
            datasets = rep["data_and_design"]["datasets"]
            assert [d["name"] for d in datasets] == [
                "motor_e09.h5ad",
                "motor_e10.h5ad",
                "motor_e11.h5ad",
            ]
            assert datasets[0]["representation"] == "Stored counts layer (COUNT-1 unverified)"

            # Untruncated >400 char text in design_and_estimand & questions (aims)
            aims = rep["questions"]
            assert len(aims[0]["question"]) > 450
            assert len(rep["data_and_design"]["design_and_estimand"]) > 450

            # Executive summary + key findings + verification checks
            exec_sum = rep["executive_summary"]
            assert exec_sum["lead"]
            assert exec_sum["scope_note"]
            assert len(rep["key_findings"]) == 7
            assert len(rep["verification_checks"]) == 3
            ff = rep["findings_and_figures"]

            # Table previews prioritized & naturally sorted E9 -> E10 -> E11
            preview_names = [tp["name"] for tp in ff["table_previews"]]
            assert "research_findings.csv" in preview_names
            assert "stage_summary.csv" in preview_names
            assert preview_names.index("research_findings.csv") < preview_names.index(
                "capture_summary.csv"
            )
            stage_prev = next(
                tp for tp in ff["table_previews"] if tp["name"] == "stage_summary.csv"
            )
            assert [row["stage"] for row in stage_prev["rows"]] == ["E9", "E10", "E11"]

            # Derived table schema metadata populated
            de_tbl = next(t for t in ff["tables"] if t["artifact_id"] == "tbl_de")
            assert de_tbl["is_de_table"] is True
            assert de_tbl["n_rows"] == 6
            assert de_tbl["n_columns"] == 5
            assert de_tbl["csv_url"] == "/api/sessions/s_rich/table/tbl_de?format=csv"

            # Figure URLs intact (never mangled into [REDACTED_PATH]), unit_label truthful
            figs = ff["figures"]
            assert len(figs) == 2
            for fig in figs:
                assert "[REDACTED_PATH]" not in fig["url"]
                assert fig["url"].startswith("/api/sessions/s_rich/figures/")
                assert fig["plotly_url"] == f"{fig['url']}/plotly"
                assert fig["plotly_spec_url"] == f"{fig['url']}/plotly-spec"
                assert fig["has_interactive_plotly"] is True
                assert fig["unit_label"] == "Biological units unverified"

            # Methods chronological + docstring step_name + untruncated code + separated diagnostics
            assert [run["run_id"] for run in ff["runs"]] == [
                "run_step1_fail",
                "run_step2",
                "run_step3",
            ]
            step2 = next(run for run in ff["runs"] if run["run_id"] == "run_step2")
            assert "motor neuron" in step2["step_name"].lower()
            step2_method = next(m for m in rep["methods"] if m["run_id"] == "run_step2")
            assert len(step2_method["inline_code_preview"]) > 500
            assert "MRN-99887766" not in step2_method["inline_code_preview"]
            assert [run["run_id"] for run in ff["primary_runs"]] == ["run_step2", "run_step3"]
            assert [run["run_id"] for run in ff["execution_diagnostics"]] == ["run_step1_fail"]
            assert ff["execution_diagnostics"][0]["is_failed_attempt"] is True

            # Evidence ladder & clinical release guard
            cu = rep["conclusions_and_uncertainty"]
            assert cu["evidence_tier_label"].startswith("Exploratory (L1")
            assert len(cu["evidence_ladder"]) == 4
            assert [item["tier"] for item in cu["evidence_ladder"] if item["current"]] == ["L1"]
            for item in cu["evidence_ladder"]:
                if item["tier"] in ("L2", "L3"):
                    assert item["representable"] is False
            l4 = next(item for item in cu["evidence_ladder"] if item["tier"] == "L4")
            assert l4["representable"] is False
            assert len(cu["competing_explanations"]) >= 2
        finally:
            rt.close()


def test_offline_plotly_vendor_iframe_csp_and_spec_synthesis() -> None:
    gz_bytes, plain_bytes = load_vendored_plotly_bytes()
    assert hashlib.sha256(plain_bytes).hexdigest() == _PLOTLY_EXPECTED_JS_SHA256
    assert gzip.decompress(gz_bytes) == plain_bytes
    assert b"Plotly" in plain_bytes[:4096]

    with tempfile.TemporaryDirectory(prefix="dh_st_plt_") as tmpdir:
        ws = _seed_rich_session(Path(tmpdir).resolve() / "ws", mode="public_only")
        rt = StudioRuntime(workspace=ws, read_only=True)
        try:
            app = create_studio_app(rt)
            unauth = TestClient(app, base_url="http://127.0.0.1:8765")
            assert unauth.get("/api/studio/vendor/plotly.js").status_code == 401
            assert unauth.get("/api/sessions/s_rich/figures/plt_prog_fig/plotly").status_code == 401
            assert (
                unauth.get("/api/sessions/s_rich/figures/plt_prog_fig/plotly-spec").status_code
                == 401
            )

            # Shell CSP allows same-origin iframe embedding of interactive figures
            shell = unauth.get("/")
            assert shell.status_code == 200
            shell_csp = shell.headers.get("content-security-policy", "")
            assert "frame-src 'self'" in shell_csp
            assert "style-src 'self'; style-src-attr 'unsafe-inline'" in shell_csp
            assert shell.headers.get("x-frame-options") == "DENY"

            client = _bootstrap_client(rt)

            # Vendored Plotly route (plain and gzip-negotiated)
            r_js = client.get(
                "/api/studio/vendor/plotly.js",
                headers={"Accept-Encoding": "identity"},
            )
            assert r_js.status_code == 200
            assert "javascript" in r_js.headers["content-type"]
            assert hashlib.sha256(r_js.content).hexdigest() == _PLOTLY_EXPECTED_JS_SHA256

            r_js_gz = client.get(
                "/api/studio/vendor/plotly.js",
                headers={"Accept-Encoding": "gzip"},
            )
            assert r_js_gz.status_code == 200
            assert hashlib.sha256(r_js_gz.content).hexdigest() == _PLOTLY_EXPECTED_JS_SHA256

            # Figure A: synthesized on-the-fly from program_detection_percent.csv
            r_spec_a = client.get(
                "/api/sessions/s_rich/figures/plt_prog_fig/plotly-spec?theme=light"
            )
            assert r_spec_a.status_code == 200
            spec_a = r_spec_a.json()
            assert spec_a["ok"] is True
            assert spec_a["chart_type"] == "line"
            assert spec_a["epistemic_header"]["clinical_release_allowed"] is False
            assert spec_a["source_artifact_id"] == "tbl_prog"
            assert spec_a["sidecar_table"] is not None
            fig_a = spec_a["figure"]
            assert len(fig_a["data"]) >= 2
            trace_names = [t.get("name") for t in fig_a["data"]]
            assert fig_a["data"][0]["x"] == ["E9", "E10", "E11"] or trace_names == [
                "E9",
                "E10",
                "E11",
            ]
            assert "hovertemplate" in fig_a["data"][0]
            assert fig_a["config"]["displaylogo"] is False
            assert "lasso2d" in fig_a["config"]["modeBarButtonsToRemove"]
            # Horizontal legend sits cleanly ABOVE plot area (never colliding with x-axis)
            legend_a = fig_a["layout"]["legend"]
            assert legend_a["orientation"] == "h"
            assert legend_a["y"] >= 1.0
            assert legend_a["xanchor"] == "center"
            assert fig_a["layout"]["margin"]["t"] >= 110

            # Figure B: loaded from stored .plotly.json sidecar with light & dark theme overrides
            r_spec_b_light = client.get(
                "/api/sessions/s_rich/figures/plt_volcano_fig/plotly-spec?theme=light"
            )
            r_spec_b_dark = client.get(
                "/api/sessions/s_rich/figures/plt_volcano_fig/plotly-spec?theme=dark"
            )
            assert r_spec_b_light.status_code == 200
            assert r_spec_b_dark.status_code == 200
            bg_light = r_spec_b_light.json()["figure"]["layout"]["paper_bgcolor"]
            bg_dark = r_spec_b_dark.json()["figure"]["layout"]["paper_bgcolor"]
            assert bg_light != bg_dark

            # Sandboxed interactive iframe HTML route
            for aid in ("plt_prog_fig", "plt_volcano_fig"):
                r_html = client.get(f"/api/sessions/s_rich/figures/{aid}/plotly?theme=dark")
                assert r_html.status_code == 200
                assert "text/html" in r_html.headers["content-type"]
                assert r_html.headers.get("x-frame-options") == "SAMEORIGIN"
                iframe_csp = r_html.headers.get("content-security-policy", "")
                assert "frame-ancestors 'self'" in iframe_csp
                assert "connect-src 'none'" in iframe_csp
                assert "script-src 'nonce-" in iframe_csp
                assert "style-src 'self' 'unsafe-inline'" in iframe_csp
                body = r_html.text
                assert "/api/studio/vendor/plotly.js" in body
                assert "Plotly.newPlot" in body
                assert "https://cdn." not in body

            # Unknown artifact -> 404; non-tabular binary without spec -> 400
            assert (
                client.get("/api/sessions/s_rich/figures/does_not_exist/plotly-spec").status_code
                == 404
            )
            assert (
                client.get("/api/sessions/s_rich/figures/code_analyze/plotly-spec").status_code
                == 400
            )
        finally:
            rt.close()


def test_artifact_text_run_code_table_csv_search_and_h5ad_embedding() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_st_aux_") as tmpdir:
        ws = _seed_rich_session(Path(tmpdir).resolve() / "ws", mode="public_only")
        rt = StudioRuntime(workspace=ws, read_only=True)
        try:
            client = _bootstrap_client(rt)

            # /artifacts/{aid}/text: bounded scrubbed UTF-8 preview + binary rejection
            r_txt = client.get("/api/sessions/s_rich/artifacts/code_analyze/text")
            assert r_txt.status_code == 200
            txt_doc = r_txt.json()
            assert txt_doc["clinical_release_allowed"] is False
            assert "program detection complete" in txt_doc["content"]
            assert "/inputs/motor_e09.h5ad" in txt_doc["content"]
            assert "/outputs/program_detection_percent.csv" in txt_doc["content"]
            assert "MRN-99887766" not in txt_doc["content"]
            assert "/Users/secretuser" not in txt_doc["content"]

            r_bin = client.get("/api/sessions/s_rich/artifacts/plt_prog_fig/text")
            assert r_bin.status_code == 400
            assert r_bin.json()["error_code"] == "UNSUPPORTED_TEXT_ARTIFACT"

            # /runs/{run_id}/code: full scrubbed inline code + outputs + replay hint
            r_code = client.get("/api/sessions/s_rich/runs/run_step2/code")
            assert r_code.status_code == 200
            code_doc = r_code.json()
            assert code_doc["clinical_release_allowed"] is False
            assert code_doc["language"] == "python"
            assert len(code_doc["inline_code"]) > 500
            assert "MRN-99887766" not in code_doc["inline_code"]
            assert "/Users/secretuser" not in code_doc["inline_code"]
            assert "in_motor_e09" in code_doc["input_artifact_ids"]
            assert any(o["artifact_id"] == "tbl_prog" for o in code_doc["output_artifacts"])
            assert code_doc["replay_hint"]
            assert client.get("/api/sessions/s_rich/runs/no_such_run/code").status_code == 404

            # /table/{aid}: CSV download + natural sort + general search without feature_id
            r_csv = client.get("/api/sessions/s_rich/table/tbl_stage?format=csv")
            assert r_csv.status_code == 200
            assert "text/csv" in r_csv.headers["content-type"]
            assert "E10,4200" in r_csv.text

            r_tbl = client.get("/api/sessions/s_rich/table/tbl_stage")
            assert r_tbl.status_code == 200
            tbl_doc = r_tbl.json()
            assert tbl_doc["is_de_table"] is False
            assert tbl_doc["columns"] == ["stage", "n_cells", "median_umis", "median_genes"]
            assert list(tbl_doc["rows"][0].keys()) == [
                "stage",
                "n_cells",
                "median_umis",
                "median_genes",
            ]
            assert [row["stage"] for row in tbl_doc["rows"]] == ["E9", "E10", "E11"]

            r_search = client.get("/api/sessions/s_rich/table/tbl_stage?search=e11")
            assert r_search.status_code == 200
            assert [row["stage"] for row in r_search.json()["rows"]] == ["E11"]

            r_vol = client.get("/api/sessions/s_rich/table/tbl_de?format=volcano_columns")
            assert r_vol.status_code == 200
            assert r_vol.json()["is_de_table"] is True

            # /embedding/{aid}: H5AD color priority picks celltypes + supports obsm_key switch
            r_emb = client.get("/api/sessions/s_rich/embedding/in_motor_e09")
            assert r_emb.status_code == 200
            emb = r_emb.json()
            assert emb["obsm_key"] == "X_umap"
            assert emb["color_col"] == "celltypes"
            assert "X_pca" in emb["available_obsm_keys"]
            assert emb["available_color_cols"][0] == "celltypes"

            r_pca = client.get(
                "/api/sessions/s_rich/embedding/in_motor_e09?obsm_key=X_pca&color_col=stage"
            )
            assert r_pca.status_code == 200
            assert r_pca.json()["obsm_key"] == "X_pca"
            assert r_pca.json()["color_col"] == "stage"
        finally:
            rt.close()


def test_branches_backtrack_and_workflow_graph_rw_and_ro() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_st_br_") as tmpdir:
        tmp = Path(tmpdir).resolve()

        # 1. Read-only public_only mode rejects branch & backtrack writes with 403
        ws_ro = _seed_rich_session(tmp / "ws_ro", mode="public_only", session_id="s_ro")
        rt_ro = StudioRuntime(workspace=ws_ro, read_only=True)
        try:
            c_ro = _bootstrap_client(rt_ro)
            orig = {"Origin": "http://127.0.0.1:8765"}
            r_br_ro = c_ro.post(
                "/api/sessions/s_ro/branches",
                json={"branch_id": "s_ro:alt", "title": "Alt"},
                headers=orig,
            )
            assert r_br_ro.status_code == 403
            assert r_br_ro.json()["error_code"] == "READ_ONLY_STUDIO"

            r_bt_ro = c_ro.post(
                "/api/sessions/s_ro/branches/s_ro:main/backtrack",
                json={"new_branch_id": "s_ro:retry", "reason": "Re-evaluate"},
                headers=orig,
            )
            assert r_bt_ro.status_code == 403
            assert r_bt_ro.json()["error_code"] == "READ_ONLY_STUDIO"
        finally:
            rt_ro.close()

        # 2. Writable private_offline mode creates branch, backtracks, and projects workflow_graph
        ws_rw = _seed_rich_session(tmp / "ws_rw", mode="private_offline", session_id="s_rw")
        rt_rw = StudioRuntime(workspace=ws_rw, read_only=False)
        try:
            c_rw = _bootstrap_client(rt_rw, base_url="http://127.0.0.1:8766")
            orig = {"Origin": "http://127.0.0.1:8766"}

            r_create = c_rw.post(
                "/api/sessions/s_rw/branches",
                json={
                    "branch_id": "s_rw:qc_v2",
                    "parent_branch_id": "s_rw:main",
                    "title": "Stricter QC filter",
                    "reason": "Evaluate higher gene count threshold",
                },
                headers=orig,
            )
            assert r_create.status_code == 200
            assert r_create.json()["clinical_release_allowed"] is False
            assert r_create.json()["branch"]["branch_id"] == "s_rw:qc_v2"

            r_bt = c_rw.post(
                "/api/sessions/s_rw/branches/s_rw:qc_v2/backtrack",
                json={
                    "new_branch_id": "s_rw:qc_v3",
                    "title": "Relaxed QC backtrack",
                    "reason": "Stricter threshold dropped E9 progenitors",
                    "from_run_id": "run_step2",
                    "retire_source": True,
                },
                headers=orig,
            )
            assert r_bt.status_code == 200
            bt_doc = r_bt.json()
            assert bt_doc["clinical_release_allowed"] is False
            assert bt_doc["backtrack"]["retired_source"]["branch_id"] == "s_rw:qc_v2"
            assert bt_doc["backtrack"]["branch"]["branch_id"] == "s_rw:qc_v3"

            r_rep = c_rw.get("/api/sessions/s_rw/report")
            assert r_rep.status_code == 200
            rep = r_rep.json()
            by_id = {b["branch_id"]: b for b in rep["branches"]}
            assert by_id["s_rw:qc_v2"]["status"] == "retired"
            assert by_id["s_rw:qc_v3"]["status"] == "active"

            wg = rep["workflow_graph"]
            assert len(wg["steps"]) == 3
            assert len(wg["backtracks"]) == 2
            assert any(
                bt.get("source_branch_id") == "s_rw:qc_v2"
                and bt.get("new_branch_id") == "s_rw:qc_v3"
                for bt in wg["backtracks"]
            )
        finally:
            rt_rw.close()


def test_upgraded_package_zip_offline_html_plotly_and_sums() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_st_pkg_") as tmpdir:
        ws = _seed_rich_session(Path(tmpdir).resolve() / "ws", mode="public_only")
        rt = StudioRuntime(workspace=ws, read_only=True)
        try:
            client = _bootstrap_client(rt)
            r_pkg = client.get("/api/sessions/s_rich/package.zip")
            assert r_pkg.status_code == 200
            with zipfile.ZipFile(io.BytesIO(r_pkg.content)) as zf:
                names = set(zf.namelist())
                for req in (
                    "report.json",
                    "summary.md",
                    "methods.md",
                    "report.html",
                    "custody_verification.json",
                    "MANIFEST.json",
                    "SHA256SUMS.json",
                ):
                    assert req in names, f"Missing {req} in package.zip"

                # Organized subdirectories & zero duplicate plt_x_plt_x prefixes
                assert "figures/plt_prog_fig.png" in names
                assert "figures/plt_prog_fig.plotly.json" in names
                assert "figures/plt_prog_fig.png.provenance.json" in names
                assert "figures/plt_volcano_fig.png" in names
                assert "figures/plt_volcano_fig.plotly.json" in names
                assert not any("plt_prog_fig_plt_prog_fig" in n for n in names)
                assert any(n.startswith("code/") and n.endswith(".py") for n in names)
                assert any(n.startswith("metadata/") and n.endswith(".json") for n in names)
                assert any(n.startswith("tables/") and n.endswith(".csv") for n in names)
                assert not any("sqlite3" in n for n in names)

                # Offline report.html embeds Plotly and preserves clinical release boundary
                html_txt = zf.read("report.html").decode("utf-8")
                assert "Plotly.newPlot" in html_txt
                assert "clinical_release_allowed=false" in html_txt
                assert '<script src="https://' not in html_txt
                assert "<script src='https://" not in html_txt
                assert "MRN-99887766" not in html_txt
                assert "/Users/secretuser" not in html_txt

                # Every SHA256SUMS entry matches exact archive payload
                sums = json.loads(zf.read("SHA256SUMS.json"))["files"]
                for member, expected in sums.items():
                    assert sha256_bytes(zf.read(member)) == expected
                manifest = json.loads(zf.read("MANIFEST.json"))
                assert manifest["clinical_release_allowed"] is False
        finally:
            rt.close()


def test_readonly_motor_neuron_reference_session_if_present() -> None:
    db_path = _REF_MOTOR_NEURON_WS / ".devharness-daemon" / "devharness.sqlite3"
    if not db_path.exists():
        return
    stat_before = (db_path.stat().st_mtime_ns, db_path.stat().st_size)
    lock_path = _REF_MOTOR_NEURON_WS / ".devharness-daemon" / "mode.lock"
    lock_before = lock_path.exists()

    rt = StudioRuntime(workspace=_REF_MOTOR_NEURON_WS, read_only=True)
    try:
        client = _bootstrap_client(rt)
        r_rep = client.get("/api/sessions/mouse-motor-neuron-e09-e11/report")
        assert r_rep.status_code == 200
        rep: dict[str, Any] = r_rep.json()
        assert rep["read_only"] is True
        assert rep["clinical_release_allowed"] is False
        assert [d["name"] for d in rep["data_and_design"]["datasets"]] == [
            "e09_integrated.h5ad",
            "e10_integrated.h5ad",
            "e11_integrated.h5ad",
        ]
        assert (
            rep["data_and_design"]["datasets"][0]["representation"]
            == "Stored counts layer (COUNT-1 unverified)"
        )
        assert len(rep["data_and_design"]["design_and_estimand"]) > 500
        assert len(rep["key_findings"]) >= 10
        assert len(rep["verification_checks"]) >= 3
        assert rep["conclusions_and_uncertainty"]["evidence_tier_label"] == "Exploratory (L1 of 4)"

        figs = rep["findings_and_figures"]["figures"]
        assert len(figs) == 4
        for fig in figs:
            assert "[REDACTED_PATH]" not in fig["url"]
            r_spec = client.get(fig["plotly_spec_url"])
            assert r_spec.status_code == 200
            spec_body = r_spec.json()
            assert len(spec_body["figure"]["data"]) >= 1
            for trace in spec_body["figure"]["data"]:
                if isinstance(trace, dict) and trace.get("type") == "heatmap":
                    assert trace.get("zsmooth") is False
                    assert trace.get("xgap") == 1
                    assert trace.get("ygap") == 1
            r_iframe = client.get(fig["plotly_url"])
            assert r_iframe.status_code == 200
            assert r_iframe.headers.get("x-frame-options") == "SAMEORIGIN"
            assert "style-src 'self' 'unsafe-inline'" in r_iframe.headers.get(
                "content-security-policy", ""
            )

        r_emb = client.get("/api/sessions/mouse-motor-neuron-e09-e11/embedding/motor_e09")
        assert r_emb.status_code == 200
        assert r_emb.json()["color_col"] == "celltypes"
    finally:
        rt.close()

    assert (db_path.stat().st_mtime_ns, db_path.stat().st_size) == stat_before
    assert lock_path.exists() == lock_before


def test_package_zip_scrubs_plotly_json_html_tampered_plotly_409_and_workflow_from_run() -> None:
    """Verify package.zip scrubs figures/*.plotly.json & report.html, 409 on tamper, from_run."""
    import pytest

    from devharness.interfaces.studio_report import build_session_report

    with tempfile.TemporaryDirectory(prefix="dh_st_scrub_pkg_") as tmpdir:
        ws = _seed_rich_session(Path(tmpdir).resolve() / "ws", mode="private_offline")
        rt = StudioRuntime(workspace=ws, read_only=False)
        try:
            rt.ledger.add_private_identifiers(["DONOR_SECRET_99", "MRN-99887766"])
            # Plant PII & host-path canaries in a figure's companion .plotly.json sidecar
            plotly_path = ws / ".devharness-daemon" / "outputs" / "plt_volcano_fig.plotly.json"
            doc = json.loads(plotly_path.read_text(encoding="utf-8"))
            doc.setdefault("layout", {})["title"] = {
                "text": "Volcano DONOR_SECRET_99 MRN-99887766 /Users/secretuser/raw.h5ad"
            }
            plotly_path.write_text(json.dumps(doc), encoding="utf-8")

            client = _bootstrap_client(rt)
            orig = {"Origin": "http://127.0.0.1:8765"}

            # Studio branch create with from_run_id -> preserved in workflow_graph['backtracks']
            r_br = client.post(
                "/api/sessions/s_rich/branches",
                json={
                    "branch_id": "s_rich:sub_from_r2",
                    "title": "Fork from step2",
                    "from_run_id": "run_step2",
                    "reason": "Branch sensitivity check",
                },
                headers=orig,
            )
            assert r_br.status_code == 200
            rep = client.get("/api/sessions/s_rich/report").json()
            assert any(
                bt.get("new_branch_id") == "s_rich:sub_from_r2"
                and bt.get("from_run_id") == "run_step2"
                for bt in rep["workflow_graph"]["backtracks"]
            )

            # package.zip scrubs figures/*.plotly.json & report.html; SHA256SUMS stays exact
            r_pkg = client.get("/api/sessions/s_rich/package.zip")
            assert r_pkg.status_code == 200
            with zipfile.ZipFile(io.BytesIO(r_pkg.content)) as zf:
                plotly_txt = zf.read("figures/plt_volcano_fig.plotly.json").decode("utf-8")
                html_txt = zf.read("report.html").decode("utf-8")
                for canary in ("DONOR_SECRET_99", "MRN-99887766", "/Users/secretuser"):
                    assert canary not in plotly_txt
                    assert canary not in html_txt
                sums = json.loads(zf.read("SHA256SUMS.json"))["files"]
                for member, expected in sums.items():
                    assert sha256_bytes(zf.read(member)) == expected

            # Tampering source table -> 409 on /plotly & /plotly-spec,
            # and tampering research_findings.csv raises PermissionError in build_session_report
            (ws / ".devharness-daemon" / "outputs" / "de_results.csv").write_text(
                "tampered\n", encoding="utf-8"
            )
            assert (
                client.get("/api/sessions/s_rich/figures/plt_volcano_fig/plotly-spec").status_code
                == 409
            )
            assert (
                client.get("/api/sessions/s_rich/figures/plt_volcano_fig/plotly").status_code == 409
            )
            (ws / ".devharness-daemon" / "outputs" / "research_findings.csv").write_text(
                "tampered\n", encoding="utf-8"
            )
            with pytest.raises(PermissionError, match="SHA-256"):
                build_session_report(
                    policy=rt.policy,
                    ledger=rt.ledger,
                    dag=rt.dag,
                    ops=rt.ops,
                    session_id="s_rich",
                    read_only=True,
                    scrub_fn=lambda v: v,
                )
        finally:
            rt.close()
