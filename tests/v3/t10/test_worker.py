from pathlib import Path
from typing import Any

import pytest

from devharness.custody.v3.codec import Refusal
from devharness.runtime.backends import Host, Profile, Runtime

from ..contracts.make_vectors import uid
from ..t09.fixtures import Lab, Scenario


class Sized(Scenario):
    def add(self, kind_name: str, **fields: Any) -> str:
        if kind_name == "ResourceProfile":
            fields.update(Profile().model_dump())
        if kind_name == "ResourceBudget":
            fields.update(max_memory_bytes=2**31, max_storage_bytes=2**31, max_output_bytes=2**27)
        return super().add(kind_name, **fields)


def test_capacity_before_submission(tmp_path: Path) -> None:
    lab = Lab(tmp_path, scenario=Sized)
    runtime = Runtime(lab.service, lab.spec, Host(memory=1))
    with pytest.raises(Refusal, match="BUDGET_EXCEEDED"):
        runtime.submit(uid(555), 0)
    assert lab.service.revision == 0


def test_real_worker(tmp_path: Path) -> None:
    lab = Lab(tmp_path, scenario=Sized)
    runtime = Runtime(lab.service, lab.spec, Host())
    task = runtime.submit(uid(555), 0).tasks[0]
    lab.service.queue(task)
    ticket = lab.service.lease(task, uid(89))
    result = runtime.execute(ticket)
    assert result.cleaned and result.peak_rss > 0 and result.attempt == ticket.attempt
    assert lab.service.status(task).state == "STAGING"
