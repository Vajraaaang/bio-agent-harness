"""Exact paired flip arithmetic. Synthetic diagnostics have no registered testing route."""

from dataclasses import dataclass
from fractions import Fraction
from random import Random

from devharness.bio.estimands.support import MAX_PAIRS
from devharness.custody.v3.codec import SAFE, require

type Endpoint = tuple[tuple[int, int], ...]


@dataclass(frozen=True, slots=True)
class Tail:
    statistic: Fraction
    p: Fraction
    minimum: Fraction
    draws: int = 0


def _difference(values: Endpoint, mask: int) -> int:
    return sum(pair[(mask >> i) & 1] - pair[1 - ((mask >> i) & 1)] for i, pair in enumerate(values))


def _check(values: Endpoint, pairs: int, observed: int) -> None:
    require(
        type(pairs) is int
        and 2 <= pairs <= MAX_PAIRS
        and type(values) is tuple
        and len(values) == pairs
        and type(observed) is int
        and 0 <= observed < 1 << pairs,
        "INVALID_PROCEDURE",
    )
    for pair in values:
        require(
            type(pair) is tuple
            and len(pair) == 2
            and all(type(x) is int and 0 <= x < 2**64 for x in pair),
            "INVALID_PROCEDURE",
        )


def paired(values: Endpoint, observed: int) -> Tail:
    """Exact upper tail under all independent fair swaps, including realized ties."""
    n = len(values)
    _check(values, n, observed)
    score = _difference(values, observed)
    size = 1 << n
    exceed = sum(_difference(values, m) >= score for m in range(size))
    tied = sum(a == b for a, b in values)
    return Tail(Fraction(score, n), Fraction(exceed, size), Fraction(1 << tied, size))


@dataclass(frozen=True, slots=True)
class DiagnosticLaw:
    """Explicit mask, reduced numerator and denominator for arithmetic challenges only."""

    pairs: int
    support: tuple[tuple[int, int, int], ...]


def diagnostic(
    law: DiagnosticLaw, values: Endpoint, observed: int, *, draws: int = 0, seed: int | None = None
) -> Tail:
    """Test restricted and unequal mass, or uniform finite draws. Never used as test output."""
    require(type(law) is DiagnosticLaw, "INVALID_PROCEDURE")
    _check(values, law.pairs, observed)
    require(
        type(law.support) is tuple
        and 1 <= len(law.support) <= 1 << law.pairs
        and type(draws) is int
        and 0 <= draws <= 65536,
        "INVALID_PROCEDURE",
    )
    scores: dict[int, int] = {}
    masses = []
    for row in law.support:
        require(
            type(row) is tuple and len(row) == 3 and all(type(x) is int for x in row),
            "INVALID_PROCEDURE",
        )
        mask, num, den = row
        require(
            0 <= mask < 1 << law.pairs and mask not in scores and 0 < num <= den <= SAFE,
            "INVALID_PROCEDURE",
        )
        weight = Fraction(num, den)
        require(weight.denominator == den, "INVALID_PROCEDURE")
        masses.append(weight)
        scores[mask] = _difference(values, mask)
    require(observed in scores and sum(masses) == 1, "INVALID_PROCEDURE")
    actual = scores[observed]
    maximum = max(scores.values())
    minimum = sum(
        (w for s, w in zip(scores.values(), masses, strict=True) if s == maximum), Fraction()
    )
    if draws:
        require(
            type(seed) is int and 0 <= seed <= SAFE and len(set(masses)) == 1, "INVALID_PROCEDURE"
        )
        rng = Random(seed)
        pool = tuple(scores.values())
        p = Fraction(1 + sum(rng.choice(pool) >= actual for _ in range(draws)), draws + 1)
    else:
        require(seed is None, "INVALID_PROCEDURE")
        p = sum(
            (w for s, w in zip(scores.values(), masses, strict=True) if s >= actual), Fraction()
        )
    return Tail(Fraction(actual, law.pairs), p, minimum, draws)
