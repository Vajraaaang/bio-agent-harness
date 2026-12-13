"""Kill a fresh writer while the separate parent retains the disposable witness."""

import multiprocessing
import os
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any

import pytest

from devharness.custody.v3.authority.trust import Signer, Trust
from devharness.custody.v3.authority.witness import Floor
from devharness.custody.v3.codec import Refusal
from devharness.custody.v3.store import Store
from devharness.runtime.authority.domain import FixtureDomain, Spend
from devharness.runtime.authority.policy import Port, Principal

from ..contracts.schema import STAMP
from ..custody.fixtures import ACTOR, CODEC, Double
from .fixtures import DOMAIN, INV, Rig, Wal


class Bridge:
    def __init__(self, pipe: Connection):
        self.pipe = pipe

    def call(self, method: str, *args: object) -> Any:
        self.pipe.send((method, args))
        return self.pipe.recv()

    def retained(self, domain: str) -> Floor | None:
        result: Floor | None = self.call("retained", domain)
        return result

    def retain(self, domain: str, previous: Floor | None, current: Floor) -> None:
        self.call("retain", domain, previous, current)

    def head(self, domain: str) -> tuple[int, str]:
        pair: tuple[int, str] = self.call("head", domain)
        return pair

    def lookup(self, domain: str, intent_id: str) -> bytes | None:
        found: bytes | None = self.call("lookup", domain, intent_id)
        return found

    def append(self, domain: str, request: bytes) -> bytes:
        signed: bytes = self.call("append", domain, request)
        return signed


def writer(root: Path, pins: tuple[Signer, ...], pipe: Connection, spend: Spend, stop: str) -> None:
    bridge = Bridge(pipe)
    floor = bridge.retained(DOMAIN)
    assert floor
    policy = Port(
        root,
        Principal(ACTOR, DOMAIN, "public_only", "coordinator"),
        Trust(CODEC, pins, lambda _: True),
        lambda: STAMP,
        lambda *_: True,
        Double(),
    )
    store = Store.open(root, CODEC, policy, retained=floor.prefix)

    def crash(point: str) -> None:
        if point == stop:
            os._exit(81)

    domain = FixtureDomain(store, Wal(store), bridge, crash)
    domain.charge(spend)
    domain.verify_fixture(spend, INV, b"", b"", lambda *_: False)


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
    rig = Rig(tmp_path / "domain")
    spend = rig.spend()
    ctx = multiprocessing.get_context("spawn")
    parent, child = ctx.Pipe()
    worker = ctx.Process(
        target=writer,
        args=(rig.policy.root, tuple(rig.policy.trust.pins.values()), child, spend, point),
    )
    remote = rig.remote
    methods: dict[str, Any] = dict(
        retained=remote.retained,
        retain=remote.retain,
        head=remote.head,
        lookup=remote.lookup,
        append=remote.append,
    )
    worker.start()
    child.close()
    try:
        while parent.poll(30):
            try:
                name, args = parent.recv()
            except EOFError:
                break
            parent.send(methods[name](*args))
        worker.join(10)
        assert worker.exitcode == 81
    finally:
        if worker.is_alive():
            worker.kill()
            worker.join()
        parent.close()
    alias = rig.restart()
    alias.charge(spend)
    assert remote.calls == 1
    if point == "ACCESS_CONSUMED":
        with pytest.raises(Refusal):
            alias.verify_fixture(spend, INV, rig.opening.raw, b"01", lambda *_: pytest.fail())
    else:
        alias.verify_fixture(spend, INV, rig.opening.raw, b"01", lambda *_: True)
