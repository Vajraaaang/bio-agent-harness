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


@pytest.mark.parametrize("operation", ["access", "delivery"])
@pytest.mark.parametrize("change", ["expire", "revoke", "expose", "none"])
def test_last_witness_call(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str, change: str
) -> None:
    rig = Rig(tmp_path / "domain", operation == "delivery")
    original = rig.remote.head
    calls = 0
    seen: list[bytes] = []

    def delayed(domain: str) -> tuple[int, str]:
        nonlocal calls
        calls += 1
        if calls == 2:
            if change == "expire":
                rig.now = (
                    "2030-01-01T00:00:11.000000Z"
                    if operation == "delivery"
                    else "2031-01-01T00:00:00.000000Z"
                )
            elif change == "revoke":
                rig.revoked.add(rig.remote.key.public.digest)
            elif change == "expose":
                record_exposure(rig.store, 2 if operation == "delivery" else 1)
        return original(domain)

    def hook(point: str) -> None:
        if point in ("POTENTIAL", "ACCESS_CONSUMED"):
            monkeypatch.setattr(rig.remote, "head", delayed)

    rig.domain.hook = hook

    def verifier(law: str, value: bytes) -> bool:
        seen.append(value)
        return True

    def run() -> None:
        if operation == "delivery":
            rig.domain.deliver_fixture(HUMAN, *delivery(rig, 1), seen.append)
        else:
            spend = rig.spend()
            rig.domain.charge(spend)
            rig.domain.verify_fixture(spend, INV, rig.opening.raw, b"01", verifier)

    if change == "none":
        run()
        assert len(seen) == 1
    else:
        with pytest.raises(Refusal):
            run()
        assert not seen
    assert calls == 2
    if operation == "access":
        assert rig.remote.calls == 1
    else:
        assert rig.store.prefix().sequence >= 3


def test_observation_serialized_with_handoff(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    from devharness.custody.fs import file_lock

    rig = Rig(tmp_path / "domain")
    spend = rig.spend()
    rig.domain.charge(spend)
    started = Event()

    def compete() -> None:
        started.set()
        record_exposure(rig.store)

    with ThreadPoolExecutor(1) as pool:

        def verify(law: str, value: bytes) -> bool:
            with (
                pytest.raises(BlockingIOError),
                file_lock(rig.policy.root / "observation.lock", blocking=False),
            ):
                pytest.fail()
            future = pool.submit(compete)
            assert started.wait(5) and not future.done()
            return True

        rig.domain.verify_fixture(spend, INV, rig.opening.raw, b"01", verify)
    assert rig.store.prefix().sequence == 1


@pytest.mark.parametrize("operation", ["access", "delivery", "window"])
@pytest.mark.parametrize("expired", [False, True])
def test_advancing_clock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str, expired: bool
) -> None:
    from devharness.runtime.authority.policy import Port

    rig = Rig(tmp_path / "domain", operation != "access")
    calls = 0
    armed = False
    deadline = "2030-01-01T00:00:11.000000Z"

    def clock(self: Port) -> str:
        nonlocal calls
        if armed:
            calls += 1
            if calls >= 2:
                return deadline if expired else "2030-01-01T00:00:10.999999Z"
        return self.time()

    def arm(point: str) -> None:
        nonlocal armed
        if point in ("ACCESS_CONSUMED", "POTENTIAL"):
            armed = True

    monkeypatch.setattr(Port, "clock", clock)
    rig.domain.hook = arm
    seen: list[bytes] = []

    def verify(law: str, value: bytes) -> bool:
        seen.append(value)
        return True

    def run() -> None:
        if operation == "access":
            spend = rig.spend(expires=deadline)
            rig.domain.charge(spend)
            rig.domain.verify_fixture(spend, INV, rig.opening.raw, b"01", verify)
        else:
            args = (
                delivery(rig, 1, window=11, expiry=30)
                if operation == "window"
                else delivery(rig, 1)
            )
            rig.domain.deliver_fixture(HUMAN, *args, seen.append)

    if expired:
        with pytest.raises(Refusal, match="EXPIRED"):
            run()
        assert not seen
    else:
        run()
        assert len(seen) == 1
    assert calls >= 2
    state = rig.domain.journal.load()[1]
    if operation == "access":
        assert state["phase"] == "ACCESS_CONSUMED" and rig.remote.calls == 1
    else:
        assert state["disclosed"]
