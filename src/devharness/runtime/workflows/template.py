"""Closed public fixture compiler. Only the service supplies the pinned domain port."""

from collections.abc import Callable
from datetime import datetime, timedelta
from graphlib import CycleError, TopologicalSorter
from typing import Literal

from devharness.custody.v3.checkpoints.graph import State as Checkpoints
from devharness.custody.v3.checkpoints.graph import digest
from devharness.custody.v3.checkpoints.model import Admit, Digest, Entry, Message, Version
from devharness.custody.v3.codec import Fields, Record, Refusal, canonical, require, timestamp
from devharness.custody.v3.domain import ELIGIBILITY
from devharness.custody.v3.graph import Graph
from devharness.custody.v3.ledger import genesis
from devharness.custody.v3.store import Store
from devharness.runtime.authority.policy import Port
from devharness.runtime.eligibility.service import Coordinator, Decision, Use, encode


class Template(Message):
    version: Literal["fixture/1"] = "fixture/1"
    plan: Digest
    branch: Digest
    authorization: Digest
    records: tuple[str, ...]
    human: tuple[str, ...] = ()


class Source(Message):
    port: str
    root: Digest | None
    step: str | None
    output: str | None


class Limits(Message):
    cpu: int
    memory: int
    storage: int
    wall: int
    output: int
    parallel: int


class Step(Message):
    id: str
    sources: tuple[Source, ...]
    outputs: tuple[str, ...]
    limits: Limits
    attempts: int
    delay: int
    factor: int
    parameters: Digest
    environment: Digest


class Plan(Message):
    spec: Template
    identity: str
    workflow: Digest
    study: str
    scope: str
    revision: int
    roots: tuple[Digest, ...]
    versions: tuple[Version, ...]
    vector: Digest
    limits: Limits
    steps: tuple[Step, ...]
    approvals: tuple[str, ...]
    files: tuple[Digest, ...]
    objects: tuple[Digest, ...]


def plus(now: str, seconds: int) -> str:
    try:
        return (
            (datetime.fromisoformat(timestamp(now)) + timedelta(seconds=seconds))
            .isoformat(timespec="microseconds")
            .replace("+00:00", "Z")
        )
    except OverflowError as exc:
        raise Refusal("BUDGET_EXCEEDED") from exc


def covers(cap: Limits, usage: Limits) -> bool:
    return all(value <= getattr(cap, k) for k, value in usage.model_dump().items())


def check_port(store: Store) -> Port:
    port = store.authority
    require(store.codec.context.workspace_mode == "public_only", "PRIVATE_DENIED")
    if not isinstance(port, Port) or port.trust.codec.context != store.codec.context:
        raise Refusal("AUTHORIZATION_REQUIRED")
    return port


def verify_grant(port: Port, plan: Plan) -> None:
    require(port.authorize(port.principal.actor, "authorized", plan.spec.plan), "FORBIDDEN")
    port.trust.handoff(port.clock, tuple(r.encode() for r in plan.approvals))


def approvals(g: Graph, spec: Template, plan: Fields, port: Port) -> tuple[str, ...]:
    auth = g.body(spec.authorization, "Authorization")
    policy = g.body(auth["policy"], "ApprovalPolicy")
    require(
        auth["policy"] == plan["approval_policy"]
        and auth["dependency_versions"] == plan["dependency_versions"]
        and auth["witness"] == genesis(g.codec).witness,
        "SCOPE_CHANGED",
    )
    principal = g.body(auth["principal"], "Principal")
    require(
        principal["id"] == port.principal.actor and principal["role"] == "coordinator", "FORBIDDEN"
    )
    pair = tuple(g.records[k] for k in auth["approvals"])
    now = timestamp(port.clock())
    require(
        len(pair) == 2
        and {a.payload["role"] for a in pair} == {"author", "independent_reviewer"}
        and len({a.payload["nonce"] for a in pair}) == 2,
        "ROLE_CONFLICT",
    )
    for record in pair:
        a = record.payload
        port.trust.verify(record.raw, "Approval", a["role"], now)
        require(
            a["actor_id"] == policy["author" if a["role"] == "author" else "reviewer"]
            and a["actor_id"] != port.principal.actor
            and a["plan"] == spec.plan
            and a["authorized_intent_id"] == plan["authorization_intent_id"]
            and a["witnessed_prefix"] == auth["witness"]
            and a["scoped_revision"] == plan["revision"]
            and a["dependency_versions"] == plan["dependency_versions"],
            "SCOPE_CHANGED",
        )
        require(now < a["expires_at"] <= plus(now, policy["valid_seconds"]), "EXPIRED")
    return tuple(r.raw.decode() for r in pair)


