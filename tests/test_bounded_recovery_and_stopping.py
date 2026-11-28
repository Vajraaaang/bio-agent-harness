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
