"""One private WAL authority. Immutable inputs and history are distinct from projections."""

import os
import sqlite3
import stat
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from dataclasses import asdict, dataclass
from hashlib import sha256
from pathlib import Path
from typing import Protocol

from devharness.custody.fs import FILE_FLAGS, canonical_workspace_path, verify_owner
from devharness.custody.ledger import require_patched_sqlite

from .codec import SAFE, Codec, Fields, Refusal, canonical, require, timestamp
from .objects import Hook, sync_dir
from .proofs import ProofPort

type DB = sqlite3.Connection


class Authority(ProofPort, Protocol):
    """Trusted, local, fail-closed host ports. No RPC or expensive work under the lock."""

    def owns(self, domain: str, root: Path) -> bool: ...
    def clock(self) -> str: ...
    def authorize(self, actor: str, operation: str, subject: str) -> bool: ...
    def accepts(self, purpose: str, key: str, actor: str) -> bool: ...


@dataclass(frozen=True, slots=True)
class Prefix:
    sequence: int
    event: str
    execution: str
    ordinal: int
    witness: str
    exposure: str
    budget: str
    position: int
    journal: str


@dataclass(frozen=True, slots=True)
class Binding:
    """Preverified T09 staging fence and T02 read set, never a worker-supplied grant."""

    task: bytes
    attempt: bytes
    lease: bytes
    invocation: str
    versions: bytes
    revision: int
    input_manifest: str | None = None


TABLES = {
    "domain_records": """namespace TEXT, revision INTEGER, actor TEXT, position INTEGER UNIQUE,
        payload BLOB, PRIMARY KEY(namespace,revision)""",
    "guard_proofs": """event TEXT, action TEXT, ordinal INTEGER, guard TEXT, proof TEXT UNIQUE,
        transition TEXT, PRIMARY KEY(event,action,ordinal)""",
    "holds": "digest TEXT PRIMARY KEY, expiry TEXT",
    "coordinator": "singleton INTEGER PRIMARY KEY CHECK(singleton=1), epoch INTEGER NOT NULL",
    "tasks": """task TEXT, revision INTEGER, workflow TEXT, step TEXT, state TEXT, attempt TEXT,
        binding BLOB, PRIMARY KEY(task,revision), UNIQUE(workflow,step)""",
    "barriers": """attempt TEXT PRIMARY KEY, task TEXT, revision INTEGER, reason TEXT,
         code TEXT, actor TEXT, position INTEGER UNIQUE""",
    "attempts": """id TEXT PRIMARY KEY, task TEXT, number INTEGER, token TEXT UNIQUE,
        original BLOB, final TEXT, UNIQUE(task,number)""",
    "versions": "entity TEXT PRIMARY KEY, revision INTEGER",
    "commands": """principal TEXT, scope TEXT, key TEXT, digest TEXT, result TEXT,
        PRIMARY KEY(principal,scope,key)""",
    "approvals": """signer TEXT, plan TEXT, nonce TEXT, digest TEXT UNIQUE,
        PRIMARY KEY(signer,plan,nonce)""",
    "scopes": "scope TEXT PRIMARY KEY, revision INTEGER",
    "recordings": """id TEXT PRIMARY KEY, actor TEXT, action TEXT, subject TEXT UNIQUE""",
    "events": """seq INTEGER PRIMARY KEY, id TEXT UNIQUE, digest TEXT UNIQUE,
        previous TEXT, recorded TEXT, journaled TEXT NOT NULL""",
    "winners": """task TEXT, revision INTEGER, id TEXT UNIQUE, publication TEXT UNIQUE,
        node TEXT UNIQUE, previous TEXT, seq INTEGER UNIQUE, status TEXT,
        PRIMARY KEY(task,revision)""",
    "parents": "node TEXT, parent TEXT, PRIMARY KEY(node,parent)",
    "dependencies": "node TEXT, edge TEXT, PRIMARY KEY(node,edge)",
    "outputs": """node TEXT, port TEXT, artifact TEXT, object TEXT, PRIMARY KEY(node,port)""",
    "results": "task TEXT, revision INTEGER, digest TEXT UNIQUE, PRIMARY KEY(task,revision)",
    "receipts": "id TEXT PRIMARY KEY, digest TEXT UNIQUE, command TEXT UNIQUE",
    "outbox": """id TEXT PRIMARY KEY, intent TEXT UNIQUE, key TEXT UNIQUE, digest TEXT UNIQUE,
        publication TEXT UNIQUE, request TEXT UNIQUE, receipt TEXT UNIQUE,
        commit_key TEXT UNIQUE""",
    "anchors": """ordinal INTEGER PRIMARY KEY, receipt TEXT UNIQUE, request TEXT UNIQUE,
        seq INTEGER UNIQUE""",
    "exposures": """seq INTEGER PRIMARY KEY, id TEXT UNIQUE, digest TEXT UNIQUE,
        root TEXT UNIQUE, event_seq INTEGER UNIQUE""",
    "branches": """branch TEXT PRIMARY KEY, study TEXT, parent TEXT, digest TEXT UNIQUE,
        admission TEXT, root_checkpoint TEXT, seq INTEGER""",
    "branch_uses": """branch TEXT, plan TEXT, principal TEXT, authorization TEXT, seq INTEGER,
        PRIMARY KEY(branch,plan,principal,authorization)""",
    "branch_nodes": "branch TEXT, node TEXT, PRIMARY KEY(branch,node)",
    "node_inputs": "node TEXT, artifact TEXT, PRIMARY KEY(node,artifact)",
    "admissions": """study TEXT, artifact TEXT, admission TEXT, seq INTEGER,
        PRIMARY KEY(study,artifact,admission)""",
    "refs": "digest TEXT PRIMARY KEY, length INTEGER",
    "identities": """kind TEXT, id TEXT, revision INTEGER, digest TEXT,
        PRIMARY KEY(kind,id,revision)""",
    "refusals": "position INTEGER PRIMARY KEY, actor TEXT, operation TEXT, subject TEXT, code TEXT",
}
SOURCES = {
    "metadata": """singleton INTEGER PRIMARY KEY CHECK(singleton=1), context BLOB, location TEXT,
        position INTEGER, head TEXT, quarantine TEXT, clinical_release_allowed INTEGER
        CHECK(clinical_release_allowed=0) NOT NULL""",
    "history": """position INTEGER PRIMARY KEY, previous TEXT, body BLOB, digest TEXT UNIQUE""",
    "envelopes": "digest TEXT PRIMARY KEY, raw BLOB",
}


