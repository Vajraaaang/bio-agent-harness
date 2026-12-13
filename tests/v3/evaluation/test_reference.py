"""Hand calculations frozen before implementation. No calls to a production estimator."""

import subprocess
import sys
from dataclasses import replace
from fractions import Fraction as F
from pathlib import Path

import pytest
from evals.reference.design import Cell, Library, Matrix, aggregate, design, realign
from evals.reference.family import Family, Fit, adjust, cutoff
from evals.reference.randomization import Law, Pair, Pipeline, enumerate_null, verify_trace


def test_reference_imports_without_candidate() -> None:
    root = Path(__file__).resolve().parents[3]
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; from evals.reference import design, randomization, trials, "
            "motor, eligibility; "
            "assert not any(m.startswith(('devharness','evals.graders','evals.runner','tests.')) "
            "for m in sys.modules)",
        ],
        check=True,
        cwd=root,
    )


def test_keyed_lengths_and_features() -> None:
    x = Matrix(("b", "a"), ("g2", "g1"), ((4, 3), (2, 1)))
    aligned, rows, cols = realign(x, ("a", "b"), ("g1", "g2"))
    assert rows == cols == (1, 0)
    assert aligned.values == ((1, 2), (3, 4))
    for bad in (("a",), ("a", "a"), ("a", "b", "c"), ("a", "c"), ("a", "")):
        with pytest.raises(ValueError, match="KEY_MISMATCH"):
            realign(x, bad, x.features)
        with pytest.raises(ValueError, match="KEY_MISMATCH"):
            realign(replace(x, features=bad), x.keys, x.features)


LIBRARIES = tuple(
    Library(f"lib{i}", f"u{unit}", f"block{unit}", f"s{unit}", arm, "day", "site")
    for i, (unit, arm) in enumerate(
        ((1, "control"), (1, "control"), (1, "active"), (2, "control"), (2, "active"))
    )
)
CELLS = tuple(Cell(lib.key, "bc", "T") for lib in LIBRARIES) + (Cell("lib1", "other", "B"),)
COUNTS = Matrix(tuple(c.key for c in CELLS), ("gene",), ((1,), (3,), (0,), (2,), (7,), (10,)))


def test_technical_membership_zeros_and_missing_population() -> None:
    sums = aggregate(COUNTS, CELLS[::-1], LIBRARIES[::-1])
    group = sums["u1", "control", "day", "T"]
    assert group.members == (("lib0", "bc"), ("lib1", "bc"))
    assert group.counts == (4,)
    assert sums["u1", "control", "day", "B"].counts == (10,)
    assert sums["u1", "active", "day", "T"].counts == (0,)
    assert ("u1", "active", "day", "B") not in sums
    paired = design(sums, ("u1", "u2"), "day", "T", paired=True)
    assert (paired.n, paired.rank, paired.df, paired.condition) == (2, 3, 1, 1)
    assert paired.contrast == (0, 0, 1)
    assert paired.matrix == ((1, 0, -0.5), (1, 0, 0.5), (0, 1, -0.5), (0, 1, 0.5))
    with pytest.raises(ValueError, match="PAIR_INCOMPLETE"):
        design(sums, ("u1", "u2"), "day", "B", paired=True)
    with pytest.raises(ValueError, match="UNIT_UNVERIFIED"):
        design(sums, ("u1", "u2"), "day", "T", paired=False)


def test_repeated_cells_related_units_and_tainted_input() -> None:
    with pytest.raises(ValueError, match="KEY_MISMATCH"):
        aggregate(COUNTS, CELLS[:-1] + CELLS[:1], LIBRARIES)
    for bad in (
        replace(LIBRARIES[0], unit="stage_batch"),
        replace(LIBRARIES[0], block="block2"),
        replace(LIBRARIES[0], unit=""),
    ):
        with pytest.raises(ValueError, match="UNIT_UNVERIFIED"):
            aggregate(COUNTS, CELLS, (bad, *LIBRARIES[1:]))
    for bad_count in (-1, 2**64 - 1, True):
        with pytest.raises(ValueError, match="COUNT_ANCESTRY"):
            aggregate(replace(COUNTS, values=((bad_count,), *COUNTS.values[1:])), CELLS, LIBRARIES)
    with pytest.raises(ValueError, match="COUNT_ANCESTRY"):
        aggregate(COUNTS, CELLS, (replace(LIBRARIES[0], source="rounded"), *LIBRARIES[1:]))