def source(g: Graph, b: Fields, by_id: dict[str, Fields], roots: list[str]) -> Source:
    root, parent, port = b["artifact_digest"], b["predecessor_step"], b["predecessor_port"]
    derivation = b["permitted_derivation"]
    rule = g.body(derivation, "DerivationRule")
    require(
        b["required_measurement"] is None
        and rule["measurement"] is None
        and "software_fixture" in rule["allowed_sources"],
        "SCOPE_UNSUPPORTED",
    )
    if b["source"] == "root_artifact":
        require(root in roots and parent is None and port is None, "PORT_MISMATCH")
        obj = g.body(root, "Artifact")["object"]
        require(
            g.body(obj, "ObjectReference")["format_schema"] == b["required_schema"],
            "INPUT_MISMATCH",
        )
    else:
        require(root is None and parent in by_id, "PORT_MISMATCH")
        outputs = [g.body(k, "OutputContract") for k in by_id[parent]["output_contracts"]]
        require(
            any(
                o["port"] == port
                and o["schema"] == b["required_schema"]
                and o["derivation"] == derivation
                for o in outputs
            ),
            "PORT_MISMATCH",
        )
    return Source(port=b["port"], root=root, step=parent, output=port)


def compile_step(
    g: Graph, s: Fields, by_id: dict[str, Fields], roots: list[str], plan: Fields
) -> Step:
    op = g.body(s["operation"], "Operation")
    impl = g.body(op["implementation"], "Implementation")
    require(
        op["name"] in ("inspect", "aggregate", "summarize")
        and op["implementation"] == plan["implementation_snapshot"]
        and op["handler"] == impl["handler"]
        and op["adapter"] == impl["adapter"]
        and s["environment"] == plan["environment_snapshot"]
        and s["parameters"] == plan["parameter_manifest"],
        "SCOPE_UNSUPPORTED",
    )
    inputs = tuple(source(g, g.body(k, "InputBinding"), by_id, roots) for k in s["inputs"])
    parents = [(i.step, i.output) for i in inputs if i.step]
    require(
        len({i.port for i in inputs}) == len(inputs)
        and len(set(parents)) == len(parents)
        and sorted({p for p, _ in parents}) == s["dependencies"],
        "PORT_MISMATCH",
    )
    outputs = [g.body(k, "OutputContract") for k in s["output_contracts"]]
    require(
        len({o["port"] for o in outputs}) == len(outputs)
        and all(
            o["measurement"] is None
            and "software_fixture" in g.body(o["derivation"], "DerivationRule")["allowed_sources"]
            for o in outputs
        ),
        "PORT_MISMATCH",
    )
    retry = g.body(s["retry_policy"], "RetryPolicy")
    require(
        g.body(s["checkpoint_policy"], "CheckpointPolicy")["mode"] == "step"
        and g.body(s["failure_policy"], "FailurePolicy")["action"] == "block"
        and retry["max_attempts"] <= 3
        and (retry["mode"] == "transient_only" or retry["max_attempts"] == 1),
        "SCOPE_UNSUPPORTED",
    )
    r = g.body(s["resource_profile"], "ResourceProfile")
    limits = Limits(
        cpu=r["cpus"] * r["wall_seconds"],
        memory=r["memory_bytes"],
        storage=sum(r[k + "_bytes"] for k in ("storage", "verification", "cleanup", "output")),
        wall=r["wall_seconds"],
        output=r["output_bytes"],
        parallel=1,
    )
    require(len(outputs) <= limits.output, "BUDGET_EXCEEDED")
    return Step(
        id=s["id"],
        sources=inputs,
        outputs=tuple(o["port"] for o in outputs),
        limits=limits,
        attempts=retry["max_attempts"],
        delay=retry["initial_delay_seconds"],
        factor=retry["backoff_factor"],
        parameters=s["parameters"],
        environment=s["environment"],
    )


