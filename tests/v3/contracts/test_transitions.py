"""Independent R2.1 guard examples. These tests do not execute a runtime or grant authority."""

import itertools
import json
from collections.abc import Iterator
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[3]
SPEC = json.loads((ROOT / "contracts/v3/transitions.json").read_text(encoding="utf-8"))

# A positive control and an individually falsifiable prerequisite for each legal edge.
# Lists here are deliberately independent of the machine tables.
ACTIVE = "LEASED RUNNING STAGING"
OPEN = f"WAITING READY WAITING_APPROVAL BLOCKED {ACTIVE} RETRY_WAIT"
PENDING = f"{OPEN} NEEDS_RECONCILIATION CANCEL_REQUESTED"
EARLY = "DRAFT AUDITED SCOPED INVESTIGATING REVIEW_PENDING"
GATES = (
    "PROPOSED ELIGIBILITY_VERIFIED FROZEN AWAITING_APPROVAL AUTHORIZED SPEND_PENDING "
    "SPENT EXECUTING VERIFICATION_PENDING REVIEW_PENDING"
)
PARTITIONS = (
    "UNADMITTED IDENTITY_VERIFIED PARTITIONED DISCOVERY PROTECTED RESERVED CONSUMED DISCLOSED"
)
ACCESS = (
    "DURABLE_INTENT WITNESS_PENDING WITNESS_CONFIRMED LOCAL_COMMIT "
    "ACCESS_AUTHORIZED ACCESS_CONSUMED"
)

