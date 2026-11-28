"""Read-only receipt checks for descriptive evidence from frozen daemon plans."""

from __future__ import annotations

import json
import re
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path
from sqlite3 import Connection

from devbench.core._files import hash_bounded_file
from devbench.engine.scientific_authority import _projection_event, verify_frozen_plan
from devbench.engine.workflow_operations import OperationBlocked, OperationConflict
from devbench.platform.plugin_jobs import digest
from devbench.platform.thesis_aims import AimEvidence

from .approval import FORMAT, _current_basis
from .context import check_embargo, guarded_digest
from .receipts import _record_id

_OFFLINE_REVIEW: ContextVar[str | None] = ContextVar(
    "offline_review_lineage", default=None
)


@contextmanager
def offline_review_scope(ctx, sid):
    token = _OFFLINE_REVIEW.set(sid if ctx.offline_only else None)
    try:
        yield
    finally:
        _OFFLINE_REVIEW.reset(token)


def _blocked():
    return OperationBlocked("thesis_aim_daemon_evidence_unverified")


def _event(db, sid, name, state_fields):
    predicates = [
        "r.lineage_id=?",
        "r.kind='execution_event'",
        "json_extract(r.payload,'$.event')=?",
    ]
    values = [sid, name]
    for field, value in state_fields.items():
        predicates.append("json_extract(r.payload,?)=?")
        values.extend(["$.state." + field, value])
    row = db.execute(
        "SELECT r.*,o.sha256 AS outbox_digest FROM scientific_records r "
        "LEFT JOIN scientific_outbox o USING(lineage_id,revision) WHERE "
        + " AND ".join(predicates)
        + " ORDER BY r.revision DESC LIMIT 1",
        values,
    ).fetchone()
    if row is None:
        raise _blocked()
    return _projection_event(row)


def _frozen(db, sid, aim_id, version, plan_id, *, confirmatory=False):
    row = db.execute(
        "SELECT plan_json,plan_sha256 FROM mcp_frozen_plans "
        "WHERE session_id=? AND plan_id=?",
        (sid, plan_id),
    ).fetchone()
    if row is None:
        raise _blocked()
    plan = json.loads(row[0])
    verify_frozen_plan(plan, sid, plan_id, row[1])
    if (
        plan.get("format") != FORMAT
        or plan.get("aim_id") != aim_id
        or plan.get("aim_version") != version
        or plan["epistemic_purpose"]
        not in (
            {"confirmatory"}
            if confirmatory
            else {"exploratory", "qc_diagnostic", "sensitivity_probe"}
        )
    ):
        raise _blocked()
    _current_basis(db, plan)
    frozen = _event(
        db,
        sid,
        "mcp_plan_frozen",
        {"plan_id": plan_id, "plan_sha256": row[1], "branch_id": plan["branch_id"]},
    )
    approved = _event(
        db,
        sid,
        "thesis_aims",
        {"action": "approve", "aim.definition.aim_id": aim_id, "aim.version": version},
    )
    if (
        approved["revision"] >= frozen["revision"]
        or not approved["record"]["state"]["aim"]["approval"]
    ):
        raise _blocked()
    return plan, row[1], frozen["revision"]


def _sealed_receipt(db, sid, plan, plan_sha, evidence, frozen_revision):
    event = _event(
        db,
        sid,
        "mcp_terminal_receipt",
        {"receipt_sha256": evidence.receipt_sha256, "status": "completed"},
    )
    seal = event["record"]["state"]
    rid = seal["run_id"]
    if not re.fullmatch("[0-9a-f]{32}", rid) or event["record"][
        "record_id"
    ] != _record_id(rid, "completed"):
        raise _blocked()
    run = db.execute(
        """SELECT receipt_json FROM scientific_daemon_runs WHERE session_id=? AND
           run_id=? AND plan_id=? AND plan_sha256=? AND status='completed'
           AND cleanup_state='confirmed'""",
        (sid, rid, plan["plan_id"], plan_sha),
    ).fetchone()
    if run is None:
        raise _blocked()
    receipt = json.loads(run[0])
    identity = (
        sid,
        rid,
        plan["plan_id"],
        plan_sha,
        "completed",
        "L1_execution_verified",
    )
    if (
        tuple(
            receipt.get(k)
            for k in (
                "session_id",
                "run_id",
                "plan_id",
                "plan_sha256",
                "status",
                "claim_tier",
            )
        )
        != identity
        or digest(receipt) != evidence.receipt_sha256
        or receipt.get("clinical_release_allowed") is not False
        or receipt.get("replay_bundle_sha256") != seal["replay_bundle_sha256"]
    ):
        raise _blocked()
    accepted = _event(
        db,
        sid,
        "mcp_outputs_accepted",
        {"run_id": rid, "receipt_sha256": evidence.receipt_sha256},
    )
    if not frozen_revision < event["revision"] < accepted["revision"]:
        raise _blocked()
    return receipt


