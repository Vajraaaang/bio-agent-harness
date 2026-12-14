"""Authenticated, digest-only fixture reads. A snapshot never conveys a use decision."""

from collections.abc import Callable
from hashlib import sha256
from time import monotonic
from typing import Literal

from devharness.custody.v3.checkpoints.graph import State, digest
from devharness.custody.v3.checkpoints.model import Digest, Message
from devharness.custody.v3.codec import Codec, Record, Refusal, require
from devharness.custody.v3.domain import ELIGIBILITY
from devharness.custody.v3.ledger import Prefix
from devharness.runtime.eligibility.service import Coordinator, Decision, Use, encode
from devharness.runtime.resources.budget import Positive
from devharness.runtime.workflows.template import check_port

from .snapshot import Snapshots


class Counts(Message):
    revision: Positive
    manifest: Digest
    proof: Digest


class Source(Message):
    """Register this artifact with T02. The descriptor binds the exact T06 cut, if any."""

    version: Literal["offline.source/1"] = "offline.source/1"
    id: str
    content: Digest
    size: Positive
    counts: Counts | None

    def object(self, codec: Codec) -> Record:
        descriptor = sha256(encode(self)).hexdigest()
        schema = codec.make(
            "FormatSchema",
            dict(
                name="measurement.fixture" if self.counts else "parquet.fixture",
                version="1",
                kind="binary",
                definition=descriptor,
                columns=[],
            ),
        )
        return codec.make(
            "ObjectReference",
            dict(
                content_sha256=self.content,
                byte_length=self.size,
                media_type="application/octet-stream",
                format_schema=schema.digest,
                tree_manifest=None,
            ),
        )

    def artifact(self, codec: Codec) -> Record:
        return codec.make(
            "Artifact",
            dict(
                id=self.id,
                object=self.object(codec).digest,
                source_class="software_fixture",
                measurement=None,
                observation_map=None,
                feature_map=None,
                cohort=None,
                training_lineage=None,
                parents=[],
                producer_publication=None,
                privacy_class="public",
            ),
        )


class Scope(Message):
    branch: str
    request: Use


class Access:
    def __init__(self, c: Coordinator, scope: Scope, source: Source):
        self.c = c
        self.store = c.store
        self.port = check_port(c.store)
        self.codec = c.store.codec
        self.actor = self.port.principal.actor
        self.scope = Scope.model_validate(scope)
        self.source = Source.model_validate(source)
        self.request = req = self.scope.request
        self.branch = self.codec.decode(self.scope.branch.encode())
        require(
            self.branch.name == "Branch"
            and self.branch.digest == req.target_branch
            and self.branch.payload["status"] == "active"
            and self.branch.payload["checkpoint"]
            and self.branch.raw == self.scope.branch.encode()
            and req.principal == self.actor
            and req.intended_purpose == "exploration"
            and self.source.artifact(self.codec).digest == req.artifact,
            "SOURCE_INELIGIBLE",
        )
        self.files = Snapshots(self.store.objects)
        self.graph = State(digest(self.codec.context.privacy_domain_id.encode()))
        self.decision = self.check()[0]

    def check(self) -> tuple[Decision, Prefix]:
        # An unrelated domain command can move the cut during a pure read.
        deadline = monotonic() + 1.0
        while True:
            try:
                return self._cut()
            except Refusal as exc:
                if str(exc) != "SCOPE_CHANGED" or monotonic() >= deadline:
                    raise

    def _cut(self) -> tuple[Decision, Prefix]:
        require(
            self.store.authority is self.port
            and self.store.eligibility is self.c
            and not self.store.domain_read("authority")[0]
            and self.port.authorize(self.actor, "snapshot", self.request.artifact),
            "FORBIDDEN",
        )
        prefix = self.store.prefix()
        decision = self.c.can_use(self.request)
        if not decision.eligible:
            raise Refusal(decision.reasons[0])
        for seq, who, raw in self.store.domain_history(ELIGIBILITY, self.graph.revision):
            self.graph.replay(seq, who, raw)
        require(
            self.graph.revision == decision.revision
            and self.request.artifact in self.graph.assets
            and self.graph.assets[self.request.artifact].kind == "artifact"
            and self.files.check(),
            "SNAPSHOT_MISMATCH",
        )
        require(self.store.prefix() == prefix, "SCOPE_CHANGED")
        return decision, prefix

    def commit(self, stream: str, revision: int, raw: bytes, extra: Callable[[], bool]) -> None:
        """Freeze the same policy subjects as T02 before entering the writer."""
        _, cut = self.check()
        policy = self.c.policy
        req = self.request
        items = tuple(
            (req.model_copy(update={"artifact": key}), self.graph.assets[key])
            for key in sorted(self.graph.ancestors({req.artifact}))
        )

        def current() -> bool:
            return (
                self.store.eligibility is self.c
                and policy is not None
                and self.c.policy is policy
                and self.store.authority is self.port
                and self.port.authorize(self.actor, "snapshot", req.artifact)
                and all(
                    policy.authority(self.actor, "use", encode(r)) is True
                    and policy.science(r, a) is True
                    for r, a in items
                )
                and self.files.check()
                and extra() is True
            )

        self.store.domain_compare_exchange(
            self.actor, stream, revision, raw, retained=cut, guard=current
        )
