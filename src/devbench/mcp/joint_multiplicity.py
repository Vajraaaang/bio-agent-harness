"""Adapt frozen daemon kernel plans and accepted tables to the joint registry."""

from __future__ import annotations

import hashlib
import os
import re
import tempfile
from contextlib import contextmanager
from contextvars import ContextVar
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

from devbench.core._hashing import canonical_sha256
from devbench.core.joint_bh import (
    JOINT_BH_INPUT,
    JointBHMember,
    JointBHSpecification,
    adjust_joint_bh,
)
from devbench.engine.workflow_operations import OperationBlocked
from devbench.platform.adaptive_workflow_state import ArtifactVersion
from devbench.platform.plugin_jobs import digest
from devbench.platform.thesis_aims import ThesisAimLifecycle
from devbench.platform.thesis_joint_bh import ThesisJointBHRegistry, read_joint_event
from devbench.platform.thesis_joint_bh_release import (
    JointBHRelease,
    JointFitSource,
    _decode_release,
    _output_version,
    _project_joint_release,
)

from . import approval
from .context import store_artifact

_access: ContextVar[tuple[str, str] | None] = ContextVar(
    "joint_member_receipt", default=None
)


@contextmanager
def receipt_access(sid, rid):
    token = _access.set((sid, rid))
    try:
        yield
    finally:
        _access.reset(token)


def protected_member(record, sid):
    return bool(
        record["detail"].get("sealed_representation") == JOINT_BH_INPUT
        and _access.get() != (sid, record["producer_step_id"])
    )


def kernel_parameters_identity(plan):
    """Bind the native kernel, its inputs and design before a member runs."""
    return canonical_sha256(
        {
            key: plan.get(key)
            for key in ("session_id", "kernel", "input_bindings", "review_design")
        }
    )


def bind_plan(ctx, db, plan):
    aid = plan.get("aim_id")
    if not aid or plan["epistemic_purpose"] != "confirmatory":
        if "joint_specification" in plan:
            raise OperationBlocked("thesis_joint_bh_aim_scope_changed")
        return
    sid = plan["session_id"]
    life = ThesisAimLifecycle(ctx.authority.ledger, sid)
    aim = life._projection(db)[0].aims[aid]
    family = aim.definition.multiplicity
    if not family or len(family.aim_ids) == 1:
        if "joint_specification" in plan:
            raise OperationBlocked("thesis_joint_bh_aim_scope_changed")
        return
    retained = ThesisJointBHRegistry(life).read(family.family_id, connection=db)
    member = next(m for m in retained.plan.members if m.aim_id == aid)
    if not member.source_parameters_sha256 or not plan.get("joint_specification"):
        raise OperationBlocked("thesis_joint_bh_parameters_unbound")
    spec = JointBHSpecification.model_validate(plan["joint_specification"])
    if (
        member != JointBHMember.from_specification(aid, spec, step_id=member.step_id)
        or plan["runtime_pin"].get("calibration_status") != "calibrated_L2"
        or spec.operation_id != plan["kernel"]["kernel_id"]
        or spec.analysis_family not in plan["runtime_pin"]["capability_axes"]
        or aim.definition.research_spec is None
        or spec.analysis_family != aim.definition.research_spec.inference_class
        or spec.source_parameters_sha256 != kernel_parameters_identity(plan)
        or not re.fullmatch(r"plugin-[0-9a-f]{32}", member.step_id or "")
        or plan.get("graph_steps")
        or plan.get("sweep_spec")
        or retained.aim_versions[aid] != aim.version
    ):
        raise OperationBlocked("thesis_joint_bh_parameters_unbound")
    plan["plan_id"] = member.step_id.removeprefix("plugin-")
    plan["joint_family_id"] = family.family_id
    if db.execute(
        "SELECT 1 FROM mcp_frozen_plans WHERE session_id=? AND plan_id=?",
        (sid, plan["plan_id"]),
    ).fetchone():
        raise OperationBlocked("stale_revision_conflict")