EXAMPLES = {
    "Task": [
        ("WAITING", "READY", "inputs", "INPUT_UNAVAILABLE"),
        ("WAITING READY", "WAITING_APPROVAL", "human_gate", "NO_PENDING_DECISION"),
        ("WAITING_APPROVAL", "WAITING", "decision", "DECISION_REQUIRED"),
        ("WAITING READY RETRY_WAIT WAITING_APPROVAL", "BLOCKED", "blocked", "NO_BLOCKER"),
        ("BLOCKED", "WAITING", "resolved", "BLOCKER_REMAINS"),
        ("READY", "LEASED", "capacity", "BUDGET_EXCEEDED"),
        ("LEASED", "RUNNING", "consumed", "SPEND_REQUIRED"),
        ("RUNNING", "STAGING", "staged", "OUTPUT_MISSING"),
        ("STAGING", "SUCCEEDED", "unpublished", "ALREADY_PUBLISHED"),
        (ACTIVE, "RETRY_WAIT", "identical", "RETRY_DEVIATION"),
        ("RETRY_WAIT", "READY", "backoff", "RETRY_TOO_EARLY"),
        (ACTIVE, "FAILED", "technical", "NOT_TECHNICAL_FAILURE"),
        (ACTIVE, "ABSTAINED", "refusal", "NO_ABSTENTION_REASON"),
        (f"{OPEN} CANCEL_REQUESTED", "NEEDS_RECONCILIATION", "uncertain", "NO_UNCERTAINTY"),
        ("NEEDS_RECONCILIATION", "WAITING", "unstarted", "EXECUTION_POSSIBLE"),
        ("NEEDS_RECONCILIATION", "RUNNING", "running", "EXECUTION_UNVERIFIED"),
        ("NEEDS_RECONCILIATION", "STAGING", "staged", "OUTPUT_MISSING"),
        ("NEEDS_RECONCILIATION", "RETRY_WAIT", "reconciled", "RECONCILE_FIRST"),
        ("NEEDS_RECONCILIATION", "FAILED", "reconciled", "RECONCILE_FIRST"),
        ("NEEDS_RECONCILIATION", "ABSTAINED", "reconciled", "RECONCILE_FIRST"),
        (f"{OPEN} NEEDS_RECONCILIATION", "CANCEL_REQUESTED", "cancel", "CANCEL_DENIED"),
        ("CANCEL_REQUESTED", "CANCELLED", "terminated", "TERMINATION_UNVERIFIED"),
        (PENDING, "SUPERSEDED", "superseded", "NO_SUPERSESSION"),
    ],
    "Publication": [
        ("STAGED", "COMMITTED_RESTRICTED", "lease", "STALE_LEASE"),
        ("COMMITTED_RESTRICTED", "ANCHORED", "anchor", "ANCHOR_REQUIRED"),
        ("ANCHORED", "DISCLOSURE_AUTHORIZED", "audience", "DISCLOSURE_DENIED"),
        ("DISCLOSURE_AUTHORIZED", "DISCLOSED", "potential", "EXPOSURE_REQUIRED"),
    ],
    "Exposure": [
        ("potential", "completed", "delivered", "DELIVERY_UNVERIFIED"),
        ("potential", "partial", "interrupted", "NO_PARTIAL_TRANSFER"),
        ("potential", "uncertain", "lost", "NO_LOST_RESPONSE"),
    ],
    "Branch": [
        ("active", "suspended", "pause", "SUSPEND_DENIED"),
        ("suspended", "active", "retained", "CHECKPOINT_INELIGIBLE"),
        ("active suspended", "retired", "retire", "RETIRE_DENIED"),
    ],
    "Correction": [
        ("FENCED", "CLASSIFIED", "classified", "SCOPE_UNKNOWN"),
        ("CLASSIFIED", "PREVIEWED", "closure", "INCOMPLETE_CLOSURE"),
        ("PREVIEWED", "APPLIED", "impact", "IMPACT_UNREVIEWED"),
        ("APPLIED", "RECONCILED", "settled", "CORRECTION_PENDING"),
    ],
    "Eligibility": [
        ("CURRENT", "FENCED", "suspect", "NO_SUSPECT_DEPENDENCY"),
        ("FENCED", "CURRENT", "unaffected", "INVALIDATION_PENDING"),
        ("FENCED", "STALE", "affected", "NO_CONFIRMED_DEFECT"),
    ],
    "Seal": [("CURRENT", "WITHDRAWN", "withdraw", "WITHDRAWAL_UNBOUND")],
    "Aim": [
        ("DRAFT", "AUDITED", "audit", "AUDIT_REQUIRED"),
        ("AUDITED", "SCOPED", "scope", "SCOPE_UNSUPPORTED"),
        ("SCOPED", "INVESTIGATING", "admitted", "PLAN_REQUIRED"),
        ("INVESTIGATING", "REVIEW_PENDING", "evidence", "EVIDENCE_REQUIRED"),
        ("REVIEW_PENDING", "SEALED", "pass", "REVIEW_REQUIRED"),
        (EARLY, "ABSTAINED", "refusal", "NO_ABSTENTION_REASON"),
        (EARLY, "REVISION_REQUIRED", "deviation", "NO_MATERIAL_CHANGE"),
    ],
    "Confirmation": [
        ("PROPOSED", "ELIGIBILITY_VERIFIED", "fresh", "EXPOSURE_UNRESOLVED"),
        ("ELIGIBILITY_VERIFIED", "FROZEN", "attainable", "UNATTAINABLE"),
        ("FROZEN", "AWAITING_APPROVAL", "family", "FAMILY_MISMATCH"),
        ("AWAITING_APPROVAL", "AUTHORIZED", "dual", "DUAL_APPROVAL_REQUIRED"),
        ("AUTHORIZED", "SPEND_PENDING", "intent", "INTENT_MISMATCH"),
        ("SPEND_PENDING", "SPENT", "charged", "CHARGE_UNVERIFIED"),
        ("SPENT", "EXECUTING", "access", "ACCESS_FENCED"),
        ("EXECUTING", "VERIFICATION_PENDING", "committed", "PUBLICATION_REQUIRED"),
        ("VERIFICATION_PENDING", "REVIEW_PENDING", "oracle", "ORACLE_REQUIRED"),
        ("REVIEW_PENDING", "ACCEPTED", "sharp", "UNSUPPORTED_CLAIM"),
        ("REVIEW_PENDING", "VETOED", "veto", "VETO_REQUIRED"),
        (GATES, "ABSTAINED", "refusal", "NO_ABSTENTION_REASON"),
    ],
    "Witness": [
        ("DURABLE_INTENT", "WITNESS_PENDING", "serialized", "INTENT_CONFLICT"),
        ("WITNESS_PENDING", "WITNESS_CONFIRMED", "receipt", "WITNESS_UNCERTAIN"),
        ("WITNESS_CONFIRMED", "LOCAL_COMMIT", "unique", "SPEND_CONFLICT"),
        ("LOCAL_COMMIT", "ACCESS_AUTHORIZED", "current", "SCOPE_FENCED"),
        ("ACCESS_AUTHORIZED", "ACCESS_CONSUMED", "consumed", "SPEND_REQUIRED"),
        (ACCESS, "QUARANTINED", "divergent", "NO_DIVERGENCE"),
    ],
    "Slot": [
        ("available", "reserved", "budget", "ALLOCATION_DENIED"),
        ("reserved", "spent", "receipt", "WITNESS_UNCERTAIN"),
        ("spent", "closed", "retained_charge", "REFUND_FORBIDDEN"),
    ],
    "Partition": [
        ("UNADMITTED", "IDENTITY_VERIFIED", "identity", "IDENTITY_UNVERIFIED"),
        ("IDENTITY_VERIFIED", "PARTITIONED", "whole", "UNIT_OVERLAP"),
        ("PARTITIONED", "DISCOVERY", "discovery", "PARTITION_MISMATCH"),
        ("PARTITIONED", "PROTECTED", "fresh", "EXPOSURE_UNRESOLVED"),
        ("PROTECTED", "RESERVED", "unique", "SPEND_CONFLICT"),
        ("RESERVED", "CONSUMED", "receipt", "WITNESS_UNCERTAIN"),
        ("CONSUMED", "DISCLOSED", "potential", "EXPOSURE_REQUIRED"),
        (PARTITIONS, "CONTAMINATED", "leak", "NO_CONTAMINATION_EVIDENCE"),
        (PARTITIONS, "UNKNOWN_HISTORY", "gap", "NO_HISTORY_GAP"),
        (PARTITIONS, "QUARANTINED", "ambiguous", "NO_AMBIGUITY"),
    ],
}


