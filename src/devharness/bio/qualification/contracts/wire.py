"""Canonical syntax. Only graph verification resolves links or establishes a freeze."""

import re
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from fractions import Fraction
from functools import cache
from hashlib import sha256
from math import gcd
from struct import pack, unpack_from
from typing import Any, Literal

from devharness.custody.v3.codec import (
    MAX_RECORD,
    SAFE,
    SCHEMA,
    Context,
    Fields,
    Record,
    canonical,
    digest_key,
    parse,
    require,
    timestamp,
)
from devharness.custody.v3.graph import MAX_METADATA, MAX_RECORDS

from .formats import ACTIONS, LAYOUT, REASONS

VERSION = "qualification.development/2"
MAX_ROWS = 4096
MAX_DEPTH = 192
MAX_LINKS = 65536
MAX_DELTA = 384 * 1024
LIMITS = {"Mask": 2, "Archive": MAX_METADATA, "Delta": MAX_DELTA, "Integer": 65536}
DESIGN_FIELDS = (
    "layer observations source_rows units blocks arms membership excluded features "
    "source_columns included coefficients x c log_offsets rank residual_df condition denominators"
).split()


ROOTS = {
    "inventory": "plan opportunity",
    "observations": "plan cell index input design outcome rows",
    "history": "plan cell index item",
    "adjudication": "observations_root opening check",
}


def sha(raw: bytes) -> str:
    return sha256(raw).hexdigest()


def layouts() -> dict[str, dict[str, str]]:
    result: dict[str, dict[str, str]] = {kind: {} for kind in "EVFPN"}
    for line in LAYOUT.strip().replace("\n    ", " ").splitlines():
        if line:
            kind, name, definition = line.split(maxsplit=2)
            result[kind][name] = definition
    return result


TABLES = layouts()
FIELDS = {
    name: dict(field.split(":", 1) for field in layout.split())
    for kind in "EVF"
    for name, layout in TABLES[kind].items()
}
ROLES = TABLES["F"] | TABLES["P"] | TABLES["N"]


def media(role: str) -> str:
    if role in TABLES["P"]:
        return "application/vnd.devharness.page"
    if role in ("Counts", "Integer", "Mask", "Archive"):
        return "application/octet-stream"
    return "application/json"


@cache
def specification() -> bytes:
    """The single versioned machine-readable interchange table (no filesystem lookup)."""
    return canonical(
        dict(
            format=VERSION,
            t00=SCHEMA,
            layouts=TABLES,
            roots=ROOTS,
            public_cell_order=["allocation_ppb", "id"],
            design_projection=DESIGN_FIELDS,
            check_execution_projection=["plan", "cell", "index", "opportunity"],
            transitions=[
                "RESERVE (ISSUE RETAIN)* ISSUE* FENCE FORFEIT CLOSE",
                "RESERVE (ISSUE RETAIN)+ ENROLL INTENT? FENCE FORFEIT CLOSE",
                "RESERVE (ISSUE RETAIN)+ ENROLL INTENT PENDING CONFIRM CHARGE "
                "(ACCESS START? WINNER?)* SEAL? FENCE CLOSE",
                "RESERVE (ISSUE RETAIN)+ ENROLL INTENT PENDING CONFIRM CHARGE "
                "(ACCESS START WINNER?)+ SEAL RECONSTRUCT ASSESS CLOSE",
            ],
            actions=ACTIONS.split(),
            cardinality={
                name: dict(minimum=0 if name == "Interventions" else 1, maximum=MAX_ROWS)
                for name in TABLES["P"]
            },
            compatible_native=["T00/1", "measurement.proof/4", "expression.archive/1"],
            eligibility="development_evidence_only",
            certificates="one_trial_identity_only",
            modes=["LITERAL", "CONDITIONAL", "STUDY"],
            reasons=REASONS.split(),
            limits=dict(
                record=MAX_RECORD,
                objects=MAX_RECORDS,
                total=MAX_METADATA,
                rows=MAX_ROWS,
                depth=MAX_DEPTH,
                links=MAX_LINKS,
                index_levels=1,
                delta=MAX_DELTA,
            ),
            files={
                role: dict(media=media(role), maximum=LIMITS.get(role, MAX_RECORD))
                for role in ROLES
            },
        )
    )


