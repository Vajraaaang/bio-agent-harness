"""Local Studio consent for a reviewed set of exact public exploration plans."""

from __future__ import annotations

import json
import sqlite3

from devbench.daemon import auth, ipc
from devbench.daemon.supervisor import local_supervisor
from devbench.engine.scientific_authority import _row, verify_frozen_plan
from devbench.engine.workflow_operations import OperationBlocked
from devbench.mcp import approval
from devbench.mcp.context import roots_query
from devbench.mcp.epistemic_guards import _bound_aim
from devbench.mcp.joint_multiplicity import seal_denied

from .control_plane_studio import (
    _PLAN_LIMIT,
    _SESSION_ID,
    _SHA,
    _load_sealed_receipt,
    _open_readonly_ledger,
    _session_privacy,
)
from .plugin_jobs import JobStore

_EXPLORATION_STATES = {"E0", "E1", "E2", "E3", "E4"}
_INVALID = (
    OperationBlocked,
    OSError,
    ValueError,
    LookupError,
    TypeError,
    AttributeError,
    sqlite3.Error,
)


def policy_status(workspace):
    """Read the live startup digest, or the protected setting for the next launch."""
    try:
        supervisor = local_supervisor(workspace)
        if supervisor is not None:
            expected = supervisor.policy_sha256
        else:
            owner = ipc.daemon_status(workspace)
            if owner["status"] == "stopped":
                try:
                    with auth.state_directory(workspace) as directory:
                        _, enabled = approval.read_configured_policy(directory)
                except FileNotFoundError:
                    enabled = False
                return "automatic" if enabled else "manual"
            if owner["status"] != "running":
                return "unavailable"
            expected = owner["approval_policy_sha256"]
        if expected is None:
            return "manual"
        if not isinstance(expected, str) or not _SHA.fullmatch(expected):
            return "unavailable"
        with auth.state_directory(workspace) as directory:
            active = approval.matching_policy_digest(directory, expected)
        return "automatic" if active else "manual"
    except (AttributeError, ipc.DaemonError, KeyError, OSError, ValueError, TypeError):
        return "unavailable"


def _require_session(app, db, sid):
    if (
        app.offline_only is not True
        or app.allow_data_execution is not True
        or policy_status(app.workspace) != "manual"
        or _session_privacy(db, app.workspace, sid)[1]
    ):
        raise OperationBlocked("public_exploration_batch_unavailable")
    state = db.execute(
        "SELECT epistemic_state FROM mcp_sessions WHERE session_id=?", (sid,)
    ).fetchone()
    # The session summarizes its most recently updated aim, which can be an
    # unrelated confirmatory fit. The member's own frozen purpose and bound
    # aim decide whether it is exploratory.
    if not state or state[0] not in _EXPLORATION_STATES | {"E5", "E6", "DONE"}:
        raise OperationBlocked("public_exploration_batch_unavailable")


def _frozen(db, sid, pid, sha):
    row = db.execute(
        "SELECT rowid,plan_json,plan_sha256 FROM mcp_frozen_plans "
        "WHERE session_id=? AND plan_id=?",
        (sid, pid),
    ).fetchone()
    if row is None or row["plan_sha256"] != sha:
        raise OperationBlocked("plan_identity_mismatch")
    plan = json.loads(row["plan_json"])
    verify_frozen_plan(plan, sid, pid, sha)
    return row["rowid"], plan


def _check_public_inputs(db, plan):
    sid = plan["session_id"]
    if (
        approval.protected_scope(db, plan)
        or roots_query(
            db,
            sid,
            approval._identities(plan),
            "SELECT 1 FROM ancestry JOIN mcp_artifacts USING(sha256) "
            "WHERE classification NOT IN ('public','synthetic') LIMIT 1",
        ).fetchone()
    ):
        raise OperationBlocked("private_data_local_studio_only")
    for unit in (plan, *(plan.get("graph_steps") or ())):
        for ref in unit.get("input_bindings", plan["input_bindings"]).values():
            if (
                seal_denied(db, ref["sha256"])
                or not db.execute(
                    "SELECT 1 FROM mcp_artifacts WHERE session_id=? AND artifact_id=? "
                    "AND sha256=? AND status='current' "
                    "AND classification IN ('public','synthetic')",
                    (sid, ref["artifact_id"], ref["sha256"]),
                ).fetchone()
            ):
                raise OperationBlocked("input_scope_violation")


def _check_reviews(db, plan, sha):
    aim = _bound_aim(db, plan)
    if aim and aim["epistemic_state"] not in _EXPLORATION_STATES:
        raise OperationBlocked("public_exploration_batch_unavailable")
    if db.execute(
        """SELECT 1 FROM mcp_holds WHERE session_id=?
           AND status NOT IN ('passed','waived')
           AND (json_extract(body,'$.plan_id')=? OR
                (json_extract(body,'$.plan_id') IS NULL AND
                 (json_extract(body,'$.aim_id') IS NULL OR
                  json_extract(body,'$.aim_id')=?)))
           LIMIT 1""",
        (plan["session_id"], plan["plan_id"], plan.get("aim_id")),
    ).fetchone():
        raise OperationBlocked("awaiting_review")
    review = db.execute(
        "SELECT * FROM scientific_records WHERE lineage_id=? AND record_id LIKE "
        "'gate1-%' AND json_extract(payload,'$.state.plan_sha256')=? "
        "ORDER BY revision DESC LIMIT 1",
        (plan["session_id"], sha),
    ).fetchone()
    if review and _row(review)["record"]["state"]["status"] != "passed":
        raise OperationBlocked("outcome_blind_critic_required")


