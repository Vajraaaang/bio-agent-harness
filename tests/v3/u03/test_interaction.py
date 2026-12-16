"""Validate the retained ledger review against the inputs, not the output count."""

from pathlib import Path
from typing import Any

import pandas as pd
import pytest
from evals.cohorts import build_calibrated_bulk_cohort, write_calibrated_scrna_cohort_h5ad

from devharness.custody.epistemic import propose_aim
from devharness.custody.policy import init_workspace_policy
from devharness.interfaces import workspace_ops
from devharness.interfaces.mcp_server import DevHarnessMcpController
from devharness.runtime.executor import ExecutionRequest


@pytest.mark.parametrize("mutation", ["none", "omit", "wrong_q", "substitute", "pb"])
def test_registered_family(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, mutation: str) -> None:
    ws = tmp_path / "ws"
    init_workspace_policy(ws, "public_only")
    kernel = "bulk_de"
    params: dict[str, Any] = dict(
        expression="y.csv",
        metadata="x.csv",
        formula="~ arm + batch",
        target_term="arm",
        batch_columns=["batch"],
    )
    cohort = build_calibrated_bulk_cohort()
    meta = cohort["metadata"]
    meta["sample_id"] = meta.donor_id
    df = pd.DataFrame(cohort["counts"], columns=meta.sample_id, index=cohort["genes"])
    df.loc["zero"] = 0
    df.iloc[::-1].to_csv(ws / "y.csv", index_label="feature_id")
    meta.to_csv(ws / "x.csv", index=False)
    if mutation == "pb":
        kernel = "scrna_pseudobulk_dreamlet"
        write_calibrated_scrna_cohort_h5ad(ws / "a.h5ad")
        params = dict(
            expression="a.h5ad",
            condition_column="arm",
            numerator="stim",
            denominator="ctrl",
            unit_column="donor_id",
            cell_type_column="cell_type",
            target_cell_type="T_cell",
        )
    actual = workspace_ops.run_bulk_de

    def candidate(*args: Any, **kwargs: Any) -> dict[str, Any]:
        result = actual(*args, **kwargs)
        rows = result["rows"]
        if mutation == "omit":
            rows.pop()
        elif mutation == "wrong_q":
            rows[0]["q_value"] = 1.0
        elif mutation == "substitute":
            rows[-1]["feature_id"] = "different"
        return result

    monkeypatch.setattr(workspace_ops, "run_bulk_de", candidate)
    ctl = DevHarnessMcpController(ws)
    try:
        ctl.ledger.create_session(session_id="s", title="census", workspace_mode="public_only")
        propose_aim(
            ctl.ledger,
            session_id="s",
            aim_id="a",
            kind=kernel,
            question="test",
            estimand="log2FC",
            claim_type="differential_expression",
            definition={},
        )
        res = ctl.executor.execute_tier1(
            ExecutionRequest(
                session_id="s",
                branch_id="s:main",
                aim_id="a",
                kernel_id=kernel,
                execution_lane="tier1_curated",
                purpose="exploratory",
                parameters=params,
            )
        )
        assert res.status == "completed", res.error
        report = ctl.ops.run_critic_review(
            session_id="s",
            aim_id="a",
            run_id=res.run_id,
            claim_type="differential_expression",
            requested_tier="L1",
        )
        census = report["table_census"]["primary"]
        assert census["expected"] == (100 if mutation == "pb" else 121)
        assert census["family_size"] == (100 if mutation == "pb" else 120)
        assert census["adjustment_verified"] == (mutation in {"none", "pb"})
        assert report["verdict"] == ("PASS" if mutation in {"none", "pb"} else "VETO")
        assert report["clinical_release_allowed"] is False
        assert ctl.ledger.verify_chain()[0]
    finally:
        ctl.close()
