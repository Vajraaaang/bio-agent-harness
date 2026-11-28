"""Authenticate the independent gate decision against the current scientific subject."""

import json

from devbench.analysis.falsification_probes import applicable_probes
from devbench.analysis.independent_critic import (
    AI,
    DESIGN,
    HUMAN,
    RELEASE,
    VERIFIER,
    has_human_panel,
    host_challenger,
    host_panel,
    run_critic,
)
from devbench.engine.benchmark_protocol import executable_digest
from devbench.engine.epistemic_graph import add_edge
from devbench.engine.scientific_authority import _lookup, _row
from devbench.engine.workflow_operations import OperationBlocked
from devbench.platform.adaptive_workflow import benchmark_protocol_frozen
from devbench.platform.plugin_jobs import canonical, digest
from devbench.platform.thesis_aims import AimOutcome, ThesisAimLifecycle

from . import approval
from .context import roots_query
from .epistemic_guards import _inputs
from .probes import current_probes, persist_hold
from .review_evidence import (
    design_evidence,
    figures,
    frozen,
    primary_fit,
    primary_table,
)


def _selection(db, plan, unit_sha):
    branch = db.execute(
        "SELECT evidence_sha256,status FROM branch_registry WHERE lineage_id=? "
        "AND branch_id=?",
        (plan["session_id"], plan["branch_id"]),
    ).fetchone()
    frozen_comparison = benchmark_protocol_frozen(
        db, plan["session_id"], plan["aim_id"], plan["aim_version"]
    )
    if not branch or branch["status"] != "promoted":
        return None, not frozen_comparison
    row = db.execute(
        "SELECT * FROM scientific_records WHERE lineage_id=? AND sha256=?",
        (plan["session_id"], branch[0]),
    ).fetchone()
    if not row:
        if frozen_comparison:
            return None, False
        prior = db.execute(
            """SELECT * FROM scientific_records WHERE lineage_id=?
            AND json_extract(payload,'$.event')='thesis_aims'
            AND json_extract(payload,'$.state.action')='revise'
            AND json_extract(payload,'$.state.aim.definition.aim_id')=?
            AND json_extract(payload,'$.state.aim.version')=?
            AND json_extract(payload,'$.state.evidence_sha256')=?""",
            (plan["session_id"], plan["aim_id"], plan["aim_version"], branch[0]),
        ).fetchone()
        return None, bool(prior and _row(prior)["record"]["state"].get("actor"))
    event = _row(row)["record"]
    if event["event"] != "benchmark_protocol_receipt":
        return None, False
    state = event["state"]
    passed = (
        state["aim_id"] == plan["aim_id"]
        and state["aim_version"] == plan["aim_version"]
        and state["selected_branch"] == plan["branch_id"]
        and state["baseline_comparison_passed"] is True
        and state["selected_executable_sha256"] == executable_digest(plan)
        and state["selected_parameters"]
        == (plan.get("kernel") or plan["exploratory_code"]).get("parameters", {})
        and state["target_units_sha256"] == unit_sha
        and state["selected_target_inputs"]
        == {k: v["sha256"] for k, v in plan["input_bindings"].items()}
    )
    return (row["sha256"] if passed else None), passed


def _verified_matrices(db, sid, inputs):
    matrices = [(r, d) for r, d in inputs if r["kind"] == "expression_matrix"]
    fors = [d.get("donor_forensics") or {} for _, d in matrices]
    provenance = bool(matrices) and all(
        d.get("count_1_verified") is True for _, d in matrices
    )
    for ref, _ in matrices:
        for row in roots_query(
            db, None, [ref["sha256"]], "SELECT sha256 FROM ancestry"
        ):
            if db.execute(
                "SELECT 1 FROM mcp_noncount_roots WHERE sha256=?", (row[0],)
            ).fetchone():
                provenance = False
            parents = db.execute(
                "SELECT ref_json,detail_json FROM mcp_artifacts WHERE "
                "session_id=? AND sha256=?",
                (sid, row[0]),
            ).fetchall()
            if not parents or any(
                json.loads(p[0])["kind"] == "expression_matrix"
                and not json.loads(p[1]).get("count_1_verified")
                for p in parents
            ):
                provenance = False
    return matrices, fors, provenance


