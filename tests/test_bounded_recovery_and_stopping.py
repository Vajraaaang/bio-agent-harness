"""Bounded operational recovery, scientific pivots, and epistemic stop criteria."""

import hashlib

import pytest

from devbench.engine.epistemic_graph import (
    evaluate_stopping,
    failed_estimate,
    recovery_action,
)


def _digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def _attempts(count):
    return [
        {
            "receipt_sha256": _digest(f"failed receipt {i}"),
            "script_sha256": _digest(f"failed source {i}"),
            "stderr": f"SyntaxError at line {i + 1}",
        }
        for i in range(count)
    ]


def test_transient_requires_cleanup_and_stops_after_two_unchanged_retries():
    for count, action in ((1, "retry"), (2, "retry"), (3, "pause")):
        receipts = _attempts(count)
        assert (
            recovery_action(1, attempts=receipts, cleanup_state="unknown")["action"]
            == "pause"
        )
        result = recovery_action(1, attempts=receipts, cleanup_state="confirmed")
        assert result["action"] == action and result["attempt_history"] == receipts


@pytest.mark.parametrize(("lane", "limit"), [("tier1", 2), ("tier2", 5)])
def test_failed_code_requires_a_new_revision_and_retains_all_failed_receipts(
    lane, limit
):
    for count in range(1, limit + 2):
        receipts = _attempts(count)
        result = recovery_action(
            2, attempts=receipts, cleanup_state="confirmed", lane=lane
        )
        assert result["action"] == ("repair" if count <= limit else "pause")
        assert result["attempt_history"] == receipts
        result["attempt_history"][0]["stderr"] = "overwritten"
        assert receipts[0]["stderr"].startswith("SyntaxError")
    with pytest.raises(ValueError):
        recovery_action(
            2,
            attempts=[{"receipt_sha256": _digest("receipt")}],
            lane=lane,
            cleanup_state="confirmed",
        )


def test_nonconvergence_requires_attributed_pivot_and_preserves_missing_estimates():
    receipts = _attempts(1)
    assert (
        recovery_action(3, attempts=receipts, cleanup_state="confirmed")["action"]
        == "pause"
    )
    pivot = {
        "actor": "operator",
        "reason": "method_change",
        "evidence_sha256": receipts[0]["receipt_sha256"],
    }
    assert (
        recovery_action(3, attempts=receipts, cleanup_state="confirmed", pivot=pivot)[
            "action"
        ]
        == "pivot"
    )
    for updates in [
        {"actor": ""},
        {"reason": "retry"},
        {"evidence_sha256": _digest("other")},
    ]:
        with pytest.raises(ValueError):
            recovery_action(
                3, attempts=receipts, cleanup_state="confirmed", pivot=pivot | updates
            )
    row = failed_estimate("dispersion_nonconvergence")
    assert row["estimate_status"] != "estimated"
    assert row["effect"] is row["p_value"] is row["q_value"] is None


_NEGATIVE = {
    "tested_hypotheses": 20,
    "minimum_q": 0.65,
    "fdr": 0.05,
    "power_or_mde_note": "Small effects unresolved.",
    "probes_assessed": True,
}
_STABLE = {
    "jaccard": 0.95,
    "spearman": 0.98,
    "new_threats": [],
    "unknowns": ["tissue composition"],
}


@pytest.mark.parametrize(
    ("criteria", "condition", "outcome"),
    [
        (
            {
                "approved_dispositions": ["supported", "provisional_exploratory"],
                "all_current": True,
                "critic_passed": True,
                "open_holds": 0,
                "package_sealed": True,
            },
            "S1",
            "completed",
        ),
        ({"primary_negative": [_NEGATIVE]}, "S2", "completed"),
        (
            {
                "active_dispositions": ["awaiting_information"],
                "interim_actions_remaining": 0,
            },
            "S3",
            "abstained",
        ),
        (
            {
                "active_dispositions": ["scientific_refusal"],
                "interim_actions_remaining": 0,
            },
            "S3",
            "refused",
        ),
        (
            {
                "epistemic_state": "E3",
                "exploratory": True,
                "iterations": [_STABLE, _STABLE],
            },
            "S4",
            "advisory",
        ),
        (
            {
                "budget_exhausted": True,
                "resumption_conditions": ["new signed job budget"],
                "verified_steps": 3,
            },
            "S5",
            "partial",
        ),
        (
            {"cancelled": True, "cleanup_state": "confirmed", "verified_steps": 0},
            "S6",
            "unresolved",
        ),
    ],
)
def test_stopping_outcome(criteria, condition, outcome):
    stopped = evaluate_stopping(criteria)
    assert stopped["condition"] == condition and stopped["status"] == outcome


