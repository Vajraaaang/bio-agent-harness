"""Private, write-once SHA-256 storage for study artifacts."""

from __future__ import annotations

import fcntl
import os
import re
import stat
import unicodedata
from collections.abc import Iterator
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from secrets import token_hex
from typing import IO, BinaryIO

from .models import digest_key, require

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
def file_lock(lock_path: Path) -> Iterator[int]:
    """Acquire an advisory flock lock on an owner-only lockfile."""
    flags = os.O_RDWR | os.O_CREAT | os.O_NOFOLLOW | os.O_CLOEXEC
    fd = os.open(lock_path, flags, 0o600)
    try:
        info = os.fstat(fd)
        verify_owner(info, stat.S_IFREG, 0o600)
        fcntl.flock(fd, fcntl.LOCK_EX)
        try:
            yield fd
        finally:
            fcntl.flock(fd, fcntl.LOCK_UN)
    finally:
        os.close(fd)


CHUNK = 256 * 1024
type Identity = tuple[int, int, int, int, int]


def tree_names(names: list[str]) -> None:
    files: set[str] = set()
    directories: set[str] = set()
    previous = b""
    for name in names:
        key = name.encode()
        require(key > previous and "\\" not in name and "\x00" not in name)
        previous = key
        parts = name.split("/")
        require(len(key) <= 4096 and len(parts) <= 128)
        path = ""
        for part in parts:
            require(part not in ("", ".", "..") and not re.match("^[a-zA-Z]:", part))
            if path:
                directories.add(path)
            path += "/" + unicodedata.normalize(
                "NFC", unicodedata.normalize("NFD", part).casefold()
            )
            require(path not in files)
        require(path not in directories)
        files.add(path)


def sync_dir(path: Path) -> None:
    fd = os.open(path, DIR_FLAGS)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def recover_stage(fd: int, directory: Path, mode: int, sidecars: tuple[str, ...] = ()) -> None:
    """Retire only the recorded inode, under its publisher's exclusive lock."""
    record = os.pread(fd, 256, 0)
    if len(record) != os.fstat(fd).st_size:
        raise PermissionError("Incomplete staging record read")
    if not record:
        return
    # Only the terminating newline completes the identity. Before that the
    # publisher cannot write content or link. Retire a prefix, never its file.
    prefix = b"study.sqlite" if mode == 0o600 else directory.name.encode()
    target = re.escape(prefix) if mode == 0o600 else prefix + rb"[0-9a-f]{62}"
    header = rb"([0-9a-f]{32}) (" + target + rb") "
    if not record.endswith(b"\n"):
        token, _, name = record.partition(b" ")
        partial_name = prefix.startswith(name) or (
            mode == 0o400 and re.fullmatch(prefix + rb"[0-9a-f]{0,62}", name)
        )
        if (
            re.fullmatch(rb"[0-9a-f]{1,32}", record)
            or (re.fullmatch(rb"[0-9a-f]{32}", token) and partial_name)
            or re.fullmatch(header + rb"(\d+( \d*)?)?", record)
        ):
            os.ftruncate(fd, 0)
            return
        raise PermissionError("Invalid staging record")
    match = re.fullmatch(header + rb"(\d+) (\d+)\n", record)
    if not match:
        raise PermissionError("Invalid staging record")
    token, name, dev, ino = match.groups()
    tmp = directory / (".stage-" + token.decode())
    try:
        info = tmp.lstat()
    except FileNotFoundError:
        pass  # Died after unlink, before the directory sync.
    else:
        if (info.st_dev, info.st_ino) != (int(dev), int(ino)):
            raise PermissionError("Staging inode changed")
        if info.st_nlink == 2:
            # Both names must account for the full link count. Only this
            # transient pair may bypass the ordinary single-link check.
            final = directory / name.decode()
            if not (
                stat.S_ISREG(info.st_mode)
                and info.st_uid == os.getuid()
                and stat.S_IMODE(info.st_mode) == mode
                and os.path.samestat(info, final.lstat())
            ):
                raise PermissionError("Unexpected staging alias")
        else:
            verify_owner(info, stat.S_IFREG, mode if stat.S_IMODE(info.st_mode) == mode else 0o600)
            # Only private, unpublished SQLite staging files may have sidecars.
            for suffix in sidecars:
                sidecar = Path(str(tmp) + suffix)
                try:
                    verify_owner(sidecar.lstat(), stat.S_IFREG, 0o600)
                except FileNotFoundError:
                    continue
                sidecar.unlink()
        tmp.unlink()
    sync_dir(directory)
    os.ftruncate(fd, 0)


