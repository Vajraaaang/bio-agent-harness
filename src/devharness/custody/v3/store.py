"""Trusted coordinator port for one host-local privacy domain. No disclosure API."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
from typing import BinaryIO, Self

from devharness.custody.fs import file_lock

from . import domain, history, proofs, reduce
from .codec import Codec, Fields, Record, Refusal, canonical, digest_key, require, timestamp
from .graph import Graph, Publication
from .graph import Proposal as Proposal
from .ledger import DB, Authority, Database, Prefix, append, one, prefix, stamp_event
from .ledger import Binding as Binding
from .objects import Hook, Objects, sync_dir


def uninterrupted(point: str) -> None:
    """Default hook has no effects."""


@dataclass(slots=True)
class _Attempted:
    """Use an operation-specific sentinel until a safe subject digest exists."""

    operation: str
    subject: str


@dataclass(frozen=True, slots=True)
class Scheduled:
    """Host-only CAS over a verified scheduler cut. No independently usable staging grant."""

    retained: Prefix
    revision: int
    binding: Binding
    guard: Callable[[Publication], None]


class Store:
    """Only the privileged host creates the authority and supplies guard implementations."""

    def __init__(self, db: Database, codec: Codec, authority: Authority):
        self._db = db
        self.database = db.path
        self.objects = Objects(db.root, db.hook)
        self.codec = codec
        self.authority = authority
        self.eligibility: domain.PublicationPort | None = None

    @classmethod
    def create(
        cls, root: Path, codec: Codec, authority: Authority, *, hook: Hook = uninterrupted
    ) -> Self:
        require(authority.owns(codec.context.privacy_domain_id, root) is True, "WRONG_DOMAIN")
        return cls(Database(root, codec, True, hook), codec, authority)

    @classmethod
    def open(
        cls,
        root: Path,
        codec: Codec,
        authority: Authority,
        *,
        retained: Prefix | None,
        hook: Hook = uninterrupted,
    ) -> Self:
        require(authority.owns(codec.context.privacy_domain_id, root) is True, "WRONG_DOMAIN")
        store = cls(Database(root, codec, False, hook), codec, authority)
        with store.objects.pin(exclusive=True):
            history.recover(store._db, codec, store.objects, retained)
        store.project()
        return store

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
            with self._db.write("hold") as db:
                if attempt_id is not None:
                    self.codec.validate("I", attempt_id)
                expiry = reduce.retention_expiry(db, retain_until, attempt_id)
                old = db.execute("SELECT expiry FROM holds WHERE digest=?", (key,)).fetchone()
                if not old or old[0] < expiry:
                    entry = dict(
                        actor=self.codec.context.privacy_domain_id,
                        action="hold",
                        data=dict(
                            key=key, expiry=expiry, attempt_id=attempt_id, retain_until=retain_until
                        ),
                        time=self._now(),
                    )
                    reduce.control(
                        db, entry, one(db, "SELECT position+1 FROM metadata")[0], self.codec
                    )
                    append(db, entry)
            self.objects.install(source, key, length)

    def _control(self, actor: str, action: str, payload: Fields | Binding) -> None:
        with self._record_refusal(actor, action) as attempted:
            if isinstance(payload, Binding):
                attempted.subject = digest_key(payload.invocation)
                data = reduce.binding_data(self.codec, payload)
            else:
                data = payload
            subject = sha256(canonical(data)).hexdigest()
            attempted.subject = subject

            def current() -> None:
                self._allow(actor, "domain" if action == "register" else action, subject)

            with self._db.write(action, current) as db:
                current()
                entry = dict(actor=actor, action=action, data=data, time=self._now())
                reduce.control(db, entry, one(db, "SELECT position+1 FROM metadata")[0], self.codec)
                append(db, entry)

    def domain_refusal(self, actor: str, subject: str, code: str) -> None:
        self.codec.validate("I", actor)
        self.codec.validate("RefusalCode", code)
        self._refusal(actor, _Attempted("domain", digest_key(subject)), code)

    def versions_digest(self, entities: tuple[str, ...]) -> str:
        with self._db.connect() as db:
            db.execute("BEGIN")
            self._db.check(db)
            return domain.versions_digest(db, entities)

    def versions_current(self, entries: tuple[tuple[str, int], ...]) -> bool:
        with self._db.connect() as db:
            db.execute("BEGIN")
            self._db.check(db)
            return all(
                db.execute("SELECT 1 FROM versions WHERE entity=? AND revision=?", pair).fetchone()
                is not None
                for pair in entries
            )

    def anchored_output(
        self, branch: str, node: str | None, artifact: str
    ) -> tuple[bytes, ...] | None:
        """Return the exact committed dependency envelopes of an anchored output."""
        with self._db.connect() as db:
            db.execute("BEGIN")
            self._db.check(db)
            if node is None:
                require(
                    db.execute("SELECT 1 FROM outputs WHERE artifact=?", (artifact,)).fetchone()
                    is None,
                    "INPUT_MISMATCH",
                )
                return None
            one(
                db,
                """SELECT 1 FROM winners JOIN outputs USING(node)
                JOIN branch_nodes USING(node) JOIN branches USING(branch)
                WHERE digest=? AND node=? AND artifact=? AND status='ANCHORED'""",
                branch,
                node,
                artifact,
            )
            record = self.codec.decode(
                bytes(one(db, "SELECT raw FROM envelopes WHERE digest=?", artifact)[0])
            )
            return tuple(
                bytes(one(db, "SELECT raw FROM envelopes WHERE digest=?", k)[0])
                for k in record.payload["parents"]
            )

    def domain_read(self, namespace: str) -> tuple[int, bytes | None]:
        with self._db.connect() as db:
            db.execute("BEGIN")
            self._db.check(db)
            return domain.read(db, namespace)

    def domain_history(self, namespace: str, after: int = 0) -> Iterator[tuple[int, str, bytes]]:
        with self._db.connect() as db:
            db.execute("BEGIN")
            self._db.check(db)
            for row in db.execute(
                """SELECT revision,actor,payload FROM domain_records
                WHERE namespace=? AND revision>? ORDER BY revision""",
                (domain.namespace_id(namespace), after),
            ):
                yield row[0], row[1], row[2]

    def domain_compare_exchange(
        self,
        actor: str,
        namespace: str,
        expected_revision: int,
        payload: bytes,
        *,
        retained: Prefix | None = None,
        guard: Callable[[], bool] | None = None,
    ) -> int:
        with self._record_refusal(actor, "domain") as attempted:
            if namespace in (domain.ELIGIBILITY, reduce.SCHEDULER):
                require(guard is not None and retained is not None, "SCOPE_FENCED")
            data = dict(
                version=1,
                namespace=domain.namespace_id(namespace),
                revision=expected_revision,
                payload=domain.validate(payload),
            )
            attempted.subject = sha256(canonical(data)).hexdigest()

            def current() -> None:
                self._allow(actor, "domain", attempted.subject)
                require(guard is None or guard() is True, "FORBIDDEN")

            with self._db.write("domain", current) as db:
                current()
                if retained is not None:
                    require(prefix(db, self._db.initial) == retained, "STALE_REVISION")
                entry = dict(actor=actor, action="domain", data=data, time=self._now())
                reduce.control(db, entry, one(db, "SELECT position+1 FROM metadata")[0], self.codec)
                append(db, entry)
            return expected_revision + 1

    def register_version(self, actor: str, entity: str, revision: int) -> None:
        """Initialize a trusted scope before T02 admission, without a fictitious attempt."""
        self._control(actor, "register", dict(entity=entity, revision=revision))

    def epoch(self) -> int:
        with self._db.connect() as db:
            return int(one(db, "SELECT epoch FROM coordinator")[0])

    def winner(self, task: str, revision: int) -> tuple[str, str, str, str, str] | None:
        with self._db.connect() as db:
            row = db.execute(
                """SELECT t.attempt,w.publication,w.node,w.status,o.commit_key
              FROM tasks t JOIN winners w USING(task,revision)
              JOIN outbox o USING(publication) WHERE task=? AND revision=?""",
                (task, revision),
            ).fetchone()
            return (row[0], row[1], row[2], row[3], row[4]) if row else None

    def pending_anchor(self) -> Record | None:
        """Privileged recovery reads the one durable witness intent. Never resubmit blindly."""
        with self._db.connect() as db:
            row = db.execute("SELECT request FROM outbox WHERE receipt IS NULL").fetchone()
            return self.envelope(row[0]) if row else None

    def envelope(self, key: str) -> Record:
        with self._db.connect() as db:
            raw = history.lookup(db, digest_key(key))
            if raw is None:
                raise Refusal("REFERENCE_MISSING")
            record = self.codec.decode(raw)
            require(record.digest == key, "INPUT_MISMATCH")
            return record

    def bind(self, actor: str, binding: Binding) -> None:
        """Persist a trusted staging snapshot independently of the proposed result."""
        self._control(actor, "bind", binding)

    def takeover(self, actor: str, expected_epoch: int) -> None:
        self._control(actor, "takeover", dict(epoch=expected_epoch))

    def advance(self, actor: str, entity: str, expected_revision: int) -> None:
        self._control(actor, "advance", dict(entity=entity, revision=expected_revision))

    def fence(
        self, actor: str, task: str, revision: int, attempt: str, state: str, code: str
    ) -> None:
        self._control(
            actor,
            "fence",
            dict(task=task, revision=revision, attempt=attempt, state=state, code=code),
        )

    def _refusal(self, actor: str, attempted: _Attempted, code: str) -> None:
        with self._db.write("refuse") as db:
            entry = dict(
                actor=actor,
                action="refuse",
                data=dict(operation=attempted.operation, subject=attempted.subject, code=code),
                time=self._now(),
            )
            reduce.control(db, entry, one(db, "SELECT position+1 FROM metadata")[0], self.codec)
            append(db, entry)

    @contextmanager
    def _record_refusal(self, actor: str, operation: str) -> Iterator[_Attempted]:
        # A malformed actor cannot create an attributed record. After this
        # boundary any refused request rolls back before the sole audit write.
        self.codec.validate("I", actor)
        fallback = sha256(b"devharness.invalid-subject/1\0" + operation.encode()).hexdigest()
        attempted = _Attempted(operation, fallback)
        with self.objects.pin():
            try:
                yield attempted
            except Refusal as exc:
                self._refusal(actor, attempted, str(exc))
                raise

    def publish(
        self, actor: str, token: bytes, request: Proposal, *, scheduled: Scheduled | None = None
    ) -> str:
        with self._record_refusal(actor, "publish") as attempted:
            attempted.subject = digest_key(request.commit)
            self._allow(actor, "publish", request.commit)
            self._commit(actor, token, request, scheduled)
        self.project()
        return request.commit

    def _commit(
        self, actor: str, token: bytes, request: Proposal, scheduled: Scheduled | None
    ) -> None:
        roots = {request.commit: "AtomicCommit", request.append: "WitnessAppend"}
        with self._db.connect() as reader:
            graph = Graph(
                self.codec,
                self.objects,
                roots,
                request.records,
                lambda k: history.lookup(reader, k),
            )
        checked = Publication(graph, request.commit, request.append)
        # Also complete a rename interrupted before its original directory sync.
        sync_dir(self.objects.path)
        request_time = self._now()
        evaluation = proofs.Evaluation.for_commit(checked, actor, request_time)
        require(checked.command["principal_id"] == actor, "FORBIDDEN")
        with self._db.connect() as reader:
            reader.execute("BEGIN")
            duplicate = reduce.replay(reader, checked)
            if not duplicate and scheduled is None:
                reduce.check_scope(reader, checked)
        verified = None
        failure = None
        if not duplicate:
            try:
                require(isinstance(self.authority, proofs.ProofPort), "SCOPE_FENCED")
                verified = proofs.verify(checked, evaluation, self.authority.proofs(evaluation))
            except Refusal as exc:
                # Verification is expensive. Defer its refusal until after the
                # serialized replay, revision and earlier guard comparisons.
                failure = exc
        check = self.eligibility.prepare(actor, checked) if self.eligibility else None
        self._db.hook("verified")
        retry = False

        def eligibility() -> None:
            if scheduled is not None:
                scheduled.guard(checked)
            revision, _ = domain.read(db, domain.ELIGIBILITY)
            if revision or check is not None:
                require(
                    check is not None and revision == check[0] and check[1]() is True,
                    "SCOPE_FENCED",
                )

        def final_check() -> None:
            eligibility()
            self._allow(actor, "publish", checked.key)
            if retry:
                self._allow(actor, "replay", checked.key)
            # The SQL state was already advanced by this transaction. Repeat
            # all external guard and key decisions while still holding the lock.
            reduce.guards(db, checked, actor, self._now(), self.authority, token, retry=True)
            final_time = self._now()
            for approval in checked.approvals:
                require(final_time < approval["expires_at"], "EXPIRED")
            if not retry:
                require(final_time < checked.attempt["lease_expires_at"], "STALE_LEASE")
                stamp_event(db, entry, final_time)
                append(db, entry)

        with self._db.write("publish", final_check) as db:
            eligibility()
            self._allow(actor, "publish", checked.key)
            require(checked.command["principal_id"] == actor, "FORBIDDEN")
            retry = reduce.replay(db, checked)
            if retry:
                self._allow(actor, "replay", checked.key)
                reduce.guards(db, checked, actor, self._now(), self.authority, token, retry=True)
                return
            if scheduled is not None:
                require(
                    check is not None and prefix(db, self._db.initial) == scheduled.retained,
                    "STALE_REVISION",
                )
                data = reduce.binding_data(self.codec, scheduled.binding)
                data.update(schedule_revision=scheduled.revision, head=scheduled.retained.journal)
                self._allow(actor, "bind", sha256(canonical(data)).hexdigest())
                binding = dict(actor=actor, action="scheduled", time=request_time, data=data)
                reduce.control(db, binding, scheduled.retained.position + 1, self.codec)
                append(db, binding)
            else:
                require(not domain.read(db, reduce.SCHEDULER)[0], "SCOPE_FENCED")
            if verified is None:
                reduce.guards(
                    db, checked, actor, self._now(), self.authority, token, proof_failure=failure
                )
                raise Refusal("UNKNOWN_HISTORY")
            current = prefix(db, self._db.initial)
            entry = dict(
                actor=actor,
                action="publish",
                time=request_time,
                data=dict(
                    commit=checked.key, append=checked.append_key, proofs=verified.raw.decode()
                ),
            )
            reduce.publish(
                db, checked, current, self._db.initial, entry, verified, self.authority, token
            )

    def anchor(self, actor: str, receipt: bytes, public_key: bytes, event_id: str) -> None:
        """Verify an externally issued confirmation. Never initiate a witness request."""
        with self._record_refusal(actor, "anchor") as attempted, self._db.connect() as db:
            signed = self.codec.decode(receipt)
            attempted.subject = signed.digest
            self._allow(actor, "anchor", signed.digest)
            key = self.codec.decode(public_key)
            require(signed.name == "WitnessReceipt", "WRONG_DOMAIN")
            self.codec.verify_signature(signed, key)
            row = db.execute(
                "SELECT intent,receipt FROM outbox WHERE request=?",
                (signed.payload["append_digest"],),
            ).fetchone()
            require(row is not None, "PREFIX_DIVERGENCE")
            self._record(actor, "anchor", event_id, signed, row["intent"], (key.raw,))
        self.project()

    @contextmanager
    def observation_boundary(self) -> Iterator[None]:
        """Serialize observations with a short local handoff. Never wait for a witness here."""
        with file_lock(self._db.root / "observation.lock"):
            yield

    def observe(
        self, actor: str, exposure: bytes, records: tuple[bytes, ...], event_id: str
    ) -> None:
        """Retain an exposure fact. This operation can never grant access or release bytes."""
        with self.observation_boundary(), self._record_refusal(actor, "observe") as attempted:
            item = self.codec.decode(exposure)
            attempted.subject = item.digest
            self._allow(actor, "exposure", item.digest)
            require(item.name == "Exposure", "WRONG_DOMAIN")
            self._record(actor, "exposure", event_id, item, item.payload["id"], records)
        self.project()

    def _record(
        self,
        actor: str,
        action: str,
        event_id: str,
        item: Record,
        entity: str,
        supplied: tuple[bytes, ...],
    ) -> None:
        def current() -> None:
            self._allow(actor, action, item.digest)
            if action == "anchor":
                require(
                    self.authority.accepts("witness", item.payload["public_key_id"], actor) is True,
                    "REVOKED",
                )

        self.codec.validate("I", event_id)
        current()
        if action == "exposure":
            require(item.payload["status"] == "potential", "INVALID_TRANSITION")

        def replay(db: DB) -> bool:
            prior = db.execute(
                "SELECT * FROM recordings WHERE id=? OR subject=?", (event_id, item.digest)
            ).fetchone()
            if not prior:
                return False
            require(tuple(prior) == (event_id, actor, action, item.digest), "KEY_CONFLICT")
            return True

        with self._db.connect() as db:
            if replay(db):
                current()
                return
        before = self.prefix()
        now = self._now()
        body, command, event = history.make_event(
            self.codec, before, actor, event_id, item, entity, now
        )
        roots = {event.digest: "Event"}
        data = dict(event=event.digest, event_id=event_id, subject=item.digest)
        if action == "exposure":
            root = self.codec.make(
                "ExposureRoot",
                dict(
                    sequence=item.payload["sequence"],
                    previous=before.exposure,
                    exposures=[item.digest],
                ),
            )
            supplied += (root.raw,)
            roots[root.digest] = "ExposureRoot"
            data["root"] = root.digest
        with self._db.connect() as db:
            graph = Graph(
                self.codec,
                self.objects,
                roots,
                supplied + (body.raw, command.raw, event.raw, item.raw),
                lambda k: history.lookup(db, k),
            )
            entry = dict(actor=actor, action=action, data=data, time=now)
            verified = None
            if action == "anchor":
                require(isinstance(self.authority, proofs.ProofPort), "ANCHOR_REQUIRED")
                verified = history.anchor_evidence(db, graph, entry, before, self.authority)
                data["proofs"] = verified.raw.decode()
        # A concurrent or interrupted install may have renamed an object
        # without making the new directory entry durable yet.
        sync_dir(self.objects.path)
        self._db.hook("verified_" + action)

        def final_check() -> None:
            current()
            graph.recheck()
            if not repeated:
                stamp_event(writer, entry, self._now())
                append(writer, entry)

        with self._db.write(action, final_check) as writer:
            current()
            repeated = replay(writer)
            if repeated:
                return
            require(before == prefix(writer, self._db.initial), "STALE_REVISION")
            graph.recheck()
            history.transition(writer, graph, entry, before, verified)

    def collect(self, retained: Prefix) -> int:
        """Forget only expired unpublished content after a verified full replay."""
        removed = 0
        with self.objects.pin(exclusive=True):
            history.recover(self._db, self.codec, self.objects, retained)
            now = self._now()
            with self._db.connect() as db:
                for path in self.objects.path.iterdir():
                    key = digest_key(path.name)
                    if db.execute("SELECT 1 FROM refs WHERE digest=?", (key,)).fetchone():
                        continue
                    hold = db.execute("SELECT expiry FROM holds WHERE digest=?", (key,)).fetchone()
                    if hold and hold[0] <= now:
                        self.objects.identity(key)
                        path.unlink()
                        removed += 1
                for path in self.objects.stage.iterdir():
                    stem, _, nonce = path.name.partition(".")
                    if len(nonce) != 48 or not path.is_file() or path.is_symlink():
                        continue
                    row = db.execute("SELECT expiry FROM holds WHERE digest=?", (stem,)).fetchone()
                    if stem == "view" or (row and row[0] <= now):
                        path.unlink()
                        removed += 1
                sync_dir(self.objects.stage)
                sync_dir(self.objects.path)
        return removed
