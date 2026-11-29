"""Synthetic B12 execution and independent checks of calibration and custody."""

import hashlib
import json

import numpy as np
import pandas as pd
import pytest

from devbench.core import phenotype_prediction as prediction


def _digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _data(root, task="multiclass", prefix="development", shift=0):
    rng = np.random.default_rng(751 if prefix == "development" else 105)
    n = 54
    labels = np.tile(
        [0, 1, 2] if task == "multiclass" else [0, 1],
        n // (3 if task == "multiclass" else 2),
    )
    ids = [f"{prefix}-sample-{i}" for i in range(n)]
    metadata = pd.DataFrame(
        {
            "sample_id": ids,
            "donor_id": [f"{prefix}-donor-{i}" for i in range(n)],
            "cohort_id": [f"{prefix}-site-{i // 6}" for i in range(n)],
        }
    )
    values = rng.poisson(15, (n, 10))
    if task == "survival":
        signal = rng.uniform(-1, 1, n)
        values[:, 0] += np.rint(100 * np.exp(2 * signal)).astype(int)
        event_time = 6 * np.exp(-1.8 * signal + rng.normal(0, 0.08, n))
        censor_time = rng.uniform(4, 30, n)
        metadata["time"] = np.minimum(event_time, censor_time)
        metadata["event"] = (event_time <= censor_time).astype(int)
    else:
        metadata["label"] = (
            np.array(["alpha", "beta", "gamma"])[labels]
            if (task == "multiclass")
            else labels
        )
        values[np.arange(n), labels] += 75
    values[:, 3] += shift
    values[:, -1] = 0 if prefix == "development" else rng.integers(12, 89, n)
    counts = pd.DataFrame(values, columns=[f"gene-{i}" for i in range(10)])
    counts.insert(0, "sample_id", ids)
    cp, mp = root / f"{prefix}-counts.csv", root / f"{prefix}-meta.csv"
    counts.to_csv(cp, index=False)
    metadata.to_csv(mp, index=False)
    return cp, mp


def _spec(cp, mp, task="multiclass", external=None):
    return prediction.PhenotypePredictionSpec(
        format="devbench.phenotype-prediction/2",
        task_type=task,
        survival_horizon=6.0 if task == "survival" else None,
        counts_sha256=_digest(cp),
        metadata_sha256=_digest(mp),
        external_counts_sha256=_digest(external[0]) if external else None,
        external_metadata_sha256=_digest(external[1]) if external else None,
        n_splits=3,
        inner_splits=2,
        n_hvg=9,
        regularization_c=(0.1, 1.0),
    )


