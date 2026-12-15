"""A17 timed proof. Start in a fresh absolute directory inside the assigned evidence packet."""

import json
import resource
import sys
import time
from dataclasses import asdict
from hashlib import sha256
from pathlib import Path
from typing import Any

from devharness.runtime.backends.tes import MockProvider, identity
from devharness.runtime.backends.tes.journal import STREAM
from devharness.runtime.resources.budget import Reservations
from devharness.runtime.workflows.template import plus

from ..contracts.make_vectors import uid
from ..contracts.schema import STAMP
from .fixtures import PROFILE, Rig, Single


def emit(**items: Any) -> None:
    print(json.dumps(items, sort_keys=True, allow_nan=False), flush=True)


def extended(path: Path) -> None:
    assert path.is_absolute()
    path.mkdir()
    mock = MockProvider(duration=121)
    lab = Rig(path, mock)
    t = lab.lease()
    emit(
        profile=PROFILE,
        environment=identity().hex(),
        plan=lab.spec.plan,
        attempt=t.attempt,
        fixture=sha256(bytes(1)).hexdigest(),
        tariff="XTS",
        reserved=180,
    )
    ack = lab.batch.submit(t, uid(501))
    provider_id = ack.payload["provider_task_id"]
    assert lab.batch.balance() == (0, 180)
    start = time.monotonic()
    heartbeats = []
    for seconds in [20, 40, 60, 80, 100, 120, 121]:
        time.sleep(max(0, start + seconds - time.monotonic()))
        elapsed = time.monotonic() - start
        lab.policy.now = plus(STAMP, int(elapsed))
        if seconds < 121:
            lab.service.heartbeat(t)
            heartbeats.append(elapsed)
        state = lab.batch.inspect(provider_id).payload["status"]
        emit(elapsed=elapsed, target=seconds, status=state, balance=lab.batch.balance())
        if elapsed < 121:
            assert state == "running"
    assert state == "succeeded"
    assert 121 <= time.monotonic() - start < 180 and len(heartbeats) == 6
    lab.finish(t, provider_id)
    status = lab.service.status(t.task)
    assert status.anchored and not status.reserved and not Reservations(lab.store).active()
    assert status.output == sha256(bytes([1])).hexdigest()
    assert lab.batch.balance() == (121, 0) and mock.transfers == mock.submissions == 1
    assert isinstance(lab.p, Single) and lab.p.measured
    assert lab.p.measured["remote_cost_microunits"] == 0
    records = [json.loads(raw) for _, _, raw in lab.store.domain_history(STREAM)]
    assert records[-1]["action"] == "close"
    (path / "transcript.json").write_text(json.dumps(records, indent=2, allow_nan=False) + "\n")
    retained = lab.store.prefix()
    restarted = Rig(path, mock, retained=retained, now=lab.policy.now)
    assert restarted.batch.balance() == (121, 0)
    assert restarted.service.status(t.task) == status
    stats = resource.getrusage(resource.RUSAGE_SELF)
    emit(
        prefix=asdict(retained),
        winner=status.winner,
        heartbeats=heartbeats,
        measured=lab.p.measured,
        cost=lab.batch.balance(),
        bytes_transferred_externally=0,
        cpu_seconds=stats.ru_utime + stats.ru_stime,
        blocks_read=stats.ru_inblock,
        blocks_written=stats.ru_oublock,
        elapsed=time.monotonic() - start,
        disk_bytes=sum(p.stat().st_size for p in path.rglob("*") if p.is_file()),
    )


if __name__ == "__main__":
    extended(Path(sys.argv[1]))
