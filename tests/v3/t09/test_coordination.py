"""T02 barrier and T09 reservation races across real WAL commits and restart."""

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from typing import Any

import pytest

from devharness.custody.v3.checkpoints.model import Asset, Barrier
from devharness.custody.v3.codec import Refusal
from devharness.runtime.eligibility.service import Use
from devharness.runtime.scheduling.model import Ticket
from devharness.runtime.workflows.template import plus

from ..contracts.make_vectors import uid
from ..contracts.schema import STAMP
from ..custody.fixtures import ACTOR
from ..t02.test_paths import Policy, key, use
from .fixtures import Lab
from .test_join import JoinLab, Parallel


def prepare(path: Path, action: str) -> tuple[Lab, str, Ticket | None]:
    lab = Lab(path)
    s = lab.service
    task = s.submit(uid(555), 0, lab.spec).tasks[0]
    s.queue(task)
    ticket = None
    if action != "lease":
        ticket = s.lease(task, uid(89))
        if action == "stage":
            s.dispatch(ticket)
    return lab, task, ticket


def operate(lab: Lab, task: str, ticket: Ticket | None, action: str) -> object:
    if ticket is None:
        return lab.service.lease(task, uid(89))
    if action == "dispatch":
        return lab.service.dispatch(ticket)
    lab.service.stage(ticket, b"\1")
    return None


