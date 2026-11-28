"""Consume verified evidence at daemon plan and publication boundaries."""

import json

from devbench.engine.epistemic_graph import transition_aim
from devbench.engine.workflow_operations import OperationBlocked
from devbench.platform.plugin_jobs import digest


def _bound_aim(db, plan):
    if not plan.get("aim_id"):
        return None
    row = db.execute(
        """SELECT a.*,m.body FROM aim_epistemic_state a
           JOIN mcp_aims m ON m.session_id=a.lineage_id AND m.aim_id=a.aim_id
           WHERE a.lineage_id=? AND a.aim_id=? AND a.aim_version=?""",
        (plan["session_id"], plan["aim_id"], plan["aim_version"]),
    ).fetchone()
    if not row or row["invalidated_by_basis"]:
        raise OperationBlocked("stale_revision_conflict")
    return row


def _inputs(db, plan):
    for binding in plan["input_bindings"].values():
        row = db.execute(
            """SELECT ref_json,detail_json FROM mcp_artifacts
               WHERE session_id=? AND artifact_id=? AND sha256=? AND
        status='current'""",
            (plan["session_id"], binding["artifact_id"], binding["sha256"]),
        ).fetchone()
        if row is None:
            raise OperationBlocked("input_scope_violation")
        yield json.loads(row[0]), json.loads(row[1])


def enter_confirmatory(authority, db, plan, sha):
    """Enter E5 after exact plan approval and Gate 1, before enqueue."""
    if plan["epistemic_purpose"] != "confirmatory" or not (row := _bound_aim(db, plan)):
        return
    from .approval import require_explicit_gate1

    require_explicit_gate1(db, plan, sha)
    definition = json.loads(row["body"])
    if definition["kind"] != "confirmatory":
        raise OperationBlocked("scientific_refusal")
    sid, aid, version = plan["session_id"], plan["aim_id"], plan["aim_version"]
    if row["epistemic_state"] == "E5":
        from devbench.engine.scientific_authority import _row

        prior = db.execute(
            """SELECT * FROM scientific_records WHERE lineage_id=?
              AND json_extract(payload,'$.event')='epistemic_transition'
              AND json_extract(payload,'$.state.aim_id')=?
              ORDER BY revision DESC LIMIT 1""",
            (sid, aid),
        ).fetchone()
        if (
            prior
            and _row(prior)["record"]["state"]["evidence"].get("plan_sha256") == sha
        ):
            return
        raise OperationBlocked("plan_identity_mismatch")
    inputs = list(_inputs(db, plan))
    matrices = [
        (ref, detail) for ref, detail in inputs if ref["kind"] == "expression_matrix"
    ]
    qc = {detail.get("qc_expression_sha256") for _, detail in inputs}
    family = definition.get("multiplicity") or {}
    family_ready = bool(family)
    if len(family.get("aim_ids", ())) > 1:
        from devbench.platform.thesis_aims import ThesisAimLifecycle
        from devbench.platform.thesis_joint_bh import ThesisJointBHRegistry

        retained = ThesisJointBHRegistry(
            ThesisAimLifecycle(authority.ledger, sid)
        ).read(family["family_id"], connection=db)
        family_ready = retained.plan.sha256() == family["hypotheses_sha256"]
    calibration = plan["runtime_pin"].get("calibration_status")
    transition_aim(
        db,
        sid,
        aid,
        version,
        "E5",
        {
            "plan_sha256": sha,
            "actor_approved": True,
            "private_approval_satisfied": True,
            "gate1_passed": True,
            "family_ready": family_ready,
            "calibrated": calibration == "calibrated_L2",
            "forensics_passed": bool(matrices)
            and all(
                (d.get("donor_forensics") or {}).get("status") == "passed"
                for _, d in matrices
            ),
            "count1_valid": bool(matrices)
            and all(d.get("count_1_verified") for _, d in matrices),
            "qc_outcome_blind": bool(matrices)
            and all(r["sha256"] in qc for r, _ in matrices),
            "probes_declared": bool(definition["competing_explanations"]),
            "no_open_holds": not db.execute(
                """SELECT 1 FROM mcp_holds WHERE session_id=?
                AND status IN ('pending','flagged') AND
        json_extract(body,'$.aim_id')=?""",
                (sid, aid),
            ).fetchone(),
        },
    )


