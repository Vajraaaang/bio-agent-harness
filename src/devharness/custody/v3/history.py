"""Later domain events and deterministic projection recovery from the local custody journal."""

import sqlite3
from contextlib import closing

from . import domain, proofs, reduce
from .checkpoints.graph import State, digest
from .codec import (
    SAFE,
    Codec,
    Fields,
    Record,
    Refusal,
    canonical,
    digest_key,
    parse,
    require,
)
from .graph import Graph, Publication
from .ledger import (
    DB,
    SOURCES,
    TABLES,
    Database,
    Prefix,
    append,
    journal_digest,
    one,
    prefix,
    schema,
    stamp_event,
)
from .objects import Objects


def lookup(db: DB, key: str) -> bytes | None:
    row = db.execute("SELECT raw FROM envelopes WHERE digest=?", (key,)).fetchone()
    return bytes(row[0]) if row else None


def make_event(
    codec: Codec,
    current: Prefix,
    actor: str,
    event_id: str,
    entity: Record,
    entity_id: str,
    now: str,
) -> tuple[Record, Record, Record]:
    """The receipt or potential exposure enters the next prefix, never its own preimage."""
    body = codec.make(
        "EventBody",
        dict(
            entity=entity.digest,
            reasons=[],
            evidence=[],
            receipt=None,
            node=None,
            outbound=[],
            result=None,
        ),
    )
    domain = codec.context.privacy_domain_id
    command = codec.make(
        "Command",
        dict(
            principal_id=actor,
            scope_id=domain,
            study_id=domain,
            idempotency_key=event_id,
            expected_revision=current.sequence,
            verb="record",
            payload=body.digest,
        ),
    )
    event = codec.make(
        "Event",
        dict(
            event_id=event_id,
            domain_sequence=current.sequence + 1,
            previous_event_sha256=current.event,
            command_sha256=command.digest,
            actor_id=actor,
            study_id=None,
            entity_id=entity_id,
            entity_revision=current.sequence + 1,
            event_kind="disclosure_recorded" if entity.name == "Exposure" else "state_changed",
            payload=body.digest,
            created_at=now,
        ),
    )
    return body, command, event


def anchor_evidence(
    db: DB, g: Graph, entry: Fields, current: Prefix, authority: proofs.ProofPort | None = None
) -> proofs.Verified:
    """Resolve the committed winner independently of the proposed anchor event."""
    data = entry["data"]
    receipt = g.body(data["subject"], "WitnessReceipt")
    request = receipt["append_digest"]
    pending = one(db, "SELECT commit_key,publication FROM outbox WHERE request=?", request)
    commit = pending["commit_key"]
    prior = Graph(
        g.codec,
        g.objects,
        {commit: "AtomicCommit", request: "WitnessAppend"},
        (),
        lambda k: lookup(db, k),
    )
    pub = Publication(prior, commit, request)
    require(pub.commit["publication"] == pending["publication"], "PREFIX_DIVERGENCE")
    published = one(db, "SELECT journaled FROM events WHERE digest=?", pub.commit["event"])[0]
    require(pub.event["created_at"] <= published <= entry["time"], "ANCHOR_REQUIRED")
    evaluation = proofs.AnchorEvaluation(
        commit,
        request,
        data["event"],
        current.event,
        current.sequence + 1,
        entry["actor"],
        pub.command["scope_id"],
        pub.command["expected_revision"],
        pub.inv["dependency_versions"],
        pub.task["id"],
        pub.pub["id"],
        pub.task["revision"],
        entry["time"],
        data["subject"],
        pending["publication"],
    )
    if authority is None:
        require(type(data["proofs"]) is str, "ANCHOR_REQUIRED")
        raw = data["proofs"].encode()
    else:
        raw = authority.anchor_proof(evaluation)
    verified = proofs.verify(pub, evaluation, raw)
    g.files.update(prior.files)
    return verified


