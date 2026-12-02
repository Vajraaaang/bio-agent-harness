"""Bounded current investigation projection from one scientific WAL snapshot."""

from __future__ import annotations

import json

from devbench.engine.partition_authority import embargoed
from devbench.platform.plugin_jobs import digest

from .context import PUBLIC


def opaque_id(value):
    return "id-" + digest(value)[:32] if value is not None else None


def aims(db, sid, private=False, *, limit=40, offset=0):
    result = []
    for row in db.execute(
        "SELECT aim_id,version,status,body FROM mcp_aims WHERE session_id=? "
        "ORDER BY rowid DESC LIMIT ? OFFSET ?",
        (sid, limit, offset),
    ):
        if private:
            result.append({"aim_id": opaque_id(row["aim_id"]), "status": row["status"]})
        else:
            result.append(
                {
                    "aim_id": row["aim_id"],
                    "version": row["version"],
                    "status": row["status"],
                    "definition": json.loads(row["body"]),
                }
            )
    return result


def _probe_snapshot(ctx, db, sid, identity):
    from devbench.engine.scientific_authority import _row
    from devbench.platform.thesis_aims import (
        ThesisAimLifecycle,
        _Aim,
        _stale_explanation_evidence,
    )

    latest = db.execute(
        """SELECT * FROM scientific_records WHERE lineage_id=?
          AND kind='execution_event' AND record_id LIKE 'thesis-aim-%'
          AND json_extract(payload,'$.state.aim.definition.aim_id')=?
          ORDER BY revision DESC LIMIT 1""",
        (sid, identity),
    ).fetchone()
    if not latest:
        return {}
    aim = _Aim.model_validate(_row(latest)["record"]["state"]["aim"])
    if not aim.assessed_explanations:
        return {}
    context = ThesisAimLifecycle(ctx.authority.ledger, sid)._evidence_context(db)
    stale = _stale_explanation_evidence(aim, context)
    return {
        p.explanation_id: {
            "status": "stale_evidence" if p.explanation_id in stale else "assessed",
            "conclusion": None if p.explanation_id in stale else p.conclusion,
            "receipt_sha256": p.evidence.receipt_sha256,
        }
        for p in aim.assessed_explanations
    }


def epistemic_page(ctx, db, sid, revision, floor, items, private):
    result = []
    for item in items:
        if private:
            # Deliberately omit text, actual IDs, scopes, dependencies and gate packets.
            aim = {"aim_id": item["aim_id"], "status": item["status"]}
        else:
            row = db.execute(
                "SELECT * FROM aim_epistemic_state WHERE lineage_id=? AND aim_id=?",
                (sid, item["aim_id"]),
            ).fetchone()
            if not row:
                continue
            d = item["definition"]
            spec = d.get("research_spec", {})
            reviews = db.execute(
                """SELECT gate,status,critic_origin,subject_sha256 FROM critic_reviews
                    WHERE lineage_id=? AND aim_id=? AND aim_version=? ORDER BY
        updated_revision""",
                (sid, item["aim_id"], row["aim_version"]),
            )
            aim = {
                k: row[k]
                for k in (
                    "aim_id",
                    "inference_class",
                    "epistemic_state",
                    "claim_tier",
                    "l3_corroboration_basis",
                    "primary_branch_id",
                    "disposition",
                )
            }
            aim.update(
                version=row["aim_version"],
                kind=d["kind"],
                question=d["question"],
                estimand=d["estimand"],
                biological_unit=spec.get("biological_unit"),
                depends_on=d.get("depends_on", []),
                ai_critic_verified=bool(row["ai_critic_verified"]),
                multiplicity_family_id=(d.get("multiplicity") or {}).get("family_id"),
                stale_dependencies=[row["invalidated_by_basis"]]
                if row["invalidated_by_basis"]
                else [],
                critic_gates={r["gate"]: dict(r) for r in reviews},
                active_holds=[
                    r[0]
                    for r in db.execute(
                        """SELECT hold_id FROM mcp_holds WHERE session_id=?
                            AND json_extract(body,'$.aim_id')=? AND
        status='pending' ORDER BY rowid LIMIT 32""",
                        (sid, item["aim_id"]),
                    )
                ],
                sensitivity_branches=[
                    r[0]
                    for r in db.execute(
                        """SELECT branch_id FROM branch_registry
                            WHERE lineage_id=? AND aim_id=? AND
        branch_kind='sensitivity' AND status!='retired'
                            ORDER BY rowid LIMIT 64""",
                        (sid, item["aim_id"]),
                    )
                ],
            )
            aim["post_fit_probes"] = _probe_snapshot(ctx, db, sid, item["aim_id"])
            if row["epistemic_state"] in {"E2", "E3"} and d["kind"] == "exploratory":
                from devbench.engine.epistemic_graph import evaluate_stopping
                from devbench.platform.adaptive_workflow import AdaptiveWorkflow

                comparisons = AdaptiveWorkflow(
                    ctx.authority.ledger, sid
                )._rank_agreement(db, item["aim_id"], row["aim_version"])
                advisory = evaluate_stopping(
                    {
                        "epistemic_state": row["epistemic_state"],
                        "exploratory": True,
                        "iterations": comparisons,
                    }
                )
                if advisory:
                    aim["suggested_stop"] = advisory["suggested_stop"]
        result.append(
            {
                "format": "devbench.epistemic-aim-state/1",
                "session_id": sid,
                "lineage_id": sid,
                "revision": revision,
                "privacy_floor": floor,
                "clinical_release_allowed": False,
                "aim": aim,
            }
        )
    return result


