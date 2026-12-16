"""Historical facts only. The immutable source is never a SQLite endpoint."""

import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
from shutil import copyfile
from tempfile import TemporaryDirectory

from devharness.custody.canonical import parse_strict_json
from devharness.custody.ledger import SCHEMA_VERSION, CustodyLedger, require_patched_sqlite
from devharness.custody.policy import WorkspacePolicy
from devharness.custody.trust import load_trust_store
from devharness.custody.v3.codec import Refusal, require

from .history import KeyHistory, approvals, artifacts, nodes, reconcile
from .snapshot import DB as DB
from .snapshot import WAL, Member, check_policy, scan, stamp, verify_wal

type Identity = tuple[str, str, str | None]


@dataclass(frozen=True)
class Archive:
    policy: WorkspacePolicy
    ledger: str
    events: int
    head: str
    root: str
    count: int
    wal: bool
    identities: tuple[Identity, ...]
    outcomes: tuple[tuple[str, str, str], ...]
    aims: tuple[tuple[str, str, str, str], ...]
    stale: tuple[str, ...]
    signatures: tuple[tuple[str, str], ...]
    members: tuple[Member, ...]
    paths: tuple[str, ...]
    public_keys: tuple[str, ...]
    unresolved_branches: tuple[str, ...]

    def unchanged(self, source: Path) -> bool:
        """Small final writer check after the full content verification outside SQLite."""
        return all(stamp((source / m.name).lstat()) == m.stamp for m in self.members)

    def stable(self, source: Path) -> bool:
        return (
            check_policy(source) == self.policy and scan(source, paths=self.paths) == self.members
        )


def identities(db: sqlite3.Connection, workspace: str, ledger: str) -> tuple[Identity, ...]:
    rows: list[Identity] = [("workspace", workspace, None), ("ledger", ledger, None)]
    for table, kind, col in (
        ("sessions", "session", "session_id"),
        ("events", "event", "event_id"),
        ("artifacts", "artifact", "artifact_id"),
        ("branches", "branch", "branch_id"),
        ("plans", "plan", "plan_id"),
        ("approvals", "approval", "approval_id"),
        ("runs", "run", "run_id"),
        ("critic_reviews", "review", "review_id"),
        ("joint_families", "joint_family", "family_id"),
    ):
        rows.extend((kind, r[0], None) for r in db.execute(f"SELECT {col} FROM {table} ORDER BY 1"))
    rows.extend(
        ("aim", a, s) for a, s in db.execute("SELECT aim_id,session_id FROM aims ORDER BY 2,1")
    )
    require(
        all(type(key) is str and key for _, key, _ in rows) and len(set(rows)) == len(rows),
        "IDENTITY_CONFLICT",
    )
    return tuple(rows)


def read_copy(source: Path, root: Path, policy: WorkspacePolicy, keys: KeyHistory) -> Archive:
    require_patched_sqlite()
    gate = root.parent / "gate"
    gate.mkdir(mode=0o700)
    first = scan(source, gate)
    wal = verify_wal(gate / WAL)
    path = root.parent / "ledger.sqlite3"
    copyfile(gate / DB, path)
    path.chmod(0o600)
    if wal:
        copyfile(gate / WAL, Path(str(path) + "-wal"))
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        meta = db.execute("SELECT * FROM ledger_meta").fetchone()
        require(meta and meta["schema_version"] == SCHEMA_VERSION, "UNKNOWN_VERSION")
        require(
            ("workspace_mode" not in meta.keys() or meta["workspace_mode"] in (None, "public_only"))
            and not db.execute(
                "SELECT 1 FROM sessions WHERE workspace_mode!='public_only'"
            ).fetchone()
            and not db.execute("SELECT 1 FROM artifacts WHERE privacy_class!='public'").fetchone()
            and not db.execute("SELECT 1 FROM private_identifiers").fetchone(),
            "FORBIDDEN",
        )
        require(
            db.execute("PRAGMA integrity_check(1)").fetchone()[0] == "ok"
            and db.execute("PRAGMA foreign_key_check").fetchone() is None
        )
        ok, events, head = CustodyLedger(path, read_only=True).verify_detached_migration_ledger()
        require(ok)
        require(
            not db.execute("""SELECT 1 FROM plans p LEFT JOIN aims a ON
            p.session_id=a.session_id AND p.aim_id=a.aim_id
            WHERE p.aim_id IS NOT NULL AND a.aim_id IS NULL""").fetchone(),
            "IDENTITY_CONFLICT",
        )
        paths = tuple(row[0] for row in db.execute("SELECT relative_path FROM artifacts"))
        require(
            len(paths) <= 4096
            and all(
                path and not Path(path).is_absolute() and ".." not in Path(path).parts
                for path in paths
            )
        )
        members = scan(source, root, paths=paths)
        require(set(first) <= set(members) and check_policy(root) == policy, "INPUT_MISMATCH")
        head_dag, chain = nodes(root, members)
        unresolved = reconcile(db, chain, artifacts(db, members))
        archived = load_trust_store(root, required=False)
        all_keys = tuple(dict.fromkeys((*keys.keys, *archived.values())))
        history = KeyHistory(all_keys, keys.revoked)
        runs = tuple(
            (rid, parse_strict_json(body)["status"], tier)
            for rid, body, tier in db.execute(
                """SELECT r.run_id,r.receipt_json,r.evidence_tier FROM events e
                JOIN runs r ON json_extract(e.payload_json,'$.run_id')=r.run_id
                WHERE e.kind IN ('run_completed','run_failed','run_abstained','run_cancelled')
                ORDER BY e.seq"""
            )
        )
        aims = tuple(
            (s, a, state, tier)
            for s, a, state, tier in db.execute(
                "SELECT session_id,aim_id,epistemic_state,claim_tier FROM aims ORDER BY 1,2"
            )
        )
        stale = tuple(
            r[0] for r in db.execute("SELECT review_id FROM critic_reviews WHERE stale=1")
        )
        ledger = meta["ledger_id"]
        return Archive(
            policy,
            ledger,
            events,
            head,
            head_dag,
            len(chain),
            wal,
            identities(db, policy.workspace_id, ledger),
            runs,
            aims,
            stale,
            approvals(db, history),
            members,
            paths,
            tuple(k.model_dump_json() for k in all_keys),
            unresolved,
        )


@contextmanager
def snapshot(source: Path, scratch: Path, keys: KeyHistory) -> Iterator[tuple[Archive, Path]]:
    require(source.is_absolute() and source.resolve() == source, "FORBIDDEN")
    require(scratch.resolve() == scratch and not scratch.is_relative_to(source), "FORBIDDEN")
    with TemporaryDirectory(dir=scratch) as tmp:
        root = Path(tmp) / "archive"
        try:
            policy = check_policy(source)
            root.mkdir(mode=0o700)
            result = read_copy(source, root, policy, keys)
            require(result.stable(source), "INPUT_MISMATCH")
        except Refusal:
            raise
        except (
            OSError,
            sqlite3.Error,
            ValueError,
            KeyError,
            IndexError,
            TypeError,
            OverflowError,
            RecursionError,
            RuntimeError,
            AttributeError,
        ) as exc:
            raise Refusal("UNKNOWN_HISTORY") from exc
        yield result, root


NO_KEYS = KeyHistory()


def inspect_archive(source: Path, scratch: Path, keys: KeyHistory = NO_KEYS) -> Archive:
    with snapshot(source, scratch, keys) as (archive, _):
        return archive
