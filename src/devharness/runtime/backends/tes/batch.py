"""Host-only orchestration on the T03, T09 and T10 public fixture ports."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from subprocess import SubprocessError
from tempfile import TemporaryDirectory
from time import monotonic

from pydantic import ValidationError

from devharness.custody.fs import file_lock
from devharness.custody.v3.codec import Record, Refusal, require
from devharness.custody.v3.graph import Proposal
from devharness.runtime.backends.runtime import Runtime
from devharness.runtime.backends.supervisor import Meter, supervise
from devharness.runtime.publication.fixture import snapshot
from devharness.runtime.resources.budget import Host, Reservations, capacity
from devharness.runtime.scheduling.model import (
    ACTIVE,
    Assignment,
    Handle,
    Job,
    State,
    Ticket,
    new_id,
)
from devharness.runtime.scheduling.service import Scheduler
from devharness.runtime.workflows.template import (
    EligibilityChecks,
    Template,
    eligible,
    plus,
    verify_grant,
)

from .journal import Event, Journal, Trace
from .mock import MockProvider, Order, Report, Work, acknowledgment, output_records, responses
from .policy import Permit, Scope, TransferPolicy, decode, principal, validate
from .verification import reproduce, request


class Batch:
    def __init__(self, service: Scheduler, spec: Template, provider: MockProvider):
        self.service = service
        self.store = service.store
        self.codec = self.store.codec
        self.actor = service.actor
        self.port = service.port
        principal(self.store, self.port, self.actor)
        policy = self.port.decision
        if type(policy) is not TransferPolicy or type(provider) is not MockProvider:
            raise Refusal("PROVIDER_UNQUALIFIED")
        self.policy = policy
        self.spec = Template.model_validate(spec)
        host = Host.model_validate(policy.host)
        require(
            policy.trust is self.port.trust
            and self.spec == policy.spec
            and host.backend == "local"
            and host.image is None
            and host.language == "python"
            and host.delay == 0,
            "FORBIDDEN",
        )
        self.permit = Permit.model_validate(policy.permit)
        self.provider = provider
        self.binding = policy.subject("submit")
        self._holds = Reservations(self.store, permit=(host, self.binding, spec))

    def _current(self) -> bool:
        principal(self.store, self.port, self.actor)
        require(
            self.port.decision is self.policy
            and self.service.port is self.port
            and self.port.authorize(self.actor, "domain", self.policy.subject("reconcile")),
            "FORBIDDEN",
        )
        return True

    @contextmanager
    def _call(self) -> Iterator[None]:
        with self.provider.lock:
            self._current()
            try:
                require(self.service.epoch == self.store.epoch(), "STALE_LEASE")
                yield
            except Refusal as exc:
                self.store.domain_refusal(self.actor, self.binding, str(exc))
                raise
            except ValidationError as exc:
                self.store.domain_refusal(self.actor, self.binding, "INVALID_SCHEMA")
                raise Refusal("INVALID_SCHEMA") from exc

    def _journal(self) -> Journal:
        journal = Journal(self.store, self.actor)
        require(self.service.epoch == self.store.epoch(), "STALE_LEASE")
        require(journal.time <= self.service.now(), "STALE_LEASE")
        return journal

    def _authorize(self, operation: str) -> None:
        self._current()
        require(
            self.port.authorize(self.actor, "authorized", self.policy.subject(operation)),
            "FORBIDDEN",
        )
        grant = decode(self.codec, self.permit.grant, "TransferGrant")
        require(self.service.now() < grant.payload["expires_at"], "EXPIRED")

    def describe_capabilities(self) -> Record:
        with self._call():
            request(self.codec, "describe_capabilities", self.codec.make("Empty", {}))
            return self.provider.capabilities(self.codec)

    def _capabilities(self) -> Record:
        caps = self.provider.capabilities(self.codec)
        fields = caps.payload
        require(
            fields["isolation"] == "offline"
            and fields["retention"] == fields["hard_cap"] == fields["cleanup"] == "yes",
            "PROVIDER_UNQUALIFIED",
        )
        return caps

    def _scope(self) -> Scope:
        self._authorize("preflight")
        self._capabilities()
        scope = validate(self.store, self.policy)
        verify_grant(self.port, scope.plan)
        return scope

    def _capacity(self, scope: Scope, journal: Journal) -> None:
        capacity(self.store.objects.root, self.policy.host, scope.profile, self._holds.active())
        journal.capacity(scope.plan.study, scope.budget.raw.decode(), scope.profile.wall_seconds)

    def admit(self, key: str, expected: int) -> Handle:
        with self._call():
            scope = self._scope()
            self._authorize("submit")
            state = State()
            state.refresh(self.store, self.actor)
            if (self.actor, scope.plan.scope, key) not in state.results:
                self._capacity(scope, self._journal())
            return self.service.submit(key, expected, self.spec)

    def _assignment(self, t: Ticket, scope: Scope) -> Assignment:
        a = self.service.assignment(t)
        plan = scope.plan
        require(
            a.plan == plan.spec.plan
            and a.workflow == plan.workflow
            and a.step == plan.steps[0]
            and a.invocation.artifacts == plan.roots
            and a.invocation.objects == plan.objects
            and not a.invocation.parents
            and a.versions == plan.versions,
            "ATTEMPT_CONFLICT",
        )
        operator = decode(self.codec, self.permit.approval, "Attestation")
        require(t.worker != operator.payload["actor_id"], "ROLE_CONFLICT")
        return a

    def _order(self, scope: Scope, a: Assignment, key: str) -> Order:
        self.codec.validate("I", key)
        return Order(
            task=a.task,
            attempt=a.attempt.id,
            reservation=a.attempt.reservation,
            study=scope.plan.study,
            budget=scope.budget.raw.decode(),
            profile=scope.profile,
            permit=self.permit,
            binding=self.binding,
            invocation=a.invocation.key,
            environment=a.step.environment,
            content=scope.content,
            schema_id=scope.schema,
            port=a.step.outputs[0],
            capabilities=self._capabilities().raw.decode(),
            key=key,
            identity=new_id(),
            duration=self.provider.duration,
        )

    def preflight(self, ticket: Ticket) -> Record:
        with self._call():
            scope = self._scope()
            a = self._assignment(ticket, scope)
            require(self.service.status(a.task).state == "LEASED", "STALE_LEASE")
            self._capacity(scope, self._journal())
            request(self.codec, "preflight", self._order(scope, a, new_id()).records(self.codec)[1])
            return eligible(self.service.coordinator, scope.plan, a.invocation.artifacts)

    def _live(self, scope: Scope, t: Ticket, state: str) -> Callable[[], bool]:
        a = self._assignment(t, scope)
        require(self.service.status(t.task).state == state, "STALE_LEASE")
        recheck = EligibilityChecks(self.service.coordinator).prepare(
            scope.plan, a.invocation.artifacts
        )

        def current() -> bool:
            recheck()
            verify_grant(self.port, scope.plan)
            self._capabilities()
            self._authorize("submit")
            require(a.attempt.heartbeat <= self.service.now() < a.attempt.expiry, "STALE_LEASE")
            return True

        return current

    def _interrupt(self, order: Order) -> None:
        j = self.service.status(order.task)
        if j.state in ACTIVE and j.attempt and j.attempt.id == order.attempt:
            self.service.interrupt(order.task)

    def _transfer(self, order: Order, now: str, payload: bytes) -> Report:
        mock, codec = self.provider, self.codec
        require(
            type(payload) is bytes
            and len(payload) == 1
            and sha256(payload).hexdigest() == order.content,
            "INPUT_MISMATCH",
        )
        intent = order.records(codec)[2].digest
        mock.transfers += 1
        # No duplicate suppression. An accidental second submit really creates another job.
        mock.submissions += 1
        jobs = mock.jobs.setdefault(intent, [])
        for _ in range(2 if mock.duplicate_job else 1):
            result = bytes([(payload[0] + 1) % 256])
            jobs.append(
                Work(
                    order.attempt,
                    new_id(),
                    now,
                    plus(now, order.duration),
                    plus(now, order.profile.wall_seconds),
                    result,
                    output_records(codec, order, result),
                )
            )
        return acknowledgment(codec, intent, None if mock.lost_ack else jobs[0].identity)

    def submit(self, ticket: Ticket, idempotency_key: str) -> Record:
        with self._call():
            scope = self._scope()
            self._authorize("submit")
            journal = self._journal()
            a = self._assignment(ticket, scope)
            order = self._order(scope, a, idempotency_key)
            prior = journal.keys.get(order.key)
            if prior:
                trace = journal.traces[prior]
                require(
                    trace.order == order.model_copy(update={"identity": trace.order.identity}),
                    "KEY_CONFLICT",
                )
                if not trace.ack or trace.dispute:
                    raise Refusal("RECONCILE_FIRST")
                return trace.ack.record(self.codec)
            require(order.attempt not in journal.attempts, "RECONCILE_FIRST")
            self._capacity(scope, journal)
            _, check, intent, payload = order.records(self.codec)
            journal.append(
                Event(
                    action="reserve",
                    intent=intent.digest,
                    order=order,
                    at=self.service.now(),
                    request=request(self.codec, "preflight", check).digest,
                ),
                self._live(scope, ticket, "LEASED"),
            )
            self._holds.reserve(a, scope.profile, self.policy.host, self.binding)
            values = self.service.dispatch(ticket)
            recorded = self._journal()
            handoff = recorded.append(
                Event(
                    action="handoff",
                    intent=intent.digest,
                    at=self.service.now(),
                    request=request(self.codec, "submit", payload).digest,
                ),
                self._live(scope, ticket, "RUNNING"),
            )
            # No I/O in the writer. Recheck after the durable handoff and before copying.
            self._live(scope, ticket, "RUNNING")()
            assert handoff.sent
            reply = self._transfer(order, handoff.sent, values[0])
            self._journal().append(
                Event(
                    action="ack",
                    intent=intent.digest,
                    reply=reply,
                    at=self.service.now(),
                ),
                self._current,
            )
            result = reply.record(self.codec)
            if result.payload["status"] == "unknown":
                self._interrupt(order)
            return result

    def intent(self, attempt: str) -> Record:
        """Recover the immutable request after a crash without a client receipt."""
        with self._call():
            book = self._journal()
            key = book.attempts.get(attempt)
            if not key:
                raise Refusal("REFERENCE_MISSING")
            trace = book.traces[key]
            require(trace.order.binding == self.binding, "FORBIDDEN")
            return trace.order.records(self.codec)[2]

    def balance(self) -> tuple[int, int]:
        """Simulated cost only. Return (charged, outstanding) in integer XTS millionths."""
        with self._call():
            book = self._journal()
            for trace in book.traces.values():
                if trace.order.binding == self.binding:
                    return book.balance(trace.order.study)
            return 0, 0

    def _find(self, book: Journal, identity: str, *, intent: bool = False) -> Trace:
        key = identity if intent else book.ids.get(identity)
        if not key or key not in book.traces:
            raise Refusal("REFERENCE_MISSING")
        trace = book.traces[key]
        require(trace.order.binding == self.binding, "FORBIDDEN")
        require(not trace.dispute, "RECONCILE_FIRST")
        return trace

    def _job(self, trace: Trace) -> Job:
        order = trace.order
        job = self.service.status(order.task)
        require(
            job.attempt
            and job.attempt.id == order.attempt
            and job.attempt.reservation == order.reservation
            and job.invocation
            and job.invocation.key == order.invocation,
            "ATTEMPT_CONFLICT",
        )
        return job

    def _observe(self, verb: str, identity: str) -> tuple[Trace, Record]:
        book = self._journal()
        lookup = verb == "reconcile"
        trace = self._find(book, identity, intent=lookup)
        order = trace.order
        payload = (
            self.codec.make("Reconcile", dict(submission_intent=trace.intent))
            if lookup
            else self.codec.make("ProviderIdentity", dict(provider_task_id=identity))
        )
        key = request(self.codec, verb, payload).digest
        if trace.charge is not None and trace.latest:
            return trace, trace.latest.record(self.codec)
        require(trace.sent, "RECONCILE_FIRST")
        job = self._job(trace)
        jobs = self.provider.jobs.get(trace.intent, [])
        if not jobs or (lookup and self.provider.delay_lookup):
            self._interrupt(order)
            return trace, acknowledgment(self.codec, trace.intent, None).record(self.codec)
        replies: tuple[Report, ...] = ()
        try:
            require(len(jobs) == 1, "INTENT_CONFLICT")
            work = jobs[0]
            require(work.attempt == order.attempt, "ATTEMPT_CONFLICT")
            require(
                not trace.provider_id or trace.provider_id == work.identity, "IDENTITY_CONFLICT"
            )
            now = self.service.now()
            work.update(now, verb, self.provider)
            replies = responses(self.provider, self.codec, order, work)
            require(len(set(replies)) == 1, "INTENT_CONFLICT")
            row = replies[0]
            result = row.record(self.codec)
            if trace.latest != row:
                book.append(
                    Event(
                        action="observe",
                        intent=trace.intent,
                        reply=row,
                        request=key,
                        at=now,
                    ),
                    self._current,
                )
        except Refusal as exc:
            if str(exc) not in ("STALE_REVISION", "STALE_LEASE", "FORBIDDEN"):
                self._journal().append(
                    Event(
                        action="dispute",
                        intent=trace.intent,
                        reason=str(exc),
                        rejected=replies,
                        candidates=tuple(j.identity for j in jobs[:2]),
                        at=self.service.now(),
                        request=key,
                    ),
                    self._current,
                )
                self._interrupt(order)
            raise
        if result.payload["status"] in ("failed", "cancelled") and job.state in ACTIVE:
            self._interrupt(order)
        return trace, result

    def inspect(self, provider_task_id: str) -> Record:
        with self._call():
            return self._observe("inspect", provider_task_id)[1]

    def reconcile(self, submission_intent: str) -> Record:
        with self._call():
            return self._observe("reconcile", submission_intent)[1]

    def retrieve_checkpoint(self, provider_task_id: str) -> Record:
        """The mock advertises no chunks. The response always has a null checkpoint."""
        with self._call():
            return self._observe("retrieve_checkpoint", provider_task_id)[1]

    def cancel(self, provider_task_id: str) -> Record:
        with self._call():
            trace = self._find(self._journal(), provider_task_id)
            job = self._job(trace)
            if job.state != "SUPERSEDED":
                self.service.cancel(job.id)
            return self._observe("cancel", provider_task_id)[1]

    def _worker(self, scope: Scope, ticket: Ticket, source: bytes, meter: Meter) -> bytes:
        """Run only T10's fixed offline byte verifier. No provider bytes enter its arguments."""

        def check() -> None:
            self._authorize("submit")
            self.service.assignment(ticket)

        scratch = TemporaryDirectory(dir=self.store.objects.root, prefix=f"t10-{ticket.attempt}-")
        root = Path(scratch.name)
        meter.scratch = root.name
        try:
            return supervise(self.policy.host, (source,), root, scope.profile, meter, check)
        finally:
            terminated = meter.cleaned
            meter.cleaned = False
            try:
                scratch.cleanup()
                meter.cleaned = terminated and Runtime.absent(root)
            except OSError as exc:
                raise Refusal("TERMINATION_UNVERIFIED") from exc

    def _stage(self, ticket: Ticket, scope: Scope, trace: Trace, reply: Report) -> None:
        a = self._assignment(ticket, scope)
        (source,) = snapshot(self.store, scope.plan, a.invocation)
        self._live(scope, ticket, "RUNNING")()
        (work,) = self.provider.jobs[trace.intent]
        data = work.result
        if data is None:
            raise Refusal("OUTPUT_MISSING")
        if self.provider.corrupt:
            data = b""
        expected = reproduce(self.codec, trace.order, reply, source, data)
        # A crash after this marker must not let provider cleanup clear a
        # potentially live local verifier. Keep both holds on a missing receipt.
        self._journal().append(
            Event(action="verify", intent=trace.intent, at=self.service.now()),
            self._live(scope, ticket, "RUNNING"),
        )
        start = monotonic()
        remaining = datetime.fromisoformat(a.attempt.deadline) - datetime.fromisoformat(
            self.service.now()
        )
        meter = Meter(start, start + min(scope.profile.wall_seconds, remaining.total_seconds()))
        error: str | None = "EXECUTION_UNVERIFIED"
        local = None
        try:
            actual = self._worker(scope, ticket, source, meter)
            require(meter.cleaned, "TERMINATION_UNVERIFIED")
            meter.enforce(scope.profile)
            require(actual == expected and meter.peak > 0, "INVALID_RESULT")
            local, error = actual, None
        except Refusal as exc:
            error = str(exc)
            raise
        except (OSError, SubprocessError) as exc:
            raise Refusal("EXECUTION_UNVERIFIED") from exc
        finally:
            usage = meter.receipt(ticket.attempt, local, error)
            self._journal().append(
                Event(action="meter", intent=trace.intent, local=usage, at=self.service.now()),
                self._current,
            )
        self._authorize("submit")
        self.service.stage(ticket, local)

    def retrieve_outputs(self, provider_task_id: str, ticket: Ticket) -> Record:
        with self._call():
            scope = self._scope()
            self._authorize("submit")
            self._assignment(ticket, scope)
            trace = self._find(self._journal(), provider_task_id)
            require(trace.order.attempt == ticket.attempt, "ATTEMPT_CONFLICT")
            trace, result = self._observe("retrieve_outputs", provider_task_id)
            if result.payload["status"] != "succeeded" or trace.local:
                return result
            assert trace.latest
            try:
                self._stage(ticket, scope, trace, trace.latest)
                self._journal().append(
                    Event(
                        action="stage",
                        intent=trace.intent,
                        at=self.service.now(),
                    ),
                    self._live(scope, ticket, "STAGING"),
                )
            except Refusal:
                self._interrupt(trace.order)
                raise
            return result

    def _unsent_job(self, trace: Trace) -> Job:
        """Find the original fence, even after T09 replaces the task's current attempt."""
        require(trace.sent is None, "RECONCILE_FIRST")
        order = trace.order
        offset = 0
        while page := self.service.history(order.task, offset):
            for change in page:
                job = change.item
                if not isinstance(job, Job) or not job.attempt or job.attempt.id != order.attempt:
                    continue
                require(
                    job.id == order.task
                    and job.attempt.reservation == order.reservation
                    and job.invocation
                    and job.invocation.key == order.invocation,
                    "ATTEMPT_CONFLICT",
                )
                # An interruption or cancellation latches the fence. A direct
                # settlement can also precede the T10 hold. A later lease never
                # restores this attempt's authority in the T09 step-restart model.
                if job.state in {
                    "CANCEL_REQUESTED",
                    "SUPERSEDED",
                    "NEEDS_RECONCILIATION",
                    "CANCELLED",
                    "ABSTAINED",
                    "FAILED",
                    "RETRY_WAIT",
                }:
                    return job
            offset += len(page)
        raise Refusal("RECONCILE_FIRST")

    def _confirm(self, trace: Trace, job: Job, proof: str) -> bool:
        evidence = self.service.evidence
        if not trace.sent:
            require(evidence.confirm("no_handoff", job, trace.intent) is True, "EVIDENCE_REQUIRED")
        return evidence.confirm("cleanup", job, proof) is True

    def _settle(self, book: Journal, trace: Trace) -> Trace:
        # The independent evidence adapter checks the *same* bill and physical
        # cleanup before releasing any part of the maximum. No network or DB
        # access in the evidence callback.
        job = self._job(trace) if trace.sent else self._unsent_job(trace)
        proof = trace.proof(self.codec)

        def verified() -> bool:
            self._current()
            require(self._confirm(trace, job, proof), "EVIDENCE_REQUIRED")
            return True

        return book.append(
            Event(
                action="close" if trace.sent else "withdraw",
                intent=trace.intent,
                at=self.service.now(),
                proof=proof,
                final=trace.final(self.codec),
            ),
            verified,
        )

    def _release(self, trace: Trace) -> None:
        """Recoverable second commit. An interrupted release leaves the T10 hold active."""
        order = trace.order
        item = self._holds.history().get(order.attempt)
        require(trace.receipt and trace.charge is not None, "CHARGE_UNVERIFIED")
        assert trace.receipt
        if not item:
            require(not trace.sent, "TERMINATION_UNVERIFIED")
            return
        require(
            item.hold.task == order.task
            and item.hold.binding == order.binding
            and item.hold.reservation == order.reservation
            and item.hold.invocation == order.invocation,
            "ATTEMPT_CONFLICT",
        )
        if item.usage or item.resolution:
            require(
                (item.usage is not None and item.usage == trace.local)
                or item.resolution == trace.receipt,
                "ATTEMPT_CONFLICT",
            )
            return
        job = self._job(trace) if trace.sent else self._unsent_job(trace)
        if trace.local and job.state == "STAGING":
            require(trace.local.output == job.output, "INVALID_RESULT")
            self._holds.finish(item.hold, trace.local)
        else:
            require(
                not trace.sent
                or job.state in ("CANCEL_REQUESTED", "SUPERSEDED", "NEEDS_RECONCILIATION"),
                "RECONCILE_FIRST",
            )
            proof = trace.receipt
            self._holds.reconcile(
                order.task,
                order.attempt,
                proof,
                lambda: self._confirm(trace, job, proof),
            )

    def withdraw(self, submission_intent: str) -> None:
        """Only the pre-handoff cut proves a process loss could have had zero provider effects."""
        # Independent handles can have disjoint mock inventories. Serialize
        # withdrawal through the T10 release, including lost-commit recovery.
        # This lock carries no authority. The journal CAS still fences every write.
        with self._call(), file_lock(self.store.objects.root / "tes.withdraw.lock"):
            self._current()
            book = self._journal()
            trace = self._find(book, submission_intent, intent=True)
            require(trace.sent is None, "RECONCILE_FIRST")
            if trace.charge is None:
                trace = self._settle(book, trace)
            self._release(trace)

    def verify_cleanup(self, provider_task_id: str) -> Record:
        with self._call():
            trace = self._find(self._journal(), provider_task_id)
            if trace.charge is None:
                job = self._job(trace)
                require(job.state not in ACTIVE or trace.local, "RECONCILE_FIRST")
            trace, response = self._observe("verify_cleanup", provider_task_id)
            if all(
                response.payload[k] == "confirmed" for k in ("termination", "cleanup", "billing")
            ):
                if trace.charge is None:
                    book = self._journal()
                    trace = self._settle(book, self._find(book, provider_task_id))
                self._release(trace)
            return response

    def accounting(self, ticket: Ticket) -> dict[str, int | None]:
        with self._call():
            self._authorize("submit")
            self._assignment(ticket, self._scope())
            book = self._journal()
            intent = book.attempts.get(ticket.attempt)
            if not intent:
                raise Refusal("CHARGE_UNVERIFIED")
            trace = self._find(book, intent, intent=True)
            job = self._job(trace)
            local = trace.local
            if not local or not trace.charge or local.output != job.output:
                raise Refusal("CHARGE_UNVERIFIED")
            self._release(trace)
            return local.accounting(1)

    def publish(self, ticket: Ticket, proposal: Proposal, revision: int) -> str:
        self.accounting(ticket)
        return self.service.publish(ticket, proposal, revision)
