"""Single WAL SQLite custody ledger with row-to-row SHA-256 chain and immutability triggers."""

from __future__ import annotations

import os
import re
import sqlite3
import stat
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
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

_RUN_EVENT_KINDS: frozenset[str] = frozenset(
    {"run_completed", "run_failed", "run_abstained", "run_cancelled"}
)


def _build_canonical_triggers() -> dict[str, tuple[str, str]]:
    triggers: dict[str, tuple[str, str]] = {}
    for table in _IMMUTABLE_TABLES:
        for action in ("UPDATE", "DELETE"):
            name = f"{table}_no_{action.lower()}"
            triggers[name] = (
                table,
                f"BEFORE {action} ON {table} BEGIN SELECT RAISE(ABORT, 'append-only ledger'); END",
            )
    triggers["runs_no_delete"] = (
        "runs",
        "BEFORE DELETE ON runs BEGIN SELECT RAISE(ABORT, 'append-only ledger'); END",
    )
    triggers["runs_no_update_terminal"] = (
        "runs",
        "BEFORE UPDATE ON runs "
        "WHEN OLD.status IN ('completed', 'failed', 'cancelled') "
        "BEGIN SELECT RAISE(ABORT, 'terminal run is immutable'); END",
    )
    triggers["critic_reviews_no_delete"] = (
        "critic_reviews",
        "BEFORE DELETE ON critic_reviews BEGIN SELECT RAISE(ABORT, 'append-only ledger'); END",
    )
    triggers["critic_reviews_monotonic_stale"] = (
        "critic_reviews",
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
        "BEGIN SELECT RAISE(ABORT, 'critic_reviews immutable except stale 0->1'); END",
    )
    return triggers


_CANONICAL_TRIGGERS: dict[str, tuple[str, str]] = _build_canonical_triggers()


def _normalize_trigger_sql(sql: str) -> str:
    no_block = re.sub(r"/\*.*?\*/", " ", sql, flags=re.DOTALL)
    no_line = re.sub(r"--[^\n]*", " ", no_block)
    collapsed = re.sub(r"\s+", " ", no_line).strip().rstrip(";").strip().lower()
    collapsed = re.sub(r"^create\s+trigger\s+if\s+not\s+exists\s+", "create trigger ", collapsed)
    return re.sub(r"\s*([(),;])\s*", r"\1", collapsed)


def _expected_ledger_run_status(event_status: str) -> str:
    if event_status == "completed":
        return "completed"
    if event_status == "cancelled":
        return "cancelled"
    if event_status in ("failed", "abstained"):
        return "failed"
    return event_status


