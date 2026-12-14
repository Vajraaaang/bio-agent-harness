"""Additional T08 acceptance controls on private process-local test doubles only."""

import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest

from devharness.bio.estimands.evidence import DesignRefusal
from devharness.custody.v3.codec import Refusal
from devharness.runtime.investigations.approval import Approval
from devharness.runtime.investigations.execution import Execution
from devharness.runtime.investigations.history import History
from devharness.runtime.investigations.invocation import Job, Result
from devharness.runtime.investigations.spend import Spending
from devharness.runtime.workflows.template import plus

from ..contracts.make_vectors import uid
from ..custody.fixtures import ACTOR, CODEC
from ..t03.fixtures import DOMAIN, make
from .fixtures import alternative
from .host import SCREEN, Host, Vault, worker


def test_a06_adaptive_followup_and_ordered_close(tmp_path: Path) -> None:
    host = Host(tmp_path / "store", count=2)
    h = host.history
    trials = []
    # The score vectors are observed on the discovery side, after registration.
    # An independent oracle takes the largest column sum, with abstention on ties.
    for i, values in enumerate((((5, 2), (3, 1)), ((2, 4), (2, 5)))):
        first, second = map(sum, zip(*values, strict=True))
        h.observe(replace(SCREEN, id=uid(850 + i), session=uid(880 + i), scores=(first, second)))
        if i:
            with pytest.raises(Refusal, match="SLOT_SCOPE"):
                host.propose(host.case(0))
        if second > first:
            with pytest.raises(Refusal, match="SLOT_SCOPE"):
                host.propose(host.case(i))
            host.fixtures[i] = alternative(host.fixtures[i])
        trial = host.case(i)
        frozen = host.propose(trial)
        key = frozen.plan.digest
        trials.append(frozen.plan.payload["estimand"])
        host.approval.freeze(trial, frozen)
        host.approval.approve(trial, key, host.pair(frozen))
        Spending(h).charge(trial, key)
        vault = Vault(host, frozen, i)
        for step in trial.scope.steps:
            Execution(h).run(trial, key, step, vault, worker)
        Execution(h).close(trial, key)
        assert vault.calls == 1
    assert len(set(trials)) == 2
    state = host.reopen().load().state
    assert state["closed"] == [uid(650), uid(651)]
    assert [c["allocation"] for c in state["charges"]] == [25_000_000] * 2
    assert [c["partition"] for c in state["charges"]] == [uid(500), uid(501)]
    assert host.remote.calls == 2
    with pytest.raises(Refusal, match="ALLOCATION_DENIED"):
        Approval(host.reopen()).propose(host.case(0))


def test_a06_tie_does_not_allow_second_screen(tmp_path: Path) -> None:
    host = Host(tmp_path / "store")
    host.history.observe(replace(SCREEN, scores=(5, 5)))
    host.history.observe(replace(SCREEN, id=uid(846)))
    with pytest.raises(Refusal, match="DECISION_REQUIRED"):
        host.propose(host.trial)
    assert host.remote.calls == 0


def test_a23_rollback_cannot_refund(tmp_path: Path) -> None:
    host = Host(tmp_path / "store")
    frozen, _ = host.start()
    with sqlite3.connect(host.store.database) as db, sqlite3.connect(tmp_path / "old") as old:
        db.backup(old)
        Spending(host.history).charge(host.trial, frozen.plan.digest)
        old.backup(db)
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        host.history.load()
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        host.reopen()
    assert host.remote.calls == 1


def test_a24_reassign_program_after_registration(tmp_path: Path) -> None:
    host = Host(tmp_path / "store")
    program = replace(host.program, id=uid(480))
    other = History(host.history.coordinator, host.remote, program)
    with pytest.raises(Refusal, match="WRONG_DOMAIN"):
        other.load()
    with pytest.raises(Refusal):
        other.initialize()
    slot = replace(program.slots[0], allocation=50_000_001)
    with pytest.raises(Refusal, match="ALLOCATION_DENIED"):
        History(host.history.coordinator, host.remote, replace(program, slots=(slot,)))


def test_a27_verified_unrelated_successor_then_reconsent(tmp_path: Path) -> None:
    host = Host(tmp_path / "store")
    frozen, auth = host.start()
    service = Spending(host.history)
    snap = host.history.load()
    prefix = snap.floor.prefix
    anchor = make("AnchorIntent", id=uid(865), dependency_versions="7" * 64)
    append = CODEC.make(
        "WitnessAppend",
        dict(
            intent_id=uid(865),
            intent_digest=anchor.digest,
            domain_sequence=1,
            expected_previous_digest=prefix.witness,
            decision_budget_digest=service.budget(snap).digest,
            event_history_digest=prefix.event,
            exposure_registry_digest=prefix.exposure,
            execution_root_digest=prefix.execution,
        ),
    )
    host.remote.append(DOMAIN, append.raw)
    service.unrelated(anchor.raw, append.raw)
    key = frozen.plan.digest
    service.charge(host.trial, key)
    host.now = plus(host.now, 60)
    vault = Vault(host, frozen)
    step = host.trial.scope.steps[0]
    with pytest.raises(Refusal, match="AUTHORIZATION_REQUIRED"):
        Execution(host.history).run(host.trial, key, step, vault, worker)
    assert vault.calls == 0
    host.approval.approve(host.trial, key, host.pair(frozen), replaces=auth)
    Execution(host.reopen()).run(host.trial, key, step, vault, worker)
    assert host.remote.calls == 2 and vault.calls == 1
    assert len(host.history.load().state["charges"]) == 1
    host.store.advance(ACTOR, uid(99), 1)
    with pytest.raises(Refusal, match="SNAPSHOT_MISMATCH"):
        Execution(host.reopen()).run(host.trial, key, host.trial.scope.steps[1], vault, worker)


