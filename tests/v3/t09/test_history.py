import json
from pathlib import Path
from typing import Any

import pytest

from devharness.custody.v3.checkpoints.model import (
    Apply,
    Asset,
    Barrier,
    Cut,
    Edge,
    Extend,
    Fork,
    Operation,
    Preview,
)
from devharness.custody.v3.codec import Refusal
from devharness.runtime.scheduling.model import RULES, Ticket
from devharness.runtime.scheduling.service import Scheduler
from devharness.runtime.workflows.template import plus

from ..contracts.make_vectors import uid
from ..contracts.schema import STAMP
from ..custody.fixtures import ACTOR
from ..t02.test_paths import V, key, use
from .fixtures import Lab


def test_t00_mapping() -> None:
    path = Path(__file__).resolve().parents[3] / "contracts/v3/transitions.json"
    edges = json.loads(path.read_bytes())["machines"]["Task"]["edges"]
    assert RULES == tuple(
        (tuple(e["from"]), e["to"], e["action"], tuple(e["require"]))
        for e in edges
        if e["action"] not in {"recover_stage", "recover_run", "recover_wait", "succeed"}
    )


def test_a28_sibling_closure(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    s = lab.service
    a, b, _ = s.submit(uid(555), 0, lab.spec).tasks
    t = lab.start(a)
    req = lab.request(t, 0)
    s.publish(t, req, 1)
    lab.anchor(req, 0)
    t = lab.start(b)
    late = lab.request(t, 1)
    c = lab.c
    root, donor = lab.p.root, lab.p.outputs[0]
    branch, sibling = lab.p.branch, key("sibling")

    def change(op: Operation) -> str:
        return c.execute(ACTOR, uid(800 + c.revision), c.revision, op)[0]

    change(Cut(branch=branch, checkpoint=key("shared"), retained=tuple(sorted([root, donor]))))
    change(
        Fork(
            branch=branch,
            replacement=sibling,
            target=key("shared"),
            retire=False,
            reason=key("other"),
        )
    )
    assets = [
        Asset(
            key=key("import"),
            kind="import",
            versions=V,
            parents=(Edge(parent=donor, role="MEMBERSHIP"),),
        ),
        Asset(
            key=key("cache"),
            kind="cache",
            versions=V,
            parents=(Edge(parent=key("import"), role="COMPUTE"),),
        ),
        Asset(
            key=key("review"),
            kind="review",
            versions=V,
            parents=(Edge(parent=donor, role="EVIDENCE"),),
        ),
        Asset(
            key=key("report"),
            kind="report",
            versions=V,
            parents=(Edge(parent=key("review"), role="DISPLAY"),),
        ),
    ]
    for asset in assets:
        change(Extend(branch=sibling, asset=asset))
        assert c.can_use(use(asset.key, sibling)).eligible
    correction = key("donor correction")
    change(Barrier(correction=correction, reason=key("identity error")))
    with pytest.raises(Refusal, match="SCOPE_FENCED"):
        s.publish(t, late, 2)
    preview = change(Preview(correction=correction, changed=(donor,)))
    _, impact = c.execute(
        ACTOR, uid(980), c.revision, Apply(correction=correction, preview=preview)
    )
    assert set(impact.affected) == {donor, *(a.key for a in assets)}
    assert c.can_use(use(root, branch)).eligible and c.can_use(use(root, sibling)).eligible
    assert all(not c.can_use(use(x, sibling)).eligible for x in impact.affected)
    with pytest.raises(Refusal, match="STALE_REVISION"):
        s.publish(t, late, 2)
    assert s.status(a).state == "SUCCEEDED" and lab.store.winner(b, 1) is None


@pytest.mark.parametrize("side", ["before", "after"])
@pytest.mark.parametrize(
    "action",
    [
        "wait",
        "approve",
        "cancel",
        "cleanup",
        "renew",
        "interrupt",
        "retry",
        "retry_ready",
        "failed",
        "abstain",
        "supersede",
        "release",
        "block",
    ],
)
def test_lost_control(tmp_path: Path, side: str, action: str) -> None:
    lab = Lab(tmp_path)
    s = lab.service
    spec = (
        lab.spec.model_copy(update=dict(human=(uid(10),)))
        if action in {"wait", "approve"}
        else lab.spec
    )
    task, child, _ = s.submit(uid(555), 0, spec).tasks
    if action != "wait":
        s.queue(task)
    t = None
    if action not in {"wait", "approve"}:
        t = s.lease(task, uid(89))
    if t and action == "cleanup":
        s.cancel(task)
    if t and action == "retry_ready":
        s.settle(task, t.attempt, "transient", key("transient"))
    if t and action == "release":
        s.supersede(task, key("superseded"))
    if t and action == "block":
        s.settle(task, t.attempt, "failed", key("failed"))
        task = child
    original = s.status(task)
    prior = lab.store.prefix()

    def hook(point: str) -> None:
        if point == f"{side}_domain_commit":
            raise ConnectionError

    other = Lab(tmp_path, retained=prior, now=plus(STAMP, 1), hook=hook)
    a = other.service
    ticket = t
    with pytest.raises(ConnectionError):
        control(a, action, task, ticket)
    restored = Lab(tmp_path, retained=prior, now=plus(STAMP, 1))
    assert (restored.service.status(task) == original) == (side == "before")
    assert restored.store.prefix().sequence == 0


def control(s: Scheduler, action: str, task: str, t: Ticket | None) -> None:
    if action in {"wait", "retry_ready", "block"}:
        s.queue(task)
    elif action == "approve":
        s.approve(task, key("decision"))
    elif action == "supersede":
        s.supersede(task, key("superseded"))
    elif action == "cancel":
        s.cancel(task)
    elif action == "interrupt":
        s.interrupt(task)
    elif t and action == "renew":
        s.heartbeat(t)
    else:
        assert t
        outcome: Any = {
            "cleanup": "cancelled",
            "release": "superseded",
            "retry": "transient",
            "failed": "failed",
            "abstain": "abstained",
        }[action]
        s.settle(task, t.attempt, outcome, key(outcome))
