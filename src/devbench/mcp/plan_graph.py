"""Project daemon-owned frozen execution units into the investigation DAG."""

from devbench.core._hashing import canonical_sha256
from devbench.engine.epistemic_graph import add_edge
from devbench.platform.adaptive_workflow import AdaptiveWorkflow
from devbench.platform.adaptive_workflow_state import AdaptiveStep


def unit_id(plan, key):
    root = "plugin-" + plan["plan_id"]
    if not plan.get("graph_steps") and key == "root":
        return root
    return root + "-" + canonical_sha256(key)[:32]


def _units(plan):
    for step in (plan, *(plan.get("graph_steps") or ())):
        yield unit_id(plan, step.get("step_key", "root")), step


def index_plan(db, plan):
    sid = plan["session_id"]
    whole = "plugin-" + plan["plan_id"]
    for node, step in _units(plan):
        for ref in step.get("input_bindings", plan["input_bindings"]).values():
            add_edge(db, sid, "artifact", ref["artifact_id"], "step", node)
        add_edge(db, sid, "basis", "branch:" + plan["branch_id"], "step", node)
        if plan.get("aim_id"):
            version = canonical_sha256([plan["aim_id"], plan["aim_version"]])
            add_edge(db, sid, "basis", "thesis-aim:" + version, "step", node)
            add_edge(db, sid, "step", node, "aim", plan["aim_id"], "claim")
        for pin in plan.get("basis_uses", ()):
            add_edge(db, sid, "basis", pin["basis_id"], "step", node, pin["use"])
        if node != whole:
            add_edge(db, sid, "step", node, "step", whole)
        if step is not plan:
            for dep in step.get("depends_on", ()):
                add_edge(db, sid, "step", unit_id(plan, dep), "step", node)
        for dep in plan.get("depends_on", ()):
            add_edge(db, sid, "step", "plugin-" + dep["plan_id"], "step", node)


def register_plan(ctx, db, plan):
    """Register typed execution units owned by the daemon."""
    flow = AdaptiveWorkflow(ctx.authority.ledger, plan["session_id"])
    for node, step in _units(plan):
        bindings = step.get("input_bindings", plan["input_bindings"])
        operation = (step.get("kernel") or {}).get("kernel_id", "exploratory_code")
        resources = plan.get("resource_override") or {}
        primary = bindings.get("expression") or next(iter(bindings.values()), {})
        profile = {
            "profile_id": "daemon-frozen-plan",
            "version": 1,
            "operations": [
                {
                    "operation_id": operation,
                    "output_kinds": ["table"],
                    "max_memory_mb": resources.get("memory_mb", 256),
                    "timeout_seconds": resources.get("timeout_sec", 3600),
                }
            ],
            "input_representations": ["frozen_artifact_binding"],
            "biological_units": ["declared_in_input_manifest"],
            "permitted_claims": ["checked_observation"],
        }
        step_record = AdaptiveStep.model_validate(
            {
                "step_id": node,
                "branch_id": plan["branch_id"],
                "branch_kind": plan["branch_kind"],
                "aim_id": plan.get("aim_id"),
                "representation_id": primary.get("artifact_id"),
                "operation_id": operation,
                "profile": profile,
                "parameters_sha256": canonical_sha256(step),
                "environment_sha256": canonical_sha256(plan["runtime_pin"]),
                "outputs": [{"name": "receipt", "artifact_kind": "table"}],
                "basis": [
                    {"basis_id": p["basis_id"], "use": p["use"]}
                    for p in plan.get("basis_uses", ())
                ],
                "purpose": "checked_observation",
            }
        )
        flow.insert(step_record, connection=db)
    index_plan(db, plan)
