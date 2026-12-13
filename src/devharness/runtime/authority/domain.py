"""One-slot offline conformance harness. No confirmation or production access route."""

from collections.abc import Callable
from dataclasses import asdict, dataclass
from hashlib import sha256
from typing import Protocol, Self, runtime_checkable

from devharness.custody.fs import file_lock
from devharness.custody.v3.authority.exposure import Delivery, check_opening, verify_output
from devharness.custody.v3.authority.identity import Cohort, Registry
from devharness.custody.v3.authority.witness import (
    DomainPort,
    Floor,
    Journal,
    Witness,
    protected,
    receipt,
)
from devharness.custody.v3.codec import Fields, Record, Refusal, canonical, digest_key, require
from devharness.custody.v3.ledger import Prefix, genesis
from devharness.custody.v3.store import Store

from .policy import Port, Principal, local


@runtime_checkable
class BoundStore(DomainPort, Protocol):
    def observe(
        self, actor: str, exposure: bytes, records: tuple[bytes, ...], event_id: str
    ) -> None: ...


@dataclass(frozen=True, slots=True)
class Program:
    program: bytes
    slot: bytes
    partition: bytes
    cohorts: tuple[Cohort, ...]
    scope_revision: int
    invocation: str
    law: str
    commitment: str
    recipient: bytes
    plan: str
    versions: str
    family: str


@dataclass(frozen=True, slots=True, repr=False)
class Spend:
    raw: bytes
    approvals: tuple[bytes, bytes]


@dataclass(frozen=True, slots=True)
class Release:
    publication: str
    versions: str
    payload: str
    policy: str
    closure: str
    partition: str
    anchor: str


def request_confirmation() -> None:
    """Unavailable even with a signed fixture receipt or valid exploratory proof."""
    raise Refusal("AUTHORIZATION_REQUIRED")


def no_fault(point: str) -> None:
    """No interruption."""


