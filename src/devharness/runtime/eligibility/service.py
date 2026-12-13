"""Local, authenticated eligibility coordinator. No grants, disclosure or scientific promotion."""

from collections.abc import Callable
from dataclasses import dataclass
from threading import RLock
from typing import Literal, Protocol, Self

from devharness.custody.v3.checkpoints.graph import State, digest
from devharness.custody.v3.checkpoints.model import (
    Admit,
    Apply,
    Asset,
    Command,
    Cut,
    Digest,
    Entry,
    Extend,
    Fork,
    Impact,
    Label,
    Message,
    Operation,
    Preview,
    Version,
)
from devharness.custody.v3.codec import Codec, Record, Refusal, canonical, require
from devharness.custody.v3.domain import ELIGIBILITY
from devharness.custody.v3.graph import Publication
from devharness.custody.v3.store import Store


class Use(Message):
    principal: Label
    artifact: Label
    target_branch: Digest
    intended_purpose: Literal[
        "exploration",
        "review",
        "display",
        "export",
        "training",
        "publication",
        "benchmark",
        "confirmation",
        "historical",
        "inspection",
    ]
    dependency_revision: tuple[Version, ...]
    authorization_context: Digest


class Policy(Protocol):
    def authority(self, actor: str, action: str, subject: bytes) -> bool:
        """Authenticate the exact command, approval, rights, identity and reviewed impact."""
        ...

    def science(self, request: Use, asset: Asset) -> bool:
        """Verify provenance, receipt, applicability, exposure, partitions and measurement."""
        ...


@dataclass(frozen=True, slots=True)
class Decision:
    eligible: bool
    reasons: tuple[str, ...]
    dependency_versions: str
    applicable_evidence_ceiling: Literal["none", "L1"]
    required_actions: tuple[str, ...]
    evaluated_at_sequence: int
    revision: int

    def wire(self, codec: Codec) -> Record:
        """Revision is a local CAS cursor, separate from the T00 event sequence."""
        return codec.make(
            "EligibilityDecision",
            dict(
                eligible=self.eligible,
                reasons=list(self.reasons),
                dependency_versions=self.dependency_versions,
                applicable_evidence_ceiling=self.applicable_evidence_ceiling,
                required_actions=list(self.required_actions),
                evaluated_at_sequence=self.evaluated_at_sequence,
            ),
        )


def encode(value: Message) -> bytes:
    return canonical(value.model_dump(mode="json"))


