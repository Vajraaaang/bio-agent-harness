"""A17 timing controls use a synthetic monotonic clock and real scheduled leases."""

from collections.abc import Callable
from pathlib import Path

import pytest

from devharness.custody.v3.codec import Refusal
from devharness.runtime.backends import Host, runtime
from devharness.runtime.backends.supervisor import Meter
from devharness.runtime.scheduling.model import Ticket
from devharness.runtime.workflows.template import plus

from ..contracts.schema import STAMP
from ..t09.fixtures import Lab
from .test_worker import prepare


class Clock:
    origin = 512.125

    def __init__(self, lab: Lab, check: Callable[[], None]):
        self.lab = lab
        self.check = check
        self.now = self.origin

    def monotonic(self) -> float:
        return self.now

    def poll(self, elapsed: float) -> None:
        self.now = self.origin + elapsed
        self.lab.policy.now = plus(STAMP, int(elapsed))
        self.check()


@pytest.fixture
def monitor(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Clock, Meter, Ticket]:
    lab, host, ticket = prepare(tmp_path, Host())
    lab.service.dispatch(ticket)
    meter = Meter(Clock.origin, Clock.origin + 180)
    clock = Clock(lab, host.monitor(ticket, meter))
    monkeypatch.setattr(runtime, "time", clock)
    return clock, meter, ticket


def test_poll_jitter(monitor: tuple[Clock, Meter, Ticket]) -> None:
    clock, meter, ticket = monitor
    # Six polls just over the original 20 s boundaries. Sliding deadlines miss the last.
    for elapsed in (0, 20.25, 40.50, 60.75, 81.0, 101.25, 121.227):
        clock.poll(elapsed)
    assert meter.heartbeats == 6
    lease = clock.lab.service.assignment(ticket).attempt
    assert lease.heartbeat == plus(STAMP, 121)
    assert lease.expiry == lease.deadline == plus(STAMP, 180)


def test_due_before_next_status_poll(monitor: tuple[Clock, Meter, Ticket]) -> None:
    clock, meter, _ = monitor
    for n in range(1, 7):
        clock.poll(20 * n - 0.125)
        assert meter.heartbeats == n - 1
        clock.poll(20 * n)
        assert meter.heartbeats == n


def test_late_poll_skips_missed_intervals(monitor: tuple[Clock, Meter, Ticket]) -> None:
    clock, meter, ticket = monitor
    for elapsed in (66, 66.125, 66.5, 67, 79):
        clock.poll(elapsed)
        assert meter.heartbeats == 1
    clock.poll(80)
    assert meter.heartbeats == 2
    assert clock.lab.service.assignment(ticket).attempt.heartbeat == plus(STAMP, 80)


@pytest.mark.parametrize("cancel", [True, False])
def test_heartbeat_cannot_restore_authority(
    monitor: tuple[Clock, Meter, Ticket], cancel: bool
) -> None:
    clock, meter, ticket = monitor
    clock.poll(20)
    service = clock.lab.service
    if cancel:
        clock.poll(39.875)
        service.cancel(ticket.task)
    else:
        # At exactly 90 seconds after the previous renewal the lease has expired.
        assert service.assignment(ticket).attempt.expiry == plus(STAMP, 110)
    with pytest.raises(Refusal, match="STALE_LEASE"):
        clock.poll(40 if cancel else 110)
    assert meter.heartbeats == 1
    last = service.status(ticket.task)
    assert last.attempt and last.attempt.heartbeat == plus(STAMP, 20)
    assert not last.winner


def test_pause_during_renewal(
    monitor: tuple[Clock, Meter, Ticket], monkeypatch: pytest.MonkeyPatch
) -> None:
    clock, meter, _ = monitor
    service = clock.lab.service
    renew = service.heartbeat

    def slow(ticket: Ticket) -> None:
        renew(ticket)
        clock.now += 45

    with monkeypatch.context() as patch:
        patch.setattr(service, "heartbeat", slow)
        clock.poll(20)
    clock.poll(65)
    assert meter.heartbeats == 1
    clock.poll(80)
    assert meter.heartbeats == 2
