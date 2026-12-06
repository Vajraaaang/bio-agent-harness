"""Immutable operator-created workspace data-policy manifest."""

from __future__ import annotations

import os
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
from devharness.custody.fs import DIR_FLAGS, FILE_FLAGS, canonical_workspace_path, write_file_atomic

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
        write_file_atomic(parent_fd, POLICY_FILENAME, canonical_json_bytes(policy.model_dump()))
    finally:
        os.close(parent_fd)
    return policy


def load_workspace_policy(workspace: Path) -> WorkspacePolicy:
    """Load and verify the workspace policy manifest; fail closed if absent or altered."""
    root = canonical_workspace_path(workspace)
    policy_path = root / POLICY_FILENAME
    if not policy_path.exists():
        raise WorkspacePolicyError(
            "Workspace policy missing; run 'devharness init --mode public_only|private_offline'"
        )
    parent_fd = os.open(root, DIR_FLAGS)
    try:
        fd = os.open(POLICY_FILENAME, FILE_FLAGS | os.O_RDONLY, dir_fd=parent_fd)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(fd)
            if (
                info.st_uid != os.getuid()
                or not stat.S_ISREG(info.st_mode)
                or stat.S_IMODE(info.st_mode) != 0o600
            ):
                raise WorkspacePolicyError("Workspace policy file must be owner-only 0o600")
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
    return policy
