"""Replayable T18 deltas on the scheduler's WAL. No separate database or provider authority."""

from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256
from typing import Literal

from pydantic import ValidationError

from devharness.custody.v3.checkpoints.model import Digest, Message
from devharness.custody.v3.codec import Codec, Refusal, canonical, require, timestamp
from devharness.custody.v3.store import Store
from devharness.runtime.resources.budget import Usage

from .mock import Order, Report, acknowledgment
from .policy import Wire, ceiling, decode
from .verification import output, verify_report

STREAM = "tes.mock.v1"


class Event(Message):
    version: Literal["tes.mock/1"] = "tes.mock/1"
    clinical_release_allowed: Literal[False] = False
    action: Literal[
        "reserve",
        "handoff",
        "ack",
        "observe",
        "verify",
        "meter",
        "stage",
        "close",
        "withdraw",
        "dispute",
    ]
    intent: Digest
    at: str
    order: Order | None = None
    reply: Report | None = None
    local: Usage | None = None
    reason: str | None = None
    rejected: tuple[Report, ...] = ()
    candidates: tuple[str, ...] = ()
    request: Digest | None = None
    proof: Digest | None = None
    final: Wire | None = None


@dataclass(slots=True)
class Trace:
    order: Order
    intent: str
    sent: str | None = None
    ack: Report | None = None
    latest: Report | None = None
    provider_id: str | None = None
    local: Usage | None = None
    verifying: bool = False
    measured: Usage | None = None
    charge: int | None = None
    dispute: str | None = None
    receipt: str | None = None

    def proof(self, codec: Codec) -> str:
        order = self.order
        detail = None
        if self.sent:
            if not self.latest or len(self.latest.invoices) != 1:
                raise Refusal("CHARGE_UNVERIFIED")
            bill = self.latest.invoices[0]
            detail = [
                self.intent,
                self.provider_id,
                self.sent,
                self.latest.end,
                self.latest.record(codec).payload["status"],
                bill.number,
                bill.amount,
                bill.currency,
            ]
        return sha256(
            canonical(
                [
                    "tes.cleanup/1",
                    order.task,
                    order.attempt,
                    order.reservation,
                    order.invocation,
                    detail,
                ]
            )
        ).hexdigest()

    def final(self, codec: Codec) -> str:
        reserved = self.order.records(codec)[0].payload
        if self.sent:
            if not self.latest:
                raise Refusal("TERMINATION_UNVERIFIED")
            reserved["actual"] = self.latest.record(codec).payload["usage"]
        reserved["cleanup"] = "confirmed"
        return codec.make("Reservation", reserved).raw.decode()

    def apply(self, codec: Codec, event: Event) -> None:
        require(self.charge is None and not self.dispute, "INVALID_TRANSITION")
        action = event.action
        require(
            (event.order is not None) == (action == "reserve")
            and (event.reply is not None) == (action in ("ack", "observe"))
            and (event.reason is not None) == (action == "dispute")
            and (action == "dispute" or not (event.candidates or event.rejected))
            and (event.local is not None) == (action == "meter"),
            "UNKNOWN_HISTORY",
        )
        if action == "handoff":
            require(self.sent is None, "RECONCILE_FIRST")
            self.sent = event.at
        elif action == "withdraw":
            require(self.sent is None, "RECONCILE_FIRST")
            self.charge = 0
        elif action == "dispute":
            codec.validate("RefusalCode", event.reason)
            self.dispute = event.reason
        elif action == "verify":
            require(self.latest and not self.verifying, "INVALID_TRANSITION")
            self.verifying = True
        elif action == "meter":
            require(self.verifying and not self.measured and event.local, "INVALID_TRANSITION")
            assert event.local
            require(event.local.attempt == self.order.attempt, "ATTEMPT_CONFLICT")
            self.measured = event.local
        elif action == "stage":
            self.stage(codec)
        elif action == "close":
            require(
                not self.verifying or (self.measured and self.measured.cleaned),
                "TERMINATION_UNVERIFIED",
            )
            require(self.latest and self.sent, "EXECUTION_UNVERIFIED")
            assert self.latest and self.sent
            cost = verify_report(codec, self.order, self.latest, None, self.sent, event.at)
            require(
                cost is not None and self.latest.record(codec).payload["cleanup"] == "confirmed",
                "CHARGE_UNVERIFIED",
            )
            self.charge = cost
        elif event.reply:
            self.observe(codec, event, event.reply)
        if self.charge is not None:
            require(
                event.proof == self.proof(codec) and event.final == self.final(codec),
                "EVIDENCE_REQUIRED",
            )
            self.receipt = event.proof
        else:
            require(event.proof is None and event.final is None, "UNKNOWN_HISTORY")

    def stage(self, codec: Codec) -> None:
        usage = self.measured
        require(self.latest and usage and not self.local, "INVALID_TRANSITION")
        assert self.latest and usage
        cap = self.order.profile
        require(
            usage.cleaned
            and usage.group
            and usage.scratch
            and not usage.error
            and usage.output == output(codec, self.order, self.latest)
            and 0 < usage.peak_rss <= cap.memory_bytes
            and 0 <= usage.cpu_us <= cap.cpus * cap.wall_seconds * 1000000
            and 0 <= usage.elapsed_us < cap.wall_seconds * 1000000
            and 0 <= usage.disk <= cap.storage_bytes
            and usage.received == 2,
            "INVALID_RESULT",
        )
        self.local = usage

    def observe(self, codec: Codec, event: Event, reply: Report) -> None:
        require(self.sent, "RECONCILE_FIRST")
        assert self.sent
        identity = reply.record(codec).payload["provider_task_id"]
        require(not self.provider_id or identity == self.provider_id, "IDENTITY_CONFLICT")
        if event.action == "ack":
            require(not self.ack and not self.latest, "ATTEMPT_CONFLICT")
            require(reply == acknowledgment(codec, self.intent, identity), "INTENT_MISMATCH")
            self.ack = reply
        else:
            verify_report(codec, self.order, reply, self.latest, self.sent, event.at)
            self.latest = reply
        self.provider_id = identity


