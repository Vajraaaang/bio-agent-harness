"""One reducer for live writes and historical reconstruction. Never rerun live policy on history."""

import json
from hashlib import sha256
from hmac import compare_digest

from . import domain, lineage
from .codec import SAFE, Codec, Fields, Refusal, canonical, digest_key, require, timestamp
from .graph import Graph, Publication
from .ledger import DB, Authority, Binding, Prefix, one
from .proofs import Verified

SCHEDULER = "scheduler.v1"
FENCES = {"CANCEL_REQUESTED", "FAILED", "ABSTAINED", "SUPERSEDED"}


def binding_data(codec: Codec, binding: Binding) -> Fields:
    payload: Fields = {}
    for name, raw in (
        ("Task", binding.task),
        ("Attempt", binding.attempt),
        ("Lease", binding.lease),
        ("DependencyVersions", binding.versions),
    ):
        record = codec.decode(raw)
        require(record.name == name, "WRONG_DOMAIN")
        payload[name] = record.payload
    codec.validate("U", binding.revision)
    payload.update(
        invocation=digest_key(binding.invocation),
        revision=binding.revision,
        input_manifest=digest_key(binding.input_manifest)
        if binding.input_manifest is not None
        else None,
        vector=codec.decode(binding.versions).digest,
    )
    return payload


def bind(db: DB, b: Fields, epoch: int, now: str) -> None:
    t, a, lease = b["Task"], b["Attempt"], b["Lease"]
    require(
        t["state"] == "STAGING"
        and t["publication_id"] is None
        and not t["reasons"]
        and a["outcome"] is None
        and a["backend"] != "tes",
        "INVALID_TRANSITION",
    )
    require(
        t["id"] == a["task_id"] == lease["task_id"]
        and t["revision"] == a["task_revision"] == lease["revision"]
        and t["generation"] == a["task_generation"] == lease["generation"]
        and t["attempt_id"] == a["id"] == lease["attempt_id"]
        and a["coordinator_epoch"] == lease["epoch"] == epoch
        and a["worker_id"] == lease["worker_id"]
        and a["lease_token_digest"] == lease["token_digest"]
        and a["started_at"]
        <= lease["heartbeat"]
        <= now
        < a["lease_expires_at"]
        == lease["expires_at"],
        "STALE_LEASE",
    )
    entries = b["DependencyVersions"]["entries"]
    ids = [row["entity_id"] for row in entries]
    require(ids == sorted(set(ids)), "DUPLICATE_ID")
    for row in entries:
        pair = (row["entity_id"], row["revision"])
        db.execute("INSERT OR IGNORE INTO versions VALUES(?,?)", pair)
        require(
            one(db, "SELECT revision FROM versions WHERE entity=?", pair[0])[0] == pair[1],
            "SNAPSHOT_MISMATCH",
        )
    existing = db.execute(
        "SELECT * FROM tasks WHERE task=? AND revision=?", (t["id"], t["revision"])
    ).fetchone()
    if existing:
        prior = json.loads(existing["binding"])
        require(
            existing["state"] == "STAGING"
            and not db.execute(
                "SELECT 1 FROM barriers WHERE attempt=?", (existing["attempt"],)
            ).fetchone()
            and prior["Attempt"]["coordinator_epoch"] < epoch
            and a["attempt_number"] == prior["Attempt"]["attempt_number"] + 1
            and t["generation"] > prior["Task"]["generation"]
            and all(prior["Task"][k] == t[k] for k in ("workflow", "plan", "step_id"))
            and prior["invocation"] == b["invocation"],
            "ATTEMPT_CONFLICT",
        )
        db.execute(
            "UPDATE tasks SET attempt=?,binding=? WHERE task=? AND revision=?",
            (a["id"], canonical(b), t["id"], t["revision"]),
        )
    else:
        db.execute(
            "INSERT INTO tasks VALUES(?,?,?,?,?,?,?)",
            (
                t["id"],
                t["revision"],
                t["workflow"],
                t["step_id"],
                t["state"],
                a["id"],
                canonical(b),
            ),
        )
    db.execute(
        "INSERT INTO attempts VALUES(?,?,?,?,?,NULL)",
        (a["id"], t["id"], a["attempt_number"], a["lease_token_digest"], canonical(a)),
    )


