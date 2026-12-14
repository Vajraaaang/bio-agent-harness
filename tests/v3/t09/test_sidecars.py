"""A19. Exercise a macOS lstat result from a just-unlinked SQLite sidecar."""

import os
import stat
from pathlib import Path

import pytest

from ..contracts.make_vectors import uid
from .fixtures import Lab


@pytest.mark.parametrize("suffix", ["-shm", "-wal", "-journal"])
def test_disappearing_sidecar(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, suffix: str) -> None:
    lab = Lab(tmp_path)
    sidecar = Path(str(lab.store.database) + suffix)
    assert not sidecar.exists()
    with sidecar.open("xb") as fd:
        sidecar.chmod(0o600)
        sidecar.unlink()
        gone = os.fstat(fd.fileno())
        assert gone.st_nlink == 0
        real = Path.lstat
        samples = 0

        def sample(path: Path) -> os.stat_result:
            nonlocal samples
            if path == sidecar:
                samples += 1
                if samples == 1:
                    return gone
            return real(path)

        monkeypatch.setattr(Path, "lstat", sample)
        h = lab.service.submit(uid(555), 0, lab.spec)
        assert h == lab.service.submit(uid(555), 0, lab.spec)
        assert samples >= 2 and lab.service.revision == 1


@pytest.mark.parametrize(
    "case", ["persistent", "links", "mode", "owner", "type", "replacement", "database"]
)
def test_sidecar_anomalies(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str) -> None:
    lab = Lab(tmp_path)
    database = lab.store.database
    target = database if case == "database" else Path(str(database) + "-shm")
    real = Path.lstat
    samples = 0

    def sample(path: Path) -> os.stat_result:
        nonlocal samples
        if path != target:
            return real(path)
        samples += 1
        fields = list(real(database))
        fields[stat.ST_NLINK] = 2 if case == "links" else 0
        if case == "owner":
            fields[stat.ST_UID] += 1
        if case == "mode":
            fields[stat.ST_MODE] = stat.S_IFREG | 0o644
        if case == "type":
            fields[stat.ST_MODE] = stat.S_IFLNK | 0o600
        if case == "replacement" and samples > 1:
            fields[stat.ST_NLINK] = 1
            fields[stat.ST_MODE] = stat.S_IFREG | 0o666
        return os.stat_result(fields)

    monkeypatch.setattr(Path, "lstat", sample)
    with pytest.raises(PermissionError):
        lab.store.prefix()
    assert samples == (2 if case in {"persistent", "replacement"} else 1)
