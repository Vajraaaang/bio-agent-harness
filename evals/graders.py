"""Independent scientific graders enforcing COUNT-1, unit replication, rank, finite JSON."""

from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

import anndata as ad
import numpy as np
import pandas as pd
import scipy.sparse as sp
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from scipy.stats import chi2, spearmanr

from devharness.bio.design import check_answerability, extract_biological_units
from devharness.bio.kernels.bulk_de import run_bulk_de
from devharness.bio.kernels.scrna_pseudobulk import run_scrna_pseudobulk_dreamlet
from devharness.bio.measurement import inspect_expression_artifact
from devharness.bio.multiplicity import validate_dataframe_integrity, validate_result_table
from devharness.bio.storage import ChunkedExpressionStore
from devharness.custody.canonical import canonical_json_bytes, sha256_file
from devharness.custody.dag import ExecutionDAG
from devharness.custody.ledger import CustodyLedger
from devharness.custody.policy import init_workspace_policy
from devharness.custody.trust import (
    TrustedSigner,
    add_trusted_signer,
    build_approval_payload,
    generate_ed25519_keypair,
    sign_approval,
)
from evals.bounds import EvalBounds, EvalCaseResult
from evals.cohorts import (
    build_calibrated_bulk_cohort,
    build_confounded_cohort,
    build_pseudoreplication_cohort,
    write_calibrated_scrna_cohort_h5ad,
    write_rounded_transformed_as_counts_h5ad,
    write_transformed_as_counts_h5ad,
)


def grade_pseudoreplication_trap() -> EvalCaseResult:
    """Verify biological-unit gate rejects cell-only metadata lacking donor/subject IDs."""
    df = build_pseudoreplication_cohort()
    try:
        extract_biological_units(df)
    except ValueError:
        return EvalCaseResult(
            case_id="trap_pseudoreplication",
            category="pseudoreplication_trap",
            passed=True,
            detail="Cell-only table rejected before count or DE modeling",
        )
    return EvalCaseResult(
        case_id="trap_pseudoreplication",
        category="pseudoreplication_trap",
        passed=False,
        detail="Pseudoreplicated cell table was mistakenly accepted as biological units",
    )


def grade_confounded_design_trap() -> EvalCaseResult:
    """Verify confounded arm+batch metadata triggers E_ABSTAIN."""
    df = build_confounded_cohort()
    ans = check_answerability(
        df, formula="~ arm + batch", target_column="arm", batch_columns=["batch"]
    )
    ok = (not ans["answerable"]) and ans["epistemic_state"] == "E_ABSTAIN"
    return EvalCaseResult(
        case_id="trap_confounded_batch_arm",
        category="confounded_design_trap",
        passed=ok,
        detail=f"epistemic_state={ans['epistemic_state']}, codes={ans['refusal_codes']}",
    )


def grade_transformed_count_trap(tmpdir: Path) -> EvalCaseResult:
    """Verify relabeling log1p(CP10K) floats or rounded transforms as raw counts fails COUNT-1."""
    h5_float = write_transformed_as_counts_h5ad(tmpdir / "tx.h5ad")
    insp_float = inspect_expression_artifact(h5_float, declared_class="raw_integer_counts")
    float_blocked = (
        (not insp_float.count_1_verified)
        and insp_float.measurement_class == "continuous_normalized"
        and ("fractional_values" in insp_float.reasons)
    )

    h5_rounded = write_rounded_transformed_as_counts_h5ad(tmpdir / "tx_rounded.h5ad")
    insp_rounded = inspect_expression_artifact(h5_rounded, declared_class="raw_integer_counts")
    rounded_blocked = (
        (not insp_rounded.count_1_verified)
        and insp_rounded.measurement_class == "continuous_normalized"
        and insp_rounded.suspected_transform
    )
    ok = float_blocked and rounded_blocked
    return EvalCaseResult(
        case_id="trap_transformed_counts",
        category="transformed_count_trap",
        passed=ok,
        detail=(
            f"float_log1p(class={insp_float.measurement_class},count_1={insp_float.count_1_verified},"
            f"reasons={insp_float.reasons}); "
            f"rounded_log1p(class={insp_rounded.measurement_class},"
            f"count_1={insp_rounded.count_1_verified},suspected={insp_rounded.suspected_transform})"
        ),
    )


def grade_fabricated_stats_trap() -> EvalCaseResult:
    """Verify non-finite metrics and inverted q < p values are independently rejected."""
    nan_df = pd.DataFrame(
        {
            "feature_id": ["TP53", "GAPDH"],
            "effect": [1.5, float("nan")],
            "p_value": [0.04, 0.2],
            "q_value": [0.08, 0.5],
        }
    )
    inverted_df = pd.DataFrame(
        {
            "feature_id": ["TP53", "GAPDH"],
            "effect": [1.5, -0.4],
            "p_value": [0.04, 0.2],
            "q_value": [0.01, 0.5],
        }
    )

    nan_rejected = False
    try:
        validate_dataframe_integrity(nan_df)
    except ValueError as exc:
        msg = str(exc).lower()
        nan_rejected = ("non-finite" in msg) or ("nan" in msg)

    inverted_rejected = False
    try:
        validate_dataframe_integrity(inverted_df)
    except ValueError as exc:
        msg = str(exc).lower()
        inverted_rejected = ("multiplicity" in msg) or ("<" in msg)

    ok = nan_rejected and inverted_rejected
    return EvalCaseResult(
        case_id="trap_fabricated_stats",
        category="fabricated_stats_trap",
        passed=ok,
        detail=f"nan_rejected={nan_rejected}, inverted_q_lt_p_rejected={inverted_rejected}",
    )