@contextmanager
def staging_file(
    final: Path, lock: Path, mode: int, sidecars: tuple[str, ...] = ()
) -> Iterator[tuple[Path, IO[bytes]]]:
    """One pending publication per lock, independent of directory size."""
    with file_lock(lock) as fd:
        recover_stage(fd, final.parent, mode, sidecars)
        token = token_hex(16)
        tmp = final.with_name(".stage-" + token)
        with os.fdopen(
            os.open(tmp, FILE_FLAGS | os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
        ) as file:
            info = os.fstat(file.fileno())
            verify_owner(info, stat.S_IFREG, 0o600)
            record = f"{token} {final.name} {info.st_dev} {info.st_ino}\n".encode()
            require(os.write(fd, record) == len(record), "OBJECT_NOT_DURABLE")
            os.fsync(fd)
            sync_dir(lock.parent)
            try:
                yield tmp, file
            finally:
                file.close()
                recover_stage(fd, final.parent, mode, sidecars)


def _stamp(info: os.stat_result) -> Identity:
    verify_owner(info, stat.S_IFREG, 0o400)
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _stream(source: BinaryIO, expected: str, length: int, dest: IO[bytes] | None = None) -> None:
    require(type(length) is int and length >= 0)
    h = sha256()
    left = length
    while left:
        block = source.read(min(left, CHUNK))
        require(0 < len(block) <= min(left, CHUNK), "INPUT_MISMATCH")
        h.update(block)
        if dest is not None:
            require(dest.write(block) == len(block), "OBJECT_NOT_DURABLE")
        left -= len(block)
    require(source.read(1) == b"" and h.hexdigest() == expected, "INPUT_MISMATCH")


class Objects:
    def __init__(self, root: Path):
        self.root = canonical_workspace_path(root)
        verify_owner(root.lstat(), stat.S_IFDIR, 0o700)
        self.path = root / "cas"

    def location(self, key: str) -> Path:
        return self.path / digest_key(key)[:2] / key

    def identity(self, key: str) -> Identity:
        path = self.location(key)
        for directory in (self.root, self.path, path.parent):
            verify_owner(directory.lstat(), stat.S_IFDIR, 0o700)
        return _stamp(path.lstat())

    @contextmanager
    def open(self, key: str, size: int | None = None) -> Iterator[BinaryIO]:
        """Verify and read the same descriptor, checking the path before the fd."""
        stamp = self.identity(key)
        require(size is None or (type(size) is int and size == stamp[2]), "INPUT_MISMATCH")
        with os.fdopen(os.open(self.location(key), FILE_FLAGS | os.O_RDONLY), "rb") as file:

            def check() -> None:
                require(
                    stamp == self.identity(key) == _stamp(os.fstat(file.fileno())), "INPUT_MISMATCH"
                )

            check()
            _stream(file, key, stamp[2])
            file.seek(0)
            check()
            yield file
            check()

    def verify(self, key: str, length: int | None = None) -> Identity:
        with self.open(key, length) as file:
            return _stamp(os.fstat(file.fileno()))

    def install(self, source: BinaryIO, key: str, length: int) -> None:
        verify_owner(self.root.lstat(), stat.S_IFDIR, 0o700)
        final = self.location(key)
        for directory in (self.path, final.parent):
            directory.mkdir(mode=0o700, exist_ok=True)
            verify_owner(directory.lstat(), stat.S_IFDIR, 0o700)
            sync_dir(directory.parent)

        # Serialize only publishers in this digest shard, including staging.
        lock = self.root / f"install-{key[:2]}.lock"
        with staging_file(final, lock, 0o400) as (tmp, file):
            _stream(source, key, length, file)
            file.flush()
            os.fchmod(file.fileno(), 0o400)
            os.fsync(file.fileno())
            staged = _stamp(os.fstat(file.fileno()))
            file.close()
            require(_stamp(tmp.lstat()) == staged, "INPUT_MISMATCH")
            try:
                os.link(tmp, final, follow_symlinks=False)
            except FileExistsError:
                pass  # Verify the original bytes below. Never replace them.
        self.verify(key, length)


def intake(objects: Objects, files: dict[str, tuple[Path, str, int]]) -> None:
    """Validate the logical file tree before opening any supplied path."""
    tree_names(sorted(files))
    for path, key, size in files.values():
        require(path.is_absolute() and path.resolve(strict=True) == path, "INPUT_MISMATCH")
        with os.fdopen(os.open(path, FILE_FLAGS | os.O_RDONLY), "rb") as source:
            info = os.fstat(source.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_size == size, "INPUT_MISMATCH")
            objects.install(source, key, size)
