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
from devharness.custody.fs import FILE_FLAGS, canonical_workspace_path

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
        for directory in (self.root, self.nodes_dir, self.objects_dir):
            directory.mkdir(mode=0o700, parents=True, exist_ok=True)

    def head(self) -> str:
        """Return the current DAG root digest, or EMPTY_ROOT if empty."""
        if not self.root_file.exists():
            return EMPTY_ROOT
        value = self.root_file.read_text(encoding="ascii").strip()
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
            if not (self.objects_dir / o).exists():
                raise FileNotFoundError(f"Missing DAG object for digest {o}")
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
        tmp_root = self.root / f".root-{secrets.token_hex(8)}"
        tmp_root.write_text(node_sha + "\n", encoding="ascii")
        os.replace(tmp_root, self.root_file)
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
            node_path = self.nodes_dir / f"{cur}.json"
            if not node_path.exists():
                raise FileNotFoundError(f"Missing DAG node {cur}")
            raw = node_path.read_bytes()
            if sha256_bytes(raw) != cur:
                raise ValueError(f"Hash mismatch for DAG node {cur}")
            node = parse_strict_json(raw)
            for obj_sha in node.get("objects", []):
                obj_path = self.objects_dir / obj_sha
                if not obj_path.exists():
                    raise FileNotFoundError(f"Missing DAG object {obj_sha}")
                if sha256_bytes(obj_path.read_bytes()) != obj_sha:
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