def _bound_nb_split(db, plan):
    if (
        plan.get("execution_lane") != "tier1_curated"
        or (plan.get("kernel") or {}).get("kernel_id") != "scrna_nb_countsplit"
        or plan.get("graph_steps")
        or plan.get("sweep_spec")
    ):
        return False
    dispersion = plan["input_bindings"].get("split_dispersion") or {}
    return (
        db.execute(
            """SELECT 1 FROM mcp_artifacts WHERE session_id=? AND artifact_id=?
           AND sha256=? AND status='current' AND
           json_extract(ref_json,'$.representation_class')='reference_only'""",
            (
                plan["session_id"],
                dispersion.get("artifact_id"),
                dispersion.get("sha256"),
            ),
        ).fetchone()
        is not None
    )


def _verified_nb_inference_counts(db, plan):
    from devbench.engine.scientific_authority import verify_frozen_plan
    from devbench.engine.workflow_operations import OperationConflict

    from .aim_evidence import _archive, _event
    from .daemon_graph_state import _seal

    sid = plan["session_id"]
    bound = plan["input_bindings"].get("expression") or {}
    run = db.execute(
        """SELECT r.*, p.plan_json, a.ref_json FROM mcp_artifacts a
           JOIN scientific_daemon_runs r ON r.session_id=a.session_id
             AND r.run_id=a.producer_step_id
           JOIN mcp_frozen_plans p ON p.session_id=r.session_id AND p.plan_id=r.plan_id
             AND p.plan_sha256=r.plan_sha256
           WHERE a.session_id=? AND a.artifact_id=? AND a.sha256=?
             AND a.status='current' AND r.status='completed'
             AND r.cleanup_state='confirmed'""",
        (sid, bound.get("artifact_id"), bound.get("sha256")),
    ).fetchone()
    if run is None:
        return False
    try:
        producer = json.loads(run["plan_json"])
        verify_frozen_plan(producer, sid, run["plan_id"], run["plan_sha256"])
        if not _bound_nb_split(db, producer):
            return False
        approval._current_basis(db, producer)
        freeze = _event(
            db,
            sid,
            "mcp_plan_frozen",
            {
                "plan_id": run["plan_id"],
                "plan_sha256": run["plan_sha256"],
                "branch_id": producer["branch_id"],
            },
        )
        _, _, receipt = _seal(db, sid, run, producer, freeze["revision"])
        output = receipt["outputs"].get("inference_counts")
        return bool(
            output
            and output.get("kind") == "expression_matrix"
            and output.get("format") == "h5ad"
            and output == json.loads(run["ref_json"])
            and output["artifact_id"] == bound["artifact_id"]
            and output["sha256"] == bound["sha256"]
            and receipt["execution_lane"] == "tier1_curated"
            and _archive(db, sid, producer, receipt, bound["sha256"])
        )
    except (OperationBlocked, OperationConflict, ValueError, OSError, KeyError):
        return False


def _markers(db, plan, inputs):
    policy = plan.get("marker_policy")
    reps = {r["representation_class"] for r, _ in inputs}
    unexpected = reps & {"integrated_latent_or_graph", "ambient_adjusted_counts"}
    if unexpected:
        return "unsplit"
    kernel = (plan.get("kernel") or {}).get("kernel_id", "")
    if policy in {"unsplit", "naive_poisson_thinning"}:
        return policy
    if policy == "prior_free_nb_split":
        if _bound_nb_split(db, plan) or _verified_nb_inference_counts(db, plan):
            return policy
        return "unverified"
    if policy in {"ClusterDE", "CADET"}:
        return (
            policy
            if kernel.casefold() in {"scrna_clusterde", "scrna_cadet"}
            and policy.casefold() in kernel
            else "unverified"
        )
    return (
        "not_cluster_markers"
        if policy == "not_cluster_markers" and "marker" not in kernel
        else "unverified"
    )


