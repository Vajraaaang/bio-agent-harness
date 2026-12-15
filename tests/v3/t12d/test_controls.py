"""Prespecified numerical controls, independent of the implementation."""

from pathlib import Path

import pytest

from devharness.bio.methods.representations.adapter import compare, freeze
from devharness.custody.v3.codec import Refusal

from ..custody.fixtures import CODEC
from .fixtures import study


def test_a14h_collapse_cannot_win(tmp_path: Path) -> None:
    host = study(tmp_path)
    result = compare(CODEC, host, freeze(CODEC, host).digest)
    assert result.report.winner == "batch_center"
    control, centered, pooled = result.report.candidates
    assert control.error is not None and control.error > 0.25
    assert centered.error == pytest.approx(0, abs=1e-10)
    assert pooled.error == pytest.approx(0, abs=1e-10)
    assert "conservation" in pooled.reasons
    assert "collapse" in pooled.reasons
    assert pooled.decision == "rejected"
    assert result.report.clinical_release_allowed is False


def test_a14h_tie(tmp_path: Path) -> None:
    host = study(tmp_path, batch=False)
    report = compare(CODEC, host, freeze(CODEC, host).digest).report
    assert report.winner is None
    assert [c.decision for c in report.candidates] == ["tied", "tied", "rejected"]


def test_changed_freeze_refuses(tmp_path: Path) -> None:
    host = study(tmp_path)
    with pytest.raises(Refusal, match="INPUT_MISMATCH"):
        compare(CODEC, host, "0" * 64)


def test_a14h_projected_away_rare_state(tmp_path: Path) -> None:
    host = study(tmp_path, changes=("erased", "erased"), states=("early", "late", "rare"))
    result = compare(CODEC, host, freeze(CODEC, host).digest)
    assert result.report.winner is None
    centered = result.report.candidates[1]
    assert centered.error == pytest.approx(0, abs=1e-10)
    assert "conservation" in centered.reasons and "held_out_recall" in centered.reasons
    assert "collapse" not in centered.reasons
    assert all(p.retention == 0 for p in centered.panels)