@pytest.mark.parametrize(
    "task,metric",
    [("binary", "roc_auc"), ("multiclass", "macro_roc_auc"), ("survival", "harrell_c")],
)
def test_prediction_and_transport_freeze(tmp_path, monkeypatch, task, metric):
    cp, mp = _data(tmp_path, task)
    ce, me = _data(tmp_path, task, "external", shift=100)
    # External CSV may have a different order on both axes.
    table = pd.read_csv(ce)
    table.iloc[::-1, ::-1].to_csv(ce, index=False)
    spec = _spec(cp, mp, task, external=(ce, me))
    events = []
    read = prediction.read_count_and_metadata
    fit = prediction._fit_v2

    def record_read(path, *args):
        events.append("external" if path == ce else "training")
        return read(path, *args)

    def record_fit(x, *args):
        events.append(f"fit-{len(x)}")
        return fit(x, *args)

    monkeypatch.setattr(prediction, "read_count_and_metadata", record_read)
    monkeypatch.setattr(prediction, "_fit_v2", record_fit)
    result = prediction.fit_phenotype_prediction(
        cp, mp, spec, external_counts_path=ce, external_metadata_path=me
    )
    assert events[-2:] == ["fit-54", "external"]
    external = result["external_transportability"]
    assert result["transportability_status"] == "evaluated_external_cohort"
    assert external["transportability_status"] == result["transportability_status"]
    state = json.loads(json.dumps(result["frozen_model_state"], allow_nan=False))
    assert prediction.content_sha256(state) == result["frozen_model_sha256"]
    if task == "binary":
        # Independently replay the frozen model on the re-ordered external CSV.
        external_frame = pd.read_csv(ce).set_index("sample_id")
        raw = external_frame[state["feature_axis"]].to_numpy()
        normalized = np.log1p(raw / raw.sum(axis=1, keepdims=True) * 10000)
        features = (normalized[:, state["selected_indices"]] - state["mean"]) / state[
            "scale"
        ]
        logits = (features @ np.array(state["coef"]).T + state["intercept"]).ravel()
        truth = (
            pd.read_csv(me)
            .set_index("sample_id")
            .loc[external_frame.index, "label"]
            .to_numpy()
        )
        replayed_brier = np.mean((1 / (1 + np.exp(-logits)) - truth) ** 2)
        assert replayed_brier == pytest.approx(external["metrics"]["brier_score"])
    for record in external["calibration_drift"]["slope_by_class"].values():
        if record["difference"] is not None:
            assert record["difference"] == pytest.approx(
                record["evaluation"] - record["development"]
            )
    assert external["metrics"][metric] > 0.82
    assert external["feature_shift"]["standardized_mean_differences"]["gene-3"] > 1
    assert "gene-9" not in external["selected_features"]
    drift = external["calibration_drift"]["brier_difference"]
    assert drift == pytest.approx(
        external["metrics"]["brier_score"]
        - result["out_of_fold_metrics"]["brier_score"]
    )
    assert result["out_of_fold_metrics"][metric] > 0.85
    assert external["feature_shift"]["max_absolute_standardized_mean_difference"] > 1
    assert external["frozen_model_sha256"] == result["frozen_model_sha256"]
    assert "gene-9" not in external["selected_features"]
    assert external["calibration_drift"]["ece_difference"] == pytest.approx(
        external["metrics"]["calibration_error"]
        - result["out_of_fold_metrics"]["calibration_error"]
    )
    assert result["input_sha256s"]["external_counts"] == _digest(ce)
    assert result["clinical_release_allowed"] is False
    assert result["format"] == "devbench.phenotype-prediction-result/2"
    json.dumps(result, allow_nan=False)
    _assert_calibration_sidecar(result)
    if task == "multiclass":
        metrics = result["out_of_fold_metrics"]
        assert (
            min(
                metrics[k]
                for k in ("macro_pr_auc", "weighted_pr_auc", "weighted_roc_auc")
            )
            > 0.9
        )
        assert 0 <= metrics["log_loss"] < 1.0
    elif task == "survival":
        assert result["out_of_fold_metrics"]["ipcw_brier_score"] < 0.23


def _assert_calibration_sidecar(result):
    sidecar = result["calibration_sidecar"]
    assert sidecar["clinical_release_allowed"] is False
    reconstructed = 0.0
    for curve in sidecar["curves"].values():
        assert sum(row["count"] for row in curve["bins"]) == 54
        for row in curve["bins"]:
            assert {"predicted_mean", "observed_rate", "count"} <= row.keys()
            if row["weight"] > 0:
                assert (
                    0 <= row["predicted_mean"] <= 1 and 0 <= row["observed_rate"] <= 1
                )
        assert 0 <= curve["ece"] <= 1
        assert "calibration_slope" in curve and "calibration_intercept" in curve
        dec = curve["brier_decomposition"]
        reconstructed += (
            dec["reliability"]
            - dec["resolution"]
            + dec["uncertainty"]
            + dec["within_bin_remainder"]
        ) * dec["weight_sum_over_n"]
    assert reconstructed == pytest.approx(result["out_of_fold_metrics"]["brier_score"])


def test_donor_repeats_and_cohorts_disjoint_at_both_levels(tmp_path, monkeypatch):
    cp, mp = _data(tmp_path)
    frame = pd.read_csv(mp)
    frame["cohort_id"] = [f"cohort-{i // 6}-{(i % 6) // 3}" for i in range(len(frame))]
    frame["site_id"] = [f"site-{i // 6}-{i % 2}" for i in range(len(frame))]
    frame.to_csv(mp, index=False)
    for path in (cp, mp):
        table = pd.read_csv(path)
        repeat = table.iloc[[0]].assign(sample_id="extra-sample")
        pd.concat([table, repeat]).to_csv(path, index=False)
    checked = []
    folds = prediction._donor_folds

    def check(donors, n_splits, spec):
        for train, test in folds(donors, n_splits, spec):
            assert set(donors.index[train]).isdisjoint(donors.index[test])
            assert set(donors.iloc[train].cohort_id).isdisjoint(
                donors.iloc[test].cohort_id
            )
            assert set(donors.iloc[train].site_id).isdisjoint(donors.iloc[test].site_id)
            checked.append((len(donors), n_splits))
            yield train, test

    monkeypatch.setattr(prediction, "_donor_folds", check)
    result = prediction.fit_phenotype_prediction(cp, mp, _spec(cp, mp))
    assert len(result["out_of_fold_donor_predictions"]) == 54
    assert result["cv_group_columns"] == ["cohort_id", "site_id"]
    assert result["transportability_status"] == "not_evaluated"
    assert {row["site_id"] for row in result["out_of_fold_donor_predictions"]} == set(
        frame.site_id
    )
    assert sorted(checked) == [(36, 2)] * 6 + [(54, 2)] * 2 + [(54, 3)] * 3