def schema_id(role: str) -> str:
    require(role in ROLES, "UNKNOWN_VERSION")
    return sha(
        b"devharness.qualification.file/2\0"
        + bytes.fromhex(sha(specification()))
        + b"\0"
        + role.encode()
    )


def descriptor(role: str, raw: bytes) -> Fields:
    require(type(raw) is bytes and len(raw) <= LIMITS.get(role, MAX_RECORD), "RESOURCE_LIMIT")
    return dict(schema=schema_id(role), media=media(role), bytes=len(raw), content=sha(raw))


def original(raw: bytes) -> Any:
    value = parse(raw)
    require(raw == canonical(value))
    return value


def rational(value: Any) -> bool:
    return (
        type(value) is list
        and len(value) == 2
        and all(type(n) is int and 0 <= n <= SAFE for n in value)
        and value[1] > 0
        and gcd(*value) == 1
    )


def primitive(kind: str, value: Any) -> None:
    if kind in ("D", "T"):
        (timestamp if kind == "T" else digest_key)(value)
    elif kind == "I":
        require(
            type(value) is str
            and re.fullmatch(
                "[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}", value
            )
        )
    elif kind == "S":
        require(type(value) is str and value)
    elif kind in ("P", "U"):
        require(type(value) is int and int(kind == "P") <= value <= SAFE)
    elif kind == "F":
        require(type(value) in (int, float) and abs(value) <= SAFE)
    elif kind == "B":
        require(type(value) is bool)
    elif kind in ("true", "false"):
        require(value is (kind == "true"))
    elif kind == "Q":
        require(
            type(value) is str
            and len(value) <= 64
            and re.fullmatch(r"-?[0-9]+(/[1-9][0-9]*)?", value)
            and str(Fraction(value)) == value
        )
    elif kind == "R":
        require(rational(value))
    elif kind in ("Reason", "Action"):
        require(value in (REASONS if kind == "Reason" else ACTIONS).split())
    else:
        require((kind.startswith("=") or "|" in kind) and value in kind.lstrip("=").split("|"))


def links(kind: str, value: Any) -> Iterator[tuple[str, Any]]:
    """Walk a closed value. Return only typed edges declared by its parent."""
    if kind.endswith("?"):
        if value is None:
            return
        kind = kind[:-1]
    if kind[0] in "*+^":
        require(type(value) is list and (kind[0] == "*" or value))
        require(len(value) <= MAX_ROWS, "RESOURCE_LIMIT")
        last = b""
        for item in value:
            yield from links(kind[1:], item)
            if kind.startswith("^"):
                key = canonical(item)
                require(key > last, "DUPLICATE_ID")
                last = key
    elif kind[0] in "@%":
        yield from links("D" if kind.startswith("@") else "File", value)
        yield kind, value
    elif kind in FIELDS:
        require(type(value) is dict and value.keys() == FIELDS[kind].keys())
        for name, rule in FIELDS[kind].items():
            yield from links(rule, value[name])
    else:
        primitive(kind, value)


def shape(kind: str, value: Any) -> None:
    for _ in links(kind, value):
        pass


@dataclass(frozen=True, slots=True)
class Submission:
    """Transport evidence only, including unsuccessful and disputed submissions."""

    kind: str
    raw: bytes
    digest: str
    disposition: Literal["UNVERIFIED"] = field(init=False, default="UNVERIFIED")
    authority: Literal["NONE"] = field(init=False, default="NONE")
    enabled: Literal[False] = field(init=False, default=False)
    clinical_release_allowed: Literal[False] = field(init=False, default=False)


def inspect_precision(raw: bytes, role: str) -> Submission:
    """Standalone 02/07/08 transport. The caller receives no conclusion about the proof."""
    require(role in ("Exact", "Limit", "Enclosure", "Planning", "Integer"), "WRONG_DOMAIN")
    require(type(raw) is bytes and 0 < len(raw) <= LIMITS.get(role, MAX_RECORD), "LOCAL_LIMIT")
    if role == "Integer":
        require(len(raw) == 1 or raw[-1] != 0)
    else:
        for target, x in links(role, original(raw)):
            if target.startswith("%"):
                r = target[1:]
                require(
                    x["schema"] == schema_id(r)
                    and x["media"] == media(r)
                    and 0 < x["bytes"] <= LIMITS.get(r, MAX_RECORD),
                    "WRONG_DOMAIN",
                )
    return Submission(role, raw, sha(raw))


