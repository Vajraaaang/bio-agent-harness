"""Adversarial perturbations using independently generated signed matrices."""

from dataclasses import replace
from hashlib import sha256
from math import log
from pathlib import Path

import pytest

from devharness.bio.methods.representations.adapter import Comparison, compare, freeze
from devharness.bio.methods.representations.inputs import Origin
from devharness.custody.v3.codec import Refusal, parse

from ..custody.fixtures import CODEC
from .fixtures import Fixture, digest, study


def run(host: Fixture, **options: object) -> Comparison:
    variant = replace(host, pins=host.pins.model_copy(update=options))
    return compare(CODEC, variant, freeze(CODEC, variant).digest)


def test_a30_intervention_each_direction(tmp_path: Path) -> None:
    base = study(tmp_path / "control")
    alterations = (
        study(tmp_path / "left", changes=("perturb", "")),
        study(tmp_path / "right", changes=("", "perturb")),
    )
    for fit in ("separate", "joint"):
        reference = run(base, fit=fit)
        report = reference.report
        assert not report.independent
        if fit == "joint":
            assert report.winner is None and report.reason == "EXPOSURE_UNSAFE"
        original = report.candidates[1].panels
        for i, modified in enumerate(alterations):
            changed = run(modified, fit=fit).report.candidates[1].panels
            untouched = 1 - i
            # Only training cells changed. Held-out marker coordinates initially
            # equal ±log(8)/2. Adding log(2) to training A shifts its origin.
            for j in (i, untouched):
                x = original[j].points[0]
                y = changed[j].points[0]
                assert x.normalized == y.normalized
                assert x.coordinates == pytest.approx((-log(8) / 2, log(8) / 2), abs=1e-10)
                influence = (0.5 if fit == "joint" else float(j == i)) * log(2)
                assert y.coordinates[0] == pytest.approx(-log(8) / 2 - influence, abs=1e-10)
                assert y.coordinates[1] == pytest.approx(log(8) / 2, abs=1e-10)
                if influence == 0:
                    assert changed[j].points == original[j].points
                else:
                    assert x.inferred_order != y.inferred_order


def test_a30_trace_actual_training_and_refit_rows(tmp_path: Path) -> None:
    host = study(tmp_path)
    result = run(host, fit="joint")
    wire = {r.digest: r for r in result.evidence.records}
    raw = {sha256(x).hexdigest(): x for x in result.evidence.objects}
    panels = result.report.candidates[1].panels
    partitions = [p.partition for p in panels]
    assert len(set(partitions)) == 2
    assert set(wire[result.report.closure].payload["partitions"]) == set(partitions)
    expected = [
        "features",
        "normalization",
        "integration",
        "embedding",
        "annotation",
        "order",
        "program",
    ]
    for panel in panels:
        assert len(panel.folds) == 8
        assert len(panel.stages) == 7
        for j, key in enumerate(panel.stages):
            stage = wire[key]
            assert stage.name == "TrainingLineage"
            fields = stage.payload
            assert fields["training_partitions"] == sorted(partitions)
            assert fields["application_partitions"] == [panel.partition]
            assert fields["feature_selection_inputs"] == sorted(
                p.features for p in host.pins.panels
            )
            if j >= 4:
                assert {p.annotation for p in host.pins.panels} <= set(fields["annotation_sources"])
            closure = wire[fields["training_closure"]].payload
            assert set(closure["derivatives"]) == set(panel.stages[:j])
            assert set(closure["sources"]).isdisjoint({p.test_truth for p in host.pins.panels})
            params = parse(raw[wire[fields["learned_parameters"]].payload["content_sha256"]])
            assert params["stage"] == expected[j]
            assert set(params["training"]) == {
                f"p{x}-{d}:{s}" for x in range(2) for d in range(4) for s in range(2)
            }
            assert params["application"] == [r.key for r in panel.points]
        for fold in panel.folds:
            fold_stage = wire[fold.stages[-1]].payload
            params = parse(raw[wire[fold_stage["learned_parameters"]].payload["content_sha256"]])
            assert len(params["training"]) == 14
            for i, pin in enumerate(host.pins.panels):
                if fold.omitted_unit in pin.fit_units:
                    prefix = f"p{i}-{pin.fit_units.index(fold.omitted_unit)}:"
                    assert not any(k.startswith(prefix) for k in params["training"])


