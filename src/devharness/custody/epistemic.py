"""DB-derived epistemic state machine (E0-E6/E_ABSTAIN) and BFS invalidation."""

from __future__ import annotations

import sqlite3
import uuid
from collections import deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from types import FunctionType
from typing import Any, Literal

from devharness.custody.canonical import (
    DIGEST_RE,
    canonical_json_str,
    parse_strict_json,
    sha256_bytes,
)
from devharness.custody.dag import ExecutionDAG, StagedDagRecord
from devharness.custody.ledger import (
    ALLOWED_EPISTEMIC_TRANSITIONS,
    CustodyLedger,
    append_ledger_event,
)
from devharness.custody.v2_scope import RETIRED, RETIREMENT_POLICY, require_l1_scope

EpistemicState = Literal["E0", "E1", "E2", "E3", "E4", "E5", "E6", "E_ABSTAIN"]
ClaimTier = Literal["none", "L1", "L2", "L3"]
BacktrackTrigger = Literal[
    "probe_failure",
    "design_confounded",
    "count1_tainted",
    "sensitivity_instability",
    "runtime_error",
    "hypothesis_pivot",
]
BACKTRACK_TRIGGERS: frozenset[str] = frozenset(
    {
        "probe_failure",
        "design_confounded",
        "count1_tainted",
        "sensitivity_instability",
        "runtime_error",
        "hypothesis_pivot",
    }
)

_REVERT_RANK: dict[str, int] = {"E0": 0, "E1": 1, "E2": 2, "E3": 3}


@dataclass(frozen=True)
class InvalidationReport:
    """Impact map produced by BFS dependency invalidation."""

    impact: dict[tuple[str, str], str]
    reason: str


def add_dependency_edge(
    conn: sqlite3.Connection,
    *,
    session_id: str,
    source_kind: str,
    source_id: str,
    target_kind: str,
    target_id: str,
    edge_use: Literal["compute", "claim"] = "compute",
) -> None:
    """Record a compute or claim dependency edge inside the active transaction."""
    if not conn.in_transaction:
        raise RuntimeError("Dependency edges require an active transaction")
    if source_kind == "literature" and edge_use != "claim":
        raise ValueError("Literature supports claims only, never compute edges")
    cur = conn.execute(
        "INSERT OR IGNORE INTO dependency_edges "
        "(session_id, source_kind, source_id, target_kind, target_id, edge_use) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (session_id, source_kind, source_id, target_kind, target_id, edge_use),
    )
    if cur.rowcount > 0:
        append_ledger_event(
            conn,
            session_id=session_id,
            kind="dependency_edge_recorded",
            payload={
                "source_kind": source_kind,
                "source_id": source_id,
                "target_kind": target_kind,
                "target_id": target_id,
                "edge_use": edge_use,
            },
        )


def _revert_target(current_state: str, incoming_use: str) -> str:
    if current_state == "E_ABSTAIN":
        return "E_ABSTAIN"
    if incoming_use == "claim":
        return "E3" if _REVERT_RANK.get(current_state, 3) >= 3 else current_state
    return "E1" if _REVERT_RANK.get(current_state, 3) >= 1 else current_state


_JOINT_SPEC_KEYS: dict[str, tuple[str, str | None]] = {
    "run": ("run_id", "run_ids"),
    "aim": ("aim_id", "aim_ids"),
    "branch": ("branch_id", None),
    "artifact": ("artifact_id", "artifact_ids"),
}


def _joint_family_references(spec: Any, *, kind: str, ident: str) -> bool:
    if not isinstance(spec, dict):
        return False
    spec_keys = _JOINT_SPEC_KEYS.get(kind)
    if spec_keys is None:
        return False
    scalar_key, list_key = spec_keys
    if spec.get(scalar_key) == ident:
        return True
    if list_key is not None and isinstance(spec.get(list_key), list) and ident in spec[list_key]:
        return True
    members = spec.get("members")
    return isinstance(members, list) and any(
        isinstance(item, dict) and item.get(scalar_key) == ident for item in members
    )


def _load_transition_events(conn: sqlite3.Connection, session_id: str) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT payload_json FROM events "
        "WHERE session_id = ? AND kind = 'epistemic_transition' ORDER BY seq ASC",
        (session_id,),
    ).fetchall()
    out: list[dict[str, Any]] = []
    for row in rows:
        parsed = parse_strict_json(str(row["payload_json"]))
        if isinstance(parsed, dict):
            out.append(parsed)
    return out


def _load_open_joint_families(conn: sqlite3.Connection, session_id: str) -> list[tuple[str, Any]]:
    rows = conn.execute(
        "SELECT family_id, specification_json FROM joint_families "
        "WHERE session_id = ? AND status != 'invalidated'",
        (session_id,),
    ).fetchall()
    return [(str(fr["family_id"]), parse_strict_json(str(fr["specification_json"]))) for fr in rows]


def _enqueue_matching_families(
    queue: deque[tuple[str, str, str]],
    open_families: list[tuple[str, Any]],
    *,
    kind: str,
    ident: str,
) -> None:
    for fid, spec in open_families:
        if _joint_family_references(spec, kind=kind, ident=ident):
            queue.append(("joint_bh_family", fid, "compute"))


def _invalidate_aim_node(
    conn: sqlite3.Connection,
    *,
    session_id: str,
    aim_id: str,
    use: str,
    staled_review_ids: set[str],
) -> None:
    row = conn.execute(
        "SELECT epistemic_state FROM aims WHERE session_id = ? AND aim_id = ?",
        (session_id, aim_id),
    ).fetchone()
    if row is None:
        return
    reverted = _revert_target(str(row["epistemic_state"]), use)
    disposition = "abstained" if reverted == "E_ABSTAIN" else "invalidated"
    conn.execute(
        "UPDATE aims SET epistemic_state = ?, claim_tier = 'none', "
        "disposition = ? WHERE session_id = ? AND aim_id = ?",
        (reverted, disposition, session_id, aim_id),
    )
    rev_rows = conn.execute(
        "SELECT review_id FROM critic_reviews WHERE session_id = ? AND aim_id = ? AND stale = 0",
        (session_id, aim_id),
    ).fetchall()
    if rev_rows:
        conn.execute(
            "UPDATE critic_reviews SET stale = 1 WHERE session_id = ? AND aim_id = ? AND stale = 0",
            (session_id, aim_id),
        )
        staled_review_ids.update(str(rr["review_id"]) for rr in rev_rows)


