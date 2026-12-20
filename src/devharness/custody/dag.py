"""Content-addressed local SHA-256 ExecutionDAG with atomic os.link custody."""

from __future__ import annotations

import errno
import hashlib
import os
import secrets
import stat
from collections.abc import Callable, Set
from contextlib import AbstractContextManager
from pathlib import Path
from typing import Any, Literal

from pydantic import Field

from devharness.custody.canonical import (
    DIGEST_RE,
    MAX_JSON_BYTES,
    Digest,
    FrozenContract,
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
    output_birth_ns,
)

EMPTY_ROOT = sha256_bytes(b"")
DEFAULT_OBJECT_READ_LIMIT: int = MAX_JSON_BYTES
_READ_CHUNK_BYTES = 1024 * 1024


def possible_output_alias(recorded: tuple[int, ...], observed: Set[tuple[int, ...]]) -> bool:
    """An unavailable birth time is not evidence of inode recycling."""
    if not recorded:
        return False
    dev, ino, birth = recorded
    if birth:
        return recorded in observed or (dev, ino, 0) in observed
    return any(pair[:2] == (dev, ino) for pair in observed)


def _file_stat_signature(fd: int) -> tuple[int, int, int, int]:
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):
        raise ValueError("DAG target must be a regular file")
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns)


def _atomic_link_bytes(
    path: Path, data: bytes, *, mode: int = 0o444, transfer: Path | None = None
) -> bool:
    if path.exists():
        return False
    tmp = transfer or path.parent / f".{path.name}-{secrets.token_hex(8)}"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | FILE_FLAGS, mode)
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


PENDING = ".publication.pending"


class PublicationIntent(FrozenContract):
    """The same canonical bytes are in the SQL chain and the durable DAG fence."""

    schema_version: Literal["devharness.publication/1"]
    ledger_id: str
    before_seq: int = Field(ge=0)
    before_sha256: Digest
    last_seq: int = Field(gt=0)
    last_sha256: Digest
    previous: Digest
    node: Digest
    created_node: bool
    result: Digest | None = None
    temporary: str = Field(pattern=r"^\.root\.sha256\.[0-9a-f]{16}\.tmp$")


def _sync_directory(directory: Path) -> None:
    fd = os.open(directory, DIR_FLAGS)
    try:
        os.fsync(fd)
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
        draft: bytes | None,
    ) -> None:
        self._dag = dag
        self.node_sha = node_sha
        self._node_path = node_path
        self._created_node = created_node
        self._draft = draft
        self._tmp_name = tmp_name
        self._lock_cm = lock_cm
        self._finished = False
        self.intent: PublicationIntent | None = None

    def prepare(
        self, ledger_id: str, before: tuple[int, str], last: tuple[int, str], result: str | None
    ) -> PublicationIntent:
        """Fence readers and independent DAG writers before SQLite can commit."""
        if self._finished or self.intent is not None:
            raise RuntimeError("Invalid publication stage")
        dag = self._dag
        previous = dag.head()
        intent = PublicationIntent(
            schema_version="devharness.publication/1",
            ledger_id=ledger_id,
            before_seq=before[0],
            before_sha256=before[1],
            last_seq=last[0],
            last_sha256=last[1],
            previous=previous,
            node=self.node_sha,
            temporary=self._tmp_name,
            created_node=not os.path.lexists(self._node_path),
            result=result,
        )
        self.intent = intent
        if not _atomic_link_bytes(
            dag.root / PENDING,
            canonical_json_bytes(intent.model_dump()),
            transfer=dag.root.parent / f".marker-{self.node_sha}",
        ):
            raise RuntimeError("DAG publication already pending")
        _sync_directory(dag.root)
        if self._draft is not None:
            _atomic_link_bytes(
                self._node_path, self._draft, transfer=dag.root.parent / f".node-{self.node_sha}"
            )
            dag._write_staged_root(self._tmp_name, self.node_sha)
        dag._check_candidate(intent, preparing=True)
        _sync_directory(dag.objects_dir)
        _sync_directory(dag.nodes_dir)
        return intent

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
            if self.intent is None:
                self._dag._install(self._tmp_name, self.node_sha)
            else:
                if self._dag._pending() != self.intent:
                    raise RuntimeError("DAG publication identity changed")
                self._dag._complete(self.intent)
        finally:
            # A failed rename or fsync may already have installed the root.
            # Preserve its evidence and leave paired writes fenced for restart.
            self._lock_cm.__exit__(None, None, None)
        return self.node_sha

    def abort(self) -> None:
        """Discard staged temp root and newly created node file, then release dag.lock."""
        if self._finished:
            return
        self._finished = True
        try:
            if self.intent is None:
                self._cleanup_staged()
        finally:
            self._lock_cm.__exit__(None, None, None)


