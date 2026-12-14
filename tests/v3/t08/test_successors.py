"""A27. A signed extension can be unrelated before or after the one debit."""

from pathlib import Path

import pytest

from devharness.custody.v3.codec import Record, Refusal
from devharness.runtime.investigations.execution import Execution
from devharness.runtime.investigations.spend import Spending

from ..contracts.make_vectors import uid
from ..custody.fixtures import ACTOR, CODEC
from ..t03.fixtures import DOMAIN, make
from .host import Host, Vault, worker


def extension(
    service: Spending,
    n: int,
    *,
    vector: str = "7" * 64,
    publication: str = "8" * 64,
    changed: str | None = None,
) -> tuple[Record, Record]:
    snap = service.history.load()
    prefix = snap.floor.prefix
    anchor = make("AnchorIntent", id=uid(n), dependency_versions=vector, publication=publication)
    body = dict(
        intent_id=uid(n),
        intent_digest=anchor.digest,
        domain_sequence=snap.state["ordinal"] + 1,
        expected_previous_digest=snap.state["chain"][-1],
        decision_budget_digest=service.budget(snap).digest,
        event_history_digest=prefix.event,
        exposure_registry_digest=prefix.exposure,
        execution_root_digest=prefix.execution,
    )
    if changed:
        body[changed] = "3" * 64
    request = CODEC.make("WitnessAppend", body)
    service.history.witness.append(DOMAIN, request.raw)
    return anchor, request


@pytest.mark.parametrize("interrupt", [False, True])
def test_a27_after_debit_and_between_steps(tmp_path: Path, interrupt: bool) -> None:
    host = Host(tmp_path / "store")
    frozen, _ = host.start()
    key = frozen.plan.digest
    steps = host.trial.scope.steps
    service = Spending(host.history)
    service.charge(host.trial, key)
    vault = Vault(host, frozen)
    before = host.history.load().state
    if interrupt:

        def stop(point: str) -> None:
            if point == "ACCESS_AUTHORIZED":
                raise InterruptedError

        host.history.hook = stop
        with pytest.raises(InterruptedError):
            Execution(host.history).run(host.trial, key, steps[0], vault, worker)
        host.history.hook = lambda _: None
    first, append = extension(service, 865)
    service.unrelated(first.raw, append.raw)
    restored = host.reopen()
    Spending(restored).unrelated(first.raw, append.raw)
    Execution(restored).run(host.trial, key, steps[0], vault, worker)
    other = Spending(restored)
    second, next_request = extension(other, 866, publication="9" * 64)
    other.unrelated(second.raw, next_request.raw)
    restored = host.reopen()
    Spending(restored).charge(host.trial, key)
    Execution(restored).run(host.trial, key, steps[1], vault, worker)
    after = restored.load().state
    assert len(after["charges"]) == vault.calls == 1
    assert after["charges"] == before["charges"]
    assert after["chain"][1] == before["chain"][1] and len(after["chain"]) == 4
    assert set(host.remote.log) == {uid(600), uid(865), uid(866)}
    host.store.advance(ACTOR, uid(99), 1)
    with pytest.raises(Refusal, match="SNAPSHOT_MISMATCH"):
        Execution(restored).run(host.trial, key, steps[2], vault, worker)


@pytest.mark.parametrize(
    "case",
    [
        "versions",
        "publication",
        "policy",
        "decision_budget_digest",
        "execution_root_digest",
        "event_history_digest",
        "exposure_registry_digest",
    ],
)
def test_a27_reject_related_or_changed_successor(tmp_path: Path, case: str) -> None:
    host = Host(tmp_path / "store")
    frozen, _ = host.start()
    key = frozen.plan.digest
    service = Spending(host.history)
    service.charge(host.trial, key)
    vault = Vault(host, frozen)
    publication = "7" * 64
    if case == "publication":
        Execution(host.history).run(host.trial, key, host.trial.scope.steps[0], vault, worker)
        row = host.history.load().state["active"]["winners"][0]
        publication = CODEC.decode(row["publication"].encode()).digest
    if case == "policy":
        host.denied.add("t08_disjoint_scope")
    vector = frozen.plan.payload["dependency_versions"] if case == "versions" else "9" * 64
    anchor, append = extension(
        service,
        865,
        vector=vector,
        publication=publication,
        changed=case if case.endswith("digest") else None,
    )
    with pytest.raises(Refusal, match="SCOPE_FENCED|PREFIX_DIVERGENCE|ACCESS_FENCED"):
        service.unrelated(anchor.raw, append.raw)
    assert host.history.load().state["ordinal"] == 1
    with pytest.raises(Refusal, match="PREFIX_DIVERGENCE"):
        Execution(host.reopen()).run(
            host.trial, key, host.trial.scope.steps[int(case == "publication")], vault, worker
        )
    assert vault.calls == int(case == "publication")


def test_a27_changed_lookup_fences_recovered_successor(tmp_path: Path) -> None:
    host = Host(tmp_path / "store")
    frozen, _ = host.start()
    key = frozen.plan.digest
    service = Spending(host.history)
    service.charge(host.trial, key)
    vault = Vault(host, frozen)
    anchor, append = extension(service, 865)
    service.unrelated(anchor.raw, append.raw)
    host.remote.log[uid(865)] = host.remote.log[uid(600)]
    with pytest.raises(Refusal, match="PREFIX_DIVERGENCE"):
        Execution(host.reopen()).run(host.trial, key, host.trial.scope.steps[0], vault, worker)
    assert vault.calls == 0 and len(host.history.load().state["charges"]) == 1
