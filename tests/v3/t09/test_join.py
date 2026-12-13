from io import BytesIO
from pathlib import Path
from typing import Any

import pytest

from devharness.custody.v3.codec import Refusal, canonical
from devharness.runtime.scheduling.model import Job
from devharness.runtime.workflows.template import plus

from ..contracts.make_vectors import uid
from ..contracts.schema import STAMP
from ..t02.test_paths import key
from .fixtures import Lab, Scenario


class Parallel(Scenario):
    manifest = ""

    def add(self, kind_name: str, **fields: Any) -> str:
        if (
            kind_name == "InputBinding"
            and fields.get("predecessor_step") == uid(10)
            and fields.get("port") == "verified"
        ):
            fields.update(
                source="root_artifact",
                artifact_digest=self.root,
                predecessor_step=None,
                predecessor_port=None,
            )
        if kind_name == "StepTemplate" and fields.get("id") == uid(11):
            fields.update(dependencies=[])
        if kind_name == "StepTemplate" and fields.get("id") == uid(12):
            first = self.add(
                "InputBinding",
                port="first",
                source="predecessor_output",
                predecessor_step=uid(10),
                predecessor_port="verified",
                artifact_digest=None,
                required_schema=self.format,
                permitted_derivation=self.rules,
            )
            fields.update(inputs=[first, *fields["inputs"]], dependencies=[uid(10), uid(11)])
        if kind_name == "ExecutionBinding" and len(fields["ordered_inputs"]) == 2:
            fields.update(consumed=self.manifest)
        if kind_name == "Artifact" and fields.get("id") == uid(102):
            fields.update(object=self.body(self.outputs[0])["object"])
        return super().add(kind_name, **fields)


class JoinLab(Lab):
    def confirm(self, kind: str, job: Job, subject: str) -> bool:
        if kind == "ordered_manifest" and isinstance(self.p, Parallel):
            return self.p.manifest == subject
        return super().confirm(kind, job, subject)


def test_parallel_join(tmp_path: Path) -> None:
    lab = JoinLab(tmp_path, scenario=Parallel)
    p = lab.p
    assert isinstance(p, Parallel)
    s = lab.service
    left, right, join = s.submit(uid(555), 0, lab.spec).tasks
    s.queue(left)
    s.queue(right)
    a = s.lease(left, uid(89))
    with pytest.raises(Refusal, match="BUDGET_EXCEEDED"):
        s.lease(right, uid(89))
    b = s.lease(right, uid(90))
    for i, ticket in enumerate((a, b)):
        with pytest.raises(Refusal, match="INPUT_UNAVAILABLE"):
            s.queue(join)
        assert s.dispatch(ticket) == (b"\0",)
        s.stage(ticket, b"\1")
        req = lab.request(ticket, i)
        s.publish(ticket, req, i + 1)
        lab.anchor(req, i)
    t = lab.start(join)
    spec = s.assignment(t)
    assert len(set(spec.invocation.parents)) == 2
    assert spec.invocation.artifacts == tuple(p.outputs)
    raw = canonical(list(spec.invocation.objects))
    digest = p.raw_reference(raw)
    lab.store.stage(BytesIO(raw), digest, len(raw), retain_until=spec.attempt.expiry)
    p.manifest = p.add(
        "ObjectReference",
        byte_length=len(raw),
        content_sha256=digest,
        media_type="application/json",
    )
    req = lab.request(t, 2)
    with pytest.raises(Refusal, match="INPUT_MISMATCH"):
        s.publish(t, req, 3, manifest=key("wrong"))
    s.publish(t, req, 3, manifest=p.manifest)
    lab.anchor(req, 2)
    assert s.status(join).anchored


def test_retries_and_children(tmp_path: Path) -> None:
    lab = Lab(tmp_path)
    s = lab.service
    a, b, c = s.submit(uid(555), 0, lab.spec).tasks
    for i, seconds in enumerate((0, 1, 3)):
        lab.policy.now = plus(STAMP, seconds)
        s.queue(a)
        ticket = s.lease(a, uid(89))
        assert s.assignment(ticket).attempt.number == i + 1
        result = s.settle(a, ticket.attempt, "transient", key("transient"))
        assert result.state == ("FAILED" if i == 2 else "RETRY_WAIT")
    assert result.reason == "RETRY_EXHAUSTED"
    assert s.queue(b).state == s.queue(c).state == "BLOCKED"
    assert lab.store.prefix().sequence == 0


def test_conservative_charge(tmp_path: Path) -> None:
    class Tight(Scenario):
        def add(self, kind_name: str, **fields: Any) -> str:
            if kind_name == "ResourceBudget":
                fields.update(max_output_bytes=3)
            return super().add(kind_name, **fields)

    lab = Lab(tmp_path, scenario=Tight)
    s = lab.service
    a = s.submit(uid(555), 0, lab.spec).tasks[0]
    s.queue(a)
    t = s.lease(a, uid(89))
    result = s.settle(a, t.attempt, "transient", key("transient"))
    assert result.state == "FAILED" and result.reason == "BUDGET_EXCEEDED"
