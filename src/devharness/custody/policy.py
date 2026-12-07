"""Immutable operator-created workspace data-policy manifest."""

from __future__ import annotations

import errno
import os
import sqlite3
import stat
import uuid
from pathlib import Path
from typing import Literal

from pydantic import Field

from devharness.custody.canonical import (
    Digest,
    FrozenContract,
    canonical_json_bytes,
    parse_strict_json,
    sha256_json,
    utc_now_iso,
)
from devharness.custody.fs import DIR_FLAGS, FILE_FLAGS, canonical_workspace_path

POLICY_FILENAME = ".devharness-policy.json"
WorkspaceMode = Literal["public_only", "private_offline"]


class WorkspacePolicy(FrozenContract):
    """Immutable workspace custody policy set by the operator at workspace init."""

    schema_version: Literal["devharness.policy/2"] = "devharness.policy/2"
    workspace_id: str = Field(min_length=8, max_length=128)
    workspace_mode: WorkspaceMode
    clinical_release_allowed: Literal[False] = False
    created_at: str
    created_by_key_id: str | None = None
    policy_sha256: Digest


class WorkspacePolicyError(PermissionError):
    """Raised when workspace policy is missing, tampered, or prohibits an action."""


def _compute_policy_digest(
    workspace_id: str,
    workspace_mode: WorkspaceMode,
    created_at: str,
    created_by_key_id: str | None,
) -> str:
    return sha256_json(
        {
            "schema_version": "devharness.policy/2",
            "workspace_id": workspace_id,
            "workspace_mode": workspace_mode,
            "clinical_release_allowed": False,
            "created_at": created_at,
            "created_by_key_id": created_by_key_id,
        }
    )


def init_workspace_policy(
    workspace: Path,
    mode: WorkspaceMode,
    *,
    workspace_id: str | None = None,
    created_by_key_id: str | None = None,
) -> WorkspacePolicy:
    """Create the immutable workspace policy manifest; refuse overwrite or downgrade."""
    root = canonical_workspace_path(workspace)
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    policy_path = root / POLICY_FILENAME
    if policy_path.exists() or policy_path.is_symlink():
        existing = load_workspace_policy(root)
        raise WorkspacePolicyError(
            f"Workspace policy already locked to '{existing.workspace_mode}' and cannot be mutated"
        )
    wid = workspace_id or uuid.uuid4().hex
    created_at = utc_now_iso()
    digest = _compute_policy_digest(wid, mode, created_at, created_by_key_id)
    policy = WorkspacePolicy(
        workspace_id=wid,
        workspace_mode=mode,
        clinical_release_allowed=False,
        created_at=created_at,
        created_by_key_id=created_by_key_id,
        policy_sha256=digest,
    )
    parent_fd = os.open(root, DIR_FLAGS)
    try:
        dir_info = os.fstat(parent_fd)
        if dir_info.st_uid != os.getuid() or (stat.S_IMODE(dir_info.st_mode) & 0o022) != 0:
            raise WorkspacePolicyError("Workspace directory must be owner-controlled")
        try:
            fd = os.open(
                POLICY_FILENAME,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | FILE_FLAGS,
                0o400,
                dir_fd=parent_fd,
            )
        except FileExistsError as exc:
            existing = load_workspace_policy(root)
            raise WorkspacePolicyError(
                f"Workspace policy already locked to '{existing.workspace_mode}' "
                "and cannot be mutated"
            ) from exc
        with os.fdopen(fd, "wb") as stream:
            stream.write(canonical_json_bytes(policy.model_dump()))
            stream.flush()
            os.fsync(fd)
        os.fsync(parent_fd)
    finally:
        os.close(parent_fd)
    return policy


_LEDGER_SIDECARS = (
    "devharness.sqlite3-wal",
    "devharness.sqlite3-shm",
    "devharness.sqlite3-journal",
)


