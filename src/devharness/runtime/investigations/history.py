"""One T03 witness and one T01 writer, including the unanchored knowledge tail."""

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
from uuid import uuid4

from devharness.bio.estimands.design.blind import checked
from devharness.bio.selection.policy import Program, check_independence
from devharness.custody.fs import file_lock
from devharness.custody.v3.authority.witness import (
    NAMESPACE,
    Floor,
    Journal,
    Witness,
    protected,
    receipt,
)
from devharness.custody.v3.codec import Fields, Record, Refusal, canonical, parse, require
from devharness.custody.v3.ledger import Prefix, genesis
from devharness.custody.v3.store import Store
from devharness.runtime.authority.policy import Port
from devharness.runtime.eligibility.service import Coordinator


def digest(value: object) -> str:
    return sha256(canonical(value)).hexdigest()


@dataclass(frozen=True, slots=True)
class Observation:
    """A host-authenticated possible disclosure, including partial or failed attempts."""

    id: str
    study: str
    session: str
    aim: str
    branch: str
    recipient: str
    source: str
    kind: str
    purpose: str
    status: str
    scores: tuple[int, ...] = ()

    def body(self) -> Fields:
        return asdict(self) | {"scores": list(self.scores)}


@dataclass(frozen=True, slots=True)
class GuardedPort:
    """Add the exact pre-check prefix and last local checks to the T03 journal CAS."""

    store: Store
    cut: Prefix
    guard: Callable[[], bool] | None

    def prefix(self) -> Prefix:
        return self.store.prefix()

    def domain_read(self, namespace: str) -> tuple[int, bytes | None]:
        return self.store.domain_read(namespace)

    def domain_compare_exchange(
        self, actor: str, namespace: str, expected_revision: int, payload: bytes
    ) -> int:
        return self.store.domain_compare_exchange(
            actor, namespace, expected_revision, payload, retained=self.cut, guard=self.guard
        )


@dataclass(slots=True)
class Snapshot:
    floor: Floor
    state: Fields


