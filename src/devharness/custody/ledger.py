"""Single WAL SQLite custody ledger with row-to-row SHA-256 chain and immutability triggers."""

from __future__ import annotations

import os
import re
import sqlite3
import stat
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from devharness.custody.canonical import (
    canonical_json_str,
    parse_strict_json,
    sha256_bytes,
    sha256_json,
    utc_now_iso,
)
from devharness.custody.fs import canonical_workspace_path

GENESIS_SHA256 = sha256_bytes(b"devharness.ledger.v2.genesis")
SCHEMA_VERSION = "devharness.ledger/2"
MIN_SQLITE_VERSION = (3, 51, 3)
SAFE_ARTIFACT_ID_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")

_DDL_STATEMENTS: tuple[str, ...] = (
    """
    CREATE TABLE IF NOT EXISTS ledger_meta (
        singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
        schema_version TEXT NOT NULL CHECK(schema_version = 'devharness.ledger/2'),
        ledger_id TEXT NOT NULL UNIQUE,
        workspace_mode TEXT CHECK(workspace_mode IN ('public_only', 'private_offline')),
        clinical_release_allowed INTEGER NOT NULL DEFAULT 0 CHECK(clinical_release_allowed = 0),
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS events (
        seq INTEGER PRIMARY KEY AUTOINCREMENT,
        event_id TEXT NOT NULL UNIQUE,
        session_id TEXT NOT NULL,
        kind TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        payload_sha256 TEXT NOT NULL,
        prev_sha256 TEXT NOT NULL,
        event_sha256 TEXT NOT NULL UNIQUE,
        created_at TEXT NOT NULL,
        clinical_release_allowed INTEGER NOT NULL DEFAULT 0 CHECK(clinical_release_allowed = 0)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS sessions (
        session_id TEXT PRIMARY KEY,
        title TEXT NOT NULL,
        workspace_mode TEXT NOT NULL CHECK(workspace_mode IN ('public_only', 'private_offline')),
        revision INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS artifacts (
        artifact_id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL REFERENCES sessions(session_id),
        relative_path TEXT NOT NULL,
        sha256 TEXT NOT NULL,
        format TEXT NOT NULL,
        measurement_class TEXT NOT NULL CHECK(measurement_class IN (
            'raw_integer_counts',
            'length_scaled_expected_counts',
            'ambient_adjusted_counts',
            'continuous_normalized',
            'metadata_only',
            'derived_result',
            'plot_spec'
        )),
        count_1_verified INTEGER NOT NULL CHECK(
            count_1_verified IN (0, 1)
            AND (
                count_1_verified = 0
                OR (
                    tainted_noncount = 0
                    AND measurement_class IN ('raw_integer_counts', 'length_scaled_expected_counts')
                )
            )
        ),
        tainted_noncount INTEGER NOT NULL CHECK(tainted_noncount IN (0, 1)),
        privacy_class TEXT NOT NULL CHECK(privacy_class IN ('public', 'private')),
        source_lane TEXT NOT NULL CHECK(source_lane IN (
            'intake', 'tier1_curated', 'tier2_exploratory', 'export'
        )),
        metadata_json TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS artifact_lineage (
        child_artifact_id TEXT NOT NULL REFERENCES artifacts(artifact_id),
        parent_artifact_id TEXT NOT NULL REFERENCES artifacts(artifact_id),
        relation TEXT NOT NULL,
        PRIMARY KEY(child_artifact_id, parent_artifact_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS branches (
        branch_id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL REFERENCES sessions(session_id),
        parent_branch_id TEXT,
        title TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN ('active', 'retired')),
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS aims (
        aim_id TEXT NOT NULL,
        session_id TEXT NOT NULL REFERENCES sessions(session_id),
        branch_id TEXT NOT NULL REFERENCES branches(branch_id),
        kind TEXT NOT NULL,
        question TEXT NOT NULL,
        estimand TEXT NOT NULL,
        claim_type TEXT NOT NULL,
        epistemic_state TEXT NOT NULL CHECK(epistemic_state IN (
            'E0', 'E1', 'E2', 'E3', 'E4', 'E5', 'E6', 'E_ABSTAIN'
        )),
        claim_tier TEXT NOT NULL DEFAULT 'none' CHECK(claim_tier IN ('none', 'L1', 'L2', 'L3')),
        disposition TEXT NOT NULL DEFAULT 'active',
        definition_json TEXT NOT NULL,
        outcome_json TEXT,
        clinical_release_allowed INTEGER NOT NULL DEFAULT 0 CHECK(clinical_release_allowed = 0),
        updated_revision INTEGER NOT NULL DEFAULT 0,
        PRIMARY KEY(session_id, aim_id)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS plans (
        plan_id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL REFERENCES sessions(session_id),
        aim_id TEXT,
        branch_id TEXT NOT NULL REFERENCES branches(branch_id),
        purpose TEXT NOT NULL CHECK(purpose IN ('exploratory', 'confirmatory', 'benchmark')),
        execution_lane TEXT NOT NULL CHECK(
            execution_lane IN ('tier1_curated', 'tier2_exploratory')
        ),
        kernel_id TEXT NOT NULL,
        calibration_status TEXT NOT NULL CHECK(calibration_status IN (
            'calibrated_L2', 'uncalibrated_L1', 'operator_acknowledged_L1'
        )),
        plan_json TEXT NOT NULL,
        plan_sha256 TEXT NOT NULL UNIQUE,
        clinical_release_allowed INTEGER NOT NULL DEFAULT 0 CHECK(clinical_release_allowed = 0),
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS approvals (
        approval_id TEXT PRIMARY KEY,
        plan_id TEXT NOT NULL REFERENCES plans(plan_id),
        plan_sha256 TEXT NOT NULL,
        role TEXT NOT NULL CHECK(role IN ('author', 'reviewer', 'operator', 'calibrator')),
        key_id TEXT NOT NULL,
        signer_id TEXT NOT NULL,
        public_key_sha256 TEXT NOT NULL,
        nonce TEXT NOT NULL UNIQUE,
        approval_sha256 TEXT NOT NULL UNIQUE,
        signature TEXT NOT NULL,
        payload_json TEXT NOT NULL,
        verified_at TEXT NOT NULL,
        event_seq INTEGER NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS runs (
        run_id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL REFERENCES sessions(session_id),
        plan_id TEXT NOT NULL REFERENCES plans(plan_id),
        plan_sha256 TEXT NOT NULL,
        status TEXT NOT NULL CHECK(status IN (
            'queued', 'running', 'completed', 'failed', 'cancelled'
        )),
        backend TEXT NOT NULL,
        tasks_json TEXT NOT NULL,
        receipt_json TEXT,
        receipt_sha256 TEXT,
        evidence_tier TEXT NOT NULL DEFAULT 'none' CHECK(evidence_tier IN (
            'none', 'L1', 'L2', 'L3'
        )),
        clinical_release_allowed INTEGER NOT NULL DEFAULT 0 CHECK(clinical_release_allowed = 0),
        created_at TEXT NOT NULL,
        updated_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS dependency_edges (
        session_id TEXT NOT NULL REFERENCES sessions(session_id),
        source_kind TEXT NOT NULL,
        source_id TEXT NOT NULL,
        target_kind TEXT NOT NULL,
        target_id TEXT NOT NULL,
        edge_use TEXT NOT NULL CHECK(edge_use IN ('compute', 'claim')),
        PRIMARY KEY(session_id, source_kind, source_id, target_kind, target_id, edge_use)
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS critic_reviews (
        review_id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL REFERENCES sessions(session_id),
        aim_id TEXT NOT NULL,
        run_id TEXT REFERENCES runs(run_id),
        verdict TEXT NOT NULL CHECK(verdict IN ('PASS', 'VETO', 'ABSTAIN')),
        claim_tier TEXT NOT NULL CHECK(claim_tier IN ('none', 'L1', 'L2', 'L3')),
        stale INTEGER NOT NULL DEFAULT 0 CHECK(stale IN (0, 1)),
        report_json TEXT NOT NULL,
        report_sha256 TEXT NOT NULL,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS joint_families (
        family_id TEXT PRIMARY KEY,
        session_id TEXT NOT NULL REFERENCES sessions(session_id),
        procedure TEXT NOT NULL CHECK(procedure IN ('BH', 'BY', 'holm', 'stageR_OFDR')),
        status TEXT NOT NULL CHECK(status IN ('frozen', 'released', 'invalidated')),
        specification_json TEXT NOT NULL,
        specification_sha256 TEXT NOT NULL,
        release_json TEXT,
        release_sha256 TEXT,
        created_at TEXT NOT NULL
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS private_identifiers (
        identifier TEXT PRIMARY KEY,
        recorded_at TEXT NOT NULL
    )
    """,
)