def schema(db: DB, tables: dict[str, str]) -> None:
    for name, columns in tables.items():
        db.execute(f"CREATE TABLE {name} ({columns}) STRICT")
    for name in ("history", "envelopes"):
        if name in tables:
            for op in ("UPDATE", "DELETE"):
                db.execute(f"""CREATE TRIGGER {name}_{op} BEFORE {op} ON {name}
                    BEGIN SELECT RAISE(ABORT,'immutable'); END""")
    if "coordinator" in tables:
        db.execute("INSERT INTO coordinator VALUES (1,1)")


def one(db: DB, sql: str, *args: object) -> sqlite3.Row:
    row = db.execute(sql, args).fetchone()
    if row is None:
        raise Refusal("REFERENCE_MISSING")
    result: sqlite3.Row = row
    return result


def genesis(codec: Codec) -> Prefix:
    def key(kind: str) -> str:
        return codec.make("Genesis", {"kind": kind}).digest

    return Prefix(
        0,
        key("events"),
        key("execution"),
        0,
        key("witness"),
        key("exposure"),
        key("budget"),
        0,
        sha256(b"devharness.storage/1\0" + canonical(asdict(codec.context))).hexdigest(),
    )


def prefix(db: DB, initial: Prefix) -> Prefix:
    event = db.execute("SELECT seq,digest FROM events ORDER BY seq DESC LIMIT 1").fetchone()
    node = db.execute("SELECT node FROM winners ORDER BY seq DESC LIMIT 1").fetchone()
    anchor = db.execute(
        "SELECT ordinal,receipt FROM anchors ORDER BY ordinal DESC LIMIT 1"
    ).fetchone()
    exposure = db.execute("SELECT root FROM exposures ORDER BY seq DESC LIMIT 1").fetchone()
    pos, digest = one(db, "SELECT position,head FROM metadata")
    return Prefix(
        event[0] if event else 0,
        event[1] if event else initial.event,
        node[0] if node else initial.execution,
        anchor[0] if anchor else 0,
        anchor[1] if anchor else initial.witness,
        exposure[0] if exposure else initial.exposure,
        initial.budget,
        pos,
        digest,
    )


def journal_digest(previous: str, raw: bytes) -> str:
    return sha256(b"devharness.storage.entry/1\0" + bytes.fromhex(previous) + raw).hexdigest()


