from dataclasses import replace
from pathlib import Path

import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from devharness.custody.v3.authority.trust import Signer, Trust
from devharness.custody.v3.codec import Refusal
from devharness.custody.v3.store import Store
from devharness.runtime.authority.policy import Principal
from devharness.runtime.eligibility.service import Coordinator
from devharness.runtime.migration.records import Bundle
from devharness.runtime.migration.service import STREAM, Migration

from ..contracts.make_vectors import uid
from ..custody.fixtures import ACTOR, CODEC, Double
from .test_reader import fixture, inventory


def service(root: Path) -> Migration:
    store = Store.create(root, CODEC, Double())
    signer = Ed25519PrivateKey.generate()
    public = CODEC.make(
        "PublicKey", dict(algorithm="Ed25519", key=signer.public_key().public_bytes_raw().hex())
    )
    pin = Signer(
        uid(87),
        "verifier",
        public.raw,
        "2000-01-01T00:00:00.000000Z",
        "2099-01-01T00:00:00.000000Z",
    )

    def sign(bundle: Bundle) -> bytes:
        payload = dict(
            purpose="migration",
            actor_id=pin.actor,
            public_key_id=public.digest,
            subject=bundle.receipt.digest,
        )
        stub = CODEC.make("Attestation", dict(**payload, signature="00" * 64))
        return CODEC.make(
            "Attestation", dict(**payload, signature=signer.sign(CODEC.message(stub)).hex())
        ).raw

    return Migration(
        Coordinator.create(store),
        Principal(ACTOR, uid(2), "public_only", "coordinator"),
        Trust(CODEC, (pin,), lambda key: True),
        sign,
    )


@pytest.mark.parametrize(
    "step",
    ["snapshot", "allocated", "object", "prepared", "signature", "signed", "activated", "rollback"],
)
def test_restart(tmp_path: Path, step: str) -> None:
    source = tmp_path / "source"
    ledger = fixture(source)
    before = inventory(source)
    dest = tmp_path / "dest"
    m = service(dest)

    def interrupt(point: str) -> None:
        if point == step:
            raise InterruptedError

    if step == "rollback":
        m.run(source, retained=m.store.prefix())
    with pytest.raises(InterruptedError):
        replace(m, hook=interrupt).run(
            source, retained=m.store.prefix(), rollback=step == "rollback"
        )
    floor = m.store.prefix()
    reopened = Store.open(dest, CODEC, m.store.authority, retained=floor)
    m = replace(m, coordinator=Coordinator(reopened))
    first = m.run(source, retained=floor)
    cut = reopened.prefix()
    assert first.receipt.payload["exposure_status"] == "unknown"
    assert first.selected == ("v2" if step == "rollback" else "historical")
    assert reopened.domain_read(STREAM)[0] == (5 if step == "rollback" else 4)
    assert m.coordinator.revision == 0 and reopened.domain_read("authority") == (0, None)
    assert first == m.run(source, retained=cut) and reopened.prefix() == cut
    assert inventory(source) == before
    ledger.create_session(session_id="new", workspace_mode="public_only", title="new")
    with pytest.raises(Refusal, match="PREFIX_DIVERGENCE"):
        m.run(source, retained=cut)
    assert reopened.prefix() == cut


