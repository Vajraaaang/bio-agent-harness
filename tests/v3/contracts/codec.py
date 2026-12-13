"""Small offline oracle for T00 byte vectors. No runtime trust or data access."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Mapping
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from hmac import compare_digest
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from devharness.custody.trust import validate_public_point

type Record = dict[str, Any]
type Bundle = Mapping[str, Record]

UNSIGNED = {
    "Approval": "UnsignedApproval",
    "Attestation": "UnsignedAttestation",
    "AssessorSignature": "UnsignedAssessment",
    "WitnessReceipt": "UnsignedWitness",
}


def urn(name: str) -> str:
    return f"urn:devharness:v3:{name}:1"


def envelope(name: str, payload: Record) -> Record:
    """Fixed public synthetic context for this corpus only."""
    return {
        "workspace_id": "00000000-0000-4000-8000-000000000001",
        "privacy_domain_id": "00000000-0000-4000-8000-000000000002",
        "workspace_mode": "public_only",
        "clinical_release_allowed": False,
        "schema_version": urn(name),
        "payload": payload,
    }


def _number(x: float) -> str:
    if not math.isfinite(x):
        raise ValueError("nonfinite number")
    if x == 0:
        return "0"
    # CPython repr supplies the shortest round-tripping digits with nearest-even ties.
    shortest = repr(x)
    if 1e-6 <= abs(x) < 1e21:
        return format(Decimal(shortest), "f").removesuffix(".0")
    mantissa, exponent = shortest.split("e")
    return f"{mantissa}e{int(exponent):+d}"


def _render(value: Any, *, strict: bool) -> str:
    if value is None or type(value) in (bool, str):
        return json.dumps(value, ensure_ascii=False)
    if type(value) in (int, float):
        if strict and abs(value) > 2**53 - 1:
            raise ValueError("unsafe integer")
        return _number(float(value))
    if type(value) is list:
        return "[" + ",".join(_render(v, strict=strict) for v in value) + "]"
    if type(value) is dict:
        if not all(type(k) is str for k in value):
            raise ValueError("non-string key")
        keys = sorted(value, key=lambda k: k.encode("utf-16-be"))
        return (
            "{"
            + ",".join(
                _render(k, strict=strict) + ":" + _render(value[k], strict=strict) for k in keys
            )
            + "}"
        )
    raise ValueError("non-JSON value")


def jcs(value: Any) -> bytes:
    """RFC 8785 binary64 vectors, including exponents beyond the V3 profile."""
    return _render(value, strict=False).encode("utf-8")


def canonical(value: Any) -> bytes:
    """V3 restricted profile."""
    return _render(value, strict=True).encode("utf-8")


def parse(raw: str) -> Any:
    def unique(pairs: list[tuple[str, Any]]) -> Record:
        result = dict(pairs)
        if len(result) != len(pairs):
            raise ValueError("duplicate key")
        return result

    def binary64(token: str) -> float:
        try:
            exact = Decimal(token)
        except InvalidOperation as error:
            raise ValueError("unsupported numeric literal") from error
        value = float(token)
        if exact.copy_abs() > 2**53 - 1 or (exact and value == 0):
            raise ValueError("number outside V3 profile")
        if value.is_integer() and exact != Decimal.from_float(value):
            raise ValueError("nonintegral token rounds to integer")
        return value

    result = json.loads(raw, object_pairs_hook=unique, parse_float=binary64)
    canonical(result)
    return result


def digest(name: str, envelope: Record) -> str:
    if envelope["schema_version"] != urn(name):
        raise ValueError("wrong digest domain")
    return sha256(urn(name).encode() + b"\0" + canonical(envelope)).hexdigest()


def message(unsigned_name: str, unsigned: Record) -> bytes:
    return (
        b"devharness.ed25519/3\0"
        + urn(unsigned_name).encode()
        + b"\0"
        + bytes.fromhex(digest(unsigned_name, unsigned))
    )


def verify(wire: Record, key: Record) -> None:
    """Check detached signature and key bytes, leaving role authorization to the caller."""
    name = next((n for n in UNSIGNED if wire["schema_version"] == urn(n)), None)
    if not name:
        raise ValueError("unsupported signature domain")
    unsigned_name = UNSIGNED[name]
    fields = wire["payload"].copy()
    signature = fields.pop("signature")
    unsigned = wire | {"schema_version": urn(unsigned_name), "payload": fields}
    raw = key["payload"]["key"]
    if (
        fields["public_key_id"] != digest("PublicKey", key)
        or key["payload"]["algorithm"] != "Ed25519"
        or not re.fullmatch(r"[0-9a-f]{64}", raw)
    ):
        raise ValueError("wrong key binding")
    public = bytes.fromhex(raw)
    validate_public_point(public)
    if not re.fullmatch(r"[0-9a-f]{128}", signature):
        raise ValueError("signature encoding")
    try:
        Ed25519PublicKey.from_public_bytes(public).verify(
            bytes.fromhex(signature), message(unsigned_name, unsigned)
        )
    except InvalidSignature as error:
        raise ValueError("signature failure") from error


def _projection(wire: Record, name: str, omit: str) -> Record:
    fields = wire["payload"].copy()
    del fields[omit]
    return wire | {"schema_version": urn(name), "payload": fields}


def verify_cursor(rows: Bundle, query: Record | None = None, scope: Record | None = None) -> None:
    if query is None:
        query = rows["cursor_query"]["envelope"]
    if scope is None:
        scope = rows["cursor_scope"]["envelope"]
    body = rows["cursor_body"]["envelope"]["payload"]
    if (
        body["scope"] != digest("QueryScope", scope)
        or scope["payload"]["query"] != digest("ArtifactQuery", query)
        or scope["payload"]["verb"] != "artifact_query"
        or query["payload"]["cursor"] is not None
        or query["payload"]["branch_id"] != scope["payload"]["branch_id"]
        or any(query["payload"][k] != body[k] for k in ("order", "filter"))
    ):
        raise ValueError("cursor scope mismatch")
    verify_cursor_signature(rows)


def verify_study_cursor(
    rows: Bundle,
    projection: Record,
    follow: Record,
    origin: str,
    requested_view: str,
    principal: str,
) -> None:
    """Compare the signed watermark with the authenticated projection and next request."""
    verify_cursor_signature(rows)
    scope = rows["cursor_scope"]["envelope"]
    body = rows["cursor_body"]["envelope"]["payload"]
    view = "overview" if origin == "study_open" else requested_view
    query = envelope("StudyStateRequest", follow | {"cursor": None})
    expected = dict(
        verb="study_state",
        study_id=projection["study_id"],
        branch_id=projection["branch_id"],
        query=digest("StudyStateRequest", query),
    )
    if not (
        origin in ("study_open", "study_state")
        and follow["view"] == view
        and follow["study_id"] == projection["study_id"]
        and follow["branch_id"] == projection["branch_id"]
        and follow["cursor"] == projection["cursor"] == digest("Cursor", rows["cursor"]["envelope"])
        and body["revision"] == projection["revision"]
        and body["principal_id"] == principal
        and scope["payload"] == expected
        and body["scope"] == digest("QueryScope", scope)
    ):
        raise ValueError("cursor scope mismatch")


def verify_cursor_signature(rows: Bundle) -> None:
    attestation = rows["cursor_grant"]["envelope"]
    verify(attestation, rows["cursor_grant_key"]["envelope"])
    cursor = rows["cursor"]["envelope"]["payload"]
    if (
        attestation["payload"]["purpose"] != "cursor"
        or attestation["payload"]["subject"] != cursor["body"]
        or digest("CursorBody", rows["cursor_body"]["envelope"]) != cursor["body"]
        or digest("Attestation", attestation) != cursor["signature"]
    ):
        raise ValueError("cursor mismatch")


def verify_catalog(rows: Bundle, trusted: Bundle) -> None:
    """Check both directions and the independently pinned two-assessor fixture policy."""
    method = rows["method"]["envelope"]
    identity = _projection(method, "MethodIdentity", "qualification_manifests")
    qualification = rows["qualification"]["envelope"]
    q = qualification["payload"]
    unsigned = _projection(qualification, "UnsignedQualification", "assessor_signatures")
    if (
        identity != rows["identity"]["envelope"]
        or q["method_digest"] != digest("MethodIdentity", identity)
        or q["environment_digest"] != identity["payload"]["environment_digest"]
    ):
        raise ValueError("method identity or environment mismatch")
    expected: list[str] = []
    for label, actor in (("assessor1", 41), ("assessor2", 42)):
        signed = rows[label]["envelope"]
        verify(signed, trusted[label])
        sig = signed["payload"]
        if (
            sig["qualification_digest"] != digest("UnsignedQualification", unsigned)
            or sig["role"] != "assessor"
            or sig["actor_id"] != f"00000000-0000-4000-8000-{actor:012d}"
        ):
            raise ValueError("assessors do not bind qualification")
        expected.append(digest("AssessorSignature", signed))
    if (
        q["assessor_signatures"] != sorted(expected)
        or trusted["assessor1"]["payload"] == trusted["assessor2"]["payload"]
    ):
        raise ValueError("missing or substituted assessors")
    if method["payload"]["qualification_manifests"] != [
        digest("QualificationManifest", qualification)
    ]:
        raise ValueError("method catalog mismatch")


def verify_family(rows: Bundle) -> None:
    plan = rows["plan"]["envelope"]
    family = rows["family"]["envelope"]
    definition = _projection(family, "FamilyDefinition", "plan_digest")
    if (
        definition != rows["definition"]["envelope"]
        or plan["payload"]["testing_family"] != digest("FamilyDefinition", definition)
        or family["payload"]["plan_digest"] != digest("FrozenPlan", plan)
    ):
        raise ValueError("inconsistent family binding")


def replay(original: Record, request: Record) -> str:
    for key in ("principal_id", "scope_id", "idempotency_key"):
        if original["payload"][key] != request["payload"][key]:
            return "new"
    return "replay" if digest("Command", original) == digest("Command", request) else "conflict"


def verify_prefixes(rows: Bundle) -> None:
    def check(name: str, field: str, target: str, domain: str) -> None:
        if rows[name]["envelope"]["payload"][field] != digest(domain, rows[target]["envelope"]):
            raise ValueError(f"prefix mismatch at {name}.{field}")

    def field(name: str, key: str) -> Any:
        return rows[name]["envelope"]["payload"][key]

    if (
        field("event", "domain_sequence") != 1
        or field("event2", "domain_sequence") != 2
        or field("append", "domain_sequence") != 1
        or field("append", "intent_id") != field("intent", "id")
        or field("prefix", "event_count") != 2
    ):
        raise ValueError("prefix sequence or intent mismatch")
    check("command", "payload", "submit", "WorkflowSubmit")
    check("submit", "plan", "plan", "FrozenPlan")
    check("event", "previous_event_sha256", "events_genesis", "Genesis")
    check("event", "command_sha256", "command", "Command")
    check("event2", "previous_event_sha256", "event", "Event")
    check("event2", "command_sha256", "command2", "Command")
    check("append", "expected_previous_digest", "witness_genesis", "Genesis")
    check("intent", "family", "family", "TestingFamily")
    check("append", "intent_digest", "intent", "SpendIntent")
    check("append", "event_history_digest", "event2", "Event")
    check("witness", "append_digest", "append", "WitnessAppend")
    verify(rows["witness"]["envelope"], rows["witness_key"]["envelope"])
    check("prefix", "event_head", "event2", "Event")
    check("migration", "destination_root", "prefix", "MigrationPrefix")


def open_assignment(visible: Record, opening: Record, *, authorized: bool) -> None:
    """A37 test double. Authorization stands for independently evaluated vault policy."""
    if not authorized:
        raise ValueError("opening denied")
    if not compare_digest(visible["payload"]["commitment"], digest("AssignmentOpening", opening)):
        raise ValueError("commitment mismatch")


def verify_source(rows: Bundle, curator: Record) -> None:
    statement = rows["source"]["envelope"]
    proof = rows["source_proof"]["envelope"]
    signature = rows["curator"]["envelope"]
    measurement = rows["raw_measurement"]["envelope"]["payload"]
    verify(signature, curator)
    if (
        signature["payload"]["purpose"] != "source"
        or signature["payload"]["actor_id"] != "00000000-0000-4000-8000-000000000201"
        or signature["payload"]["subject"] != digest("SourceAttestation", statement)
        or proof["payload"]["statement"] != signature["payload"]["subject"]
        or proof["payload"]["attestation"] != digest("Attestation", signature)
        or measurement["source_attestation"] != digest("SignedSource", proof)
        or any(measurement[k] != statement["payload"][k] for k in ("assay", "layer", "kind"))
    ):
        raise ValueError("invalid signed source")


def fixture_active_keys(
    opening: Record, law: Record, axis: Record, roster: Record, raw: bytes
) -> list[str]:
    body = law["payload"]
    pairs = roster["payload"]["pairs"]
    if (
        opening["payload"]["assignment_law"] != digest("AssignmentLaw", law)
        or body["units"] != digest("Axis", axis)
        or body["pairing_map"] != digest("PairingMap", roster)
        or body["kind"] != "paired_flip"
        or body["arms"] != ["control", "active"]
        or [p["unit"] for p in pairs] != axis["payload"]["keys"]
        or len(raw) != (len(pairs) + 7) // 8
        or int.from_bytes(raw, "little") >> len(pairs)
        or sha256(raw).hexdigest() != opening["payload"]["assignment"]
    ):
        raise ValueError("invalid assignment binding")
    return [p["second" if raw[i // 8] & (1 << (i % 8)) else "first"] for i, p in enumerate(pairs)]


def verify_blind_path(rows: Bundle) -> None:
    design = rows["design"]["envelope"]["payload"]
    cohort = rows["cohort"]["envelope"]
    blind = rows["blind"]["envelope"]
    if (
        design["cohort"] != digest("Cohort", cohort)
        or design["observation_mapping"] != digest("BlindedObservationMap", blind)
        or cohort["payload"]["observations"] != design["observation_mapping"]
        or design["assignment_law"] != cohort["payload"]["assignment_mechanism"]
        or design["assignment_law"] != digest("AssignmentLaw", rows["law"]["envelope"])
    ):
        raise ValueError("non-blind design")
    for i, ref in enumerate(blind["payload"]["observations"]):
        obs = rows[f"blind{i}"]["envelope"]
        if (
            ref != digest("BlindedObservation", obs)
            or {"assignment_evidence", "treatment_group"} & obs["payload"].keys()
        ):
            raise ValueError("non-blind observation")
