"""Independent partition perturbations, overlap and exact allocation controls."""

from dataclasses import replace
from fractions import Fraction
from itertools import product

import pytest

from devharness.bio.selection.policy import Influence, check_independence, check_resolution
from devharness.custody.v3.authority.identity import Cohort
from devharness.custody.v3.codec import Refusal

from ..contracts.make_vectors import uid
from ..custody.fixtures import CODEC

D = Cohort(uid(301), (uid(302),), (uid(303),), ("d" * 64,), "known")
P = Cohort(uid(401), (uid(402),), (uid(403),), ("a" * 64,), "known")
RAW = (Influence("left", D.partition_id), Influence("right", P.partition_id))


def test_a35_exact_eight_pair_oracle() -> None:
    masks = list(product((0, 1), repeat=8))
    assert len(masks) == 256
    assert Fraction(1, len(masks)) < Fraction(4, 100 * 2)
    check_resolution(8, 50_000_000, 2)
    assert Fraction(1, len(masks)) > Fraction(4, 100 * 20_000)
    with pytest.raises(Refusal, match="RESOLUTION_UNATTAINABLE"):
        check_resolution(8, 50_000_000, 20_000)


@pytest.mark.parametrize("field", ["units", "relationships", "provenance"])
def test_a06_cannot_rename_history(field: str) -> None:
    check_independence(CODEC, (D, P), RAW, P.partition_id)
    with pytest.raises(Refusal):
        check_independence(
            CODEC, (D, replace(P, **{field: getattr(D, field)})), RAW, P.partition_id
        )


def centered(left: int, right: int, *, shared: bool) -> tuple[int, int]:
    if shared:
        return 2 * left - (left + right), 2 * right - (left + right)
    return left, right


@pytest.mark.parametrize("role", ["fit", "labels", "features", "annotations", "nuisance"])
def test_a30_two_way_influence(role: str) -> None:
    for shared in (False, True):
        baseline = centered(4, 9, shared=shared)
        assert (centered(5, 9, shared=shared)[1] != baseline[1]) is shared
        assert (centered(4, 8, shared=shared)[0] != baseline[0]) is shared
    for part, parent in ((D, "right"), (P, "left")):
        cross = Influence(
            "transform",
            part.partition_id,
            fit=(parent,) if role == "fit" else (),
            labels=(parent,) if role == "labels" else (),
            features=(parent,) if role == "features" else (),
            annotations=(parent,) if role == "annotations" else (),
            nuisance=(parent,) if role == "nuisance" else (),
        )
        with pytest.raises(Refusal, match="EXPOSURE_UNSAFE"):
            check_independence(CODEC, (D, P), (*RAW, cross), P.partition_id)


def test_a11_whole_data_labels_and_missing_diagnostics() -> None:
    labels = Influence("clusters", D.partition_id, fit=("left", "right"))
    fold = Influence("fold", D.partition_id, labels=("clusters",), split=True)
    for history in ((*RAW, labels, fold), (*RAW, replace(fold, labels=(), diagnostic=False))):
        with pytest.raises(Refusal, match="EXPOSURE_UNSAFE"):
            check_independence(CODEC, (D, P), history, P.partition_id)
