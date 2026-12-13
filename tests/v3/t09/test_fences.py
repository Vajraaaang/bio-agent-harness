from pathlib import Path
from typing import Any

import pytest

from devharness.custody.v3.checkpoints.model import Barrier
from devharness.custody.v3.codec import Refusal
from devharness.runtime.recovery.restart import recover
from devharness.runtime.scheduling.model import Job
from devharness.runtime.workflows.template import plus

from ..contracts.make_vectors import uid
from ..contracts.schema import STAMP
from ..custody.fixtures import ACTOR
from ..t02.test_paths import key
from .fixtures import Lab, Scenario


def test_expired_takeover(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    s = lab.service
    task = s.submit(uid(555), 0, lab.spec).tasks[0]
    old = lab.start(task)
    late = lab.request(old, 0)
    lab.policy.now = plus(STAMP, 90)
    with pytest.raises(Refusal, match="STALE_LEASE"):
        s.publish(old, late, 1)
    takeover = Lab(tmp_path, retained=lab.store.prefix(), now=lab.policy.now)
    b = takeover.service = recover(takeover.c, takeover, 1)
    assert b.status(task).state == "NEEDS_RECONCILIATION"
    assert b.status(task).reserved
    takeover.confirmed = False
    with pytest.raises(Refusal, match="EVIDENCE_REQUIRED"):
        b.settle(task, old.attempt, "transient", key("transient"))
    takeover.confirmed = True
    b.settle(task, old.attempt, "transient", key("transient"))
    with pytest.raises(Refusal, match="RETRY_TOO_EARLY"):
        b.queue(task)
    takeover.policy.now = plus(STAMP, 91)
    ticket = takeover.start(task)
    assert ticket.attempt != old.attempt and ticket.generation == 2
    req = takeover.request(ticket, 0)
    b.publish(ticket, req, 1)
    for service in (s, b):
        with pytest.raises(Refusal, match="STALE_LEASE"):
            service.publish(old, late, 1)
    check = Lab(tmp_path, retained=lab.store.prefix(), now=takeover.policy.now)
    assert check.store.prefix().sequence == 1 and check.service.status(task).state == "SUCCEEDED"
    assert [
        e.item.attempt.id
        for e in check.service.history(task)
        if isinstance(e.item, Job) and e.item.state == "LEASED" and e.item.attempt
    ] == [old.attempt, ticket.attempt]


@pytest.mark.parametrize("race", ["cancel", "barrier", "revision", "revoke", "expiry", "supersede"])
def test_writer_race(tmp_path: Path, race: str) -> None:
    lab = Lab(tmp_path)
    s = lab.service
    task = s.submit(uid(555), 0, lab.spec).tasks[0]
    t = lab.start(task)
    req = lab.request(t, 0)

    def hook(point: str) -> None:
        if point == "verified":
            if race == "cancel":
                s.cancel(task)
            if race == "barrier":
                lab.c.execute(
                    ACTOR, uid(455), 1, Barrier(correction=key("donor"), reason=key("error"))
                )
            if race == "revision":
                lab.store.advance(ACTOR, uid(8), 1)
            if race == "supersede":
                s.supersede(task, key("superseded"))
        if point == "before_publish_commit":
            if race == "revoke":
                resumed.active = False
            if race == "expiry":
                resumed.policy.now = plus(STAMP, 90)

    resumed = Lab(tmp_path, retained=lab.store.prefix(), hook=hook)
    with pytest.raises(Refusal, match="STALE_REVISION|STALE_LEASE|SCOPE_FENCED|REVOKED"):
        resumed.service.publish(t, req, 1)
    assert lab.store.winner(task, 1) is None and lab.store.prefix().sequence == 0
    assert s.status(task).reserved
    if race == "cancel":
        s.cancel(task)
        with pytest.raises(Refusal, match="CANCEL_DENIED"):
            s.settle(task, t.attempt, "transient", key("transient"))
        assert s.settle(task, t.attempt, "cancelled", key("cancelled")).state == "CANCELLED"
    if race == "supersede":
        assert not s.settle(task, t.attempt, "superseded", key("superseded")).reserved


@pytest.mark.parametrize("field", ["token", "attempt", "worker", "generation", "epoch", "revision"])
def test_stolen_ticket(tmp_path: Path, field: str) -> None:
    lab = Lab(tmp_path)
    s = lab.service
    task = s.submit(uid(555), 0, lab.spec).tasks[0]
    s.queue(task)
    t = s.lease(task, uid(89))
    bad = t.model_copy(
        update={field: {"token": bytes(32), "worker": uid(4), "attempt": uid(6)}.get(field, 2)}
    )
    with pytest.raises(Refusal, match="STALE_LEASE"):
        s.dispatch(bad)
    assert s.dispatch(t) == (bytes(1),)
    lab.policy.now = plus(STAMP, 80)
    s.heartbeat(t)
    lab.policy.now = plus(STAMP, 120)
    with pytest.raises(Refusal, match="STALE_LEASE"):
        s.heartbeat(t)


@pytest.mark.parametrize("fault", ["root", "environment", "output", "race"])
def test_snapshot(tmp_path: Path, fault: str) -> None:
    lab = Lab(tmp_path)
    s = lab.service
    task = s.submit(uid(555), 0, lab.spec).tasks[0]
    s.queue(task)
    ticket = s.lease(task, uid(89))
    if fault == "output":
        s.dispatch(ticket)
        with pytest.raises(Refusal, match="INVALID_RESULT"):
            s.stage(ticket, b"y")
        return
    obj = lab.store.objects.path / key("x" if fault == "environment" else "\0")
    data = s.dispatch(ticket) if fault == "race" else ()
    obj.chmod(0o600)
    obj.write_bytes(b"!")
    obj.chmod(0o400)
    with pytest.raises(Refusal, match="INPUT_MISMATCH"):
        if fault == "race":
            assert data == (b"\0",)
            s.stage(ticket, b"\1")
        else:
            s.dispatch(ticket)
    assert lab.store.prefix().sequence == 0


def test_parent_swap(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    s = lab.service
    a, b, c = s.submit(uid(555), 0, lab.spec).tasks
    t = lab.start(a)
    req = lab.request(t, 0)
    s.publish(t, req, 1)
    with pytest.raises(Refusal, match="INPUT_UNAVAILABLE"):
        s.queue(b)
    lab.anchor(req, 0)
    t = lab.start(b)
    swapped = lab.request(t, 1, swap=True)
    invocation = s.status(b).invocation
    assert invocation
    with pytest.raises(Refusal, match="INPUT_MISMATCH|PORT_MISMATCH"):
        s.publish(t, swapped, 2)
    assert lab.store.winner(b, 1) is None
    assert s.settle(b, t.attempt, "abstained", key("abstained")).state == "ABSTAINED"
    assert s.queue(c).state == "BLOCKED"


@pytest.mark.parametrize("fault", ["cycle", "bad_port", "expansion", "fit", "quota"])
def test_invalid_dag(tmp_path: Path, fault: str) -> None:
    class Invalid(Scenario):
        def add(self, kind_name: str, **fields: Any) -> str:
            if kind_name == "StepTemplate" and fault == "cycle":
                fields.update(dependencies=[fields["id"]])
            if (
                kind_name == "InputBinding"
                and fields.get("predecessor_step")
                and fault == "bad_port"
            ):
                fields.update(predecessor_port="other")
            if kind_name == "WorkflowTemplate" and fault == "expansion":
                fields.update(expansion_policy=self.add("ExpansionPolicy"))
            if kind_name == "Operation" and fault == "fit":
                fields.update(name="fit")
            if kind_name == "ResourceBudget" and fault == "quota":
                fields.update(max_output_bytes=2)
            return super().add(kind_name, **fields)

    lab = Lab(tmp_path, scenario=Invalid)
    with pytest.raises(
        Refusal, match="CYCLE|PORT_MISMATCH|EXPANSION_DENIED|SCOPE_UNSUPPORTED|BUDGET_EXCEEDED"
    ):
        lab.service.submit(uid(555), 0, lab.spec)
    assert lab.service.revision == 0
