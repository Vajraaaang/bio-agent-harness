"""One local WAL database per study. Only explicit verification scans history."""

import os
import sqlite3
import stat
import subprocess
from collections.abc import Iterator
from contextlib import closing, contextmanager
from datetime import UTC, datetime
from hashlib import sha256
from pathlib import Path
from typing import BinaryIO

from .cas import (
    Objects,
    canonical_workspace_path,
    file_lock,
    recover_stage,
    staging_file,
    verify_owner,
)
from .models import (
    Answer,
    Artifact,
    CompleteRun,
    DispatchRun,
    Governance,
    JobSpec,
    Mutation,
    PatchMetadata,
    QueueRun,
    ReconcileRun,
    Run,
    State,
    Study,
    WorkerHandle,
    canonical,
    digest_key,
    parse,
    require,
    timestamp,
    validate_job_output,
)

SCHEMA = """
CREATE TABLE study_meta (
  id                       INTEGER PRIMARY KEY CHECK (id = 1),
  study_id                 TEXT    NOT NULL,
  objective                TEXT    NOT NULL,
  clinical_release_allowed INTEGER NOT NULL DEFAULT 0 CHECK (clinical_release_allowed = 0),
  head_seq                 INTEGER NOT NULL DEFAULT 0 CHECK (head_seq >= 0),
  head_hash                TEXT    NOT NULL,
  metadata_rev             INTEGER NOT NULL DEFAULT 0 CHECK (metadata_rev >= 0),
  created_at_utc           TEXT    NOT NULL,
  updated_at_utc           TEXT    NOT NULL
) STRICT;

CREATE TABLE events (
  seq             INTEGER PRIMARY KEY,
  prev_hash       TEXT    NOT NULL,
  event_hash      TEXT    NOT NULL UNIQUE,
  kind            TEXT    NOT NULL,
  expected_rev    INTEGER,
  idempotency_key TEXT    UNIQUE,
  branch          TEXT    NOT NULL DEFAULT 'main',
  actor           TEXT    NOT NULL,
  payload_json    TEXT    NOT NULL,
  created_at_utc  TEXT    NOT NULL
) STRICT;

CREATE TRIGGER events_no_update
BEFORE UPDATE ON events
BEGIN
  SELECT RAISE(ABORT, 'events table is append-only');
END;

CREATE TRIGGER events_no_delete
BEFORE DELETE ON events
BEGIN
  SELECT RAISE(ABORT, 'events table is append-only');
END;

CREATE TABLE artifacts (
  digest         TEXT    PRIMARY KEY,
  kind           TEXT    NOT NULL,
  media_type     TEXT    NOT NULL,
  byte_size      INTEGER NOT NULL CHECK (byte_size >= 0),
  rel_path       TEXT    NOT NULL UNIQUE,
  metadata_json  TEXT    NOT NULL DEFAULT '{}',
  created_at_seq INTEGER NOT NULL REFERENCES events(seq),
  created_at_utc TEXT    NOT NULL
) STRICT;

CREATE TABLE runs (
  run_id              TEXT    PRIMARY KEY,
  lane                TEXT    NOT NULL CHECK (lane IN ('exploratory_unverified', 'governed_exploratory', 'governed_confirmatory')),
  evidence_tier       TEXT    NOT NULL CHECK (evidence_tier IN ('exploratory_unverified', 'L1_verified', 'L2_compared', 'L3_replicated')),
  status              TEXT    NOT NULL CHECK (status IN ('queued', 'running', 'succeeded', 'failed', 'abstained', 'withdrawn', 'needs_reconciliation')),
  branch              TEXT    NOT NULL DEFAULT 'main',
  method              TEXT    NOT NULL,
  freeze_id           TEXT    REFERENCES governance_records(record_id),
  metadata_rev        INTEGER NOT NULL CHECK (metadata_rev >= 0),
  isolation           TEXT    NOT NULL CHECK (isolation IN ('oci', 'process_only')),
  worker_handle_json  TEXT,
  spec_digest         TEXT    REFERENCES artifacts(digest),
  output_digest       TEXT    REFERENCES artifacts(digest),
  env_provenance_json TEXT,
  usage_json          TEXT,
  failure_reason      TEXT,
  created_at_seq      INTEGER NOT NULL REFERENCES events(seq),
  completed_at_seq    INTEGER REFERENCES events(seq),
  withdrawn_at_seq    INTEGER REFERENCES events(seq)
) STRICT;

CREATE TABLE lineage_edges (
  parent_id      TEXT    NOT NULL,
  child_id       TEXT    NOT NULL,
  role           TEXT    NOT NULL CHECK (role IN ('INPUT', 'METADATA', 'DESIGN', 'AGGREGATION', 'FREEZE', 'DERIVED', 'EXPOSURE')),
  created_at_seq INTEGER NOT NULL REFERENCES events(seq),
  PRIMARY KEY (parent_id, child_id, role)
) STRICT;

CREATE TABLE governance_records (
  record_id       TEXT    PRIMARY KEY,
  kind            TEXT    NOT NULL CHECK (kind IN ('escalation', 'freeze')),
  branch          TEXT    NOT NULL DEFAULT 'main',
  status          TEXT    NOT NULL,
  requested_at_rev INTEGER NOT NULL CHECK (requested_at_rev >= 0),
  resolved_at_rev  INTEGER CHECK (resolved_at_rev >= 0),
  actor           TEXT    NOT NULL,
  spec_json       TEXT    NOT NULL,
  resolution_json TEXT,
  created_at_seq  INTEGER NOT NULL REFERENCES events(seq),
  updated_at_seq  INTEGER NOT NULL REFERENCES events(seq)
) STRICT;

CREATE INDEX runs_by_output ON runs(output_digest) WHERE output_digest IS NOT NULL;
"""

