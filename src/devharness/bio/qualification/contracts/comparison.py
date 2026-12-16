"""Development consistency checks. No statistical or scientific certification."""

from dataclasses import dataclass
from fractions import Fraction
from math import inf, nextafter

from devharness.custody.v3.codec import Fields, digest_key, require


@dataclass(frozen=True, slots=True)
class Adjustment:
    key: str
    probability: Fraction | None
    bh: Fraction | None
    holm: Fraction | None

    def rejected(self, threshold: Fraction) -> bool:
        require(type(threshold) is Fraction and 0 <= threshold <= 1)
        return self.holm is not None and self.holm <= threshold


def adjust_family(
    keys: tuple[str, ...], components: tuple[tuple[str, Fraction | None], ...]
) -> tuple[Adjustment, ...]:
    """Adjust a frozen family including missing entries. Return original input order."""
    m = len(keys)
    require(0 < m <= 4096 and m == len(components) and len(set(keys)) == m, "FAMILY_MISMATCH")
    values = dict(components)
    require(len(values) == m and set(values) == set(keys), "FAMILY_MISMATCH")
    for key, value in components:
        digest_key(key)
        require(value is None or type(value) is Fraction and 0 <= value <= 1, "INVALID_RESULT")
    padded = {k: Fraction(1) if p is None else p for k, p in values.items()}
    order = sorted(keys, key=lambda k: (padded[k], k))
    h = Fraction()
    b = Fraction(1)
    holm = {}
    bh = {}
    for i, key in enumerate(order):
        h = min(Fraction(1), max(h, padded[key] * (m - i)))
        holm[key] = h
    for i in range(m, 0, -1):
        key = order[i - 1]
        b = min(b, padded[key] * m / i)
        bh[key] = b
    return tuple(
        Adjustment(k, p, bh[k] if p is not None else None, holm[k] if p is not None else None)
        for k, p in components
    )


def outward(endpoint: Fraction, side: str) -> float:
    """The tight outward wire float for an already established rational endpoint."""
    require(type(endpoint) is Fraction and 0 <= endpoint <= 1 and side in ("upper", "lower"))
    nearest = float(endpoint)
    if side == "upper" and nearest < endpoint:
        return nextafter(nearest, inf)
    if side == "lower" and nearest > endpoint:
        return nextafter(nearest, -inf)
    return nearest


def observed(rows: list[Fields]) -> tuple[Adjustment, ...]:
    family = tuple(v["hypothesis"] for v in rows)
    components = tuple((r["hypothesis"], Fraction(r["diagnostic"]["p_exact"])) for r in rows)
    adjusted = adjust_family(family, components)
    for row, result in zip(rows, adjusted, strict=True):
        assert result.probability is not None and result.holm is not None and result.bh is not None
        require(
            row["status"] == "estimated"
            and row["convergence"] == "exact"
            and row["effect"] == float(Fraction(row["diagnostic"]["statistic"]))
            and row["p"] == float(result.probability)
            and row["q"] == float(result.bh)
            and row["holm"] == float(result.holm),
            "INVALID_RESULT",
        )
    return adjusted


def reconcile_reference(components: list[Fields]) -> tuple[Adjustment, ...]:
    keys = tuple(v["hypothesis"] for v in components)
    expected = adjust_family(keys, tuple((v["hypothesis"], Fraction(*v["p"])) for v in components))
    for row, checked in zip(components, expected, strict=True):
        require(
            Fraction(*row["q"]) == checked.bh and Fraction(*row["holm"]) == checked.holm,
            "ORACLE_MISMATCH",
        )
    return expected


def compare(rows: list[Fields], reference: Fields, threshold: Fraction) -> list[Fields]:
    actual = observed(rows)
    keys = tuple(x.key for x in actual)
    computed = reference["results"]
    available = reference["disposition"] == "REBUILT"
    if available:
        require([v["hypothesis"] for v in computed] == list(keys), "FAMILY_MISMATCH")
        expected = reconcile_reference(computed)
    result = []
    for i, (row, v, a) in enumerate(zip(rows, computed, actual, strict=True)):
        detail = row["diagnostic"]
        rejected = a.rejected(threshold)
        if available:
            b = expected[i]
            assert a.probability is not None
            component = (
                detail["statistic"] == v["statistic"]
                and a.probability == b.probability
                and a.probability * detail["support"] == v["extreme"]
            )
            diagnostic = detail["support"] == v["support"] and Fraction(
                detail["minimum_with_ties"]
            ) == Fraction(*v["minimum"])
            family = a.holm == b.holm and a.bh == b.bh
            decision = rejected == b.rejected(threshold)
        else:
            component = diagnostic = family = decision = False
        result.append(
            dict(
                feature=row["feature"],
                component=component,
                diagnostic=diagnostic,
                threshold=decision,
                family=family,
                rejected=rejected,
            )
        )
    return result


def differences(comparison: Fields, reference: Fields) -> list[str]:
    if reference["disposition"] == "UNAVAILABLE" or comparison["missing_effect"] == "NO_ESTIMATE":
        return ["MISSING_DIAGNOSTIC"]
    if not all(
        all(v[k] for k in ("component", "diagnostic", "threshold", "family"))
        for v in comparison["features"]
    ):
        return ["ORACLE_MISMATCH"]
    return []
