"""A compute withdrawal closes current use, including prior exports, without erasing custody."""

from __future__ import annotations

import io
import zipfile
from typing import TYPE_CHECKING, Any

import pytest

from devharness.custody.epistemic import propagate_invalidation
from devharness.interfaces.mcp_server import DevHarnessMcpController
from devharness.interfaces.studio_report import build_session_package_zip

if TYPE_CHECKING:
    import test_retirement_ports as ports
else:
    from tests import test_retirement_ports as ports

ctrl = ports.ctrl
HOLD = "compute_evidence_withdrawn"


def _run(ctrl: DevHarnessMcpController, aim: str, seed: int) -> tuple[str, str, str]:
    args = ports._prepare(ctrl, aim, seed)
    assert ports._call(ctrl, "aim_transition", aim_id=aim, target_state="E2")["ok"]
    run = ports._call(ctrl, "kernel_run", purpose="exploratory", **args)
    assert run["ok"], run
    rid, tid = run["run_id"], run["payload"]["table_id"]
    assert ports._call(ctrl, "aim_transition", aim_id=aim, target_state="E3", run_id=rid)["ok"]
    review = _review(ctrl, aim, rid)
    assert review["ok"] and review["verdict"] == "PASS" and review["claim_tier"] == "L1"
    return rid, tid, review["review_id"]


def _review(ctrl: DevHarnessMcpController, aim: str, rid: str) -> dict[str, Any]:
    return ports._call(
        ctrl,
        "critic_review",
        aim_id=aim,
        run_id=rid,
        claim_type="differential_expression",
        requested_tier="L1",
    )


def _plot(ctrl: DevHarnessMcpController, tid: str, **kw: Any) -> dict[str, Any]:
    return ports._call(ctrl, "plot_render", chart_type="volcano", title="DE", table_id=tid, **kw)


def _denied(response: dict[str, Any]) -> None:
    assert response["ok"] is False, response
    assert response["diagnostics"][0]["message"] == HOLD, response


def test_compute_withdrawal_and_independent_neighbor(ctrl: DevHarnessMcpController) -> None:
    rid, tid, review = _run(ctrl, "a", 313)
    table, digest = ctrl.ops.resolve_artifact(tid, session_id="s")
    plot = _plot(ctrl, tid, run_id=rid)
    assert plot["ok"]
    before = ports._report(ctrl)
    assert {f["source_artifact_id"] for f in before["key_findings"]} == {tid}
    propagate_invalidation(
        ctrl.ledger,
        session_id="s",
        seeds=[("run", rid, "compute")],
        reason="Synthetic evidence withdrawal",
    )
    _denied(_plot(ctrl, tid, run_id=rid))
    _denied(_plot(ctrl, tid))
    _denied(_review(ctrl, "a", rid))
    for aid in (tid, plot["plot_id"]):
        with pytest.raises(PermissionError, match=HOLD):
            ctrl.ops.resolve_artifact(aid, session_id="s")
    assert ctrl.ops._verified_bytes(tid, session_id="s") == (table, digest)
    receipt = ports._call(ctrl, "run_receipt", run_id=rid)
    assert receipt["historical_only"] and receipt["current_authority"] is False
    assert receipt["hold"] == HOLD and receipt["historical_record"]["receipt"]["table_id"] == tid
    with pytest.raises(ValueError, match="non-stale PASS critic review"):
        ctrl.ops.transition_aim_with_approvals(
            session_id="s",
            aim_id="a",
            target_state="E6",
            run_id=rid,
            review_id=review,
            requested_tier="L1",
        )
    with pytest.raises(PermissionError, match="Stale"):
        build_session_package_zip(report=before, ops=ctrl.ops, session_id="s")
    report = ports._report(ctrl)
    assert not report["key_findings"] and not report["findings_and_figures"]["primary_runs"]
    assert report["kpis"]["evidence_tier"] == "none"
    assert HOLD in report["conclusions_and_uncertainty"]["unmet_gates"]
    assert not report["executive_summary"]["seal_summary"]
    assert "withdrawn" in report["executive_summary"]["lead"]
    other, valid, _ = _run(ctrl, "b", 314)
    assert _plot(ctrl, valid, run_id=other)["ok"]
    mixed = ports._report(ctrl)
    assert {f["source_artifact_id"] for f in mixed["key_findings"]} == {valid}
    assert [r["run_id"] for r in mixed["findings_and_figures"]["primary_runs"]] == [other]
    assert mixed["kpis"]["evidence_tier"] == "L1"
    data, _ = build_session_package_zip(report=mixed, ops=ctrl.ops, session_id="s")
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        assert HOLD.encode() in archive.read("summary.md")
        assert any(valid in name for name in archive.namelist())
        assert not any(tid in name or plot["plot_id"] in name for name in archive.namelist())
    assert ctrl.ledger.verify_chain()[0]


def test_review_only_withdrawal_keeps_exploration(ctrl: DevHarnessMcpController) -> None:
    rid, tid, review = _run(ctrl, "a", 313)
    propagate_invalidation(
        ctrl.ledger,
        session_id="s",
        seeds=[("critic_review", review, "claim")],
        reason="Revisit interpretation",
    )
    assert _plot(ctrl, tid, run_id=rid)["ok"]
    report = ports._report(ctrl)
    assert {f["source_artifact_id"] for f in report["key_findings"]} == {tid}
    assert HOLD not in report["conclusions_and_uncertainty"]["unmet_gates"]
    assert _review(ctrl, "a", rid)["verdict"] == "PASS"


def test_primary_table_withdrawal_revokes_cached_seal(ctrl: DevHarnessMcpController) -> None:
    args = ports._prepare(ctrl, "a", 313)
    assert ports._call(ctrl, "aim_transition", aim_id="a", target_state="E2")["ok"]
    origin = ports._call(ctrl, "kernel_run", purpose="exploratory", **args)
    cached = ports._call(ctrl, "kernel_run", purpose="exploratory", use_cache=True, **args)
    assert cached["cache_hit"] and cached["cache_source_run_id"] == origin["run_id"]
    rid, tid = cached["run_id"], origin["payload"]["table_id"]
    assert ports._call(ctrl, "aim_transition", aim_id="a", target_state="E3", run_id=rid)["ok"]
    review = _review(ctrl, "a", rid)
    assert review["verdict"] == "PASS"
    ctrl.ops.transition_aim_with_approvals(
        session_id="s",
        aim_id="a",
        target_state="E6",
        run_id=rid,
        review_id=review["review_id"],
        requested_tier="L1",
        reason="Original synthetic finding",
    )
    assert ports._report(ctrl)["executive_summary"]["seal_summary"] == "Original synthetic finding"
    propagate_invalidation(
        ctrl.ledger,
        session_id="s",
        seeds=[("artifact", tid, "compute")],
        reason="Withdraw the primary output",
    )
    _denied(_plot(ctrl, tid, run_id=rid))
    _denied(_review(ctrl, "a", rid))
    report = ports._report(ctrl)
    assert report["kpis"]["evidence_tier"] == "none"
    assert not report["executive_summary"]["seal_summary"]
    assert not report["key_findings"]
    assert not report["findings_and_figures"]["primary_runs"]
    state = ports._call(ctrl, "session_state")
    assert all(r["hold"] == HOLD for r in state["runs"])
    for stopping in (
        state["stopping"],
        ports._call(ctrl, "session_open")["stopping"],
        report["conclusions_and_uncertainty"]["stopping"],
    ):
        assert stopping["ready_to_seal"] is False
        assert stopping["aims"][0]["claim_tier"] == "none"
    assert ctrl.ledger.verify_chain()[0]
