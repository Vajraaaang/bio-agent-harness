"""Component-wise descriptive Moran statistic and relabeling reference, without tests."""

from math import fsum, isfinite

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
    # Subtract the minimum before centering to retain differences on large baselines.
    mean = fsum(v - low for v in values.values()) / n
    z = {key: (v - low) - mean for key, v in values.items()}
    energy = fsum(v * v for v in z.values())
    product = fsum(z[i] * z[j] for i, j in edges)
    return Pattern(
        status="estimated",
        reason=None,
        moran_i=(n / m) * product / energy,
        reference_mean=-1 / (n - 1),
    )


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