def cases() -> Iterator[tuple[str, str, str, str, str]]:
    for machine, rows in EXAMPLES.items():
        for sources, destination, fact, code in rows:
            for source in sources.split():
                yield machine, source, destination, fact, code


def decision(name: str, source: str, target: str, facts: dict[str, bool]) -> str:
    if name == "Study":
        return "STUDY_DERIVED"
    for edge in SPEC["machines"][name]["edges"]:
        if source in edge["from"] and edge["to"] == target:
            for guard in edge["require"]:
                if facts.get(guard) is not True:
                    return str(SPEC["guards"][guard]["refusal"])
            return "OK"
    return "INVALID_TRANSITION"


def evidence(**changes: bool) -> dict[str, bool]:
    # Counterfactual guards model evidence at the decision boundary, including future gates.
    return dict.fromkeys(SPEC["guards"], True) | changes


@pytest.mark.parametrize("name,source,target,fact,code", list(cases()))
def test_edge(name: str, source: str, target: str, fact: str, code: str) -> None:
    assert decision(name, source, target, evidence()) == "OK"
    assert decision(name, source, target, evidence(**{fact: False})) == code
    incomplete = evidence()
    del incomplete[fact]
    assert decision(name, source, target, incomplete) == code


def test_exhaustive_relation() -> None:
    expected = {(m, a, b) for m, a, b, _, _ in cases()}
    actual: list[tuple[str, str, str]] = []
    used: set[str] = set()
    actions: set[str] = set()
    assert set(SPEC["machines"]) == set(EXAMPLES) | {"Study"}
    for name, machine in SPEC["machines"].items():
        states = set(machine["states"])
        assert machine["initial"] in states
        assert len(states) == len(machine["states"])
        for edge in machine["edges"]:
            assert edge["action"] not in actions and edge["effect"]
            actions.add(edge["action"])
            assert edge["require"] and edge["from"]
            assert set(edge["from"]) <= states and edge["to"] in states
            for source in edge["from"]:
                actual.append((name, source, edge["to"]))
                for guard in edge["require"]:
                    used.add(guard)
                    broken = evidence(**{guard: False})
                    outcome = decision(name, source, edge["to"], broken)
                    assert outcome == SPEC["guards"][guard]["refusal"]
        for a, b in itertools.product(states, repeat=2):
            if (name, a, b) not in expected:
                code = "STUDY_DERIVED" if name == "Study" else "INVALID_TRANSITION"
                assert decision(name, a, b, evidence()) == code
    assert len(actual) == len(expected) and set(actual) == expected
    assert used == set(SPEC["guards"])
    assert all(spec["meaning"] for spec in SPEC["guards"].values())


