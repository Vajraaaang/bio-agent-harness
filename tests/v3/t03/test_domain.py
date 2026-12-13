import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from hashlib import sha256
from pathlib import Path

import pytest

from devharness.custody.v3.authority.exposure import hide
from devharness.custody.v3.authority.identity import Cohort, Registry
from devharness.custody.v3.codec import Refusal
from devharness.runtime.authority.domain import FixtureDomain, Spend
from devharness.runtime.authority.policy import Principal, local

from ..contracts.make_vectors import uid
from ..custody.fixtures import CODEC
from .fixtures import DOMAIN, INV, LAW, PART, Key, Rig, make


def test_a24_alias() -> None:
    cohort = Cohort(uid(10), (uid(11),), (uid(12),), ("a" * 64,), "known")
    registry = Registry(CODEC, (cohort,))
    assert registry.partition(uid(10)) == cohort
    with pytest.raises(Refusal):
        Registry(CODEC, (cohort, Cohort(uid(15), (uid(13),), (uid(12),), ("b" * 64,), "known")))


def test_s01(tmp_path: Path) -> None:
    principal = Principal(uid(3), uid(2), "private_offline", "human")
    assert local(principal, uid(2), "private_offline", "console")
    assert not local(principal, uid(2), "private_offline", "remote")


@pytest.mark.parametrize(
    "boundary",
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
def test_a23_restart(tmp_path: Path, boundary: str) -> None:
    rig = Rig(tmp_path / "domain")
    spend = rig.spend()
    observed: list[bytes] = []

    def verify(law: str, value: bytes) -> bool:
        observed.append(value)
        return law == LAW and value == b"01"

    def stop(point: str) -> None:
        if point == boundary:
            raise InterruptedError

    def open_fixture(domain: FixtureDomain) -> None:
        domain.verify_fixture(spend, INV, rig.opening.raw, b"01", verify)

    rig.domain.hook = stop
    with pytest.raises(InterruptedError):
        rig.domain.charge(spend)
        open_fixture(rig.domain)
    assert observed == []
    alias = rig.restart()
    alias.charge(spend)
    if boundary != "ACCESS_CONSUMED":
        open_fixture(alias)
        assert observed == [b"01"]
    with pytest.raises(Refusal):
        open_fixture(alias)
    assert rig.remote.calls == 1
    assert alias.journal.load()[1]["slot"] == "spent"


def test_a23_lost_and_fenced(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "domain")
    spend = rig.spend()
    rig.remote.lost = True
    with pytest.raises(ConnectionError):
        rig.domain.charge(spend)
    alias = rig.restart()
    assert alias.journal.load()[1]["phase"] == "WITNESS_PENDING"
    rig.remote.offline = True
    with pytest.raises(ConnectionError):
        alias.charge(spend)
    with pytest.raises(Refusal):
        alias.verify_fixture(spend, INV, rig.opening.raw, b"01", lambda *_: pytest.fail())
    rig.remote.offline = False
    alias.fence()
    rig.revoked.add(rig.author.public.digest)
    alias.charge(spend)
    assert alias.journal.load()[1]["partition"] == "CONSUMED" and rig.remote.calls == 1
    with pytest.raises(Refusal):
        alias.verify_fixture(spend, INV, rig.opening.raw, b"01", lambda *_: pytest.fail())


def test_a24_race(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "domain")
    other = rig.restart()

    def attempt(handle: FixtureDomain, spend: Spend) -> bool:
        try:
            handle.charge(spend)
            return True
        except Refusal:
            return False

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(attempt, [rig.domain, other], [rig.spend(), rig.spend(51)]))
    assert sorted(results) == [False, True] and rig.remote.calls == 1
    with pytest.raises(Refusal):
        other.initialize(rig.program)
    assert not rig.policy.owns(DOMAIN, tmp_path / "clone")


@pytest.mark.parametrize("prior", ["unknown", "exposed"])
def test_history(prior: str) -> None:
    with pytest.raises(Refusal):
        Registry(CODEC, (Cohort(PART, (uid(8),), (uid(9),), (LAW,), prior),))


