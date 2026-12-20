"""POSIX dir_fd/O_NOFOLLOW file custody, atomic writes, and flock locking."""

from __future__ import annotations

import ctypes
import errno
import fcntl
import os
import secrets
import stat
import struct
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

STATE_DIR = ".devharness-daemon"
DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
FILE_FLAGS = os.O_NOFOLLOW | os.O_CLOEXEC | os.O_NONBLOCK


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


def output_birth_ns(path: Path, info: os.stat_result) -> int | None:
    """Return a stable birth time when available. A rename must not change identity."""
    native = getattr(info, "st_birthtime_ns", None)
    if native is not None:
        return int(native)
    if sys.platform != "linux":
        return None
    # Linux CPython stat lacks btime. Use the published struct statx UAPI:
    # https://man7.org/linux/man-pages/man2/statx.2.html
    # The kernel mask, not a zero-filled field, tells us whether it is known.
    query = getattr(ctypes.CDLL(None, use_errno=True), "statx", None)
    if query is None:
        return None
    statx_ino, statx_btime = 0x100, 0x800
    data = ctypes.create_string_buffer(256)
    # AT_FDCWD and AT_SYMLINK_NOFOLLOW on the caller's resolved path.
    if query(-100, os.fsencode(path), 0x100, statx_ino | statx_btime, data) != 0:
        code = ctypes.get_errno()
        if code in (errno.ENOSYS, errno.EOPNOTSUPP):
            return None
        raise OSError(code, os.strerror(code))
    mask = struct.unpack_from("=I", data, 0)[0]
    if not mask & statx_btime:
        return None
    inode = struct.unpack_from("=Q", data, 32)[0]
    major, minor = struct.unpack_from("=II", data, 136)
    if not mask & statx_ino or (inode, major, minor) != (
        info.st_ino,
        os.major(info.st_dev),
        os.minor(info.st_dev),
    ):
        raise PermissionError("Output changed while observing its file identity")
    seconds, nanos = struct.unpack_from("=qI", data, 80)
    if not 0 <= nanos < 1_000_000_000:
        raise ValueError("Invalid output creation time")
    return int(seconds) * 1_000_000_000 + int(nanos)
