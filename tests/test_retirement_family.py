"""RET-04/06. Link Studio evidence to the actual primary family, including unavailable rows."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path
from typing import TYPE_CHECKING, Any

import pandas as pd
import pytest
from starlette.testclient import TestClient

from devharness.custody.epistemic import propagate_invalidation
from devharness.interfaces.mcp_server import DevHarnessMcpController
from devharness.interfaces.studio_api import StudioRuntime, create_studio_app
from devharness.interfaces.studio_report import (
    build_plotly_spec_for_artifact,
    build_session_package_zip,
)
from devharness.interfaces.workspace_ops import WorkspaceKernelService
from devharness.runtime.executor import ExecutionRequest, ExecutionResult, RuntimeExecutor

if TYPE_CHECKING:
    import test_retirement_ports as ports
    from test_retirement_seal import _pseudobulk
else:
    from tests import test_retirement_ports as ports
    from tests.test_retirement_seal import _pseudobulk

ctrl = ports.ctrl
HOLD = "de_family_integrity_unverified"


def _produce(
    ctrl: DevHarnessMcpController, aim: str, mutation: str, *, donors: bool = False
) -> ExecutionResult:
    args = _pseudobulk(ctrl) if donors else ports._prepare(ctrl, aim)
    if not donors:
        path = ctrl.workspace / args["parameters"]["expression"]
        matrix = pd.read_csv(path)
        # A zero row is in the census but outside the family. 1,000 eligible rows follow.
        matrix = pd.concat([matrix.iloc[:1], *([matrix.iloc[1:]] * 13)], ignore_index=True)
        matrix = matrix.iloc[:1001].copy()
        matrix["gene_id"] = [f"{aim}{i:04d}" for i in range(len(matrix))]
        matrix.to_csv(path, index=False)

    class SyntheticOutput(WorkspaceKernelService):
        def save_result_table(
            self, prefix: str, rows: list[dict[str, Any]], **kwargs: Any
        ) -> tuple[str, Path, str]:
            if prefix not in ("bulk_de", "pb_de"):
                return super().save_result_table(prefix, rows, **kwargs)
            eligible = [r for r in rows if r["status"] != "filtered"]
            n = 1 if donors else 50
            if not donors:
                assert len(rows) == 1001 and len(eligible) == 1000
            # Tied p-values have BH minimum at rank n. The failed tail contributes p=1.
            q = 0.001 * (len(eligible) / n)
            for i, row in enumerate(eligible):
                if i < n:
                    row.update(status="estimated", p_value=0.001, q_value=q, effect=1.0)
                else:
                    row.update(
                        status="failed",
                        p_value=None,
                        q_value=None,
                        effect=None,
                        se=None,
                        lower=None,
                        upper=None,
                    )
            if mutation == "adjustment":
                eligible[0]["q_value"] = 0.001
            elif mutation == "missing":
                rows.remove(eligible[-1])
            elif mutation == "rekey":
                eligible[-1]["feature_id"] = "unmeasured"
            elif mutation == "filter":
                eligible[-1]["status"] = "filtered"
            elif mutation == "surrogate":
                eligible[-1]["effect"] = 3.0
            return super().save_result_table(prefix, rows, **kwargs)

    producer = SyntheticOutput(
        workspace=ctrl.workspace, ledger=ctrl.ledger, dag=ctrl.dag, outputs_dir=ctrl.outputs_dir
    )
    executor = RuntimeExecutor(
        workspace=ctrl.workspace,
        ledger=ctrl.ledger,
        dag=ctrl.dag,
        policy=ctrl.policy,
        tier1_handlers=producer.build_handlers(),
    )
    assert ports._call(ctrl, "aim_transition", aim_id=aim, target_state="E2")["ok"]
    run = executor.execute_tier1(
        ExecutionRequest(
            session_id="s",
            branch_id="s:main",
            purpose="exploratory",
            execution_lane="tier1_curated",
            **args,
        )
    )
    assert run.status == "completed", run.error
    assert ports._call(ctrl, "aim_transition", aim_id=aim, target_state="E3", run_id=run.run_id)[
        "ok"
    ]
    return run


def _review(ctrl: DevHarnessMcpController, aim: str, run: ExecutionResult) -> dict[str, Any]:
    review = ports._call(
        ctrl,
        "critic_review",
        run_id=run.run_id,
        aim_id=aim,
        claim_type="differential_expression",
        requested_tier="L2",
    )
    assert review["ok"] and review["verdict"] == "VETO"
    return review


@pytest.mark.parametrize("mutation", ["adjustment", "missing", "rekey", "filter", "surrogate"])
def test_reject_invalid_family_without_review(ctrl: DevHarnessMcpController, mutation: str) -> None:
    run = _produce(ctrl, "a", mutation)
    tid = run.payload["table_id"]
    report = ports._report(ctrl)
    assert report["key_findings"] == []
    assert report["findings_and_figures"]["de_family_holds"] == [
        dict(run_id=run.run_id, table_id=tid, hold=HOLD)
    ]
    assert report["findings_and_figures"]["table_previews"] == []
    assert HOLD in report["conclusions_and_uncertainty"]["unmet_gates"]
    with pytest.raises(PermissionError, match=HOLD):
        build_plotly_spec_for_artifact(
            ops=ctrl.ops, ledger=ctrl.ledger, session_id="s", artifact_id=tid
        )
    plot = ports._call(ctrl, "plot_render", table_id=tid, chart_type="volcano", title="Invalid")
    assert not plot["ok"] and HOLD in str(plot)
    assert ctrl.ledger.verify_chain()[0] and ctrl.dag.verify_root()[0]


def test_mixed_vetoes_and_stale_review(ctrl: DevHarnessMcpController) -> None:
    bad = _produce(ctrl, "a", "adjustment")
    good = _produce(ctrl, "b", "valid")
    invalid = bad.payload["table_id"]
    valid = good.payload["table_id"]
    rejected = _review(ctrl, "a", bad)
    higher = _review(ctrl, "b", good)
    if hasattr(ctrl.ops, "_verify_critic_family"):
        assert rejected["table_census"]["primary"]["integrity_hold"] is True
        assert higher["table_census"]["primary"]["adjustment_verified"] is True
    before = ports._report(ctrl)
    assert {f["source_artifact_id"] for f in before["key_findings"]} == {valid}
    propagate_invalidation(
        ctrl.ledger,
        session_id="s",
        seeds=[("critic_review", rejected["review_id"], "claim")],
        reason="Synthetic review invalidation",
    )
    with pytest.raises(PermissionError, match="Stale"):
        build_session_package_zip(report=before, ops=ctrl.ops, session_id="s")
    runtime = StudioRuntime(workspace=ctrl.workspace, read_only=True)
    origin = "http://127.0.0.1:8765"
    try:
        with TestClient(
            create_studio_app(runtime), base_url=origin, headers={"Origin": origin}
        ) as c:
            assert c.post(
                "/api/bootstrap", json={"code": runtime.issue_bootstrap_code(origin)}
            ).is_success
            root = "/api/sessions/s"
            assert [a["artifact_id"] for a in c.get(root).json()["artifacts"]] == [valid]
            for url in (
                f"table/{invalid}?format=csv",
                f"table/{invalid}?format=volcano_columns",
                f"figures/{invalid}/plotly-spec",
            ):
                res = c.get(f"{root}/{url}")
                assert res.status_code == 409 and HOLD in res.text
            assert c.get(f"{root}/runs/{bad.run_id}/code").json()["output_artifacts"] == []
            csv = c.get(f"{root}/table/{valid}?format=csv")
            assert csv.is_success
            df = pd.read_csv(io.BytesIO(csv.content))
            assert set(df.feature_id) == {f"b{i:04d}" for i in range(1001)}
            assert df.status.value_counts().to_dict() == dict(estimated=50, failed=950, filtered=1)
            assert df.q_value.dropna().tolist() == [0.02] * 50
            assert (
                df.loc[df.status != "estimated", ["effect", "p_value", "q_value"]]
                .isna()
                .all()
                .all()
            )
            assert c.get(f"{root}/figures/{valid}/plotly-spec").is_success
            package = c.get(f"{root}/package.zip")
            assert package.is_success, package.text[:100]
            with zipfile.ZipFile(io.BytesIO(package.content)) as archive:
                report = json.loads(archive.read("report.json"))
                assert any(valid in name for name in archive.namelist())
                assert all(invalid not in name for name in archive.namelist())
                assert all(
                    b"a0001" not in archive.read(name) for name in ("summary.md", "report.html")
                )
                assert {f["source_run_id"] for f in report["key_findings"]} == {good.run_id}
                assert all("q=0.02" in f["headline_value"] for f in report["key_findings"])
                reviews = report["conclusions_and_uncertainty"]["reviews"]
                assert any(r["run_id"] == bad.run_id and r["stale"] for r in reviews)
    finally:
        runtime.close()
    assert ctrl.ledger.verify_chain()[0] and ctrl.dag.verify_root()[0]


@pytest.mark.parametrize("mutation", ["adjustment", "valid"])
def test_pseudobulk_primary_only(ctrl: DevHarnessMcpController, mutation: str) -> None:
    run = _produce(ctrl, "a", mutation, donors=True)
    report = ports._report(ctrl)
    expected = {run.payload["table_id"]} if mutation == "valid" else set()
    assert {f["source_artifact_id"] for f in report["key_findings"]} == expected
    assert bool(report["findings_and_figures"]["de_family_holds"]) == (mutation != "valid")


def test_old_plot_and_pass_cannot_replace_changed_family_source(
    ctrl: DevHarnessMcpController,
) -> None:
    run = _produce(ctrl, "a", "valid")
    tid = run.payload["table_id"]
    review = ports._call(
        ctrl,
        "critic_review",
        run_id=run.run_id,
        aim_id="a",
        claim_type="differential_expression",
        requested_tier="L1",
    )
    assert review["verdict"] == "PASS"
    plot = ports._call(
        ctrl,
        "plot_render",
        table_id=tid,
        run_id=run.run_id,
        title="Exploration",
        chart_type="volcano",
    )
    assert plot["ok"], plot
    original = ports._report(ctrl)
    (figure,) = original["findings_and_figures"]["figures"]
    assert figure["source_artifact_id"] == tid and figure["csv_url"]
    aid = figure["artifact_id"]
    # A synthetic operator edit changes the independent source without touching output bytes.
    path = ctrl.workspace / "matrixa.csv"
    path.write_bytes(path.read_bytes().replace(b"a0001", b"other"))
    current = ports._report(ctrl)
    assert not current["key_findings"]
    assert not current["findings_and_figures"]["figures"]
    assert not current["findings_and_figures"]["tables"]
    with pytest.raises(PermissionError, match=HOLD):
        build_plotly_spec_for_artifact(
            ops=ctrl.ops, ledger=ctrl.ledger, session_id="s", artifact_id=aid
        )
    with pytest.raises(PermissionError, match="Stale"):
        build_session_package_zip(report=original, ops=ctrl.ops, session_id="s")
    package, _ = build_session_package_zip(report=current, ops=ctrl.ops, session_id="s")
    with zipfile.ZipFile(io.BytesIO(package)) as archive:
        assert all(aid not in name and tid not in name for name in archive.namelist())
    # Registered bytes remain readable as diagnostics in custody.
    assert len(pd.read_parquet(ctrl.ops.resolve_table(tid, session_id="s"))) == 1001


@pytest.mark.parametrize(
    "mutation", ["adjustment", "missing", "rekey", "filter", "surrogate", "arms", "valid"]
)
def test_family_integrity_also_precedes_l1_review(
    ctrl: DevHarnessMcpController, mutation: str
) -> None:
    run = _produce(ctrl, "a", mutation)
    if mutation == "arms":
        path = ctrl.workspace / "unitsa.csv"
        metadata = pd.read_csv(path)
        metadata["arm"] = metadata["arm"].iloc[::-1].to_numpy()
        metadata.to_csv(path, index=False)
        assert not ports._report(ctrl)["key_findings"]
    report = ports._call(
        ctrl,
        "critic_review",
        aim_id="a",
        run_id=run.run_id,
        claim_type="differential_expression",
        requested_tier="L1",
    )
    assert report["ok"]
    if mutation == "valid":
        assert report["verdict"] == "PASS" and report["claim_tier"] == "L1"
    else:
        assert report["verdict"] == "VETO" and HOLD in report["holds"]
        assert report["claim_tier"] == "none"
