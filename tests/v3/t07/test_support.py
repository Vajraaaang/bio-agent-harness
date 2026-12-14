from fractions import Fraction
from itertools import product

import pytest

from devharness.bio.estimands.support import Pair, PairedLaw, screen
from devharness.custody.v3.codec import Refusal


def law(n: int = 8) -> PairedLaw:
    return PairedLaw(
        pairs=tuple(
            Pair(unit=f"u{i}", block=f"b{i}", first=f"k{i}a", second=f"k{i}b")
            for i in range(n)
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
    with pytest.raises(Refusal, match="^RESOLUTION_UNATTAINABLE$") as failure:
        screen(law(), 50_000_000, 20_000)
    assert "1/500000" in failure.value.condition
