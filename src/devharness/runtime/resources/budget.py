"""The T09 study budget is cumulative. These additional live holds span the host domain."""

import os
import shutil
from collections.abc import Callable
from hashlib import sha256
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field

from devharness.custody.v3.checkpoints.model import Digest, Message
from devharness.custody.v3.codec import canonical, require
from devharness.custody.v3.store import Store
from devharness.runtime.eligibility.service import Coordinator
from devharness.runtime.scheduling.model import Assignment, State
from devharness.runtime.workflows.template import (
    EligibilityChecks,
    Template,
    check_port,
    verify_grant,
)

MIB = 1 << 20
STREAM = "offline.workers.v1"
type Positive = Annotated[int, Field(gt=0, lt=2**53)]


class Profile(Message):
    """Exact T00 ResourceProfile. The fixed worker is single threaded."""

    cpus: Positive = 1
    memory_bytes: Positive = 512 * MIB
    wall_seconds: Positive = 180
    storage_bytes: Positive = 64 * MIB
    output_bytes: Positive = MIB
    verification_bytes: Positive = 8 * MIB
    cleanup_bytes: Positive = MIB

    @property
    def disk(self) -> int:
        return self.storage_bytes + self.output_bytes + self.verification_bytes + self.cleanup_bytes


class Host(Message):
    """Trusted operator configuration. Never accept it in a job request."""

    language: Literal["python", "R"] = "python"
    backend: Literal["local", "oci"] = "local"
    image: Digest | None = None
    delay: Annotated[int, Field(ge=0, lt=86400)] = 0
    memory: Positive = 2**31
    disk: Positive = 2**31
    cpus: Positive = 1
    slots: Positive = 1
    ceiling: Profile = Profile()


class Hold(Message):
    attempt: str
    task: str
    invocation: Digest
    reservation: str
    binding: Digest
    profile: Profile
    backend: Literal["local", "oci"]
    language: Literal["python", "R"]


LOCK_TYPE = "application/vnd.devharness.offline-launch.v1"


class Usage(Message):
    attempt: str
    cleaned: bool
    peak_rss: int
    cpu_us: int
    elapsed_us: int
    disk: int
    received: int
    output: Digest | None
    error: str | None
    group: int | None
    container: str | None
    heartbeats: int
    read_blocks: int
    written_blocks: int
    guest_cpu_us: int = 0
    guest_peak: int = 0
    members: int = 0
    scratch: Annotated[str, Field(pattern="^t10-[a-z0-9_-]+$")] | None = None
    guest_read: int = 0
    guest_write: int = 0

    def accounting(self, ports: int) -> dict[str, int | None]:
        return dict(
            cpu_seconds=(self.cpu_us + 999999) // 1000000,
            peak_memory_bytes=self.peak_rss,
            wall_seconds=(self.elapsed_us + 999999) // 1000000,
            storage_bytes=self.disk,
            output_bytes=ports,
            parallel_tasks=1,
            agent_turns=0,
            model_tokens=0,
            remote_cost_microunits=0,
            currency=None,
        )


class Change(Message):
    version: Literal["offline.worker/1"] = "offline.worker/1"
    hold: Hold
    usage: Usage | None
    resolution: Digest | None = None
    clinical_release_allowed: Literal[False] = False


def digest(value: Message) -> str:
    return sha256(canonical(value.model_dump(mode="json"))).hexdigest()


def capacity(root: Path, host: Host, profile: Profile, live: list[Hold]) -> None:
    limit = host.ceiling
    require(
        all(v <= getattr(limit, k) for k, v in profile.model_dump().items())
        and profile.cpus == 1
        and profile.wall_seconds <= 86400
        and host.delay < profile.wall_seconds
        and profile.verification_bytes >= MIB
        and profile.cleanup_bytes >= MIB
        and profile.output_bytes <= 8 * MIB
        and profile.storage_bytes >= MIB
        and profile.memory_bytes >= 64 * MIB,
        "BUDGET_EXCEEDED",
    )
    profiles = [h.profile for h in live] + [profile]
    memory = sum(p.memory_bytes + p.verification_bytes + p.cleanup_bytes for p in profiles)
    disk = sum(p.disk for p in profiles)
    physical = os.sysconf("SC_PHYS_PAGES") * os.sysconf("SC_PAGE_SIZE")
    require(
        len(profiles) <= host.slots
        and sum(p.cpus for p in profiles) <= min(host.cpus, os.cpu_count() or 0)
        and memory <= min(host.memory, physical)
        and disk <= min(host.disk, shutil.disk_usage(root).free),
        "BUDGET_EXCEEDED",
    )