def _artifacts(ctx, db, sid, private, limit):
    result = []
    for row in db.execute(
        "SELECT * FROM mcp_artifacts WHERE session_id=? ORDER BY rowid DESC LIMIT ?",
        (sid, limit),
    ):
        ref = json.loads(row["ref_json"])
        from .joint_multiplicity import seal_denied

        blocked = embargoed(db, ref["sha256"]) or seal_denied(db, ref["sha256"])
        visible = not private and not blocked
        if visible:
            ctx.check_source(db, sid, ref["sha256"])
        result.append(
            {
                "artifact": ref if visible else None,
                "opaque_artifact": None
                if visible
                else {k: ref[k] for k in ("artifact_id", "sha256")},
                "status": "embargoed" if blocked else row["status"],
                "producer_step_id": row["producer_step_id"],
            }
        )
    return result


def _plan_holds(ctx, db, sid, private, limit):
    from devbench.engine.workflow_operations import OperationBlocked

    from .approval import active_policy_digest, require_governance

    if (
        not limit
        or not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='mcp_frozen_plans'"
        ).fetchone()
    ):
        return []
    held = []
    rows = db.execute(
        "SELECT plan_json,plan_sha256 FROM mcp_frozen_plans p WHERE session_id=? "
        "AND NOT EXISTS (SELECT 1 FROM scientific_daemon_runs r WHERE "
        "r.session_id=p.session_id AND r.plan_id=p.plan_id) "
        "ORDER BY p.rowid DESC LIMIT ?",
        (sid, limit),
    )
    for raw, sha in rows:
        plan = json.loads(raw)
        try:
            require_governance(
                ctx.authority,
                plan,
                sha,
                private,
                offline_only=ctx.offline_only,
                policy_sha=active_policy_digest(
                    ctx.workspace, getattr(ctx.supervisor, "policy_sha256", None)
                ),
                gate1=plan["epistemic_purpose"] == "confirmatory",
                db=db,
            )
        except OperationBlocked as error:
            item = {"hold_id": opaque_id(plan["plan_id"]), "status": "pending"}
            if not private:
                item.update(plan_id=plan["plan_id"], reason=error.state)
            held.append(item)
    return held


def _package_state(db, sid):
    from devbench.engine.epistemic_graph import invalidation_record
    from devbench.engine.scientific_authority import _projection_event

    row = db.execute(
        """SELECT r.*,o.sha256 AS outbox_digest FROM scientific_records r
           JOIN scientific_outbox o USING(lineage_id,revision)
           WHERE r.lineage_id=?
             AND json_extract(r.payload,'$.event')='thesis_package_sealed'
           ORDER BY r.revision DESC LIMIT 1""",
        (sid,),
    ).fetchone()
    if row is None:
        return None
    sealed = _projection_event(row)["record"]["state"]
    stale = invalidation_record(
        db, sid, "artifact", "thesis-package-" + sealed["root_sha256"]
    )
    return {**sealed, "status": "claim_stale" if stale else "sealed"}


