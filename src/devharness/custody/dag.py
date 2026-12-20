"""Content-addressed local SHA-256 ExecutionDAG with atomic os.link custody."""

from __future__ import annotations

import errno
import hashlib
import os
import secrets
import stat
from contextlib import AbstractContextManager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from devharness.custody.canonical import (
    DIGEST_RE,
    MAX_JSON_BYTES,
    canonical_json_bytes,
    parse_strict_json,
    sha256_bytes,
    sha256_json,
    utc_now_iso,
)
from devharness.custody.fs import (
    DIR_FLAGS,
    FILE_FLAGS,
    canonical_workspace_path,
    file_lock,
)
from devharness.custody.v2_scope import require_l1_scope

EMPTY_ROOT = sha256_bytes(b"")
DEFAULT_OBJECT_READ_LIMIT: int = MAX_JSON_BYTES
_READ_CHUNK_BYTES = 1024 * 1024


def _file_stat_signature(fd: int) -> tuple[int, int, int, int]:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("DAG target must be a regular file")
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _atomic_link_bytes(path: Path, data: bytes) -> bool:
    if path.exists():
        return False
    tmp = path.parent / f".{path.name}-{secrets.token_hex(8)}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | FILE_FLAGS, 0o444)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(fd)
        try:
            os.link(tmp, path)
            return True
        except FileExistsError:
            return False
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


class StagedDagRecord:
    """Two-phase staged ExecutionDAG append holding dag.lock until commit() or abort()."""

    def __init__(
        self,
        *,
        dag: ExecutionDAG,
        node_sha: str,
        node_path: Path,
        created_node: bool,
        tmp_name: str,
        lock_cm: AbstractContextManager[int],
    ) -> None:
        self._dag = dag
        self.node_sha = node_sha
        self._node_path = node_path
        self._created_node = created_node
        self._tmp_name = tmp_name
        self._lock_cm = lock_cm
        self._finished = False

    def _cleanup_staged(self) -> None:
        try:
            root_fd = os.open(self._dag.root, DIR_FLAGS)
            try:
                try:
                    os.unlink(self._tmp_name, dir_fd=root_fd)
                except FileNotFoundError:
                    pass
            finally:
                os.close(root_fd)
        except OSError:
            pass
        if self._created_node:
            try:
                os.unlink(self._node_path)
            except FileNotFoundError:
                pass

    def commit(self) -> str:
        """Atomically promote staged root.sha256, fsync directory, and release dag.lock."""
        if self._finished:
            raise RuntimeError("StagedDagRecord already finalized")
        self._finished = True
        try:
            root_fd = os.open(self._dag.root, DIR_FLAGS)
            try:
                os.replace(self._tmp_name, "root.sha256", src_dir_fd=root_fd, dst_dir_fd=root_fd)
                os.fsync(root_fd)
            finally:
                os.close(root_fd)
        except Exception:
            self._cleanup_staged()
            raise
        finally:
            self._lock_cm.__exit__(None, None, None)
        return self.node_sha

    def abort(self) -> None:
        """Discard staged temp root and newly created node file, then release dag.lock."""
        if self._finished:
            return
        self._finished = True
        try:
            self._cleanup_staged()
        finally:
            self._lock_cm.__exit__(None, None, None)


@dataclass(frozen=True)
class DagBinding:
    """Small immutable projection of a verified node, without its payload."""

    kind: str
    previous: str
    parents: tuple[str, ...]
    objects: tuple[str, ...]
    payload_sha256: str
    runtime_record: bool


type _Version = tuple[int, int, int, int, int]


def _version(path: Path) -> _Version:
    info = path.lstat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


