"""Quiescent public archives only. No SQLite call ever receives a source path."""

import os
import stat
import struct
from dataclasses import dataclass
from hashlib import sha256
from pathlib import Path
from typing import IO, BinaryIO

from devharness.custody.canonical import parse_strict_json, sha256_json
from devharness.custody.fs import DIR_FLAGS, FILE_FLAGS
from devharness.custody.policy import POLICY_FILENAME, WorkspacePolicy
from devharness.custody.trust import TRUST_DIRNAME, TRUST_FILENAME
from devharness.custody.v3.codec import require

STATE = ".devharness-daemon"
DB = STATE + "/devharness.sqlite3"
WAL = DB + "-wal"
DAG = STATE + "/dag"
# Bound the pinned V2 verifier, which materializes all ledger rows.
MAX_LEDGER = 64 << 20
MAX_ENTRIES = 4096


@dataclass(frozen=True)
class Member:
    name: str
    mode: int
    length: int
    digest: str | None
    stamp: tuple[int, ...]


def stamp(info: os.stat_result) -> tuple[int, ...]:
    return (
        info.st_dev,
        info.st_ino,
        info.st_size,
        info.st_mtime_ns,
        info.st_ctime_ns,
        info.st_mode,
    )


def check_policy(root: Path) -> WorkspacePolicy:
    require(root == root.resolve() and root.is_absolute(), "FORBIDDEN")
    fd = os.open(root, DIR_FLAGS)
    try:
        info = os.fstat(fd)
        require(info.st_uid == os.getuid() and not info.st_mode & 0o022, "FORBIDDEN")
        meta = os.stat(POLICY_FILENAME, dir_fd=fd, follow_symlinks=False)
        require(
            stat.S_IMODE(meta.st_mode) in (0o400, 0o600)
            and meta.st_nlink == 1
            and meta.st_uid == os.getuid()
            and stat.S_ISREG(meta.st_mode),
            "FORBIDDEN",
        )
        with os.fdopen(
            os.open(POLICY_FILENAME, FILE_FLAGS | os.O_NONBLOCK, dir_fd=fd), "rb"
        ) as stream:
            require(stamp(os.fstat(stream.fileno())) == stamp(meta) and meta.st_size <= 65536)
            data = parse_strict_json(stream.read(65537))
        policy = WorkspacePolicy.model_validate(data)
        require(policy.workspace_mode == "public_only", "FORBIDDEN")
        require(
            data == policy.model_dump()
            and policy.policy_sha256 == sha256_json(policy.model_dump(exclude={"policy_sha256"})),
            "INPUT_MISMATCH",
        )
        return policy
    finally:
        os.close(fd)


def transfer(stream: IO[bytes], length: int, target: BinaryIO | None) -> str:
    digest = sha256()
    while length:
        chunk = stream.read(min(length, 262144))
        require(chunk, "INPUT_MISMATCH")
        length -= len(chunk)
        digest.update(chunk)
        if target is not None:
            target.write(chunk)
    require(not stream.read(1), "INPUT_MISMATCH")
    return digest.hexdigest()


def scan(
    root: Path, dest: Path | None = None, *, paths: tuple[str, ...] | None = None
) -> tuple[Member, ...]:
    """The host supplies a curated, isolated evidence tree without unrelated data."""
    members: list[Member] = []

    def include(name: str) -> bool:
        if name in (
            POLICY_FILENAME,
            DB,
            WAL,
            DB + "-shm",
            DB + "-journal",
            STATE,
            STATE + "/mode.json",
        ):
            return True
        if paths is None:
            return False
        if name in (TRUST_DIRNAME, TRUST_DIRNAME + "/" + TRUST_FILENAME, DAG) or name.startswith(
            DAG + "/"
        ):
            return True
        return any(
            name == n
            or name == n + ".provenance.json"
            or name.startswith(n + "/")
            or n.startswith(name + "/")
            for n in paths
        )

    def walk(fd: int, path: Path, depth: int) -> None:
        require(depth <= 32)
        with os.scandir(fd) as entries:
            for entry in entries:
                require(len(members) < MAX_ENTRIES, "BUDGET_EXCEEDED")
                info = entry.stat(follow_symlinks=False)
                name = (path / entry.name).as_posix()
                if not include(name):
                    continue
                require(name != STATE + "/mode.json", "UNKNOWN_HISTORY")
                if name.startswith(TRUST_DIRNAME + "/") or name == TRUST_DIRNAME:
                    require(not info.st_mode & 0o077, "FORBIDDEN")
                require(info.st_uid == os.getuid() and not info.st_mode & 0o022, "FORBIDDEN")
                mode = stat.S_IMODE(info.st_mode)
                if stat.S_ISDIR(info.st_mode):
                    members.append(Member(name, mode, 0, None, stamp(info)))
                    if dest:
                        (dest / name).mkdir(mode=0o700)
                    child = os.open(entry.name, DIR_FLAGS, dir_fd=fd)
                    try:
                        require(stamp(os.fstat(child)) == stamp(info))
                        walk(child, path / entry.name, depth + 1)
                    finally:
                        os.close(child)
                    continue
                require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "FORBIDDEN")
                if name in (DB, WAL, DB + "-shm"):
                    require(info.st_size <= MAX_LEDGER and mode in (0o400, 0o600))
                require(name != DB + "-journal", "UNKNOWN_HISTORY")
                with os.fdopen(
                    os.open(entry.name, FILE_FLAGS | os.O_NONBLOCK, dir_fd=fd), "rb"
                ) as f:
                    require(stamp(os.fstat(f.fileno())) == stamp(info))
                    if dest:
                        with (dest / name).open("xb") as out:
                            os.fchmod(out.fileno(), 0o600)
                            digest = transfer(f, info.st_size, out)
                    else:
                        digest = transfer(f, info.st_size, None)
                    require(stamp(os.fstat(f.fileno())) == stamp(info))
                members.append(Member(name, mode, info.st_size, digest, stamp(info)))

    fd = os.open(root, DIR_FLAGS)
    try:
        walk(fd, Path(), 0)
    finally:
        os.close(fd)
    return tuple(sorted(members, key=lambda m: m.name))


def verify_wal(path: Path) -> bool:
    """SQLite ignores invalid tails. Require a fully committed, single generation WAL."""
    if not path.exists() or not path.stat().st_size:
        return False
    with path.open("rb") as stream:
        header = stream.read(32)
        require(len(header) == 32, "UNKNOWN_HISTORY")
        magic, version, size = struct.unpack(">III", header[:12])
        require(
            magic in (0x377F0682, 0x377F0683)
            and version == 3007000
            and 512 <= size <= 65536
            and size.bit_count() == 1,
            "UNKNOWN_HISTORY",
        )
        a = b = 0

        def check(data: bytes, expected: bytes) -> None:
            nonlocal a, b
            for x, y in struct.iter_unpack(">II" if magic & 1 else "<II", data):
                a = (a + x + b) & 0xFFFFFFFF
                b = (b + y + a) & 0xFFFFFFFF
            require(struct.pack(">II", a, b) == expected, "UNKNOWN_HISTORY")

        check(header[:24], header[24:])
        commit = 0
        while frame := stream.read(size + 24):
            require(len(frame) == size + 24 and frame[8:16] == header[16:24], "UNKNOWN_HISTORY")
            page, commit = struct.unpack(">II", frame[:8])
            require(page > 0 and max(page, commit) * size <= MAX_LEDGER, "UNKNOWN_HISTORY")
            check(frame[:8] + frame[24:], frame[16:24])
        require(commit, "UNKNOWN_HISTORY")
    return True
