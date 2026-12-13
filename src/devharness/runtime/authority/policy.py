"""Host-only T01 transaction adapter. Never derive decisions from worker claims."""

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from devharness.custody.v3.authority.trust import Trust
from devharness.custody.v3.codec import require, timestamp
from devharness.custody.v3.proofs import AnchorEvaluation, Evaluation, ProofPort


@dataclass(frozen=True, slots=True)
class Principal:
    actor: str
    domain: str
    mode: str
    role: str


def local(principal: Principal, domain: str, mode: str, route: str) -> bool:
    return (
        principal.domain == domain
        and principal.mode == mode
        and mode in ("private_offline", "public_only")
        and (principal.role, route)
        in {("human", "console"), ("worker", "isolated"), ("coordinator", "service")}
    )


@dataclass(frozen=True, slots=True)
class Port:
    root: Path
    principal: Principal
    trust: Trust
    time: Callable[[], str]
    decision: Callable[[str, str, str], bool]
    evidence: ProofPort

    def __post_init__(self) -> None:
        ctx = self.trust.codec.context
        self.trust.codec.validate("I", self.principal.actor)
        require(
            local(self.principal, ctx.privacy_domain_id, ctx.workspace_mode, "service")
            and self.root.is_absolute()
            and self.root.resolve() == self.root,
            "FORBIDDEN",
        )

    def owns(self, domain: str, root: Path) -> bool:
        return domain == self.principal.domain and root == self.root == root.resolve()

    def clock(self) -> str:
        return timestamp(self.time())

    def authorize(self, actor: str, operation: str, subject: str) -> bool:
        return (
            actor == self.principal.actor
            and operation
            in {
                "bind",
                "advance",
                "takeover",
                "fence",
                "publish",
                "replay",
                "current",
                "inputs",
                "authorized",
                "snapshot",
                "consumed",
                "access",
                "verified",
                "anchor",
                "exposure",
                "domain_compare_exchange",
                "domain",
            }
            and self.decision(actor, operation, subject) is True
        )

    def accepts(self, purpose: str, key: str, actor: str) -> bool:
        if purpose == "witness":
            return actor == self.principal.actor and self.trust.accepts(
                purpose, key, None, self.clock()
            )
        return (
            purpose in ("author", "independent_reviewer")
            and actor != self.principal.actor
            and self.trust.accepts(purpose, key, actor, self.clock())
        )

    def proofs(self, request: Evaluation) -> bytes | None:
        if self.authorize(request.actor, "publish", request.commit):
            return self.evidence.proofs(request)
        return None

    def anchor_proof(self, request: AnchorEvaluation) -> bytes | None:
        if self.authorize(request.actor, "anchor", request.receipt):
            return self.evidence.anchor_proof(request)
        return None
