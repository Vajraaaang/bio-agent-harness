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


@pytest.mark.parametrize("targets", [("a",), ("a", "b"), ("b", "a")])
def test_circular_targets_preserve_original_program(
    tmp_path: Path, targets: tuple[str, ...]
) -> None:
    host = study(tmp_path)
    program = host.pins.program.model_copy(update=dict(targets=targets))
    result = run(host, program=program).report
    assert not result.independent
    for candidate in result.candidates:
        for panel in candidate.panels:
            summary = panel.programs
            assert summary and summary.scope == "descriptive_association_only"
            assert summary.curated_targets == targets and summary.members == ("a", "b")
            assert summary.motif_hit_frequency_ratio == 1.25
            for donor in summary.donors:
                assert donor.network_association is None
                assert "regulator_target_overlap" in donor.missing
                assert "constant_profile" not in donor.missing
                assert ("unresolved_sender_or_recipient" in donor.missing) == (
                    donor.candidate_interaction is None
                )


@pytest.mark.parametrize("targets", [("G",), ("R",), ("R", "G")])
@pytest.mark.parametrize("variant", ["base", "constant", "no_recipient"])
def test_conditional_donor_arithmetic(targets: tuple[str, ...], variant: str) -> None:
    """C02-06 supplies normalized points and predicted labels at the summary boundary."""
    from math import log1p
    from unittest.mock import Mock

    from devharness.bio.methods.representations.fit import Point
    from devharness.bio.methods.representations.inputs import Program
    from devharness.bio.methods.representations.programs import describe

    trace = Mock()
    trace.application.design.features = trace.application.design.included = ("R", "G", "L", "P")
    trace.study.states = ("S", "T")
    trace.study.program = Program(
        reference="a" * 64,
        members=("G", "L"),
        regulator="R",
        targets=targets,
        motif_hits=("G", "P"),
        ligand="L",
        receptor="P",
    )
    points = []
    for i, (r, g, ligand, p) in enumerate(((0, 1, 1, 1), (1, 0, 3, 1), (3, 7, 1, 3), (7, 3, 3, 7))):
        state = "S" if r < 3 or variant == "no_recipient" else "T"
        counts = (r, 1 if variant == "constant" else g, ligand, p)
        points.append(
            Point(
                key=str(i),
                unit="D",
                batch="A",
                collection_reference=None,
                normalized=tuple(map(log1p, counts)),
                coordinates=(),
                predicted=state,
                inferred_order=None,
                known_state=state,
            )
        )
    result = describe(trace, tuple(points))
    trace.stage.assert_called_once_with(
        "program", "annotate", trace.study.program.model_dump(mode="json")
    )
    assert result.curated_targets == targets and result.motif_hit_frequency_ratio == 1
    (donor,) = result.donors
    assert donor.observations == 4
    if variant != "constant":
        assert donor.program_mean == pytest.approx(1.5 * log(2), abs=1e-10)
    if "R" in targets:
        assert donor.network_association is None and "regulator_target_overlap" in donor.missing
    elif variant == "constant":
        assert donor.network_association is None and "constant_profile" in donor.missing
    else:
        assert donor.network_association == pytest.approx(0.6, abs=1e-10)
    if variant == "no_recipient":
        assert (
            donor.candidate_interaction is None
            and "unresolved_sender_or_recipient" in donor.missing
        )
    else:
        assert donor.candidate_interaction == pytest.approx(3.75 * log(2) ** 2, abs=1e-10)