_IMMUTABLE_TABLES: tuple[str, ...] = (
    "ledger_meta",
    "events",
    "approvals",
    "plans",
    "artifacts",
    "artifact_lineage",
)


def require_patched_sqlite() -> tuple[int, int, int]:
    """Ensure SQLite runtime supports safe WAL concurrency (>= 3.51.3)."""
    version = sqlite3.sqlite_version_info
    if version < MIN_SQLITE_VERSION:
        raise RuntimeError(
            f"SQLite >= {MIN_SQLITE_VERSION} required for WAL custody; found {version}"
        )
    return (int(version[0]), int(version[1]), int(version[2]))


def _compute_event_sha256(
    *,
    event_id: str,
    session_id: str,
    kind: str,
    payload_sha256: str,
    prev_sha256: str,
    created_at: str,
) -> str:
    return sha256_json(
        {
            "event_id": event_id,
            "session_id": session_id,
            "kind": kind,
            "payload_sha256": payload_sha256,
            "prev_sha256": prev_sha256,
            "created_at": created_at,
        }
    )


class CustodyLedger:
    """Single WAL SQLite epistemic and custody ledger with append-only event chaining."""

    def __init__(self, db_path: Path, *, workspace_mode: str | None = None) -> None:
        require_patched_sqlite()
        resolved = canonical_workspace_path(db_path.parent) / db_path.name
        if resolved.is_symlink():
            raise PermissionError("Ledger database path must not be a symlink")
        self.db_path = resolved
        self.db_path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._init_schema(workspace_mode=workspace_mode)

    def _enforce_private_db_perms(self) -> None:
        for suffix in ("", "-wal", "-shm"):
            p = Path(f"{self.db_path}{suffix}")
            if p.is_symlink():
                raise PermissionError("Ledger SQLite file must not be a symlink")
            if p.exists():
                info = os.stat(p, follow_symlinks=False)
                if info.st_uid != os.getuid() or not stat.S_ISREG(info.st_mode):
                    raise PermissionError("Ledger file must be an owner regular file")
                if (stat.S_IMODE(info.st_mode) & 0o077) != 0:
                    os.chmod(p, 0o600)

    def _connect(self) -> sqlite3.Connection:
        if self.db_path.is_symlink():
            raise PermissionError("Ledger database path must not be a symlink")
        if self.db_path.exists():
            info = os.stat(self.db_path, follow_symlinks=False)
            if info.st_uid != os.getuid() or not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise PermissionError("Ledger database must be an owner-only regular file")
        conn = sqlite3.connect(self.db_path, isolation_level=None, timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON")
        conn.execute("PRAGMA synchronous = FULL")
        mode = conn.execute("PRAGMA journal_mode = WAL").fetchone()[0]
        if str(mode).lower() != "wal":
            conn.close()
            raise RuntimeError(f"Expected WAL journal_mode, got {mode!r}")
        self._enforce_private_db_perms()
        return conn

    def _init_schema(self, *, workspace_mode: str | None = None) -> None:
        with self.transaction() as conn:
            for ddl in _DDL_STATEMENTS:
                conn.execute(ddl)
            cols = {
                str(r["name"]) for r in conn.execute("PRAGMA table_info(ledger_meta)").fetchall()
            }
            if "workspace_mode" not in cols:
                conn.execute(
                    "ALTER TABLE ledger_meta ADD COLUMN workspace_mode TEXT "
                    "CHECK(workspace_mode IN ('public_only', 'private_offline'))"
                )
            for table in _IMMUTABLE_TABLES:
                for action in ("UPDATE", "DELETE"):
                    name = f"{table}_no_{action.lower()}"
                    conn.execute(
                        f"CREATE TRIGGER IF NOT EXISTS {name} BEFORE {action} ON {table} "
                        "BEGIN SELECT RAISE(ABORT, 'append-only ledger'); END"
                    )
            conn.execute(
                "CREATE TRIGGER IF NOT EXISTS runs_no_delete BEFORE DELETE ON runs "
                "BEGIN SELECT RAISE(ABORT, 'append-only ledger'); END"
            )
            conn.execute(
                "CREATE TRIGGER IF NOT EXISTS runs_no_update_terminal BEFORE UPDATE ON runs "
                "WHEN OLD.status IN ('completed', 'failed', 'cancelled') "
                "BEGIN SELECT RAISE(ABORT, 'terminal run is immutable'); END"
            )
            conn.execute(
                "CREATE TRIGGER IF NOT EXISTS critic_reviews_no_delete "
                "BEFORE DELETE ON critic_reviews "
                "BEGIN SELECT RAISE(ABORT, 'append-only ledger'); END"
            )
            conn.execute(
                "CREATE TRIGGER IF NOT EXISTS critic_reviews_monotonic_stale "
                "BEFORE UPDATE ON critic_reviews "
                "WHEN NOT (OLD.stale = 0 AND NEW.stale = 1 "
                "AND NEW.review_id = OLD.review_id "
                "AND NEW.session_id = OLD.session_id "
                "AND NEW.aim_id = OLD.aim_id "
                "AND NEW.run_id IS OLD.run_id "
                "AND NEW.verdict = OLD.verdict "
                "AND NEW.claim_tier = OLD.claim_tier "
                "AND NEW.report_json = OLD.report_json "
                "AND NEW.report_sha256 = OLD.report_sha256 "
                "AND NEW.created_at = OLD.created_at) "
                "BEGIN SELECT RAISE(ABORT, 'critic_reviews immutable except stale 0->1'); END"
            )
            row = conn.execute(
                "SELECT ledger_id, workspace_mode FROM ledger_meta WHERE singleton = 1"
            ).fetchone()
            if row is None:
                conn.execute(
                    "INSERT INTO ledger_meta (singleton, schema_version, ledger_id, "
                    "workspace_mode, clinical_release_allowed, created_at) "
                    "VALUES (1, ?, ?, ?, 0, ?)",
                    (SCHEMA_VERSION, uuid.uuid4().hex, workspace_mode, utc_now_iso()),
                )
            elif (
                workspace_mode is not None
                and row["workspace_mode"] is not None
                and str(row["workspace_mode"]) != workspace_mode
            ):
                raise PermissionError(
                    f"Ledger workspace_mode {row['workspace_mode']!r} != {workspace_mode!r}"
                )
            ws_row = conn.execute(
                "SELECT session_id FROM sessions WHERE session_id = '_workspace'"
            ).fetchone()
            if ws_row is None and workspace_mode in ("public_only", "private_offline"):
                now = utc_now_iso()
                conn.execute(
                    "INSERT INTO sessions (session_id, title, workspace_mode, revision, "
                    "created_at, updated_at) "
                    "VALUES ('_workspace', 'Workspace Control', ?, 0, ?, ?)",
                    (workspace_mode, now, now),
                )
        self._enforce_private_db_perms()

    def verify_workspace_mode(self, expected_mode: str) -> None:
        """Fail closed if stored ledger workspace_mode conflicts with expected policy mode."""
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT workspace_mode FROM ledger_meta WHERE singleton = 1"
            ).fetchone()
            if row is not None and row["workspace_mode"] is not None:
                if str(row["workspace_mode"]) != expected_mode:
                    raise PermissionError(
                        f"Ledger workspace_mode {row['workspace_mode']!r} != {expected_mode!r}"
                    )
            s_rows = conn.execute(
                "SELECT DISTINCT workspace_mode FROM sessions WHERE session_id != '_workspace'"
            ).fetchall()
            for s in s_rows:
                if str(s["workspace_mode"]) != expected_mode:
                    raise PermissionError(
                        f"Session workspace_mode {s['workspace_mode']!r} != {expected_mode!r}"
                    )

    @contextmanager
    def transaction(self) -> Iterator[sqlite3.Connection]:
        """Execute an immediate ACID transaction."""
        conn = self._connect()
        try:
            conn.execute("BEGIN IMMEDIATE")
            yield conn
            conn.execute("COMMIT")
        except Exception:
            if conn.in_transaction:
                conn.execute("ROLLBACK")
            raise
        finally:
            conn.close()

    def append_event(
        self,
        conn: sqlite3.Connection,
        *,
        session_id: str,
        kind: str,
        payload: dict[str, Any],
    ) -> tuple[int, str]:
        """Append a chained event row within an active transaction."""
        if not conn.in_transaction:
            raise RuntimeError("append_event requires an active transaction")
        payload_str = canonical_json_str(payload)
        payload_sha = sha256_bytes(payload_str.encode("utf-8"))
        prev_row = conn.execute(
            "SELECT event_sha256 FROM events ORDER BY seq DESC LIMIT 1"
        ).fetchone()
        prev_sha = str(prev_row["event_sha256"]) if prev_row is not None else GENESIS_SHA256
        event_id = f"evt-{uuid.uuid4().hex}"
        created_at = utc_now_iso()
        event_sha = _compute_event_sha256(
            event_id=event_id,
            session_id=session_id,
            kind=kind,
            payload_sha256=payload_sha,
            prev_sha256=prev_sha,
            created_at=created_at,
        )
        cur = conn.execute(
            "INSERT INTO events (event_id, session_id, kind, payload_json, payload_sha256, "
            "prev_sha256, event_sha256, created_at, clinical_release_allowed) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0)",
            (
                event_id,
                session_id,
                kind,
                payload_str,
                payload_sha,
                prev_sha,
                event_sha,
                created_at,
            ),
        )
        return int(cur.lastrowid or 0), event_sha

    def _verify_triggers_and_meta(self, conn: sqlite3.Connection) -> None:
        expected_triggers = {
            f"{tbl}_no_{act.lower()}" for tbl in _IMMUTABLE_TABLES for act in ("UPDATE", "DELETE")
        } | {
            "runs_no_delete",
            "runs_no_update_terminal",
            "critic_reviews_no_delete",
            "critic_reviews_monotonic_stale",
        }
        trig_rows = conn.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'").fetchall()
        present = {str(r["name"]) for r in trig_rows}
        missing = sorted(expected_triggers - present)
        if missing:
            raise ValueError(f"Missing custody immutability triggers: {missing}")
        meta = conn.execute(
            "SELECT clinical_release_allowed FROM ledger_meta WHERE singleton = 1"
        ).fetchone()
        if meta is None or int(meta["clinical_release_allowed"]) != 0:
            raise ValueError("ledger_meta clinical_release_allowed invariant violated")

    @staticmethod
    def _verify_critic_and_run_integrity(
        review_rows: list[sqlite3.Row], run_rows: list[sqlite3.Row]
    ) -> None:
        for cr in review_rows:
            parsed_rep = parse_strict_json(str(cr["report_json"]))
            if (
                not isinstance(parsed_rep, dict)
                or parsed_rep.get("clinical_release_allowed") is not False
            ):
                raise ValueError(
                    f"Critic review clinical_release_allowed violated: {cr['review_id']}"
                )
            if str(parsed_rep.get("verdict")) != str(cr["verdict"]) or str(
                parsed_rep.get("claim_tier")
            ) != str(cr["claim_tier"]):
                raise ValueError(
                    f"Critic review columns disagree with signed report: {cr['review_id']}"
                )
            if sha256_json(parsed_rep) != str(cr["report_sha256"]):
                raise ValueError(f"Critic review tamper detected for review_id={cr['review_id']}")
        for rr in run_rows:
            if int(rr["clinical_release_allowed"]) != 0:
                raise ValueError(f"Run clinical_release_allowed violated: {rr['run_id']}")
            if rr["receipt_json"] is not None or rr["receipt_sha256"] is not None:
                if rr["receipt_json"] is None or rr["receipt_sha256"] is None:
                    raise ValueError(f"Incomplete run receipt fields for run_id={rr['run_id']}")
                parsed_rec = parse_strict_json(str(rr["receipt_json"]))
                if (
                    not isinstance(parsed_rec, dict)
                    or parsed_rec.get("clinical_release_allowed") is not False
                ):
                    raise ValueError(
                        f"Run receipt clinical_release_allowed violated: {rr['run_id']}"
                    )
                if sha256_json(parsed_rec) != str(rr["receipt_sha256"]):
                    raise ValueError(f"Run receipt tamper detected for run_id={rr['run_id']}")

    def verify_chain(self) -> tuple[bool, int, str]:
        """Verify immutability triggers, event chain, plans digests, and approvals links."""
        conn = self._connect()
        try:
            self._verify_triggers_and_meta(conn)
            rows = conn.execute(
                "SELECT seq, event_id, session_id, kind, payload_json, payload_sha256, "
                "prev_sha256, event_sha256, created_at, clinical_release_allowed "
                "FROM events ORDER BY seq ASC"
            ).fetchall()
            plan_rows = conn.execute(
                "SELECT plan_id, plan_json, plan_sha256, clinical_release_allowed FROM plans"
            ).fetchall()
            app_rows = conn.execute(
                "SELECT approval_id, plan_id, plan_sha256 FROM approvals"
            ).fetchall()
            review_rows = conn.execute(
                "SELECT review_id, verdict, claim_tier, report_json, report_sha256 "
                "FROM critic_reviews"
            ).fetchall()
            run_rows = conn.execute(
                "SELECT run_id, receipt_json, receipt_sha256, clinical_release_allowed FROM runs"
            ).fetchall()
        finally:
            conn.close()
        plan_digests: dict[str, str] = {}
        for pr in plan_rows:
            if int(pr["clinical_release_allowed"]) != 0:
                raise ValueError("plan clinical_release_allowed violated")
            parsed_plan = parse_strict_json(str(pr["plan_json"]))
            if sha256_json(parsed_plan) != str(pr["plan_sha256"]):
                raise ValueError(f"Plan digest tamper detected for plan_id={pr['plan_id']}")
            plan_digests[str(pr["plan_id"])] = str(pr["plan_sha256"])
        for ar in app_rows:
            pid = str(ar["plan_id"])
            if pid not in plan_digests or plan_digests[pid] != str(ar["plan_sha256"]):
                raise ValueError(f"Approval {ar['approval_id']} does not bind stored plan digest")
        expected_prev = GENESIS_SHA256
        expected_seq = 1
        for row in rows:
            if int(row["seq"]) != expected_seq:
                raise ValueError(
                    f"Event sequence gap at seq={row['seq']} (expected {expected_seq})"
                )
            if int(row["clinical_release_allowed"]) != 0:
                raise ValueError("clinical_release_allowed violated")
            parse_strict_json(str(row["payload_json"]))
            actual_payload_sha = sha256_bytes(str(row["payload_json"]).encode("utf-8"))
            if actual_payload_sha != row["payload_sha256"]:
                raise ValueError(f"Payload tamper detected at seq={row['seq']}")
            if row["prev_sha256"] != expected_prev:
                raise ValueError(f"Chain break at seq={row['seq']}")
            expected_event_sha = _compute_event_sha256(
                event_id=str(row["event_id"]),
                session_id=str(row["session_id"]),
                kind=str(row["kind"]),
                payload_sha256=actual_payload_sha,
                prev_sha256=expected_prev,
                created_at=str(row["created_at"]),
            )
            if row["event_sha256"] != expected_event_sha:
                raise ValueError(f"Event digest tamper detected at seq={row['seq']}")
            expected_prev = expected_event_sha
            expected_seq += 1
        self._verify_critic_and_run_integrity(review_rows, run_rows)
        return True, len(rows), expected_prev

    def add_private_identifiers(self, identifiers: list[str]) -> int:
        """Persist workspace private donor/sample identifiers across daemon restarts."""
        cleaned = sorted({str(x).strip() for x in identifiers if len(str(x).strip()) >= 2})
        if not cleaned:
            return 0
        now = utc_now_iso()
        with self.transaction() as conn:
            conn.executemany(
                "INSERT OR IGNORE INTO private_identifiers (identifier, recorded_at) VALUES (?, ?)",
                [(ident, now) for ident in cleaned],
            )
        return len(cleaned)

    def list_private_identifiers(self, *, limit: int = 5000) -> list[str]:
        """Return persisted workspace private identifiers for outbound diagnostic redaction."""
        with self.transaction() as conn:
            rows = conn.execute(
                "SELECT identifier FROM private_identifiers ORDER BY identifier ASC LIMIT ?",
                (int(limit),),
            ).fetchall()
        return [str(r["identifier"]) for r in rows]

    def freeze_joint_family(
        self,
        *,
        family_id: str,
        session_id: str,
        procedure: str,
        specification: dict[str, Any],
    ) -> dict[str, Any]:
        """Freeze a confirmatory joint multiplicity family specification in SQLite."""
        spec_str = canonical_json_str(specification)
        spec_sha = sha256_bytes(spec_str.encode("utf-8"))
        now = utc_now_iso()
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO joint_families (family_id, session_id, procedure, status, "
                "specification_json, specification_sha256, created_at) "
                "VALUES (?, ?, ?, 'frozen', ?, ?, ?)",
                (family_id, session_id, procedure, spec_str, spec_sha, now),
            )
            self.append_event(
                conn,
                session_id=session_id,
                kind="joint_family_frozen",
                payload={"family_id": family_id, "procedure": procedure, "spec_sha256": spec_sha},
            )
        return {"family_id": family_id, "status": "frozen", "specification_sha256": spec_sha}

    def release_joint_family(
        self,
        *,
        family_id: str,
        session_id: str,
        release_payload: dict[str, Any],
    ) -> dict[str, Any]:
        """Release a frozen joint multiplicity family with bound adjusted q-values."""
        rel_str = canonical_json_str(release_payload)
        rel_sha = sha256_bytes(rel_str.encode("utf-8"))
        with self.transaction() as conn:
            row = conn.execute(
                "SELECT status FROM joint_families WHERE family_id = ? AND session_id = ?",
                (family_id, session_id),
            ).fetchone()
            if row is None or str(row["status"]) != "frozen":
                raise ValueError(f"Joint family {family_id!r} must be frozen before release")
            conn.execute(
                "UPDATE joint_families SET status = 'released', release_json = ?, "
                "release_sha256 = ? WHERE family_id = ? AND session_id = ?",
                (rel_str, rel_sha, family_id, session_id),
            )
            self.append_event(
                conn,
                session_id=session_id,
                kind="joint_family_released",
                payload={"family_id": family_id, "release_sha256": rel_sha},
            )
        return {"family_id": family_id, "status": "released", "release_sha256": rel_sha}

    def create_session(
        self,
        *,
        session_id: str,
        title: str,
        workspace_mode: str,
    ) -> dict[str, Any]:
        """Create an investigation session with a default 'main' branch."""
        now = utc_now_iso()
        with self.transaction() as conn:
            conn.execute(
                "INSERT INTO sessions (session_id, title, workspace_mode, revision, "
                "created_at, updated_at) VALUES (?, ?, ?, 1, ?, ?)",
                (session_id, title, workspace_mode, now, now),
            )
            conn.execute(
                "INSERT INTO branches (branch_id, session_id, parent_branch_id, title, "
                "status, created_at) VALUES (?, ?, NULL, 'main', 'active', ?)",
                (f"{session_id}:main", session_id, now),
            )
            seq, head = self.append_event(
                conn,
                session_id=session_id,
                kind="session_created",
                payload={
                    "session_id": session_id,
                    "workspace_mode": workspace_mode,
                    "title": title,
                },
            )
        return {"session_id": session_id, "revision": 1, "event_seq": seq, "head_sha256": head}

    def bump_revision(self, conn: sqlite3.Connection, session_id: str) -> int:
        """Increment and return the session revision inside an active transaction."""
        conn.execute(
            "UPDATE sessions SET revision = revision + 1, updated_at = ? WHERE session_id = ?",
            (utc_now_iso(), session_id),
        )
        row = conn.execute(
            "SELECT revision FROM sessions WHERE session_id = ?", (session_id,)
        ).fetchone()
        if row is None:
            raise KeyError(f"Unknown session {session_id}")
        return int(row["revision"])

    def register_artifact(
        self,
        *,
        artifact_id: str,
        session_id: str,
        relative_path: str,
        sha256: str,
        fmt: str,
        measurement_class: str,
        count_1_verified: bool,
        tainted_noncount: bool,
        privacy_class: str,
        source_lane: str,
        metadata: dict[str, Any],
        parents: tuple[tuple[str, str], ...] = (),
    ) -> dict[str, Any]:
        """Register an artifact and enforce sticky ancestry tainting."""
        if not SAFE_ARTIFACT_ID_RE.fullmatch(artifact_id):
            raise PermissionError(f"Invalid artifact_id format: {artifact_id!r}")
        now = utc_now_iso()
        with self.transaction() as conn:
            sticky_count = bool(count_1_verified) and not bool(tainted_noncount)
            sticky_taint = bool(tainted_noncount)
            sticky_privacy = privacy_class
            if source_lane == "tier2_exploratory" and measurement_class != "derived_result":
                sticky_count = False
                sticky_taint = True
            for parent_id, _relation in parents:
                anc = self.ancestry_status(conn, parent_id)
                if not anc["count_1_verified"] or anc["tainted_noncount"]:
                    sticky_count = False
                    sticky_taint = True
                if anc["privacy_class"] == "private":
                    sticky_privacy = "private"
            if measurement_class in (
                "continuous_normalized",
                "ambient_adjusted_counts",
                "derived_result",
                "metadata_only",
                "plot_spec",
            ):
                sticky_count = False
                if measurement_class in ("continuous_normalized", "ambient_adjusted_counts"):
                    sticky_taint = True
            conn.execute(
                "INSERT INTO artifacts (artifact_id, session_id, relative_path, sha256, format, "
                "measurement_class, count_1_verified, tainted_noncount, privacy_class, "
                "source_lane, metadata_json, created_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    artifact_id,
                    session_id,
                    relative_path,
                    sha256,
                    fmt,
                    measurement_class,
                    int(sticky_count),
                    int(sticky_taint),
                    sticky_privacy,
                    source_lane,
                    canonical_json_str(metadata),
                    now,
                ),
            )
            for parent_id, relation in parents:
                conn.execute(
                    "INSERT INTO artifact_lineage (child_artifact_id, parent_artifact_id, "
                    "relation) VALUES (?, ?, ?)",
                    (artifact_id, parent_id, relation),
                )
            rev = self.bump_revision(conn, session_id)
            self.append_event(
                conn,
                session_id=session_id,
                kind="artifact_registered",
                payload={
                    "artifact_id": artifact_id,
                    "sha256": sha256,
                    "measurement_class": measurement_class,
                    "count_1_verified": sticky_count,
                    "tainted_noncount": sticky_taint,
                    "privacy_class": sticky_privacy,
                },
            )
        return {
            "artifact_id": artifact_id,
            "revision": rev,
            "count_1_verified": sticky_count,
            "tainted_noncount": sticky_taint,
            "privacy_class": sticky_privacy,
        }

    def ancestry_status(self, conn: sqlite3.Connection, artifact_id: str) -> dict[str, Any]:
        """Walk the entire recursive lineage DAG for an artifact."""
        rows = conn.execute(
            """
            WITH RECURSIVE anc(id) AS (
                SELECT ?
                UNION
                SELECT l.parent_artifact_id
                FROM artifact_lineage l JOIN anc ON l.child_artifact_id = anc.id
            )
            SELECT a.artifact_id, a.count_1_verified, a.tainted_noncount, a.privacy_class,
                   a.measurement_class, a.source_lane
            FROM artifacts a JOIN anc ON a.artifact_id = anc.id
            """,
            (artifact_id,),
        ).fetchall()
        if not rows:
            raise KeyError(f"Unknown artifact {artifact_id}")
        count_ok = all(
            bool(r["count_1_verified"]) and not bool(r["tainted_noncount"]) for r in rows
        )
        tainted = any(bool(r["tainted_noncount"]) for r in rows)
        priv = "private" if any(r["privacy_class"] == "private" for r in rows) else "public"
        return {
            "artifact_id": artifact_id,
            "ancestor_count": len(rows),
            "count_1_verified": count_ok,
            "tainted_noncount": tainted,
            "privacy_class": priv,
            "ancestors": [dict(r) for r in rows],
        }
