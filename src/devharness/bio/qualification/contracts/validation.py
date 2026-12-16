"""Public development-only boundaries. No approvals, grants or capability arguments."""

from collections.abc import Callable
from dataclasses import dataclass, field, replace
from fractions import Fraction
from typing import Literal

from devharness.custody.v3.codec import Fields, Record, Refusal, canonical, require

from . import adjudication, history, lifecycle, lineage, matrix, observations
from .capture import capture
from .graph import Graph, Snapshot
from .wire import FIELDS, decode_artifact, descriptor, original, sha, shape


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
    notes = [g.value(e) for e in h["evidence"]]
    require(
        sorted({n["reason"] for n in notes}) == h["reasons"]
        and all(n["count"] == len(notes) and n["ordinal"] == i for i, n in enumerate(notes, 1)),
        "INPUT_MISMATCH",
    )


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


def projection(g: Graph, key: str) -> bytes:
    plan = g.body(key)
    s = g.body(plan["scope"])
    public = {k: plan[k] for k in FIELDS["PublicPlan"] if k != "cells"}
    public["cells"] = [
        {k: cell[k] for k in FIELDS["PublicCell"]} for cell in matrix.observation_order(plan)
    ]
    visible = {k: s[k] for k in FIELDS["PublicScope"] if k != "generator_version"}
    visible["generator_version"] = g.value(s["generator"])["version"]
    prefix = dict(g.policy, attempts=g.policy["attempts"][: plan["attempt"]])
    require(
        prefix["attempts"][-1]["public"] == sha(canonical([key, public, visible])), "SCOPE_CHANGED"
    )
    return canonical(
        dict(
            domain=g.policy["domain"],
            workspace=g.policy["workspace"],
            account=g.policy["account"],
            policy=sha(canonical(prefix)),
            plan=key,
            projected=public,
            scope=visible,
        )
    )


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
            (floor["debit"] is not None) == (floor["disposition"] == "CONFIRMED")
            and (floor["evidence"] is not None) == (floor["disposition"] in ("NONE", "DENIED")),
            "UNKNOWN_HISTORY",
        )
        if not g.view:
            require(floor["freeze"] == sha(projection(g, r.payload["plan"])), "UNKNOWN_HISTORY")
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
                            bool(body["assessment"]) == bool(floor["review"]), "UNKNOWN_HISTORY"
                        )
                        require(
                            floor["seal"] == charge["seal"]
                            and floor["path"] == (path["content"] if path else None),
                            "UNKNOWN_HISTORY",
                        )
                        require(
                            body["intent"] == floor["intent"]
                            and body["debit"] == floor["debit"]
                            and charge["acceptance"] == floor["disposition"]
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
            if r.name == "Plan":
                projection(g, r.digest)
        elif r.name in BY_RECORD:
            BY_RECORD[r.name](g, r)
    floors(g)
    lineage.influence(g)
    plans = [r.payload for r in g.records.values() if r.name == "Plan"]
    if g.view:
        require(
            not plans
            and len([r for r in g.records.values() if r.name == "EnrollmentReservation"]) == 1,
            "UNKNOWN_HISTORY",
        )
        matrix.scope(g, g.view["scope"])
    elif plans:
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
    require(snapshot.view is None or schema == "ObservationSeal", "FORBIDDEN")
    record = decode_artifact(raw, snapshot.context, schema)
    g = Graph(snapshot)
    if record.digest not in g.raw:
        g = Graph(replace(snapshot, objects=(*snapshot.objects, (record.digest, raw))))
    require(g.record(record.digest, schema) == record, "INPUT_MISMATCH")
    reconcile(g)
    if not g.view and (
        schema in ("ObservationSeal", "Judgment", "Assessment", "Closure", "Hold")
        or any(r.name == "Closure" for r in g.records.values())
    ):
        check_history(g, None)
    return g, record


def validate_artifact(raw: bytes, snapshot: Snapshot, schema: str) -> Record:
    """Reverify all reachable bytes. Supplies engineering evidence only."""
    if schema == "ObservationSeal":
        return validate_seal(raw, snapshot)
    return resolve(raw, schema, snapshot)[1]


def validate_plan(plan: bytes, snapshot: Snapshot) -> FrozenScope:
    g, r = resolve(plan, "Plan", snapshot)
    p = r.payload
    s = g.records[p["scope"]]
    return FrozenScope(
        r, s, g.data(s.payload["support_matrix"]), Fraction(*p["attempt_budget"]) / p["k"]
    )


def freeze_view(plan: bytes, snapshot: Snapshot) -> bytes:
    """Custodian only. Check the complete matrix and produce the value to retain before drawing."""
    g, record = resolve(plan, "Plan", snapshot)
    return projection(g, record.digest)


def journal_keys(g: Graph) -> tuple[set[int], set[int]]:
    starts = {
        value["journal"]["revision"] for key, value in g.files.items() if g.roles[key] == "%Capture"
    }
    return starts, starts | {k + 1 for k in starts}


def restrict_seal(seal: bytes, snapshot: Snapshot) -> Snapshot:
    """Custodian export. Hand only this returned immutable snapshot to the observation reader."""
    full, record = resolve(seal, "ObservationSeal", snapshot)
    plan = full.body(record.payload["inventory"])["plan"]
    public = replace(snapshot, view=projection(full, plan))
    limited, _ = resolve(seal, "ObservationSeal", public)
    subjects, journal = journal_keys(limited)
    return replace(
        public,
        objects=tuple((k, limited.raw[k]) for k in sorted(limited.used)),
        subjects=tuple(canonical(limited.subjects[k]) for k in sorted(subjects)),
        journal=tuple((k, *limited.journal[k]) for k in sorted(journal)),
    )


def validate_seal(seal: bytes, snapshot: Snapshot) -> Record:
    """No access to the complete freeze or truth. Reject even unreferenced extra objects."""
    require(snapshot.view is not None, "UNKNOWN_HISTORY")
    g, record = resolve(seal, "ObservationSeal", snapshot)
    current = g.floors[len(g.floors)]
    require(not current["closed"] or current["review"], "UNKNOWN_HISTORY")
    subjects, journal = journal_keys(g)
    history.prefix(g, len(g.floors))
    span = g.floors[len(g.floors)]["span"]
    require(journal == set(range(span["first"], span["last"] + 1)), "JOURNAL_GAP")
    require(
        g.used == g.raw.keys() and g.journal.keys() == journal and g.subjects.keys() == subjects,
        "FORBIDDEN",
    )
    return record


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
type Journal = tuple[tuple[int, str, bytes], ...]


@dataclass(frozen=True, slots=True)
class HistoricalCut:
    """Independently retained earlier host records. Never part of an observation export."""

    ordinal: int
    closure: str
    journal: Journal
    subjects: tuple[bytes, ...]


@dataclass(frozen=True, slots=True)
class OpenedJudgment:
    raw: bytes
    objects: Openings
    history: tuple[HistoricalCut, ...] = ()


def restore(snapshot: Snapshot, opened: OpenedJudgment) -> tuple[Snapshot, dict[int, list[int]]]:
    require(
        type(opened.history) is tuple and len(opened.history) < len(snapshot.floors),
        "UNKNOWN_HISTORY",
    )
    require(
        type(opened.objects) is tuple and len(snapshot.objects) + len(opened.objects) <= 4096,
        "RESOURCE_LIMIT",
    )
    journal: list[tuple[int, str, bytes]] = []
    subjects: list[bytes] = []
    supplied: dict[int, list[int]] = {}
    last = 0
    for cut in opened.history:
        require(
            type(cut) is HistoricalCut
            and type(cut.ordinal) is int
            and last < cut.ordinal < len(snapshot.floors)
            and type(cut.closure) is str
            and type(cut.journal) is tuple
            and type(cut.subjects) is tuple
            and 0 < len(cut.subjects) <= len(cut.journal) <= 2 * len(cut.subjects),
            "UNKNOWN_HISTORY",
        )
        require(len(journal) + len(cut.journal) + len(snapshot.journal) <= 4096, "RESOURCE_LIMIT")
        floor = original(snapshot.floors[cut.ordinal - 1])
        require(
            floor["closed"] == cut.closure and floor["closed"] and floor["path"], "UNKNOWN_HISTORY"
        )
        last = cut.ordinal
        journal.extend(cut.journal)
        subjects.extend(cut.subjects)
        supplied[last] = [len(journal) - len(cut.journal), len(journal)]
    full = replace(
        snapshot,
        view=None,
        objects=snapshot.objects + opened.objects,
        journal=tuple(journal) + snapshot.journal,
        subjects=tuple(subjects) + snapshot.subjects,
    )
    return full, supplied


def check_history(g: Graph, supplied: dict[int, list[int]] | None) -> None:
    expected: dict[int, list[tuple[int, int]]] = {}
    for record in g.records.values():
        if record.name == "Closure" and record.payload["debit"]:
            for pair in history.orphan_entries(g, record.payload):
                ordinal = g.body(record.payload["debit"])["ordinal"]
                expected.setdefault(ordinal, []).append(pair)
        if record.name != "Execution" or not record.payload["capture"]:
            continue
        e = record.payload
        ordinal = g.body(g.body(e["start"])["debit"])["ordinal"]
        rev = g.value(e["capture"])["journal"]["revision"]
        expected.setdefault(ordinal, []).append((rev, rev + 1))
    current = len(g.floors)
    if supplied is not None:
        require(set(supplied) == set(expected) - {current}, "UNKNOWN_HISTORY")
    revisions: list[int] = []
    starts = []
    for ordinal in range(1, current + 1):
        begin = len(revisions)
        if g.floors[ordinal]["reservation"] not in g.records:
            continue
        history.prefix(g, ordinal)
        for rev, end in sorted(expected.get(ordinal, [])):
            starts.append(rev)
            revisions.extend(range(rev, end + 1))
        span = g.floors[ordinal]["span"]
        require(revisions[begin:] == list(range(span["first"], span["last"] + 1)), "JOURNAL_GAP")
        if ordinal in expected and ordinal != current and supplied is not None:
            require(supplied[ordinal] == [begin, len(revisions)], "UNKNOWN_HISTORY")
    require(
        revisions == sorted(revisions) == list(g.journal) and starts == list(g.subjects),
        "UNKNOWN_HISTORY",
    )


def validate_judgment(
    seal: bytes,
    snapshot: Snapshot,
    read_openings: Callable[[], OpenedJudgment | tuple[bytes, Openings]],
) -> Record:
    """No prior journal, subject or opening is read until the restricted seal verifies."""
    validated = validate_seal(seal, snapshot)
    result = read_openings()
    if isinstance(result, OpenedJudgment):
        opened = result
    else:
        require(type(result) is tuple and len(result) == 2)
        opened = OpenedJudgment(*result)
    j = decode_artifact(opened.raw, snapshot.context, "Judgment")
    require(j.payload["seal"] == validated.digest, "INPUT_MISMATCH")
    if not any(k == validated.digest for k, _ in snapshot.objects):
        snapshot = replace(snapshot, objects=(*snapshot.objects, (validated.digest, seal)))
    full, supplied = restore(snapshot, opened)
    g, verified = resolve(opened.raw, "Judgment", full)
    check_history(g, supplied)
    plan = g.body(validated.payload["inventory"])["plan"]
    require(projection(g, plan) == snapshot.view, "SCOPE_CHANGED")
    return verified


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


@dataclass(frozen=True, slots=True)
class DevelopmentDisposition:
    assessment: str
    decision: Literal["FAIL", "HOLD"]
    reasons: tuple[str, ...]
    enabled: Literal[False] = field(default=False, init=False)
    authority: Literal["NONE"] = field(default="NONE", init=False)
    estimator_qualification: Literal["NOT_EVALUATED"] = field(default="NOT_EVALUATED", init=False)
    clinical_release_allowed: Literal[False] = field(default=False, init=False)


def assessment_disposition(
    raw: bytes, snapshot: Snapshot, *, as_of: str | None = None
) -> DevelopmentDisposition:
    """Return a disabled status, distinguishing observed defects from absent certification."""
    g, record = resolve(raw, "Assessment", snapshot)
    a = record.payload
    reasons = set(g.value(a["diagnostic_evidence"])["violations"])
    planning = g.value(a["planning"])
    if planning["status"] == "UNRESOLVED":
        reasons.add("UNCERTIFIED_PLANNING")
    else:
        reasons.add("INSUFFICIENT_PRECISION")
    if any(g.value(x["exact_check"])["status"] == "UNRESOLVED" for x in a["limits"]):
        reasons.add("UNCERTIFIED_LIMIT")
    roster = g.value(a["roster"])
    if as_of is not None:
        shape("T", as_of)
        require(as_of >= roster["instant"], "UNKNOWN_HISTORY")
        for subject in roster["subjects"]:
            if subject["expires"] <= as_of:
                reasons.add("EXPIRED")
            if subject["revoked"] and subject["revoked"] <= as_of:
                reasons.add("REVOKED")
    reasons.add("AUTHORITY_UNAVAILABLE")
    return DevelopmentDisposition(record.digest, a["decision"], tuple(sorted(reasons)))