def _invalidate_run_node(
    conn: sqlite3.Connection,
    queue: deque[tuple[str, str, str]],
    *,
    session_id: str,
    run_id: str,
    transition_events: list[dict[str, Any]],
) -> None:
    rev_rows = conn.execute(
        "SELECT review_id FROM critic_reviews WHERE session_id = ? AND run_id = ? AND stale = 0",
        (session_id, run_id),
    ).fetchall()
    for rr in rev_rows:
        queue.append(("critic_review", str(rr["review_id"]), "compute"))
    plan_row = conn.execute(
        "SELECT r.plan_id, p.aim_id FROM runs r "
        "JOIN plans p ON r.plan_id = p.plan_id "
        "WHERE r.session_id = ? AND r.run_id = ?",
        (session_id, run_id),
    ).fetchone()
    if plan_row is not None and plan_row["aim_id"] is not None:
        queue.append(("aim", str(plan_row["aim_id"]), "compute"))
    for ev in transition_events:
        if ev.get("run_id") == run_id and isinstance(ev.get("aim_id"), str):
            queue.append(("aim", str(ev["aim_id"]), "compute"))


def _enqueue_downstream_edges(
    conn: sqlite3.Connection,
    queue: deque[tuple[str, str, str]],
    *,
    session_id: str,
    kind: str,
    ident: str,
    use: str,
) -> None:
    edges = conn.execute(
        "SELECT target_kind, target_id, edge_use FROM dependency_edges "
        "WHERE session_id = ? AND source_kind = ? AND source_id = ?",
        (session_id, kind, ident),
    ).fetchall()
    for edge in edges:
        edge_use = str(edge["edge_use"])
        if use == "claim" and edge_use == "compute":
            continue
        propagated = "claim" if (use == "claim" or edge_use == "claim") else "compute"
        queue.append((str(edge["target_kind"]), str(edge["target_id"]), propagated))


def _propagate_invalidation_in_conn(
    conn: sqlite3.Connection,
    ledger: CustodyLedger,
    *,
    session_id: str,
    seeds: list[tuple[str, str, Literal["compute", "claim"]]],
    reason: str,
) -> InvalidationReport:
    impact: dict[tuple[str, str], str] = {}
    staled_review_ids: set[str] = set()
    queue: deque[tuple[str, str, str]] = deque(seeds)
    transition_events: list[dict[str, Any]] | None = None
    open_families: list[tuple[str, Any]] | None = None

    conn.execute("SAVEPOINT epistemic_invalidation")
    try:
        while queue:
            kind, ident, use = queue.popleft()
            key = (kind, ident)
            prev_use = impact.get(key)
            if prev_use == "compute" or (prev_use == "claim" and use == "claim"):
                continue
            impact[key] = use
            if kind == "aim":
                _invalidate_aim_node(
                    conn,
                    session_id=session_id,
                    aim_id=ident,
                    use=use,
                    staled_review_ids=staled_review_ids,
                )
            elif kind == "critic_review":
                conn.execute(
                    "UPDATE critic_reviews SET stale = 1 "
                    "WHERE session_id = ? AND review_id = ? AND stale = 0",
                    (session_id, ident),
                )
            elif kind == "joint_bh_family" and use == "compute":
                conn.execute(
                    "UPDATE joint_families SET status = 'invalidated' "
                    "WHERE session_id = ? AND family_id = ? AND status != 'invalidated'",
                    (session_id, ident),
                )
            elif kind == "artifact":
                child_rows = conn.execute(
                    "SELECT l.child_artifact_id FROM artifact_lineage l "
                    "JOIN artifacts c ON l.child_artifact_id = c.artifact_id "
                    "WHERE l.parent_artifact_id = ? AND c.session_id = ?",
                    (ident, session_id),
                ).fetchall()
                for cr in child_rows:
                    queue.append(("artifact", str(cr["child_artifact_id"]), use))
            elif kind == "run" and use == "compute":
                if transition_events is None:
                    transition_events = _load_transition_events(conn, session_id)
                _invalidate_run_node(
                    conn,
                    queue,
                    session_id=session_id,
                    run_id=ident,
                    transition_events=transition_events,
                )

            if use == "compute" and kind in ("aim", "artifact", "run"):
                if open_families is None:
                    open_families = _load_open_joint_families(conn, session_id)
                _enqueue_matching_families(queue, open_families, kind=kind, ident=ident)

            _enqueue_downstream_edges(
                conn, queue, session_id=session_id, kind=kind, ident=ident, use=use
            )
        ledger.bump_revision(conn, session_id)
        event_payload: dict[str, Any] = {
            "reason": reason,
            "impact": [
                {"kind": k, "id": ident, "use": u} for (k, ident), u in sorted(impact.items())
            ],
        }
        if staled_review_ids:
            event_payload["staled_review_ids"] = sorted(staled_review_ids)
        ledger.append_event(
            conn,
            session_id=session_id,
            kind="epistemic_invalidation",
            payload=event_payload,
        )
        conn.execute("RELEASE SAVEPOINT epistemic_invalidation")
    except Exception:
        conn.execute("ROLLBACK TO SAVEPOINT epistemic_invalidation")
        conn.execute("RELEASE SAVEPOINT epistemic_invalidation")
        raise
    return InvalidationReport(impact=impact, reason=reason)


def propagate_invalidation(
    ledger: CustodyLedger,
    *,
    session_id: str,
    seeds: list[tuple[str, str, Literal["compute", "claim"]]],
    reason: str,
    conn: sqlite3.Connection | None = None,
) -> InvalidationReport:
    """Walk compute/claim dependency edges via BFS inside a SAVEPOINT and revert stale states."""
    if conn is not None:
        if not conn.in_transaction:
            raise RuntimeError(
                "propagate_invalidation with explicit conn requires an active transaction"
            )
        return _propagate_invalidation_in_conn(
            conn,
            ledger,
            session_id=session_id,
            seeds=seeds,
            reason=reason,
        )
    with ledger.transaction() as tx_conn:
        return _propagate_invalidation_in_conn(
            tx_conn,
            ledger,
            session_id=session_id,
            seeds=seeds,
            reason=reason,
        )


def _verify_e5_confirmatory(
    conn: sqlite3.Connection,
    ledger: CustodyLedger,
    session_id: str,
    aim_id: str,
    plan_id: str | None,
) -> ClaimTier:
    if plan_id is None:
        raise ValueError("E5 confirmatory transition requires a frozen confirmatory plan_id")
    plan = conn.execute(
        "SELECT aim_id, purpose, execution_lane, calibration_status, plan_sha256 "
        "FROM plans WHERE plan_id = ? AND session_id = ?",
        (plan_id, session_id),
    ).fetchone()
    if plan is None or plan["purpose"] != "confirmatory":
        raise ValueError("E5 transition requires a stored confirmatory plan")
    if plan["aim_id"] is None or str(plan["aim_id"]) != aim_id:
        raise ValueError("E5 plan_id is not bound to the target aim_id")
    if plan["execution_lane"] != "tier1_curated":
        raise ValueError("E5 confirmatory plans cannot run on tier2_exploratory")
    current = ledger.require_current_plan(conn, session_id=session_id, plan_id=plan_id, frozen=True)
    ledger.require_current_approvals(conn, plan=current, entering_e5=True)
    return "L1"


