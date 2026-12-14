"""Privileged local host port. One dedicated destination per archival origin."""

from collections.abc import Callable
from dataclasses import asdict, dataclass
from hashlib import sha256
from io import BytesIO
from pathlib import Path
from uuid import uuid4

from devharness.custody.legacy_v2.history import KeyHistory
from devharness.custody.legacy_v2.reader import NO_KEYS, Archive, snapshot
from devharness.custody.v3.authority.trust import Trust
from devharness.custody.v3.authority.witness import Journal, protected
from devharness.custody.v3.codec import Fields, Record, canonical, parse, require
from devharness.custody.v3.ledger import Prefix
from devharness.custody.v3.objects import Identity
from devharness.custody.v3.store import Store, uninterrupted
from devharness.runtime.authority.policy import Principal, local
from devharness.runtime.eligibility.service import Coordinator

from .records import Bundle, build, manifest

STREAM = "legacy.v2"
RETAIN = "9999-12-31T23:59:59.999999Z"


@dataclass(frozen=True)
class Historical:
    receipt: Record
    signed: Record
    attestation: Record
    records: tuple[Record, ...]
    selected: str


@dataclass(frozen=True)
class Migration:
    coordinator: Coordinator
    principal: Principal
    registry: Trust
    attest: Callable[[Bundle], bytes]
    hook: Callable[[str], None] = uninterrupted
    journal: Journal | None = None

    @property
    def store(self) -> Store:
        return self.coordinator.store

    def _check(self) -> bool:
        ctx = self.store.codec.context
        return (
            self.registry.codec.context == ctx
            and ctx.workspace_mode == "public_only"
            and local(self.principal, ctx.privacy_domain_id, ctx.workspace_mode, "service")
            and self.store.eligibility is self.coordinator
        )

    def _witness(self) -> Callable[[], bool]:
        """Reconstruct outside the writer, then fence the independently retained cut."""
        journal = self.journal
        if journal is None:
            require(not self.store.domain_read("authority")[0], "UNKNOWN_HISTORY")
            return self._check
        require(
            journal.port is self.store
            and journal.actor == self.principal.actor
            and journal.codec.context == self.store.codec.context,
            "UNKNOWN_HISTORY",
        )
        floor, state = journal.load()
        require(state["quarantined"] is False, "UNKNOWN_HISTORY")
        tip = (state["ordinal"], state["chain"][-1])

        def current() -> bool:
            require(journal.witness.retained(journal.domain) == floor, "UNKNOWN_HISTORY")
            require(journal.witness.head(journal.domain) == tip, "PREFIX_DIVERGENCE")
            return self._check()

        current()
        return current

    def _append(self, revision: int, cut: Prefix, body: Fields, guard: Callable[[], bool]) -> None:
        witness = self._witness()

        def current() -> bool:
            return (
                self.store.authority.authorize(self.principal.actor, "access", cut.journal) is True
                and guard()
                and witness()
            )

        self.store.domain_compare_exchange(
            self.principal.actor, STREAM, revision, canonical(body), retained=cut, guard=current
        )
        self.hook(body["phase"])

    def _stage(self, bundle: Bundle) -> None:
        for digest, source in bundle.objects.items():
            with BytesIO(source) if isinstance(source, bytes) else source.open("rb") as stream:
                length = len(source) if isinstance(source, bytes) else source.stat().st_size
                self.store.stage(stream, digest, length, retain_until=RETAIN)
            self.hook("object")

    def _verify(self, bundle: Bundle) -> dict[str, Identity]:
        stamps = {}
        for digest, source in bundle.objects.items():
            length = len(source) if isinstance(source, bytes) else source.stat().st_size
            stamps[digest] = self.store.objects.verify(digest, length)
        return stamps

    def run(
        self,
        source: Path,
        *,
        retained: Prefix,
        keys: KeyHistory = NO_KEYS,
        anchor: tuple[str, str, str] | None = None,
        rollback: bool = False,
    ) -> Historical:
        destination = self.store.database.parent
        require(
            self._check()
            and not destination.is_relative_to(source)
            and not source.is_relative_to(destination),
            "FORBIDDEN",
        )
        require(retained == self.store.prefix(), "UNKNOWN_HISTORY")
        self._witness()
        require(
            self.store.authority.authorize(self.principal.actor, "access", retained.journal)
            is True,
            "FORBIDDEN",
        )
        with snapshot(source, destination, keys) as (archive, root):
            require(not archive.unresolved_branches, "UNKNOWN_HISTORY")
            self.hook("snapshot")
            if anchor is not None:
                require(
                    anchor == (archive.policy.policy_sha256, archive.head, archive.root),
                    "PREFIX_DIVERGENCE",
                )
            return self._reconcile(source, archive, root, retained, anchor is not None, rollback)

    def _reconcile(
        self, source: Path, a: Archive, root: Path, cut: Prefix, anchored: bool, rollback: bool
    ) -> Historical:
        history = []
        for seq, who, raw in self.store.domain_history(STREAM):
            require(seq <= 5 and who == self.principal.actor, "UNKNOWN_HISTORY")
            history.append(parse(raw))
        require(len(history) <= 5 and self.store.prefix() == cut, "UNKNOWN_HISTORY")
        require(not rollback or len(history) >= 4, "UNKNOWN_HISTORY")
        expected = dict(
            version="migration/1",
            phase="allocated",
            actor=self.principal.actor,
            snapshot=sha256(manifest(a)).hexdigest(),
            origin=[a.policy.workspace_id, a.ledger],
            anchor="verified" if anchored else "missing",
        )
        if not history:
            plan = dict(
                expected,
                allocation=[str(uuid4()) for _ in a.identities],
                time=self.store.authority.clock(),
            )
            require(a.stable(source), "INPUT_MISMATCH")
            self._append(0, cut, plan, self._check)
            history.append(plan)
        plan = history[0]
        require(
            plan == dict(expected, time=plan["time"], allocation=plan["allocation"]),
            "PREFIX_DIVERGENCE",
        )
        if len(history) == 1:
            bundle = build(self.store.codec, a, root, self.store.prefix(), plan)
            self._stage(bundle)
            cut = self.store.prefix()
        else:
            cut = Prefix(**history[1]["cut"])
        bundle = build(self.store.codec, a, root, cut, plan)
        self._verify(bundle)
        ready = dict(
            phase="prepared",
            version="migration/1",
            cut=asdict(cut),
            records=[parse(r.raw) for r in bundle.records],
        )
        if len(history) == 1:
            require(a.stable(source), "INPUT_MISMATCH")
            self._append(1, cut, ready, self._check)
            history.append(ready)
        require(history[1] == ready, "PREFIX_DIVERGENCE")
        return self._activate(bundle, history, a, source, rollback)

    def _activate(
        self, bundle: Bundle, history: list[Fields], a: Archive, source: Path, rollback: bool
    ) -> Historical:
        codec = self.store.codec
        cut = self.store.prefix()
        fresh = len(history) <= 3
        if fresh:
            old = Prefix(**history[1]["cut"])
            require(
                protected(old) == protected(cut),
                "PREFIX_DIVERGENCE",
            )
        if len(history) == 2:
            raw = self.attest(bundle)
            self.hook("signature")
        else:
            raw = canonical(history[2]["attestation"])
        signed = codec.decode(raw)
        body = signed.payload
        require(
            signed.name == "Attestation"
            and body["purpose"] == "migration"
            and body["actor_id"] != self.principal.actor
            and body["subject"] == bundle.receipt.digest,
            "KEY_MISMATCH",
        )
        key = body["public_key_id"]
        if fresh:
            self.registry.verify(raw, "Attestation", "verifier", self.store.authority.clock())
            public = self.registry.pins[key].key
        else:
            public = canonical(history[2]["public"])
        codec.verify_signature(signed, codec.decode(public))
        result = codec.make(
            "SignedMigration", dict(receipt=bundle.receipt.digest, attestation=signed.digest)
        )
        active = dict(
            version="migration/1",
            phase="signed",
            attestation=parse(signed.raw),
            public=parse(public),
            signed=parse(result.raw),
        )

        def intact() -> bool:
            require(
                a.unchanged(source)
                and all(self.store.objects.identity(k) == s for k, s in stamps.items()),
                "INPUT_MISMATCH",
            )
            return self._check()

        def current() -> bool:
            return intact() and self.registry.accepts(
                "verifier", key, body["actor_id"], self.store.authority.clock()
            )

        stamps = self._verify(bundle)
        require(a.stable(source), "INPUT_MISMATCH")
        if len(history) == 2:
            self._append(2, cut, active, current)
            history.append(active)
        require(active == history[2], "PREFIX_DIVERGENCE")
        activation = dict(version="migration/1", phase="activated", signed=result.digest)
        if fresh:
            cut = self.store.prefix()
            require(protected(cut) == protected(old), "PREFIX_DIVERGENCE")
            stamps = self._verify(bundle)
            require(a.stable(source), "INPUT_MISMATCH")
            self._append(3, cut, activation, current)
            history.append(activation)
        require(history[3] == activation, "PREFIX_DIVERGENCE")
        reverted = dict(version="migration/1", phase="rollback", signed=result.digest)
        if rollback and len(history) == 4:
            self._append(4, cut, reverted, intact)
            history.append(reverted)
        require(len(history) == 4 or history[4] == reverted, "PREFIX_DIVERGENCE")
        return Historical(
            bundle.receipt,
            result,
            signed,
            bundle.records,
            "v2" if len(history) == 5 else "historical",
        )
