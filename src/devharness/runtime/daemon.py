"""Workspace daemon: mutually exclusive modes, stdin startup secrets, Ed25519 approvals."""

from __future__ import annotations

import errno
import fcntl
import hmac
import os
import stat
import sys
import uuid
from pathlib import Path
from typing import IO, Any, Literal

from pydantic import Field

from devharness.custody.canonical import (
    FrozenContract,
    canonical_json_bytes,
    parse_strict_json,
    utc_now_iso,
)
from devharness.custody.dag import ExecutionDAG
from devharness.custody.fs import (
    DIR_FLAGS,
    canonical_workspace_path,
    read_file_bounded,
    state_directory,
    write_file_atomic,
)
from devharness.custody.ledger import CustodyLedger
from devharness.custody.policy import WorkspacePolicy, load_workspace_policy
from devharness.custody.trust import (
    SignedApproval,
    TrustedSigner,
    load_trust_store,
    verify_approval,
    verify_dual_approvals,
)

DaemonMode = Literal["mcp_public", "studio_offline_private"]


class DaemonStartupConfig(FrozenContract):
    """Startup configuration parsed exclusively from stdin/pipe (never CLI argv)."""

    mode: DaemonMode
    session_secret: str = Field(min_length=32, max_length=256)
    handoff_ttl_seconds: float = 30.0


def parse_stdin_startup_config(stream: IO[str] | None = None) -> DaemonStartupConfig:
    """Read JSON startup configuration from stdin so secrets never appear in CLI argv."""
    src = stream if stream is not None else sys.stdin
    raw = src.read(65536)
    if not raw or not raw.strip():
        raise ValueError("Daemon startup configuration JSON must be supplied on stdin")
    parsed = parse_strict_json(raw)
    if not isinstance(parsed, dict):
        raise ValueError("Daemon startup configuration must be a JSON object")
    return DaemonStartupConfig.model_validate(parsed)


def assert_mutually_exclusive_mode(policy: WorkspacePolicy, requested_mode: DaemonMode) -> None:
    """Enforce strict exclusivity between public MCP and offline private Studio modes."""
    if policy.workspace_mode == "public_only" and requested_mode != "mcp_public":
        raise PermissionError(
            "Workspace policy is 'public_only': 'studio_offline_private' daemon mode is forbidden"
        )
    if policy.workspace_mode == "private_offline" and requested_mode != "studio_offline_private":
        raise PermissionError(
            "Workspace policy is 'private_offline': 'mcp_public' daemon mode is forbidden"
        )


