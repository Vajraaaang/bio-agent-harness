"""Immutable single-byte execution and independent publication checks for software fixtures."""

from hashlib import sha256
from io import BytesIO

from devharness.custody.v3.codec import Refusal, canonical, require
from devharness.custody.v3.graph import Publication
from devharness.custody.v3.ledger import Binding, Prefix
from devharness.custody.v3.store import Store
from devharness.runtime.eligibility.service import Coordinator
from devharness.runtime.resources.budget import LOCK_TYPE, Reservations
from devharness.runtime.scheduling.model import Invocation, Job, State
from devharness.runtime.workflows.template import Plan, Step, check_port, eligible


def resolve(
    coordinator: Coordinator, state: State, plan: Plan, step: Step, cut: Prefix
) -> Invocation:
    store = coordinator.store
    artifacts = []
    objects = []
    parents = []
    for source in step.sources:
        if source.root:
            artifacts.append(source.root)
            objects.append(plan.objects[plan.roots.index(source.root)])
        else:
            assert source.step is not None
            parent = state.jobs[state.ids[plan.workflow, source.step]]
            if not parent.winner or not parent.anchored:
                raise Refusal("INPUT_UNAVAILABLE")
            pub = store.envelope(parent.winner)
            outputs = store.envelope(pub.payload["outputs"]).payload["outputs"]
            row = next(o for o in outputs if o["port"] == source.output)
            artifacts.append(row["artifact"])
            objects.append(row["object"])
            parents.append(parent.winner)
    records = []

    def add(name: str, **fields: object) -> str:
        record = store.codec.make(name, fields)
        records.append(record.raw.decode())
        return record.digest

    principal = add(
        "Principal",
        id=check_port(store).principal.actor,
        role="coordinator",
        domain_id=store.codec.context.privacy_domain_id,
    )
    requests = [
        add(
            "CanUse",
            principal=principal,
            artifact=k,
            target_branch=plan.spec.branch,
            intended_purpose="exploration",
            dependency_revision=plan.vector,
            authorization_context=plan.spec.authorization,
        )
        for k in artifacts
    ]
    actual = eligible(coordinator, plan, tuple(artifacts))
    require(actual.payload["evaluated_at_sequence"] == cut.sequence, "STALE_REVISION")
    decision = actual.digest
    records.append(actual.raw.decode())
    proof = add(
        "EligibilityProof",
        requests=requests,
        decisions=[decision] * len(requests),
        event_prefix=cut.event,
    )
    key = add(
        "Invocation",
        plan=plan.spec.plan,
        workflow_step_id=step.id,
        resolved_input_artifacts=artifacts,
        resolved_input_objects=objects,
        resolved_parent_publications=parents,
        environment=step.environment,
        parameters=step.parameters,
        dependency_versions=plan.vector,
        eligibility_proof=proof,
    )
    return Invocation(
        artifacts=tuple(artifacts),
        objects=tuple(objects),
        parents=tuple(parents),
        records=tuple(records),
        key=key,
    )


def snapshot(store: Store, plan: Plan, inv: Invocation) -> tuple[bytes, ...]:
    try:
        return _read(store, plan, inv)
    except OSError as exc:
        raise Refusal("INPUT_UNAVAILABLE") from exc


def _read(store: Store, plan: Plan, inv: Invocation) -> tuple[bytes, ...]:
    for key in plan.files:
        store.objects.verify(key, None)
    roots = {
        r.digest: r
        for r in (store.codec.decode(raw.encode()) for raw in plan.spec.records)
        if r.name == "ObjectReference"
    }
    values = []
    for key in inv.objects:
        obj = roots.get(key) or store.envelope(key)
        require(obj.name == "ObjectReference" and obj.payload["byte_length"] == 1, "INPUT_MISMATCH")
        content = obj.payload["content_sha256"]
        store.objects.verify(content, 1)
        with (store.objects.path / content).open("rb") as file:
            value = file.read(2)
        require(len(value) == 1 and sha256(value).hexdigest() == content, "INPUT_MISMATCH")
        values.append(value)
    return tuple(values)


def run(values: tuple[bytes, ...]) -> bytes:
    """No dynamic code, mutable paths, imports or scientific adapters."""
    return bytes([(1 + sum(v[0] for v in values)) % 256])


def stage_bytes(store: Store, plan: Plan, inv: Invocation, value: bytes, expiry: str) -> str:
    expected = 1
    for data in snapshot(store, plan, inv):
        expected = (expected + int.from_bytes(data)) & 255
    require(type(value) is bytes and value == expected.to_bytes(), "INVALID_RESULT")
    key = sha256(value).hexdigest()
    store.stage(BytesIO(value), key, 1, retain_until=expiry)
    return key