def transition(
    db: DB, g: Graph, entry: Fields, current: Prefix, verified: proofs.Verified | None = None
) -> None:
    data = entry["data"]
    subject = g.records[data["subject"]]
    body = subject.payload
    if entry["action"] == "anchor":
        require(subject.name == "WitnessReceipt", "WRONG_DOMAIN")
        if verified is None:
            verified = anchor_evidence(db, g, entry, current)
        require(verified.raw.decode() == data["proofs"], "ANCHOR_REQUIRED")
        db.executemany("INSERT INTO guard_proofs VALUES(?,?,?,?,?,?)", verified.rows)
        request = body["append_digest"]
        a = g.body(request, "WitnessAppend")
        require(
            a["domain_sequence"] == current.ordinal + 1
            and a["expected_previous_digest"] == current.witness,
            "PREFIX_DIVERGENCE",
        )
        pending = one(db, "SELECT * FROM outbox WHERE request=? AND receipt IS NULL", request)
        identifier = pending["intent"]
        require(a["intent_id"] == identifier, "PREFIX_DIVERGENCE")
        db.execute(
            "INSERT INTO anchors VALUES(?,?,?,?)",
            (current.ordinal + 1, subject.digest, request, current.sequence + 1),
        )
        db.execute("UPDATE outbox SET receipt=? WHERE request=?", (subject.digest, request))
        result = db.execute(
            """UPDATE winners SET status='ANCHORED' WHERE publication=?
            AND status='COMMITTED_RESTRICTED'""",
            (pending["publication"],),
        )
        require(result.rowcount == 1, "INVALID_TRANSITION")
    else:
        require(subject.name == "Exposure", "WRONG_DOMAIN")
        require(body["status"] == "potential", "INVALID_TRANSITION")
        require(body["created_at"] <= entry["time"], "INVALID_RESULT")
        require(g.available[data["subject"]] <= body["created_at"], "PREFIX_DIVERGENCE")
        identifier = body["id"]
        seq = one(db, "SELECT coalesce(max(seq),0)+1 FROM exposures")[0]
        require(
            body["sequence"] == seq
            and body["domain_id"] == g.codec.context.privacy_domain_id
            and g.body(data["root"], "ExposureRoot")
            == dict(sequence=seq, previous=current.exposure, exposures=[subject.digest]),
            "PREFIX_DIVERGENCE",
        )
        db.execute(
            "INSERT INTO exposures VALUES(?,?,?,?,?)",
            (seq, identifier, subject.digest, data["root"], current.sequence + 1),
        )
    _, command, event = make_event(
        g.codec, current, entry["actor"], data["event_id"], subject, identifier, entry["time"]
    )
    require(data["event"] == event.digest, "PREFIX_DIVERGENCE")
    reduce.persist(db, g)
    db.execute(
        "INSERT INTO commands VALUES(?,?,?,?,?)",
        (*reduce.command_key(command.payload), command.digest, event.digest),
    )
    db.execute(
        "INSERT INTO recordings VALUES(?,?,?,?)",
        (data["event_id"], entry["actor"], entry["action"], subject.digest),
    )
    reduce.event(db, event.digest, event.payload)


def _apply(db: DB, entry: Fields, codec: Codec, objects: Objects, initial: Prefix) -> None:
    current = prefix(db, initial)
    if type(entry) is not dict or entry.get("action") not in ("publish", "anchor", "exposure"):
        reduce.control(db, entry, current.position + 1, codec)
        append(db, entry)
        return
    reduce.validate_entry(codec, entry)
    data = entry["data"]
    op = entry["action"]

    def fetch(key: str) -> bytes | None:
        return bytes(one(db, "SELECT raw FROM live.envelopes WHERE digest=?", key)[0])

    if op == "publish":
        graph = Graph(
            codec,
            objects,
            {data["commit"]: "AtomicCommit", data["append"]: "WitnessAppend"},
            (),
            fetch,
            prior=lambda k: lookup(db, k),
        )
        checked = Publication(graph, data["commit"], data["append"])
        require(not reduce.replay(db, checked), "KEY_CONFLICT")
        reduce.check_scope(db, checked)
        request = proofs.Evaluation.for_commit(checked, entry["actor"], entry["time"])
        require(type(data["proofs"]) is str, "INVALID_SCHEMA")
        verified = proofs.verify(checked, request, data["proofs"].encode())
        reduce.publish(db, checked, current, initial, entry, verified)
    else:
        roots = {data["event"]: "Event"}
        if op == "exposure":
            roots[data["root"]] = "ExposureRoot"
        transition(
            db,
            Graph(codec, objects, roots, (), fetch, prior=lambda k: lookup(db, k)),
            entry,
            current,
        )
    stamp_event(db, entry, data["journaled_at"])
    append(db, entry)


