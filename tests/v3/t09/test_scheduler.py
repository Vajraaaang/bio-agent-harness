from pathlib import Path
import pytest
from devharness.custody.v3.codec import Refusal
from devharness.runtime.scheduling.service import Scheduler
from ..contracts.make_vectors import uid
from .fixtures import Lab

def test_lost_reply(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    service: Scheduler = lab.service
    handle = service.submit(uid(555),0,lab.spec)
    assert handle.accepted and not handle.terminal
    assert service.submit(uid(555),0,lab.spec)==handle
    with pytest.raises(Refusal, match="KEY_CONFLICT"):
        service.submit(uid(555),0,lab.spec.model_copy(update={"human":(uid(10),)}))
    assert service.status(handle.tasks[0]).state=="WAITING"
