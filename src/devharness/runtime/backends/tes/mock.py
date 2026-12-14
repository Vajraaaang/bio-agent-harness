"""Disposable non-idempotent provider. No transport, code execution or persistent authority."""

from dataclasses import dataclass, field
from datetime import datetime
from hashlib import sha256
from math import ceil
from threading import RLock
from typing import Annotated

from pydantic import Field

from devharness.custody.v3.checkpoints.model import Digest, Message
from devharness.custody.v3.codec import Codec, Record, require
from devharness.runtime.resources.budget import Profile
from devharness.runtime.scheduling.model import new_id
from devharness.runtime.workflows.template import plus

from .policy import PROTOCOL, PROVIDER, Permit, Wire, decode


class Order(Message):
    """Only the coordinator has this record. Transfer exactly one immutable byte."""

    attempt: str
    task: str
    reservation: str
    invocation: Digest
    environment: Digest
    study: str
    budget: Wire
    schema_id: Digest
    port: str
    content: Digest
    permit: Permit
    binding: Digest
    profile: Profile
    capabilities: Wire
    key: str
    identity: str

    def records(self, codec: Codec) -> tuple[Record, Record, Record, Record]:
        grant = decode(codec, self.permit.grant, "TransferGrant")
        reserved = codec.make(
            "Reservation",
            dict(
                id=self.reservation,
                task_id=self.task,
                profile=grant.payload["profile"],
                reserved=grant.payload["ceiling"],
                actual=None,
                cleanup="pending",
            ),
        )
        check = codec.make(
            "Preflight",
            dict(
                invocation=self.invocation,
                grant=grant.digest,
                reservation=reserved.digest,
                capabilities=decode(codec, self.capabilities, "ProviderCapabilities").digest,
                approval=decode(codec, self.permit.approval, "Attestation").digest,
            ),
        )
        intent = codec.make(
            "SubmissionIntent",
            dict(
                id=self.identity,
                invocation=self.invocation,
                idempotency_key=self.key,
                preflight=check.digest,
                provider=PROVIDER,
            ),
        )
        submit = codec.make(
            "ProviderSubmit",
            dict(
                invocation=self.invocation,
                idempotency_key=self.key,
            ),
        )
        return reserved, check, intent, submit


class Invoice(Message):
    intent: Digest
    provider_task_id: str
    number: str
    amount: Annotated[int, Field(ge=0, lt=2**53)]
    currency: str


class Report(Message):
    response: Wire
    start: str | None = None
    end: str | None = None
    usage: Wire | None = None
    invoices: Annotated[tuple[Invoice, ...], Field(max_length=2)] = ()
    manifest: Annotated[tuple[Wire, ...], Field(max_length=5)] = ()

    def record(self, codec: Codec) -> Record:
        return decode(codec, self.response, "ProviderResponse")


def acknowledgment(codec: Codec, intent: str, provider_task_id: str | None) -> Report:
    status = "accepted" if provider_task_id else "unknown"
    response = codec.make(
        "ProviderResponse",
        dict(
            intent=intent,
            provider_task_id=provider_task_id,
            status=status,
            environment=None,
            checkpoint=None,
            outputs=None,
            usage=None,
            termination="unknown",
            cleanup="unknown",
            billing="unknown",
        ),
    )
    return Report(response=response.raw.decode())


@dataclass(slots=True)
class Work:
    identity: str
    start: str
    due: str
    deadline: str
    result: bytes | None
    manifest: tuple[Record, ...]
    status: str = "running"
    end: str | None = None
    cleaned: bool = False
    number: str = field(default_factory=new_id)

    def update(self, now: str, operation: str, mock: "MockProvider") -> None:
        if self.end is None:
            if now >= min(self.due, self.deadline):
                self.end = min(self.due, self.deadline)
                self.status = "failed" if mock.failure or self.due >= self.deadline else "succeeded"
            elif operation == "cancel" and not mock.delay_cancel:
                self.end, self.status = now, "cancelled"
        if self.end and operation == "verify_cleanup" and not mock.delay_cleanup:
            self.result = None
            self.cleaned = True