WITHDRAW = """
WITH RECURSIVE impacted(node_id) AS (
  SELECT :changed_node_id
  UNION
  SELECT e.child_id
  FROM lineage_edges e
  JOIN impacted i ON e.parent_id = i.node_id
  WHERE e.role != 'EXPOSURE'
)
UPDATE runs
SET status = 'withdrawn', withdrawn_at_seq = :seq
WHERE run_id IN (SELECT node_id FROM impacted)
  AND status IN ('succeeded', 'abstained');
"""

GENESIS = "0" * 64
SIDECARS = ("-wal", "-shm", "-journal")


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def _hash(fields: dict[str, object]) -> str:
    return sha256(canonical(fields).encode()).hexdigest()


def _append(
    db: sqlite3.Connection, seq: int, prev_hash: str, utc: str, request: dict[str, object]
) -> str:
    fields = dict(request, seq=seq, prev_hash=prev_hash, created_at_utc=utc)
    event_hash = _hash(fields)
    db.execute(
        """INSERT INTO events
        (seq, prev_hash, event_hash, kind, expected_rev, idempotency_key, branch, actor,
         payload_json, created_at_utc)
        VALUES (:seq, :prev_hash, :event_hash, :kind, :expected_rev, :idempotency_key,
                :branch, :actor, :payload_json, :created_at_utc)""",
        dict(fields, event_hash=event_hash),
    )
    return event_hash


def _state(db: sqlite3.Connection) -> State:
    row = db.execute("SELECT * FROM study_meta WHERE id=1").fetchone()
    require(row is not None and row["clinical_release_allowed"] == 0, "INVALID_STUDY")
    fields = dict(row)
    del fields["id"]
    fields["clinical_release_allowed"] = False
    return State.model_validate(fields)


def _identity(db: sqlite3.Connection, node: str) -> str | None:
    # Register concrete entities before use. An external parent's first use
    # reserves its ID. Only an explicit METADATA declaration makes it patchable.
    identity: str | None = db.execute(
        """SELECT coalesce(
             (SELECT 'run' FROM runs WHERE run_id=:id),
             (SELECT 'governance' FROM governance_records WHERE record_id=:id),
             (SELECT CASE WHEN kind IN ('metadata','biological_unit') THEN 'metadata'
                          ELSE 'artifact' END FROM artifacts WHERE digest=:id),
             (SELECT 'metadata' FROM lineage_edges WHERE parent_id=:id AND role='METADATA'),
             (SELECT 'logical' FROM lineage_edges WHERE parent_id=:id)
           )""",
        {"id": node},
    ).fetchone()[0]
    return identity


