"""Execute a declared probe against a sealed diagnostic, under the aim write fence."""

from devbench.analysis.falsification_probes import applicable_probes, execute_probe
from devbench.analysis.independent_critic import (
    DESIGN,
    RELEASE,
    CriticReviewHoldLifecycle,
)
from devbench.engine.benchmark_protocol import executable_digest
from devbench.engine.workflow_operations import OperationBlocked
from devbench.platform.plugin_jobs import canonical, digest
from devbench.platform.thesis_aims import current_probe_receipt, record_executed_probe

from .aim_evidence import _event, offline_review_scope, verify_descriptive_evidence
from .review_evidence import (
    design_evidence,
    frozen,
    primary_fit,
    primary_table,
    read_probe_payload,
)


def _postfit(db, sid, aim, version):
    return (
        db.execute(
            """SELECT 1 FROM scientific_records WHERE lineage_id=? AND
        json_extract(payload,'$.event')='epistemic_transition' AND
        json_extract(payload,'$.state.aim_id')=? AND
        json_extract(payload,'$.state.aim_version')=?
        AND json_extract(payload,'$.state.from')='E5'
        AND json_extract(payload,'$.state.to')='E3'""",
            (sid, aim, version),
        ).fetchone()
        is not None
    )


def bind_probe_phase(db, plan):
    sid, aid, version = plan["session_id"], plan.get("aim_id"), plan.get("aim_version")
    row = db.execute(
        "SELECT epistemic_state,inference_class FROM aim_epistemic_state WHERE "
        "lineage_id=? AND aim_id=? AND aim_version=? AND invalidated_by_basis "
        "IS NULL",
        (sid, aid, version),
    ).fetchone()
    if not row or plan["epistemic_purpose"] != "sensitivity_probe":
        raise OperationBlocked("epistemic_transition_guard_failed")
    post = _postfit(db, sid, aid, version)
    phase = "post_fit" if post else "pre_fit"
    if (post and row[0] != "E3") or (
        not post and row[0] not in ("E1", "E2", "E3", "E4")
    ):
        raise OperationBlocked("epistemic_transition_guard_failed")
    if not post and plan["probe_id"] not in applicable_probes(
        phase=phase, axis_b_class=row[1], assay=plan.get("review_assay", "")
    ):
        raise OperationBlocked("outcome_inspecting_probe_requires_frozen_fit")
    plan["probe_phase"] = phase
    if post:
        evidence = _event(
            db,
            sid,
            "epistemic_transition",
            {"aim_id": aid, "aim_version": version, "from": "E5", "to": "E3"},
        )["record"]["state"]["evidence"]
        if not any(
            dep["plan_sha256"] == evidence["plan_sha256"]
            for dep in plan.get("depends_on", ())
        ):
            raise OperationBlocked("probe_fit_binding_required")
        plan["probe_fit_sha256"] = evidence["receipt_sha256"]


def current_probes(db, sid, aid, version, phase, fit=None):
    if not db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='falsification_probes'"
    ).fetchone():
        return {}
    result = {}
    for row in db.execute(
        "SELECT receipt_sha256 FROM falsification_probes WHERE lineage_id=? AND "
        "aim_id=? AND aim_version=? AND phase=? AND fit_sha256 IS ? AND "
        "status='current' ORDER BY rowid",
        (sid, aid, version, phase, fit),
    ):
        record = current_probe_receipt(db, sid, row[0])
        ref = record["evidence"]
        verify_descriptive_evidence(db, sid, aid, version, ref)
        probe = record["result"]
        if probe["probe_id"] in result:
            raise OperationBlocked("ambiguous_probe_evidence")
        result[probe["probe_id"]] = {**probe, "receipt_sha256": row[0]}
    return result


def _postfit_inputs(ctx, db, plan, data):
    sid, aid, version = plan["session_id"], plan["aim_id"], plan["aim_version"]
    primary, fit = primary_fit(ctx, db, sid, aid, version)
    if plan["probe_fit_sha256"] != digest(fit):
        raise OperationBlocked("probe_fit_binding_required")
    spec = primary.get("probe_policy", {}).get(plan["probe_id"], {})
    if spec.get("executable_sha256") != executable_digest(plan) or digest(
        spec.get("parameters", {})
    ) != digest((plan.get("kernel") or plan["exploratory_code"]).get("parameters", {})):
        raise OperationBlocked("probe_preregistration_mismatch")
    from .registry_m4_spatial import NAMES

    name = (primary.get("kernel") or {}).get("kernel_id")
    if name in NAMES and plan["probe_id"] in {"FP-DEPTH", "FP-LODO"}:
        # Read the paired tracks from the accepted primary result.
        result = read_probe_payload(ctx, db, sid, fit["outputs"]["result"])
        if data.get("primary_result_sha256") != fit["outputs"]["result"]["sha256"]:
            raise OperationBlocked("probe_fit_binding_required")
        from devbench.analysis.falsification_probes import spatial_probe_inputs

        measurements = spatial_probe_inputs(result).get(plan["probe_id"])
        if measurements is None:
            raise OperationBlocked("probe_fit_binding_required")
        data.clear()
        data.update(measurements)
        return spec.get("policy", {}), digest(fit)
    _, rows = primary_table(ctx, db, fit)
    _, units = design_evidence(ctx, db, primary)
    if not units:
        raise OperationBlocked("unverified_biological_units")
    from .probe_measurements import postfit_data

    full = [{**r, "feature_id": r["hypothesis_id"]} for r in rows]
    measured = postfit_data(
        ctx, db, primary, fit, spec, plan["probe_id"], data, full, units
    )
    data.clear()
    data.update(measured)
    return spec.get("policy", {}), digest(fit)