class WorkspaceDaemon:
    """Owns workspace custody state, mode lock, and Ed25519 approval persistence."""

    def __init__(
        self,
        *,
        workspace: Path,
        mode: DaemonMode,
        startup_config: DaemonStartupConfig,
    ) -> None:
        self.workspace = canonical_workspace_path(workspace)
        self.policy = load_workspace_policy(self.workspace)
        assert_mutually_exclusive_mode(self.policy, mode)
        if startup_config.mode != mode:
            raise ValueError("Startup config mode does not match requested daemon mode")
        self.mode = mode
        self._session_secret = startup_config.session_secret
        self._lock_fd: int | None = None

        fd: int | None = None
        try:
            with state_directory(self.workspace, create=True) as state_fd:
                try:
                    fd = os.open(
                        "mode.lock",
                        os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK,
                        0o600,
                        dir_fd=state_fd,
                    )
                except OSError as exc:
                    if exc.errno == errno.ELOOP:
                        raise PermissionError("Daemon mode lockfile must not be a symlink") from exc
                    raise
                info = os.fstat(fd)
                if (
                    info.st_uid != os.getuid()
                    or not stat.S_ISREG(info.st_mode)
                    or info.st_nlink != 1
                    or stat.S_IMODE(info.st_mode) != 0o600
                ):
                    raise PermissionError(
                        "Daemon mode lockfile must be an owner-only (0600) unlinked regular file"
                    )
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                except BlockingIOError as exc:
                    active = "active"
                    try:
                        existing = parse_strict_json(
                            read_file_bounded(state_fd, "mode.json", limit=16384)
                        )
                        if isinstance(existing, dict):
                            active = str(existing.get("mode") or "active")
                    except (FileNotFoundError, OSError, PermissionError, ValueError):
                        active = "active"
                    raise PermissionError(
                        f"Daemon mode lock conflict: active {active!r} vs {self.mode!r}"
                    ) from exc
                self._lock_fd = fd
                fd = None
                lock_data = canonical_json_bytes(
                    {
                        "schema_version": "devharness.daemon_state/2",
                        "mode": self.mode,
                        "workspace_mode": self.policy.workspace_mode,
                        "pid": os.getpid(),
                        "clinical_release_allowed": False,
                        "started_at": utc_now_iso(),
                    }
                )
                write_file_atomic(state_fd, "mode.json", lock_data, mode=0o600)

            self.ledger = CustodyLedger(
                self.workspace / ".devharness-daemon" / "devharness.sqlite3",
                workspace_mode=self.policy.workspace_mode,
            )
            self.dag = ExecutionDAG(self.workspace / ".devharness-daemon" / "dag")
        except Exception:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass
            self.close()
            raise

    def close(self) -> None:
        """Unlink mode.json while holding flock and release the lock cleanly."""
        if self._lock_fd is not None:
            fd = self._lock_fd
            try:
                try:
                    with state_directory(self.workspace, create=False) as state_fd:
                        try:
                            os.unlink("mode.json", dir_fd=state_fd)
                        except FileNotFoundError:
                            pass
                except (FileNotFoundError, PermissionError):
                    pass
            finally:
                try:
                    fcntl.flock(fd, fcntl.LOCK_UN)
                except OSError:
                    pass
                try:
                    os.close(fd)
                except OSError:
                    pass
                self._lock_fd = None
                _ = DIR_FLAGS

    def verify_session_secret(self, candidate: str) -> bool:
        """Constant-time check of the stdin-supplied daemon startup secret."""
        return hmac.compare_digest(
            self._session_secret.encode("utf-8"),
            candidate.encode("utf-8"),
        )

    def record_signed_approval(
        self,
        *,
        session_id: str,
        plan_id: str,
        plan_sha256: str,
        approval: SignedApproval,
        trusted_signers: dict[str, TrustedSigner],
        secondary_approval: SignedApproval | None = None,
    ) -> dict[str, Any]:
        """Cryptographically verify Ed25519 approval(s) and record in immutable ledger."""
        verified_receipts: list[dict[str, Any]]
        if secondary_approval is not None:
            verified_receipts = verify_dual_approvals(
                plan_sha256=plan_sha256,
                plan_id=plan_id,
                session_id=session_id,
                approvals=[approval, secondary_approval],
                signers=trusted_signers,
            )
        else:
            verified_receipts = [
                verify_approval(
                    plan_sha256=plan_sha256,
                    plan_id=plan_id,
                    session_id=session_id,
                    approval=approval,
                    signers=trusted_signers,
                )
            ]

        now = utc_now_iso()
        approval_ids: list[str] = []
        dag_entries: list[dict[str, Any]] = []
        with self.ledger.transaction() as conn:
            prow = conn.execute(
                "SELECT session_id, plan_sha256 FROM plans WHERE plan_id = ?",
                (plan_id,),
            ).fetchone()
            if prow is None:
                raise ValueError(f"Unknown plan_id: {plan_id}")
            if str(prow["session_id"]) != session_id:
                raise PermissionError(
                    f"plan_id {plan_id!r} belongs to session {prow['session_id']!r}, "
                    f"expected {session_id!r}"
                )
            if str(prow["plan_sha256"]) != plan_sha256:
                raise PermissionError(f"plan_sha256 mismatch for plan_id {plan_id!r}")
            # A supplied registry may restrict the caller, never replace workspace trust.
            workspace_signers = load_trust_store(self.workspace, required=True)
            if any(workspace_signers.get(k) != v for k, v in trusted_signers.items()):
                raise PermissionError("Approval signer not currently trusted in workspace")
            self.ledger._verify_snapshot(conn)
            self.ledger.require_current_plan(
                conn, session_id=session_id, plan_id=plan_id, frozen=True
            )
            revision = conn.execute(
                "SELECT revision FROM sessions WHERE session_id=?", (session_id,)
            ).fetchone()[0]
            for receipt in verified_receipts:
                if receipt["revision"] != revision:
                    raise ValueError("Approval does not bind the current session revision")
                approval_id = f"app-{uuid.uuid4().hex[:16]}"
                approval_ids.append(approval_id)
                seq, event_sha = self.ledger.append_event(
                    conn,
                    session_id=session_id,
                    kind="approval_verified",
                    payload={
                        "approval_id": approval_id,
                        "plan_id": plan_id,
                        "plan_sha256": plan_sha256,
                        "role": receipt["role"],
                        "key_id": receipt["key_id"],
                        "signer_id": receipt["signer_id"],
                        "public_key_sha256": receipt["public_key_sha256"],
                        "approval_sha256": receipt["approval_sha256"],
                    },
                )
                conn.execute(
                    "INSERT INTO approvals (approval_id, plan_id, plan_sha256, role, key_id, "
                    "signer_id, public_key_sha256, nonce, approval_sha256, signature, "
                    "payload_json, verified_at, event_seq) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (
                        approval_id,
                        plan_id,
                        plan_sha256,
                        receipt["role"],
                        receipt["key_id"],
                        receipt["signer_id"],
                        receipt["public_key_sha256"],
                        receipt["nonce"],
                        receipt["approval_sha256"],
                        receipt["signature"],
                        receipt["payload_json"],
                        now,
                        seq,
                    ),
                )
                dag_entries.append(
                    {
                        "approval_id": approval_id,
                        "plan_id": plan_id,
                        "role": receipt["role"],
                        "event_sha256": event_sha,
                    }
                )
        for dag_payload in dag_entries:
            self.dag.record(kind="approval_verified", payload=dag_payload)
        return {
            "approval_ids": approval_ids,
            "plan_id": plan_id,
            "plan_sha256": plan_sha256,
            "verified_at": now,
            "clinical_release_allowed": False,
        }
