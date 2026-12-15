"""A14e measurement and null checks using independent calculations."""

from decimal import Decimal
from math import nan
from pathlib import Path

import h5py
import numpy as np
import pytest

from devharness.bio.methods.spatial import analyze
from devharness.custody.v3.codec import Refusal

from ..custody.fixtures import CODEC
from .fixtures import experiment
from .oracle import moran


@pytest.mark.parametrize("sparse", [False, True])
@pytest.mark.parametrize("layer", ["counts", "X"])
def test_a14e_exact_layer_and_permutation_mean(tmp_path: Path, sparse: bool, layer: str) -> None:
    rows = ((0, 7), (2, 3), (4, 0), (9, 8))
    live = experiment(tmp_path, counts=rows, sparse=sparse, layer=layer)
    live.change(features=("b", "a"))
    analysis = analyze(CODEC, live, live.key)
    group = analysis.report.frames[0]
    assert analysis.report.feature_columns == (0, 1)
    assert [s.source_row for s in group.spots] == [3, 2, 1, 0]
    assert [s.depth for s in group.spots] == list(map(sum, rows))
    expected = []
    for i, row in enumerate(rows):
        values = tuple(float((1 + Decimal(10000 * n) / sum(row)).ln()) for n in reversed(row))
        if layer == "counts":
            assert group.spots[i].values == pytest.approx(values, abs=1e-12, rel=0)
        else:
            values = live.logged[i][::-1]
            assert group.spots[i].values == values
        expected.append(values)
    (component,) = group.components
    matrix = ((0, 1, 0, 0), (1, 0, 1, 0), (0, 1, 0, 1), (0, 0, 1, 0))
    columns = [tuple(map(float, map(sum, rows))), *zip(*expected, strict=True)]
    for series, pattern in zip(columns, (component.depth, *component.patterns), strict=True):
        observed, reference = moran(series, matrix)
        assert pattern.status == "estimated" and pattern.reason is None
        assert pattern.moran_i == pytest.approx(observed, abs=1e-12, rel=0)
        assert pattern.reference_mean == pytest.approx(reference, abs=1e-12, rel=0)


def test_a14e_preserves_supplied_values(tmp_path: Path) -> None:
    def within_tolerance(root: h5py.File) -> None:
        root["X"][3, 1] *= 1 + 5e-13

    live = experiment(tmp_path, layer="X", mutate=within_tolerance)
    spot = analyze(CODEC, live, live.key).report.frames[0].spots[0]
    assert spot.values and spot.values[0] == live.logged[0][0] * (1 + 5e-13)


def test_a14e_raw_ignores_unselected_x(tmp_path: Path) -> None:
    def incompatible(root: h5py.File) -> None:
        root["X"][:] = nan

    live = experiment(tmp_path, mutate=incompatible)
    live.change(features=("a",))
    result = analyze(CODEC, live, live.key).report
    assert result.feature_columns == (1,)
    for i, s in enumerate(result.frames[0].spots):
        assert s.values == pytest.approx(
            (float((1 + Decimal(10000 * (1 + i)) / (6 + i)).ln()),), abs=1e-12, rel=0
        )


@pytest.mark.parametrize(
    "trap",
    [
        "missing",
        "double_log",
        "nonfinite",
        "negative",
        "unselected_gene",
        "float32",
        "unknown",
        "duplicate_declaration",
        "wrong_target",
        "wrong_transform",
        "uns",
        "sparse_child",
        "positive_zero",
    ],
)
def test_a14e_rejects_x_without_fallback(tmp_path: Path, trap: str) -> None:
    def invalid(root: h5py.File) -> None:
        x = root["X"]
        if trap == "missing":
            del root["X"]
        elif trap == "double_log":
            x[:] = np.log1p(x[:])
        elif trap == "unknown":
            del x.attrs["scale"]
        elif trap == "wrong_target":
            x.attrs["target_sum"] = 10000
        elif trap == "wrong_transform":
            x.attrs["transformation"] = "log2"
        elif trap == "duplicate_declaration":
            x.attrs["declared_scale"] = "counts"
        elif trap == "uns":
            root.create_dataset("uns/scale", data="counts")
        elif trap == "sparse_child":
            x["data"].attrs["transformation"] = "scaled"
        elif trap == "float32":
            data, attrs = x[:], dict(x.attrs)
            del root["X"]
            root.create_dataset("X", data=data.astype(np.float32)).attrs.update(attrs)
        else:
            x[0, 0] = {
                "nonfinite": nan,
                "negative": -1,
                "unselected_gene": 1.0,
                "positive_zero": 1e-20,
            }[trap]

    live = experiment(
        tmp_path,
        layer="X",
        mutate=invalid,
        sparse=trap == "sparse_child",
        counts=((1, 3), (2, 3), (3, 3), (4, 0)),
    )
    live.change(features=("a",))
    with pytest.raises(
        Refusal, match="INPUT_MISMATCH" if trap == "missing" else "UNSUPPORTED_SCALE"
    ):
        analyze(CODEC, live, live.key)