def execution(store: Store, plan: Plan, step: Step, job: Job) -> tuple[str, str | None, str | None]:
    """Resolve backend and exact usage from the durable host receipt before the writer."""
    assert job.attempt and job.invocation
    item = Reservations(store).history().get(job.attempt.id)
    if item is None:
        # Existing one-byte T09 fixtures have no offline launch lock.
        records = {
            r.digest: r for r in (store.codec.decode(raw.encode()) for raw in plan.spec.records)
        }
        lock = records[records[step.environment].payload["lock"]]
        require(lock.payload["media_type"] != LOCK_TYPE, "CHARGE_UNVERIFIED")
        return "local", None, None
    h, u = item.hold, item.usage
    require(
        h.task == job.id
        and h.reservation == job.attempt.reservation
        and h.invocation == job.invocation.key
        and u
        and u.cleaned
        and u.error is None
        and u.output == job.output
        and (h.backend == "local" or (u.container and u.guest_peak > 0 and u.guest_cpu_us > 0)),
        "CHARGE_UNVERIFIED",
    )
    assert u is not None
    return h.backend, store.codec.make("Usage", u.accounting(len(step.outputs))).digest, h.binding


def binding(
    store: Store,
    plan: Plan,
    job: Job,
    scope_revision: int,
    manifest: str | None,
    *,
    backend: str = "local",
) -> Binding:
    a = job.attempt
    assert a and job.invocation

    def make(name: str, **args: object) -> bytes:
        return store.codec.make(name, args).raw

    task = make(
        "Task",
        id=job.id,
        revision=plan.revision,
        workflow=plan.workflow,
        step_id=job.step,
        plan=plan.spec.plan,
        state="STAGING",
        generation=a.number,
        reservation_id=a.reservation,
        attempt_id=a.id,
        publication_id=None,
        reasons=[],
    )
    attempt = make(
        "Attempt",
        id=a.id,
        task_id=job.id,
        task_revision=plan.revision,
        attempt_number=a.number,
        coordinator_epoch=a.epoch,
        task_generation=a.number,
        worker_id=a.worker,
        lease_token_digest=a.token,
        lease_expires_at=a.expiry,
        backend=backend,
        provider_task_id=None,
        started_at=a.start,
        ended_at=None,
        outcome=None,
        resource_usage=None,
        failure_record=None,
    )
    lease = make(
        "Lease",
        task_id=job.id,
        revision=plan.revision,
        generation=a.number,
        epoch=a.epoch,
        attempt_id=a.id,
        worker_id=a.worker,
        token_digest=a.token,
        expires_at=a.expiry,
        heartbeat=a.heartbeat,
    )
    versions = make(
        "DependencyVersions",
        domain_id=store.codec.context.privacy_domain_id,
        entries=[v.model_dump() for v in plan.versions],
    )
    return Binding(task, attempt, lease, job.invocation.key, versions, scope_revision, manifest)


def verify(p: Publication, plan: Plan, step: Step, job: Job) -> None:
    require(
        p.branch_key == plan.spec.branch
        and p.authorization == plan.spec.authorization
        and p.pub["realization"] is None
        and p.attempt["provider_task_id"] is None
        and p.attempt["failure_record"] is None,
        "SCOPE_CHANGED",
    )
    if p.input_manifest:
        assert job.invocation
        raw = canonical(list(job.invocation.objects))
        ref = p.graph.body(p.input_manifest, "ObjectReference")
        require(
            ref["content_sha256"] == sha256(raw).hexdigest()
            and ref["byte_length"] == len(raw)
            and ref["media_type"] == "application/json",
            "INPUT_MISMATCH",
        )
    for row in p.outputs:
        obj = p.graph.body(row["object"], "ObjectReference")
        artifact = p.graph.body(row["artifact"], "Artifact")
        require(
            obj["byte_length"] == 1
            and obj["content_sha256"] == job.output
            and artifact["source_class"] == "software_fixture"
            and artifact["measurement"] is None,
            "INVALID_RESULT",
        )
    usage = p.graph.body(p.attempt["resource_usage"], "Usage")
    cap = step.limits
    require(
        usage["cpu_seconds"] <= cap.cpu
        and usage["peak_memory_bytes"] <= cap.memory
        and usage["wall_seconds"] <= cap.wall
        and usage["storage_bytes"] <= cap.storage
        and usage["output_bytes"] == len(step.outputs)
        and usage["parallel_tasks"] == 1
        and usage["remote_cost_microunits"] == 0
        and usage["currency"] is None
        and usage["agent_turns"] == usage["model_tokens"] == 0,
        "BUDGET_EXCEEDED",
    )