def _archive(db, sid, plan, receipt, sha):
    rid = receipt["run_id"]
    path = next(
        row[2] for row in db.execute("PRAGMA database_list") if row[1] == "main"
    )
    root = Path(path).parent.parent / "runs" / rid / "control-plane"
    if (
        hash_bounded_file(root / "manifest.json", 2**20)
        != receipt["replay_bundle_sha256"]
    ):
        raise _blocked()
    roots = [*plan["session_roots"], sha]
    check_embargo(db, roots)
    if guarded_digest(db, sid, roots):
        from .approval import _manual_grants

        if _OFFLINE_REVIEW.get() != sid or not _manual_grants(
            db, plan, digest(plan), private=True
        ):
            raise _blocked()
    for ref in receipt["outputs"].values():
        if ref["sha256"] != sha or ref["claim_tier"] != "L1_execution_verified":
            continue
        artifact = db.execute(
            """SELECT path,ref_json FROM mcp_artifacts WHERE session_id=? AND
               artifact_id=? AND sha256=? AND producer_step_id=?
               AND status='current'""",
            (sid, ref["artifact_id"], sha, rid),
        ).fetchone()
        if artifact is None or json.loads(artifact["ref_json"]) != ref:
            raise _blocked()
        archived = Path(artifact["path"])
        if (
            not archived.is_relative_to(root)
            or archived.resolve(strict=True) != archived
            or hash_bounded_file(archived, ref["size_bytes"]) != sha
        ):
            raise _blocked()
        return True
    raise _blocked()


def verify_descriptive_evidence(
    db: Connection, lineage: str, aim_id: str, version: int, ref: AimEvidence | dict
) -> bool:
    """Bind one cited output to the approved aim, frozen plan and sealed L1 receipt."""
    try:
        evidence = AimEvidence.model_validate(ref)
        match = re.fullmatch(r"plugin-([0-9a-f]{32})", evidence.step_id)
        if (
            not match
            or not evidence.artifact_sha256
            or not db.execute(
                "SELECT 1 FROM sqlite_master WHERE name='mcp_frozen_plans'"
            ).fetchone()
        ):
            raise _blocked()
        plan, sha, revision = _frozen(db, lineage, aim_id, version, match[1])
        receipt = _sealed_receipt(db, lineage, plan, sha, evidence, revision)
        return _archive(db, lineage, plan, receipt, evidence.artifact_sha256)
    except (ValueError, KeyError, TypeError, OSError, OperationConflict) as error:
        raise _blocked() from error


def verify_confirmatory_evidence(db, lineage, aim_id, version, ref):
    """Authenticate an exact post-fit primary, its preregistration and archive."""
    evidence = AimEvidence.model_validate(ref)
    match = re.fullmatch(r"plugin-([0-9a-f]{32})", evidence.step_id)
    if not match or not evidence.artifact_sha256:
        raise _blocked()
    plan, sha, revision = _frozen(
        db, lineage, aim_id, version, match[1], confirmatory=True
    )
    if plan["branch_kind"] != "primary" or plan["execution_lane"] != "tier1_curated":
        raise _blocked()
    if plan.get("joint_family_id"):
        evidence = _joint_source_evidence(db, lineage, plan, evidence)
    binding = {"aim_id": aim_id, "aim_version": version, "evidence.plan_sha256": sha}
    start = _event(db, lineage, "epistemic_transition", {**binding, "to": "E5"})
    end = _event(
        db,
        lineage,
        "epistemic_transition",
        {
            **binding,
            "from": "E5",
            "to": "E3",
            "evidence.receipt_sha256": evidence.receipt_sha256,
        },
    )
    if not revision < start["revision"] < end["revision"]:
        raise _blocked()
    receipt = _sealed_receipt(db, lineage, plan, sha, evidence, revision)
    if receipt["probability_bounds_status"] != "verified":
        raise _blocked()
    return _archive(db, lineage, plan, receipt, evidence.artifact_sha256)


def _joint_source_evidence(db, sid, plan, citation):
    from devbench.engine.epistemic_graph import invalidation_record
    from devbench.platform.thesis_joint_bh import read_joint_event
    from devbench.platform.thesis_joint_bh_release import _decode_release

    row = db.execute(
        """SELECT record_id FROM scientific_records WHERE lineage_id=?
        AND json_extract(payload,'$.event')='thesis_joint_bh_result'
        AND json_extract(payload,'$.state_sha256')=?""",
        (sid, citation.receipt_sha256),
    ).fetchone()
    if row is None:
        raise _blocked()
    event = read_joint_event(db, sid, row[0])
    release = _decode_release(event)
    aim = plan["aim_id"]
    stale = invalidation_record(db, sid, "joint_bh_family", release.family_id)
    if (
        release.family_id != plan["joint_family_id"]
        or aim not in release.outputs
        or release.outputs[aim].sha256 != citation.artifact_sha256
        or stale
        and stale["revision"] > event["revision"]
    ):
        raise _blocked()
    ref = release.outputs[aim]
    file = db.execute(
        "SELECT path,ref_json FROM mcp_artifacts WHERE session_id=? AND artifact_id=? "
        "AND sha256=? AND status='current'",
        (sid, ref.version_id, ref.sha256),
    ).fetchone()
    if (
        not file
        or hash_bounded_file(Path(file[0]), json.loads(file[1])["size_bytes"])
        != ref.sha256
    ):
        raise _blocked()
    source = next(s for s in release.sources if s.aim_id == aim)
    if source.step_id != citation.step_id:
        raise _blocked()
    return AimEvidence(
        step_id=source.step_id,
        receipt_sha256=source.receipt_sha256,
        artifact_sha256=source.artifact_sha256,
    )
