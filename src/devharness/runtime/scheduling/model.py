"""Scheduler v1, internal host records. Terminal success is always projected from T01."""

from hashlib import sha256
from typing import Literal
from uuid import uuid4

from devharness.custody.v3.checkpoints.model import Digest, Message, Version
from devharness.custody.v3.codec import Codec, canonical, require
from devharness.custody.v3.store import Store
from devharness.runtime.workflows.template import Limits, Plan, Step, covers

STREAM = "scheduler.v1"
ACTIVE = {"LEASED", "RUNNING", "STAGING"}
TERMINAL = {"SUCCEEDED", "FAILED", "ABSTAINED", "CANCELLED", "SUPERSEDED"}
# T00 Task edges enabled locally. T01 owns succeed. Recovery always restarts a step.
RULES = (
    (("WAITING",), "READY", "queue", ("current", "inputs", "authorized")),
    (("WAITING", "READY"), "WAITING_APPROVAL", "wait_decision", ("human_gate",)),
    (("WAITING_APPROVAL",), "WAITING", "revisit", ("decision",)),
    (("WAITING", "READY", "RETRY_WAIT", "WAITING_APPROVAL"), "BLOCKED", "block", ("blocked",)),
    (("BLOCKED",), "WAITING", "unblock", ("resolved",)),
    (
        ("READY",),
        "LEASED",
        "lease_worker",
        (
            "current",
            "inputs",
            "authorized",
            "snapshot",
            "capacity",
            "new_attempt",
            "backoff",
            "retry_budget",
            "identical",
        ),
    ),
    (
        ("LEASED",),
        "RUNNING",
        "dispatch",
        ("current", "lease", "authorized", "inputs", "snapshot", "consumed", "access"),
    ),
    (("RUNNING",), "STAGING", "stage", ("current", "lease", "staged")),
    (
        ("LEASED", "RUNNING", "STAGING"),
        "RETRY_WAIT",
        "retry",
        ("current", "transient", "terminated", "retry_budget", "identical"),
    ),
    (
        ("RETRY_WAIT",),
        "READY",
        "requeue",
        ("current", "backoff", "inputs", "authorized", "retry_budget", "identical"),
    ),
    (("LEASED", "RUNNING", "STAGING"), "FAILED", "fail", ("technical", "terminated")),
    (("LEASED", "RUNNING", "STAGING"), "ABSTAINED", "abstain_task", ("refusal", "terminated")),
    (
        (
            "WAITING",
            "READY",
            "WAITING_APPROVAL",
            "BLOCKED",
            "LEASED",
            "RUNNING",
            "STAGING",
            "RETRY_WAIT",
            "CANCEL_REQUESTED",
        ),
        "NEEDS_RECONCILIATION",
        "reconcile",
        ("uncertain",),
    ),
    (
        ("NEEDS_RECONCILIATION",),
        "RETRY_WAIT",
        "recover_retry",
        ("reconciled", "current", "transient", "terminated", "retry_budget", "identical"),
    ),
    (
        ("NEEDS_RECONCILIATION",),
        "FAILED",
        "recover_failure",
        ("reconciled", "technical", "terminated"),
    ),
    (
        ("NEEDS_RECONCILIATION",),
        "ABSTAINED",
        "recover_refusal",
        ("reconciled", "refusal", "terminated"),
    ),
    (
        (
            "WAITING",
            "READY",
            "WAITING_APPROVAL",
            "BLOCKED",
            "LEASED",
            "RUNNING",
            "STAGING",
            "RETRY_WAIT",
            "NEEDS_RECONCILIATION",
        ),
        "CANCEL_REQUESTED",
        "request_cancel",
        ("cancel",),
    ),
    (("CANCEL_REQUESTED",), "CANCELLED", "confirm_cancel", ("terminated",)),
    (
        (
            "WAITING",
            "READY",
            "WAITING_APPROVAL",
            "BLOCKED",
            "LEASED",
            "RUNNING",
            "STAGING",
            "RETRY_WAIT",
            "NEEDS_RECONCILIATION",
            "CANCEL_REQUESTED",
        ),
        "SUPERSEDED",
        "supersede",
        ("superseded",),
    ),
)
EDGES = {
    (before, after): (action, guards)
    for starts, after, action, guards in RULES
    for before in starts
}


def digest(m: Message) -> str:
    return sha256(canonical(m.model_dump(mode="json"))).hexdigest()


def new_id() -> str:
    return str(uuid4())


class Handle(Message):
    accepted: Literal[True] = True
    terminal: Literal[False] = False
    tasks: tuple[str, ...]
    receipt: Digest
    cursor: int


class Submission(Message):
    key: str
    expected: int
    plan: Plan
    tasks: tuple[str, ...]


