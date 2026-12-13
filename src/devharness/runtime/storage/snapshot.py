"""Single-open intake and reusable, verified descriptor pins on T01 private objects."""

import os
import stat
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import BinaryIO

from devharness.custody.fs import FILE_FLAGS
from devharness.custody.v3.codec import digest_key, require
from devharness.custody.v3.objects import Identity, Objects
from devharness.custody.v3.store import Store


def intake(store: Store, path: Path, key: str, size: int, until: str) -> None:
    require(path.is_absolute() and path.resolve(strict=True) == path, "INPUT_MISMATCH")
    with os.fdopen(os.open(path, FILE_FLAGS | os.O_RDONLY), "rb") as source:
        info = os.fstat(source.fileno())
        require(stat.S_ISREG(info.st_mode) and info.st_size == size, "INPUT_MISMATCH")
        store.stage(source, key, size, retain_until=until)


class Snapshots:
    """Only cache stamps within one shared pin. No verification under a WAL writer."""

    def __init__(self, objects: Objects):
        self.objects = objects
        self.stamps: dict[str, Identity] = {}

    def check(self) -> bool:
        return all(self.objects.identity(key) == stamp for key, stamp in self.stamps.items())

    @contextmanager
    def open(self, key: str, size: int) -> Iterator[BinaryIO]:
        objects = self.objects
        digest_key(key)
        if key not in self.stamps:
            self.stamps[key] = objects.verify(key, size)
        stamp = self.stamps[key]
        require(stamp[2] == size and stamp == objects.identity(key), "INPUT_MISMATCH")
        with os.fdopen(os.open(objects.path / key, FILE_FLAGS | os.O_RDONLY), "rb") as file:

            def check() -> None:
                info = os.fstat(file.fileno())
                actual = (
                    info.st_dev,
                    info.st_ino,
                    info.st_size,
                    info.st_mtime_ns,
                    info.st_ctime_ns,
                )
                require(actual == stamp == objects.identity(key), "INPUT_MISMATCH")

            check()
            yield file
            check()
