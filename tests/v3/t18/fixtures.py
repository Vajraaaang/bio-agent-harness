"""One T09 fixture step and an independent operator using the T00 test encoder."""

from collections.abc import Callable
from dataclasses import replace
from datetime import datetime
from hashlib import sha256
from math import ceil
from pathlib import Path
from typing import Any

from devharness.custody.v3.ledger import Prefix
from devharness.custody.v3.store import Store
from devharness.runtime.backends.tes import Batch, MockProvider, Permit, TransferPolicy, identity
from devharness.runtime.eligibility.service import Coordinator
from devharness.runtime.recovery.restart import recover
from devharness.runtime.resources.budget import Host
from devharness.runtime.scheduling.model import Job, Ticket
from devharness.runtime.scheduling.service import Scheduler

from ..contracts.codec import canonical
from ..contracts.make_vectors import Corpus, uid
from ..contracts.schema import STAMP
from ..custody.fixtures import CODEC
from ..t02.test_paths import Policy
from ..t09.fixtures import Lab, Scenario

MIB = 1 << 20
PROFILE = dict(
    cpus=1,
    memory_bytes=512 * MIB,
    wall_seconds=180,
    storage_bytes=64 * MIB,
    output_bytes=MIB,
    verification_bytes=8 * MIB,
    cleanup_bytes=MIB,
)


class Single(Scenario):
    limit = 360
    override: dict[str, Any] = {}
    measured: dict[str, int | None] | None = None

    def __init__(self, steps: list[dict[str, Any]]) -> None:
        super().__init__(steps[:1])

    def add(self, kind_name: str, **fields: Any) -> str:
        if kind_name == "Environment":
            fields["lock"] = self.add(
                "ObjectReference",
                content_sha256=self.raw_reference(identity()),
                byte_length=32,
                media_type="application/vnd.devharness.offline-launch.v1",
            )
        if kind_name == "ResourceProfile":
            fields.update(PROFILE)
        if kind_name == "ResourceBudget":
            fields.update(
                max_memory_bytes=2**31,
                max_storage_bytes=2**31,
                max_output_bytes=2**27,
                max_remote_cost_microunits=self.limit,
                currency="XTS" if self.limit else None,
            )
        if kind_name == "Usage" and self.measured:
            fields.update(self.measured)
        return super().add(kind_name, **fields)

    def sign(self) -> set[str]:
        super().sign()
        c = Corpus()
        ceiling = c.add(
            "budget",
            "ResourceBudget",
            dict(
                max_cpu_seconds=180,
                max_wall_seconds=180,
                max_memory_bytes=512 * MIB,
                max_storage_bytes=74 * MIB,
                max_output_bytes=MIB,
                max_parallel_tasks=1,
                max_agent_turns=0,
                max_model_tokens=0,
                max_remote_cost_microunits=180,
                currency="XTS",
            ),
        )
        step = self.steps[0]
        grant = c.add(
            "grant",
            "TransferGrant",
            dict(
                dataset=self.root,
                operation=step["operation"],
                destination="memory-fixture",
                profile=step["resource_profile"],
                ceiling=ceiling,
                transfer=self.body(self.root)["object"],
                expires_at="2030-01-01T01:00:00.000000Z",
            )
            | self.override,
        )
        c.sign(
            "operator",
            "Attestation",
            dict(
                purpose="transfer",
                subject=grant,
                actor_id=uid(50),
            ),
        )
        self.signers["operator"] = (uid(50), c.records["operator_key"]["digest"])
        self.wires.update({r["digest"]: r["envelope"] for r in c.records.values()})
        self.permit = Permit(
            grant=c.records["grant"]["canonical"],
            approval=c.records["operator"]["canonical"],
            ceiling=c.records["budget"]["canonical"],
        )
        return set(self.wires)


class Rig(Lab):
    def __init__(
        self,
        path: Path,
        provider: MockProvider,
        *,
        scenario: type[Single] = Single,
        host: Host | None = None,
        retained: Prefix | None = None,
        now: str = STAMP,
        takeover: bool = False,
        hook: Callable[[str], None] = lambda _: None,
    ):
        super().__init__(path, scenario=scenario, retained=retained, now=now)
        assert isinstance(self.p, Single)
        self.permit = self.p.permit
        self.denied = set[str]()
        self.authority = TransferPolicy(
            self.port.trust,
            self.port.clock,
            lambda a, v, k: k not in self.denied and self.policy.authorize(a, v, k),
            self.spec,
            self.permit,
            host or Host(),
        )
        self.port = replace(self.port, decision=self.authority)
        self.store = Store.open(
            self.root, CODEC, self.port, retained=self.store.prefix(), hook=hook
        )
        self.c = Coordinator(self.store, Policy())
        epoch = self.store.epoch()
        self.service = (
            recover(self.c, self, epoch) if takeover else Scheduler(self.c, self, epoch=epoch)
        )
        self.provider = provider
        self.batch = Batch(self.service, self.spec, provider)

    def confirm(self, kind: str, job: Job, subject: str) -> bool:
        if kind == "no_handoff":
            attempt = job.attempt
            return bool(
                self.confirmed
                and attempt
                and subject not in self.provider.jobs
                and all(
                    w.attempt != attempt.id for jobs in self.provider.jobs.values() for w in jobs
                )
            )
        if kind == "cleanup":
            if not self.confirmed or not job.attempt or not job.invocation:
                return False
            head = [
                "tes.cleanup/1",
                job.id,
                job.attempt.id,
                job.attempt.reservation,
                job.invocation.key,
            ]
            target = job.attempt.id
            if not any(w.attempt == target for jobs in self.provider.jobs.values() for w in jobs):
                return sha256(canonical([*head, None])).hexdigest() == subject
            for intent, jobs in self.provider.jobs.items():
                if len(jobs) != 1:
                    continue
                work = jobs[0]
                if (
                    work.attempt != target
                    or not work.end
                    or work.result is not None
                    or not work.cleaned
                ):
                    continue
                elapsed = datetime.fromisoformat(work.end) - datetime.fromisoformat(work.start)
                charge = max(1, ceil(elapsed.total_seconds()))
                detail = [
                    intent,
                    work.identity,
                    work.start,
                    work.end,
                    work.status,
                    work.number,
                    charge,
                    "XTS",
                ]
                if sha256(canonical([*head, detail])).hexdigest() == subject:
                    return True
            return False
        return super().confirm(kind, job, subject)

    def lease(self) -> Ticket:
        task = self.batch.admit(uid(500), 0).tasks[0]
        self.service.queue(task)
        return self.service.lease(task, uid(89))

    def finish(self, ticket: Ticket, identity: str) -> str:
        self.batch.retrieve_outputs(identity, ticket)
        self.batch.verify_cleanup(identity)
        assert isinstance(self.p, Single)
        self.p.measured = self.batch.accounting(ticket)
        proposal = self.request(ticket, 0)
        result = self.batch.publish(ticket, proposal, 1)
        self.anchor(proposal, 0)
        return result