class Invocation(Message):
    artifacts: tuple[Digest, ...]
    objects: tuple[Digest, ...]
    parents: tuple[Digest, ...]
    records: tuple[str, ...]
    key: Digest


class Attempt(Message):
    id: str
    reservation: str
    worker: str
    token: Digest
    number: int
    epoch: int
    start: str
    heartbeat: str
    expiry: str
    deadline: str


class Assignment(Message):
    version: Literal["assignment/1"] = "assignment/1"
    task: str
    attempt: Attempt
    workflow: Digest
    plan: Digest
    step: Step
    invocation: Invocation
    versions: tuple[Version, ...]


class Ticket(Message):
    task: str
    attempt: str
    epoch: int
    generation: int
    revision: int
    worker: str
    token: bytes


class Job(Message):
    id: str
    workflow: Digest
    step: str
    state: str = "WAITING"
    decision: Digest | None = None
    attempt: Attempt | None = None
    invocation: Invocation | None = None
    output: Digest | None = None
    reason: str | None = None
    retry_at: str | None = None
    reserved: bool = False
    winner: Digest | None = None
    anchored: bool = False


class Change(Message):
    version: Literal["scheduler/1"] = "scheduler/1"
    time: str
    epoch: int
    head: Digest
    prior: Digest | None
    item: Submission | Job
    evidence: Digest | None = None
    transition: str | None = None


def transition(codec: Codec, actor: str, plan: Plan, before: Job, event: Change) -> str | None:
    """Reconstruct the ordered T00 proofs from the immutable delta and its original cut."""
    item = event.item
    assert isinstance(item, Job)
    if item.state == before.state:
        return None
    require((before.state, item.state) in EDGES, "INVALID_TRANSITION")
    action, guards = EDGES[before.state, item.state]
    schema = codec.make(
        "FormatSchema",
        dict(
            name="scheduler.guard",
            version="1",
            kind="json",
            definition=sha256(b"scheduler.guard/1").hexdigest(),
            columns=[],
        ),
    )
    rows = []
    for guard in guards:
        statement = canonical(
            dict(
                version="scheduler.guard/1",
                actor=actor,
                entity=item.id,
                revision=plan.revision,
                scope=plan.scope,
                action=action,
                guard=guard,
                decision=True,
                before=digest(before),
                delta=digest(event.model_copy(update={"transition": None})),
            )
        )
        obj = codec.make(
            "ObjectReference",
            dict(
                content_sha256=sha256(statement).hexdigest(),
                byte_length=len(statement),
                media_type="application/json",
                format_schema=schema.digest,
                tree_manifest=None,
            ),
        )
        source = codec.make(
            "SourceRecord",
            dict(
                source="fixture",
                actor_id=actor,
                original=obj.digest,
                attribution="observed",
                recorded_at=event.time,
            ),
        )
        evidence = codec.make(
            "Evidence",
            dict(fact="observed", verified_by=actor, source=source.digest, artifact=obj.digest),
        )
        rows.append(dict(guard=guard, proof=evidence.digest))
    return codec.make(
        "TaskTransition",
        dict(
            entity_id=item.id,
            revision=plan.revision,
            before=before.state,
            after=item.state,
            action=action,
            evidence=rows,
        ),
    ).raw.decode()


def usage(steps: list[tuple[Step, Job]], *, retry: str | None = None) -> Limits:
    # Hold the full profile per attempt, even if the measured charge was lower.
    # A retry deadline survives requeue and blocking. Lease consumes this promise
    # by clearing the deadline and incrementing the attempt number atomically.
    counts = []
    for step, job in steps:
        promised = job.id == retry or (job.retry_at is not None and job.state not in TERMINAL)
        counts.append((step.limits, job.attempt.number + int(promised) if job.attempt else 1))
    live = [s.limits for s, j in steps if j.reserved]
    return Limits(
        cpu=sum(cap.cpu * n for cap, n in counts),
        wall=sum(cap.wall * n for cap, n in counts),
        storage=sum(cap.storage * n for cap, n in counts),
        output=sum(cap.output * n for cap, n in counts),
        memory=sum(cap.memory for cap in live),
        parallel=len(live),
    )