def test_confounded_design_retains_batch() -> None:
    units = tuple(f"u{i}" for i in range(6))
    libs = tuple(
        Library(f"lib{i}", u, u, u, "control" if i < 3 else "active", "d", str(i % 2))
        for i, u in enumerate(units)
    )
    cells = tuple(Cell(lib.key, "bc", "T") for lib in libs)
    x = Matrix(tuple(c.key for c in cells), ("gene",), ((1,),) * 6)
    assert design(aggregate(x, cells, libs), units, "d", "T", paired=False).df == 3
    with pytest.raises(ValueError, match="DESIGN_MISMATCH"):
        design(
            aggregate(x, cells, tuple(replace(lib, batch=lib.arm) for lib in libs)),
            units,
            "d",
            "T",
            paired=False,
        )


PAIRS = (Pair("one", "a", "b"), Pair("two", "c", "d"))
X = Matrix(("b", "c", "d", "a"), ("test", "other"), ((1, 1), (3, 2), (2, 1), (4, 0)))
RAW = Pipeline("test")


def test_complete_statistic_weights_restrictions_and_ties() -> None:
    # Two differences +3,+1. Mask 02 exchanges the second block only.
    law = Law(PAIRS)
    ref = enumerate_null(law, X, RAW, b"\x02")
    assert [r.statistic for r in ref.support] == [2, -1, 1, -2]
    assert ref.observed == 1 and ref.p == F(1, 2) and ref.minimum == F(1, 4)
    verify_trace(ref, ref)
    with pytest.raises(ValueError, match="INVALID_RESULT"):
        verify_trace(ref, replace(ref, support=ref.support[:-1]))
    uneven = Law((replace(PAIRS[0], exchange=F(3, 4)), PAIRS[1]))
    assert enumerate_null(uneven, X, RAW, b"\x02").p == F(1, 4)
    restricted = replace(uneven, swaps=1)
    assert enumerate_null(restricted, X, RAW, b"\x02").p == F(1, 4)
    with pytest.raises(ValueError, match="INVALID_PROCEDURE"):
        enumerate_null(restricted, X, RAW, b"\x00")
    tied = replace(X, values=((4, 1), *X.values[1:]))
    assert enumerate_null(law, tied, RAW, b"\x00").minimum == F(1, 2)
    assert enumerate_null(law, tied, RAW, b"\x00").p == F(1, 2)


def test_finite_draw_rule_and_partial_null() -> None:
    ref = enumerate_null(Law(PAIRS), X, RAW, b"\x00")
    # 3 legal iid draws from Random(1).randrange(4) are 1,0,2.
    assert ref.finite(seed=1, draws=3) == F(2, 4)
    assert ref.finite(seed=1, draws=1) == F(1, 2)
    unequal = Law((replace(PAIRS[0], exchange=F(1, 3)), PAIRS[1]))
    with pytest.raises(ValueError, match="INVALID_PROCEDURE"):
        enumerate_null(unequal, X, RAW, b"\x00").finite(seed=1, draws=3)
    shifted = replace(X, values=tuple((x, n * 1000) for x, n in X.values))
    assert enumerate_null(Law(PAIRS), shifted, RAW, b"\x00") == ref
    for bad in (
        replace(RAW, normalization="library_total"),
        replace(RAW, labels="learned"),
        replace(RAW, inclusion="largest_response"),
        replace(RAW, offsets="estimated"),
        replace(RAW, interference_free=False),
        replace(RAW, randomized=False),
        replace(RAW, claim="directional"),
        replace(RAW, nuisance="refit"),
    ):
        with pytest.raises(ValueError, match="INVALID_PROCEDURE"):
            enumerate_null(Law(PAIRS), shifted, bad, b"\x00")
    for mask in (b"", b"\x04", b"\x00\x00"):
        with pytest.raises(ValueError):
            enumerate_null(Law(PAIRS), X, RAW, mask)