@pytest.mark.parametrize(
    "aims,operations,expected",
    [
        ("", "", "IN_PROGRESS"),
        ("unknown", "", "IN_PROGRESS"),
        ("sealed sealed", "", "COMPLETED"),
        ("sealed abstained", "", "COMPLETED_WITH_ABSTENTIONS"),
        ("abstained", "", "COMPLETED_WITH_ABSTENTIONS"),
        ("sealed unresolved", "", "PARTIALLY_COMPLETED"),
        ("sealed stale", "", "PARTIALLY_COMPLETED"),
        ("sealed abstained", "continuation", "IN_PROGRESS"),
        ("sealed unknown", "human", "WAITING_FOR_HUMAN"),
        ("sealed unknown", "human interrupted", "INTERRUPTED"),
        ("sealed stale", "lost human interrupted", "WITHDRAWN"),
    ],
)
def test_study(aims: str, operations: str, expected: str) -> None:
    # 'sealed' requires a current valid seal and 'abstained' requires a justified diagnostic.
    current = aims.split()
    signals = set(operations.split())
    resolved = sum(aim in {"sealed", "abstained"} for aim in current)
    flags = {
        "lost": "lost" in signals,
        "interrupted": "interrupted" in signals,
        "human": "human" in signals,
        "partial": 0 < resolved < len(current),
        "terminal": not signals and bool(current) and len(current) == resolved,
        "abstained": "abstained" in current,
    }
    decision_rule = next(
        rule for rule in SPEC["study_precedence"] if all(flags[name] for name in rule["all"])
    )
    assert decision_rule["state"] == expected
    assert decision("Study", "IN_PROGRESS", expected, evidence()) == "STUDY_DERIVED"


def test_lost_reply_charges_once_even_if_cancelled() -> None:
    # A23, A24, A27. Witness accepted the append, coordinator received no response.
    sent = ("domain-A", "intent-1", "head-1", "plan-A", "slot-A", "partition-A", "viewer")
    pending = evidence(receipt=False)
    assert (
        decision("Witness", "WITNESS_PENDING", "WITNESS_CONFIRMED", pending) == "WITNESS_UNCERTAIN"
    )
    assert decision("Slot", "reserved", "spent", pending) == "WITNESS_UNCERTAIN"
    assert (
        decision("Witness", "WITNESS_PENDING", "ACCESS_AUTHORIZED", evidence())
        == "INVALID_TRANSITION"
    )
    for index in range(len(sent)):
        substitute = list(sent)
        substitute[index] = "other"
        wrong = evidence(receipt=tuple(substitute) == sent)
        assert (
            decision("Witness", "WITNESS_PENDING", "WITNESS_CONFIRMED", wrong)
            == "WITNESS_UNCERTAIN"
        )
    # Signed lookup matches, but cancellation has fenced the actor.
    cancelled = evidence(current=False)
    assert decision("Witness", "WITNESS_PENDING", "WITNESS_CONFIRMED", cancelled) == "OK"
    assert decision("Witness", "WITNESS_CONFIRMED", "LOCAL_COMMIT", cancelled) == "OK"
    assert decision("Slot", "reserved", "spent", cancelled) == "OK"
    assert decision("Partition", "RESERVED", "CONSUMED", cancelled) == "OK"
    assert decision("Witness", "LOCAL_COMMIT", "ACCESS_AUTHORIZED", cancelled) == "SCOPE_FENCED"
    assert (
        decision("Witness", "WITNESS_CONFIRMED", "LOCAL_COMMIT", evidence(unique=False))
        == "SPEND_CONFLICT"
    )
    assert decision("Slot", "spent", "available", evidence()) == "INVALID_TRANSITION"
    assert decision("Partition", "CONSUMED", "PROTECTED", evidence()) == "INVALID_TRANSITION"