class Ledger:
    def __init__(self, root: Path):
        require(sqlite3.sqlite_version_info >= (3, 37), "SQLITE_3_37_REQUIRED")
        self.root = canonical_workspace_path(root)
        self.path = self.root / "study.sqlite"
        self.objects = Objects(self.root)

    @classmethod
    def create(cls, root: Path, study: Study) -> "Ledger":
        study = Study.model_validate(study)
        root = canonical_workspace_path(root)
        root.mkdir(mode=0o700, exist_ok=True)
        ledger = cls(root)
        with staging_file(ledger.path, root / "create.lock", 0o600, SIDECARS) as (tmp, file):
            for suffix in ("", *SIDECARS):
                path = Path(str(ledger.path) + suffix)
                try:
                    path.lstat()
                except FileNotFoundError:
                    continue
                raise FileExistsError(path)
            ledger._initialize(tmp, study)
            # A closed, checkpointed database must stand alone before linking.
            for suffix in SIDECARS:
                require(not os.path.lexists(str(tmp) + suffix), "OBJECT_NOT_DURABLE")
            info = tmp.lstat()
            verify_owner(info, stat.S_IFREG, 0o600)
            require(os.path.samestat(info, os.fstat(file.fileno())), "OBJECT_NOT_DURABLE")
            os.fsync(file.fileno())
            os.link(tmp, ledger.path, follow_symlinks=False)
        return ledger

    def _initialize(self, tmp: Path, study: Study) -> None:
        with self._connect(initialize=tmp) as db, db:
            # executescript commits a pending transaction, so begin inside the script.
            db.executescript("BEGIN IMMEDIATE;\n" + SCHEMA)
            utc = _now()
            head = _append(
                db,
                1,
                GENESIS,
                utc,
                {
                    "kind": "Study",
                    "expected_rev": 0,
                    "idempotency_key": None,
                    "actor": "system",
                    "branch": "main",
                    "payload_json": canonical(study.model_dump()),
                },
            )
            db.execute(
                """INSERT INTO study_meta
                (id, study_id, objective, head_seq, head_hash, created_at_utc, updated_at_utc)
                VALUES (1, ?, ?, 1, ?, ?, ?)""",
                (study.study_id, study.objective, head, utc, utc),
            )
            db.commit()
            require(
                db.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0] == 0,
                "OBJECT_NOT_DURABLE",
            )

    @contextmanager
    def _connect(
        self, *, initialize: Path | None = None, readonly: bool = False
    ) -> Iterator[sqlite3.Connection]:
        verify_owner(self.root.lstat(), stat.S_IFDIR, 0o700)
        path = initialize or self.path
        info = path.lstat()
        if initialize is None and info.st_nlink == 2:
            # Only a double-linked genesis may need a lock on open.
            with file_lock(self.root / "create.lock") as fd:
                recover_stage(fd, self.root, 0o600)
                info = path.lstat()
        verify_owner(info, stat.S_IFREG, 0o600)
        for suffix in SIDECARS:
            try:
                sidecar = Path(str(path) + suffix)
                info = sidecar.lstat()
                # macOS can return the just-unlinked inode during SQLite teardown.
                # Resample the name once only for an otherwise valid sidecar.
                if (
                    info.st_nlink == 0
                    and info.st_uid == os.getuid()
                    and stat.S_ISREG(info.st_mode)
                    and stat.S_IMODE(info.st_mode) == 0o600
                ):
                    info = sidecar.lstat()
                verify_owner(info, stat.S_IFREG, 0o600)
            except FileNotFoundError:
                continue
        uri = path.as_uri() + ("?mode=ro" if readonly else "?mode=rw")
        with closing(sqlite3.connect(uri, uri=True, isolation_level=None, timeout=15)) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("PRAGMA recursive_triggers=ON")
            mode = "PRAGMA journal_mode=WAL" if initialize else "PRAGMA journal_mode"
            require(db.execute(mode).fetchone()[0] == "wal", "OBJECT_NOT_DURABLE")
            db.execute("PRAGMA synchronous=FULL")
            require(db.execute("PRAGMA synchronous").fetchone()[0] == 2, "OBJECT_NOT_DURABLE")
            yield db

    @contextmanager
    def read(self) -> Iterator[sqlite3.Connection]:
        """One consistent read-only snapshot, even while another process writes."""
        with self._connect(readonly=True) as db:
            db.execute("BEGIN")
            yield db

    def state(self) -> State:
        with self.read() as db:
            return _state(db)

    @contextmanager
    def open_artifact(self, digest: str) -> Iterator[BinaryIO]:
        with self.read() as db:
            row = db.execute(
                "SELECT byte_size FROM artifacts WHERE digest=?", (digest_key(digest),)
            ).fetchone()
            require(row is not None, "UNKNOWN_ARTIFACT")
        with self.objects.open(digest, row[0]) as file:
            yield file

    def job_spec(self, digest: str) -> JobSpec:
        with self.open_artifact(digest) as source:
            raw = source.read()
        spec = JobSpec.model_validate_json(raw)
        require(canonical(spec.model_dump()).encode() == raw, "INVALID_SPEC")
        return spec

    def commit(self, mutation: Mutation) -> int:
        """Return the committed sequence, including on an identical lost-reply retry."""
        # Only the runner may dispatch or report an outcome. Public callers
        # can reconcile an already observed loss, never declare one.
        require(not isinstance(mutation.change, (DispatchRun, CompleteRun)), "WORKER_REQUIRED")
        return self._commit(mutation, None)

    def _check_reconciliation(self, change: ReconcileRun, mutation: Mutation) -> None:
        from .runner import sandbox

        # Do not hold the writer lock during Docker I/O. A later transition
        # would advance the revision and fail the in-transaction check.
        with self.read() as db:
            revision = _state(db).head_seq
            if mutation.expected_rev < revision:
                return  # Replay or stale mutation. The writer resolves it without side effects.
            require(mutation.expected_rev == revision, "STALE_REVISION")
            row = db.execute(
                """SELECT worker_handle_json FROM runs WHERE run_id=? AND branch=?
                   AND status='needs_reconciliation' AND isolation='oci'""",
                (change.run_id, mutation.branch),
            ).fetchone()
        if row:
            require(row[0], "CONTAINER_NOT_CLEAN")
            handle = WorkerHandle.model_validate_json(row[0])
            if handle.pid is not None:
                require(sandbox.stop_container(handle.container_owner), "CONTAINER_NOT_CLEAN")

    def _commit(self, mutation: Mutation, worker: subprocess.Popen[bytes] | None) -> int:
        mutation = Mutation.model_validate(mutation)
        change = mutation.change
        request: dict[str, object] = {
            "kind": type(change).__name__,
            "actor": mutation.actor,
            "branch": mutation.branch,
            "expected_rev": mutation.expected_rev,
            "idempotency_key": mutation.idempotency_key,
            "payload_json": canonical(change.model_dump()),
        }
        if isinstance(change, ReconcileRun):
            self._check_reconciliation(change, mutation)
        # Keep the potentially large content scan out of the WAL writer.
        queued = change.retry if isinstance(change, ReconcileRun) else change
        spec = self.job_spec(queued.spec_digest) if isinstance(queued, QueueRun) else None
        stamp = None
        artifact = change.artifact if isinstance(change, PatchMetadata) else change
        if isinstance(artifact, Artifact):
            stamp = self.objects.verify(artifact.digest, artifact.byte_size)
        with self._connect() as db, db:
            db.execute("BEGIN IMMEDIATE")
            prior = db.execute(
                "SELECT * FROM events WHERE idempotency_key=?", (mutation.idempotency_key,)
            ).fetchone()
            if prior is not None:
                require(all(prior[k] == v for k, v in request.items()), "KEY_CONFLICT")
                return int(prior["seq"])
            state = _state(db)
            require(mutation.expected_rev == state.head_seq, "STALE_REVISION")
            seq, utc = state.head_seq + 1, _now()
            head = _append(db, seq, state.head_hash, utc, request)
            if isinstance(artifact, Artifact) and (
                isinstance(change, Artifact)
                or not db.execute(
                    "SELECT 1 FROM artifacts WHERE digest=?", (artifact.digest,)
                ).fetchone()
            ):
                require(self.objects.identity(artifact.digest) == stamp, "INPUT_MISMATCH")
                require(_identity(db, artifact.digest) is None, "IDENTITY_CONFLICT")
                path = self.objects.location(artifact.digest).relative_to(self.root)
                db.execute(
                    """INSERT INTO artifacts
                    (digest, kind, media_type, byte_size, rel_path, metadata_json,
                     created_at_seq, created_at_utc) VALUES (?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        artifact.digest,
                        artifact.kind,
                        artifact.media_type,
                        artifact.byte_size,
                        str(path),
                        canonical(artifact.metadata),
                        seq,
                        utc,
                    ),
                )
            if isinstance(change, Run):
                require(change.metadata_rev == state.metadata_rev, "STALE_METADATA")
                _record_run(db, change, mutation.branch, seq)
            elif isinstance(change, QueueRun):
                _record_run(db, change, mutation.branch, seq, state, spec)
            elif isinstance(change, (DispatchRun, CompleteRun, ReconcileRun)):
                _transition(db, change, mutation.branch, seq, state, spec, worker)
            elif isinstance(change, PatchMetadata):
                require(
                    db.execute(
                        "SELECT 1 FROM artifacts WHERE digest=?", (change.digest,)
                    ).fetchone(),
                    "UNKNOWN_ARTIFACT",
                )
                node = change.changed_node_id
                require(
                    _identity(db, node) == "metadata"
                    and db.execute(
                        "SELECT 1 FROM lineage_edges WHERE parent_id=? AND role='METADATA'",
                        (node,),
                    ).fetchone(),
                    "INVALID_METADATA_TARGET",
                )
                db.execute(WITHDRAW, {"changed_node_id": change.changed_node_id, "seq": seq})
                db.execute("UPDATE study_meta SET metadata_rev=metadata_rev+1 WHERE id=1")
            elif isinstance(change, Governance):
                require(_identity(db, change.record_id) is None, "IDENTITY_CONFLICT")
                status = "pending" if change.kind == "escalation" else "active"
                db.execute(
                    """INSERT INTO governance_records
                    (record_id, kind, branch, status, requested_at_rev, actor, spec_json,
                     created_at_seq, updated_at_seq) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                    (
                        change.record_id,
                        change.kind,
                        mutation.branch,
                        status,
                        seq,
                        mutation.actor,
                        canonical(change.spec),
                        seq,
                        seq,
                    ),
                )
            elif isinstance(change, Answer):
                _answer(db, change, mutation.branch, mutation.actor, seq)
            db.execute(
                """UPDATE study_meta SET head_seq=?, head_hash=?, updated_at_utc=?
                          WHERE id=1""",
                (seq, head, utc),
            )
            return seq

    def verify_ledger(self) -> str:
        """Stream the chain from genesis and return the verified head for external retention."""
        with self.read() as db:
            state = _state(db)
            previous, seq = GENESIS, 0
            for row in db.execute("SELECT * FROM events ORDER BY seq"):
                fields = dict(row)
                stored = fields.pop("event_hash")
                require(
                    row["seq"] == seq + 1
                    and row["expected_rev"] == seq
                    and row["prev_hash"] == previous
                    and _hash(fields) == stored,
                    "BROKEN_CHAIN",
                )
                timestamp(row["created_at_utc"])
                parse(row["payload_json"].encode())
                seq, previous = row["seq"], stored
            require(
                seq > 0 and (seq, previous) == (state.head_seq, state.head_hash), "HEAD_MISMATCH"
            )
            return previous


