"""Restricted wire checks. No projection or secret-bearing diagnostic output."""

from dataclasses import dataclass
from datetime import datetime
from hashlib import sha256
from hmac import compare_digest
from secrets import token_hex

from ..codec import Codec, Record, require, timestamp
from .trust import Trust


def hide(
    codec: Codec, intent: str, partition: str, law: str, value: bytes
) -> tuple[Record, Record]:
    """Both outputs remain inside custody until separately authorized."""
    opening = codec.make(
        "AssignmentOpening",
        dict(
            intent_id=intent,
            partition_id=partition,
            assignment_law=law,
            assignment=sha256(value).hexdigest(),
            secret=token_hex(32),
        ),
    )
    return codec.make("AssignmentCommitment", dict(commitment=opening.digest)), opening


def check_opening(
    codec: Codec,
    commitment: str,
    opening: bytes,
    intent: str,
    partition: str,
    law: str,
    value: bytes,
) -> None:
    record = codec.decode(opening)
    require(record.name == "AssignmentOpening", "INPUT_MISMATCH")
    body = record.payload
    check = codec.make("AssignmentCommitment", dict(commitment=record.digest))
    require(
        compare_digest(check.digest, commitment)
        and body["intent_id"] == intent
        and body["partition_id"] == partition
        and body["assignment_law"] == law
        and compare_digest(body["assignment"], sha256(value).hexdigest()),
        "INPUT_MISMATCH",
    )


@dataclass(frozen=True, slots=True, repr=False)
class Delivery:
    recipient: bytes
    policy: bytes
    grant: bytes
    signature: bytes
    payload: bytes
    exposure: bytes
    records: tuple[bytes, ...]
    event_id: str

    def check(
        self, trust: Trust, actor: str, subject: str, versions: str, now: str
    ) -> tuple[Record, Record]:
        codec = trust.codec
        audience, policy, grant, obj, fact = map(
            codec.decode, (self.recipient, self.policy, self.grant, self.payload, self.exposure)
        )
        require(
            (audience.name, policy.name, grant.name, obj.name, fact.name)
            == ("Recipient", "DisclosurePolicy", "DisclosureGrant", "ObjectReference", "Exposure")
        )
        signature = trust.verify(self.signature, "Attestation", "coordinator", now)
        require(
            signature.payload["subject"] == grant.digest
            and signature.payload["purpose"] == "disclosure",
            "FORBIDDEN",
        )
        g, p, a, e = grant.payload, policy.payload, audience.payload, fact.payload
        elapsed = (
            datetime.fromisoformat(timestamp(now)) - datetime.fromisoformat(p["opens_at"])
        ).total_seconds()
        require(0 <= elapsed < p["duration_seconds"] and now < g["expires_at"], "EXPIRED")
        require(
            a["principal_id"] == actor
            and a["domain_id"] == codec.context.privacy_domain_id
            and a["purpose"] == "display"
            and audience.digest in p["recipients"]
            and g["recipient"] == audience.digest == e["recipient"]
            and g["policy"] == policy.digest
            and g["scope"] == "partitioned"
            and g["subject"] == subject
            and g["dependency_versions"] == versions
            and g["payload"] == obj.digest == e["disclosed_payload"]
            and e["status"] == "potential"
            and e["domain_id"] == a["domain_id"]
            and e["disclosure_kind"] == "summary"
            and e["created_at"] <= now
            and obj.payload["tree_manifest"] is None,
            "FORBIDDEN",
        )
        return grant, obj


def verify_output(
    codec: Codec,
    records: tuple[bytes, ...],
    anchor: str,
    publication: str,
    versions: str,
    payload: str,
    closure: str,
    partition: str,
) -> Record:
    """Match the locally verified T01 anchor to the exact fixture output and lineage."""
    require(len(records) <= 4096 and sum(map(len, records)) <= 16 * 1024 * 1024)
    graph = {record.digest: record for record in map(codec.decode, records)}

    def resolve(key: str, name: str) -> Record:
        require(key in graph and graph[key].name == name, "REFERENCE_MISSING")
        return graph[key]

    receipt = resolve(anchor, "WitnessReceipt")
    append = resolve(receipt.payload["append_digest"], "WitnessAppend")
    intent = resolve(append.payload["intent_digest"], "AnchorIntent")
    require(
        intent.payload["publication"] == publication
        and intent.payload["dependency_versions"] == versions,
        "ANCHOR_REQUIRED",
    )
    winner = resolve(publication, "Publication")
    manifest = resolve(winner.payload["outputs"], "OutputManifest")
    info = resolve(closure, "InformationClosure")
    require(info.payload["partitions"] == [partition], "SCOPE_FENCED")
    require(
        any(
            row["object"] == payload
            and row["artifact"] in info.payload["sources"]
            and resolve(row["artifact"], "Artifact").payload["source_class"] == "software_fixture"
            for row in manifest.payload["outputs"]
        ),
        "INPUT_MISMATCH",
    )

    return receipt


def hide_object(codec: Codec, partition: str, reference: bytes) -> tuple[Record, Record]:
    obj = codec.decode(reference)
    require(obj.name == "ObjectReference", "WRONG_DOMAIN")
    opening = codec.make(
        "ProtectedObjectOpening",
        dict(partition_id=partition, object=obj.digest, secret=token_hex(32)),
    )
    return codec.make("ProtectedObjectCommitment", dict(commitment=opening.digest)), opening


def check_object(
    codec: Codec, partition: str, commitment: str, opening: bytes, reference: bytes, data: bytes
) -> None:
    """Vault-internal comparison only. A match confers no right to mount or view."""
    record = codec.decode(opening)
    obj = codec.decode(reference)
    require(
        record.name == "ProtectedObjectOpening" and obj.name == "ObjectReference", "WRONG_DOMAIN"
    )
    expected = codec.make("ProtectedObjectCommitment", dict(commitment=record.digest))
    require(
        compare_digest(commitment, expected.digest)
        and record.payload["partition_id"] == partition
        and record.payload["object"] == obj.digest
        and obj.payload["tree_manifest"] is None
        and obj.payload["byte_length"] == len(data)
        and compare_digest(obj.payload["content_sha256"], sha256(data).hexdigest()),
        "INPUT_MISMATCH",
    )
