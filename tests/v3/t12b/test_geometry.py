"""A14d through T06, T07, T10 and the spatial host entry point."""

from itertools import product
from pathlib import Path

import h5py
import pytest

from devharness.bio.methods.spatial import Region, analyze
from devharness.custody.v3.codec import Refusal

from ..custody.fixtures import CODEC
from .fixtures import experiment, frame, rectangle
from .oracle import Area, graph, visible


def test_a14d_concavity_holes_tangents_islands_and_gaps(tmp_path: Path) -> None:
    # The notch in the upper edge and a one-unit wide hole cut through short edges.
    notch = ((0, 0), (10, 0), (10, 10), (7, 10), (7, 7), (6, 7), (6, 10), (0, 10))
    mask: tuple[Area, ...] = (
        (notch, (rectangle(3, 2, 1, 4),)),
        (rectangle(11, 0, 4, 10), ()),
        (rectangle(18, 0, 2, 2), ()),
    )
    f = frame(0).model_copy(
        update=dict(physical_unit="nm", regions=tuple(Region(outer=o, holes=h) for o, h in mask))
    )
    points = tuple(product(range(16), range(11))) + ((19, 1),)
    live = experiment(tmp_path, points=points, frames=(f,), radius=4)
    data = analyze(CODEC, live, live.key).report.frames[0]
    locations = {f"L0:{i}": p for i, p in enumerate(points)}
    expected = graph(locations, mask, 4)
    assert data.edges == expected
    assert len(expected) > 100
    interior = {k for k, p in locations.items() if any(visible(p, p, area) for area in mask)}
    assert {s.key for s in data.spots if not s.excluded} == interior
    assert data.included == len(interior)
    assert len(data.components) == 3
    assert sum(c.edge_count for c in data.components) == len(expected)
    assert {k for c in data.components for k in c.members} == interior
    isolated = next(c for c in data.components if len(c.members) == 1)
    assert isolated.members == ("L0:176",)
    assert all(x.reason == "isolate" and x.moran_i is None for x in isolated.patterns)
    exclusions = {s.position_nm: s.excluded for s in data.spots}
    assert exclusions[(0, 0)] == exclusions[(3, 4)] == ("boundary",)
    assert exclusions[(9, 9)] == ()


def test_a14d_rigid_frames_distinct_from_sections(tmp_path: Path) -> None:
    first = frame(0)
    rotated = first.model_copy(
        update=dict(
            coordinate_frame="other",
            transform=((0, -1, 100), (1, 0, 200)),
            regions=(Region(outer=rectangle(90, 100, 20, 3200), holes=()),),
        )
    )
    other = first.model_copy(update=dict(specimen="another"))
    live = experiment(tmp_path, frames=(first, rotated, other))
    result = analyze(CODEC, live, live.key).report
    assert result.section_count == 2 and result.donors == (first.donor,)
    assert result.spot_count == 12
    for i, group in enumerate(result.frames):
        assert group.edges == tuple((f"L{i}:{k}", f"L{i}:{k + 1}") for k in range(3))
    assert [s.position_nm for s in result.frames[1].spots] == [
        (100, 200 + j * 1000) for j in range(4)
    ]


@pytest.mark.parametrize("unit,radius", [("nm", 1), ("um", 1000), ("mm", 1000000)])
def test_a14d_radius_closed_in_physical_units(tmp_path: Path, unit: str, radius: int) -> None:
    f = frame(0).model_copy(
        update=dict(
            physical_unit=unit,
            regions=(Region(outer=rectangle(-radius, -radius, 4 * radius, 2 * radius), holes=()),),
        )
    )
    live = experiment(tmp_path, points=((0, 0), (1, 0), (2, 0)), frames=(f,), radius=radius)
    result = analyze(CODEC, live, live.key).report
    expected = graph(
        {"L0:0": (0, 0), "L0:1": (radius, 0), "L0:2": (2 * radius, 0)},
        ((rectangle(-radius, -radius, 4 * radius, 2 * radius), ()),),
        radius,
    )
    assert result.frames[0].edges == expected
    assert len(expected) == 2


