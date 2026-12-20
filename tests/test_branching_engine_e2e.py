"""Focused end-to-end tests for Layer 3 G5-G8 branching engine integration."""

from __future__ import annotations

import io
import json
import sqlite3
import tempfile
import zipfile
from pathlib import Path
from typing import Any

import anndata as ad
import mcp.types as mcp_types
import numpy as np
import pandas as pd
import scipy.sparse as sp

from devharness.custody.canonical import canonical_json_bytes, parse_strict_json
from devharness.custody.dag import ExecutionDAG
from devharness.custody.ledger import CustodyLedger
from devharness.custody.policy import init_workspace_policy, load_workspace_policy
from devharness.custody.trust import (
    TrustedSigner,
    build_approval_payload,
    generate_ed25519_keypair,
    init_trust_store,
    sign_approval,
)
from devharness.interfaces.mcp_diagnostics import scrub_sensitive_text
from devharness.interfaces.mcp_server import (
    MAX_TOOLS_LIST_BYTES,
    TOOLS,
    DevHarnessMcpController,
)
from devharness.interfaces.studio_report import (
    _classify_table_role,
    build_session_package_zip,
    build_session_report,
)
from devharness.interfaces.workspace_ops import WorkspaceKernelService
from devharness.runtime.executor import ExecutionRequest, RuntimeExecutor


def _json_res(blocks: list[mcp_types.TextContent | mcp_types.ImageContent]) -> dict[str, Any]:
    for b in blocks:
        if isinstance(b, mcp_types.TextContent):
            parsed = parse_strict_json(b.text)
            assert isinstance(parsed, dict)
            return parsed
    raise AssertionError("Expected TextContent response")


def _setup_workspace(
    ws: Path,
    *,
    donor_prefix: str = "DONOR_",
    include_pii_col: bool = False,
) -> tuple[DevHarnessMcpController, Any, TrustedSigner, Any, TrustedSigner]:
    init_workspace_policy(ws, "public_only")
    priv_a, pub_a = generate_ed25519_keypair()
    priv_r, pub_r = generate_ed25519_keypair()
    signer_a = TrustedSigner(subject_id="alice", role="author", key_id="ka", public_key_pem=pub_a)
    signer_r = TrustedSigner(subject_id="bob", role="reviewer", key_id="kr", public_key_pem=pub_r)
    init_trust_store(ws, [signer_a, signer_r])

    data_dir = ws / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(17)
    samples = [f"S{i}" for i in range(12)]
    genes = [f"GENE{i}" for i in range(40)]
    arms = ["ctrl"] * 6 + ["stim"] * 6
    batches = ["b1", "b2"] * 6
    donors = [f"{donor_prefix}{i}" for i in range(12)]
    mat = rng.poisson(lam=20.0, size=(len(genes), len(samples))).astype(np.int64)
    mat[:12, 6:] += 35

    counts_df = pd.DataFrame(mat, index=genes, columns=samples)
    counts_df.index.name = "gene_id"
    counts_df.to_csv(data_dir / "counts.csv")
    meta_data: dict[str, Any] = {
        "sample_id": samples,
        "donor_id": donors,
        "arm": arms,
        "batch": batches,
    }
    if include_pii_col:
        meta_data["mrn"] = [f"MRN-998877{i:02d}" for i in range(12)]
    pd.DataFrame(meta_data).to_csv(data_dir / "meta.csv", index=False)

    ctrl = DevHarnessMcpController(ws)
    return ctrl, priv_a, signer_a, priv_r, signer_r


