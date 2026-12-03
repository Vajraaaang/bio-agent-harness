"""Transactional dependencies and evidence guards for the investigation graph."""

from __future__ import annotations

from dataclasses import dataclass
from sqlite3 import Connection

Node = tuple[str, str]
Seed = tuple[str, str, str]

_REVERT_RANK = {"E0": 0, "E1": 1, "E2": 2, "E3": 3}


@dataclass(frozen=True)
class InvalidationReport:
    impact: dict[Node, str]
    reason: str


def add_edge(
    db: Connection,
    lineage_id: str,
    source_kind: str,
    source_id: str,
    target_kind: str,
    target_id: str,
    edge_use: str = "compute",
) -> None:
    if not db.in_transaction:
        raise RuntimeError("Graph edges require the authority transaction")
    if (
        source_kind == "basis"
        and source_id.startswith(("basis:literature:", "basis:literature_framing:"))
        and edge_use != "claim"
    ):
        raise ValueError("Literature supports claims only")
    db.execute(
        "INSERT INTO dependency_edges VALUES (?,?,?,?,?,?) ON CONFLICT DO NOTHING",
        (lineage_id, source_kind, source_id, target_kind, target_id, edge_use),
    )


def _record(db, lineage, kind, event, state):
    from uuid import uuid4

    from .scientific_authority import ScientificAuthority
    from .workflow_operations import _digest, _json

    return ScientificAuthority._append_execution_record(
        db,
        lineage,
        {
            "kind": kind,
            "record_id": "graph-" + uuid4().hex,
            "event": event,
            "state": state,
            "state_sha256": _digest(_json(state)),
        },
    )


def invalidation_record(db, lineage, kind, identity):
    from .scientific_authority import _row

    row = db.execute(
        """SELECT * FROM scientific_records WHERE lineage_id=? AND
        kind='execution_event'
           AND record_id LIKE 'graph-%' AND
        json_extract(payload,'$.event')='graph_node_invalidated'
           AND json_extract(payload,'$.state.kind')=? AND
        json_extract(payload,'$.state.node_id')=?
           ORDER BY revision DESC LIMIT 1""",
        (lineage, kind, identity),
    ).fetchone()
    return _row(row) if row is not None else None


def _seed_events(seed_events):
    seeds = []
    for kind, identity, use in seed_events:
        if kind not in {
            "basis",
            "artifact",
            "step",
            "aim",
            "joint_bh_family",
            "critic_review",
        } or use not in {"compute", "claim"}:
            raise ValueError("Unknown invalidation seed")
        if kind == "basis" and identity.startswith("input:"):
            continue
        if kind == "basis" and identity.startswith(
            ("literature:", "basis:literature:")
        ):
            use = "claim"
        seeds.append((kind, identity, use))
    return seeds


def _aim_dependencies(db, lineage_id, aim_id):
    from .scientific_authority import _projection_event

    # Membership and actual citations can share the same indexed edge. Inspect
    # the newest immutable lifecycle record, including on pre-fix v2 ledgers.
    latest = db.execute(
        """SELECT r.*,o.sha256 AS outbox_digest FROM scientific_records r
           LEFT JOIN scientific_outbox o USING(lineage_id,revision)
           WHERE r.lineage_id=? AND r.kind='execution_event'
           AND r.record_id LIKE 'thesis-aim-%'
           AND json_extract(r.payload,'$.state.aim.definition.aim_id')=?
           ORDER BY r.revision DESC LIMIT 1""",
        (lineage_id, aim_id),
    ).fetchone()
    outcome = (
        _projection_event(latest)["record"]["state"]["aim"]["outcome"]
        if latest
        else None
    )
    row = db.execute(
        """SELECT a.disposition,b.branch_id FROM aim_epistemic_state a
           LEFT JOIN branch_registry b ON b.lineage_id=a.lineage_id
             AND b.branch_id=a.primary_branch_id AND b.status!='retired'
           WHERE a.lineage_id=? AND a.aim_id=?""",
        (lineage_id, aim_id),
    ).fetchone()
    citations = {ref["step_id"] for ref in outcome["evidence"]} if outcome else set()
    return citations, bool(outcome or (row and row[0])), row[1] if row else None