def stamp_event(db: DB, entry: Fields, instant: str) -> None:
    """Sample the trusted writer clock after final checks, separately from wire time."""
    seq, recorded = one(db, "SELECT seq,recorded FROM events ORDER BY seq DESC LIMIT 1")
    require(recorded <= entry["time"] <= timestamp(instant), "PREFIX_DIVERGENCE")
    if seq > 1:
        previous = one(db, "SELECT journaled FROM events WHERE seq=?", seq - 1)[0]
        # Creation names the committed predecessor, even for work on an older cut.
        require(previous <= recorded, "PREFIX_DIVERGENCE")
    db.execute("UPDATE events SET journaled=? WHERE seq=?", (instant, seq))
    entry["data"]["journaled_at"] = instant


def append(db: DB, entry: Fields) -> None:
    pos, previous = one(db, "SELECT position,head FROM metadata")
    require(0 <= pos < SAFE)
    raw = canonical(entry)
    digest = journal_digest(previous, raw)
    db.execute("INSERT INTO history VALUES(?,?,?,?)", (pos + 1, previous, raw, digest))
    db.execute("UPDATE metadata SET position=?,head=?", (pos + 1, digest))


class Database:
    """Creation is exclusive. Opening an existing authority never initializes a replacement."""

    def __init__(self, root: Path, codec: Codec, create: bool, hook: Hook):
        require_patched_sqlite()
        self.root = canonical_workspace_path(root)
        self.path = root / "authority.sqlite"
        self.hook = hook
        self.context = canonical(asdict(codec.context))
        self.initial = genesis(codec)
        if create:
            root.mkdir(mode=0o700)
            sync_dir(root.parent)
            os.close(os.open(self.path, FILE_FLAGS | os.O_CREAT | os.O_EXCL | os.O_RDWR, 0o600))
            with self.connect(initialize=True) as db:
                db.execute("BEGIN IMMEDIATE")
                schema(db, SOURCES | TABLES)
                db.execute(
                    "INSERT INTO metadata VALUES(1,?,?,0,?,NULL,0)",
                    (self.context, str(root), self.initial.journal),
                )
                db.commit()
            sync_dir(root)
        else:
            with self.connect():
                pass

    @contextmanager
    def connect(self, *, initialize: bool = False, inspect: bool = False) -> Iterator[DB]:
        verify_owner(self.root.lstat(), stat.S_IFDIR, 0o700)
        verify_owner(self.path.lstat(), stat.S_IFREG, 0o600)
        for suffix in ("-wal", "-shm", "-journal"):
            try:
                sidecar = Path(str(self.path) + suffix)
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
        with closing(
            sqlite3.connect(
                self.path.as_uri() + "?mode=rw", uri=True, isolation_level=None, timeout=15
            )
        ) as db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA trusted_schema=OFF")
            mode = "PRAGMA journal_mode=WAL" if initialize else "PRAGMA journal_mode"
            require(one(db, mode)[0] == "wal", "OBJECT_NOT_DURABLE")
            db.execute("PRAGMA synchronous=FULL")
            require(one(db, "PRAGMA synchronous")[0] == 2, "OBJECT_NOT_DURABLE")
            if not initialize:
                self.check(db, inspect)
            yield db

    def check(self, db: DB, inspect: bool = False) -> None:
        row = one(db, "SELECT * FROM metadata WHERE singleton=1")
        require(
            row["context"] == self.context and row["location"] == str(self.root), "WRONG_DOMAIN"
        )
        if row["quarantine"] and not inspect:
            raise Refusal("UNKNOWN_HISTORY")

    @contextmanager
    def write(self, action: str, final_check: Callable[[], None] | None = None) -> Iterator[DB]:
        with self.connect() as db:
            db.execute("BEGIN IMMEDIATE")
            self.hook("locked_" + action)
            self.check(db)
            try:
                yield db
                self.hook("before_" + action + "_commit")
                if final_check is not None:
                    final_check()
                db.commit()
                self.hook("after_" + action + "_commit")
            except sqlite3.IntegrityError as exc:
                raise Refusal("DUPLICATE_ID") from exc
            finally:
                if db.in_transaction:
                    db.rollback()

    def quarantine(self, reason: str) -> None:
        with self.connect(inspect=True) as db:
            db.execute("UPDATE metadata SET quarantine=coalesce(quarantine,?)", (reason,))
