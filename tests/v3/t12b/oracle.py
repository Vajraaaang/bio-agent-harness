"""Small independent references. No production geometry, statistics or measurement imports."""

from collections.abc import Iterable
from fractions import Fraction
from itertools import combinations, pairwise, permutations
from statistics import fmean

type XY = tuple[int, int]
type Loop = tuple[XY, ...]
type Area = tuple[Loop, tuple[Loop, ...]]


def cross(a: XY, b: XY, c: XY) -> int:
    return (b[0] - a[0]) * (c[1] - a[1]) - (b[1] - a[1]) * (c[0] - a[0])


def overlap(a: XY, b: XY, c: XY, d: XY) -> bool:
    for i in (0, 1):
        if max(a[i], b[i]) < min(c[i], d[i]) or min(a[i], b[i]) > max(c[i], d[i]):
            return False
    return cross(a, b, c) * cross(a, b, d) <= 0 and cross(c, d, a) * cross(c, d, b) <= 0


def edges(loop: Loop) -> Iterable[tuple[XY, XY]]:
    return pairwise((*loop, loop[0]))


def inside(p: XY, loop: Loop) -> bool:
    hits = 0
    for a, b in edges(loop):
        if (a[1] > p[1]) != (b[1] > p[1]):
            landing = a[0] + Fraction((p[1] - a[1]) * (b[0] - a[0]), b[1] - a[1])
            hits += int(landing > p[0])
    return hits % 2 == 1


def visible(a: XY, b: XY, area: Area) -> bool:
    hull, holes = area
    # A whole closed segment must miss every boundary, including endpoints.
    if any(overlap(a, b, c, d) for loop in (hull, *holes) for c, d in edges(loop)):
        return False
    return inside(a, hull) and not any(inside(a, hole) for hole in holes)


def graph(
    locations: dict[str, XY], mask: tuple[Area, ...], radius: int
) -> tuple[tuple[str, str], ...]:
    result = []
    for i, j in combinations(sorted(locations), 2):
        a, b = locations[i], locations[j]
        if sum((x - y) ** 2 for x, y in zip(a, b, strict=True)) <= radius * radius:
            if any(visible(a, b, area) for area in mask):
                result.append((i, j))
    return tuple(result)


def moran(values: tuple[float, ...], matrix: tuple[tuple[int, ...], ...]) -> tuple[float, float]:
    n = len(values)
    total = sum(map(sum, matrix))
    centered = tuple(x - fmean(values) for x in values)
    variance = sum(x * x for x in centered) / n

    def statistic(labels: tuple[float, ...]) -> float:
        weighted = sum(matrix[i][j] * labels[i] * labels[j] for i in range(n) for j in range(n))
        return weighted / total / variance

    return statistic(centered), fmean(map(statistic, permutations(centered)))