def _answer(db: sqlite3.Connection, answer: Answer, branch: str, actor: str, seq: int) -> None:
    updated = db.execute(
        """UPDATE governance_records
        SET status='resolved', resolved_at_rev=?, resolution_json=?, updated_at_seq=?
        WHERE record_id=? AND branch=? AND kind='escalation' AND status='pending'
              AND requested_at_rev=?""",
        (
            seq,
            canonical({"text": answer.text, "actor": actor}),
            seq,
            answer.record_id,
            branch,
            answer.requested_at_rev,
        ),
    )
    require(updated.rowcount == 1, "INVALID_RESPONSE")


def _record_run(
    db: sqlite3.Connection,
    run: Run | QueueRun,
    branch: str,
    seq: int,
    state: State | None = None,
    spec: JobSpec | None = None,
    retry_of: str | None = None,
) -> None:
    if isinstance(run, QueueRun):
        assert spec is not None
        require(
            (run.method, run.isolation) == (spec.method, spec.isolation)
            and set(run.dependencies) == set(spec.lineage(run.spec_digest)),
            "INVALID_SPEC",
        )
    elif run.lane != "exploratory_unverified" and run.status != "failed":
        # Completed observations predate jobs. A runner result can only originate
        # from its own queued attempt, never by copying a spec or output into Run.
        require(
            run.spec_digest is None
            and "spec_digest" not in run.env_provenance
            and run.method not in ("run_de", "aggregate_pseudobulk"),
            "JOB_REQUIRED",
        )
        if run.output_digest is not None:
            # CAS deduplicates by bytes. An earlier registration as input cannot
            # erase the origin of a file in a later worker's harvest.
            require(
                not db.execute(
                    """SELECT 1 FROM artifacts WHERE digest=:key AND kind IN
                       ('spec','script','manifest','output','log','environment','exploratory_unverified')
                       UNION ALL SELECT 1 FROM runs WHERE output_digest=:key
                       AND (worker_handle_json IS NOT NULL OR lane='exploratory_unverified')
                       UNION ALL SELECT 1 FROM runs r, json_each(r.env_provenance_json,'$.outputs') f
                       WHERE (r.worker_handle_json IS NOT NULL OR r.lane='exploratory_unverified')
                         AND f.value=:key
                       LIMIT 1""",
                    {"key": run.output_digest},
                ).fetchone(),
                "INVALID_PROVENANCE",
            )
    identity = _identity(db, run.run_id)
    require(identity is None or (isinstance(run, Run) and identity == "run"), "IDENTITY_CONFLICT")
    for dep in run.dependencies:
        require(dep.parent_id != run.run_id, "IDENTITY_CONFLICT")
        if dep.role == "METADATA":
            require(
                _identity(db, dep.parent_id) in (None, "metadata"),
                "IDENTITY_CONFLICT",
            )
    governed = run.lane != "exploratory_unverified"
    edges = {(dep.parent_id, run.run_id, dep.role) for dep in run.dependencies}
    since = seq
    if run.freeze_id is not None:
        freeze = db.execute(
            """SELECT created_at_seq, spec_json FROM governance_records WHERE record_id=?
            AND kind='freeze' AND status='active' AND branch=? AND created_at_seq<?""",
            (run.freeze_id, branch, seq),
        ).fetchone()
        require(freeze, "INVALID_FREEZE")
        since = freeze["created_at_seq"]
        frozen = parse(freeze["spec_json"].encode())
        if isinstance(run, QueueRun) or "spec_digest" in frozen:
            require(frozen.get("spec_digest") == run.spec_digest, "INVALID_FREEZE")
        edges.add((run.freeze_id, run.run_id, "FREEZE"))
    if run.spec_digest is not None:
        edges.add((run.spec_digest, run.run_id, "INPUT"))
    # Check explicit producers even on retries, before reusing resolved ancestry.
    parents = {parent for parent, _, role in edges if role != "EXPOSURE"}
    selected: set[str] = set()
    if spec is not None and spec.method != "run_code":
        for dep in spec.dependencies:
            if dep.role not in ("AGGREGATION", "DERIVED", "INPUT"):
                continue
            source = db.execute(
                """SELECT output_digest, method FROM runs WHERE run_id=? AND status='succeeded'
                   AND lane!='exploratory_unverified' AND worker_handle_json IS NOT NULL""",
                (dep.parent_id,),
            ).fetchone()
            if dep.role == "AGGREGATION":
                matrix = spec.parameters.get("matrix")
                require(
                    source
                    and source["method"] == "aggregate_pseudobulk"
                    and isinstance(matrix, str)
                    and matrix in spec.inputs
                    and source["output_digest"] == spec.inputs[matrix],
                    "INVALID_UPSTREAM",
                )
            if source and source["output_digest"] in parents:
                selected.add(source["output_digest"])
    if retry_of is not None:
        # The exact request was checked against the original queue event.
        # Reuse its resolved parents, even if other jobs since copied the bytes.
        edges.update(
            (parent, run.run_id, role)
            for parent, role in db.execute(
                "SELECT parent_id, role FROM lineage_edges WHERE child_id=?", (retry_of,)
            )
        )
    else:
        # Staged files must exist even for scripts. Governed dependencies
        # can also name registered artifacts without staging them.
        staged = set(spec.inputs.values()) if spec else set()
        for parent in parents | staged:
            artifact = db.execute("SELECT kind FROM artifacts WHERE digest=?", (parent,)).fetchone()
            require(artifact or parent not in staged, "UNKNOWN_ARTIFACT")
            if parent not in parents or parent in selected:
                continue
            kind = artifact["kind"] if artifact else None
            if governed and (isinstance(run, QueueRun) or run.status != "failed"):
                require(kind not in ("exploratory_unverified", "manifest"), "UNVERIFIED_INPUT")
                if kind in ("output", "log"):
                    # Files are registered before completion. Never admit a
                    # pending or orphaned harvest as a scientific result.
                    require(
                        db.execute(
                            """SELECT 1 FROM runs WHERE output_digest=? AND status='succeeded'
                               AND lane!='exploratory_unverified' AND worker_handle_json IS NOT NULL""",
                            (parent,),
                        ).fetchone(),
                        "INVALID_UPSTREAM",
                    )
            # Failed attempts retain a manifest. Bind their secondary files
            # too, except for independent inputs. Lane 1 copies remain visible.
            for (producer,) in db.execute(
                """SELECT run_id FROM runs WHERE output_digest=:key
                   UNION ALL
                   SELECT r.run_id FROM runs r, json_each(r.env_provenance_json,'$.outputs') f
                   WHERE f.value=:key AND (r.lane='exploratory_unverified'
                       OR (r.status!='succeeded' AND NOT :independent))""",
                {"key": parent, "independent": kind == "input"},
            ):
                edges.add((producer, run.run_id, "DERIVED"))
    if isinstance(run, QueueRun):
        assert state is not None
        tier = "exploratory_unverified" if run.lane == "exploratory_unverified" else "L1_verified"
        db.execute(
            """INSERT INTO runs
            (run_id, lane, evidence_tier, status, branch, method, freeze_id, metadata_rev,
             isolation, spec_digest, worker_handle_json, created_at_seq)
            VALUES (?, ?, ?, 'queued', ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                run.run_id,
                run.lane,
                tier,
                branch,
                run.method,
                run.freeze_id,
                state.metadata_rev,
                run.isolation,
                run.spec_digest,
                canonical(run.worker_handle.model_dump()),
                seq,
            ),
        )
    else:
        db.execute(
            """INSERT INTO runs
            (run_id, lane, evidence_tier, status, branch, method, freeze_id, metadata_rev,
             isolation, spec_digest, output_digest, env_provenance_json, usage_json, failure_reason,
             created_at_seq, completed_at_seq)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
            (
                run.run_id,
                run.lane,
                run.evidence_tier,
                run.status,
                branch,
                run.method,
                run.freeze_id,
                run.metadata_rev,
                run.isolation,
                run.spec_digest,
                run.output_digest,
                canonical(run.env_provenance),
                canonical(run.usage),
                run.failure_reason,
                seq,
                seq,
            ),
        )
    db.executemany(
        """INSERT INTO lineage_edges (parent_id, child_id, role, created_at_seq)
                      VALUES (?, ?, ?, ?)""",
        ((*edge, seq) for edge in edges),
    )
    # Check the newly bound ancestry inside the same transaction. A new run ID
    # must not reset the correction window of a pre-registered hypothesis.
    if isinstance(run, QueueRun) or (
        governed
        and run.status != "failed"
        and (run.freeze_id or run.output_digest or run.status == "abstained")
    ):
        require(not invalidated(db, run.run_id, since, governed=governed), "INVALID_UPSTREAM")


