"""One coefficient basis, one row order and one contrast for audit and fitting."""

import math
from collections import defaultdict
from dataclasses import dataclass

import numpy as np

from devharness.bio.design import design_matrix_diagnostics
from devharness.bio.estimands.evidence import AuditTrail, distinct
from devharness.bio.estimands.question import Question
from devharness.bio.measurement_v3.model import Keys, Observation
from devharness.custody.v3.codec import Refusal, require

from .inputs import Formula, Profile, independent

type Matrix = tuple[tuple[float, ...], ...]


@dataclass(frozen=True, slots=True)
class Layout:
    rows: tuple[Observation, ...]
    units: Keys
    columns: Keys
    x: Matrix
    c: tuple[float, ...]
    rank: int
    residual_df: int
    condition: float
    denominators: tuple[int, int]


def complete(
    rows: tuple[Observation, ...], q: Question, rule: Formula, permitted: Keys, audit: AuditTrail
) -> tuple[Observation, ...]:
    independent(rows)
    distinct([r.key for r in rows])
    grouped: dict[str, set[str]] = defaultdict(set)
    for row in rows:
        assert row.unit is not None
        require(row.arm in q.arms and row.time == q.time, "DESIGN_MISMATCH")
        require(row.arm not in grouped[row.unit], "UNIT_UNVERIFIED")
        grouped[row.unit].add(row.arm)
    if rule.kind == "independent":
        require(
            not permitted
            and rule.incomplete == "refuse"
            and all(len(arms) == 1 for arms in grouped.values()),
            "UNIT_UNVERIFIED",
        )
        return rows
    missing = {u for u, arms in grouped.items() if len(arms) != 2}
    if missing:
        require(rule.incomplete == "drop_incomplete", "PAIR_INCOMPLETE")
    require(tuple(sorted(missing)) == permitted, "PAIR_INCOMPLETE")
    audit.excluded = tuple(r.key for r in rows if r.unit in missing)
    return tuple(r for r in rows if r.unit not in missing)


def encoding(
    rows: tuple[Observation, ...], units: Keys, q: Question, rule: Formula
) -> tuple[Keys, Matrix, tuple[float, ...]]:
    paired = rule.kind == "paired"
    batches = rule.batch_levels
    require(rule.reference == q.denominator, "DESIGN_MISMATCH")
    if batches:
        distinct(batches)
        require({r.batch for r in rows} == set(batches), "DESIGN_MISMATCH")
    else:
        require(all(r.batch is None for r in rows), "DESIGN_MISMATCH")
    base = units if paired else ("intercept",)
    columns = (*base, *(f"batch[{b}]" for b in batches[1:]), f"{q.numerator}_minus_{q.denominator}")
    distinct(columns)
    # Bound dense decompositions before allocating rows, including saturated designs.
    require(len(columns) <= 256 and len(rows) * len(columns) <= 65536, "RESOURCE_LIMIT")

    def encode(r: Observation) -> tuple[float, ...]:
        first = tuple(float(r.unit == u) for u in units) if paired else (1.0,)
        treatment = float(r.arm == q.numerator) - (0.5 if paired else 0.0)
        return (*first, *(float(r.batch == b) for b in batches[1:]), treatment)

    x = tuple(encode(r) for r in rows)
    return columns, x, (0.0,) * (len(columns) - 1) + (1.0,)


def layout(
    rows: tuple[Observation, ...],
    q: Question,
    rule: Formula,
    profile: Profile,
    permitted: Keys,
    audit: AuditTrail,
) -> Layout:
    with audit.checking(
        "identity, repeated libraries, time, arms and blind pair exclusions",
        "Describe observed units separately, without inference.",
    ):
        rows = complete(rows, q, rule, permitted, audit)
    units = tuple(dict.fromkeys(str(r.unit) for r in rows))
    a, b = (len({r.unit for r in rows if r.arm == arm}) for arm in q.arms)
    with audit.checking("independent unit replication and method limits"):
        require(
            profile.max_units >= len(units)
            and profile.min_per_arm >= 2
            and min(a, b) >= rule.minimum_per_arm >= profile.min_per_arm
            and profile.min_df >= 1
            and 1 <= profile.max_condition <= 1000,
            "UNSUPPORTED_DESIGN",
        )
    with audit.checking("fixed factor levels, nuisance policy, reference and coefficient basis"):
        names, x, c = encoding(rows, units, q, rule)
    with audit.checking(
        "full rank, estimable contrast, conditioning and residual df",
        "Limit interpretation to observed arm-by-batch strata.",
    ):
        try:
            d = design_matrix_diagnostics(x, condition_number_limit=profile.max_condition)
            # c must lie in the row space, independent of a numerical solve's success.
            require(np.linalg.matrix_rank((*x, c)) == d["rank"], "NOT_ESTIMABLE")
        except (np.linalg.LinAlgError, FloatingPointError) as exc:
            raise Refusal("NOT_ESTIMABLE") from exc
        require(
            d["condition_number_validated"]
            and d["rank"] == len(c)
            and d["residual_df"] >= profile.min_df
            and math.isfinite(d["standardized_condition_number"]),
            "NOT_ESTIMABLE",
        )
    return Layout(
        rows,
        units,
        names,
        x,
        c,
        d["rank"],
        d["residual_df"],
        d["standardized_condition_number"],
        (a, b),
    )