# Canonical JSON alone does not establish a valid journal operation.
# All live controls and their replay pass through the same closed shapes.
SHAPES = {
    "domain": {"namespace": "S", "revision": "U", "version": "Positive", "payload": "S"},
    "hold": {"key": "D", "expiry": "T", "attempt_id": "I?", "retain_until": "T"},
    "register": {"entity": "I", "revision": "U"},
    "takeover": {"epoch": "Positive"},
    "advance": {"entity": "I", "revision": "U"},
    "fence": {
        "task": "I",
        "attempt": "I",
        "revision": "Positive",
        "state": "TaskState",
        "code": "RefusalCode",
    },
    "refuse": {"operation": "S", "subject": "D", "code": "RefusalCode"},
    "bind": {
        "Task": "Task",
        "Attempt": "Attempt",
        "Lease": "Lease",
        "DependencyVersions": "DependencyVersions",
        "revision": "U",
        "invocation": "D",
        "input_manifest": "D?",
        "vector": "D",
    },
    "publish": {"journaled_at": "T", "commit": "D", "append": "D", "proofs": "S"},
    "anchor": {"journaled_at": "T", "event": "D", "event_id": "I", "subject": "D", "proofs": "S"},
    "exposure": {"journaled_at": "T", "event": "D", "event_id": "I", "subject": "D", "root": "D"},
}


SHAPES["scheduled"] = SHAPES["bind"] | {"schedule_revision": "Positive", "head": "D"}


def validate_entry(codec: Codec, entry: Fields) -> None:
    require(type(entry) is dict and set(entry) == {"action", "actor", "time", "data"})
    codec.validate("I", entry["actor"])
    timestamp(entry["time"])
    op, data = entry["action"], entry["data"]
    require(type(op) is str and op in SHAPES, "UNKNOWN_VERSION")
    shape = SHAPES[op]
    require(type(data) is dict and data.keys() == shape.keys())
    for field, kind in shape.items():
        value = data[field]
        if kind.endswith("?") and value is None:
            continue
        if kind in ("Task", "Attempt", "Lease", "DependencyVersions"):
            # Decode the complete snapshot with the original envelope context,
            # including calendar, ordering and conditional checks.
            record = codec.make(kind, value)
            if kind == "DependencyVersions":
                require(value["domain_id"] == codec.context.privacy_domain_id, "WRONG_DOMAIN")
                require(data["vector"] == record.digest, "SNAPSHOT_MISMATCH")
        else:
            codec.validate(kind.removesuffix("?"), value)
            if kind in ("U", "Positive"):
                require(type(value) is int)
    if op == "hold":
        require(entry["actor"] == codec.context.privacy_domain_id, "WRONG_DOMAIN")
        timestamp(data["expiry"])
    if op in ("advance", "takeover"):
        require(data["epoch" if op == "takeover" else "revision"] < SAFE)


def retention_expiry(db: DB, retain_until: str, attempt_id: str | None) -> str:
    """Derive the floor from the original binding, including after takeover."""
    requested = timestamp(retain_until)
    if attempt_id is None:
        return requested
    attempt = one(db, "SELECT original FROM attempts WHERE id=?", attempt_id)
    return max(requested, timestamp(json.loads(attempt[0])["lease_expires_at"]))


def schedule_delta(db: DB, data: Fields, epoch: int, now: str) -> None:
    change = json.loads(data["payload"])
    require(
        type(change) is dict
        and change.get("version") == "scheduler/1"
        and type(change.get("epoch")) is int
        and change["epoch"] == epoch
        and change.get("head") == one(db, "SELECT head FROM metadata")[0]
        and timestamp(change.get("time", "")) <= now,
        "STALE_REVISION",
    )
    if not data["revision"]:
        require(not domain.read(db, "authority")[0], "WITNESS_UNCERTAIN")
        require(not db.execute("SELECT 1 FROM tasks LIMIT 1").fetchone(), "SCOPE_FENCED")