@dataclass
class _ChainedEventIndex:
    plan_frozen: dict[str, tuple[str, dict[str, Any]]] = field(default_factory=dict)
    plan_auto: dict[str, tuple[str, dict[str, Any]]] = field(default_factory=dict)
    runs: dict[str, tuple[str, str, dict[str, Any]]] = field(default_factory=dict)
    critic_reviews: dict[str, tuple[str, dict[str, Any]]] = field(default_factory=dict)
    approvals: dict[int, tuple[str, dict[str, Any]]] = field(default_factory=dict)
    invalidated_reviews: set[tuple[str, str]] = field(default_factory=set)

    def _record_plan(self, seq: int, sid: str, kind: str, parsed: Any) -> None:
        if not isinstance(parsed, dict) or not isinstance(parsed.get("plan_id"), str):
            raise ValueError(f"Malformed {kind} event at seq={seq}")
        pid = str(parsed["plan_id"])
        if pid in self.plan_frozen or pid in self.plan_auto:
            raise ValueError(f"Duplicate plan event for plan_id={pid}")
        if kind == "plan_frozen":
            self.plan_frozen[pid] = (sid, parsed)
        else:
            self.plan_auto[pid] = (sid, parsed)

    def _record_invalidation(self, sid: str, parsed: Any) -> None:
        if not isinstance(parsed, dict) or not isinstance(parsed.get("impact"), list):
            return
        for item in parsed["impact"]:
            if (
                isinstance(item, dict)
                and item.get("kind") == "critic_review"
                and isinstance(item.get("id"), str)
            ):
                self.invalidated_reviews.add((sid, str(item["id"])))

    def record(self, seq: int, sid: str, kind: str, parsed: Any) -> None:
        if kind in ("plan_frozen", "plan_auto_recorded"):
            self._record_plan(seq, sid, kind, parsed)
        elif kind in _RUN_EVENT_KINDS:
            if not isinstance(parsed, dict) or not isinstance(parsed.get("run_id"), str):
                raise ValueError(f"Malformed {kind} event at seq={seq}")
            rid = str(parsed["run_id"])
            if rid in self.runs:
                raise ValueError(f"Duplicate run event for run_id={rid}")
            self.runs[rid] = (sid, kind, parsed)
        elif kind == "critic_reviewed":
            if not isinstance(parsed, dict) or not isinstance(parsed.get("review_id"), str):
                raise ValueError(f"Malformed critic_reviewed event at seq={seq}")
            rev_id = str(parsed["review_id"])
            if rev_id in self.critic_reviews:
                raise ValueError(f"Duplicate critic_reviewed event for review_id={rev_id}")
            self.critic_reviews[rev_id] = (sid, parsed)
        elif kind == "approval_verified":
            if not isinstance(parsed, dict):
                raise ValueError(f"Malformed approval_verified event at seq={seq}")
            self.approvals[seq] = (sid, parsed)
        elif kind == "epistemic_invalidation":
            self._record_invalidation(sid, parsed)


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
            for name, (_tbl, body) in _CANONICAL_TRIGGERS.items():
                conn.execute(f"CREATE TRIGGER IF NOT EXISTS {name} {body}")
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
        trig_rows = conn.execute(
            "SELECT name, tbl_name, sql FROM sqlite_master WHERE type = 'trigger'"
        ).fetchall()
        present = {
            str(r["name"]): (str(r["tbl_name"]), str(r["sql"]) if r["sql"] is not None else "")
            for r in trig_rows
        }
        missing = sorted(set(_CANONICAL_TRIGGERS) - set(present))
        if missing:
            raise ValueError(f"Missing custody immutability triggers: {missing}")
        for name, (expected_tbl, expected_body) in _CANONICAL_TRIGGERS.items():
            actual_tbl, actual_sql = present[name]
            expected_norm = _normalize_trigger_sql(f"CREATE TRIGGER {name} {expected_body}")
            actual_norm = _normalize_trigger_sql(actual_sql)
            if actual_tbl != expected_tbl or actual_norm != expected_norm:
                raise ValueError(f"Tampered custody immutability trigger SQL for {name!r}")
        meta = conn.execute(
            "SELECT clinical_release_allowed FROM ledger_meta WHERE singleton = 1"
        ).fetchone()
        if meta is None or int(meta["clinical_release_allowed"]) != 0:
            raise ValueError("ledger_meta clinical_release_allowed invariant violated")

    @staticmethod
    def _verify_events_chain(rows: list[sqlite3.Row]) -> tuple[str, _ChainedEventIndex]:
        expected_prev = GENESIS_SHA256
        expected_seq = 1
        index = _ChainedEventIndex()
        for row in rows:
            seq = int(row["seq"])
            if seq != expected_seq:
                raise ValueError(
                    f"Event sequence gap at seq={row['seq']} (expected {expected_seq})"
                )
            if int(row["clinical_release_allowed"]) != 0:
                raise ValueError("clinical_release_allowed violated")
            parsed = parse_strict_json(str(row["payload_json"]))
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
            index.record(seq, str(row["session_id"]), str(row["kind"]), parsed)
            expected_prev = expected_event_sha
            expected_seq += 1
        return expected_prev, index

    @staticmethod
    def _verify_single_plan_event(
        pr: sqlite3.Row,
        *,
        ev_frozen: tuple[str, dict[str, Any]] | None,
        ev_auto: tuple[str, dict[str, Any]] | None,
    ) -> None:
        pid = str(pr["plan_id"])
        purpose = str(pr["purpose"])
        if purpose == "confirmatory":
            if ev_frozen is None:
                raise ValueError(
                    f"Confirmatory plan missing chained plan_frozen event: plan_id={pid}"
                )
            ev_sid, ev_payload = ev_frozen
        elif ev_frozen is not None:
            ev_sid, ev_payload = ev_frozen
        elif ev_auto is not None:
            ev_sid, ev_payload = ev_auto
        else:
            raise ValueError(
                f"Plan missing chained plan_frozen/plan_auto_recorded event: plan_id={pid}"
            )
        if ev_sid != str(pr["session_id"]) or str(ev_payload.get("plan_id")) != pid:
            raise ValueError(f"Plan session/id disagrees with chained event: plan_id={pid}")
        if str(ev_payload.get("plan_sha256")) != str(pr["plan_sha256"]):
            raise ValueError(f"Plan digest disagrees with chained event: plan_id={pid}")
        for key in ("kernel_id", "purpose", "calibration_status"):
            if key in ev_payload and str(ev_payload[key]) != str(pr[key]):
                raise ValueError(f"Plan {key} disagrees with chained event: plan_id={pid}")
        if "aim_id" in ev_payload and ev_payload["aim_id"] != pr["aim_id"]:
            raise ValueError(f"Plan aim_id disagrees with chained event: plan_id={pid}")

    @classmethod
    def _verify_plans(
        cls,
        plan_rows: list[sqlite3.Row],
        *,
        index: _ChainedEventIndex,
    ) -> tuple[dict[str, str], dict[str, str], dict[str, str]]:
        plan_digests: dict[str, str] = {}
        plan_sessions: dict[str, str] = {}
        plan_calibrations: dict[str, str] = {}
        for pr in plan_rows:
            pid = str(pr["plan_id"])
            if int(pr["clinical_release_allowed"]) != 0:
                raise ValueError("plan clinical_release_allowed violated")
            parsed_plan = parse_strict_json(str(pr["plan_json"]))
            if not isinstance(parsed_plan, dict):
                raise ValueError(f"Plan payload must be a JSON object for plan_id={pid}")
            if sha256_json(parsed_plan) != str(pr["plan_sha256"]):
                raise ValueError(f"Plan digest tamper detected for plan_id={pid}")
            if (
                parsed_plan.get("plan_id") != pid
                or parsed_plan.get("session_id") != str(pr["session_id"])
                or parsed_plan.get("aim_id") != pr["aim_id"]
                or parsed_plan.get("branch_id") != str(pr["branch_id"])
                or parsed_plan.get("purpose") != str(pr["purpose"])
                or parsed_plan.get("execution_lane") != str(pr["execution_lane"])
                or parsed_plan.get("kernel_id") != str(pr["kernel_id"])
            ):
                raise ValueError(f"Plan columns disagree with plan_json for plan_id={pid}")
            cls._verify_single_plan_event(
                pr,
                ev_frozen=index.plan_frozen.get(pid),
                ev_auto=index.plan_auto.get(pid),
            )
            plan_digests[pid] = str(pr["plan_sha256"])
            plan_sessions[pid] = str(pr["session_id"])
            plan_calibrations[pid] = str(pr["calibration_status"])
        if (set(index.plan_frozen) | set(index.plan_auto)) - set(plan_digests):
            raise ValueError("Chained plan event missing plans row")
        return plan_digests, plan_sessions, plan_calibrations

    @staticmethod
    def _verify_approvals(
        app_rows: list[sqlite3.Row],
        *,
        plan_digests: dict[str, str],
        plan_sessions: dict[str, str],
        approval_events: dict[int, tuple[str, dict[str, Any]]],
    ) -> None:
        seen_app_seqs: set[int] = set()
        for ar in app_rows:
            pid = str(ar["plan_id"])
            if pid not in plan_digests or plan_digests[pid] != str(ar["plan_sha256"]):
                raise ValueError(f"Approval {ar['approval_id']} does not bind stored plan digest")
            ev_seq = int(ar["event_seq"])
            ev_app = approval_events.get(ev_seq)
            if ev_app is None or ev_seq in seen_app_seqs:
                raise ValueError(
                    f"Approval {ar['approval_id']} missing matching chained approval_verified event"
                )
            ev_sid, ev_payload = ev_app
            if (
                ev_sid != plan_sessions[pid]
                or str(ev_payload.get("plan_id")) != pid
                or str(ev_payload.get("role")) != str(ar["role"])
                or str(ev_payload.get("signer_id")) != str(ar["signer_id"])
                or (
                    "plan_sha256" in ev_payload
                    and str(ev_payload["plan_sha256"]) != str(ar["plan_sha256"])
                )
                or (
                    "approval_id" in ev_payload
                    and str(ev_payload["approval_id"]) != str(ar["approval_id"])
                )
            ):
                raise ValueError(
                    f"Approval {ar['approval_id']} disagrees with chained approval_verified event"
                )
            seen_app_seqs.add(ev_seq)
        if seen_app_seqs != set(approval_events):
            raise ValueError("Chained approval_verified event missing approvals row")

    @staticmethod
    def _verify_critic_reviews(
        review_rows: list[sqlite3.Row],
        *,
        critic_events: dict[str, tuple[str, dict[str, Any]]],
        invalidated_reviews: set[tuple[str, str]],
    ) -> None:
        seen_reviews: set[str] = set()
        for cr in review_rows:
            rev_id = str(cr["review_id"])
            parsed_rep = parse_strict_json(str(cr["report_json"]))
            if (
                not isinstance(parsed_rep, dict)
                or parsed_rep.get("clinical_release_allowed") is not False
            ):
                raise ValueError(f"Critic review clinical_release_allowed violated: {rev_id}")
            if (
                str(parsed_rep.get("verdict")) != str(cr["verdict"])
                or str(parsed_rep.get("claim_tier")) != str(cr["claim_tier"])
                or ("review_id" in parsed_rep and str(parsed_rep["review_id"]) != rev_id)
                or ("aim_id" in parsed_rep and str(parsed_rep["aim_id"]) != str(cr["aim_id"]))
                or ("run_id" in parsed_rep and parsed_rep["run_id"] != cr["run_id"])
            ):
                raise ValueError(f"Critic review columns disagree with signed report: {rev_id}")
            if sha256_json(parsed_rep) != str(cr["report_sha256"]):
                raise ValueError(f"Critic review tamper detected for review_id={rev_id}")
            ev_cr = critic_events.get(rev_id)
            if ev_cr is None:
                raise ValueError(
                    f"Critic review missing chained critic_reviewed event: review_id={rev_id}"
                )
            ev_sid, ev_payload = ev_cr
            if (
                ev_sid != str(cr["session_id"])
                or str(ev_payload.get("review_id")) != rev_id
                or str(ev_payload.get("aim_id")) != str(cr["aim_id"])
                or ev_payload.get("run_id") != cr["run_id"]
                or str(ev_payload.get("verdict")) != str(cr["verdict"])
                or str(ev_payload.get("claim_tier")) != str(cr["claim_tier"])
                or str(ev_payload.get("report_sha256")) != str(cr["report_sha256"])
            ):
                raise ValueError(
                    "Critic review disagrees with chained critic_reviewed event: "
                    f"review_id={rev_id}"
                )
            if (str(cr["session_id"]), rev_id) in invalidated_reviews and int(cr["stale"]) != 1:
                raise ValueError(f"Invalidated critic review stale flag tampered: {rev_id}")
            seen_reviews.add(rev_id)
        if seen_reviews != set(critic_events):
            raise ValueError("Chained critic_reviewed event missing critic_reviews row")

    @staticmethod
    def _verify_single_run_receipt(
        rr: sqlite3.Row,
        *,
        expected_calibration: str,
    ) -> dict[str, Any] | None:
        rid = str(rr["run_id"])
        if rr["receipt_json"] is None and rr["receipt_sha256"] is None:
            return None
        if rr["receipt_json"] is None or rr["receipt_sha256"] is None:
            raise ValueError(f"Incomplete run receipt fields for run_id={rid}")
        raw_rec = parse_strict_json(str(rr["receipt_json"]))
        if not isinstance(raw_rec, dict) or raw_rec.get("clinical_release_allowed") is not False:
            raise ValueError(f"Run receipt clinical_release_allowed violated: {rid}")
        if sha256_json(raw_rec) != str(rr["receipt_sha256"]):
            raise ValueError(f"Run receipt tamper detected for run_id={rid}")
        if (
            str(raw_rec.get("run_id")) != rid
            or str(raw_rec.get("plan_id")) != str(rr["plan_id"])
            or str(raw_rec.get("session_id")) != str(rr["session_id"])
            or _expected_ledger_run_status(str(raw_rec.get("status"))) != str(rr["status"])
            or str(raw_rec.get("evidence_tier")) != str(rr["evidence_tier"])
            or (
                "calibration_status" in raw_rec
                and str(raw_rec["calibration_status"]) != expected_calibration
            )
        ):
            raise ValueError(f"Run columns disagree with receipt_json for run_id={rid}")
        return raw_rec

    @classmethod
    def _verify_runs(
        cls,
        run_rows: list[sqlite3.Row],
        *,
        plan_digests: dict[str, str],
        plan_sessions: dict[str, str],
        plan_calibrations: dict[str, str],
        run_events: dict[str, tuple[str, str, dict[str, Any]]],
    ) -> None:
        seen_runs: set[str] = set()
        for rr in run_rows:
            rid = str(rr["run_id"])
            pid = str(rr["plan_id"])
            if int(rr["clinical_release_allowed"]) != 0:
                raise ValueError(f"Run clinical_release_allowed violated: {rid}")
            if (
                pid not in plan_digests
                or plan_digests[pid] != str(rr["plan_sha256"])
                or plan_sessions[pid] != str(rr["session_id"])
            ):
                raise ValueError(f"Run {rid} does not match stored plan digest/session")
            parsed_rec = cls._verify_single_run_receipt(
                rr, expected_calibration=plan_calibrations[pid]
            )
            ev_run = run_events.get(rid)
            if ev_run is None:
                raise ValueError(f"Run missing chained run event: run_id={rid}")
            ev_sid, ev_kind, ev_payload = ev_run
            ev_status = str(ev_payload.get("status"))
            if (
                ev_sid != str(rr["session_id"])
                or str(ev_payload.get("run_id")) != rid
                or str(ev_payload.get("plan_id")) != pid
                or ev_kind != f"run_{ev_status}"
                or _expected_ledger_run_status(ev_status) != str(rr["status"])
                or rr["receipt_sha256"] is None
                or parsed_rec is None
                or str(ev_payload.get("receipt_sha256")) != str(rr["receipt_sha256"])
                or str(parsed_rec.get("status")) != ev_status
                or (
                    "plan_sha256" in ev_payload
                    and str(ev_payload["plan_sha256"]) != str(rr["plan_sha256"])
                )
                or (
                    "evidence_tier" in ev_payload
                    and str(ev_payload["evidence_tier"]) != str(rr["evidence_tier"])
                )
            ):
                raise ValueError(f"Run disagrees with chained {ev_kind} event: run_id={rid}")
            seen_runs.add(rid)
        if seen_runs != set(run_events):
            raise ValueError("Chained run event missing runs row")

    def verify_chain(self) -> tuple[bool, int, str]:
        """Verify immutability triggers, event chain, and cross-table chained bindings."""
        conn = self._connect()
        try:
            self._verify_triggers_and_meta(conn)
            rows = conn.execute(
                "SELECT seq, event_id, session_id, kind, payload_json, payload_sha256, "
                "prev_sha256, event_sha256, created_at, clinical_release_allowed "
                "FROM events ORDER BY seq ASC"
            ).fetchall()
            plan_rows = conn.execute(
                "SELECT plan_id, session_id, aim_id, branch_id, purpose, execution_lane, "
                "kernel_id, calibration_status, plan_json, plan_sha256, clinical_release_allowed "
                "FROM plans"
            ).fetchall()
            app_rows = conn.execute(
                "SELECT approval_id, plan_id, plan_sha256, role, signer_id, event_seq "
                "FROM approvals"
            ).fetchall()
            review_rows = conn.execute(
                "SELECT review_id, session_id, aim_id, run_id, verdict, claim_tier, stale, "
                "report_json, report_sha256 FROM critic_reviews"
            ).fetchall()
            run_rows = conn.execute(
                "SELECT run_id, session_id, plan_id, plan_sha256, status, receipt_json, "
                "receipt_sha256, evidence_tier, clinical_release_allowed FROM runs"
            ).fetchall()
        finally:
            conn.close()
        head_sha, index = self._verify_events_chain(rows)
        plan_digests, plan_sessions, plan_calibrations = self._verify_plans(plan_rows, index=index)
        self._verify_approvals(
            app_rows,
            plan_digests=plan_digests,
            plan_sessions=plan_sessions,
            approval_events=index.approvals,
        )
        self._verify_critic_reviews(
            review_rows,
            critic_events=index.critic_reviews,
            invalidated_reviews=index.invalidated_reviews,
        )
        self._verify_runs(
            run_rows,
            plan_digests=plan_digests,
            plan_sessions=plan_sessions,
            plan_calibrations=plan_calibrations,
            run_events=index.runs,
        )
        return True, len(rows), head_sha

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
