from math import log
from pathlib import Path

import pytest

from .fixtures import study
from .test_influence import run


def test_order_and_noncausal_programs(tmp_path: Path) -> None:
    host = study(tmp_path)
    report = run(host).report
    reverse = run(host, states=("late", "early")).report
    panel = report.candidates[1].panels[0]
    for i, r in enumerate(panel.points):
        assert r.inferred_order == pytest.approx(i % 2, abs=1e-10)
        assert r.collection_reference is None
        assert r.predicted == r.known_state
        z = reverse.candidates[1].panels[0].points[i]
        assert z.inferred_order == pytest.approx(1 - i % 2, abs=1e-10)
    programs = panel.programs
    assert programs and programs.scope == "descriptive_association_only"
    assert programs.curated_targets == ("b", "c")
    assert programs.motif_hits == ("b", "d")
    assert programs.motif_hit_frequency_ratio == 1.25
    assert programs.sender == "early" and programs.recipient == "late"
    assert len(programs.donors) == 4
    for i, summary in enumerate(programs.donors):
        extra = (i % 2) * log(4)
        assert summary.network_association == pytest.approx(-1, abs=1e-10)
        assert summary.program_mean == pytest.approx((log(4) + log(32)) / 2 + extra, abs=1e-10)
        assert summary.candidate_interaction == pytest.approx((log(32) + extra) ** 2, abs=1e-10)
    pooled = report.candidates[2].panels[0]
    assert all(p.predicted is None and p.inferred_order is None for p in pooled.points)
    assert pooled.programs
    for summary in pooled.programs.donors:
        assert summary.candidate_interaction is None
        assert "unresolved_sender_or_recipient" in summary.missing


@pytest.mark.parametrize("case", ["absent", "composition", "unstable", "flat"])
def test_a14h_adverse_states_and_recovery(tmp_path: Path, case: str) -> None:
    report = run(study(tmp_path, changes=(case, ""))).report
    assert report.winner is None
    assert len(report.candidates) == 3
    centered = report.candidates[1].panels[0]
    if case == "absent":
        assert centered.failure == "missing_state_batch" and centered.error is None
    if case == "composition":
        assert centered.error == pytest.approx(0.75, abs=1e-10)
        assert "batch_error" in report.candidates[1].reasons
    if case == "unstable":
        assert "missing_training_state_batch" == centered.failure
        assert any(f.failure == "missing_training_state" for f in centered.folds)
    if case == "flat":
        assert centered.failure == "missing_reference_gap" and centered.programs
        assert all(x.network_association is None for x in centered.programs.donors)
        assert "collapse" in centered.reasons
