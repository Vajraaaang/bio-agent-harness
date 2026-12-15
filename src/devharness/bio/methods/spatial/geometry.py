"""Integer physical coordinates, strict tissue masks and binary undirected edges."""

from itertools import combinations

from shapely.geometry import LineString, MultiPolygon, Polygon
from shapely.geometry import Point as ShapePoint

from devharness.custody.v3.codec import require

from .model import Edge, Frame, FrameKey, Point, Spot

NM = {"nm": 1, "um": 1000, "mm": 1000000}
# Stay on an exactly representable integer lattice for GEOS coordinates.
MAX_NM = 2**31 - 1
MAX_EDGES = 8192


def bounded(point: Point) -> Point:
    require(all(abs(v) <= MAX_NM for v in point), "UNSUPPORTED_DESIGN")
    return point


def masks(frames: tuple[Frame, ...]) -> dict[FrameKey, MultiPolygon]:
    require(0 < len(frames) <= 64, "UNSUPPORTED_DESIGN")
    result: dict[FrameKey, MultiPolygon] = {}
    for frame in frames:
        require(
            frame.key not in result and all(k.strip() == k and k for k in frame.key),
            "KEY_MISMATCH",
        )
        require(frame.physical_unit in NM, "UNSUPPORTED_DESIGN")
        (a, b, dx), (c, d, dy) = frame.transform
        require(a * a + b * b == 1 and (c, d) == (-b, a), "DESIGN_MISMATCH")
        bounded((dx, dy))
        require(0 < len(frame.regions) <= 64, "DESIGN_MISMATCH")
        parts: list[Polygon] = []
        for region in frame.regions:
            for ring in (region.outer, *region.holes):
                require(3 <= len(ring) == len(set(ring)), "DESIGN_MISMATCH")
                for point in ring:
                    bounded(point)
            polygon = Polygon(region.outer, region.holes)
            require(
                polygon.is_valid
                and not polygon.is_empty
                and all(part.disjoint(polygon) for part in parts),
                "DESIGN_MISMATCH",
            )
            parts.append(polygon)
        result[frame.key] = MultiPolygon(parts)
    return result


def physical(frame: Frame, local: Point) -> Point:
    factor = NM[frame.physical_unit]
    x, y = bounded((local[0] * factor, local[1] * factor))
    (a, b, dx), (c, d, dy) = frame.transform
    return bounded((a * x + b * y + dx, c * x + d * y + dy))


def locate(
    frame: Frame,
    mask: MultiPolygon,
    key: str,
    row: int,
    local: Point,
    depth: int,
    values: tuple[float, ...] | None,
) -> Spot:
    position = physical(frame, local)
    point = ShapePoint(position)
    return Spot(
        key=key,
        source_row=row,
        local=local,
        position_nm=position,
        depth=depth,
        values=values,
        excluded=(
            *(("empty",) if depth == 0 else ()),
            *(
                ("boundary" if mask.touches(point) else "outside_mask",)
                if not mask.contains(point)
                else ()
            ),
        ),
    )


def neighbors(
    spots: tuple[Spot, ...], mask: MultiPolygon, radius: int, remaining: int
) -> tuple[Edge, ...]:
    require(len({s.position_nm for s in spots}) == len(spots), "KEY_CONFLICT")
    edges: list[Edge] = []
    for left, right in combinations((s for s in spots if not s.excluded), 2):
        x, y = left.position_nm
        u, v = right.position_nm
        if (x - u) ** 2 + (y - v) ** 2 > radius**2:
            continue
        # A single connected segment must stay in one disjoint polygon's interior.
        if mask.contains_properly(LineString([(x, y), (u, v)])):
            require(len(edges) < remaining, "RESOURCE_LIMIT")
            edges.append((left.key, right.key))
    return tuple(edges)
