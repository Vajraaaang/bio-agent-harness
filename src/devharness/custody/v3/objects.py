"""Private content store. No client paths, directory extraction or mutable head authority."""

import fcntl
import os
import re
import secrets
import stat
import unicodedata
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path
from typing import BinaryIO

from devharness.custody.fs import DIR_FLAGS, FILE_FLAGS, file_lock, verify_owner

from .codec import SAFE, digest_key, require

CHUNK = 256 * 1024
type Hook = Callable[[str], None]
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
            path += "/" + unicodedata.normalize("NFC", part.casefold())
            require(path not in files)
        require(path not in directories)
        files.add(path)


def sync_dir(path: Path) -> None:
    fd = os.open(path, DIR_FLAGS)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)


def _stamp(info: os.stat_result) -> Identity:
    verify_owner(info, stat.S_IFREG, 0o400)
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _stream(source: BinaryIO, expected: str, length: int, dest: BinaryIO | None = None) -> None:
    require(type(length) is int and 0 <= length <= SAFE)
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
    """The trusted service alone owns this directory. Leases and reachability live in SQL."""

    def __init__(self, root: Path, hook: Hook):
        self.root = root
        self.hook = hook
        self.path = root / "objects"
        self.stage = root / "staging"
        for directory in (self.path, self.stage):
            directory.mkdir(mode=0o700, exist_ok=True)
            verify_owner(directory.lstat(), stat.S_IFDIR, 0o700)
        sync_dir(root)

    @contextmanager
    def pin(self, *, exclusive: bool = False) -> Iterator[None]:
        """Concurrent stages and publications share a pin. Collection waits for all."""
        fd = os.open(self.root / "pin", FILE_FLAGS | os.O_CREAT | os.O_RDWR, 0o600)
        try:
            verify_owner(os.fstat(fd), stat.S_IFREG, 0o600)
            fcntl.flock(fd, fcntl.LOCK_EX if exclusive else fcntl.LOCK_SH)
            for directory in (self.path, self.stage):
                verify_owner(directory.lstat(), stat.S_IFDIR, 0o700)
            yield
        finally:
            os.close(fd)

    def identity(self, key: str) -> Identity:
        return _stamp((self.path / digest_key(key)).lstat())

    def verify(self, key: str, length: int | None) -> Identity:
        path = self.path / digest_key(key)
        with os.fdopen(os.open(path, FILE_FLAGS | os.O_RDONLY), "rb") as file:
            info = _stamp(os.fstat(file.fileno()))
            require(length is None or info[2] == length, "INPUT_MISMATCH")
            _stream(file, key, info[2])
            require(info == self.identity(key) == _stamp(os.fstat(file.fileno())), "INPUT_MISMATCH")
            return info

    def install(self, source: BinaryIO, key: str, length: int) -> None:
        final = self.path / digest_key(key)
        tmp = self.stage / (key + "." + secrets.token_hex(24))
        self.hook("before_stage")
        with os.fdopen(
            os.open(tmp, FILE_FLAGS | os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
        ) as file:
            _stream(source, key, length, file)
            file.flush()
            self.hook("after_stage")
            os.fchmod(file.fileno(), 0o400)
            self.hook("before_data_sync")
            os.fsync(file.fileno())
            staged = _stamp(os.fstat(file.fileno()))
            self.hook("after_data_sync")
        self.hook("before_stage_sync")
        sync_dir(self.stage)
        self.hook("after_stage_sync")
        # Serialize only the name test and move. Never replace a duplicate, even on retry.
        self.hook("before_install")
        with file_lock(self.root / "install.lock"):
            require(_stamp(tmp.lstat()) == staged, "INPUT_MISMATCH")
            try:
                self.identity(key)
            except FileNotFoundError:
                os.rename(tmp, final)
            else:
                tmp.unlink()
        self.hook("after_install")
        self.hook("before_object_sync")
        sync_dir(self.path)
        self.hook("after_object_sync")
        self.hook("before_cleanup_sync")
        sync_dir(self.stage)
        self.hook("after_cleanup_sync")
        self.verify(key, length)

    def project(self, raw: bytes) -> None:
        """Caller holds the projection lock, after the SQL transaction."""
        tmp = self.stage / ("view." + secrets.token_hex(24))
        self.hook("before_projection")
        with os.fdopen(
            os.open(tmp, FILE_FLAGS | os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600), "wb"
        ) as file:
            file.write(raw)
            file.flush()
            self.hook("before_view_sync")
            os.fsync(file.fileno())
            self.hook("after_view_sync")
        self.hook("before_view_replace")
        os.replace(tmp, self.root / "view.json")
        self.hook("after_view_replace")
        self.hook("before_view_dir_sync")
        sync_dir(self.root)
        self.hook("after_view_dir_sync")
        sync_dir(self.stage)
        self.hook("after_view_cleanup_sync")
        self.hook("after_projection")