def scheduled_binding(db: DB, data: Fields, actor: str) -> None:
    t, a = data["Task"], data["Attempt"]
    row = one(
        db,
        """SELECT actor,payload FROM domain_records WHERE namespace=?
        AND json_extract(CAST(payload AS TEXT),'$.item.id')=? ORDER BY revision DESC LIMIT 1""",
        SCHEDULER,
        t["id"],
    )
    job = json.loads(row[1])["item"]
    attempt = job["attempt"]
    require(
        row[0] == actor
        and job["state"] == "STAGING"
        and job["reserved"] is True
        and job["workflow"] == t["workflow"]
        and job["step"] == t["step_id"]
        and job["invocation"]["key"] == data["invocation"]
        and attempt["id"] == a["id"]
        and attempt["number"] == a["attempt_number"]
        and attempt["number"] == t["generation"]
        and attempt["worker"] == a["worker_id"]
        and attempt["reservation"] == t["reservation_id"]
        and attempt["epoch"] == a["coordinator_epoch"]
        and attempt["token"] == a["lease_token_digest"]
        and attempt["start"] == a["started_at"]
        and attempt["expiry"] == a["lease_expires_at"]
        and attempt["heartbeat"] == data["Lease"]["heartbeat"],
        "STALE_LEASE",
    )


def control(db: DB, entry: Fields, pos: int, codec: Codec) -> None:
    validate_entry(codec, entry)
    op, data = entry["action"], entry["data"]
    epoch = one(db, "SELECT epoch FROM coordinator")[0]
    if op == "hold":
        require(
            data["expiry"] == retention_expiry(db, data["retain_until"], data["attempt_id"]),
            "STALE_LEASE",
        )
        db.execute(
            """INSERT INTO holds VALUES(?,?) ON CONFLICT(digest)
                           DO UPDATE SET expiry=max(expiry,excluded.expiry)""",
            (digest_key(data["key"]), data["expiry"]),
        )
    elif op == "domain":
        if data["namespace"] == SCHEDULER:
            schedule_delta(db, data, epoch, entry["time"])
        domain.apply(db, data, entry["actor"], pos)
    elif op == "register":
        db.execute("INSERT OR IGNORE INTO versions VALUES(?,?)", (data["entity"], data["revision"]))
        require(
            one(db, "SELECT revision FROM versions WHERE entity=?", data["entity"])[0]
            == data["revision"],
            "SNAPSHOT_MISMATCH",
        )
    elif op == "scheduled":
        require(
            data["schedule_revision"] == domain.read(db, SCHEDULER)[0]
            and data["head"] == one(db, "SELECT head FROM metadata")[0],
            "STALE_REVISION",
        )
        scheduled_binding(db, data, entry["actor"])
        bind(db, data, epoch, entry["time"])
    elif op == "bind":
        require(not domain.read(db, SCHEDULER)[0], "SCOPE_FENCED")
        bind(db, data, epoch, entry["time"])
    elif op == "takeover":
        require(epoch == data["epoch"], "STALE_REVISION")
        db.execute("UPDATE coordinator SET epoch=epoch+1")
    elif op == "advance":
        changed = db.execute(
            "UPDATE versions SET revision=revision+1 WHERE entity=? AND revision=?",
            (data["entity"], data["revision"]),
        )
        require(changed.rowcount == 1, "STALE_REVISION")
    elif op == "fence":
        require(data["state"] in FENCES, "INVALID_TRANSITION")
        identity = (data["attempt"], data["task"], data["revision"])
        require(
            db.execute(
                """SELECT 1 FROM tasks WHERE attempt=? AND task=? AND revision=?
                           AND state='STAGING'""",
                identity,
            ).fetchone(),
            "STALE_REVISION",
        )
        db.execute(
            "INSERT INTO barriers VALUES(?,?,?,?,?,?,?)",
            (*identity, data["state"], data["code"], entry["actor"], pos),
        )
    elif op == "refuse":
        require(
            data["operation"]
            in (
                "domain",
                "register",
                "bind",
                "advance",
                "takeover",
                "fence",
                "publish",
                "anchor",
                "observe",
            )
        )
        db.execute(
            "INSERT INTO refusals VALUES(?,?,?,?,?)",
            (pos, entry["actor"], data["operation"], data["subject"], data["code"]),
        )
    else:
        raise Refusal("UNKNOWN_VERSION")


def command_key(command: Fields) -> tuple[str, str, str]:
    return command["principal_id"], command["scope_id"], command["idempotency_key"]


