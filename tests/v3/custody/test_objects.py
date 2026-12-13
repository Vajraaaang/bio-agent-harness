import hashlib
import os
from io import BytesIO
from pathlib import Path

import pytest

from devharness.custody.v3.codec import Refusal
from devharness.custody.v3.objects import CHUNK, Objects, tree_names


class Stream(BytesIO):
    def read(self, size: int | None = -1) -> bytes:
        assert size is not None and 0 < size <= CHUNK
        return super().read(size)


@pytest.mark.parametrize(
    "names",
    [
        [""],
        ["/a"],
        ["."],
        [".."],
        ["a/./b"],
        ["a/../file"],
        ["x//b"],
        ["x\x00"],
        ["a\\b"],
        ["C:bad"],
        ["a", "a"],
        ["b", "a"],
        ["e\u0301", "é"],
        ["a", "a/b"],
        ["a", "A/b"],
        ["dir/"],
    ],
)
def test_unsafe_tree(names: list[str]) -> None:
    with pytest.raises(Refusal, match="INVALID_SCHEMA"):
        tree_names(names)


def test_stream_and_bounds(tmp_path: Path) -> None:
    tree_names(["a/x", "a/y", "b"])
    vault = Objects(tmp_path, lambda _: None)
    data = b"abc" * CHUNK
    key = hashlib.sha256(data).hexdigest()
    for payload in (data[:-1], data + b"x", data[::-1]):
        with pytest.raises(Refusal, match="INPUT_MISMATCH"):
            vault.install(Stream(payload), key, len(data))
    assert not (tmp_path / "objects" / key).exists()
    for _ in range(2):
        vault.install(Stream(data), key, len(data))
    before = vault.verify(key, len(data))
    path = tmp_path / "objects" / key
    assert path.stat().st_mode & 0o777 == 0o400
    assert before == vault.identity(key)
    os.link(path, tmp_path / "alias")
    with pytest.raises(PermissionError):
        vault.verify(key, len(data))
    path.unlink()
    path.symlink_to(tmp_path / "alias")
    with pytest.raises((PermissionError, OSError)):
        vault.install(Stream(data), key, len(data))
    assert (tmp_path / "alias").read_bytes() == data
