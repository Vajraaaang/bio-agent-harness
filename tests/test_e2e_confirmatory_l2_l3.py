"""Milestone 2 E2E confirmatory tests strictly via STDIO MCP: E0->E5->E3->E6 (L2 & L3)."""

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

from devharness.custody.epistemic import evaluate_stopping
from devharness.custody.ledger import CustodyLedger
from devharness.custody.policy import init_workspace_policy
from devharness.custody.trust import (
    TrustedSigner,
    build_approval_payload,
    generate_ed25519_keypair,
    sign_approval,
)


def _text_json(res: mcp_types.CallToolResult) -> dict[str, Any]:
    for block in res.content:
        if isinstance(block, mcp_types.TextContent):
            return dict(json.loads(block.text))
    raise AssertionError("Expected TextContent in MCP response")


async def _run_stdio_e0_e5_e3_e6(ws: Path) -> None:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "devharness.interfaces.cli", "mcp", "--workspace", str(ws)],
    )
    async with stdio_client(params) as (read_stream, write_stream):
        async with ClientSession(read_stream, write_stream) as session:
            await session.initialize()
            await session.call_tool("session_open", {"session_id": "s_conf", "title": "L3 Study"})
            await session.call_tool(
                "aim_propose",
                {
                    "session_id": "s_conf",
                    "aim_id": "aim_l3",
                    "kind": "bulk_de",
                    "question": "Reproducible stimulation markers across two independent cohorts",
                    "estimand": "log2FC",
                    "claim_type": "differential_expression",
                },
            )
            await session.call_tool(
                "aim_propose",
                {
                    "session_id": "s_conf",
                    "aim_id": "aim_confounded",
                    "kind": "bulk_de",
                    "question": "Confounded arm effect",
                    "estimand": "log2FC",
                    "claim_type": "differential_expression",
                },
            )
            conf_audit = _text_json(
                await session.call_tool(
                    "design_audit",
                    {
                        "metadata_path": "data/confounded_meta.csv",
                        "formula": "~ arm + batch",
                        "target_column": "arm",
                        "batch_columns": ["batch"],
                    },
                )
            )
            assert conf_audit["answerability"]["answerable"] is False
            await session.call_tool(
                "aim_transition",
                {
                    "session_id": "s_conf",
                    "aim_id": "aim_confounded",
                    "target_state": "E_ABSTAIN",
                    "reason": ",".join(conf_audit["answerability"]["refusal_codes"]),
                },
            )

            prim_params = {
                "expression": "data/primary_counts.csv",
                "metadata": "data/primary_meta.csv",
                "formula": "~ arm + batch",
                "target_term": "arm",
                "batch_columns": ["batch"],
            }
            frozen = _text_json(
                await session.call_tool(
                    "plan_freeze",
                    {
                        "session_id": "s_conf",
                        "aim_id": "aim_l3",
                        "kernel_id": "bulk_de",
                        "purpose": "confirmatory",
                        "design_regime": "two_arm_independent_counts",
                        "parameters": prim_params,
                    },
                )
            )
            assert frozen["calibration_status"] == "calibrated_L2"

            # E0 -> E5 via Ed25519 approval on frozen plan BEFORE executing kernel_run
            priv, pub = generate_ed25519_keypair()
            signer = TrustedSigner(
                key_id="op-l3", subject_id="lead-scientist", role="operator", public_key_pem=pub
            )
            app = sign_approval(
                build_approval_payload(
                    plan_sha256=frozen["plan_sha256"],
                    plan_id=frozen["plan_id"],
                    session_id="s_conf",
                    revision=1,
                    signer=signer,
                ),
                priv,
            )
            e5 = _text_json(
                await session.call_tool(
                    "aim_transition",
                    {
                        "session_id": "s_conf",
                        "aim_id": "aim_l3",
                        "target_state": "E5",
                        "plan_id": frozen["plan_id"],
                        "approval": app.model_dump(mode="json"),
                        "signer": signer.model_dump(mode="json"),
                    },
                )
            )
            assert e5["epistemic_state"] == "E5"

            prim_run = _text_json(
                await session.call_tool(
                    "kernel_run",
                    {
                        "session_id": "s_conf",
                        "aim_id": "aim_l3",
                        "plan_id": frozen["plan_id"],
                        "kernel_id": "bulk_de",
                        "purpose": "confirmatory",
                        "design_regime": "two_arm_independent_counts",
                        "parameters": prim_params,
                    },
                )
            )
            assert prim_run["ok"] is True and prim_run["plan_id"] == frozen["plan_id"]

            # E5 -> E3 post-execution with completed run_id
            e3 = _text_json(
                await session.call_tool(
                    "aim_transition",
                    {
                        "session_id": "s_conf",
                        "aim_id": "aim_l3",
                        "target_state": "E3",
                        "run_id": prim_run["run_id"],
                    },
                )
            )
            assert e3["epistemic_state"] == "E3"

            ext_run = _text_json(
                await session.call_tool(
                    "kernel_run",
                    {
                        "session_id": "s_conf",
                        "kernel_id": "bulk_de",
                        "purpose": "confirmatory",
                        "design_regime": "two_arm_independent_counts",
                        "parameters": {
                            "expression": "data/external_counts.csv",
                            "metadata": "data/external_meta.csv",
                            "formula": "~ arm + batch",
                            "target_term": "arm",
                            "batch_columns": ["batch"],
                        },
                    },
                )
            )
            assert ext_run["ok"] is True

            # Verify L2 critic review and L3 external cohort corroboration -> E6
            rev_l2 = _text_json(
                await session.call_tool(
                    "critic_review",
                    {
                        "session_id": "s_conf",
                        "aim_id": "aim_l3",
                        "run_id": prim_run["run_id"],
                        "table_id": prim_run["payload"]["table_id"],
                        "claim_type": "differential_expression",
                        "requested_tier": "L2",
                    },
                )
            )
            assert rev_l2["verdict"] == "PASS" and rev_l2["claim_tier"] == "L2"

            rev_l3 = _text_json(
                await session.call_tool(
                    "critic_review",
                    {
                        "session_id": "s_conf",
                        "aim_id": "aim_l3",
                        "run_id": prim_run["run_id"],
                        "table_id": prim_run["payload"]["table_id"],
                        "external_table_id": ext_run["payload"]["table_id"],
                        "claim_type": "differential_expression",
                        "requested_tier": "L3",
                    },
                )
            )
            assert rev_l3["verdict"] == "PASS" and rev_l3["claim_tier"] == "L3"
            assert rev_l3["corroboration"]["corroborated"] is True

            e6 = _text_json(
                await session.call_tool(
                    "aim_transition",
                    {
                        "session_id": "s_conf",
                        "aim_id": "aim_l3",
                        "target_state": "E6",
                        "run_id": prim_run["run_id"],
                        "review_id": rev_l3["review_id"],
                        "requested_tier": "L3",
                    },
                )
            )
            assert e6["epistemic_state"] == "E6" and e6["claim_tier"] == "L3"
            assert e6["clinical_release_allowed"] is False