class State:
    def __init__(self) -> None:
        self.jobs: dict[str, Job] = {}
        self.plans: dict[str, Plan] = {}
        self.steps: dict[str, Step] = {}
        self.ids: dict[tuple[str, str], str] = {}
        self.results: dict[tuple[str, str, str], tuple[Submission, Handle]] = {}
        self.history: dict[str, list[Change]] = {}
        self.revision = 0
        self.time = ""
        self.head: str | None = None

    def admit(self, actor: str, item: Submission, receipt: str) -> None:
        p = item.plan
        key = (actor, p.scope, item.key)
        require(key not in self.results and p.workflow not in self.plans, "DUPLICATE_ID")
        require(
            all(
                (old.identity, old.revision) != (p.identity, p.revision)
                for old in self.plans.values()
            ),
            "IDENTITY_CONFLICT",
        )
        require(item.expected == self.revision, "STALE_REVISION")
        require(len(item.tasks) == len(p.steps), "INCOMPLETE_CLOSURE")
        self.plans[p.workflow] = p
        for task, step in zip(item.tasks, p.steps, strict=True):
            require(task not in self.jobs, "DUPLICATE_ID")
            self.ids[p.workflow, step.id] = task
            self.jobs[task] = Job(id=task, workflow=p.workflow, step=step.id)
            self.steps[task] = step
            self.history[task] = []
        self.results[key] = (
            item,
            Handle(tasks=item.tasks, receipt=receipt, cursor=self.revision + 1),
        )

    def budget(self, plan: Plan) -> None:
        selected = [j for j in self.jobs.values() if self.plans[j.workflow].study == plan.study]
        require(
            all(self.plans[j.workflow].limits == plan.limits for j in selected), "SCOPE_CHANGED"
        )
        require(
            covers(plan.limits, usage([(self.steps[j.id], j) for j in selected])), "BUDGET_EXCEEDED"
        )

    def retry_fits(self, job: Job) -> bool:
        plan = self.plans[job.workflow]
        tasks = [
            (self.steps[j.id], j)
            for j in self.jobs.values()
            if self.plans[j.workflow].study == plan.study
        ]
        return covers(plan.limits, usage(tasks, retry=job.id))

    def apply(self, codec: Codec, actor: str, event: Change) -> None:
        require(event.prior == self.head and event.time >= self.time, "UNKNOWN_HISTORY")
        item = event.item
        if isinstance(item, Submission):
            self.admit(actor, item, digest(event))
            plan = item.plan
        else:
            old = self.jobs[item.id]
            plan = self.plans[old.workflow]
            require((item.workflow, item.step) == (old.workflow, old.step), "INVALID_TRANSITION")
            renewal = item.state == old.state and item.state in {"LEASED", "RUNNING"}
            if renewal:
                require(
                    old.attempt
                    and item.attempt
                    and old.attempt.epoch == event.epoch
                    and old.attempt.heartbeat <= item.attempt.heartbeat < old.attempt.expiry
                    and item.attempt.expiry <= old.attempt.deadline
                    and old.attempt.model_copy(
                        update=dict(heartbeat=item.attempt.heartbeat, expiry=item.attempt.expiry)
                    )
                    == item.attempt,
                    "STALE_LEASE",
                )
            cleanup = item.state == old.state == "SUPERSEDED" and old.reserved and not item.reserved
            require(
                renewal or cleanup or (old.state, item.state) in EDGES,
                "INVALID_TRANSITION",
            )
            require(
                event.transition == transition(codec, actor, plan, old, event), "UNKNOWN_HISTORY"
            )
            require(item.winner is None and not item.anchored, "INVALID_RESULT")
            require(old.invocation is None or old.invocation == item.invocation, "RETRY_DEVIATION")
            if item.state == "LEASED" and not renewal:
                require(
                    item.attempt
                    and item.attempt.epoch == event.epoch
                    and item.attempt.number == (old.attempt.number + 1 if old.attempt else 1)
                    and item.attempt.number <= self.steps[item.id].attempts,
                    "ATTEMPT_CONFLICT",
                )
            elif not renewal:
                require(old.attempt == item.attempt, "ATTEMPT_CONFLICT")
            self.jobs[item.id] = item
            self.history[item.id].append(event)
        self.budget(plan)
        self.revision += 1
        self.time = event.time
        self.head = digest(event)

    def refresh(self, store: Store, actor: str) -> None:
        for revision, who, raw in store.domain_history(STREAM, self.revision):
            require(revision == self.revision + 1 and actor == who, "UNKNOWN_HISTORY")
            event = Change.model_validate_json(raw)
            self.apply(store.codec, who, event)
            if isinstance(event.item, Job) and event.item.state == "STAGING":
                self.project(store, event.item)
        require(store.domain_read(STREAM)[0] == self.revision, "STALE_REVISION")
        for j in self.jobs.values():
            if j.state == "STAGING" or (j.winner and not j.anchored):
                self.project(store, j)

    def project(self, store: Store, j: Job) -> None:
        result = store.winner(j.id, self.plans[j.workflow].revision)
        # Earlier interrupted stages are historical attempts, never the later winner.
        if result and j.attempt and result[0] == j.attempt.id:
            self.jobs[j.id] = j.model_copy(
                update=dict(
                    state="SUCCEEDED",
                    reserved=False,
                    winner=result[1],
                    anchored=result[3] == "ANCHORED",
                )
            )
