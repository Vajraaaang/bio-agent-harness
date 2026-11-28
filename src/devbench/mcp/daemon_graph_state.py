"""Structural readback of daemon-owned adaptive nodes from sealed run receipts."""

from __future__ import annotations

import json
from collections import defaultdict

from devbench.engine.scientific_authority import _projection_event, verify_frozen_plan
from devbench.engine.workflow_operations import OperationBlocked, OperationConflict
from devbench.platform.plugin_jobs import digest

from .aim_evidence import _archive, _event
from .plan_graph import _units
from .receipts import _record_id, _terminal_receipt

_PROFILE = "daemon-frozen-plan"


def _seal(db, sid, row, plan, frozen_revision):
    run_id, status = row["run_id"], row["status"]
    record_id = _record_id(run_id, status)
    record = db.execute(
        """SELECT r.*,o.sha256 AS outbox_digest FROM scientific_records r
           LEFT JOIN scientific_outbox o USING(lineage_id,revision)
           WHERE r.lineage_id=? AND r.record_id=?""",
        (sid, record_id),
    ).fetchone()
    if record is None:
        raise OperationConflict("Missing sealed daemon terminal receipt")
    event = _projection_event(record)
    seal = event["record"]["state"]
    receipt = (
        json.loads(row["receipt_json"])
        if status == "completed"
        else _terminal_receipt(row, plan["execution_lane"])
    )
    sha = digest(receipt)
    if (
        event["record"]["event"] != "mcp_terminal_receipt"
        or event["revision"] <= frozen_revision
        or seal
        != {
            "run_id": run_id,
            "status": status,
            "receipt_sha256": sha,
            "replay_bundle_sha256": receipt.get("replay_bundle_sha256"),
        }
        or receipt.get("clinical_release_allowed") is not False
        or any(
            receipt.get(k) != row[k]
            for k in ("session_id", "plan_id", "plan_sha256", "run_id", "status")
        )
    ):
        raise OperationConflict("Daemon terminal receipt binding changed")
    accepted = None
    if status == "completed":
        accepted = _event(
            db, sid, "mcp_outputs_accepted", {"run_id": run_id, "receipt_sha256": sha}
        )
        if accepted["revision"] <= event["revision"]:
            raise OperationConflict("Daemon acceptance precedes its terminal receipt")
    return sha, accepted and accepted["record"]["record_id"], receipt


def _terminal_runs(db, sid, state, step_id=None):
    nodes = {
        n.step_id
        for n in state.nodes.values()
        if n.profile.profile_id == _PROFILE
        and (step_id is None or n.step_id == step_id)
    }
    if not nodes:
        return
    clause = "" if step_id is None else " AND p.plan_id=?"
    params = (sid,) if step_id is None else (sid, step_id[7:39])
    rows = db.execute(
        """SELECT r.*,p.plan_json,p.plan_sha256 AS frozen_sha
        FROM scientific_daemon_runs r JOIN mcp_frozen_plans p
        ON p.session_id=r.session_id AND p.plan_id=r.plan_id
        WHERE r.session_id=? AND r.status IN ('completed','failed','cancelled')
        AND r.cleanup_state='confirmed'"""
        + clause
        + " ORDER BY r.started_at,r.rowid",
        params,
    )
    for row in rows:
        plan = json.loads(row["plan_json"])
        verify_frozen_plan(plan, sid, row["plan_id"], row["frozen_sha"])
        if row["plan_sha256"] != row["frozen_sha"]:
            raise OperationConflict("Daemon run changed its frozen plan")
        frozen = _event(
            db,
            sid,
            "mcp_plan_frozen",
            {
                "plan_id": row["plan_id"],
                "plan_sha256": row["frozen_sha"],
                "branch_id": plan["branch_id"],
            },
        )
        sha, accepted, receipt = _seal(db, sid, row, plan, frozen["revision"])
        for node, _ in _units(plan):
            if node in nodes:
                yield node, plan, row, sha, accepted, receipt


def daemon_outcomes(db, sid, state, step_id=None):
    """Return only structural identities; the public artifact broker owns payloads.

    A frozen plan has one immutable specification and executes in generation 1.
    A subsequent tombstone increments the adaptive generation; re-execution with
    revised inputs requires a newly frozen plan ID.
    """
    outcomes = defaultdict(list)
    for node, plan, row, sha, accepted, _ in _terminal_runs(db, sid, state, step_id):
        status = {
            "completed": "succeeded",
            "failed": "failed",
            "cancelled": "cancelled",
        }[row["status"]]
        reason = None if accepted else "daemon_run_" + row["status"]
        if plan.get("graph_steps") and not accepted:
            # One failed aggregate cannot establish which units actually ran.
            status, reason = "unresolved", "compound_" + reason
        outcomes[node].append(
            {
                "status": status,
                "reason": reason,
                "generation": 1,
                "step_id": node,
                "branch_id": plan["branch_id"],
                "run_id": row["run_id"],
                "receipt_sha256": sha,
                "accepted_record_id": accepted,
                "clinical_release_allowed": False,
            }
        )
    return outcomes


def completed_interim_actions(db, sid, state, aim_id, blocker):
    """Discharge action-specific blockers only with current, verified QC outputs."""
    completed = set()
    for node, plan, _, _, accepted, receipt in _terminal_runs(db, sid, state):
        step = state.nodes[node]
        if (
            not accepted
            or state.generations[node] != 1
            or step.branch_id in state.retired
            or (node, 1) in state.claim_stale
            or node in state.holds
            or plan["epistemic_purpose"] != "qc_diagnostic"
            or plan.get("aim_id") != aim_id
            or not any(
                p["basis_id"] == "answerability:" + blocker and p["sha256"] == blocker
                for p in plan.get("basis_uses", ())
            )
        ):
            continue
        # A compound receipt can contain outputs from several units.
        key = next(
            unit.get("step_key", "root") for name, unit in _units(plan) if name == node
        )
        for port, ref in receipt["outputs"].items():
            if (
                plan.get("graph_steps") or plan.get("sweep_spec")
            ) and not port.partition("-")[2].startswith(key + "."):
                continue
            try:
                _archive(db, sid, plan, receipt, ref["sha256"])
            except (OperationBlocked, ValueError, OSError):
                continue
            else:
                completed.add(
                    "diagnostic_flagging"
                    if step.operation_id == "matrix_audit"
                    else step.operation_id
                )
                break
    return completed
