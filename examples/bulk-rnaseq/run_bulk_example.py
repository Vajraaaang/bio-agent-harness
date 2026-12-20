"""Runnable DevHarness V2 bulk RNA-seq confirmatory walkthrough strictly via STDIO MCP."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

import mcp.types as mcp_types
import numpy as np
import pandas as pd
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import devharness
from devharness.custody.canonical import canonical_json_bytes
from devharness.custody.policy import init_workspace_policy
from devharness.custody.trust import (
    TrustedSigner,
    build_approval_payload,
    generate_ed25519_keypair,
    init_trust_store,
    sign_approval,
)


def _text_json(res: mcp_types.CallToolResult) -> dict[str, Any]:
    for block in res.content:
        if isinstance(block, mcp_types.TextContent):
            return dict(json.loads(block.text))
    raise AssertionError("Expected TextContent in MCP tool response")


async def _exploratory_seal(session: ClientSession, params: dict[str, Any]) -> str:
    """Demonstrate the separate exploratory route after the approved run is sealed."""
    aim = {"session_id": "bulk-ex", "aim_id": "explore"}
    proposed = _text_json(
        await session.call_tool(
            "aim_propose",
            {
                **aim,
                "question": "Explore stimulation effect adjusted for batch",
                "estimand": "log2FC",
                "kind": "bulk_de",
                "claim_type": "differential_expression",
            },
        )
    )
    assert proposed["epistemic_state"] == "E0"
    for state in ("E1", "E2"):
        transition = _text_json(
            await session.call_tool("aim_transition", {**aim, "target_state": state})
        )
        assert transition["epistemic_state"] == state
    run = _text_json(
        await session.call_tool(
            "kernel_run",
            {
                **aim,
                "purpose": "exploratory",
                "kernel_id": "bulk_de",
                "parameters": params,
                "operator_acknowledged_l1": True,
                "wait_sec": 30.0,
            },
        )
    )
    assert run["ok"] and run["evidence_tier"] == "L1"
    subject = {**aim, "run_id": run["run_id"]}
    e3 = _text_json(await session.call_tool("aim_transition", {**subject, "target_state": "E3"}))
    assert e3["epistemic_state"] == "E3"
    review = _text_json(
        await session.call_tool(
            "critic_review",
            {
                **subject,
                "table_id": run["payload"]["table_id"],
                "claim_type": "differential_expression",
                "requested_tier": "L1",
            },
        )
    )
    assert review["verdict"] == "PASS" and review["claim_tier"] == "L1"
    sealed = _text_json(
        await session.call_tool(
            "aim_transition",
            {
                **subject,
                "target_state": "E6",
                "review_id": review["review_id"],
                "requested_tier": "L1",
            },
        )
    )
    assert sealed["epistemic_state"] == "E6" and sealed["clinical_release_allowed"] is False
    return str(sealed["claim_tier"])


async def _run_stdio_walkthrough() -> dict[str, Any]:
    rng = np.random.default_rng(2026)
    n_genes, n_donors = 80, 8
    counts = rng.negative_binomial(12.0, 12.0 / (12.0 + 120.0), size=(n_genes, n_donors))
    counts[:10, 4:] *= 3

    with tempfile.TemporaryDirectory(prefix="dh_ex_bulk_") as tmpdir:
        ws = Path(tmpdir).resolve() / "workspace"
        init_workspace_policy(ws, "public_only")
        priv_a, pub_a = generate_ed25519_keypair()
        priv_r, pub_r = generate_ed25519_keypair()
        signer_a = TrustedSigner(
            key_id="op-author", subject_id="analyst-1", role="author", public_key_pem=pub_a
        )
        signer_r = TrustedSigner(
            key_id="op-reviewer", subject_id="reviewer-1", role="reviewer", public_key_pem=pub_r
        )
        init_trust_store(ws, [signer_a, signer_r])
        (ws / "data").mkdir(parents=True)

        count_df = pd.DataFrame(counts, columns=[f"S{i}" for i in range(n_donors)])
        count_df.insert(0, "gene_id", [f"GENE{i:03d}" for i in range(n_genes)])
        count_df.to_csv(ws / "data" / "counts.csv", index=False)

        meta_df = pd.DataFrame(
            {
                "sample_id": count_df.columns[1:],
                "donor_id": [f"DONOR_{i:02d}" for i in range(n_donors)],
                "arm": ["ctrl"] * 4 + ["stim"] * 4,
                "batch": ["B1", "B2"] * 4,
            }
        )
        meta_df.to_csv(ws / "data" / "metadata.csv", index=False)

        params = StdioServerParameters(
            # MCP strips PYTHONPATH by default. Run the same source as this client.
            env={"PYTHONPATH": str(Path(devharness.__file__).resolve().parents[1])},
            command=sys.executable,
            args=["-m", "devharness.interfaces.cli", "mcp", "--workspace", str(ws)],
        )
        async with stdio_client(params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                listed = await session.list_tools()
                tools_bytes = canonical_json_bytes(
                    [t.model_dump(mode="json") for t in listed.tools]
                )
                assert len(listed.tools) == 18 and len(tools_bytes) <= 25_600

                await session.call_tool(
                    "session_open", {"session_id": "bulk-ex", "title": "Bulk STDIO Example"}
                )
                intake = _text_json(
                    await session.call_tool(
                        "intake_inspect",
                        {
                            "session_id": "bulk-ex",
                            "artifact_id": "art_counts",
                            "path": "data/counts.csv",
                        },
                    )
                )
                audit = _text_json(
                    await session.call_tool(
                        "design_audit",
                        {
                            "metadata_path": "data/metadata.csv",
                            "formula": "~ arm + batch",
                            "target_column": "arm",
                            "batch_columns": ["batch"],
                        },
                    )
                )
                assert audit["answerability"]["answerable"] is True

                # E0 -> plan_freeze -> Ed25519 approve -> E5 -> kernel_run -> E3 -> critic -> E6
                await session.call_tool(
                    "aim_propose",
                    {
                        "session_id": "bulk-ex",
                        "aim_id": "aim_bulk",
                        "kind": "bulk_de",
                        "question": "Stimulation effect adjusted for batch",
                        "estimand": "log2FC",
                        "claim_type": "differential_expression",
                        "parent_artifact_ids": [intake["artifact_id"]],
                    },
                )
                de_params = {
                    "expression": "data/counts.csv",
                    "metadata": "data/metadata.csv",
                    "formula": "~ arm + batch",
                    "target_term": "arm",
                    "batch_columns": ["batch"],
                }
                await session.call_tool(
                    "aim_transition",
                    {"session_id": "bulk-ex", "aim_id": "aim_bulk", "target_state": "E1"},
                )
                frozen = _text_json(
                    await session.call_tool(
                        "plan_freeze",
                        {
                            "session_id": "bulk-ex",
                            "aim_id": "aim_bulk",
                            "kernel_id": "bulk_de",
                            "purpose": "confirmatory",
                            "operator_acknowledged_l1": True,
                            "design_regime": "two_arm_independent_counts",
                            "parameters": de_params,
                        },
                    )
                )
                assert frozen["calibration_status"] == "operator_acknowledged_L1"
                unsigned = await session.call_tool(
                    "aim_transition",
                    {
                        "session_id": "bulk-ex",
                        "aim_id": "aim_bulk",
                        "target_state": "E5",
                        "plan_id": frozen["plan_id"],
                    },
                )
                assert unsigned.isError and "approval" in str(unsigned.content).lower()
                app_a = sign_approval(
                    build_approval_payload(
                        plan_sha256=frozen["plan_sha256"],
                        plan_id=frozen["plan_id"],
                        session_id="bulk-ex",
                        revision=int(frozen["session_revision"]),
                        signer=signer_a,
                    ),
                    priv_a,
                )
                app_r = sign_approval(
                    build_approval_payload(
                        plan_sha256=frozen["plan_sha256"],
                        plan_id=frozen["plan_id"],
                        session_id="bulk-ex",
                        revision=int(frozen["session_revision"]),
                        signer=signer_r,
                    ),
                    priv_r,
                )
                e5 = _text_json(
                    await session.call_tool(
                        "aim_transition",
                        {
                            "session_id": "bulk-ex",
                            "aim_id": "aim_bulk",
                            "target_state": "E5",
                            "plan_id": frozen["plan_id"],
                            "approvals": [
                                app_a.model_dump(mode="json"),
                                app_r.model_dump(mode="json"),
                            ],
                        },
                    )
                )
                assert e5["epistemic_state"] == "E5"

                run_out = _text_json(
                    await session.call_tool(
                        "kernel_run",
                        {
                            "session_id": "bulk-ex",
                            "aim_id": "aim_bulk",
                            "plan_id": frozen["plan_id"],
                            "kernel_id": "bulk_de",
                            "purpose": "confirmatory",
                            "operator_acknowledged_l1": True,
                            "design_regime": "two_arm_independent_counts",
                            "parameters": de_params,
                            "wait_sec": 30.0,
                        },
                    )
                )
                assert run_out["ok"] is True
                assert run_out["calibration_status"] == "operator_acknowledged_L1"
                assert run_out["evidence_tier"] == "L1"
                e3 = _text_json(
                    await session.call_tool(
                        "aim_transition",
                        {
                            "session_id": "bulk-ex",
                            "aim_id": "aim_bulk",
                            "target_state": "E3",
                            "run_id": run_out["run_id"],
                        },
                    )
                )
                assert e3["epistemic_state"] == "E3"

                table_id = run_out["payload"]["table_id"]
                page = _text_json(
                    await session.call_tool(
                        "query_table",
                        {"table_id": table_id, "order_by": "q_value", "limit": 5},
                    )
                )
                plot_res = await session.call_tool(
                    "plot_render",
                    {
                        "session_id": "bulk-ex",
                        "chart_type": "volcano",
                        "title": "Bulk DE Volcano",
                        "table_id": table_id,
                    },
                )
                denied = _text_json(
                    await session.call_tool(
                        "critic_review",
                        {
                            "session_id": "bulk-ex",
                            "aim_id": "aim_bulk",
                            "run_id": run_out["run_id"],
                            "table_id": table_id,
                            "claim_type": "differential_expression",
                            "requested_tier": "L2",
                        },
                    )
                )
                assert denied["verdict"] == "VETO" and denied["claim_tier"] == "none"
                rev = _text_json(
                    await session.call_tool(
                        "critic_review",
                        {
                            "session_id": "bulk-ex",
                            "aim_id": "aim_bulk",
                            "run_id": run_out["run_id"],
                            "table_id": table_id,
                            "claim_type": "differential_expression",
                            "requested_tier": "L1",
                        },
                    )
                )
                sealed = _text_json(
                    await session.call_tool(
                        "aim_transition",
                        {
                            "session_id": "bulk-ex",
                            "aim_id": "aim_bulk",
                            "target_state": "E6",
                            "run_id": run_out["run_id"],
                            "review_id": rev["review_id"],
                            "requested_tier": "L1",
                        },
                    )
                )
                assert sealed["epistemic_state"] == "E6" and sealed["claim_tier"] == "L1"
                assert rev["verdict"] == "PASS" and rev["claim_tier"] == "L1"
                assert not plot_res.isError
                exploratory = await _exploratory_seal(session, de_params)
                assert "v2_prospective_authority_retired" in denied["holds"]
                return {
                    "calibration_status": run_out["calibration_status"],
                    "e5_refused_without_sig": unsigned.isError,
                    "exploratory_seal": exploratory,
                    "retired_tier_holds": denied["holds"],
                    "tools_count": len(listed.tools),
                    "tools_list_bytes": len(tools_bytes),
                    "epistemic_path": ["E0", "E1", "E5", "E3", sealed["epistemic_state"]],
                    "table_rows_preview": page["rows"],
                    "plot_content_types": [b.type for b in plot_res.content],
                    "critic_verdict": rev["verdict"],
                    "sealed_state": sealed["epistemic_state"],
                    "claim_tier": sealed["claim_tier"],
                    "clinical_release_allowed": sealed["clinical_release_allowed"],
                }


def run_walkthrough() -> dict[str, Any]:
    """Execute the STDIO MCP bulk RNA-seq pipeline inside an isolated workspace."""
    return asyncio.run(_run_stdio_walkthrough())


if __name__ == "__main__":
    print(json.dumps(run_walkthrough(), indent=2))
