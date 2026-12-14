import subprocess
from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from threading import Event
from typing import Any

import pytest
from pydantic import ValidationError

from devharness.custody.v3.codec import Refusal
from devharness.runtime.backends import Host, Profile, Runtime, supervisor
from devharness.runtime.backends.local import docker, environment, identity
from devharness.runtime.backends.oci import create
from devharness.runtime.backends.supervisor import Meter, alive
from devharness.runtime.scheduling.model import Ticket

from ..contracts.make_vectors import uid
from ..t02.test_paths import key
from ..t09.fixtures import Lab, Scenario


class Sized(Scenario):
    config = Host()
    reported = "local"
    measured: dict[str, int | None] | None = None

    def add(self, kind_name: str, **fields: Any) -> str:
        if kind_name == "Environment":
            key = self.raw_reference(bytes.fromhex(identity(self.config)))
            fields.update(
                lock=self.add(
                    "ObjectReference",
                    content_sha256=key,
                    byte_length=32,
                    media_type="application/vnd.devharness.offline-launch.v1",
                )
            )
        if kind_name == "Attempt":
            fields.update(backend=self.reported)
        if kind_name == "Usage" and self.measured:
            fields.update(self.measured)
        if kind_name == "ResourceProfile":
            fields.update(Profile().model_dump())
        if kind_name == "ResourceBudget":
            fields.update(max_memory_bytes=2**31, max_storage_bytes=2**31, max_output_bytes=2**27)
        return super().add(kind_name, **fields)


def test_capacity_before_submission(tmp_path: Path) -> None:
    lab = Lab(tmp_path, scenario=Sized)
    runtime = Runtime(lab.service, lab.spec, Host(memory=1))
    with pytest.raises(Refusal, match="BUDGET_EXCEEDED"):
        runtime.submit(uid(555), 0)
    assert lab.service.revision == 0


def test_real_worker(tmp_path: Path) -> None:
    lab = Lab(tmp_path, scenario=Sized)
    runtime = Runtime(lab.service, lab.spec, Host())
    task = runtime.submit(uid(555), 0).tasks[0]
    lab.service.queue(task)
    ticket = lab.service.lease(task, uid(89))
    result = runtime.execute(ticket)
    assert result.cleaned and result.peak_rss > 0 and result.attempt == ticket.attempt
    assert lab.service.status(task).state == "STAGING"
    assert isinstance(lab.p, Sized)
    lab.p.measured = runtime.accounting(ticket)
    proposal = lab.request(ticket, 0)
    assert runtime.publish(ticket, proposal, 1) == proposal.commit
    lab.anchor(proposal, 0)
    assert lab.service.status(task).anchored
    with pytest.raises(Refusal):
        runtime.execute(ticket)
    assert len(runtime.holds.history()) == 1


def configured(host: Host) -> type[Sized]:
    class Custom(Sized):
        config = host

    return Custom


def prepare(path: Path, host: Host) -> tuple[Lab, Runtime, Ticket]:
    lab = Lab(path, scenario=configured(host))
    runtime = Runtime(lab.service, lab.spec, host)
    task = runtime.submit(uid(555), 0).tasks[0]
    lab.service.queue(task)
    return lab, runtime, lab.service.lease(task, uid(89))


def test_cancel_worker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lab, runtime, t = prepare(tmp_path, Host(delay=15))
    started = Event()
    original = supervisor.sample

    def sample(group: int, root: Path, meter: Meter) -> None:
        original(group, root, meter)
        if meter.members >= 2:
            started.set()

    monkeypatch.setattr(supervisor, "sample", sample)
    with ThreadPoolExecutor() as pool:
        pending = pool.submit(runtime.execute, t)
        assert started.wait(10)
        lab.service.cancel(t.task)
        with pytest.raises(Refusal):
            pending.result(timeout=8)
    item = runtime.holds.history()[t.attempt]
    assert item.usage and item.usage.cleaned and item.usage.group and not alive(item.usage.group)
    assert item.usage.output is None and not runtime.holds.active()
    assert lab.service.status(t.task).state == "CANCEL_REQUESTED"
    assert lab.store.winner(t.task, 1) is None
    settled = lab.service.settle(t.task, t.attempt, "cancelled", key("cancelled"))
    assert settled.state == "CANCELLED" and not settled.reserved