# The workspace service installs the reader once at composition time. A custody-only
# process has no table reader and cannot promote a stored DE review on its own.
type _DESealVerifier = Callable[
    [CustodyLedger, sqlite3.Connection, str, str, str, str], dict[str, int]
]
_de_seal_verifier: _DESealVerifier | None = None


def install_de_seal_verifier(verifier: _DESealVerifier) -> None:
    """Wire the bundled workspace reader once, outside the transition API."""
    global _de_seal_verifier
    # A custody-only client must not be able to register its own assertion
    # before the service loads. This is an in-process wiring check, not a
    # sandbox against code changes or interpreter modification.
    package = Path(__file__).resolve().parents[1]
    if (
        not isinstance(verifier, FunctionType)
        or verifier.__code__.co_name != "_verify_de_seal"
        or not Path(verifier.__code__.co_filename).is_absolute()
        or not Path(verifier.__code__.co_filename).resolve().is_relative_to(package)
    ):
        raise ValueError("Only the bundled workspace DE seal verifier can be installed")
    if _de_seal_verifier is not None:
        raise RuntimeError("DE seal verifier already installed")
    _de_seal_verifier = verifier


def _verify_de_evidence(
    conn: sqlite3.Connection,
    ledger: CustodyLedger,
    session_id: str,
    aim_id: str,
    run_id: str,
    review_id: str,
    review: sqlite3.Row,
) -> None:
    if _de_seal_verifier is None:
        raise ValueError("E6 requires fresh workspace verification of DE evidence")
    report = parse_strict_json(review["report_json"])
    census = _de_seal_verifier(ledger, conn, session_id, aim_id, run_id, review_id)
    if not census.get("estimated"):
        raise ValueError("de_family_has_no_available_estimates")
    if canonical_json_str(census) != canonical_json_str(report.get("estimate_census")):
        raise ValueError("E6 DE census does not match the reviewed family")


def _verify_e6_sealed(
    conn: sqlite3.Connection,
    ledger: CustodyLedger,
    plan_id: str | None,
    current_state: str,
    *,
    session_id: str,
    aim_id: str,
    run_id: str | None,
    review_id: str | None,
    requested_tier: ClaimTier,
) -> ClaimTier:
    if review_id is None or run_id is None:
        raise ValueError("E6 transition requires both review_id and run_id")
    review = conn.execute(
        "SELECT verdict, claim_tier, stale, run_id, report_json FROM critic_reviews "
        "WHERE review_id = ? AND session_id = ? AND aim_id = ?",
        (review_id, session_id, aim_id),
    ).fetchone()
    if review is None or int(review["stale"]) != 0 or review["verdict"] != "PASS":
        raise ValueError("E6 transition requires a non-stale PASS critic review")
    if review["run_id"] != run_id:
        raise ValueError("Critic review run_id does not match requested run_id")
    run = conn.execute(
        "SELECT r.status, r.plan_id, r.plan_sha256, r.evidence_tier, p.aim_id AS plan_aim_id, "
        "p.purpose, p.calibration_status "
        "FROM runs r JOIN plans p ON r.plan_id = p.plan_id "
        "WHERE r.run_id = ? AND r.session_id = ?",
        (run_id, session_id),
    ).fetchone()
    if run is None or run["status"] != "completed":
        raise ValueError("E6 transition requires a completed run record")
    if run["plan_aim_id"] is not None and str(run["plan_aim_id"]) != aim_id:
        raise ValueError("Completed run belongs to a different aim_id")
    if requested_tier != "L1" or review["claim_tier"] != "L1":
        raise ValueError("E6 requires an explicit L1 request and L1 PASS review")
    if plan_id is not None and plan_id != run["plan_id"]:
        raise ValueError("E6 plan does not match completed run")
    current = ledger.require_current_run(conn, session_id=session_id, run_id=run_id)
    if current["purpose"] == "confirmatory":
        ledger.require_current_approvals(conn, plan=current, run_id=run_id)
    elif current_state == "E5":
        raise ValueError("E5 sealing requires its own confirmatory run")
    if current["kernel_id"] in ("bulk_de", "scrna_pseudobulk_dreamlet"):
        _verify_de_evidence(conn, ledger, session_id, aim_id, run_id, review_id, review)
    return requested_tier


def _is_plan_visible_on_branch(
    conn: sqlite3.Connection,
    ledger: CustodyLedger,
    *,
    session_id: str,
    branch_id: str,
    plan_id: str,
) -> bool:
    prow = conn.execute(
        "SELECT branch_id FROM plans WHERE session_id = ? AND plan_id = ?",
        (session_id, plan_id),
    ).fetchone()
    if prow is None:
        return False
    plan_branch = str(prow["branch_id"])
    ancestry = ledger.branch_ancestry(session_id, branch_id, conn=conn)
    anc_ids = [str(b["branch_id"]) for b in ancestry]
    if plan_branch not in anc_ids:
        return False
    if plan_branch == branch_id:
        return True
    visible_runs = ledger.branch_visible_run_ids(session_id, branch_id, conn=conn)
    plan_runs = conn.execute(
        "SELECT run_id FROM runs WHERE session_id = ? AND plan_id = ?",
        (session_id, plan_id),
    ).fetchall()
    if plan_runs and not any(str(r["run_id"]) in visible_runs for r in plan_runs):
        return False
    idx = anc_ids.index(plan_branch)
    ev_rows = conn.execute(
        "SELECT seq, kind, payload_json FROM events WHERE session_id = ? "
        "AND kind IN ('run_completed', 'run_failed', 'run_abstained', 'run_cancelled', "
        "'plan_frozen', 'plan_auto_recorded') ORDER BY seq ASC",
        (session_id,),
    ).fetchall()
    run_seq: dict[str, int] = {}
    plan_seq: int | None = None
    for er in ev_rows:
        parsed = parse_strict_json(str(er["payload_json"]))
        if not isinstance(parsed, dict):
            continue
        seq = int(er["seq"])
        kind = str(er["kind"])
        if kind.startswith("run_"):
            rid = parsed.get("run_id")
            if isinstance(rid, str):
                run_seq[rid] = seq
        elif parsed.get("plan_id") == plan_id:
            plan_seq = seq
    if plan_seq is None:
        return True
    cutoff: int | None = None
    for j in range(idx + 1, len(ancestry)):
        child = ancestry[j]
        fork_rid = child.get("fork_from_run_id")
        if isinstance(fork_rid, str) and fork_rid in run_seq:
            hop = run_seq[fork_rid]
        else:
            hop = int(child["created_seq"]) - 1
        cutoff = hop if cutoff is None else min(cutoff, hop)
    return cutoff is None or plan_seq <= cutoff


def _assert_active_aim_branch(
    conn: sqlite3.Connection, *, session_id: str, aim_id: str, aim_branch_id: str
) -> None:
    brow = conn.execute(
        "SELECT status FROM branches WHERE session_id = ? AND branch_id = ?",
        (session_id, aim_branch_id),
    ).fetchone()
    if brow is None:
        raise ValueError(f"Unknown aim branch {aim_branch_id!r} in session {session_id!r}")
    if str(brow["status"]) != "active":
        raise ValueError(f"Cannot advance aim {aim_id!r} on retired branch {aim_branch_id!r}")


