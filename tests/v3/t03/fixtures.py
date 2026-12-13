"""All key generation, permissive evidence and witness simulation stay here."""

import json
import sqlite3
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from typing import Any

from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from devharness.custody.v3.authority.exposure import hide
from devharness.custody.v3.authority.identity import Cohort
from devharness.custody.v3.authority.trust import Signer, Trust
from devharness.custody.v3.authority.witness import Floor
from devharness.custody.v3.codec import Record, require
from devharness.custody.v3.ledger import Prefix
from devharness.custody.v3.store import Store
from devharness.runtime.authority.domain import FixtureDomain, Program, Spend
from devharness.runtime.authority.policy import Port, Principal

from ..contracts.make_vectors import uid
from ..contracts.schema import STAMP, example
from ..custody.fixtures import ACTOR, CODEC, TOKEN, Double, binding, build, ids, proposal

END = "2031-01-01T00:00:00.000000Z"
DOMAIN = uid(2)
PART = uid(500)
LAW = "a" * 64
INV = "b" * 64


def make(name: str, **changes: Any) -> Record:
    return CODEC.make(name, example(name) | changes)


class Key:
    def __init__(self, actor: str, role: str):
        self.private = Ed25519PrivateKey.generate()
        self.public = make("PublicKey", key=self.private.public_key().public_bytes_raw().hex())
        self.pin = Signer(actor, role, self.public.raw, STAMP, END)

    def sign(self, name: str, **changes: Any) -> Record:
        record = make(name, public_key_id=self.public.digest, **changes)
        return CODEC.make(
            name, record.payload | dict(signature=self.private.sign(CODEC.message(record)).hex())
        )


class Remote:
    """In-memory external double across local restarts. Cannot protect a real domain."""

    def __init__(self, store: Store, key: Key):
        self.key = key
        self.floor: Floor | None = None
        self.tip = (store.prefix().ordinal, store.prefix().witness)
        self.log: dict[str, bytes] = {}
        self.lost = False
        self.offline = False
        self.calls = 0

    def retained(self, domain: str) -> Floor | None:
        assert domain == DOMAIN
        return self.floor

    def retain(self, domain: str, previous: Floor | None, current: Floor) -> None:
        assert self.retained(domain) == previous
        self.floor = current

    def head(self, domain: str) -> tuple[int, str]:
        if self.offline:
            raise ConnectionError
        return self.tip

    def lookup(self, domain: str, intent_id: str) -> bytes | None:
        self.head(domain)
        return self.log.get(intent_id)

    def append(self, domain: str, request: bytes) -> bytes:
        append = CODEC.decode(request)
        body = append.payload
        assert self.head(domain) == (body["domain_sequence"] - 1, body["expected_previous_digest"])
        assert body["intent_id"] not in self.log
        self.calls += 1
        signed = self.key.sign("WitnessReceipt", append_digest=append.digest)
        self.log[body["intent_id"]] = signed.raw
        self.tip = (self.tip[0] + 1, signed.digest)
        if self.lost:
            raise ConnectionError
        return signed.raw


class Wal:
    """T02 structural stand-in on the same disposable T01 WAL."""

    def __init__(self, store: Store):
        self.store = store

    def prefix(self) -> Prefix:
        return self.store.prefix()

    def domain_read(self, namespace: str) -> tuple[int, bytes | None]:
        with sqlite3.connect(self.store.database) as db:
            rows = db.execute(
                "SELECT digest FROM holds WHERE expiry=? ORDER BY rowid", (END,)
            ).fetchall()
            if not rows:
                return 0, None
            key = rows[-1][0]
            self.store.objects.verify(key, None)
            return len(rows), (self.store.objects.path / key).read_bytes()

    def domain_compare_exchange(
        self, actor: str, namespace: str, expected_revision: int, payload: bytes
    ) -> int:
        # FixtureDomain's file lock serializes all test calls. Unique hold expiry
        # marks these staged fixture snapshots for the disposable adapter only.
        assert actor == ACTOR and namespace == "authority"
        require(self.domain_read(namespace)[0] == expected_revision, "STALE_REVISION")
        self.store.stage(
            BytesIO(payload), sha256(payload).hexdigest(), len(payload), retain_until=END
        )
        return self.domain_read(namespace)[0]

    def observe(
        self, actor: str, exposure: bytes, records: tuple[bytes, ...], event_id: str
    ) -> None:
        self.store.observe(actor, exposure, records, event_id)


