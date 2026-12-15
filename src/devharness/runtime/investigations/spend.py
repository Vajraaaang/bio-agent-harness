"""Serialized, irreversible fixture reservation, signed witness lookup and local debit."""

from devharness.bio.estimands.design.blind import checked
from devharness.custody.v3.authority.witness import receipt
from devharness.custody.v3.codec import Fields, Record, Refusal, canonical, require

from .approval import Approval, Trial, active, current_pair
from .history import History, Snapshot, digest


class Spending:
    def __init__(self, history: History):
        self.history = history
        self.codec = history.codec
        self.approval = Approval(history)

    def budget(self, snap: Snapshot, pending: Record | None = None) -> Record:
        h = self.history
        settled = {row["slot"]: row["intent"] for row in snap.state["charges"]}
        slots = []
        intents = list(settled.values())
        if pending:
            intents.append(pending.digest)
        for record in h.registration.slots:
            body = record.payload
            key = body["id"]
            if key in snap.state["closed"]:
                body["state"] = "closed"
            elif key in settled:
                body["state"] = "spent"
            elif pending and key == pending.payload["slot_id"]:
                body["state"] = "reserved"
            slots.append(self.codec.make("TestingSlot", body).digest)
        return self.codec.make(
            "BudgetRoot",
            dict(
                programs=[h.registration.decision.digest],
                slots=sorted(slots),
                intents=sorted(intents),
            ),
        )

    def reserve(self, snap: Snapshot, trial: Trial, key: str, state: Fields) -> None:
        h = self.history
        h.online(snap)
        case = self.approval.current(snap, trial, key)
        permission = self.approval.live(snap, case)
        intent = self.approval.intent(case, current_pair(state))
        prior = snap.state["charges"]
        require(
            len(prior) == len(snap.state["closed"])
            and all(
                c["slot"] != state["slot"]
                and c["id"] != state["id"]
                and c["partition"] != state["partition"]
                for c in prior
            ),
            "SPEND_CONFLICT",
        )
        cut = permission.cut
        request = self.codec.make(
            "WitnessAppend",
            dict(
                intent_id=state["id"],
                expected_previous_digest=snap.state["chain"][-1],
                domain_sequence=snap.state["ordinal"] + 1,
                event_history_digest=cut.event,
                execution_root_digest=cut.execution,
                exposure_registry_digest=cut.exposure,
                decision_budget_digest=self.budget(snap, intent).digest,
                intent_digest=intent.digest,
            ),
        )
        state.update(
            phase="DURABLE_INTENT",
            slot_state="reserved",
            partition_state="RESERVED",
            intent=intent.raw.decode(),
            request=request.raw.decode(),
        )
        h.allow("reserve", intent.digest)
        require(len(canonical(snap.state)) <= 300 * 1024, "RESOURCE_LIMIT")
        h.save(snap, "DURABLE_INTENT", cut=cut, guard=permission.guard)

    def reconcile(self, snap: Snapshot, trial: Trial, key: str, state: Fields) -> None:
        h = self.history
        request = checked(self.codec, "WitnessAppend", state["request"].encode())
        # No eligibility gate can suppress lookup of an already accepted intent.
        raw = h.witness.lookup(h.domain, state["id"])
        if raw is None:
            h.online(snap)
            case = self.approval.current(snap, trial, key)
            permission = self.approval.live(snap, case)
            h.allow("append", request.digest)
            require(permission.cut == h.store.prefix(), "STALE_REVISION")
            permission.guard()
            raw = h.witness.append(h.domain, request.raw)
            h.hook("APPENDED")
        try:
            signed = receipt(h.port.trust, request, raw, h.port.clock())
            require(
                h.witness.head(h.domain) == (snap.state["ordinal"] + 1, signed.digest),
                "PREFIX_DIVERGENCE",
            )
        except Refusal:
            snap.state["quarantined"] = True
            h.save(snap, "QUARANTINED")
            raise
        snap.state["ordinal"] += 1
        snap.state["chain"].append(signed.digest)
        state.update(receipt=signed.raw.decode(), phase="WITNESS_CONFIRMED")
        h.save(snap, "WITNESS_CONFIRMED")

    def charge(self, trial: Trial, key: str) -> None:
        """Idempotent accounting only. An existing debit never issues a permission."""
        h = self.history
        with h.command("account", key) as snap:
            if any(c["plan"] == key for c in snap.state["charges"]):
                return
            state = active(snap, key)
            if state["phase"] == "AUTHORIZED":
                self.reserve(snap, trial, key, state)
            if state["phase"] == "DURABLE_INTENT":
                h.online(snap)
                case = self.approval.current(snap, trial, key)
                permission = self.approval.live(snap, case)
                state["phase"] = "WITNESS_PENDING"
                h.save(snap, "WITNESS_PENDING", cut=permission.cut, guard=permission.guard)
            if state["phase"] == "WITNESS_PENDING":
                self.reconcile(snap, trial, key, state)
            require(state["phase"] == "WITNESS_CONFIRMED", "AUTHORIZATION_REQUIRED")
            h.online(snap)
            intent = checked(self.codec, "SpendIntent", state["intent"].encode())
            signed = checked(self.codec, "WitnessReceipt", state["receipt"].encode())
            commit = self.codec.make(
                "LocalCommit",
                dict(intent=intent.digest, receipt=signed.digest, sequence=snap.state["ordinal"]),
            )
            snap.state["charges"].append(
                dict(
                    id=state["id"],
                    plan=key,
                    slot=state["slot"],
                    partition=state["partition"],
                    versions=state["versions"],
                    allocation=state["allocation"],
                    intent=intent.digest,
                    commit=commit.digest,
                    observations=len(snap.state["observations"]),
                )
            )
            state.update(
                phase="LOCAL_COMMIT",
                commit=commit.raw.decode(),
                slot_state="spent",
                partition_state="CONSUMED",
            )
            h.save(snap, "LOCAL_COMMIT")

    def fence(self, key: str, reason: str) -> None:
        """No access after cancellation, correction or a material deviation, even on recovery."""
        h = self.history
        with h.command("fence", key) as snap:
            require(reason in ("cancelled", "superseded", "failed", "abstained"))
            state = active(snap, key)
            if state["fence"] is None:
                state["fence"] = reason
                snap.state["stopped"] = True
                h.save(snap, "FENCED")

    def disjoint(self, snap: Snapshot, anchor: Record) -> str:
        """Reject local collisions even before the independent proof of semantic disjointness."""
        s = snap.state
        state = s["active"]
        ids = {c["id"] for c in s["charges"]}
        versions = {c["versions"] for c in s["charges"]}
        publications = set(s.get("publications", []))
        if state is not None:
            require(
                state["phase"]
                in (
                    "AUTHORIZED",
                    "AWAITING_APPROVAL",
                    "LOCAL_COMMIT",
                    "ACCESS_AUTHORIZED",
                    "ACCESS_CONSUMED",
                )
                and state["fence"] is None,
                "SCOPE_FENCED",
            )
            ids.add(state["id"])
            versions.add(state["versions"])
            publications.update(
                self.codec.decode(w["publication"].encode()).digest for w in state["winners"]
            )
        require(
            anchor.payload["id"] not in ids
            and anchor.payload["dependency_versions"] not in versions
            and anchor.payload["publication"] not in publications,
            "SCOPE_FENCED",
        )
        return digest(
            [state["plan"] if state else None, sorted(ids), sorted(versions), sorted(publications)]
        )

    def unrelated(self, anchor: bytes, append: bytes) -> None:
        """Adopt one authenticated external fixture anchor under an explicit disjointness check."""
        h = self.history
        item = checked(self.codec, "AnchorIntent", anchor)
        request = checked(self.codec, "WitnessAppend", append)
        with h.command("unrelated_anchor", request.digest) as snap:
            s = snap.state
            for entry in s["extensions"]:
                if self.codec.decode(entry["anchor"].encode()).payload["id"] == item.payload["id"]:
                    require(
                        entry["anchor"].encode() == anchor and entry["append"].encode() == append,
                        "KEY_CONFLICT",
                    )
                    h.online(snap)
                    return
            scope = self.disjoint(snap, item)
            cut = h.store.prefix()
            h.ancestors(snap)
            prefix = snap.floor.prefix
            require(
                request.payload
                == dict(
                    intent_id=item.payload["id"],
                    intent_digest=item.digest,
                    domain_sequence=s["ordinal"] + 1,
                    expected_previous_digest=s["chain"][-1],
                    decision_budget_digest=self.budget(snap).digest,
                    event_history_digest=prefix.event,
                    execution_root_digest=prefix.execution,
                    exposure_registry_digest=prefix.exposure,
                ),
                "PREFIX_DIVERGENCE",
            )
            raw = h.witness.lookup(h.domain, item.payload["id"])
            if raw is None:
                raise Refusal("WITNESS_UNCERTAIN")
            require(checked(self.codec, "WitnessReceipt", raw).raw == raw, "PREFIX_DIVERGENCE")
            extension = dict(
                scope=scope, anchor=anchor.decode(), append=append.decode(), receipt=raw.decode()
            )
            signed = h.extension(s, extension)
            s["ordinal"] += 1
            s["chain"].append(signed.digest)
            require(h.witness.head(h.domain) == (s["ordinal"], signed.digest), "PREFIX_DIVERGENCE")
            s["extensions"].append(extension)
            require(
                len(s["extensions"]) <= 64 and len(canonical(s)) <= 320 * 1024, "RESOURCE_LIMIT"
            )
            h.save(snap, "UNRELATED_ANCHOR", cut=cut)