def _run_confirmatory_bulk_de(
    ctrl: DevHarnessMcpController,
    *,
    session_id: str,
    aim_id: str,
    branch_id: str,
    params: dict[str, Any],
    priv_a: Any,
    signer_a: TrustedSigner,
    priv_r: Any,
    signer_r: TrustedSigner,
    question: str = "Differential expression",
) -> tuple[dict[str, Any], dict[str, Any]]:
    _json_res(
        ctrl.call_tool(
            "aim_propose",
            {
                "session_id": session_id,
                "branch_id": branch_id,
                "aim_id": aim_id,
                "kind": "bulk_de",
                "question": question,
                "estimand": "log2FC",
                "claim_type": "differential_expression",
            },
        )
    )
    _json_res(
        ctrl.call_tool(
            "aim_transition",
            {"session_id": session_id, "aim_id": aim_id, "target_state": "E1"},
        )
    )
    frozen = _json_res(
        ctrl.call_tool(
            "plan_freeze",
            {
                "session_id": session_id,
                "branch_id": branch_id,
                "aim_id": aim_id,
                "kernel_id": "bulk_de",
                "purpose": "confirmatory",
                "operator_acknowledged_l1": True,
                "design_regime": "two_arm_independent_counts",
                "parameters": params,
            },
        )
    )
    assert frozen["ok"] is True
    assert frozen["calibration_status"] == "operator_acknowledged_L1"
    app_a = sign_approval(
        build_approval_payload(
            plan_sha256=frozen["plan_sha256"],
            plan_id=frozen["plan_id"],
            session_id=session_id,
            revision=int(frozen["session_revision"]),
            signer=signer_a,
        ),
        priv_a,
    )
    app_r = sign_approval(
        build_approval_payload(
            plan_sha256=frozen["plan_sha256"],
            plan_id=frozen["plan_id"],
            session_id=session_id,
            revision=int(frozen["session_revision"]),
            signer=signer_r,
        ),
        priv_r,
    )
    e5 = _json_res(
        ctrl.call_tool(
            "aim_transition",
            {
                "session_id": session_id,
                "aim_id": aim_id,
                "target_state": "E5",
                "plan_id": frozen["plan_id"],
                "approvals": [app_a.model_dump(mode="json"), app_r.model_dump(mode="json")],
            },
        )
    )
    assert e5["epistemic_state"] == "E5"
    run_res = _json_res(
        ctrl.call_tool(
            "kernel_run",
            {
                "session_id": session_id,
                "branch_id": branch_id,
                "aim_id": aim_id,
                "plan_id": frozen["plan_id"],
                "kernel_id": "bulk_de",
                "purpose": "confirmatory",
                "operator_acknowledged_l1": True,
                "design_regime": "two_arm_independent_counts",
                "parameters": params,
            },
        )
    )
    assert run_res["ok"] is True
    assert run_res["calibration_status"] == "operator_acknowledged_L1"
    assert run_res["evidence_tier"] == "L1"
    e3 = _json_res(
        ctrl.call_tool(
            "aim_transition",
            {
                "session_id": session_id,
                "aim_id": aim_id,
                "target_state": "E3",
                "run_id": run_res["run_id"],
            },
        )
    )
    assert e3["epistemic_state"] == "E3"
    return frozen, run_res


