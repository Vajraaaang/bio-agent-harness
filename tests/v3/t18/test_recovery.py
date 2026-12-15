"""Public-entry failure controls. The scheduler, publisher and ledger are real fixture ports."""

from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
from pathlib import Path
from threading import Event

import pytest

from devharness.custody.v3.checkpoints.model import Barrier
from devharness.custody.v3.codec import Refusal
from devharness.runtime.backends.tes import MockProvider
from devharness.runtime.backends.tes.journal import STREAM
from devharness.runtime.resources.budget import Reservations
from devharness.runtime.scheduling.model import Job
from devharness.runtime.workflows.template import plus

from ..contracts.make_vectors import uid
from ..contracts.schema import STAMP
from ..custody.fixtures import ACTOR
from ..t02.test_paths import key
from .fixtures import Rig, Single


def test_a16_takeover_stale_publisher_and_restart(tmp_path: Path) -> None:
    mock = MockProvider()
    lab = Rig(tmp_path, mock)
    old = lab.lease()
    provider_id = lab.batch.submit(old, uid(501)).payload["provider_task_id"]
    lab.batch.retrieve_outputs(provider_id, old)
    lab.batch.verify_cleanup(provider_id)
    assert isinstance(lab.p, Single)
    lab.p.measured = lab.batch.accounting(old)
    late = lab.request(old, 0)
    lab.policy.now = plus(STAMP, 90)
    with pytest.raises(Refusal, match="STALE_LEASE"):
        lab.batch.publish(old, late, 1)
    resumed = Rig(tmp_path, mock, retained=lab.store.prefix(), now=lab.policy.now, takeover=True)
    s = resumed.service
    assert s.status(old.task).state == "NEEDS_RECONCILIATION"
    assert s.settle(old.task, old.attempt, "transient", key("transient")).state == "RETRY_WAIT"
    with pytest.raises(Refusal, match="RETRY_TOO_EARLY"):
        s.queue(old.task)
    resumed.policy.now = plus(STAMP, 91)
    t = resumed.lease()
    assert old.task == t.task and t.generation == 2
    with pytest.raises(Refusal, match="KEY_CONFLICT"):
        resumed.batch.submit(t, uid(501))
    new_id = resumed.batch.submit(t, uid(502)).payload["provider_task_id"]
    assert new_id != provider_id
    resumed.finish(t, new_id)
    for batch in (lab.batch, resumed.batch):
        with pytest.raises(Refusal, match="STALE_LEASE"):
            batch.publish(old, late, 1)
    last = Rig(tmp_path, mock, retained=resumed.store.prefix(), now=resumed.policy.now)
    winner = last.store.winner(t.task, 1)
    assert winner and winner[0] == t.attempt and winner[1] == last.service.status(t.task).winner
    # T01 records the winner and its later witness confirmation as separate events.
    assert last.store.prefix().sequence == 2 and last.store.prefix().ordinal == 1
    assert last.service.status(t.task).anchored
    assert last.batch.balance() == (2, 0)
    assert [
        c.item.attempt.id
        for c in last.service.history(t.task)
        if isinstance(c.item, Job) and c.item.attempt and c.item.state == "LEASED"
    ] == [old.attempt, t.attempt]


def test_a16_cancel_during_stage(tmp_path: Path) -> None:
    staged = Event()
    resume = Event()

    def hook(point: str) -> None:
        if point == "after_hold_commit":
            staged.set()
            assert resume.wait(10)

    mock = MockProvider(delay_cleanup=True)
    lab = Rig(tmp_path, mock, hook=hook)
    t = lab.lease()
    identity = lab.batch.submit(t, uid(501)).payload["provider_task_id"]
    with ThreadPoolExecutor() as pool:
        future = pool.submit(lab.batch.retrieve_outputs, identity, t)
        try:
            assert staged.wait(10)
            lab.service.cancel(t.task)
        finally:
            resume.set()
        with pytest.raises(Refusal, match="STALE_LEASE"):
            future.result(timeout=10)
    assert lab.batch.cancel(identity).payload["status"] == "succeeded"
    assert lab.batch.verify_cleanup(identity).payload["cleanup"] == "pending"
    assert lab.batch.balance() == (0, 180) and Reservations(lab.store).active()
    mock.delay_cleanup = False
    lab.batch.verify_cleanup(identity)
    assert lab.service.settle(t.task, t.attempt, "cancelled", key("cancelled")).state == "CANCELLED"
    assert not lab.store.winner(t.task, 1) and lab.batch.balance() == (1, 0)


