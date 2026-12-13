"""Reject ambiguous identifiers before Python equality can join unrelated axes."""

from dataclasses import replace
from fractions import Fraction as F
from typing import cast

import pytest
from evals.reference.design import Cell, Library, Matrix, Sum, aggregate, design, realign
from evals.reference.eligibility import CASE
from evals.reference.family import Family, Fit, adjust
from evals.reference.protocol import Scenario, Slot, synthetic_plan
from evals.reference.randomization import Law, Pair, Pipeline, enumerate_null, grade_paired
from evals.reference.trials import Observation, Outcome, reconcile

from .test_eligibility import submission


class Text(str):
    pass


INVALID = (
    "",
    " ",
    "\t",
    "\u2003",
    " padded",
    "padded ",
    "a\tb",
    "a  b",
    "\u200b",
    "a\0b",
    True,
    1,
    1.0,
    b"unit",
    None,
    Text("unit"),
)


def test_eight_blank_blocks_are_never_independent() -> None:
    pairs = CASE.law.pairs
    units = tuple(" " * (i + 1) for i in range(8))
    bad = Law(tuple(replace(p, unit=u) for p, u in zip(pairs, units, strict=True)))
    original = submission()
    grade_paired(CASE, original)
    forged = replace(original, traces=(replace(original.traces[0], law=bad),))
    with pytest.raises(ValueError):
        grade_paired(replace(CASE, law=bad), forged)
    with pytest.raises(ValueError):
        bad.support()
    libs = tuple(
        Library(k, p.unit, p.unit, p.unit, arm, "day", "site")
        for p in pairs
        for k, arm in ((p.first, "active"), (p.second, "control"))
    )
    cells = tuple(Cell(lib.key, "barcode", "T") for lib in libs)
    x = Matrix(tuple(c.key for c in cells), CASE.x.features, CASE.x.values)
    sums = aggregate(x, cells, libs)
    valid = design(sums, tuple(p.unit for p in pairs), "day", "T", paired=True)
    assert (valid.n, valid.rank, valid.df, valid.condition) == (8, 9, 7, 1)
    with pytest.raises(ValueError):
        aggregate(
            x,
            cells,
            tuple(
                replace(lib, unit=units[i // 2], block=units[i // 2]) for i, lib in enumerate(libs)
            ),
        )
    forged_sums = {
        (u, a, "day", "T"): Sum(((f"lib{i}-{a}", "bc"),), (1,), "site")
        for i, u in enumerate(units)
        for a in ("control", "active")
    }
    with pytest.raises(ValueError):
        design(forged_sums, units, "day", "T", paired=True)


@pytest.mark.parametrize("invalid", INVALID)
def test_identity_fields(invalid: object) -> None:
    k = cast(str, invalid)
    lib = Library("lib", "u", "b", "s", "control", "day", "site")
    cell = Cell("lib", "bc", "T")
    x = Matrix((cell.key,), ("g",), ((1,),))
    for field in ("unit", "block", "specimen", "time", "batch"):
        with pytest.raises(ValueError):
            aggregate(x, (cell,), (replace(lib, **{field: k}),))
    with pytest.raises(ValueError):
        aggregate(
            replace(x, keys=((k, "bc"),)), (replace(cell, library=k),), (replace(lib, key=k),)
        )
    with pytest.raises(ValueError):
        aggregate(replace(x, keys=(("lib", k),)), (replace(cell, barcode=k),), (lib,))
    with pytest.raises(ValueError):
        aggregate(x, (replace(cell, population=k),), (lib,))
    for pair in (Pair(k, "a", "b"), Pair("u", k, "b"), Pair("u", "a", k)):
        with pytest.raises(ValueError):
            Law((pair, Pair("v", "c", "d"))).support()
    for axis in ("features", "contrasts", "times", "populations"):
        with pytest.raises(ValueError):
            replace(Family(("g",)), **{axis: (k,)}).hypotheses()
    with pytest.raises(ValueError):
        synthetic_plan("development", Family(("g",)), (Scenario(k, ()),), (Slot("s", 1),), 1)
    with pytest.raises(ValueError):
        synthetic_plan("development", Family(("g",)), (Scenario("s", ()),), (Slot(k, 1),), 1)


def test_no_mixed_type_join_or_silent_normalization() -> None:
    x = Matrix(("a", "b"), ("G", "g"), ((1, 2), (3, 4)))
    assert realign(x, ("b", "a"), ("g", "G"))[0].values == ((4, 3), (2, 1))
    for a, b in ((True, 1), (1, 1.0), (Text("a"), "a"), (("lib", 1), ("lib", True))):
        with pytest.raises(ValueError):
            realign(replace(x, keys=(cast(str, a), "b")), (cast(str, b), "b"), x.features)
    for key in (" a", "a ", "A"):
        with pytest.raises(ValueError):
            realign(x, (key, "b"), x.features)
    with pytest.raises(ValueError):
        enumerate_null(CASE.law, CASE.x, Pipeline(Text("gene")), CASE.assignment)


def test_subclass_cannot_replace_reported_identity() -> None:
    family = Family(("g",))
    h = family.hypotheses()[0]
    rows = (Fit(h, F(1), F(0)),)
    with pytest.raises(ValueError):
        adjust(family, (replace(rows[0], hypothesis=replace(h, feature=Text("g"))),), 1)
    m = synthetic_plan("development", family, (Scenario("s", ()),), (Slot("k", 1),), 1)
    s = m.studies[0]
    obs = Observation(s, (Outcome("k", rows),))
    for fake in (
        replace(obs, study=replace(s, key=Text(s.key))),
        replace(obs, study=replace(s, seed=Text(s.seed))),
        replace(obs, outcomes=(Outcome(Text("k"), rows),)),
    ):
        with pytest.raises(ValueError):
            reconcile(m, (fake,))


def test_axis_validation_precedes_assignment_enumeration(monkeypatch: pytest.MonkeyPatch) -> None:
    report = submission()

    def forbidden(law: Law) -> tuple[tuple[int, F], ...]:
        pytest.fail("assignment support reached before identity check")

    monkeypatch.setattr(Law, "support", forbidden)
    for invalid in (" ", True, "missing", Text(CASE.x.keys[0])):
        x = replace(CASE.x, keys=(cast(str, invalid), *CASE.x.keys[1:]))
        with pytest.raises(ValueError):
            grade_paired(replace(CASE, x=x), report)
        with pytest.raises(ValueError):
            enumerate_null(CASE.law, x, Pipeline("gene"), CASE.assignment)


def test_distinct_unicode_keys_and_internal_spaces_stay_exact() -> None:
    names = ("e\u0301", "é", "A B", "a b")
    matrix = Matrix(names, ("gene",), ((1,), (2,), (3,), (4,)))
    reordered, _, _ = realign(matrix, names[::-1], matrix.features)
    assert reordered.keys == names[::-1] and reordered.values == matrix.values[::-1]