def _check_dependencies(workspace, db, plan):
    sid = plan["session_id"]
    for dep in plan.get("depends_on") or ():
        pid, sha = dep["plan_id"], dep["plan_sha256"]
        _, parent = _frozen(db, sid, pid, sha)
        approval._current_basis(db, parent)
        run = db.execute(
            "SELECT * FROM scientific_daemon_runs WHERE session_id=? AND plan_id=? "
            "ORDER BY rowid DESC LIMIT 1",
            (sid, pid),
        ).fetchone()
        if not run or run["status"] != "completed" or run["plan_sha256"] != sha:
            raise OperationBlocked("awaiting_information")
        _load_sealed_receipt(workspace, db, sid, run)


def _member_order(workspace, db, sid, pid, sha, *, pending=True):
    order, plan = _frozen(db, sid, pid, sha)
    if (
        not approval.tier2(plan)
        or not approval.auto_candidate(plan)
        or plan.get("governance_action") is not None
        or (pending and approval._manual_grants(db, plan, sha, private=False))
    ):
        raise OperationBlocked("public_exploration_batch_unavailable")
    run = db.execute(
        "SELECT status,error_text,plan_sha256 FROM scientific_daemon_runs "
        "WHERE session_id=? AND plan_id=? ORDER BY rowid DESC LIMIT 1",
        (sid, pid),
    ).fetchone()
    if (
        pending
        and run
        and tuple(run)
        != (
            "awaiting_approval",
            "explicit_plan_approval_required",
            sha,
        )
    ):
        raise OperationBlocked("public_exploration_batch_unavailable")
    _check_reviews(db, plan, sha)
    _check_public_inputs(db, plan)
    approval._current_basis(db, plan)
    _check_dependencies(workspace, db, plan)
    return order


def batch_projection(app, db, sid, plans):
    """Project only immutable identities available for immediate local execution."""
    try:
        _require_session(app, db, sid)
    except _INVALID:
        return []
    ordered = []
    for card in plans:
        if not (card["approval_required"] and card["can_approve"] and card["can_run"]):
            continue
        identity = (sid, card["plan_id"], card["plan_sha256"])
        try:
            position = _member_order(app.workspace, db, *identity)
        except _INVALID:
            continue
        ordered.append((position, _identity(*identity)))
    # Freeze validates that a prerequisite already exists. Its row precedes
    # its dependents; an unfinished prerequisite is never a pending member here.
    return [item for _, item in sorted(ordered)] if len(ordered) >= 2 else []


def _identity(sid, pid, sha):
    return {"session_id": sid, "plan_id": pid, "plan_sha256": sha}


def _requested_identities(sid, body):
    if (
        type(body) is not dict
        or body.keys() != {"plans", "allow_data_execution"}
        or body["allow_data_execution"] is not True
        or not isinstance(body["plans"], list)
        or not 2 <= len(body["plans"]) <= _PLAN_LIMIT
    ):
        raise ValueError("Select at least two exact public exploration plans")
    identities = []
    for item in body["plans"]:
        if (
            type(item) is not dict
            or item.keys() != {"session_id", "plan_id", "plan_sha256"}
            or item["session_id"] != sid
            or not isinstance(item["plan_id"], str)
            or not _SESSION_ID.fullmatch(item["plan_id"])
            or not isinstance(item["plan_sha256"], str)
            or not _SHA.fullmatch(item["plan_sha256"])
        ):
            raise ValueError("Select exact plans in the current investigation")
        identities.append((sid, item["plan_id"], item["plan_sha256"]))
    if len({pid for _, pid, _ in identities}) != len(identities):
        raise ValueError("Select distinct plans")
    return identities


def launch_batch(app, sid, body, *, actor_id, auth_method):
    identities = _requested_identities(sid, body)

    def preflight(db):
        _require_session(app, db, sid)
        return sorted(identities, key=lambda i: _member_order(app.workspace, db, *i))

    try:
        ledger = _open_readonly_ledger(app)
        if ledger is None:
            raise OperationBlocked("public_exploration_batch_unavailable")
        selected = ledger._read(preflight)
    except OperationBlocked:
        raise
    except _INVALID:
        raise OperationBlocked("public_exploration_batch_unavailable") from None
    jobs = JobStore(app.workspace)
    result = {"session_id": sid, "approved": [], "runs": [], "stopped": None}
    for identity in selected:

        def guard(db, exact=identity, *, pending=True):
            _require_session(app, db, sid)
            _member_order(app.workspace, db, *exact, pending=pending)

        item = _identity(*identity)
        try:
            jobs.approve(
                *identity,
                actor_id=actor_id,
                surface="studio",
                auth_method=auth_method,
                rationale="Approved this public exploration in Studio",
                require_public=True,
                offline_approval=False,
                grant_guard=guard,
            )
            result["approved"].append(item)
            jobs.authority.daemon_read(lambda db, check=guard: check(db, pending=False))
            run = jobs.launch(*identity)
            if any(run.get(key) != value for key, value in item.items()):
                raise OperationBlocked("plan_identity_mismatch")
            result["runs"].append(
                {**item, "run_id": run["run_id"], "status": run["status"]}
            )
        except (*_INVALID, RuntimeError) as error:
            reason = (
                error.state
                if isinstance(error, OperationBlocked)
                else "launch_unavailable"
            )
            result["stopped"] = {**item, "reason": reason}
            break
    return result