def test_ipcw_censoring_and_risk_ties_by_hand():
    # Training has one censor at t=2 among three at risk, G(3)=2/3.
    donors = pd.DataFrame(dict(time=[1.0, 2.0, 3.0, 4.0], event=[1, 0, 1, 1]))
    features = np.zeros((4, 1))
    fit = prediction._Cox.fit(features, donors, 1.0, 3.0)
    p = fit.predict(features, donors)
    assert p["ipcw"].tolist() == pytest.approx([1.0, 0.0, 1.5, 1.5])
    assert p["outcome"].tolist() == [1, 0, 1, 0]
    expected = 1 - np.exp(-1 / 4 - 1 / 2)
    assert np.allclose(p["probability"], expected)
    true_brier = ((1 - expected) ** 2 * 2.5 + expected**2 * 1.5) / 4
    assert np.mean(p.ipcw * (p.probability - p.outcome) ** 2) == pytest.approx(
        true_brier
    )
    # One tied-risk pair contributes half, the two censored/late pairs are excluded.
    assert (
        prediction._harrell_c(
            np.array([1, 2, 3]), np.array([1, 0, 0]), np.array([2, 2, 1])
        )
        == 0.75
    )


@pytest.mark.parametrize(
    "failure", ["donor_id", "cohort_id", "sample_id", "digest", "axis"]
)
def test_external_admission(tmp_path, failure):
    cp, mp = _data(tmp_path, "binary")
    ce, me = _data(tmp_path, "binary", "external")
    if failure in {"donor_id", "cohort_id", "sample_id"}:
        train, test = pd.read_csv(mp), pd.read_csv(me)
        test.loc[0, failure] = train.loc[0, failure]
        test.to_csv(me, index=False)
        if failure == "sample_id":
            counts = pd.read_csv(ce)
            counts.loc[0, "sample_id"] = test.loc[0, "sample_id"]
            counts.to_csv(ce, index=False)
    elif failure == "axis":
        pd.read_csv(ce).rename(columns={"gene-0": "other"}).to_csv(ce, index=False)
    spec = _spec(cp, mp, "binary", external=(ce, me))
    if failure == "digest":
        me.write_bytes(me.read_bytes() + b"\n")
    expected = (
        "digest_mismatch"
        if failure == "digest"
        else ("feature_axis" if failure == "axis" else "leakage")
    )
    with pytest.raises(ValueError, match=expected):
        prediction.fit_phenotype_prediction(
            cp, mp, spec, external_counts_path=ce, external_metadata_path=me
        )


def test_version_and_horizon_guardrails(tmp_path):
    cp, mp = _data(tmp_path, "survival")
    spec = _spec(cp, mp, "survival")
    with pytest.raises(ValueError, match="requires_version_2"):
        prediction.fit_phenotype_prediction(
            cp,
            mp,
            spec.model_copy(update={"format": "devbench.phenotype-prediction/1"}),
        )
    with pytest.raises(ValueError, match="horizon_required"):
        prediction.fit_phenotype_prediction(
            cp, mp, spec.model_copy(update={"survival_horizon": None})
        )
    with pytest.raises(ValueError, match="horizon_outside"):
        prediction.fit_phenotype_prediction(
            cp, mp, spec.model_copy(update={"survival_horizon": 1000.0})
        )