def _outgoing_edges(db, lineage_id, kind, identity, node, retiring, aim_dependencies):
    for target, child, edge in db.execute(
        """SELECT target_kind,target_id,edge_use FROM dependency_edges
           WHERE lineage_id=? AND source_kind=? AND source_id=?
           ORDER BY target_kind,target_id""",
        (lineage_id, kind, identity),
    ):
        if kind == "step" and target == "aim":
            cited, closed, primary = aim_dependencies(child)
            if identity not in cited:
                if retiring:
                    continue
                if node and not node.primary and node.branch_kind != "primary":
                    if closed or primary:
                        continue
                    # Old ledgers indexed uncited sensitivity membership as compute.
                    edge = "claim"
        yield target, child, edge


def _closure(db, lineage_id, adaptive, seeds, retain, revoked, *, literature=False):
    from collections import deque
    from functools import cache, partial

    aim_dependencies = cache(partial(_aim_dependencies, db, lineage_id))
    retiring = any(k == "basis" and i.startswith("branch:") for k, i, _ in seeds)
    queue = deque(seeds)
    impact: dict[Node, str] = {}
    while queue:
        kind, identity, use = queue.popleft()
        node = adaptive.nodes.get(identity) if kind == "step" else None
        if node and node.role == "claim" and not literature:
            use = "compute"
        key = (kind, identity)
        if impact.get(key) in (use, "compute"):
            continue
        impact[key] = use
        for target, child, edge in _outgoing_edges(
            db, lineage_id, kind, identity, node, retiring, aim_dependencies
        ):
            if kind == "artifact" and retain and target == "step" and edge == "compute":
                consumer = adaptive.nodes.get(child)
                if consumer and consumer.comparison:
                    continue
            if (
                node
                and target == "artifact"
                and child in adaptive.artifacts
                and not revoked
            ):
                producer = adaptive.artifacts[child][1]
                if producer and producer != (identity, adaptive.generations[identity]):
                    continue
            # A claim-only correction never poisons numerical multiplicity releases.
            if target == "joint_bh_family" and use == "claim":
                continue
            queue.append(
                (
                    target,
                    child,
                    "compute" if use == "compute" and edge != "claim" else "claim",
                )
            )

    return impact


def _stale_artifact(db, lineage_id, identity, retain):
    # A directly revised source/derived representation is intrinsically
    # stale. Comparison retention applies to former execution outputs.
    row = db.execute(
        "SELECT producer_step_id,stale FROM representation_vault WHERE "
        "lineage_id=? AND version_id=?",
        (lineage_id, identity),
    ).fetchone()
    keep = bool(retain and row and row[0] and not row[1])
    db.execute(
        "UPDATE representation_vault SET stale=?, comparison_retained=? WHERE "
        "lineage_id=? AND version_id=?",
        (int(not keep), int(keep), lineage_id, identity),
    )
    if _has_table(db, "mcp_artifacts"):
        db.execute(
            "UPDATE mcp_artifacts SET status='stale' WHERE session_id=? AND "
            "artifact_id=?",
            (lineage_id, identity),
        )
    return "retain" if keep else "stale"


