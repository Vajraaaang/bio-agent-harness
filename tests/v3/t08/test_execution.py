from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import pytest

from devharness.custody.v3.codec import Refusal
from devharness.runtime.investigations.execution import Execution, Transient
from devharness.runtime.investigations.invocation import Job, Result
from devharness.runtime.investigations.spend import Spending
from devharness.runtime.workflows.template import plus

from ..contracts.make_vectors import uid
from ..custody.fixtures import ACTOR, CODEC
from .host import Host, Vault, worker


def test_a25_a37_reconstruct_and_join(tmp_path: Path) -> None:
    host = Host(tmp_path / "store")
    frozen, _ = host.start()
    key = frozen.plan.digest
    vault = Vault(host, frozen)
    s = host.trial.scope.steps
    restricted = CODEC.decode(vault.fixture.opening).payload
    visible = b"".join(
        [
            *(r.raw for r in frozen.evidence.records),
            *frozen.evidence.objects,
            *(r.raw for r in vault.pre.evidence.records),
            *vault.pre.evidence.objects,
        ]
    )
    assert restricted["secret"].encode() not in visible
    assert vault.fixture.cohort.provenance[0].encode() not in visible
    assert all(sha256(bytes([i])).hexdigest().encode() not in visible for i in range(256))
    assert b"AssignmentOpening" not in visible
    with pytest.raises(Refusal, match="SPEND_REQUIRED"):
        Execution(host.history).run(host.trial, key, s[0], vault, worker)
    assert vault.calls == 0
    Spending(host.history).charge(host.trial, key)
    with pytest.raises(Refusal, match="PORT_MISMATCH"):
        Execution(host.history).run(host.trial, key, s[1], vault, worker)
    for step in s:
        Execution(host.reopen()).run(host.trial, key, step, vault, worker)
    state = host.history.load().state["active"]
    assert len(state["winners"]) == len(state["attempts"]) == 3
    first, second, third = state["winners"]
    assert third["content"] == "8"
    joined = CODEC.decode(third["invocation"].encode()).payload
    assert joined["resolved_parent_publications"] == [
        CODEC.decode(row["publication"].encode()).digest for row in (first, second)
    ]
    assert joined["resolved_input_objects"] == [
        CODEC.decode(row["object"].encode()).digest for row in (first, second)
    ]
    assert vault.calls == host.remote.calls == 1


def test_a25_fake_worker_cannot_swap_predecessor(tmp_path: Path) -> None:
    host = Host(tmp_path / "store")
    frozen, _ = host.start()
    key = frozen.plan.digest
    vault = Vault(host, frozen)
    s = host.trial.scope.steps
    Spending(host.history).charge(host.trial, key)
    execute = Execution(host.history)
    execute.run(host.trial, key, s[0], vault, worker)

    def swap(job: Job) -> Result:
        value = replace(job.inputs[0], publication="7" * 64)
        return replace(worker(job), job=replace(job, inputs=(value,)))

    with pytest.raises(Refusal, match="INPUT_MISMATCH"):
        execute.run(host.trial, key, s[1], vault, swap)
    assert len(host.history.load().state["active"]["winners"]) == 1
    assert vault.calls == host.remote.calls == 1


def test_a03_replacement_and_correction(tmp_path: Path) -> None:
    host = Host(tmp_path / "store")
    frozen, _ = host.start()
    key = frozen.plan.digest
    vault = Vault(host, frozen)
    step = host.trial.scope.steps[0]
    for field in (
        "handler",
        "lock",
        "native",
        "adapter",
        "reference",
        "interpreter",
        "image",
        "code",
    ):
        changed = replace(host.trial, image=replace(host.trial.image, **{field: b"changed"}))
        with pytest.raises(Refusal, match="SNAPSHOT_MISMATCH"):
            Spending(host.history).charge(changed, key)
    assert vault.calls == host.remote.calls == 0
    Spending(host.history).charge(host.trial, key)

    def race(job: Job) -> Result:
        host.store.advance(ACTOR, uid(99), 1)
        return worker(job)

    with pytest.raises(Refusal, match="SNAPSHOT_MISMATCH"):
        Execution(host.history).run(host.trial, key, step, vault, race)
    assert not host.history.load().state["active"]["winners"]
    assert vault.calls == host.remote.calls == 1


def test_a27_identical_infrastructure_retry(tmp_path: Path) -> None:
    host = Host(tmp_path / "store")
    frozen, auth = host.start()
    key = frozen.plan.digest
    vault = Vault(host, frozen)
    s = host.trial.scope.steps
    Spending(host.history).charge(host.trial, key)
    execute = Execution(host.history)
    execute.run(host.trial, key, s[0], vault, worker)

    def interrupt(job: Job) -> Result:
        raise Transient

    with pytest.raises(Transient):
        execute.run(host.trial, key, s[1], vault, interrupt)
    with pytest.raises(Refusal, match="RETRY_TOO_EARLY"):
        execute.run(host.trial, key, s[1], vault, worker)
    host.now = plus(host.now, 60)
    host.approval.approve(host.trial, key, host.pair(frozen), replaces=auth)
    Execution(host.reopen()).run(host.trial, key, s[1], vault, worker)
    state = host.history.load().state["active"]
    previous, last = state["attempts"][-2:]
    assert previous["outcome"] == "transient" and last["outcome"] == "succeeded"
    assert previous["invocation"] == last["invocation"]
    assert vault.calls == host.remote.calls == 1