@pytest.mark.parametrize("fault", ["expired", "revoke", "correction", "cancel"])
def test_a16_publication_guard(tmp_path: Path, fault: str) -> None:
    class Brief(Single):
        override = {"expires_at": plus(STAMP, 20)}

    def hook(point: str) -> None:
        if point == "verified" and fault == "cancel":
            lab.service.cancel(t.task)
        if point == "verified" and fault == "correction":
            lab.c.execute(
                ACTOR, uid(880), 1, Barrier(correction=key("unit"), reason=key("changed"))
            )
        if point == "before_publish_commit":
            if fault == "expired":
                lab.policy.now = plus(STAMP, 20)
            if fault == "revoke":
                lab.denied.add(lab.authority.subject("submit"))

    lab = Rig(tmp_path, MockProvider(), scenario=Brief, hook=hook)
    t = lab.lease()
    identity = lab.batch.submit(t, uid(501)).payload["provider_task_id"]
    lab.batch.retrieve_outputs(identity, t)
    lab.batch.verify_cleanup(identity)
    assert isinstance(lab.p, Single)
    lab.p.measured = lab.batch.accounting(t)
    with pytest.raises(Refusal, match="STALE_REVISION|SCOPE_FENCED|EXPIRED|FORBIDDEN"):
        lab.service.publish(t, lab.request(t, 0), 1)
    assert not lab.store.winner(t.task, 1) and lab.service.status(t.task).reserved


class Interrupted(Exception):
    pass


@pytest.mark.parametrize("cut", range(1, 6))
def test_a29_interrupt_at_each_submit_commit(tmp_path: Path, cut: int) -> None:
    active = False
    count = 0

    def hook(point: str) -> None:
        nonlocal count
        if active and point == "after_domain_commit":
            count += 1
            if count == cut:
                raise Interrupted

    mock = MockProvider(duration=20)
    lab = Rig(tmp_path, mock, hook=hook)
    t = lab.lease()
    active = True
    with pytest.raises(Interrupted):
        lab.batch.submit(t, uid(501))
    active = False
    reopened = Rig(tmp_path, mock, retained=lab.store.prefix(), takeover=True)
    intent = reopened.batch.intent(t.attempt).digest
    assert reopened.batch.balance() == (0, 180)
    if cut < 4:
        reopened.batch.withdraw(intent)
        assert reopened.batch.balance() == (0, 0)
        assert mock.submissions == 0
    elif cut == 4:
        assert reopened.batch.reconcile(intent).payload["status"] == "unknown"
        with pytest.raises(Refusal, match="RECONCILE_FIRST"):
            reopened.batch.withdraw(intent)
        assert reopened.batch.balance() == (0, 180)
        assert Reservations(reopened.store).active()
        return
    else:
        identity = reopened.batch.reconcile(intent).payload["provider_task_id"]
        reopened.batch.cancel(identity)
        reopened.batch.verify_cleanup(identity)
        assert mock.submissions == 1 and reopened.batch.balance() == (1, 0)
    assert not Reservations(reopened.store).active()
    assert reopened.store.winner(t.task, 1) is None


