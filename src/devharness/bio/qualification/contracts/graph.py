"""Bounded original-byte graph traversal. No store, resolver callback or ambient authority."""

import json
from dataclasses import dataclass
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
    canonical,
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
    journal: tuple[tuple[int, str, bytes], ...] = ()
    floors: tuple[bytes, ...] = ()
    subjects: tuple[bytes, ...] = ()
    view: bytes | None = None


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


def retained_stage(floor: Fields) -> None:
    """Check the complete retained cut, even when only its durable intent is requested."""
    state = floor["disposition"]
    expected = {
        "RESERVED": (False, False, False),
        "ENROLLED": (True, False, False),
        "INTENT": (True, True, False),
        "DENIED": (True, True, False),
        "NONE": (bool(floor["inventory"]), False, False),
        "CONFIRMED": (True, True, True),
    }
    require(not floor["pending"] and state in expected, "UNKNOWN_HISTORY")
    reached = tuple(floor[k] is not None for k in ("inventory", "intent", "debit"))
    require(
        reached == expected[state] and (not floor["inventory"] or floor["lineage"]),
        "UNKNOWN_HISTORY",
    )
    closed = floor["closed"] is not None
    negative = state in ("NONE", "DENIED")
    require(
        closed == bool(floor["retained"])
        and negative == bool(floor["evidence"])
        and (not closed or negative or state == "CONFIRMED")
        and (not negative or closed)
        and (not floor["path"] or state == "CONFIRMED")
        and (not floor["seal"] or floor["path"])
        and (not floor["review"] or floor["seal"]),
        "UNKNOWN_HISTORY",
    )


