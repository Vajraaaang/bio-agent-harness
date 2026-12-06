"""Runnable DevHarness V2 MCP-native bulk RNA-seq confirmatory walkthrough."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd

from devharness.custody.policy import init_workspace_policy
from devharness.custody.trust import (
    TrustedSigner,
    build_approval_payload,
    generate_ed25519_keypair,
    sign_approval,
)
from devharness.interfaces.mcp_server import DevHarnessMcpController


def run_walkthrough() -> dict[str, Any]:
    """Execute the full MCP bulk RNA-seq pipeline inside an isolated workspace."""
    rng = np.random.default_rng(2026)
    n_genes, n_donors = 80, 8
    counts = rng.negative_binomial(12.0, 12.0 / (12.0 + 120.0), size=(n_genes, n_donors))
    counts[:10, 4:] *= 3

    with tempfile.TemporaryDirectory(prefix="dh_ex_bulk_") as tmpdir:
        ws = Path(tmpdir).resolve() / "workspace"
        init_workspace_policy(ws, "public_only")
        (ws / "data").mkdir(parents=True)

        count_df = pd.DataFrame(counts, columns=[f"S{i}" for i in range(n_donors)])
        count_df.insert(0, "gene_id", [f"GENE{i:03d}" for i in range(n_genes)])
        count_df.to_csv(ws / "data" / "counts.csv", index=False)

        meta_df = pd.DataFrame(
            {
                "donor_id": [f"DONOR_{i:02d}" for i in range(n_donors)],
                "arm": ["ctrl"] * 4 + ["stim"] * 4,
                "batch": ["B1", "B2"] * 4,
            }
        )
        meta_df.to_csv(ws / "data" / "metadata.csv", index=False)

        ctrl = DevHarnessMcpController(ws)
        try:
            ctrl.call_tool("session_open", {"session_id": "bulk-ex", "title": "Bulk Example"})
            intake = json.loads(
                ctrl.call_tool(
                    "intake_inspect",
                    {
                        "session_id": "bulk-ex",
                        "artifact_id": "art_counts",
                        "path": "data/counts.csv",
                    },
                )[0].text  # type: ignore[union-attr]
            )
            audit = json.loads(
                ctrl.call_tool(
                    "design_audit",
                    {
                        "metadata_path": "data/metadata.csv",
                        "formula": "~ arm + batch",
                        "target_column": "arm",
                        "batch_columns": ["batch"],
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert audit["answerability"]["answerable"] is True

            ctrl.call_tool(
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
            ctrl.call_tool(
                "aim_transition",
                {"session_id": "bulk-ex", "aim_id": "aim_bulk", "target_state": "E2"},
            )
            run_out = json.loads(
                ctrl.call_tool(
                    "kernel_run",
                    {
                        "session_id": "bulk-ex",
                        "kernel_id": "bulk_de",
                        "aim_id": "aim_bulk",
                        "purpose": "confirmatory",
                        "design_regime": "two_arm_independent_counts",
                        "parameters": {
                            "expression": "data/counts.csv",
                            "metadata": "data/metadata.csv",
                            "formula": "~ arm + batch",
                            "target_term": "arm",
                            "batch_columns": ["batch"],
                        },
                        "wait_sec": 30.0,
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert run_out["ok"] is True
            table_id = run_out["payload"]["table_id"]

            priv, pub = generate_ed25519_keypair()
            signer = TrustedSigner(
                key_id="op-bulk", subject_id="analyst", role="operator", public_key_pem=pub
            )
            with ctrl.ledger.transaction() as conn:
                prow = conn.execute(
                    "SELECT plan_sha256 FROM plans WHERE plan_id = ?", (run_out["plan_id"],)
                ).fetchone()
                plan_sha = str(prow["plan_sha256"])
            app = sign_approval(
                build_approval_payload(
                    plan_sha256=plan_sha,
                    plan_id=run_out["plan_id"],
                    session_id="bulk-ex",
                    revision=1,
                    signer=signer,
                ),
                priv,
            )
            ctrl.call_tool(
                "aim_transition",
                {
                    "session_id": "bulk-ex",
                    "aim_id": "aim_bulk",
                    "target_state": "E5",
                    "plan_id": run_out["plan_id"],
                    "approval": app.model_dump(mode="json"),
                    "signer": signer.model_dump(mode="json"),
                },
            )
            page = json.loads(
                ctrl.call_tool(
                    "query_table",
                    {"table_id": table_id, "order_by": "q_value", "limit": 5},
                )[0].text  # type: ignore[union-attr]
            )
            plot_blocks = ctrl.call_tool(
                "plot_render",
                {
                    "session_id": "bulk-ex",
                    "chart_type": "volcano",
                    "title": "Bulk DE Volcano",
                    "table_id": table_id,
                },
            )
            rev = json.loads(
                ctrl.call_tool(
                    "critic_review",
                    {
                        "session_id": "bulk-ex",
                        "aim_id": "aim_bulk",
                        "run_id": run_out["run_id"],
                        "table_id": table_id,
                        "claim_type": "differential_expression",
                        "requested_tier": "L2",
                    },
                )[0].text  # type: ignore[union-attr]
            )
            sealed = json.loads(
                ctrl.call_tool(
                    "aim_transition",
                    {
                        "session_id": "bulk-ex",
                        "aim_id": "aim_bulk",
                        "target_state": "E6",
                        "run_id": run_out["run_id"],
                        "review_id": rev["review_id"],
                        "requested_tier": "L2",
                    },
                )[0].text  # type: ignore[union-attr]
            )
            return {
                "table_rows_preview": page["rows"],
                "plot_content_types": [b.type for b in plot_blocks],
                "critic_verdict": rev["verdict"],
                "sealed_state": sealed["epistemic_state"],
                "claim_tier": sealed["claim_tier"],
                "clinical_release_allowed": sealed["clinical_release_allowed"],
            }
        finally:
            ctrl.supervisor.shutdown(wait=True)


if __name__ == "__main__":
    print(json.dumps(run_walkthrough(), indent=2))