def persist_hold(ctx, db, aid, gate, review, sid):
    lifecycle = CriticReviewHoldLifecycle(ctx.authority, sid)
    hold = lifecycle.open_critic_hold(
        aim_id=aid, gate=gate, review=review, connection=db
    )
    db.execute(
        "INSERT OR IGNORE INTO mcp_holds VALUES (?,?,'flagged',?)",
        (
            sid,
            hold,
            canonical(
                {
                    "kind": "scientific_review",
                    "aim_version": db.execute(
                        "SELECT version FROM mcp_aims WHERE session_id=? AND aim_id=?",
                        (sid, aid),
                    ).fetchone()[0],
                    "aim_id": aid,
                    "gate": gate,
                    "subject_sha256": review["subject_sha256"],
                }
            ).decode(),
        ),
    )


def assess_probe(ctx, db, lifecycle, aid, assessment):
    with offline_review_scope(ctx, lifecycle.lineage_id):
        return _assess_probe(ctx, db, lifecycle, aid, assessment)


def _assess_probe(ctx, db, lifecycle, aid, assessment):
    if set(assessment) != {"probe_id", "explanation_id", "evidence"}:
        raise ValueError(
            "Executable probes accept only a declared probe and accepted "
            "evidence reference"
        )
    sid = lifecycle.lineage_id
    aim = lifecycle._projection(db)[0].aims[aid]
    ref = assessment["evidence"]
    verify_descriptive_evidence(db, sid, aid, aim.version, ref)
    plan = frozen(db, sid, ref["step_id"].removeprefix("plugin-"), aid, aim.version)
    if (
        plan.get("probe_id") != assessment["probe_id"]
        or plan["epistemic_purpose"] != "sensitivity_probe"
    ):
        raise OperationBlocked("probe_preregistration_mismatch")
    phase = plan["probe_phase"]
    if (phase == "post_fit") != _postfit(db, sid, aid, aim.version):
        raise OperationBlocked("probe_phase_mismatch")
    output = db.execute(
        "SELECT artifact_id FROM mcp_artifacts WHERE session_id=? AND sha256=? "
        "AND producer_step_id IN (SELECT run_id FROM scientific_daemon_runs "
        "WHERE session_id=? AND plan_id=?) AND status='current'",
        (sid, ref["artifact_sha256"], sid, plan["plan_id"]),
    ).fetchone()
    if not output:
        raise OperationBlocked("probe_fit_binding_required")
    artifact = ctx.artifact(sid, output[0], ref["artifact_sha256"], db)
    data = read_probe_payload(ctx, db, sid, artifact["ref"])
    if phase == "pre_fit" and assessment["probe_id"] == "FP-COMP":
        _, units = design_evidence(ctx, db, plan)
        from .probe_measurements import retention

        checked = retention(ctx, db, plan)
        if not units or {(r["unit_id"], r["arm"]) for r in checked} != {
            (r["unit_id"], r["arm"]) for r in units
        }:
            raise OperationBlocked("probe_donor_roster_mismatch")
        data = {"retention": checked}
    policy, fit = (
        _postfit_inputs(ctx, db, plan, data)
        if phase == "post_fit"
        else (plan.get("probe_policy", {}), None)
    )
    if aim.definition.multiplicity:
        policy = {**policy, "fdr": aim.definition.multiplicity.fdr}
    result = execute_probe(
        assessment["probe_id"],
        phase=phase,
        axis_b_class=aim.definition.research_spec.inference_class
        if aim.definition.research_spec
        else "B_OPEN",
        data=data,
        policy=policy,
    )
    receipt = record_executed_probe(
        lifecycle,
        db,
        aim_id=aid,
        version=aim.version,
        explanation_id=assessment["explanation_id"],
        evidence=ref,
        result=result,
        actor="deterministic_verifier",
        fit_sha256=fit,
    )
    if result["hold_codes"]:
        persist_hold(
            ctx,
            db,
            aid,
            RELEASE if fit else DESIGN,
            {
                "status": "vetoed",
                "subject_sha256": receipt,
                "masked_packet_sha256": receipt,
                "assessments": [],
                "critic_origin": "deterministic_verifier",
                "veto_codes": result["hold_codes"],
            },
            sid,
        )
    return {"probe_receipt_sha256": receipt}