def _verify_e3_e4_e5_transition(
    conn: sqlite3.Connection,
    ledger: CustodyLedger,
    *,
    session_id: str,
    aim_id: str,
    aim_branch_id: str,
    target_state: EpistemicState,
    plan_id: str | None,
    run_id: str | None,
) -> ClaimTier:
    if target_state == "E3":
        if run_id is None:
            raise ValueError("E3 transition requires a completed run_id in SQLite")
        run = conn.execute(
            "SELECT status FROM runs WHERE run_id = ? AND session_id = ?",
            (run_id, session_id),
        ).fetchone()
        if run is None or run["status"] != "completed":
            raise ValueError("E3 transition requires a completed run record")
        if run_id not in ledger.branch_visible_run_ids(session_id, aim_branch_id, conn=conn):
            raise ValueError(f"E3 run_id {run_id!r} is not visible on aim branch {aim_branch_id!r}")
        current = ledger.require_current_run(conn, session_id=session_id, run_id=run_id)
        if plan_id is not None and current["plan_id"] != plan_id:
            raise ValueError("E3 plan does not match completed run")
        if current["purpose"] == "confirmatory":
            if current["aim_id"] != aim_id or current["branch_id"] != aim_branch_id:
                raise ValueError("E3 requires its own approved aim and branch")
            ledger.require_current_approvals(conn, plan=current, run_id=run_id)
        return "L1"
    if target_state == "E4":
        if plan_id is None:
            raise ValueError("E4 benchmark transition requires a frozen benchmark plan_id")
        plan = conn.execute(
            "SELECT purpose FROM plans WHERE plan_id = ? AND session_id = ?",
            (plan_id, session_id),
        ).fetchone()
        if plan is None or plan["purpose"] != "benchmark":
            raise ValueError("E4 transition requires a stored benchmark plan")
        if not _is_plan_visible_on_branch(
            conn, ledger, session_id=session_id, branch_id=aim_branch_id, plan_id=plan_id
        ):
            raise ValueError(
                f"E4 plan_id {plan_id!r} is not visible on aim branch {aim_branch_id!r}"
            )
        ledger.require_current_plan(conn, session_id=session_id, plan_id=plan_id)
        return "L1"
    if plan_id is not None:
        plan_exists = conn.execute(
            "SELECT 1 FROM plans WHERE plan_id = ? AND session_id = ?",
            (plan_id, session_id),
        ).fetchone()
        if plan_exists is not None and not _is_plan_visible_on_branch(
            conn, ledger, session_id=session_id, branch_id=aim_branch_id, plan_id=plan_id
        ):
            raise ValueError(
                f"E5 plan_id {plan_id!r} is not visible on aim branch {aim_branch_id!r}"
            )
    return _verify_e5_confirmatory(conn, ledger, session_id, aim_id, plan_id)


def _verify_transition_from_db(
    conn: sqlite3.Connection,
    ledger: CustodyLedger,
    *,
    session_id: str,
    aim_id: str,
    aim_branch_id: str,
    current_state: str,
    target_state: EpistemicState,
    plan_id: str | None,
    run_id: str | None,
    review_id: str | None,
    requested_tier: ClaimTier,
) -> ClaimTier:
    if requested_tier not in ("none", "L1"):
        raise ValueError(RETIRED)
    if target_state not in ALLOWED_EPISTEMIC_TRANSITIONS.get(current_state, frozenset()):
        raise ValueError(f"Illegal epistemic transition {current_state} -> {target_state}")
    if target_state == "E_ABSTAIN":
        return "none"
    _assert_active_aim_branch(
        conn, session_id=session_id, aim_id=aim_id, aim_branch_id=aim_branch_id
    )
    if target_state in ("E1", "E2"):
        return "none" if target_state == "E1" else "L1"
    if target_state in ("E3", "E4", "E5"):
        return _verify_e3_e4_e5_transition(
            conn,
            ledger,
            session_id=session_id,
            aim_id=aim_id,
            aim_branch_id=aim_branch_id,
            target_state=target_state,
            plan_id=plan_id,
            run_id=run_id,
        )
    tier = _verify_e6_sealed(
        conn,
        ledger,
        plan_id,
        current_state,
        session_id=session_id,
        aim_id=aim_id,
        run_id=run_id,
        review_id=review_id,
        requested_tier=requested_tier,
    )
    assert run_id is not None
    if run_id not in ledger.branch_visible_run_ids(session_id, aim_branch_id, conn=conn):
        raise ValueError(f"E6 run_id {run_id!r} is not visible on aim branch {aim_branch_id!r}")
    return tier


def propose_aim(
    ledger: CustodyLedger,
    *,
    session_id: str,
    aim_id: str,
    kind: str,
    question: str,
    estimand: str,
    claim_type: str,
    definition: dict[str, Any],
    branch_id: str | None = None,
) -> dict[str, Any]:
    """Create a research aim in state E0."""
    branch = branch_id or f"{session_id}:main"
    definition_str = canonical_json_str(definition)
    definition_sha = sha256_bytes(definition_str.encode("utf-8"))
    question_sha = sha256_bytes(question.encode("utf-8"))
    with ledger.transaction() as conn:
        brow = conn.execute(
            "SELECT status FROM branches WHERE session_id = ? AND branch_id = ?",
            (session_id, branch),
        ).fetchone()
        if brow is None:
            raise KeyError(f"Unknown branch_id {branch!r} in session {session_id!r}")
        if str(brow["status"]) != "active":
            raise ValueError(f"Cannot propose aim on retired branch {branch!r}")
        conn.execute(
            "INSERT INTO aims (aim_id, session_id, branch_id, kind, question, estimand, "
            "claim_type, epistemic_state, claim_tier, disposition, definition_json, "
            "clinical_release_allowed, updated_revision) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, 'E0', 'none', 'active', ?, 0, 0)",
            (
                aim_id,
                session_id,
                branch,
                kind,
                question,
                estimand,
                claim_type,
                definition_str,
            ),
        )
        rev = ledger.bump_revision(conn, session_id)
        conn.execute(
            "UPDATE aims SET updated_revision = ? WHERE session_id = ? AND aim_id = ?",
            (rev, session_id, aim_id),
        )
        ledger.append_event(
            conn,
            session_id=session_id,
            kind="aim_proposed",
            payload={
                "aim_id": aim_id,
                "branch_id": branch,
                "kind": kind,
                "estimand": estimand,
                "claim_type": claim_type,
                "question_sha256": question_sha,
                "definition_sha256": definition_sha,
            },
        )
    return {"aim_id": aim_id, "epistemic_state": "E0", "claim_tier": "none", "revision": rev}


