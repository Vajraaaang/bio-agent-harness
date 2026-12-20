"""RET-03/04. Only execution evidence survives prospective V2 retirement."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any, Literal

import numpy as np
import pandas as pd
import pytest
from starlette.testclient import TestClient

from devharness.bio.branch_compare import BranchComparisonInput, compare_branches
from devharness.bio.critic import validate_claim_scope
from devharness.bio.viz.plot_spec import EpistemicPlotHeader
from devharness.custody.canonical import sha256_file
from devharness.custody.policy import init_workspace_policy
from devharness.custody.trust import (
    TrustedSigner,
    build_approval_payload,
    generate_ed25519_keypair,
    init_trust_store,
    sign_approval,
)
from devharness.interfaces.mcp_server import DevHarnessMcpController
from devharness.interfaces.studio_api import StudioRuntime, create_studio_app
from devharness.interfaces.studio_report import build_session_package_zip, build_session_report
from devharness.interfaces.workspace_ops import WorkspaceKernelService
from devharness.runtime.executor import ExecutionRequest, RuntimeExecutor

RETIRED = "v2_prospective_authority_retired"
NO_ESTIMATE = "de_family_has_no_available_estimates"


@pytest.fixture
def ctrl(tmp_path: Path) -> Iterator[DevHarnessMcpController]:
    workspace = tmp_path / "ws"
    init_workspace_policy(workspace, "public_only")
    controller = DevHarnessMcpController(workspace)
    try:
        controller.ledger.create_session(session_id="s", title="Test", workspace_mode="public_only")
        yield controller
    finally:
        controller.close()


@pytest.mark.parametrize("tier", ["L2", "L3"])
def test_domain_holds_survive_retirement(tier: Literal["L2", "L3"]) -> None:
    for status in ("calibrated_L2", "uncalibrated_L1", "operator_acknowledged_L1"):
        holds = validate_claim_scope(
            claim_type="perturbation_causal",
            design_kind="observational",
            calibration_status=status,
            requested_tier=tier,
        )
        assert RETIRED in holds and "causal_claim_requires_perturbation_design" in holds
    assert not validate_claim_scope(
        claim_type="differential_expression",
        design_kind="observational",
        calibration_status="operator_acknowledged_L1",
        requested_tier="L1",
    )


def _table() -> pd.DataFrame:
    return pd.DataFrame(
        {
            "feature_id": ["A", "B"],
            "effect": [1.0, None],
            "p_value": [0.01, None],
            "q_value": [0.02, None],
            "status": ["estimated", "failed"],
        }
    )


def test_branch_and_plot_no_historical_grant() -> None:
    first = BranchComparisonInput("one", "r1", _table(), evidence_tier="L1")
    assert (
        compare_branches([first, BranchComparisonInput("two", "r2", _table())])
        .summary.branches[0]
        .n_failed
        == 1
    )
    with pytest.raises(ValueError, match=RETIRED):
        compare_branches([first, BranchComparisonInput("two", "r2", _table(), evidence_tier="L3")])
    with pytest.raises(ValueError, match=RETIRED):
        compare_branches(
            [
                first,
                BranchComparisonInput("two", "r2", _table(), calibration_status="calibrated_L2"),
            ]
        )
    with pytest.raises(ValueError, match=RETIRED):
        EpistemicPlotHeader(
            evidence_level="L2",
            epistemic_status="confirmatory",
            biological_unit_count=4,
            observation_count=4,
            tested_universe_size=2,
        )


def _report(ctrl: DevHarnessMcpController) -> dict[str, Any]:
    return build_session_report(
        policy=ctrl.policy,
        ledger=ctrl.ledger,
        dag=ctrl.dag,
        ops=ctrl.ops,
        session_id="s",
        read_only=True,
        scrub_fn=lambda value: value,
    )


def test_no_estimate_and_partial_plot(ctrl: DevHarnessMcpController) -> None:
    df = _table()
    header = ctrl.ops.derive_plot_epistemic_header(session_id="s", aim_id=None, run_id=None, df=df)
    assert (header.n_failed, header.tested_universe_size, header.evidence_level) == (1, 2, "L1")
    with pytest.raises(PermissionError, match=NO_ESTIMATE):
        ctrl.ops.derive_plot_epistemic_header(
            session_id="s", aim_id=None, run_id=None, df=df.iloc[1:]
        )
    with pytest.raises(PermissionError, match=RETIRED):
        ctrl.ops.derive_plot_epistemic_header(
            session_id="s",
            aim_id=None,
            run_id=None,
            df=df,
            artifact_metadata={"epistemic_header": {"evidence_level": "L3"}},
        )


def test_studio_package_and_artifact_fence(ctrl: DevHarnessMcpController) -> None:
    report = _report(ctrl)
    assert build_session_package_zip(report=report, ops=ctrl.ops, session_id="s")[0].startswith(
        b"PK"
    )
    report["key_findings"] = [{"label": "Unsupported", "evidence_level": "L1"}]
    with pytest.raises(PermissionError, match="Stale or altered"):
        build_session_package_zip(report=report, ops=ctrl.ops, session_id="s")
    report["key_findings"] = []
    report["kpis"]["evidence_tier"] = "L3"
    with pytest.raises(PermissionError, match=RETIRED):
        build_session_package_zip(report=report, ops=ctrl.ops, session_id="s")
    path = ctrl.workspace / "table.parquet"
    _table().to_parquet(path, index=False)
    ctrl.ledger.register_artifact(
        artifact_id="old",
        session_id="s",
        relative_path=path.name,
        sha256=sha256_file(path),
        fmt="parquet",
        measurement_class="derived_result",
        count_1_verified=False,
        tainted_noncount=True,
        privacy_class="public",
        source_lane="export",
        metadata={"evidence_level": "L2"},
    )
    state = _call(ctrl, "session_state")
    assert state["historical_only"] and state["current_authority"] is False
    assert state["hold"] == RETIRED and "artifacts" not in state
    assert state["historical_record"]["artifacts"][0]["artifact_id"] == "old"
    for ref in ("old", path.name):
        with pytest.raises(PermissionError, match=RETIRED):
            ctrl.ops.resolve_input_artifact(ref, session_id="s")
    with pytest.raises(PermissionError, match=RETIRED):
        _report(ctrl)
    assert ctrl.ledger.verify_chain()[0]


def test_studio_strict_acknowledgement(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    init_workspace_policy(ws, "private_offline")
    rt = StudioRuntime(workspace=ws, session_ttl_seconds=300, max_upload_bytes=1024)
    try:
        rt.ledger.create_session(session_id="s", title="Test", workspace_mode="private_offline")
        origin = "http://127.0.0.1:8765"
        client = TestClient(create_studio_app(rt), base_url=origin, headers={"Origin": origin})
        assert (
            client.post(
                "/api/bootstrap", json={"code": rt.issue_bootstrap_code(origin)}
            ).status_code
            == 200
        )
        data: dict[str, Any] = {"purpose": "exploratory", "kernel_id": "bulk_de", "parameters": {}}
        for endpoint in ("plans", "runs"):
            for invalid in ("false", 1, None):
                response = client.post(
                    f"/api/sessions/s/{endpoint}",
                    json={**data, "operator_acknowledged_l1": invalid},
                )
                assert response.status_code == 400 and "operator_acknowledged_l1" in response.text
        assert client.get("/api/sessions/s").json()["plans"] == []
        for ack, expected in [(True, "operator_acknowledged_L1"), (False, "uncalibrated_L1")]:
            response = client.post(
                "/api/sessions/s/plans", json={**data, "operator_acknowledged_l1": ack}
            )
            assert response.json()["plan"]["calibration_status"] == expected
    finally:
        rt.close()


def _call(ctrl: DevHarnessMcpController, name: str, **kwargs: Any) -> dict[str, Any]:
    block = ctrl.call_tool(name, {"session_id": "s", **kwargs})[0]
    assert block.type == "text"
    return dict(json.loads(block.text))


def _prepare(
    ctrl: DevHarnessMcpController, aim_id: str = "a", seed: int = 125, reverse: bool = False
) -> dict[str, Any]:
    rng = np.random.default_rng(seed)
    data = rng.negative_binomial(12, 0.1, (80, 10))
    if reverse:
        data[:10, :5] *= 4
    else:
        data[:10, 5:] *= 4
    data[0, :] = 0
    samples = [f"S{i}" for i in range(10)]
    matrix = pd.DataFrame(data, columns=samples)
    matrix.insert(0, "gene_id", [f"G{i}" for i in range(80)])
    matrix.to_csv(ctrl.workspace / f"matrix{aim_id}.csv", index=False)
    pd.DataFrame(
        {
            "sample_id": samples,
            "donor_id": [f"D{aim_id}{i}" for i in range(10)],
            "arm": ["a"] * 5 + ["b"] * 5,
        }
    ).to_csv(ctrl.workspace / f"units{aim_id}.csv", index=False)
    aim = _call(
        ctrl,
        "aim_propose",
        aim_id=aim_id,
        kind="bulk_de",
        question="Synthetic contrast?",
        estimand="log2FC",
        claim_type="differential_expression",
    )
    assert aim["ok"], aim
    assert _call(ctrl, "aim_transition", aim_id=aim_id, target_state="E1")["ok"]
    return {
        "aim_id": aim_id,
        "kernel_id": "bulk_de",
        "parameters": {
            "expression": f"matrix{aim_id}.csv",
            "metadata": f"units{aim_id}.csv",
            "formula": "~ arm",
            "target_term": "arm",
            "unit_column": "donor_id",
        },
    }


def test_mcp_review_and_receipt(ctrl: DevHarnessMcpController) -> None:
    args = _prepare(ctrl)
    run = _call(ctrl, "kernel_run", purpose="exploratory", **args)
    assert run["ok"], run
    rid = run["run_id"]
    assert _call(ctrl, "run_receipt", run_id=rid)["evidence_tier"] == "L1"
    for tier in ("L2", "L3", "L1"):
        review = _call(
            ctrl,
            "critic_review",
            aim_id="a",
            run_id=rid,
            requested_tier=tier,
            claim_type="differential_expression",
        )
        assert review["ok"], review
        if tier == "L1":
            assert review["verdict"] == "PASS" and review["claim_tier"] == "L1", review
            assert review["estimate_census"]["rows"] == 80
            assert review["estimate_census"]["estimated"] == 79
        else:
            assert review["verdict"] == "VETO" and review["claim_tier"] == "none"
            assert (
                RETIRED in review["holds"]
                and "confirmatory_plan_required_for_L2_L3" in review["holds"]
            )
    assert ctrl.ledger.verify_chain()[0]


def _signers(ctrl: DevHarnessMcpController) -> list[tuple[TrustedSigner, str]]:
    pairs = []
    for role in ("author", "reviewer"):
        private, public = generate_ed25519_keypair()
        signer = TrustedSigner(
            key_id=role,
            subject_id=role,
            role="author" if role == "author" else "reviewer",
            public_key_pem=public,
        )
        pairs.append((signer, private))
    init_trust_store(ctrl.workspace, [signer for signer, _ in pairs])
    return pairs


def _approved_run(
    ctrl: DevHarnessMcpController, pairs: list[tuple[TrustedSigner, str]], args: dict[str, Any]
) -> dict[str, Any]:
    request = {**args, "operator_acknowledged_l1": True, "purpose": "confirmatory"}
    frozen = _call(ctrl, "plan_freeze", **request)
    assert frozen["ok"] and frozen["calibration_status"] == "operator_acknowledged_L1", frozen
    approvals = [
        sign_approval(
            build_approval_payload(
                plan_id=frozen["plan_id"],
                plan_sha256=frozen["plan_sha256"],
                session_id="s",
                revision=frozen["session_revision"],
                signer=signer,
            ),
            private,
        ).model_dump(mode="json")
        for signer, private in pairs
    ]
    transition = _call(
        ctrl,
        "aim_transition",
        aim_id=args["aim_id"],
        target_state="E5",
        plan_id=frozen["plan_id"],
        approvals=approvals,
    )
    assert transition["ok"] and transition["claim_tier"] == "L1", transition
    run = _call(ctrl, "kernel_run", plan_id=frozen["plan_id"], **request)
    assert run["ok"] and run["evidence_tier"] == "L1", run
    return run


def test_service_current_approval_through_e6(ctrl: DevHarnessMcpController) -> None:
    pairs = _signers(ctrl)
    run = _approved_run(ctrl, pairs, _prepare(ctrl))
    review = _call(
        ctrl,
        "critic_review",
        aim_id="a",
        run_id=run["run_id"],
        claim_type="differential_expression",
        requested_tier="L1",
    )
    assert review["verdict"] == "PASS", review
    assert review["forking_paths_audit"]["max_supported_tier"] == "L1"
    seal = {
        "aim_id": "a",
        "target_state": "E6",
        "run_id": run["run_id"],
        "review_id": review["review_id"],
    }
    assert RETIRED in str(_call(ctrl, "aim_transition", **seal, requested_tier="L3"))
    assert not _call(ctrl, "aim_transition", **seal, requested_tier="L1", plan_id="other")["ok"]
    # This temporary synthetic workspace owns both disposable approval keys.
    init_trust_store(ctrl.workspace, [pairs[0][0]], overwrite=True)
    refused = _call(ctrl, "aim_transition", **seal, requested_tier="L1")
    assert not refused["ok"] and "dual verified" in str(refused), refused
    init_trust_store(ctrl.workspace, [s for s, _ in pairs], overwrite=True)
    sealed = _call(ctrl, "aim_transition", **seal, requested_tier="L1")
    assert sealed["ok"] and sealed["epistemic_state"] == "E6" and sealed["claim_tier"] == "L1", (
        sealed
    )
    report = _report(ctrl)
    assert report["kpis"]["evidence_tier"] == "L1" and report["key_findings"]
    assert report["key_findings"][0]["source_artifact_id"] == run["payload"]["table_id"]
    assert ctrl.ledger.verify_chain()[0] and ctrl.dag.verify_root()[0]


@pytest.mark.parametrize("reverse", [False, True])
def test_corroboration_is_diagnostic(ctrl: DevHarnessMcpController, reverse: bool) -> None:
    pairs = _signers(ctrl)
    primary = _approved_run(ctrl, pairs, _prepare(ctrl))
    other = _approved_run(ctrl, pairs, _prepare(ctrl, "b", 126, reverse))
    review = _call(
        ctrl,
        "critic_review",
        aim_id="a",
        run_id=primary["run_id"],
        external_table_id=other["payload"]["table_id"],
        claim_type="differential_expression",
        requested_tier="L3",
    )
    assert review["ok"] and review["verdict"] == "VETO" and review["claim_tier"] == "none", review
    assert (
        RETIRED in review["holds"]
        and "uncalibrated_kernel_cannot_support_L2_or_L3" in review["holds"]
    )
    assert review["corroboration"] is not None, review["holds"]
    assert review["corroboration"]["diagnostic_only"]
    assert review["corroboration"]["corroborated"] is not reverse
    if reverse:
        assert any(h.startswith("L3_corroboration_failed:") for h in review["holds"])
    assert ctrl.ledger.verify_chain()[0]


@pytest.mark.parametrize("partial", [False, True])
def test_unavailable_family_custody(ctrl: DevHarnessMcpController, partial: bool) -> None:
    """Inject missing estimates only at synthetic output creation, before actual custody."""
    args = _prepare(ctrl)

    class FailureProducer(WorkspaceKernelService):
        def save_result_table(
            self, prefix: str, rows: list[dict[str, Any]], **kwargs: Any
        ) -> tuple[str, Path, str]:
            assert prefix == "bulk_de"
            for row in rows:
                if row["status"] == "filtered":
                    continue
                if partial and row["feature_id"] == "G1":
                    assert row["status"] == "estimated"
                    # Only one finite p among 79 eligible features and one prefilter.
                    row["q_value"] = min(1.0, 79 * row["p_value"])
                    continue
                row.update(
                    status="failed",
                    effect=None,
                    se=None,
                    lower=None,
                    upper=None,
                    p_value=None,
                    q_value=None,
                )
            return super().save_result_table(prefix, rows, **kwargs)

    producer = FailureProducer(
        workspace=ctrl.workspace, ledger=ctrl.ledger, dag=ctrl.dag, outputs_dir=ctrl.outputs_dir
    )
    executor = RuntimeExecutor(
        workspace=ctrl.workspace,
        ledger=ctrl.ledger,
        dag=ctrl.dag,
        policy=ctrl.policy,
        tier1_handlers=producer.build_handlers(),
    )
    assert _call(ctrl, "aim_transition", aim_id="a", target_state="E2")["ok"]
    run = executor.execute_tier1(
        ExecutionRequest(
            session_id="s",
            branch_id="s:main",
            execution_lane="tier1_curated",
            purpose="exploratory",
            **args,
        )
    )
    assert run.status == "completed" and run.evidence_tier == "L1"
    assert _call(ctrl, "aim_transition", aim_id="a", target_state="E3", run_id=run.run_id)["ok"]
    review = _call(
        ctrl,
        "critic_review",
        aim_id="a",
        run_id=run.run_id,
        requested_tier="L1",
        claim_type="differential_expression",
    )
    assert review["ok"], review
    assert review["estimate_census"] == {
        "rows": 80,
        "estimated": int(partial),
        "failed": 79 - int(partial),
        "filtered": 1,
    }
    table = _call(ctrl, "query_table", table_id=run.payload["table_id"], limit=100)
    assert table["ok"] and len(table["rows"]) == 80, table
    assert {r["feature_id"] for r in table["rows"]} == {f"G{i}" for i in range(80)}
    assert all(
        r["p_value"] is None and r["effect"] is None
        for r in table["rows"]
        if r["status"] == "failed"
    )
    seal = _call(
        ctrl,
        "aim_transition",
        aim_id="a",
        target_state="E6",
        run_id=run.run_id,
        requested_tier="L1",
        review_id=review["review_id"],
    )
    report = _report(ctrl)
    package, _ = build_session_package_zip(report=report, ops=ctrl.ops, session_id="s")
    assert package.startswith(b"PK")
    if partial:
        assert review["verdict"] == "PASS" and seal["claim_tier"] == "L1", review
        assert [item["label"] for item in report["key_findings"]] == ["G1"]
    else:
        assert review["verdict"] == "VETO" and NO_ESTIMATE in review["holds"]
        assert not seal["ok"] and not report["key_findings"]
        assert NO_ESTIMATE in report["conclusions_and_uncertainty"]["unmet_gates"]
        plot = _call(
            ctrl,
            "plot_render",
            table_id=run.payload["table_id"],
            title="No estimates",
            chart_type="volcano",
            run_id=run.run_id,
        )
        assert not plot["ok"] and NO_ESTIMATE in str(plot)
    assert ctrl.ledger.verify_chain()[0] and ctrl.dag.verify_root()[0]
