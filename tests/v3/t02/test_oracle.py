from pathlib import Path

import pytest

from devharness.custody.v3.checkpoints.model import (
    Apply,
    Asset,
    Barrier,
    Cut,
    Edge,
    Extend,
    Fork,
    Operation,
    Preview,
)
from devharness.custody.v3.codec import Refusal
from devharness.custody.v3.store import Store
from devharness.runtime.eligibility.service import Coordinator

from ..contracts.make_vectors import uid
from ..custody.fixtures import ACTOR, CODEC, build
from ..custody.test_chronology import record_exposure
from .test_paths import BAD, DONOR, GOOD, MAIN, QC, RAW, SIB, Policy, V, key, root, use


def restart(c: Coordinator) -> Coordinator:
    s = c.store
    restored = Store.open(s.database.parent, CODEC, s.authority, retained=s.prefix())
    return Coordinator(restored, Policy())


def test_oracle(tmp_path: Path) -> None:
    c = root(tmp_path)
    record_exposure(build(), c.store)
    exposure = c.store.prefix().exposure
    names = {RAW, DONOR}

    def eligible(branch: str) -> set[str]:
        return {k for k in names if c.can_use(use(k, branch)).eligible}

    def step(op: Operation) -> None:
        n = c.revision
        result = c.execute(ACTOR, uid(500 + n), n, op)
        assert result == c.execute(ACTOR, uid(500 + n), n, op)
        assert c.store.prefix().exposure == exposure

    step(
        Extend(
            branch=MAIN,
            asset=Asset(key=QC, versions=V, parents=(Edge(parent=RAW, role="MEASUREMENT"),)),
        )
    )
    names.add(QC)
    assert eligible(MAIN) == names
    step(Cut(branch=MAIN, checkpoint=key("qc-cut"), retained=(RAW, DONOR, QC)))
    step(
        Extend(
            branch=MAIN,
            asset=Asset(
                key=BAD,
                versions=V,
                parents=(Edge(parent=QC, role="FIT"), Edge(parent=DONOR, role="MEMBERSHIP")),
                aliases=("alias", "parent:0", "path/file"),
                aims=(key("aim"),),
            ),
        )
    )
    names.add(BAD)
    assert eligible(MAIN) == names
    step(Cut(branch=MAIN, checkpoint=key("bad-cut"), retained=tuple(sorted(names))))
    step(
        Fork(
            branch=MAIN,
            target=key("bad-cut"),
            replacement=SIB,
            retire=False,
            reason=key("sensitivity"),
        )
    )
    assert eligible(SIB) == names
    step(Fork(branch=MAIN, target=key("qc-cut"), replacement=GOOD, reason=key("collapse")))
    assert eligible(GOOD) == {RAW, DONOR, QC} and not eligible(MAIN)
    for target in (None, "INPUT_ROOT", key("bad-cut")):
        with pytest.raises(Refusal, match="SOURCE_INELIGIBLE"):
            step(Fork(branch=MAIN, target=target, replacement=key("evil"), reason=key("bad")))
    with pytest.raises(Refusal, match="CHECKPOINT_INELIGIBLE"):
        step(Fork(branch=GOOD, target=None, replacement=key("evil"), reason=key("bad")))
    step(
        Fork(
            branch=GOOD,
            target="INPUT_ROOT",
            replacement=key("restart"),
            reason=key("redo"),
            retire=False,
        )
    )
    assert eligible(key("restart")) == {RAW, DONOR}
    for name in [BAD, "alias", "parent:0", "path/file"]:
        for purpose in ["exploration", "review", "display", "export", "benchmark", "publication"]:
            assert not c.can_use(
                use(name, GOOD).model_copy(update={"intended_purpose": purpose})
            ).eligible
        assert c.can_use(use(name, SIB)).eligible
    for asset in [
        Asset(
            key=key("import"),
            kind="import",
            versions=V,
            parents=(Edge(parent=BAD, role="COMPUTE"),),
        ),
        Asset(
            key=key("cache"),
            kind="cache",
            versions=V,
            parents=(Edge(parent=key("import"), role="COMPUTE"),),
        ),
        Asset(key=key("labels"), versions=V, parents=(Edge(parent=BAD, role="ANNOTATION"),)),
        Asset(
            key=key("review"),
            kind="review",
            versions=V,
            parents=(Edge(parent=key("labels"), role="EVIDENCE"),),
        ),
        Asset(
            key=key("seal"),
            kind="seal",
            versions=V,
            parents=(Edge(parent=key("review"), role="CLAIM"),),
        ),
        Asset(
            key=key("report"),
            kind="report",
            versions=V,
            parents=(Edge(parent=key("seal"), role="DISPLAY"),),
        ),
    ]:
        step(Extend(branch=SIB, asset=asset))
        names.add(asset.key)
        assert eligible(SIB) == names
        assert not c.can_use(use(asset.key, GOOD)).eligible
    with pytest.raises(Refusal, match="INPUT_UNAVAILABLE"):
        step(
            Extend(
                branch=GOOD,
                asset=Asset(
                    key=key("launder"),
                    versions=V,
                    parents=(Edge(parent=key("cache"), role="COMPUTE"),),
                ),
            )
        )
    c = restart(c)
    assert eligible(SIB) == names and eligible(GOOD) == {RAW, DONOR, QC}
    correction = key("correction")
    step(Barrier(correction=correction, reason=key("uncertain")))
    c = restart(c)
    assert not eligible(GOOD) and not eligible(SIB)
    with pytest.raises(Refusal, match="SCOPE_UNKNOWN"):
        step(Preview(correction=correction, changed=(key("unknown"),)))
    assert not eligible(SIB)
    preview, impact = c.execute(
        ACTOR, uid(700), c.revision, Preview(correction=correction, changed=(DONOR,))
    )
    assert set(impact.affected) == {
        DONOR,
        BAD,
        *map(key, ["import", "cache", "labels", "review", "seal", "report"]),
    }
    assert set(impact.retained) == {RAW, QC}
    assert impact.withdrawals == (key("seal"),) and impact.aims == (key("aim"),)
    assert not eligible(SIB)
    with pytest.raises(Refusal, match="IMPACT_UNREVIEWED"):
        step(Apply(correction=correction, preview=key("other")))
    step(Apply(correction=correction, preview=preview))
    candidates = (c, restart(c))
    for c in candidates:
        assert eligible(SIB) == eligible(GOOD) == {RAW, QC}
        assert not eligible(MAIN)
        assert c.inspect(ACTOR, MAIN, "alias").key == BAD
        assert c.store.prefix().exposure == exposure
        assert c.can_use(use("path/file", SIB)).reasons == ("STALE_REVISION",)
        assert not Coordinator(c.store).can_use(use(RAW, SIB)).eligible


