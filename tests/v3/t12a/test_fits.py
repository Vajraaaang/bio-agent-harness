"""A14c numerical controls use hand-counted fractions and independent SciPy t tests."""

import json
from dataclasses import replace
from math import asin, sqrt
from pathlib import Path

import pytest
from scipy import stats

from devharness.bio.estimands.evidence import DesignRefusal
from devharness.bio.methods.composition import compile_composition, fit_composition
from devharness.bio.methods.composition.model import Gap

from ..custody.fixtures import CODEC
from .fixtures import COUNTS, TOTALS, experiment


def close(expected: float, actual: float | None) -> None:
    assert actual is not None
    assert actual == pytest.approx(expected, rel=0, abs=1e-12)


@pytest.mark.parametrize("paired", [False, True])
@pytest.mark.parametrize("unchanged", [False, True])
def test_independent_oracle(tmp_path: Path, paired: bool, unchanged: bool) -> None:
    host = experiment(tmp_path, paired=paired, unchanged=unchanged)
    raw = host.submit()
    frozen = compile_composition(CODEC, host, raw)
    result = fit_composition(CODEC, host, raw, frozen.digest, frozen.inputs.encode())
    report = result.report
    assert report.test == ("paired_t" if paired else "welch_t")
    assert report.scale == "arcsine square root of retained-cell fraction (radians)"
    assert all(group.fitted_units == (4, 4, 0, 0) for group in report.groups)
    assert report.within_state_expression == "NOT_EVALUATED"
    assert report.family == frozen.family.key and report.family_size == 4
    assert report.numerator == "active" and report.reference == "control"
    assert type(report).read(report.encode()) == report
    records = {r.digest: r.payload for r in result.evidence.records}
    outputs = [records[k] for k in report.results]
    assert tuple(out["hypothesis_digest"] for out in outputs) == frozen.family.ordered
    assert [out["feature_id"] for out in outputs] == ["alpha", "beta", "delta", "gamma"]
    probs = []
    for j in range(2):
        props = [x[j] / n for x, n in zip(COUNTS, TOTALS, strict=True)]
        if unchanged:
            props[4:] = reversed(props[:4])
        expected = [asin(sqrt(p)) for p in props]
        for row in report.rows:
            i = int(row.observation[1])
            assert row.proportions[j] == props[i]
            close(expected[i], row.transformed[j])
        left, right = expected[4:], expected[:4]
        oracle = (
            stats.ttest_rel(left, right)
            if paired
            else stats.ttest_ind(left, right, equal_var=False)
        )
        out = outputs[j]
        assert out["biological_unit_count"] == (4 if paired else 8)
        assert out["effect_scale"] == report.scale and out["status"] == "estimated"
        assert out["convergence_status"] == "converged"
        close(sum(left) / 4 - sum(right) / 4, out["effect"])
        close(oracle.pvalue, out["p_value"])
        close(oracle.statistic, report.statistics[j])
        close(oracle.df, report.df[j])
        if unchanged:
            close(0.0, out["effect"])
            close(1.0, out["p_value"])
        else:
            assert (out["effect"] > 0) == (j == 0)
            close(out["effect"] / oracle.statistic, out["standard_error"])
        probs.append(oracle.pvalue)
        assert 0 <= out["p_value"] <= out["q_bh"] <= 1
    for i, q in enumerate(stats.false_discovery_control(probs + [1, 1])[:2]):
        close(q, outputs[i]["q_bh"])
    lo, hi = sorted(range(2), key=probs.__getitem__)
    close(min(1, 4 * probs[lo]), outputs[lo]["adjusted_p_holm"])
    close(min(1, max(4 * probs[lo], 3 * probs[hi])), outputs[hi]["adjusted_p_holm"])
    for i, status, reason in ((2, "unavailable", "MISSING_POPULATION"), (3, "failed", "SINGULAR")):
        assert outputs[i]["status"] == status and outputs[i]["reason_code"] == reason
        for field in (
            "p_value",
            "q_bh",
            "adjusted_p_holm",
            "effect",
            "standard_error",
            "lower_bound",
            "upper_bound",
        ):
            assert outputs[i][field] is None
        assert report.df[i] is report.statistics[i] is None
    assert records[outputs[0]["group_denominators"]]["groups"][0]["observed_zero"] == 1
    assert records[outputs[2]["group_denominators"]]["groups"][0]["absent_population"] == 4


