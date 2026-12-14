from dataclasses import replace
from pathlib import Path

import pytest

from devharness.custody.v3.checkpoints.model import Admit, Asset, Barrier, Fork
from devharness.custody.v3.codec import Refusal
from devharness.runtime.eligibility.service import Coordinator
from devharness.runtime.storage import Cache, Counts, Scope, Semantics, Source

from ..contracts.make_vectors import uid
from ..custody.fixtures import ACTOR, CODEC
from ..t02.test_paths import Policy, V, key, use
from ..t03.fixtures import END, make
from ..t06.test_admission import Host, derived, group


def current(h: Host, src: Source) -> tuple[Coordinator, Scope]:
    c = Coordinator.create(h.store, Policy())
    h.store.register_version(ACTOR, uid(8), 1)
    branch = make("Branch", id=uid(42), study_id=uid(21))
    asset = src.artifact(CODEC).digest
    c.execute(
        ACTOR,
        uid(400),
        0,
        Admit(branch=branch.digest, admission=key("root"), roots=(Asset(key=asset, versions=V),)),
    )
    return c, Scope(branch=branch.raw.decode(), request=use(asset, branch.digest))


def semantics() -> Semantics:
    return Semantics(
        method=key("method"),
        membership=key("membership"),
        training=key("closure"),
        environment="e" * 64,
        parameters=key("parameters"),
        randomization=key("fixed seed"),
        reproducibility=key("exact"),
    )


def test_cache(tmp_path: Path) -> None:
    h = Host(tmp_path)
    left = h.root("left", (2, 3), ("x",))
    right = h.root("right", (4, 6), ("y",))
    out = derived(h.root("total", (6, 9), ("z",)), group("z", ("left", "x"), ("right", "y")))
    plan = h.approve(left, right, out)
    proof = h.api.admit(plan.encode(), END)
    src = Source(
        id=uid(11),
        content=out.matrix.content,
        size=out.matrix.size,
        counts=Counts(revision=1, manifest=plan.digest(), proof=proof.digest()),
    )
    c, scope = current(h, src)
    cache = Cache(c, h.api)
    first = cache.reduce(scope, src, semantics(), uid(81))
    assert not first.hit and first.sums == (9, 6)
    hit = cache.reduce(scope, src, semantics(), uid(82))
    assert hit.hit and hit.sums == first.sums and hit.origin == uid(81)
    bad = h.approve(left, right.model_copy(update={"kind": "continuous_normalized"}), out)
    refusal = h.api.admit(bad.encode(), END)
    assert refusal.refusal and refusal.audits[-1].compatible()
    changed = src.model_copy(
        update={"counts": Counts(revision=2, manifest=bad.digest(), proof=refusal.digest())}
    )
    for supplied in (changed, src):
        with pytest.raises(Refusal):
            cache.reduce(scope, supplied, semantics(), uid(83))
    h.approve(left, right, out)
    c.execute(
        ACTOR,
        uid(401),
        c.revision,
        Fork(
            branch=scope.request.target_branch,
            target="INPUT_ROOT",
            replacement=key("replacement"),
            reason=key("retire"),
        ),
    )
    with pytest.raises(Refusal, match="SOURCE_INELIGIBLE"):
        cache.reduce(scope, src, semantics(), uid(84))
    assert h.api.historical(1)[1] == proof


def simple(path: Path) -> tuple[Host, Coordinator, Scope, Source]:
    h = Host(path)
    node = h.root("x", (4, 7), ("x",))
    plan = h.approve(node)
    proof = h.api.admit(plan.encode(), END)
    src = Source(
        id=uid(11),
        content=node.matrix.content,
        size=node.matrix.size,
        counts=Counts(revision=1, manifest=plan.digest(), proof=proof.digest()),
    )
    c, scope = current(h, src)
    return h, c, scope, src