class Rig:
    def __init__(self, root: Path, publication: bool = False):
        self.author = Key(uid(20), "author")
        self.reviewer = Key(uid(22), "independent_reviewer")
        self.coordinator = Key(ACTOR, "coordinator")
        witness = Key(uid(24), "witness")
        self.denied: set[str] = set()
        self.now = STAMP
        self.revoked: set[str] = set()
        pins = [self.coordinator.pin, witness.pin]
        if publication:
            self.p = build()
            for wire in self.p.wires.values():
                if wire["schema_version"].endswith(":Approval:1"):
                    a = wire["payload"]
                    raw = json.dumps(self.p.wires[a["public_key_id"]]).encode()
                    pins.append(Signer(a["actor_id"], a["role"], raw, STAMP, END))
        else:
            pins.extend([self.author.pin, self.reviewer.pin])
        self.policy = Port(
            root,
            Principal(ACTOR, DOMAIN, "public_only", "coordinator"),
            Trust(CODEC, tuple(pins), lambda key: key not in self.revoked),
            lambda: self.now,
            lambda actor, op, key: op not in self.denied,
            Double(),
        )
        if publication:
            self.store = Store.create(root, CODEC, self.policy)
            self.store.bind(ACTOR, binding(self.p))
            for digest, data in self.p.raw.items():
                if digest != sha256(TOKEN).hexdigest():
                    self.store.stage(
                        BytesIO(data), digest, len(data), retain_until="2030-01-02T00:00:00.000000Z"
                    )
            self.store.publish(ACTOR, TOKEN, proposal(self.p))
            signed = witness.sign("WitnessReceipt", append_digest=ids(self.p)["WitnessAppend"])
            self.anchor = signed.raw
            self.store.anchor(ACTOR, signed.raw, witness.public.raw, uid(501))
        else:
            self.store = Store.create(root, CODEC, self.policy)
        self.remote = Remote(self.store, witness)
        self.domain = FixtureDomain(self.store, Wal(self.store), self.remote)
        self.commit, self.opening = hide(CODEC, uid(50), PART, LAW, b"01")
        partition = make("Partition", id=PART, source="software_fixture")
        self.program = Program(
            make(
                "DecisionProgram",
                id=uid(40),
                identity_domain=DOMAIN,
                ordered_slots=[uid(41)],
                exposure_prefix=self.store.prefix().exposure,
            ).raw,
            make(
                "TestingSlot", id=uid(41), program_id=uid(40), permitted_partition=partition.digest
            ).raw,
            partition.raw,
            (Cohort(PART, (uid(45),), (uid(46),), (LAW,), "known"),),
            1,
            INV,
            LAW,
            self.commit.digest,
            make("Recipient", domain_id=DOMAIN, principal_id=uid(53), purpose="confirmation").raw,
            LAW,
            LAW,
            LAW,
        )
        self.domain.initialize(self.program)

    def spend(self, n: int = 50, *, expires: str = END) -> Spend:
        approvals = [
            key.sign(
                "Approval",
                actor_id=key.pin.actor,
                role=key.pin.role,
                nonce=uid(i + 70),
                authorized_intent_id=uid(n),
                expires_at=expires,
                witnessed_prefix=self.store.prefix().witness,
            )
            for i, key in enumerate((self.author, self.reviewer))
        ]
        return Spend(
            make(
                "SpendIntent",
                id=uid(n),
                slot_id=uid(41),
                partition_id=PART,
                recipient=CODEC.decode(self.program.recipient).digest,
                approvals=sorted(a.digest for a in approvals),
            ).raw,
            (approvals[0].raw, approvals[1].raw),
        )

    def restart(self) -> FixtureDomain:
        assert self.remote.floor
        store = Store.open(self.policy.root, CODEC, self.policy, retained=self.remote.floor.prefix)
        return FixtureDomain(store, Wal(store), self.remote)