def invalidated(db: sqlite3.Connection, run_id: str, since: int, *, governed: bool = False) -> bool:
    """Inspect only patches since the freeze or queue and the materialized non-exposure ancestry."""
    return (
        db.execute(
            """WITH RECURSIVE upstream(id) AS (
               SELECT ? UNION
               SELECT e.parent_id FROM lineage_edges e JOIN upstream u ON e.child_id=u.id
               WHERE e.role != 'EXPOSURE'
           )
           SELECT 1 FROM runs JOIN upstream ON run_id=id
           WHERE status='withdrawn' OR
             (? AND run_id!=? AND (status!='succeeded' OR lane='exploratory_unverified'))
           UNION ALL
           SELECT 1 FROM events WHERE seq>? AND kind='PatchMetadata'
             AND json_extract(payload_json,'$.changed_node_id') IN (SELECT id FROM upstream)
           LIMIT 1""",
            (run_id, governed, run_id, since),
        ).fetchone()
        is not None
    )


def _transition(
    db: sqlite3.Connection,
    change: DispatchRun | CompleteRun | ReconcileRun,
    branch: str,
    seq: int,
    state: State,
    spec: JobSpec | None,
    worker: subprocess.Popen[bytes] | None,
) -> None:
    row = db.execute(
        "SELECT * FROM runs WHERE run_id=? AND branch=?", (change.run_id, branch)
    ).fetchone()
    require(row and row["worker_handle_json"], "UNKNOWN_JOB")
    previous = row["status"]
    before = WorkerHandle.model_validate_json(row["worker_handle_json"])
    if not isinstance(change, ReconcileRun):
        from .runner.sandbox import live

        # Incidents can predate dispatch. The only non-owner observation is
        # recovery after the registered supervisor (PID and birth time) died.
        alive = live(before.supervisor_pid, before.supervisor_started_utc)
        require(
            (alive and os.getpid() == before.supervisor_pid)
            or (
                not alive
                and isinstance(change, CompleteRun)
                and change.status == "needs_reconciliation"
                and change.failure_reason == "SUPERVISOR_LOST"
            ),
            "WORKER_REQUIRED",
        )
    if isinstance(change, DispatchRun):
        handle = change.worker_handle
        require(
            previous == "queued"
            and (handle.container_owner is not None) == (row["isolation"] == "oci")
            and before.supervisor_pid == handle.supervisor_pid
            and before.supervisor_started_utc == handle.supervisor_started_utc,
            "INVALID_TRANSITION",
        )
        db.execute(
            "UPDATE runs SET status='running', worker_handle_json=? WHERE run_id=?",
            (canonical(handle.model_dump()), change.run_id),
        )
    elif isinstance(change, ReconcileRun):
        from .runner.sandbox import alive as group_alive

        require(previous == "needs_reconciliation", "INVALID_TRANSITION")
        # Fence both retry and mark_failed, including direct ledger callers.
        require(before.pid is None or not group_alive(before.pid), "GROUP_NOT_CLEAN")
        if change.retry is not None:
            require(not invalidated(db, change.run_id, row["created_at_seq"]), "INVALID_UPSTREAM")
            original = parse(
                db.execute("SELECT payload_json FROM events WHERE seq=?", (row["created_at_seq"],))
                .fetchone()[0]
                .encode()
            )
            original = original.get("retry", original)
            new = change.retry.model_dump(mode="json")
            require(
                all(
                    new[k] == v for k, v in original.items() if k not in ("run_id", "worker_handle")
                ),
                "INVALID_RETRY",
            )
            _record_run(db, change.retry, branch, seq, state, spec, retry_of=change.run_id)
        db.execute(
            """UPDATE runs SET status='failed', failure_reason=?, completed_at_seq=?
                      WHERE run_id=?""",
            (change.failure_reason, seq, change.run_id),
        )
    else:
        status: str = change.status
        require(
            previous == "running"
            or (previous == "queued" and status in ("failed", "needs_reconciliation")),
            "INVALID_TRANSITION",
        )
        if status in ("succeeded", "abstained") and row["lane"] != "exploratory_unverified":
            # Only the supervisor has the reaped worker. A serialized completion,
            # even with matching caller-published CAS bytes, cannot prove execution.
            require(
                worker is not None
                and worker.pid == before.pid
                and worker.returncode == (0 if status == "succeeded" else 42),
                "WORKER_REQUIRED",
            )
            env = change.env_provenance
            validate_job_output(dict(row), status, change.output_digest, env)
            # The owning worker and bound harvest establish production.
            # CAS kind describes only the first registration of these bytes.
            for digest in (env["environment_digest"], change.output_digest):
                require(
                    db.execute("SELECT 1 FROM artifacts WHERE digest=?", (digest,)).fetchone(),
                    "INVALID_PROVENANCE",
                )
        if status in ("succeeded", "abstained") and invalidated(
            db, change.run_id, row["created_at_seq"]
        ):
            status = "withdrawn"
        db.execute(
            """UPDATE runs SET status=?, output_digest=?, env_provenance_json=?, usage_json=?,
               failure_reason=?, completed_at_seq=?, withdrawn_at_seq=? WHERE run_id=?""",
            (
                status,
                change.output_digest,
                canonical(change.env_provenance),
                canonical(change.usage),
                change.failure_reason,
                seq,
                seq if status == "withdrawn" else None,
                change.run_id,
            ),
        )