@pytest.mark.parametrize("action", ["dispatch", "lease", "stage"])
@pytest.mark.parametrize("first", ["scheduler", "barrier"])
def test_barrier_lock_order(
    tmp_path: Path, action: str, first: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    initial, task, ticket = prepare(tmp_path, action)
    held = Event()
    competing = Event()
    armed = True

    def hook(point: str) -> None:
        nonlocal armed
        if armed and point == "locked_domain":
            armed = False
            held.set()
            assert competing.wait(5), "other operation never reached its boundary"

    lab = Lab(tmp_path, retained=initial.store.prefix(), hook=hook)
    c = lab.c
    barrier = Barrier(correction=key("donor"), reason=key("identity"))

    def correct() -> None:
        # The winning writer changes the retained journal prefix but not T02's
        # revision. A stale CAS is retryable only with a new exact prefix.
        try:
            c.execute(ACTOR, uid(6000), 1, barrier)
        except Refusal as exc:
            assert str(exc) == "STALE_REVISION"
            c.execute(ACTOR, uid(6000), 1, barrier)

    if first == "scheduler":
        # The command now owns the T02 lock and has captured its prefix.
        exchange = lab.store.domain_compare_exchange

        def signal(*args: Any, **kwargs: Any) -> int:
            if held.is_set():
                competing.set()
            return exchange(*args, **kwargs)

        monkeypatch.setattr(lab.store, "domain_compare_exchange", signal)
    else:
        # Pause the scheduler immediately before its CAS, after all preparation.
        exchange = lab.store.domain_compare_exchange

        def interleave(*args: Any, **kwargs: Any) -> int:
            if not held.is_set() and args[1] == "scheduler.v1":
                competing.set()
                assert held.wait(5)
            return exchange(*args, **kwargs)

        monkeypatch.setattr(lab.store, "domain_compare_exchange", interleave)

    with ThreadPoolExecutor(max_workers=2) as pool:
        operation = pool.submit(operate, lab, task, ticket, action)
        assert (held if first == "scheduler" else competing).wait(5)
        correction = pool.submit(correct)
        correction.result(timeout=8)
        if first == "barrier":
            with pytest.raises(Refusal, match="SCOPE_FENCED|STALE_REVISION"):
                operation.result(timeout=8)
        else:
            result = operation.result(timeout=8)
            if action == "dispatch":
                assert result == (b"\0",)
    assert c.revision == 2
    resumed = Lab(tmp_path, retained=lab.store.prefix())
    assert not resumed.c.can_use(use(lab.p.root, lab.p.branch)).eligible
    expected = {"lease": "LEASED", "dispatch": "RUNNING", "stage": "STAGING"}
    before = {"lease": "READY", "dispatch": "LEASED", "stage": "RUNNING"}
    assert (
        resumed.service.status(task).state == (expected if first == "scheduler" else before)[action]
    )
    assert resumed.store.winner(task, 1) is None


@pytest.mark.parametrize("action", ["dispatch", "lease", "stage"])
def test_policy_revocation_at_commit(tmp_path: Path, action: str) -> None:
    initial, task, ticket = prepare(tmp_path, action)
    revoked = False

    class Current(Policy):
        def science(self, request: Use, asset: Asset) -> bool:
            return not revoked

    def hook(point: str) -> None:
        nonlocal revoked
        if point == "before_domain_commit":
            revoked = True

    lab = Lab(tmp_path, retained=initial.store.prefix(), hook=hook)
    lab.c.policy = Current()
    before = lab.service.status(task)
    with pytest.raises(Refusal, match="VERIFICATION_REQUIRED|SCOPE_FENCED"):
        operate(lab, task, ticket, action)
    assert revoked and lab.service.status(task) == before


@pytest.mark.parametrize("cap", [4, 5])
@pytest.mark.parametrize("queued", [False, True])
def test_reserved_retry(tmp_path: Path, cap: int, queued: bool) -> None:
    class Tight(Parallel):
        def add(self, kind_name: str, **fields: Any) -> str:
            if kind_name == "ResourceBudget":
                fields.update(max_output_bytes=cap)
            return super().add(kind_name, **fields)

    lab = JoinLab(tmp_path, scenario=Tight)
    s = lab.service
    a, b, child = s.submit(uid(555), 0, lab.spec).tasks
    s.queue(a)
    s.queue(b)
    left = s.lease(a, uid(89))
    right = s.lease(b, uid(90))
    assert s.settle(a, left.attempt, "transient", key("transient")).state == "RETRY_WAIT"
    if queued:
        lab.policy.now = plus(STAMP, 2)
        s.queue(a)
    saved = lab.store.prefix()
    restored = JoinLab(tmp_path, scenario=Tight, retained=saved, now=plus(STAMP, 2))
    s = restored.service
    second = s.settle(b, right.attempt, "transient", key("transient"))
    restored.policy.now = plus(STAMP, 4)
    if not queued:
        s.queue(a)
    if cap == 4:
        assert (second.state, second.reason) == ("FAILED", "BUDGET_EXCEEDED")
    else:
        assert second.state == "RETRY_WAIT"
        s.queue(b)
    first = s.lease(a, uid(89))
    assert first.generation == 2
    s.settle(a, first.attempt, "failed", key("failed"))
    reopened = JoinLab(
        tmp_path, scenario=Tight, retained=restored.store.prefix(), now=restored.policy.now
    )
    s = reopened.service
    if cap == 5:
        other = s.lease(b, uid(90))
        assert other.generation == 2
        s.settle(b, other.attempt, "failed", key("failed"))
    assert s.status(b).state == "FAILED"
    assert s.queue(child).state == "BLOCKED"


def test_transitive_policy_at_commit(tmp_path: Path) -> None:
    """The middle producer alone cannot establish permission on its ancestors."""
    lab = Lab(tmp_path)
    a, b, last = lab.service.submit(uid(555), 0, lab.spec).tasks
    for i, task in enumerate((a, b)):
        ticket = lab.start(task)
        req = lab.request(ticket, i)
        lab.service.publish(ticket, req, i + 1)
        lab.anchor(req, i)
    lab.service.queue(last)
    ticket = lab.service.lease(last, uid(89))
    target = lab.p.outputs[0]
    revoked = False

    class Current(Policy):
        def science(self, request: Use, asset: Asset) -> bool:
            return not (revoked and asset.key == target)

    def hook(point: str) -> None:
        nonlocal revoked
        if point == "before_domain_commit":
            revoked = True

    resumed = Lab(tmp_path, retained=lab.store.prefix(), hook=hook)
    resumed.c.policy = Current()
    assert target not in resumed.service.assignment(ticket).invocation.artifacts
    with pytest.raises(Refusal, match="VERIFICATION_REQUIRED"):
        resumed.service.dispatch(ticket)
    assert resumed.service.status(last).state == "LEASED"


def test_changed_cut_keeps_sibling_stream(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    initial, task, ticket = prepare(tmp_path, "dispatch")
    assert ticket
    lab = Lab(tmp_path, retained=initial.store.prefix())
    exchange = lab.store.domain_compare_exchange

    def interleave(*args: Any, **kwargs: Any) -> int:
        exchange(ACTOR, "sibling.v1", 0, b'{"value":1}')
        return exchange(*args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(lab.store, "domain_compare_exchange", interleave)
        with pytest.raises(Refusal, match="STALE_REVISION"):
            lab.service.dispatch(ticket)
    assert lab.service.status(task).state == "LEASED"
    assert lab.service.dispatch(ticket) == (b"\0",)
    assert lab.store.domain_read("sibling.v1") == (1, b'{"value":1}')


@pytest.mark.parametrize("change", ["identical", "different", "barrier"])
def test_admission_interleaving(tmp_path: Path, change: str) -> None:
    """Commit on a separate handle inside can_use_batch's exact prefix check."""
    lab = Lab(tmp_path)
    peer = Lab(tmp_path, retained=lab.store.prefix())
    entered = False

    class Interleave(Policy):
        def science(self, request: Use, asset: Asset) -> bool:
            nonlocal entered
            if not entered:
                entered = True
                if change == "barrier":
                    peer.c.execute(
                        ACTOR, uid(499), 1, Barrier(correction=key("identity"), reason=key("donor"))
                    )
                else:
                    spec = peer.spec
                    if change == "different":
                        spec = spec.model_copy(update=dict(human=(uid(10),)))
                    peer.service.submit(uid(555), 0, spec)
            return True

    lab.c.policy = Interleave()
    if change == "identical":
        result = lab.service.submit(uid(555), 0, lab.spec)
        assert result == peer.service.submit(uid(555), 0, peer.spec)
    else:
        with pytest.raises(
            Refusal, match="KEY_CONFLICT" if change == "different" else "SCOPE_FENCED"
        ):
            lab.service.submit(uid(555), 0, lab.spec)
    assert entered and lab.service.revision == (0 if change == "barrier" else 1)
