"""Freeze keys independently of candidate statuses and probability reports."""

import math
from typing import Any

import pandas as pd
import pytest
from evals import graders

from devharness.bio import multiplicity


def row(fid: str, p: float | None, q: float | None) -> dict[str, Any]:
    return dict(
        feature_id=fid,
        status="estimated" if p is not None else "failed",
        effect=1.0 if p is not None else None,
        p_value=p,
        q_value=q,
    )


def test_failure_denominator(monkeypatch: pytest.MonkeyPatch) -> None:
    keys = tuple(map(str, range(1000)))
    rows = [row(k, 0.001, 0.02) if i < 50 else row(k, None, None) for i, k in enumerate(keys)]
    graders._validate_de_rows_integrity(rows, expected_features=keys)
    monkeypatch.setattr(graders, "validate_dataframe_integrity", lambda *_: {})
    monkeypatch.setattr(
        multiplicity, "adjust_probabilities", lambda *_a, **_k: [0.001] * 50 + [None] * 950
    )
    for bad in (
        rows[:50],
        rows[:-1] + [rows[0]],
        rows[:-1] + [dict(rows[-1], status="filtered")],
        rows[:-1] + [dict(rows[-1], p_value=1.0)],
        [dict(r, q_value=0.001) for r in rows[:50]] + rows[50:],
    ):
        with pytest.raises(ValueError):
            graders._validate_de_rows_integrity(bad, expected_features=keys)


def test_ties_and_mutations() -> None:
    q = 5 / 1536
    rows = [
        row("C", 2 / 1024, q),
        row("D", None, None),
        row("A", 1 / 1024, q),
        row("E", 1.0, 1.0),
        row("B", 2 / 1024, q),
    ]
    keys = tuple("CDAEB")

    def check(records: list[dict[str, Any]]) -> None:
        multiplicity.validate_dataframe_integrity(
            pd.DataFrame(records), expected_features=keys, method="BH"
        )

    check(rows)
    graders._validate_de_rows_integrity(rows, expected_features=keys)
    for bad in (
        rows[1:],
        [dict(rows[0], feature_id="B"), *rows[1:]],
        [dict(rows[0], q_value=math.nextafter(q, 1)), *rows[1:]],
        [rows[0], dict(rows[1], effect=0.0), *rows[2:]],
        [rows[0], dict(rows[1], q_value=1.0), *rows[2:]],
    ):
        with pytest.raises(ValueError):
            check(bad)
        with pytest.raises(ValueError):
            graders._validate_de_rows_integrity(bad, expected_features=keys)


def test_procedure_is_explicit() -> None:
    df = pd.DataFrame(
        [
            row("a", 0.011, 0.044),
            row("b", 0.018, 0.018 * 3),
            row("c", 0.5, 1.0),
            row("d", None, None),
        ]
    )
    keys = tuple("abcd")
    multiplicity.validate_dataframe_integrity(df)
    multiplicity.validate_dataframe_integrity(df, method="holm", expected_features=keys)
    with pytest.raises(ValueError):
        multiplicity.validate_dataframe_integrity(df, method="BH", expected_features=keys)
    df.loc[:2, "q_value"] = [0.036, 0.036, 2 / 3]
    multiplicity.validate_dataframe_integrity(df, method="BH", expected_features=keys)


def test_prefilter_and_by() -> None:
    rows = [
        row("a", 0.01, 0.02),
        row("b", None, None),
        dict(row("c", None, None), status="filtered"),
    ]
    keys = tuple("abc")
    excluded = frozenset({"c"})
    census = multiplicity.validate_dataframe_integrity(
        pd.DataFrame(rows), method="BH", expected_features=keys, prefiltered=excluded
    )
    assert (census["estimated"], census["failed"], census["filtered"], census["family_size"]) == (
        1,
        1,
        1,
        2,
    )
    graders._validate_de_rows_integrity(rows, expected_features=keys, prefiltered=excluded)
    with pytest.raises(ValueError, match="mismatch"):
        multiplicity.validate_dataframe_integrity(
            pd.DataFrame(rows), method="BY", expected_features=keys, prefiltered=excluded
        )
    rows[0]["q_value"] = 0.03
    multiplicity.validate_dataframe_integrity(
        pd.DataFrame(rows), method="BY", expected_features=keys, prefiltered=excluded
    )
