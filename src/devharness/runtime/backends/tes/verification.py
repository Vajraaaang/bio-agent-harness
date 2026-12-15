"""Local verification. Provider metadata never serves as the reference computation."""

from datetime import datetime
from hashlib import sha256

from devharness.custody.v3.codec import Codec, Record, require, timestamp
from devharness.runtime.workflows.template import plus

from .mock import Order, Report
from .policy import decode


def output(codec: Codec, order: Order, reply: Report) -> str:
    require(len(reply.manifest) == 5, "INVALID_RESULT")
    names = ("ObjectReference", "Dependency", "Artifact", "Diagnostics", "OutputManifest")
    obj, edge, artifact, diagnostics, manifest = (
        decode(codec, raw, name) for raw, name in zip(reply.manifest, names, strict=True)
    )
    m = manifest.payload
    a = artifact.payload
    require(
        reply.record(codec).payload["outputs"] == manifest.digest
        and m["outputs"] == [dict(port=order.port, artifact=artifact.digest, object=obj.digest)]
        and m["diagnostics"] == diagnostics.digest
        and diagnostics.payload == dict(evidence=[], warnings=[])
        and a["object"] == obj.digest
        and a["producer_publication"] == m["publication_id"]
        and a["privacy_class"] == "public"
        and a["source_class"] == "software_fixture"
        and all(
            a[k] is None
            for k in ("measurement", "observation_map", "feature_map", "cohort", "training_lineage")
        )
        and a["parents"] == [edge.digest]
        and edge.payload
        == dict(
            parent=decode(codec, order.permit.grant, "TransferGrant").payload["dataset"],
            role="COMPUTE",
            revision=1,
        ),
        "INVALID_RESULT",
    )
    fields = obj.payload
    require(
        fields["format_schema"] == order.schema_id
        and fields["byte_length"] == 1
        and fields["tree_manifest"] is None
        and fields["media_type"] == "application/octet-stream",
        "INVALID_RESULT",
    )
    return str(fields["content_sha256"])


def reproduce(codec: Codec, order: Order, reply: Report, source: bytes, data: bytes) -> bytes:
    require(
        type(source) is bytes and len(source) == 1 and sha256(source).hexdigest() == order.content,
        "INPUT_MISMATCH",
    )
    require(
        type(data) is bytes
        and len(data) == 1
        and sha256(data).hexdigest() == output(codec, order, reply),
        "INVALID_RESULT",
    )
    local = ((int.from_bytes(source) + 1) & 255).to_bytes()
    require(data == local, "INVALID_RESULT")
    return local


def verify_usage(codec: Codec, order: Order, reply: Report) -> int | None:
    """Rebuild the tariff in integer microseconds, independently of provider rounding."""
    fields = reply.record(codec).payload
    require(reply.end is not None and reply.start is not None and reply.usage, "CHARGE_UNVERIFIED")
    assert reply.end and reply.start and reply.usage
    elapsed = datetime.fromisoformat(reply.end) - datetime.fromisoformat(reply.start)
    micros = elapsed.days * 86400000000 + elapsed.seconds * 1000000 + elapsed.microseconds
    expected = max(1, (micros + 999999) // 1000000)
    require(0 <= micros and expected <= order.profile.wall_seconds, "BUDGET_EXCEEDED")
    actual = decode(codec, reply.usage, "Usage")
    billed = fields["billing"] == "confirmed"
    require(
        actual.digest == fields["usage"]
        and actual.payload
        == dict(
            cpu_seconds=1,
            peak_memory_bytes=2,
            wall_seconds=expected,
            storage_bytes=0,
            output_bytes=int(fields["status"] == "succeeded"),
            parallel_tasks=1,
            agent_turns=0,
            model_tokens=0,
            remote_cost_microunits=expected if billed else None,
            currency="XTS" if billed else None,
        ),
        "CHARGE_UNVERIFIED",
    )
    if not billed:
        require(not reply.invoices, "CHARGE_UNVERIFIED")
        return None
    require(len(reply.invoices) == 1, "CHARGE_UNVERIFIED")
    bill = reply.invoices[0]
    codec.validate("I", bill.number)
    require(
        bill.intent == fields["intent"]
        and bill.provider_task_id == fields["provider_task_id"]
        and bill.amount == expected
        and bill.currency == "XTS",
        "CHARGE_UNVERIFIED",
    )
    return expected


def verify_report(
    codec: Codec,
    order: Order,
    reply: Report,
    previous: Report | None,
    sent: str,
    now: str,
) -> int | None:
    fields = reply.record(codec).payload
    codec.validate("I", fields["provider_task_id"])
    require(
        fields["intent"] == order.records(codec)[2].digest
        and fields["environment"] == order.environment
        and fields["checkpoint"] is None
        and reply.start
        and sent == timestamp(reply.start) <= now,
        "INTENT_MISMATCH",
    )
    if previous:
        prior = previous.record(codec).payload
        require(
            prior["provider_task_id"] == fields["provider_task_id"]
            and previous.start == reply.start
            and (
                not previous.end
                or (
                    previous.end == reply.end
                    and prior["status"] == fields["status"]
                    and previous.manifest == reply.manifest
                )
            )
            and (not previous.invoices or previous.invoices == reply.invoices)
            and (prior["cleanup"] != "confirmed" or fields["cleanup"] == "confirmed"),
            "INTENT_CONFLICT",
        )
    if fields["status"] == "running":
        require(
            not (reply.usage or reply.end or reply.invoices or reply.manifest)
            and fields["outputs"] is fields["usage"] is None
            and fields["termination"] == fields["cleanup"] == fields["billing"] == "pending",
            "EXECUTION_UNVERIFIED",
        )
        return None
    require(
        fields["status"] in ("succeeded", "cancelled", "failed")
        and fields["termination"] == "confirmed"
        and reply.end
        and timestamp(reply.end) <= now,
        "TERMINATION_UNVERIFIED",
    )
    assert reply.end
    deadline = plus(sent, min(order.duration, order.profile.wall_seconds))
    require(
        reply.end <= deadline if fields["status"] == "cancelled" else reply.end == deadline,
        "CHARGE_UNVERIFIED",
    )
    if fields["status"] == "succeeded":
        require(order.duration < order.profile.wall_seconds, "BUDGET_EXCEEDED")
        output(codec, order, reply)
    else:
        require(not reply.manifest and fields["outputs"] is None, "INVALID_RESULT")
    return verify_usage(codec, order, reply)


def request(codec: Codec, verb: str, payload: Record) -> Record:
    expected = {
        "describe_capabilities": "Empty",
        "preflight": "Preflight",
        "submit": "ProviderSubmit",
        "reconcile": "Reconcile",
    }.get(verb, "ProviderIdentity")
    require(payload.name == expected, "WRONG_DOMAIN")
    return codec.make("ProviderRequest", dict(operation=verb, payload=payload.digest))
