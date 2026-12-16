"""P2-06 checks the helper independently of the spatial input reader."""

import pytest

from devharness.bio.methods.spatial.statistic import pattern
from devharness.custody.v3.codec import Refusal

KEYS = ("a", "b", "c")
PATH = (("a", "b"), ("b", "c"))


@pytest.mark.parametrize(
    "values", [(-1.0,) * 3, (-1.0, 0.0, 1.0), (float("inf"),) * 3, (float("nan"),) * 3]
)
def test_unsupported_scale(values: tuple[float, ...]) -> None:
    with pytest.raises(Refusal, match="UNSUPPORTED_SCALE"):
        pattern(KEYS, PATH, dict(zip(KEYS, values, strict=True)))


def test_negative_isolate() -> None:
    with pytest.raises(Refusal, match="UNSUPPORTED_SCALE"):
        pattern(("a",), (), {"a": -1.0})


@pytest.mark.parametrize("value", [0.0, 2.0])
def test_constant(value: float) -> None:
    result = pattern(KEYS, PATH, dict.fromkeys(KEYS, value))
    assert result.status == "unavailable" and result.reason == "constant"
    assert result.moran_i is None and result.reference_mean is None


@pytest.mark.parametrize("peak", [1e-153, 1.0, 3.0])
def test_varying_path(peak: float) -> None:
    # For peak 3, centered (-1,2,-1), edge product sum -4, energy 6.
    result = pattern(KEYS, PATH, {"a": 0.0, "b": peak, "c": 0.0})
    assert result.status == "estimated" and result.reason is None
    assert result.moran_i == pytest.approx(-1, abs=1e-10)
    assert result.reference_mean == -0.5


@pytest.mark.parametrize(
    "values",
    [
        (0.0, 1e-200, 0.0),  # squared deviations underflow
        (0.0, 3e-162, 0.0),  # subnormal energy can yield a spurious zero
        (0.0, 4e-162, 0.0),
        (0.0, 6e-162, 0.0),
        (0.0, 1e200, 0.0),  # squared deviations overflow
        (0.0, 1.8e154, 0.0),  # finite squares overflow in the sum
        (0.0, 1e308, 1e308),  # overflow while centering
    ],
)
def test_unresolved_arithmetic(values: tuple[float, ...]) -> None:
    result = pattern(KEYS, PATH, dict(zip(KEYS, values, strict=True)))
    assert result.status == "unavailable" and result.reason == "unresolved"
    assert result.moran_i is None and result.reference_mean is None