def test_eight_flip_resolution_and_claim_scope() -> None:
    pairs = tuple(Pair(str(i), f"a{i}", f"b{i}") for i in range(8))
    keys = tuple(k for p in pairs for k in (p.first, p.second))
    # Observed differences are +1, but unseen potential outcomes can reverse the average.
    x = Matrix(keys, ("test",), ((2,), (1,)) * 8)
    law = Law(pairs)
    ref = enumerate_null(law, x, RAW, b"\0")
    assert ref.p == ref.minimum == F(1, 256)
    assert ref.claim == "fisher_sharp_null"
    assert cutoff(50_000_000, 20_000) == F(1, 500_000)
    assert law.attainable(50_000_000, 1)
    assert not law.attainable(50_000_000, 20_000, draws=1_000_000)
    assert not law.attainable(50_000_000, 1, draws=10)
    for bad in (0, -1, True, 1_000_000_001):
        with pytest.raises(ValueError):
            cutoff(bad, 1)


def test_adjustment_missing_estimates_and_full_family() -> None:
    family = Family(("a", "b", "c", "d", "e"))
    a, b, c, d, e = family.hypotheses()
    rows = (
        Fit(a, F(1, 256), F(2)),
        Fit(b, F(3, 256), F(1)),
        Fit(c, None, None, "failed", "SINGULAR"),
        Fit(d, None, None, "filtered", "FILTERED"),
        Fit(e, None, None, "unavailable", "UNAVAILABLE"),
    )
    result = adjust(family, rows, 50_000_000)
    assert [(r.q, r.holm, r.reject) for r in result[:2]] == [
        (F(5, 256), F(5, 256), True),
        (F(15, 512), F(12, 256), False),
    ]
    assert all(r.q is r.holm is None and not r.reject for r in result[2:])
    for invalid in (
        rows[:-1],
        rows[::-1],
        rows[:4] + rows[:1],
        (*rows, rows[-1]),
        (*rows[:2], replace(rows[2], p=F(1)), *rows[3:]),
    ):
        with pytest.raises(ValueError):
            adjust(family, invalid, 50_000_000)
    expanded = replace(
        family,
        populations=("B", "T"),
        times=("1", "2"),
        contrasts=("a", "b"),
        directions=("positive", "negative"),
    )
    assert len(set(expanded.hypotheses())) == 80


def test_inclusive_exact_decision_no_float_rescue() -> None:
    f = Family(("a",))
    p = F(1, 250)
    above = p + F(1, 10**25)
    assert float(p) == float(above)

    def decision(value: F) -> bool:
        return adjust(f, (Fit(f.hypotheses()[0], value, F(0)),), 5_000_000)[0].reject

    assert decision(p) and not decision(above)


