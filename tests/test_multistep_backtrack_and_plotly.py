"""End-to-end tests for multistep transforms, branching/backtracking, Plotly, and literature."""

from __future__ import annotations

import hashlib
import json
import sqlite3
import tempfile
from pathlib import Path
from typing import Any

import anndata as ad
import httpx
import numpy as np
import pandas as pd
import pytest
import scipy.sparse as sp

from devharness.bio.viz.exporter import export_publication_figure
from devharness.bio.viz.plot_spec import ChartType, EpistemicPlotHeader, PlotSpecV2
from devharness.bio.viz.plotly_builder import (
    build_plotly_figure,
    synthesize_plotly_from_table,
    validate_plotly_figure,
)
from devharness.custody.canonical import parse_strict_json, sha256_file, sha256_json
from devharness.custody.ledger import CustodyLedger
from devharness.custody.policy import init_workspace_policy
from devharness.interfaces.mcp_diagnostics import scrub_sensitive_text
from devharness.interfaces.mcp_literature import search_public_literature
from devharness.interfaces.mcp_server import DevHarnessMcpController
from devharness.runtime.executor import ExecutionRequest, RuntimeExecutor, _canonical_plan_body


def _call_json(ctrl: DevHarnessMcpController, name: str, args: dict[str, Any]) -> dict[str, Any]:
    items = ctrl.call_tool(name, args)
    assert items, f"Empty tool response for {name}"
    first = items[0]
    assert hasattr(first, "text")
    parsed = parse_strict_json(first.text)
    assert isinstance(parsed, dict)
    return parsed


def _make_cohort_h5ad(
    path: Path,
    *,
    cohort_tag: str,
    condition: str,
    donor_prefix: str,
    seed: int,
) -> None:
    rng = np.random.default_rng(seed)
    n_donors = 4
    cells_per_donor = 10
    n_cells = n_donors * cells_per_donor
    genes = [f"GENE_{i:02d}" for i in range(28)] + ["mt-Nd1", "mt-Co1"]
    counts = rng.negative_binomial(1.2, 1.2 / 8.0, size=(n_cells, len(genes))).astype(np.int64)
    if condition == "stim":
        counts[:, :4] = rng.negative_binomial(2.0, 2.0 / 45.0, size=(n_cells, 4)).astype(np.int64)
    # Ensure realistic biological counts in at least a few cells
    counts[0, 0] = 250
    # Make last 2 cells high-mito + low-gene outliers for QC filtering
    counts[-2:, :] = 0
    counts[-2:, -2:] = 200
    donors = [f"{donor_prefix}_{i // cells_per_donor}" for i in range(n_cells)]
    cell_types = ["MN" if (i % 5) != 4 else "Glia" for i in range(n_cells)]
    obs = pd.DataFrame(
        {
            "donor_id": donors,
            "condition": [condition] * n_cells,
            "cell_type": cell_types,
            "source_tag": [cohort_tag] * n_cells,
        },
        index=[f"{cohort_tag}_c{i}" for i in range(n_cells)],
    )
    var = pd.DataFrame(
        {"gene_symbol": genes, "ensembl_id": [f"ENSMUSG{i:06d}" for i in range(len(genes))]},
        index=pd.Index(genes, name="gene"),
    )
    adata = ad.AnnData(
        X=sp.csr_matrix(counts.astype(np.float32)),
        obs=obs,
        var=var,
        layers={"counts": sp.csr_matrix(counts.astype(np.float32))},
    )
    adata.write_h5ad(path)