def test_mcp_tools_budget_conformance_and_unknown_field_rejection() -> None:
    assert len(TOOLS) == 18
    assert not any(attr.startswith("_handle_") for attr in dir(DevHarnessMcpController))
    full = [t.model_dump(mode="json") for t in TOOLS]
    ex_none = [t.model_dump(mode="json", exclude_none=True) for t in TOOLS]
    assert len(canonical_json_bytes(full)) <= MAX_TOOLS_LIST_BYTES
    assert len(canonical_json_bytes(ex_none)) <= MAX_TOOLS_LIST_BYTES
    assert len(json.dumps(full).encode("utf-8")) <= MAX_TOOLS_LIST_BYTES
    for tool in TOOLS:
        assert tool.outputSchema is not None
        assert tool.annotations is not None

    with tempfile.TemporaryDirectory(prefix="dh_e2e_mcp_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        ctrl, *_ = _setup_workspace(ws)
        try:
            bad = _json_res(
                ctrl.call_tool(
                    "branch_manage",
                    {"session_id": "s_bad", "action": "list", "unexpected_prop": 123},
                )
            )
            assert bad["ok"] is False
            assert bad["clinical_release_allowed"] is False
            assert len(bad["execution_receipt_sha256"]) == 64
        finally:
            ctrl.close()


def test_g5_peeking_l2_veto_l1_pass_and_scrubbed_reports_with_pii_canaries() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_e2e_g5_peek_") as tmpdir:
        ws = Path(tmpdir).resolve() / "secretuser_ws"
        ctrl, priv_a, signer_a, priv_r, signer_r = _setup_workspace(
            ws, donor_prefix="DONOR_SECRET_", include_pii_col=True
        )
        try:
            sid = "s_g5_peek"
            _json_res(ctrl.call_tool("session_open", {"session_id": sid, "title": "G5 Peek"}))
            _json_res(
                ctrl.call_tool(
                    "intake_inspect",
                    {"session_id": sid, "artifact_id": "counts_in", "path": "data/counts.csv"},
                )
            )
            _json_res(
                ctrl.call_tool(
                    "intake_inspect",
                    {"session_id": sid, "artifact_id": "meta_in", "path": "data/meta.csv"},
                )
            )
            params = {
                "expression": "counts_in",
                "metadata": "meta_in",
                "formula": "~ arm + batch",
                "target_term": "arm",
                "batch_columns": ["batch"],
                "unit_column": "donor_id",
            }
            exp = _json_res(
                ctrl.call_tool(
                    "kernel_run",
                    {
                        "session_id": sid,
                        "kernel_id": "bulk_de",
                        "purpose": "exploratory",
                        "parameters": params,
                    },
                )
            )
            assert exp["ok"] is True

            _, conf_run = _run_confirmatory_bulk_de(
                ctrl,
                session_id=sid,
                aim_id="aim_peek",
                branch_id=f"{sid}:main",
                params=params,
                priv_a=priv_a,
                signer_a=signer_a,
                priv_r=priv_r,
                signer_r=signer_r,
                question="Peeking test for DONOR_SECRET_0 and MRN-99887700",
            )

            veto = _json_res(
                ctrl.call_tool(
                    "critic_review",
                    {
                        "session_id": sid,
                        "aim_id": "aim_peek",
                        "run_id": conf_run["run_id"],
                        "claim_type": "differential_expression",
                        "requested_tier": "L2",
                    },
                )
            )
            assert veto["verdict"] == "VETO"
            assert veto["claim_tier"] == "none"
            assert "forking_paths_unsplit_cohort_peeked_L1_cap" in veto["holds"]
            assert veto["forking_paths_audit"]["requires_l1_cap"] is True

            l1_pass = _json_res(
                ctrl.call_tool(
                    "critic_review",
                    {
                        "session_id": sid,
                        "aim_id": "aim_peek",
                        "run_id": conf_run["run_id"],
                        "claim_type": "differential_expression",
                        "requested_tier": "L1",
                    },
                )
            )
            assert l1_pass["verdict"] == "PASS"
            assert l1_pass["claim_tier"] == "L1"
            assert l1_pass["forking_paths_audit"]["selection_bias_disclosure"]

            state = _json_res(ctrl.call_tool("session_state", {"session_id": sid}))
            assert state["forking_paths_audit"]["any_l1_cap_active"] is True
            state_txt = json.dumps(state)
            for canary in ("DONOR_SECRET_0", "MRN-99887700", "secretuser_ws"):
                assert canary not in state_txt

            priv_idents = ctrl._all_private_identifiers()

            def _scrub(val: Any) -> Any:
                if isinstance(val, str):
                    return scrub_sensitive_text(val, workspace=ws, private_identifiers=priv_idents)
                if isinstance(val, list):
                    return [_scrub(v) for v in val]
                if isinstance(val, dict):
                    return {str(k): _scrub(v) for k, v in val.items()}
                return val

            report = build_session_report(
                policy=ctrl.policy,
                ledger=ctrl.ledger,
                dag=ctrl.dag,
                ops=ctrl.ops,
                session_id=sid,
                read_only=True,
                scrub_fn=_scrub,
            )
            assert report["forking_paths_audit"]["any_l1_cap_active"] is True
            pkg_bytes, _ = build_session_package_zip(
                report=report, ops=ctrl.ops, session_id=sid, ledger=ctrl.ledger, scrub_fn=_scrub
            )
            with zipfile.ZipFile(io.BytesIO(pkg_bytes), "r") as zf:
                rep_json = zf.read("report.json").decode("utf-8")
                methods_md = zf.read("methods.md").decode("utf-8")
                sums = json.loads(zf.read("SHA256SUMS.json").decode("utf-8"))
                assert "forking_paths_audit" in json.loads(rep_json)
                assert "Forking-Paths Audit" in methods_md
                assert "report.json" in sums["files"]
                for canary in ("DONOR_SECRET_0", "MRN-99887700", "secretuser_ws"):
                    assert canary not in rep_json
                    assert canary not in methods_md
            assert "v2_prospective_authority_retired" in veto["holds"]
        finally:
            ctrl.close()


def _check_clean_reviews(
    ctrl: DevHarnessMcpController, sid: str, aim: str, run_id: str
) -> tuple[dict[str, Any], dict[str, Any]]:
    subject = {
        "session_id": sid,
        "aim_id": aim,
        "run_id": run_id,
        "claim_type": "differential_expression",
    }
    denied = _json_res(ctrl.call_tool("critic_review", {**subject, "requested_tier": "L2"}))
    assert denied["verdict"] == "VETO" and denied["claim_tier"] == "none"
    assert denied["forking_paths_audit"]["requires_l1_cap"] is False
    review = _json_res(ctrl.call_tool("critic_review", {**subject, "requested_tier": "L1"}))
    assert review["verdict"] == "PASS" and review["claim_tier"] == "L1"
    assert review["forking_paths_audit"]["requires_l1_cap"] is False
    return denied, review


def test_g5_clean_countsplit_and_direct_confirmatory_posthoc_l2_pass() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_e2e_g5_clean_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        ctrl, priv_a, signer_a, priv_r, signer_r = _setup_workspace(ws)
        try:
            # Part A: scrna_nb_countsplit clean disjoint fold_1 exploratory -> fold_2 confirmatory
            rng = np.random.default_rng(99)
            n_cells, n_genes = 160, 25
            donors = [f"D{i // 20}" for i in range(n_cells)]
            arms = ["ctrl" if (i // 20) < 4 else "stim" for i in range(n_cells)]
            mat = sp.csr_matrix(rng.poisson(lam=8.0, size=(n_cells, n_genes)).astype(np.int64))
            adata = ad.AnnData(
                X=mat,
                obs=pd.DataFrame(
                    {"donor_id": donors, "condition": arms},
                    index=[f"cell_{i}" for i in range(n_cells)],
                ),
                var=pd.DataFrame(index=[f"G{j}" for j in range(n_genes)]),
            )
            adata.layers["counts"] = mat.copy()
            h5ad_path = ws / "data" / "scrna.h5ad"
            adata.write_h5ad(h5ad_path)

            sid_cs = "s_cs"
            _json_res(ctrl.call_tool("session_open", {"session_id": sid_cs, "title": "Countsplit"}))
            _json_res(
                ctrl.call_tool(
                    "intake_inspect",
                    {"session_id": sid_cs, "artifact_id": "sc_in", "path": "data/scrna.h5ad"},
                )
            )
            cs_res = _json_res(
                ctrl.call_tool(
                    "kernel_run",
                    {
                        "session_id": sid_cs,
                        "kernel_id": "scrna_nb_countsplit",
                        "purpose": "exploratory",
                        "parameters": {"expression": "sc_in", "seed": 11, "theta": 50.0},
                    },
                )
            )
            assert cs_res["ok"] is True
            f1_id = cs_res["payload"]["fold_1_table_id"]
            f2_id = cs_res["payload"]["fold_2_table_id"]

            pb1 = _json_res(
                ctrl.call_tool(
                    "kernel_run",
                    {
                        "session_id": sid_cs,
                        "kernel_id": "pseudobulk_aggregate",
                        "purpose": "exploratory",
                        "parameters": {
                            "expression": f1_id,
                            "condition_column": "condition",
                            "unit_column": "donor_id",
                        },
                    },
                )
            )
            exp1 = _json_res(
                ctrl.call_tool(
                    "kernel_run",
                    {
                        "session_id": sid_cs,
                        "kernel_id": "bulk_de",
                        "purpose": "exploratory",
                        "parameters": {
                            "expression": pb1["payload"]["pseudobulk_counts_id"],
                            "metadata": pb1["payload"]["pseudobulk_metadata_id"],
                            "formula": "~ condition",
                            "target_term": "condition",
                        },
                    },
                )
            )
            assert exp1["ok"] is True

            pb2 = _json_res(
                ctrl.call_tool(
                    "kernel_run",
                    {
                        "session_id": sid_cs,
                        "kernel_id": "pseudobulk_aggregate",
                        "purpose": "exploratory",
                        "parameters": {
                            "expression": f2_id,
                            "condition_column": "condition",
                            "unit_column": "donor_id",
                        },
                    },
                )
            )
            assert pb2["ok"] is True
            _, conf2 = _run_confirmatory_bulk_de(
                ctrl,
                session_id=sid_cs,
                aim_id="aim_f2",
                branch_id=f"{sid_cs}:main",
                params={
                    "expression": pb2["payload"]["pseudobulk_counts_id"],
                    "metadata": pb2["payload"]["pseudobulk_metadata_id"],
                    "formula": "~ condition",
                    "target_term": "condition",
                },
                priv_a=priv_a,
                signer_a=signer_a,
                priv_r=priv_r,
                signer_r=signer_r,
            )
            denied_cs, rev_cs = _check_clean_reviews(ctrl, sid_cs, "aim_f2", conf2["run_id"])
            assert denied_cs["forking_paths_audit"]["countsplit_proof"]["verified"] is True
            assert rev_cs["forking_paths_audit"]["countsplit_proof"]["verified"] is True

            # Part B: Direct confirmatory run followed by post-hoc exploratory run -> no prior peek
            sid_dir = "s_direct"
            _json_res(ctrl.call_tool("session_open", {"session_id": sid_dir, "title": "Direct"}))
            _json_res(
                ctrl.call_tool(
                    "intake_inspect",
                    {"session_id": sid_dir, "artifact_id": "c_dir", "path": "data/counts.csv"},
                )
            )
            _json_res(
                ctrl.call_tool(
                    "intake_inspect",
                    {"session_id": sid_dir, "artifact_id": "m_dir", "path": "data/meta.csv"},
                )
            )
            dir_params = {
                "expression": "c_dir",
                "metadata": "m_dir",
                "formula": "~ arm + batch",
                "target_term": "arm",
                "batch_columns": ["batch"],
            }
            _, conf_dir = _run_confirmatory_bulk_de(
                ctrl,
                session_id=sid_dir,
                aim_id="aim_dir",
                branch_id=f"{sid_dir}:main",
                params=dir_params,
                priv_a=priv_a,
                signer_a=signer_a,
                priv_r=priv_r,
                signer_r=signer_r,
            )
            _json_res(
                ctrl.call_tool(
                    "kernel_run",
                    {
                        "session_id": sid_dir,
                        "kernel_id": "bulk_de",
                        "purpose": "exploratory",
                        "parameters": dir_params,
                    },
                )
            )
            denied_dir, _ = _check_clean_reviews(ctrl, sid_dir, "aim_dir", conf_dir["run_id"])
            for denied in (denied_cs, denied_dir):
                assert "v2_prospective_authority_retired" in denied["holds"]
        finally:
            ctrl.close()


def test_g6_branch_compare_query_plot_g3_refusal_and_chain_verify() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_e2e_g6_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        ctrl, *_ = _setup_workspace(ws)
        try:
            sid = "s_g6"
            _json_res(ctrl.call_tool("session_open", {"session_id": sid, "title": "G6 Compare"}))
            _json_res(
                ctrl.call_tool(
                    "intake_inspect",
                    {"session_id": sid, "artifact_id": "c_in", "path": "data/counts.csv"},
                )
            )
            _json_res(
                ctrl.call_tool(
                    "intake_inspect",
                    {"session_id": sid, "artifact_id": "m_in", "path": "data/meta.csv"},
                )
            )
            for bid in ("b1", "b2"):
                _json_res(
                    ctrl.call_tool(
                        "branch_manage",
                        {
                            "session_id": sid,
                            "action": "create",
                            "branch_id": bid,
                            "parent_branch_id": f"{sid}:main",
                            "from_artifact_ids": ["c_in", "m_in"],
                        },
                    )
                )
            r1 = _json_res(
                ctrl.call_tool(
                    "kernel_run",
                    {
                        "session_id": sid,
                        "branch_id": "b1",
                        "kernel_id": "bulk_de",
                        "purpose": "exploratory",
                        "parameters": {
                            "expression": "c_in",
                            "metadata": "m_in",
                            "formula": "~ arm + batch",
                            "target_term": "arm",
                            "batch_columns": ["batch"],
                        },
                    },
                )
            )
            r2 = _json_res(
                ctrl.call_tool(
                    "kernel_run",
                    {
                        "session_id": sid,
                        "branch_id": "b2",
                        "kernel_id": "bulk_de",
                        "purpose": "exploratory",
                        "parameters": {
                            "expression": "c_in",
                            "metadata": "m_in",
                            "formula": "~ batch + arm",
                            "target_term": "arm",
                        },
                    },
                )
            )
            assert r1["ok"] and r2["ok"]
            cmp_b = _json_res(
                ctrl.call_tool(
                    "branch_manage",
                    {
                        "session_id": sid,
                        "action": "compare",
                        "compare_branch_ids": ["b1", "b2"],
                        "top_k": 15,
                    },
                )
            )
            cmp_r = _json_res(
                ctrl.call_tool(
                    "branch_manage",
                    {
                        "session_id": sid,
                        "action": "compare",
                        "run_ids": [r1["run_id"], r2["run_id"]],
                    },
                )
            )
            assert cmp_b["ok"] is True and cmp_r["ok"] is True
            assert cmp_b["n_branches"] == 2
            pair = cmp_b["pairwise"][0]
            assert pair["pearson_r"] is not None and pair["spearman_rho"] is not None
            assert 0.0 <= pair["sign_concordance"] <= 1.0
            assert 0.0 <= pair["top_k_jaccard"] <= 1.0
            # Reordering the two terms preserves the adjusted arm estimand.
            assert np.isclose(pair["pearson_r"], 1.0)
            assert pair["sign_concordance"] == 1.0

            cmp_tid = cmp_b["table_id"]
            assert _classify_table_role(cmp_tid, False) == ("sensitivity", 28)

            q_res = _json_res(
                ctrl.call_tool("query_table", {"session_id": sid, "table_id": cmp_tid, "limit": 10})
            )
            assert q_res["ok"] is True and len(q_res["rows"]) > 0

            plot_blocks = ctrl.call_tool(
                "plot_render",
                {
                    "session_id": sid,
                    "chart_type": "scatter",
                    "title": "Branch Compare",
                    "table_id": cmp_tid,
                    "x_field": "effect_b1",
                    "y_field": "effect_b2",
                },
            )
            assert any(isinstance(b, mcp_types.ImageContent) for b in plot_blocks)

            # G3 export-lane refusal if fed back into single-branch compute
            g3_refusal = _json_res(
                ctrl.call_tool(
                    "kernel_run",
                    {
                        "session_id": sid,
                        "branch_id": "b1",
                        "kernel_id": "pathways_ulm",
                        "purpose": "exploratory",
                        "parameters": {"table_id": cmp_tid},
                    },
                )
            )
            assert g3_refusal["ok"] is False

            ok_chain, _, _ = ctrl.ledger.verify_chain()
            ok_dag, _ = ctrl.dag.verify_root()
            assert ok_chain is True and ok_dag is True
        finally:
            ctrl.close()


def test_g7_confirmatory_cache_refusal_exploratory_hit_and_tamper_miss() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_e2e_g7_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        ctrl, *_ = _setup_workspace(ws)
        try:
            sid = "s_g7"
            _json_res(ctrl.call_tool("session_open", {"session_id": sid, "title": "G7 Cache"}))
            _json_res(
                ctrl.call_tool(
                    "intake_inspect",
                    {"session_id": sid, "artifact_id": "c_in", "path": "data/counts.csv"},
                )
            )
            _json_res(
                ctrl.call_tool(
                    "intake_inspect",
                    {"session_id": sid, "artifact_id": "m_in", "path": "data/meta.csv"},
                )
            )
            params = {
                "expression": "c_in",
                "metadata": "m_in",
                "formula": "~ arm + batch",
                "target_term": "arm",
                "batch_columns": ["batch"],
            }
            refused = _json_res(
                ctrl.call_tool(
                    "kernel_run",
                    {
                        "session_id": sid,
                        "kernel_id": "bulk_de",
                        "purpose": "confirmatory",
                        "parameters": params,
                        "use_cache": True,
                    },
                )
            )
            assert refused["ok"] is False
            assert len(refused["execution_receipt_sha256"]) == 64

            base = _json_res(
                ctrl.call_tool(
                    "kernel_run",
                    {
                        "session_id": sid,
                        "kernel_id": "bulk_de",
                        "purpose": "exploratory",
                        "parameters": params,
                    },
                )
            )
            assert base["ok"] is True and base["cache_hit"] is False

            _json_res(
                ctrl.call_tool(
                    "branch_manage",
                    {
                        "session_id": sid,
                        "action": "create",
                        "branch_id": "b_child",
                        "parent_branch_id": f"{sid}:main",
                        "from_run_id": base["run_id"],
                        "from_artifact_ids": ["c_in", "m_in"],
                    },
                )
            )
            hit = _json_res(
                ctrl.call_tool(
                    "kernel_run",
                    {
                        "session_id": sid,
                        "branch_id": "b_child",
                        "kernel_id": "bulk_de",
                        "purpose": "exploratory",
                        "parameters": params,
                        "use_cache": True,
                    },
                )
            )
            assert hit["ok"] is True
            assert hit["cache_hit"] is True
            assert hit["cache_source_run_id"] == base["run_id"]
            assert hit["payload"]["table_id"] == base["payload"]["table_id"]

            # Tamper cached output file on disk -> cache lookup must miss cleanly & recompute
            cached_path = ws / base["payload"]["table_path"]
            cached_path.write_bytes(b"tampered")
            _json_res(
                ctrl.call_tool(
                    "branch_manage",
                    {
                        "session_id": sid,
                        "action": "create",
                        "branch_id": "b_child2",
                        "parent_branch_id": f"{sid}:main",
                        "from_artifact_ids": ["c_in", "m_in"],
                    },
                )
            )
            miss = _json_res(
                ctrl.call_tool(
                    "kernel_run",
                    {
                        "session_id": sid,
                        "branch_id": "b_child2",
                        "kernel_id": "bulk_de",
                        "purpose": "exploratory",
                        "parameters": params,
                        "use_cache": True,
                    },
                )
            )
            assert miss["ok"] is True
            assert miss["cache_hit"] is False
            assert miss["payload"]["table_id"] != base["payload"]["table_id"]

            ok_chain, _, _ = ctrl.ledger.verify_chain()
            ok_dag, _ = ctrl.dag.verify_root()
            assert ok_chain is True and ok_dag is True
        finally:
            ctrl.close()


def test_g8_checkpoint_backtrack_loop_block_transient_and_ro_report_invariance() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_e2e_g8_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        ctrl, *_ = _setup_workspace(ws)
        try:
            sid = "s_g8"
            _json_res(ctrl.call_tool("session_open", {"session_id": sid, "title": "G8 Recovery"}))
            _json_res(
                ctrl.call_tool(
                    "intake_inspect",
                    {"session_id": sid, "artifact_id": "c_in", "path": "data/counts.csv"},
                )
            )
            _json_res(
                ctrl.call_tool(
                    "intake_inspect",
                    {"session_id": sid, "artifact_id": "m_in", "path": "data/meta.csv"},
                )
            )
            clean_audit = _json_res(
                ctrl.call_tool(
                    "kernel_run",
                    {
                        "session_id": sid,
                        "kernel_id": "matrix_audit",
                        "purpose": "exploratory",
                        "parameters": {"expression": "c_in"},
                    },
                )
            )
            assert clean_audit["ok"] is True

            bad_params = {
                "expression": "c_in",
                "metadata": "m_in",
                "formula": "~ nonexistent_col",
                "target_term": "nonexistent_col",
            }
            fail1 = _json_res(
                ctrl.call_tool(
                    "kernel_run",
                    {
                        "session_id": sid,
                        "parent_run_id": clean_audit["run_id"],
                        "kernel_id": "bulk_de",
                        "purpose": "exploratory",
                        "parameters": bad_params,
                    },
                )
            )
            assert fail1["ok"] is False

            rec = _json_res(
                ctrl.call_tool(
                    "branch_manage",
                    {
                        "session_id": sid,
                        "action": "recommend_checkpoint",
                        "failed_run_id": fail1["run_id"],
                    },
                )
            )
            assert rec["ok"] is True
            assert rec["recommended_from_run_id"] == clean_audit["run_id"]

            bt = _json_res(
                ctrl.call_tool(
                    "branch_manage",
                    {
                        "session_id": sid,
                        "action": "backtrack",
                        "branch_id": "main_v2",
                        "parent_branch_id": f"{sid}:main",
                        "from_run_id": clean_audit["run_id"],
                        "from_artifact_ids": ["c_in", "m_in"],
                        "backtrack_trigger": "runtime_error",
                        "failed_run_id": fail1["run_id"],
                        "defect_code": "invalid_parameters_or_schema",
                        "reason": "Backtrack to clean matrix_audit checkpoint",
                    },
                )
            )
            assert bt["ok"] is True

            state = _json_res(ctrl.call_tool("session_state", {"session_id": sid}))
            assert len(state["dead_ends"]["dead_ends"]) >= 1

            # Deterministic repeat across branches -> anti-thrashing blocks; force_retry overrides
            blocked = _json_res(
                ctrl.call_tool(
                    "kernel_run",
                    {
                        "session_id": sid,
                        "branch_id": "main_v2",
                        "kernel_id": "bulk_de",
                        "purpose": "exploratory",
                        "parameters": bad_params,
                    },
                )
            )
            assert blocked["ok"] is False
            assert blocked["payload"]["blocked_by_failure_memory"] is True
            assert len(blocked["execution_receipt_sha256"]) == 64

            overridden = _json_res(
                ctrl.call_tool(
                    "kernel_run",
                    {
                        "session_id": sid,
                        "branch_id": "main_v2",
                        "kernel_id": "bulk_de",
                        "purpose": "exploratory",
                        "parameters": bad_params,
                        "force_retry_reason": "retesting after schema check",
                    },
                )
            )
            assert overridden["ok"] is False
            assert overridden["payload"].get("blocked_by_failure_memory") is not True

            # Transient failures are never loop-blocked
            def _raise_timeout(**_: Any) -> dict[str, Any]:
                raise TimeoutError("oci_unavailable: timed out")

            exec_tr = RuntimeExecutor(
                workspace=ws,
                ledger=ctrl.ledger,
                dag=ctrl.dag,
                policy=ctrl.policy,
                tier1_handlers={"matrix_audit": _raise_timeout},
            )
            for _ in range(2):
                tr_res = exec_tr.execute_tier1(
                    ExecutionRequest(
                        session_id=sid,
                        branch_id="main_v2",
                        execution_lane="tier1_curated",
                        kernel_id="matrix_audit",
                        purpose="exploratory",
                        parameters={"expression": "c_in"},
                    )
                )
                assert tr_res.status == "failed"
                assert "oci_unavailable" in (tr_res.error or "")

            # Exact 14 SQLite tables & read-only report mtime/size invariance
            db_path = ctrl.ledger.db_path
            con = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
            try:
                tables = [
                    r[0]
                    for r in con.execute(
                        "SELECT name FROM sqlite_master "
                        "WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                    ).fetchall()
                ]
            finally:
                con.close()
            assert len(tables) == 14

            st_before = db_path.stat()
            ro_ledger = CustodyLedger(db_path, read_only=True)
            ro_dag = ExecutionDAG(ctrl.dag.root, read_only=True)
            ro_policy = load_workspace_policy(ws)
            ro_ops = WorkspaceKernelService(
                workspace=ws,
                ledger=ro_ledger,
                dag=ro_dag,
                outputs_dir=ctrl.outputs_dir,
                privacy_class="public",
            )
            rep = build_session_report(
                policy=ro_policy,
                ledger=ro_ledger,
                dag=ro_dag,
                ops=ro_ops,
                session_id=sid,
                read_only=True,
                scrub_fn=lambda x: x,
            )
            st_after = db_path.stat()
            assert (st_before.st_mtime_ns, st_before.st_size) == (
                st_after.st_mtime_ns,
                st_after.st_size,
            )
            assert any(
                b.get("backtrack_trigger") == "runtime_error"
                and b.get("failed_run_id") == fail1["run_id"]
                and b.get("defect_code") == "invalid_parameters_or_schema"
                for b in rep["workflow_graph"]["backtracks"]
            )
            assert len(rep["workflow_graph"]["dead_ends"]["dead_ends"]) >= 1
        finally:
            ctrl.close()