@pytest.mark.parametrize("fault", ["witness", "tail", "spent"])
def test_a38(tmp_path: Path, fault: str) -> None:
    import sqlite3
    from contextlib import closing

    from devharness.runtime.authority.domain import FixtureDomain
    from devharness.runtime.eligibility.service import Use

    from ..t03.fixtures import Remote, Rig
    from ..t03.test_delivery import HUMAN, delivery

    source = tmp_path / "archive"
    fixture(source)
    rig = Rig(tmp_path / "domain", publication=fault != "spent")
    # Start a separate real authority stream using the staged T03 program and witness double.
    store = rig.store
    remote = Remote(store, rig.remote.key)
    domain = FixtureDomain.bind(store, remote)
    domain.initialize(rig.program)
    m = replace(
        service(tmp_path / "signer"), coordinator=Coordinator.create(store), journal=domain.journal
    )
    receipt = m.run(source, retained=store.prefix())
    assert receipt.receipt.payload["destination_root"] == next(
        r.digest for r in receipt.records if r.name == "MigrationPrefix"
    )
    assert not m.coordinator.can_use(
        Use(
            principal=ACTOR,
            artifact=receipt.signed.digest,
            target_branch="a" * 64,
            intended_purpose="confirmation",
            dependency_revision=(),
            authorization_context="b" * 64,
        )
    ).eligible
    with (
        closing(sqlite3.connect(store.database)) as live,
        closing(sqlite3.connect(tmp_path / "backup")) as backup,
    ):
        live.backup(backup)
        if fault == "spent":
            domain.charge(rig.spend())
        else:
            domain.deliver_fixture(HUMAN, *delivery(rig, 1), lambda _: None)
        latest = store.prefix()
        state = store.domain_read("authority")
        if fault == "witness":
            remote.tip = (0, "e" * 64)
            with pytest.raises(Refusal, match="PREFIX_DIVERGENCE"):
                m.run(source, retained=latest, rollback=True)
        elif fault == "tail":
            backup.backup(live)
            with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
                m.run(source, retained=latest, rollback=True)
            with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
                m.run(source, retained=store.prefix(), rollback=True)
        else:
            assert m.run(source, retained=latest, rollback=True).selected == "v2"
            assert store.domain_read("authority") == state
            with pytest.raises(Refusal):
                domain.charge(rig.spend(51))


@pytest.mark.parametrize(
    "route", ["agent", "MCP", "model", "network", "telemetry", "remote", "coordinator"]
)
def test_s01(tmp_path: Path, route: str) -> None:
    from devharness.custody.policy import init_workspace_policy

    source = tmp_path / "offline"
    source.mkdir(mode=0o700)
    init_workspace_policy(source, "private_offline")
    m = service(tmp_path / "dest")
    before = m.store.prefix()
    with pytest.raises(Refusal, match="FORBIDDEN"):
        replace(m, principal=replace(m.principal, role=route)).run(source, retained=before)
    assert m.store.prefix() == before


def test_wal_change_during_signature(tmp_path: Path) -> None:
    import sqlite3
    from contextlib import closing

    from devharness.custody.legacy_v2.reader import DB

    source = tmp_path / "source"
    ledger = fixture(source)
    m = service(tmp_path / "dest")

    def mutate(point: str) -> None:
        if point == "signature":
            ledger.create_session(session_id="late", title="changed", workspace_mode="public_only")

    with closing(sqlite3.connect(source / DB)) as conn:
        conn.execute("SELECT * FROM events").fetchall()
        original = (source / DB).read_bytes()
        with pytest.raises(Refusal, match="INPUT_MISMATCH"):
            replace(m, hook=mutate).run(source, retained=m.store.prefix())
        assert original == (source / DB).read_bytes()
        assert m.store.domain_read(STREAM)[0] == 2


@pytest.mark.parametrize("case", ["revoked", "tamper", "anchor", "late"])
def test_attestation(tmp_path: Path, case: str) -> None:
    from devharness.custody.legacy_v2.reader import inspect_archive

    root = tmp_path / "source"
    fixture(root)
    m = service(tmp_path / "store")
    a = inspect_archive(root, tmp_path)
    anchor = (a.policy.policy_sha256, a.head, a.root)

    def sign(bundle: Bundle) -> bytes:
        signed = CODEC.decode(m.attest(bundle))
        return CODEC.make("Attestation", signed.payload | dict(signature="00" * 64)).raw

    def revoke(phase: str) -> None:
        if phase == "signed":
            m.registry.active = lambda key: False

    if case == "anchor":
        anchor = (a.policy.policy_sha256, "0" * 64, a.root)
    if case == "revoked":
        m.registry.active = lambda key: False
    trial = replace(m, attest=sign if case == "tamper" else m.attest, hook=revoke)
    with pytest.raises(Refusal):
        trial.run(root, retained=m.store.prefix(), anchor=anchor)
    assert (
        m.store.domain_read(STREAM)[0] == {"revoked": 2, "tamper": 2, "anchor": 0, "late": 3}[case]
    )


