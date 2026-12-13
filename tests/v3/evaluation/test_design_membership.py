"""A12 standalone design membership, with valid identities throughout."""

from dataclasses import replace
from typing import cast

import pytest
from evals.reference.design import Cell, Group, Library, Matrix, Sum, aggregate, design

UNITS = tuple(f"donor{i}" for i in range(8))
KEYS = tuple((u, arm, "day", "T") for u in UNITS for arm in ("control", "active"))
BASE = {k: Sum(((f"lib{i}", "bc"),), (1,), "site") for i, k in enumerate(KEYS)}


def test_explicit_sums_match_aggregate_and_keep_order() -> None:
    expected = design(dict(reversed(BASE.items())), UNITS, "day", "T", paired=True)
    assert expected.ordered == KEYS
    assert (expected.n, expected.rank, expected.df, expected.condition) == (8, 9, 7, 1)
    assert expected.contrast == (0,) * 8 + (1,)
    assert expected.matrix == tuple(
        (*tuple(float(i == j) for j in range(8)), sign) for i in range(8) for sign in (-0.5, 0.5)
    )
    libs = tuple(
        Library(f"lib{i}", u, u, u, arm, time, "site") for i, (u, arm, time, _) in enumerate(KEYS)
    )
    cells = tuple(Cell(lib.key, "bc", "T") for lib in libs)
    # Same barcode in separate libraries, two cells within one library, and a
    # technical replicate. B comes from the same library with a distinct barcode.
    libs += (replace(libs[0], key="tech"),)
    cells += (Cell("lib0", "bc2", "T"), Cell("tech", "bc", "T"), Cell("lib0", "bc3", "B"))
    raw = Matrix(tuple(c.key for c in cells), ("gene",), ((1,),) * 16 + ((2,), (3,), (0,)))
    direct = BASE | {
        KEYS[0]: Sum((("lib0", "bc"), ("lib0", "bc2"), ("tech", "bc")), (6,), "site"),
        ("donor0", "control", "day", "B"): Sum((("lib0", "bc3"),), (0,), "site"),
    }
    grouped = aggregate(raw, cells[::-1], libs[::-1])
    assert grouped == direct
    assert design(grouped, UNITS, "day", "T", paired=True) == expected
    assert design(direct, UNITS, "day", "T", paired=True) == expected
    wide = {k: replace(v, counts=(0, 2**64 - 1)) for k, v in direct.items()}
    assert design(wide, UNITS, "day", "T", paired=True) == expected


def test_one_cell_cannot_supply_eight_blocks() -> None:
    duplicate = {k: Sum((("one", "bc"),), (1,), "site") for k in KEYS}
    with pytest.raises(ValueError):
        design(duplicate, UNITS, "day", "T", paired=True)


@pytest.mark.parametrize(
    "target",
    [
        KEYS[0],
        KEYS[1],
        KEYS[2],
        ("donor0", "control", "later", "T"),
        ("donor0", "control", "day", "B"),
    ],
)
def test_duplicate_cell_within_or_across_groups(target: Group) -> None:
    sums = BASE | {target: Sum((("new", "bc"), ("lib0", "bc")), (2,), "site")}
    if target == KEYS[0]:
        sums[target] = replace(sums[target], members=(("lib0", "bc"), ("lib0", "bc")))
    with pytest.raises(ValueError):
        design(sums, UNITS, "day", "T", paired=True)


@pytest.mark.parametrize(
    ("target", "batch"),
    [
        (KEYS[2], "site"),
        (KEYS[1], "site"),
        (("donor0", "control", "later", "T"), "site"),
        (("donor0", "control", "day", "B"), "other"),
    ],
)
def test_library_has_one_owner_even_with_distinct_barcodes(target: Group, batch: str) -> None:
    sums = BASE | {target: Sum((("lib0", "distinct"),), (1,), batch)}
    with pytest.raises(ValueError):
        design(sums, UNITS, "day", "T", paired=True)


@pytest.mark.parametrize(
    "counts", [(), (0, 0), (-1,), (2**64,), (1.0,), (True,), (None,), [1], None]
)
@pytest.mark.parametrize("selected", [True, False])
def test_entire_sum_inventory_has_one_positive_count_width(counts: object, selected: bool) -> None:
    target = KEYS[0] if selected else ("donor0", "control", "day", "B")
    sums = BASE | {target: Sum((("other", "bc"),), cast(tuple[int, ...], counts), "site")}
    with pytest.raises(ValueError):
        design(sums, UNITS, "day", "T", paired=True)


def test_independent_design_cannot_reuse_cells() -> None:
    sums = {k: BASE[k] for k in KEYS if (k[0] in UNITS[:4]) == (k[1] == "control")}
    valid = design(sums, UNITS, "day", "T", paired=False)
    assert (valid.n, valid.rank, valid.df) == (8, 2, 6)
    sums[KEYS[2]] = sums[KEYS[0]]
    with pytest.raises(ValueError):
        design(sums, UNITS, "day", "T", paired=False)
