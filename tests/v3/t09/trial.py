"""Offline A15 virtual-clock exercise. Separate from the real deployment soak."""

import json
import sqlite3
import sys
from hashlib import sha256
from pathlib import Path
from typing import Any

from devharness.custody.v3.codec import canonical
from devharness.runtime.recovery.restart import recover
from devharness.runtime.workflows.template import plus

from ..contracts.make_vectors import uid
from ..contracts.schema import STAMP
from ..t02.test_paths import key
from .fixtures import Lab, Scenario


class Hundred(Scenario):
    def __init__(self, steps: list[dict[str, Any]]) -> None:
        super().__init__([dict(operation="inspect", source="x", output="x") for _ in range(100)])

    def add(self, kind_name: str, **fields: Any) -> str:
        if kind_name == "ResourceBudget":
            fields.update(max_output_bytes=200, max_storage_bytes=1000)
        if kind_name == "ResourceProfile":
            # Override the base profile via the fixture policy.
            fields.update(wall_seconds=12)
        if kind_name == "InputBinding" and fields["predecessor_step"] in [
            uid(i) for i in range(10, 19)
        ]:
            fields.update(
                source="root_artifact",
                artifact_digest=self.root,
                predecessor_step=None,
                predecessor_port=None,
            )
        elif kind_name == "InputBinding" and fields["predecessor_step"]:
            fields.update(predecessor_step=uid(int(fields["predecessor_step"][-4:]) - 9))
        if kind_name == "StepTemplate":
            n = int(fields["id"][-4:]) - 10
            fields.update(dependencies=[uid(n)] if n >= 10 else [])
        if kind_name == "Artifact" and fields["producer_publication"]:
            fields.update(
                object=self.add(
                    "ObjectReference",
                    content_sha256=self.raw_reference(bytes([self.index // 10 + 1])),
                    media_type="application/octet-stream",
                )
            )
        return super().add(kind_name, **fields)


def trial(path: Path) -> None:
    lab = Lab(path, scenario=Hundred)
    spec = lab.spec.model_copy(update=dict(human=(uid(10),)))
    print("template", len(canonical(spec.model_dump(mode="json"))), spec.plan, flush=True)
    tasks = lab.service.submit(uid(555), 0, spec).tasks
    pending = lab.service.queue(tasks[0])
    assert not pending.reserved and pending.state == "WAITING_APPROVAL"
    lab = Lab(path, scenario=Hundred, retained=lab.store.prefix(), now=plus(STAMP, 72 * 3600))
    s = lab.service = recover(lab.c, lab, 1)
    s.approve(tasks[0], key("decision"))
    for i, task in enumerate(tasks):
        lab.policy.now = plus(STAMP, 72 * 3600 + (12 * 3600 * i) // 99)
        ticket = lab.start(task)
        req = lab.request(ticket, i)
        s.publish(ticket, req, i + 1)
        lab.anchor(req, i)
        assert s.status(task).anchored
        if i % 10 == 0:
            print(i, lab.policy.now, flush=True)
    with sqlite3.connect(lab.store.database) as db:
        assert db.execute("select count(*) from winners where status='ANCHORED'").fetchone() == (
            100,
        )
        assert db.execute("select count(distinct id) from attempts").fetchone() == (100,)
        rows = db.execute("""select raw from winners join outputs using(node)
            join envelopes on object=digest order by seq""")
        actual = [json.loads(r[0])["payload"]["content_sha256"] for r in rows]
        assert actual == [sha256(bytes([i // 10 + 1])).hexdigest() for i in range(100)]
    print("100 exact outputs, 100 distinct attempts, 100 anchored winners", lab.store.prefix())


if __name__ == "__main__":
    trial(Path(sys.argv[1]))