def _actors(db, lifecycle, aim_id, projection):
    sid = lifecycle.lineage_id
    authors = {
        r["actor"]
        for r in projection.history
        if r["aim_id"] == aim_id
        and r.get("actor")
        and r["action"] in ("propose", "revise", "approve")
    }
    for row in db.execute(
        """SELECT plan_id,plan_json FROM mcp_frozen_plans WHERE session_id=?
           AND json_extract(plan_json,'$.aim_id')=?""",
        (sid, aim_id),
    ):
        authors.add(json.loads(row[1]).get("author_id", "mcp-scientist"))
        authors.update(
            r[0]
            for r in db.execute(
                "SELECT actor_id FROM scientific_plan_approvals WHERE "
                "session_id=? AND plan_id=?",
                (sid, row[0]),
            )
        )
    adaptive = lifecycle.workflow._state(db)
    for item in adaptive.dispatches.values():
        env = item["envelope"]
        if env["step"].get("aim_id") == aim_id:
            authors.add(env["actor"])
    return authors


def _alternatives(db, sid, aid, version):
    row = db.execute(
        """SELECT * FROM scientific_records WHERE lineage_id=? AND
        json_extract(payload,'$.event')='benchmark_protocol_frozen' AND
        json_extract(payload,'$.state.aim_id')=? AND
        json_extract(payload,'$.state.aim_version')=?
        ORDER BY revision DESC LIMIT 1""",
        (sid, aid, version),
    ).fetchone()
    if not row:
        return []
    return [
        c["method_id"] for c in _row(row)["record"]["state"]["protocol"]["candidates"]
    ]


def _matching_qc(db, plan, pre, matrices):
    from devbench.platform.thesis_aims import current_probe_receipt

    result = pre.get("FP-COMP", {})
    if result.get("conclusion") != "weakened":
        return False
    sid, aid, version = plan["session_id"], plan["aim_id"], plan["aim_version"]
    probe = current_probe_receipt(db, sid, result["receipt_sha256"])
    diagnostic = frozen(
        db, sid, probe["evidence"]["step_id"].removeprefix("plugin-"), aid, version
    )
    measured = {
        r["sha256"]
        for r, _ in _inputs(db, diagnostic)
        if r["kind"] == "expression_matrix"
    }
    return measured == {r["sha256"] for r, _ in matrices} and diagnostic.get(
        "review_design"
    ) == plan.get("review_design")


