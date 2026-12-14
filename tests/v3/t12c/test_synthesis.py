"""Public entry controls. Complete feature axes are independent of method output."""

from collections.abc import Mapping
from math import erfc, sqrt
from pathlib import Path
from statistics import NormalDist

import pytest

from devharness.bio.methods.cohorts.adapter import synthesize
from devharness.bio.methods.cohorts.alignment import prepare
from devharness.custody.v3.codec import Refusal

from .fixtures import panel
from .tables import batch


def test_five_matching_signs_are_not_replication(tmp_path: Path) -> None:
    axis = tuple("abcde")
    host = panel(tmp_path, (axis, axis), direction="positive")
    frozen = prepare(host.trust, host)
    external = (0.04, 0.04, 0.4, 0.4, 0.4)
    effects = tuple((NormalDist().inv_cdf(1 - p), 1.0) for p in external)
    tables = batch(host, frozen, (((3.0, 1.0),) * 5, effects))
    report = synthesize(host.trust, host, frozen.freeze.digest(), tables.encode())
    assert report.correspondence.matching == report.correspondence.total == 5
    assert len(report.external) == len(report.meta) == 5
    for i, row in enumerate(report.external):
        assert row.p == pytest.approx(external[i])
        assert row.bh == pytest.approx(0.1 if i < 2 else 0.4)
        assert row.holm == pytest.approx(0.2 if i < 2 else 1.0)
        assert row.replication_allowed is False
    assert report.qualification == "NOT_EVALUATED" and report.clinical_release_allowed is False
    a, b = tables.tables
    selected = tables.model_copy(
        update=dict(tables=(a, b.model_copy(update=dict(rows=b.rows[:2]))))
    )
    with pytest.raises(Refusal, match="INPUT_MISMATCH"):
        synthesize(host.trust, host, frozen.freeze.digest(), selected.encode())
    host.results[frozen.freeze.digest()] = selected.digest()
    with pytest.raises(Refusal, match="FAMILY_MISMATCH"):
        synthesize(host.trust, host, frozen.freeze.digest(), selected.encode())


def test_opposite_zero_and_small_components(tmp_path: Path) -> None:
    host = panel(tmp_path, (tuple("abc"),) * 2, direction="negative")
    pre = prepare(host.trust, host)
    data = batch(host, pre, (((-4.0, 1.0),) * 3, ((2.0, 1.0), (0.0, 1.0), (-3.0, 1.0))))
    report = synthesize(host.trust, host, pre.freeze.digest(), data.encode())
    assert report.correspondence.opposite == report.correspondence.zeros == 1
    a, b, c = report.external
    assert a.p is not None and a.p > 0.97 and b.p == 0.5
    assert c.p == pytest.approx(erfc(3 / sqrt(2)) / 2)
    assert c.holm == pytest.approx(3 * erfc(3 / sqrt(2)) / 2)
    assert not any(row.replication_allowed for row in report.external)


def test_missing_k_and_leave_one_out(tmp_path: Path) -> None:
    host = panel(tmp_path, (tuple("abc"), tuple("ab"), ("a",)))
    host.register(estimator="random", fallback="exploratory_declared")
    pre = prepare(host.trust, host)
    tables = batch(
        host, pre, (((-2.0, 1.0), (1.0, 1.0), (3.0, 1.0)), ((0.0, 1.0), (3.0, 2.0)), ((2.0, 1.0),))
    )
    report = synthesize(host.trust, host, pre.freeze.digest(), tables.encode())
    studies = tuple(s.study for s in host.plan.studies)
    a, b, c = report.meta
    assert a.fit.method == "DL" and a.fit.k == 3 and not a.missing
    assert b.fit.method == "fixed" and b.fit.k == 2
    assert b.fit.fallback == "exploratory_declared" and b.fit.estimate
    assert b.fit.fallback_reason == "RANDOM_REQUIRES_THREE"
    assert b.fit.estimate.effect == 7 / 5 and b.fit.estimate.q == 4 / 5
    assert b.included == studies[:2] and b.missing == studies[2:]
    assert b.bh == b.holm == pytest.approx(3 * erfc(1.4 / sqrt(1.6)))
    assert c.fit.estimate is None and c.fit.k == 1 and c.bh is None and c.holm is None
    assert c.components[1].reason == "OUTSIDE_AXIS"
    assert [f.omitted for f in a.folds] == list(studies)
    assert [f.fit.estimate.effect for f in a.folds if f.fit and f.fit.estimate] == [1.0, 0.0, -1.0]
    assert all(f.fit is None or f.fit.estimate is None for f in b.folds)
    assert b.folds[-1].reason == "NOT_CONTRIBUTING"
    assert all(r.p is None for r in report.external)
    assert report == type(report).read(report.encode())
    assert report == synthesize(host.trust, host, pre.freeze.digest(), tables.encode())


def test_identical_study_tables_under_aliases(tmp_path: Path) -> None:
    host = panel(tmp_path)
    pre = prepare(host.trust, host)
    values = ((1.0, 1.0), (2.0, 1.0))
    tables = batch(host, pre, (values, values))
    a, b = tables.tables
    duplicate = tables.model_copy(
        update=dict(tables=(a, b.model_copy(update=dict(rows=b.rows[::-1]))))
    )
    host.results[pre.freeze.digest()] = duplicate.digest()
    with pytest.raises(Refusal, match="UNIT_OVERLAP"):
        synthesize(host.trust, host, pre.freeze.digest(), duplicate.encode())


