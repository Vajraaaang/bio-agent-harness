"""Content-addressed local SHA-256 ExecutionDAG with atomic os.link custody."""

from __future__ import annotations

import hashlib
import os
import secrets
import shutil
import stat
from pathlib import Path
from typing import Any

from devharness.custody.canonical import (
    DIGEST_RE,
    canonical_json_bytes,
    parse_strict_json,
    sha256_bytes,
    utc_now_iso,
)
from devharness.custody.fs import (
    DIR_FLAGS,
    FILE_FLAGS,
    canonical_workspace_path,
    file_lock,
    write_file_atomic,
)

EMPTY_ROOT = sha256_bytes(b"")


def _file_stat_signature(fd: int) -> tuple[int, int, int, int]:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("DAG target must be a regular file")
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _atomic_link_bytes(path: Path, data: bytes) -> None:
    if path.exists():
        return
    tmp = path.parent / f".{path.name}-{secrets.token_hex(8)}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | FILE_FLAGS, 0o444)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(fd)
        try:
            os.link(tmp, path)
        except FileExistsError:
            pass
    finally:
        try:
            os.unlink(tmp)
        except FileNotFoundError:
            pass


def _copy_to_object(source: Path, dest: Path, expected_sha256: str) -> None:
    if dest.exists():
        return
    fd = os.open(source, FILE_FLAGS | os.O_RDONLY)
    try:
        sig_before = _file_stat_signature(fd)
        tmp = dest.parent / f".{dest.name}-{secrets.token_hex(8)}"
        out_fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | FILE_FLAGS, 0o444)
        digest = hashlib.sha256()
        try:
            with os.fdopen(os.dup(fd), "rb") as src_stream, os.fdopen(out_fd, "wb") as dst_stream:
                while chunk := src_stream.read(1024 * 1024):
                    digest.update(chunk)
                    dst_stream.write(chunk)
                dst_stream.flush()
                os.fsync(dst_stream.fileno())
            if _file_stat_signature(fd) != sig_before:
                raise RuntimeError(f"Source file mutated during custody copy: {source}")
            if digest.hexdigest() != expected_sha256:
                raise RuntimeError(f"Source digest mismatch for {source}")
            try:
                os.link(tmp, dest)
            except FileExistsError:
                pass
        finally:
            try:
                os.unlink(tmp)
            except FileNotFoundError:
                pass
    finally:
        os.close(fd)


