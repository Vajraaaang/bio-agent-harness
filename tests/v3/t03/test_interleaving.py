from pathlib import Path

import pytest

from devharness.custody.v3.codec import Refusal
from devharness.custody.v3.store import Store

from ..contracts.make_vectors import uid
from ..custody.fixtures import ACTOR
from .fixtures import DOMAIN, INV, PART, Rig, Wal, make
from .test_delivery import HUMAN, delivery


def record_exposure(store: Store, n: int = 1) -> None:
    who = make("Recipient", principal_id=uid(888), domain_id=DOMAIN, purpose="display")
    info = make("InformationClosure", partitions=[PART], sources=[], derivatives=[], prior=[])
    fact = make(
        "Exposure",
        id=uid(880 + n),
        domain_id=DOMAIN,
        sequence=n,
        recipient=who.digest,
        information_closure=info.digest,
        partition_ids=[PART],
        disclosure_kind="diagnostic",
    )
    store.observe(
        ACTOR,
        fact.raw,
        (
            who.raw,
            info.raw,
            make("Genesis", kind="events").raw,
            make("Genesis", kind="exposure").raw,
        ),
        uid(890 + n),
    )


@pytest.mark.parametrize("point", ["APPENDED", "ACCESS_AUTHORIZED", "ACCESS_CONSUMED"])
def test_interleaved_exposure(tmp_path: Path, point: str) -> None:
    rig = Rig(tmp_path / "domain")
    spend = rig.spend()

    def change(when: str) -> None:
        if when == point:
            record_exposure(rig.store)

    rig.domain.hook = change
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        rig.domain.charge(spend)
        rig.domain.verify_fixture(spend, INV, rig.opening.raw, b"01", lambda *_: pytest.fail())
    assert rig.remote.calls == 1
    with pytest.raises(Refusal):
        rig.restart().charge(spend)


@pytest.mark.parametrize("when", ["before", "POTENTIAL", "retry"])
def test_anchor_revocation(tmp_path: Path, when: str) -> None:
    rig = Rig(tmp_path / "domain", True)

    def revoke(point: str) -> None:
        if point == when:
            rig.revoked.add(rig.remote.key.public.digest)

    rig.domain.hook = revoke
    revoke("before")
    before = rig.store.prefix()
    if when == "retry":
        rig.domain.deliver_fixture(HUMAN, *delivery(rig, 1), lambda _: None)
        revoke("retry")
    with pytest.raises(Refusal, match="REVOKED"):
        rig.domain.deliver_fixture(
            HUMAN, *delivery(rig, 2 if when == "retry" else 1), lambda _: pytest.fail()
        )
    assert rig.store.prefix().sequence == before.sequence + int(when != "before")


def test_interleaved_delivery(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig(tmp_path / "domain", True)
    original = rig.store.observe

    def competing(actor: str, exposure: bytes, records: tuple[bytes, ...], event_id: str) -> None:
        original(actor, exposure, records, event_id)
        monkeypatch.setattr(rig.store, "observe", original)
        record_exposure(rig.store, 2)

    monkeypatch.setattr(rig.store, "observe", competing)
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        rig.domain.deliver_fixture(HUMAN, *delivery(rig, 1), lambda _: pytest.fail())


def test_registration_refusal(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def pending(
        self: Wal, actor: str, namespace: str, expected_revision: int, payload: bytes
    ) -> int:
        assert namespace == "authority" and expected_revision == 0
        raise Refusal("ANCHOR_REQUIRED")

    monkeypatch.setattr(Wal, "domain_compare_exchange", pending)
    with pytest.raises(Refusal, match="ANCHOR_REQUIRED"):
        Rig(tmp_path / "domain")


def test_exposure_inside_cas(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    rig = Rig(tmp_path / "domain")
    original = Wal.domain_compare_exchange

    def changed(
        self: Wal, actor: str, namespace: str, expected_revision: int, payload: bytes
    ) -> int:
        rev = original(self, actor, namespace, expected_revision, payload)
        if expected_revision == 1:
            record_exposure(rig.store)
        return rev

    monkeypatch.setattr(Wal, "domain_compare_exchange", changed)
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        rig.domain.charge(rig.spend())
    assert rig.remote.calls == 0
    with pytest.raises(Refusal):
        rig.restart().charge(rig.spend())


def test_lost_floor_after_witness(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from devharness.custody.v3.authority.witness import Floor

    rig = Rig(tmp_path / "domain")
    original = rig.remote.retain

    def fail(domain: str, previous: Floor | None, current: Floor) -> None:
        if rig.remote.calls:
            raise ConnectionError
        original(domain, previous, current)

    monkeypatch.setattr(rig.remote, "retain", fail)
    spend = rig.spend()
    with pytest.raises(ConnectionError):
        rig.domain.charge(spend)
    monkeypatch.setattr(rig.remote, "retain", original)
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        rig.restart().charge(spend)
    assert rig.remote.calls == 1 and rig.remote.log


def test_exposure_inside_initial_cas(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    original = Wal.domain_compare_exchange

    def changed(
        self: Wal, actor: str, namespace: str, expected_revision: int, payload: bytes
    ) -> int:
        rev = original(self, actor, namespace, expected_revision, payload)
        record_exposure(self.store, 1)
        return rev

    monkeypatch.setattr(Wal, "domain_compare_exchange", changed)
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        Rig(tmp_path / "domain")
