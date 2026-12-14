"""Independent review counterexamples. Only synthetic fixture authorities are used."""

from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any

import pytest

from devharness.custody.v3.codec import Refusal
from devharness.custody.v3.store import Store
from devharness.runtime.backends import Host
from devharness.runtime.recovery.restart import recover
from devharness.runtime.resources.budget import STREAM
from devharness.runtime.storage import Query

from ..t02.test_paths import key
from .test_pages import table
from .test_worker import prepare


@pytest.mark.parametrize("when", ["before", "commit"])
@pytest.mark.parametrize("event", ["cancel", "takeover"])
def test_fence_hold(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, event: str, when: str) -> None:
    lab, runtime, t = prepare(tmp_path, Host())
    assignment, profile, _ = runtime.start(t)
    service = lab.service

    def change() -> None:
        if event == "cancel":
            service.cancel(t.task)
            service.settle(t.task, t.attempt, "cancelled", key("cancelled"))
        else:
            recover(lab.c, lab, 1)

    original = Store.domain_compare_exchange

    def intercept(store: Store, actor: str, namespace: str, *args: Any, **kwargs: Any) -> int:
        if namespace == STREAM:
            change()
        return original(store, actor, namespace, *args, **kwargs)

    if when == "before":
        change()
    else:
        monkeypatch.setattr(Store, "domain_compare_exchange", intercept)
    with pytest.raises(Refusal):
        runtime.holds.reserve(assignment, profile, runtime.host, runtime.binding)
    assert not runtime.holds.active()
    assert not lab.store.domain_read(STREAM)[0]


def test_scratch_cleanup_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lab, runtime, t = prepare(tmp_path, Host())
    failed = []
    original = TemporaryDirectory.cleanup

    def failure(directory: TemporaryDirectory[str]) -> None:
        failed.append(directory)
        raise OSError("simulated scratch cleanup loss")

    with monkeypatch.context() as patch:
        patch.setattr(TemporaryDirectory, "cleanup", failure)
        with pytest.raises(Refusal):
            runtime.execute(t)
    receipt = runtime.holds.history()[t.attempt]
    assert receipt.usage and not receipt.usage.cleaned
    assert len(runtime.holds.active()) == 1 and lab.service.status(t.task).reserved
    with pytest.raises(Refusal, match="TERMINATION_UNVERIFIED"):
        lab.service.settle(t.task, t.attempt, "failed", key("failed"))
    with pytest.raises(Refusal):
        runtime.reconcile(t.task, t.attempt, key("cleanup"))
    assert len(failed) == 1
    original(failed[0])
    runtime.reconcile(t.task, t.attempt, key("cleanup"))
    assert not runtime.holds.active()
    assert not lab.service.settle(t.task, t.attempt, "failed", key("failed")).reserved


@pytest.mark.parametrize("group", [1, 2])
@pytest.mark.parametrize("y", [None, 2**54, -(2**54), 7])
def test_projection_layout(tmp_path: Path, group: int, y: int | None) -> None:
    q, scope, src = table(tmp_path, data_columns={"x": [0, 2], "y": [y, 4]}, group=group)
    spec = Query(fields=("x", "y"), minimum=1)
    if y == 7:
        with q.open(scope, src, spec) as view:
            assert view.page().rows == ((2, 4),)
        return
    with pytest.raises(Refusal), q.open(scope, src, spec) as view:
        view.page()


@pytest.mark.parametrize("change", ["assignment", "profile", "expiry"])
def test_exact_reservation(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, change: str) -> None:
    lab, runtime, t = prepare(tmp_path, Host())
    assignment, profile, _ = runtime.start(t)
    if change == "assignment":
        assignment = assignment.model_copy(update={"plan": "f" * 64})
    elif change == "profile":
        profile = profile.model_copy(update={"wall_seconds": 10})
    else:
        original = Store.domain_compare_exchange

        def expire(store: Store, actor: str, namespace: str, *args: Any, **kwargs: Any) -> int:
            lab.policy.now = assignment.attempt.expiry
            return original(store, actor, namespace, *args, **kwargs)

        monkeypatch.setattr(Store, "domain_compare_exchange", expire)
    with pytest.raises(Refusal):
        runtime.holds.reserve(assignment, profile, runtime.host, runtime.binding)
    assert not runtime.holds.active()
