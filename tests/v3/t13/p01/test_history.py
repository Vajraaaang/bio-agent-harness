"""Original T11 store revisions survive a restricted, multi-attempt opening."""

import json
from dataclasses import replace
from pathlib import Path

import pytest

from devharness.bio.qualification.contracts import (
    HistoricalCut,
    OpenedJudgment,
    Snapshot,
    restrict_seal,
    validate_artifact,
    validate_judgment,
    validate_seal,
)
from devharness.custody.v3.codec import Refusal

from ...custody.test_codec import CONTEXT, PIN
from ...t06.test_admission import Host
from .test_capture import live
from .vectors import Corpus, text, uid


def finish(c: Corpus) -> None:
    c.seal()
    c.judge()
    c.assess()
    c.close()


@pytest.mark.parametrize("first,second", [(True, False), (False, True), (True, True)])
def test_following_capture(tmp_path: Path, first: bool, second: bool) -> None:
    host = Host(tmp_path.resolve())
    if first:
        one, _, old = live(tmp_path, True, existing=host)
    else:
        one = Corpus()
        one.cases()
        old = ()
    finish(one)
    if second:
        two, _, new = live(tmp_path, True, previous=one, existing=host, reorder=True)
    else:
        two = Corpus()
        two.advance(one, uid(501))
        two.cases()
        new = ()
    finish(two)
    if first and second:
        assert [r[0] for r in old + new] == [1, 2, 3, 4]
    seal = two.objects[two.ids["ObservationSeal"]]
    j = two.objects[two.ids["Judgment"]]
    full = Snapshot(
        CONTEXT,
        PIN,
        text(two.policy),
        tuple(two.objects.items()),
        old + new,
        (text(one.floor()), text(two.floor())),
        tuple(x for x in (one.subject, two.subject) if x),
    )
    assert not validate_artifact(two.objects[two.ids["Hold"]], full, "Hold").payload["enabled"]
    view = restrict_seal(seal, full)
    assert view.journal == new and view.subjects == ((two.subject,) if second else ())
    assert one.ids["Closure"] not in dict(view.objects)
    assert validate_seal(seal, view).raw == seal
    objects = tuple((k, v) for k, v in full.objects if k not in dict(view.objects))
    prior = HistoricalCut(1, one.ids["Closure"], old, (one.subject,))
    packet = OpenedJudgment(j, objects, (prior,) if first else ())
    assert validate_judgment(seal, view, lambda: packet).raw == j
    if first:
        with pytest.raises(Refusal):
            validate_seal(seal, replace(view, journal=old + new, subjects=full.subjects))
        with pytest.raises(Refusal):
            validate_judgment(seal, view, lambda: OpenedJudgment(j, objects))
        for attack in (
            replace(prior, ordinal=2),
            replace(prior, closure="0" * 64),
            replace(prior, journal=old[::-1]),
            replace(prior, journal=old[:1]),
            replace(prior, journal=((old[0][0], uid(314), old[0][2]), old[1])),
            replace(prior, subjects=(text(dict(json.loads(one.subject), design="f" * 64)),)),
            replace(prior, subjects=()),
            replace(prior, journal=old + old, subjects=(one.subject,) * 2),
            replace(prior, journal=new, subjects=(two.subject,)),
        ):

            def substitute(a: HistoricalCut = attack) -> OpenedJudgment:
                return replace(packet, history=(a,))

            with pytest.raises(Refusal):
                validate_judgment(seal, view, substitute)
        with pytest.raises(Refusal):
            validate_judgment(seal, view, lambda: replace(packet, history=(prior, prior)))


def test_real_t11_start_after_logical_winner(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from . import vectors

    # The trusted T11 fixture retains 2030. The proposed development summary closes in 2029.
    monkeypatch.setattr(vectors, "CLOCK", "2029-01-01T00:00:00.000000Z")
    c, _, journal = live(tmp_path, True)
    finish(c)
    snap = Snapshot(
        CONTEXT,
        PIN,
        text(c.policy),
        tuple(c.objects.items()),
        journal,
        (text(c.floor()),),
        (c.subject,),
    )
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        validate_artifact(c.objects[c.ids["Hold"]], snap, "Hold")


@pytest.mark.parametrize("axis", ["rows", "columns"])
def test_reordered_source_requires_right_permutation(tmp_path: Path, axis: str) -> None:
    c, _, journal = live(tmp_path, True, reorder=True, wrong_axis=axis)
    finish(c)
    snap = Snapshot(
        CONTEXT,
        PIN,
        text(c.policy),
        tuple(c.objects.items()),
        journal,
        (text(c.floor()),),
        (c.subject,),
    )
    with pytest.raises(Refusal, match="SCOPE_CHANGED|INPUT_MISMATCH"):
        validate_artifact(c.objects[c.ids["Hold"]], snap, "Hold")
