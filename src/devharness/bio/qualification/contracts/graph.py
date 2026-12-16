"""Bounded original-byte graph traversal. No store, resolver callback or ambient authority."""

from dataclasses import dataclass
from graphlib import CycleError, TopologicalSorter
from struct import unpack_from
from typing import Any

from devharness.bio.estimands.design.binding import DesignInputs
from devharness.bio.estimands.design.blind import BlindRequest, Enrollment
from devharness.bio.estimands.design.inputs import MeasurementProof, Receipt
from devharness.bio.measurement_v3.model import Frozen, Plan
from devharness.bio.methods.fisher.candidate import Premises
from devharness.custody.v3.codec import (
    MAX_RECORD,
    Codec,
    Context,
    Fields,
    Record,
    Refusal,
    digest_key,
    require,
)
from devharness.custody.v3.graph import MAX_METADATA, MAX_RECORDS

from .wire import (
    LIMITS,
    MAX_DEPTH,
    MAX_LINKS,
    MAX_ROWS,
    TABLES,
    decode_artifact,
    decode_page,
    links,
    media,
    original,
    schema_id,
    sha,
    shape,
)

NATIVE: dict[str, type[Frozen]] = {
    "Manifest": Plan,
    "Proof": MeasurementProof,
    "AdmissionReceipt": Receipt,
    "Enrollment": Enrollment,
    "Design": DesignInputs,
    "BlindRequest": BlindRequest,
    "Premises": Premises,
}


@dataclass(frozen=True, slots=True)
class Snapshot:
    context: Context
    t00_schema: bytes
    policy: bytes
    objects: tuple[tuple[str, bytes], ...]