def test_protected_restart_and_delivery() -> None:
    # A26. Access cannot be restored by a retry. Every new stream is reauthorized.
    assert decision("Task", "RUNNING", "RETRY_WAIT", evidence(identical=False)) == "RETRY_DEVIATION"
    assert (
        decision("Witness", "ACCESS_CONSUMED", "DURABLE_INTENT", evidence()) == "INVALID_TRANSITION"
    )
    for guard in ("current", "audience", "potential", "content", "window"):
        failure = decision(
            "Publication", "DISCLOSURE_AUTHORIZED", "DISCLOSED", evidence(**{guard: False})
        )
        assert failure == SPEC["guards"][guard]["refusal"]
    for terminal in ("partial", "uncertain", "completed"):
        assert decision("Exposure", terminal, "potential", evidence()) == "INVALID_TRANSITION"


def test_publication_fence() -> None:
    # A16. Compare every element of the original lease receipt to the authoritative snapshot.
    worker = {"epoch": 2, "generation": 4, "revision": 6, "attempt": 3, "token": 7}
    expiry = 90
    stale = [worker | {key: value + 1} for key, value in worker.items()]
    for snapshot, now in [*((item, 89) for item in stale), (worker, 90)]:
        facts = evidence(lease=(worker == snapshot and now < expiry))
        assert decision("Task", "STAGING", "SUCCEEDED", facts) == "STALE_LEASE"
    for guard in (
        "current",
        "inputs",
        "authorized",
        "consumed",
        "verified",
        "durable",
        "unpublished",
    ):
        for name, source, target in (
            ("Publication", "STAGED", "COMMITTED_RESTRICTED"),
            ("Task", "STAGING", "SUCCEEDED"),
        ):
            result = decision(name, source, target, evidence(**{guard: False}))
            assert result == SPEC["guards"][guard]["refusal"]
    assert (
        decision("Task", "NEEDS_RECONCILIATION", "WAITING", evidence(current=False))
        == "SCOPE_FENCED"
    )
    assert (
        decision("Task", "NEEDS_RECONCILIATION", "RUNNING", evidence(lease=False)) == "STALE_LEASE"
    )


def test_correction_preserves_history_and_independent_prefix() -> None:
    # A07/A28. Dependency edges point from the referenced facet to its consumers.
    edges = [
        ("donor", "MEMBERSHIP", "pseudobulk"),
        ("counts", "MEASUREMENT", "pseudobulk"),
        ("pseudobulk", "COMPUTE", "sibling_alias"),
        ("sibling_alias", "COMPUTE", "cache"),
        ("sibling_alias", "COMPUTE", "import"),
        ("cache", "FIT", "model"),
        ("model", "EVIDENCE", "review"),
        ("review", "CLAIM", "seal"),
        ("seal", "DISPLAY", "report"),
        ("report", "EXPOSURE", "knowledge"),
        ("counts", "ANNOTATION", "unrelated_label"),
    ]
    assert (
        decision("Eligibility", "FENCED", "CURRENT", evidence(unaffected=False))
        == "INVALIDATION_PENDING"
    )
    assert decision("Task", "STAGING", "SUCCEEDED", evidence(current=False)) == "SCOPE_FENCED"
    # Global correction follows semantic dependencies across branches, never chronological ones.
    stale = {"donor"}
    for parent, role, child in edges:
        if parent in stale and SPEC["invalidation"][role]["propagate"]:
            stale.add(child)
    assert stale == {
        "donor",
        "pseudobulk",
        "sibling_alias",
        "cache",
        "import",
        "model",
        "review",
        "seal",
        "report",
    }
    assert decision("Seal", "CURRENT", "WITHDRAWN", evidence(affected="seal" in stale)) == "OK"
    assert (
        decision("Eligibility", "FENCED", "CURRENT", evidence(unaffected="counts" not in stale))
        == "OK"
    )
    assert decision("Task", "SUCCEEDED", "SUPERSEDED", evidence()) == "INVALID_TRANSITION"
    assert decision("Seal", "WITHDRAWN", "CURRENT", evidence()) == "INVALID_TRANSITION"


