"""A23, A24. Kill the actual WAL writer. Only the independent parent retains the witness."""

import multiprocessing
import os
from concurrent.futures import ThreadPoolExecutor
from multiprocessing.connection import Connection
from pathlib import Path
from threading import Barrier
from typing import Any

import pytest

from devharness.bio.estimands.design.opened import Consumed
from devharness.bio.selection.policy import Program
from devharness.custody.v3.authority.trust import Signer, Trust
from devharness.custody.v3.codec import Record, Refusal
from devharness.custody.v3.store import Store
from devharness.runtime.authority.policy import Port, Principal
from devharness.runtime.eligibility.service import Coordinator
from devharness.runtime.investigations.approval import Approval, Trial
from devharness.runtime.investigations.execution import Execution
from devharness.runtime.investigations.history import History
from devharness.runtime.investigations.spend import Spending

from ..contracts.schema import STAMP
from ..custody.fixtures import ACTOR, CODEC, Double
from ..t02.test_paths import Policy
from ..t03.fixtures import DOMAIN
from ..t03.test_crash import Bridge
from .host import SCREEN, Host, Vault, worker


class NoVault:
    def open_fixture(self, consumption: Record) -> Consumed:
        raise AssertionError("writer never receives an opening")


def writer(
    pipe: Connection,
    root: Path,
    pins: tuple[Signer, ...],
    program: Program,
    trial: Trial,
    key: str,
    point: str,
) -> None:
    bridge = Bridge(pipe)
    floor = bridge.retained(DOMAIN)
    assert floor
    port = Port(
        root,
        Principal(ACTOR, DOMAIN, "public_only", "coordinator"),
        Trust(CODEC, pins, lambda _: True),
        lambda: STAMP,
        lambda *_: True,
        Double(),
    )
    store = Store.open(root, CODEC, port, retained=floor.prefix)

    def kill(boundary: str) -> None:
        if point == boundary:
            os._exit(82)

    history = History(Coordinator(store, Policy()), bridge, program, kill)
    Spending(history).charge(trial, key)
    Execution(history).run(trial, key, trial.scope.steps[0], NoVault(), worker)


@pytest.mark.parametrize(
    "point",
    [
        "DURABLE_INTENT",
        "WITNESS_PENDING",
        "APPENDED",
        "WITNESS_CONFIRMED",
        "LOCAL_COMMIT",
        "ACCESS_AUTHORIZED",
        "ACCESS_CONSUMED",
    ],
)
def test_a23_kill(tmp_path: Path, point: str, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(Path(__file__).resolve().parents[2]))
    host = Host(tmp_path / "store")
    frozen, _ = host.start()
    key = frozen.plan.digest
    remote = host.remote
    ctx = multiprocessing.get_context("spawn")
    parent, child = ctx.Pipe()
    process = ctx.Process(
        target=writer,
        args=(
            child,
            host.root,
            tuple(host.port.trust.pins.values()),
            host.program,
            host.trial,
            key,
            point,
        ),
    )
    methods: dict[str, Any] = dict(
        retained=remote.retained,
        retain=remote.retain,
        head=remote.head,
        lookup=remote.lookup,
        append=remote.append,
    )
    process.start()
    child.close()
    try:
        while parent.poll(90):
            try:
                name, args = parent.recv()
            except EOFError:
                break
            parent.send(methods[name](*args))
        process.join(10)
        assert process.exitcode == 82
    finally:
        if process.is_alive():
            process.kill()
            process.join()
        parent.close()
    history = host.reopen()
    Spending(history).charge(host.trial, key)
    state = history.load().state
    assert len(state["charges"]) == remote.calls == 1
    assert state["charges"][0]["id"] in remote.log
    vault = Vault(host, frozen)
    if point == "ACCESS_CONSUMED":
        with pytest.raises(Refusal, match="NOT_RETRYABLE"):
            Execution(history).run(host.trial, key, host.trial.scope.steps[0], vault, worker)
        assert vault.calls == 0
    else:
        Execution(history).run(host.trial, key, host.trial.scope.steps[0], vault, worker)
        assert vault.calls == 1


def test_a24_racing_authorizations_and_domains(tmp_path: Path) -> None:
    host = Host(tmp_path / "store")
    host.history.observe(SCREEN)
    frozen = host.propose(host.trial)
    host.approval.freeze(host.trial, frozen)
    key = frozen.plan.digest
    aliases = (host.history, host.reopen())
    pairs = (host.pair(frozen), host.pair(frozen))
    barrier = Barrier(2)
    vault = Vault(host, frozen)

    def consent(i: int) -> str:
        barrier.wait(10)
        try:
            Approval(aliases[i]).approve(host.trial, key, pairs[i])
            return "ok"
        except Refusal as exc:
            return str(exc)

    def charge(i: int) -> None:
        barrier.wait(10)
        Spending(aliases[i]).charge(host.trial, key)

    def access(i: int) -> str:
        barrier.wait(10)
        try:
            Execution(aliases[i]).run(host.trial, key, host.trial.scope.steps[0], vault, worker)
            return "ok"
        except Refusal as exc:
            return str(exc)

    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(consent, range(2))) == ["STALE_REVISION", "ok"]
        list(pool.map(charge, range(2)))
        outcomes = list(pool.map(access, range(2)))
        assert outcomes.count("ok") == 1
        assert set(outcomes) <= {"ok", "NOT_RETRYABLE", "PORT_MISMATCH"}
    assert vault.calls == host.remote.calls == len(host.reopen().load().state["charges"]) == 1
    with pytest.raises(Refusal):
        aliases[1].initialize()