def test_multistep_tier1_transform_pseudobulk_de_and_sticky_count1() -> None:
    """Chain merge_cohorts -> qc_filter -> pseudobulk_aggregate -> bulk_de + COUNT-1 refusal."""
    with tempfile.TemporaryDirectory(prefix="dh_multistep_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        data_dir = ws / "inputs"
        data_dir.mkdir(parents=True, exist_ok=True)
        _make_cohort_h5ad(
            data_dir / "ctrl.h5ad",
            cohort_tag="E9",
            condition="ctrl",
            donor_prefix="D_CTRL",
            seed=101,
        )
        _make_cohort_h5ad(
            data_dir / "stim.h5ad",
            cohort_tag="E10",
            condition="stim",
            donor_prefix="D_STIM",
            seed=202,
        )

        ctrl = DevHarnessMcpController(ws)
        try:
            sid = "s_multi"
            assert _call_json(ctrl, "session_open", {"session_id": sid, "title": "Multi"})["ok"]

            a_ctrl = _call_json(
                ctrl,
                "intake_inspect",
                {"session_id": sid, "artifact_id": "in_ctrl", "path": "inputs/ctrl.h5ad"},
            )
            a_stim = _call_json(
                ctrl,
                "intake_inspect",
                {"session_id": sid, "artifact_id": "in_stim", "path": "inputs/stim.h5ad"},
            )
            assert a_ctrl["ok"] and a_ctrl["count_1_verified"] is True
            assert a_stim["ok"] and a_stim["count_1_verified"] is True

            # Step 1: merge_cohorts (count-preserving)
            r1 = _call_json(
                ctrl,
                "kernel_run",
                {
                    "session_id": sid,
                    "kernel_id": "dataset_transform",
                    "purpose": "exploratory",
                    "step_name": "merge_cohorts",
                    "parameters": {
                        "operation": "merge_cohorts",
                        "expressions": ["in_ctrl", "in_stim"],
                        "cohort_labels": ["E9", "E10"],
                        "cohort_column": "stage",
                    },
                },
            )
            assert r1["ok"], r1
            merged_id = str(r1["payload"]["transformed_dataset_id"])
            assert r1["payload"]["count_1_verified"] is True
            assert r1["payload"]["measurement_class"] == "raw_integer_counts"
            assert r1["payload"]["n_obs_after"] == 80

            # Step 2: qc_filter chaining from merged_id with parent_run_id
            r2 = _call_json(
                ctrl,
                "kernel_run",
                {
                    "session_id": sid,
                    "kernel_id": "dataset_transform",
                    "purpose": "exploratory",
                    "parent_run_id": str(r1["run_id"]),
                    "step_name": "qc_filter_mn",
                    "parameters": {
                        "operation": "qc_filter",
                        "expression": merged_id,
                        "min_genes": 5,
                        "max_pct_mito": 50.0,
                        "obs_in": {"cell_type": ["MN"]},
                        "group_column": "stage",
                    },
                },
            )
            assert r2["ok"], r2
            qc_id = str(r2["payload"]["transformed_dataset_id"])
            assert r2["payload"]["count_1_verified"] is True
            assert r2["payload"]["n_obs_after"] < r2["payload"]["n_obs_before"]

            # Verify DAG parent link from r2 -> r1
            chain = ctrl.dag.list_chain()
            r1_node = next(
                n
                for n in chain
                if n["kind"] == "run_completed" and n["payload"].get("run_id") == r1["run_id"]
            )
            r2_node = next(
                n
                for n in chain
                if n["kind"] == "run_completed" and n["payload"].get("run_id") == r2["run_id"]
            )
            assert r1_node["node_sha256"] in r2_node["parents"]

            # Step 3: pseudobulk_aggregate chaining from qc_id
            r3 = _call_json(
                ctrl,
                "kernel_run",
                {
                    "session_id": sid,
                    "kernel_id": "pseudobulk_aggregate",
                    "purpose": "exploratory",
                    "parent_run_id": str(r2["run_id"]),
                    "step_name": "donor_pseudobulk",
                    "parameters": {
                        "expression": qc_id,
                        "condition_column": "condition",
                        "unit_column": "donor_id",
                        "cell_type_column": "cell_type",
                        "min_cells_per_donor": 3,
                    },
                },
            )
            assert r3["ok"], r3
            pb_counts_id = str(r3["payload"]["pseudobulk_counts_id"])
            pb_meta_id = str(r3["payload"]["pseudobulk_metadata_id"])
            cell_counts_id = str(r3["payload"]["cell_counts_table_id"])
            assert r3["payload"]["count_1_verified"] is True
            assert r3["payload"]["donor_count"] == 8

            # design_audit directly on registered pseudobulk_metadata_id
            da = _call_json(
                ctrl,
                "design_audit",
                {
                    "session_id": sid,
                    "metadata_path": pb_meta_id,
                    "formula": "~ condition",
                    "target_column": "condition",
                    "unit_column": "donor_id",
                },
            )
            assert da["ok"] and da["answerability"]["answerable"] is True

            # Step 4: bulk_de directly on pseudobulk_counts_id + pseudobulk_metadata_id
            r4 = _call_json(
                ctrl,
                "kernel_run",
                {
                    "session_id": sid,
                    "kernel_id": "bulk_de",
                    "purpose": "exploratory",
                    "parent_run_id": str(r3["run_id"]),
                    "step_name": "pb_nb_de",
                    "parameters": {
                        "expression": pb_counts_id,
                        "metadata": pb_meta_id,
                        "formula": "~ condition",
                        "target_term": "condition",
                        "unit_column": "donor_id",
                    },
                },
            )
            assert r4["ok"], r4
            assert r4["payload"]["count_1_verified"] is True
            assert r4["payload"]["model"] == "negative_binomial_irls_lrt"
            assert cell_counts_id

            # Step 5: normalize_log1p permanently taints COUNT-1 ancestry
            r_norm = _call_json(
                ctrl,
                "kernel_run",
                {
                    "session_id": sid,
                    "kernel_id": "dataset_transform",
                    "purpose": "exploratory",
                    "parent_run_id": str(r2["run_id"]),
                    "step_name": "log1p_norm",
                    "parameters": {
                        "operation": "normalize_log1p",
                        "expression": qc_id,
                        "target_sum": 10000.0,
                    },
                },
            )
            assert r_norm["ok"], r_norm
            norm_id = str(r_norm["payload"]["transformed_dataset_id"])
            assert r_norm["payload"]["count_1_verified"] is False
            assert r_norm["payload"]["measurement_class"] == "continuous_normalized"

            r_bad_pb = _call_json(
                ctrl,
                "kernel_run",
                {
                    "session_id": sid,
                    "kernel_id": "pseudobulk_aggregate",
                    "purpose": "exploratory",
                    "parameters": {
                        "expression": norm_id,
                        "condition_column": "condition",
                        "unit_column": "donor_id",
                    },
                },
            )
            assert r_bad_pb["ok"] is False
            assert "COUNT-1" in str(r_bad_pb.get("error") or "")

            # Verify session_state exposes full lineage & dependency_edges
            st = _call_json(ctrl, "session_state", {"session_id": sid})
            assert st["ok"]
            lineage_pairs = {
                (e["parent_artifact_id"], e["child_artifact_id"]) for e in st["artifact_lineage"]
            }
            assert ("in_ctrl", merged_id) in lineage_pairs
            assert ("in_stim", merged_id) in lineage_pairs
            assert (merged_id, qc_id) in lineage_pairs
            assert (qc_id, pb_counts_id) in lineage_pairs
            assert (qc_id, norm_id) in lineage_pairs

            ok_chain, _, _ = ctrl.ledger.verify_chain()
            ok_dag, _ = ctrl.dag.verify_root()
            assert ok_chain is True and ok_dag is True
        finally:
            ctrl.close()


def test_countsplit_preserves_obs_var_and_chains_to_pseudobulk() -> None:
    """scrna_nb_countsplit preserves obs/var & COUNT-1 and chains directly into pseudobulk DE."""
    with tempfile.TemporaryDirectory(prefix="dh_cs_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        rng = np.random.default_rng(77)
        n_donors = 6
        cells_per = 12
        n_cells = n_donors * cells_per
        genes = [f"G{i:02d}" for i in range(15)]
        mat = rng.poisson(18.0, size=(n_cells, len(genes))).astype(np.int64)
        donors = [f"D{i // cells_per}" for i in range(n_cells)]
        conds = ["ctrl" if (i // cells_per) < 3 else "stim" for i in range(n_cells)]
        mat[np.array(conds) == "stim", :3] = rng.poisson(55.0, size=(n_cells // 2, 3)).astype(
            np.int64
        )
        h5_path = ws / "raw_sc.h5ad"
        ad.AnnData(
            X=sp.csr_matrix(mat.astype(np.float32)),
            obs=pd.DataFrame(
                {"donor_id": donors, "condition": conds, "cell_type": ["MN"] * n_cells},
                index=[f"cell_{i}" for i in range(n_cells)],
            ),
            var=pd.DataFrame({"symbol": genes}, index=pd.Index(genes)),
        ).write_h5ad(h5_path)

        ctrl = DevHarnessMcpController(ws)
        try:
            sid = "s_cs"
            _call_json(ctrl, "session_open", {"session_id": sid, "title": "CS"})
            _call_json(
                ctrl,
                "intake_inspect",
                {"session_id": sid, "artifact_id": "raw_sc", "path": "raw_sc.h5ad"},
            )
            r_cs = _call_json(
                ctrl,
                "kernel_run",
                {
                    "session_id": sid,
                    "kernel_id": "scrna_nb_countsplit",
                    "purpose": "exploratory",
                    "parameters": {
                        "expression": "raw_sc",
                        "fraction": 0.5,
                        "seed": 11,
                        "max_abs_cross_fold_corr": 0.5,
                    },
                },
            )
            assert r_cs["ok"], r_cs
            f1_id = str(r_cs["payload"]["fold_1_table_id"])
            f1_path, _ = ctrl.ops.resolve_artifact(f1_id, session_id=sid)
            f1_ad = ad.read_h5ad(f1_path)
            assert {"donor_id", "condition", "cell_type"}.issubset(set(f1_ad.obs.columns))
            assert "symbol" in f1_ad.var.columns

            r_pb = _call_json(
                ctrl,
                "kernel_run",
                {
                    "session_id": sid,
                    "kernel_id": "scrna_pseudobulk_dreamlet",
                    "purpose": "exploratory",
                    "parent_run_id": str(r_cs["run_id"]),
                    "parameters": {
                        "expression": f1_id,
                        "condition_column": "condition",
                        "numerator": "stim",
                        "denominator": "ctrl",
                        "unit_column": "donor_id",
                        "cell_type_column": "cell_type",
                        "target_cell_type": "MN",
                        "min_cells_per_donor": 5,
                    },
                },
            )
            assert r_pb["ok"], r_pb
            assert r_pb["payload"]["donor_count"] == 6
            ok_chain, _, _ = ctrl.ledger.verify_chain()
            assert ok_chain is True
        finally:
            ctrl.close()


def test_tier2_derived_staging_manifest_plotly_harvest_and_security() -> None:
    """Derived outputs stage cleanly with manifest.json; Plotly harvests validate & bind plots."""
    with tempfile.TemporaryDirectory(prefix="dh_t2_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        ctrl = DevHarnessMcpController(ws)
        try:
            sid = "s_t2"
            _call_json(ctrl, "session_open", {"session_id": sid, "title": "T2"})

            # Allowed managed derived subdirs vs blocked custody internals
            out_file = ws / ".devharness-daemon" / "outputs" / "derived_step1.csv"
            out_file.parent.mkdir(parents=True, exist_ok=True)
            out_file.write_text("stage,score\nE9,10.0\nE10,25.0\nE11,45.0\n", encoding="utf-8")
            t2_file = ws / ".devharness-daemon" / "tier2_outputs" / "run-prev" / "step2.csv"
            t2_file.parent.mkdir(parents=True, exist_ok=True)
            t2_file.write_text("a,b\n1,2\n", encoding="utf-8")
            up_s1 = ws / ".devharness-daemon" / "studio_uploads" / sid / "u.csv"
            up_s1.parent.mkdir(parents=True, exist_ok=True)
            up_s1.write_text("x,y\n1,2\n", encoding="utf-8")

            assert (
                ctrl.executor._resolve_workspace_artifact_src(
                    ".devharness-daemon/outputs/derived_step1.csv", "a1", session_id=sid
                )
                == out_file.resolve()
            )
            assert (
                ctrl.executor._resolve_workspace_artifact_src(
                    ".devharness-daemon/tier2_outputs/run-prev/step2.csv", "a2", session_id=sid
                )
                == t2_file.resolve()
            )
            assert (
                ctrl.executor._resolve_workspace_artifact_src(
                    f".devharness-daemon/studio_uploads/{sid}/u.csv", "a3", session_id=sid
                )
                == up_s1.resolve()
            )

            for blocked in (
                ".devharness-daemon/devharness.sqlite3",
                ".devharness-daemon/mode.lock",
                ".devharness-daemon/dag/root.sha256",
                ".devharness-daemon/studio_uploads/other_session/u.csv",
                ".DEVHARNESS-DAEMON/outputs/derived_step1.csv",
                ".devharness-daemon/outputs/.devharness-policy.json",
                ".devharness-policy.json",
                ".devharness-trust/signers.json",
            ):
                with pytest.raises(PermissionError, match="Managed custody"):
                    ctrl.executor._resolve_workspace_artifact_src(blocked, "bad", session_id=sid)

            # Register derived_step1.csv and verify _stage_oci_inputs + manifest.json
            def produce_step1() -> dict[str, Any]:
                digest = ctrl.ops.register_derived_artifact(
                    artifact_id="der_step1",
                    session_id=sid,
                    path=out_file,
                    fmt="csv",
                    source_lane="tier1_curated",
                    metadata={"n_rows": 3},
                )
                # A deferred registration has no row until commit. An eager
                # registration is present but cannot be consumed before its producer.
                with ctrl.ops.ledger.transaction() as conn:
                    registered = conn.execute(
                        "SELECT 1 FROM artifacts WHERE artifact_id=?", ("der_step1",)
                    ).fetchone()
                with pytest.raises((KeyError, PermissionError)) as refused:
                    ctrl.ops.resolve_artifact("der_step1", session_id=sid)
                if registered is None:
                    assert isinstance(
                        refused.value, KeyError
                    ) and "Unknown table_id or artifact_id" in str(refused.value)
                else:
                    assert isinstance(
                        refused.value, PermissionError
                    ) and "committed L1 producer" in str(refused.value)
                with pytest.raises(PermissionError, match="not visible"):
                    ctrl.executor._fetch_staged_artifact_rows(sid, ("der_step1",))
                return {"table_id": "der_step1", "table_sha256": digest}

            producer = RuntimeExecutor(
                workspace=ws,
                ledger=ctrl.ledger,
                dag=ctrl.dag,
                policy=ctrl.policy,
                tier1_handlers={"matrix_audit": produce_step1},
            )
            step1 = producer.execute_tier1(
                ExecutionRequest(
                    session_id=sid,
                    branch_id=f"{sid}:main",
                    execution_lane="tier1_curated",
                    kernel_id="matrix_audit",
                    purpose="exploratory",
                    step_name="synthetic_step1",
                )
            )
            assert step1.status == "completed" and step1.evidence_tier == "L1", step1.error
            assert ctrl.ops.resolve_artifact("der_step1", session_id=sid)[0] == out_file
            with tempfile.TemporaryDirectory(prefix="dh_stage_") as st_dir:
                st_path = Path(st_dir)
                staged = ctrl.executor._stage_oci_inputs(st_path, sid, ("der_step1",))
                assert staged == ["der_step1.csv"]
                manifest = parse_strict_json((st_path / "manifest.json").read_bytes())
                assert manifest["session_id"] == sid
                assert len(manifest["inputs"]) == 1
                assert manifest["inputs"][0]["artifact_id"] == "der_step1"
                assert manifest["inputs"][0]["sha256"] == step1.payload["table_sha256"]
                assert manifest["inputs"][0]["staged_path"] == "/inputs/data/der_step1.csv"

            # Harvest CSV + valid Plotly JSON, verify server L1 banner & plot_render receipt binding
            with tempfile.TemporaryDirectory(prefix="dh_harv_") as h_dir:
                hp = Path(h_dir)
                (hp / "prog.csv").write_text(
                    "stage,program,detected_percent\nE9,Cholinergic,15.0\nE11,Cholinergic,62.8\n",
                    encoding="utf-8",
                )
                (hp / "trend.plotly.json").write_text(
                    json.dumps(
                        {
                            "data": [
                                {"type": "scatter", "mode": "lines", "x": [1, 2], "y": [3, 4]}
                            ],
                            "layout": {"title": {"text": "Exploratory Trend"}},
                        }
                    ),
                    encoding="utf-8",
                )
                run_id = "run-t2test0001"
                harvested = ctrl.executor._register_harvested_outputs(
                    run_id=run_id,
                    session_id=sid,
                    harvest_dir=hp,
                    input_artifact_ids=("der_step1",),
                    branch_id=f"{sid}:main",
                )
                by_name = {h["filename"]: h for h in harvested}
                assert by_name["prog.csv"]["format"] == "csv"
                assert by_name["trend.plotly.json"]["format"] == "plotly_json"
                assert by_name["trend.plotly.json"]["measurement_class"] == "plot_spec"

                # Staged bytes alone cannot substitute for a committed producer.
                with pytest.raises(PermissionError, match="v2_prospective_authority_retired"):
                    ctrl.ops.resolve_artifact(
                        by_name["trend.plotly.json"]["artifact_id"], session_id=sid
                    )

                # Record run with harvested_outputs and verify plot_render binds to run_id!
                req = ExecutionRequest(
                    session_id=sid,
                    branch_id=f"{sid}:main",
                    execution_lane="tier2_exploratory",
                    kernel_id="exploratory_python",
                    purpose="exploratory",
                    input_artifact_ids=("der_step1",),
                    parent_run_id=step1.run_id,
                    inline_code="print('ok')",
                    language="python",
                )
                plan_id = "plan-t2test0001"
                plan = _canonical_plan_body(req, plan_id=plan_id)
                assert req.inline_code is not None
                plan["code_sha256"] = hashlib.sha256(req.inline_code.encode()).hexdigest()

                def record(digest: str) -> str:
                    return ctrl.executor._record_run(
                        request=req,
                        run_id=run_id,
                        plan_id=plan_id,
                        plan_sha256=digest,
                        auto_plan_body=plan,
                        calibration_status="uncalibrated_L1",
                        status="completed",
                        backend="oci:docker",
                        evidence_tier="L1",
                        payload={"harvested_outputs": harvested},
                        error=None,
                    ).status

                with pytest.raises(PermissionError, match="Invalid automatic plan"):
                    record(sha256_file(out_file))
                assert record(sha256_json(plan)) == "completed"
                # Check stamped L1 banner on harvested Plotly JSON
                pl_path, _ = ctrl.ops.resolve_artifact(
                    by_name["trend.plotly.json"]["artifact_id"], session_id=sid
                )
                stamped_fig = parse_strict_json(pl_path.read_bytes())
                assert "clinical_release_allowed=false" in stamped_fig["layout"]["title"]["text"]
                assert stamped_fig["layout"]["meta"]["evidence_level"] == "L1"

                pr = _call_json(
                    ctrl,
                    "plot_render",
                    {
                        "session_id": sid,
                        "chart_type": "line",
                        "title": "Program Trend",
                        "table_id": by_name["prog.csv"]["artifact_id"],
                        "run_id": run_id,
                        "x_field": "stage",
                        "y_field": "detected_percent",
                        "group_field": "program",
                    },
                )
                assert pr["ok"], pr
                assert pr["interactive_plotly"] is True
                assert pr["plotly_sha256"]

            # Reject unsafe XSS Plotly spec during harvest
            with tempfile.TemporaryDirectory(prefix="dh_harv_bad_") as h_bad:
                hp_bad = Path(h_bad)
                (hp_bad / "evil.plotly.json").write_text(
                    json.dumps(
                        {
                            "data": [
                                {
                                    "type": "scatter",
                                    "x": [1],
                                    "y": [2],
                                    "hovertemplate": "<script>alert(1)</script>",
                                }
                            ],
                            "layout": {"title": {"text": "Bad"}},
                        }
                    ),
                    encoding="utf-8",
                )
                with pytest.raises(ValueError, match="Invalid harvested Plotly"):
                    ctrl.executor._register_harvested_outputs(
                        run_id="run-t2bad0001",
                        session_id=sid,
                        harvest_dir=hp_bad,
                    )
        finally:
            ctrl.close()


def test_branch_manage_backtrack_retire_and_legacy_trigger_compat() -> None:
    """branch_manage supports create/backtrack/retire/list + retired branches refuse new runs."""
    with tempfile.TemporaryDirectory(prefix="dh_br_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        csv_path = ws / "counts.csv"
        pd.DataFrame({"gene": ["G1", "G2"], "S1": [10, 20], "S2": [15, 25]}).to_csv(
            csv_path, index=False
        )
        ctrl = DevHarnessMcpController(ws)
        try:
            sid = "s_br"
            _call_json(ctrl, "session_open", {"session_id": sid, "title": "Branching"})
            _call_json(
                ctrl,
                "intake_inspect",
                {"session_id": sid, "artifact_id": "in_cnt", "path": "counts.csv"},
            )
            _call_json(
                ctrl,
                "aim_propose",
                {
                    "session_id": sid,
                    "aim_id": "aim_1",
                    "kind": "de",
                    "question": "Does treatment alter expression?",
                    "estimand": "log2FC",
                    "claim_type": "differential_expression",
                    "parent_artifact_ids": ["in_cnt"],
                },
            )
            _call_json(
                ctrl,
                "aim_transition",
                {"session_id": sid, "aim_id": "aim_1", "target_state": "E1"},
            )
            _call_json(
                ctrl,
                "aim_transition",
                {"session_id": sid, "aim_id": "aim_1", "target_state": "E2"},
            )
            r1 = _call_json(
                ctrl,
                "kernel_run",
                {
                    "session_id": sid,
                    "kernel_id": "matrix_audit",
                    "purpose": "exploratory",
                    "step_name": "audit_main",
                    "parameters": {"expression": "in_cnt"},
                },
            )
            assert r1["ok"]

            # Backtrack from s_br:main -> s_br:qc_clean, retiring main and invalidating aim_1
            bt = _call_json(
                ctrl,
                "branch_manage",
                {
                    "session_id": sid,
                    "action": "backtrack",
                    "branch_id": f"{sid}:qc_clean",
                    "parent_branch_id": f"{sid}:main",
                    "title": "QC-cleaned subset",
                    "reason": "Batch confounding detected on unfiltered cohort",
                    "from_run_id": str(r1["run_id"]),
                    "from_artifact_ids": ["in_cnt"],
                    "retire_source": True,
                    "invalidate_aim_ids": ["aim_1"],
                },
            )
            assert bt["ok"], bt
            assert bt["branch"]["status"] == "active"
            assert bt["retired_source"]["status"] == "retired"
            assert any(item["id"] == "aim_1" for item in bt["invalidation_impact"])

            # Retired branch refuses new runs; active child branch succeeds
            r_blocked = _call_json(
                ctrl,
                "kernel_run",
                {
                    "session_id": sid,
                    "branch_id": f"{sid}:main",
                    "kernel_id": "matrix_audit",
                    "purpose": "exploratory",
                    "parameters": {"expression": "in_cnt"},
                },
            )
            assert r_blocked["ok"] is False

            r_child = _call_json(
                ctrl,
                "kernel_run",
                {
                    "session_id": sid,
                    "branch_id": f"{sid}:qc_clean",
                    "parent_run_id": str(r1["run_id"]),
                    "step_name": "audit_alt",
                    "kernel_id": "matrix_audit",
                    "purpose": "exploratory",
                    "parameters": {"expression": "in_cnt"},
                },
            )
            assert r_child["ok"], r_child

            # Verify DAG contains branch_backtrack node chained to r1's DAG node
            chain = ctrl.dag.list_chain()
            bt_nodes = [n for n in chain if n["kind"] == "branch_backtrack"]
            assert len(bt_nodes) == 1
            assert len(bt_nodes[0]["parents"]) == 1

            # Verify aim_1 reverted from E2 -> E1
            st = _call_json(ctrl, "session_state", {"session_id": sid})
            aim1 = next(a for a in st["aims"] if a["aim_id"] == "aim_1")
            assert aim1["epistemic_state"] == "E1"
            assert aim1["disposition"] == "invalidated"
            assert len(st["branches"]) == 2

            ok_chain, _, _ = ctrl.ledger.verify_chain()
            ok_dag, _ = ctrl.dag.verify_root()
            assert ok_chain is True and ok_dag is True
        finally:
            ctrl.close()

    # Legacy DB with old branches_no_update trigger verifies cleanly in read_only mode
    # and upgrades smoothly when opened writable
    with tempfile.TemporaryDirectory(prefix="dh_leg_trig_") as tmpdir:
        db = Path(tmpdir).resolve() / "legacy.sqlite3"
        led = CustodyLedger(db)
        led.create_session(session_id="s_leg", title="Legacy", workspace_mode="public_only")
        conn = sqlite3.connect(db)
        try:
            with conn:
                conn.execute("DROP TRIGGER branches_monotonic_status")
                conn.execute(
                    "CREATE TRIGGER branches_no_update BEFORE UPDATE ON branches "
                    "BEGIN SELECT RAISE(ABORT, 'append-only ledger'); END"
                )
        finally:
            conn.close()
        ro = CustodyLedger(db, read_only=True)
        ok_ro, _, _ = ro.verify_chain()
        assert ok_ro is True

        rw = CustodyLedger(db, read_only=False)
        ok_rw, _, _ = rw.verify_chain()
        assert ok_rw is True
        rw.retire_branch(session_id="s_leg", branch_id="s_leg:main", reason="upgraded")
        assert rw.verify_chain()[0] is True


def test_plotly_pipeline_all_13_charts_validation_and_table_synthesis() -> None:
    """All 13 ChartTypes build validated Plotly specs + PNGs; XSS/NaN rejected; synthesis works."""
    header = EpistemicPlotHeader(
        evidence_level="L1",
        epistemic_status="exploratory",
        biological_unit_count=8,
        observation_count=12,
        tested_universe_size=12,
    )
    chart_frames: dict[ChartType, tuple[pd.DataFrame, dict[str, Any]]] = {
        "volcano": (
            pd.DataFrame(
                {
                    "feature_id": ["Chat", "Isl1", "Mnx1", "Sox2"],
                    "effect": [2.4, 1.8, -1.5, 0.2],
                    "p_value": [1e-6, 1e-4, 2e-3, 0.5],
                    "q_value": [4e-6, 2e-4, 4e-3, 0.5],
                }
            ),
            {},
        ),
        "ma": (
            pd.DataFrame(
                {
                    "feature_id": ["Chat", "Isl1", "Mnx1"],
                    "mean_expr": [10.0, 25.0, 50.0],
                    "effect": [2.0, -1.2, 0.1],
                    "q_value": [0.001, 0.02, 0.6],
                }
            ),
            {},
        ),
        "violin_kde": (
            pd.DataFrame(
                {
                    "group": ["E9"] * 12 + ["E11"] * 12,
                    "value": np.concatenate([np.linspace(1.0, 4.0, 12), np.linspace(3.0, 7.0, 12)]),
                }
            ),
            {"group_field": "group", "y_field": "value"},
        ),
        "umap_scatter": (
            pd.DataFrame(
                {
                    "umap_1": [0.1, 1.2, 2.3],
                    "umap_2": [1.0, 0.4, -0.5],
                    "cell_type": ["A", "B", "A"],
                }
            ),
            {"x_field": "umap_1", "y_field": "umap_2", "group_field": "cell_type"},
        ),
        "spatial_scatter": (
            pd.DataFrame({"x": [0.0, 1.0, 2.0], "y": [0.0, 1.5, 0.5], "value": [1.2, 3.4, 2.1]}),
            {"x_field": "x", "y_field": "y", "color_field": "value"},
        ),
        "dotplot": (
            pd.DataFrame(
                {
                    "feature_id": ["Chat", "Chat", "Isl1", "Isl1"],
                    "group": ["E9", "E11", "E9", "E11"],
                    "pct_expressed": [15.0, 62.0, 40.0, 78.0],
                    "mean_expr": [0.5, 2.3, 1.1, 2.9],
                }
            ),
            {"group_field": "group", "feature_field": "feature_id"},
        ),
        "heatmap": (
            pd.DataFrame(
                {
                    "feature_id": ["Chat", "Isl1", "Mnx1"],
                    "E9": [15.0, 40.0, 35.0],
                    "E10": [38.0, 55.0, 48.0],
                    "E11": [62.8, 78.0, 65.0],
                }
            ),
            {"feature_field": "feature_id"},
        ),
        "forest_ci": (
            pd.DataFrame(
                {
                    "feature_id": ["Chat", "Isl1"],
                    "effect": [1.5, -0.8],
                    "ci_low": [0.9, -1.4],
                    "ci_high": [2.1, -0.2],
                }
            ),
            {},
        ),
        "line": (
            pd.DataFrame(
                {
                    "stage": ["E10", "E9", "E11", "E10", "E9", "E11"],
                    "program": ["Cholinergic"] * 3 + ["Progenitor"] * 3,
                    "detected_percent": [38.0, 15.0, 62.8, 45.0, 72.0, 19.0],
                }
            ),
            {"x_field": "stage", "y_field": "detected_percent", "group_field": "program"},
        ),
        "bar": (
            pd.DataFrame({"stage": ["E10", "E9", "E11"], "n_cells": [500, 300, 900]}),
            {"x_field": "stage", "y_field": "n_cells"},
        ),
        "grouped_bar": (
            pd.DataFrame(
                {
                    "contrast": ["E9->E11 Cholinergic", "E9->E11 Progenitor"],
                    "crude_pp": [47.8, -53.0],
                    "matched_neuroblast_pp": [31.2, -24.5],
                }
            ),
            {"x_field": "contrast"},
        ),
        "scatter": (
            pd.DataFrame({"depth": [1000.0, 2000.0, 3000.0], "genes": [400.0, 800.0, 1100.0]}),
            {"x_field": "depth", "y_field": "genes"},
        ),
        "box": (
            pd.DataFrame({"stage": ["E9", "E9", "E11", "E11"], "score": [1.0, 2.0, 4.0, 5.5]}),
            {"group_field": "stage", "y_field": "score"},
        ),
    }
    assert len(chart_frames) == 13

    with tempfile.TemporaryDirectory(prefix="dh_viz13_") as tmpdir:
        tp = Path(tmpdir)
        for ct, (df, extra) in chart_frames.items():
            csv_f = tp / f"{ct}.csv"
            df.to_csv(csv_f, index=False)
            spec = PlotSpecV2(
                plot_id=f"plt_{ct}",
                chart_type=ct,
                title=f"Test {ct}",
                data_artifact_sha256=sha256_file(csv_f),
                epistemic_header=header,
                **extra,
            )
            fig_light = build_plotly_figure(spec, df, theme="light")
            fig_dark = build_plotly_figure(spec, df, theme="dark")
            assert fig_light["clinical_release_allowed"] is False
            assert fig_dark["layout"]["paper_bgcolor"] == "#111827"
            assert fig_light["layout"]["legend"]["y"] >= 1.0
            if ct == "heatmap":
                assert fig_light["data"][0]["zsmooth"] is False
                assert fig_light["data"][0]["xgap"] == 1
                assert fig_light["data"][0]["ygap"] == 1
            if ct == "line":
                assert fig_light["layout"]["xaxis"]["categoryarray"] == ["E9", "E10", "E11"]

            exp = export_publication_figure(
                spec, output_path=tp / f"{ct}.png", fmt="png", data=csv_f, dpi=100
            )
            assert Path(exp["plotly_path"]).exists()
            assert exp["plotly_sha256"]

    # Security validation checks
    with pytest.raises(ValueError, match="hovertemplate|unsafe"):
        validate_plotly_figure(
            {
                "data": [
                    {"type": "scatter", "x": [1], "y": [2], "hovertemplate": "<img onerror=x>"}
                ],
                "layout": {},
            }
        )
    with pytest.raises(ValueError, match="Disallowed Plotly trace type"):
        validate_plotly_figure({"data": [{"type": "sankey"}], "layout": {}})
    with pytest.raises(ValueError, match="Nonfinite|Non-finite"):
        validate_plotly_figure(
            {"data": [{"type": "scatter", "x": [1.0], "y": [float("nan")]}], "layout": {}}
        )

    # synthesize_plotly_from_table upgrades stage-progression & contrast tables naturally
    stage_df = pd.DataFrame(
        {
            "stage": ["E11", "E9", "E10", "E11", "E9", "E10"],
            "program": ["Cholinergic"] * 3 + ["Progenitor"] * 3,
            "detected_percent": [62.8, 15.0, 38.0, 19.0, 72.0, 45.0],
        }
    )
    syn_line = synthesize_plotly_from_table(stage_df, title="Program Detection (%)")
    assert syn_line["data"][0]["type"] == "scatter"
    assert syn_line["layout"]["xaxis"]["categoryarray"] == ["E9", "E10", "E11"]

    contrast_df = pd.DataFrame(
        {
            "contrast": ["E9->E11 Cholinergic", "E9->E11 Progenitor"],
            "crude_pp": [47.8, -53.0],
            "matched_neuroblast_pp": [31.2, -24.5],
        }
    )
    syn_bar = synthesize_plotly_from_table(contrast_df, title="Matched Contrast")
    assert syn_bar["data"][0]["type"] == "bar"
    assert len(syn_bar["data"]) == 2


def test_diagnostics_virtual_mounts_and_literature_enrichment_fallback() -> None:
    """scrub_sensitive_text preserves API/OCI virtual mounts; literature enriches & falls back."""
    raw = (
        'GET /api/sessions/s1/report -> INPUT = Path("/inputs/data/art_1.h5ad"); '
        'OUT = Path("/outputs/results.csv"); '
        'LEAK1 = "/Users/alice/private/raw.h5ad"; '
        'LEAK2 = "/inputs/../etc/passwd"; '
        'DONOR = "DONOR_SECRET_999"; ' + ("x" * 500)
    )
    scrubbed = scrub_sensitive_text(
        raw,
        private_identifiers=["DONOR_SECRET_999"],
        max_length=None,
        preserve_api_routes=True,
    )
    assert len(scrubbed) > 500
    assert "/api/sessions/s1/report" in scrubbed
    assert "/inputs/data/art_1.h5ad" in scrubbed
    assert "/outputs/results.csv" in scrubbed
    assert "alice" not in scrubbed
    assert "/Users/" not in scrubbed
    assert "passwd" not in scrubbed
    assert "DONOR_SECRET_999" not in scrubbed

    # Literature enrichment + automatic europepmc -> openalex timeout fallback
    calls: list[str] = []

    def _mock_http(url: str, timeout: float) -> tuple[int, bytes]:
        calls.append(url)
        assert timeout >= 20.0
        if "ebi.ac.uk" in url:
            raise httpx.ReadTimeout("simulated Europe PMC timeout")
        payload = {
            "results": [
                {
                    "id": "https://openalex.org/W123",
                    "title": "Single-cell spinal cord motor neuron atlas",
                    "doi": "https://doi.org/10.1242/dev.173807",
                    "publication_year": 2019,
                    "authorships": [
                        {"author": {"display_name": "Julien Delile"}},
                        {"author": {"display_name": "Teresa Rayon"}},
                    ],
                    "primary_location": {"source": {"display_name": "Development"}},
                }
            ]
        }
        return 200, json.dumps(payload).encode("utf-8")

    lit = search_public_literature(
        query="mouse motor neuron single cell E9.5 E11.5",
        workspace_mode="public_only",
        provider="europepmc",
        http_get=_mock_http,
    )
    assert len(calls) == 2
    assert lit["provider"] == "openalex"
    assert lit["fallback_from"] == "europepmc"
    assert lit["results"][0]["authors"] == "Julien Delile, Teresa Rayon"
    assert lit["results"][0]["journal"] == "Development"
    assert lit["results"][0]["url"] == "https://doi.org/10.1242/dev.173807"


def test_g3_retired_branch_blocks_critic_seal_plot_l3_and_tier1_inputs_plus_pq() -> None:
    """Verify G3 retired-branch blocks on critic/E6/L3/plots/Tier1 and .pq bulk_de."""
    from devharness.custody.trust import (
        TrustedSigner,
        add_trusted_signer,
        build_approval_payload,
        generate_ed25519_keypair,
        sign_approval,
    )

    with tempfile.TemporaryDirectory(prefix="dh_g3_blocks_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        rng = np.random.default_rng(7)
        n_genes, n_samples = 16, 6
        counts = rng.negative_binomial(12.0, 12.0 / 90.0, size=(n_genes, n_samples))
        df_cnt = pd.DataFrame(counts, columns=[f"S{i}" for i in range(n_samples)])
        df_cnt.insert(0, "feature_id", [f"G{i:03d}" for i in range(n_genes)])
        df_cnt.to_parquet(ws / "counts.pq", index=False)
        pd.DataFrame(
            {
                "sample_id": df_cnt.columns[1:],
                "donor_id": [f"D{i}" for i in range(n_samples)],
                "arm": ["ctrl"] * 3 + ["stim"] * 3,
                "batch": ["B1", "B2"] * 3,
            }
        ).to_csv(ws / "meta.csv", index=False)

        # Signers for E5 dual approval
        k_a_priv, k_a_pub = generate_ed25519_keypair()
        k_r_priv, k_r_pub = generate_ed25519_keypair()
        s_a = TrustedSigner(key_id="ka", subject_id="alice", role="author", public_key_pem=k_a_pub)
        s_r = TrustedSigner(key_id="kr", subject_id="bob", role="reviewer", public_key_pem=k_r_pub)
        add_trusted_signer(ws, s_a)
        add_trusted_signer(ws, s_r)

        ctrl = DevHarnessMcpController(ws)
        try:
            sid = "s_g3"
            _call_json(ctrl, "session_open", {"session_id": sid, "title": "G3 Gates"})
            # 1) .pq counts file succeeds in bulk_de (not misrouted to ChunkedExpressionStore)
            assert _call_json(
                ctrl,
                "intake_inspect",
                {"session_id": sid, "artifact_id": "in_pq", "path": "counts.pq"},
            )["ok"]
            assert _call_json(
                ctrl,
                "intake_inspect",
                {"session_id": sid, "artifact_id": "in_meta", "path": "meta.csv"},
            )["ok"]

            # Create checkpoint run r_cp on main, then post-checkpoint run r_post on main
            assert _call_json(
                ctrl,
                "aim_propose",
                {
                    "session_id": sid,
                    "aim_id": "aim_main",
                    "kind": "bulk_de",
                    "question": "Main DE?",
                    "estimand": "log2FC",
                    "claim_type": "differential_expression",
                    "parent_artifact_ids": ["in_pq"],
                },
            )["ok"]
            _call_json(
                ctrl,
                "aim_transition",
                {"session_id": sid, "aim_id": "aim_main", "target_state": "E1"},
            )
            _call_json(
                ctrl,
                "aim_transition",
                {"session_id": sid, "aim_id": "aim_main", "target_state": "E2"},
            )

            r_cp = _call_json(
                ctrl,
                "kernel_run",
                {
                    "session_id": sid,
                    "aim_id": "aim_main",
                    "kernel_id": "matrix_audit",
                    "purpose": "exploratory",
                    "parameters": {"expression": "in_pq"},
                },
            )
            assert r_cp["ok"]

            assert _call_json(
                ctrl,
                "aim_transition",
                {
                    "session_id": sid,
                    "aim_id": "aim_main",
                    "target_state": "E3",
                    "run_id": r_cp["run_id"],
                },
            )["ok"]

            # Confirmatory run on main with .pq input
            p_main = _call_json(
                ctrl,
                "plan_freeze",
                {
                    "session_id": sid,
                    "aim_id": "aim_main",
                    "kernel_id": "bulk_de",
                    "purpose": "confirmatory",
                    "operator_acknowledged_l1": True,
                    "design_regime": "two_arm_independent_counts",
                    "parameters": {
                        "expression": "in_pq",
                        "metadata": "in_meta",
                        "formula": "~ arm + batch",
                        "target_term": "arm",
                        "unit_column": "donor_id",
                    },
                },
            )
            assert p_main["ok"]
            assert p_main["calibration_status"] == "operator_acknowledged_L1"
            rev = int(p_main["session_revision"])
            app_a = sign_approval(
                build_approval_payload(
                    plan_sha256=p_main["plan_sha256"],
                    plan_id=p_main["plan_id"],
                    session_id=sid,
                    revision=rev,
                    signer=s_a,
                ),
                k_a_priv,
            ).model_dump(mode="json")
            app_r = sign_approval(
                build_approval_payload(
                    plan_sha256=p_main["plan_sha256"],
                    plan_id=p_main["plan_id"],
                    session_id=sid,
                    revision=rev,
                    signer=s_r,
                ),
                k_r_priv,
            ).model_dump(mode="json")
            assert _call_json(
                ctrl,
                "aim_transition",
                {
                    "session_id": sid,
                    "aim_id": "aim_main",
                    "target_state": "E5",
                    "plan_id": p_main["plan_id"],
                    "approvals": [app_a, app_r],
                },
            )["ok"]
            r_post = _call_json(
                ctrl,
                "kernel_run",
                {
                    "session_id": sid,
                    "aim_id": "aim_main",
                    "plan_id": p_main["plan_id"],
                    "kernel_id": "bulk_de",
                    "purpose": "confirmatory",
                    "operator_acknowledged_l1": True,
                    "parameters": {
                        "expression": "in_pq",
                        "metadata": "in_meta",
                        "formula": "~ arm + batch",
                        "target_term": "arm",
                        "unit_column": "donor_id",
                    },
                },
            )
            assert r_post["ok"], r_post
            assert r_post["calibration_status"] == "operator_acknowledged_L1"
            assert r_post["evidence_tier"] == "L1"
            post_tid = str(r_post["payload"]["table_id"])

            # Review r_post at L1 -> verify run -> critic_review & artifact -> critic_review edges
            denied = _call_json(
                ctrl,
                "critic_review",
                {
                    "session_id": sid,
                    "aim_id": "aim_main",
                    "run_id": r_post["run_id"],
                    "claim_type": "differential_expression",
                    "requested_tier": "L2",
                },
            )
            assert denied["verdict"] == "VETO" and denied["claim_tier"] == "none"
            rev_post = _call_json(
                ctrl,
                "critic_review",
                {
                    "session_id": sid,
                    "aim_id": "aim_main",
                    "run_id": r_post["run_id"],
                    "claim_type": "differential_expression",
                    "requested_tier": "L1",
                },
            )
            assert rev_post["ok"] and rev_post["verdict"] == "PASS"
            edges = ctrl.ledger.list_dependency_edges(sid)
            assert any(
                e["source_kind"] == "run"
                and e["source_id"] == r_post["run_id"]
                and e["target_kind"] == "critic_review"
                and e["target_id"] == rev_post["review_id"]
                for e in edges
            )
            assert any(
                e["source_kind"] == "artifact"
                and e["source_id"] == post_tid
                and e["target_kind"] == "critic_review"
                and e["target_id"] == rev_post["review_id"]
                for e in edges
            )

            # Seal aim_main at E6 before retiring main
            seal = _call_json(
                ctrl,
                "aim_transition",
                {
                    "session_id": sid,
                    "aim_id": "aim_main",
                    "target_state": "E6",
                    "run_id": r_post["run_id"],
                    "review_id": rev_post["review_id"],
                    "requested_tier": "L1",
                },
            )
            assert seal["ok"] and seal["claim_tier"] == "L1"

            # A current L1 plot remains usable before its run is withdrawn.
            t_path = ctrl.ops.resolve_table(post_tid, session_id=sid)
            hdr = ctrl.ops.derive_plot_epistemic_header(
                session_id=sid,
                aim_id="aim_main",
                run_id=r_post["run_id"],
                df=pd.read_parquet(t_path),
                artifact_id=post_tid,
                artifact_sha256=sha256_file(t_path),
            )
            assert hdr.evidence_level == "L1"
            assert hdr.epistemic_status == "exploratory"

            original_digest = sha256_file(t_path)
            # Backtrack at r_cp retiring main -> s_g3:b_clean
            bt = _call_json(
                ctrl,
                "branch_manage",
                {
                    "session_id": sid,
                    "action": "backtrack",
                    "branch_id": f"{sid}:b_clean",
                    "parent_branch_id": f"{sid}:main",
                    "title": "Clean branch",
                    "reason": "Retire main after checkpoint",
                    "from_run_id": r_cp["run_id"],
                    "retire_source": True,
                },
            )
            assert bt["ok"]

            # The historical plot survives. Reissuing it would use withdrawn evidence.
            with ctrl.ledger.transaction() as conn:
                rrow = conn.execute(
                    "SELECT stale FROM critic_reviews WHERE review_id = ?",
                    (rev_post["review_id"],),
                ).fetchone()
                assert int(rrow["stale"]) == 1
            assert sha256_file(t_path) == original_digest
            with pytest.raises(PermissionError, match="compute_evidence_withdrawn"):
                ctrl.ops.resolve_table(post_tid, session_id=sid)
            with pytest.raises(PermissionError, match="compute_evidence_withdrawn"):
                ctrl.ops.derive_plot_epistemic_header(
                    session_id=sid,
                    aim_id="aim_main",
                    run_id=r_post["run_id"],
                    df=pd.read_parquet(t_path),
                    artifact_id=post_tid,
                    artifact_sha256=original_digest,
                )

            # Retired-branch aim_propose is blocked
            assert not _call_json(
                ctrl,
                "aim_propose",
                {
                    "session_id": sid,
                    "branch_id": f"{sid}:main",
                    "aim_id": "aim_ret",
                    "kind": "bulk_de",
                    "question": "Q",
                    "estimand": "log2FC",
                    "claim_type": "differential_expression",
                },
            )["ok"]

            # Retired-branch critic_review is blocked, while E_ABSTAIN on retired aim works
            assert not _call_json(
                ctrl,
                "critic_review",
                {
                    "session_id": sid,
                    "aim_id": "aim_main",
                    "run_id": r_post["run_id"],
                    "claim_type": "differential_expression",
                    "requested_tier": "L1",
                },
            )["ok"]
            assert _call_json(
                ctrl,
                "aim_transition",
                {
                    "session_id": sid,
                    "aim_id": "aim_main",
                    "target_state": "E_ABSTAIN",
                    "reason": "Retired branch abstention",
                },
            )["ok"]

            # Tier 1 run on active child branch cannot consume retired-tail post_tid via parameters,
            # while intake in_pq remains usable
            bad_t1 = _call_json(
                ctrl,
                "kernel_run",
                {
                    "session_id": sid,
                    "branch_id": f"{sid}:b_clean",
                    "kernel_id": "pathways_ulm",
                    "purpose": "exploratory",
                    "parameters": {"de_table": post_tid},
                },
            )
            assert bad_t1["ok"] is False

            # Active aim on b_clean cannot use retired-branch post_tid as L3 external_table_id
            assert _call_json(
                ctrl,
                "aim_propose",
                {
                    "session_id": sid,
                    "branch_id": f"{sid}:b_clean",
                    "aim_id": "aim_clean",
                    "kind": "bulk_de",
                    "question": "Clean DE?",
                    "estimand": "log2FC",
                    "claim_type": "differential_expression",
                    "parent_artifact_ids": ["in_pq"],
                },
            )["ok"]
            _call_json(
                ctrl,
                "aim_transition",
                {"session_id": sid, "aim_id": "aim_clean", "target_state": "E1"},
            )
            _call_json(
                ctrl,
                "aim_transition",
                {"session_id": sid, "aim_id": "aim_clean", "target_state": "E2"},
            )
            r_clean = _call_json(
                ctrl,
                "kernel_run",
                {
                    "session_id": sid,
                    "branch_id": f"{sid}:b_clean",
                    "aim_id": "aim_clean",
                    "kernel_id": "bulk_de",
                    "purpose": "exploratory",
                    "parameters": {
                        "expression": "in_pq",
                        "metadata": "in_meta",
                        "formula": "~ arm + batch",
                        "target_term": "arm",
                        "unit_column": "donor_id",
                    },
                },
            )
            assert r_clean["ok"]
            l3_veto = _call_json(
                ctrl,
                "critic_review",
                {
                    "session_id": sid,
                    "aim_id": "aim_clean",
                    "run_id": r_clean["run_id"],
                    "claim_type": "differential_expression",
                    "requested_tier": "L3",
                    "external_table_id": post_tid,
                },
            )
            assert "L3_external_cohort_from_retired_branch" in l3_veto["holds"]
            assert l3_veto["ok"] and l3_veto["verdict"] == "VETO"
            for refusal in (denied, l3_veto):
                assert "v2_prospective_authority_retired" in refusal["holds"]
        finally:
            ctrl.close()
