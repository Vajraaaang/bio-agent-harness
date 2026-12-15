"""T06 → T07 → T10 → T11. The truth table is specified before splitting libraries."""

import json
from hashlib import sha256
from pathlib import Path

import numpy as np
import pytest

from devharness.bio.methods.bulk.results import Report
from devharness.bio.methods.registry import Method
from devharness.runtime.backends.expression.worker import STREAM

from .fixtures import FEATURES, case
from .test_reference import BATCH, SIZES, Matrix, Y, compare


def diagnostic(report: Report, i: int) -> dict[str, object]:
    records = {r.digest: r.payload for r in report.evidence.records}
    diag = records[report.rows[i].payload["diagnostics_digest"]]
    assert diag["fallback"] == "none"
    evidence = records[diag["evidence"]]["evidence"][0]
    key = records[records[evidence]["artifact"]]["content_sha256"]

    raw = next(v for v in report.evidence.objects if sha256(v).hexdigest() == key)
    info = dict(json.loads(raw))
    assert info["attempt"] == report.attempt and info["design"] == report.design.digest
    return info


def assert_family(report: Report, method: Method) -> None:
    assert not report.clinical_release_allowed and report.qualification == "NOT_EVALUATED"
    results = [r.payload for r in report.rows]
    assert tuple(r["feature_id"] for r in results) == FEATURES
    assert [r["status"] for r in results] == ["estimated"] * 3 + [
        "unavailable",
        "failed",
        "filtered",
    ]
    assert all(r["biological_unit_count"] == 8 for r in results)
    assert all(r["estimator_digest"] == report.design.inputs.method for r in results)
    p = sorted(r["p_value"] for r in results[:3])
    for i, r in enumerate(results):
        info = diagnostic(report, i)
        if i < 3:
            assert info["actual_test"] == info["reference"]
            assert info["reference"] == ("Wald z" if method is Method.PYDESEQ else "Wald F")
            rank = p.index(r["p_value"])
            bh = min([1.0, *(6 * p[j] / (j + 1) for j in range(rank, len(p)))])
            holm = min(1.0, max((6 - j) * pj for j, pj in enumerate(p[: rank + 1])))
            assert abs(r["q_bh"] - bh) < 1e-12 and abs(r["adjusted_p_holm"] - holm) < 1e-12
        else:
            assert info["actual_test"] == "not_run"
            assert r["reason_code"] and all(
                r[k] is None
                for k in (
                    "effect",
                    "standard_error",
                    "lower_bound",
                    "upper_bound",
                    "p_value",
                    "q_bh",
                    "adjusted_p_holm",
                )
            )


@pytest.mark.parametrize("method", [Method.PYDESEQ, Method.LEGACY])
def test_a01_a02_a13_current_membership_and_actual_fit(tmp_path: Path, method: Method) -> None:
    tables: list[Matrix] = []
    for shuffle in (False, True):
        c = case(tmp_path / str(shuffle), method, shuffle=shuffle)
        report = c.run()
        data = report.design.inputs
        assert data.rank == 3 and data.residual_df == 5 and data.denominators == (4, 4)
        assert data.c == (0, 0, 1) and data.coefficients == (
            "intercept",
            "batch[B]",
            "active_minus_control",
        )
        np.testing.assert_array_equal(data.x, BATCH)
        assert data.log_offsets is not None
        np.testing.assert_allclose(np.asarray(data.log_offsets), np.log(SIZES), rtol=0, atol=1e-14)
        assert report.counts.values == c.truth
        assert data.membership == tuple((f"libobs{i}:0", f"libobs{i}:1") for i in range(8))
        assert_family(report, method)
        observed = []
        for i, row in enumerate(report.rows[:3]):
            d = diagnostic(report, i)["details"]
            assert isinstance(d, dict)
            estimate = row.payload
            observed.append(
                [
                    d["bounded" if method is Method.LEGACY else "initial"],
                    d["dispersion"],
                    estimate["effect"],
                    estimate["standard_error"],
                    estimate["p_value"],
                ]
            )
        tables.append(np.array(observed))
        history = [json.loads(raw) for _, _, raw in c.live.host.store.domain_history(STREAM, 0)]
        assert [entry["state"] for entry in history] == ["started", "recorded"]
        assert all(entry["attempt"] == report.attempt for entry in history)
        assert c.live.host.store.objects.verify(history[-1]["archive"], None)
        print(
            json.dumps(
                dict(
                    method=method,
                    shuffle=shuffle,
                    measurement=data.measurement,
                    design=report.design.digest,
                    archive=history[-1]["archive"],
                )
            )
        )
    np.testing.assert_array_equal(tables[0], tables[1])
    compare(method, Y, BATCH, SIZES, tables[0])