def test_missing_is_never_a_zero(tmp_path: Path) -> None:
    host = experiment(tmp_path, paired=True)
    table = host.table.model_dump(mode="json")
    table["rows"][0][8] = None
    host.table = type(host.table).model_validate_json(json.dumps(table))
    gap = Gap(observation="s7", population="alpha", reason="MISSING_MEASUREMENT")
    host.change(gaps=(*host.reference.protocol.gaps, gap))
    host.reference = replace(host.reference, table=host.table.digest())
    raw = host.submit()
    frozen = compile_composition(CODEC, host, raw)
    result = fit_composition(CODEC, host, raw, frozen.digest, frozen.inputs.encode())
    records = {r.digest: r.payload for r in result.evidence.records}
    missing = records[result.report.results[0]]
    assert missing["reason_code"] == "MISSING_MEASUREMENT" and missing["effect"] is None
    groups = records[missing["group_denominators"]]["groups"]
    assert groups[1]["missing_measurement"] == groups[0]["observed_zero"] == 1
    assert result.report.groups[1].totals[0] is None
    assert records[result.report.results[1]]["status"] == "estimated"


def test_design_substitution_and_stale_host(tmp_path: Path) -> None:
    host = experiment(tmp_path)
    raw = host.submit()
    frozen = compile_composition(CODEC, host, raw)
    d = frozen.inputs
    for changes in (
        dict(units=d.units[::-1]),
        dict(x=d.x[::-1]),
        dict(c=(0.0, -1.0)),
        dict(features=d.features[:-1]),
        dict(family="1" * 64),
        dict(response="f" * 64),
        dict(membership=d.membership[::-1]),
    ):
        with pytest.raises(DesignRefusal, match="DESIGN_MISMATCH"):
            fit_composition(CODEC, host, raw, frozen.digest, d.model_copy(update=changes).encode())
    with pytest.raises(DesignRefusal, match="INPUT_MISMATCH"):
        fit_composition(CODEC, host, raw, "0" * 64, d.encode())
    host.live.host.active = False
    with pytest.raises(DesignRefusal, match="INPUT_MISMATCH"):
        fit_composition(CODEC, host, raw, frozen.digest, d.encode())


def test_unequal_groups_and_permuted_columns(tmp_path: Path) -> None:
    host = experiment(tmp_path, incomplete=True)
    raw = host.submit()
    frozen = compile_composition(CODEC, host, raw)
    assert frozen.inputs.denominators == (4, 3)
    # Independently re-authorized input with numeric run IDs changed and both axes flipped.
    changed = tuple((*r[:1], 7000, *r[2:])[::-1] for r in reversed(host.table.rows))
    host.table = host.table.model_copy(update=dict(columns=host.table.columns[::-1], rows=changed))
    host.reference = replace(host.reference, table=host.table.digest())
    second = compile_composition(CODEC, host, host.submit())
    assert second.inputs.response == frozen.inputs.response and second.digest != frozen.digest
    out = fit_composition(CODEC, host, host.submit(), second.digest, second.inputs.encode())
    result = next(r.payload for r in out.evidence.records if r.digest == out.report.results[0])
    assert result["biological_unit_count"] == 7
    oracle = stats.ttest_ind(
        [asin(sqrt(x)) for x in [0.5, 0.75, 0.625]],
        [asin(sqrt(x)) for x in [0, 0.25, 0.25, 0.5]],
        equal_var=False,
    )
    close(oracle.pvalue, result["p_value"])
    close(oracle.df, out.report.df[0])


def test_unresolved_tail_is_a_failure(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    host = experiment(tmp_path)
    raw = host.submit()
    frozen = compile_composition(CODEC, host, raw)
    tails = iter((0.0, float("nan")))
    monkeypatch.setattr(
        "devharness.bio.methods.composition.estimate.stdtr", lambda df, x: next(tails)
    )
    out = fit_composition(CODEC, host, raw, frozen.digest, frozen.inputs.encode())
    records = {r.digest: r.payload for r in out.evidence.records}
    for key in out.report.results[:2]:
        row = records[key]
        assert row["status"] == "failed" and row["reason_code"] == "UNSUPPORTED"
        assert row["p_value"] is row["q_bh"] is row["adjusted_p_holm"] is None
        assert row["effect"] is row["standard_error"] is None
    assert out.report.family_size == 4