def _revert_aim(db, lineage_id, identity, forensic, cause, use, revision):
    revert = (
        "E0"
        if forensic or cause.startswith("thesis-aim:")
        else "E3"
        if use == "claim"
        else "E1"
        if cause.startswith(("qc-mask:", "ambient:"))
        else "E2"
    )
    existing = db.execute(
        "SELECT epistemic_state,invalidated_by_basis FROM aim_epistemic_state "
        "WHERE lineage_id=? AND aim_id=?",
        (lineage_id, identity),
    ).fetchone()
    if (
        existing is not None
        and existing[1] is not None
        and _REVERT_RANK.get(existing[0], 99) < _REVERT_RANK[revert]
    ):
        revert, cause = existing
    db.execute(
        """UPDATE aim_epistemic_state SET invalidated_by_basis=?,
        epistemic_state=?,claim_tier='none',disposition=NULL,
        ai_critic_verified=0,l3_corroboration_basis='none',updated_revision=?
        WHERE lineage_id=? AND aim_id=?""",
        (cause, revert, revision, lineage_id, identity),
    )
    if cause.startswith("thesis-aim:") and _has_table(db, "falsification_probes"):
        db.execute(
            "UPDATE falsification_probes SET status='stale_evidence' WHERE "
            "lineage_id=? AND aim_id=?",
            (lineage_id, identity),
        )
    if _has_table(db, "mcp_aims"):
        db.execute(
            "UPDATE mcp_aims SET status='invalidated' WHERE session_id=? AND aim_id=?",
            (lineage_id, identity),
        )
    if _has_table(db, "mcp_sessions"):
        db.execute(
            "UPDATE mcp_sessions SET epistemic_state=? "
            "WHERE session_id=? AND epistemic_state='DONE'",
            (revert, lineage_id),
        )


def _invalidate_probes(db, lineage_id, impact):
    if not _has_table(db, "falsification_probes"):
        return
    for (kind, identity), use in impact.items():
        if kind != "step" or use != "compute":
            continue
        db.execute(
            """UPDATE falsification_probes SET status='stale_evidence'
            WHERE lineage_id=? AND json_extract(evidence_json,'$.step_id')=?""",
            (lineage_id, identity),
        )
        if _has_table(db, "scientific_daemon_runs"):
            db.execute(
                """UPDATE falsification_probes SET status='stale_evidence'
                WHERE lineage_id=? AND fit_sha256 IN
                (SELECT json_extract(payload,'$.state.receipt_sha256')
                 FROM scientific_records WHERE lineage_id=?
                 AND json_extract(payload,'$.event')='mcp_terminal_receipt'
                 AND json_extract(payload,'$.state.run_id') IN
                 (SELECT run_id FROM scientific_daemon_runs WHERE
                 session_id=? AND 'plugin-'||plan_id=?))""",
                (lineage_id, lineage_id, lineage_id, identity),
            )


def _apply_impact(db, lineage_id, adaptive, impact, cause, reason, forensic, retain):
    from .scientific_authority import ScientificAuthority

    revision = ScientificAuthority._revision(db, lineage_id)
    steps, artifacts = [], []
    for (kind, identity), use in impact.items():
        if kind == "step" and identity in adaptive.nodes:
            steps.append([identity, use])
        if kind == "artifact" and use == "compute":
            artifacts.append(
                [identity, _stale_artifact(db, lineage_id, identity, retain)]
            )
        if (
            kind in {"joint_bh_family", "aim", "critic_review"}
            or (
                kind == "artifact"
                and identity.startswith(
                    ("partition:", "thesis-package-", "literature-")
                )
            )
            or (kind == "step" and identity.startswith("plugin-"))
        ):
            revision = _record(
                db,
                lineage_id,
                "execution_event",
                "graph_node_invalidated",
                {
                    "kind": kind,
                    "node_id": identity,
                    "basis": cause,
                    "reason": reason,
                    "use": use,
                },
            )
        if kind == "aim":
            _revert_aim(db, lineage_id, identity, forensic, cause, use, revision)
        elif kind == "critic_review":
            db.execute(
                "UPDATE critic_reviews SET "
                "status='stale_evidence',updated_revision=? "
                "WHERE lineage_id=? AND review_id=?",
                (revision, lineage_id, identity),
            )
    _invalidate_probes(db, lineage_id, impact)
    # Bounded immutable records keep large fanouts below the record-byte limit.
    for offset in range(0, max(len(steps), len(artifacts)), 64):
        _record(
            db,
            lineage_id,
            "adaptive_event",
            "graph_invalidation",
            {
                "steps": steps[offset : offset + 64],
                "artifacts": artifacts[offset : offset + 64],
                "reason": reason,
            },
        )


