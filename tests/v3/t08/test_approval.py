from dataclasses import replace
from pathlib import Path

import pytest

from devharness.custody.v3.codec import Refusal
from devharness.runtime.authority.domain import request_confirmation
from devharness.runtime.investigations.approval import Approval
from devharness.runtime.investigations.spend import Spending
from devharness.runtime.workflows.template import plus

from ..contracts.make_vectors import uid
from ..custody.fixtures import ACTOR
from .host import SCREEN, Host


def test_a06_a27_fresh_decision_and_current_renewal(tmp_path: Path) -> None:
    host = Host(tmp_path / "store")
    with pytest.raises(Refusal, match="DECISION_REQUIRED"):
        host.approval.propose(host.trial)
    frozen, auth = host.start()
    assert host.remote.calls == 0
    other = Approval(host.reopen())
    host.now = plus(host.now, 60)
    pair = host.pair(frozen)
    assert auth != other.approve(host.trial, frozen.plan.digest, pair, replaces=auth)
    host.revoked.add(host.keys[0].public.digest)
    with pytest.raises(Refusal, match="REVOKED"):
        other.approve(host.trial, frozen.plan.digest, pair)
    host.revoked.clear()
    host.store.advance(ACTOR, uid(99), 1)
    with pytest.raises(Refusal, match="SNAPSHOT_MISMATCH"):
        other.approve(host.trial, frozen.plan.digest, pair)
    assert host.remote.calls == 0
    with pytest.raises(Refusal):
        request_confirmation()


@pytest.mark.parametrize("purpose", ["benchmark", "confirmation", "review", "exploration"])
def test_a06_contaminated_across_scopes(tmp_path: Path, purpose: str) -> None:
    host = Host(tmp_path / "store")
    host.history.observe(SCREEN)
    host.history.observe(
        replace(
            SCREEN,
            id=uid(860),
            source="fresh0",
            purpose=purpose,
            session=uid(863),
            study=uid(864),
            branch=uid(865),
            aim=uid(866),
            kind="failure",
            status="uncertain",
            scores=(),
        )
    )
    with pytest.raises(Refusal, match="EXPOSURE_UNSAFE"):
        Approval(host.reopen()).propose(host.trial)
    assert host.remote.calls == 0


def test_a23_response_loss_then_cancel(tmp_path: Path) -> None:
    host = Host(tmp_path / "store")
    frozen, _ = host.start()
    key = frozen.plan.digest
    host.remote.lost = True
    with pytest.raises(ConnectionError):
        Spending(host.history).charge(host.trial, key)
    assert host.remote.calls == 1
    h = host.reopen()
    assert h.load().state["active"]["phase"] == "WITNESS_PENDING"
    service = Spending(h)
    service.fence(key, "cancelled")
    host.revoked.add(host.keys[0].public.digest)
    host.store.advance(ACTOR, uid(99), 1)
    service.charge(host.trial, key)
    service.charge(host.trial, key)
    assert host.remote.calls == 1
    s = host.reopen().load().state
    assert s["active"]["fence"] == "cancelled" and s["active"]["partition_state"] == "CONSUMED"
    assert [c["allocation"] for c in s["charges"]] == [50_000_000]