def _scope(ctx, db, plan, aim):
    inputs = list(_inputs(db, plan))
    matrices, fors, counts = _verified_matrices(db, plan["session_id"], inputs)
    design, units = design_evidence(ctx, db, plan)
    from .review_evidence import matrix_units

    audited, depth_ratio = matrix_units(ctx, db, plan, matrices)
    imbalance = depth_ratio is not None and depth_ratio > 2
    a1 = bool(fors) and all(f.get("status") == "passed" for f in fors)
    spec = aim.definition.research_spec
    axis = spec.inference_class if spec else "B_OPEN"
    sid, aid, v = plan["session_id"], plan["aim_id"], plan["aim_version"]
    from .review_evidence import admitted_design, cohort_assay

    assay = cohort_assay(plan, matrices) or ""

    pre = current_probes(db, sid, aid, v, "pre_fit")
    select_sha, baseline = _selection(db, plan, design.get("units_sha256"))
    declared = {p.explanation_id for p in aim.definition.competing_explanations}
    required = applicable_probes(
        phase="post_fit", axis_b_class=axis, assay=assay, depth_imbalance=imbalance
    )
    planned = plan.get("probe_policy", {})
    primary_admitted = (
        plan["epistemic_purpose"] == "confirmatory"
        and plan["branch_kind"] == "primary"
        and plan["execution_lane"] == "tier1_curated"
        and axis in plan["runtime_pin"].get("capability_axes", ())
        and plan["runtime_pin"].get("calibration_status") == "calibrated_L2"
    )
    fact = {
        "scientific_design": {
            "estimand": aim.definition.estimand,
            "biological_unit": spec.biological_unit if spec else "unknown",
            "contrast": (plan.get("review_design") or {}).get("contrast") or {},
            "unit_counts": {
                arm: len({u["unit_id"] for u in units if u["arm"] == arm})
                for arm in {r["arm"] for r in units}
            },
            "method": (plan.get("kernel") or {}).get("kernel_id", "unknown"),
            "alternatives": _alternatives(db, sid, aid, v),
            "probe_plan": sorted(required),
            "fdr": aim.definition.multiplicity.fdr
            if aim.definition.multiplicity
            else None,
            "adjustment": aim.definition.multiplicity.adjustment
            if aim.definition.multiplicity
            else None,
            "covariates": (plan.get("review_design") or {}).get("batch_columns", []),
        },
        "a1_verified": a1,
        "depth_imbalance": imbalance,
        "count1_verified": counts,
        "independent_units": bool(
            spec
            and spec.unit_independence_status == "observed"
            and units
            and audited == {(r["unit_id"], r["arm"]) for r in units}
            and design["design_identifiable"]
            and admitted_design(plan, units)
        ),
        "representation_admitted": primary_admitted
        and bool(matrices)
        and counts
        and not any(
            r["representation_class"]
            in {"integrated_latent_or_graph", "ambient_adjusted_counts"}
            for r, _ in inputs
        ),
        "classical_baseline_verified": baseline,
        "outcome_blind_qc": _matching_qc(db, plan, pre, matrices),
        "probe_plan_frozen": bool(
            assay
            and declared
            and all(
                isinstance(planned.get(k), dict) and planned[k].get("executable_sha256")
                for k in required
            )
        ),
        "multiplicity_frozen": bool(aim.definition.multiplicity),
        "actor_approval_verified": bool(
            aim.approval
            and approval._manual_grants(
                db, plan, digest(plan), private=approval.protected_scope(db, plan)
            )
        ),
        "marker_policy": _markers(db, plan, inputs),
        "analysis_family": axis,
        "assay": assay,
        "evidence_roots": sorted(
            {
                digest(plan),
                *(r["sha256"] for r, _ in inputs),
                *(v["receipt_sha256"] for v in pre.values()),
            }
        ),
        **design,
    }
    return fact, select_sha


def _literature(db, sid, receipt):
    flags = []
    if db.execute(
        "SELECT 1 FROM sqlite_master WHERE name='mcp_literature_snapshots'"
    ).fetchone():
        for sha, raw in db.execute(
            "SELECT sha256,payload FROM mcp_literature_snapshots WHERE "
            "session_id=? AND "
            "json_extract(payload,'$.evidence_binding.run_id')=?",
            (sid, receipt["run_id"]),
        ):
            doc = json.loads(raw)
            if digest(doc) != sha or doc["evidence_binding"][
                "receipt_sha256"
            ] != digest(receipt):
                raise OperationBlocked("plan_identity_mismatch")
            flags.extend(r.get("retraction_status", "unknown") for r in doc["records"])
    codes = receipt.get("limitations", []) + receipt["critic_audit"]["findings"]
    flags.extend(
        {
            "literature_corpus_source_retracted": "retracted",
            "literature_corpus_correction_requires_review": "correction_unreviewed",
        }[code]
        for code in codes
        if code
        in {
            "literature_corpus_source_retracted",
            "literature_corpus_correction_requires_review",
        }
    )
    return [
        {
            "not_flagged": "current",
            "not_retracted": "current",
            "corrected": "correction_unreviewed",
        }.get(v, v)
        for v in flags
    ]


