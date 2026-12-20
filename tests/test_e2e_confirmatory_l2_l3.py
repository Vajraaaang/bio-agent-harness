"""End-to-end confirmatory tests strictly via STDIO MCP: E0->E5->E3->E6 (L1, retired L2 & L3)."""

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
from devharness.bio.critic import corroborate_external_cohort
from devharness.custody.canonical import sha256_file
from devharness.custody.epistemic import evaluate_stopping
from devharness.custody.ledger import CustodyLedger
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
    raise AssertionError("Expected TextContent in MCP response")


QUESTION = "Reproducible stimulation markers across two independent cohorts"
OTHER = "Independent replication cohort stimulation markers"


async def _run_stdio_e0_e5_e3_e6(ws: Path, peer_question: str) -> list[dict[str, Any]]:
    params = StdioServerParameters(
        # MCP strips PYTHONPATH by default. Run the same source as this client.
        env={"PYTHONPATH": str(Path(devharness.__file__).resolve().parents[1])},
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
                    "question": QUESTION,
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
            abstention = await session.call_tool(
                "aim_transition",
                {
                    "session_id": "s_conf",
                    "aim_id": "aim_confounded",
                    "target_state": "E_ABSTAIN",
                    "reason": ",".join(conf_audit["answerability"]["refusal_codes"]),
                },
            )

            assert _text_json(abstention)["epistemic_state"] == "E_ABSTAIN"
            prim_params = {
                "expression": "data/primary_counts.csv",
                "metadata": "data/primary_meta.csv",
                "formula": "~ arm + batch",
                "target_term": "arm",
                "batch_columns": ["batch"],
            }
            await session.call_tool(
                "aim_transition",
                {"session_id": "s_conf", "aim_id": "aim_l3", "target_state": "E1"},
            )
            frozen = _text_json(
                await session.call_tool(
                    "plan_freeze",
                    {
                        "session_id": "s_conf",
                        "aim_id": "aim_l3",
                        "kernel_id": "bulk_de",
                        "purpose": "confirmatory",
                        "operator_acknowledged_l1": True,
                        "design_regime": "two_arm_independent_counts",
                        "parameters": prim_params,
                    },
                )
            )
            assert frozen["calibration_status"] == "operator_acknowledged_L1"
            # E1 -> E5 via dual Ed25519 approvals from trust store BEFORE executing kernel_run
            priv_a, pub_a = generate_ed25519_keypair()
            priv_r, pub_r = generate_ed25519_keypair()
            signer_a = TrustedSigner(
                key_id="op-a", subject_id="lead-scientist", role="author", public_key_pem=pub_a
            )
            signer_r = TrustedSigner(
                key_id="op-r", subject_id="stats-reviewer", role="reviewer", public_key_pem=pub_r
            )
            init_trust_store(ws, [signer_a, signer_r])
            unsigned = await session.call_tool(
                "aim_transition",
                {
                    "session_id": "s_conf",
                    "aim_id": "aim_l3",
                    "target_state": "E5",
                    "plan_id": frozen["plan_id"],
                },
            )
            assert unsigned.isError and "approval" in str(unsigned.content).lower()

            app_a = sign_approval(
                build_approval_payload(
                    plan_sha256=frozen["plan_sha256"],
                    plan_id=frozen["plan_id"],
                    session_id="s_conf",
                    revision=int(frozen["session_revision"]),
                    signer=signer_a,
                ),
                priv_a,
            )
            app_r = sign_approval(
                build_approval_payload(
                    plan_sha256=frozen["plan_sha256"],
                    plan_id=frozen["plan_id"],
                    session_id="s_conf",
                    revision=int(frozen["session_revision"]),
                    signer=signer_r,
                ),
                priv_r,
            )
            e5 = _text_json(
                await session.call_tool(
                    "aim_transition",
                    {
                        "session_id": "s_conf",
                        "aim_id": "aim_l3",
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

            prim_run = _text_json(
                await session.call_tool(
                    "kernel_run",
                    {
                        "session_id": "s_conf",
                        "aim_id": "aim_l3",
                        "plan_id": frozen["plan_id"],
                        "kernel_id": "bulk_de",
                        "purpose": "confirmatory",
                        "operator_acknowledged_l1": True,
                        "design_regime": "two_arm_independent_counts",
                        "parameters": prim_params,
                    },
                )
            )
            assert prim_run["ok"] is True and prim_run["plan_id"] == frozen["plan_id"]

            # E3 records the completed run bound to the current E5 approvals.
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

            await session.call_tool(
                "aim_propose",
                {
                    "session_id": "s_conf",
                    "aim_id": "aim_l3_ext",
                    "kind": "bulk_de",
                    "question": peer_question,
                    "estimand": "log2FC",
                    "claim_type": "differential_expression",
                },
            )
            ext_params = {
                "expression": "data/external_counts.csv",
                "metadata": "data/external_meta.csv",
                "formula": "~ arm + batch",
                "target_term": "arm",
                "batch_columns": ["batch"],
            }
            await session.call_tool(
                "aim_transition",
                {"session_id": "s_conf", "aim_id": "aim_l3_ext", "target_state": "E1"},
            )
            ext_frozen = _text_json(
                await session.call_tool(
                    "plan_freeze",
                    {
                        "session_id": "s_conf",
                        "aim_id": "aim_l3_ext",
                        "kernel_id": "bulk_de",
                        "purpose": "confirmatory",
                        "operator_acknowledged_l1": True,
                        "design_regime": "two_arm_independent_counts",
                        "parameters": ext_params,
                    },
                )
            )
            assert ext_frozen["calibration_status"] == "operator_acknowledged_L1"
            # Genuine primary approvals cannot authorize the external plan.
            mismatch = await session.call_tool(
                "aim_transition",
                {
                    "session_id": "s_conf",
                    "aim_id": "aim_l3_ext",
                    "target_state": "E5",
                    "plan_id": ext_frozen["plan_id"],
                    "approvals": [app_a.model_dump(mode="json"), app_r.model_dump(mode="json")],
                },
            )
            assert mismatch.isError and "does not bind the target plan" in str(mismatch.content)
            ext_app_a = sign_approval(
                build_approval_payload(
                    plan_sha256=ext_frozen["plan_sha256"],
                    plan_id=ext_frozen["plan_id"],
                    session_id="s_conf",
                    revision=int(ext_frozen["session_revision"]),
                    signer=signer_a,
                ),
                priv_a,
            )
            ext_app_r = sign_approval(
                build_approval_payload(
                    plan_sha256=ext_frozen["plan_sha256"],
                    plan_id=ext_frozen["plan_id"],
                    session_id="s_conf",
                    revision=int(ext_frozen["session_revision"]),
                    signer=signer_r,
                ),
                priv_r,
            )
            transition = await session.call_tool(
                "aim_transition",
                {
                    "session_id": "s_conf",
                    "aim_id": "aim_l3_ext",
                    "target_state": "E5",
                    "plan_id": ext_frozen["plan_id"],
                    "approvals": [
                        ext_app_a.model_dump(mode="json"),
                        ext_app_r.model_dump(mode="json"),
                    ],
                },
            )
            assert _text_json(transition)["epistemic_state"] == "E5"
            ext_run = _text_json(
                await session.call_tool(
                    "kernel_run",
                    {
                        "session_id": "s_conf",
                        "aim_id": "aim_l3_ext",
                        "plan_id": ext_frozen["plan_id"],
                        "kernel_id": "bulk_de",
                        "purpose": "confirmatory",
                        "operator_acknowledged_l1": True,
                        "design_regime": "two_arm_independent_counts",
                        "parameters": ext_params,
                    },
                )
            )
            assert ext_run["ok"] is True
            transition = await session.call_tool(
                "aim_transition",
                {
                    "session_id": "s_conf",
                    "aim_id": "aim_l3_ext",
                    "target_state": "E3",
                    "run_id": ext_run["run_id"],
                },
            )
            assert _text_json(transition)["epistemic_state"] == "E3"

            # Only the requested level varies. The same run and table must remain bound
            # through a genuine PASS at L1, including after the stronger seal was refused.
            denials: list[dict[str, Any]] = []
            for aim, run, plan in (
                ("aim_l3_ext", ext_run, ext_frozen),
                ("aim_l3", prim_run, frozen),
            ):
                assert run["plan_id"] == plan["plan_id"]
                assert run["calibration_status"] == "operator_acknowledged_L1"
                assert run["evidence_tier"] == "L1"
                subject = {"session_id": "s_conf", "aim_id": aim, "run_id": run["run_id"]}
                review = {
                    **subject,
                    "table_id": run["payload"]["table_id"],
                    "claim_type": "differential_expression",
                }
                for tier in ("L2",) if aim == "aim_l3_ext" else ("L2", "L3"):
                    request = {**review, "requested_tier": tier}
                    if tier == "L3":
                        request["external_table_id"] = ext_run["payload"]["table_id"]
                    veto = _text_json(await session.call_tool("critic_review", request))
                    assert veto["verdict"] == "VETO" and veto["claim_tier"] == "none"
                    assert veto["clinical_release_allowed"] is False
                    denials.append(veto)
                    refused = await session.call_tool(
                        "aim_transition",
                        {
                            **subject,
                            "target_state": "E6",
                            "review_id": veto["review_id"],
                            "requested_tier": tier,
                        },
                    )
                    assert refused.isError and _text_json(refused)["ok"] is False

                passed = _text_json(
                    await session.call_tool("critic_review", {**review, "requested_tier": "L1"})
                )
                assert passed["verdict"] == "PASS" and passed["claim_tier"] == "L1"
                seal = {**subject, "target_state": "E6", "review_id": passed["review_id"]}
                stronger = await session.call_tool(
                    "aim_transition",
                    {**seal, "requested_tier": "L2" if aim == "aim_l3_ext" else "L3"},
                )
                assert stronger.isError and _text_json(stronger)["ok"] is False
                e6 = _text_json(
                    await session.call_tool("aim_transition", {**seal, "requested_tier": "L1"})
                )
                assert e6["epistemic_state"] == "E6" and e6["claim_tier"] == "L1"
                assert e6["clinical_release_allowed"] is False
            return denials


def test_e2e_confirmatory_l2_to_l3_and_confounded_abstention_stdio_mcp() -> None:
    _exercise_peer_pair(OTHER)


def test_same_question_peer_diagnostic_agreement_and_dissent() -> None:
    _exercise_peer_pair(QUESTION)


def _exercise_peer_pair(peer_question: str) -> None:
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
                    "sample_id": df.columns[1:],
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

        responses = asyncio.run(_run_stdio_e0_e5_e3_e6(ws, peer_question))
        ledger = CustodyLedger(ws / ".devharness-daemon" / "devharness.sqlite3")
        stop = evaluate_stopping(ledger, session_id="s_conf")
        assert stop["ready_to_seal"] is True
        assert stop["clinical_release_allowed"] is False

        # Match each returned veto to its durable record in request order.
        with ledger.transaction() as conn:
            denials = conn.execute(
                "SELECT aim_id,review_id,report_json FROM critic_reviews "
                "WHERE verdict='VETO' ORDER BY rowid"
            ).fetchall()
        assert [row["aim_id"] for row in denials] == ["aim_l3_ext", "aim_l3", "aim_l3"]
        assert [row["review_id"] for row in denials] == [v["review_id"] for v in responses]
        reports = [json.loads(row["report_json"]) for row in denials]

        # Read the actual sealed outputs. Compare only equal questions, estimands,
        # claim types and contrasts, separately from the refused promotion.
        with ledger.transaction() as conn:
            peers = conn.execute(
                "SELECT a.question,a.estimand,a.claim_type,a.claim_tier,p.plan_json,"
                "r.receipt_json FROM aims a JOIN plans p USING(aim_id,session_id) "
                "JOIN runs r USING(plan_id,session_id) WHERE a.epistemic_state='E6' "
                "ORDER BY a.aim_id"
            ).fetchall()
        assert [peer["question"] for peer in peers] == [QUESTION, peer_question]
        tables = []
        for peer in peers:
            assert (peer["estimand"], peer["claim_type"], peer["claim_tier"]) == (
                "log2FC",
                "differential_expression",
                "L1",
            )
            params = json.loads(peer["plan_json"])["parameters"]
            assert params["formula"] == "~ arm + batch" and params["target_term"] == "arm"
            receipt = json.loads(peer["receipt_json"])
            with ledger.transaction() as conn:
                artifact = conn.execute(
                    "SELECT relative_path FROM artifacts WHERE sha256=?", (receipt["table_sha256"],)
                ).fetchone()
            table_path = ws / artifact["relative_path"]
            assert sha256_file(table_path) == receipt["table_sha256"]
            table = pd.read_parquet(table_path)
            assert list(table.feature_id) == [f"GENE{i:03d}" for i in range(100)]
            assert table.status.eq("estimated").all()
            assert (table.effect.iloc[:12] > 0).all()
            tables.append(table)
        if peer_question == OTHER:
            assert peers[0]["question"] != peers[1]["question"]
            assert not (reports[-1].get("corroboration") or {}).get("corroborated")
        else:
            assert peers[0]["question"] == peers[1]["question"] == QUESTION
            _compare_peers(*tables)
        for report in reports + responses:
            assert "v2_prospective_authority_retired" in report["holds"]


def _compare_peers(primary: pd.DataFrame, external: pd.DataFrame) -> None:
    for direction in (1, -1):
        # Reflect the peer estimates AND interval endpoints, leaving p and q intact.
        other = external.iloc[::-1].copy()
        if direction < 0:
            other["effect"] = -other.effect
            other["lower"], other["upper"] = -other.upper, -other.lower
        diagnostic = corroborate_external_cohort(
            primary_rows=primary.to_dict("records"),
            external_rows=other.to_dict("records"),
            claim_type="differential_expression",
        )
        assert diagnostic["shared_universe_size"] == 100
        assert diagnostic["corroborated"] is (direction > 0)
        hits = primary[primary.q_value <= 0.05].merge(other, on="feature_id", validate="one_to_one")
        assert len(hits) > 0
        agreement = hits.effect_x * hits.effect_y > 0
        assert diagnostic["same_sign_count"] == int(agreement.sum())
        assert diagnostic["external_supported_count"] == int(
            (agreement & (hits.p_value_y <= 0.05)).sum()
        )