class Graph:
    """Per-call scratch state. Commit nothing. Never return mutable verified facts."""

    def __init__(self, snapshot: Snapshot):
        require(snapshot.context.workspace_mode == "public_only", "FORBIDDEN")
        require(
            type(snapshot.objects) is tuple and len(snapshot.objects) <= MAX_RECORDS,
            "RESOURCE_LIMIT",
        )
        require(
            type(snapshot.journal) is tuple and len(snapshot.journal) <= MAX_RECORDS,
            "RESOURCE_LIMIT",
        )
        self.journal: dict[int, tuple[str, bytes]] = {}
        for cut in snapshot.journal:
            require(type(cut) is tuple and len(cut) == 3)
            revision, actor, entry = cut
            shape("P", revision)
            shape("I", actor)
            require(
                revision not in self.journal
                and type(entry) is bytes
                and len(entry) <= LIMITS["Delta"],
                "UNKNOWN_HISTORY",
            )
            self.journal[revision] = (actor, entry)
        self.raw: dict[str, bytes] = {}
        total = sum(len(e) for a, e in self.journal.values())
        require(total <= MAX_METADATA, "RESOURCE_LIMIT")
        for entry_pair in snapshot.objects:
            require(type(entry_pair) is tuple and len(entry_pair) == 2)
            key, raw = entry_pair
            digest_key(key)
            require(type(raw) is bytes)
            total += len(raw)
            require(total <= MAX_METADATA, "RESOURCE_LIMIT")
            require(key not in self.raw, "DUPLICATE_ID")
            self.raw[key] = raw
        self.codec = Codec(snapshot.context, snapshot.t00_schema)
        self.definitions: dict[str, Fields] = json.loads(snapshot.t00_schema)["$defs"]
        self.policy: Fields = original(snapshot.policy)
        shape("Policy", self.policy)
        require(
            self.policy["domain"] == snapshot.context.privacy_domain_id
            and self.policy["workspace"] == snapshot.context.workspace_id,
            "WRONG_DOMAIN",
        )
        require(type(snapshot.floors) is tuple and len(snapshot.floors) <= 48, "RESOURCE_LIMIT")
        self.floors: dict[int, Fields] = {}
        for i, raw in enumerate(snapshot.floors, 1):
            require(type(raw) is bytes and len(raw) <= 4096, "RESOURCE_LIMIT")
            floor = original(raw)
            shape("Floor", floor)
            require(
                floor["domain"] == self.policy["domain"]
                and floor["account"] == self.policy["account"]
                and floor["ordinal"] == i
                and not floor["pending"]
                and floor["disposition"] != "PENDING",
                "UNKNOWN_HISTORY",
            )
            retained_stage(floor)
            self.floors[i] = floor
        require(
            type(snapshot.subjects) is tuple and len(snapshot.subjects) <= MAX_RECORDS,
            "RESOURCE_LIMIT",
        )
        self.subjects: dict[int, Fields] = {}
        for bound in snapshot.subjects:
            require(type(bound) is bytes and len(bound) <= 4096, "RESOURCE_LIMIT")
            fact = original(bound)
            shape("SubjectCut", fact)
            require(fact["revision"] not in self.subjects, "DUPLICATE_ID")
            self.subjects[fact["revision"]] = fact
        require(
            list(self.journal) == sorted(self.journal)
            and list(self.subjects) == sorted(self.subjects),
            "UNKNOWN_HISTORY",
        )
        self.reported: dict[str, str] = {}
        self.records: dict[str, Record] = {}
        self.files: dict[tuple[str, str], Any] = {}
        self.roles: dict[tuple[str, str], str] = {}
        self.active: set[str] = set()
        self.count = 0
        self.rows: dict[str, list[Fields]] = {}
        self.seen: set[str] = set()
        self.origins: dict[str, Fields] = {}
        self.identities: dict[str, Fields] = {}
        self.sources: dict[str, set[str]] = {}
        self.operations = 0
        self.archived: dict[str, set[str]] = {}
        self.used: set[str] = set()
        self.view: Fields | None = None
        self.views: dict[str, Fields] = {}
        if snapshot.view is not None:
            self.bind(snapshot.view, snapshot.policy)

    def bind(self, raw: bytes, policy: bytes) -> None:
        """The custodian retained this projection before generation, independently of the seal."""
        view: Fields = original(raw)
        shape("Freeze", view)
        n = len(self.policy["attempts"])
        require(
            n in self.floors
            and len(self.floors) == n
            and self.floors[n]["freeze"] == sha(raw)
            and view["policy"] == sha(policy)
            and all(view[k] == self.policy[k] for k in ("domain", "workspace", "account")),
            "UNKNOWN_HISTORY",
        )
        plan = view["projected"]
        mandate = self.policy["attempts"][-1]
        require(
            mandate["public"] == sha(canonical([view["plan"], plan, view["scope"]]))
            and plan["attempt"] == n <= plan["max_attempts"]
            and all(plan[k] == mandate[k] for k in ("scope", "phase", "n", "max_attempts"))
            and plan["attempt_budget"] == [1, 20 << n]
            and plan["previous"] == (self.floors[n - 1]["closed"] if n > 1 else None)
            and (
                n == 1
                or plan["previous"]
                and self.floors[n - 1]["retained"] == mandate["predecessor"]
            ),
            "SCOPE_CHANGED",
        )
        self.view = view
        self.views = {view["plan"]: plan, plan["scope"]: view["scope"]}
        require(len(self.views) == 2, "DUPLICATE_ID")
        self.walk("Freeze", view)

    def projected(self, parent: str, kind: str, key: str) -> bool:
        if self.view is None:
            return False
        # Only these exact edges terminate at the externally retained projection.
        if kind == "@Plan" and parent in (
            "EnrollmentReservation",
            "CaseInventory",
            "Intent",
            "Approval",
        ):
            require(key == self.view["plan"], "SCOPE_CHANGED")
        elif kind == "@Scope" and parent == "Capture":
            require(key == self.view["projected"]["scope"], "SCOPE_CHANGED")
        elif kind == "@Closure" and parent == "EnrollmentReservation":
            require(key == self.view["projected"]["previous"], "UNKNOWN_HISTORY")
        else:
            return False
        return True

    def fetch(self, key: str) -> bytes:
        require(key in self.raw, "REFERENCE_MISSING")
        self.used.add(key)
        return self.raw[key]

    def visit(self, key: str, role: str) -> bool:
        self.count += 1
        require(self.count <= MAX_LINKS and len(self.active) < MAX_DEPTH, "RESOURCE_LIMIT")
        require(key not in self.active, "CYCLE")
        # A content hash may be valid under several independently checked File schemas.
        # Typed digests, by contrast, have a unique envelope kind.
        identity = (key, schema_id(role[1:]) if role.startswith("%") else "@")
        if identity in self.roles:
            require(self.roles[identity] == role, "WRONG_DOMAIN")
            return False
        self.active.add(key)
        self.roles[identity] = role
        return True

    def walk(self, kind: str, obj: Any) -> None:
        for target, value in links(kind, obj):
            if target.startswith("@"):
                if not self.projected(kind, target, value):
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
            self.files[key, desc["schema"]] = value
            self.active.remove(key)
        return self.files[key, desc["schema"]]

    def page(self, role: str, data: bytes) -> tuple[Any, ...]:
        rows = decode_page(role, data)
        rule, _, child = TABLES["P"][role].partition(":")
        require(rows or role == "Interventions")
        previous: Fields | None = None
        for row in rows:
            self.walk(rule, row)
            if role == "Journal":
                require(len(canonical(row)) <= LIMITS["Delta"], "RESOURCE_LIMIT")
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
        if key in self.views:
            return self.views[key]
        return self.records[key].payload

    def value(self, descriptor: Fields) -> Any:
        return self.files[descriptor["content"], descriptor["schema"]]

    def data(self, descriptor: Fields) -> bytes:
        return self.raw[descriptor["content"]]

    def indexed(self, descriptor: Fields) -> list[tuple[str, int, Any]]:
        rows: list[tuple[str, int, Any]] = []
        for entry in self.value(descriptor):
            values = self.value(entry["data"])
            require(len(rows) + len(values) <= MAX_ROWS, "RESOURCE_LIMIT")
            rows.extend((entry["cell"], entry["start"] + i, v) for i, v in enumerate(values))
        return rows