def compile_plan(store: Store, spec: Template) -> Plan:
    port = check_port(store)
    require(len(canonical(spec.model_dump(mode="json"))) <= 320 * 1024)
    g = Graph(
        store.codec,
        store.objects,
        {spec.plan: "FrozenPlan", spec.branch: "Branch", spec.authorization: "Authorization"},
        tuple(r.encode() for r in spec.records),
        lambda _: None,
    )
    require(
        set(spec.records) == {r.raw.decode() for r in g.records.values()}
        and len(spec.records) == len(g.records),
        "EXPANSION_DENIED",
    )
    plan = g.body(spec.plan, "FrozenPlan")
    w = g.body(plan["workflow"], "WorkflowTemplate")
    branch = g.body(spec.branch, "Branch")
    cut = g.body(w["checkpoint"], "Checkpoint")
    aim = g.body(plan["aim"], "Aim")
    require(
        plan["mode"] == "exploratory"
        and plan["testing_family"] is None
        and branch["status"] == "active"
        and branch["parent_branch_id"] is None
        and branch["id"] == w["branch_id"] == cut["source_branch_id"]
        and branch["study_id"] == w["study_id"] == cut["study_id"] == aim["study_id"]
        and aim["estimand"] == plan["estimand"]
        and branch["checkpoint"] == w["checkpoint"]
        and cut["event_prefix"] == genesis(store.codec).event
        and not cut["retained_nodes"]
        and not branch["excluded_nodes"],
        "SCOPE_UNSUPPORTED",
    )
    admission = g.body(cut["eligibility_evaluation"], "RootAdmission")
    roots = w["root_inputs"]
    admitted = False
    for _, _, raw in store.domain_history(ELIGIBILITY):
        operation = Entry.model_validate_json(raw).command.operation
        if isinstance(operation, Admit) and operation.branch == spec.branch:
            admitted = (
                operation.admission == cut["eligibility_evaluation"]
                and sorted(a.key for a in operation.roots) == roots
            )
            break
    require(admitted, "CHECKPOINT_INELIGIBLE")
    require(
        roots == cut["retained_artifacts"] == admission["artifacts"]
        and cut["dependency_versions"]
        == admission["dependency_versions"]
        == plan["dependency_versions"],
        "INPUT_MISMATCH",
    )
    require(w["expansion_policy"] is None, "EXPANSION_DENIED")
    for k, r in g.records.items():
        if r.name == "Artifact":
            a = r.payload
            require(
                k in roots
                and a["source_class"] == "software_fixture"
                and not a["parents"]
                and a["producer_publication"] is None
                and a["measurement"] is None
                and g.body(a["object"], "ObjectReference")["byte_length"] == 1,
                "SOURCE_INELIGIBLE",
            )
    steps = [g.body(k, "StepTemplate") for k in w["steps"]]
    by_id = {s["id"]: s for s in steps}
    require(
        len(by_id) == len(steps)
        and len(set(spec.human)) == len(spec.human)
        and set(spec.human) <= by_id.keys(),
        "DUPLICATE_ID",
    )
    try:
        tuple(TopologicalSorter({k: s["dependencies"] for k, s in by_id.items()}).static_order())
    except CycleError as exc:
        raise Refusal("CYCLE") from exc
    compiled = tuple(compile_step(g, s, by_id, roots, plan) for s in steps)
    budget = g.body(w["budget"], "ResourceBudget")
    cap = Limits(
        cpu=budget["max_cpu_seconds"],
        memory=budget["max_memory_bytes"],
        storage=budget["max_storage_bytes"],
        wall=budget["max_wall_seconds"],
        output=budget["max_output_bytes"],
        parallel=budget["max_parallel_tasks"],
    )
    require(all(covers(cap, s.limits) for s in compiled), "BUDGET_EXCEEDED")
    require(max(g.available.values()) <= timestamp(port.clock()), "PREFIX_DIVERGENCE")
    versions = g.body(plan["dependency_versions"], "DependencyVersions")
    return Plan(
        spec=spec,
        identity=w["id"],
        workflow=plan["workflow"],
        study=w["study_id"],
        scope=w["branch_id"],
        revision=w["revision"],
        roots=tuple(roots),
        vector=plan["dependency_versions"],
        versions=tuple(Version(**v) for v in versions["entries"]),
        limits=cap,
        steps=compiled,
        approvals=approvals(g, spec, plan, port),
        files=tuple(sorted(g.files)),
        objects=tuple(g.body(k, "Artifact")["object"] for k in roots),
    )