class FixtureDomain:
    """Trusted host only. Synthetic callbacks have no mounting or transfer implementation."""

    def __init__(
        self,
        store: Store,
        port: BoundStore,
        witness: Witness,
        hook: Callable[[str], None] = no_fault,
    ):
        policy = store.authority
        if not isinstance(policy, Port):
            raise Refusal("FORBIDDEN")
        require(
            store.codec is policy.trust.codec
            and store.database.parent == policy.root
            and store.codec.context.workspace_mode == "public_only",
            "WRONG_DOMAIN",
        )
        self.policy = policy
        self.codec = store.codec
        self.actor = policy.principal.actor
        self.journal = Journal(port, self.codec, witness, self.actor, self._verify_prefix)
        self.port = port
        self.store = store
        self.witness = witness
        self.domain = self.journal.domain
        self.lock = policy.root / "authority.fixture.lock"
        self.hook = hook

    @classmethod
    def bind(cls, store: Store, witness: Witness) -> Self:
        if not isinstance(store, BoundStore):
            raise Refusal("UNKNOWN_VERSION")
        return cls(store, store, witness)

    def _verify_prefix(self, retained: Prefix) -> Prefix:
        return Store.open(self.policy.root, self.codec, self.policy, retained=retained).prefix()

    def _current(self, operation: str, key: str) -> None:
        require(self.policy.decision(self.actor, operation, key) is True, "ACCESS_FENCED")

    def _read(self) -> tuple[Floor, Fields]:
        floor, state = self.journal.load()
        require(self.port.prefix() == self.store.prefix(), "UNKNOWN_HISTORY")
        require(not state["quarantined"], "UNKNOWN_HISTORY")
        return floor, state

    def _check(self, floor: Floor, state: Fields) -> None:
        live = self.store.prefix()
        require(
            self.witness.retained(self.domain) == floor
            and protected(live) == protected(floor.prefix),
            "UNKNOWN_HISTORY",
        )
        if "request" in state:
            request = self._record(state["request"].encode(), "WitnessAppend").payload
            require(
                request["exposure_registry_digest"] == live.exposure
                and request["execution_root_digest"] == live.execution
                and request["event_history_digest"] == live.event
                and request["expected_previous_digest"] == live.witness
                and request["domain_sequence"] == live.ordinal + 1,
                "UNKNOWN_HISTORY",
            )
        if self.witness.head(self.domain) != (state["ordinal"], state["chain"][-1]):
            self._quarantine(floor, state)

    def _quarantine(self, floor: Floor, state: Fields) -> None:
        state["quarantined"] = True
        self.journal.save(floor, state)
        raise Refusal("PREFIX_DIVERGENCE")

    def _record(self, raw: bytes, name: str) -> Record:
        rec = self.codec.decode(raw)
        require(rec.name == name, "WRONG_DOMAIN")
        return rec

    def _freeze(self, program: Program, prefix: Prefix) -> Fields:
        decision = self._record(program.program, "DecisionProgram")
        slot = self._record(program.slot, "TestingSlot")
        partition = self._record(program.partition, "Partition")
        recipient = self._record(program.recipient, "Recipient")
        d, s, p, a = decision.payload, slot.payload, partition.payload, recipient.payload
        registry = Registry(self.codec, program.cohorts)
        registry.partition(p["id"])
        require(
            p["source"] == "software_fixture"
            and p["prior_use"] == "known"
            and a["domain_id"] == self.domain
            and a["purpose"] == "confirmation"
            and a["principal_id"] != self.actor
            and d["identity_domain"] == self.domain
            and d["ordered_slots"] == [s["id"]]
            and d["exposure_prefix"] == prefix.exposure
            and s["state"] == "available"
            and s["program_id"] == d["id"]
            and s["ordinal"] == 1
            and s["permitted_partition"] == partition.digest
            and 0 < s["allocation_ppb"] <= d["total_alpha_ppb"]
            and type(program.scope_revision) is int
            and program.scope_revision > 0,
            "SCOPE_FENCED",
        )
        return dict(
            program=decision.digest,
            slot=slot.digest,
            slot_id=s["id"],
            partition=p["id"],
            cohorts=[item.wire() for item in registry.cohorts],
            revision=program.scope_revision,
            invocation=digest_key(program.invocation),
            law=digest_key(program.law),
            commitment=digest_key(program.commitment),
            recipient=recipient.digest,
            plan=digest_key(program.plan),
            versions=digest_key(program.versions),
            family=digest_key(program.family),
        )

    def initialize(self, program: Program) -> None:
        with file_lock(self.lock):
            prefix = self.store.prefix()
            require(
                prefix.exposure == genesis(self.codec).exposure
                and self.witness.retained(self.domain) is None
                and self.port.prefix() == prefix
                and self.witness.head(self.domain) == (prefix.ordinal, prefix.witness),
                "UNKNOWN_HISTORY",
            )
            frozen = self._freeze(program, prefix)
            self._current("fixture_register", sha256(canonical(frozen)).hexdigest())
            state = dict(
                schema="authority.fixture/1",
                domain=self.domain,
                actor=self.actor,
                context=asdict(self.codec.context),
                clinical_release_allowed=False,
                frozen=frozen,
                ordinal=prefix.ordinal,
                chain=[prefix.witness],
                phase="AVAILABLE",
                fenced=False,
                quarantined=False,
                grants=[],
                disclosed=False,
            )
            self.journal.save(None, state, initial=prefix)

    def _admit(self, state: Fields, spend: Spend) -> Record:
        frozen = state["frozen"]
        intent = self._record(spend.raw, "SpendIntent")
        body = intent.payload
        require(
            body["slot_id"] == frozen["slot_id"]
            and body["partition_id"] == frozen["partition"]
            and body["recipient"] == frozen["recipient"]
            and body["plan"] == frozen["plan"]
            and body["dependency_versions"] == frozen["versions"]
            and body["family"] == frozen["family"]
            and not state["fenced"]
            and not state["disclosed"],
            "SCOPE_FENCED",
        )
        self.policy.trust.approvals(
            intent, spend.approvals, frozen["revision"], state["chain"], self.policy.clock()
        )
        self._current("fixture_spend", intent.digest)
        return intent

    def _reserve(self, floor: Floor, state: Fields, spend: Spend) -> Floor:
        self._check(floor, state)
        intent = self._admit(state, spend)
        prefix = self.store.prefix()
        frozen = state["frozen"]
        budget = self.codec.make(
            "BudgetRoot",
            dict(programs=[frozen["program"]], slots=[frozen["slot"]], intents=[intent.digest]),
        )
        request = self.codec.make(
            "WitnessAppend",
            dict(
                intent_id=intent.payload["id"],
                expected_previous_digest=prefix.witness,
                domain_sequence=prefix.ordinal + 1,
                event_history_digest=prefix.event,
                execution_root_digest=prefix.execution,
                exposure_registry_digest=prefix.exposure,
                decision_budget_digest=budget.digest,
                intent_digest=intent.digest,
            ),
        )
        state.update(
            phase="DURABLE_INTENT",
            slot="reserved",
            partition="RESERVED",
            intent=intent.raw.decode(),
            approvals=[raw.decode() for raw in spend.approvals],
            request=request.raw.decode(),
        )
        return self._step(floor, state, "DURABLE_INTENT")

    def _step(self, floor: Floor, state: Fields, phase: str) -> Floor:
        state["phase"] = phase
        result = self.journal.save(floor, state)
        self.hook(phase)
        return result

    def _reconcile(self, floor: Floor, state: Fields, spend: Spend) -> Floor:
        request = self._record(state["request"].encode(), "WitnessAppend")
        key = request.payload["intent_id"]
        raw = self.witness.lookup(self.domain, key)
        if raw is None:
            self._check(floor, state)
            self._admit(state, spend)
            live = self.store.prefix()
            require(
                request.payload["event_history_digest"] == live.event
                and request.payload["execution_root_digest"] == live.execution,
                "STALE_REVISION",
            )
            raw = self.witness.append(self.domain, request.raw)
            self.hook("APPENDED")
        try:
            signed = receipt(self.policy.trust, request, raw, self.policy.clock())
            require(
                self.witness.head(self.domain) == (state["ordinal"] + 1, signed.digest),
                "PREFIX_DIVERGENCE",
            )
        except Refusal:
            self._quarantine(floor, state)
            raise
        state["ordinal"] += 1
        state["chain"].append(signed.digest)
        state["receipt"] = signed.raw.decode()
        return self._step(floor, state, "WITNESS_CONFIRMED")

    def charge(self, spend: Spend) -> None:
        with file_lock(self.lock):
            floor, state = self._read()
            if state["phase"] == "AVAILABLE":
                floor = self._reserve(floor, state, spend)
            require(
                state["intent"].encode() == spend.raw
                and [v.encode() for v in state["approvals"]] == list(spend.approvals),
                "KEY_CONFLICT",
            )
            if state["phase"] == "DURABLE_INTENT":
                floor = self._step(floor, state, "WITNESS_PENDING")
            if state["phase"] == "WITNESS_PENDING":
                floor = self._reconcile(floor, state, spend)
            self._check(floor, state)
            if state["phase"] == "WITNESS_CONFIRMED":
                state.update(slot="spent", partition="CONSUMED")
                self._step(floor, state, "LOCAL_COMMIT")

    def fence(self) -> None:
        with file_lock(self.lock):
            floor, state = self._read()
            if state["fenced"]:
                return
            state["fenced"] = True
            self.journal.save(floor, state)

    def verify_fixture(
        self,
        spend: Spend,
        invocation: str,
        opening: bytes,
        value: bytes,
        verifier: Callable[[str, bytes], bool],
    ) -> None:
        with file_lock(self.lock):
            floor, state = self._read()
            frozen = state["frozen"]
            require(
                state["phase"] in ("LOCAL_COMMIT", "ACCESS_AUTHORIZED")
                and invocation == frozen["invocation"]
                and state["intent"].encode() == spend.raw,
                "ACCESS_FENCED",
            )
            self._check(floor, state)
            intent = self._admit(state, spend)
            receipt(
                self.policy.trust,
                self._record(state["request"].encode(), "WitnessAppend"),
                state["receipt"].encode(),
                self.policy.clock(),
            )
            self._current("fixture_access", invocation)
            if state["phase"] == "LOCAL_COMMIT":
                floor = self._step(floor, state, "ACCESS_AUTHORIZED")
            floor = self._step(floor, state, "ACCESS_CONSUMED")
            self._check(floor, state)
            check_opening(
                self.codec,
                frozen["commitment"],
                opening,
                intent.payload["id"],
                frozen["partition"],
                frozen["law"],
                value,
            )
            self._check(floor, state)
            with self.store.observation_boundary():
                require(
                    protected(self.store.prefix()) == protected(floor.prefix), "UNKNOWN_HISTORY"
                )
                self._admit(state, spend)
                receipt(
                    self.policy.trust,
                    self._record(state["request"].encode(), "WitnessAppend"),
                    state["receipt"].encode(),
                    self.policy.clock(),
                )
                self._current("fixture_access", invocation)
                self.policy.trust.handoff(
                    self.policy.clock, (*spend.approvals, state["receipt"].encode())
                )
                require(verifier(frozen["law"], value) is True, "VERIFICATION_REQUIRED")

    def deliver_fixture(
        self,
        principal: Principal,
        release: Release,
        delivery: Delivery,
        content: bytes,
        sink: Callable[[bytes], None],
    ) -> None:
        require(local(principal, self.domain, "public_only", "console"), "FORBIDDEN")
        with file_lock(self.lock):
            floor, state = self._read()
            self._check(floor, state)
            require(
                state["phase"] == "AVAILABLE"
                and not state["fenced"]
                and floor.prefix.ordinal > 0
                and release.anchor == floor.prefix.witness
                and release.partition == state["frozen"]["partition"],
                "ANCHOR_REQUIRED",
            )
            anchor = verify_output(
                self.codec,
                delivery.records,
                release.anchor,
                release.publication,
                release.versions,
                release.payload,
                release.closure,
                release.partition,
            )
            fact = self._record(delivery.exposure, "Exposure")
            e = fact.payload
            require(
                e["information_closure"] == release.closure
                and e["partition_ids"] == [release.partition],
                "FORBIDDEN",
            )
            key = sha256(canonical(asdict(release))).hexdigest()
            require(state.get("release", key) == key, "KEY_CONFLICT")

            require(type(content) is bytes, "INPUT_MISMATCH")
            content_digest = sha256(content).hexdigest()

            def check() -> str:
                grant, obj = delivery.check(
                    self.policy.trust,
                    principal.actor,
                    release.publication,
                    release.versions,
                    self.policy.clock(),
                )
                require(
                    grant.payload["policy"] == release.policy
                    and obj.digest == release.payload
                    and len(content) == obj.payload["byte_length"]
                    and content_digest == obj.payload["content_sha256"],
                    "INPUT_MISMATCH",
                )
                require(
                    self.policy.trust.verify(
                        delivery.signature, "Attestation", "coordinator", self.policy.clock()
                    ).payload["actor_id"]
                    == self.actor,
                    "FORBIDDEN",
                )
                self._current("fixture_release", key)
                self._current("fixture_grant", grant.digest)
                self.policy.trust.verify(
                    anchor.raw, "WitnessReceipt", "witness", self.policy.clock()
                )
                return grant.digest

            grant = check()
            require(
                grant not in state["grants"] and fact.digest not in state["grants"], "KEY_CONFLICT"
            )
            require(
                len(state["grants"]) < 1024 and len(canonical(state)) < 380 * 1024, "SCOPE_FENCED"
            )
            before = self.store.prefix()
            self.store.observe(self.actor, delivery.exposure, delivery.records, delivery.event_id)
            require(self.store.prefix().exposure != before.exposure, "KEY_CONFLICT")
            state["grants"].extend([grant, fact.digest])
            state.update(disclosed=True, release=key)
            floor = self.journal.save(floor, state, disclosure=fact)
            self.hook("POTENTIAL")
            self._check(floor, state)
            require(self.witness.retained(self.domain) == floor, "UNKNOWN_HISTORY")
            self._check(floor, state)
            with self.store.observation_boundary():
                require(
                    protected(self.store.prefix()) == protected(floor.prefix), "UNKNOWN_HISTORY"
                )
                check()
                self.policy.trust.handoff(
                    self.policy.clock,
                    (delivery.signature, anchor.raw),
                    grant=delivery.grant,
                    policy=delivery.policy,
                )
                sink(content)
