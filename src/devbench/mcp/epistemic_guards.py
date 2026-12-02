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


def require_current_design(authority, db, plan, offline_only):
    from .critic import DESIGN, blocking_holds, current_review, recheck_use

    decision = current_review(db, plan, DESIGN)
    if not decision or decision["review"]["status"] != "passed":
        raise OperationBlocked("outcome_blind_critic_required")
    sid, aid, version = plan["session_id"], plan["aim_id"], plan["aim_version"]
    recheck_use(authority, db, sid, aid, decision["review"], DESIGN, offline_only)
    if blocking_holds(authority, db, sid, aid, version, DESIGN):
        raise OperationBlocked("awaiting_review")
    return decision


def enter_confirmatory(authority, db, plan, sha, *, offline_only=False):
    """Enter E5 after exact plan approval and Gate 1, before enqueue."""
    if plan["epistemic_purpose"] != "confirmatory" or not (row := _bound_aim(db, plan)):
        return
    from .approval import require_explicit_gate1
    from .context import unverified_count_ancestry
    from .critic import DESIGN, blocking_holds

    require_explicit_gate1(db, plan, sha)
    definition = json.loads(row["body"])
    if definition["kind"] != "confirmatory":
        raise OperationBlocked("scientific_refusal")
    sid, aid, version = plan["session_id"], plan["aim_id"], plan["aim_version"]
    decision = require_current_design(authority, db, plan, offline_only)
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
    pre_fit = {}
    if row["epistemic_state"] == "E3":
        from types import SimpleNamespace

        from .aim_evidence import offline_review_scope
        from .probes import _postfit, current_probes

        if _postfit(db, sid, aid, version):
            raise OperationBlocked("epistemic_transition_guard_failed")
        with offline_review_scope(SimpleNamespace(offline_only=offline_only), sid):
            probes = current_probes(db, sid, aid, version, "pre_fit")
        pre_fit = {
            "verified_pre_fit_probes": bool(probes),
            "pre_fit_probe_receipt_sha256s": sorted(
                probe["receipt_sha256"] for probe in probes.values()
            ),
        }
    inputs = list(_inputs(db, plan))
    matrices = [
        (ref, detail) for ref, detail in inputs if ref["kind"] == "expression_matrix"
    ]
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
            **pre_fit,
            "actor_approved": True,
            "private_approval_satisfied": True,
            "gate1_passed": True,
            "subject_sha256": decision["review"]["subject_sha256"],
            "family_ready": family_ready,
            "calibrated": calibration == "calibrated_L2",
            "forensics_passed": bool(matrices)
            and all(
                (d.get("donor_forensics") or {}).get("status") == "passed"
                for _, d in matrices
            ),
            "count1_valid": bool(matrices)
            and all(
                d.get("count_1_verified")
                and not unverified_count_ancestry(db, r["sha256"])
                for r, d in matrices
            ),
            "qc_outcome_blind": decision["review"]["status"] == "passed",
            "probes_declared": bool(definition["competing_explanations"]),
            "no_open_holds": not blocking_holds(
                authority, db, sid, aid, version, DESIGN
            ),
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
    from .aim_evidence import offline_review_scope

    with offline_review_scope(ctx, lifecycle.lineage_id):
        return _close_confirmatory(ctx, db, lifecycle, identity, request, disposition)


def _close_confirmatory(ctx, db, lifecycle, identity, request, disposition):
    from devbench.core._hashing import canonical_sha256
    from devbench.platform.thesis_aims import AimOutcome, _check_positive_evidence

    subject = lifecycle._projection(db)[0].aims[identity]
    from .critic import RELEASE, current_review, prepare
    from .review_evidence import primary_fit, primary_table

    sid = lifecycle.lineage_id
    outcome = AimOutcome.model_validate(request["outcome"])
    plan, receipt = primary_fit(ctx, db, sid, identity, subject.version)
    current = current_review(
        db, plan, RELEASE, canonical_sha256(outcome.model_dump(mode="json"))
    )
    if not current or current["review"]["status"] != "passed":
        raise OperationBlocked("awaiting_review")
    # Re-open the archive, current probes and literature even when there was a prior
    # pass.
    from devbench.analysis.independent_critic import _inspect

    lookup = {
        "session_id": sid,
        "aim_id": identity,
        "gate": 2,
        "outcome": request["outcome"],
    }
    if current.get("corroboration_run_id"):
        lookup["corroboration_run_id"] = current["corroboration_run_id"]
    snapshot, _ = prepare(ctx, db, lookup)
    from .critic import blocking_holds, recheck_use

    recheck_use(
        ctx.authority, db, sid, identity, current["review"], RELEASE, ctx.offline_only
    )
    packet, failures = _inspect(RELEASE, snapshot["facts"])
    if (
        any(failures.values())
        or digest(packet) != current["review"]["masked_packet_sha256"]
    ):
        raise OperationBlocked("critic_review_subject_mismatch")
    _check_positive_evidence(subject, outcome.evidence, lifecycle._evidence_context(db))
    _, rows = primary_table(ctx, db, receipt)
    adjusted = [r["q_value"] for r in rows if r["q_value"] is not None]
    if not adjusted:
        raise OperationBlocked("thesis_aim_primary_evidence_required")
    count, minimum = len(adjusted), min(adjusted)
    fdr = subject.definition.multiplicity.fdr
    if disposition == "supported_confirmatory" and minimum > fdr:
        raise OperationBlocked("scientific_refusal")
    declared = {p.explanation_id for p in subject.definition.competing_explanations}
    assessed = {p.explanation_id for p in subject.assessed_explanations}
    evidence = {
        "post_fit": True,
        "gate2_passed": True,
        "review_subject_sha256": current["review"]["subject_sha256"],
        "probes_assessed": bool(declared) and declared <= assessed,
        "family_release_current": True,
        "figure_parity": True,
        "no_open_holds": not blocking_holds(
            ctx.authority, db, sid, identity, subject.version, RELEASE
        ),
        "disposition": disposition,
        "tested_hypotheses": count,
        "minimum_q": minimum,
        "fdr": fdr,
        "power_or_mde_note": request.get("power_or_mde_note"),
        "claim_tier": current["review"]["claim_tier"],
        "ai_critic_verified": current["review"]["ai_critic_verified"],
        "l3_corroboration_basis": "external_replication"
        if current["review"]["claim_tier"].startswith("L3")
        else "none",
    }
    transition_aim(db, sid, identity, subject.version, "E6", evidence)
