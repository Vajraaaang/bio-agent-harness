"""Supplemental authority evidence. Never rewrite the signed T00 publication graph."""

from dataclasses import asdict, dataclass
from hashlib import sha256
from typing import Protocol, runtime_checkable

from .codec import Codec, Fields, Record, Refusal, canonical, parse, require
from .graph import Publication

# Wire revision 1, Task.succeed and Publication.commit share this ordered guard list.
GUARDS = (
    ("current", "SCOPE_FENCED"),
    ("lease", "STALE_LEASE"),
    ("inputs", "INPUT_UNAVAILABLE"),
    ("authorized", "AUTHORIZATION_REQUIRED"),
    ("snapshot", "SNAPSHOT_MISMATCH"),
    ("consumed", "SPEND_REQUIRED"),
    ("access", "ACCESS_FENCED"),
    ("verified", "VERIFICATION_REQUIRED"),
    ("durable", "OBJECT_NOT_DURABLE"),
    ("unpublished", "ALREADY_PUBLISHED"),
)


@dataclass(frozen=True, slots=True)
class Evaluation:
    commit: str
    append: str
    event: str
    previous: str
    sequence: int
    actor: str
    scope: str
    scope_revision: int
    versions: str
    task: str
    publication: str
    revision: int
    evaluated_at: str

    @classmethod
    def for_commit(cls, p: Publication, actor: str, now: str) -> "Evaluation":
        return cls(
            p.key,
            p.append_key,
            p.commit["event"],
            p.event["previous_event_sha256"],
            p.event["domain_sequence"],
            actor,
            p.command["scope_id"],
            p.command["expected_revision"],
            p.inv["dependency_versions"],
            p.task["id"],
            p.pub["id"],
            p.task["revision"],
            now,
        )


@dataclass(frozen=True, slots=True)
class AnchorEvaluation(Evaluation):
    receipt: str
    winner: str


@runtime_checkable
class ProofPort(Protocol):
    def anchor_proof(self, request: AnchorEvaluation) -> bytes | None:
        """Return one anchor_prefix transition for the exact verified receipt."""
        ...

    def proofs(self, request: Evaluation) -> bytes | None:
        """Return two ordered transition envelopes with their evidence and exact statements."""
        ...


@dataclass(frozen=True, slots=True)
class Verified:
    raw: bytes
    rows: tuple[tuple[str, str, int, str, str, str], ...]


def _record(codec: Codec, value: object, name: str) -> Record:
    record = codec.decode(canonical(value))
    require(record.name == name, "WRONG_DOMAIN")
    return record


def _proof(
    p: Publication,
    request: Evaluation,
    action: str,
    entity: str,
    guard: str,
    expected: str,
    row: Fields,
    code: str,
) -> None:
    codec = p.graph.codec
    require(type(row) is dict and set(row) == {"evidence", "artifact", "statement"}, code)
    proof = _record(codec, row["evidence"], "Evidence")
    artifact = _record(codec, row["artifact"], "ObjectReference")
    fields = proof.payload
    require(proof.digest == expected and fields["artifact"] == artifact.digest, code)
    p.check_evidence(fields, request.evaluated_at, code)
    statement = canonical(
        dict(
            **asdict(request),
            action=action,
            entity=entity,
            guard=guard,
            decision=True,
            source=fields["source"],
            verified_by=fields["verified_by"],
        )
    )
    require(canonical(row["statement"]) == statement, code)
    obj = artifact.payload
    require(
        obj["tree_manifest"] is None
        and obj["byte_length"] == len(statement)
        and obj["content_sha256"] == sha256(statement).hexdigest()
        and obj["media_type"] == "application/json"
        and p.graph.body(obj["format_schema"], "FormatSchema")["kind"] in ("binary", "json"),
        code,
    )


def verify(p: Publication, request: Evaluation, raw: bytes | None) -> Verified:
    anchor = isinstance(request, AnchorEvaluation)
    if type(raw) is not bytes:
        raise Refusal("ANCHOR_REQUIRED" if anchor else "SCOPE_FENCED")
    groups = parse(raw)
    result = []
    seen: set[str] = set()
    actions: tuple[tuple[str, str, str, str, str], ...]
    guards: tuple[tuple[str, str], ...]
    if anchor:
        actions = (
            (
                "PublicationTransition",
                request.publication,
                "COMMITTED_RESTRICTED",
                "ANCHORED",
                "anchor_prefix",
            ),
        )
        guards = (("anchor", "ANCHOR_REQUIRED"),)
    else:
        actions = (
            ("TaskTransition", request.task, "STAGING", "SUCCEEDED", "succeed"),
            (
                "PublicationTransition",
                request.publication,
                "STAGED",
                "COMMITTED_RESTRICTED",
                "commit",
            ),
        )
        guards = GUARDS
    require(
        type(groups) is list and len(groups) == len(actions) and canonical(groups) == raw,
        "INVALID_TRANSITION",
    )
    changes = []
    for group, (name, entity, before, after, action) in zip(groups, actions, strict=True):
        require(
            type(group) is dict and set(group) == {"transition", "proofs"}, "INVALID_TRANSITION"
        )
        change = _record(p.graph.codec, group["transition"], name)
        data = change.payload
        require(
            (data["entity_id"], data["revision"], data["before"], data["after"], data["action"])
            == (entity, request.revision, before, after, action),
            "INVALID_TRANSITION",
        )
        rows = group["proofs"]
        require(type(rows) is list and len(rows) <= len(guards), "INVALID_TRANSITION")
        changes.append((change, data, rows, action, entity))
    # Both transitions are one operation. Check the same guard on both sides
    # before advancing to a lower-priority guard.
    for index, (guard, code) in enumerate(guards):
        for change, data, rows, action, entity in changes:
            expected = data["evidence"][index]
            key = expected["proof"]
            require(expected["guard"] == guard and index < len(rows) and key not in seen, code)
            _proof(p, request, action, entity, guard, key, rows[index], code)
            seen.add(key)
            result.append((request.event, action, index, guard, key, change.digest))
    return Verified(raw, tuple(result))
