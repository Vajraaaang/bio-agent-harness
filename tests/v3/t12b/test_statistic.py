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


def test_varying_path() -> None:
    # Centered (-1,2,-1), edge product sum -4, energy 6.
    result = pattern(KEYS, PATH, {"a": 0.0, "b": 3.0, "c": 0.0})
    assert result.status == "estimated" and result.reason is None
    assert result.moran_i == pytest.approx(-1, abs=1e-10)
    assert result.reference_mean == -0.5