def replay(db: DB, p: Publication) -> bool:
    row = db.execute(
        "SELECT digest,result FROM commands WHERE principal=? AND scope=? AND key=?",
        command_key(p.command),
    ).fetchone()
    if row is None:
        return False
    require(row["digest"] == p.receipt["command"], "KEY_CONFLICT")
    require(row["result"] == p.key, "INVALID_RESULT")
    expected = one(db, "SELECT request FROM outbox WHERE publication=?", p.commit["publication"])
    require(expected[0] == p.append_key, "PREFIX_DIVERGENCE")
    return True


def check_scope(db: DB, p: Publication) -> Fields:
    t = p.task
    snapshot = one(db, "SELECT * FROM tasks WHERE task=? AND revision=?", t["id"], t["revision"])
    b: Fields = json.loads(snapshot["binding"])
    revision = db.execute(
        "SELECT revision FROM scopes WHERE scope=?", (p.command["scope_id"],)
    ).fetchone()
    expected = p.command["expected_revision"]
    require(expected == (revision[0] if revision else b["revision"]), "STALE_REVISION")
    require(expected < SAFE, "INVALID_SCHEMA")
    require(snapshot["state"] != "SUCCEEDED", "ALREADY_PUBLISHED")
    require(expected == b["revision"], "STALE_REVISION")
    require(
        snapshot["state"] == "STAGING"
        and not db.execute(
            "SELECT 1 FROM barriers WHERE attempt=?", (snapshot["attempt"],)
        ).fetchone(),
        "SCOPE_FENCED",
    )
    require(
        snapshot["attempt"] == b["Attempt"]["id"]
        and snapshot["workflow"] == b["Task"]["workflow"]
        and snapshot["step"] == b["Task"]["step_id"],
        "INVALID_RESULT",
    )
    return b


def _attempt(db: DB, p: Publication, b: Fields, now: str, token: bytes | None) -> None:
    a = p.attempt
    lease = b["Lease"]
    require(b["Attempt"]["id"] == p.task["attempt_id"], "STALE_LEASE")
    require(b["Task"] == p.task | {"publication_id": None, "state": "STAGING"}, "INVALID_RESULT")
    require(
        b["Attempt"] == a | {"ended_at": None, "resource_usage": None, "outcome": None}
        and a["coordinator_epoch"] == one(db, "SELECT epoch FROM coordinator")[0] == lease["epoch"]
        and lease["heartbeat"] <= now < lease["expires_at"]
        and p.pub["committed_at"] <= now
        and p.event["created_at"] <= now
        and p.receipt["recorded_at"] <= now,
        "STALE_LEASE",
    )
    if token is not None:
        require(
            type(token) is bytes
            and len(token) == 32
            and compare_digest(sha256(token).hexdigest(), lease["token_digest"]),
            "STALE_LEASE",
        )


def guards(
    db: DB,
    p: Publication,
    actor: str,
    now: str,
    authority: Authority | None,
    token: bytes | None,
    *,
    retry: bool = False,
    proof_failure: Refusal | None = None,
) -> None:
    def check(name: str, code: str) -> None:
        if proof_failure and str(proof_failure) == code:
            raise proof_failure
        if authority is not None:
            require(authority.authorize(actor, name, p.key) is True, code)

    require(actor == p.command["principal_id"], "FORBIDDEN")

    snapshot = None if retry else check_scope(db, p)
    check("current", "SCOPE_FENCED")
    if authority is not None:
        require(type(token) is bytes and len(token) == 32, "STALE_LEASE")
    if snapshot is not None:
        if proof_failure and str(proof_failure) == "STALE_LEASE":
            raise proof_failure
        _attempt(db, p, snapshot, now, token)
    check("inputs", "INPUT_UNAVAILABLE")
    check("authorized", "AUTHORIZATION_REQUIRED")
    for a in p.approvals:
        require(now < a["expires_at"], "EXPIRED")
        if authority is not None:
            require(
                authority.accepts(a["role"], a["public_key_id"], a["actor_id"]) is True, "REVOKED"
            )
    b = json.loads(
        one(
            db,
            "SELECT binding FROM tasks WHERE task=? AND revision=?",
            p.task["id"],
            p.task["revision"],
        )[0]
    )
    require(
        p.pub["invocation"] == b["invocation"]
        and p.inv["dependency_versions"] == b["vector"]
        and p.versions == b["DependencyVersions"]
        and b["input_manifest"] == p.input_manifest,
        "SNAPSHOT_MISMATCH",
    )
    for row in p.versions["entries"]:
        require(
            one(db, "SELECT revision FROM versions WHERE entity=?", row["entity_id"])[0]
            == row["revision"],
            "SNAPSHOT_MISMATCH",
        )
    check("snapshot", "SNAPSHOT_MISMATCH")
    check("consumed", "SPEND_REQUIRED")
    check("access", "ACCESS_FENCED")
    check("verified", "VERIFICATION_REQUIRED")
    p.graph.recheck()
    if proof_failure:
        raise proof_failure