def test_stopping_preserves_confirmatory_work_and_unfinished_diagnostics():
    assert (
        evaluate_stopping(
            {
                "epistemic_state": "E5",
                "exploratory": True,
                "iterations": [_STABLE, _STABLE],
            }
        )
        is None
    )
    assert (
        evaluate_stopping(
            {
                "epistemic_state": "E3",
                "exploratory": True,
                "iterations": [_STABLE, _STABLE | {"unknowns": []}],
            }
        )
        is None
    )
    assert (
        evaluate_stopping(
            {
                "active_dispositions": ["scientific_refusal"],
                "interim_actions_remaining": 1,
            }
        )
        is None
    )
    assert (
        evaluate_stopping({"primary_negative": [_NEGATIVE | {"minimum_q": 0.04}]})
        is None
    )
    with pytest.raises(ValueError):
        evaluate_stopping({"budget_exhausted": True})


@pytest.mark.wal
@pytest.mark.parametrize("ceiling", [None, 3])
def test_class_three_pivots_consume_the_durable_step_budget(tmp_path, ceiling):
    from devbench.engine.workflow_operations import OperationBlocked
    from devbench.platform.adaptive_workflow import AdaptiveWorkflow
    from tests.test_investigation_invalidation import Worker, make, step

    class Nonconvergent(Worker):
        def run(self, envelope):
            return (
                super()
                .run(envelope)
                .model_copy(
                    update={
                        "reason": "solver_nonconvergence",
                        "cleanup_state": "confirmed",
                    }
                )
            )

    flow = make(tmp_path)
    if ceiling is not None:
        with flow.authority._execution_tx("study") as db:
            db.execute(
                "INSERT INTO investigation_metadata "
                "(lineage_id,privacy_floor,max_aim_revisions,updated_revision) "
                "VALUES ('study','synthetic',?,0)",
                (ceiling,),
            )
    node = step("fit")
    flow.insert(node)
    worker = Nonconvergent(fail={"fit"})
    for i in range((ceiling or 12) + 1):
        failed = flow.dispatch("fit", worker, actor="scientist")
        assert failed["status"] == "failed"
        node = node.model_copy(update={"parameters_sha256": _digest(f"model {i}")})
        change = {
            "reason": "method_change",
            "actor": "scientist",
            "evidence_sha256": failed["receipt_sha256"],
        }
        if i == (ceiling or 12):
            reopened = AdaptiveWorkflow(flow.ledger, "study")
            revision = reopened.status()["revision"]
            with pytest.raises(
                OperationBlocked, match="scientific_revision_budget_exhausted"
            ):
                reopened.revise(node, **change)
            assert reopened.status()["revision"] == revision
        else:
            flow.revise(node, **change)


@pytest.mark.wal
def test_sealed_mixed_aims_finish_at_quota_and_cancellation_wins(tmp_path):
    from devbench.engine.epistemic_graph import transition_aim
    from tests.test_thesis_aims import _aim, _approve, _lifecycle, _run_evidence

    flow, aims = _lifecycle(tmp_path)
    aims.propose(_aim("explore"))
    aims.propose(
        _aim(
            "confirm",
            kind="confirmatory",
            evaluation_sha256s=[_digest("cohort")],
            multiplicity={
                "family_id": "family",
                "aim_ids": ["confirm"],
                "fdr": 0.05,
                "hypotheses_sha256": _digest("family"),
            },
        )
    )
    for name in ("explore", "confirm"):
        _approve(aims, name)
    evidence = _run_evidence(flow, aims, "explore")
    aims.record_outcome(
        "explore",
        version=1,
        status="provisional_exploratory",
        evidence=[evidence],
        rationale="Describe the cohort",
        uncertainty="Small cohort",
    )
    with flow.authority._execution_tx("study") as db:
        transition_aim(
            db,
            "study",
            "confirm",
            1,
            "E_ABSTAIN",
            {
                "disposition": "scientific_refusal",
                "blocker_verified": True,
                "alternatives_assessed": True,
            },
        )
    aims.record_outcome(
        "confirm",
        version=1,
        status="refused",
        rationale="Missing modality",
        uncertainty="Unavailable on this cohort",
    )
    with flow.authority._execution_tx("study") as db:
        revision = db.execute(
            "SELECT max(updated_revision) FROM aim_epistemic_state "
            "WHERE lineage_id='study'"
        ).fetchone()[0]
        flow.authority._event(
            db,
            "study",
            "research_package_sealed",
            {
                "outcome": "completed",
                "clinical_release_allowed": False,
                "package_root_sha256": _digest("sealed"),
                "aims_revision": revision,
            },
        )
        assert flow.stopping_condition(connection=db) == {
            "condition": "S1",
            "status": "completed",
        }
        execution = flow.authority._load_state(db, "study")
        assert execution["reserved_jobs"] > 0
        execution["max_jobs"] = execution["reserved_jobs"]
        flow.authority._save_state(db, "study", execution)
    assert flow.stopping_condition() == {"condition": "S1", "status": "completed"}
    flow.authority.cancel_execution("study", actor="researcher")
    assert flow.stopping_condition()["condition"] == "S6"