@pytest.mark.parametrize(
    "trap",
    [
        "collide",
        "missing_frame",
        "missing_position",
        "missing_unit",
        "blank_section",
        "wrong_donor",
        "wrong_specimen",
        "wrong_unit",
        "duplicate_frame",
        "ambiguous_mask",
        "degenerate_mask",
        "no_mask",
        "reflection",
        "shear",
        "pixel",
        "outside_lattice",
        "radius",
        "foreign_section",
    ],
)
def test_a14d_refuses_ambiguous_geometry(tmp_path: Path, trap: str) -> None:
    def mutate(root: h5py.File) -> None:
        if trap == "collide":
            root["obsm/spatial"][0] = root["obsm/spatial"][1]
        if trap in ("missing_frame", "missing_position", "missing_unit"):
            del root[
                {
                    "missing_frame": "obs/coordinate_frame",
                    "missing_position": "obsm/spatial",
                    "missing_unit": "obs/physical_unit",
                }[trap]
            ]
        if trap == "blank_section":
            root["obs/section"][0] = " "
        if trap in ("wrong_unit", "wrong_donor", "wrong_specimen"):
            root[
                "obs/"
                + {
                    "wrong_unit": "physical_unit",
                    "wrong_donor": "donor",
                    "wrong_specimen": "specimen",
                }[trap]
            ][0] = "nm"

    live = experiment(tmp_path, mutate=mutate)
    f = frame(0)
    if trap == "duplicate_frame":
        live.change(frames=(f, f))
    if trap == "foreign_section":
        live.change(frames=(f, frame(1)))
    if trap == "radius":
        live.change(radius_nm=0)
    changes: dict[str, dict[str, object]] = {
        "ambiguous_mask": dict(regions=f.regions * 2),
        "degenerate_mask": dict(
            regions=(Region(outer=((0, 0), (1, 2), (2, 0), (0, 1)), holes=()),)
        ),
        "no_mask": dict(regions=()),
        "reflection": dict(transform=((1, 0, 0), (0, -1, 0))),
        "shear": dict(transform=((1, 1, 0), (0, 1, 0))),
        "pixel": dict(physical_unit="pixel"),
        "outside_lattice": dict(transform=((1, 0, 2**31), (0, 1, 0))),
    }
    if trap in changes:
        live.change(frames=(f.model_copy(update=changes[trap]),))
    with pytest.raises(Refusal) as error:
        analyze(CODEC, live, live.key)
    expected = {
        "collide": "KEY_CONFLICT",
        "missing_frame": "INPUT_MISMATCH",
        "missing_position": "INPUT_MISMATCH",
        "missing_unit": "INPUT_MISMATCH",
        "blank_section": "KEY_MISMATCH",
        "duplicate_frame": "KEY_MISMATCH",
        "pixel": "UNSUPPORTED_DESIGN",
        "outside_lattice": "UNSUPPORTED_DESIGN",
        "radius": "INVALID_PROCEDURE",
    }
    assert str(error.value) == expected.get(trap, "DESIGN_MISMATCH")


def test_a14d_unusable_frame_preserves_exclusions(tmp_path: Path) -> None:
    live = experiment(tmp_path, points=((8, 7), (9, 2), (0, 1), (20, 7)))
    result = analyze(CODEC, live, live.key).report
    assert result.included_donors == () and result.donors == (frame(0).donor,)
    (group,) = result.frames
    assert not group.components and not group.edges and group.included == 0
    assert [s.excluded for s in group.spots] == [
        ("outside_mask",),
        ("outside_mask",),
        ("boundary",),
        ("outside_mask",),
    ]


def test_a14d_conflicting_donor_labels(tmp_path: Path) -> None:
    def swap(root: h5py.File) -> None:
        # Both substituted frames actually exist. Admission still fixes specimen and unit.
        for field in ("donor", "specimen"):
            col = root["obs/" + field]
            col[0], col[16] = col[16], col[0]

    live = experiment(tmp_path, sections=5, mutate=swap)
    with pytest.raises(Refusal, match="UNIT_UNVERIFIED"):
        analyze(CODEC, live, live.key)
