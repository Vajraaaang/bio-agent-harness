from dataclasses import replace
from fractions import Fraction
from functools import partial
from pathlib import Path

import pytest

from devharness.bio.estimands.design.compiler import compile_design
from devharness.bio.estimands.evidence import Builder
from devharness.bio.estimands.family import Comparison, Probability, adjust, freeze_family
from devharness.custody.v3.codec import Refusal

from ..custody.fixtures import CODEC
from .fixtures import experiment


def comparison() -> Comparison:
    return Comparison(
        estimand="a" * 64,
        null="b" * 64,
        contrast="c" * 64,
        population="liver",
        time="day 1",
        direction="two_sided",
    )


def test_t00_missing_fits_are_still_in_the_denominator(tmp_path: Path) -> None:
    host, req = experiment(tmp_path, features=("G1", "G2", "G3", "G4", "G5"))
    controls = host.snapshot.controls.model_copy(
        update=dict(included_features=("G1", "G2", "G3", "G5"))
    )
    host.snapshot = replace(host.snapshot, controls=controls)
    req = req.model_copy(update=dict(source=host.snapshot.digest()))
    case = compile_design(CODEC, host, req.encode())
    family = case.family
    row = partial(Probability, realization=case.inputs.realization)
    check = partial(adjust, CODEC, case.digest, inputs=case.inputs.encode())
    a, b, c, d, e = family.ordered
    rows = (
        row(e, "unavailable", None, "MISSING_POPULATION"),
        row(a, "estimated", Fraction(1, 256)),
        row(c, "failed", None, "SINGULAR"),
        row(b, "estimated", Fraction(3, 256)),
        row(d, "filtered", None, "FILTERED"),
    )
    with pytest.raises(Refusal, match="FAMILY_MISMATCH"):
        check(replace(family, ordered=(a, b)), (rows[1], rows[3]))
    result = check(family, rows)
    assert [(r.bh, r.holm) for r in result] == [
        (Fraction(5, 256), Fraction(5, 256)),
        (Fraction(15, 512), Fraction(12, 256)),
        (None, None),
        (None, None),
        (None, None),
    ]
    for invalid in (rows[1:], rows + rows[:1], (*rows[1:], rows[1])):
        with pytest.raises(Refusal, match="FAMILY_MISMATCH"):
            check(family, invalid)
    with pytest.raises(Refusal, match="INVALID_RESULT"):
        check(family, (row(e, "failed", Fraction(1)), *rows[1:]))


def test_multiple_axes_cannot_drop_a_crossing() -> None:
    a = comparison()
    b = a.model_copy(update=dict(population="spleen", estimand="d" * 64))
    c = a.model_copy(update=dict(time="day 2", estimand="e" * 64))
    d = b.model_copy(update=dict(time="day 2", estimand="f" * 64))
    wire = Builder(CODEC)
    family = freeze_family(wire, ("A", "B"), (a, b, c, d))
    assert len(set(family.ordered)) == 8
    assert wire.records[family.key].payload["hypothesis_count"] == 8
    for facets in ((a, a), (a, b, c)):
        with pytest.raises(Refusal, match="FAMILY_MISMATCH"):
            freeze_family(wire, ("A", "B"), facets)