def _release(ctx, db, plan, receipt, outcome, aim, facts):
    table, rows = primary_table(ctx, db, receipt)
    ref = {
        "step_id": "plugin-" + plan["plan_id"],
        "receipt_sha256": digest(receipt),
        "artifact_sha256": table["sha256"],
    }
    if not outcome or [r.model_dump(mode="json") for r in outcome.evidence] != [ref]:
        raise OperationBlocked("thesis_aim_primary_evidence_required")
    probes = current_probes(
        db, plan["session_id"], plan["aim_id"], aim.version, "post_fit", digest(receipt)
    )
    facts.update(
        claim_status=outcome.status,
        rows=rows,
        tested_universe=[r["hypothesis_id"] for r in rows],
        tested_universe_sha256=aim.definition.multiplicity.hypotheses_sha256
        if aim.definition.multiplicity
        else None,
        figure_pairs=figures(ctx, db, receipt, table),
        probes=probes,
        required_probes=list(plan["probe_policy"]),
        literature_statuses=_literature(db, plan["session_id"], receipt),
        claim_text=outcome.rationale + " " + outcome.uncertainty,
    )
    facts["evidence_roots"] = sorted(
        {
            *facts["evidence_roots"],
            digest(receipt),
            digest(outcome.model_dump(mode="json")),
            *(v["receipt_sha256"] for v in probes.values()),
        }
    )
    return ref


def prepare(ctx, db, args):
    sid, aid = args["session_id"], args["aim_id"]
    lifecycle = ThesisAimLifecycle(ctx.authority.ledger, sid)
    projection = lifecycle._projection(db)[0]
    aim = projection.aims.get(aid)
    if not aim or aim.invalidated_by or aim.outcome:
        raise OperationBlocked("stale_revision_conflict")
    gate = DESIGN if args.get("gate", 1) == 1 else RELEASE
    origin = args.get("critic_origin", VERIFIER)
    outcome = None
    receipt = None
    if gate == RELEASE:
        plan, receipt = primary_fit(ctx, db, sid, aid, aim.version)
        outcome = AimOutcome.model_validate(args["outcome"])
        if args.get("plan_id", plan["plan_id"]) != plan["plan_id"]:
            raise OperationBlocked("plan_identity_mismatch")
    else:
        plan = frozen(db, sid, args["plan_id"], aid, aim.version)
        if db.execute(
            "SELECT 1 FROM scientific_daemon_runs WHERE session_id=? AND "
            "plan_id=? AND dispatched_at IS NOT NULL",
            (sid, plan["plan_id"]),
        ).fetchone():
            raise OperationBlocked("critic_review_requires_outcome_blind_design")
    facts, selection = _scope(ctx, db, plan, aim)
    facts["unresolved_scientific_holds"] = blocking_holds(
        ctx.authority, db, sid, aid, aim.version, gate, mechanical=False
    )
    if receipt:
        if not db.execute(
            """SELECT 1 FROM mcp_artifacts WHERE session_id=? AND
                json_extract(ref_json,'$.representation_class')='raw_reads_or_droplets'
                AND status='current'""",
            (sid,),
        ).fetchone():
            facts["unavailable_probe_inputs"] = {
                "FP-AMBIENT": "missing_raw_droplet_matrix"
            }
        _release(ctx, db, plan, receipt, outcome, aim, facts)
        if args.get("corroboration_run_id"):
            facts.update(
                _corroboration(ctx, db, plan, args["corroboration_run_id"], receipt)
            )
    classification = ctx.session(sid, db)["classification"]
    if ctx.protected(sid, db=db) and classification in approval.PUBLIC:
        classification = "private"
    return {
        "gate": gate,
        "critic_origin": origin,
        "aim_id": aid,
        "aim_version": aim.version,
        "aim_sha256": digest(aim.definition.model_dump(mode="json")),
        "contributors": _actors(db, lifecycle, aid, projection),
        "facts": facts,
        "classification": classification,
        "offline_only": ctx.offline_only,
    }, {
        "plan_id": plan["plan_id"],
        "plan_sha256": digest(plan),
        "aim_version": aim.version,
        "aim_id": aid,
        "corroboration_run_id": args.get("corroboration_run_id"),
        "fit_sha256": digest(receipt) if receipt else None,
        "selection_receipt_sha256": selection,
        "outcome_sha256": digest(outcome.model_dump(mode="json")) if outcome else None,
    }


