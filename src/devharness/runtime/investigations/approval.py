"""Host-only registration, T02 review checks and current, dual fixture consent."""

from collections.abc import Callable
from dataclasses import dataclass
from hashlib import sha256

from devharness.bio.estimands.design.blind import BlindSource, Preflight, checked, compile_blind
from devharness.bio.estimands.evidence import distinct
from devharness.custody.v3.checkpoints.model import Admit, Entry
from devharness.custody.v3.codec import Fields, Record, Refusal, require
from devharness.custody.v3.domain import ELIGIBILITY
from devharness.custody.v3.ledger import Prefix
from devharness.runtime.eligibility.service import Use, encode
from devharness.runtime.workflows.template import plus

from .history import History, Snapshot, digest
from .template import Frozen, Image, Scope, build

type Pair = tuple[bytes, bytes]


@dataclass(frozen=True, slots=True)
class Trial:
    request: bytes
    source: BlindSource
    scope: Scope
    image: Image


@dataclass(frozen=True, slots=True)
class Validated:
    frozen: Frozen
    pre: Preflight
    trial: Trial


@dataclass(frozen=True, slots=True)
class Permission:
    cut: Prefix
    proof: Record
    validate: Callable[[Record | None], bool]

    def guard(self) -> bool:
        return self.validate(None)


def active(snap: Snapshot, key: str) -> Fields:
    state: Fields | None = snap.state["active"]
    if state is None or state["plan"] != key:
        raise Refusal("PLAN_REQUIRED")
    return state


def current_pair(state: Fields) -> Pair:
    require(len(state["approvals"]) == 2, "DUAL_APPROVAL_REQUIRED")
    first, second = state["approvals"]
    return first.encode(), second.encode()


