"""Retain a two-layer, twelve-section software trial and independent reference measurements."""

import json
import sys
from decimal import Decimal
from pathlib import Path

from devharness.bio.estimands.evidence import DesignRefusal
from devharness.bio.methods.spatial import Region, analyze

from ..contracts.make_vectors import uid
from ..custody.fixtures import CODEC
from .fixtures import Live, experiment, frame, rectangle
from .oracle import Area, graph, moran

POINTS = ((0, 0), (1, 0), (2, 0), (3, 0), (4, 0), (5, 0), (6, 0), (7, 0), (8, 0))
MASK: Area = (rectangle(-500, -500, 9000, 1000), (rectangle(3400, -200, 200, 400),))
MATRIX = ((0, 1, 0, 0), (1, 0, 1, 0), (0, 1, 0, 1), (0, 0, 1, 0))


def compare(root: Path, live: Live, layer: str) -> dict[str, object]:
    x = layer == "X"
    target = 1000 if x else 10000
    live.change(layer=layer, scale="log_normalized" if x else "counts", target_sum=target)
    (root / f"{layer}.design.json").write_bytes(live.design.encode())
    result = analyze(CODEC, live, live.key)
    report = result.report
    (root / f"{layer}.report.json").write_bytes(report.encode())
    assert (report.spot_count, report.section_count, report.donors) == (
        108,
        12,
        tuple(uid(1000 + i) for i in range(3)),
    )
    assert report.included_donors == report.donors
    assert report.layer == layer and report.normalization == ("none" if x else "library_size")
    assert report.target_sum == target and report.features == ("a", "b")
    assert len(report.frames) == 12
    references = tuple(
        tuple(float((1 + Decimal(n * target) / (j + 6)).ln()) for n in (j + 1, 5)) for j in range(8)
    )
    edges = 0
    invalid_edges = 0
    errors: list[float] = []
    differences: list[float] = []
    for i, group in enumerate(report.frames):
        locations = {f"L{i}:{j}": (j * 1000, 0) for j in range(9)}
        # The ninth fixture row is explicitly empty. It cannot support a neighbor.
        active = {k: v for k, v in locations.items() if k != f"L{i}:8"}
        expected = graph(active, (MASK,), 1000)
        invalid_edges += len(set(group.edges) - set(expected))
        assert group.frame == (uid(1000 + i // 4), f"specimen{i // 4}", f"section{i % 4}", "local")
        assert group.edges == expected and len(expected) == 6
        edges += len(expected)
        assert len(group.spots) == 9 and group.included == 8
        for j, spot in enumerate(group.spots):
            assert spot.key == f"L{i}:{j}" and spot.position_nm == locations[spot.key]
            if j == 8:
                assert spot.excluded == ("empty",) and spot.values is None
                continue
            assert not spot.excluded and spot.values
            if x:
                assert spot.values == references[j]
            errors.extend(abs(a - b) for a, b in zip(spot.values, references[j], strict=True))
        assert len(group.components) == 2
        for part, begin in zip(group.components, (0, 4), strict=True):
            assert part.members == tuple(f"L{i}:{j}" for j in range(begin, begin + 4))
            for pattern, col in zip(
                part.patterns, zip(*references[begin : begin + 4], strict=True), strict=True
            ):
                actual, mean = moran(col, MATRIX)
                assert pattern.moran_i is not None and pattern.reference_mean is not None
                differences.extend(
                    (abs(pattern.moran_i - actual), abs(pattern.reference_mean - mean))
                )
    assert max(errors) <= 1e-12 and max(differences) <= 1e-12
    return dict(
        design=live.key,
        report=report.digest(),
        layer=layer,
        maximum_value_error=max(errors),
        maximum_statistic_or_reference_error=max(differences),
        checked_edges=edges,
        invalid_edges=invalid_edges,
        donors=len(report.donors),
        sections=report.section_count,
        spots=report.spot_count,
        components=sum(len(f.components) for f in report.frames),
    )


def main(root: Path) -> None:
    assert root.is_absolute() and not root.exists()
    root.mkdir()
    f = tuple(
        frame(i).model_copy(update=dict(regions=(Region(outer=MASK[0], holes=MASK[1]),)))
        for i in range(12)
    )
    live = experiment(
        root,
        frames=f,
        points=POINTS,
        counts=tuple((j + 1, 5) for j in range(8)) + ((0, 0),),
        sparse=True,
    )
    before = live.host.store.prefix()
    layers = [compare(root, live, k) for k in ("counts", "X")]
    controls = {}
    for trap, code, changes in (
        ("missing_frame", "DESIGN_MISMATCH", dict(frames=f[1:])),
        ("unknown_scale", "UNSUPPORTED_SCALE", dict(frames=f, scale="unknown")),
    ):
        live.change(**changes)
        (root / f"{trap}.design.json").write_bytes(live.design.encode())
        try:
            analyze(CODEC, live, live.key)
        except DesignRefusal as error:
            assert str(error) == code and error.evidence == live.key
            controls[trap] = dict(code=code, design=live.key, condition=error.condition)
        else:
            raise AssertionError(trap)
    assert live.host.store.prefix() == before
    src = live.access.source
    assert src.counts
    print(
        json.dumps(
            dict(
                fixture=src.content,
                manifest=src.counts.manifest,
                proof=src.counts.proof,
                cases=["A14d", "A14e"],
                layers=layers,
                refusals=controls,
                D05="NOT_EVALUATED",
                clinical_release_allowed=False,
            ),
            allow_nan=False,
            indent=2,
        )
    )


if __name__ == "__main__":
    main(Path(sys.argv[1]))