class Coordinator:
    def __init__(self, store: Store, policy: Policy | None = None):
        self.store = store
        self.policy = policy
        self._lock = RLock()
        self._state = State(digest(store.codec.context.privacy_domain_id.encode()))
        self._refresh()
        store.eligibility = self

    @classmethod
    def create(cls, store: Store, policy: Policy | None = None) -> Self:
        require(store.domain_read(ELIGIBILITY) == (0, None), "DUPLICATE_ID")
        return cls(store, policy)

    def _refresh(self) -> State:
        state = self._state
        for seq, who, raw in self.store.domain_history(ELIGIBILITY, state.revision):
            state.replay(seq, who, raw)
        seq, latest = self.store.domain_read(ELIGIBILITY)
        require(
            seq == state.revision and (latest is None or digest(latest) == state.head),
            "UNKNOWN_HISTORY",
        )
        return state

    @property
    def revision(self) -> int:
        with self._lock:
            return self._refresh().revision

    def _allowed(self, actor: str, action: str, subject: bytes) -> bool:
        return self.policy is not None and self.policy.authority(actor, action, subject) is True

    def inspect(self, actor: str, branch: str, name: str) -> Asset:
        subject = canonical([branch, name])
        require(self._allowed(actor, "inspect_history", subject), "FORBIDDEN")
        with self._lock:
            state = self._refresh()
            key = state.resolve(name)
            require(key in state.branches.get(branch, set()), "REFERENCE_MISSING")
            return state.assets[key]

    def _versions(self, versions: tuple[Version, ...]) -> str:
        fields = dict(
            domain_id=self.store.codec.context.privacy_domain_id,
            entries=[v.model_dump() for v in versions],
        )
        return self.store.codec.make("DependencyVersions", fields).digest

    def _resolve(self, state: State, request: Use) -> tuple[Asset, ...]:
        require(self._allowed(request.principal, "use", encode(request)), "AUTHORIZATION_REQUIRED")
        require(
            request.intended_purpose not in ("historical", "inspection", "confirmation"),
            "SCOPE_UNSUPPORTED",
        )
        require(not state.barriers, "SCOPE_FENCED")
        branch = request.target_branch
        require(branch in state.branches and branch not in state.retired, "SOURCE_INELIGIBLE")
        key = state.resolve(request.artifact)
        closure = state.ancestors({key})
        require(closure <= state.branches[branch], "INPUT_UNAVAILABLE")
        require(not closure & state.stale, "STALE_REVISION")
        assets = tuple(state.assets[k] for k in sorted(closure))
        return assets

    def _batch(
        self, state: State, requests: tuple[Use, ...]
    ) -> list[tuple[Use, tuple[Asset, ...]]]:
        require(requests, "INCOMPLETE_CLOSURE")
        first = requests[0]
        checks = []
        versions = set[Version]()
        for req in requests:
            require(req == first.model_copy(update={"artifact": req.artifact}), "SNAPSHOT_MISMATCH")
            assets = self._resolve(state, req)
            checks.append((req, assets))
            versions.update(v for asset in assets for v in asset.versions)
        ordered = tuple(sorted(versions, key=lambda v: v.entity_id))
        require(
            len({v.entity_id for v in ordered}) == len(ordered)
            and ordered == first.dependency_revision
            and self.store.versions_current(tuple((v.entity_id, v.revision) for v in ordered)),
            "SNAPSHOT_MISMATCH",
        )
        require(all(self._affirm(req, assets) for req, assets in checks), "VERIFICATION_REQUIRED")
        return checks

    def _affirm(self, request: Use, assets: tuple[Asset, ...]) -> bool:
        policy = self.policy
        if policy is None:
            return False
        for asset in assets:
            resolved = request.model_copy(update={"artifact": asset.key})
            if asset.kind == "exposure" or (
                asset.kind == "cache" and request.intended_purpose != "exploration"
            ):
                return False
            if (
                not self._allowed(request.principal, "use", encode(resolved))
                or policy.science(resolved, asset) is not True
            ):
                return False
        return True

    def can_use(self, request: Use) -> Decision:
        return self.can_use_batch((request,))[0]

    def can_use_batch(self, requests: tuple[Use, ...]) -> tuple[Decision, ...]:
        """One scope, event cut and exact vector for every signed request in order."""
        require(requests, "INCOMPLETE_CLOSURE")
        requests = tuple(Use.model_validate(req) for req in requests)
        with self._lock:
            prefix = self.store.prefix()
            state = self._refresh()
            try:
                self._batch(state, requests)
                require(prefix == self.store.prefix(), "SCOPE_CHANGED")
            except Refusal as exc:
                action = {
                    "AUTHORIZATION_REQUIRED": "reauthorize",
                    "SCOPE_FENCED": "wait",
                    "SOURCE_INELIGIBLE": "inspect_history",
                    "STALE_REVISION": "replan",
                    "INPUT_UNAVAILABLE": "replan",
                    "SCOPE_UNSUPPORTED": "abstain",
                }.get(str(exc), "reverify")
                code = str(exc)
                return tuple(
                    Decision(
                        False,
                        (code,),
                        self._versions(req.dependency_revision),
                        "none",
                        (action,),
                        prefix.sequence,
                        state.revision,
                    )
                    for req in requests
                )
            versions = self._versions(requests[0].dependency_revision)
            return (Decision(True, (), versions, "L1", (), prefix.sequence, state.revision),) * len(
                requests
            )

    def _inputs(self, state: State, cmd: Command) -> list[tuple[Use, tuple[Asset, ...]]]:
        op = cmd.operation
        if not isinstance(op, (Extend, Cut, Fork)):
            return []
        selected = state.inputs(op)
        versions = {v for a in state.ancestors(selected) for v in state.assets[a].versions}
        vector = tuple(sorted(versions, key=lambda v: v.entity_id))
        context = digest(encode(cmd))
        return self._batch(
            state,
            tuple(
                Use(
                    principal=cmd.actor,
                    artifact=k,
                    target_branch=op.branch,
                    intended_purpose="exploration",
                    dependency_revision=vector,
                    authorization_context=context,
                )
                for k in sorted(selected)
            ),
        )

    def _registration(self, op: Operation) -> None:
        if not isinstance(op, (Admit, Extend)):
            return
        assets = (
            op.roots if isinstance(op, Admit) else (op.asset,) if isinstance(op, Extend) else ()
        )
        for asset in assets:
            require(
                self.store.versions_current(
                    tuple((v.entity_id, v.revision) for v in asset.versions)
                ),
                "SNAPSHOT_MISMATCH",
            )
            records = self.store.anchored_output(op.branch, asset.node, asset.key)
            if records is not None:
                edges = [self.store.codec.decode(r).payload for r in records]
                require(edges == [e.model_dump() for e in asset.parents], "INPUT_MISMATCH")

    def execute(
        self, actor: str, key: str, expected: int, operation: Operation
    ) -> tuple[str, Impact]:
        self.store.codec.validate("I", actor)
        self.store.codec.validate("I", key)
        cmd = Command(actor=actor, key=key, expected=expected, operation=operation)
        subject = encode(cmd)
        with self._lock:
            try:
                require(self._allowed(actor, "command", subject), "AUTHORIZATION_REQUIRED")
                state = self._refresh()
                prior = state.results.get((actor, key))
                if prior:
                    require(prior[0] == cmd, "KEY_CONFLICT")
                    require(self._allowed(actor, "replay", subject), "FORBIDDEN")
                    return prior[1], prior[2]
                require(expected == state.revision, "STALE_REVISION")
                prefix = self.store.prefix()
                impact = state.plan(cmd.operation)
                self._registration(cmd.operation)
                checks = self._inputs(state, cmd)
                snapshot = (
                    self.store.versions_digest(state.entities())
                    if isinstance(cmd.operation, (Preview, Apply))
                    else None
                )
                state.verify_snapshot(cmd.operation, snapshot)
                entry = Entry(
                    dependencies=snapshot,
                    previous=state.head,
                    custody_position=prefix.position,
                    custody_head=prefix.journal,
                    command=cmd,
                    impact=impact,
                )
                payload = encode(entry)
            except Refusal as exc:
                self.store.domain_refusal(actor, digest(subject), str(exc))
                raise

            def current() -> bool:
                return self._allowed(actor, cmd.operation.op, payload) and all(
                    self._affirm(req, assets) for req, assets in checks
                )

            self.store.domain_compare_exchange(
                actor, ELIGIBILITY, expected, payload, retained=prefix, guard=current
            )
            return digest(payload), impact

    def prepare(self, actor: str, publication: Publication) -> tuple[int, Callable[[], bool]]:
        p = publication
        with self._lock:
            state = self._refresh()
            branch = p.branch_key
            require(branch in state.branches, "SOURCE_INELIGIBLE")
            fork = state.forks.get(branch)
            require((fork is None) == (p.branch["parent_branch_id"] is None), "INPUT_MISMATCH")
            if fork is not None:
                require(
                    fork.reason == p.branch["reason"]
                    and (fork.target == "INPUT_ROOT") == (p.cut_sequence is None),
                    "INPUT_MISMATCH",
                )
            if p.cut_sequence is None:
                require(
                    state.admissions[branch] == p.cut["eligibility_evaluation"]
                    and state.roots[branch] == set(p.cut["retained_artifacts"]),
                    "CHECKPOINT_INELIGIBLE",
                )
            else:
                checkpoint = p.workflow["checkpoint"]
                require(
                    fork
                    and fork.target == checkpoint
                    and set(state.cuts[checkpoint].retained) == set(p.cut["retained_artifacts"]),
                    "CHECKPOINT_INELIGIBLE",
                )
            versions = tuple(Version(**v) for v in p.versions["entries"])
            keys = (
                p.ancestors
                | set(p.inv["resolved_input_artifacts"])
                | set(p.cut["retained_artifacts"])
            )
            checks = self._batch(
                state,
                tuple(
                    Use(
                        principal=actor,
                        artifact=k,
                        target_branch=branch,
                        intended_purpose="exploration",
                        dependency_revision=versions,
                        authorization_context=p.authorization,
                    )
                    for k in sorted(keys)
                ),
            )
            subject = canonical([p.key, p.principal, p.authorization, p.inv["dependency_versions"]])

            def current() -> bool:
                return (
                    bool(checks)
                    and self._allowed(actor, "publish", subject)
                    and all(self._affirm(req, assets) for req, assets in checks)
                )

            return state.revision, current
