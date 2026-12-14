import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from devharness.custody.ledger import CustodyLedger
from devharness.custody.legacy_v2.reader import DB, inspect_archive
from devharness.custody.policy import init_workspace_policy
from devharness.custody.v3.codec import Refusal


def fixture(root: Path) -> CustodyLedger:
    root.mkdir(mode=0o700)
    init_workspace_policy(root, "public_only")
    ledger = CustodyLedger(root / DB, workspace_mode="public_only")
    ledger.create_session(session_id="first", title="original", workspace_mode="public_only")
    return ledger


def inventory(root: Path) -> dict[Path, tuple[int, bytes]]:
    return {p: (p.stat().st_mode, p.read_bytes() if p.is_file() else b"") for p in root.rglob("*")}


def test_wal(tmp_path: Path) -> None:
    root = tmp_path / "archive"
    ledger = fixture(root)
    with closing(sqlite3.connect(root / DB)) as conn:
        conn.execute("SELECT * FROM events").fetchall()
        last = ledger.create_session(
            session_id="second", title="tail", workspace_mode="public_only"
        )
        before = inventory(root)
        assert (root / (DB + "-wal")).stat().st_size
        result = inspect_archive(root, tmp_path)
        assert (result.events, result.head) == (2, last["head_sha256"])
        assert inventory(root) == before


def test_private(tmp_path: Path) -> None:
    root = tmp_path / "private"
    root.mkdir(mode=0o700)
    init_workspace_policy(root, "private_offline")
    with pytest.raises(Refusal, match="FORBIDDEN"):
        inspect_archive(root, tmp_path)


def test_aliases_and_layout(tmp_path: Path) -> None:
    source = tmp_path / "old"
    fixture(source)
    with closing(sqlite3.connect(source / DB)) as db:
        db.executescript("""
        ALTER TABLE ledger_meta RENAME TO was_meta;
        CREATE TABLE ledger_meta (
            singleton INTEGER PRIMARY KEY CHECK(singleton = 1),
            schema_version TEXT NOT NULL CHECK(schema_version = 'devharness.ledger/2'),
            ledger_id TEXT NOT NULL UNIQUE,
            clinical_release_allowed INTEGER NOT NULL DEFAULT 0 CHECK(clinical_release_allowed = 0),
            created_at TEXT NOT NULL,
            workspace_mode TEXT CHECK(workspace_mode IN ('public_only', 'private_offline'))
        );
        INSERT INTO ledger_meta SELECT singleton,schema_version,ledger_id,
           clinical_release_allowed,created_at,workspace_mode FROM was_meta;
        DROP TABLE was_meta;
        CREATE TRIGGER ledger_meta_no_update BEFORE UPDATE ON ledger_meta
        BEGIN SELECT RAISE(ABORT, 'append-only ledger'); END;
        CREATE TRIGGER ledger_meta_no_delete BEFORE DELETE ON ledger_meta
        BEGIN SELECT RAISE(ABORT, 'append-only ledger'); END;
        DROP TRIGGER branches_monotonic_status;
        CREATE TRIGGER branches_no_update BEFORE UPDATE ON branches
        BEGIN SELECT RAISE(ABORT, 'append-only ledger'); END;
        """)
    before = inventory(source)
    assert inspect_archive(source, tmp_path).events == 1
    assert inventory(source) == before
    with closing(sqlite3.connect(source / DB)) as db:
        db.execute("DROP TRIGGER branches_no_update")
    with pytest.raises(Refusal):
        inspect_archive(source, tmp_path)


@pytest.mark.parametrize("fault", ["truncated", "checksum", "none"])
def test_detached_wal(tmp_path: Path, fault: str) -> None:
    from shutil import copytree

    root = tmp_path / "live"
    ledger = fixture(root)
    source = tmp_path / "offline"
    with closing(sqlite3.connect(root / DB)) as conn:
        conn.execute("SELECT * FROM events").fetchall()
        ledger.create_session(session_id="other", title="other", workspace_mode="public_only")
        copytree(root, source)
    (source / (DB + "-shm")).unlink()
    wal = source / (DB + "-wal")
    if fault != "none":
        data = wal.read_bytes()
        wal.write_bytes(data[:-1] if fault == "truncated" else data[:-1] + bytes([data[-1] ^ 1]))
        with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
            inspect_archive(source, tmp_path)
    else:
        assert inspect_archive(source, tmp_path).events == 2
    assert not (source / (DB + "-shm")).exists()


def test_directory(tmp_path: Path) -> None:
    from hashlib import sha256

    root = tmp_path / "old"
    ledger = fixture(root)
    folder = root / "store"
    folder.mkdir()
    (folder / "part").write_bytes(b"x")
    digest = sha256(b"devharness.dirtree.v1\0part\0" + sha256(b"x").hexdigest().encode() + b"\0")
    ledger.register_artifact(
        artifact_id="in",
        session_id="first",
        relative_path="store",
        sha256=digest.hexdigest(),
        fmt="zarr",
        measurement_class="raw_integer_counts",
        count_1_verified=True,
        tainted_noncount=False,
        privacy_class="public",
        source_lane="intake",
        metadata={},
    )
    assert inspect_archive(root, tmp_path).events == 2
    (folder / "part").write_bytes(b"y")
    with pytest.raises(Refusal, match="INPUT_MISMATCH"):
        inspect_archive(root, tmp_path)