@pytest.mark.parametrize(
    "changed",
    [
        "delay",
        "memory",
        "disk",
        "language",
        "backend",
        "private",
        "network",
        "script",
        "telemetry",
        "image",
        "external_model",
    ],
)
def test_deny_unapproved(changed: str, tmp_path: Path) -> None:
    lab = Lab(tmp_path, scenario=Sized)
    changed_host: dict[str, object] = {
        "delay": 1,
        "memory": 1,
        "disk": 1,
        "language": "shell",
        "backend": "tes",
        "image": "latest",
    }
    with pytest.raises((Refusal, ValidationError)):
        host = Host.model_validate({changed: changed_host.get(changed, True)})
        Runtime(lab.service, lab.spec, host).submit(uid(555), 0)
    assert lab.service.revision == 0


def test_wrong_usage(tmp_path: Path) -> None:
    lab, runtime, t = prepare(tmp_path, Host())
    runtime.execute(t)
    with pytest.raises(Refusal, match="CHARGE_UNVERIFIED"):
        runtime.publish(t, lab.request(t, 0), 1)
    assert not lab.store.winner(t.task, 1)


def test_oci_without_registry() -> None:
    args = create(Host(backend="oci", image="a" * 64), Profile(), "offline", (b"x",))
    assert "--pull=never" in args and "--network=none" in args
    assert "--read-only" in args and "--cap-drop=ALL" in args
    assert "sha256:" + "a" * 64 in args and not any("mount" in a for a in args)
    with pytest.raises(Refusal):
        create(Host(backend="oci"), Profile(), "denied", (b"x",))


@pytest.mark.oci
def test_live_t10(tmp_path: Path) -> None:
    image_id = (
        subprocess.check_output(
            [
                docker(),
                "--host=unix:///var/run/docker.sock",
                "--config",
                str(tmp_path),
                "image",
                "inspect",
                "--format",
                "{{.Id}}",
                "ghcr.io/vajraaaang/devharness-python-science:2.0.0",
            ],
            env=environment(tmp_path),
            timeout=10,
            text=True,
        )
        .strip()
        .removeprefix("sha256:")
    )
    lab, runtime, t = prepare(tmp_path, Host(backend="oci", image=image_id))
    usage = runtime.execute(t)
    print(usage.model_dump_json())
    assert usage.container and usage.cleaned and usage.output == sha256(b"\x01").hexdigest()
    assert lab.service.status(t.task).state == "STAGING"
    assert isinstance(lab.p, Sized)
    lab.p.measured = runtime.accounting(t)
    with pytest.raises(Refusal, match="ATTEMPT_CONFLICT"):
        lab.service.publish(t, lab.request(t, 0), 1)
    assert lab.store.winner(t.task, 1) is None
    # Fresh verifier reconstructs the proposal using the original durable assignment.
    resumed = Lab(tmp_path, scenario=configured(runtime.host), retained=lab.store.prefix())
    again = Runtime(resumed.service, resumed.spec, runtime.host)
    assert isinstance(resumed.p, Sized)
    assert usage.guest_peak > 0 and usage.guest_cpu_us > 0
    resumed.p.reported = "oci"
    resumed.p.measured = again.accounting(t)
    req = resumed.request(t, 0)
    assert again.publish(t, req, 1) == req.commit
    resumed.anchor(req, 0)
    final = Lab(tmp_path, scenario=configured(runtime.host), retained=resumed.store.prefix())
    assert final.service.status(t.task).anchored
    assert not Runtime(final.service, final.spec, runtime.host).holds.active()


def test_interrupted_hold(tmp_path: Path) -> None:
    from devharness.runtime.recovery.restart import recover

    lab, runtime, t = prepare(tmp_path, Host())
    assignment, profile, _ = runtime.start(t)
    runtime.holds.reserve(assignment, profile, runtime.host, runtime.binding)
    lab.service.dispatch(t)
    other = Lab(tmp_path, scenario=Sized, retained=lab.store.prefix())
    service = recover(other.c, other, 1)
    new = Runtime(service, other.spec, Host())
    assert new.holds.active()
    with pytest.raises(Refusal, match="TERMINATION_UNVERIFIED"):
        service.settle(t.task, t.attempt, "failed", key("failed"))
    other.confirmed = False
    with pytest.raises(Refusal):
        new.reconcile(t.task, t.attempt, key("cleanup"))
    assert new.holds.active() and service.status(t.task).reserved
    other.confirmed = True
    new.reconcile(t.task, t.attempt, key("cleanup"))
    assert not new.holds.active()
    settled = service.settle(t.task, t.attempt, "failed", key("failed"))
    assert settled.state == "FAILED" and not settled.reserved
    assert not new.holds.history()[t.attempt].usage


