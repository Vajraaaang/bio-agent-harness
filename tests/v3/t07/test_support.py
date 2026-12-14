from fractions import Fraction
from itertools import product

import pytest

from devharness.bio.estimands.evidence import DesignRefusal
from devharness.bio.estimands.support import Pair, PairedLaw, screen


def law(n: int = 8) -> PairedLaw:
    return PairedLaw(
        pairs=tuple(
            Pair(unit=f"u{i}", block=f"b{i}", first=f"k{i}a", second=f"k{i}b") for i in range(n)
        )
    )


def test_blind_resolution() -> None:
    result = screen(law(), 50_000_000, 5)
    expected = {
        bytes([sum(bit << j for j, bit in enumerate(bits))]): Fraction(1, 256)
        for bits in product(range(2), repeat=8)
    }
    assert dict(result.assignments()) == expected
    assert result.minimum == Fraction(1, 256)
    assert result.cutoff == Fraction(1, 125)
    with pytest.raises(DesignRefusal, match="^RESOLUTION_UNATTAINABLE$") as failure:
        screen(law(), 50_000_000, 20_000)
    assert "1/500000" in failure.value.condition


@pytest.mark.parametrize("field", ["unit", "block", "first", "second"])
def test_reused_member_or_relationship(field: str) -> None:
    pairs = law().pairs
    invalid = pairs[0].model_copy(update={field: getattr(pairs[-1], field)})
    with pytest.raises(DesignRefusal):
        screen(PairedLaw(pairs=(invalid, *pairs[1:])), 50_000_000, 5)


@pytest.mark.parametrize("size", [True, 0, -1, 2**53])
def test_invalid_size(size: int) -> None:
    with pytest.raises(DesignRefusal, match="FAMILY_MISMATCH"):
        screen(law(), 50_000_000, size)


def test_boundary_inclusive_and_padded_masks() -> None:
    assert screen(law(), 39_062_500, 8).cutoff == Fraction(1, 256)
    assert screen(law(), 4_882_813, 1).minimum == Fraction(1, 256)
    with pytest.raises(DesignRefusal, match="RESOLUTION_UNATTAINABLE"):
        screen(law(), 4_882_812, 1)
    resolution = screen(law(9), 5_000_000, 2)
    assert list(dict(resolution.assignments())) == [bytes((i % 256, i // 256)) for i in range(512)]
    with pytest.raises(DesignRefusal, match="UNSUPPORTED_DESIGN"):
        screen(law(17), 5_000_000, 2)
