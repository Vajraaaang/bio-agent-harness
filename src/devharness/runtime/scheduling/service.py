"""Privileged, public-only local scheduler. One owner epoch, durable versioned deltas."""

from collections.abc import Iterator
from contextlib import contextmanager
from copy import copy
from hashlib import sha256
from hmac import compare_digest
from secrets import token_bytes
from threading import RLock
from typing import Literal, Protocol

from pydantic import ValidationError

from devharness.custody.v3.codec import Refusal, canonical, require, timestamp
from devharness.custody.v3.graph import Proposal, Publication
from devharness.custody.v3.ledger import Prefix
from devharness.custody.v3.store import Scheduled
from devharness.runtime.eligibility.service import Coordinator
from devharness.runtime.publication import fixture
from devharness.runtime.resources.budget import Reservations
from devharness.runtime.workflows.template import (
    EligibilityChecks,
    Plan,
    Template,
    check_port,
    compile_plan,
    eligible,
    plus,
    verify_grant,
)

from .model import (
    ACTIVE,
    STREAM,
    TERMINAL,
    Assignment,
    Attempt,
    Change,
    Handle,
    Job,
    State,
    Submission,
    Ticket,
    new_id,
    transition,
)


class Evidence(Protocol):
    """Trusted local verifier. No client booleans confer approval, cleanup or retry."""

    def confirm(self, kind: str, job: Job, subject: str) -> bool: ...


