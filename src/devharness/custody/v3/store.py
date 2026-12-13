"""Trusted coordinator port for one host-local privacy domain. No disclosure API."""

from __future__ import annotations

import json
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from typing import BinaryIO, Self

from devharness.custody.fs import file_lock

from . import reduce
from .codec import Codec, Fields, Refusal, canonical, digest_key, require, timestamp
from .graph import Graph, Publication
from .graph import Proposal as Proposal
from .ledger import DB, Authority, Database, Prefix, append, one, prefix
from .ledger import Binding as Binding
from .objects import Hook, Objects


def uninterrupted(point: str) -> None:
    """Default hook has no effects."""


def lookup(db: DB, key: str) -> bytes | None:
    row = db.execute("SELECT raw FROM envelopes WHERE digest=?", (key,)).fetchone()
    return bytes(row[0]) if row else None


class Store:
    """Only the privileged host creates the authority and supplies guard implementations."""

    def __init__(self, db: Database, codec: Codec, authority: Authority):
        self._db = db
        self.database = db.path
        self.objects = Objects(db.root, db.hook)
        self.codec = codec
        self.authority = authority

    @classmethod
    def create(
        cls, root: Path, codec: Codec, authority: Authority, *, hook: Hook = uninterrupted
    ) -> Self:
        return cls(Database(root, codec, True, hook), codec, authority)

    def _now(self) -> str:
        return timestamp(self.authority.clock())

    def _allow(self, actor: str, action: str, key: str) -> None:
        self.codec.validate("I", actor)
        require(self.authority.authorize(actor, action, digest_key(key)) is True, "FORBIDDEN")

    def prefix(self) -> Prefix:
        with self._db.connect() as db:
            db.execute("BEGIN")
            self._db.check(db)
            return prefix(db, self._db.initial)

    def project(self) -> None:
        with self.objects.pin(), file_lock(self._db.root / "projection.lock"):
            self.objects.project(canonical(asdict(self.prefix())))

    def stage(
        self,
        source: BinaryIO,
        key: str,
        length: int,
        *,
        retain_until: str,
        attempt_id: str | None = None,
    ) -> None:
        """A hold may only extend retention. No lease token is ever staged."""
        with self.objects.pin():
            digest_key(key)
            expiry = timestamp(retain_until)
            with self._db.write("hold") as db:
                if attempt_id is not None:
                    attempt = one(db, "SELECT original FROM attempts WHERE id=?", attempt_id)
                    expiry = max(expiry, json.loads(attempt[0])["lease_expires_at"])
                db.execute(
                    """INSERT INTO holds VALUES(?,?) ON CONFLICT(digest)
                           DO UPDATE SET expiry=max(expiry,excluded.expiry)""",
                    (key, expiry),
                )
            self.objects.install(source, key, length)

    def _control(self, actor: str, action: str, data: Fields) -> None:
        subject = sha256(canonical(data)).hexdigest()
        with self.objects.pin(), self._db.write(action) as db:
            self._allow(actor, action, subject)
            entry = dict(actor=actor, action=action, data=data, time=self._now())
            reduce.control(db, entry, one(db, "SELECT position+1 FROM metadata")[0])
            append(db, entry)

    def bind(self, actor: str, binding: Binding) -> None:
        """Persist a trusted staging snapshot independently of the proposed result."""
        data = reduce.binding_data(self.codec, binding)
        require(
            data["DependencyVersions"]["domain_id"] == self.codec.context.privacy_domain_id,
            "WRONG_DOMAIN",
        )
        self._control(actor, "bind", data)

    def takeover(self, actor: str, expected_epoch: int) -> None:
        self.codec.validate("Positive", expected_epoch)
        self._control(actor, "takeover", dict(epoch=expected_epoch))

    def advance(self, actor: str, entity: str, expected_revision: int) -> None:
        self.codec.validate("I", entity)
        self.codec.validate("U", expected_revision)
        self._control(actor, "advance", dict(entity=entity, revision=expected_revision))

    def fence(
        self, actor: str, task: str, revision: int, attempt: str, state: str, code: str
    ) -> None:
        self.codec.validate("I", task)
        self.codec.validate("I", attempt)
        self.codec.validate("Positive", revision)
        self.codec.validate("RefusalCode", code)
        self._control(
            actor,
            "fence",
            dict(task=task, revision=revision, attempt=attempt, state=state, code=code),
        )

    def _refusal(self, actor: str, key: str, code: str) -> None:
        with self._db.write("refuse") as db:
            entry = dict(
                actor=actor, action="refuse", data=dict(subject=key, code=code), time=self._now()
            )
            reduce.control(db, entry, one(db, "SELECT position+1 FROM metadata")[0])
            append(db, entry)

    def publish(self, actor: str, token: bytes, request: Proposal) -> str:
        self._allow(actor, "publish", request.commit)
        with self.objects.pin():
            try:
                self._commit(actor, token, request)
            except Refusal as exc:
                self._refusal(actor, request.commit, str(exc))
                raise
        self.project()
        return request.commit

    def _commit(self, actor: str, token: bytes, request: Proposal) -> None:
        roots = {request.commit: "AtomicCommit", request.append: "WitnessAppend"}
        with self._db.connect() as reader:
            graph = Graph(
                self.codec, self.objects, roots, request.records, lambda k: lookup(reader, k)
            )
        checked = Publication(graph, request.commit, request.append)
        self._db.hook("verified")
        with self._db.write("publish") as db:
            self._allow(actor, "publish", checked.key)
            require(checked.command["principal_id"] == actor, "FORBIDDEN")
            if reduce.replay(db, checked):
                self._allow(actor, "replay", checked.key)
                return
            current = prefix(db, self._db.initial)
            entry = dict(
                actor=actor,
                action="publish",
                time=self._now(),
                data=dict(commit=checked.key, append=checked.append_key),
            )
            reduce.publish(db, checked, current, self._db.initial, entry, self.authority, token)
            append(db, entry)