def test_e2e_confirmatory_l2_to_l3_and_confounded_abstention_stdio_mcp() -> None:
    n_genes, n_donors = 100, 10
    with tempfile.TemporaryDirectory(prefix="dh_l3_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        (ws / "data").mkdir(parents=True)

        for tag, seed in (("primary", 1), ("external", 2)):
            r_local = np.random.default_rng(seed)
            c = r_local.negative_binomial(12.0, 12.0 / (12.0 + 120.0), size=(n_genes, n_donors))
            c[:12, 5:] *= 3
            df = pd.DataFrame(c, columns=[f"S{i}" for i in range(n_donors)])
            df.insert(0, "gene_id", [f"GENE{i:03d}" for i in range(n_genes)])
            df.to_csv(ws / "data" / f"{tag}_counts.csv", index=False)

            pd.DataFrame(
                {
                    "donor_id": [f"D_{tag}_{i}" for i in range(n_donors)],
                    "arm": ["ctrl"] * 5 + ["stim"] * 5,
                    "batch": ["B1", "B2"] * 5,
                }
            ).to_csv(ws / "data" / f"{tag}_meta.csv", index=False)

        pd.DataFrame(
            {
                "donor_id": [f"D_conf_{i}" for i in range(6)],
                "arm": ["ctrl"] * 3 + ["stim"] * 3,
                "batch": ["B1"] * 3 + ["B2"] * 3,
            }
        ).to_csv(ws / "data" / "confounded_meta.csv", index=False)

        asyncio.run(_run_stdio_e0_e5_e3_e6(ws))
        ledger = CustodyLedger(ws / ".devharness-daemon" / "devharness.sqlite3")
        stop = evaluate_stopping(ledger, session_id="s_conf")
        assert stop["ready_to_seal"] is True
        assert stop["clinical_release_allowed"] is False
