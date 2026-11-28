"""Admit prospective comparisons and resolve scientific fit before runtime discovery."""

from devbench.engine.benchmark_protocol import (
    freeze_protocol,
    select_benchmark,
    validate_benchmark_plan,
)
from devbench.engine.workflow_operations import OperationBlocked
from devbench.platform.adaptive_workflow import AdaptiveWorkflow
from devbench.platform.method_planner import ScientificMethodPlanner


def method_assessments(ctx, args, records=(), diagnostics=None):
    proposals = args.get("scientific_candidates")
    if not proposals:
        return retained_assessments(ctx, args.get("session_id"))

    ctx.require_public(args.get("session_id"))
    observed = [
        _observations(ctx, r)
        for r in records
        if r["ref"]["kind"] == "expression_matrix"
    ]
    observations = {
        key: all(o.get(key) is True for o in observed) if observed else None
        for key in (
            "input_integrity_valid",
            "metrics_finite",
            "observation_ids_unique",
            "assay_semantics_known",
        )
    }
    observations["design_identifiable"] = (
        diagnostics["full_rank"] if diagnostics else None
    )
    return [
        {
            key: item[key]
            for key in (
                "name",
                "action_scope",
                "applicability",
                "blockers",
                "objective_fit",
                "dataset_fit",
            )
        }
        for item in ScientificMethodPlanner.assess_methods(
            proposals, {"observed": observations, "unknowns": []}
        )
    ]


def bind_protocol(ctx, db, plan):
    if plan["epistemic_purpose"] != "method_benchmark" or not plan.get("aim_id"):
        raise ValueError("A benchmark protocol needs an aim-bound comparison")
    flow = AdaptiveWorkflow(ctx.authority.ledger, plan["session_id"])
    if raw := plan.get("benchmark_protocol"):
        basis = freeze_protocol(
            flow,
            db,
            raw,
            aim_id=plan["aim_id"],
            aim_version=plan["aim_version"],
            branch_id=plan["branch_id"],
        )
        pins = plan.setdefault("basis_uses", [])
        if not any(p["basis_id"] == basis["basis_id"] for p in pins):
            pins.append({**basis, "use": "compute"})
    validate_benchmark_plan(flow, db, plan)
    pin = next(
        p
        for p in plan["basis_uses"]
        if p["basis_id"].startswith("basis:benchmark_protocol:")
    )
    plan["benchmark_basis"] = {"basis_id": pin["basis_id"], "sha256": pin["sha256"]}


def promote(ctx, db, args):
    sid, key = args["session_id"], args["parent_branch_id"]
    flow = AdaptiveWorkflow(ctx.authority.ledger, sid)
    info = db.execute(
        "SELECT aim_id FROM mcp_branches WHERE session_id=? AND branch_id=? AND "
        "status='active'",
        (sid, key),
    ).fetchone()
    if not info or args.get("aim_id", info[0]) != info[0] or args["branch_id"] != key:
        raise OperationBlocked("adaptive_branch_not_promotable")
    if args.get("candidate_outputs"):
        selection = select_benchmark(
            flow,
            db,
            basis_id=args["benchmark_basis_id"],
            evidence={"candidate_outputs": args["candidate_outputs"]},
            branch_id=key,
        )
        if not selection["baseline_comparison_passed"]:
            return selection
        proof = selection["selection_receipt_sha256"]
    else:
        selection = {}
        proof = args.get("promotion_evidence_sha256")
    if not proof:
        raise OperationBlocked("adaptive_primary_promotion_requires_e4_or_aim_revision")
    flow.promote_branch(key, evidence_sha256=proof, connection=db)
    db.execute(
        "UPDATE mcp_branches SET status='retired' WHERE session_id=? AND "
        "aim_id=? AND branch_kind='primary' AND branch_id!=?",
        (sid, info[0], key),
    )
    db.execute(
        "UPDATE mcp_branches SET branch_kind='primary' WHERE session_id=? AND "
        "branch_id=?",
        (sid, key),
    )
    return selection


def retained_assessments(ctx, sid):
    from devbench.engine.methods import MethodService

    if not sid:
        return []
    root = ctx.workspace / "methods"
    if not (root / "methods.sqlite3").is_file():
        return []
    ctx.require_public(sid)
    methods = MethodService(root, readonly=True)
    with methods._db() as db:
        if not db.execute(
            "SELECT 1 FROM records WHERE kind='method_plan' AND id=?", (sid,)
        ).fetchone():
            return []
    state = ScientificMethodPlanner(methods).get(sid)
    if state.get("data_classification") not in {"synthetic", "public"}:
        raise OperationBlocked("private_data_local_studio_only")
    # The planner retains scientific eligibility before registry resolution.
    roster = state.get("scientific_candidates") or []
    return [
        {
            k: v
            for k, v in item.items()
            if k
            in {
                "name",
                "action_scope",
                "applicability",
                "blockers",
                "objective_fit",
                "dataset_fit",
            }
        }
        for item in roster[:32]
    ]


def _observations(ctx, record):
    import h5py

    from devbench.core.expression_io import BackedExpression

    from .intake import verify_artifact_file

    result = {
        "input_integrity_valid": True,
        "assay_semantics_known": record["detail"].get("count_1_verified"),
    }
    if record["ref"]["format"] == "h5ad":
        import numpy as np
        from scipy import sparse

        with (
            verify_artifact_file(ctx, record) as stream,
            h5py.File(stream, "r") as group,
        ):
            matrix = BackedExpression(group, None)
            result["observation_ids_unique"] = bool(matrix.obs.index.is_unique)
            result["metrics_finite"] = all(
                np.isfinite(b.X.data if sparse.issparse(b.X) else b.X).all()
                for b in matrix.iter_rows(block_rows=256, max_bytes=16 << 20)
            )
    return result


def protocol_proposals(protocol):
    """Name every proposed arm even when the local registry has no implementation."""
    return [
        {
            "name": c["method_id"],
            "method_family": c["method_class"],
            "source": {"type": "generated", "reference": c["executable_sha256"]},
            "assumptions": [],
            "expected_inputs": ["donor-disjoint comparison"],
            "dataset_fit": "unknown",
            "objective_fit": "plausible",
            "known_failure_modes": [
                "Scientific suitability requires independent comparison."
            ],
            "parameter_candidates": [],
            "action_scope": {
                "format": "devbench.method-action/1",
                "intent": "infer",
                "interpretation": "none",
                "exclusions": False,
            },
        }
        for c in protocol["candidates"]
    ]
