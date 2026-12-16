"""Matched prior exposure controls for the legacy critic."""

from typing import Literal

import pytest

from devharness.bio.critic import evaluate_forking_paths_holds
from devharness.bio.forking_paths import (
    HOLD_UNSPLIT_COHORT_PEEKING,
    BranchSummary,
    ForkingPathsInput,
    PlanSummary,
    RunAuditRecord,
    audit_run_forking_paths,
)


def snapshot(
    peer: int | None,
    target: int | None,
    *,
    status: Literal["active", "retired"] = "active",
    unit: str = "u",
) -> ForkingPathsInput:
    plans = tuple(
        PlanSummary(
            plan_id=name,
            branch_id=name,
            aim_id=name,
            kernel_id="bulk_de",
            purpose="confirmatory",
            execution_lane="tier1_curated",
            calibration_status="uncalibrated_L1",
            frozen_event_seq=seq,
            inputs_precommitted=True,
        )
        for name, seq in (("a", peer), ("b", target))
    )
    return ForkingPathsInput(
        session_id="s",
        plans=plans,
        branches=(
            BranchSummary(branch_id="a", status=status),
            BranchSummary(branch_id="b", status="active"),
        ),
        runs=tuple(
            RunAuditRecord(
                run_id=p.plan_id,
                plan_id=p.plan_id,
                branch_id=p.branch_id,
                aim_id=p.aim_id,
                kernel_id=p.kernel_id,
                purpose=p.purpose,
                status="completed",
                event_seq=seq,
                biological_unit_hashes=(u,),
                input_matrix_sha256=p.plan_id,
            )
            for p, seq, u in zip(plans, (5, 10), ("u", unit), strict=True)
        ),
    )


@pytest.mark.parametrize("peer,target", [(1, 5), (1, 6), (None, 2), (1, None), (6, 1)])
def test_exposed_active_peer(peer: int | None, target: int | None) -> None:
    data = snapshot(peer, target)
    audit = audit_run_forking_paths(data, target_run_id="b")
    assert audit.requires_l1_cap and audit.active_confirmatory_peer_count == 1
    assert audit.unexempted_peeking_runs[0].run_id == "a"
    assert HOLD_UNSPLIT_COHORT_PEEKING in audit.holds_for_tier("L2")
    assert evaluate_forking_paths_holds(
        primary_audit=None, external_audit=audit, requested_tier="L3"
    )
    assert not audit.holds_for_tier("L1")
    retired = snapshot(peer, target, status="retired")
    assert audit_run_forking_paths(retired, target_run_id="b").requires_l1_cap


def test_joint_freeze_disjoint_and_missing_proof() -> None:
    data = snapshot(1, 2)
    for clean in (data, snapshot(1, 7, unit="other")):
        assert not audit_run_forking_paths(clean, target_run_id="b").requires_l1_cap
    peer, target = data.runs
    for bad in (
        data.model_copy(update={"plans": ()}),
        data.model_copy(
            update={
                "plans": (
                    data.plans[0],
                    data.plans[1].model_copy(update={"inputs_precommitted": False}),
                )
            }
        ),
        data.model_copy(update={"runs": (peer.model_copy(update={"aim_id": "other"}), target)}),
        data.model_copy(update={"runs": (peer.model_copy(update={"event_seq": None}), target)}),
        data.model_copy(update={"runs": (peer.model_copy(update={"event_seq": 10}), target)}),
    ):
        assert audit_run_forking_paths(bad, target_run_id="b").requires_l1_cap
