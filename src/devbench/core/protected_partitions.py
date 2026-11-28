"""Local partition custody. Only the trusted coordinator opens vault objects."""

import fcntl
import os
import re
import tempfile
from contextlib import contextmanager
from hashlib import sha256
from pathlib import Path

from rna_kernels.canonical import canonical_json

from ._files import read_bounded_json
from .input_files import _open_file, _signature
from .population_data import bound_query_file

# Historical single-object import limit, retained for arbitrary caller bytes.
_LEGACY_OBJECT_LIMIT = 16_000_000
_CHUNK_BYTES = 1024**2
_SHA = re.compile(r"[a-f0-9]{64}")


def _path(value):
    path = Path(value)
    if (
        not path.is_absolute()
        or path != path.resolve()
        or any(parent.is_symlink() for parent in (path, *path.parents))
    ):
        raise ValueError("Canonical absolute paths without symlinks are required")
    if any(character in str(path) for character in (",", "\n", "\r")):
        raise ValueError("Invalid protected storage path")
    return path


def digest(value):
    return sha256(canonical_json(value)).hexdigest()


class PartitionVault:
    def __init__(self, root, *, max_bytes: int = _LEGACY_OBJECT_LIMIT):
        if type(max_bytes) is not int or max_bytes < 1:
            raise ValueError("Partition vault requires a positive byte bound")
        self.max_bytes = max_bytes
        self.root = _path(root)
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        if self.root.stat().st_mode & 0o077:
            raise PermissionError("Partition vault must be private")

    def put(self, raw):
        if type(raw) is not bytes or len(raw) > self.max_bytes:
            raise ValueError("Partition object exceeds its byte bound")
        identity = sha256(raw).hexdigest()
        with tempfile.NamedTemporaryFile(dir=self.root) as pending:
            pending.write(raw)
            self._publish(pending, identity)
        with self.open(identity):
            pass
        return identity

    def put_file(self, source, *, expected_sha256=None):
        """Copy and bind a stable, singly linked staged file under the byte bound."""
        source = _path(source)
        root = source.parent.stat()
        digest = sha256()
        total = 0
        with tempfile.NamedTemporaryFile(dir=self.root) as pending:
            with _open_file(
                source.parent, (source.name,), (root.st_dev, root.st_ino)
            ) as fd:
                before = os.fstat(fd)
                if before.st_nlink != 1:
                    raise ValueError(
                        "Partition staging source requires exactly one link"
                    )
                if before.st_size > self.max_bytes:
                    raise ValueError("Partition object exceeds its byte bound")
                while block := os.read(
                    fd, min(1024 * 1024, self.max_bytes - total + 1)
                ):
                    total += len(block)
                    if total > self.max_bytes:
                        raise ValueError("Partition object exceeds its byte bound")
                    digest.update(block)
                    pending.write(block)
                after = os.fstat(fd)
                current = source.stat(follow_symlinks=False)
                if (
                    total != before.st_size
                    or after.st_nlink != 1
                    or current.st_nlink != 1
                    or _signature(before) != _signature(after)
                    or _signature(after) != _signature(current)
                ):
                    raise ValueError("Partition staging source changed during copy")
            identity = digest.hexdigest()
            if expected_sha256 is not None and identity != expected_sha256:
                raise ValueError("Partition staging differs from the frozen digest")

            self._publish(pending, identity)
        with self.open(identity):
            pass
        return identity

    def put_partition_stream(self, stream):
        """Seal coordinator-generated partition bytes and their ordered chunk root."""
        with tempfile.NamedTemporaryFile(dir=self.root) as pending:
            manifest = _chunk_manifest(stream, pending)
            identity = manifest["content_sha256"]
            self._publish(pending, identity)
        with tempfile.NamedTemporaryFile(dir=self.root) as pending:
            pending.write(canonical_json(manifest))
            self._publish(pending, identity + ".chunks")
        with self.open(identity):
            pass
        return identity

    def _publish(self, pending, identity):
        destination = _path(self.root / identity)
        pending.flush()
        os.fchmod(pending.fileno(), 0o400)
        os.fsync(pending.fileno())
        directory = os.open(self.root, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            # A competing publisher must wait until the winning temporary link
            # disappears, since unlink updates the retained inode's ctime.
            fcntl.flock(directory, fcntl.LOCK_EX)
            try:
                os.link(
                    Path(pending.name).name,
                    destination.name,
                    src_dir_fd=directory,
                    dst_dir_fd=directory,
                    follow_symlinks=False,
                )
            except FileExistsError:
                pass
            pending.close()
            os.fsync(directory)
        finally:
            os.close(directory)

    @contextmanager
    def open(self, identity):
        if type(identity) is not str or _SHA.fullmatch(identity) is None:
            raise ValueError("Partition objects require an exact content digest")
        manifest_path = _path(self.root / (identity + ".chunks"))
        maximum = self.max_bytes
        manifest = None
        if manifest_path.exists():
            manifest = read_bounded_json(manifest_path, 1024)
            if (
                type(manifest) is not dict
                or manifest.get("content_sha256") != identity
                or type(manifest.get("size_bytes")) is not int
                or manifest["size_bytes"] < 1
            ):
                raise ValueError("Invalid partition chunk manifest")
            maximum = manifest["size_bytes"]
        with bound_query_file(_path(self.root / identity), identity, maximum) as stream:
            if manifest is not None:
                if _chunk_manifest(stream) != manifest:
                    raise ValueError(
                        "Partition chunk manifest differs from sealed bytes"
                    )
                stream.seek(0)
            yield stream


def _chunk_manifest(stream, sink=None):
    # Hash each fixed-size leaf. Its order and the exact byte length are bound
    # by the manifest; retain the flat digest for older evaluator envelopes.
    content, leaves, size = sha256(), sha256(), 0
    while block := stream.read(_CHUNK_BYTES):
        content.update(block)
        leaves.update(sha256(block).digest())
        size += len(block)
        if sink is not None:
            sink.write(block)
    return {
        "format": "devbench.partition-chunks/1",
        "size_bytes": size,
        "chunk_bytes": _CHUNK_BYTES,
        "chunks_sha256": leaves.hexdigest(),
        "content_sha256": content.hexdigest(),
    }