def test_a29_disconnected_provider_does_not_prove_absence(tmp_path: Path) -> None:
    mock = MockProvider(lost_ack=True)
    lab = Rig(tmp_path, mock)
    t = lab.lease()
    intent = lab.batch.submit(t, uid(501)).payload["intent"]
    other = Rig(tmp_path, MockProvider(), retained=lab.store.prefix(), takeover=True)
    assert other.batch.reconcile(intent).payload["status"] == "unknown"
    assert other.batch.balance() == (0, 180)
    assert mock.submissions == 1 and other.provider.submissions == 0
    with pytest.raises(Refusal, match="TERMINATION_UNVERIFIED"):
        other.service.settle(t.task, t.attempt, "transient", key("transient"))


def test_a29_duplicate_replies_are_not_duplicate_debits(tmp_path: Path) -> None:
    mock = MockProvider(duplicate_response=True)
    lab = Rig(tmp_path, mock)
    t = lab.lease()
    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(lambda _: lab.batch.submit(t, uid(501)), range(2))
    assert first == second and mock.submissions == 1
    identity = first.payload["provider_task_id"]
    assert lab.batch.inspect(identity) == lab.batch.reconcile(first.payload["intent"])
    lab.batch.retrieve_outputs(identity, t)
    lab.batch.verify_cleanup(identity)
    before = lab.store.domain_read(STREAM)
    lab.batch.verify_cleanup(identity)
    assert lab.store.domain_read(STREAM) == before
    assert lab.batch.balance() == (1, 0)


def test_a17_controlled_duration(tmp_path: Path) -> None:
    lab = Rig(tmp_path, MockProvider(duration=121))
    t = lab.lease()
    identity = lab.batch.submit(t, uid(501)).payload["provider_task_id"]
    for tick in range(20, 121, 20):
        lab.policy.now = plus(STAMP, tick)
        lab.service.heartbeat(t)
        assert lab.batch.inspect(identity).payload["status"] == "running"
    lab.policy.now = plus(STAMP, 121)
    lab.finish(t, identity)
    assert lab.batch.balance() == (121, 0)
    assert lab.service.status(t.task).output == sha256(b"\x01").hexdigest()


def test_accepted_before_ack_commit_recovers_by_intent(tmp_path: Path) -> None:
    mock = MockProvider(duration=7)

    def lose_reply(point: str) -> None:
        if point == "before_domain_commit" and mock.submissions:
            raise Interrupted

    lab = Rig(tmp_path, mock, hook=lose_reply)
    t = lab.lease()
    with pytest.raises(Interrupted):
        lab.batch.submit(t, uid(501))
    reopened = Rig(tmp_path, mock, retained=lab.store.prefix(), takeover=True)
    intent = reopened.batch.intent(t.attempt)
    assert intent.payload["idempotency_key"] == uid(501)
    identity = reopened.batch.reconcile(intent.digest).payload["provider_task_id"]
    reopened.batch.cancel(identity)
    reopened.batch.verify_cleanup(identity)
    assert reopened.batch.balance() == (1, 0)
    assert mock.submissions == mock.transfers == 1


@pytest.mark.parametrize("cut", [1, 2, 3])
def test_restart_during_cleanup_and_hold_release(tmp_path: Path, cut: int) -> None:
    mock = MockProvider()
    active = False
    count = 0

    def stop(point: str) -> None:
        nonlocal count
        if active and point == "after_domain_commit":
            count += 1
            if count == cut:
                raise Interrupted

    lab = Rig(tmp_path, mock, hook=stop)
    t = lab.lease()
    identity = lab.batch.submit(t, uid(501)).payload["provider_task_id"]
    lab.batch.retrieve_outputs(identity, t)
    active = True
    with pytest.raises(Interrupted):
        lab.batch.verify_cleanup(identity)
    active = False
    resumed = Rig(tmp_path, mock, retained=lab.store.prefix(), takeover=True)
    resumed.batch.verify_cleanup(identity)
    assert resumed.batch.balance() == (1, 0) and not Reservations(resumed.store).active()
    assert resumed.service.status(t.task).state == "NEEDS_RECONCILIATION"
    assert not resumed.store.winner(t.task, 1) and mock.submissions == 1