def _witness(db: DB, initial: Prefix, digest: str, seq: int) -> None:
    require(
        digest == initial.witness
        or db.execute("SELECT 1 FROM anchors WHERE receipt=? AND seq<=?", (digest, seq)).fetchone(),
        "PREFIX_DIVERGENCE",
    )


def _references_at(
    db: DB, p: Publication, seq: int, exposures: set[str], sources: set[str]
) -> None:
    # The named cut itself had to be available by execution. Ignore newer
    # events outside it. Stored event times alone cannot establish availability.
    deadline = p.attempt["started_at"]
    if seq:
        event_row = one(db, "SELECT recorded,journaled FROM events WHERE seq=?", seq)
        require(event_row["recorded"] <= event_row["journaled"] <= deadline, "PREFIX_DIVERGENCE")
        deadline = event_row["recorded"]
    # Domain event numbers and exposure ordinals advance independently.
    for key in exposures:
        require(
            db.execute(
                """SELECT 1 FROM exposures
            WHERE (digest=? OR root=?) AND event_seq<=?""",
                (key, key, seq),
            ).fetchone(),
            "PREFIX_DIVERGENCE",
        )
    if sources:
        for key in sources:
            source = p.graph.body(key, "SourceRecord")
            require(source["recorded_at"] <= deadline, "PREFIX_DIVERGENCE")


def _checkpoint(db: DB, p: Publication, initial: Prefix) -> None:
    """Validate at the historical cut, not the tip available to the current writer."""
    digest = p.cut["event_prefix"]
    sequence = 0
    if digest != initial.event:
        event_row = db.execute("SELECT seq FROM events WHERE digest=?", (digest,)).fetchone()
        require(event_row is not None, "PREFIX_DIVERGENCE")
        sequence = event_row[0]
    require(sequence <= p.evaluation[0] and p.cut_sequence in (None, sequence), "PREFIX_DIVERGENCE")
    _references_at(db, p, sequence, p.cut_exposures, p.cut_sources)
    if p.cut_sequence is not None:
        if p.cut_authority is None:
            raise Refusal("INPUT_MISMATCH")
        plan, principal, witness, authorization = p.cut_authority
        _witness(db, initial, witness, sequence)
        require(
            p.cut_expiry is not None
            and one(db, "SELECT journaled FROM events WHERE seq=?", sequence)[0] < p.cut_expiry,
            "EXPIRED",
        )
        require(
            db.execute(
                """SELECT 1 FROM branch_uses
            WHERE branch=? AND plan=? AND principal=? AND authorization=? AND seq<=?""",
                (p.cut["source_branch_id"], plan, principal, authorization, sequence),
            ).fetchone(),
            "INPUT_MISMATCH",
        )
        for artifact in p.cut["retained_artifacts"]:
            if artifact not in p.producers:
                require(
                    db.execute(
                        """SELECT 1 FROM admissions
                    WHERE study=? AND artifact=? AND seq<=?""",
                        (p.cut["study_id"], artifact, sequence),
                    ).fetchone(),
                    "INPUT_MISMATCH",
                )
    retained = set(p.cut["retained_nodes"])
    for node in retained:
        require(
            db.execute(
                """SELECT 1 FROM winners w JOIN outbox o ON w.publication=o.publication
            JOIN anchors a ON o.request=a.request AND o.receipt=a.receipt
            WHERE w.node=? AND w.status='ANCHORED' AND w.seq<a.seq AND a.seq<=?""",
                (node, sequence),
            ).fetchone(),
            "PREFIX_DIVERGENCE",
        )
        require(
            all(
                row[0] in retained
                for row in db.execute("SELECT parent FROM parents WHERE node=?", (node,))
            ),
            "INPUT_MISMATCH",
        )
    for artifact, producer in p.producers.items():
        row = db.execute(
            """SELECT w.node FROM winners w JOIN outputs o ON w.node=o.node
            WHERE w.id=? AND o.artifact=?""",
            (producer, artifact),
        ).fetchone()
        require(row is not None and row[0] in retained, "INPUT_MISMATCH")