class Scheduler:
    def __init__(self, coordinator: Coordinator, evidence: Evidence, *, epoch: int):
        self.coordinator = coordinator
        self._checks = EligibilityChecks(coordinator)
        self.store = coordinator.store
        self.port = check_port(self.store)
        self.actor = self.port.principal.actor
        self.evidence = evidence
        self.epoch = epoch
        self._state = State()
        self._lock = RLock()
        with self._command("attach"):
            pass

    def now(self) -> str:
        return timestamp(self.port.clock())

    @contextmanager
    def _command(self, subject: str) -> Iterator[Prefix]:
        key = sha256(subject.encode()).hexdigest()
        with self._lock:
            try:
                cut = self.store.prefix()
                require(self.port.authorize(self.actor, "domain", key), "FORBIDDEN")
                require(self.store.epoch() == self.epoch, "STALE_LEASE")
                try:
                    self._state.refresh(self.store, self.actor)
                except (ValidationError, KeyError) as exc:
                    raise Refusal("UNKNOWN_HISTORY") from exc
                require(self.now() >= self._state.time, "STALE_LEASE")
                require(cut == self.store.prefix(), "STALE_REVISION")
                yield cut
            except Refusal as exc:
                self.store.domain_refusal(self.actor, key, str(exc))
                raise

    def _job(self, task: str) -> Job:
        if task not in self._state.jobs:
            raise Refusal("REFERENCE_MISSING")
        return self._state.jobs[task]

    def _current(self, plan: Plan, job: Job | None = None) -> None:
        require(self.store.eligibility is self.coordinator, "SCOPE_FENCED")
        require(not self.store.domain_read("authority")[0], "WITNESS_UNCERTAIN")
        eligible(self.coordinator, plan, job.invocation.artifacts if job and job.invocation else ())
        verify_grant(self.port, plan)

    def _save(
        self,
        cut: Prefix,
        item: Submission | Job,
        *,
        live: bool = False,
        evidence: str | None = None,
        kind: str = "",
        previous: Job | None = None,
    ) -> Change:
        if kind:
            require(previous is not None and evidence is not None, "EVIDENCE_REQUIRED")
            self.store.codec.validate("D", evidence)
        state = self._state
        change = Change(
            time=self.now(),
            epoch=self.epoch,
            head=cut.journal,
            prior=state.head,
            item=item,
            evidence=evidence,
        )
        # Validate and reserve on a private projection. A lost commit reply simply replays.
        next_state = copy(state)
        next_state.jobs = state.jobs.copy()
        next_state.plans = state.plans.copy()
        next_state.steps = state.steps.copy()
        next_state.ids = state.ids.copy()
        next_state.results = state.results.copy()
        next_state.history = state.history.copy()
        if isinstance(item, Job):
            next_state.history[item.id] = state.history[item.id].copy()
            wire = transition(
                self.store.codec,
                self.actor,
                state.plans[item.workflow],
                state.jobs[item.id],
                change,
            )
            change = change.model_copy(update=dict(transition=wire))
        next_state.apply(self.store.codec, self.actor, change)

        plan = item.plan if isinstance(item, Submission) else state.plans[item.workflow]
        items = item.invocation.artifacts if isinstance(item, Job) and item.invocation else ()
        # All T02 locking precedes BEGIN IMMEDIATE. retained=cut also fences any
        # intervening correction, version advance or protected enrollment.
        recheck = self._checks.prepare(plan, items) if live else None

        def guard() -> bool:
            if evidence is not None and previous is not None:
                require(
                    self.evidence.confirm(kind, previous, evidence) is True, "EVIDENCE_REQUIRED"
                )
            if recheck is not None:
                recheck()
                verify_grant(self.port, plan)
                if isinstance(item, Job) and item.attempt and item.state in ACTIVE:
                    expiry = item.attempt.expiry
                    if previous and previous.attempt:
                        expiry = min(expiry, previous.attempt.expiry)
                    require(
                        item.attempt.epoch == self.epoch
                        and item.attempt.heartbeat <= self.now() < expiry,
                        "STALE_LEASE",
                    )
            return True

        self.store.domain_compare_exchange(
            self.actor,
            STREAM,
            state.revision,
            canonical(change.model_dump(mode="json")),
            retained=cut,
            guard=guard,
        )
        self._state = next_state
        return change

    @property
    def revision(self) -> int:
        with self._command("revision"):
            return self._state.revision

    def submit(self, key: str, expected: int, spec: Template) -> Handle:
        try:
            return self._submit(key, expected, spec)
        except Refusal as exc:
            if str(exc) not in {"STALE_REVISION", "SCOPE_CHANGED"}:
                raise
            # The journal may advance during T02 validation or at the writer.
            # Reauthorize an identical receipt only, never retry a fresh admission.
            return self._submit(key, expected, spec, replay_only=True)

    def _submit(
        self, key: str, expected: int, spec: Template, *, replay_only: bool = False
    ) -> Handle:
        with self._command(key) as cut:
            self.store.codec.validate("I", key)
            self.store.codec.validate("U", expected)
            try:
                plan = compile_plan(self.store, Template.model_validate(spec))
            except ValidationError as exc:
                raise Refusal("INVALID_SCHEMA") from exc
            identity = (self.actor, plan.scope, key)
            prior = self._state.results.get(identity)
            if prior:
                require(prior[0].plan == plan and prior[0].expected == expected, "KEY_CONFLICT")
                require(self.port.authorize(self.actor, "replay", prior[1].receipt), "FORBIDDEN")
                self._current(plan)
                require(self.store.prefix() == cut, "STALE_REVISION")
                return prior[1]
            self._current(plan)
            require(not replay_only, "STALE_REVISION")
            item = Submission(
                key=key, expected=expected, plan=plan, tasks=tuple(new_id() for _ in plan.steps)
            )
            self._save(cut, item, live=True)
            return self._state.results[identity][1]

    def status(self, task: str) -> Job:
        with self._command(task):
            return self._job(task)

    def history(self, task: str, offset: int = 0) -> tuple[Change, ...]:
        with self._command(task):
            self._job(task)
            require(offset >= 0)
            return tuple(self._state.history[task][offset : offset + 100])

    def _parents(self, job: Job) -> list[Job]:
        return [
            self._job(self._state.ids[job.workflow, i.step])
            for i in self._state.steps[job.id].sources
            if i.step
        ]

    def queue(self, task: str) -> Job:
        with self._command(task) as cut:
            j = self._job(task)
            require(j.state in {"WAITING", "RETRY_WAIT", "BLOCKED"}, "INVALID_TRANSITION")
            plan = self._state.plans[j.workflow]
            parents = self._parents(j)
            reason = None
            inv = j.invocation
            if any(
                p.state in (TERMINAL - {"SUCCEEDED"}) | {"BLOCKED", "CANCEL_REQUESTED"}
                for p in parents
            ):
                state = "BLOCKED"
                reason = "INPUT_UNAVAILABLE"
            elif j.state == "BLOCKED":
                self._current(plan, j)
                state = "WAITING"
            elif j.step in plan.spec.human and not j.decision:
                state = "WAITING_APPROVAL"
            else:
                require(all(p.anchored for p in parents), "INPUT_UNAVAILABLE")
                require(not j.retry_at or j.retry_at <= self.now(), "RETRY_TOO_EARLY")
                inv = inv or fixture.resolve(
                    self.coordinator, self._state, plan, self._state.steps[task], cut
                )
                state = "READY"
            result = j.model_copy(update=dict(state=state, reason=reason, invocation=inv))
            if result != j:
                self._save(cut, result, live=state != "BLOCKED")
            return result

    def approve(self, task: str, decision: str) -> None:
        with self._command(task) as cut:
            j = self._job(task)
            require(j.state == "WAITING_APPROVAL", "NO_PENDING_DECISION")
            self._save(
                cut,
                j.model_copy(update=dict(state="WAITING", decision=decision)),
                live=True,
                kind="decision",
                evidence=decision,
                previous=j,
            )

    def lease(self, task: str, worker: str) -> Ticket:
        with self._command(task) as cut:
            self.store.codec.validate("I", worker)
            j = self._job(task)
            require(j.state == "READY" and j.invocation, "INVALID_TRANSITION")
            require(
                not any(
                    x.reserved and x.attempt and x.attempt.worker == worker
                    for x in self._state.jobs.values()
                ),
                "BUDGET_EXCEEDED",
            )
            plan = self._state.plans[j.workflow]
            step = self._state.steps[task]
            require(
                worker != self.actor
                and all(
                    self.store.codec.decode(r.encode()).payload["actor_id"] != worker
                    for r in plan.approvals
                ),
                "ROLE_CONFLICT",
            )
            now = self.now()
            require(not j.retry_at or now >= j.retry_at, "RETRY_TOO_EARLY")
            token = token_bytes(32)
            deadline = plus(now, step.limits.wall)
            a = Attempt(
                id=new_id(),
                worker=worker,
                token=sha256(token).hexdigest(),
                reservation=new_id(),
                number=j.attempt.number + 1 if j.attempt else 1,
                epoch=self.epoch,
                start=now,
                heartbeat=now,
                deadline=deadline,
                expiry=min(deadline, plus(now, 90)),
            )
            self._save(
                cut,
                j.model_copy(
                    update=dict(
                        state="LEASED",
                        attempt=a,
                        output=None,
                        reserved=True,
                        reason=None,
                        retry_at=None,
                    )
                ),
                live=True,
            )
            return Ticket(
                task=task,
                attempt=a.id,
                epoch=self.epoch,
                generation=a.number,
                revision=plan.revision,
                worker=worker,
                token=token,
            )

    def _worker(self, t: Ticket, states: set[str]) -> tuple[Job, Plan, Attempt]:
        j = self._job(t.task)
        p = self._state.plans[j.workflow]
        a = j.attempt
        if not a:
            raise Refusal("STALE_LEASE")
        require(
            j.state in states
            and a.id == t.attempt
            and p.revision == t.revision
            and a.epoch == self.epoch == t.epoch
            and t.generation == a.number
            and a.worker == t.worker
            and type(t.token) is bytes
            and len(t.token) == 32
            and compare_digest(a.token, sha256(t.token).hexdigest())
            and a.heartbeat <= self.now() < a.expiry,
            "STALE_LEASE",
        )
        self._current(p, j)
        return j, p, a

    def assignment(self, t: Ticket) -> Assignment:
        """Trusted T10 host can prepare the exact launch and verification binding."""
        with self._command(t.task):
            j, plan, a = self._worker(t, ACTIVE)
            assert j.invocation
            return Assignment(
                task=t.task,
                attempt=a,
                workflow=plan.workflow,
                plan=plan.spec.plan,
                step=self._state.steps[t.task],
                invocation=j.invocation,
                versions=plan.versions,
            )

    def heartbeat(self, t: Ticket) -> None:
        with self._command(t.task) as cut:
            j, _, a = self._worker(t, {"LEASED", "RUNNING"})
            now = self.now()
            renewed = a.model_copy(
                update=dict(heartbeat=now, expiry=min(a.deadline, plus(now, 90)))
            )
            self._save(cut, j.model_copy(update=dict(attempt=renewed)), live=True, previous=j)

    def dispatch(self, t: Ticket) -> tuple[bytes, ...]:
        with self._command(t.task) as cut:
            j, p, _ = self._worker(t, {"LEASED"})
            assert j.invocation
            snapshot = fixture.snapshot(self.store, p, j.invocation)
            self._save(cut, j.model_copy(update=dict(state="RUNNING")), live=True)
            return snapshot

    def stage(self, t: Ticket, value: bytes) -> None:
        with self._command(t.task):
            j, p, a = self._worker(t, {"RUNNING"})
            assert j.invocation
        output = fixture.stage_bytes(self.store, p, j.invocation, value, a.expiry)
        with self._command(t.task) as cut:
            current, _, _ = self._worker(t, {"RUNNING"})
            self._save(
                cut, current.model_copy(update=dict(state="STAGING", output=output)), live=True
            )

    def publish(
        self, t: Ticket, proposal: Proposal, scope_revision: int, *, manifest: str | None = None
    ) -> str:
        with self._command(t.task) as cut:
            j, p, a = self._worker(t, {"STAGING"})
            assert j.invocation
            if len(j.invocation.objects) > 1:
                require(
                    manifest is not None
                    and self.evidence.confirm("ordered_manifest", j, manifest) is True,
                    "INPUT_MISMATCH",
                )
            step = self._state.steps[t.task]

            backend, usage, grant = fixture.execution(self.store, p, step, j)

            def guard(pub: Publication) -> None:
                require(pub.attempt["backend"] == backend, "ATTEMPT_CONFLICT")
                if grant is not None:
                    require(self.port.authorize(self.actor, "authorized", grant), "FORBIDDEN")
                    require(pub.attempt["resource_usage"] == usage, "CHARGE_UNVERIFIED")
                require(
                    pub.task["id"] == j.id
                    and pub.task["revision"] == t.revision
                    and pub.task["generation"] == t.generation
                    and pub.attempt["id"] == a.id
                    and pub.command["expected_revision"] == scope_revision,
                    "ATTEMPT_CONFLICT",
                )
                if manifest is not None:
                    require(
                        self.evidence.confirm("ordered_manifest", j, manifest) is True,
                        "INPUT_MISMATCH",
                    )
                fixture.verify(pub, p, step, j)
                verify_grant(self.port, p)
                require(a.heartbeat <= self.now() < a.expiry, "STALE_LEASE")

            schedule = Scheduled(
                cut,
                self._state.revision,
                fixture.binding(self.store, p, j, scope_revision, manifest, backend=backend),
                guard,
            )
        return self.store.publish(self.actor, t.token, proposal, scheduled=schedule)

    def cancel(self, task: str) -> None:
        with self._command(task) as cut:
            j = self._job(task)
            if j.state in ("CANCEL_REQUESTED", "CANCELLED"):
                return
            self._save(
                cut, j.model_copy(update=dict(state="CANCEL_REQUESTED", reason="SCOPE_FENCED"))
            )

    def supersede(self, task: str, evidence: str) -> None:
        with self._command(task) as cut:
            j = self._job(task)
            self._save(
                cut,
                j.model_copy(update=dict(state="SUPERSEDED", reason="STALE_REVISION")),
                previous=j,
                evidence=evidence,
                kind="superseded",
            )

    def interrupt(self, task: str) -> None:
        with self._command(task) as cut:
            j = self._job(task)
            require(j.state in ACTIVE, "INVALID_TRANSITION")
            self._save(
                cut,
                j.model_copy(
                    update=dict(state="NEEDS_RECONCILIATION", reason="EXECUTION_UNVERIFIED")
                ),
            )

    def settle(
        self,
        task: str,
        attempt: str | None,
        outcome: Literal["cancelled", "superseded", "transient", "failed", "abstained"],
        evidence: str,
    ) -> Job:
        with self._command(task) as cut:
            j = self._job(task)
            require((j.attempt.id if j.attempt else None) == attempt, "ATTEMPT_CONFLICT")
            if attempt is not None:
                pending = Reservations(self.store).active()
                require(all(h.attempt != attempt for h in pending), "TERMINATION_UNVERIFIED")
            step = self._state.steps[task]
            deadline = None
            state, reason = "FAILED", "EXECUTION_UNVERIFIED"
            if j.state in ("CANCEL_REQUESTED", "SUPERSEDED"):
                state = "CANCELLED" if j.state == "CANCEL_REQUESTED" else "SUPERSEDED"
                require(outcome == state.lower(), "CANCEL_DENIED")
                reason = "SCOPE_FENCED"
            else:
                require(
                    j.state in ACTIVE | {"NEEDS_RECONCILIATION"}
                    and outcome in ("transient", "failed", "abstained"),
                    "INVALID_TRANSITION",
                )
                if outcome == "abstained":
                    state, reason = "ABSTAINED", "NOT_ESTIMABLE"
                elif outcome == "transient" and j.attempt:
                    if not self._state.retry_fits(j):
                        reason = "BUDGET_EXCEEDED"
                    elif j.attempt.number < step.attempts:
                        state, reason = "RETRY_WAIT", "OUTAGE"
                        deadline = plus(
                            self.now(), step.delay * step.factor ** (j.attempt.number - 1)
                        )
                    else:
                        reason = "RETRY_EXHAUSTED"
            result = j.model_copy(
                update=dict(state=state, reason=reason, retry_at=deadline, reserved=False)
            )
            self._save(
                cut, result, live=state == "RETRY_WAIT", previous=j, kind=outcome, evidence=evidence
            )
            return result