@dataclass(slots=True)
class MockProvider:
    """Fault controls for the operator's test harness. No selectable live implementation."""

    duration: int = 0
    hard_cap: str = "yes"
    isolation: str = "offline"
    retention: str = "yes"
    cleanup: str = "yes"
    lost_ack: bool = False
    delay_lookup: bool = False
    delay_cancel: bool = False
    delay_cleanup: bool = False
    delay_bill: bool = False
    duplicate_response: bool = False
    duplicate_job: bool = False
    duplicate_invoice: bool = False
    invoice_delta: int = 0
    currency: str = "XTS"
    failure: bool = False
    corrupt: bool = False
    wrong_environment: bool = False
    transfers: int = field(default=0, init=False)
    submissions: int = field(default=0, init=False)
    jobs: dict[str, list[Work]] = field(default_factory=dict, init=False, repr=False)
    lock: RLock = field(default_factory=RLock, init=False, repr=False)

    def capabilities(self, codec: Codec) -> Record:
        require(type(self.duration) is int and 0 <= self.duration <= 86400)
        return codec.make(
            "ProviderCapabilities",
            dict(
                provider=PROVIDER,
                protocol=PROTOCOL,
                idempotency="no",
                checkpoints="no",
                hard_cap=self.hard_cap,
                isolation=self.isolation,
                retention=self.retention,
                cleanup=self.cleanup,
            ),
        )


def output_records(codec: Codec, order: Order, result: bytes) -> tuple[Record, ...]:
    """Provisional remote namespace only. None of its IDs can authorize local publication."""
    dataset = decode(codec, order.permit.grant, "TransferGrant").payload["dataset"]
    pub = new_id()
    obj = codec.make(
        "ObjectReference",
        dict(
            content_sha256=sha256(result).hexdigest(),
            byte_length=len(result),
            media_type="application/octet-stream",
            format_schema=order.schema_id,
            tree_manifest=None,
        ),
    )
    edge = codec.make("Dependency", dict(parent=dataset, role="COMPUTE", revision=1))
    artifact = codec.make(
        "Artifact",
        dict(
            id=new_id(),
            object=obj.digest,
            source_class="software_fixture",
            measurement=None,
            observation_map=None,
            feature_map=None,
            cohort=None,
            training_lineage=None,
            parents=[edge.digest],
            producer_publication=pub,
            privacy_class="public",
        ),
    )
    diagnostics = codec.make("Diagnostics", dict(evidence=[], warnings=[]))
    manifest = codec.make(
        "OutputManifest",
        dict(
            publication_id=pub,
            diagnostics=diagnostics.digest,
            outputs=[dict(port=order.port, artifact=artifact.digest, object=obj.digest)],
        ),
    )
    return obj, edge, artifact, diagnostics, manifest


def accept(mock: MockProvider, codec: Codec, order: Order, now: str, payload: bytes) -> Report:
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
                new_id(),
                now,
                plus(now, mock.duration),
                plus(now, order.profile.wall_seconds),
                result,
                output_records(codec, order, result),
            )
        )
    return acknowledgment(codec, intent, None if mock.lost_ack else jobs[0].identity)


def report(mock: MockProvider, codec: Codec, order: Order, work: Work) -> Report:
    intent = order.records(codec)[2].digest
    success = work.status == "succeeded"
    usage = None
    bills: tuple[Invoice, ...] = ()
    if work.end:
        seconds = datetime.fromisoformat(work.end) - datetime.fromisoformat(work.start)
        amount = max(1, ceil(seconds.total_seconds()))
        usage = codec.make(
            "Usage",
            dict(
                cpu_seconds=1,
                peak_memory_bytes=2,
                wall_seconds=amount,
                storage_bytes=0,
                output_bytes=int(success),
                parallel_tasks=1,
                agent_turns=0,
                model_tokens=0,
                remote_cost_microunits=None if mock.delay_bill else amount,
                currency=None if mock.delay_bill else "XTS",
            ),
        )
        if not mock.delay_bill:
            bill = Invoice(
                intent=intent,
                provider_task_id=work.identity,
                number=work.number,
                amount=amount + mock.invoice_delta,
                currency=mock.currency,
            )
            bills = (bill, bill) if mock.duplicate_invoice else (bill,)
    response = codec.make(
        "ProviderResponse",
        dict(
            intent=intent,
            provider_task_id=work.identity,
            status=work.status,
            environment=("0" * 64 if mock.wrong_environment else order.environment),
            checkpoint=None,
            outputs=work.manifest[-1].digest if success else None,
            usage=usage.digest if usage else None,
            termination="confirmed" if work.end else "pending",
            cleanup="confirmed" if work.cleaned else "pending",
            billing="confirmed" if bills else "pending",
        ),
    )
    return Report(
        response=response.raw.decode(),
        start=work.start,
        end=work.end,
        usage=usage.raw.decode() if usage else None,
        invoices=bills,
        manifest=tuple(r.raw.decode() for r in work.manifest) if success else (),
    )