def test_final_writer_guard(tmp_path: Path) -> None:
    source = tmp_path / "source"
    ledger = fixture(source)
    dest = tmp_path / "dest"
    m = service(dest)
    commits = 0

    def hook(point: str) -> None:
        nonlocal commits
        if point == "before_domain_commit":
            commits += 1
            if commits == 4:
                ledger.create_session(
                    session_id="late", title="changed", workspace_mode="public_only"
                )

    db = Store.open(dest, CODEC, m.store.authority, retained=m.store.prefix(), hook=hook)
    with pytest.raises(Refusal, match="INPUT_MISMATCH"):
        replace(m, coordinator=Coordinator(db)).run(source, retained=db.prefix())
    assert db.domain_read(STREAM)[0] == 3


@pytest.mark.parametrize("change", ["source", "object", "access", "witness", "floor"])
def test_rollback_writer_guard(tmp_path: Path, change: str) -> None:
    from devharness.runtime.authority.domain import FixtureDomain

    from ..t03.fixtures import Remote, Rig

    source = tmp_path / "archive"
    ledger = fixture(source)
    rig = Rig(tmp_path / "domain")
    remote = Remote(rig.store, rig.remote.key)
    domain = FixtureDomain.bind(rig.store, remote)
    domain.initialize(rig.program)
    m = replace(
        service(tmp_path / "signer"),
        coordinator=Coordinator.create(rig.store),
        journal=domain.journal,
    )
    first = m.run(source, retained=m.store.prefix())
    floor = remote.floor
    tip = remote.tip
    obj = m.store.objects.path / next(
        r.payload["content_sha256"] for r in first.records if r.name == "ObjectReference"
    )
    original = obj.read_bytes()
    fired = False

    def hook(point: str) -> None:
        nonlocal fired
        if point == "before_domain_commit" and not fired:
            fired = True
            if change == "source":
                ledger.create_session(
                    session_id="late", title="changed", workspace_mode="public_only"
                )
            elif change == "object":
                obj.chmod(0o600)
                obj.write_bytes(b"bad")
                obj.chmod(0o400)
            elif change == "access":
                rig.denied.add("access")
            elif change == "floor":
                remote.floor = None
            else:
                remote.tip = (1, "a" * 64)

    db = Store.open(rig.policy.root, CODEC, rig.policy, retained=m.store.prefix(), hook=hook)
    domain = FixtureDomain.bind(db, remote)
    m = replace(m, coordinator=Coordinator(db), journal=domain.journal)
    with pytest.raises(Refusal):
        m.run(source, retained=db.prefix(), rollback=True)
    assert fired and db.domain_read(STREAM)[0] == 4
    if change == "source":
        with pytest.raises(Refusal, match="PREFIX_DIVERGENCE"):
            m.run(source, retained=db.prefix(), rollback=True)
        return
    if change == "object":
        obj.chmod(0o600)
        obj.write_bytes(original)
        obj.chmod(0o400)
    remote.floor = floor
    remote.tip = tip
    rig.denied.clear()
    selected = m.run(source, retained=db.prefix(), rollback=True)
    cut = db.prefix()
    assert selected.selected == "v2" and selected.signed == first.signed
    assert m.run(source, retained=cut, rollback=True) == selected and db.prefix() == cut


def test_activation_witness_guard(tmp_path: Path) -> None:
    from devharness.runtime.authority.domain import FixtureDomain

    from ..t03.fixtures import Remote, Rig

    source = tmp_path / "archive"
    fixture(source)
    rig = Rig(tmp_path / "domain")
    remote = Remote(rig.store, rig.remote.key)
    commits = 0

    def hook(point: str) -> None:
        nonlocal commits
        if point == "before_domain_commit":
            commits += 1
            if commits == 4:
                remote.tip = (99, "1" * 64)

    initial = FixtureDomain.bind(rig.store, remote)
    initial.initialize(rig.program)
    db = Store.open(rig.policy.root, CODEC, rig.policy, retained=rig.store.prefix(), hook=hook)
    domain = FixtureDomain.bind(db, remote)
    m = replace(
        service(tmp_path / "signer"), coordinator=Coordinator.create(db), journal=domain.journal
    )
    tip = remote.tip
    with pytest.raises(Refusal, match="PREFIX_DIVERGENCE"):
        m.run(source, retained=db.prefix())
    assert db.domain_read(STREAM)[0] == 3
    remote.tip = tip
    assert m.run(source, retained=db.prefix()).selected == "historical"