def _member(ctx, db, sid, member, retained):
    from .aim_evidence import _event
    from .receipts import verified_receipt
    from .review_evidence import _primary_tables, design_evidence

    pid = member.step_id.removeprefix("plugin-")
    runs = db.execute(
        "SELECT run_id FROM scientific_daemon_runs WHERE session_id=? AND plan_id=? "
        "AND status='completed' AND cleanup_state='confirmed'",
        (sid, pid),
    ).fetchall()
    if len(runs) != 1:
        raise OperationBlocked("thesis_joint_bh_member_pending")
    rid = runs[0][0]
    plan = ctx.jobs.plan(sid, pid)
    spec = JointBHSpecification.model_validate(plan["joint_specification"])
    if (
        plan.get("joint_family_id") != retained.plan.family_id
        or plan.get("aim_version") != retained.aim_versions[member.aim_id]
        or plan.get("aim_id") != member.aim_id
        or spec.source_parameters_sha256 != kernel_parameters_identity(plan)
        or member
        != JointBHMember.from_specification(member.aim_id, spec, step_id=member.step_id)
    ):
        raise OperationBlocked("thesis_joint_bh_member_scope_changed")
    approval.require_governance(
        ctx.authority, plan, digest(plan), False, offline_only=ctx.offline_only, db=db
    )
    with receipt_access(sid, rid):
        receipt = verified_receipt(ctx, sid, rid, db)
        ref = receipt["outputs"][spec.output_port]
        artifact = ctx.artifact(sid, ref["artifact_id"], ref["sha256"], db)
        if (
            artifact["detail"].get("sealed_representation") != JOINT_BH_INPUT
            or artifact["detail"].get("permitted_uses") != []
        ):
            raise OperationBlocked("thesis_joint_bh_unsealed_member_output")
        if (
            artifact["detail"].get("exploratory_only") is not False
            or artifact["detail"].get("failed_ntc_calibration")
            or receipt["execution_lane"] != "tier1_curated"
            or plan.get("exploratory_only") is not False
            or receipt.get("probability_bounds_status") != "verified"
        ):
            raise OperationBlocked("thesis_joint_bh_member_ineligible")
        selected = list(
            _primary_tables(ctx, db, {**receipt, "outputs": {spec.output_port: ref}})
        )
    if len(selected) != 1:
        raise OperationBlocked("thesis_joint_bh_member_scope_changed")
    sha = digest(receipt)
    accepted = _event(
        db, sid, "mcp_outputs_accepted", {"run_id": rid, "receipt_sha256": sha}
    )
    source = JointFitSource(
        aim_id=member.aim_id,
        step_id=member.step_id,
        generation=1,
        attempt_id=rid,
        receipt_sha256=sha,
        artifact_sha256=ref["sha256"],
        accepted_record_id=accepted["record"]["record_id"],
    )
    design, units = design_evidence(ctx, db, plan)
    if not units or not design.get("design_identifiable"):
        raise OperationBlocked("thesis_joint_bh_unit_membership_unverified")
    return source, spec, selected[0][1], design["units_sha256"]


def pooled_table(rows, adjusted):
    projected = [
        {**row, "q_value": joint.q_value}
        for row, joint in zip(rows, adjusted, strict=True)
    ]
    sink = pa.BufferOutputStream()
    pq.write_table(pa.Table.from_pylist(projected), sink)
    return sink.getvalue().to_pybytes()