def _chain(db: DB, p: Publication, current: Prefix, initial: Prefix) -> None:
    app = p.append
    require(
        p.event["domain_sequence"] == current.sequence + 1
        and p.event["previous_event_sha256"] == current.event
        and p.node["previous"] == current.execution
        and app["expected_previous_digest"] == current.witness
        and app["domain_sequence"] == current.ordinal + 1
        and app["exposure_registry_digest"] == current.exposure
        and app["decision_budget_digest"] == current.budget,
        "PREFIX_DIVERGENCE",
    )
    require(
        not db.execute("SELECT 1 FROM outbox WHERE receipt IS NULL LIMIT 1").fetchone(),
        "RECONCILE_FIRST",
    )
    _checkpoint(db, p, initial)
    lineage.register(db, p)
    seq, digest = p.evaluation
    require(
        (seq == 0 and digest == initial.event)
        or db.execute("SELECT 1 FROM events WHERE seq=? AND digest=?", (seq, digest)).fetchone(),
        "PREFIX_DIVERGENCE",
    )
    _references_at(db, p, seq, p.use_exposures, p.input_sources)
    _witness(db, initial, p.approved_prefix, seq)
    parents = set()
    for parent in p.inv["resolved_parent_publications"]:
        winner = one(
            db,
            """SELECT w.node,w.status,w.seq,a.seq AS anchored FROM winners w
            JOIN outbox o ON o.publication=w.publication
            LEFT JOIN anchors a ON a.request=o.request AND a.receipt=o.receipt
            WHERE w.publication=?""",
            parent,
        )
        require(winner["seq"] <= seq, "PREFIX_DIVERGENCE")
        require(
            winner["status"] == "ANCHORED"
            and winner["anchored"] is not None
            and winner["seq"] < winner["anchored"] <= seq,
            "ANCHOR_REQUIRED",
        )
        parents.add(winner["node"])
    lineage.validate(db, p, parents)
    require(sorted(parents) == p.node["parents"], "PREFIX_DIVERGENCE")


def persist(db: DB, g: Graph) -> None:
    # A valid signature is not permission to rebind a consumed nonce.
    for actor, plan, nonce, digest in g.approvals:
        db.execute("INSERT OR IGNORE INTO approvals VALUES(?,?,?,?)", (actor, plan, nonce, digest))
        require(
            one(
                db,
                "SELECT digest FROM approvals WHERE signer=? AND plan=? AND nonce=?",
                actor,
                plan,
                nonce,
            )[0]
            == digest,
            "IDENTITY_CONFLICT",
        )
    # Exposure.transition inserts exactly one new fact before persistence. Every
    # other exposure in the graph must already belong to this verified prefix.
    for exposure in g.exposures:
        require(
            db.execute(
                "SELECT 1 FROM exposures WHERE seq=? AND id=? AND digest=?", exposure
            ).fetchone(),
            "PREFIX_DIVERGENCE",
        )
    for key, record in g.records.items():
        db.execute("INSERT OR IGNORE INTO envelopes VALUES(?,?)", (key, record.raw))
        require(
            one(db, "SELECT raw FROM envelopes WHERE digest=?", key)[0] == record.raw,
            "INPUT_MISMATCH",
        )
        identity = g.identities.get(key)
        if identity is not None:
            db.execute("INSERT OR IGNORE INTO identities VALUES(?,?,?,?)", (*identity, key))
            require(
                one(
                    db,
                    "SELECT digest FROM identities WHERE kind=? AND id=? AND revision=?",
                    *identity,
                )[0]
                == key,
                "IDENTITY_CONFLICT",
            )
    db.executemany(
        "INSERT OR IGNORE INTO refs VALUES(?,?)", ((key, info[2]) for key, info in g.files.items())
    )


