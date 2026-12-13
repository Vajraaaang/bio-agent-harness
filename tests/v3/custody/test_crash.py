"""A15 storage only. The runner has no scheduler, human wait or scientific operation."""

import json
import sqlite3
import subprocess
import sys
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

import pytest

from devharness.custody.v3.store import Store

from ..contracts.codec import canonical, digest
from ..contracts.pipeline import check_graph
from .crash_worker import run
from .fixtures import ACTOR, CODEC, TOKEN, Double, binding, build

VIEWS = [
    "before_projection",
    "before_view_sync",
    "after_view_sync",
    "before_view_replace",
    "after_view_replace",
    "before_view_dir_sync",
    "after_view_dir_sync",
    "after_view_cleanup_sync",
    "after_projection",
]
POINTS = [
    "before_hold_commit",
    "after_hold_commit",
    "before_stage",
    "after_stage",
    "before_data_sync",
    "after_data_sync",
    "before_stage_sync",
    "after_stage_sync",
    "before_install",
    "after_install",
    "before_object_sync",
    "after_object_sync",
    "before_cleanup_sync",
    "after_cleanup_sync",
    "verified",
    "locked_publish",
    "before_publish_commit",
    "after_publish_commit",
    *VIEWS,
    "anchor.before_response",
    "anchor.verified_anchor",
    "anchor.locked_anchor",
    "anchor.before_anchor_commit",
    "anchor.after_anchor_commit",
    *["anchor." + p for p in VIEWS],
]


def prepare(root: Path) -> None:
    store = Store.create(root, CODEC, Double())
    store.bind(ACTOR, binding(build()))
    (root / "retained").write_bytes(canonical(asdict(store.prefix())))


def inspect_store(root: Path, *, complete: bool) -> bytes:
    """Walk bytes using T00's separate oracle. Never ask the writer if it succeeded."""
    with sqlite3.connect((root / "authority.sqlite").as_uri() + "?mode=ro", uri=True) as db:
        db.execute("BEGIN")
        counts = [
            db.execute(f"SELECT count(*) FROM {name}").fetchone()[0]
            for name in ("winners", "outbox", "results", "outputs", "receipts", "dependencies")
        ]
        assert counts in ([0] * len(counts), [1] * len(counts))
        assert db.execute("SELECT count(*) FROM attempts").fetchone() == (1,)
        n = db.execute("SELECT count(*) FROM anchors").fetchone()[0]
        assert n <= counts[0]
        assert db.execute("SELECT count(*) FROM events").fetchone() == (counts[0] + n,)
        if not complete:
            return b""
        assert counts[0] == 1 and n == 1
        records = {}
        for key, raw in db.execute("SELECT digest,raw FROM envelopes"):
            obj = json.loads(raw)
            assert raw == canonical(obj)
            assert digest(obj["schema_version"].split(":")[-2], obj) == key
            records[key] = obj
        content = {p.name: p.read_bytes() for p in (root / "objects").iterdir()}
        assert sha256(TOKEN).hexdigest() not in content
        check_graph(records, content | {sha256(TOKEN).hexdigest(): TOKEN})
        view = json.loads((root / "view.json").read_bytes())
        last = view["event"]
        for seq in (2, 1):
            event = records[last]["payload"]
            assert event["domain_sequence"] == seq
            last = event["previous_event_sha256"]
        assert records[last]["payload"] == {"kind": "events"}
        node = records[view["execution"]]["payload"]
        assert records[node["previous"]]["payload"] == {"kind": "execution"}
        assert node["parents"] == []
        assert db.execute("SELECT publication,status FROM winners").fetchone() == (
            node["publication"],
            "ANCHORED",
        )
        receipt = records[view["witness"]]["payload"]
        request = records[receipt["append_digest"]]["payload"]
        assert request["execution_root_digest"] == view["execution"]
        assert (
            request["event_history_digest"]
            == records[view["event"]]["payload"]["previous_event_sha256"]
        )
        chain = json.loads((root / "retained").read_bytes())
        head = chain["journal"]
        for previous, entry, key in db.execute(
            "SELECT previous,body,digest FROM history WHERE position>1 ORDER BY position"
        ):
            assert previous == head
            head = sha256(b"devharness.storage.entry/1\0" + bytes.fromhex(head) + entry).hexdigest()
            assert key == head
        assert view["journal"] == head
        return canonical(view)


@pytest.fixture(scope="module")
def reference(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    root = tmp_path_factory.mktemp("reference") / "authority"
    prepare(root)
    run(root, "")
    return inspect_store(root, complete=True)


@pytest.mark.parametrize("point", POINTS)
def test_interruption(point: str, tmp_path: Path, reference: bytes) -> None:
    root = tmp_path / "domain"
    prepare(root)
    command = [sys.executable, "-m", "tests.v3.custody.crash_worker", str(root)]
    assert subprocess.run([*command, point], check=False).returncode == 87
    inspect_store(root, complete=False)
    subprocess.run([*command, ""], check=True)
    assert inspect_store(root, complete=True) == reference