def _corroboration(ctx, db, plan, rid, receipt):
    from .receipts import verified_receipt

    peer = verified_receipt(ctx, plan["session_id"], rid, db, local_offline=True)
    other = ctx.jobs.plan(plan["session_id"], peer["plan_id"])
    _, other_receipt = primary_fit(
        ctx, db, plan["session_id"], other["aim_id"], other["aim_version"]
    )
    if digest(peer) != digest(other_receipt) or other["aim_id"] == plan["aim_id"]:
        raise OperationBlocked("uncorroborated_claim")
    registered = {
        r[0]
        for r in db.execute(
            "SELECT sha256 FROM investigation_inputs WHERE lineage_id=? AND "
            "investigation_role='external_replication_cohort'",
            (plan["session_id"],),
        )
    }
    _, units = design_evidence(ctx, db, plan)
    _, peers = design_evidence(ctx, db, other)
    _, a = primary_table(ctx, db, receipt)
    _, b = primary_table(ctx, db, peer)
    sid = plan["session_id"]
    flow = ThesisAimLifecycle(ctx.authority.ledger, sid)
    aims = flow._projection(db)[0].aims
    target, replication = aims[plan["aim_id"]], aims[other["aim_id"]]
    primary_matrices = {
        r["sha256"] for r, _ in _inputs(db, plan) if r["kind"] == "expression_matrix"
    }
    peer_matrices = {
        r["sha256"] for r, _ in _inputs(db, other) if r["kind"] == "expression_matrix"
    }
    state = db.execute(
        """SELECT claim_tier,invalidated_by_basis FROM aim_epistemic_state
        WHERE lineage_id=? AND aim_id=? AND aim_version=? AND epistemic_state='E6'""",
        (sid, other["aim_id"], other["aim_version"]),
    ).fetchone()
    if (
        not state
        or state["invalidated_by_basis"]
        or not state["claim_tier"].startswith(("L2", "L3"))
        or not peer_matrices
        or not peer_matrices <= registered
        or primary_matrices & peer_matrices
        or target.definition.estimand != replication.definition.estimand
        or target.definition.multiplicity.hypotheses_sha256
        != replication.definition.multiplicity.hypotheses_sha256
        or target.definition.multiplicity.fdr != replication.definition.multiplicity.fdr
        or plan["review_design"]["contrast"] != other["review_design"]["contrast"]
    ):
        raise OperationBlocked("uncorroborated_claim")
    fdr = target.definition.multiplicity.fdr

    def hits(rows):
        return {
            r["hypothesis_id"]: np.sign(r["log2fc"])
            for r in rows
            if r.get("log2fc") is not None
            and r["q_value"] is not None
            and r["q_value"] <= fdr
        }

    import numpy as np

    current, external = hits(a), hits(b)
    if (
        not set(other["session_roots"]) & registered
        or not units
        or not peers
        or {r["unit_id"] for r in units} & {r["unit_id"] for r in peers}
        or plan.get("kernel") != other.get("kernel")
        or not current
        or any(external.get(k) != v for k, v in current.items())
    ):
        raise OperationBlocked("uncorroborated_claim")
    return {
        "independent_corroboration": True,
        "independent_corroboration_sha256": digest(peer),
    }


def _require_revision(ctx, db, args):
    if ctx.session(args["session_id"], db)["revision"] != args["expected_revision"]:
        raise OperationBlocked("stale_revision_conflict")


def adjudicate(ctx, args):
    from .aim_evidence import offline_review_scope

    with offline_review_scope(ctx, args["session_id"]):
        return _adjudicate(ctx, args)