def test_conflicting_previews(tmp_path: Path) -> None:
    c = root(tmp_path)
    first = key("first")
    second = key("second")
    c.execute(ACTOR, uid(401), 1, Barrier(correction=first, reason=key("r")))
    change = Preview(correction=first, changed=(DONOR,))
    old, _ = c.execute(ACTOR, uid(402), 2, change)
    c.execute(ACTOR, uid(403), 3, Barrier(correction=second, reason=key("s")))
    with pytest.raises(Refusal, match="IMPACT_UNREVIEWED"):
        c.execute(ACTOR, uid(404), 4, Apply(correction=first, preview=old))
    fresh, _ = c.execute(ACTOR, uid(405), 4, change)
    c.execute(ACTOR, uid(406), 5, Apply(correction=first, preview=fresh))
    assert c.can_use(use(RAW)).reasons == ("SCOPE_FENCED",)
    with pytest.raises(Refusal, match="KEY_CONFLICT"):
        c.execute(ACTOR, uid(405), 4, Preview(correction=second, changed=(RAW,)))
    assert restart(c).can_use(use(RAW)).reasons == ("SCOPE_FENCED",)


def test_exposure_edge_and_label_scope(tmp_path: Path) -> None:
    c = root(tmp_path)
    fact = key("known")
    c.execute(
        ACTOR,
        uid(401),
        1,
        Extend(
            branch=MAIN,
            asset=Asset(
                key=fact, kind="exposure", versions=V, parents=(Edge(parent=DONOR, role="COMPUTE"),)
            ),
        ),
    )
    c.execute(
        ACTOR,
        uid(402),
        2,
        Extend(
            branch=MAIN,
            asset=Asset(
                key=QC,
                versions=V,
                parents=(Edge(parent=RAW, role="MEASUREMENT"), Edge(parent=fact, role="EXPOSURE")),
            ),
        ),
    )
    with pytest.raises(Refusal, match="INPUT_MISMATCH"):
        c.execute(
            ACTOR,
            uid(403),
            3,
            Extend(
                branch=MAIN,
                asset=Asset(
                    key=BAD,
                    versions=V,
                    parents=(Edge(parent=RAW, role="COMPUTE"), Edge(parent=DONOR, role="EXPOSURE")),
                ),
            ),
        )
    correction = key("label")
    c.execute(ACTOR, uid(404), 3, Barrier(correction=correction, reason=key("reason")))
    preview, impact = c.execute(
        ACTOR, uid(405), 4, Preview(correction=correction, changed=(DONOR,))
    )
    assert impact.affected == (DONOR,)
    c.execute(ACTOR, uid(406), 5, Apply(correction=correction, preview=preview))
    assert c.can_use(use(QC)).eligible
    assert not c.can_use(use(fact)).eligible
    assert c.inspect(ACTOR, MAIN, fact).kind == "exposure"


def test_versions_during_preview(tmp_path: Path) -> None:
    c = root(tmp_path)
    fix = key("changed")
    c.execute(ACTOR, uid(461), 1, Barrier(correction=fix, reason=key("r")))
    preview, _ = c.execute(ACTOR, uid(462), 2, Preview(correction=fix, changed=(DONOR,)))
    c.store.advance(ACTOR, uid(8), 1)
    with pytest.raises(Refusal, match="IMPACT_UNREVIEWED"):
        c.execute(ACTOR, uid(463), 3, Apply(correction=fix, preview=preview))
    assert restart(c).can_use(use(RAW)).reasons == ("SCOPE_FENCED",)