@pytest.mark.parametrize(
    "before,after",
    [
        ("PROPOSED", "ELIGIBILITY_VERIFIED"),
        ("ELIGIBILITY_VERIFIED", "FROZEN"),
        ("AUTHORIZED", "SPEND_PENDING"),
        ("SPENT", "EXECUTING"),
        ("VERIFICATION_PENDING", "REVIEW_PENDING"),
        ("REVIEW_PENDING", "ACCEPTED"),
    ],
)
def test_disabled_confirmation(before: str, after: str) -> None:
    assert (
        decision("Confirmation", before, after, evidence(qualified=False))
        == "QUALIFICATION_REQUIRED"
    )


def test_lease_cannot_bypass_retry_constraints_or_access() -> None:
    # A blocked task can return to WAITING, but retries keep every prior restriction.
    for guard in ("backoff", "retry_budget", "identical"):
        rejected = decision("Task", "READY", "LEASED", evidence(**{guard: False}))
        assert rejected == SPEC["guards"][guard]["refusal"]
    # Recording spend alone grants no access.
    fenced = evidence(access=False)
    assert decision("Task", "LEASED", "RUNNING", fenced) == "ACCESS_FENCED"
    assert decision("Task", "STAGING", "SUCCEEDED", fenced) == "ACCESS_FENCED"
    assert decision("Task", "NEEDS_RECONCILIATION", "RUNNING", fenced) == "ACCESS_FENCED"


def test_same_atomic_guards() -> None:
    # No machine can bypass the other side of a publication or charge.
    required = {
        edge["action"]: set(edge["require"])
        for machine in SPEC["machines"].values()
        for edge in machine["edges"]
    }
    assert required["succeed"] == required["commit"]
    assert required["debit"] == required["consume"] == required["charge"]
    assert required["reserve_slot"] == required["reserve_partition"] == required["spend"]
    assert required["release"] == required["disclose"]


def test_denial_during_spend() -> None:
    # A correction can bar use immediately. It cannot destroy the state needed to debit.
    pending = evidence(current=False, reservation_settled=False)
    assert decision("Eligibility", "CURRENT", "FENCED", pending) == "OK"
    for denial in ("CONTAMINATED", "UNKNOWN_HISTORY", "QUARANTINED"):
        assert decision("Partition", "RESERVED", denial, pending) == "RECONCILE_FIRST"
        assert decision("Partition", "RESERVED", "CONSUMED", pending) == "OK"
        assert decision("Partition", "CONSUMED", denial, evidence(current=False)) == "OK"


def test_transition_catalog_bindings() -> None:
    catalog = json.loads((ROOT / "contracts/v3/catalog.json").read_text(encoding="utf-8"))
    enums = catalog["enums"]
    assert catalog["version"] == SPEC["version"]
    assert set(enums["Guard"]) == SPEC["guards"].keys()
    codes = {fact["refusal"] for fact in SPEC["guards"].values()}
    assert codes | {"INVALID_TRANSITION", "STUDY_DERIVED"} <= set(enums["RefusalCode"])
    assert set(SPEC["invalidation"]) == {
        "MEASUREMENT",
        "MEMBERSHIP",
        "ANNOTATION",
        "FIT",
        "COMPUTE",
        "EVIDENCE",
        "CLAIM",
        "DISPLAY",
        "EXPOSURE",
    }
    for name, machine in SPEC["machines"].items():
        assert set(machine["states"]) == set(enums[name + "State"])
        assert set(machine["invariants"]) <= catalog["invariants"].keys()
        if name == "Study":
            assert not machine["edges"]
            assert name + "Transition" not in catalog["records"]
            continue
        wire_type = catalog["records"][name + "Transition"]
        assert machine["owner"] == wire_type["owner"]
        assert {edge["action"] for edge in machine["edges"]} == set(enums[name + "Action"])
        assert wire_type["fields"]["evidence"] == "+[GuardEvidence]"