def propagate_invalidation(
    db: Connection,
    lineage_id: str,
    seed_events,
    reason: str,
    *,
    retain_comparisons: bool = False,
    revoke_comparisons: bool = False,
) -> InvalidationReport:
    """Apply a closure once per node, in the caller's fenced transaction."""
    from devbench.platform.adaptive_workflow_state import _State

    from .scientific_authority import load_scientific_projection

    if not db.in_transaction or not reason:
        raise ValueError("Invalidation requires a reason and an authority transaction")
    seeds = _seed_events(seed_events)
    if not seeds:
        return InvalidationReport({}, reason)
    adaptive, _ = load_scientific_projection(
        db,
        lineage_id,
        "adaptive",
        initial=_State,
        apply=_State.apply_verified,
        restore=_State.from_checkpoint,
    )
    cause = seeds[0][1]
    forensic = any(
        k == "basis" and i.startswith("donor-forensics:") for k, i, _ in seeds
    )
    revoked = revoke_comparisons or forensic or reason == "scope_change"
    retain = (retain_comparisons or reason == "diagnostic_revisit") and not revoked
    publication_seeds = [
        seed
        for seed in seeds
        if seed[0] == "basis"
        and seed[1].startswith(
            ("literature:", "basis:literature:", "basis:literature_framing:")
        )
    ]
    impact = _closure(
        db, lineage_id, adaptive, publication_seeds, retain, revoked, literature=True
    )
    ordinary = [seed for seed in seeds if seed not in publication_seeds]
    impact.update(_closure(db, lineage_id, adaptive, ordinary, retain, revoked))
    db.execute("SAVEPOINT epistemic_invalidation")
    try:
        _apply_impact(db, lineage_id, adaptive, impact, cause, reason, forensic, retain)
    except BaseException:
        db.execute("ROLLBACK TO epistemic_invalidation")
        raise
    finally:
        db.execute("RELEASE epistemic_invalidation")
    return InvalidationReport(impact, reason)


def _has_table(db, name):
    return (
        db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)
        ).fetchone()
        is not None
    )


def _sha(value):
    import re

    return isinstance(value, str) and re.fullmatch("[a-f0-9]{64}", value) is not None


def validate_attribution(db, lineage, name, value_sha256, source_sha256):
    """Require both the retained user requirement and its current immutable fact."""
    from .scientific_authority import _row

    if not _sha(source_sha256) or not _sha(value_sha256):
        raise ValueError("User attribution requires a retained fact digest")
    rows = db.execute(
        """SELECT * FROM scientific_records WHERE lineage_id=?
        AND kind='execution_event' AND
        json_extract(payload,'$.event')='parameter_requirement_retained'
        AND json_extract(payload,'$.state.name')=? AND
        json_extract(payload,'$.state.origin')='user_prespecified'
        AND json_extract(payload,'$.state.value_sha256')=? AND
        json_extract(payload,'$.state.fact_sha256')=?""",
        (lineage, name, value_sha256, source_sha256),
    )
    if not any(_row(row) for row in rows):
        raise ValueError("User attribution differs from the retained requirement")
    latest = db.execute(
        """SELECT * FROM scientific_records WHERE lineage_id=?
           AND kind='adaptive_event' AND json_extract(payload,'$.event')='basis'
           AND json_extract(payload,'$.state.basis_id')=?
           ORDER BY revision DESC LIMIT 1""",
        (lineage, "requirement:" + source_sha256),
    ).fetchone()
    if latest is not None:
        fact = _row(latest)["record"]["state"]
        if fact["kind"] == "fact" and fact["sha256"] == source_sha256:
            return
    raise ValueError("User attribution requires the matching current fact")