class Approval:
    def __init__(self, history: History):
        self.history = history
        self.codec = history.codec

    def validate(self, snap: Snapshot, trial: Trial) -> Validated:
        """Recompile every signer-visible byte using only current blind inputs."""
        h = self.history
        scores, exposed, selection = h.choice(snap)
        scope = trial.scope
        distinct(
            [
                h.actor,
                h.program.curator,
                scope.operator,
                scope.worker,
                scope.verifier,
                scope.author,
                scope.reviewer,
            ],
            "ROLE_CONFLICT",
        )
        for identity in (scope.worker, scope.verifier):
            self.codec.validate("I", identity)
        pre = compile_blind(self.codec, trial.source, trial.request)
        h.program.selected(self.codec, tuple(snap.state["closed"]), scores, exposed, pre)
        require(
            all(
                p.actor not in (scope.worker, scope.verifier, scope.operator)
                for p in h.port.trust.pins.values()
            ),
            "ROLE_CONFLICT",
        )
        require(
            pre.snapshot.enrollment.profile.implementation == h.program.algorithm,
            "INVALID_PROCEDURE",
        )
        frozen = build(
            self.codec,
            scope,
            trial.image,
            pre,
            h.registration,
            snap.floor.prefix.exposure,
            selection,
        )
        h.allow("blind_scope", frozen.plan.digest)
        # A host premise for these disposable controls, never a qualification verdict.
        h.allow(
            "fixture_premises",
            digest(
                [
                    frozen.plan.digest,
                    frozen.family.digest,
                    pre.digest,
                    scope.premise,
                    checked(h.codec, "ValidityArgument", pre.snapshot.validity).digest,
                    h.registration.subject,
                    selection,
                ]
            ),
        )
        return Validated(frozen, pre, trial)

    def propose(self, trial: Trial) -> Frozen:
        h = self.history
        with h.command("propose", sha256(trial.request).hexdigest()) as snap:
            h.online(snap)
            require(snap.state["active"] is None, "SCOPE_FENCED")
            return self.validate(snap, trial).frozen

    def check_roots(self, frozen: Frozen) -> None:
        h = self.history
        for _, _, raw in h.store.domain_history(ELIGIBILITY):
            admission = Entry.model_validate_json(raw).command.operation
            if isinstance(admission, Admit) and admission.branch == frozen.branch.digest:
                require(
                    admission.admission == frozen.admission.digest
                    and sorted(a.key for a in admission.roots)
                    == frozen.admission.payload["artifacts"]
                    and all(
                        a.node is None and not a.parents and a.kind == "artifact"
                        for a in admission.roots
                    ),
                    "CHECKPOINT_INELIGIBLE",
                )
                return
        raise Refusal("CHECKPOINT_INELIGIBLE")

    def freeze(self, trial: Trial, proposed: Frozen) -> None:
        h = self.history
        key = proposed.plan.digest
        with h.command("freeze", key) as snap:
            h.online(snap)
            require(snap.state["active"] is None, "SCOPE_FENCED")
            case = self.validate(snap, trial)
            require(case.frozen == proposed, "SNAPSHOT_MISMATCH")
            self.check_roots(proposed)
            principal = self.codec.make(
                "Principal", dict(id=h.actor, role="coordinator", domain_id=h.domain)
            )
            pending = self.codec.make(
                "Authorization",
                dict(
                    approvals=[],
                    principal=principal.digest,
                    policy=proposed.plan.payload["approval_policy"],
                    witness=snap.state["chain"][-1],
                    dependency_versions=proposed.plan.payload["dependency_versions"],
                ),
            )
            permission = self.permission(case, pending.digest)
            e = case.pre.snapshot.enrollment
            require(all(c["id"] != e.intent for c in snap.state["charges"]), "INTENT_CONFLICT")
            snap.state["active"] = dict(
                plan=key,
                family=proposed.family.digest,
                versions=proposed.plan.payload["dependency_versions"],
                freeze=case.pre.digest,
                scope=trial.scope.revision,
                slot=e.slot_id,
                partition=e.partition,
                id=e.intent,
                allocation=e.allocation_ppb,
                knowledge=snap.floor.prefix.exposure,
                witness=snap.state["chain"][-1],
                approvals=[],
                authorization=None,
                phase="AWAITING_APPROVAL",
                fence=None,
                attempts=[],
                winners=[],
                proof=permission.proof.raw.decode(),
            )
            h.save(snap, "AWAITING_APPROVAL", cut=permission.cut, guard=permission.guard)

    def current(self, snap: Snapshot, trial: Trial, key: str) -> Validated:
        state = active(snap, key)
        require(
            state["fence"] is None and state["knowledge"] == snap.floor.prefix.exposure,
            "SCOPE_FENCED",
        )
        case = self.validate(snap, trial)
        require(
            case.frozen.plan.digest == key
            and case.pre.digest == state["freeze"]
            and case.frozen.family.digest == state["family"],
            "SNAPSHOT_MISMATCH",
        )
        return case

    def permission(
        self,
        case: Validated,
        authorization: str,
        extra: tuple[str, ...] = (),
        signatures: tuple[bytes, ...] = (),
    ) -> Permission:
        """T02 permits review of blind fixture metadata only. Never ask for protected use."""
        h = self.history
        c = h.coordinator
        scope = case.trial.scope
        frozen = case.frozen
        cut = h.store.prefix()
        keys = tuple(r.artifact for r in frozen.roots) + extra
        requests = tuple(
            Use(
                principal=h.actor,
                artifact=k,
                target_branch=frozen.branch.digest,
                intended_purpose="review",
                dependency_revision=scope.versions,
                authorization_context=authorization,
            )
            for k in keys
        )
        decisions = c.can_use_batch(requests)
        policy = c.policy
        require(policy is not None, "AUTHORIZATION_REQUIRED")
        subjects = []
        principal = self.codec.make(
            "Principal", dict(id=h.actor, role="coordinator", domain_id=h.domain)
        )
        uses = []
        vector = frozen.plan.payload["dependency_versions"]
        for req, decision in zip(requests, decisions, strict=True):
            if not decision.eligible:
                raise Refusal(decision.reasons[0])
            require(
                decision.dependency_versions == vector
                and decision.evaluated_at_sequence == cut.sequence,
                "SCOPE_CHANGED",
            )
            asset = c.inspect(h.actor, req.target_branch, req.artifact)
            require(
                asset.key == req.artifact and asset.kind == "artifact" and asset.node is None,
                "INPUT_MISMATCH",
            )
            subjects.append((req, asset))
            uses.append(
                self.codec.make(
                    "CanUse",
                    dict(
                        principal=principal.digest,
                        artifact=req.artifact,
                        target_branch=req.target_branch,
                        intended_purpose="review",
                        dependency_revision=vector,
                        authorization_context=authorization,
                    ),
                ).digest
            )
        # Inputs of the current step are the two roots or the ordered winners, respectively.
        n = len(extra) or len(keys)
        proof = self.codec.make(
            "EligibilityProof",
            dict(
                requests=uses[-n:],
                decisions=[d.wire(self.codec).digest for d in decisions[-n:]],
                event_prefix=cut.event,
            ),
        )
        require(cut == h.store.prefix(), "STALE_REVISION")

        def guard(attempt: Record | None) -> bool:
            h.allow("current", frozen.plan.digest)
            require(c.policy is policy and policy is not None, "SCOPE_FENCED")
            assert policy is not None
            for req, asset in subjects:
                require(
                    policy.authority(h.actor, "use", encode(req)) is True
                    and policy.science(req, asset) is True,
                    "ACCESS_FENCED",
                )
            if signatures:

                def clock() -> str:
                    now = h.port.clock()
                    if attempt is not None:
                        require(
                            attempt.payload["started_at"]
                            <= now
                            < attempt.payload["lease_expires_at"],
                            "STALE_LEASE",
                        )
                    return now

                h.port.trust.handoff(clock, signatures)
            return True

        return Permission(cut, proof, guard)

    def intent(self, case: Validated, pair: Pair) -> Record:
        e = case.pre.snapshot.enrollment
        plan = case.frozen.plan
        recipient = self.codec.make(
            "Recipient",
            dict(
                principal_id=case.trial.scope.worker,
                domain_id=self.history.domain,
                purpose="confirmation",
            ),
        )
        return self.codec.make(
            "SpendIntent",
            dict(
                id=e.intent,
                plan=plan.digest,
                slot_id=e.slot_id,
                partition_id=e.partition,
                recipient=recipient.digest,
                purpose="confirmation",
                family=case.frozen.family.digest,
                dependency_versions=plan.payload["dependency_versions"],
                approvals=sorted(checked(self.codec, "Approval", a).digest for a in pair),
            ),
        )

    def verify(self, snap: Snapshot, case: Validated, pair: Pair) -> Record:
        """A renewal replaces consent only. The signed original spend remains byte-identical."""
        h = self.history
        plan = case.frozen.plan
        state = active(snap, plan.digest)
        scope = case.trial.scope
        require(type(pair) is tuple and len(pair) == 2, "DUAL_APPROVAL_REQUIRED")
        intent = self.intent(case, pair)
        start = snap.state["chain"].index(state["witness"])
        allowed = snap.state["chain"][start:]
        now = h.port.clock()
        h.port.trust.approvals(intent, pair, scope.revision, allowed, now)
        for raw, actor in zip(pair, (scope.author, scope.reviewer), strict=True):
            a = self.codec.decode(raw).payload
            require(
                a["actor_id"] == actor and a["expires_at"] <= plus(now, scope.valid_seconds),
                "AUTHORIZATION_REQUIRED",
            )
        principal = self.codec.make(
            "Principal", dict(id=h.actor, role="coordinator", domain_id=h.domain)
        )
        return self.codec.make(
            "Authorization",
            dict(
                approvals=intent.payload["approvals"],
                principal=principal.digest,
                policy=plan.payload["approval_policy"],
                witness=self.codec.decode(pair[0]).payload["witnessed_prefix"],
                dependency_versions=plan.payload["dependency_versions"],
            ),
        )

    def approve(self, trial: Trial, key: str, pair: Pair, *, replaces: str | None = None) -> str:
        h = self.history
        with h.command("approve", key) as snap:
            h.online(snap)
            case = self.current(snap, trial, key)
            state = active(snap, key)
            require(
                state["phase"]
                in (
                    "AWAITING_APPROVAL",
                    "AUTHORIZED",
                    "DURABLE_INTENT",
                    "WITNESS_PENDING",
                    "LOCAL_COMMIT",
                    "ACCESS_AUTHORIZED",
                    "ACCESS_CONSUMED",
                ),
                "INVALID_TRANSITION",
            )
            auth = self.verify(snap, case, pair)
            if state["authorization"] == auth.digest:
                self.permission(case, auth.digest, signatures=pair).guard()
                return auth.digest
            require(state["authorization"] == replaces, "STALE_REVISION")
            nonces = [self.codec.decode(a).payload["nonce"] for a in pair]
            require(not set(nonces).intersection(snap.state["used_nonces"]), "KEY_CONFLICT")
            require(len(snap.state["used_nonces"]) < 128, "RESOURCE_LIMIT")
            snap.state["used_nonces"].extend(nonces)
            state.update(approvals=[a.decode() for a in pair], authorization=auth.digest)
            if state["phase"] == "AWAITING_APPROVAL":
                state["phase"] = "AUTHORIZED"
            permission = self.permission(case, auth.digest, signatures=pair)
            h.save(
                snap,
                "AUTHORIZED" if replaces is None else "RENEWED",
                cut=permission.cut,
                guard=permission.guard,
            )
            return auth.digest

    def live(self, snap: Snapshot, case: Validated, extra: tuple[str, ...] = ()) -> Permission:
        state = active(snap, case.frozen.plan.digest)
        pair = current_pair(state)
        authorization = self.verify(snap, case, pair)
        require(state["authorization"] == authorization.digest, "AUTHORIZATION_REQUIRED")
        signatures: tuple[bytes, ...] = pair
        if "receipt" in state:
            signatures += (state["receipt"].encode(),)
        return self.permission(case, authorization.digest, extra, signatures)