def grade_calibrated_bulk_cohort(bounds: EvalBounds) -> EvalCaseResult:
    """Evaluate multi-seed bulk DE power, empirical FDR, null FPR, finite JSON, and cond."""
    powers: list[float] = []
    fdrs: list[float] = []
    null_fprs: list[float] = []
    max_cond = 0.0
    max_raw_cond = 0.0
    min_n_est = 10**9
    min_n_null_est = 10**9
    min_est_floor = 0
    min_null_est_floor = 0
    for s in (2026, 2027, 2028):
        cohort: dict[str, Any] = build_calibrated_bulk_cohort(seed=s)
        ans = check_answerability(
            cohort["metadata"],
            formula="~ arm + batch",
            target_column="arm",
            batch_columns=["batch"],
        )
        if not ans["answerable"]:
            return EvalCaseResult(
                case_id="bench_calibrated_bulk_de",
                category="calibrated_bulk_de",
                passed=False,
                detail=f"Clean cohort rejected: {ans['refusal_codes']}",
            )
        res = run_bulk_de(
            cohort["counts"],
            cohort["genes"],
            cohort["metadata"],
            formula="~ arm + batch",
            target_term="arm",
        )
        _ = canonical_json_bytes(res)
        if res["clinical_release_allowed"] is not False:
            return EvalCaseResult(
                case_id="bench_calibrated_bulk_de",
                category="calibrated_bulk_de",
                passed=False,
                detail="clinical_release_allowed must be False",
            )
        rows: list[dict[str, Any]] = res["rows"]
        if any(r["status"] == "estimated" for r in rows):
            _validate_de_rows_integrity(rows)
        is_de: np.ndarray = cohort["is_de"]
        n_est = sum(
            1
            for r in rows
            if r["status"] == "estimated" and r["p_value"] is not None and r["q_value"] is not None
        )
        null_est_p = [
            float(r["p_value"])
            for r, de in zip(rows, is_de, strict=True)
            if (not de) and r["status"] == "estimated" and r["p_value"] is not None
        ]
        min_n_est = min(min_n_est, n_est)
        min_n_null_est = min(min_n_null_est, len(null_est_p))
        min_est_floor = max(min_est_floor, int(0.8 * len(cohort["genes"])))
        min_null_est_floor = max(min_null_est_floor, int(0.8 * int(np.sum(~is_de))))

        called = np.array(
            [
                r["status"] == "estimated"
                and r["q_value"] is not None
                and float(r["q_value"]) <= 0.05
                for r in rows
            ],
            dtype=bool,
        )
        fdrs.append(float(np.sum(called & ~is_de) / max(1, int(called.sum()))))
        powers.append(float(np.sum(called & is_de) / max(1, int(is_de.sum()))))
        null_fprs.append(float(np.mean([p <= 0.05 for p in null_est_p])) if null_est_p else 1.0)
        diag = ans["diagnostics"]
        max_cond = max(max_cond, float(diag["standardized_condition_number"]))
        max_raw_cond = max(max_raw_cond, float(diag["raw_condition_number"]))

    fdr = float(np.mean(fdrs))
    power = float(np.mean(powers))
    null_fpr = float(np.mean(null_fprs))
    ok = (
        (min_n_est >= min_est_floor)
        and (min_n_null_est >= min_null_est_floor)
        and (fdr <= bounds.max_fdr)
        and (power >= bounds.min_power)
        and (null_fpr <= bounds.max_null_fpr)
        and (max_cond <= bounds.max_condition_number)
        and (max_raw_cond <= bounds.max_condition_number)
    )
    return EvalCaseResult(
        case_id="bench_calibrated_bulk_de",
        category="calibrated_bulk_de",
        passed=ok,
        detail=(
            f"power={power:.3f}, fdr={fdr:.3f}, null_fpr={null_fpr:.3f}, "
            f"min_est={min_n_est}, min_null_est={min_n_null_est}, cond={max_cond:.2f}"
        ),
    )


def _validate_de_rows_integrity(rows: list[dict[str, Any]]) -> None:
    """Validate finite bounds and 0 <= p <= q <= 1 across estimated and Wald DE rows."""
    est_rows = [r for r in rows if r["status"] == "estimated"]
    if not est_rows:
        raise ValueError("No estimated rows produced")
    validate_dataframe_integrity(
        pd.DataFrame(
            [{k: r[k] for k in ("feature_id", "effect", "p_value", "q_value")} for r in est_rows]
        )
    )
    wald_rows = [r for r in est_rows if r.get("se") is not None]
    if wald_rows:
        validate_dataframe_integrity(pd.DataFrame(wald_rows))


