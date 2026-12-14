"""A15 disposable child. No finalizers, exception recovery or shared in-memory scheduler."""

import json
import os
import sys
from pathlib import Path

from devharness.custody.v3.ledger import Prefix
from devharness.runtime.publication.fixture import run

from ..contracts.make_vectors import uid
from .fixtures import Lab


def execute(path: Path, fault: str) -> None:
    phase = "attach"

    def hook(point: str) -> None:
        if f"{phase}.{point}" == fault:
            os._exit(73)

    lab = Lab(path, retained=Prefix(**json.loads((path / "floor").read_bytes())), hook=hook)
    s = lab.service
    phase = "admit"
    task = s.submit(uid(555), 0, lab.spec).tasks[0]
    phase = "queue"
    s.queue(task)
    phase = "lease"
    ticket = s.lease(task, uid(89))
    phase = "dispatch"
    data = s.dispatch(ticket)
    phase = "stage"
    s.stage(ticket, run(data))
    phase = "publish"
    request = lab.request(ticket, 0)
    s.publish(ticket, request, 1)
    phase = "anchor"
    lab.anchor(request, 0)
    raise AssertionError(fault)


if __name__ == "__main__":
    execute(Path(sys.argv[1]), sys.argv[2])