def calibrated_abstention(
    *,
    requested_scope,
    blockers,
    inspected,
    exploratory_valid=False,
    diagnostic_valid=False,
    exploratory_route=None,
    allow_provisional=True,
):
    """Classify verified blockers for the requested action and assess interim value."""
    applicable = [
        b
        for b in blockers
        if b.get("scope") == requested_scope and b.get("hard") is True
    ]
    if (
        not inspected
        or not applicable
        or any(not _sha(b.get("evidence_sha256")) for b in applicable)
    ):
        raise ValueError("Abstention requires inspected, scope-specific evidence")
    impossible = [b for b in applicable if b.get("irrecoverable") is True]
    disposition = "scientific_refusal" if impossible else "awaiting_information"
    result = {
        "disposition": disposition,
        "blockers": applicable,
        "confirmatory_status": "refused_or_awaiting_info",
        "exploratory_status": "eligible" if exploratory_valid else "ineligible",
        "permissible_interim_actions": ["diagnostic_flagging"]
        if diagnostic_valid
        else [],
    }
    if exploratory_valid:
        result["exploratory_plan_b"] = exploratory_route or {
            "epistemic_state": "E2",
            "scope": "exploratory",
            "registration_required": not allow_provisional,
            "inferential_statistics_withheld": True,
            "p_value": None,
            "q_value": None,
            "next_step": (
                "Register inputs with register_investigation_input (E1), then run a "
                "governed E2 exploratory plan inside DevHarness with inferential "
                "p_value/q_value withheld."
                if not allow_provisional
                else "Run a governed E2 exploratory plan inside DevHarness "
                "(plan_kind='tier2_exploratory_code', epistemic_purpose='exploratory') "
                "with inferential p_value/q_value withheld."
            ),
        }
    if exploratory_valid and allow_provisional and requested_scope == "exploratory":
        result.update(disposition="provisional_exploratory", p_value=None, q_value=None)
    return result


def _negative(row):
    return (
        type(row.get("tested_hypotheses")) is int
        and row["tested_hypotheses"] > 0
        and type(row.get("minimum_q")) in (float, int)
        and type(row.get("fdr")) in (float, int)
        and 0 < row["fdr"] < row["minimum_q"] <= 1
        and bool(row.get("power_or_mde_note"))
        and row.get("probes_assessed") is True
    )


def _check_tier(current, target, evidence):
    from .workflow_operations import OperationBlocked

    tier = evidence.get("claim_tier", "none")
    if tier not in {
        "none",
        "L1_execution_verified",
        "L2_statistically_calibrated",
        "L3_scientifically_supported",
    }:
        raise OperationBlocked("epistemic_claim_tier_unverified")
    if tier.startswith("L3") and (
        target not in {"E6", "DONE"}
        or evidence.get("disposition")
        not in {"negative_finding", "supported_confirmatory"}
        or evidence.get("l3_corroboration_basis")
        not in {"external_replication", "orthogonal_validation", "human_expert_panel"}
    ):
        raise OperationBlocked("epistemic_claim_tier_unverified")
    if tier.startswith("L2") and target not in {"E4", "E5", "E3", "E6", "DONE"}:
        raise OperationBlocked("epistemic_claim_tier_unverified")
    if tier.startswith("L2") and (
        evidence.get("disposition") == "provisional_exploratory"
        or target == "E3"
        and current != "E5"
    ):
        raise OperationBlocked("epistemic_claim_tier_unverified")