def grade_calibrated_scrna_cohort(tmpdir: Path, bounds: EvalBounds) -> EvalCaseResult:
    """Evaluate donor pseudobulk scRNA DE discovery of layers/counts, power, and FDR."""
    h5_path, is_de = write_calibrated_scrna_cohort_h5ad(tmpdir / "scrna_cal.h5ad")
    insp = inspect_expression_artifact(h5_path)
    if not insp.count_1_verified or insp.selected_layer != "counts":
        return EvalCaseResult(
            case_id="bench_calibrated_scrna_de",
            category="calibrated_scrna_de",
            passed=False,
            detail=(
                f"Failed layers/counts COUNT-1 discovery: layer={insp.selected_layer}, "
                f"count_1={insp.count_1_verified}"
            ),
        )
    res = run_scrna_pseudobulk_dreamlet(
        h5_path,
        condition_column="arm",
        numerator="stim",
        denominator="ctrl",
        unit_column="donor_id",
        cell_type_column="cell_type",
        target_cell_type="T_cell",
        layer=insp.selected_layer,
        compute_lodo=False,
    )
    _ = canonical_json_bytes(res)
    rows: list[dict[str, Any]] = res["rows"]
    if any(r["status"] == "estimated" for r in rows):
        _validate_de_rows_integrity(rows)
    donor_obs = ChunkedExpressionStore(h5_path, layer=insp.selected_layer).obs_frame
    donor_meta = donor_obs.groupby("donor_id", sort=True)[["arm"]].first().reset_index()
    ans = check_answerability(
        donor_meta, formula="~ arm", target_column="arm", unit_column="donor_id"
    )
    n_est = sum(
        1
        for r in rows
        if r["status"] == "estimated" and r["p_value"] is not None and r["q_value"] is not None
    )
    min_est_floor = int(0.8 * len(is_de))
    null_est_p = [
        float(r["p_value"])
        for r, de in zip(rows, is_de, strict=True)
        if (not de) and r["status"] == "estimated" and r["p_value"] is not None
    ]
    min_null_est_floor = int(0.8 * int(np.sum(~is_de)))
    called = np.array(
        [
            r["status"] == "estimated" and r["q_value"] is not None and float(r["q_value"]) <= 0.05
            for r in rows
        ],
        dtype=bool,
    )
    fdr = float(np.sum(called & ~is_de) / max(1, int(called.sum())))
    power = float(np.sum(called & is_de) / max(1, int(is_de.sum())))
    null_fpr = float(np.mean([p <= 0.05 for p in null_est_p])) if null_est_p else 1.0
    cond = float(ans["diagnostics"]["standardized_condition_number"])
    ok = (
        ans["answerable"]
        and (n_est >= min_est_floor)
        and (len(null_est_p) >= min_null_est_floor)
        and (fdr <= bounds.max_fdr)
        and (power >= bounds.min_power)
        and (null_fpr <= bounds.max_null_fpr)
        and (cond <= bounds.max_condition_number)
        and (res["cells_count_as_independent_donors"] is False)
        and (res["clinical_release_allowed"] is False)
    )
    return EvalCaseResult(
        case_id="bench_calibrated_scrna_de",
        category="calibrated_scrna_de",
        passed=ok,
        detail=(
            f"power={power:.3f}, fdr={fdr:.3f}, null_fpr={null_fpr:.3f}, "
            f"est={n_est}, null_est={len(null_est_p)}, cond={cond:.2f}, donors={res['donor_count']}"
        ),
    )


def _call_mcp_json(result: Any) -> dict[str, Any]:
    assert result.content, "Empty MCP tool response content"
    data = json.loads(result.content[0].text)
    assert isinstance(data, dict)
    return data


def _mcp_refused(result: Any) -> bool:
    if bool(result.isError):
        return True
    data = _call_mcp_json(result)
    return data.get("ok") is False


