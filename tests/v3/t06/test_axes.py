from itertools import permutations

import pytest

from devharness.bio.measurement_v3.model import permutation
from devharness.custody.v3.codec import Refusal


def test_keyed_alignment() -> None:
    target = ("a", "b", "c")
    for source in permutations(target):
        assert tuple(source[i] for i in permutation(target, source)) == target
    for bad in (("a", "a", "c"), ("a", "b"), (*target, "d"), ("a", "b", "x")):
        with pytest.raises(Refusal, match="KEY_MISMATCH"):
            permutation(target, bad)