def _uses(c: Coordinator, plan: Plan, items: tuple[str, ...]) -> tuple[tuple[Use, ...], Decision]:
    actor = check_port(c.store).principal.actor
    requests = tuple(
        Use(
            principal=actor,
            artifact=k,
            target_branch=plan.spec.branch,
            intended_purpose="exploration",
            dependency_revision=plan.versions,
            authorization_context=plan.spec.authorization,
        )
        for k in dict.fromkeys(plan.roots + items)
    )
    decisions = c.can_use_batch(requests)
    for decision in decisions:
        if not decision.eligible:
            raise Refusal(decision.reasons[0])
        require(decision.dependency_versions == plan.vector, "SNAPSHOT_MISMATCH")
    return requests, decisions[0]


def eligible(c: Coordinator, plan: Plan, items: tuple[str, ...]) -> Record:
    return _uses(c, plan, items)[1].wire(c.store.codec)


class EligibilityChecks:
    """Capture the T02 policy subjects before entering the WAL writer.

    Only can_use_batch decides eligibility. The public checkpoint reducer supplies
    immutable ancestors for rechecking live policy without reentering Coordinator.
    Scheduler serializes preparation and pins the entire journal cut on write.
    """

    def __init__(self, c: Coordinator):
        self.coordinator = c
        self.history = Checkpoints(digest(c.store.codec.context.privacy_domain_id.encode()))

    def prepare(self, plan: Plan, items: tuple[str, ...]) -> Callable[[], None]:
        c = self.coordinator
        policy = c.policy
        require(c.store.eligibility is c and policy is not None, "SCOPE_FENCED")
        require(not c.store.domain_read("authority")[0], "WITNESS_UNCERTAIN")
        requests, decision = _uses(c, plan, items)
        history = self.history
        for seq, who, raw in c.store.domain_history(ELIGIBILITY, history.revision):
            history.replay(seq, who, raw)
        require(history.revision == decision.revision, "STALE_REVISION")
        keys = history.ancestors({history.resolve(req.artifact) for req in requests})
        subjects = tuple(
            (requests[0].model_copy(update={"artifact": k}), history.assets[k])
            for k in sorted(keys)
        )
        checks = tuple(encode(req) for req in requests) + tuple(encode(req) for req, _ in subjects)
        actor = requests[0].principal

        def current() -> None:
            if policy is None or c.store.eligibility is not c or c.policy is not policy:
                raise Refusal("SCOPE_FENCED")
            require(
                all(policy.authority(actor, "use", raw) is True for raw in checks),
                "AUTHORIZATION_REQUIRED",
            )
            require(
                all(policy.science(req, asset) is True for req, asset in subjects),
                "VERIFICATION_REQUIRED",
            )

        return current
