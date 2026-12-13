import json
import sqlite3
import subprocess
import sys
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path

import pytest

from devharness.custody.v3.codec import Refusal
from devharness.runtime.recovery.restart import recover
from devharness.runtime.scheduling.model import Job
from devharness.runtime.workflows.template import plus

from ..contracts.make_vectors import uid
from ..contracts.schema import STAMP
from ..custody.fixtures import ACTOR
from ..custody.test_recovery import evidence
from ..t02.test_paths import key
from .fixtures import Lab

FAULTS = [
    *(
        f"{phase}.{side}_domain_commit"
        for phase in ("admit", "queue", "lease", "dispatch", "stage")
        for side in ("before", "after")
    ),
    *(
        f"stage.{side}_{op}"
        for op in (
            "hold_commit",
            "stage",
            "data_sync",
            "stage_sync",
            "install",
            "object_sync",
            "cleanup_sync",
        )
        for side in ("before", "after")
    ),
    *(
        f"{phase}.{side}_{op}"
        for phase in ("publish", "anchor")
        for op in (phase + "_commit", "projection", "view_replace")
        for side in ("before", "after")
    ),
]


def result(lab: Lab, task: str) -> bytes:
    with sqlite3.connect(lab.store.database) as db:
        assert db.execute("select count(*) from winners").fetchone() == (1,)
        assert db.execute("select count(*) from results").fetchone() == (1,)
        assert db.execute("select count(*) from outbox where receipt is null").fetchone() == (0,)
        assert db.execute("select state from tasks where task=?", (task,)).fetchone() == (
            "SUCCEEDED",
        )
        raw = db.execute("select raw from envelopes join outputs on digest=object").fetchone()[0]
        sha: str = json.loads(raw)["payload"]["content_sha256"]
        data = (lab.root / "objects" / sha).read_bytes()
        assert sha256(data).hexdigest() == sha
        return data


@pytest.fixture(scope="module")
def reference(tmp_path_factory: pytest.TempPathFactory) -> bytes:
    lab = Lab(tmp_path_factory.mktemp("reference"))
    task = lab.service.submit(uid(555), 0, lab.spec).tasks[0]
    ticket = lab.start(task)
    req = lab.request(ticket, 0)
    lab.service.publish(ticket, req, 1)
    lab.anchor(req, 0)
    data = result(lab, task)
    assert data == b"\1"
    return data


@pytest.mark.parametrize("fault", FAULTS)
def test_process_loss(tmp_path: Path, reference: bytes, fault: str) -> None:
    floor = Lab(tmp_path).store.prefix()
    (tmp_path / "floor").write_text(json.dumps(asdict(floor)))
    child = subprocess.run(
        [sys.executable, "-m", "tests.v3.t09.crash", str(tmp_path), fault], check=False, timeout=60
    )
    assert child.returncode == 73
    lab = Lab(tmp_path, retained=floor)
    s = lab.service = recover(lab.c, lab, 1)
    task = s.submit(uid(555), 0, lab.spec).tasks[0]
    j = s.status(task)
    interrupted = j.state == "NEEDS_RECONCILIATION"
    if interrupted:
        assert j.attempt and j.reserved
        s.settle(task, j.attempt.id, "transient", key("transient"))
        lab.policy.now = plus(STAMP, 1)
    if not j.winner:
        if j.state != "READY":
            s.queue(task)
        ticket = s.lease(task, uid(89))
        assert s.dispatch(ticket) == (b"\0",)
        s.stage(ticket, b"\1")
        s.publish(ticket, lab.request(ticket, 0), 1)
    pending = lab.store.pending_anchor()
    if pending:
        receipt, public = evidence(pending.digest, lab.policy)
        lab.store.anchor(ACTOR, receipt, public, uid(600))
    assert s.status(task).anchored and result(lab, task) == reference
    attempts = {
        e.item.attempt.id for e in s.history(task) if isinstance(e.item, Job) and e.item.attempt
    }
    assert len(attempts) == 1 + int(interrupted)
    assert (
        json.loads((lab.root / "view.json").read_bytes())["execution"]
        == lab.store.prefix().execution
    )


def test_virtual_wait(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    spec = lab.spec.model_copy(update={"human": (uid(10),)})
    task = lab.service.submit(uid(555), 0, spec).tasks[0]
    assert lab.service.queue(task).state == "WAITING_APPROVAL"
    lab = Lab(tmp_path, retained=lab.store.prefix(), now=plus(STAMP, 72 * 3600))
    s = lab.service = recover(lab.c, lab, 1)
    assert not s.status(task).reserved and not s.status(task).attempt
    with pytest.raises(Refusal, match="INVALID_TRANSITION"):
        s.lease(task, uid(89))
    with pytest.raises(Refusal, match="EVIDENCE_REQUIRED"):
        s.approve(task, key("wrong"))
    s.approve(task, key("decision"))
    assert s.status(task).state == "WAITING"
    t = lab.start(task)
    s.publish(t, lab.request(t, 0), 1)
    assert s.status(task).state == "SUCCEEDED"
