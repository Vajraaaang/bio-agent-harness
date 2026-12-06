"""Milestone 2 E2E confirmatory tests: E0->E6 L2 & L3 corroboration + E_ABSTAIN."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

import numpy as np
import pandas as pd

from devharness.custody.epistemic import evaluate_stopping
from devharness.custody.policy import init_workspace_policy
from devharness.custody.trust import (
    TrustedSigner,
    build_approval_payload,
    generate_ed25519_keypair,
    sign_approval,
)
from devharness.interfaces.mcp_server import DevHarnessMcpController


def test_e2e_confirmatory_l2_to_l3_and_confounded_abstention() -> None:
    rng = np.random.default_rng(314)
    n_genes, n_donors = 100, 10
    with tempfile.TemporaryDirectory(prefix="dh_l3_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        (ws / "data").mkdir(parents=True)

        # Primary & independent external cohorts with concordant DE on first 12 genes
        for tag, seed in (("primary", 1), ("external", 2)):
            r_local = np.random.default_rng(seed)
            c = r_local.negative_binomial(12.0, 12.0 / (12.0 + 120.0), size=(n_genes, n_donors))
            c[:12, 5:] *= 3
            df = pd.DataFrame(c, columns=[f"S{i}" for i in range(n_donors)])
            df.insert(0, "gene_id", [f"GENE{i:03d}" for i in range(n_genes)])
            df.to_csv(ws / "data" / f"{tag}_counts.csv", index=False)

            meta = pd.DataFrame(
                {
                    "donor_id": [f"D_{tag}_{i}" for i in range(n_donors)],
                    "arm": ["ctrl"] * 5 + ["stim"] * 5,
                    "batch": ["B1", "B2"] * 5,
                }
            )
            meta.to_csv(ws / "data" / f"{tag}_meta.csv", index=False)

        # Also stage confounded metadata to verify E_ABSTAIN
        pd.DataFrame(
            {
                "donor_id": [f"D_conf_{i}" for i in range(6)],
                "arm": ["ctrl"] * 3 + ["stim"] * 3,
                "batch": ["B1"] * 3 + ["B2"] * 3,
            }
        ).to_csv(ws / "data" / "confounded_meta.csv", index=False)

        ctrl = DevHarnessMcpController(ws)
        try:
            ctrl.call_tool("session_open", {"session_id": "s_conf", "title": "L3 Study"})
            ctrl.call_tool(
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
            ctrl.call_tool(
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
            # Confounded aim abstains cleanly into E_ABSTAIN
            conf_audit = json.loads(
                ctrl.call_tool(
                    "design_audit",
                    {
                        "metadata_path": "data/confounded_meta.csv",
                        "formula": "~ arm + batch",
                        "target_column": "arm",
                        "batch_columns": ["batch"],
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert conf_audit["answerability"]["answerable"] is False
            ctrl.call_tool(
                "aim_transition",
                {
                    "session_id": "s_conf",
                    "aim_id": "aim_confounded",
                    "target_state": "E_ABSTAIN",
                    "reason": ",".join(conf_audit["answerability"]["refusal_codes"]),
                },
            )

            # Primary + external bulk_de runs (L2 calibrated)
            ctrl.call_tool(
                "aim_transition",
                {"session_id": "s_conf", "aim_id": "aim_l3", "target_state": "E2"},
            )
            prim_run = json.loads(
                ctrl.call_tool(
                    "kernel_run",
                    {
                        "session_id": "s_conf",
                        "kernel_id": "bulk_de",
                        "aim_id": "aim_l3",
                        "purpose": "confirmatory",
                        "design_regime": "two_arm_independent_counts",
                        "parameters": {
                            "expression": "data/primary_counts.csv",
                            "metadata": "data/primary_meta.csv",
                            "formula": "~ arm + batch",
                            "target_term": "arm",
                            "batch_columns": ["batch"],
                        },
                    },
                )[0].text  # type: ignore[union-attr]
            )
            ext_run = json.loads(
                ctrl.call_tool(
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
                )[0].text  # type: ignore[union-attr]
            )
            assert prim_run["calibration_status"] == "calibrated_L2"

            # Ed25519 approval -> E5 -> Critic L3 corroboration -> E6 (L3)
            priv, pub = generate_ed25519_keypair()
            signer = TrustedSigner(
                key_id="op-l3", subject_id="lead-scientist", role="operator", public_key_pem=pub
            )
            with ctrl.ledger.transaction() as conn:
                prow = conn.execute(
                    "SELECT plan_sha256 FROM plans WHERE plan_id = ?", (prim_run["plan_id"],)
                ).fetchone()
                plan_sha = str(prow["plan_sha256"])
            app = sign_approval(
                build_approval_payload(
                    plan_sha256=plan_sha,
                    plan_id=prim_run["plan_id"],
                    session_id="s_conf",
                    revision=1,
                    signer=signer,
                ),
                priv,
            )
            e5 = json.loads(
                ctrl.call_tool(
                    "aim_transition",
                    {
                        "session_id": "s_conf",
                        "aim_id": "aim_l3",
                        "target_state": "E5",
                        "plan_id": prim_run["plan_id"],
                        "approval": app.model_dump(mode="json"),
                        "signer": signer.model_dump(mode="json"),
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert e5["epistemic_state"] == "E5"

            rev = json.loads(
                ctrl.call_tool(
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
                )[0].text  # type: ignore[union-attr]
            )
            assert rev["verdict"] == "PASS" and rev["claim_tier"] == "L3"
            assert rev["corroboration"]["corroborated"] is True

            e6 = json.loads(
                ctrl.call_tool(
                    "aim_transition",
                    {
                        "session_id": "s_conf",
                        "aim_id": "aim_l3",
                        "target_state": "E6",
                        "run_id": prim_run["run_id"],
                        "review_id": rev["review_id"],
                        "requested_tier": "L3",
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert e6["epistemic_state"] == "E6"
            assert e6["claim_tier"] == "L3"
            assert e6["clinical_release_allowed"] is False

            stop = evaluate_stopping(ctrl.ledger, session_id="s_conf")
            assert stop["ready_to_seal"] is True
            assert stop["clinical_release_allowed"] is False
            _ = rng
        finally:
            ctrl.supervisor.shutdown(wait=True)