def release(ctx, db, life, family_id):
    """Re-read every source and publish every adjusted output in one transaction."""
    sid = life.lineage_id
    retained = ThesisJointBHRegistry(life).read(family_id, connection=db)
    fits = [_member(ctx, db, sid, m, retained) for m in retained.plan.members]
    specs = {s.aim_id: spec for s, spec, _, _ in fits}
    measurements = {
        s.aim_id: [(r["hypothesis_id"], r["p_value"]) for r in rows]
        for s, _, rows, _ in fits
    }
    adjusted = adjust_joint_bh(
        retained.plan, specifications=specs, measurements=measurements
    )
    sources = tuple(s for s, _, _, _ in fits)
    binding = {
        "format": "devbench.thesis-joint-bh-release/2",
        "lineage_id": sid,
        "plan_sha256": retained.plan.sha256(),
        "sources": [s.model_dump(mode="json") for s in sources],
    }
    sha = canonical_sha256(binding)
    key = "thesis-joint-bh-result-" + sha
    if row := read_joint_event(db, sid, key):
        prior = _decode_release(row)
        for artifact in prior.outputs.values():
            _verified_output_ref(ctx, db, prior, artifact)
        return prior
    folder = ctx.workspace / "joint-releases" / sid / sha
    if folder.resolve() != folder:
        raise OperationBlocked("input_scope_violation")
    folder.mkdir(parents=True, exist_ok=True, mode=0o700)
    outputs = {}
    parents = [s.artifact_sha256 for s in sources]
    for i, (src, spec, rows, units_sha) in enumerate(fits):
        data = pooled_table(rows, adjusted[src.aim_id])
        identity = hashlib.sha256(data).hexdigest()
        path = folder / identity
        if path.exists():
            from devbench.core._files import hash_bounded_file

            if hash_bounded_file(path, len(data)) != identity:
                raise OperationBlocked("plan_identity_mismatch")
        else:
            with tempfile.NamedTemporaryFile(dir=folder, delete=False) as stage:
                stage.write(data)
            os.replace(stage.name, path)
        aid = _output_version(sha, i)
        out = {
            "artifact_id": aid,
            "kind": "table",
            "sha256": identity,
            "size_bytes": len(data),
            "format": "parquet",
            "representation_class": "derived_summary",
            "claim_tier": "L1_execution_verified",
        }
        classification = ctx.session(sid, db)["classification"]
        ctx._enroll_source(db, sid, out, classification, parents=parents)
        store_artifact(
            db,
            sid,
            out,
            path,
            classification,
            {
                "parent_sha256s": parents,
                "source_sha256": identity,
                "joint_release": sha,
                "output_port": spec.output_port,
            },
            src.attempt_id,
        )
        outputs[src.aim_id] = ArtifactVersion(
            version_id=aid,
            sha256=identity,
            kind="table",
            representation="parquet",
            biological_unit=life._projection(db)[0]
            .aims[src.aim_id]
            .definition.research_spec.biological_unit,
            unit_membership_sha256=units_sha,
            permitted_uses=("checked_observation", "admitted_research_inference"),
        )
    result = JointBHRelease(
        **{**binding, "sources": sources},
        plan=retained.plan,
        family_id=family_id,
        publication_sha256=sha,
        fdr=retained.plan.fdr,
        attempted_hypotheses=sum(m.feature_count for m in retained.plan.members),
        outputs=outputs,
    )
    execution = ctx.authority._load_state(db, sid)
    if execution is not None:
        ctx.authority._active(db, sid, execution)
    doc = result.model_dump(mode="json")
    ctx.authority._append_execution_record(
        db,
        sid,
        {
            "kind": "execution_event",
            "event": "thesis_joint_bh_result",
            "record_id": key,
            "state": doc,
            "state_sha256": canonical_sha256(doc),
        },
    )
    _project_joint_release(db, result)
    return result


def published(ctx, db, sid, family_id):
    life = ThesisAimLifecycle(ctx.authority.ledger, sid)
    frozen = ThesisJointBHRegistry(life).read(family_id, connection=db)
    row = db.execute(
        """SELECT record_id FROM scientific_records WHERE lineage_id=?
        AND json_extract(payload,'$.event')='thesis_joint_bh_result'
        AND json_extract(payload,'$.state.family_id')=?
        ORDER BY revision DESC LIMIT 1""",
        (sid, family_id),
    ).fetchone()
    if row is None:
        raise OperationBlocked("thesis_joint_bh_member_unpublished")
    result = _decode_release(read_joint_event(db, sid, row[0]))
    if result.plan_sha256 != frozen.plan.sha256():
        raise OperationBlocked("thesis_joint_bh_release_invalidated")
    return result


def pooled_ref(ctx, db, plan, receipt):
    sid = plan["session_id"]
    result = published(ctx, db, sid, plan["joint_family_id"])
    source = next(s for s in result.sources if s.aim_id == plan["aim_id"])
    if (
        source.receipt_sha256 != digest(receipt)
        or source.attempt_id != receipt["run_id"]
    ):
        raise OperationBlocked("thesis_joint_bh_member_receipt_changed")
    artifact = result.outputs[source.aim_id]
    return _verified_output_ref(ctx, db, result, artifact), result.receipt_sha256()


def _verified_output_ref(ctx, db, release, artifact):
    from devbench.core._files import hash_bounded_file

    item = ctx.artifact(release.lineage_id, artifact.version_id, artifact.sha256, db)
    path = Path(item["path"])
    expected_path = (
        ctx.workspace
        / "joint-releases"
        / release.lineage_id
        / release.publication_sha256
        / artifact.sha256
    )
    if (
        path != expected_path
        or path != path.resolve()
        or hash_bounded_file(path, item["ref"]["size_bytes"]) != artifact.sha256
    ):
        raise OperationBlocked("thesis_joint_bh_release_invalidated")
    return item["ref"]


def seal_denied(db, sha):
    rows = db.execute(
        """SELECT session_id,producer_step_id FROM mcp_artifacts WHERE sha256=?
           AND json_extract(detail_json,'$.sealed_representation')=?""",
        (sha, JOINT_BH_INPUT),
    )
    owners = {tuple(r) for r in rows}
    return bool(owners) and _access.get() not in owners
