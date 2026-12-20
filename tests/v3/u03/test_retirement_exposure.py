"""Synthetic public R04 controls. No fit, ledger mutation or grant."""

from itertools import permutations
from pathlib import Path
from typing import Any

import pytest

from devharness.bio.critic import evaluate_forking_paths_holds
from devharness.bio.forking_paths import (
    HOLD_RETIRED_BRANCH_PEEKING,
    HOLD_UNSPLIT_COHORT_PEEKING,
    ArtifactNode,
    EpistemicTransitionSummary,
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
    (link,) = audit.unexempted_peeking_runs
    assert link.attempt_status == status and not link.access_unresolved
    assert link.event_seq == 5 and link.first_access_seq is None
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
    (link,) = summary.confirmatory_audits[0].unexempted_peeking_runs
    assert link.attempt_status == status and link.access_unresolved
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
    branch, other = clean.branches
    for dates in (
        {"created_seq": 8},
        {"created_seq": 2},
        {"status": "retired", "retired_seq": 2},
        {"status": "retired", "retired_seq": 5},
        {"status": "retired"},
        {"retired_seq": 9},
    ):
        changed = branch.model_copy(update=dates)
        assert _held(clean.model_copy(update={"branches": (changed, other)})) == ("a",)
    late = branch.model_copy(update={"status": "retired", "retired_seq": 8})
    assert not _held(clean.model_copy(update={"branches": (late, other)}))
    assert _held(clean.model_copy(update={"branches": (other,)})) == ("a",)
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


def test_workspace_failure_retained_without_a_table(tmp_path: Path) -> None:
    from devharness.custody.policy import init_workspace_policy
    from devharness.interfaces.mcp_server import DevHarnessMcpController
    from devharness.runtime.executor import ExecutionRequest

    ws = tmp_path / "ws"
    init_workspace_policy(ws, "public_only")
    (ws / "counts.csv").write_text("feature_id,s1,s2\nf,1,2\n")
    (ws / "meta.csv").write_text("sample_id,arm\ns1,a\ns1,b\n")
    ctl = DevHarnessMcpController(ws)
    try:
        ctl.ledger.create_session(session_id="s", title="exposure", workspace_mode="public_only")
        assert ctl.ops.audit_forking_paths("s")["total_runs"] == 0
        failed = ctl.executor.execute_tier1(
            ExecutionRequest(
                session_id="s",
                branch_id="s:main",
                kernel_id="bulk_de",
                purpose="exploratory",
                execution_lane="tier1_curated",
                parameters=dict(
                    expression="counts.csv", metadata="meta.csv", formula="~ arm", target_term="arm"
                ),
            )
        )
        assert failed.status == "failed" and "KEY_MISMATCH" in str(failed.error)
        prefix = ctl.ledger.verify_chain()
        assert prefix[0]
        for _ in range(2):
            report = ctl.ops.audit_forking_paths("s")
            assert report["completed_runs"] == 0 and report["total_runs"] == 1
            assert report["exploratory_outcome_revealing_runs"] == 1
            assert report["unresolved_access_run_ids"] == [failed.run_id]
            assert not report["clean_confirmatory_run_ids"]
            assert ctl.ledger.verify_chain() == prefix
    finally:
        ctl.close()


def test_missing_joint_identity_and_contradictory_retirement() -> None:
    data = snapshot(1, 2)
    assert not _held(data)
    assert _held(
        data.model_copy(
            update={
                "plans": tuple(p.model_copy(update={"aim_id": None}) for p in data.plans),
                "runs": tuple(r.model_copy(update={"aim_id": None}) for r in data.runs),
            }
        )
    ) == ("a",)
    retired = data.branches[0].model_copy(update={"retired_seq": 6})
    assert _held(data.model_copy(update={"branches": (retired, data.branches[1])})) == ("a",)


def test_benchmark_requires_bound_pre_access_protocol() -> None:
    data = snapshot(1, 2)
    benchmark = data.plans[1].model_copy(update={"plan_id": "p", "purpose": "benchmark"})
    transition = EpistemicTransitionSummary(
        aim_id="b", from_state="E2", to_state="E4", plan_id="p", event_seq=3
    )
    prior = data.runs[1].model_copy(
        update=dict(run_id="a", plan_id="p", purpose="benchmark", event_seq=8)
    )
    data = data.model_copy(
        update={"plans": (benchmark,), "runs": (prior, data.runs[1]), "transitions": (transition,)}
    )
    assert not _held(data)
    for change in (
        dict(aim_id="other"),
        dict(branch_id="other"),
        dict(kernel_id="pathways_ulm"),
        dict(first_access_seq=3),
        dict(first_access_seq=1),
        dict(status="cancelled"),
    ):
        assert _held(_prior(data, **change)) == ("a",)
    assert not _held(_prior(data, status="cancelled", first_access_seq=4))
    first, benchmark_branch = data.branches
    # A separate benchmark on another branch has its own creation boundary.
    child_plan = benchmark.model_copy(
        update={"plan_id": "q", "branch_id": "c", "frozen_event_seq": 5}
    )
    prior_child = prior.model_copy(update={"plan_id": "q", "branch_id": "c"})
    child = benchmark_branch.model_copy(update={"branch_id": "c", "parent_branch_id": "b"})
    for seq in (4, 5, 6, 9):
        child_history = data.model_copy(
            update={
                "plans": (benchmark, child_plan),
                "runs": (prior_child, data.runs[1]),
                "branches": (*data.branches, child.model_copy(update={"created_seq": seq})),
            }
        )
        assert _held(child_history) == (() if seq == 4 else ("a",))
    for created, parent_created, parent_end, permitted in (
        (4, 1, None, True),
        (4, 6, None, False),
        (None, 6, None, False),
        (4, 4, None, False),
        (4, 1, 3, False),
        (4, 1, 4, False),
        (4, 1, 7, True),
    ):
        parent = first.model_copy(
            update={
                "created_seq": parent_created,
                "retired_seq": parent_end,
                "status": "active" if parent_end is None else "retired",
            }
        )
        related = child.model_copy(
            update={"created_seq": created, "parent_branch_id": parent.branch_id}
        )
        candidate = child_history.model_copy(
            update={"branches": (parent, benchmark_branch, related)}
        )
        assert _held(candidate) == (() if permitted else ("a",))
    for seq in (1, 2, 6):
        branch = benchmark_branch.model_copy(update={"created_seq": seq})
        decision = _held(data.model_copy(update={"branches": (first, branch)}))
        assert decision == (() if seq == 1 else ("a",))
    impossible = benchmark_branch.model_copy(update={"retired_seq": 2})
    assert _held(data.model_copy(update={"branches": (first, impossible)})) == ("a",)


def _separated_folds() -> ForkingPathsInput:
    data = snapshot(1, 2)
    raw = ArtifactNode(
        artifact_id="raw",
        sha256="raw",
        source_lane="intake",
        measurement_class="raw_integer_counts",
        input_matrix_sha256="parent",
    )
    folds = tuple(
        ArtifactNode(
            artifact_id=name,
            sha256=name,
            source_lane="tier1_curated",
            measurement_class="raw_integer_counts",
            count_1_verified=True,
        )
        for name in ("left", "right")
    )
    edges = tuple(
        LineageEdge(
            child_artifact_id=f.artifact_id, parent_artifact_id="raw", relation="countsplit_fold"
        )
        for f in folds
    )
    split = data.runs[0].model_copy(
        update=dict(
            run_id="split",
            plan_id="split",
            kernel_id="scrna_nb_countsplit",
            purpose="exploratory",
            input_artifact_ids=("raw",),
            event_seq=3,
            fold_1_artifact_id="left",
            fold_2_artifact_id="right",
            output_artifact_ids=("left", "right"),
        )
    )
    prior = data.runs[0].model_copy(
        update=dict(purpose="exploratory", input_matrix_sha256=None, input_artifact_ids=("left",))
    )
    target = data.runs[1].model_copy(
        update=dict(input_matrix_sha256=None, input_artifact_ids=("right",))
    )
    return data.model_copy(
        update=dict(runs=(prior, target, split), artifact_lineage=edges, artifacts=(raw, *folds))
    )


def _split(data: ForkingPathsInput, **changes: Any) -> ForkingPathsInput:
    prior, target, split = data.runs
    return data.model_copy(update={"runs": (prior, target, split.model_copy(update=changes))})


def test_disjoint_folds_share_source_but_require_prior_split() -> None:
    data = _separated_folds()
    clean = audit_run_forking_paths(data, target_run_id="b")
    assert clean.countsplit_proof.exempt_prior_run_ids == ("a",)
    assert not clean.requires_l1_cap
    assert _held(_prior(data, first_access_seq=2)) == ("a",)
    assert _held(_prior(data, event_seq=None, created_at="later")) == ("a",)
    assert _held(_prior(data, input_artifact_ids=("right",))) == ("a",)


@pytest.mark.parametrize(
    "publication,first_access,exempt",
    [(4, 3, True), (5, 3, False), (8, None, False), (8, 3, False), (None, 3, False)],
)
def test_publication_precedes_exploration_and_sets_peer_boundary(
    publication: int | None, first_access: int | None, exempt: bool
) -> None:
    data = _split(_separated_folds(), event_seq=publication, first_access_seq=first_access)
    prior, target, split = data.runs
    peer = target.model_copy(update=dict(run_id="c", plan_id="c", event_seq=9))
    plan = data.plans[1].model_copy(update=dict(plan_id="c", frozen_event_seq=6))
    # At 6 the peer can still commit before its own read at 9, but not before 5.
    for order in permutations((prior, target, split, peer)):
        session = data.model_copy(update=dict(runs=order, plans=(*data.plans, plan)))
        audit = audit_run_forking_paths(session, target_run_id="b")
        assert audit.countsplit_proof.exempt_prior_run_ids == (("a",) if exempt else ())
        assert _held(session) == (() if exempt else ("a", "c"))
        assert audit.requires_l1_cap is not exempt


@pytest.mark.parametrize("publication", [4, 5, 8, 10, 11])
def test_publication_precedes_target_first_view(publication: int) -> None:
    data = _split(_separated_folds(), event_seq=publication, first_access_seq=3)
    prior, target, split = data.runs
    target = target.model_copy(update={"first_access_seq": 5})
    data = data.model_copy(update={"runs": (prior, target, split)})
    proof = audit_run_forking_paths(data, target_run_id="b").countsplit_proof
    assert proof.verified is (publication < 5)
    assert _held(data) == (() if publication < 5 else ("a",))


@pytest.mark.parametrize("side", ["prior", "target"])
@pytest.mark.parametrize("receipt", ["matching", "conflicting", "absent"])
def test_staged_opposite_fold_survives_receipt_conflict(side: str, receipt: str) -> None:
    data = _separated_folds()
    if receipt != "absent":
        left, right = "left", "right"
        if receipt == "conflicting":
            if side == "prior":
                right = "alt"
            else:
                left = "alt"
        data = _split(data, fold_1_sha256=left, fold_2_sha256=right)
    prior, target, split = data.runs
    prior = prior.model_copy(
        update={"input_file_sha256s": ("right" if side == "prior" else "left",)}
    )
    target = target.model_copy(
        update={"input_file_sha256s": ("left" if side == "target" else "right",)}
    )
    staged = data.model_copy(update={"runs": (prior, target, split)})
    assert _held(staged) == ("a",)
    summary = summarize_session_forking_paths(data)
    if receipt == "conflicting":
        assert not summary.verified_countsplit_runs
        assert _held(data) == ("a",)
    else:
        assert summary.verified_countsplit_runs == ("split",)
        assert not _held(data)


@pytest.mark.parametrize(
    "fault",
    ["no_edges", "one_edge", "wrong_source", "missing_source", "missing_output", "wrong_lane"],
)
def test_split_needs_both_outputs_from_recorded_parent(fault: str) -> None:
    data = _separated_folds()
    raw, left, right = data.artifacts
    if fault == "no_edges":
        data = data.model_copy(update={"artifact_lineage": ()})
    elif fault == "one_edge":
        data = data.model_copy(update={"artifact_lineage": data.artifact_lineage[:1]})
    elif fault == "wrong_source":
        other = raw.model_copy(update=dict(artifact_id="other", sha256="other"))
        data = _split(data, input_artifact_ids=("other",))
        data = data.model_copy(update={"artifacts": (*data.artifacts, other)})
    elif fault == "missing_source":
        data = data.model_copy(update={"artifacts": (left, right)})
    elif fault == "missing_output":
        data = _split(data, output_artifact_ids=("left",))
    else:
        right = right.model_copy(update={"source_lane": "tier2_exploratory"})
        data = data.model_copy(update={"artifacts": (raw, left, right)})
    assert _held(data) == ("a",)
    summary = summarize_session_forking_paths(data)
    assert summary.verified_countsplit_runs == ()
    assert summary.flagged_confirmatory_run_ids == ("b",)
    assert summary.confirmatory_audits[0].countsplit_proof.rejection_reasons


@pytest.mark.parametrize(
    "changes",
    [
        {"fold_1_sha256": ""},
        {"fold_2_sha256": " "},
        {"input_file_sha256s": ("other",)},
        {"input_artifact_ids": ()},
        {"input_artifact_ids": ("raw", "other")},
        {"first_access_seq": 4},
        {"event_seq": None},
    ],
)
def test_split_rejects_unreconciled_publication(changes: dict[str, Any]) -> None:
    data = _split(_separated_folds(), **changes)
    assert _held(data) == ("a",)
    assert not summarize_session_forking_paths(data).verified_countsplit_runs


def test_prefixed_fold_identity_matches_staged_files() -> None:
    data = _split(
        _separated_folds(),
        fold_2_sha256="sha256:right",
        input_file_sha256s=("sha256:raw",),
        output_artifact_ids=("right", "summary", "left"),
    )
    clean = _prior(data, input_file_sha256s=("sha256:left",))
    assert not _held(clean)
    assert _held(_prior(data, input_file_sha256s=("sha256:right",))) == ("a",)


def test_reconciled_failure_preserves_independent_peer_check() -> None:
    from devharness.bio.critic import validate_claim_scope
    from devharness.bio.forking_paths import PreAccessClosure

    data = snapshot(1, 2)
    failed = data.runs[0].model_copy(
        update=dict(
            run_id="failed",
            plan_id="p",
            purpose="exploratory",
            status="failed",
            input_matrix_sha256=None,
            event_seq=4,
        )
    )
    plan = data.plans[0].model_copy(
        update=dict(
            plan_id="p", purpose="exploratory", frozen_event_seq=None, inputs_precommitted=False
        )
    )
    closure = PreAccessClosure(
        session_id="s",
        run_id="failed",
        branch_id="a",
        plan_id="p",
        status="failed",
        queued_seq=3,
        closed_seq=4,
    )
    blind = failed.model_copy(
        update=dict(
            run_id="audit", plan_id="q", kernel_id="matrix_audit", event_seq=6, status="completed"
        )
    )
    clean = data.model_copy(
        update=dict(
            runs=(failed, blind, *data.runs),
            plans=(plan, *data.plans),
            pre_access_closures=(closure,),
        )
    )
    assert _held(clean.model_copy(update={"plans": (plan,)})) == ("a",)
    assert _held(clean.model_copy(update={"pre_access_closures": ()})) == ("failed", "a")
    assert _held(clean.model_copy(update={"pre_access_closures": (closure, closure)})) == (
        "failed",
        "a",
    )
    audit = audit_run_forking_paths(clean, target_run_id="b")
    assert not audit.requires_l1_cap and not audit.holds
    assert audit.active_confirmatory_peer_count == 1
    assert audit.outcome_blind_prior_count == 1
    assert not validate_claim_scope(
        claim_type="differential_expression",
        design_kind="observational",
        calibration_status="operator_acknowledged_L1",
        requested_tier="L1",
        forking_paths_audit=audit,
    )


@pytest.mark.parametrize("side", [0, 1])
def test_staged_derived_opposite_fold_cannot_be_exempt(side: int) -> None:
    data = _separated_folds()
    prior, target, split = data.runs
    runs = [prior, target, split]
    consumer = runs[1 - side]
    parent = consumer.input_artifact_ids[0]
    derived = data.artifacts[1].model_copy(update={"artifact_id": "qc", "sha256": "a" * 64})
    edge = LineageEdge(child_artifact_id="qc", parent_artifact_id=parent, relation="qc")
    runs[1 - side] = consumer.model_copy(update={"input_artifact_ids": ("qc",)})
    sibling = data.model_copy(
        update={
            "artifacts": (*data.artifacts, derived),
            "artifact_lineage": (*data.artifact_lineage, edge),
            "runs": tuple(runs),
        }
    )
    assert not _held(sibling)
    runs[side] = runs[side].model_copy(update={"input_file_sha256s": ("sha256:" + derived.sha256,)})
    assert _held(sibling.model_copy(update={"runs": tuple(runs)})) == ("a",)


def test_alias_of_same_direct_matrix_is_not_a_disjoint_view() -> None:
    data = _separated_folds()
    prior, target, split = data.runs
    a = prior.model_copy(update={"input_matrix_sha256": "b" * 64})

    def same(value: str) -> tuple[str, ...]:
        b = target.model_copy(update={"input_matrix_sha256": value})
        return _held(data.model_copy(update={"runs": (a, b, split)}))

    assert not same("sha256:" + "c" * 64)
    assert same("b" * 64) == same("sha256:" + "b" * 64) == ("a",)


@pytest.mark.parametrize(
    "birth, target_birth, retired, valid",
    [
        (1, 4, None, True),
        (4, 4, None, False),
        (6, 4, None, False),
        (1, 4, 4, False),
        (1, 4, 6, True),
        (1, 5, None, False),
        (1, 6, None, False),
    ],
)
def test_target_branch_lifetime_for_benchmark(
    birth: int, target_birth: int, retired: int | None, valid: bool
) -> None:
    data = snapshot(1, 2)
    root = data.branches[1].model_copy(update={"created_seq": 0})
    parent = data.branches[0].model_copy(
        update={
            "parent_branch_id": "b",
            "created_seq": birth,
            "retired_seq": retired,
            "status": "active" if retired is None else "retired",
        }
    )
    target_branch = root.model_copy(
        update={"branch_id": "c", "parent_branch_id": "a", "created_seq": target_birth}
    )
    benchmark = data.plans[1].model_copy(update={"plan_id": "p", "purpose": "benchmark"})
    target_plan = data.plans[1].model_copy(
        update={"plan_id": "q", "branch_id": "c", "frozen_event_seq": 5}
    )
    prior = data.runs[1].model_copy(
        update={"run_id": "a", "plan_id": "p", "purpose": "benchmark", "event_seq": 8}
    )
    target = data.runs[1].model_copy(update={"plan_id": "q", "branch_id": "c"})
    transition = EpistemicTransitionSummary(
        aim_id="b", from_state="E2", to_state="E4", plan_id="p", event_seq=3
    )
    packet = ForkingPathsInput(
        session_id="s",
        branches=(root, parent, target_branch),
        plans=(benchmark, target_plan),
        runs=(prior, target),
        transitions=(transition,),
    )
    assert _held(packet) == (() if valid else ("a",))
    assert audit_run_forking_paths(packet, target_run_id="b").e4_protocol_proof.verified is valid
    assert ("b" in summarize_session_forking_paths(packet).clean_confirmatory_run_ids) is valid
