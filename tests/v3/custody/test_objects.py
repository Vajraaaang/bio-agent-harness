import hashlib
import os
from io import BytesIO
from pathlib import Path

import pytest

from devharness.custody.v3.codec import Codec, Refusal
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


def test_tree_requires_every_member(tmp_path: Path) -> None:
    from devharness.custody.v3.graph import Graph

    from .test_codec import CONTEXT, PIN

    codec = Codec(CONTEXT, PIN)
    objects = Objects(tmp_path, lambda _: None)

    def put(raw: bytes) -> str:
        key = hashlib.sha256(raw).hexdigest()
        objects.install(Stream(raw), key, len(raw))
        return key

    fmt = codec.make(
        "FormatSchema",
        dict(name="tree", kind="directory", version="1", definition=put(b"spec"), columns=[]),
    )
    member = hashlib.sha256(b"one").hexdigest()
    manifest = codec.make(
        "TreeManifest", dict(files=[dict(relative_name="dir/a", byte_length=3, sha256=member)])
    )
    ref = codec.make(
        "ObjectReference",
        dict(
            content_sha256=put(manifest.raw),
            byte_length=len(manifest.raw),
            media_type="application/json",
            format_schema=fmt.digest,
            tree_manifest=manifest.digest,
        ),
    )

    def verify() -> Graph:
        return Graph(
            codec,
            objects,
            {ref.digest: "ObjectReference"},
            (ref.raw, fmt.raw, manifest.raw),
            lambda _: None,
        )

    with pytest.raises(Refusal, match="REFERENCE_MISSING"):
        verify()
    put(b"one")
    assert len(verify().files) == 3
    with pytest.raises(Refusal, match="WRONG_DOMAIN"):
        Graph(codec, objects, {ref.digest: "Artifact"}, (ref.raw,), lambda _: None)
