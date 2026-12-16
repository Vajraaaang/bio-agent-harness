"""Public development-only boundaries. No approvals, grants or capability arguments."""

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from fractions import Fraction
from typing import Literal

from devharness.custody.v3.codec import Fields, Record, Refusal, canonical, require

from . import adjudication, lifecycle, matrix, observations
from .capture import capture
from .graph import Graph, Snapshot
from .wire import decode_artifact, descriptor, shape


@dataclass(frozen=True, slots=True)
class Refused:
    """Missing even a resolvable scope. No invented envelope or scientific assertion."""

    reasons: tuple[str, ...]
    evidence: tuple[str, ...]
    authority: Literal["NONE"] = field(init=False, default="NONE")
    estimator_qualification: Literal["NOT_EVALUATED"] = field(init=False, default="NOT_EVALUATED")
    enabled: Literal[False] = field(init=False, default=False)
    clinical_release_allowed: Literal[False] = field(init=False, default=False)

    def __post_init__(self) -> None:
        require(type(self.reasons) is tuple and type(self.evidence) is tuple)
        shape("^Reason", list(self.reasons))
        shape("*D", list(self.evidence))


@dataclass(frozen=True, slots=True)
class FrozenScope:
    plan: Record
    scope: Record
    matrix: bytes
    delta: Fraction
    enabled: Literal[False] = field(init=False, default=False)
    clinical_release_allowed: Literal[False] = field(init=False, default=False)


def hold(g: Graph, h: Fields) -> None:
    if h["closure"]:
        closure = g.body(h["closure"])
        plan = g.body(g.body(closure["reservation"])["plan"])
        require(h["scope"] == plan["scope"], "SCOPE_CHANGED")
    require([g.value(e)["reason"] for e in h["evidence"]] == h["reasons"], "INPUT_MISMATCH")


BY_BODY: dict[str, Callable[[Graph, Fields], None]] = {
    "Scope": matrix.scope,
    "Plan": matrix.proposal,
    "EnrollmentReservation": lifecycle.reservation,
    "Intent": lifecycle.intent,
    "Debit": lifecycle.debit,
    "Start": observations.start,
    "Execution": observations.execution,
    "Assessment": adjudication.assessment,
    "Closure": lifecycle.closure,
    "Hold": hold,
}
BY_RECORD: dict[str, Callable[[Graph, Record], None]] = {
    "CaseInventory": lifecycle.inventory,
    "Shard": observations.shard,
    "ObservationSeal": observations.seal,
    "Judgment": adjudication.judgment,
}


def floors(g: Graph) -> None:
    """The independently supplied floor is never derived from submitted records."""
    for key, r in g.records.items():
        if r.name != "EnrollmentReservation":
            continue
        ordinal = r.payload["attempt"]
        require(ordinal in g.floors, "UNKNOWN_HISTORY")
        floor = g.floors[ordinal]
        require(floor["reservation"] == key, "UNKNOWN_HISTORY")
        require(
            (not floor["seal"] or floor["path"])
            and (not floor["path"] or floor["debit"])
            and (not floor["debit"] or floor["intent"])
            and (not floor["intent"] or floor["inventory"])
            and bool(floor["closed"]) == bool(floor["retained"]),
            "UNKNOWN_HISTORY",
        )
        for name, column in (
            ("CaseInventory", "inventory"),
            ("Intent", "intent"),
            ("Closure", "closed"),
        ):
            for record in g.records.values():
                if record.name == name and record.payload["reservation"] == key:
                    require(record.digest == floor[column], "UNKNOWN_HISTORY")
                    if name == "Closure":
                        body = record.payload
                        charge = g.value(body["charges"])
                        path = charge["path"]
                        require(
                            floor["seal"] == charge["seal"]
                            and floor["path"] == (path["content"] if path else None),
                            "UNKNOWN_HISTORY",
                        )
                        require(
                            body["intent"] == floor["intent"]
                            and body["debit"] == floor["debit"]
                            and (body["intent"] is not None or not floor["inventory"])
                            and g.value(body["charges"])["retained"] == floor["retained"],
                            "UNKNOWN_HISTORY",
                        )
        for record in g.records.values():
            if record.name == "Debit" and record.payload["intent"] == floor["intent"]:
                require(record.digest == floor["debit"], "UNKNOWN_HISTORY")
            if record.name == "ObservationSeal" and record.payload["debit"] == floor["debit"]:
                require(
                    record.digest == floor["seal"]
                    and g.value(record.payload["accounting"])["path"]["content"] == floor["path"],
                    "UNKNOWN_HISTORY",
                )