def _transition_aim_in_conn(
    conn: sqlite3.Connection,
    ledger: CustodyLedger,
    *,
    session_id: str,
    aim_id: str,
    target_state: EpistemicState,
    plan_id: str | None = None,
    run_id: str | None = None,
    review_id: str | None = None,
    requested_tier: ClaimTier = "none",
    outcome: dict[str, Any] | None = None,
    reason: str = "",
) -> dict[str, Any]:
    row = conn.execute(
        "SELECT branch_id, epistemic_state, claim_tier "
        "FROM aims WHERE session_id = ? AND aim_id = ?",
        (session_id, aim_id),
    ).fetchone()
    if row is None:
        raise KeyError(f"Unknown aim {aim_id} in session {session_id}")
    if outcome is not None:
        require_l1_scope(outcome)
    if target_state in ("E3", "E4", "E5", "E6"):
        ledger._verify_snapshot(conn)
    verified_tier = _verify_transition_from_db(
        conn,
        ledger,
        session_id=session_id,
        aim_id=aim_id,
        aim_branch_id=str(row["branch_id"]),
        current_state=str(row["epistemic_state"]),
        target_state=target_state,
        plan_id=plan_id,
        run_id=run_id,
        review_id=review_id,
        requested_tier=requested_tier,
    )
    disposition = "abstained" if target_state == "E_ABSTAIN" else "active"
    if target_state == "E6":
        disposition = "sealed"
    outcome_str = canonical_json_str(outcome) if outcome is not None else None
    staled_review_ids: list[str] = []
    if target_state == "E_ABSTAIN":
        rev_rows = conn.execute(
            "SELECT review_id FROM critic_reviews "
            "WHERE session_id = ? AND aim_id = ? AND stale = 0 "
            "ORDER BY review_id ASC",
            (session_id, aim_id),
        ).fetchall()
        if rev_rows:
            conn.execute(
                "UPDATE critic_reviews SET stale = 1 "
                "WHERE session_id = ? AND aim_id = ? AND stale = 0",
                (session_id, aim_id),
            )
            staled_review_ids = [str(rr["review_id"]) for rr in rev_rows]
    rev = ledger.bump_revision(conn, session_id)
    conn.execute(
        "UPDATE aims SET epistemic_state = ?, claim_tier = ?, disposition = ?, "
        "outcome_json = COALESCE(?, outcome_json), updated_revision = ? "
        "WHERE session_id = ? AND aim_id = ?",
        (target_state, verified_tier, disposition, outcome_str, rev, session_id, aim_id),
    )
    event_payload: dict[str, Any] = {
        "aim_id": aim_id,
        "from_state": str(row["epistemic_state"]),
        "to_state": target_state,
        "claim_tier": verified_tier,
        "disposition": disposition,
        "plan_id": plan_id,
        "run_id": run_id,
        "review_id": review_id,
        "reason": reason,
        "transition_id": uuid.uuid4().hex,
        "retirement_policy": RETIREMENT_POLICY,
    }
    if target_state == "E5":
        event_payload["approval_revision"] = rev - 1
    if outcome_str is not None:
        event_payload["outcome_sha256"] = sha256_bytes(outcome_str.encode("utf-8"))
    if staled_review_ids:
        event_payload["staled_review_ids"] = staled_review_ids
    ledger.append_event(
        conn,
        session_id=session_id,
        kind="epistemic_transition",
        payload=event_payload,
    )
    return {
        "aim_id": aim_id,
        "epistemic_state": target_state,
        "claim_tier": verified_tier,
        "disposition": disposition,
        "revision": rev,
    }


def transition_aim(
    ledger: CustodyLedger,
    *,
    session_id: str,
    aim_id: str,
    target_state: EpistemicState,
    plan_id: str | None = None,
    run_id: str | None = None,
    review_id: str | None = None,
    requested_tier: ClaimTier = "none",
    outcome: dict[str, Any] | None = None,
    reason: str = "",
    conn: sqlite3.Connection | None = None,
) -> dict[str, Any]:
    """Advance an aim strictly via DB-verified epistemic guards."""
    if conn is not None:
        if not conn.in_transaction:
            raise RuntimeError("transition_aim with explicit conn requires an active transaction")
        return _transition_aim_in_conn(
            conn,
            ledger,
            session_id=session_id,
            aim_id=aim_id,
            target_state=target_state,
            plan_id=plan_id,
            run_id=run_id,
            review_id=review_id,
            requested_tier=requested_tier,
            outcome=outcome,
            reason=reason,
        )
    with ledger.transaction() as tx_conn:
        return _transition_aim_in_conn(
            tx_conn,
            ledger,
            session_id=session_id,
            aim_id=aim_id,
            target_state=target_state,
            plan_id=plan_id,
            run_id=run_id,
            review_id=review_id,
            requested_tier=requested_tier,
            outcome=outcome,
            reason=reason,
        )


def calibrated_abstention(
    *,
    reason_code: str,
    explanation: str,
    blocking_gates: list[str],
) -> dict[str, Any]:
    """Produce a structured non-promotable abstention outcome."""
    return {
        "status": "E_ABSTAIN",
        "claim_tier": "none",
        "clinical_release_allowed": False,
        "reason_code": reason_code,
        "explanation": explanation,
        "blocking_gates": list(blocking_gates),
    }


def evaluate_stopping(ledger: CustodyLedger, *, session_id: str) -> dict[str, Any]:
    """Summarize whether all active aims in a session have reached a terminal state."""
    with ledger.transaction() as conn:
        rows = conn.execute(
            "SELECT aim_id, epistemic_state, claim_tier, disposition, outcome_json "
            "FROM aims WHERE session_id = ?",
            (session_id,),
        ).fetchall()
    if not rows:
        return {"ready_to_seal": False, "reason": "no_aims_registered", "aims": []}
    aims_out = [
        {
            "aim_id": str(r["aim_id"]),
            "epistemic_state": str(r["epistemic_state"]),
            "claim_tier": str(r["claim_tier"]),
            "disposition": str(r["disposition"]),
            "has_outcome": r["outcome_json"] is not None
            and bool(parse_strict_json(str(r["outcome_json"]))),
        }
        for r in rows
    ]
    terminal = all(a["epistemic_state"] in ("E6", "E_ABSTAIN") for a in aims_out)
    return {
        "ready_to_seal": terminal,
        "clinical_release_allowed": False,
        "aims": aims_out,
    }


def _resolve_run_dag_node(conn: sqlite3.Connection, *, session_id: str, run_id: str) -> str | None:
    ev_rows = conn.execute(
        "SELECT payload_json FROM events WHERE session_id = ? "
        "AND kind IN ('run_completed', 'run_failed', 'run_abstained', 'run_cancelled') "
        "ORDER BY seq DESC",
        (session_id,),
    ).fetchall()
    for er in ev_rows:
        parsed = parse_strict_json(str(er["payload_json"]))
        if isinstance(parsed, dict) and parsed.get("run_id") == run_id:
            cand = parsed.get("dag_node_sha256")
            if cand is None:
                return None
            if not isinstance(cand, str) or not DIGEST_RE.fullmatch(cand):
                raise ValueError(f"Invalid dag_node_sha256 on run event for {run_id!r}")
            return cand
    return None