class Publication:
    """One optional staged record owned by a single ledger transaction."""

    def __init__(self, dag: ExecutionDAG | None) -> None:
        self.dag = dag
        self.record: StagedDagRecord | None = None
        self.result: str | None = None
        self.ledger_id: str | None = None

    def stage(
        self,
        *,
        kind: str,
        payload: dict[str, Any],
        parents: tuple[str, ...] = (),
        object_digests: tuple[str, ...] = (),
    ) -> str:
        if self.record is not None or self.dag is None:
            raise RuntimeError("Invalid DAG publication")
        if kind.startswith("run_"):
            (self.result,) = object_digests
        self.record = self.dag.begin_staged_record(
            kind=kind,
            payload=payload,
            parents=parents,
            object_digests=object_digests,
            staged_result=self.result,
            publication_ledger=self.ledger_id,
        )
        return self.record.node_sha


class ExecutionDAG:
    """Append-only content-addressed local SHA-256 execution graph."""

    def __init__(self, root: Path, *, read_only: bool = False) -> None:
        self.read_only = bool(read_only)
        self.root = canonical_workspace_path(root)
        self.nodes_dir = self.root / "nodes"
        self.objects_dir = self.root / "objects"
        self.root_file = self.root / "root.sha256"
        self.lock_file = self.root / "dag.lock"
        self._object_checks: dict[str, tuple[tuple[int, ...], str]] = {}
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
                signature = (*_file_stat_signature(fd), info.st_ctime_ns)
                cached = self._object_checks.get(name)
                if cached and cached[0] == signature:
                    return cached[1]
                digest = hashlib.sha256()
                with os.fdopen(fd, "rb") as stream:
                    opened = True
                    while chunk := stream.read(chunk_size):
                        digest.update(chunk)
                    if (*_file_stat_signature(fd), os.fstat(fd).st_ctime_ns) != signature:
                        raise ValueError("Object changed during verification")
                value = digest.hexdigest()
                self._object_checks[name] = (signature, value)
                return value
            finally:
                if not opened:
                    os.close(fd)
        finally:
            os.close(d_fd)

    def head(self) -> str:
        """Return the current DAG root digest, or EMPTY_ROOT if empty."""
        self.require_settled()
        head = self._head()
        self.require_settled()
        return head

    def record_attempt(self, run_id: str, request_sha256: str) -> None:
        """Retain an unresolved identity even when subsequent SQL work rolls back."""
        if self.read_only:
            raise PermissionError("ExecutionDAG is read-only")
        data = canonical_json_bytes(
            {
                "schema_version": "devharness.run-attempt/1",
                "run_id": run_id,
                "request_sha256": request_sha256,
                "status": "unresolved",
                "clinical_release_allowed": False,
            }
        )
        if not _atomic_link_bytes(
            self.root.parent / f".attempt-{sha256_bytes(data)}", data, mode=0o400
        ):
            raise ValueError("Duplicate run attempt")
        _sync_directory(self.root.parent)

    @property
    def output_workspace(self) -> Path:
        state = self.root.parent
        return state.parent if state.name == ".devharness-daemon" else state

    def _output_file(self, reference: str) -> tuple[int, int, int] | None:
        """Local identity only. A digest cannot distinguish independent equal results."""
        workspace = self.output_workspace
        if not reference or "\x00" in reference:
            return None
        try:
            path = (workspace / reference).resolve()
            if not path.is_relative_to(workspace):
                return None
            info = path.stat()
        except FileNotFoundError:
            return None
        return info.st_dev, info.st_ino, output_birth_ns(path, info) or 0

    def retain_registration(self, run_id: str, registration: dict[str, Any]) -> None:
        """Retain the original output declaration independently of SQL rollback."""
        if self.read_only:
            raise PermissionError("ExecutionDAG is read-only")
        raw = canonical_json_bytes(
            dict(
                schema_version="devharness.staged-artifact/1",
                file_identity=list(self._output_file(registration["relative_path"]) or ()),
                run_id=run_id,
                registration={
                    **registration,
                    "parents": [list(pair) for pair in registration["parents"]],
                },
            )
        )
        if not _atomic_link_bytes(
            self.root.parent / f".output-{sha256_bytes(raw)}", raw, mode=0o400
        ):
            raise ValueError("Duplicate staged artifact")
        _sync_directory(self.root.parent)

    def _verify_output_identity(self, data: dict[str, Any], claimed: set[tuple[int, ...]]) -> None:
        """Check the retained declaration without inferring identity from equal bytes."""
        recorded = data.get("file_identity")
        if not recorded:
            return  # Older declarations still undergo the unpublished alias check.
        path = data["registration"]["relative_path"]
        observed = self._output_file(path)
        destination = self.output_workspace / path
        target = destination.resolve()
        if not target.is_relative_to(self.output_workspace):
            raise PermissionError("Unpublished run output cannot be reused: file replaced")
        if observed is None:
            raise FileNotFoundError("Committed output is missing")
        # A settled output can be restored from its exact bytes at the
        # original path. Never accept another declaration's inode, a link
        # or any replacement during publication or restart.
        if observed != tuple(recorded) and (
            os.path.lexists(self.root / PENDING)
            or possible_output_alias(observed, claimed)
            or target != destination
            or not target.is_file()
            or target.stat().st_nlink != 1
        ):
            raise PermissionError("Unpublished run output cannot be reused: file replaced")
        if (
            target.is_file()
            and self._hash_regular_streaming(target.parent, target.name)
            != data["registration"]["sha256"]
        ):
            raise PermissionError("Unpublished run output cannot be reused: file digest changed")

    def check_unpublished_inputs(
        self,
        references: set[str],
        published: set[tuple[str, str, str]],
        *,
        verify: set[tuple[str, str, str]] | None = None,
    ) -> None:
        files = {key for ref in references if (key := self._output_file(ref)) is not None}
        claimed: set[tuple[int, ...]] = set()
        selected = []
        for path in self.root.parent.glob(".output-*"):
            raw = self._read_regular_bounded(
                path.parent,
                path.name,
                limit=MAX_JSON_BYTES,
                expected_sha256=path.name.removeprefix(".output-"),
            )
            data = parse_strict_json(raw)
            artifact = data["registration"]
            identity = (data["run_id"], artifact["artifact_id"], artifact["relative_path"])
            if verify and data.get("file_identity"):
                claimed.add(tuple(data["file_identity"]))
            if identity in published:
                # An alias of a registered output must not enter through the
                # raw-input route. This includes outputs withdrawn since commit.
                # Equal contents on a separate file are not an alias.
                if not references.intersection(identity[1:]) and (
                    possible_output_alias(tuple(data.get("file_identity") or ()), files)
                    or self._output_file(identity[2]) in files
                ):
                    raise PermissionError(
                        "Unpublished alias of a registered output cannot be reused"
                    )
                if verify and identity in verify:
                    selected.append(data)
                continue
            # Older declarations lack a stored file identity. Always check the
            # retained path as well, including hard links and normalized aliases.
            if (
                references.intersection(identity[1:])
                or possible_output_alias(tuple(data.get("file_identity") or ()), files)
                or self._output_file(identity[2]) in files
            ):
                raise PermissionError("Unpublished run output cannot be reused")
        for declaration in selected:
            self._verify_output_identity(declaration, claimed)

    def retain_outcome(self, receipt: dict[str, Any], data: bytes) -> str:
        """Stage evidence outside the published inventory, including failed outcomes."""
        if self.read_only:
            raise PermissionError("ExecutionDAG is read-only")
        digest = sha256_bytes(data)
        if receipt["result_sha256"] != digest:
            raise ValueError("Result does not match receipt")
        raw = canonical_json_bytes(receipt)
        for name, content in ((f".outcome-{sha256_bytes(raw)}", raw), (f".result-{digest}", data)):
            if not _atomic_link_bytes(self.root.parent / name, content, mode=0o400):
                self._read_regular_bounded(
                    self.root.parent,
                    name,
                    limit=MAX_JSON_BYTES,
                    expected_sha256=sha256_bytes(content),
                )
        _sync_directory(self.root.parent)
        return digest

    def unresolved_attempts(self, published: set[str]) -> list[str]:
        """An attempt resolves only through a verified SQL and DAG publication."""
        pending = []
        for path in self.root.parent.glob(".attempt-*"):
            raw = self._read_regular_bounded(
                path.parent,
                path.name,
                limit=4096,
                expected_sha256=path.name.removeprefix(".attempt-"),
            )
            data = parse_strict_json(raw)
            if (
                data["status"] != "unresolved"
                or data["schema_version"] != "devharness.run-attempt/1"
            ):
                raise ValueError("Invalid attempt record")
            if data["run_id"] not in published:
                pending.append(str(data["run_id"]))
        return sorted(pending)

    def require_settled(self) -> None:
        if os.path.lexists(self.root / PENDING):
            raise RuntimeError("Pending DAG publication requires writable ledger recovery")

    def _head(self) -> str:
        if not os.path.lexists(self.root_file):
            return EMPTY_ROOT
        raw_root = self._read_regular_bounded(self.root, "root.sha256", limit=256)
        value = raw_root.decode("ascii").strip()
        if not DIGEST_RE.fullmatch(value):
            raise ValueError("Corrupt ExecutionDAG root.sha256")
        return value

    def _pending(self) -> PublicationIntent:
        data = self._read_regular_bounded(self.root, PENDING, limit=4096)
        intent = PublicationIntent.model_validate(parse_strict_json(data), strict=True)
        if canonical_json_bytes(intent.model_dump()) != data:
            raise ValueError("Noncanonical DAG publication")
        return intent

    def _check_candidate(self, intent: PublicationIntent, *, preparing: bool = False) -> None:
        node = self._read_node(intent.node)
        if node["previous"] != intent.previous:
            raise ValueError("Divergent DAG predecessor")
        if intent.result is not None:
            if (
                node["objects"] != [intent.result]
                or node["payload"]["result_sha256"] != intent.result
            ):
                raise ValueError("Divergent run result")
            data = self._read_regular_bounded(
                self.root.parent,
                f".result-{intent.result}",
                limit=MAX_JSON_BYTES,
                expected_sha256=intent.result,
            )
            if not preparing:
                self._publish_result(intent.node, intent.result, data)
        self._verify_chain(intent.node, staged=intent.result if preparing else None)

    def _publish_result(self, node: str, digest: str, data: bytes) -> None:
        """Only finish a transfer attributable to this exact committed intent."""
        transfer = self.root.parent / f".transfer-{node}"
        target = self.objects_dir / digest
        if os.path.lexists(transfer):
            # A process died immediately before or after link. Never adopt
            # another inode or remove the only copy of uncommitted evidence.
            self._read_regular_bounded(
                transfer.parent, transfer.name, limit=MAX_JSON_BYTES, expected_sha256=digest
            )
            if not os.path.lexists(target):
                if transfer.lstat().st_nlink != 1:
                    raise ValueError("Unresolved result transfer")
                os.link(transfer, target)
            info = target.lstat()
            if info.st_nlink != 2 or not os.path.samestat(info, transfer.lstat()):
                raise ValueError("Unresolved result transfer")
            # The published name and retained private result both survive.
            transfer.unlink()
            _sync_directory(transfer.parent)
        else:
            _atomic_link_bytes(target, data, transfer=transfer)
        if target.lstat().st_nlink != 1:
            raise ValueError("Unexpected result links")
        _sync_directory(self.objects_dir)

    def _install(self, name: str, node: str) -> None:
        raw = self._read_regular_bounded(self.root, name, limit=256)
        if raw != (node + "\n").encode("ascii"):
            raise ValueError("Divergent staged DAG root")
        fd = os.open(self.root, DIR_FLAGS)
        try:
            os.replace(name, "root.sha256", src_dir_fd=fd, dst_dir_fd=fd)
            os.fsync(fd)
        finally:
            os.close(fd)
        if self._head() != node:
            raise ValueError("DAG installation mismatch")

    def _clear(self) -> None:
        os.unlink(self.root / PENDING)
        _sync_directory(self.root)

    def _complete(self, intent: PublicationIntent) -> None:
        head = self._head()
        if head not in (intent.previous, intent.node):
            raise ValueError("Divergent DAG publication root")
        self._check_candidate(intent)
        if head == intent.previous:
            self._install(intent.temporary, intent.node)
        else:
            _sync_directory(self.root)
        self._clear()

    def reconcile(self, committed: Callable[[PublicationIntent], bool]) -> None:
        """Called only under BEGIN IMMEDIATE, always before yielding the SQL writer."""
        if not os.path.lexists(self.root / PENDING):
            return
        if self.read_only:
            self.require_settled()
            return
        with file_lock(self.lock_file):
            if not os.path.lexists(self.root / PENDING):
                return  # previous writer finished while we waited
            intent = self._pending()
            if committed(intent):
                self._complete(intent)
            else:
                if self._head() != intent.previous:
                    raise ValueError("Uncommitted publication changed the DAG root")
                self._quarantine(intent)

    def _quarantine(self, intent: PublicationIntent) -> None:
        """Retain interrupted bytes outside the DAG. Restart tolerates a prior move."""
        incident = self.root.parent / f".uncommitted-{intent.node}"
        data = canonical_json_bytes(intent.model_dump())
        if not _atomic_link_bytes(incident, data, mode=0o400):
            if self._read_regular_bounded(incident.parent, incident.name, limit=4096) != data:
                raise ValueError("Divergent uncommitted publication")
        if intent.created_node:
            source = self.nodes_dir / f"{intent.node}.json"
            target = incident.with_suffix(".node")
            if os.path.lexists(source):
                # Only the freshly staged successor can have this predecessor.
                self._check_candidate(intent, preparing=True)
                if os.path.lexists(target):
                    raise ValueError("Ambiguous uncommitted node")
                os.rename(source, target)
            if not os.path.lexists(target):
                # The fence may have reached disk before the new node.
                target = self.root.parent / f".candidate-{intent.node}"
            self._read_regular_bounded(
                target.parent, target.name, limit=1_048_576, expected_sha256=intent.node
            )
            _sync_directory(self.nodes_dir)
        _sync_directory(self.root.parent)
        self._unlink_root_entry(intent.temporary)
        self._clear()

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

    def begin_staged_record(
        self,
        *,
        kind: str,
        payload: dict[str, Any],
        parents: tuple[str, ...] = (),
        object_digests: tuple[str, ...] = (),
        staged_result: str | None = None,
        publication_ledger: str | None = None,
    ) -> StagedDagRecord:
        """Stage and fsync a DAG node + temp root under dag.lock prior to atomic commit."""
        if self.read_only:
            raise PermissionError("ExecutionDAG is read-only")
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
                if o != staged_result and not (self.objects_dir / o).exists():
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
            if publication_ledger is not None:
                node["publication_ledger"] = publication_ledger
            raw = canonical_json_bytes(node)
            node_sha = sha256_bytes(raw)
            node_path = self.nodes_dir / f"{node_sha}.json"
            if publication_ledger is None:
                created_node = _atomic_link_bytes(node_path, raw)
                self._write_staged_root(tmp_name, node_sha)
            else:
                # Before a durable intent, no draft belongs in the exportable DAG.
                _atomic_link_bytes(self.root.parent / f".candidate-{node_sha}", raw, mode=0o400)
                _sync_directory(self.root.parent)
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
            draft=raw if publication_ledger is not None else None,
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
        if not self.root.is_dir():
            raise ValueError("Missing execution DAG directory")
        return self._verify_chain(self.head())

    def _verify_chain(self, cur: str, *, staged: str | None = None) -> tuple[bool, int]:
        count = 0
        seen: set[str] = set()
        verified_nodes: set[str] = set()
        verified_objects: set[str] = {staged} if staged else set()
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
        self.require_settled()
        return self._read_node(node_sha)

    def _read_node(self, node_sha: str) -> dict[str, Any]:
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