def list_investigation_state(ctx, args):
    sid = args["session_id"]

    def snapshot(db):
        state = ctx.session(sid, db)
        private = ctx.protected(sid, db=db)
        branches = []
        for row in db.execute(
            "SELECT branch_id,branch_kind,status,parent_branch_id,aim_id "
            "FROM branch_registry "
            "WHERE lineage_id=? AND (status!='retired' OR ?) "
            "ORDER BY rowid DESC LIMIT 64",
            (sid, args.get("include_retired_branches", False)),
        ):
            item = dict(row)
            if private:
                item = {
                    k: opaque_id(v) if k.endswith("_id") else v for k, v in item.items()
                }
            branches.append(item)
        runs = []
        for row in db.execute(
            "SELECT run_id,plan_id,status,error_text FROM scientific_daemon_runs "
            "WHERE session_id=? "
            "ORDER BY started_at DESC LIMIT ?",
            (sid, args.get("run_limit", 20)),
        ):
            item = {
                "run_id": row["run_id"],
                "plan_id": row["plan_id"],
                "status": row["status"],
            }
            if not private:
                plan = ctx.jobs.plan(sid, item["plan_id"])
                item["lane"] = plan.get("execution_lane", "tier1_curated")
                item["claim_tier"] = (
                    "L1_execution_verified" if item["status"] == "completed" else "none"
                )
                if item["status"] == "failed" and row["error_text"]:
                    item["error_code"] = str(row["error_text"])[:128]
            runs.append(item)
        holds = [
            dict(row)
            for row in db.execute(
                "SELECT hold_id,status FROM mcp_holds WHERE session_id=? "
                "AND status IN ('pending','flagged') "
                "ORDER BY rowid DESC LIMIT 32",
                (sid,),
            )
        ]
        if private:
            holds = [{**row, "hold_id": opaque_id(row["hold_id"])} for row in holds]
        holds.extend(_plan_holds(ctx, db, sid, private, 32 - len(holds)))
        classification = state["classification"]
        floor = (
            "private"
            if private and classification in PUBLIC | {"unclassified"}
            else classification
        )
        offset, limit = args.get("aim_offset", 0), args.get("aim_limit", 8)
        page = aims(db, sid, private, limit=limit + 1, offset=offset)
        more = len(page) > limit
        page = page[:limit]
        return {
            "session_id": sid,
            "revision": state["revision"],
            "epistemic_state": state["epistemic_state"],
            "data_classification": "private"
            if private and classification in PUBLIC
            else classification,
            "redacted": private,
            "aims": page,
            "epistemic_aim_states": epistemic_page(
                ctx, db, sid, state["revision"], floor, page, private
            ),
            "next_aim_offset": offset + len(page) if more else None,
            "branches": branches,
            "artifacts": _artifacts(
                ctx, db, sid, private, args.get("artifact_limit", 50)
            ),
            "runs": runs,
            "pending_holds": holds,
            "research_package": None if private else _package_state(db, sid),
            **ctx.handoff(sid, private),
        }

    return _bounded_state(
        ctx.authority.daemon_read(snapshot), args.get("aim_offset", 0)
    )


def _bounded_state(data, offset):
    from .schemas import PAYLOAD_BYTES
    from .server import _packet

    def oversized():
        return (
            len(
                _packet(data).model_dump_json(by_alias=True, exclude_none=True).encode()
            )
            > PAYLOAD_BYTES - 256
        )

    while len(data["aims"]) > 1 and oversized():
        data["aims"].pop()
        data["epistemic_aim_states"].pop()
        data["next_aim_offset"] = offset + len(data["aims"])
    if oversized():
        data["projection_truncated"] = True
        for a in data["aims"]:
            a.pop("definition", None)
        for row in data["artifacts"]:
            if row.get("artifact"):
                row["artifact"].pop("schema_preview", None)
        for section in ("artifacts", "runs", "branches", "pending_holds"):
            while data[section] and oversized():
                del data[section][len(data[section]) // 2 :]
    return data