def _validate_ledger_sidecars(dir_fd: int) -> None:
    for sidecar in _LEDGER_SIDECARS:
        try:
            sc_info = os.stat(sidecar, dir_fd=dir_fd, follow_symlinks=False)
        except FileNotFoundError:
            continue
        except OSError as exc:
            raise WorkspacePolicyError(
                f"Ledger SQLite sidecar cannot be verified safely: {exc}"
            ) from exc
        if stat.S_ISLNK(sc_info.st_mode):
            raise WorkspacePolicyError("Ledger SQLite sidecar path cannot be a symlink")
        if (
            not stat.S_ISREG(sc_info.st_mode)
            or sc_info.st_uid != os.getuid()
            or sc_info.st_nlink != 1
        ):
            raise WorkspacePolicyError(
                "Ledger SQLite sidecar must be an owner-only regular file with nlink=1"
            )


def _validate_ledger_db_path(root: Path) -> Path | None:
    daemon_dir = root / ".devharness-daemon"
    db_path = daemon_dir / "devharness.sqlite3"
    if daemon_dir.is_symlink() or db_path.is_symlink():
        raise WorkspacePolicyError("Ledger database path cannot traverse or use a symlink")
    root_fd = os.open(root, DIR_FLAGS)
    try:
        try:
            dir_fd = os.open(".devharness-daemon", DIR_FLAGS, dir_fd=root_fd)
        except FileNotFoundError:
            return None
        except OSError as exc:
            raise WorkspacePolicyError(
                f"Custody state directory cannot be a symlink or non-directory: {exc}"
            ) from exc
        try:
            dir_info = os.fstat(dir_fd)
            if (
                dir_info.st_uid != os.getuid()
                or not stat.S_ISDIR(dir_info.st_mode)
                or (stat.S_IMODE(dir_info.st_mode) & 0o022) != 0
            ):
                raise WorkspacePolicyError("Custody state directory must be owner-controlled")
            _validate_ledger_sidecars(dir_fd)
            try:
                db_fd = os.open("devharness.sqlite3", FILE_FLAGS | os.O_RDONLY, dir_fd=dir_fd)
            except FileNotFoundError:
                return None
            except OSError as exc:
                raise WorkspacePolicyError(
                    f"Ledger database path cannot be a symlink or special file: {exc}"
                ) from exc
            try:
                db_info = os.fstat(db_fd)
                if (
                    db_info.st_uid != os.getuid()
                    or not stat.S_ISREG(db_info.st_mode)
                    or db_info.st_nlink != 1
                ):
                    raise WorkspacePolicyError(
                        "Ledger database must be an owner-only regular file with nlink=1"
                    )
                if db_info.st_size == 0:
                    return None
            finally:
                os.close(db_fd)
            return db_path
        finally:
            os.close(dir_fd)
    finally:
        os.close(root_fd)


def _query_optional_modes(conn: sqlite3.Connection, sql: str) -> list[str]:
    try:
        rows = conn.execute(sql).fetchall()
    except sqlite3.OperationalError as exc:
        if "no such table" in str(exc).lower():
            return []
        raise WorkspacePolicyError(
            f"Custody ledger database is unreadable or corrupted: {exc}"
        ) from exc
    return [str(r[0]) for r in rows if r[0] is not None]