def leaked(host: Fixture, field: str = "annotation") -> Fixture:
    left, right = host.pins.panels
    joint = Origin(
        artifact=digest("copied from learned object"),
        kind="learned",
        partitions=(),
        parents=(left.counts, right.counts),
        derivatives=(digest("whole-data labels"),),
        prior=(digest("disclosed"),),
    )
    target = host.pins.program.reference if field == "reference" else getattr(left, field)
    origins = tuple(n for n in host.pins.origins if n.artifact != target)
    alias = Origin(artifact=target, kind="copy", parents=(joint.artifact,), partitions=())
    return replace(host, pins=host.pins.model_copy(update=dict(origins=(*origins, joint, alias))))


@pytest.mark.parametrize("field", ["metadata", "features", "annotation", "reference"])
def test_a30_hidden_cross_links(tmp_path: Path, field: str) -> None:
    host = leaked(study(tmp_path), field)
    result = run(host)
    assert result.report.winner is None and result.report.reason == "EXPOSURE_UNSAFE"
    panel = result.report.candidates[1].panels[0]
    stage = next(r for r in result.evidence.records if r.digest == panel.stages[-1])
    assert len(stage.payload["training_partitions"]) == 2
    closure = next(
        r for r in result.evidence.records if r.digest == stage.payload["training_closure"]
    )
    assert digest("whole-data labels") in closure.payload["derivatives"]
    assert closure.payload["prior"] == [digest("disclosed")]


def test_a30_incomplete_ancestry(tmp_path: Path) -> None:
    host = leaked(study(tmp_path))
    origins = host.pins.origins
    for bad in (
        origins[:-2] + origins[-1:],
        origins[:-1] + (origins[-1].model_copy(update=dict(parents=(origins[-1].artifact,))),),
        origins[:-1] + (origins[-1].model_copy(update=dict(kind="unknown")),),
    ):
        with pytest.raises(Refusal, match="REFERENCE_MISSING|UNKNOWN_HISTORY"):
            run(host, origins=bad)


def test_a33_partial_null_pipeline(tmp_path: Path) -> None:
    host = study(tmp_path, changes=("", "depth"))
    fixed = run(host).report
    total = run(host, normalization="library").report
    for report in (fixed, total):
        assert report.partial_null_invariance == "NOT_ESTABLISHED"
        assert not report.independent
    for candidate in fixed.candidates:
        for panel in candidate.panels:
            assert all(abs(p.normalized[4] - log(8)) < 1e-10 for p in panel.points)
    left, right = total.candidates[1].panels
    expected = log(1 + 70000 / (3 * 32 + 31 * 32 + 1024 + 2048 + 7))
    assert right.points[0].normalized[4] == pytest.approx(expected, abs=1e-10)
    assert left.points[0].normalized[4] == pytest.approx(log(1 + 70000 / 43), abs=1e-10)
    assert abs(left.points[0].normalized[4] - expected) > 1


def test_a30_only_labels_change(tmp_path: Path) -> None:
    host = study(tmp_path)
    original = host.pins.panels
    for i, panel in enumerate(original):
        # Swap only the training truth in one panel, leaving all recorded counts fixed.
        swapped = tuple(
            t.model_copy(update=dict(state="early" if t.state == "late" else "late"))
            if int(t.key[3]) < 4
            else t
            for t in panel.labels
        )
        replacement = panel.model_copy(update=dict(labels=swapped))
        panels = tuple(replacement if j == i else p for j, p in enumerate(original))
        separate = run(host, panels=panels).report.candidates[1].panels
        joint = run(host, panels=panels, fit="joint").report
        assert all(p.predicted == p.known_state for p in separate[1 - i].points)
        assert all(p.predicted != p.known_state for p in separate[i].points)
        assert joint.reason == "EXPOSURE_UNSAFE"
        assert all(p.predicted is None for p in joint.candidates[1].panels[1 - i].points)


def test_a30_shared_label_source_within_training_panel(tmp_path: Path) -> None:
    host = study(tmp_path)
    origins = list(host.pins.origins)
    origins[3] = origins[3].model_copy(
        update=dict(
            kind="learned", parents=(origins[0].artifact,), derivatives=(digest("unsplit"),)
        )
    )
    result = run(host, origins=tuple(origins))
    assert result.report.winner is None and result.report.reason == "EXPOSURE_UNSAFE"