class ExecutionDAG:
    """Append-only content-addressed local SHA-256 execution graph."""

    def __init__(self, root: Path) -> None:
        self.root = canonical_workspace_path(root)
        self.nodes_dir = self.root / "nodes"
        self.objects_dir = self.root / "objects"
        self.root_file = self.root / "root.sha256"
        self.lock_file = self.root / "dag.lock"
        for directory in (self.root, self.nodes_dir, self.objects_dir):
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)

    def _read_regular_bounded(self, dir_path: Path, name: str, *, limit: int) -> bytes:
        d_fd = os.open(dir_path, DIR_FLAGS)
        try:
            fd = os.open(name, FILE_FLAGS | os.O_RDONLY, dir_fd=d_fd)
            with os.fdopen(fd, "rb") as stream:
                info = os.fstat(fd)
                if info.st_uid != os.getuid() or not stat.S_ISREG(info.st_mode):
                    raise PermissionError(f"DAG entry {name!r} must be an owner regular file")
                data = stream.read(limit + 1)
                if len(data) > limit:
                    raise ValueError(f"DAG entry {name!r} exceeds bounded size {limit}")
                return data
        finally:
            os.close(d_fd)

    def head(self) -> str:
        """Return the current DAG root digest, or EMPTY_ROOT if empty."""
        if not self.root_file.exists():
            return EMPTY_ROOT
        raw_root = self._read_regular_bounded(self.root, "root.sha256", limit=256)
        value = raw_root.decode("ascii").strip()
        if not DIGEST_RE.fullmatch(value):
            raise ValueError("Corrupt ExecutionDAG root.sha256")
        return value

    def store_bytes(self, data: bytes) -> str:
        """Persist raw bytes in objects/ and return their SHA-256 digest."""
        digest = sha256_bytes(data)
        _atomic_link_bytes(self.objects_dir / digest, data)
        return digest

    def store_file(self, source: Path) -> str:
        """Persist a file in objects/ using TOCTOU-checked streaming copy."""
        src = Path(source)
        if src.is_symlink() or not src.is_file():
            raise ValueError(f"DAG object source must be a regular non-symlink file: {src}")
        fd = os.open(src, FILE_FLAGS | os.O_RDONLY)
        try:
            sig = _file_stat_signature(fd)
            h = hashlib.sha256()
            with os.fdopen(fd, "rb") as stream:
                while chunk := stream.read(1024 * 1024):
                    h.update(chunk)
                if _file_stat_signature(stream.fileno()) != sig:
                    raise RuntimeError(f"File mutated while hashing: {src}")
            digest = h.hexdigest()
        except Exception:
            raise
        _copy_to_object(src, self.objects_dir / digest, digest)
        return digest

    def record(
        self,
        *,
        kind: str,
        payload: dict[str, Any],
        parents: tuple[str, ...] = (),
        object_digests: tuple[str, ...] = (),
    ) -> str:
        """Append a chained node to nodes/ and update root.sha256 atomically."""
        for p in parents:
            if not DIGEST_RE.fullmatch(p):
                raise ValueError(f"Invalid parent digest: {p}")
        for o in object_digests:
            if not DIGEST_RE.fullmatch(o):
                raise ValueError(f"Invalid object digest: {o}")
            if not (self.objects_dir / o).exists():
                raise FileNotFoundError(f"Missing DAG object for digest {o}")
        with file_lock(self.lock_file):
            previous = self.head()
            node = {
                "schema_version": "devharness.dag-node/2",
                "kind": kind,
                "previous": previous,
                "parents": list(parents),
                "objects": list(object_digests),
                "payload": payload,
                "recorded_at": utc_now_iso(),
            }
            raw = canonical_json_bytes(node)
            node_sha = sha256_bytes(raw)
            _atomic_link_bytes(self.nodes_dir / f"{node_sha}.json", raw)
            root_fd = os.open(self.root, DIR_FLAGS)
            try:
                write_file_atomic(
                    root_fd, "root.sha256", (node_sha + "\n").encode("ascii"), mode=0o600
                )
            finally:
                os.close(root_fd)
        return node_sha

    def verify_root(self) -> tuple[bool, int]:
        """Walk the entire chain from head back to EMPTY_ROOT and verify every digest/object."""
        cur = self.head()
        count = 0
        seen: set[str] = set()
        while cur != EMPTY_ROOT:
            if cur in seen:
                raise ValueError("Cycle detected in ExecutionDAG")
            seen.add(cur)
            raw = self._read_regular_bounded(self.nodes_dir, f"{cur}.json", limit=1_048_576)
            if sha256_bytes(raw) != cur:
                raise ValueError(f"Hash mismatch for DAG node {cur}")
            node = parse_strict_json(raw)
            for parent_sha in node.get("parents", []):
                if not isinstance(parent_sha, str) or not DIGEST_RE.fullmatch(parent_sha):
                    raise ValueError(f"Invalid parent reference in DAG node {cur}")
                p_raw = self._read_regular_bounded(
                    self.nodes_dir, f"{parent_sha}.json", limit=1_048_576
                )
                if sha256_bytes(p_raw) != parent_sha:
                    raise ValueError(f"Hash mismatch for DAG parent {parent_sha}")
            for obj_sha in node.get("objects", []):
                if not isinstance(obj_sha, str) or not DIGEST_RE.fullmatch(obj_sha):
                    raise ValueError(f"Invalid object digest in DAG node {cur}")
                obj_raw = self._read_regular_bounded(
                    self.objects_dir, obj_sha, limit=64 * 1024 * 1024
                )
                if sha256_bytes(obj_raw) != obj_sha:
                    raise ValueError(f"Hash mismatch for DAG object {obj_sha}")
            cur = str(node["previous"])
            count += 1
        return True, count

    def copy_object_out(self, digest: str, destination: Path) -> Path:
        """Copy an immutable object safely to destination."""
        if not DIGEST_RE.fullmatch(digest):
            raise ValueError("Invalid object digest")
        src = self.objects_dir / digest
        if not src.exists():
            raise FileNotFoundError(digest)
        shutil.copyfile(src, destination)
        return destination