def _collect_post_checkpoint_runs(
    conn: sqlite3.Connection,
    *,
    session_id: str,
    source_branch_id: str,
    kept_run_ids: set[str],
) -> list[str]:
    rows = conn.execute(
        "SELECT r.run_id FROM runs r JOIN plans p ON r.plan_id = p.plan_id "
        "WHERE r.session_id = ? AND p.branch_id = ? ORDER BY r.created_at ASC, r.run_id ASC",
        (session_id, source_branch_id),
    ).fetchall()
    return [str(r["run_id"]) for r in rows if str(r["run_id"]) not in kept_run_ids]


def _collect_branch_joint_families(
    conn: sqlite3.Connection,
    *,
    session_id: str,
    branch_id: str,
) -> list[str]:
    frows = conn.execute(
        "SELECT family_id, specification_json FROM joint_families "
        "WHERE session_id = ? AND status != 'invalidated'",
        (session_id,),
    ).fetchall()
    out: list[str] = []
    for fr in frows:
        spec = parse_strict_json(str(fr["specification_json"]))
        if _joint_family_references(spec, kind="branch", ident=branch_id):
            out.append(str(fr["family_id"]))
    return out


def _validate_checkpoint_artifacts(
    conn: sqlite3.Connection,
    ledger: CustodyLedger,
    *,
    session_id: str,
    branch_id: str,
    from_run_id: str | None,
    artifact_ids: tuple[str, ...],
) -> None:
    for aid in artifact_ids:
        arow = conn.execute(
            "SELECT 1 FROM artifacts WHERE session_id = ? AND artifact_id = ?",
            (session_id, aid),
        ).fetchone()
        if arow is None:
            raise KeyError(f"Unknown checkpoint artifact_id {aid!r} in session {session_id!r}")
        if not ledger.is_artifact_visible_on_branch(
            session_id,
            branch_id,
            aid,
            up_to_run_id=from_run_id,
            allow_explicit_checkpoints=True,
            conn=conn,
        ):
            raise ValueError(
                f"Artifact {aid!r} is not visible on branch {branch_id!r} "
                f"at checkpoint {from_run_id!r}"
            )


def _record_branch_dependency_edges(
    conn: sqlite3.Connection,
    *,
    session_id: str,
    parent_branch_id: str | None,
    branch_id: str,
    from_run_id: str | None,
    artifact_ids: tuple[str, ...],
) -> None:
    if parent_branch_id is not None:
        add_dependency_edge(
            conn,
            session_id=session_id,
            source_kind="branch",
            source_id=parent_branch_id,
            target_kind="branch",
            target_id=branch_id,
            edge_use="compute",
        )
    if from_run_id is not None:
        add_dependency_edge(
            conn,
            session_id=session_id,
            source_kind="run",
            source_id=from_run_id,
            target_kind="branch",
            target_id=branch_id,
            edge_use="compute",
        )
    for aid in artifact_ids:
        add_dependency_edge(
            conn,
            session_id=session_id,
            source_kind="artifact",
            source_id=aid,
            target_kind="branch",
            target_id=branch_id,
            edge_use="compute",
        )


def _validate_dag_node_ref(dag: ExecutionDAG, dag_node: str | None, *, label: str) -> None:
    if dag_node is None:
        return
    if not DIGEST_RE.fullmatch(dag_node):
        raise ValueError(f"Invalid {label} digest: {dag_node!r}")
    if not (dag.nodes_dir / f"{dag_node}.json").exists():
        raise FileNotFoundError(f"Missing DAG node {dag_node!r} in ExecutionDAG")


def _collect_backtrack_seeds(
    conn: sqlite3.Connection,
    *,
    session_id: str,
    source_branch_id: str,
    from_run_id: str | None,
    kept_runs: set[str],
    retire_source: bool,
    aim_ids: tuple[str, ...],
) -> list[tuple[str, str, Literal["compute", "claim"]]]:
    raw_seeds: list[tuple[str, str, Literal["compute", "claim"]]] = []
    if retire_source:
        retired_runs = _collect_post_checkpoint_runs(
            conn,
            session_id=session_id,
            source_branch_id=source_branch_id,
            kept_run_ids=kept_runs,
        )
        for rid in retired_runs:
            raw_seeds.append(("run", rid, "compute"))
        if from_run_id is None:
            branch_aim_rows = conn.execute(
                "SELECT aim_id FROM aims WHERE session_id = ? AND branch_id = ? "
                "ORDER BY aim_id ASC",
                (session_id, source_branch_id),
            ).fetchall()
            for ar in branch_aim_rows:
                raw_seeds.append(("aim", str(ar["aim_id"]), "compute"))
            for fid in _collect_branch_joint_families(
                conn, session_id=session_id, branch_id=source_branch_id
            ):
                raw_seeds.append(("joint_bh_family", fid, "compute"))
    for aim_id in aim_ids:
        raw_seeds.append(("aim", aim_id, "compute"))
    return list(dict.fromkeys(raw_seeds))