def test_candidate_cannot_supply_its_own_probability_or_claim() -> None:
    from evals.reference.randomization import Challenge, Submission, grade_paired

    pairs = tuple(Pair(str(i), f"a{i}", f"b{i}") for i in range(8))
    keys = tuple(k for pair in pairs for k in (pair.first, pair.second))
    family = Family(("signal", "null"))
    # A receives active 2 vs unseen control 12. B receives control 1 vs unseen active 2.
    # The average causal contrast is negative in every pair despite the upper-tail rejection.
    assert (2 - 12) + (2 - 1) < 0
    x = Matrix(keys, family.features, ((2, 5), (1, 5)) * 8)
    case = Challenge(Law(pairs), x, b"\0", family, 50_000_000)
    signal, null = family.hypotheses()
    rows = adjust(family, (Fit(signal, F(1, 256), F(1)), Fit(null, F(1), F(0))), 50_000_000)
    assert rows[0].reject and not rows[1].reject
    traces = tuple(enumerate_null(case.law, x, Pipeline(k), b"\0") for k in family.features)
    proposed = Submission(traces, rows, "fisher_sharp_null")
    grade_paired(case, proposed)
    reordered = Matrix(keys, ("null", "signal"), ((5, 2), (5, 1)) * 8)
    grade_paired(replace(case, x=reordered), proposed)
    for corrupt in (
        replace(x, features=("signal", "signal")),
        replace(x, features=("signal", "other")),
        replace(x, features=("null", "signal")),
        replace(x, features=("signal",)),
        replace(x, features=("signal", "null", "extra")),
    ):
        with pytest.raises(ValueError):
            grade_paired(replace(case, x=corrupt), proposed)
    with pytest.raises(ValueError):
        grade_paired(replace(case, family=replace(family, times=("other",))), proposed)
    for bad in (
        replace(proposed, claim="directional"),
        replace(proposed, claim="equivalence"),
        replace(proposed, traces=traces[::-1]),
        replace(proposed, decisions=rows[:1]),
        replace(proposed, decisions=(replace(rows[0], holm=F(0)), rows[1])),
        replace(proposed, traces=(replace(traces[0], p=F(0)), traces[1])),
        replace(
            proposed,
            traces=(
                replace(traces[0], pipeline=Pipeline("signal", normalization="library_total")),
                traces[1],
            ),
        ),
    ):
        with pytest.raises(ValueError):
            grade_paired(case, bad)
    with pytest.raises(ValueError, match="RESOLUTION_UNATTAINABLE"):
        grade_paired(replace(case, allocation_ppb=5_000_000), proposed)
    with pytest.raises(ValueError, match="RESOLUTION_UNATTAINABLE"):
        grade_paired(replace(case, x=replace(x, values=((1, 5),) * 16)), proposed)
    with pytest.raises(ValueError, match="INVALID_PROCEDURE"):
        grade_paired(replace(case, law=replace(case.law, swaps=1)), proposed)


def test_t00_public_roster_replay_and_partial_null_counterexample() -> None:
    import json

    root = Path(__file__).resolve().parents[3]
    vectors = json.loads((root / "contracts/v3/vectors.json").read_bytes())
    roster = vectors["records"]["roster"]["envelope"]["payload"]["pairs"]
    law = Law(tuple(Pair(**p) for p in roster))
    keys = tuple(k for p in law.pairs for k in (p.first, p.second))
    counts = Matrix(keys, ("test", "other"), ((2, 0), (1, 0)) * 8)
    ref = enumerate_null(law, counts, RAW, b"\x02")
    assert (ref.observed, ref.p) == (F(6, 8), F(9, 256))
    shifted = replace(counts, values=((2, 1000), (1, 0)) * 8)
    assert enumerate_null(law, shifted, RAW, b"\x02") == ref
    # Normalizing the unchanged endpoint by the responding library total loses invariance.
    assert F(2, 2 + 1000) - F(1, 1) != F(2, 2) - F(1, 1)
    with pytest.raises(ValueError):
        enumerate_null(law, shifted, replace(RAW, normalization="total"), b"\x02")
    with pytest.raises(ValueError):
        enumerate_null(replace(law, pairs=(law.pairs[1], *law.pairs[1:])), counts, RAW, b"\x02")


def test_independent_specimens_are_not_technical_aliquots() -> None:
    repeated = (replace(LIBRARIES[0], specimen="new"), *LIBRARIES[1:])
    with pytest.raises(ValueError, match="UNIT_UNVERIFIED"):
        aggregate(COUNTS, CELLS, repeated)


def test_nine_pair_assignment_byte_order_and_padding() -> None:
    pairs = tuple(Pair(str(i), f"a{i}", f"b{i}") for i in range(9))
    keys = tuple(k for p in pairs for k in (p.first, p.second))
    # Eight differences of 1, followed by one difference of 10.
    x = Matrix(keys, ("test",), ((1,), (0,)) * 8 + ((10,), (0,)))
    ninth = enumerate_null(Law(pairs), x, RAW, bytes([0, 1]))
    first = enumerate_null(Law(pairs), x, RAW, bytes([1, 0]))
    assert len(ninth.support) == 512
    assert (ninth.observed, ninth.p) == (F(-2, 9), F(257, 512))
    assert (first.observed, first.p) == (F(16, 9), F(9, 512))
    for bad in (bytes([0]), bytes([0, 1, 0]), bytes([0, 2]), bytes([1, 128])):
        with pytest.raises(ValueError, match="INVALID_PROCEDURE"):
            enumerate_null(Law(pairs), x, RAW, bad)