@pytest.mark.parametrize(
    "bad",
    [
        {"layer": "X"},
        {"layer": "guess"},
        {"scale": "log_normalized"},
        {"target_sum": 0},
        {"scale": "continuous"},
        {"scale": "expected"},
    ],
)
def test_a14e_reject_before_access(tmp_path: Path, bad: dict[str, object]) -> None:
    live = experiment(tmp_path)
    live.change(**bad)
    with pytest.raises(Refusal, match="UNSUPPORTED_SCALE"):
        analyze(CODEC, live, live.key)
    assert live.reads == 0


def test_a14e_checked_python_integer_sums(tmp_path: Path) -> None:
    live = experiment(tmp_path, counts=((1, 1), (2, 3), (1, 4), (2**64 - 1, 5)))
    with pytest.raises(Refusal, match="COUNT_ANCESTRY"):
        analyze(CODEC, live, live.key)


def test_a14e_preserves_empty_and_uninformative_components(tmp_path: Path) -> None:
    live = experiment(tmp_path, layer="X", sparse=True, counts=((1, 1), (2, 2), (0, 0), (3, 3)))
    group = analyze(CODEC, live, live.key).report.frames[0]
    assert group.included == 3
    assert group.spots[2].excluded == ("empty",) and group.spots[2].values is None
    assert group.edges == (("L0:0", "L0:1"),)
    assert [c.depth.reason for c in group.components] == ["complete_graph", "isolate"]
    assert all(
        p.status == "unavailable" and p.moran_i is p.reference_mean is None
        for c in group.components
        for p in c.patterns
    )


def test_a14e_constant_feature_is_missing(tmp_path: Path) -> None:
    live = experiment(tmp_path, counts=((1, 1), (2, 2), (3, 3), (4, 4)))
    component = analyze(CODEC, live, live.key).report.frames[0].components[0]
    assert component.depth.status == "estimated"
    assert all(p.reason == "constant" and p.moran_i is None for p in component.patterns)


def test_a14e_malformed_sparse_shape(tmp_path: Path) -> None:
    def malformed(root: h5py.File) -> None:
        root["X"].attrs["shape"] = 8

    live = experiment(tmp_path, layer="X", sparse=True, mutate=malformed)
    with pytest.raises(Refusal, match="INPUT_MISMATCH"):
        analyze(CODEC, live, live.key)


def test_a14e_reject_array_as_scale(tmp_path: Path) -> None:
    def malformed(root: h5py.File) -> None:
        root["X"].attrs["scale"] = ["log_normalized"]

    live = experiment(tmp_path, layer="X", mutate=malformed)
    with pytest.raises(Refusal, match="UNSUPPORTED_SCALE"):
        analyze(CODEC, live, live.key)


def test_a14e_constant_under_input_tolerance(tmp_path: Path) -> None:
    def jitter(root: h5py.File) -> None:
        root["X"][0, 0] *= 1 + 1e-13

    live = experiment(tmp_path, layer="X", counts=((1, 1), (2, 2), (3, 3), (4, 4)), mutate=jitter)
    pattern = analyze(CODEC, live, live.key).report.frames[0].components[0].patterns[1]
    assert pattern.reason == "unresolved" and pattern.moran_i is None