def fork_branch(
    ledger: CustodyLedger,
    dag: ExecutionDAG,
    *,
    session_id: str,
    branch_id: str,
    title: str,
    parent_branch_id: str | None = None,
    from_run_id: str | None = None,
    from_dag_node: str | None = None,
    from_artifact_ids: Sequence[str] = (),
    reason: str = "",
) -> dict[str, Any]:
    """Atomically fork a validated branch checkpoint across SQLite and ExecutionDAG."""
    clean_reason = reason.strip()
    artifact_ids = tuple(dict.fromkeys(str(a) for a in from_artifact_ids if str(a).strip()))
    if (from_run_id is not None or artifact_ids) and parent_branch_id is None:
        raise ValueError(
            "fork_branch with from_run_id or from_artifact_ids requires parent_branch_id"
        )

    staged: StagedDagRecord | None = None
    try:
        with ledger.transaction() as conn:
            if parent_branch_id is not None:
                prow = conn.execute(
                    "SELECT 1 FROM branches WHERE session_id = ? AND branch_id = ?",
                    (session_id, parent_branch_id),
                ).fetchone()
                if prow is None:
                    raise KeyError(
                        f"Unknown parent_branch_id {parent_branch_id!r} in session {session_id!r}"
                    )

            resolved_dag_node = from_dag_node
            if from_run_id is not None:
                rrow = conn.execute(
                    "SELECT 1 FROM runs WHERE session_id = ? AND run_id = ?",
                    (session_id, from_run_id),
                ).fetchone()
                if rrow is None:
                    raise KeyError(f"Unknown from_run_id {from_run_id!r} in session {session_id!r}")
                assert parent_branch_id is not None
                ledger.branch_visible_run_ids(
                    session_id,
                    parent_branch_id,
                    up_to_run_id=from_run_id,
                    conn=conn,
                )
                if resolved_dag_node is None:
                    resolved_dag_node = _resolve_run_dag_node(
                        conn, session_id=session_id, run_id=from_run_id
                    )

            _validate_dag_node_ref(dag, resolved_dag_node, label="from_dag_node")
            if artifact_ids:
                assert parent_branch_id is not None
                _validate_checkpoint_artifacts(
                    conn,
                    ledger,
                    session_id=session_id,
                    branch_id=parent_branch_id,
                    from_run_id=from_run_id,
                    artifact_ids=artifact_ids,
                )

            created = ledger.create_branch(
                session_id=session_id,
                branch_id=branch_id,
                parent_branch_id=parent_branch_id,
                title=title,
                fork_from_run_id=from_run_id,
                fork_from_dag_node=resolved_dag_node,
                reason=clean_reason,
                conn=conn,
            )
            _record_branch_dependency_edges(
                conn,
                session_id=session_id,
                parent_branch_id=parent_branch_id,
                branch_id=branch_id,
                from_run_id=from_run_id,
                artifact_ids=artifact_ids,
            )
            dag_parents = (resolved_dag_node,) if resolved_dag_node is not None else ()
            staged = dag.begin_staged_record(
                kind="branch_created",
                payload={
                    "session_id": session_id,
                    "branch_id": branch_id,
                    "parent_branch_id": parent_branch_id,
                    "from_run_id": from_run_id,
                    "from_artifact_ids": list(artifact_ids),
                    "reason": clean_reason,
                    "clinical_release_allowed": False,
                },
                parents=dag_parents,
            )
        dag_node_sha = staged.commit()
    except Exception:
        if staged is not None:
            staged.abort()
        raise

    return {
        **created,
        "from_artifact_ids": list(artifact_ids),
        "dag_node_sha256": dag_node_sha,
        "clinical_release_allowed": False,
    }


def retire_branch_with_invalidation(
    ledger: CustodyLedger,
    dag: ExecutionDAG | None = None,
    *,
    session_id: str,
    branch_id: str,
    reason: str = "",
    superseded_by_branch_id: str | None = None,
    invalidate_aim_ids: Sequence[str] = (),
) -> dict[str, Any]:
    """Atomically retire a branch and transitively invalidate all runs, aims, and families on it."""
    clean_reason = reason.strip() or "branch_retired"
    extra_aim_ids = tuple(dict.fromkeys(str(a) for a in invalidate_aim_ids if str(a).strip()))

    staged: StagedDagRecord | None = None
    dag_node_sha: str | None = None
    try:
        with ledger.transaction() as conn:
            for aim_id in extra_aim_ids:
                aim_row = conn.execute(
                    "SELECT 1 FROM aims WHERE session_id = ? AND aim_id = ?",
                    (session_id, aim_id),
                ).fetchone()
                if aim_row is None:
                    raise KeyError(f"Unknown aim_id {aim_id!r} in session {session_id!r}")

            retired = ledger.retire_branch(
                session_id=session_id,
                branch_id=branch_id,
                reason=clean_reason,
                superseded_by_branch_id=superseded_by_branch_id,
                conn=conn,
            )
            run_rows = conn.execute(
                "SELECT r.run_id FROM runs r JOIN plans p ON r.plan_id = p.plan_id "
                "WHERE r.session_id = ? AND p.branch_id = ? "
                "ORDER BY r.created_at ASC, r.run_id ASC",
                (session_id, branch_id),
            ).fetchall()
            retired_runs = [str(r["run_id"]) for r in run_rows]
            aim_rows = conn.execute(
                "SELECT aim_id FROM aims WHERE session_id = ? AND branch_id = ? "
                "ORDER BY aim_id ASC",
                (session_id, branch_id),
            ).fetchall()
            branch_aims = [str(r["aim_id"]) for r in aim_rows]
            branch_fams = _collect_branch_joint_families(
                conn, session_id=session_id, branch_id=branch_id
            )

            raw_seeds: list[tuple[str, str, Literal["compute", "claim"]]] = []
            for rid in retired_runs:
                raw_seeds.append(("run", rid, "compute"))
            for aid in [*branch_aims, *extra_aim_ids]:
                raw_seeds.append(("aim", aid, "compute"))
            for fid in branch_fams:
                raw_seeds.append(("joint_bh_family", fid, "compute"))
            dedup_seeds = list(dict.fromkeys(raw_seeds))

            invalidation_impact: list[dict[str, str]] = []
            if dedup_seeds:
                rep = propagate_invalidation(
                    ledger,
                    session_id=session_id,
                    seeds=dedup_seeds,
                    reason=f"retire:{branch_id}:{clean_reason}",
                    conn=conn,
                )
                invalidation_impact = [
                    {"kind": k, "id": ident, "use": use}
                    for (k, ident), use in sorted(rep.impact.items())
                ]

            if dag is not None:
                staged = dag.begin_staged_record(
                    kind="branch_retired",
                    payload={
                        "session_id": session_id,
                        "branch_id": branch_id,
                        "superseded_by_branch_id": superseded_by_branch_id,
                        "retired_runs": retired_runs,
                        "reason": clean_reason,
                        "clinical_release_allowed": False,
                    },
                )
        if staged is not None:
            dag_node_sha = staged.commit()
    except Exception:
        if staged is not None:
            staged.abort()
        raise

    return {
        **retired,
        "retired_runs": retired_runs,
        "invalidation_impact": invalidation_impact,
        "dag_node_sha256": dag_node_sha,
        "clinical_release_allowed": False,
    }


def _validate_backtrack_metadata(
    conn: sqlite3.Connection,
    ledger: CustodyLedger,
    *,
    session_id: str,
    source_branch_id: str,
    from_run_id: str | None,
    backtrack_trigger: BacktrackTrigger | None,
    failed_run_id: str | None,
    defect_code: str | None,
) -> tuple[BacktrackTrigger | None, str | None]:
    if backtrack_trigger is not None and (
        not isinstance(backtrack_trigger, str) or backtrack_trigger not in BACKTRACK_TRIGGERS
    ):
        raise ValueError(f"Invalid backtrack_trigger: {backtrack_trigger!r}")

    clean_defect: str | None = None
    if defect_code is not None:
        if not isinstance(defect_code, str):
            raise ValueError("defect_code must be a string")
        stripped = defect_code.strip()
        if stripped:
            if len(stripped) > 128 or any(ord(ch) < 32 or ord(ch) == 127 for ch in stripped):
                raise ValueError("defect_code must be <= 128 printable characters")
            clean_defect = stripped

    if failed_run_id is not None:
        if not isinstance(failed_run_id, str) or not failed_run_id.strip():
            raise ValueError(f"Invalid failed_run_id: {failed_run_id!r}")
        if from_run_id is not None and failed_run_id == from_run_id:
            raise ValueError("failed_run_id cannot equal checkpoint from_run_id")
        frow = conn.execute(
            "SELECT 1 FROM runs WHERE session_id = ? AND run_id = ?",
            (session_id, failed_run_id),
        ).fetchone()
        if frow is None:
            raise KeyError(f"Unknown failed_run_id {failed_run_id!r} in session {session_id!r}")
        visible = ledger.branch_visible_run_ids(session_id, source_branch_id, conn=conn)
        if failed_run_id not in visible:
            raise ValueError(
                f"failed_run_id {failed_run_id!r} is not visible on source branch "
                f"{source_branch_id!r}"
            )
    return backtrack_trigger, clean_defect