def record_postfit(db, plan, receipt):
    if plan["epistemic_purpose"] != "confirmatory" or not (row := _bound_aim(db, plan)):
        return
    if (
        row["epistemic_state"] != "E5"
        or receipt["probability_bounds_status"] != "verified"
    ):
        raise OperationBlocked("epistemic_transition_guard_failed")
    definition = json.loads(row["body"])
    evaluation = definition.get("evaluation_sha256s", ())
    pins = {ref["sha256"] for ref, _ in _inputs(db, plan)}
    transition_aim(
        db,
        plan["session_id"],
        plan["aim_id"],
        row["aim_version"],
        "E3",
        {
            "plan_sha256": digest(plan),
            "receipt_sha256": digest(receipt),
            "verified_fit": True,
            "tested_universe_bound": bool(
                (definition.get("multiplicity") or {}).get("hypotheses_sha256")
            ),
            "anti_circularity_verified": bool(evaluation) and set(evaluation) <= pins,
        },
    )


def _family_summary(stream):
    import math

    import pyarrow.parquet as pq

    table = pq.ParquetFile(stream)
    count = 0
    minimum = 1.0
    for batch in table.iter_batches(columns=["p_value", "q_value"], batch_size=2048):
        for p, q in zip(*(v.to_pylist() for v in batch.columns), strict=True):
            if p is None and q is None:
                continue
            if p is None or q is None or not (math.isfinite(p) and 0 <= p <= q <= 1):
                raise OperationBlocked("scientific_refusal")
            count += 1
            minimum = min(minimum, q)
    return count, minimum


def _tested_family(ctx, db, lifecycle, outcome):
    """Summarize only the primary, aim-bound, verified fitted p/q family."""
    from devbench.engine.tier_a_executor import TierAExecutor

    flow = lifecycle.workflow
    executor = TierAExecutor(
        flow.ledger,
        allow_data_execution=True,
        mounted_image_id=ctx.plugin.mounted_image_id,
    )
    state = flow._state(db)
    verified = []
    for ref in outcome.evidence:
        node = state.nodes.get(ref.step_id)
        if not node or not node.primary:
            continue
        for port in node.outputs:
            artifact = flow._current_use(db, ref.step_id, port.name, "claim", None)
            if artifact.sha256 != ref.artifact_sha256:
                continue
            with executor.open_output(artifact) as stream:
                count, minimum = _family_summary(stream)
                if count:
                    verified.append((count, minimum))
    if len(verified) != 1:
        raise OperationBlocked("thesis_aim_primary_evidence_required")
    return verified[0]


def close_confirmatory(ctx, db, lifecycle, identity, request, disposition):
    from devbench.core._hashing import canonical_sha256
    from devbench.platform.thesis_aims import AimOutcome, _check_positive_evidence

    subject = lifecycle._projection(db)[0].aims[identity]
    panel = subject.review_panel
    outcome = AimOutcome.model_validate(request["outcome"])
    if (
        not panel
        or panel.subject.outcome_sha256
        != canonical_sha256(outcome.model_dump(mode="json"))
        or panel.public_state()["status"] != "passed"
    ):
        raise OperationBlocked("awaiting_review")
    sid = lifecycle.lineage_id
    current = db.execute(
        """SELECT status FROM critic_reviews WHERE lineage_id=?
            AND aim_id=? AND aim_version=? AND review_id=?""",
        (sid, identity, subject.version, panel.subject.sha256()),
    ).fetchone()
    if (
        not current
        or current[0] != "passed"
        or subject.definition.kind != "confirmatory"
    ):
        raise OperationBlocked("awaiting_review")
    _check_positive_evidence(subject, outcome.evidence, lifecycle._evidence_context(db))
    count, minimum = _tested_family(ctx, db, lifecycle, outcome)
    fdr = subject.definition.multiplicity.fdr
    if disposition == "supported_confirmatory" and minimum > fdr:
        raise OperationBlocked("scientific_refusal")
    declared = {p.explanation_id for p in subject.definition.competing_explanations}
    assessed = {p.explanation_id for p in subject.assessed_explanations}
    evidence = {
        "post_fit": True,
        "gate2_passed": True,
        "review_subject_sha256": panel.subject.sha256(),
        "probes_assessed": bool(declared) and declared <= assessed,
        "family_release_current": True,
        # Only verified primary numerical tables enter this closure.
        "figure_parity": all(
            lifecycle.workflow._state(db).nodes[r.step_id].outputs
            and all(
                p.artifact_kind != "figure"
                for p in lifecycle.workflow._state(db).nodes[r.step_id].outputs
            )
            for r in outcome.evidence
        ),
        "no_open_holds": not db.execute(
            """SELECT 1 FROM mcp_holds WHERE session_id=?
                  AND json_extract(body,'$.aim_id')=? AND status IN
        ('pending','flagged')""",
            (sid, identity),
        ).fetchone(),
        "disposition": disposition,
        "tested_hypotheses": count,
        "minimum_q": minimum,
        "fdr": fdr,
        "power_or_mde_note": request.get("power_or_mde_note"),
        "claim_tier": "L2_statistically_calibrated",
    }
    transition_aim(db, sid, identity, subject.version, "E6", evidence)
