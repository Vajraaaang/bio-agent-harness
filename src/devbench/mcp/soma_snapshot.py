"""Immutable, descriptor-bound SOMA snapshots and control-plane RSS checks."""

from __future__ import annotations

import ctypes
import errno
import os
import resource
import stat
import sys
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory

from devbench.core.input_files import _directory, _signature
from devbench.engine.workflow_operations import OperationBlocked

_UNSUPPORTED = {errno.ENOTSUP, errno.ENOTTY, errno.EXDEV, errno.ENOSYS}
_COPY_LIMIT = 256 << 20


def control_rss():
    peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
    if sys.platform != "darwin":
        peak *= 1024
    if peak > 2 << 30:
        raise OperationBlocked("resource_quota_exceeded")
    return peak


@contextmanager
def _fd(descriptor):
    try:
        yield descriptor
    finally:
        os.close(descriptor)


def _clone(source, destination, name):
    """Every source is already open through no-follow directory descriptors."""
    if sys.platform == "darwin":
        libc = ctypes.CDLL(None, use_errno=True)
        if libc.fclonefileat(source, destination, os.fsencode(name), 0) == 0:
            return True
        error = ctypes.get_errno()
        if error not in _UNSUPPORTED:
            raise OSError(error, os.strerror(error))
    if sys.platform.startswith("linux"):
        import fcntl

        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        with _fd(os.open(name, flags, 0o600, dir_fd=destination)) as dst:
            try:
                fcntl.ioctl(dst, 0x40049409, source)  # FICLONE
            except OSError as exc:
                if exc.errno not in _UNSUPPORTED:
                    raise
            else:
                return True
        os.unlink(name, dir_fd=destination)
    return False


def _data_file(source, destination, name, budget):
    info = os.fstat(source)
    if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
        raise OperationBlocked("input_scope_violation")
    if not _clone(source, destination, name):
        if info.st_size > budget["copy_bytes"]:
            raise OperationBlocked("soma_snapshot_volume_required")
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
        with os.fdopen(os.open(name, flags, 0o600, dir_fd=destination), "wb") as out:
            while block := os.read(source, 1 << 20):
                budget["copy_bytes"] -= len(block)
                if budget["copy_bytes"] < 0:
                    raise OperationBlocked("resource_quota_exceeded")
                out.write(block)
    if _signature(os.fstat(source)) != _signature(info):
        raise OperationBlocked("plan_identity_mismatch")


def _tree(source, destination, budget, depth=0):
    before = _signature(os.fstat(source))
    if depth > 32:
        raise OperationBlocked("resource_quota_exceeded")
    with os.scandir(source) as members:
        for entry in members:
            budget["entries"] -= 1
            if budget["entries"] < 0:
                raise OperationBlocked("resource_quota_exceeded")
            info = os.stat(entry.name, dir_fd=source, follow_symlinks=False)
            flags = os.O_RDONLY | os.O_NONBLOCK | os.O_NOFOLLOW
            is_dir = stat.S_ISDIR(info.st_mode)
            if not is_dir and not stat.S_ISREG(info.st_mode):
                raise OperationBlocked("input_scope_violation")
            with _fd(
                os.open(
                    entry.name, flags | (os.O_DIRECTORY if is_dir else 0), dir_fd=source
                )
            ) as child:
                if _signature(os.fstat(child)) != _signature(info):
                    raise OperationBlocked("plan_identity_mismatch")
                if is_dir:
                    os.mkdir(entry.name, 0o700, dir_fd=destination)
                    with _fd(
                        os.open(entry.name, flags | os.O_DIRECTORY, dir_fd=destination)
                    ) as dst:
                        _tree(child, dst, budget, depth + 1)
                else:
                    _data_file(child, destination, entry.name, budget)
    if _signature(os.fstat(source)) != before:
        raise OperationBlocked("plan_identity_mismatch")


def freeze_local_experiment(source: Path, target: Path, size: int):
    """Freeze the experiment for dispatch-time verification of its Merkle root."""
    control_rss()
    if not source.is_absolute() or ".." in source.parts or os.path.lexists(target):
        raise OperationBlocked("input_scope_violation")
    budget = {
        "entries": 200000,
        "copy_bytes": min(size, _COPY_LIMIT) if size <= _COPY_LIMIT else 0,
    }
    with _fd(_directory(source)) as src, TemporaryDirectory(dir=target.parent) as temp:
        candidate = Path(temp) / "snapshot"
        candidate.mkdir(mode=0o700)
        with _fd(_directory(candidate)) as dst:
            _tree(src, dst, budget)
        candidate.rename(target)
