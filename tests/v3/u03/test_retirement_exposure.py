"""Synthetic public R04 controls. No fit, ledger mutation or grant."""

from itertools import permutations
from typing import Any

import pytest

from devharness.bio.critic import evaluate_forking_paths_holds
from devharness.bio.forking_paths import (
    HOLD_RETIRED_BRANCH_PEEKING,
    HOLD_UNSPLIT_COHORT_PEEKING,
    ArtifactNode,
    ForkingPathsInput,
    LineageEdge,
    audit_run_forking_paths,
    is_outcome_revealing_run,
    summarize_session_forking_paths,
)

from .test_exposure import snapshot


def _prior(data: ForkingPathsInput, **changes: Any) -> ForkingPathsInput:
    first, *rest = data.runs
    return data.model_copy(update={"runs": (first.model_copy(update=changes), *rest)})


def _held(data: ForkingPathsInput) -> tuple[str, ...]:
    audit = audit_run_forking_paths(data, target_run_id="b")
    return tuple(link.run_id for link in audit.unexempted_peeking_runs)


@pytest.mark.parametrize("status", ["failed", "cancelled", "abstained", "running", "queued"])
def test_partial_output_survives_status(status: str) -> None:
    data = _prior(
        snapshot(1, 6, status="retired"),
        purpose="exploratory",
        status=status,
        output_artifact_ids=("partial",),
    )
    assert is_outcome_revealing_run(data.runs[0])
    audit = audit_run_forking_paths(data, target_run_id="b")
    assert audit.holds == (HOLD_UNSPLIT_COHORT_PEEKING, HOLD_RETIRED_BRANCH_PEEKING)
    assert audit.selection_bias_disclosure and "conditional" in audit.selection_bias_disclosure
    assert not evaluate_forking_paths_holds(
        primary_audit=audit, external_audit=None, requested_tier="L1"
    )
    summary = summarize_session_forking_paths(data)
    assert summary.outcome_revealing_runs == 2
    assert summary.non_completed_runs_excluded == 0
    assert summary.retired_branch_outcome_revealing_runs == 1
    assert summary.flagged_confirmatory_run_ids == ("b",)
    assert not summary.clinical_release_allowed
    assert not _held(_prior(data, kernel_id="matrix_audit"))
    assert _held(_prior(data, kernel_id="matrix_audit", execution_lane="tier2_exploratory"))


@pytest.mark.parametrize("status", ["failed", "cancelled", "abstained", "running", "queued"])
def test_unknown_access_is_possible_without_a_result(status: str) -> None:
    data = _prior(snapshot(1, 2), status=status, input_matrix_sha256=None)
    assert not is_outcome_revealing_run(data.runs[0])
    assert _held(data) == ("a",)
    summary = summarize_session_forking_paths(data)
    assert summary.unresolved_access_run_ids == ("a",)
    assert summary.non_completed_runs_excluded == 0
    assert summary.clean_confirmatory_run_ids == ()
    assert summary.flagged_confirmatory_run_ids == ("b",)
    assert not _held(_prior(data, biological_unit_hashes=("other",)))


@pytest.mark.parametrize("status", ["cancelled", "failed"])
def test_independent_pre_access_closure(status: str) -> None:
    data = _prior(snapshot(1, 6), status=status, input_matrix_sha256=None)
    closure = dict(
        session_id="s",
        run_id="a",
        branch_id="a",
        plan_id="a",
        status=status,
        queued_seq=3,
        closed_seq=5,
    )

    def recorded(**changes: Any) -> ForkingPathsInput:
        return ForkingPathsInput.model_validate(
            dict(data.model_dump(), pre_access_closures=[{**closure, **changes}])
        )

    clean = recorded()
    assert not _held(clean)
    summary = summarize_session_forking_paths(clean)
    assert summary.total_runs == 2 and summary.non_completed_runs_excluded == 1
    assert summary.clean_confirmatory_run_ids == ("b",)
    assert _held(data) == ("a",)
    for change in (
        dict(session_id="other"),
        dict(run_id="other"),
        dict(branch_id="other"),
        dict(plan_id="other"),
        dict(queued_seq=5),
        dict(closed_seq=6),
        dict(status="failed" if status == "cancelled" else "cancelled"),
    ):
        assert _held(recorded(**change)) == ("a",)
    for conflict in (
        dict(output_artifact_ids=("partial",)),
        dict(first_access_seq=4),
        dict(evidence_tier="L1"),
        dict(input_matrix_sha256="measured"),
    ):
        assert _held(_prior(clean, **conflict)) == ("a",)


@pytest.mark.parametrize("units", [(), (" ",), ("different", "")])
def test_unknown_exploratory_units(units: tuple[str, ...]) -> None:
    data = _prior(snapshot(1, 6), purpose="exploratory", biological_unit_hashes=units)
    audit = audit_run_forking_paths(data, target_run_id="b")
    assert audit.unexempted_peeking_count == 1
    assert audit.unexempted_peeking_runs[0].match_reasons == ("unverified_peer_independence",)
    assert not _held(_prior(data, biological_unit_hashes=("different",)))
    assert not _held(_prior(data, event_seq=11))
    assert _held(_prior(data, event_seq=None)) == ("a",)


def test_ancestral_units_survive_derivation() -> None:
    data = _prior(
        snapshot(1, 6),
        purpose="exploratory",
        biological_unit_hashes=("alias",),
        input_artifact_ids=("child",),
    )
    root = ArtifactNode(
        artifact_id="root",
        sha256="source",
        source_lane="intake",
        measurement_class="unknown",
        biological_unit_hashes=("u",),
    )
    child = ArtifactNode(
        artifact_id="child",
        sha256="derived",
        source_lane="tier1_curated",
        measurement_class="unknown",
    )
    edge = LineageEdge(child_artifact_id="child", parent_artifact_id="root", relation="qc")
    data = data.model_copy(update={"artifacts": (child, root), "artifact_lineage": (edge,)})
    assert _held(data) == ("a",)
    distinct = root.model_copy(update={"biological_unit_hashes": ("alias",)})
    assert not _held(data.model_copy(update={"artifacts": (distinct, child)}))


@pytest.mark.parametrize("freeze,expected", [(4, ()), (5, ("c",)), (6, ("c",))])
def test_joint_freeze_before_first_related_access(freeze: int, expected: tuple[str, ...]) -> None:
    data = snapshot(1, 2)
    c = data.runs[0].model_copy(
        update=dict(run_id="c", plan_id="c", event_seq=8, input_matrix_sha256="c")
    )
    plan = data.plans[0].model_copy(update=dict(plan_id="c", frozen_event_seq=freeze))
    for order in permutations((*data.runs, c)):
        permuted = data.model_copy(update={"runs": order, "plans": (plan, *data.plans)})
        assert _held(permuted) == expected
    other = _prior(data, biological_unit_hashes=("distinct",))
    assert not _held(
        other.model_copy(update={"runs": (*other.runs, c), "plans": (*data.plans, plan)})
    )


def test_first_access_precedes_terminal_event() -> None:
    data = snapshot(1, 4)
    for status in ("completed", "cancelled", "failed"):
        late = _prior(data, status=status, event_seq=12, first_access_seq=11)
        assert not _held(late)
        early = _prior(late, first_access_seq=3)
        assert _held(early) == ("a",)
        assert _held(_prior(late, event_seq=9, first_access_seq=4)) == ("a",)
        assert not _held(_prior(late, event_seq=9, first_access_seq=5))
        assert _held(_prior(late, event_seq=9, first_access_seq=11)) == ("a",)
