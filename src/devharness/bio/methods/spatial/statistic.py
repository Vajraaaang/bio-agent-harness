"""Component-wise descriptive Moran statistic and relabeling reference, without tests."""

from math import fsum, isfinite
from sys import float_info

from devharness.bio.measurement_v3.model import Keys
from devharness.custody.v3.codec import require

from .model import Component, Edge, Pattern, Spot

RELATIVE_ERROR = 1e-12


def pattern(keys: Keys, edges: tuple[Edge, ...], values: dict[str, float]) -> Pattern:
    require(all(isfinite(v) and v >= 0 for v in values.values()), "UNSUPPORTED_SCALE")
    n, m = len(keys), len(edges)
    if not m or 2 * m == n * (n - 1):
        return Pattern(
            status="unavailable",
            reason="complete_graph" if m else "isolate",
            moran_i=None,
            reference_mean=None,
        )
    low, high = min(values.values()), max(values.values())
    if high - low <= 2 * RELATIVE_ERROR * high:
        return Pattern(
            status="unavailable",
            reason="constant" if low == high else "unresolved",
            moran_i=None,
            reference_mean=None,
        )
    statistic = _moran(n, edges, values, low)
    if statistic is None:
        return Pattern(status="unavailable", reason="unresolved", moran_i=None, reference_mean=None)
    return Pattern(
        status="estimated",
        reason=None,
        moran_i=statistic,
        reference_mean=-1 / (n - 1),
    )


def _moran(n: int, edges: tuple[Edge, ...], values: dict[str, float], low: float) -> float | None:
    # Subtract the minimum before centering to retain differences on large baselines.
    try:
        mean = fsum(v - low for v in values.values()) / n
        z = {key: (v - low) - mean for key, v in values.items()}
        energy = fsum(v * v for v in z.values())
        # Subnormal sums of squares can lose the precision needed for the ratio.
        if energy < float_info.min or not isfinite(energy):
            return None
        product = fsum(z[i] * z[j] for i, j in edges)
    except OverflowError:
        # fsum can overflow even when every individual term is finite.
        return None
    statistic = (n / len(edges)) * product / energy
    return statistic if isfinite(statistic) else None


def components(
    spots: tuple[Spot, ...], edges: tuple[Edge, ...], width: int
) -> tuple[Component, ...]:
    active = {s.key: s for s in spots if not s.excluded}
    graph: dict[str, set[str]] = {k: set() for k in active}
    for i, j in edges:
        graph[i].add(j)
        graph[j].add(i)
    unseen = set(active)
    result = []
    for seed in active:
        if seed not in unseen:
            continue
        stack = [seed]
        reached: set[str] = set()
        while stack:
            k = stack.pop()
            if k in unseen:
                unseen.remove(k)
                reached.add(k)
                stack.extend(graph[k] & unseen)
        keys = tuple(sorted(reached))
        pairs = tuple((k, j) for k in keys for j in sorted(graph[k]) if k < j)
        rows = {k: active[k].values for k in keys}
        panel = {k: v for k, v in rows.items() if v is not None}
        require(len(panel) == len(keys), "INVALID_RESULT")
        result.append(
            Component(
                members=keys,
                edge_count=len(pairs),
                depth=pattern(keys, pairs, {k: float(active[k].depth) for k in keys}),
                patterns=tuple(
                    pattern(keys, pairs, {k: v[i] for k, v in panel.items()}) for i in range(width)
                ),
            )
        )
    return tuple(result)