def _adjudicate(ctx, args):
    """Perform external review outside the write transaction, then fence admission."""

    def snapshot(db):
        _require_revision(ctx, db, args)
        if args.get("critic_origin") == AI:
            if ctx.protected(args["session_id"], db=db):
                raise OperationBlocked("private_data_local_studio_only")
            if ctx.offline_only:
                raise OperationBlocked("runtime_prerequisite_missing")
        return prepare(ctx, db, args)

    request, binding = ctx.authority.daemon_read(snapshot)
    sid = args["session_id"]
    origin = request["critic_origin"]
    private = request["classification"] not in approval.PUBLIC
    if (
        private
        and not ctx.offline_only
        or origin == AI
        and (private or ctx.offline_only)
    ):
        raise OperationBlocked(
            "private_data_local_studio_only"
            if private
            else "runtime_prerequisite_missing"
        )
    challenger = (
        host_challenger(ctx, sid, evidence_roots=request["facts"]["evidence_roots"])
        if origin in {AI, "hybrid"} and not private and not ctx.offline_only
        else None
    )
    panel = host_panel(ctx, sid) if origin in {HUMAN, "hybrid"} else None
    if origin == "hybrid" and not (challenger or panel):
        raise OperationBlocked("runtime_prerequisite_missing")
    review = run_critic(**request, challenger=challenger, panel=panel)
    with ctx.authority.daemon_transaction() as db:
        # Broker reservations append disclosure events to this same WAL.
        if db.execute(
            """SELECT 1 FROM scientific_records WHERE lineage_id=? AND
            revision>? AND kind!='disclosure_event' LIMIT 1""",
            (sid, args["expected_revision"]),
        ).fetchone():
            raise OperationBlocked("stale_revision_conflict")
        if ctx.protected(sid, db=db) != private:
            raise OperationBlocked("stale_revision_conflict")
        # Numerical evidence (including archive bytes) is authenticated again before
        # admission.
        latest, now = prepare(ctx, db, args)
        from devbench.analysis.independent_critic import _inspect

        packet, _ = _inspect(latest["gate"], latest["facts"])
        if (
            now != binding
            or latest["contributors"] != request["contributors"]
            or digest(packet) != review["masked_packet_sha256"]
        ):
            raise OperationBlocked("stale_revision_conflict")
        recheck_use(
            ctx.authority,
            db,
            sid,
            binding["aim_id"],
            review,
            latest["gate"],
            ctx.offline_only,
        )
        return retain_review(ctx, db, sid, latest["gate"], binding, review)


def retain_review(ctx, db, sid, gate, binding, review):
    subject = review["subject_sha256"]
    body = {**binding, "gate": gate, "review": review}
    rid = digest(body)
    event = "m3-critic-" + rid
    retained = _lookup(db, sid, event)
    if not retained:
        revision = ctx.authority._append_execution_record(
            db,
            sid,
            {
                "kind": "execution_event",
                "event": "independent_critic_review",
                "record_id": event,
                "state": body,
                "state_sha256": digest(body),
            },
        )
        revision = ctx.authority._revision(db, sid)
        db.execute(
            "INSERT INTO critic_reviews VALUES (?,?,?,?,?,?,?,?,?,?,?)",
            (
                sid,
                rid,
                binding["aim_id"],
                binding["aim_version"],
                gate,
                review["critic_origin"],
                subject,
                review["masked_packet_sha256"],
                review["status"],
                canonical(review["veto_codes"]).decode(),
                revision,
            ),
        )
        add_edge(db, sid, "aim", binding["aim_id"], "critic_review", rid, "claim")
        add_edge(
            db,
            sid,
            "step",
            "plugin-" + binding["plan_id"],
            "critic_review",
            rid,
            "claim",
        )
        if binding.get("corroboration_run_id"):
            peer = ctx.jobs.plan(
                sid,
                db.execute(
                    "SELECT plan_id FROM scientific_daemon_runs "
                    "WHERE session_id=? AND run_id=?",
                    (sid, binding["corroboration_run_id"]),
                ).fetchone()[0],
            )
            add_edge(db, sid, "aim", peer["aim_id"], "aim", binding["aim_id"], "claim")
            add_edge(
                db,
                sid,
                "step",
                "plugin-" + peer["plan_id"],
                "critic_review",
                rid,
                "claim",
            )
        if has_human_panel(review):
            from devbench.analysis.independent_critic import CriticReviewHoldLifecycle

            holds = CriticReviewHoldLifecycle(ctx.authority, sid)
            for (hold,) in db.execute(
                """SELECT hold_id FROM mcp_holds WHERE session_id=?
                AND status='flagged' AND json_extract(body,'$.subject_sha256')=?""",
                (sid, subject),
            ).fetchall():
                if holds.resolve_panel_quorum(db, hold, review):
                    db.execute(
                        "UPDATE mcp_holds SET status='passed' "
                        "WHERE session_id=? AND hold_id=?",
                        (sid, hold),
                    )
        if review["status"] != "passed":
            persist_hold(ctx, db, binding["aim_id"], gate, review, sid)
    return {
        "critic_review_id": rid,
        "status": review["status"],
        "revision": ctx.authority._revision(db, sid),
        "critic_audit": {
            "status": "passed" if review["status"] == "passed" else "flagged",
            "critic_origin": review["critic_origin"],
            "findings": review["veto_codes"],
        },
    }