def backtrack_branch(
    ledger: CustodyLedger,
    dag: ExecutionDAG,
    *,
    session_id: str,
    source_branch_id: str,
    new_branch_id: str,
    title: str,
    reason: str,
    from_run_id: str | None = None,
    from_artifact_ids: Sequence[str] = (),
    retire_source: bool = True,
    invalidate_aim_ids: Sequence[str] = (),
    backtrack_trigger: BacktrackTrigger | None = None,
    failed_run_id: str | None = None,
    defect_code: str | None = None,
) -> dict[str, Any]:
    """Atomically fork a new branch from a checkpoint, optionally retiring & invalidating."""
    clean_reason = reason.strip() or "backtrack_to_checkpoint"
    artifact_ids = tuple(dict.fromkeys(str(a) for a in from_artifact_ids if str(a).strip()))
    aim_ids = tuple(dict.fromkeys(str(a) for a in invalidate_aim_ids if str(a).strip()))

    from_dag_node: str | None = None
    staged: StagedDagRecord | None = None
    clean_trigger: BacktrackTrigger | None = None
    clean_defect: str | None = None
    bt_event_seq: int | None = None
    try:
        with ledger.transaction() as conn:
            src_row = conn.execute(
                "SELECT status FROM branches WHERE session_id = ? AND branch_id = ?",
                (session_id, source_branch_id),
            ).fetchone()
            if src_row is None:
                raise KeyError(
                    f"Unknown source_branch_id {source_branch_id!r} in session {session_id!r}"
                )
            source_is_active = str(src_row["status"]) == "active"

            clean_trigger, clean_defect = _validate_backtrack_metadata(
                conn,
                ledger,
                session_id=session_id,
                source_branch_id=source_branch_id,
                from_run_id=from_run_id,
                backtrack_trigger=backtrack_trigger,
                failed_run_id=failed_run_id,
                defect_code=defect_code,
            )

            if from_run_id is not None:
                rrow = conn.execute(
                    "SELECT 1 FROM runs WHERE session_id = ? AND run_id = ?",
                    (session_id, from_run_id),
                ).fetchone()
                if rrow is None:
                    raise KeyError(f"Unknown from_run_id {from_run_id!r} in session {session_id!r}")
                kept_runs = ledger.branch_visible_run_ids(
                    session_id,
                    source_branch_id,
                    up_to_run_id=from_run_id,
                    conn=conn,
                )
                from_dag_node = _resolve_run_dag_node(
                    conn, session_id=session_id, run_id=from_run_id
                )
                _validate_dag_node_ref(dag, from_dag_node, label="from_dag_node")
            else:
                kept_runs = (
                    set()
                    if retire_source
                    else ledger.branch_visible_run_ids(session_id, source_branch_id, conn=conn)
                )

            _validate_checkpoint_artifacts(
                conn,
                ledger,
                session_id=session_id,
                branch_id=source_branch_id,
                from_run_id=from_run_id,
                artifact_ids=artifact_ids,
            )

            for aim_id in aim_ids:
                aim_row = conn.execute(
                    "SELECT 1 FROM aims WHERE session_id = ? AND aim_id = ?",
                    (session_id, aim_id),
                ).fetchone()
                if aim_row is None:
                    raise KeyError(f"Unknown aim_id {aim_id!r} in session {session_id!r}")

            created = ledger.create_branch(
                session_id=session_id,
                branch_id=new_branch_id,
                parent_branch_id=source_branch_id,
                title=title,
                fork_from_run_id=from_run_id,
                fork_from_dag_node=from_dag_node,
                reason=clean_reason,
                conn=conn,
            )

            retired: dict[str, Any] | None = None
            if retire_source and source_is_active:
                retired = ledger.retire_branch(
                    session_id=session_id,
                    branch_id=source_branch_id,
                    reason=clean_reason,
                    superseded_by_branch_id=new_branch_id,
                    conn=conn,
                )

            _record_branch_dependency_edges(
                conn,
                session_id=session_id,
                parent_branch_id=source_branch_id,
                branch_id=new_branch_id,
                from_run_id=from_run_id,
                artifact_ids=artifact_ids,
            )

            dedup_seeds = _collect_backtrack_seeds(
                conn,
                session_id=session_id,
                source_branch_id=source_branch_id,
                from_run_id=from_run_id,
                kept_runs=kept_runs,
                retire_source=retire_source,
                aim_ids=aim_ids,
            )
            invalidation_impact: list[dict[str, str]] = []
            if dedup_seeds:
                rep = propagate_invalidation(
                    ledger,
                    session_id=session_id,
                    seeds=dedup_seeds,
                    reason=f"backtrack:{new_branch_id}:{clean_reason}",
                    conn=conn,
                )
                invalidation_impact = [
                    {"kind": k, "id": ident, "use": use}
                    for (k, ident), use in sorted(rep.impact.items())
                ]

            bt_payload: dict[str, Any] = {
                "session_id": session_id,
                "source_branch_id": source_branch_id,
                "new_branch_id": new_branch_id,
                "title": str(created["title"]),
                "from_run_id": from_run_id,
                "from_artifact_ids": list(artifact_ids),
                "retire_source": bool(retired is not None),
                "reason": clean_reason,
                "backtrack_trigger": clean_trigger,
                "failed_run_id": failed_run_id,
                "defect_code": clean_defect,
                "clinical_release_allowed": False,
            }
            dag_parents = (from_dag_node,) if from_dag_node is not None else ()
            staged = dag.begin_staged_record(
                kind="branch_backtrack",
                payload=bt_payload,
                parents=dag_parents,
            )
            bt_event_seq, _ = ledger.append_event(
                conn,
                session_id=session_id,
                kind="branch_backtrack",
                payload={**bt_payload, "dag_node_sha256": staged.node_sha},
            )
        dag_node_sha = staged.commit()
    except Exception:
        if staged is not None:
            staged.abort()
        raise

    return {
        "branch": created,
        "retired_source": retired,
        "from_run_id": from_run_id,
        "from_dag_node": from_dag_node,
        "from_artifact_ids": list(artifact_ids),
        "dag_node_sha256": dag_node_sha,
        "invalidation_impact": invalidation_impact,
        "backtrack_trigger": clean_trigger,
        "failed_run_id": failed_run_id,
        "defect_code": clean_defect,
        "event_seq": bt_event_seq,
        "clinical_release_allowed": False,
    }