def event(db: DB, key: str, fields: Fields) -> None:
    db.execute(
        "INSERT INTO events VALUES(?,?,?,?,?,?)",
        (
            fields["domain_sequence"],
            fields["event_id"],
            key,
            fields["previous_event_sha256"],
            fields["created_at"],
            fields["created_at"],
        ),
    )


def publish(
    db: DB,
    p: Publication,
    current: Prefix,
    initial: Prefix,
    entry: Fields,
    proofs: Verified,
    authority: Authority | None = None,
    token: bytes | None = None,
) -> None:
    """Called only after BEGIN IMMEDIATE, or against an isolated replay database."""
    guards(db, p, entry["actor"], entry["time"], authority, token)
    if authority is None:
        final_time = entry["data"]["journaled_at"]
        require(final_time < p.attempt["lease_expires_at"], "STALE_LEASE")
        require(all(final_time < a["expires_at"] for a in p.approvals), "EXPIRED")
    require(
        p.graph.available[p.commit["event"]] <= p.event["created_at"]
        and max(p.graph.available[p.key], p.graph.available[p.append_key]) <= entry["time"],
        "PREFIX_DIVERGENCE",
    )
    # Fixture authority owns subsequent witness ordinals. Replay of a winning
    # command returns before this fresh publication path.
    require(domain.read(db, "authority")[0] == 0, "WITNESS_UNCERTAIN")
    _chain(db, p, current, initial)
    persist(db, p.graph)
    db.executemany("INSERT INTO guard_proofs VALUES(?,?,?,?,?,?)", proofs.rows)
    t, c = p.task, p.commit
    node = c["node"]
    task = (t["id"], t["revision"])
    db.execute(
        "INSERT INTO commands VALUES(?,?,?,?,?)",
        (*command_key(p.command), p.receipt["command"], p.key),
    )
    db.execute(
        "INSERT INTO scopes VALUES(?,?) ON CONFLICT(scope) "
        "DO UPDATE SET revision=excluded.revision",
        (p.command["scope_id"], p.command["expected_revision"] + 1),
    )
    event(db, c["event"], p.event)
    db.execute(
        "INSERT OR IGNORE INTO branch_uses VALUES(?,?,?,?,?)",
        (p.branch["id"], p.inv["plan"], p.principal, p.authorization, p.event["domain_sequence"]),
    )
    if p.cut_sequence is None:
        db.executemany(
            "INSERT OR IGNORE INTO admissions VALUES(?,?,?,?)",
            (
                (
                    p.cut["study_id"],
                    key,
                    p.cut["eligibility_evaluation"],
                    p.event["domain_sequence"],
                )
                for key in p.cut["retained_artifacts"]
            ),
        )
    db.execute(
        "INSERT INTO winners VALUES(?,?,?,?,?,?,?,'COMMITTED_RESTRICTED')",
        (*task, p.pub["id"], c["publication"], node, p.node["previous"], current.sequence + 1),
    )
    db.execute("INSERT INTO results VALUES(?,?,?)", (*task, c["result"]))
    db.execute(
        "INSERT INTO receipts VALUES(?,?,?)", (p.receipt["id"], c["receipt"], p.receipt["command"])
    )
    db.execute("UPDATE tasks SET state='SUCCEEDED' WHERE task=? AND revision=?", task)
    db.execute("UPDATE attempts SET final=? WHERE id=?", (p.pub["attempt"], t["attempt_id"]))
    db.executemany(
        "INSERT INTO outputs VALUES(?,?,?,?)",
        ((node, r["port"], r["artifact"], r["object"]) for r in p.outputs),
    )
    db.executemany("INSERT INTO parents VALUES(?,?)", ((node, k) for k in p.node["parents"]))
    db.executemany("INSERT INTO dependencies VALUES(?,?)", ((node, k) for k in sorted(p.edges)))
    db.execute(
        "INSERT INTO outbox VALUES(?,?,?,?,?,?,NULL,?)",
        (
            p.outbound["id"],
            p.intent["id"],
            p.outbound["idempotency_key"],
            c["outbound"][0],
            c["publication"],
            p.append_key,
            p.key,
        ),
    )