def _cross_check_ledger_mode(root: Path, mode: WorkspaceMode) -> None:
    db_path = _validate_ledger_db_path(root)
    if db_path is None:
        return
    try:
        conn = sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True, timeout=5.0)
    except sqlite3.DatabaseError as exc:
        raise WorkspacePolicyError(
            f"Custody ledger database is unreadable or corrupted: {exc}"
        ) from exc
    try:
        for recorded in _query_optional_modes(
            conn, "SELECT workspace_mode FROM ledger_meta WHERE singleton = 1"
        ):
            if recorded != mode:
                raise WorkspacePolicyError(
                    f"Workspace policy mode {mode!r} conflicts with custody ledger mode "
                    f"{recorded!r}"
                )
        for recorded in _query_optional_modes(conn, "SELECT DISTINCT workspace_mode FROM sessions"):
            if recorded != mode:
                raise WorkspacePolicyError(
                    f"Workspace policy mode {mode!r} conflicts with recorded session mode "
                    f"{recorded!r}"
                )
        if mode == "public_only" and _query_optional_modes(
            conn, "SELECT privacy_class FROM artifacts WHERE privacy_class = 'private' LIMIT 1"
        ):
            raise WorkspacePolicyError(
                "Workspace policy mode 'public_only' conflicts with private artifacts "
                "in custody ledger"
            )
        for raw_payload in _query_optional_modes(
            conn,
            "SELECT payload_json FROM events "
            "WHERE kind IN ('session_created', 'private_identifier_recorded')",
        ):
            try:
                ev_obj = parse_strict_json(raw_payload)
            except ValueError as exc:
                raise WorkspacePolicyError(
                    f"Custody ledger event payload is corrupted: {exc}"
                ) from exc
            if isinstance(ev_obj, dict):
                ev_mode = ev_obj.get("workspace_mode")
                if ev_mode is not None and str(ev_mode) != mode:
                    raise WorkspacePolicyError(
                        f"Workspace policy mode {mode!r} conflicts with chained event mode "
                        f"{ev_mode!r}"
                    )
    except sqlite3.DatabaseError as exc:
        raise WorkspacePolicyError(
            f"Custody ledger database is unreadable or corrupted: {exc}"
        ) from exc
    finally:
        conn.close()


def load_workspace_policy(workspace: Path) -> WorkspacePolicy:
    """Load and verify the workspace policy manifest; fail closed if absent or altered."""
    root = canonical_workspace_path(workspace)
    policy_path = root / POLICY_FILENAME
    if not policy_path.exists() and not policy_path.is_symlink():
        raise WorkspacePolicyError(
            "Workspace policy missing; run 'devharness init --mode public_only|private_offline'"
        )
    parent_fd = os.open(root, DIR_FLAGS)
    try:
        dir_info = os.fstat(parent_fd)
        if dir_info.st_uid != os.getuid() or (stat.S_IMODE(dir_info.st_mode) & 0o022) != 0:
            raise WorkspacePolicyError("Workspace directory must be owner-controlled")
        try:
            fd = os.open(POLICY_FILENAME, FILE_FLAGS | os.O_RDONLY, dir_fd=parent_fd)
        except FileNotFoundError as exc:
            raise WorkspacePolicyError(
                "Workspace policy missing; run 'devharness init --mode public_only|private_offline'"
            ) from exc
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise WorkspacePolicyError("Workspace policy file cannot be a symlink") from exc
            raise WorkspacePolicyError(
                f"Workspace policy file cannot be opened safely: {exc}"
            ) from exc
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if (
                info.st_uid != os.getuid()
                or not stat.S_ISREG(info.st_mode)
                or info.st_nlink != 1
                or stat.S_IMODE(info.st_mode) not in (0o400, 0o600)
            ):
                raise WorkspacePolicyError(
                    "Workspace policy file must be owner-only (0o400/0o600) with nlink=1"
                )
            raw = stream.read(65_537)
    finally:
        os.close(parent_fd)
    if len(raw) > 65_536:
        raise WorkspacePolicyError("Workspace policy exceeds maximum size")
    data = parse_strict_json(raw)
    policy = WorkspacePolicy.model_validate(data)
    expected = _compute_policy_digest(
        policy.workspace_id,
        policy.workspace_mode,
        policy.created_at,
        policy.created_by_key_id,
    )
    if policy.policy_sha256 != expected:
        raise WorkspacePolicyError("Workspace policy digest verification failed")
    _cross_check_ledger_mode(root, policy.workspace_mode)
    return policy