class History:
    """Privileged domain host. The witness retains each committed floor independently."""

    def __init__(
        self,
        coordinator: Coordinator,
        witness: Witness,
        program: Program,
        hook: Callable[[str], None] = lambda _: None,
    ):
        store = coordinator.store
        port = store.authority
        if not isinstance(port, Port):
            raise Refusal("FORBIDDEN")
        require(store.codec.context.workspace_mode == "public_only", "PRIVATE_DENIED")
        require(
            port.trust.codec is store.codec
            and store.database.parent == port.root
            and coordinator is store.eligibility
            and coordinator.policy is not None,
            "WRONG_DOMAIN",
        )
        self.store = store
        self.coordinator = coordinator
        self.codec = store.codec
        self.port = port
        self.domain = self.codec.context.privacy_domain_id
        self.actor = port.principal.actor
        self.witness = witness
        self.hook = hook
        self.lock: Path = port.root / "authority.fixture.lock"
        self.program = program
        self.registration = program.enrollment(self.codec, genesis(self.codec).exposure)

    def allow(self, operation: str, subject: str) -> None:
        require(
            self.store.authority is self.port
            and self.store.eligibility is self.coordinator
            and self.port.decision(self.actor, "t08_" + operation, subject) is True,
            "ACCESS_FENCED",
        )

    def replay(self, retained: Prefix) -> Prefix:
        return Store.open(self.port.root, self.codec, self.port, retained=retained).prefix()

    def journal(self, cut: Prefix, guard: Callable[[], bool] | None = None) -> Journal:
        return Journal(
            GuardedPort(self.store, cut, guard), self.codec, self.witness, self.actor, self.replay
        )

    def initialize(self) -> None:
        with file_lock(self.lock):
            cut = self.store.prefix()
            require(
                cut.exposure == genesis(self.codec).exposure
                and cut.ordinal == 0
                and self.witness.retained(self.domain) is None
                and self.store.domain_read(NAMESPACE) == (0, None)
                and self.witness.head(self.domain) == (cut.ordinal, cut.witness),
                "UNKNOWN_HISTORY",
            )
            pins = self.port.trust.pins
            require(
                any(
                    pin.actor == self.program.curator
                    and pin.role == "curator"
                    and self.port.trust.accepts("curator", key, pin.actor, self.port.clock())
                    for key, pin in pins.items()
                ),
                "AUTHORIZATION_REQUIRED",
            )
            require(self.program.frozen_at <= self.port.clock(), "PREFIX_DIVERGENCE")
            self.allow("register", self.registration.subject)
            state = dict(
                schema="investigations.fixture/2",
                domain=self.domain,
                actor=self.actor,
                context=asdict(self.codec.context),
                clinical_release_allowed=False,
                registration=self.registration.subject,
                ordinal=cut.ordinal,
                chain=[cut.witness],
                extensions=[],
                closed=[],
                charges=[],
                observations=[],
                used_nonces=[],
                active=None,
                stopped=False,
                quarantined=False,
            )
            self.journal(cut).save(None, state, initial=cut)

    def load(self) -> Snapshot:
        # T03 Journal.load is exclusive to its incompatible one-slot schema. Use its
        # exact retained-floor semantics and refuse cross-version consumption both ways.
        floor = self.witness.retained(self.domain)
        revision, raw = self.store.domain_read(NAMESPACE)
        if floor is None or raw is None:
            raise Refusal("UNKNOWN_HISTORY")
        require(
            floor.revision == revision and floor.digest == sha256(raw).hexdigest(),
            "UNKNOWN_HISTORY",
        )
        live = self.store.prefix()
        if live != floor.prefix:
            require(
                self.replay(floor.prefix) == live and protected(live) == protected(floor.prefix),
                "UNKNOWN_HISTORY",
            )
        state = parse(raw)
        require(
            state["schema"] == "investigations.fixture/2"
            and state["domain"] == self.domain
            and state["actor"] == self.actor
            and state["context"] == asdict(self.codec.context)
            and state["clinical_release_allowed"] is False
            and state["registration"] == self.registration.subject,
            "WRONG_DOMAIN",
        )
        require(not state["quarantined"], "UNKNOWN_HISTORY")
        return Snapshot(floor, state)

    def save(
        self,
        snap: Snapshot,
        point: str,
        *,
        cut: Prefix | None = None,
        guard: Callable[[], bool] | None = None,
        disclosure: Record | None = None,
    ) -> None:
        snap.state["last"] = point
        snap.floor = self.journal(cut or self.store.prefix(), guard).save(
            snap.floor, snap.state, disclosure=disclosure
        )
        self.hook(point)

    def extension(self, state: Fields, entry: Fields) -> Record:
        """Check the original scope cut and the exact externally retained signature."""
        intent = checked(self.codec, "AnchorIntent", entry["anchor"].encode())
        append = checked(self.codec, "WitnessAppend", entry["append"].encode())
        a = append.payload
        i = a["domain_sequence"]
        require(
            0 < i <= len(state["chain"])
            and a["expected_previous_digest"] == state["chain"][i - 1]
            and a["intent_id"] == intent.payload["id"]
            and a["intent_digest"] == intent.digest,
            "PREFIX_DIVERGENCE",
        )
        self.allow(
            "disjoint_scope", digest([self.registration.subject, entry["scope"], append.digest])
        )
        raw = self.witness.lookup(self.domain, a["intent_id"])
        if raw is None:
            raise Refusal("WITNESS_UNCERTAIN")
        require(raw == entry["receipt"].encode(), "PREFIX_DIVERGENCE")
        signed = receipt(self.port.trust, append, raw, self.port.clock())
        require(i == len(state["chain"]) or state["chain"][i] == signed.digest, "PREFIX_DIVERGENCE")
        return signed

    def ancestors(self, snap: Snapshot) -> None:
        state = snap.state
        require(len(state["chain"]) == state["ordinal"] + 1, "PREFIX_DIVERGENCE")
        for entry in state["extensions"]:
            self.extension(state, entry)

    def online(self, snap: Snapshot) -> None:
        s = snap.state
        self.ancestors(snap)
        if self.witness.head(self.domain) != (s["ordinal"], s["chain"][-1]):
            if s["active"] and s["active"]["phase"] == "WITNESS_PENDING":
                raise Refusal("RECONCILE_FIRST")
            s["quarantined"] = True
            self.save(snap, "QUARANTINED")
            raise Refusal("PREFIX_DIVERGENCE")
        require(
            self.witness.retained(self.domain) == snap.floor
            and protected(self.store.prefix()) == protected(snap.floor.prefix),
            "UNKNOWN_HISTORY",
        )

    @contextmanager
    def command(self, action: str, key: str) -> Iterator[Snapshot]:
        with file_lock(self.lock):
            try:
                snap = self.load()
                self.allow(action, key)
                yield snap
            except (Refusal, ConnectionError, TimeoutError) as exc:
                # This audit stream cannot change the authority floor or a reservation.
                name = "investigations.refusals.v1"
                revision = self.store.domain_read(name)[0]
                self.store.domain_compare_exchange(
                    self.actor,
                    name,
                    revision,
                    canonical(
                        dict(
                            version=1,
                            action=action,
                            subject=key,
                            reason=str(exc) if isinstance(exc, Refusal) else "OUTAGE",
                            clinical_release_allowed=False,
                        )
                    ),
                )
                raise

    def observe(self, fact: Observation) -> None:
        """Append possible knowledge before any use, across all branches and studies."""
        body = fact.body()
        with self.command("observe", digest(body)) as snap:
            s = snap.state
            observations = s["observations"]
            for old in observations:
                if old["body"]["id"] == fact.id:
                    require(body == old["body"], "KEY_CONFLICT")
                    return
            if len(observations) >= 128 or len(canonical(s)) >= 300 * 1024:
                s["stopped"] = True
                if s["active"]:
                    s["active"]["fence"] = "UNKNOWN_HISTORY"
                self.save(snap, "HISTORY_LIMIT")
                raise Refusal("RESOURCE_LIMIT")
            for identity in (
                fact.id,
                fact.study,
                fact.session,
                fact.aim,
                fact.branch,
                fact.recipient,
            ):
                self.codec.validate("I", identity)
            self.codec.validate("ExposureState", fact.status)
            self.codec.validate("Purpose", fact.purpose)
            require(len(fact.scores) <= 64 and all(type(i) is int for i in fact.scores))
            graph = check_independence(
                self.codec,
                self.program.cohorts,
                self.program.lineage,
                self.program.cohorts[1].partition_id,
            )
            if fact.source not in graph:
                s["stopped"] = True
                s["unknown"] = digest(body)
                if s["active"]:
                    s["active"]["fence"] = "UNKNOWN_HISTORY"
                self.save(snap, "UNKNOWN_HISTORY")
                raise Refusal("UNKNOWN_HISTORY")
            partitions = sorted(graph[fact.source])
            require(fact.kind != "public_reference", "EXPOSURE_UNSAFE")
            prior = [observations[-1]["exposure"]] if observations else []
            closure = self.codec.make(
                "InformationClosure",
                dict(sources=[], partitions=partitions, derivatives=[], prior=prior),
            )
            recipient = self.codec.make(
                "Recipient",
                dict(principal_id=fact.recipient, domain_id=self.domain, purpose=fact.purpose),
            )
            exposure = self.codec.make(
                "Exposure",
                dict(
                    id=fact.id,
                    domain_id=self.domain,
                    sequence=len(observations) + 1,
                    partition_ids=partitions,
                    information_closure=closure.digest,
                    disclosure_kind=fact.kind,
                    recipient=recipient.digest,
                    originating_plan=None,
                    decision_program_id=self.program.id,
                    spend_intent_id=None,
                    disclosed_payload=None,
                    status="potential",
                    created_at=self.port.clock(),
                ),
            )
            observations.append(dict(body=body, partitions=partitions, exposure=exposure.digest))
            active = s["active"]
            if active is not None:
                active["fence"] = "EXPOSURE_UNSAFE"
                s["stopped"] = True
            require(len(canonical(s)) < 320 * 1024, "RESOURCE_LIMIT")
            self.store.observe(
                self.actor,
                exposure.raw,
                (
                    closure.raw,
                    recipient.raw,
                    self.codec.make("Genesis", {"kind": "events"}).raw,
                    self.codec.make("Genesis", {"kind": "exposure"}).raw,
                ),
                str(uuid4()),
            )
            self.save(snap, "POTENTIAL", disclosure=exposure)

    def choice(self, snap: Snapshot) -> tuple[tuple[int, ...], set[str], str]:
        state = snap.state
        index = len(state["closed"])
        require(not state["stopped"] and index < len(self.program.slots), "ALLOCATION_DENIED")
        slot = self.program.slots[index]
        start = state["charges"][index - 1]["observations"] if index else 0
        history = state["observations"]
        exposed = {p for item in history for p in item["partitions"]}
        require(self.program.cohorts[index + 1].partition_id not in exposed, "EXPOSURE_UNSAFE")
        signals = [
            item["body"]
            for item in history[start:]
            if item["body"]["source"] == slot.discovery_key and item["body"]["scores"]
        ]
        require(
            signals
            and signals[0]["status"] == "completed"
            and signals[0]["purpose"] in ("benchmark", "exploration"),
            "DECISION_REQUIRED",
        )
        return tuple(signals[0]["scores"]), exposed, digest(history)