def native(role: str, raw: bytes) -> Any:
    if role in NATIVE:
        return NATIVE[role].read(raw).model_dump(mode="json")
    if role == "Delta":
        obj = original(raw)
        require(type(obj) is dict and type(obj.get("state")) is str)
        state = {"started": "Started", "recorded": "Recorded", "refused": "Refused"}.get(
            obj["state"]
        )
        require(state)
        assert state
        shape(state, obj)
        return obj
    if role == "Counts":
        require(len(raw) >= 16 and len(raw) % 8 == 0)
        n = unpack_from("<Q", raw)[0]
        require(4 <= n <= 32 and n % 2 == 0 and (len(raw) // 8 - 1) % n == 0)
    elif role == "Integer":
        require(raw and (len(raw) == 1 or raw[-1] != 0))
    elif role == "Mask":
        require(1 <= len(raw) <= 2)
    else:
        require(role == "Archive" and raw)
    return raw


def check_cycles(edges: dict[str, set[str]]) -> None:
    try:
        tuple(TopologicalSorter(edges).static_order())
    except CycleError as exc:
        raise Refusal("CYCLE") from exc


class Graph:
    """Per-call scratch state. Commit nothing. Never return mutable verified facts."""

    def __init__(self, snapshot: Snapshot):
        require(snapshot.context.workspace_mode == "public_only", "FORBIDDEN")
        require(
            type(snapshot.objects) is tuple and len(snapshot.objects) <= MAX_RECORDS,
            "RESOURCE_LIMIT",
        )
        self.raw: dict[str, bytes] = {}
        total = 0
        for key, raw in snapshot.objects:
            digest_key(key)
            require(type(raw) is bytes)
            total += len(raw)
            require(total <= MAX_METADATA, "RESOURCE_LIMIT")
            require(key not in self.raw, "DUPLICATE_ID")
            self.raw[key] = raw
        self.codec = Codec(snapshot.context, snapshot.t00_schema)
        self.policy: Fields = original(snapshot.policy)
        shape("Policy", self.policy)
        require(
            self.policy["domain"] == snapshot.context.privacy_domain_id
            and self.policy["workspace"] == snapshot.context.workspace_id,
            "WRONG_DOMAIN",
        )
        self.records: dict[str, Record] = {}
        self.files: dict[str, Any] = {}
        self.roles: dict[str, str] = {}
        self.active: set[str] = set()
        self.count = 0
        self.rows: dict[str, list[Fields]] = {}
        self.seen: set[str] = set()

    def fetch(self, key: str) -> bytes:
        require(key in self.raw, "REFERENCE_MISSING")
        return self.raw[key]

    def visit(self, key: str, role: str) -> bool:
        self.count += 1
        require(self.count <= MAX_LINKS and len(self.active) < MAX_DEPTH, "RESOURCE_LIMIT")
        require(key not in self.active, "CYCLE")
        if key in self.roles:
            require(self.roles[key] == role, "WRONG_DOMAIN")
            return False
        self.active.add(key)
        self.roles[key] = role
        return True

    def walk(self, kind: str, obj: Any) -> None:
        for target, value in links(kind, obj):
            if target.startswith("@"):
                self.record(value, target[1:])
            else:
                self.file(value, target[1:])

    def raw_link(self, key: str, length: int | None) -> None:
        raw = self.fetch(key)
        require(
            len(raw) <= MAX_RECORD and (length is None or len(raw) == length) and sha(raw) == key,
            "INPUT_MISMATCH",
        )

    def t00(self, raw: bytes) -> Record:
        rec = self.codec.decode(raw)
        require(rec.raw == raw)
        for edge in self.codec.links(rec):
            if edge.targets:
                require(len(edge.targets) == 1, "WRONG_DOMAIN")
                self.record(edge.key, edge.targets[0])
            else:
                require(edge.raw_kind in ("SchemaBytes", "Content"), "FORBIDDEN")
                self.raw_link(edge.key, edge.length)
        return rec

    def record(self, key: str, kind: str) -> Record:
        if self.visit(key, "@" + kind):
            data = self.fetch(key)
            if kind in TABLES["E"]:
                rec = decode_artifact(data, self.codec.context, kind)
                require(key == rec.digest, "INPUT_MISMATCH")
                self.walk(kind, rec.payload)
            else:
                rec = self.t00(data)
                require(rec.name == kind, "WRONG_DOMAIN")
                require(key == rec.digest, "INPUT_MISMATCH")
            self.records[key] = rec
            self.active.remove(key)
        return self.records[key]

    def file(self, desc: Fields, role: str) -> Any:
        shape("File", desc)
        require(desc["schema"] == schema_id(role) and desc["media"] == media(role), "WRONG_DOMAIN")
        key = desc["content"]
        require(desc["bytes"] <= LIMITS.get(role, MAX_RECORD), "RESOURCE_LIMIT")
        data = self.fetch(key)
        require(desc["bytes"] == len(data), "INPUT_MISMATCH")
        if self.visit(key, "%" + role):
            require(sha(data) == key, "INPUT_MISMATCH")
            if role in TABLES["P"]:
                value: Any = self.page(role, data)
            elif role in TABLES["N"]:
                value = native(role, data)
            else:
                value = original(data)
                self.walk(role, value)
            self.files[key] = value
            self.active.remove(key)
        return self.files[key]

    def page(self, role: str, data: bytes) -> tuple[Any, ...]:
        rows = decode_page(role, data)
        rule, _, child = TABLES["P"][role].partition(":")
        require(rows or role == "Interventions")
        previous: Fields | None = None
        for row in rows:
            self.walk(rule, row)
            if child:
                start = 0
                if previous and row["cell"] == previous["cell"]:
                    start = previous["start"] + previous["count"]
                require(
                    row["start"] == start and start + row["count"] <= MAX_ROWS, "INPUT_MISMATCH"
                )
                values = self.file(row["data"], child)
                if child == "ShardEntry":
                    require(len(values) == 1)
                    shard = self.body(values[0])
                    require(
                        all(row[k] == shard[k] for k in ("cell", "start", "count")),
                        "INPUT_MISMATCH",
                    )
                else:
                    require(len(values) == row["count"], "INPUT_MISMATCH")
                previous = row
        return rows

    def body(self, key: str) -> Fields:
        return self.records[key].payload

    def value(self, descriptor: Fields) -> Any:
        return self.files[descriptor["content"]]

    def data(self, descriptor: Fields) -> bytes:
        return self.raw[descriptor["content"]]

    def indexed(self, descriptor: Fields) -> list[tuple[str, int, Any]]:
        rows: list[tuple[str, int, Any]] = []
        for entry in self.value(descriptor):
            values = self.value(entry["data"])
            require(len(rows) + len(values) <= MAX_ROWS, "RESOURCE_LIMIT")
            rows.extend((entry["cell"], entry["start"] + i, v) for i, v in enumerate(values))
        return rows