def validate_transition(current: str, target: str, evidence: dict) -> str:
    """Verify an edge using facts assembled by the coordinator under the WAL fence."""
    from .workflow_operations import OperationBlocked

    rules = {
        ("START", "E0"): ("inputs_verified", "aim_valid", "attribution_verified"),
        ("E_ABSTAIN", "E0"): ("blocker_resolved",),
        ("E0", "E1"): ("inputs_verified", "privacy_floor_set"),
        ("E1", "E2"): ("representation_admitted",),
        ("E2", "E3"): ("accepted_artifact", "defined_check"),
        ("E5", "E3"): (
            "verified_fit",
            "tested_universe_bound",
            "anti_circularity_verified",
        ),
        ("E3", "E1"): ("diagnostic_receipt",),
        ("E3", "E0"): ("estimand_invalidated",),
        ("E6", "E0"): ("parent_closed", "acyclic_dependency"),
        ("E6", "DONE"): (
            "all_dispositioned",
            "reviews_current",
            "no_pending_decisions",
            "package_sealed",
        ),
    }
    required: tuple[str, ...] | None
    if target == "E_ABSTAIN" and current in {"E0", "E1", "E4"}:
        required = ("blocker_verified", "alternatives_assessed")
    elif current in {"E2", "E3"} and target == "E4":
        required = ("protocol_frozen", "classical_baseline", "outcome_blind")
    elif current in {"E1", "E2", "E3", "E4"} and target == "E5":
        required = (
            "forensics_passed",
            "count1_valid",
            "qc_outcome_blind",
            "calibrated",
            "probes_declared",
            "family_ready",
            "gate1_passed",
            "no_open_holds",
            "actor_approved",
            "private_approval_satisfied",
        )
        if current == "E3":
            required += ("verified_pre_fit_probes",)
    elif (
        current in {"E2", "E3"}
        and target == "E6"
        and evidence.get("disposition") == "provisional_exploratory"
    ):
        required = ("bounded_exploration", "verified_artifacts", "uncertainty_recorded")
        if (
            evidence.get("p_value") is not None
            or evidence.get("q_value") is not None
            or evidence.get("selected")
        ):
            raise OperationBlocked("exploratory_inference_prohibited")
    elif (
        current == "E3"
        and target == "E6"
        and evidence.get("disposition")
        in {"negative_finding", "supported_confirmatory"}
    ):
        required = (
            "post_fit",
            "probes_assessed",
            "family_release_current",
            "figure_parity",
            "gate2_passed",
            "no_open_holds",
        )
        if evidence["disposition"] == "negative_finding" and not _negative(evidence):
            raise OperationBlocked("negative_finding_unverified")
    else:
        required = rules.get((current, target))
    if (
        required is None
        or any(evidence.get(k) is not True for k in required)
        or evidence.get("clinical_release_allowed", False) is not False
    ):
        raise OperationBlocked("epistemic_transition_guard_failed")
    _check_tier(current, target, evidence)
    return target


def failed_estimate(reason: str) -> dict:
    if not reason:
        raise ValueError("A failed estimate requires its observed failure")
    return {
        "estimate_status": "failed",
        "reason": reason,
        "effect": None,
        "p_value": None,
        "q_value": None,
    }


def recovery_action(
    failure_class: int, *, attempts, cleanup_state: str, lane: str = "tier2", pivot=None
) -> dict:
    """Decide the next allowed action from all retained failed receipts for the step."""
    from copy import deepcopy

    if not attempts or any(not _sha(a.get("receipt_sha256")) for a in attempts):
        raise ValueError("Recovery requires the immutable attempt history")
    if len({a["receipt_sha256"] for a in attempts}) != len(attempts):
        raise ValueError("Attempt history repeats a receipt")
    if failure_class == 1:
        action = (
            "retry" if len(attempts) <= 2 and cleanup_state == "confirmed" else "pause"
        )
    elif failure_class == 2:
        if lane not in {"tier1", "tier2"} or any(
            not isinstance(a.get("stderr"), str)
            or (lane == "tier2" and not _sha(a.get("script_sha256")))
            for a in attempts
        ):
            raise ValueError(
                "Repair requires retained failed code and diagnostic evidence"
            )
        action = "repair" if len(attempts) <= (5 if lane == "tier2" else 2) else "pause"
    elif failure_class == 3:
        action = "pause"
        if pivot:
            if (
                not pivot.get("actor")
                or pivot.get("reason")
                not in {"design_change", "method_change", "claim_revision"}
                or pivot.get("evidence_sha256") != attempts[-1]["receipt_sha256"]
            ):
                raise ValueError("A scientific pivot must cite the failing receipt")
            action = "pivot"
    else:
        raise ValueError("Unknown failure class")
    return {"action": action, "attempt_history": deepcopy(list(attempts))}