def reconcile(g: Graph) -> None:
    attempts = g.policy["attempts"]
    require(len(g.floors) <= len(attempts) <= 48, "UNKNOWN_HISTORY")
    require(
        len(attempts) <= attempts[0]["max_attempts"] <= 48
        and all(a["max_attempts"] == attempts[0]["max_attempts"] for a in attempts),
        "UNKNOWN_HISTORY",
    )
    partitions = {a["partition"] for a in attempts}
    require(
        all(
            d["partition"] not in partitions
            for key, d in g.files.items()
            if g.roles[key] == "%Discovery"
        ),
        "EXPOSURE_UNSAFE",
    )
    matrix.unique([k for a in attempts for k in (a["reservation"], a["partition"])])
    for identity, role in g.roles.items():
        if role == "%Capture":
            g.rows[identity[0]] = capture(g, g.files[identity])
        elif role == "%Enclosure":
            enc = g.files[identity]
            low, high, den = (
                int.from_bytes(g.data(enc[k]), "little") for k in ("low", "high", "denominator")
            )
            require(den and low <= high, "INPUT_MISMATCH")
    for r in g.records.values():
        if r.name in BY_BODY:
            BY_BODY[r.name](g, r.payload)
        elif r.name in BY_RECORD:
            BY_RECORD[r.name](g, r)
    floors(g)
    plans = [r.payload for r in g.records.values() if r.name == "Plan"]
    if plans:
        require(
            [x["attempt"] for x in plans] == list(range(1, len(attempts) + 1)), "UNKNOWN_HISTORY"
        )
    else:
        expected = attempts[-1]
        require(
            expected["scope"] in g.records
            and g.records[expected["scope"]].name == "Scope"
            and g.body(expected["scope"])["support_matrix"]["content"] == expected["matrix"],
            "SCOPE_CHANGED",
        )
    for kind in ("EnrollmentReservation", "Intent", "Debit", "Closure"):
        records = [r.payload for r in g.records.values() if r.name == kind]
        field_name = {
            "EnrollmentReservation": "attempt",
            "Intent": "reservation",
            "Debit": "intent",
            "Closure": "reservation",
        }[kind]
        matrix.unique([str(x[field_name]) for x in records])


def resolve(raw: bytes, schema: str, snapshot: Snapshot) -> tuple[Graph, Record]:
    record = decode_artifact(raw, snapshot.context, schema)
    g = Graph(snapshot)
    if record.digest not in g.raw:
        g = Graph(replace(snapshot, objects=(*snapshot.objects, (record.digest, raw))))
    require(g.record(record.digest, schema) == record, "INPUT_MISMATCH")
    reconcile(g)
    return g, record


def validate_artifact(raw: bytes, snapshot: Snapshot, schema: str) -> Record:
    """Reverify all reachable bytes. Supplies engineering evidence only."""
    return resolve(raw, schema, snapshot)[1]


def validate_plan(plan: bytes, snapshot: Snapshot) -> FrozenScope:
    g, r = resolve(plan, "Plan", snapshot)
    p = r.payload
    s = g.records[p["scope"]]
    return FrozenScope(
        r, s, g.data(s.payload["support_matrix"]), Fraction(*p["attempt_budget"]) / p["k"]
    )


def validate_capture(raw: bytes, snapshot: Snapshot) -> bytes:
    """Return the observed Result array as canonical bytes, never an admissible T00 plan."""
    d = descriptor("Capture", raw)
    g = Graph(snapshot)
    if d["content"] not in g.raw:
        g = Graph(replace(snapshot, objects=(*snapshot.objects, (d["content"], raw))))
    g.file(d, "Capture")
    require(g.data(d) == raw, "INPUT_MISMATCH")
    reconcile(g)
    return canonical(g.rows[d["content"]])


type Openings = tuple[tuple[str, bytes], ...]


def validate_judgment(
    seal: bytes, snapshot: Snapshot, read_openings: Callable[[], tuple[bytes, Openings]]
) -> Record:
    """Double validation at the isolation boundary. A bad seal never calls the reader."""
    _, original = resolve(seal, "ObservationSeal", snapshot)
    raw, extra = read_openings()
    j = decode_artifact(raw, snapshot.context, "Judgment")
    require(j.payload["seal"] == original.digest, "INPUT_MISMATCH")
    entries = snapshot.objects
    if not any(k == original.digest for k, _ in entries):
        entries = (*entries, (original.digest, seal))
    require(type(extra) is tuple and len(extra) <= 4096, "RESOURCE_LIMIT")
    return validate_artifact(raw, replace(snapshot, objects=entries + extra), "Judgment")


def resolve_scope(raw: bytes | None, snapshot: Snapshot) -> Record | Refused:
    """Missing evidence cannot be promoted to a fabricated Scope or Hold envelope."""
    g = Graph(snapshot)
    expected = g.policy["attempts"][-1]["scope"]
    if raw is None:
        return Refused(("REFERENCE_MISSING",), (expected,))
    try:
        return validate_artifact(raw, snapshot, "Scope")
    except Refusal as exc:
        if str(exc) != "REFERENCE_MISSING":
            raise
        return Refused(("REFERENCE_MISSING",), (expected,))