def test_frozen_fallback_keeps_its_own_sensitivity_family(tmp_path: Path) -> None:
    host = panel(tmp_path, (("a", "b"), ("a", "b"), ("a",)))
    host.register(estimator="random", fallback="exploratory_declared")
    pre = prepare(host.trust, host)
    tables = batch(host, pre, (((2.0, 1.0), (1.5, 1.0)), ((2.2, 1.0), (1.7, 1.0)), ((2.1, 1.0),)))
    report = synthesize(host.trust, host, pre.freeze.digest(), tables.encode())
    a, b = report.meta
    assert a.family == pre.freeze.family and b.family == pre.freeze.sensitivity_family
    assert a.family != b.family
    for row in (a, b):
        assert row.fit.estimate and row.bh == pytest.approx(min(1.0, 2 * row.fit.estimate.p))
    host.register(fallback="none")
    with pytest.raises(Refusal, match="INPUT_MISMATCH"):
        synthesize(host.trust, host, pre.freeze.digest(), tables.encode())


def test_per_feature_missingness_and_frozen_denominator(tmp_path: Path) -> None:
    host = panel(tmp_path, (tuple("abcde"),) * 2, direction="positive", change="filter")
    pre = prepare(host.trust, host)
    tables = batch(
        host,
        pre,
        (
            ((3.0, 1.0), "MISSING_POPULATION", "MISSING_MEASUREMENT", "SINGULAR", (0.0, 1.0)),
            ((2.5, 1.0), "FILTERED", "FILTERED", "FILTERED", "FILTERED"),
        ),
    )
    report = synthesize(host.trust, host, pre.freeze.digest(), tables.encode())
    assert [row.fit.k for row in report.meta] == [2, 0, 0, 0, 1]
    assert [row.components[0].reason for row in report.meta] == [
        None,
        "MISSING_POPULATION",
        "MISSING_MEASUREMENT",
        "SINGULAR",
        None,
    ]
    assert report.meta[-1].components[0].effect == 0
    assert report.correspondence.incomplete == 4
    assert report.external[0].holm == pytest.approx(5 * NormalDist().cdf(-2.5))
    assert report.external[0].bh == report.external[0].holm
    assert all(row.p is None and row.bh is None for row in report.external[1:])


def test_malformed_or_substituted_inputs(tmp_path: Path) -> None:
    host = panel(tmp_path)
    pre = prepare(host.trust, host)
    tables = batch(host, pre, (((1.0, 1.0), (2.0, 1.0)), ((2.0, 2.0), (3.0, 1.0))))
    a, b = tables.tables
    x, y = b.rows
    patches: tuple[Mapping[str, object], ...] = (
        dict(scale="log2_fold_change"),
        dict(design=a.design),
        dict(study=a.study),
        dict(realization=a.realization),
        dict(n=7),
        dict(denominators=(2, 4)),
        dict(numerator="control", denominator="active"),
        dict(publication=a.publication),
        dict(rows=(x, x)),
        dict(rows=(x, x.model_copy(update=dict(feature="other")))),
        *(
            dict(rows=(x, y.model_copy(update=change)))
            for change in (
                dict(p=0.001),
                dict(p=-0.2),
                dict(se=0.0),
                dict(effect=None),
                dict(status="failed", reason="SINGULAR"),
                dict(reason="FILTERED"),
                dict(status="filtered", reason="FILTERED", p=None, se=None, effect=None),
            )
        ),
    )
    for patch in patches:
        invalid = tables.model_copy(update=dict(tables=(a, b.model_copy(update=patch))))
        host.results[tables.freeze] = invalid.digest()
        with pytest.raises(Refusal):
            synthesize(host.trust, host, tables.freeze, invalid.encode())


def test_changed_batch_at_handoff_and_row_order(tmp_path: Path) -> None:
    host = panel(tmp_path)
    pre = prepare(host.trust, host)
    tables = batch(host, pre, (((1.0, 1.0), (2.0, 1.0)), ((2.0, 2.0), (3.0, 1.0))))
    a, b = tables.tables
    retained = pre.freeze.digest()
    original = synthesize(host.trust, host, retained, tables.encode())
    ordered = tables.model_copy(
        update=dict(tables=(a, b.model_copy(update=dict(rows=b.rows[::-1]))))
    )
    host.results[retained] = ordered.digest()
    assert synthesize(host.trust, host, retained, ordered.encode()).meta == original.meta
    host.results_read = 0
    host.withdraw = True
    with pytest.raises(Refusal, match="STALE_REVISION"):
        synthesize(host.trust, host, retained, ordered.encode())


def test_numerical_failure_keeps_contributors_and_other_rows(tmp_path: Path) -> None:
    host = panel(tmp_path)
    pre = prepare(host.trust, host)
    tables = batch(host, pre, (((1e-200, 1e-200), (2.0, 1.0)), ((2e-200, 1e-200), (3.0, 1.0))))
    report = synthesize(host.trust, host, pre.freeze.digest(), tables.encode())
    bad, good = report.meta
    assert bad.fit.reason == "NUMERIC_RANGE" and bad.fit.status == "failed" and bad.fit.k == 2
    assert bad.fit.estimate is None and bad.bh is None and bad.holm is None
    assert good.fit.estimate and good.bh == pytest.approx(2 * good.fit.estimate.p)