def evaluate_stopping(state: dict) -> dict | None:
    unfinished = "partial" if state.get("verified_steps", 0) > 0 else "unresolved"
    if state.get("cancelled"):
        return {
            "condition": "S6",
            "status": unfinished,
            "reason": "cancelled",
            "cleanup_confirmed": state.get("cleanup_state") == "confirmed",
        }
    if state.get("budget_exhausted"):
        if not state.get("resumption_conditions"):
            raise ValueError(
                "Budget exhaustion requires explicit resumption conditions"
            )
        return {
            "condition": "S5",
            "status": unfinished,
            "resumption_conditions": state["resumption_conditions"],
        }
    if state.get("primary_negative") and all(
        _negative(row) for row in state["primary_negative"]
    ):
        return {
            "condition": "S2",
            "status": "completed",
            "disposition": "negative_finding",
        }
    if (
        state.get("approved_dispositions")
        and set(state["approved_dispositions"])
        <= {"supported", "no_significant_finding", "provisional_exploratory", "refused"}
        and all(
            state.get(k) is True
            for k in ("all_current", "critic_passed", "package_sealed")
        )
        and state.get("open_holds") == 0
    ):
        return {"condition": "S1", "status": "completed"}
    active = set(state.get("active_dispositions", ()))
    if (
        active
        and active <= {"scientific_refusal", "awaiting_information"}
        and state.get("interim_actions_remaining") == 0
    ):
        return {
            "condition": "S3",
            "status": "abstained" if "awaiting_information" in active else "refused",
        }
    pair = state.get("iterations", [])[-2:]
    if (
        state.get("epistemic_state") in {"E2", "E3"}
        and state.get("exploratory") is True
        and len(pair) == 2
        and all(
            0.95 <= r["jaccard"] <= 1
            and 0.98 <= r["spearman"] <= 1
            and not r["new_threats"]
            for r in pair
        )
        and set(pair[0]["unknowns"]) == set(pair[1]["unknowns"])
    ):
        return {"condition": "S4", "status": "advisory", "suggested_stop": "S4"}
    return None


def transition_aim(db, lineage, aim_id, aim_version, target, evidence):
    """Persist a coordinator-verified transition with its guard evidence."""
    from .workflow_operations import OperationConflict

    if not db.in_transaction:
        raise ValueError("A transition requires the authority transaction")
    row = db.execute(
        "SELECT aim_version,epistemic_state FROM aim_epistemic_state WHERE "
        "lineage_id=? AND aim_id=?",
        (lineage, aim_id),
    ).fetchone()
    if row is None or row[0] != aim_version:
        raise OperationConflict("Epistemic aim version changed")
    validate_transition(row[1], target, evidence)
    revision = _record(
        db,
        lineage,
        "execution_event",
        "epistemic_transition",
        {
            "aim_id": aim_id,
            "aim_version": aim_version,
            "from": row[1],
            "to": target,
            "evidence": evidence,
        },
    )
    db.execute(
        """UPDATE aim_epistemic_state SET epistemic_state=?,claim_tier=?,
        disposition=?,
        ai_critic_verified=?,l3_corroboration_basis=?,updated_revision=?,
        invalidated_by_basis=NULL
        WHERE lineage_id=? AND aim_id=?""",
        (
            target,
            evidence.get("claim_tier", "none"),
            evidence.get("disposition"),
            int(evidence.get("ai_critic_verified") is True),
            evidence.get("l3_corroboration_basis", "none"),
            revision,
            lineage,
            aim_id,
        ),
    )
    return revision
