"""Wire revision 1. The host supplies a pinned read-only schema, never executable code."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterator
from dataclasses import asdict, dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from hashlib import sha256
from typing import Any

import jsonschema  # type: ignore[import-untyped]
from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from devharness.custody.trust import validate_public_point

type Fields = dict[str, Any]
SCHEMA = "4b5f38ec6b0e3edff942dadd37cd169d7a8ef7338324c8ee9a12efa63fcb8d48"
MAX_RECORD = 1 << 20
SAFE = (1 << 53) - 1
UNSIGNED = {
    "Approval": "UnsignedApproval",
    "WitnessReceipt": "UnsignedWitness",
    "Attestation": "UnsignedAttestation",
    "AssessorSignature": "UnsignedAssessment",
}


class Refusal(ValueError):
    """An internal wire refusal code. Never forward details to an untrusted viewer."""


def require(test: object, code: str = "INVALID_SCHEMA") -> None:
    if not test:
        raise Refusal(code)


def digest_key(value: str) -> str:
    require(type(value) is str and re.fullmatch("[0-9a-f]{64}", value))
    return value


def timestamp(value: str) -> str:
    try:
        require(type(value) is str and len(value) == 27)
        stamp = datetime.strptime(value, "%Y-%m-%dT%H:%M:%S.%fZ")
        require(stamp.isoformat(timespec="microseconds") + "Z" == value)
    except ValueError as exc:
        raise Refusal("INVALID_SCHEMA") from exc
    return value


def _pairs(items: list[tuple[str, Any]]) -> Fields:
    result = dict(items)
    require(len(result) == len(items))
    return result


def _number(token: str) -> float | int:
    literal = Decimal(token)
    require(literal.is_finite() and literal.copy_abs() <= SAFE)
    number = float(literal)
    if number.is_integer():
        require(literal == int(number))
        return int(number)
    return number


def parse(raw: bytes) -> Any:
    """Parse before rounding. Reject ambiguous keys, unpaired surrogates and excess depth."""
    require(type(raw) is bytes and len(raw) <= MAX_RECORD)
    try:
        value = json.loads(
            raw.decode("utf-8"),
            object_pairs_hook=_pairs,
            parse_int=_number,
            parse_float=_number,
            parse_constant=_number,
        )
        canonical(value)
        return value
    except (ValueError, InvalidOperation, RecursionError, OverflowError) as exc:
        raise Refusal("INVALID_SCHEMA") from exc


def _decimal(value: float) -> str:
    require(math.isfinite(value))
    if not value:
        return "0"
    # CPython selects shortest round-trip digits. JCS changes the exponent window.
    digits, _, power = repr(value).partition("e")
    if not power:
        return digits.removesuffix(".0")
    exponent = int(power)
    if -6 <= exponent < 21:
        return format(Decimal(repr(value)), "f")
    return f"{digits}e{exponent:+}"


def _parts(value: Any, strict: bool, depth: int = 0) -> Iterator[str]:
    require(depth <= 64)
    if type(value) in (int, float):
        require(not strict or abs(value) <= SAFE)
        yield _decimal(float(value))
    elif type(value) is dict:
        require(all(type(k) is str for k in value))
        yield "{"
        for index, key in enumerate(sorted(value, key=lambda k: k.encode("utf-16-be"))):
            if index:
                yield ","
            yield json.dumps(key, ensure_ascii=False)
            yield ":"
            yield from _parts(value[key], strict, depth + 1)
        yield "}"
    elif type(value) is list:
        yield "["
        for index, item in enumerate(value):
            if index:
                yield ","
            yield from _parts(item, strict, depth + 1)
        yield "]"
    else:
        require(value is None or type(value) in (str, bool))
        yield json.dumps(value, ensure_ascii=False)


def _encode(value: Any, strict: bool) -> bytes:
    out = bytearray()
    try:
        for chunk in _parts(value, strict):
            out.extend(chunk.encode("utf-8"))
            require(len(out) <= MAX_RECORD)
    except (UnicodeError, OverflowError) as exc:
        raise Refusal("INVALID_SCHEMA") from exc
    return bytes(out)


def jcs(value: Any) -> bytes:
    """Full finite binary64 spelling for interoperability tests only."""
    return _encode(value, False)


def canonical(value: Any) -> bytes:
    return _encode(value, True)


@dataclass(frozen=True, slots=True)
class Context:
    workspace_id: str
    privacy_domain_id: str
    workspace_mode: str


@dataclass(frozen=True, slots=True)
class Record:
    name: str
    raw: bytes
    digest: str

    @property
    def payload(self) -> Fields:
        # No mutable alias to the hashed representation.
        body: Fields = json.loads(self.raw)["payload"]
        return body


@dataclass(frozen=True, slots=True)
class Link:
    key: str
    targets: tuple[str, ...] = ()
    raw_kind: str = ""
    length: int | None = None


def urn(name: str) -> str:
    return f"urn:devharness:v3:{name}:1"


class Codec:
    """Use only the accepted artifact. The supplied bytes are consumed once at startup."""

    def __init__(self, context: Context, schema: bytes):
        require(type(schema) is bytes and sha256(schema).hexdigest() == SCHEMA, "UNKNOWN_VERSION")
        spec = json.loads(schema)
        self._context = context
        self._defs: Fields = spec["$defs"]
        base = jsonschema.Draft202012Validator(spec)
        self._validators = {
            name: base.evolve(schema=definition) for name, definition in self._defs.items()
        }
        for field, value in asdict(context).items():
            self.validate("WorkspaceMode" if field == "workspace_mode" else "I", value)

    @property
    def context(self) -> Context:
        return self._context

    def validate(self, name: str, value: Any) -> None:
        require(name in self._validators, "UNKNOWN_VERSION")
        require(self._validators[name].is_valid(value))

    def make(self, name: str, payload: Fields) -> Record:
        return self.decode(
            canonical(
                dict(
                    **asdict(self.context),
                    clinical_release_allowed=False,
                    schema_version=urn(name),
                    payload=payload,
                )
            )
        )

    def decode(self, raw: bytes) -> Record:
        obj = parse(raw)
        require(type(obj) is dict and obj.keys() == self._defs["Envelope"]["properties"].keys())
        require(obj["clinical_release_allowed"] is False)
        require(all(obj[k] == v for k, v in asdict(self.context).items()), "WRONG_DOMAIN")
        identity = obj["schema_version"]
        self.validate("SchemaIdentity", identity)
        name = identity.split(":")[3]
        payload = obj["payload"]
        self.validate(name, payload)
        if name == "InvestigationHandoff":
            require(len(canonical(payload)) <= 32768)
        for _ in self._walk(name, payload):
            pass
        encoded = canonical(obj)
        return Record(name, encoded, sha256(identity.encode() + b"\0" + encoded).hexdigest())

    def links(self, record: Record) -> Iterator[Link]:
        yield from self._walk(record.name, record.payload)

    def _walk(self, name: str, body: Fields) -> Iterator[Link]:
        for field, rule in self._defs[name]["properties"].items():
            item = body[field]
            if item is None:
                continue
            if "anyOf" in rule:
                rule = rule["anyOf"][0]
            if "items" in rule:
                if rule["x-order"] == "canonical-set":
                    ordered = list(map(canonical, item))
                    require(all(a < b for a, b in zip(ordered, ordered[1:], strict=False)))
                for child in item:
                    yield from self._field(rule["items"], child, body)
            else:
                yield from self._field(rule, item, body)

    def _field(self, rule: Fields, value: Any, body: Fields) -> Iterator[Link]:
        if "x-targets" in rule:
            yield Link(value, tuple(rule["x-targets"]))
        elif "x-raw" in rule:
            yield Link(value, raw_kind=rule["x-raw"], length=body.get("byte_length"))
        else:
            kind = rule["$ref"].split("/")[-1]
            if kind == "T":
                timestamp(value)
            if "properties" in self._defs[kind]:
                yield from self._walk(kind, value)

    def message(self, signed: Record) -> bytes:
        projection = UNSIGNED.get(signed.name)
        if projection is None:
            raise Refusal("WRONG_DOMAIN")
        require(self.decode(signed.raw) == signed, "INPUT_MISMATCH")
        fields = signed.payload
        del fields["signature"]
        digest = self.make(projection, fields).digest
        return b"devharness.ed25519/3\0" + urn(projection).encode() + b"\0" + bytes.fromhex(digest)

    def verify_signature(self, signed: Record, key: Record) -> None:
        """Mathematical verification only. Registry and current role checks are separate."""
        require(
            key.name == "PublicKey"
            and self.decode(key.raw) == key
            and signed.payload["public_key_id"] == key.digest,
            "KEY_MISMATCH",
        )
        point = bytes.fromhex(key.payload["key"])
        try:
            validate_public_point(point)
            Ed25519PublicKey.from_public_bytes(point).verify(
                bytes.fromhex(signed.payload["signature"]), self.message(signed)
            )
        except (ValueError, InvalidSignature) as exc:
            raise Refusal("INVALID_SIGNATURE") from exc