class Journal:
    """Every append compares the entire retained prefix, including scheduler and T02 changes."""

    def __init__(self, store: Store, actor: str):
        self.store = store
        self.actor = actor
        self.cut = store.prefix()
        self.revision = 0
        self.time = ""
        self.traces: dict[str, Trace] = {}
        self.keys: dict[str, str] = {}
        self.ids: dict[str, str] = {}
        self.invoices: dict[str, str] = {}
        self.attempts: dict[str, str] = {}
        self.reservations: set[str] = set()
        try:
            for seq, who, raw in store.domain_history(STREAM):
                require(seq == self.revision + 1 and who == actor, "UNKNOWN_HISTORY")
                self.apply(Event.model_validate_json(raw))
        except ValidationError as exc:
            raise Refusal("UNKNOWN_HISTORY") from exc
        require(self.cut == store.prefix(), "STALE_REVISION")

    def balance(self, study: str) -> tuple[int, int]:
        charged = reserved = 0
        for trace in self.traces.values():
            if trace.order.study == study:
                if trace.charge is None:
                    reserved += trace.order.profile.wall_seconds
                else:
                    charged += trace.charge
        return charged, reserved

    def capacity(self, study: str, budget: str, amount: int) -> None:
        cap = decode(self.store.codec, budget, "ResourceBudget").payload
        require(
            all(t.order.budget == budget for t in self.traces.values() if t.order.study == study),
            "SCOPE_CHANGED",
        )
        require(
            cap["currency"] == "XTS"
            and sum(self.balance(study)) + amount <= cap["max_remote_cost_microunits"],
            "BUDGET_EXCEEDED",
        )

    def reserve(self, intent: str, order: Order) -> None:
        codec = self.store.codec
        require(order.key not in self.keys, "KEY_CONFLICT")
        require(
            order.attempt not in self.attempts
            and intent not in self.traces
            and order.reservation not in self.reservations
            and all(t.order.identity != order.identity for t in self.traces.values()),
            "ATTEMPT_CONFLICT",
        )
        require(
            order.records(codec)[2].digest == intent
            and decode(codec, order.permit.ceiling, "ResourceBudget")
            == ceiling(codec, order.profile),
            "INTENT_MISMATCH",
        )
        self.capacity(order.study, order.budget, order.profile.wall_seconds)
        self.attempts[order.attempt] = self.keys[order.key] = intent
        self.reservations.add(order.reservation)
        self.traces[intent] = Trace(order, intent)

    def apply(self, event: Event) -> Trace:
        require(timestamp(event.at) >= self.time, "UNKNOWN_HISTORY")
        if event.order:
            self.reserve(event.intent, event.order)
        require(event.intent in self.traces, "REFERENCE_MISSING")
        trace = self.traces[event.intent]
        trace.apply(self.store.codec, event)
        if trace.provider_id:
            require(
                self.ids.setdefault(trace.provider_id, event.intent) == event.intent,
                "IDENTITY_CONFLICT",
            )
        if trace.latest and trace.latest.invoices:
            number = trace.latest.invoices[0].number
            require(
                self.invoices.setdefault(number, event.intent) == event.intent, "CHARGE_UNVERIFIED"
            )
        self.time = event.at
        self.revision += 1
        return trace

    def append(self, event: Event, guard: Callable[[], bool]) -> Trace:
        trace = self.apply(event)
        self.store.domain_compare_exchange(
            self.actor,
            STREAM,
            self.revision - 1,
            canonical(event.model_dump(mode="json")),
            retained=self.cut,
            guard=guard,
        )
        return trace
