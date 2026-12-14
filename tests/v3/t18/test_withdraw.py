"""A29 recovery of a durable unsent reservation, including after T09 advances."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from typing import Literal

import pytest

from devharness.custody.v3.codec import Refusal
from devharness.runtime.backends.tes import MockProvider
from devharness.runtime.backends.tes.journal import STREAM
from devharness.runtime.resources.budget import Reservations
from devharness.runtime.scheduling.model import Ticket
from devharness.runtime.workflows.template import plus

from ..contracts.make_vectors import uid
from ..contracts.schema import STAMP
from ..t02.test_paths import key
from .fixtures import Rig
from .test_recovery import Interrupted


def stop_after_reservation(path: Path, cut: int = 1) -> tuple[Rig, Ticket, str]:
    writes = 0
    active = False

    def stop(point: str) -> None:
        nonlocal writes
        if active and point == "after_domain_commit":
            writes += 1
            if writes == cut:
                raise Interrupted

    lab = Rig(path, MockProvider(), hook=stop)
    t = lab.lease()
    active = True
    with pytest.raises(Interrupted):
        lab.batch.submit(t, uid(501))
    active = False
    assert lab.provider.transfers == lab.provider.submissions == 0
    assert lab.batch.balance() == (0, 180)
    return lab, t, lab.batch.intent(t.attempt).digest


@pytest.mark.parametrize("outcome", ["cancelled", "failed", "abstained", "superseded"])
def test_settled_before_host_hold(
    tmp_path: Path, outcome: Literal["cancelled", "failed", "abstained", "superseded"]
) -> None:
    lab, t, intent = stop_after_reservation(tmp_path)
    assert not Reservations(lab.store).active()
    if outcome == "cancelled":
        lab.service.cancel(t.task)
    if outcome == "superseded":
        lab.service.supersede(t.task, key("superseded"))
    done = lab.service.settle(t.task, t.attempt, outcome, key(outcome))
    assert not done.reserved
    reopened = Rig(tmp_path, lab.provider, retained=lab.store.prefix(), takeover=True)
    reopened.confirmed = False
    with pytest.raises(Refusal, match="EVIDENCE_REQUIRED"):
        reopened.batch.withdraw(intent)
    assert reopened.batch.balance() == (0, 180)
    reopened.confirmed = True
    reopened.batch.withdraw(intent)
    before = reopened.store.prefix()
    reopened.batch.withdraw(intent)
    assert reopened.batch.balance() == (0, 0)
    assert reopened.store.prefix() == before and reopened.service.status(t.task) == done
    assert reopened.provider.submissions == 0 and reopened.store.domain_read(STREAM)[0] == 2


def test_running_replacement_is_untouched(tmp_path: Path) -> None:
    lab, t, intent = stop_after_reservation(tmp_path)
    lab.service.settle(t.task, t.attempt, "transient", key("transient"))
    resumed = Rig(
        tmp_path, lab.provider, retained=lab.store.prefix(), takeover=True, now=plus(STAMP, 1)
    )
    current = resumed.lease()
    assert current.attempt != t.attempt and current.generation == 2
    accepted = resumed.batch.submit(current, uid(502))
    active = resumed.service.status(t.task)
    holds = Reservations(resumed.store).active()
    assert active.reserved and active.state == "RUNNING"
    assert resumed.batch.balance() == (0, 360) and len(holds) == 1
    with pytest.raises(Refusal, match="RECONCILE_FIRST"):
        resumed.batch.withdraw(accepted.payload["intent"])
    resumed.batch.withdraw(intent)
    assert resumed.batch.balance() == (0, 180)
    assert (
        resumed.service.status(t.task) == active and Reservations(resumed.store).active() == holds
    )
    resumed.finish(current, accepted.payload["provider_task_id"])
    resumed.batch.withdraw(intent)
    assert resumed.batch.balance() == (1, 0)
    winner = resumed.store.winner(t.task, 1)
    assert winner and winner[0] == current.attempt and resumed.provider.submissions == 1


@pytest.mark.parametrize("cut", [1, 2, 3, 4])
def test_only_a_fenced_pre_handoff_attempt_can_withdraw(tmp_path: Path, cut: int) -> None:
    lab, t, intent = stop_after_reservation(tmp_path, cut)
    with pytest.raises(Refusal, match="RECONCILE_FIRST"):
        lab.batch.withdraw(intent)
    lab.service.cancel(t.task)
    if cut == 4:
        with pytest.raises(Refusal, match="RECONCILE_FIRST"):
            lab.batch.withdraw(intent)
        assert lab.batch.balance() == (0, 180) and Reservations(lab.store).active()
        return
    lab.batch.withdraw(intent)
    lab.service.settle(t.task, t.attempt, "cancelled", key("cancelled"))
    lab.batch.withdraw(intent)
    assert lab.batch.balance() == (0, 0) and not Reservations(lab.store).active()


@pytest.mark.parametrize("cut", [1, 2, 3])
def test_concurrent_withdrawal(tmp_path: Path, cut: int) -> None:
    lab, t, intent = stop_after_reservation(tmp_path, cut)
    lab.service.cancel(t.task)
    if cut == 1:
        lab.service.settle(t.task, t.attempt, "cancelled", key("cancelled"))
    job = lab.service.status(t.task)
    other = Rig(tmp_path, MockProvider(), retained=lab.store.prefix())
    barrier = Barrier(2)

    def withdraw(rig: Rig) -> None:
        barrier.wait(timeout=10)
        rig.batch.withdraw(intent)

    with ThreadPoolExecutor(2) as pool:
        list(pool.map(withdraw, [lab, other]))
    assert lab.store.domain_read(STREAM)[0] == 2 and lab.service.status(t.task) == job
    assert other.batch.balance() == lab.batch.balance() == (0, 0)
    assert not Reservations(lab.store).active()


@pytest.mark.parametrize("cut", [1, 2, 3, 4])
def test_takeover_retry_with_prior_confirmed_charge(tmp_path: Path, cut: int) -> None:
    mock = MockProvider()
    lab = Rig(tmp_path, mock)
    a = lab.lease()
    accepted = lab.batch.submit(a, uid(501))
    identity = accepted.payload["provider_task_id"]
    lab.batch.retrieve_outputs(identity, a)
    lab.batch.verify_cleanup(identity)
    assert lab.batch.balance() == (1, 0)
    writes = 0
    active = False

    def stop(point: str) -> None:
        nonlocal writes
        if active and point == "after_domain_commit":
            writes += 1
            if writes == cut:
                raise Interrupted

    b = Rig(
        tmp_path, mock, retained=lab.store.prefix(), now=plus(STAMP, 90), takeover=True, hook=stop
    )
    b.service.settle(a.task, a.attempt, "transient", key("transient"))
    b.policy.now = plus(STAMP, 91)
    ticket = b.lease()
    active = True
    with pytest.raises(Interrupted):
        b.batch.submit(ticket, uid(502))
    active = False
    c = Rig(tmp_path, mock, retained=b.store.prefix(), now=b.policy.now, takeover=True)
    intent = c.batch.intent(ticket.attempt).digest
    assert intent != accepted.payload["intent"]
    assert mock.submissions == 1 and c.batch.balance() == (1, 180)
    with pytest.raises(Refusal, match="RECONCILE_FIRST"):
        c.batch.withdraw(accepted.payload["intent"])
    if cut == 4:
        with pytest.raises(Refusal, match="RECONCILE_FIRST"):
            c.batch.withdraw(intent)
        assert c.batch.balance() == (1, 180) and Reservations(c.store).active()
        return
    c.batch.withdraw(intent)
    c.batch.withdraw(intent)
    assert c.batch.balance() == (1, 0) and not Reservations(c.store).active()
    assert c.batch.verify_cleanup(identity).payload["billing"] == "confirmed"
    assert mock.submissions == 1 and not c.store.winner(ticket.task, 1)


@pytest.mark.parametrize("cut", [1, 2])
def test_lose_withdrawal_commit_response(tmp_path: Path, cut: int) -> None:
    lab, t, intent = stop_after_reservation(tmp_path, 2)
    lab.service.cancel(t.task)
    count = 0

    def fail(point: str) -> None:
        nonlocal count
        if point == "after_domain_commit":
            count += 1
            if count == cut:
                raise Interrupted

    writer = Rig(tmp_path, lab.provider, retained=lab.store.prefix(), hook=fail)
    with pytest.raises(Interrupted):
        writer.batch.withdraw(intent)
    resumed = Rig(tmp_path, lab.provider, retained=lab.store.prefix(), takeover=True)
    resumed.batch.withdraw(intent)
    assert resumed.store.domain_read(STREAM)[0] == 2
    assert not Reservations(resumed.store).active() and resumed.batch.balance() == (0, 0)
    assert resumed.provider.transfers == 0


def test_no_handoff_needs_its_own_evidence(tmp_path: Path) -> None:
    lab, t, intent = stop_after_reservation(tmp_path, 2)
    lab.service.cancel(t.task)
    # Simulate contradictory provider evidence for this intent, even with no job row.
    lab.provider.jobs[intent] = []
    with pytest.raises(Refusal, match="EVIDENCE_REQUIRED"):
        lab.batch.withdraw(intent)
    assert lab.batch.balance() == (0, 180) and Reservations(lab.store).active()