def inspect_submission(raw: bytes, context: Context, schema: str) -> Submission:
    """Shape and original byte identity only, including opaque shape test vectors."""
    require(context.workspace_mode == "public_only", "FORBIDDEN")
    obj = original(raw)
    require(
        type(obj) is dict
        and set(obj)
        == {"format", "kind", "domain", "workspace", "clinical_release_allowed", "payload"}
    )
    require(obj["clinical_release_allowed"] is False, "FORBIDDEN")
    require(obj["format"] == VERSION and schema in TABLES["E"], "UNKNOWN_VERSION")
    require(
        obj["kind"] == schema
        and obj["domain"] == context.privacy_domain_id
        and obj["workspace"] == context.workspace_id,
        "WRONG_DOMAIN",
    )
    shape("I", obj["domain"])
    shape("I", obj["workspace"])
    shape(schema, obj["payload"])
    return Submission(schema, raw, sha(f"devharness.{VERSION}/{schema}".encode() + b"\0" + raw))


def decode_artifact(raw: bytes, context: Context, schema: str) -> Record:
    framed = inspect_submission(raw, context, schema)
    if schema in ("Assessment", "Closure"):
        obj = original(raw)
        require(
            "CONFORMANT" not in (obj["payload"].get("decision"), obj["payload"].get("disposition")),
            "UNQUALIFIED_METHODOLOGY",
        )
    return Record(schema, raw, framed.digest)


def frame(raw: bytes) -> bytes:
    return pack("<Q", len(raw)) + raw


def chunks(raw: bytes, offset: int = 0, *, maximum: int = MAX_RECORD) -> Iterator[bytes]:
    while offset < len(raw):
        require(len(raw) - offset >= 8)
        n = unpack_from("<Q", raw, offset)[0]
        offset += 8
        require(n <= len(raw) - offset and n <= maximum, "RESOURCE_LIMIT")
        yield raw[offset : offset + n]
        offset += n


def decode_page(role: str, raw: bytes) -> tuple[Any, ...]:
    """Framing only. Graph.page enforces the table's evidence minimum by role."""
    require(role in TABLES["P"], "UNKNOWN_VERSION")
    require(type(raw) is bytes and 8 <= len(raw) <= MAX_RECORD, "RESOURCE_LIMIT")
    count = unpack_from("<Q", raw)[0]
    require(count <= min(MAX_ROWS, (len(raw) - 8) // 9), "RESOURCE_LIMIT")
    row_type = TABLES["P"][role].split(":")[0]
    rows: list[Any] = []
    for data in chunks(raw, 8):
        require(len(rows) < count)
        row = original(data)
        shape(row_type, row)
        rows.append(row)
    require(len(rows) == count)
    return tuple(rows)


def encode_page(role: str, rows: Iterable[object]) -> bytes:
    """Frame rows, including the empty transport control. This never establishes evidence."""
    result = bytearray(8)
    count = 0
    for row in rows:
        count += 1
        block = frame(canonical(row))
        require(count <= MAX_ROWS and len(result) + len(block) <= MAX_RECORD, "RESOURCE_LIMIT")
        result.extend(block)
    result[:8] = pack("<Q", count)
    decode_page(role, bytes(result))
    return bytes(result)


def row_root(role: str, total: int, rows: Iterable[Fields]) -> str:
    """Hash a projection stream, with no dependence on page boundaries."""
    require(role in ROOTS, "UNKNOWN_VERSION")
    shape("U", total)
    digest = sha256(f"devharness.qualification.rows/2/{role}".encode() + b"\0" + pack("<Q", total))
    count = 0
    for row in rows:
        require(count < total and set(row) == set(ROOTS[role].split()))
        digest.update(frame(canonical(row)))
        count += 1
    require(count == total, "INPUT_MISMATCH")
    return digest.hexdigest()