def test_a37(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "domain")
    other, opening = hide(CODEC, uid(50), PART, LAW, b"01")
    assert other != rig.commit
    for guess in (b"00", b"01", b"10", b"11"):
        assert sha256(guess).hexdigest().encode() not in rig.commit.raw
    assert rig.opening.payload["secret"].encode() not in rig.commit.raw
    spend = rig.spend()
    with pytest.raises(Refusal):
        rig.domain.verify_fixture(spend, INV, rig.opening.raw, b"01", lambda *_: pytest.fail())
    rig.domain.charge(spend)
    with pytest.raises(Refusal):
        rig.domain.verify_fixture(spend, INV, opening.raw, b"01", lambda *_: pytest.fail())


def test_a38_rollback(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "domain")
    with sqlite3.connect(rig.store.database) as db, sqlite3.connect(tmp_path / "old") as backup:
        db.backup(backup)
        rig.domain.charge(rig.spend())
        backup.backup(db)
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        rig.domain.charge(rig.spend(51))
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        rig.restart()


def test_a38_fork(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "domain")
    rig.remote.lost = True
    with pytest.raises(ConnectionError):
        rig.domain.charge(rig.spend())
    rig.remote.log[uid(50)] = Key(uid(24), "witness").sign("WitnessReceipt").raw
    with pytest.raises(Refusal, match="PREFIX_DIVERGENCE"):
        rig.domain.charge(rig.spend())
    assert rig.domain.journal.load()[1]["quarantined"]


@pytest.mark.parametrize(
    "route",
    [
        "agent",
        "MCP",
        "model",
        "Codex",
        "network",
        "telemetry",
        "remote",
        "export",
        "preview",
        "logs",
        "cache",
        "literature",
        "transfer",
    ],
)
def test_s01_channels(route: str) -> None:
    for role in ("agent", "human", "worker", "coordinator"):
        principal = Principal(uid(3), DOMAIN, "private_offline", role)
        assert not local(principal, DOMAIN, "private_offline", route)
        assert not local(principal, DOMAIN, "public_only", "console")


def test_s02(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "domain")
    spend = rig.spend()
    with pytest.raises(Refusal):
        rig.domain.charge(replace(spend, approvals=spend.approvals[::-1]))
    assert rig.remote.calls == 0
    with pytest.raises(Refusal):
        CODEC.decode(spend.raw.replace(b"false", b"true"))
    with pytest.raises(Refusal):
        make("Partition", source="L4")


def test_interleaved_hold(tmp_path: Path) -> None:
    from io import BytesIO

    rig = Rig(tmp_path / "domain")
    rig.store.stage(
        BytesIO(b"other"),
        sha256(b"other").hexdigest(),
        5,
        retain_until="2032-01-01T00:00:00.000000Z",
    )
    rig.restart().charge(rig.spend())
    assert rig.remote.calls == 1


def test_protected_object() -> None:
    from devharness.custody.v3.authority.exposure import check_object, hide_object

    obj = make("ObjectReference", content_sha256=sha256(b"x").hexdigest())
    commitment, opening = hide_object(CODEC, PART, obj.raw)
    assert obj.digest.encode() not in commitment.raw
    check_object(CODEC, PART, commitment.digest, opening.raw, obj.raw, b"x")
    with pytest.raises(Refusal):
        check_object(CODEC, PART, commitment.digest, opening.raw, obj.raw, b"y")


def test_mutated_family(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "domain")
    spend = rig.spend()
    body = CODEC.decode(spend.raw).payload
    changed = CODEC.make("SpendIntent", body | dict(family="c" * 64))
    with pytest.raises(Refusal):
        rig.domain.charge(replace(spend, raw=changed.raw))
    assert rig.remote.calls == 0
    rig.revoked.add(rig.author.public.digest)
    with pytest.raises(Refusal):
        rig.domain.charge(spend)
    assert rig.remote.calls == 0


def test_denied_confirmation(tmp_path: Path) -> None:
    from devharness.runtime.authority.domain import request_confirmation

    rig = Rig(tmp_path / "domain")
    rig.domain.charge(rig.spend())
    with pytest.raises(Refusal):
        request_confirmation()
    assert rig.domain.journal.load()[1]["clinical_release_allowed"] is False


def test_revoked_after_charge(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "domain")
    spend = rig.spend()
    rig.domain.charge(spend)
    rig.revoked.add(rig.remote.key.public.digest)
    with pytest.raises(Refusal, match="REVOKED"):
        rig.domain.verify_fixture(spend, INV, rig.opening.raw, b"01", lambda *_: pytest.fail())
    assert rig.domain.journal.load()[1]["slot"] == "spent"
