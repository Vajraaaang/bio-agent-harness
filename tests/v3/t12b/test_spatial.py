from decimal import Decimal
from pathlib import Path

import pytest
from devharness.bio.methods.spatial import analyze

from devharness.custody.v3.codec import Refusal

from ..custody.fixtures import CODEC
from .fixtures import experiment


def test_a14d_reused_frames(tmp_path: Path) -> None:
    live = experiment(tmp_path, sections=12)
    result = analyze(CODEC, live, live.key).report
    assert len(result.donors) == 3
    assert result.section_count == len(result.frames) == 12
    for i, frame in enumerate(result.frames):
        assert frame.edges == tuple((f"L{i}:{n}", f"L{i}:{n + 1}") for n in range(3))
        assert len(frame.spots) == 4
        assert len(frame.components) == 1
    assert result.clinical_release_allowed is False
    assert result.between_donor_evidence is None


def test_a14d_missing_frame(tmp_path: Path) -> None:
    live = experiment(tmp_path, sections=2)
    live.change(frames=live.design.frames[:1])
    with pytest.raises(Refusal, match="DESIGN_MISMATCH"):
        analyze(CODEC, live, live.key)


@pytest.mark.parametrize("layer", ["counts", "X"])
def test_a14e_positive_x(tmp_path: Path, layer: str) -> None:
    live = experiment(tmp_path, layer=layer)
    result = analyze(CODEC, live, live.key).report
    assert result.layer == layer
    assert result.normalization == ("none" if layer == "X" else "library_size")
    for i, spot in enumerate(result.frames[0].spots):
        assert spot.key == f"L0:{i}"
        assert spot.values
        if layer == "X":
            assert spot.values[0] == live.logged[i][0]
        else:
            expected = (1 + Decimal(10000 * (1 + i)) / (6 + i)).ln()
            assert spot.values[0] == pytest.approx(float(expected), rel=0, abs=1e-12)


def test_a14e_unknown_scale(tmp_path: Path) -> None:
    live = experiment(tmp_path)
    live.change(scale="unknown")
    with pytest.raises(Refusal, match="UNSUPPORTED_SCALE"):
        analyze(CODEC, live, live.key)
