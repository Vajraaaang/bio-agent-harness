"""A reusable inode is not by itself a unique published output."""

import ctypes
import os
import struct
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest

from devharness.custody import fs


def test_output_origin_survives_rename(tmp_path: Path) -> None:
    first = tmp_path / "first"
    first.write_bytes(b"fixture")
    before = fs.output_birth_ns(first, first.stat())
    renamed = first.rename(tmp_path / "renamed")
    assert fs.output_birth_ns(renamed, renamed.stat()) == before


def test_linux_generation_and_missing_creation_time(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "record"
    path.write_bytes(b"same")
    st = path.stat()
    # Expose the same st_dev and st_ino without Python's optional native field.
    info = os.stat_result(tuple(st))
    gen = 7
    mask = 0x900
    inode = st.st_ino

    def statx(
        fd: int, ref: bytes, flags: int, request: int, buf: ctypes.Array[ctypes.c_char]
    ) -> int:
        assert fd == -100 and ref == os.fsencode(path) and flags == 0x100 and request == 0x900
        struct.pack_into("=I", buf, 0, mask)
        struct.pack_into("=Q", buf, 32, inode)
        struct.pack_into("=II", buf, 136, os.major(st.st_dev), os.minor(st.st_dev))
        struct.pack_into("=qI", buf, 80, 1, gen)
        return 0

    with monkeypatch.context() as m:
        m.setattr(sys, "platform", "linux")
        m.setattr(ctypes, "CDLL", lambda *a, **kw: SimpleNamespace(statx=statx))
        assert fs.output_birth_ns(path, info) == 1_000_000_007
        gen = 8
        assert fs.output_birth_ns(path, info) == 1_000_000_008
        mask = 0x100
        assert fs.output_birth_ns(path, info) is None
        mask = 0x900
        inode = 3 if st.st_ino != 3 else 4
        with pytest.raises(PermissionError, match="changed"):
            fs.output_birth_ns(path, info)