class ExecutionDAG:
    """Append-only content-addressed local SHA-256 execution graph."""

    def __init__(self, root: Path, *, read_only: bool = False) -> None:
        self.read_only = bool(read_only)
        self.root = canonical_workspace_path(root)
        self.nodes_dir = self.root / "nodes"
        self.objects_dir = self.root / "objects"
        self.root_file = self.root / "root.sha256"
        self.lock_file = self.root / "dag.lock"
        self._checked_files: dict[Path, tuple[_Version, DagBinding | None]] = {}
        if not self.read_only:
            for directory in (self.root, self.nodes_dir, self.objects_dir):
                directory.mkdir(mode=0o700, parents=True, exist_ok=True)

    def _open_regular_fd(self, dir_path: Path, name: str) -> tuple[int, int]:
        try:
            d_fd = os.open(dir_path, DIR_FLAGS)
        except OSError as exc:
            if exc.errno == errno.ELOOP:
                raise PermissionError(f"DAG directory {dir_path!s} must not be a symlink") from exc
            raise
        try:
            fd = os.open(name, FILE_FLAGS | os.O_RDONLY, dir_fd=d_fd)
        except OSError as exc:
            os.close(d_fd)
            if exc.errno == errno.ELOOP:
                raise PermissionError(f"DAG entry {name!r} must not be a symlink") from exc
            raise
        return d_fd, fd

    def _read_regular_bounded(
        self,
        dir_path: Path,
        name: str,
        *,
        limit: int,
        expected_sha256: str | None = None,
    ) -> bytes:
        d_fd, fd = self._open_regular_fd(dir_path, name)
        opened = False
        try:
            info = os.fstat(fd)
            if info.st_uid != os.getuid() or not stat.S_ISREG(info.st_mode):
                raise PermissionError(f"DAG entry {name!r} must be an owner regular file")
            if info.st_size > limit:
                raise ValueError(f"DAG entry {name!r} exceeds bounded size {limit}")
            chunk_size = min(_READ_CHUNK_BYTES, limit + 1)
            digest = hashlib.sha256() if expected_sha256 is not None else None
            chunks: list[bytes] = []
            total = 0
            with os.fdopen(fd, "rb") as stream:
                opened = True
                while chunk := stream.read(chunk_size):
                    total += len(chunk)
                    if total > limit:
                        raise ValueError(f"DAG entry {name!r} exceeds bounded size {limit}")
                    if digest is not None:
                        digest.update(chunk)
                    chunks.append(chunk)
            if digest is not None and digest.hexdigest() != expected_sha256:
                raise ValueError(f"Hash mismatch for DAG object {name}")
            return b"".join(chunks)
        finally:
            if not opened:
                os.close(fd)
            os.close(d_fd)

    def read_object_bytes(
        self,
        digest: str,
        *,
        limit: int = DEFAULT_OBJECT_READ_LIMIT,
    ) -> bytes:
        """Read, size-bound, and SHA-256 verify a content-addressed blob in objects/."""
        if not isinstance(digest, str) or not DIGEST_RE.fullmatch(digest):
            raise ValueError(f"Invalid DAG object digest: {digest!r}")
        if isinstance(limit, bool) or not isinstance(limit, int) or limit < 0:
            raise ValueError(f"Invalid object read limit: {limit!r}")
        return self._read_regular_bounded(
            self.objects_dir,
            digest,
            limit=limit,
            expected_sha256=digest,
        )

    def _hash_regular_streaming(
        self, dir_path: Path, name: str, *, chunk_size: int = 1024 * 1024
    ) -> str:
        d_fd = os.open(dir_path, DIR_FLAGS)
        try:
            fd = os.open(name, FILE_FLAGS | os.O_RDONLY, dir_fd=d_fd)
            opened = False
            try:
                info = os.fstat(fd)
                if info.st_uid != os.getuid() or not stat.S_ISREG(info.st_mode):
                    raise PermissionError(f"DAG entry {name!r} must be an owner regular file")
                digest = hashlib.sha256()
                with os.fdopen(fd, "rb") as stream:
                    opened = True
                    while chunk := stream.read(chunk_size):
                        digest.update(chunk)
                return digest.hexdigest()
            finally:
                if not opened:
                    os.close(fd)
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
        if self.read_only:
            raise PermissionError("ExecutionDAG is read-only")
        digest = sha256_bytes(data)
        _atomic_link_bytes(self.objects_dir / digest, data)
        return digest

    def store_file(self, source: Path) -> str:
        """Persist a file in objects/ using TOCTOU-checked streaming copy."""
        if self.read_only:
            raise PermissionError("ExecutionDAG is read-only")
        src = Path(source)
        if src.is_symlink() or not src.is_file():
            raise ValueError(f"DAG object source must be a regular non-symlink file: {src}")
        fd = os.open(src, FILE_FLAGS | os.O_RDONLY)
        opened = False
        try:
            sig = _file_stat_signature(fd)
            h = hashlib.sha256()
            with os.fdopen(fd, "rb") as stream:
                opened = True
                while chunk := stream.read(1024 * 1024):
                    h.update(chunk)
                if _file_stat_signature(stream.fileno()) != sig:
                    raise RuntimeError(f"File mutated while hashing: {src}")
            digest = h.hexdigest()
        finally:
            if not opened:
                os.close(fd)
        _copy_to_object(src, self.objects_dir / digest, digest)
        return digest

    def _write_staged_root(self, tmp_name: str, node_sha: str) -> None:
        root_fd = os.open(self.root, DIR_FLAGS)
        try:
            tmp_fd = os.open(
                tmp_name,
                os.O_WRONLY | os.O_CREAT | os.O_EXCL | FILE_FLAGS,
                0o600,
                dir_fd=root_fd,
            )
            opened = False
            try:
                with os.fdopen(tmp_fd, "wb") as stream:
                    opened = True
                    stream.write((node_sha + "\n").encode("ascii"))
                    stream.flush()
                    os.fsync(stream.fileno())
            finally:
                if not opened:
                    os.close(tmp_fd)
            os.fsync(root_fd)
        finally:
            os.close(root_fd)

    def _unlink_root_entry(self, name: str) -> None:
        try:
            root_fd = os.open(self.root, DIR_FLAGS)
            try:
                os.unlink(name, dir_fd=root_fd)
            finally:
                os.close(root_fd)
        except OSError:
            pass

    def _binding(self, digest: str) -> DagBinding:
        node = self.read_node(digest)
        payload = node.get("payload")
        if (
            node.get("schema_version") != "devharness.dag-node/2"
            or node["node_sha256"] != digest
            or not isinstance(payload, dict)
            or not isinstance(node.get("kind"), str)
            or not isinstance(node.get("previous"), str)
            or not DIGEST_RE.fullmatch(node["previous"])
        ):
            raise ValueError("Invalid DAG node binding")
        for key in ("parents", "objects"):
            refs = node.get(key)
            if not isinstance(refs, list) or any(
                not isinstance(ref, str) or not DIGEST_RE.fullmatch(ref) for ref in refs
            ):
                raise ValueError(f"Invalid DAG {key}")
        return DagBinding(
            node["kind"],
            node["previous"],
            tuple(node["parents"]),
            tuple(node["objects"]),
            sha256_json(payload),
            "recorded_at" in payload or "result_sha256" in payload,
        )

    def verified_ancestry(self) -> dict[str, DagBinding]:
        """Verify the full published prefix, newest first, without the display limit.

        Pin file versions on both sides of the walk. Reuse only unchanged, individually
        checked files across appends. Neither a head nor a directory timestamp suffices.
        """
        root = cur = self.head()
        previous = self._checked_files
        checked: dict[Path, tuple[_Version, DagBinding | None]] = {}
        chain: dict[str, DagBinding] = {}
        pending: set[str] = set()
        while cur != EMPTY_ROOT:
            if cur in chain:
                raise ValueError("Cycle detected in ExecutionDAG")
            path = self.nodes_dir / f"{cur}.json"
            version = _version(path)
            cached = previous.get(path)
            node = cached[1] if cached and cached[0] == version else None
            if node is None:
                node = self._binding(cur)
            checked[path] = version, node
            chain[cur] = node
            pending.discard(cur)
            pending.update(node.parents)
            for obj in node.objects:
                path = self.objects_dir / obj
                if path in checked:
                    continue
                version = _version(path)
                if previous.get(path) != (version, None):
                    if self._hash_regular_streaming(self.objects_dir, obj) != obj:
                        raise ValueError(f"Hash mismatch for DAG object {obj}")
                checked[path] = version, None
            cur = node.previous
        if pending:
            raise ValueError("DAG parent reference outside verified chain")
        if any(_version(p) != v for p, (v, _) in checked.items()) or self.head() != root:
            raise ValueError("DAG changed during ancestry verification")
        self._checked_files = checked
        return chain

    def begin_staged_record(
        self,
        *,
        kind: str,
        payload: dict[str, Any],
        parents: tuple[str, ...] = (),
        object_digests: tuple[str, ...] = (),
    ) -> StagedDagRecord:
        """Stage and fsync a DAG node + temp root under dag.lock prior to atomic commit."""
        if self.read_only:
            raise PermissionError("ExecutionDAG is read-only")
        require_l1_scope(payload)
        for p in parents:
            if not DIGEST_RE.fullmatch(p):
                raise ValueError(f"Invalid parent digest: {p}")
        for o in object_digests:
            if not DIGEST_RE.fullmatch(o):
                raise ValueError(f"Invalid object digest: {o}")
        lock_cm = file_lock(self.lock_file)
        lock_cm.__enter__()
        created_node = False
        node_path: Path | None = None
        tmp_name = f".root.sha256.{secrets.token_hex(8)}.tmp"
        try:
            for p in parents:
                if not (self.nodes_dir / f"{p}.json").exists():
                    raise FileNotFoundError(f"Missing DAG parent node for digest {p}")
            for o in object_digests:
                if not (self.objects_dir / o).exists():
                    raise FileNotFoundError(f"Missing DAG object for digest {o}")
            previous = self.head()
            if parents:
                chain = self.verified_ancestry()
                if previous != next(iter(chain), EMPTY_ROOT) or not set(parents) <= chain.keys():
                    raise ValueError("DAG parent reference outside verified chain")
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
            node_path = self.nodes_dir / f"{node_sha}.json"
            created_node = _atomic_link_bytes(node_path, raw)
            self._write_staged_root(tmp_name, node_sha)
        except Exception:
            self._unlink_root_entry(tmp_name)
            if created_node and node_path is not None:
                try:
                    os.unlink(node_path)
                except OSError:
                    pass
            lock_cm.__exit__(None, None, None)
            raise
        return StagedDagRecord(
            dag=self,
            node_sha=node_sha,
            node_path=node_path,
            created_node=created_node,
            tmp_name=tmp_name,
            lock_cm=lock_cm,
        )

    def record(
        self,
        *,
        kind: str,
        payload: dict[str, Any],
        parents: tuple[str, ...] = (),
        object_digests: tuple[str, ...] = (),
    ) -> str:
        """Append a chained node to nodes/ and update root.sha256 atomically."""
        staged = self.begin_staged_record(
            kind=kind,
            payload=payload,
            parents=parents,
            object_digests=object_digests,
        )
        try:
            return staged.commit()
        except Exception:
            staged.abort()
            raise

    def _verify_node_refs(
        self,
        cur: str,
        node: dict[str, Any],
        *,
        verified_nodes: set[str],
        verified_objects: set[str],
        all_parents: set[str],
    ) -> None:
        raw_parents = node.get("parents", [])
        if not isinstance(raw_parents, list):
            raise ValueError(f"Invalid parents list in DAG node {cur}")
        for parent_sha in raw_parents:
            if not isinstance(parent_sha, str) or not DIGEST_RE.fullmatch(parent_sha):
                raise ValueError(f"Invalid parent reference in DAG node {cur}")
            all_parents.add(parent_sha)
            if parent_sha not in verified_nodes:
                p_raw = self._read_regular_bounded(
                    self.nodes_dir, f"{parent_sha}.json", limit=1_048_576
                )
                if sha256_bytes(p_raw) != parent_sha:
                    raise ValueError(f"Hash mismatch for DAG parent {parent_sha}")
                verified_nodes.add(parent_sha)
        raw_objects = node.get("objects", [])
        if not isinstance(raw_objects, list):
            raise ValueError(f"Invalid objects list in DAG node {cur}")
        for obj_sha in raw_objects:
            if not isinstance(obj_sha, str) or not DIGEST_RE.fullmatch(obj_sha):
                raise ValueError(f"Invalid object digest in DAG node {cur}")
            if obj_sha not in verified_objects:
                if self._hash_regular_streaming(self.objects_dir, obj_sha) != obj_sha:
                    raise ValueError(f"Hash mismatch for DAG object {obj_sha}")
                verified_objects.add(obj_sha)

    def verify_root(self) -> tuple[bool, int]:
        """Walk the entire chain from head back to EMPTY_ROOT and verify every digest/object."""
        if self.read_only and not self.root.exists():
            return True, 0
        cur = self.head()
        count = 0
        seen: set[str] = set()
        verified_nodes: set[str] = set()
        verified_objects: set[str] = set()
        all_parents: set[str] = set()
        while cur != EMPTY_ROOT:
            if cur in seen:
                raise ValueError("Cycle detected in ExecutionDAG")
            seen.add(cur)
            raw = self._read_regular_bounded(self.nodes_dir, f"{cur}.json", limit=1_048_576)
            if sha256_bytes(raw) != cur:
                raise ValueError(f"Hash mismatch for DAG node {cur}")
            verified_nodes.add(cur)
            node = parse_strict_json(raw)
            if not isinstance(node, dict):
                raise ValueError(f"Corrupt DAG node payload for {cur}")
            self._verify_node_refs(
                cur,
                node,
                verified_nodes=verified_nodes,
                verified_objects=verified_objects,
                all_parents=all_parents,
            )
            prev_raw = node.get("previous")
            if not isinstance(prev_raw, str) or (
                prev_raw != EMPTY_ROOT and not DIGEST_RE.fullmatch(prev_raw)
            ):
                raise ValueError(f"Invalid previous reference in DAG node {cur}")
            cur = prev_raw
            count += 1
        if not all_parents.issubset(seen):
            missing = sorted(all_parents - seen)
            raise ValueError(f"DAG parent reference outside verified chain: {missing[0]}")
        return True, count

    def read_node(self, node_sha: str) -> dict[str, Any]:
        """Read and verify a single DAG node JSON by its SHA-256 digest."""
        if not DIGEST_RE.fullmatch(node_sha):
            raise ValueError(f"Invalid DAG node digest: {node_sha!r}")
        raw = self._read_regular_bounded(self.nodes_dir, f"{node_sha}.json", limit=1_048_576)
        if sha256_bytes(raw) != node_sha:
            raise ValueError(f"Hash mismatch for DAG node {node_sha}")
        node = parse_strict_json(raw)
        if not isinstance(node, dict):
            raise ValueError(f"Corrupt DAG node payload for {node_sha}")
        return {"node_sha256": node_sha, **node}

    def list_chain(self, *, limit: int = 500) -> list[dict[str, Any]]:
        """Return up to `limit` verified DAG nodes in chronological (oldest-first) order."""
        if self.read_only and not self.root.exists():
            return []
        cap = max(1, min(int(limit), 2000))
        cur = self.head()
        seen: set[str] = set()
        nodes: list[dict[str, Any]] = []
        while cur != EMPTY_ROOT and len(nodes) < cap:
            if cur in seen:
                raise ValueError("Cycle detected in ExecutionDAG")
            seen.add(cur)
            entry = self.read_node(cur)
            nodes.append(entry)
            cur = str(entry.get("previous") or EMPTY_ROOT)
        nodes.reverse()
        return nodes
