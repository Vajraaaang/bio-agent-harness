from pathlib import Path

import pytest

from devharness.custody.v3.codec import Refusal
from devharness.runtime.scheduling.service import Scheduler

from ..contracts.make_vectors import uid
from .fixtures import Lab


def test_lost_reply(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    service: Scheduler = lab.service
    handle = service.submit(uid(555), 0, lab.spec)
    assert handle.accepted and not handle.terminal
    assert service.submit(uid(555), 0, lab.spec) == handle
    with pytest.raises(Refusal, match="KEY_CONFLICT"):
        service.submit(uid(555), 0, lab.spec.model_copy(update={"human": (uid(10),)}))
    assert service.status(handle.tasks[0]).state == "WAITING"


def test_three_steps(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    service = lab.service
    h = service.submit(uid(555), 0, lab.spec)
    for i, task in enumerate(h.tasks):
        t = lab.start(task)
        req = lab.request(t, i)
        assert service.publish(t, req, i + 1) == req.commit
        assert service.status(task).state == "SUCCEEDED"
        lab.anchor(req, i)
        assert service.status(task).anchored
    assert lab.store.prefix().sequence == 6
    resumed = Lab(tmp_path, retained=lab.store.prefix())
    assert all(resumed.service.status(k).anchored for k in h.tasks)


def test_concurrent_admission(tmp_path: Path) -> None:
    from concurrent.futures import ThreadPoolExecutor

    lab = Lab(tmp_path)
    other = Lab(tmp_path, retained=lab.store.prefix())
    with ThreadPoolExecutor(max_workers=2) as pool:
        requests = [pool.submit(x.service.submit, uid(555), 0, x.spec) for x in (lab, other)]
        assert requests[0].result() == requests[1].result()
    assert lab.service.revision == 1
    lab.active = False
    with pytest.raises(Refusal, match="REVOKED"):
        lab.service.submit(uid(555), 0, lab.spec)


def test_authority_exclusion(tmp_path: Path) -> None:
    from ..custody.fixtures import ACTOR

    lab = Lab(tmp_path)
    s = lab.service
    task = s.submit(uid(555), 0, lab.spec).tasks[0]
    lab.store.domain_compare_exchange(ACTOR, "authority", 0, b"{}")
    with pytest.raises(Refusal, match="WITNESS_UNCERTAIN"):
        s.queue(task)
    assert not s.status(task).reserved
