"""Join the public scheduler lease to a trusted, finite set of native fixture adapters."""

import os
import subprocess
import time
from collections.abc import Callable
from datetime import datetime
from hashlib import sha256
from pathlib import Path
from tempfile import TemporaryDirectory

from devharness.custody.v3.codec import Refusal, canonical, require
from devharness.custody.v3.graph import Proposal
from devharness.runtime.oci import OciIsolationError
from devharness.runtime.resources.budget import (
    LOCK_TYPE,
    Host,
    Profile,
    Reservations,
    Usage,
    capacity,
    digest,
)
from devharness.runtime.scheduling.model import ACTIVE, Assignment, Handle, Ticket
from devharness.runtime.scheduling.service import Scheduler
from devharness.runtime.workflows.template import Template, check_port, compile_plan

from .local import identity
from .oci import Engine
from .supervisor import Meter, supervise


class Runtime:
    def __init__(self, service: Scheduler, spec: Template, host: Host):
        self.service = service
        self.store = service.store
        self.port = check_port(self.store)
        self.spec = Template.model_validate(spec)
        self.host = Host.model_validate(host)
        self.root = self.store.objects.root
        self.image = identity(self.host)
        self.binding = sha256(
            canonical(["fixture.launch/1", digest(self.spec), digest(self.host), self.image])
        ).hexdigest()
        self.holds = Reservations(self.store, permit=(self.host, self.binding, self.spec))
        self.authorize()

    def authorize(self) -> None:
        require(
            self.port is self.store.authority
            and self.service.port is self.port
            and self.port.authorize(self.service.actor, "authorized", self.binding),
            "FORBIDDEN",
        )

    def preflight(self) -> dict[str, Profile]:
        self.authorize()
        require(identity(self.host) == self.image, "INPUT_MISMATCH")
        require(len(canonical(self.spec.model_dump(mode="json"))) <= 320 * 1024, "INVALID_SCHEMA")
        records = [self.store.codec.decode(raw.encode()) for raw in self.spec.records]
        require(
            all(
                r.payload["privacy_class"] == "public"
                and r.payload["source_class"] == "software_fixture"
                for r in records
                if r.name == "Artifact"
            ),
            "PRIVATE_DENIED",
        )
        plan = compile_plan(self.store, self.spec)
        profiles = {
            r.digest: Profile.model_validate(r.payload)
            for r in records
            if r.name == "ResourceProfile"
        }
        by_step = {
            r.payload["id"]: profiles[r.payload["resource_profile"]]
            for r in records
            if r.name == "StepTemplate"
        }
        by_key = {r.digest: r for r in records}
        lock = by_key[by_key[plan.steps[0].environment].payload["lock"]].payload
        require(
            lock["media_type"] == LOCK_TYPE
            and lock["content_sha256"] == sha256(bytes.fromhex(self.image)).hexdigest()
            and lock["byte_length"] == 32,
            "INPUT_MISMATCH",
        )
        active = self.holds.active()
        for step in plan.steps:
            profile = by_step[step.id]
            capacity(self.root, self.host, profile, active)
            require(profile.output_bytes >= 2, "BUDGET_EXCEEDED")
            if self.host.backend == "oci":
                with TemporaryDirectory(dir=self.root) as directory:
                    Engine(Path(directory)).preflight(self.host, profile)
        return by_step

    def submit(self, key: str, expected: int) -> Handle:
        try:
            self.preflight()
        except Refusal as exc:
            self.store.domain_refusal(self.service.actor, self.binding, str(exc))
            raise
        except (OSError, subprocess.SubprocessError, OciIsolationError) as exc:
            self.store.domain_refusal(self.service.actor, self.binding, "INPUT_UNAVAILABLE")
            raise Refusal("INPUT_UNAVAILABLE") from exc
        return self.service.submit(key, expected, self.spec)

    def monitor(self, ticket: Ticket, meter: Meter) -> Callable[[], None]:
        next_check = 0.0
        period = 20.0
        heartbeat = meter.start + period

        def check() -> None:
            nonlocal next_check, heartbeat
            now = time.monotonic()
            if now < next_check:
                return
            self.authorize()
            self.service.assignment(ticket)
            if now >= heartbeat:
                self.service.heartbeat(ticket)
                meter.heartbeats += 1
                # Advance to the first future tick of the original cadence, even
                # when a pause spans several intervals or the renewal itself.
                missed = (time.monotonic() - heartbeat) // period
                heartbeat += (missed + 1) * period
            next_check = min(now + 0.25, heartbeat)

        return check

    def _launch(
        self, t: Ticket, values: tuple[bytes, ...], profile: Profile, meter: Meter
    ) -> bytes:
        check = self.monitor(t, meter)
        scratch = TemporaryDirectory(dir=self.root, prefix=f"t10-{t.attempt}-")
        path = Path(scratch.name)
        meter.scratch = path.name
        try:
            require(identity(self.host) == self.image, "INPUT_MISMATCH")
            if self.host.backend == "oci":
                return Engine(path).run(self.host, profile, values, meter, check)
            return supervise(
                self.host,
                values,
                path,
                profile,
                meter,
                check,
            )

        finally:
            # Process group and container cleanup do not imply scratch cleanup.
            terminated = meter.cleaned
            meter.cleaned = False
            scratch.cleanup()
            meter.cleaned = terminated and self.absent(path)

    @staticmethod
    def absent(path: Path) -> bool:
        try:
            os.lstat(path)
        except FileNotFoundError:
            return True
        return False

    def start(self, t: Ticket) -> tuple[Assignment, Profile, Meter]:
        start = time.monotonic()
        a = self.service.assignment(t)
        require(
            a.plan == self.spec.plan and self.service.status(t.task).state == "LEASED",
            "ATTEMPT_CONFLICT",
        )
        requests = [
            r.payload
            for r in (self.store.codec.decode(raw.encode()) for raw in a.invocation.records)
            if r.name == "CanUse"
        ]
        require(
            requests
            and all(
                r["authorization_context"] == self.spec.authorization
                and r["target_branch"] == self.spec.branch
                for r in requests
            ),
            "SCOPE_CHANGED",
        )
        profile = self.preflight()[a.step.id]
        remaining = (
            datetime.fromisoformat(a.attempt.deadline) - datetime.fromisoformat(self.service.now())
        ).total_seconds()
        require(
            remaining > self.host.delay and a.step.limits.storage == profile.disk, "BUDGET_EXCEEDED"
        )
        return a, profile, Meter(start, start + min(remaining, profile.wall_seconds))

    def execute(self, t: Ticket) -> Usage:
        a, profile, meter = self.start(t)
        hold = self.holds.reserve(a, profile, self.host, self.binding)
        error = "EXECUTION_UNVERIFIED"
        value = None
        try:
            values = self.service.dispatch(t)
            result = self._launch(t, values, profile, meter)
            require(meter.cleaned, "TERMINATION_UNVERIFIED")
            require(result == bytes([(sum(v[0] for v in values) + 1) % 256]), "INVALID_RESULT")
            self.authorize()
            meter.enforce(profile)
            self.service.stage(t, result)
            value = result
        except Refusal as exc:
            error = str(exc)
            raise
        except (OSError, subprocess.SubprocessError, OciIsolationError) as exc:
            raise Refusal(error) from exc
        finally:
            usage = meter.receipt(t.attempt, value, None if value is not None else error)
            self.holds.finish(hold, usage)
            if value is None:
                job = self.service.status(t.task)
                if job.state in ACTIVE and job.attempt and job.attempt.id == t.attempt:
                    self.service.interrupt(t.task)
        return usage

    def accounting(self, t: Ticket) -> dict[str, int | None]:
        item = self.holds.history().get(t.attempt)
        if not item or not item.usage or not item.usage.cleaned or item.usage.error:
            raise Refusal("CHARGE_UNVERIFIED")
        a = self.service.assignment(t)
        u = item.usage
        require(
            item.hold.binding == self.binding
            and a.invocation.key == item.hold.invocation
            and u.output == self.service.status(t.task).output
            and a.plan == self.spec.plan,
            "ATTEMPT_CONFLICT",
        )
        return u.accounting(len(a.step.outputs))

    def publish(
        self, t: Ticket, proposal: Proposal, revision: int, *, manifest: str | None = None
    ) -> str:
        self.authorize()
        usage = self.store.codec.make("Usage", self.accounting(t))
        records = [self.store.codec.decode(r) for r in proposal.records]
        attempts = [
            r.payload for r in records if r.name == "Attempt" and r.payload["id"] == t.attempt
        ]
        require(
            len(attempts) == 1
            and attempts[0]["resource_usage"] == usage.digest
            and attempts[0]["backend"] == self.host.backend,
            "CHARGE_UNVERIFIED",
        )
        require(identity(self.host) == self.image, "INPUT_MISMATCH")
        return self.service.publish(t, proposal, revision, manifest=manifest)

    def reconcile(self, task: str, attempt: str, evidence: str) -> None:
        """Verified termination and accounting after supervisor loss. Never fabricates usage."""
        job = self.service.status(task)
        require(
            job.state in {"NEEDS_RECONCILIATION", "CANCEL_REQUESTED", "SUPERSEDED"}
            and job.attempt
            and job.attempt.id == attempt,
            "ATTEMPT_CONFLICT",
        )
        record = self.holds.history().get(attempt)
        require(record and record.hold.task == task, "ATTEMPT_CONFLICT")
        assert record
        scratch = record.usage.scratch if record.usage else None

        def verified() -> bool:
            return (not scratch or self.absent(self.root / scratch)) and (
                self.service.evidence.confirm("cleanup", job, evidence) is True
            )

        self.holds.reconcile(
            task,
            attempt,
            evidence,
            verified,
        )