class Reservations:
    """Only a confirmed cleanup releases the extra hold. Never refund T09 charges."""

    def __init__(self, store: Store, *, permit: tuple[Host, str, Template] | None = None):
        self.permit = permit
        self.store = store
        self.actor = check_port(store).principal.actor

    def history(self) -> dict[str, Change]:
        records: dict[str, Change] = {}
        for _, who, raw in self.store.domain_history(STREAM):
            item = Change.model_validate_json(raw)
            prev = records.get(item.hold.attempt)
            require(who == self.actor, "FORBIDDEN")
            if prev is None:
                require(item.usage is None and item.resolution is None, "UNKNOWN_HISTORY")
            else:
                require(
                    item.hold == prev.hold
                    and prev.resolution is None
                    and (
                        (item.resolution is not None and item.usage == prev.usage)
                        or (
                            item.resolution is None
                            and item.usage is not None
                            and prev.usage is None
                            and item.usage.attempt == item.hold.attempt
                        )
                    )
                    and (prev.usage is None or not prev.usage.cleaned),
                    "ATTEMPT_CONFLICT",
                )
            records[item.hold.attempt] = item
        return records

    def active(self) -> list[Hold]:
        return [
            c.hold
            for c in self.history().values()
            if c.resolution is None and (c.usage is None or not c.usage.cleaned)
        ]

    def prepare(self, a: Assignment, profile: Profile, binding: str) -> Callable[[], bool]:
        # Take a fresh public scheduler projection. The caller pins the journal
        # before replay. Never acquire a scheduler or T02 lock inside the writer.
        store = self.store
        port = check_port(store)
        state = State()
        state.refresh(store, self.actor)
        job = state.jobs.get(a.task)
        require(
            job
            and job.state == "LEASED"
            and job.reserved
            and job.attempt == a.attempt
            and job.invocation == a.invocation
            and store.epoch() == a.attempt.epoch,
            "STALE_LEASE",
        )
        assert job
        plan = state.plans[job.workflow]
        require(
            self.permit is not None
            and self.permit[2] == plan.spec
            and a.plan == plan.spec.plan
            and a.workflow == plan.workflow
            and a.step == state.steps[a.task]
            and a.versions == plan.versions,
            "ATTEMPT_CONFLICT",
        )
        records = (store.codec.decode(raw.encode()) for raw in plan.spec.records)
        step = next(r for r in records if r.name == "StepTemplate" and r.payload["id"] == a.step.id)
        require(
            store.codec.make("ResourceProfile", profile.model_dump()).digest
            == step.payload["resource_profile"],
            "BUDGET_EXCEEDED",
        )
        coordinator = store.eligibility
        require(isinstance(coordinator, Coordinator), "SCOPE_FENCED")
        assert isinstance(coordinator, Coordinator)
        recheck = EligibilityChecks(coordinator).prepare(plan, a.invocation.artifacts)

        def current() -> bool:
            recheck()
            verify_grant(port, plan)
            require(
                store.authority is port and port.authorize(self.actor, "authorized", binding),
                "FORBIDDEN",
            )
            require(a.attempt.heartbeat <= port.clock() < a.attempt.expiry, "STALE_LEASE")
            return True

        return current

    def reserve(self, a: Assignment, profile: Profile, host: Host, binding: str) -> Hold:
        require(self.permit and self.permit[:2] == (host, binding), "FORBIDDEN")
        cut = self.store.prefix()
        current = self.prepare(
            Assignment.model_validate(a), Profile.model_validate(profile), binding
        )
        revision, _ = self.store.domain_read(STREAM)
        records = self.history()
        require(a.attempt.id not in records, "ATTEMPT_CONFLICT")
        capacity(self.store.objects.root, host, profile, self.active())
        hold = Hold(
            attempt=a.attempt.id,
            task=a.task,
            invocation=a.invocation.key,
            reservation=a.attempt.reservation,
            binding=binding,
            profile=profile,
            backend=host.backend,
            language=host.language,
        )
        self.store.domain_compare_exchange(
            self.actor,
            STREAM,
            revision,
            canonical(Change(hold=hold, usage=None).model_dump()),
            retained=cut,
            guard=current,
        )
        return hold

    def finish(self, hold: Hold, usage: Usage) -> str:
        revision, _ = self.store.domain_read(STREAM)
        current = self.history().get(hold.attempt)
        require(
            current is not None
            and current.hold == hold
            and usage.attempt == hold.attempt
            and current.usage is None
            and current.resolution is None,
            "ATTEMPT_CONFLICT",
        )
        record = Change(hold=hold, usage=usage)
        self.store.domain_compare_exchange(
            self.actor,
            STREAM,
            revision,
            canonical(record.model_dump(mode="json")),
        )
        return digest(record)

    def reconcile(
        self, task: str, attempt: str, evidence: str, verified: Callable[[], bool]
    ) -> None:
        cut = self.store.prefix()
        revision, _ = self.store.domain_read(STREAM)
        item = self.history().get(attempt)
        require(item is not None and item.hold.task == task, "ATTEMPT_CONFLICT")
        assert item is not None
        if item.resolution is not None:
            require(item.resolution == evidence and verified(), "EVIDENCE_REQUIRED")
            return
        require(not item.usage or not item.usage.cleaned, "INVALID_TRANSITION")
        self.store.codec.validate("D", evidence)
        resolved = Change(hold=item.hold, usage=item.usage, resolution=evidence)
        self.store.domain_compare_exchange(
            self.actor,
            STREAM,
            revision,
            canonical(resolved.model_dump(mode="json")),
            retained=cut,
            guard=verified,
        )