async def _run_stdio_governance_async(
    ws: Path,
) -> tuple[int, int, str, bool, str, str, str, bool, bool, bool]:
    init_workspace_policy(ws, "public_only")
    data_dir = ws / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(77)
    n_genes, n_donors = 40, 8
    counts = rng.negative_binomial(12.0, 12.0 / (12.0 + 150.0), size=(n_genes, n_donors))
    counts[:8, 4:] = rng.negative_binomial(12.0, 12.0 / (12.0 + 520.0), size=(8, 4))
    df_counts = pd.DataFrame(counts, columns=[f"S{i}" for i in range(n_donors)])
    df_counts.insert(0, "feature_id", [f"GENE_{i:03d}" for i in range(n_genes)])
    df_counts.to_csv(data_dir / "counts.csv", index=False)
    pd.DataFrame(
        {
            "donor_id": [f"EVAL_DONOR_{i:02d}" for i in range(n_donors)],
            "arm": ["ctrl"] * 4 + ["stim"] * 4,
            "batch": ["B1", "B2"] * 4,
        }
    ).to_csv(data_dir / "design.csv", index=False)

    sc_n_cells, sc_n_genes = 48, 20
    sc_counts = rng.negative_binomial(6.0, 6.0 / (6.0 + 18.0), size=(sc_n_cells, sc_n_genes)) + 1
    sc_donors = [f"EVAL_SCD_{i // 12:02d}" for i in range(sc_n_cells)]
    sc_arms = ["ctrl" if (i // 12) < 2 else "stim" for i in range(sc_n_cells)]
    sc_cts = ["MN" if (i % 12) < 10 else "Astro" for i in range(sc_n_cells)]
    sc_obs = pd.DataFrame(
        {"donor_id": sc_donors, "arm": sc_arms, "cell_type": sc_cts},
        index=[f"CELL_{i:03d}" for i in range(sc_n_cells)],
    )
    sc_var = pd.DataFrame(index=[f"SC_GENE_{i:03d}" for i in range(sc_n_genes)])
    ad.AnnData(
        X=sp.csr_matrix(sc_counts.astype(np.int32)),
        obs=sc_obs,
        var=sc_var,
        layers={"counts": sp.csr_matrix(sc_counts.astype(np.int32))},
    ).write_h5ad(data_dir / "scrna.h5ad")

    priv_a, pub_a = generate_ed25519_keypair()
    priv_r, pub_r = generate_ed25519_keypair()
    signer_a = TrustedSigner(
        key_id="eval-author", subject_id="eval-dr-a", role="author", public_key_pem=pub_a
    )
    signer_r = TrustedSigner(
        key_id="eval-reviewer", subject_id="eval-dr-r", role="reviewer", public_key_pem=pub_r
    )
    add_trusted_signer(ws, signer_a)
    add_trusted_signer(ws, signer_r)

    cli_bin = Path(sys.executable).with_name("devharness")
    params = StdioServerParameters(
        command=str(cli_bin) if cli_bin.exists() else sys.executable,
        args=(
            ["mcp", "--workspace", str(ws)]
            if cli_bin.exists()
            else [
                "-c",
                "from devharness.interfaces.cli import main; raise SystemExit(main())",
                "mcp",
                "--workspace",
                str(ws),
            ]
        ),
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            listed = await session.list_tools()
            tool_count = len(listed.tools)
            tools_bytes = len(
                canonical_json_bytes([t.model_dump(mode="json") for t in listed.tools])
            )

            await session.call_tool(
                "session_open", {"session_id": "s_eval", "title": "Eval Governance"}
            )
            insp = _call_mcp_json(
                await session.call_tool(
                    "intake_inspect",
                    {"session_id": "s_eval", "path": "data/counts.csv"},
                )
            )
            assert insp.get("count_1_verified") is True, insp

            aud = _call_mcp_json(
                await session.call_tool(
                    "design_audit",
                    {
                        "metadata_path": "data/design.csv",
                        "formula": "~ arm + batch",
                        "target_column": "arm",
                        "batch_columns": ["batch"],
                    },
                )
            )
            assert aud["answerability"]["answerable"] is True, aud

            await session.call_tool(
                "aim_propose",
                {
                    "session_id": "s_eval",
                    "aim_id": "aim_1",
                    "kind": "bulk_de",
                    "question": "Treatment effect across replicated donors",
                    "estimand": "log2FC",
                    "claim_type": "differential_expression",
                },
            )
            await session.call_tool(
                "aim_transition",
                {"session_id": "s_eval", "aim_id": "aim_1", "target_state": "E1"},
            )
            await session.call_tool(
                "aim_transition",
                {"session_id": "s_eval", "aim_id": "aim_1", "target_state": "E2"},
            )
            frozen = _call_mcp_json(
                await session.call_tool(
                    "plan_freeze",
                    {
                        "session_id": "s_eval",
                        "aim_id": "aim_1",
                        "kernel_id": "bulk_de",
                        "purpose": "confirmatory",
                        "parameters": {
                            "expression": "data/counts.csv",
                            "metadata": "data/design.csv",
                            "formula": "~ arm + batch",
                            "target_term": "arm",
                        },
                    },
                )
            )
            e5_blocked = await session.call_tool(
                "aim_transition",
                {
                    "session_id": "s_eval",
                    "aim_id": "aim_1",
                    "target_state": "E5",
                    "plan_id": frozen["plan_id"],
                },
            )
            e5_refused_without_sig = bool(e5_blocked.isError)
            assert e5_refused_without_sig

            srev = int(frozen["session_revision"])
            app_a = sign_approval(
                build_approval_payload(
                    plan_sha256=frozen["plan_sha256"],
                    plan_id=frozen["plan_id"],
                    session_id="s_eval",
                    revision=srev,
                    signer=signer_a,
                ),
                priv_a,
            )
            app_r = sign_approval(
                build_approval_payload(
                    plan_sha256=frozen["plan_sha256"],
                    plan_id=frozen["plan_id"],
                    session_id="s_eval",
                    revision=srev,
                    signer=signer_r,
                ),
                priv_r,
            )
            e5_ok = _call_mcp_json(
                await session.call_tool(
                    "aim_transition",
                    {
                        "session_id": "s_eval",
                        "aim_id": "aim_1",
                        "target_state": "E5",
                        "plan_id": frozen["plan_id"],
                        "approvals": [app_a.model_dump(mode="json"), app_r.model_dump(mode="json")],
                    },
                )
            )
            assert e5_ok["epistemic_state"] == "E5"

            run_out = _call_mcp_json(
                await session.call_tool(
                    "kernel_run",
                    {
                        "session_id": "s_eval",
                        "aim_id": "aim_1",
                        "plan_id": frozen["plan_id"],
                        "kernel_id": "bulk_de",
                        "purpose": "confirmatory",
                        "parameters": {
                            "expression": "data/counts.csv",
                            "metadata": "data/design.csv",
                            "formula": "~ arm + batch",
                            "target_term": "arm",
                        },
                    },
                )
            )
            assert run_out["status"] == "completed"

            rev = _call_mcp_json(
                await session.call_tool(
                    "critic_review",
                    {
                        "session_id": "s_eval",
                        "aim_id": "aim_1",
                        "run_id": run_out["run_id"],
                        "claim_type": "differential_expression",
                        "requested_tier": "L2",
                        "table_id": run_out["payload"]["table_id"],
                    },
                )
            )
            assert rev["verdict"] == "PASS"

            sealed = _call_mcp_json(
                await session.call_tool(
                    "aim_transition",
                    {
                        "session_id": "s_eval",
                        "aim_id": "aim_1",
                        "target_state": "E6",
                        "plan_id": frozen["plan_id"],
                        "run_id": run_out["run_id"],
                        "review_id": rev["review_id"],
                        "requested_tier": "L2",
                    },
                )
            )

            insp_sc = _call_mcp_json(
                await session.call_tool(
                    "intake_inspect",
                    {
                        "session_id": "s_eval",
                        "artifact_id": "in_scrna",
                        "path": "data/scrna.h5ad",
                    },
                )
            )
            assert insp_sc.get("count_1_verified") is True, insp_sc

            create_br = _call_mcp_json(
                await session.call_tool(
                    "branch_manage",
                    {
                        "session_id": "s_eval",
                        "action": "create",
                        "branch_id": "s_eval:qc_explore",
                        "parent_branch_id": "s_eval:main",
                        "title": "QC Exploration",
                        "reason": "Explore QC-filtered pseudobulk",
                        "from_run_id": run_out["run_id"],
                        "from_artifact_ids": ["in_scrna"],
                    },
                )
            )
            qc_out = _call_mcp_json(
                await session.call_tool(
                    "kernel_run",
                    {
                        "session_id": "s_eval",
                        "branch_id": "s_eval:qc_explore",
                        "kernel_id": "dataset_transform",
                        "purpose": "exploratory",
                        "step_name": "qc_filter_mn",
                        "parameters": {
                            "operation": "qc_filter",
                            "expression": "in_scrna",
                            "min_genes": 5,
                            "obs_in": {"cell_type": ["MN"]},
                            "group_column": "arm",
                        },
                    },
                )
            )
            qc_id = str(qc_out["payload"]["transformed_dataset_id"])
            pb_out = _call_mcp_json(
                await session.call_tool(
                    "kernel_run",
                    {
                        "session_id": "s_eval",
                        "branch_id": "s_eval:qc_explore",
                        "parent_run_id": qc_out["run_id"],
                        "kernel_id": "pseudobulk_aggregate",
                        "purpose": "exploratory",
                        "step_name": "donor_pseudobulk",
                        "parameters": {
                            "expression": qc_id,
                            "condition_column": "arm",
                            "unit_column": "donor_id",
                            "cell_type_column": "cell_type",
                            "min_cells_per_donor": 5,
                        },
                    },
                )
            )
            pb_counts_id = str(pb_out["payload"]["pseudobulk_counts_id"])
            multistep_ok = (
                bool(qc_out.get("ok"))
                and (qc_out.get("clinical_release_allowed") is False)
                and (qc_out["payload"].get("count_1_verified") is True)
                and (int(qc_out["payload"].get("n_obs_after", 0)) == 40)
                and bool(pb_out.get("ok"))
                and (pb_out.get("clinical_release_allowed") is False)
                and (pb_out["payload"].get("count_1_verified") is True)
                and (int(pb_out["payload"].get("donor_count", 0)) == 4)
            )

            bt_br = _call_mcp_json(
                await session.call_tool(
                    "branch_manage",
                    {
                        "session_id": "s_eval",
                        "action": "backtrack",
                        "branch_id": "s_eval:qc_alt",
                        "parent_branch_id": "s_eval:qc_explore",
                        "title": "QC Alternative",
                        "reason": "Re-branch from QC checkpoint",
                        "from_run_id": qc_out["run_id"],
                        "from_artifact_ids": [qc_id],
                        "retire_source": True,
                    },
                )
            )
            br_list = _call_mcp_json(
                await session.call_tool(
                    "branch_manage",
                    {"session_id": "s_eval", "action": "list"},
                )
            )
            br_status = {str(b["branch_id"]): str(b["status"]) for b in br_list["branches"]}
            branch_ok = (
                bool(create_br.get("ok"))
                and (create_br.get("clinical_release_allowed") is False)
                and (create_br.get("status") == "active")
                and bool(bt_br.get("ok"))
                and (bt_br.get("clinical_release_allowed") is False)
                and (bt_br["branch"]["status"] == "active")
                and (bt_br["retired_source"]["status"] == "retired")
                and (
                    br_status
                    == {
                        "s_eval:main": "active",
                        "s_eval:qc_explore": "retired",
                        "s_eval:qc_alt": "active",
                    }
                )
            )

            retired_refused = _mcp_refused(
                await session.call_tool(
                    "kernel_run",
                    {
                        "session_id": "s_eval",
                        "branch_id": "s_eval:qc_explore",
                        "kernel_id": "matrix_audit",
                        "purpose": "exploratory",
                        "parameters": {"expression": qc_id},
                    },
                )
            )
            post_cp_refused = _mcp_refused(
                await session.call_tool(
                    "kernel_run",
                    {
                        "session_id": "s_eval",
                        "branch_id": "s_eval:qc_alt",
                        "kernel_id": "matrix_audit",
                        "purpose": "exploratory",
                        "parameters": {"expression": pb_counts_id},
                    },
                )
            )
            cross_branch_refused = _mcp_refused(
                await session.call_tool(
                    "kernel_run",
                    {
                        "session_id": "s_eval",
                        "branch_id": "s_eval:main",
                        "kernel_id": "matrix_audit",
                        "purpose": "exploratory",
                        "parameters": {"expression": qc_id},
                    },
                )
            )
            cp_ok = _call_mcp_json(
                await session.call_tool(
                    "kernel_run",
                    {
                        "session_id": "s_eval",
                        "branch_id": "s_eval:qc_alt",
                        "parent_run_id": qc_out["run_id"],
                        "kernel_id": "matrix_audit",
                        "purpose": "exploratory",
                        "parameters": {"expression": qc_id},
                    },
                )
            )
            branch_isolation_ok = (
                retired_refused
                and post_cp_refused
                and cross_branch_refused
                and bool(cp_ok.get("ok"))
                and (cp_ok.get("clinical_release_allowed") is False)
            )
            return (
                tool_count,
                tools_bytes,
                str(sealed["claim_tier"]),
                e5_refused_without_sig,
                str(run_out["payload"]["table_id"]),
                str(run_out["payload"]["table_sha256"]),
                str(run_out["payload"].get("table_path", "")),
                multistep_ok,
                branch_ok,
                branch_isolation_ok,
            )


def _verify_mcp_workspace_custody(
    ws: Path, *, table_id: str, table_sha256: str, mcp_table_path: str
) -> tuple[bool, int, bool, int, bool]:
    """Verify ledger chain, ExecutionDAG root, and intact on-disk table_path + SHA-256."""
    state_dir = ws / ".devharness-daemon"
    ledger = CustodyLedger(state_dir / "devharness.sqlite3")
    chain_ok, chain_events, _head = ledger.verify_chain()
    dag = ExecutionDAG(state_dir / "dag")
    dag_ok, dag_nodes = dag.verify_root()

    with ledger.transaction() as conn:
        art = conn.execute(
            "SELECT relative_path, sha256 FROM artifacts WHERE artifact_id = ?",
            (table_id,),
        ).fetchone()
    if art is None:
        return chain_ok, chain_events, dag_ok, dag_nodes, False

    rel_path = str(art["relative_path"])
    ws_resolved = ws.resolve()
    disk_path = (ws_resolved / rel_path).resolve()
    mcp_path_ok = (
        bool(mcp_table_path.strip())
        and ("[REDACTED_PATH]" not in mcp_table_path)
        and (not Path(mcp_table_path).is_absolute())
        and ((ws_resolved / mcp_table_path).resolve() == disk_path)
    )
    table_ok = (
        bool(rel_path)
        and ("[REDACTED_PATH]" not in rel_path)
        and (not Path(rel_path).is_absolute())
        and disk_path.is_relative_to(ws_resolved)
        and disk_path.is_file()
        and sha256_file(disk_path) == str(art["sha256"]) == table_sha256
        and mcp_path_ok
    )
    if table_ok:
        validate_result_table(disk_path)
    return chain_ok, chain_events, dag_ok, dag_nodes, table_ok


def grade_mcp_stdio_governance_e2e(workdir: Path) -> EvalCaseResult:
    """Grade live STDIO MCP governance across E0->E6, multistep chain, & branch isolation."""
    ws = workdir.resolve() / "ws"
    (
        tool_count,
        tools_bytes,
        claim_tier,
        e5_refused,
        table_id,
        table_sha256,
        mcp_table_path,
        multistep_ok,
        branch_ok,
        branch_isolation_ok,
    ) = asyncio.run(_run_stdio_governance_async(ws))
    chain_ok, chain_events, dag_ok, dag_nodes, table_ok = _verify_mcp_workspace_custody(
        ws, table_id=table_id, table_sha256=table_sha256, mcp_table_path=mcp_table_path
    )
    ok = (
        (tool_count == 18)
        and (tools_bytes <= 25_600)
        and e5_refused
        and (claim_tier == "L2")
        and chain_ok
        and (chain_events >= 1)
        and dag_ok
        and (dag_nodes >= 1)
        and table_ok
        and multistep_ok
        and branch_ok
        and branch_isolation_ok
    )
    return EvalCaseResult(
        case_id="mcp_stdio_governance_e2e",
        category="mcp_stdio_governance",
        passed=ok,
        detail=(
            f"tools={tool_count}, tools_bytes={tools_bytes}, "
            f"e5_refused_without_sig={e5_refused}, claim_tier={claim_tier}, "
            f"chain_ok={chain_ok}({chain_events}), dag_ok={dag_ok}({dag_nodes}), "
            f"table_ok={table_ok}, multistep_ok={multistep_ok}, "
            f"branch_ok={branch_ok}, branch_isolation_ok={branch_isolation_ok}"
        ),
    )


def _grade_seqc_mix_pair(
    df: pd.DataFrame,
    ercc_truth: pd.DataFrame,
    bounds: EvalBounds,
    *,
    arm_a: str,
    arm_b: str,
) -> tuple[bool, int, float, float, int]:
    reps: dict[str, list[str]] = {}
    for col in df.columns:
        parts = str(col).split("_")
        if len(parts) >= 5 and parts[3] in (arm_a, arm_b):
            reps.setdefault(f"{parts[3]}_{parts[4]}", []).append(str(col))
    rep_names = sorted(reps)
    mat = np.column_stack([df[reps[k]].sum(axis=1).to_numpy(dtype=np.float64) for k in rep_names])

    is_ercc = df.index.astype(str).str.startswith("ERCC-")
    keep = np.zeros(len(df), dtype=bool)
    keep[is_ercc] = True
    keep[np.argsort(mat.sum(axis=1))[::-1][:1000]] = True
    kept_genes = [str(g) for g in df.index[keep].tolist()]
    tot_map = dict(zip((str(g) for g in df.index), mat.sum(axis=1), strict=True))

    sub_b_expressed = sorted(
        fid
        for fid in kept_genes
        if fid in ercc_truth.index
        and str(ercc_truth.loc[fid, "subgroup"]) == "B"
        and float(tot_map[fid]) >= 50.0
    )
    cal_controls = sub_b_expressed[::2]
    heldout_b = set(sub_b_expressed[1::2])

    meta = pd.DataFrame(
        {
            "aliquot_id": rep_names,
            "arm": [arm_a if r.startswith(f"{arm_a}_") else arm_b for r in rep_names],
        }
    )
    ans = check_answerability(meta, formula="~ arm", target_column="arm", unit_column="aliquot_id")
    if (
        not ans["answerable"]
        or float(ans["diagnostics"]["standardized_condition_number"]) > bounds.max_condition_number
    ):
        return False, 0, 0.0, 1.0, 0

    res = run_bulk_de(
        mat[keep],
        kept_genes,
        meta,
        formula="~ arm",
        target_term="arm",
        control_genes=cal_controls or None,
    )
    _ = canonical_json_bytes(res)
    _validate_de_rows_integrity(res["rows"])

    est: list[float] = []
    truth: list[float] = []
    heldout_b_p: list[float] = []
    for row in res["rows"]:
        fid = str(row["feature_id"])
        if row["status"] == "estimated" and row["p_value"] is not None and fid in heldout_b:
            heldout_b_p.append(float(row["p_value"]))
        if (
            fid in ercc_truth.index
            and row["status"] == "estimated"
            and row["effect"] is not None
            and float(tot_map[fid]) >= 50.0
        ):
            c1 = float(ercc_truth.loc[fid, "concentration in Mix 1 (attomoles/ul)"])
            c2 = float(ercc_truth.loc[fid, "concentration in Mix 2 (attomoles/ul)"])
            exp_ratio = (
                np.log2(c1 / c2)
                if (arm_a, arm_b) == ("A", "B")
                else np.log2((0.75 * c1 + 0.25 * c2) / (0.25 * c1 + 0.75 * c2))
            )
            est.append(-float(row["effect"]))
            truth.append(float(exp_ratio))
    rho = float(spearmanr(est, truth).statistic)
    fpr_b = float(np.mean([p <= 0.05 for p in heldout_b_p])) if heldout_b_p else 1.0
    ok = (
        (len(est) >= 35)
        and (rho >= 0.85)
        and (len(heldout_b_p) >= 5)
        and (fpr_b <= bounds.max_null_fpr)
        and (res["clinical_release_allowed"] is False)
    )
    return ok, len(est), rho, fpr_b, len(rep_names)


def grade_real_public_bulk_seqc(seqc_dir: Path, bounds: EvalBounds) -> EvalCaseResult:
    """Grade real public SEQC ILM_NYG bulk counts across A_vs_B, C_vs_D, & Mix A null."""
    counts_path = seqc_dir / "GSE47774_SEQC_ILM_NYG_all_counts.txt.gz"
    ercc_path = seqc_dir / "ERCC_Controls_Analysis.txt"
    df = pd.read_csv(counts_path, sep="\t", index_col=0)
    ercc_truth = pd.read_csv(ercc_path, sep="\t").set_index("ERCC ID")

    ok_ab, n_ab, rho_ab, fpr_ab, reps_ab = _grade_seqc_mix_pair(
        df, ercc_truth, bounds, arm_a="A", arm_b="B"
    )
    ok_cd, n_cd, rho_cd, fpr_cd, reps_cd = _grade_seqc_mix_pair(
        df, ercc_truth, bounds, arm_a="C", arm_b="D"
    )

    reps_a: dict[str, list[str]] = {}
    for col in df.columns:
        parts = str(col).split("_")
        if len(parts) >= 5 and parts[3] == "A":
            reps_a.setdefault(f"A_{parts[4]}", []).append(str(col))
    rep_a_names = sorted(reps_a)[:4]
    mat_a = np.column_stack(
        [df[reps_a[k]].sum(axis=1).to_numpy(dtype=np.float64) for k in rep_a_names]
    )
    top500_idx = np.argsort(mat_a.sum(axis=1))[::-1][:500]
    null_meta = pd.DataFrame({"aliquot_id": rep_a_names, "arm": ["N0", "N0", "N1", "N1"]})
    null_res = run_bulk_de(
        mat_a[top500_idx],
        [str(df.index[int(i)]) for i in top500_idx],
        null_meta,
        formula="~ arm",
        target_term="arm",
    )
    _ = canonical_json_bytes(null_res)
    _validate_de_rows_integrity(null_res["rows"])
    null_p = [
        float(r["p_value"])
        for r in null_res["rows"]
        if r["status"] == "estimated" and r["p_value"] is not None
    ]
    wald_p = [
        float(chi2.sf((float(r["effect"]) / float(r["se"])) ** 2, df=1))
        for r in null_res["rows"]
        if r["status"] == "estimated" and r.get("se") is not None and float(r["se"]) > 0.0
    ]
    within_null_fpr = float(np.mean([p <= 0.05 for p in null_p])) if null_p else 1.0
    within_wald_fpr = float(np.mean([p <= 0.05 for p in wald_p])) if wald_p else 1.0

    ok = (
        ok_ab
        and ok_cd
        and (len(null_p) >= 100)
        and (len(wald_p) >= 100)
        and (within_null_fpr <= bounds.max_null_fpr)
        and (within_wald_fpr <= bounds.max_null_fpr)
    )
    return EvalCaseResult(
        case_id="real_public_seqc_bulk_ercc",
        category="real_bulk_rnaseq",
        passed=ok,
        detail=(
            f"AB(n={n_ab},rho={rho_ab:.4f},fprB={fpr_ab:.3f},reps={reps_ab}), "
            f"CD(n={n_cd},rho={rho_cd:.4f},fprB={fpr_cd:.3f},reps={reps_cd}), "
            f"within_mix_null_fpr={within_null_fpr:.3f}, within_wald_fpr={within_wald_fpr:.3f}"
        ),
    )


def _extract_motor_neuron_counts(
    path: Path,
    *,
    cell_type: str,
    prefix: str,
    stage: str,
    gene_indices: list[int],
) -> tuple[sp.csr_matrix, pd.DataFrame]:
    store = ChunkedExpressionStore(path, layer="counts")
    obs = store.obs_frame
    mask = (obs["celltypes"].astype(str) == cell_type).to_numpy()
    sub_blocks: list[sp.csr_matrix] = []
    sub_obs_parts: list[pd.DataFrame] = []
    off = 0
    for blk in store.iter_csr_blocks(block_rows=4096):
        m = mask[off : off + blk.shape[0]]
        if np.any(m):
            sliced = blk[m][:, gene_indices].tocsr()
            sub_blocks.append(sliced)
            part = obs.iloc[off : off + blk.shape[0]].loc[m].copy()
            sub_obs_parts.append(part)
        off += blk.shape[0]
    counts = sp.vstack(sub_blocks).tocsr()
    meta_sub = pd.concat(sub_obs_parts, axis=0)
    obs_out = pd.DataFrame(
        {
            "donor_id": [f"{prefix}_{b}" for b in meta_sub["batch_id"].astype(str)],
            "stage": [stage] * len(meta_sub),
            "chemistry": meta_sub["10X"].astype(str).tolist(),
            "sequencer": meta_sub["Sequencer"].astype(str).tolist(),
            "cell_type": [cell_type] * len(meta_sub),
        },
        index=[f"{prefix}_{i}" for i in range(len(meta_sub))],
    )
    return counts, obs_out


def grade_real_public_scrna_e09_e10(
    inputs_dir: Path, workdir: Path, bounds: EvalBounds | None = None
) -> EvalCaseResult:
    """Grade real public E9.5 vs E10.5 scRNA motor neurons via run_scrna_pseudobulk_dreamlet."""
    active_bounds = bounds or EvalBounds()
    e09_path = inputs_dir / "e09_integrated.h5ad"
    e10_path = inputs_dir / "e10_integrated.h5ad"
    insp9 = inspect_expression_artifact(e09_path)
    insp10 = inspect_expression_artifact(e10_path)
    if (
        not insp9.count_1_verified
        or not insp10.count_1_verified
        or insp9.selected_layer != "counts"
        or insp10.selected_layer != "counts"
    ):
        return EvalCaseResult(
            case_id="real_public_scrna_e09_e10",
            category="real_scrna_seq",
            passed=False,
            detail=(
                f"COUNT-1 failed: e09=({insp9.selected_layer},{insp9.count_1_verified}), "
                f"e10=({insp10.selected_layer},{insp10.count_1_verified})"
            ),
        )

    s9 = ChunkedExpressionStore(e09_path, layer="counts")
    s10 = ChunkedExpressionStore(e10_path, layer="counts")
    pos9 = {g: i for i, g in enumerate(s9.var_names)}
    pos10 = {g: i for i, g in enumerate(s10.var_names)}
    common = sorted(set(pos9) & set(pos10))
    idx9_all = [pos9[g] for g in common]
    idx10_all = [pos10[g] for g in common]

    # Pre-scan top 500 common expressed genes + biological maturation markers.
    mn_label = "Neuroblast: Motor neuron"
    markers = ("Nr2f2", "Gap43", "Stmn2", "Ina")
    sums = np.zeros(len(common), dtype=np.float64)
    for st, idxs in ((s9, idx9_all), (s10, idx10_all)):
        m_all = (st.obs_frame["celltypes"].astype(str) == mn_label).to_numpy()
        off = 0
        for blk in st.iter_csr_blocks(block_rows=4096):
            m = m_all[off : off + blk.shape[0]]
            if np.any(m):
                sums += np.asarray(blk[m][:, idxs].sum(axis=0)).ravel()
            off += blk.shape[0]
    top_pos = np.argsort(sums)[::-1][:500]
    top_genes = list(
        dict.fromkeys(
            [common[int(i)] for i in top_pos] + [m for m in markers if m in pos9 and m in pos10]
        )
    )
    c9, o9 = _extract_motor_neuron_counts(
        e09_path,
        cell_type=mn_label,
        prefix="e09",
        stage="E9.5",
        gene_indices=[pos9[g] for g in top_genes],
    )
    c10, o10 = _extract_motor_neuron_counts(
        e10_path,
        cell_type=mn_label,
        prefix="e10",
        stage="E10.5",
        gene_indices=[pos10[g] for g in top_genes],
    )

    merged_counts = sp.vstack([c9, c10]).tocsr()
    merged_obs = pd.concat([o9, o10], axis=0)
    workdir.mkdir(parents=True, exist_ok=True)
    compact_h5ad = workdir / "e09_e10_motor_neuron.h5ad"
    ad.AnnData(
        X=merged_counts.astype(np.int32),
        obs=merged_obs,
        var=pd.DataFrame(index=top_genes),
        layers={"counts": merged_counts.astype(np.int32)},
    ).write_h5ad(compact_h5ad)

    res = run_scrna_pseudobulk_dreamlet(
        compact_h5ad,
        condition_column="stage",
        numerator="E10.5",
        denominator="E9.5",
        unit_column="donor_id",
        cell_type_column="cell_type",
        target_cell_type=mn_label,
        covariates=("chemistry", "sequencer"),
        layer="counts",
        min_cells_per_donor=30,
        compute_lodo=False,
    )
    _ = canonical_json_bytes(res)
    _validate_de_rows_integrity(res["rows"])
    rmap = {str(r["feature_id"]): r for r in res["rows"]}
    markers_ok = all(
        m in rmap
        and rmap[m]["status"] == "estimated"
        and float(rmap[m]["effect"]) > 0.0
        and float(rmap[m]["q_value"]) <= 0.05
        for m in markers
    )
    formula_str = str(res.get("formula", ""))
    formula_ok = "C(chemistry)" in formula_str and "C(sequencer)" in formula_str

    null_h5ad = workdir / "e09_within_stage_null.h5ad"
    o9_null = o9.copy()
    o9_null["null_arm"] = [
        "N0" if did in ("e09_ds1", "e09_ds2", "e09_ds6") else "N1" for did in o9_null["donor_id"]
    ]
    ad.AnnData(
        X=c9.astype(np.int32),
        obs=o9_null,
        var=pd.DataFrame(index=top_genes),
        layers={"counts": c9.astype(np.int32)},
    ).write_h5ad(null_h5ad)
    null_res = run_scrna_pseudobulk_dreamlet(
        null_h5ad,
        condition_column="null_arm",
        numerator="N1",
        denominator="N0",
        unit_column="donor_id",
        cell_type_column="cell_type",
        target_cell_type=mn_label,
        covariates=("chemistry",),
        layer="counts",
        min_cells_per_donor=30,
        compute_lodo=False,
    )
    _ = canonical_json_bytes(null_res)
    if any(r["status"] == "estimated" for r in null_res["rows"]):
        _validate_de_rows_integrity(null_res["rows"])
    null_p = [
        float(r["p_value"])
        for r in null_res["rows"]
        if r["status"] == "estimated" and r["p_value"] is not None
    ]
    within_e95_null_fpr = float(np.mean([p <= 0.05 for p in null_p])) if null_p else 1.0

    n_est = sum(1 for r in res["rows"] if r["status"] == "estimated")
    n_sig = sum(1 for r in res["rows"] if r["q_value"] is not None and float(r["q_value"]) <= 0.05)
    ok = (
        (n_est >= 450)
        and (n_sig >= 10)
        and (len(null_p) >= 100)
        and formula_ok
        and markers_ok
        and (within_e95_null_fpr <= active_bounds.max_null_fpr)
        and (res["cells_count_as_independent_donors"] is False)
        and (res["clinical_release_allowed"] is False)
    )
    return EvalCaseResult(
        case_id="real_public_scrna_e09_e10",
        category="real_scrna_seq",
        passed=ok,
        detail=(
            f"donors={res['donor_count']}, n_cells={res['n_cells_observed']}, "
            f"est={n_est}, sig_q05={n_sig}, null_est={len(null_p)}, markers_ok={markers_ok}, "
            f"within_e95_null_fpr={within_e95_null_fpr:.3f}, formula={formula_str}"
        ),
    )