@pytest.mark.parametrize(
    "field", ["parameters", "membership", "randomization", "training", "reproducibility", "method"]
)
def test_reuse_closure(tmp_path: Path, field: str) -> None:
    h, c, scope, src = simple(tmp_path)
    cache = Cache(c, h.api)
    one = cache.reduce(scope, src, semantics(), uid(102))
    assert cache.reduce(scope, src, semantics(), uid(102)) == one
    other = semantics().model_copy(update={field: key("different")})
    with pytest.raises(Refusal, match="KEY_CONFLICT"):
        cache.reduce(scope, src, other, uid(102))
    assert not cache.reduce(scope, src, other, uid(103)).hit


@pytest.mark.parametrize(
    "error",
    [
        "byte",
        "proof",
        "membership",
        "output",
        "revoked",
        "branch",
        "path",
        "confirmation",
        "barrier",
        "revision",
    ],
)
def test_ineligible_hit(tmp_path: Path, error: str) -> None:
    h, c, scope, src = simple(tmp_path)
    cache = Cache(c, h.api)
    first = cache.reduce(scope, src, semantics(), uid(102))
    assert src.counts
    if error in ("byte", "proof", "output"):
        target = (
            h.store.objects.path
            / {"byte": src.content, "proof": src.counts.proof, "output": first.output}[error]
        )
        target.chmod(0o600)
        target.write_bytes(bytes(target.stat().st_size))
        target.chmod(0o400)
    if error == "branch":
        scope = scope.model_copy(update={"branch": make("Branch", id=uid(87)).raw.decode()})
    if error == "membership":
        assert h.binding
        h.binding = replace(h.binding, revision=key("changed"))
    if error == "revoked":
        h.active = False
    if error == "revision":
        h.store.advance(ACTOR, uid(8), 1)
    if error == "barrier":
        c.execute(ACTOR, uid(663), c.revision, Barrier(correction=key("c"), reason=key("why")))
    if error in ("path", "confirmation"):
        change = (
            {"artifact": "/no/path"} if error == "path" else {"intended_purpose": "confirmation"}
        )
        scope = scope.model_copy(update={"request": scope.request.model_copy(update=change)})
    with pytest.raises(Refusal):
        cache.reduce(scope, src, semantics(), uid(103))
    assert h.store.domain_read("offline.reductions.v1")[0] == 1


def test_replacement_excludes_computed_tail(tmp_path: Path) -> None:
    from devharness.custody.v3.checkpoints.model import Edge, Extend

    h, c, scope, src = simple(tmp_path)
    cache = Cache(c, h.api)
    tail = src.model_copy(update={"id": uid(992)})
    tail_id = tail.artifact(CODEC).digest
    original = scope.request.target_branch
    c.execute(
        ACTOR,
        uid(551),
        c.revision,
        Extend(
            branch=original,
            asset=Asset(
                key=tail_id,
                versions=V,
                parents=(Edge(parent=scope.request.artifact, role="MEASUREMENT"),),
            ),
        ),
    )
    before = scope.model_copy(update={"request": use(tail_id, original)})
    assert cache.reduce(before, tail, semantics(), uid(552)).sums == (7, 4)
    new = make("Branch", id=uid(553), parent_branch_id=uid(42), study_id=uid(21))
    c.execute(
        ACTOR,
        uid(554),
        c.revision,
        Fork(
            branch=original,
            target="INPUT_ROOT",
            replacement=new.digest,
            reason=new.payload["reason"],
        ),
    )
    after = Scope(branch=new.raw.decode(), request=use(tail_id, new.digest))
    with pytest.raises(Refusal, match="INPUT_UNAVAILABLE"):
        cache.reduce(after, tail, semantics(), uid(555))
    prefix = Scope(branch=new.raw.decode(), request=use(scope.request.artifact, new.digest))
    assert cache.reduce(prefix, src, semantics(), uid(556)).sums == (7, 4)
    assert c.inspect(ACTOR, original, tail_id).key == tail_id
