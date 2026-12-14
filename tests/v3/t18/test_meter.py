"""T18 retains the 512 MiB limit regardless of other work in the coordinator."""

import json
from pathlib import Path
from tempfile import TemporaryDirectory

import pytest

from devharness.custody.v3.codec import Refusal
from devharness.runtime.backends import supervisor
from devharness.runtime.backends.tes import MockProvider
from devharness.runtime.backends.tes.journal import STREAM
from devharness.runtime.resources.budget import Reservations

from ..contracts.make_vectors import uid
from .fixtures import MIB, Rig


def test_reproduction_charges_reaped_worker_only(tmp_path: Path) -> None:
    lab = Rig(tmp_path, MockProvider())
    t = lab.lease()
    provider_id = lab.batch.submit(t, uid(501)).payload["provider_task_id"]
    lab.finish(t, provider_id)
    item = Reservations(lab.store).history()[t.attempt]
    assert item.hold.profile.memory_bytes == 512 * MIB
    assert item.usage and item.usage.group and item.usage.cleaned
    assert 0 < item.usage.peak_rss <= 512 * MIB
    assert not supervisor.alive(item.usage.group)
    assert item.usage.scratch and not (lab.root / item.usage.scratch).exists()


def test_reproduction_quota_breach(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    lab = Rig(tmp_path, MockProvider())
    t = lab.lease()
    provider_id = lab.batch.submit(t, uid(501)).payload["provider_task_id"]

    def peak(group: int, root: Path, meter: supervisor.Meter) -> None:
        meter.peak = 512 * MIB + 1

    monkeypatch.setattr(supervisor, "sample", peak)
    with pytest.raises(Refusal, match="BUDGET_EXCEEDED"):
        lab.batch.retrieve_outputs(provider_id, t)
    assert lab.service.status(t.task).state == "NEEDS_RECONCILIATION"
    assert not lab.store.winner(t.task, 1)
    last = json.loads(lab.store.domain_read(STREAM)[1] or b"{}")
    assert last["local"]["error"] == "BUDGET_EXCEEDED" and last["local"]["cleaned"]
    lab.batch.verify_cleanup(provider_id)
    assert lab.batch.balance() == (1, 0)


def test_no_release_with_unverified_local_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    lab = Rig(tmp_path, MockProvider())
    t = lab.lease()
    provider_id = lab.batch.submit(t, uid(501)).payload["provider_task_id"]
    retained: list[TemporaryDirectory[str]] = []

    def fail(scratch: TemporaryDirectory[str]) -> None:
        retained.append(scratch)
        raise OSError("simulated unresolved cleanup")

    with monkeypatch.context() as patch:
        patch.setattr(TemporaryDirectory, "cleanup", fail)
        with pytest.raises(Refusal, match="TERMINATION_UNVERIFIED"):
            lab.batch.retrieve_outputs(provider_id, t)
    with pytest.raises(Refusal, match="TERMINATION_UNVERIFIED"):
        lab.batch.verify_cleanup(provider_id)
    assert lab.batch.balance() == (0, 180) and Reservations(lab.store).active()
    assert not lab.store.winner(t.task, 1)
    for directory in retained:
        directory.cleanup()


def test_missing_worker_receipt_keeps_reservation_after_takeover(tmp_path: Path) -> None:
    class Interrupted(Exception):
        pass

    enabled = False
    count = 0

    def stop(point: str) -> None:
        nonlocal count
        if enabled and point == "before_domain_commit":
            count += 1
            if count == 3:
                raise Interrupted

    mock = MockProvider()
    lab = Rig(tmp_path, mock, hook=stop)
    t = lab.lease()
    identity = lab.batch.submit(t, uid(501)).payload["provider_task_id"]
    enabled = True
    with pytest.raises(Interrupted):
        lab.batch.retrieve_outputs(identity, t)
    enabled = False
    assert json.loads(lab.store.domain_read(STREAM)[1] or b"{}")["action"] == "verify"
    recovered = Rig(tmp_path, mock, retained=lab.store.prefix(), takeover=True)
    with pytest.raises(Refusal, match="TERMINATION_UNVERIFIED"):
        recovered.batch.verify_cleanup(identity)
    assert recovered.batch.balance() == (0, 180) and Reservations(recovered.store).active()
    assert not recovered.store.winner(t.task, 1)
