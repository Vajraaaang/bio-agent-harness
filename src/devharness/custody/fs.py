"""POSIX dir_fd/O_NOFOLLOW file custody, atomic writes, and flock locking."""

from __future__ import annotations

import fcntl
import hmac
import os
import pwd
import re
import secrets
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

STATE_DIR = ".devharness-daemon"
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
FILE_FLAGS = os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK
TOKEN_RE = re.compile(r"^[0-9a-f]{64}$")


def local_actor() -> str:
    """Identify the local operator OS user safely."""
    uid = os.getuid()
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return str(uid)


def canonical_workspace_path(workspace: Path) -> Path:
    """Validate an absolute canonical workspace path without symlinks."""
    path = Path(workspace)
    if not path.is_absolute() or path.parent == path or path.resolve() != path:
        raise ValueError("Use a canonical absolute workspace path")
    return path


def verify_owner(info: os.stat_result, kind: int, mode: int) -> None:
    """Assert same-UID ownership, exact file type/mode, and no extra hardlinks."""
    if (
        info.st_uid != os.getuid()
        or stat.S_IFMT(info.st_mode) != kind
        or stat.S_IMODE(info.st_mode) != mode
        or (kind in {stat.S_IFREG, stat.S_IFSOCK} and info.st_nlink != 1)
    ):
        raise PermissionError("Custody state must be owner-only and unlinked elsewhere")


@contextmanager
def owned_directory(path: Path) -> Iterator[int]:
    """Open an owner-only 0o700 directory safely via O_NOFOLLOW."""
    fd = os.open(path, DIR_FLAGS)
    try:
        verify_owner(os.fstat(fd), stat.S_IFDIR, 0o700)
        yield fd
    finally:
        os.close(fd)


@contextmanager
def state_directory(
    workspace: Path, *, dirname: str = STATE_DIR, create: bool = False
) -> Iterator[int]:
    """Open or create an owner-only state directory inside workspace."""
    root = canonical_workspace_path(workspace)
    if create:
        root.mkdir(mode=0o700, parents=True, exist_ok=True)
    parent = os.open(root, DIR_FLAGS)
    try:
        info = os.fstat(parent)
        if info.st_uid != os.getuid() or stat.S_IMODE(info.st_mode) & 0o022:
            raise PermissionError("Workspace root must be owner-controlled (no group/other write)")
        if create:
            try:
                os.mkdir(dirname, 0o700, dir_fd=parent)
            except FileExistsError:
                pass
        fd = os.open(dirname, DIR_FLAGS, dir_fd=parent)
        try:
            verify_owner(os.fstat(fd), stat.S_IFDIR, 0o700)
            yield fd
        finally:
            os.close(fd)
    finally:
        os.close(parent)


def _linked_private_generation(fd: int) -> bool:
    info = os.fstat(fd)
    if (
        info.st_nlink == 0
        and info.st_uid == os.getuid()
        and stat.S_ISREG(info.st_mode)
        and stat.S_IMODE(info.st_mode) == 0o600
    ):
        return False
    verify_owner(info, stat.S_IFREG, 0o600)
    return True


def read_file_bounded(directory_fd: int, name: str, limit: int) -> bytes:
    """Read an owner-only 0o600 file bounded by limit without symlink or swap races."""
    for _ in range(3):
        fd = os.open(name, FILE_FLAGS | os.O_RDONLY, dir_fd=directory_fd)
        with os.fdopen(fd, "rb") as stream:
            if not _linked_private_generation(fd):
                continue
            data = stream.read(limit + 1)
            if not _linked_private_generation(fd):
                continue
            if len(data) > limit:
                raise ValueError("Daemon state exceeds its size limit")
            return data
    raise PermissionError("Daemon state was repeatedly replaced during read")


def _existing_regular(directory_fd: int, name: str) -> bool:
    try:
        info = os.stat(name, dir_fd=directory_fd, follow_symlinks=False)
    except FileNotFoundError:
        return False
    verify_owner(info, stat.S_IFREG, 0o600)
    return True


def remove_file_safe(directory_fd: int, name: str) -> None:
    """Unlink an owner-only regular file if present."""
    if _existing_regular(directory_fd, name):
        os.unlink(name, dir_fd=directory_fd)


def write_file_atomic(directory_fd: int, name: str, data: bytes, *, mode: int = 0o600) -> None:
    """Atomically write and fsync a file inside directory_fd."""
    if _existing_regular(directory_fd, name) and mode != 0o600:
        raise PermissionError("Cannot relax permissions on existing owner-only file")
    tmp = f".{name}-{secrets.token_hex(12)}"
    fd = os.open(
        tmp,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | FILE_FLAGS,
        mode,
        dir_fd=directory_fd,
    )
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(fd)
        os.replace(tmp, name, src_dir_fd=directory_fd, dst_dir_fd=directory_fd)
        os.fsync(directory_fd)
    finally:
        try:
            os.unlink(tmp, dir_fd=directory_fd)
        except FileNotFoundError:
            pass


def valid_bearer(header_value: str | None, token: str) -> bool:
    """Constant-time Bearer token comparison."""
    if not header_value or not TOKEN_RE.fullmatch(token):
        return False
    scheme, sep, value = header_value.partition(" ")
    return bool(
        sep
        and scheme.lower() == "bearer"
        and TOKEN_RE.fullmatch(value)
        and hmac.compare_digest(value, token)
    )


@contextmanager
def file_lock(lock_path: Path, *, blocking: bool = True) -> Iterator[int]:
    """Acquire an advisory flock lock on an owner-only lockfile."""
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(lock_path, flags, 0o600)
    try:
        info = os.fstat(fd)
        if info.st_uid != os.getuid() or not stat.S_ISREG(info.st_mode):
            raise PermissionError("Lockfile must be a regular file owned by current user")
        op = fcntl.LOCK_EX if blocking else (fcntl.LOCK_EX | fcntl.LOCK_NB)
        fcntl.flock(fd, op)
        try:
            yield fd
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)