def _walk(db: DB, owner: Database, codec: Codec, objects: Objects, retained: Prefix) -> None:
    require(type(retained) is Prefix, "UNKNOWN_HISTORY")
    for count in (retained.sequence, retained.ordinal, retained.position):
        require(type(count) is int and 0 <= count <= SAFE, "UNKNOWN_HISTORY")
    for key in (
        retained.event,
        retained.execution,
        retained.exposure,
        retained.witness,
        retained.budget,
        retained.journal,
    ):
        digest_key(key)
    checkpoints = State(digest(codec.context.privacy_domain_id.encode()))
    matched = retained == owner.initial
    pos = 0
    head = owner.initial.journal
    if retained.position == 0:
        require(retained == owner.initial, "PREFIX_DIVERGENCE")
    pending = False
    for row in db.execute("SELECT * FROM live.history ORDER BY position"):
        pos += 1
        require(row["position"] == pos and row["previous"] == head, "PREFIX_DIVERGENCE")
        raw = row["body"]
        head = journal_digest(head, raw)
        require(head == row["digest"], "PREFIX_DIVERGENCE")
        entry = parse(raw)
        require(canonical(entry) == raw, "INVALID_SCHEMA")
        require(not pending or entry["action"] == "publish", "UNKNOWN_HISTORY")
        pending = entry["action"] == "scheduled"
        _apply(db, entry, codec, objects, owner.initial)
        if entry["action"] == "domain" and entry["data"]["namespace"] == domain.ELIGIBILITY:
            data = entry["data"]
            raw_delta = data["payload"].encode()
            snapshot = parse(raw_delta).get("dependencies")
            if snapshot is not None:
                require(
                    domain.versions_digest(db, checkpoints.entities()) == snapshot,
                    "SNAPSHOT_MISMATCH",
                )
            checkpoints.replay(data["revision"] + 1, entry["actor"], raw_delta)
        if pos == retained.position:
            matched = retained == prefix(db, owner.initial)
            require(matched, "PREFIX_DIVERGENCE")
    require(matched and not pending, "UNKNOWN_HISTORY")
    require(
        tuple(one(db, "SELECT position,head FROM live.metadata")) == (pos, head), "UNKNOWN_HISTORY"
    )


def _rebuild(owner: Database, codec: Codec, objects: Objects, retained: Prefix) -> None:
    # A private disk-backed scratch database keeps the verification walk off the WAL writer.
    with closing(sqlite3.connect("", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        schema(db, SOURCES | TABLES)
        db.execute(
            "INSERT INTO metadata VALUES(1,?,?,0,?,NULL,0)",
            (owner.context, str(owner.root), owner.initial.journal),
        )
        db.execute("ATTACH DATABASE ? AS live", (owner.path.as_uri() + "?mode=ro",))
        require(one(db, "PRAGMA live.integrity_check")[0] == "ok", "UNKNOWN_HISTORY")

        def ddl(which: str) -> list[tuple[str, str]]:
            return [
                (row[0], row[1])
                for row in db.execute(
                    f"SELECT name,sql FROM {which}.sqlite_master "
                    "WHERE sql IS NOT NULL ORDER BY name"
                )
            ]

        require(ddl("main") == ddl("live"), "UNKNOWN_HISTORY")
        _walk(db, owner, codec, objects, retained)
        repair = []
        for name in (*TABLES, "envelopes"):
            delta = f"SELECT * FROM live.{name} EXCEPT SELECT * FROM main.{name}"
            require(db.execute(delta).fetchone() is None, "PREFIX_DIVERGENCE")
            if (
                one(db, f"SELECT count(*) FROM main.{name}")[0]
                != one(db, f"SELECT count(*) FROM live.{name}")[0]
            ):
                require(name != "envelopes", "REFERENCE_MISSING")
                repair.append(name)
        if repair:
            with owner.write("repair") as writer:
                for name in repair:
                    writer.execute(f"DELETE FROM {name}")
                    cursor = db.execute(f"SELECT * FROM main.{name}")
                    marks = ",".join("?" for _ in cursor.description)
                    writer.executemany(f"INSERT INTO {name} VALUES ({marks})", cursor)


def recover(owner: Database, codec: Codec, objects: Objects, retained: Prefix | None) -> None:
    """Caller holds the exclusive pin. No retained evidence means no trusted recovery."""
    try:
        if retained is None:
            raise Refusal("UNKNOWN_HISTORY")
        _rebuild(owner, codec, objects, retained)
    except (Refusal, OSError, sqlite3.DatabaseError, KeyError, TypeError, ValueError) as exc:
        owner.quarantine(str(exc) if isinstance(exc, Refusal) else "UNKNOWN_HISTORY")
        raise Refusal("UNKNOWN_HISTORY") from exc