def test_no_scheduler_bypass(tmp_path: Path) -> None:
    lab = Lab(tmp_path, scenario=Sized)
    t = lab.start(lab.service.submit(uid(555), 0, lab.spec).tasks[0])
    with pytest.raises(Refusal, match="CHARGE_UNVERIFIED"):
        lab.service.publish(t, lab.request(t, 0), 1)
    assert lab.store.winner(t.task, 1) is None


@pytest.mark.parametrize("breach", ["deadline", "peak", "cpu_us", "disk", "received"])
def test_measured_boundary(breach: str) -> None:
    profile = Profile()
    meter = Meter(0, 1e20)
    meter.peak = profile.memory_bytes
    meter.disk = profile.storage_bytes
    meter.received = profile.output_bytes
    meter.cpu_us = profile.wall_seconds * 1_000_000
    meter.enforce(profile)
    setattr(meter, breach, 0 if breach == "deadline" else getattr(meter, breach) + 1)
    with pytest.raises(Refusal, match="BUDGET_EXCEEDED"):
        meter.enforce(profile)


def test_interrupted_during_run(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lab, runtime, t = prepare(tmp_path, Host(delay=8))
    original = supervisor.sample

    def simulate_overflow(group: int, root: Path, meter: Meter) -> None:
        original(group, root, meter)
        if meter.members > 1:
            meter.disk = Profile().storage_bytes + 1

    monkeypatch.setattr(supervisor, "sample", simulate_overflow)
    with pytest.raises(Refusal, match="BUDGET_EXCEEDED"):
        runtime.execute(t)
    record = runtime.holds.history()[t.attempt]
    assert record.usage and record.usage.cleaned and record.usage.error == "BUDGET_EXCEEDED"
    assert record.usage.group and not alive(record.usage.group)
    assert lab.service.status(t.task).state == "NEEDS_RECONCILIATION"
    assert not lab.store.winner(t.task, 1)


def test_private_artifact_before_read(tmp_path: Path) -> None:
    lab = Lab(tmp_path, scenario=Sized)
    records = tuple(
        raw.replace('"privacy_class":"public"', '"privacy_class":"private"')
        for raw in lab.spec.records
    )
    assert records != lab.spec.records
    runtime = Runtime(lab.service, lab.spec.model_copy(update={"records": records}), Host())
    with pytest.raises(Refusal, match="PRIVATE_DENIED"):
        runtime.submit(uid(555), 0)
    assert lab.service.revision == 0 and not runtime.holds.history()


def test_no_operator_grant(tmp_path: Path) -> None:
    lab = Lab(tmp_path, scenario=Sized)
    lab.policy.denied = "authorized"
    with pytest.raises(Refusal, match="FORBIDDEN"):
        Runtime(lab.service, lab.spec, Host())
    assert lab.service.revision == 0


def test_worker_rss_excludes_coordinator_heap(tmp_path: Path) -> None:
    class Small(Sized):
        def add(self, kind_name: str, **fields: Any) -> str:
            if kind_name == "ResourceProfile":
                profile = Profile(memory_bytes=64 * 1024**2)
                return Scenario.add(self, kind_name, **profile.model_dump())
            return super().add(kind_name, **fields)

    lab = Lab(tmp_path, scenario=Small)
    runtime = Runtime(lab.service, lab.spec, Host())
    task = runtime.submit(uid(555), 0).tasks[0]
    lab.service.queue(task)
    t = lab.service.lease(task, uid(89))
    # Resident coordinator data exceeds the signed cap of the separate process.
    padding = bytearray(80 * 1024**2)
    padding[::4096] = b"z" * (len(padding) // 4096)
    result = runtime.execute(t)
    assert padding[-4096] == 122 and 0 < result.peak_rss <= 64 * 1024**2
    assert result.cleaned and result.output == sha256(bytes([1])).hexdigest()
