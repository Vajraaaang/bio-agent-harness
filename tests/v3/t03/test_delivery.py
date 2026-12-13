import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest

from devharness.custody.v3.authority.exposure import Delivery
from devharness.custody.v3.codec import Refusal
from devharness.runtime.authority.domain import Release
from devharness.runtime.authority.policy import Principal

from ..contracts.make_vectors import uid
from ..custody.fixtures import ACTOR, CODEC, ids, proposal
from .fixtures import DOMAIN, PART, Rig, make

HUMAN = Principal(uid(700), DOMAIN, "public_only", "human")


def delivery(
    rig: Rig, n: int, *, window: int = 90, expiry: int | None = None
) -> tuple[Release, Delivery, bytes]:
    p = rig.p
    keys = ids(p)
    output = p.body(keys["OutputManifest"])["outputs"][0]
    obj = CODEC.make("ObjectReference", p.body(output["object"]))
    audience = make("Recipient", principal_id=HUMAN.actor, domain_id=DOMAIN, purpose="display")
    policy = make("DisclosurePolicy", recipients=[audience.digest], duration_seconds=window)
    grant = make(
        "DisclosureGrant",
        recipient=audience.digest,
        payload=obj.digest,
        policy=policy.digest,
        subject=keys["Publication"],
        scope="partitioned",
        dependency_versions=p.versions,
        expires_at=f"2030-01-01T00:00:{expiry if expiry is not None else n + 10}.000000Z",
    )
    signed = rig.coordinator.sign(
        "Attestation", actor_id=ACTOR, purpose="disclosure", subject=grant.digest
    )
    closure = make(
        "InformationClosure",
        sources=[output["artifact"]],
        partitions=[PART],
        prior=[],
        derivatives=[],
    )
    fact = make(
        "Exposure",
        domain_id=DOMAIN,
        id=uid(720 + n),
        sequence=n,
        partition_ids=[PART],
        information_closure=closure.digest,
        disclosure_kind="summary",
        recipient=audience.digest,
        disclosed_payload=obj.digest,
    )
    records = proposal(p).records + (rig.anchor, closure.raw, audience.raw)
    return (
        Release(
            keys["Publication"],
            p.versions,
            obj.digest,
            policy.digest,
            closure.digest,
            PART,
            rig.store.prefix().witness,
        ),
        Delivery(
            audience.raw,
            policy.raw,
            grant.raw,
            signed.raw,
            obj.raw,
            fact.raw,
            records,
            uid(750 + n),
        ),
        p.raw[obj.payload["content_sha256"]],
    )


def test_a26_partial(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "domain", True)
    initial = rig.store.prefix()
    first = delivery(rig, 1)
    seen = []

    def lost(content: bytes) -> None:
        assert initial.exposure != rig.store.prefix().exposure
        seen.append(content)
        raise BrokenPipeError

    with pytest.raises(BrokenPipeError):
        rig.domain.deliver_fixture(HUMAN, *first, lost)
    alias = rig.restart()
    with pytest.raises(Refusal):
        alias.deliver_fixture(HUMAN, *first, seen.append)
    second = delivery(rig, 2)
    with pytest.raises(Refusal):
        alias.deliver_fixture(HUMAN, *second[:2], b"changed", seen.append)
    alias.deliver_fixture(HUMAN, *second, seen.append)
    assert seen == [first[2], first[2]]
    assert rig.store.prefix().sequence == initial.sequence + 2
    with pytest.raises(Refusal):
        alias.charge(rig.spend())


def test_a26_private_channels(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    rig = Rig(tmp_path / "domain", True)
    initial = rig.store.prefix()
    release, request, content = delivery(rig, 1)
    sent: list[bytes] = []
    canary = b"private-id-hash-size-progress-timing-log-preview-export"
    for probe in (
        replace(request, recipient=canary),
        replace(request, policy=canary),
        replace(request, grant=canary),
        replace(request, signature=canary),
        replace(request, payload=canary),
        replace(request, exposure=canary),
    ):
        with pytest.raises(Refusal, match="FORBIDDEN") as failure:
            rig.domain.deliver_fixture(
                replace(HUMAN, role="agent"), release, probe, canary, sent.append
            )
        assert canary not in str(failure.value).encode() and canary not in repr(probe).encode()
    for principal in (
        replace(HUMAN, role="agent"),
        replace(HUMAN, actor=uid(702)),
        replace(HUMAN, mode="private_offline"),
    ):
        with pytest.raises(Refusal, match="FORBIDDEN"):
            rig.domain.deliver_fixture(principal, release, request, content, sent.append)
    with pytest.raises(Refusal):
        rig.domain.deliver_fixture(
            HUMAN, replace(release, publication="a" * 64), request, content, sent.append
        )
    assert initial == rig.store.prefix()
    rig.domain.hook = lambda _: rig.denied.add("fixture_grant")
    with pytest.raises(Refusal):
        rig.domain.deliver_fixture(HUMAN, release, request, content, sent.append)
    assert initial.exposure != rig.store.prefix().exposure and not sent
    assert canary not in caplog.text.encode()


def test_a38_missing_disclosure(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "domain", True)
    with (
        sqlite3.connect(rig.store.database) as db,
        sqlite3.connect(tmp_path / "backup") as snapshot,
    ):
        db.backup(snapshot)
        rig.domain.deliver_fixture(HUMAN, *delivery(rig, 1), lambda _: None)
        snapshot.backup(db)
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        rig.restart()


def test_expired_on_first_byte(tmp_path: Path) -> None:
    rig = Rig(tmp_path / "domain", True)

    def expire(point: str) -> None:
        assert point == "POTENTIAL"
        rig.now = "2030-01-01T00:00:11.000000Z"

    rig.domain.hook = expire
    with pytest.raises(Refusal, match="EXPIRED"):
        rig.domain.deliver_fixture(HUMAN, *delivery(rig, 1), lambda _: pytest.fail())
    assert rig.restart().journal.load()[1]["disclosed"]