def test_locked_survival_and_external_are_distinct_frozen_evidence(tmp_path):
    cp, mp = _data(tmp_path, "survival")
    ce, me = _data(tmp_path, "survival", "external")
    for path in (mp, me):
        data = pd.read_csv(path)
        data["site_id"] = "site-" + data["cohort_id"]
        data.to_csv(path, index=False)
    spec = _spec(cp, mp, "survival", external=(ce, me))
    xc, mc = pd.read_csv(ce).set_index("sample_id"), pd.read_csv(me)
    path = tmp_path / "locked.json"
    rows = [
        {
            "observation": f"locked-sample-{i}",
            "unit": f"locked-donor-{i}",
            "cohort": "locked-cohort",
            "site": "locked-site",
            "time": row.time,
            "event": row.event,
            "counts": xc.loc[row.sample_id].tolist(),
        }
        for i, row in enumerate(mc.itertuples())
    ]
    path.write_text(json.dumps({"features": xc.columns.tolist(), "rows": rows}))
    spec = spec.model_copy(
        update={"independent_evaluation_partition_sha256": _digest(path)}
    )
    result = prediction.fit_phenotype_prediction(
        cp,
        mp,
        spec,
        independent_evaluation_partition=path,
        external_counts_path=ce,
        external_metadata_path=me,
    )
    assert (
        result["frozen_model_sha256"]
        == result["independent_evaluation"]["frozen_model_sha256"]
    )
    assert (
        result["external_transportability"]["frozen_model_sha256"]
        == result["frozen_model_sha256"]
    )
    assert "gene-9" not in result["independent_evaluation"]["selected_features"]
    # An independent file could still contain the very same donor as a locked artifact.
    mc.loc[0, "donor_id"] = "locked-donor-0"
    mc.to_csv(me, index=False)
    spec = spec.model_copy(update={"external_metadata_sha256": _digest(me)})
    with pytest.raises(ValueError, match="donor_leakage"):
        prediction.fit_phenotype_prediction(
            cp,
            mp,
            spec,
            independent_evaluation_partition=path,
            external_counts_path=ce,
            external_metadata_path=me,
        )


def test_external_cohort_membership_required(tmp_path):
    cp, mp = _data(tmp_path)
    ce, me = _data(tmp_path, prefix="external")
    for path in (mp, me):
        pd.read_csv(path).drop(columns="cohort_id").to_csv(path, index=False)
    with pytest.raises(ValueError, match="attested_cohort_ids"):
        prediction.fit_phenotype_prediction(
            cp,
            mp,
            _spec(cp, mp, external=(ce, me)),
            external_counts_path=ce,
            external_metadata_path=me,
        )


@pytest.mark.parametrize("missing", [False, True], ids=["shared_site", "missing_site"])
def test_external_site_identity_checked(tmp_path, missing):
    cp, mp = _data(tmp_path)
    ce, me = _data(tmp_path, prefix="external")
    train, test = pd.read_csv(mp), pd.read_csv(me)
    train["site_id"] = train["cohort_id"].map(lambda c: f"site-{c}")
    train.to_csv(mp, index=False)
    if not missing:
        test["site_id"] = test["cohort_id"].map(lambda c: f"site-{c}")
        test.loc[0, "site_id"] = train.loc[0, "site_id"]
        test.to_csv(me, index=False)
    with pytest.raises(
        ValueError, match="matching_site" if missing else "site_leakage"
    ):
        prediction.fit_phenotype_prediction(
            cp,
            mp,
            _spec(cp, mp, external=(ce, me)),
            external_counts_path=ce,
            external_metadata_path=me,
        )


def test_survival_censored_stratum_requires_independent_groups(tmp_path):
    cp, mp = _data(tmp_path, "survival")
    frame = pd.read_csv(mp)
    frame["event"] = 1
    frame.loc[:2, "event"] = 0  # all three censored donors share one cohort
    frame.to_csv(mp, index=False)
    with pytest.raises(ValueError, match="insufficient_independent_groups"):
        prediction.fit_phenotype_prediction(cp, mp, _spec(cp, mp, "survival"))


def test_undefined_class_calibration_drift_preserves_reason(tmp_path):
    cp, mp = _data(tmp_path)
    ce, me = _data(tmp_path, prefix="external")
    frame = pd.read_csv(ce)
    frame.iloc[:, 1:] = np.tile(frame.iloc[0, 1:].to_numpy(), (len(frame), 1))
    frame.to_csv(ce, index=False)
    receipt = prediction.fit_phenotype_prediction(
        cp,
        mp,
        _spec(cp, mp, external=(ce, me)),
        external_counts_path=ce,
        external_metadata_path=me,
    )
    drift = receipt["external_transportability"]["calibration_drift"]["slope_by_class"]
    assert set(drift) == {"alpha", "beta", "gamma"}
    for record in drift.values():
        assert record["difference"] is None
        assert record["evaluation"] is None
        assert record["evaluation_missing_reason"] == "constant_predictions"
