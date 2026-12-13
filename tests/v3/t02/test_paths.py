from hashlib import sha256
from pathlib import Path

import pytest

from devharness.custody.v3.checkpoints.model import Admit, Asset, Cut, Edge, Extend, Fork, Version
from devharness.custody.v3.codec import Refusal
from devharness.runtime.eligibility.service import Coordinator, Use

from ..contracts.make_vectors import uid
from ..custody.fixtures import ACTOR, Double, build, ready


def key(name: str) -> str:
    return sha256(name.encode()).hexdigest()


class Policy:
    def authority(self, actor: str, action: str, subject: bytes) -> bool:
        return actor == ACTOR

    def science(self, request: Use, asset: Asset) -> bool:
        return True


V = (Version(entity_id=uid(8), revision=1),)
MAIN = key("main")
QC = key("qc")
RAW = key("raw")
DONOR = key("donor")
BAD = key("integration")
GOOD = key("replacement")
SIB = key("sibling")


def use(asset: str, branch: str = MAIN) -> Use:
    return Use(
        principal=ACTOR,
        artifact=asset,
        target_branch=branch,
        intended_purpose="exploration",
        dependency_revision=V,
        authorization_context=key("grant"),
    )


def root(tmp_path: Path) -> Coordinator:
    store = ready(tmp_path / "domain", build(), Double())
    c = Coordinator.create(store, Policy())
    c.execute(
        ACTOR,
        uid(300),
        0,
        Admit(
            branch=MAIN,
            admission=key("admission"),
            roots=tuple(Asset(key=k, versions=V) for k in [RAW, DONOR]),
        ),
    )
    return c


def test_cut(tmp_path: Path) -> None:
    c = root(tmp_path)
    c.execute(
        ACTOR,
        uid(301),
        1,
        Extend(
            branch=MAIN,
            asset=Asset(key=QC, versions=V, parents=(Edge(parent=RAW, role="MEASUREMENT"),)),
        ),
    )
    c.execute(
        ACTOR, uid(302), 2, Cut(branch=MAIN, checkpoint=key("cut"), retained=(RAW, DONOR, QC))
    )
    c.execute(
        ACTOR,
        uid(303),
        3,
        Extend(
            branch=MAIN,
            asset=Asset(
                key=BAD,
                versions=V,
                parents=(Edge(parent=QC, role="COMPUTE"), Edge(parent=DONOR, role="MEMBERSHIP")),
                aliases=("path/integration",),
            ),
        ),
    )
    with pytest.raises(Refusal, match="INCOMPLETE_CLOSURE"):
        c.execute(
            ACTOR, uid(304), 4, Cut(branch=MAIN, checkpoint=key("open"), retained=(BAD, RAW, DONOR))
        )
    c.execute(
        ACTOR,
        uid(305),
        4,
        Fork(branch=MAIN, target=key("cut"), replacement=GOOD, reason=key("collapse")),
    )
    assert c.can_use(use(QC, GOOD)).eligible
    for name in (BAD, "path/integration"):
        assert not c.can_use(use(name, GOOD)).eligible
        assert not c.can_use(use(name)).eligible
    assert c.inspect(ACTOR, MAIN, BAD).key == BAD


def test_authority_and_proof(tmp_path: Path) -> None:
    c = root(tmp_path)
    for field, value, code in (
        ("principal", uid(12), "AUTHORIZATION_REQUIRED"),
        ("intended_purpose", "confirmation", "SCOPE_UNSUPPORTED"),
        ("intended_purpose", "historical", "SCOPE_UNSUPPORTED"),
        ("dependency_revision", (Version(entity_id=uid(8), revision=2),), "SNAPSHOT_MISMATCH"),
    ):
        decision = c.can_use(use(RAW).model_copy(update={field: value}))
        assert not decision.eligible and decision.required_actions
        assert decision.wire(c.store.codec).payload["eligible"] is False
        assert decision.applicable_evidence_ceiling == "none" and decision.reasons == (code,)
    with pytest.raises(Refusal, match="FORBIDDEN"):
        c.inspect(uid(10), MAIN, RAW)

    class NoScience(Policy):
        def science(self, request: Use, asset: Asset) -> bool:
            return False

    denied = Coordinator(c.store, NoScience())
    assert denied.can_use(use(RAW)).reasons == ("VERIFICATION_REQUIRED",)
    with pytest.raises(Refusal, match="VERIFICATION_REQUIRED"):
        denied.execute(
            ACTOR,
            uid(444),
            1,
            Fork(branch=MAIN, target="INPUT_ROOT", replacement=GOOD, reason=key("r")),
        )