@pytest.mark.parametrize("method", [Method.PYDESEQ, Method.LEGACY])
@pytest.mark.parametrize("pooled", [False, True])
def test_a14a_b_paired_population(tmp_path: Path, method: Method, pooled: bool) -> None:
    c = case(tmp_path, method, shuffle=True, cells=True, pooled=pooled)
    report = c.run()
    data = report.design.inputs
    assert report.counts.values == c.truth and report.counts.roster == c.roster
    assert c.roster and sum(g.selected for g in c.roster.groups) == 40
    assert data.rank == 9 and data.residual_df == 7 and data.denominators == (8, 8)
    assert len(set(data.units)) == 8
    assert data.membership == tuple(
        tuple(f"libobs{i}{side}:{j}" for j in range(2 + side)) for i in range(8) for side in (0, 1)
    )
    assert_family(report, method)
    design = np.array(
        [
            [*(float(i == k) for k in range(8)), 0.5 if side == int(i == 1) else -0.5]
            for i in range(8)
            for side in (0, 1)
        ]
    )
    np.testing.assert_array_equal(data.x, design)
    estimates = []
    for i, row in enumerate(report.rows[:3]):
        d = diagnostic(report, i)["details"]
        assert isinstance(d, dict)
        estimates.append(
            [
                d["bounded" if method is Method.LEGACY else "initial"],
                d["dispersion"],
                row.payload["effect"],
                row.payload["standard_error"],
                row.payload["p_value"],
            ]
        )
    compare(method, np.tile(Y, (2, 1)), design, np.tile(SIZES, 2), np.asarray(estimates))


def test_a14a_absent_partner_distinct_from_zero(tmp_path: Path) -> None:
    from devharness.custody.v3.codec import Refusal

    broken = case(tmp_path / "bad", cells=True, missing=True)
    with pytest.raises(Refusal, match="PAIR_INCOMPLETE"):
        broken.run()
    assert broken.live.host.store.domain_read(STREAM)[0] == 0
    permitted = case(tmp_path / "permitted", cells=True, missing=True, permit=True)
    report = permitted.run()
    assert report.design.inputs.excluded == ("obs70",)
    assert len(report.counts.values) == 14
    assert report.counts.roster and report.counts.roster.groups[-1].selected == 0
    assert report.rows[3].payload["biological_unit_count"] == 7
    records = {r.digest: r for r in report.evidence.records}
    groups = records[report.rows[3].payload["group_denominators"]].payload["groups"]
    assert [g["absent_population"] for g in groups] == [1, 0]
    assert [g["observed_zero"] for g in groups] == [7, 7]


def test_a02_observe_physical_kernel_arguments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from devharness.bio.methods.bulk import upstream
    from devharness.bio.methods.bulk.diagnostics import Trace

    observed = []
    original = upstream.wald

    def capture(
        trace: Trace, x: Matrix, y: Matrix, c: Matrix, offsets: Matrix
    ) -> tuple[float, float, float]:
        observed.append((x.copy(), y.copy(), c.copy(), offsets.copy()))
        return original(trace, x, y, c, offsets)

    monkeypatch.setattr(upstream, "wald", capture)
    c = case(tmp_path, Method.PYDESEQ, shuffle=True, technical=False)
    report = c.run()
    assert len(observed) == 3
    for i, (x, y, contrast, offsets) in enumerate(observed):
        np.testing.assert_array_equal(x, BATCH)
        np.testing.assert_array_equal(y, Y[:, i])
        np.testing.assert_array_equal(contrast, [0.0, 0.0, 1.0])
        np.testing.assert_allclose(offsets, np.log(SIZES), rtol=0, atol=1e-14)
    assert_family(report, Method.PYDESEQ)