def current_review(db, plan, gate, outcome=None):
    sid = plan["session_id"]
    entries = db.execute(
        """SELECT c.* FROM critic_reviews c JOIN scientific_records e
        ON e.lineage_id=c.lineage_id AND e.record_id='m3-critic-'||c.review_id
        WHERE c.lineage_id=? AND c.aim_id=? AND c.aim_version=? AND c.gate=?
        AND json_extract(e.payload,'$.state.plan_sha256')=?
        ORDER BY c.updated_revision DESC""",
        (sid, plan.get("aim_id"), plan.get("aim_version"), gate, digest(plan)),
    )
    for row in entries:
        body = _lookup(db, sid, "m3-critic-" + row["review_id"])["record"]["state"]
        if (
            digest(body) != row["review_id"]
            or body["review"]["subject_sha256"] != row["subject_sha256"]
        ):
            raise OperationBlocked("critic_review_subject_mismatch")
        if (
            row["status"] == "stale_evidence"
            or row["status"] != body["review"]["status"]
        ):
            return None
        if outcome is None or body["outcome_sha256"] == outcome:
            return body
    return None


def recheck_use(authority, db, sid, aid, review, gate, offline_only):
    from devbench.analysis.independent_critic import recheck_critic_authorization

    from .context import guarded_digest

    classification = db.execute(
        "SELECT classification FROM mcp_sessions WHERE session_id=?", (sid,)
    ).fetchone()[0]
    if classification in approval.PUBLIC and guarded_digest(db, sid, ()):
        classification = "private"
    life = ThesisAimLifecycle(authority.ledger, sid)
    actors = _actors(db, life, aid, life._projection(db)[0])
    recheck_critic_authorization(
        review,
        contributors=actors,
        classification=classification,
        offline_only=offline_only,
        expected_subject_sha256=review["subject_sha256"],
        gate=gate,
    )


def blocking_holds(authority, db, sid, aid, version, gate, *, mechanical=True):
    """Use predicate resolutions from the authoritative hold stream on every read."""
    from devbench.analysis.scientific_review_holds import ReviewHoldLifecycle

    rows = db.execute(
        """SELECT hold_id,body FROM mcp_holds WHERE session_id=?
        AND json_extract(body,'$.aim_id')=? AND status IN ('pending','flagged')
        AND (json_extract(body,'$.aim_version') IS NULL OR
             json_extract(body,'$.aim_version')=?)""",
        (sid, aid, version),
    ).fetchall()
    if not rows:
        return []
    from json import loads

    state = ReviewHoldLifecycle(authority, sid).state(connection=db)
    holds = []
    for key, raw in rows:
        body = loads(raw)
        h = state["holds"].get(key)
        if h and (
            h["status"] != "open"
            or not mechanical
            and h["objection"]["predicate"]["owner_id"] == "signed-panel-quorum"
        ):
            continue
        if body.get("gate") == RELEASE and gate == DESIGN:
            continue
        holds.append(key)
    return holds