@pytest.mark.parametrize("case", ["assignment", "object", "metadata", "counts"])
def test_a03_a37_substituted_opening_is_terminal(tmp_path: Path, case: str) -> None:
    host = Host(tmp_path / "store")
    frozen, _ = host.start()
    key = frozen.plan.digest
    Spending(host.history).charge(host.trial, key)
    vault = Vault(host, frozen)
    fixture = vault.fixture
    if case == "assignment":
        fixture.opening = fixture.object_opening
    elif case == "object":
        fixture.object_opening = fixture.opening
    elif case == "metadata":
        fixture.assignment = b"\x03"
    else:
        fixture.data = fixture.data[:-1] + b"\x01"
    step = host.trial.scope.steps[0]
    with pytest.raises(Refusal):
        Execution(host.history).run(host.trial, key, step, vault, worker)
    assert vault.calls == 1 and host.remote.calls == 1
    with pytest.raises(Refusal, match="NOT_RETRYABLE"):
        Execution(host.reopen()).run(host.trial, key, step, vault, worker)
    assert not host.history.load().state["active"]["winners"]


def test_a35_preflight_blocks_charge(tmp_path: Path) -> None:
    host = Host(tmp_path / "store", features=tuple(f"G{i:05}" for i in range(20_000)))
    host.history.observe(SCREEN)
    with pytest.raises(DesignRefusal, match="RESOLUTION_UNATTAINABLE") as failure:
        host.approval.propose(host.trial)
    assert "1/256" in failure.value.condition and "1/500000" in failure.value.condition
    assert failure.value.spend is None and host.remote.calls == 0
    assert host.history.load().state["active"] is None


def test_a27_revoked_at_publication(tmp_path: Path) -> None:
    host = Host(tmp_path / "store")
    frozen, _ = host.start()
    key = frozen.plan.digest
    Spending(host.history).charge(host.trial, key)
    vault = Vault(host, frozen)

    def revoke(job: Job) -> Result:
        host.revoked.add(host.keys[1].public.digest)
        return worker(job)

    with pytest.raises(Refusal, match="REVOKED"):
        Execution(host.history).run(host.trial, key, host.trial.scope.steps[0], vault, revoke)
    assert not host.history.load().state["active"]["winners"]


def test_unknown_lineage_stops_future_use(tmp_path: Path) -> None:
    host = Host(tmp_path / "store")
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        host.history.observe(replace(SCREEN, source="unregistered"))
    host.history.observe(SCREEN)
    with pytest.raises(Refusal, match="ALLOCATION_DENIED"):
        Approval(host.reopen()).propose(host.trial)


def test_reapproval_during_lost_reply_does_not_erase_debit(tmp_path: Path) -> None:
    host = Host(tmp_path / "store")
    frozen, auth = host.start()
    host.remote.lost = True
    key = frozen.plan.digest
    with pytest.raises(ConnectionError):
        Spending(host.history).charge(host.trial, key)
    with pytest.raises(Refusal, match="RECONCILE_FIRST"):
        host.approval.approve(host.trial, key, host.pair(frozen), replaces=auth)
    Spending(host.reopen()).charge(host.trial, key)
    assert host.remote.calls == len(host.history.load().state["charges"]) == 1


def test_held_route_never_reserves(tmp_path: Path) -> None:
    host = Host(tmp_path / "store")
    frozen, _ = host.start()
    host.denied.add("t08_fixture_premises")
    with pytest.raises(Refusal, match="ACCESS_FENCED"):
        Spending(host.history).charge(host.trial, frozen.plan.digest)
    assert host.remote.calls == 0


def test_a03_uses_immutable_copy_during_path_swap(tmp_path: Path) -> None:
    host = Host(tmp_path / "store")
    frozen, _ = host.start()
    path = tmp_path / "handler"
    path.write_bytes(host.trial.image.handler)
    trial = replace(host.trial, image=replace(host.trial.image, handler=path.read_bytes()))
    key = frozen.plan.digest
    Spending(host.history).charge(trial, key)
    vault = Vault(host, frozen)

    def replace_source(job: Job) -> Result:
        path.write_bytes(b"different handler")
        assert job.image.handler == b"handler 1"
        return worker(job)

    Execution(host.history).run(trial, key, trial.scope.steps[0], vault, replace_source)
    altered = replace(trial, image=replace(trial.image, handler=path.read_bytes()))
    with pytest.raises(Refusal, match="SNAPSHOT_MISMATCH"):
        Execution(host.history).run(altered, key, trial.scope.steps[1], vault, worker)
    assert len(host.history.load().state["active"]["winners"]) == 1


def test_hidden_expansion_rejected_before_approval(tmp_path: Path) -> None:
    host = Host(tmp_path / "store")
    host.history.observe(SCREEN)
    frozen = host.propose(host.trial)
    forged = replace(frozen, steps=(*frozen.steps, frozen.steps[-1]))
    with pytest.raises(Refusal, match="SNAPSHOT_MISMATCH"):
        host.approval.freeze(host.trial, forged)
    assert host.history.load().state["active"] is None
