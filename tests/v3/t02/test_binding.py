from pathlib import Path

import pytest

from devharness.custody.v3.checkpoints.model import Admit, Asset, Barrier, Edge, Extend
from devharness.custody.v3.codec import Refusal
from devharness.custody.v3.store import Store
from devharness.runtime.eligibility.service import Coordinator

from ..contracts.make_vectors import uid
from ..custody.fixtures import ACTOR, CODEC, TOKEN, Double, build, ids, proposal, ready
from ..custody.test_recovery import evidence
from .test_paths import Policy, V, key, use


@pytest.mark.parametrize("race", ["before", "verified", "after"])
def test_live_wal(tmp_path: Path, race: str) -> None:
    p = build()
    keys = ids(p)
    raw = p.body(keys["Invocation"])["resolved_input_artifacts"][0]
    request = proposal(p)
    auth = Double()
    branch = keys["Branch"]
    barrier = Barrier(correction=key("identity"), reason=key("reason"))

    def hook(point: str) -> None:
        if point == race:
            c.execute(ACTOR, uid(400), 1, barrier)

    s = ready(tmp_path / "domain", p, auth, hook)
    c = Coordinator.create(s, Policy())
    c.execute(
        ACTOR,
        uid(399),
        0,
        Admit(branch=branch, admission=keys["RootAdmission"], roots=(Asset(key=raw, versions=V),)),
    )
    assert c.can_use(use(raw, branch)).eligible
    if race != "after":
        if race == "before":
            hook(race)
        with pytest.raises(Refusal, match="SCOPE_FENCED"):
            s.publish(ACTOR, TOKEN, request)
        assert s.prefix().sequence == 0
        resumed = Store.open(s.database.parent, CODEC, auth, retained=s.prefix())
        assert not Coordinator(resumed, Policy()).can_use(use(raw, branch)).eligible
        return
    assert s.publish(ACTOR, TOKEN, request) == request.commit
    assert s.publish(ACTOR, TOKEN, request) == request.commit
    out = keys["Artifact"]
    add = Extend(
        branch=branch,
        asset=Asset(
            key=out, versions=V, node=keys["DagNode"], parents=(Edge(parent=raw, role="COMPUTE"),)
        ),
    )
    with pytest.raises(Refusal, match="REFERENCE_MISSING"):
        c.execute(ACTOR, uid(401), 1, add)
    receipt, pubkey = evidence(request.append, auth)
    s.anchor(ACTOR, receipt, pubkey, uid(499))
    c.execute(ACTOR, uid(401), 1, add)
    assert c.can_use(use(out, branch)).eligible
    resumed = Store.open(s.database.parent, CODEC, auth, retained=s.prefix())
    with pytest.raises(Refusal, match="SCOPE_FENCED"):
        resumed.publish(ACTOR, TOKEN, request)
    recovered = Coordinator(resumed, Policy())
    assert recovered.can_use(use(out, branch)).eligible
    resumed.advance(ACTOR, uid(8), 1)
    assert recovered.can_use(use(out, branch)).reasons == ("SNAPSHOT_MISMATCH",)
