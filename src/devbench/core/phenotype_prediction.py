"""Nested donor-grouped phenotype and survival prediction from raw RNA counts."""

import hashlib
import warnings
from collections.abc import Iterator
from dataclasses import dataclass
from itertools import combinations
from pathlib import Path
from typing import Any, Literal, TypeAlias

import numpy as np
import pandas as pd
from numpy.typing import NDArray
from pydantic import Field, model_serializer, model_validator
from scipy.cluster.hierarchy import DisjointSet
from scipy.optimize import minimize
from scipy.special import logit, logsumexp
from sklearn.exceptions import ConvergenceWarning
from sklearn.linear_model import LogisticRegression
from sklearn.metrics import average_precision_score, brier_score_loss, roc_auc_score
from sklearn.model_selection import StratifiedGroupKFold, StratifiedKFold
from sklearn.preprocessing import StandardScaler
from statsmodels.duration.hazard_regression import PHReg
from statsmodels.genmod.families import Binomial
from statsmodels.genmod.generalized_linear_model import GLM
from statsmodels.tools.sm_exceptions import (
    PerfectSeparationError,
    PerfectSeparationWarning,
)

from rna_kernels.normalization import log1p_counts_per_10k

from ._files import read_bounded_file
from ._hashing import decode_receipt_json
from ._rna_solver_inputs import (
    DENSE_WORK_BYTES,
    DENSE_WORK_ENTRIES,
    read_count_and_metadata,
    require_labels,
    solver_receipt,
)
from .scientific_types import FrozenContract, Sha256, content_sha256

_Floats = NDArray[np.float64]
_Ints = NDArray[np.intp]


class PhenotypePredictionSpec(FrozenContract):
    format: Literal[
        "devbench.phenotype-prediction/1", "devbench.phenotype-prediction/2"
    ] = "devbench.phenotype-prediction/1"
    counts_sha256: Sha256
    metadata_sha256: Sha256
    independent_evaluation_partition_sha256: Sha256 | None = None
    task_type: Literal["binary", "multiclass", "survival"] = "binary"
    survival_horizon: float | None = Field(default=None, gt=0)
    external_counts_sha256: Sha256 | None = None
    external_metadata_sha256: Sha256 | None = None
    n_splits: int = Field(default=5, ge=2, le=10)
    inner_splits: int = Field(default=3, ge=2, le=10)
    n_hvg: int = Field(default=200, ge=1, le=10_000)
    regularization_c: tuple[float, ...] = Field(
        default=(0.01, 0.1, 1.0, 10.0), min_length=1, max_length=16
    )
    seed: int = Field(default=0, ge=0, le=2**32 - 1)

    @model_serializer(mode="wrap")
    def serialize_version(self, handler):
        record = handler(self)
        if self.format.endswith("/1"):
            for name in (
                "task_type",
                "survival_horizon",
                "external_counts_sha256",
                "external_metadata_sha256",
            ):
                record.pop(name, None)
        return record

    @model_validator(mode="after")
    def valid_task(self) -> "PhenotypePredictionSpec":
        if (self.external_counts_sha256 is None) != (
            self.external_metadata_sha256 is None
        ):
            raise ValueError("external_partition_requires_both_input_digests")
        if self.format.endswith("/1") and (
            self.task_type != "binary" or self.external_counts_sha256 is not None
        ):
            raise ValueError("extended_prediction_requires_version_2")
        if (self.task_type == "survival") != (self.survival_horizon is not None):
            raise ValueError("positive_survival_horizon_required_only_for_survival")
        return self

    @model_validator(mode="after")
    def valid_regularization(self) -> "PhenotypePredictionSpec":
        if any(not 1e-6 <= c <= 1e6 for c in self.regularization_c) or len(
            set(self.regularization_c)
        ) != len(self.regularization_c):
            raise ValueError(
                "regularization_c_requires_distinct_positive_bounded_values"
            )
        return self


def _profiles(metadata: pd.DataFrame) -> tuple[pd.DataFrame, str]:
    group = "cohort_id" if "cohort_id" in metadata else "donor_id"
    columns = list(dict.fromkeys(("donor_id", "label", group)))
    require_labels(metadata, tuple(columns))
    if set(metadata["label"]) != {"0", "1"}:
        raise ValueError("phenotype_requires_both_binary_labels_0_and_1")
    if (metadata.groupby("donor_id")["label"].nunique() > 1).any():
        raise ValueError("conflicting_labels_for_biological_unit")
    donors = metadata.loc[:, columns].drop_duplicates()
    if donors["donor_id"].duplicated().any():
        raise ValueError("each_biological_unit_requires_one_cohort")
    return donors, group


def _folds(
    metadata: pd.DataFrame, n_splits: int, seed: int
) -> list[tuple[_Ints, _Ints]]:
    donors, group = _profiles(metadata)
    if donors.groupby("label").size().min() < n_splits:
        raise ValueError("insufficient_donors_per_class_for_grouped_folds")
    if donors.groupby("label")[group].nunique().min() < n_splits:
        raise ValueError("insufficient_independent_groups_per_class_for_grouped_folds")
    splitter = StratifiedGroupKFold(n_splits=n_splits, shuffle=True, random_state=seed)
    folds = []
    for learn, assess in splitter.split(donors, donors["label"], donors[group]):
        training = donors.iloc[learn]
        test = donors.iloc[assess]
        _check_disjoint(training, test)
        if training["label"].nunique() != 2 or test["label"].nunique() != 2:
            raise ValueError("grouped_fold_does_not_support_both_binary_classes")
        train_rows = np.flatnonzero(metadata["donor_id"].isin(training["donor_id"]))
        test_rows = np.flatnonzero(metadata["donor_id"].isin(test["donor_id"]))
        folds.append((train_rows, test_rows))
    return folds


def _check_disjoint(training: pd.DataFrame, test: pd.DataFrame) -> None:
    if set(training["donor_id"]) & set(test["donor_id"]):
        raise ValueError("donor_leakage_across_training_and_evaluation")
    if ("cohort_id" in training) != ("cohort_id" in test):
        raise ValueError("both_partitions_require_matching_cohort_metadata")
    if "cohort_id" in training and set(training["cohort_id"]) & set(test["cohort_id"]):
        raise ValueError("cohort_leakage_across_training_and_evaluation")


def _normalize(counts: _Floats) -> _Floats:
    totals = counts.sum(axis=1, keepdims=True)
    if np.any(totals == 0):
        raise ValueError("phenotype_requires_positive_sample_library_sizes")
    return log1p_counts_per_10k(counts, totals)


def _weights(metadata: pd.DataFrame) -> _Floats:
    repeats = metadata.groupby("donor_id")["donor_id"].transform("size").to_numpy()
    return 1.0 / repeats


@dataclass(frozen=True)
class _Preprocessor:
    columns: _Ints
    scaler: StandardScaler

    @classmethod
    def fit(
        cls, counts: _Floats, weights: _Floats, n_hvg: int
    ) -> tuple["_Preprocessor", _Floats]:
        return cls.fit_normalized(_normalize(counts), weights, n_hvg)

    @classmethod
    def fit_normalized(
        cls, normalized: _Floats, weights: _Floats, n_hvg: int
    ) -> tuple["_Preprocessor", _Floats]:
        means = np.average(normalized, axis=0, weights=weights)
        variances = np.average(np.square(normalized - means), axis=0, weights=weights)
        variances[np.ptp(normalized, axis=0) == 0] = 0
        ranked = np.argsort(-variances, kind="stable")
        columns = ranked[variances[ranked] > 0][:n_hvg]
        if not len(columns):
            raise ValueError("training_fold_has_no_variable_features")
        selected = normalized[:, columns]
        scaler = StandardScaler().fit(selected, sample_weight=weights)
        return cls(columns, scaler), scaler.transform(selected)

    def transform(self, counts: _Floats) -> _Floats:
        return self.scaler.transform(_normalize(counts)[:, self.columns])


def _logistic(
    features: _Floats, labels: pd.Series, weights: _Floats, c: float, seed: int
) -> LogisticRegression:
    try:
        with warnings.catch_warnings():
            warnings.filterwarnings("error", category=ConvergenceWarning)
            return LogisticRegression(
                C=c, solver="lbfgs", max_iter=2000, random_state=seed
            ).fit(features, labels.astype(int), sample_weight=weights)
    except ConvergenceWarning as error:
        raise ValueError("phenotype_logistic_model_did_not_converge") from error


def _donor_predictions(metadata: pd.DataFrame, predictions: _Floats) -> pd.DataFrame:
    cells = metadata[["donor_id", "label"]].assign(probability=predictions)
    return cells.groupby("donor_id", sort=True).agg(
        label=("label", "first"), probability=("probability", "mean")
    )


def _choose_c(
    counts: _Floats, metadata: pd.DataFrame, spec: PhenotypePredictionSpec
) -> tuple[float, list[dict[str, float]]]:
    candidates = sorted(spec.regularization_c)
    aucs = np.zeros(len(candidates))
    brier = np.zeros(len(candidates))
    for training, test in _folds(metadata, spec.inner_splits, spec.seed):
        train, validation = metadata.iloc[training], metadata.iloc[test]
        weights = _weights(train)
        prep, learned = _Preprocessor.fit(counts[training], weights, spec.n_hvg)
        held_out = prep.transform(counts[test])
        for i, c in enumerate(candidates):
            model = _logistic(learned, train["label"], weights, c, spec.seed)
            donor = _donor_predictions(validation, model.predict_proba(held_out)[:, 1])
            labels, probability = donor["label"].astype(int), donor["probability"]
            aucs[i] += roc_auc_score(labels, probability)
            brier[i] += brier_score_loss(labels, probability)
    best = min(
        range(len(candidates)), key=lambda i: (-aucs[i], brier[i], candidates[i])
    )
    return candidates[best], [
        {
            "c": c,
            "mean_inner_roc_auc": float(auc / spec.inner_splits),
            "mean_inner_brier_score": float(loss / spec.inner_splits),
        }
        for c, auc, loss in zip(candidates, aucs, brier, strict=True)
    ]


def _calibration_line(
    labels: _Ints, probabilities: _Floats, weights: _Floats | None = None
) -> tuple[float | None, float | None, str | None]:
    if np.unique(labels).size < 2:
        return None, None, "single_calibration_outcome"
    if np.ptp(probabilities) <= np.finfo(float).eps:
        return None, None, "constant_predictions"
    epsilon = np.finfo(float).eps
    logits = logit(np.clip(probabilities, epsilon, 1 - epsilon))
    design = np.column_stack((np.ones(len(logits)), logits))
    # Complete or quasi separation makes the unpenalized calibration slope
    # unidentifiable even if an optimizer returns finite coefficients.
    a, b = logits[labels == 0], logits[labels == 1]
    if a.max() <= b.min() or b.max() <= a.min():
        return None, None, "separated_calibration_labels"
    try:
        with warnings.catch_warnings():
            warnings.filterwarnings("error", category=PerfectSeparationWarning)
            warnings.filterwarnings("error", category=RuntimeWarning)
            fit = GLM(labels, design, family=Binomial(), freq_weights=weights).fit()
    except (
        ValueError,
        ArithmeticError,
        np.linalg.LinAlgError,
        PerfectSeparationWarning,
        PerfectSeparationError,
        RuntimeWarning,
    ):
        return None, None, "calibration_fit_failed"
    if not fit.converged or not np.isfinite(fit.params).all():
        return None, None, "calibration_fit_failed"
    return float(fit.params[0]), float(fit.params[1]), None


def _metrics(metadata: pd.DataFrame, predictions: _Floats) -> dict[str, Any]:
    donors = _donor_predictions(metadata, predictions)
    labels = donors["label"].to_numpy(dtype=int)
    probabilities = donors["probability"].to_numpy(dtype=float)
    bins = np.minimum(9, (10 * probabilities).astype(int))
    ece = float(
        np.abs(np.bincount(bins, weights=probabilities - labels, minlength=10)).sum()
        / len(labels)
    )
    _, slope, missing = _calibration_line(labels, probabilities)
    return {
        "n_donors": len(labels),
        "roc_auc": float(roc_auc_score(labels, probabilities)),
        "pr_auc": float(average_precision_score(labels, probabilities)),
        "brier_score": float(brier_score_loss(labels, probabilities)),
        "calibration_error": ece,
        "calibration_slope": slope,
        "calibration_slope_missing_reason": missing,
    }


def _locked_inputs(
    path: Path,
    digest: str,
    genes: list[str],
    *,
    survival: bool = False,
    include_site: bool = False,
) -> tuple[_Floats, pd.DataFrame]:
    content = read_bounded_file(path, DENSE_WORK_BYTES)
    if hashlib.sha256(content).hexdigest() != digest:
        raise ValueError("independent_evaluation_partition_digest_mismatch")
    report = decode_receipt_json(content)
    if not isinstance(report, dict) or set(report) != {"features", "rows"}:
        raise ValueError("invalid_locked_evaluation_artifact")
    features, rows = report["features"], report["rows"]
    if (
        not isinstance(features, list)
        or any(type(name) is not str for name in features)
        or len(features) != len(genes)
        or set(features) != set(genes)
        or not isinstance(rows, list)
        or not rows
        or len(rows) * len(features) > DENSE_WORK_ENTRIES
    ):
        raise ValueError("locked_evaluation_requires_matching_bounded_feature_axis")
    return _locked_rows(
        rows,
        pd.Index(features).get_indexer(genes),
        survival=survival,
        include_site=include_site,
    )


def _locked_rows(
    rows: list[Any], order: _Ints, *, survival: bool = False, include_site: bool = False
) -> tuple[_Floats, pd.DataFrame]:
    annotations = []
    matrix = np.empty((len(rows), len(order)), dtype=float)
    outcomes = ("time", "event") if survival else ("label",)
    exact = {"observation", "unit", "counts", *outcomes}
    allowed = exact | ({"cohort", "site"} if include_site else {"cohort"})
    for index, row in enumerate(rows):
        if not isinstance(row, dict) or not exact <= row.keys() <= allowed:
            raise ValueError("invalid_locked_evaluation_row")
        counts = row["counts"]
        if (
            not isinstance(counts, list)
            or len(counts) != len(order)
            or any(type(x) is not int or not 0 <= x <= 2**53 for x in counts)
            or not 0 < sum(counts) <= 2**53
        ):
            raise ValueError("locked_evaluation_requires_count1")
        matrix[index] = np.asarray(counts, dtype=float)[order]
        entry = {
            "sample_id": row["observation"],
            "donor_id": row["unit"],
            **{name: row[name] for name in outcomes},
        }
        if survival:
            for name in outcomes:
                if type(entry[name]) in (int, float):
                    entry[name] = str(entry[name])
        if "cohort" in row:
            entry["cohort_id"] = row["cohort"]
        if "site" in row:
            entry["site_id"] = row["site"]
        annotations.append(entry)
    meta = pd.DataFrame(annotations)
    require_labels(meta, ("sample_id",))
    if meta["sample_id"].duplicated().any():
        raise ValueError("locked_evaluation_observation_ids_must_be_unique")
    return matrix, meta.set_index("sample_id")


def _fit_final(
    counts: _Floats,
    training: pd.DataFrame,
    chosen: float,
    spec: PhenotypePredictionSpec,
) -> tuple[_Preprocessor, LogisticRegression]:
    weights = _weights(training)
    prep, features = _Preprocessor.fit(counts, weights, spec.n_hvg)
    return prep, _logistic(features, training["label"], weights, chosen, spec.seed)


def _evaluate_locked(
    path: Path,
    digest: str,
    counts: _Floats,
    metadata: pd.DataFrame,
    genes: list[str],
    spec: PhenotypePredictionSpec,
) -> dict[str, Any]:
    chosen, tuning = _choose_c(counts, metadata, spec)
    prep, fit = _fit_final(counts, metadata, chosen, spec)
    evaluation, test = _locked_inputs(path, digest, genes)
    _profiles(test)
    _check_disjoint(metadata, test)
    if not metadata.index.intersection(test.index).empty:
        raise ValueError("observation_leakage_across_training_and_evaluation")
    predictions = fit.predict_proba(prep.transform(evaluation))[:, 1]
    return {
        "partition_sha256": digest,
        "chosen_c": chosen,
        "tuning": tuning,
        "selected_features": [genes[i] for i in prep.columns],
        "metrics": _metrics(test, predictions),
    }


def _nested_cv(
    counts: _Floats,
    metadata: pd.DataFrame,
    genes: list[str],
    spec: PhenotypePredictionSpec,
) -> tuple[_Floats, list[dict[str, Any]]]:
    oof = np.full(len(metadata), np.nan)
    reports: list[dict[str, Any]] = []
    for training, evaluation in _folds(metadata, spec.n_splits, spec.seed):
        train, test = metadata.iloc[training], metadata.iloc[evaluation]
        chosen, tuning = _choose_c(counts[training], train, spec)
        prep, fit = _fit_final(counts[training], train, chosen, spec)
        if np.isfinite(oof[evaluation]).any():
            raise ValueError("duplicate_out_of_fold_evaluation")
        oof[evaluation] = fit.predict_proba(prep.transform(counts[evaluation]))[:, 1]
        reports.append(
            {
                "fold": len(reports) + 1,
                "training_donors": sorted(set(train["donor_id"])),
                "test_donors": sorted(set(test["donor_id"])),
                "chosen_c": chosen,
                "tuning": tuning,
                "selected_features": [genes[i] for i in prep.columns],
            }
        )
    if not np.isfinite(oof).all():
        raise ValueError("incomplete_out_of_fold_evaluation")
    return oof, reports


def fit_phenotype_prediction(
    counts_path: Path,
    metadata_path: Path,
    spec: PhenotypePredictionSpec,
    *,
    independent_evaluation_partition: Path | None = None,
    external_counts_path: Path | None = None,
    external_metadata_path: Path | None = None,
) -> dict[str, Any]:
    """Fit nested donor-level models using sample_id, donor_id, label and
    optional cohort_id metadata. Evaluate an optional digest-pinned, separately
    supplied original-count partition only after fitting the final training model.
    """
    spec = PhenotypePredictionSpec.model_validate(
        {key: getattr(spec, key) for key in PhenotypePredictionSpec.model_fields}
    )
    if (external_counts_path is None) != (external_metadata_path is None) or (
        (external_counts_path is None) != (spec.external_counts_sha256 is None)
    ):
        raise ValueError("external_partition_requires_paths_and_digests")
    digest = spec.independent_evaluation_partition_sha256
    if (independent_evaluation_partition is None) != (digest is None):
        raise ValueError("independent_evaluation_partition_requires_path_and_digest")
    counts, metadata, genes = read_count_and_metadata(
        counts_path,
        metadata_path,
        spec.counts_sha256,
        spec.metadata_sha256,
        "sample_id",
    )
    if spec.format.endswith("/2"):
        return _prediction_v2(
            counts,
            metadata,
            genes,
            spec,
            independent_evaluation_partition,
            external_counts_path,
            external_metadata_path,
        )
    oof, folds = _nested_cv(counts, metadata, genes, spec)
    sets = [set(fold["selected_features"]) for fold in folds]
    jaccard = [len(a & b) / len(a | b) for a, b in combinations(sets, 2)]
    locked = None
    if independent_evaluation_partition is not None and digest is not None:
        locked = _evaluate_locked(
            independent_evaluation_partition, digest, counts, metadata, genes, spec
        )
    predictions = _donor_predictions(metadata, oof)
    return solver_receipt(
        "devbench.phenotype-prediction-result/1",
        spec,
        {
            "counts": spec.counts_sha256,
            "metadata": spec.metadata_sha256,
            "independent_evaluation_partition": digest,
        },
        {
            "status": "completed",
            "claim_scope": "binary_phenotype_predictive_performance",
            "count1_unchanged": True,
            "cv_group_column": "cohort_id" if "cohort_id" in metadata else "donor_id",
            "class_donor_counts": _profiles(metadata)[0]["label"]
            .value_counts()
            .to_dict(),
            "out_of_fold_metrics": _metrics(metadata, oof),
            "out_of_fold_donor_predictions": predictions.reset_index().to_dict(
                "records"
            ),
            "feature_selection_stability": float(np.mean(jaccard)),
            "outer_folds": folds,
            "independent_evaluation": locked,
            "method": (
                "StratifiedGroupKFold on unique donors, optionally grouped by cohort, "
                "for both nested levels. Each fit learns variability selection and "
                "scaling from its training data following per-sample log1p library "
                "normalization. C maximizes mean inner-fold donor ROC-AUC. Mean "
                "inner-fold Brier score, then stronger regularization, break ties. "
                "Metrics give donors equal "
                "weight using mean sample probabilities. PR-AUC is average precision. "
                "Calibration error uses ten equal-width bins. Stability is mean "
                "pairwise Jaccard across outer training feature sets."
            ),
        },
    )


def _donor_data(
    counts: _Floats, metadata: pd.DataFrame, task: str
) -> tuple[_Floats, pd.DataFrame]:
    """Each donor contributes one averaged log-normalized expression vector."""
    outcomes = ["time", "event"] if task == "survival" else ["label"]
    cols = [
        "donor_id",
        *outcomes,
        *(col for col in ("cohort_id", "site_id") if col in metadata),
    ]
    require_labels(metadata, tuple(cols))
    profiles = metadata[cols].drop_duplicates()
    if profiles["donor_id"].duplicated().any():
        raise ValueError("conflicting_labels_cohort_or_site_for_biological_unit")
    profiles = profiles.set_index("donor_id", drop=False)
    if task == "survival":
        times = pd.to_numeric(profiles["time"], errors="coerce").to_numpy(float)
        if not np.all(np.isfinite(times) & (times > 0)):
            raise ValueError("survival_requires_finite_positive_followup")
        if not set(profiles["event"]) <= {"0", "1"} or "1" not in set(
            profiles["event"]
        ):
            raise ValueError("survival_requires_binary_event_and_observed_events")
        profiles = profiles.assign(time=times, event=profiles["event"].astype(int))
    elif task == "binary" and set(profiles["label"]) != {"0", "1"}:
        raise ValueError("phenotype_requires_both_binary_labels_0_and_1")
    elif task == "multiclass" and profiles["label"].nunique() < 3:
        raise ValueError("multiclass_requires_at_least_three_classes")
    matrix = pd.DataFrame(_normalize(counts)).groupby(metadata["donor_id"].to_numpy())
    return matrix.mean().loc[profiles.index].to_numpy(), profiles


def _group_columns(metadata: pd.DataFrame) -> list[str]:
    return [col for col in ("cohort_id", "site_id") if col in metadata] or ["donor_id"]


def _group_membership(donors: pd.DataFrame) -> pd.Series:
    columns = _group_columns(donors)
    if len(columns) == 1:
        return donors[columns[0]]
    # A cohort can span sites and a site can serve multiple cohorts. Keep each
    # connected component intact, including chains of indirect overlaps.
    components = DisjointSet()
    for cohort, site in (
        donors[columns].drop_duplicates().itertuples(index=False, name=None)
    ):
        a, b = ("cohort", cohort), ("site", site)
        components.add(a)
        components.add(b)
        components.merge(a, b)
    roots = [components[("cohort", cohort)] for cohort in donors["cohort_id"]]
    return pd.Series(pd.factorize(pd.Index(roots))[0], index=donors.index)


def _check_v2_disjoint(training: pd.DataFrame, test: pd.DataFrame) -> None:
    _check_disjoint(training, test)
    if ("site_id" in training) != ("site_id" in test):
        raise ValueError("both_partitions_require_matching_site_metadata")
    if "site_id" in training and set(training["site_id"]) & set(test["site_id"]):
        raise ValueError("site_leakage_across_training_and_evaluation")


def _donor_folds(
    donors: pd.DataFrame, n_splits: int, spec: PhenotypePredictionSpec
) -> Iterator[tuple[_Ints, _Ints]]:
    strata = donors["event" if spec.task_type == "survival" else "label"]
    group = _group_membership(donors)
    essential = set(strata)
    if any(group[strata == value].nunique() < n_splits for value in essential):
        raise ValueError("insufficient_independent_groups_per_class_or_event")
    if group.is_unique:
        splitter = StratifiedKFold(n_splits, shuffle=True, random_state=spec.seed)
        splits = splitter.split(donors, strata)
    else:
        grouped = StratifiedGroupKFold(n_splits, shuffle=True, random_state=spec.seed)
        splits = grouped.split(donors, strata, group)
    for train, test in splits:
        _check_v2_disjoint(donors.iloc[train], donors.iloc[test])
        if not essential <= set(strata.iloc[train]) & set(strata.iloc[test]):
            raise ValueError("grouped_fold_lacks_required_class_or_event")
        yield train, test


def _harrell_c(time: _Floats, event: _Ints, score: _Floats) -> float:
    correct = 0.0
    pairs = 0
    for i in np.flatnonzero(event):
        comparable = (time > time[i]) | ((time == time[i]) & (event == 0))
        differences = score[i] - score[comparable]
        ties = np.abs(differences) <= 1e-8
        correct += np.count_nonzero((differences > 0) & ~ties) + 0.5 * ties.sum()
        pairs += len(differences)
    if not pairs:
        raise ValueError("survival_concordance_has_no_comparable_pairs")
    return float(correct / pairs)


@dataclass(frozen=True)
class _Cox:
    coef: _Floats
    horizon: float
    log_baseline: float
    followup_times: _Floats
    censor_survival: _Floats

    @classmethod
    def fit(cls, x: _Floats, donors: pd.DataFrame, c: float, horizon: float) -> "_Cox":
        time = donors["time"].to_numpy(float)
        event = donors["event"].to_numpy(int)
        if horizon > time.max() or not np.any((time <= horizon) & (event == 1)):
            raise ValueError("survival_horizon_outside_training_event_support")
        model = PHReg(time, x, status=event, ties="breslow")

        def objective(beta):
            penalty = 0.5 * np.dot(beta, beta) / c
            return -model.loglike(beta) + penalty, -model.score(beta) + beta / c

        fit = minimize(objective, np.zeros(x.shape[1]), method="L-BFGS-B", jac=True)
        if not fit.success or not np.isfinite(fit.x).all():
            raise ValueError("penalized_cox_fit_did_not_converge")
        eta = x @ fit.x
        times, order, counts = np.unique(time, return_inverse=True, return_counts=True)
        deaths = np.bincount(order, weights=event)
        at_risk = np.cumsum(counts[::-1])[::-1]
        # Event times tied with censoring contribute to the pre-censoring risk set.
        censor_risk = at_risk - deaths
        hazards = np.divide(
            counts - deaths,
            censor_risk,
            out=np.zeros_like(deaths),
            where=censor_risk > 0,
        )
        censor = np.cumprod(1 - hazards)
        event_times = (times <= horizon) & (deaths > 0)
        # Stable cumulative sums of exp(eta) for all Breslow risk sets.
        sort = np.argsort(time, kind="stable")
        denominators = np.logaddexp.accumulate(eta[sort][::-1])[::-1]
        starts = np.cumsum(counts) - counts
        baseline = logsumexp(
            np.log(deaths[event_times]) - denominators[starts[event_times]]
        )
        return cls(fit.x, horizon, float(baseline), times, censor)

    def predict(self, x: _Floats, donors: pd.DataFrame) -> pd.DataFrame:
        log_hazard = x @ self.coef + self.log_baseline
        risk = -np.expm1(-np.exp(np.minimum(log_hazard, 700)))
        time = donors["time"].to_numpy(float)
        case = (time <= self.horizon) & (donors["event"].to_numpy() == 1)
        control = time > self.horizon
        # Use G(T-) for observed events, G(h) for observed survivors at h.
        g = np.r_[1.0, self.censor_survival]
        weights = np.zeros(len(time))
        case_g = g[np.searchsorted(self.followup_times, time[case], side="left")]
        horizon_g = g[np.searchsorted(self.followup_times, self.horizon, side="right")]
        if np.any(case_g <= 0) or horizon_g <= 0:
            raise ValueError("survival_horizon_has_no_censoring_support")
        weights[case] = 1 / case_g
        weights[control] = 1 / horizon_g
        return pd.DataFrame(
            dict(
                risk=log_hazard,
                probability=risk,
                outcome=case.astype(int),
                ipcw=weights,
            ),
            index=donors.index,
        )


_Model: TypeAlias = _Cox | LogisticRegression
_Fitted = tuple[_Preprocessor, _Model, float, list[dict[str, float]]]


def _fit_task(
    features: _Floats, train: pd.DataFrame, c: float, spec: PhenotypePredictionSpec
) -> _Model:
    if spec.task_type == "survival":
        assert spec.survival_horizon is not None  # validated by the specification
        return _Cox.fit(features, train, c, spec.survival_horizon)
    codes = pd.Categorical(train["label"], categories=sorted(set(train["label"]))).codes
    return _logistic(features, pd.Series(codes), np.ones(len(train)), c, spec.seed)


def _predict_task(
    model: _Model, features: _Floats, donors: pd.DataFrame
) -> pd.DataFrame:
    if isinstance(model, _Cox):
        return model.predict(features, donors)
    return pd.DataFrame(model.predict_proba(features), index=donors.index)


def _discrimination(
    donors: pd.DataFrame, predictions: pd.DataFrame, spec: PhenotypePredictionSpec
) -> float:
    if spec.task_type == "survival":
        return _harrell_c(
            donors["time"].to_numpy(),
            donors["event"].to_numpy(),
            predictions["risk"].to_numpy(),
        )
    if spec.task_type == "binary":
        return float(roc_auc_score(donors["label"], predictions[1]))
    return float(roc_auc_score(donors["label"], predictions, multi_class="ovr"))


def _tune_v2(
    x: _Floats, donors: pd.DataFrame, spec: PhenotypePredictionSpec
) -> tuple[float, list[dict[str, float]]]:
    candidates = sorted(spec.regularization_c)
    scores: dict[float, list[float]] = {c: [] for c in candidates}
    for train, test in _donor_folds(donors, spec.inner_splits, spec):
        prep, features = _Preprocessor.fit_normalized(
            x[train], np.ones(len(train)), spec.n_hvg
        )
        held = prep.scaler.transform(x[test][:, prep.columns])
        for c in candidates:
            fitted = _fit_task(features, donors.iloc[train], c, spec)
            predicted = _predict_task(fitted, held, donors.iloc[test])
            scores[c].append(_discrimination(donors.iloc[test], predicted, spec))
    means = {c: float(np.mean(values)) for c, values in scores.items()}
    chosen = min(candidates, key=lambda c: (-means[c], c))
    return chosen, [{"c": c, "mean_inner_discrimination": means[c]} for c in candidates]


def _fit_v2(x: _Floats, donors: pd.DataFrame, spec: PhenotypePredictionSpec) -> _Fitted:
    chosen, tuning = _tune_v2(x, donors, spec)
    prep, features = _Preprocessor.fit_normalized(x, np.ones(len(donors)), spec.n_hvg)
    return prep, _fit_task(features, donors, chosen, spec), chosen, tuning


def _calibration(y: _Ints, p: _Floats, w: _Floats) -> dict[str, Any]:
    """Ten equal-width bins and the exact within-bin remainder of Murphy's identity."""
    weights = w.sum()
    if weights <= 0:
        raise ValueError("calibration_has_no_evaluable_donors")
    prevalence = np.average(y, weights=w)
    total_brier = np.average(np.square(y - p), weights=w)
    reliability = resolution = remainder = ece = 0.0
    bins = []
    indexes = np.minimum(9, (10 * p).astype(int))
    for i in range(10):
        mask = indexes == i
        mass = w[mask].sum()
        predicted = observed = None
        if mass:
            predicted = float(np.average(p[mask], weights=w[mask]))
            observed = float(np.average(y[mask], weights=w[mask]))
            reliability += mass / weights * (predicted - observed) ** 2
            resolution += mass / weights * (observed - prevalence) ** 2
            ece += mass / weights * abs(predicted - observed)
            centered = p[mask] - predicted
            remainder += (
                np.dot(w[mask], centered**2 - 2 * centered * (y[mask] - observed))
                / weights
            )
        bins.append(
            dict(
                lower=i / 10,
                upper=(i + 1) / 10,
                n_donors=int(mask.sum()),
                weight=float(mass),
                predicted_mean=predicted,
                observed_rate=observed,
                count=int(mask.sum()),
            )
        )
    active = w > 0
    intercept, slope, reason = _calibration_line(y[active], p[active], w[active])
    uncertainty = prevalence * (1 - prevalence)
    return {
        "bins": bins,
        "ece": float(ece),
        "calibration_slope": slope,
        "calibration_intercept": intercept,
        "calibration_fit_missing_reason": reason,
        "brier_decomposition": {
            "reliability": float(reliability),
            "resolution": float(resolution),
            "uncertainty": float(uncertainty),
            "within_bin_remainder": float(remainder),
            "weight_sum_over_n": float(weights / len(y)),
            "weight_normalized_brier": float(total_brier),
        },
    }


def _evaluate_v2(
    donors: pd.DataFrame,
    pred: pd.DataFrame,
    classes: list[str],
    spec: PhenotypePredictionSpec,
) -> tuple[dict[str, Any], dict[str, Any]]:
    score = _discrimination(donors, pred, spec)
    metrics: dict[str, Any] = {"n_donors": len(donors)}
    if spec.task_type == "survival":
        p, y, w = (pred[key].to_numpy() for key in ("probability", "outcome", "ipcw"))
        curves = {"event_by_horizon": _calibration(y, p, w)}
        brier = float(np.mean(w * np.square(p - y)))
        metrics.update(
            harrell_c=score, ipcw_brier_score=brier, horizon=spec.survival_horizon
        )
    else:
        y = (donors["label"].to_numpy()[:, None] == np.array(classes)).astype(int)
        p = pred.to_numpy()
        w = np.ones(len(donors))
        metrics["log_loss"] = float(
            -np.log(np.maximum(p[y == 1], np.finfo(float).eps)).mean()
        )
        curves = {
            label: _calibration(y[:, i], p[:, i], w)
            for i, label in enumerate(classes)
            if spec.task_type == "multiclass" or i == 1
        }
        if spec.task_type == "binary":
            brier = float(np.mean(np.square(p[:, 1] - y[:, 1])))
            metrics.update(
                roc_auc=score, pr_auc=float(average_precision_score(y[:, 1], p[:, 1]))
            )
        else:
            brier = float(np.square(p - y).sum(axis=1).mean())
            metrics.update(
                macro_roc_auc=score,
                weighted_roc_auc=float(roc_auc_score(y, p, average="weighted")),
                macro_pr_auc=float(average_precision_score(y, p, average="macro")),
                weighted_pr_auc=float(
                    average_precision_score(y, p, average="weighted")
                ),
            )
    metrics.update(
        brier_score=brier,
        calibration_error=float(np.mean([v["ece"] for v in curves.values()])),
    )
    return metrics, {
        "format": "devbench.phenotype-calibration/1",
        "unit": "donor",
        "task_type": spec.task_type,
        "horizon": spec.survival_horizon,
        "curves": curves,
        "clinical_release_allowed": False,
    }


def _check_independent_partition(training: pd.DataFrame, test: pd.DataFrame) -> None:
    require_labels(test, tuple({"donor_id", *_group_columns(test)}))
    _check_v2_disjoint(training, test)
    if not training.index.intersection(test.index).empty:
        raise ValueError("observation_leakage_across_training_and_evaluation")


def _slope_drift(reference: dict[str, Any], assessed: dict[str, Any]) -> dict[str, Any]:
    changes = {}
    for label, development in reference["curves"].items():
        external = assessed["curves"][label]
        before, after = development["calibration_slope"], external["calibration_slope"]
        changes[label] = {
            "development": before,
            "evaluation": after,
            "difference": after - before
            if before is not None and after is not None
            else None,
            "development_missing_reason": development["calibration_fit_missing_reason"],
            "evaluation_missing_reason": external["calibration_fit_missing_reason"],
        }
    return changes


def _partition_report(
    x: _Floats,
    metadata: pd.DataFrame,
    genes: list[str],
    frozen: _Fitted,
    spec: PhenotypePredictionSpec,
    oof_metrics: dict[str, Any],
    oof_sidecar: dict[str, Any],
    training: pd.DataFrame,
    classes: list[str],
) -> dict[str, Any]:
    prep, model, chosen, tuning = frozen
    _check_independent_partition(training, metadata)
    x, donors = _donor_data(x, metadata, spec.task_type)
    if classes and set(donors["label"]) != set(classes):
        raise ValueError("external_class_axis_must_match_training")
    features = prep.scaler.transform(x[:, prep.columns])
    predictions = _predict_task(model, features, donors)
    metrics, curves = _evaluate_v2(donors, predictions, classes, spec)
    means = features.mean(axis=0)
    return {
        "chosen_c": chosen,
        "tuning": tuning,
        "selected_features": [genes[i] for i in prep.columns],
        "metrics": metrics,
        "calibration_sidecar": curves,
        "calibration_drift": {
            "reference": "development_out_of_fold",
            "slope_by_class": _slope_drift(oof_sidecar, curves),
            "ece_difference": metrics["calibration_error"]
            - oof_metrics["calibration_error"],
            "brier_difference": metrics["brier_score"] - oof_metrics["brier_score"],
        },
        "feature_shift": {
            "unit": "external_donor_mean_in_training_standard_deviations",
            "standardized_mean_differences": dict(
                zip([genes[i] for i in prep.columns], means.tolist(), strict=True)
            ),
            "max_absolute_standardized_mean_difference": float(np.abs(means).max()),
        },
    }


def _frozen_state(
    frozen: _Fitted, genes: list[str], classes: list[str]
) -> dict[str, Any]:
    prep, model, chosen, _ = frozen
    state: dict[str, Any] = {
        "format": "devbench.phenotype-fitted-model/1",
        "normalization": "log1p_counts_per_10k",
        "aggregation": "mean_per_donor_after_normalization",
        "feature_axis": genes,
        "class_axis": classes,
        "selected_indices": prep.columns.tolist(),
        "mean": prep.scaler.mean_.tolist(),
        "scale": prep.scaler.scale_.tolist(),
        "c": chosen,
    }
    if isinstance(model, _Cox):
        state.update(
            model_type="cox_breslow_l2",
            coef=model.coef.tolist(),
            log_baseline=model.log_baseline,
            horizon=model.horizon,
            followup_times=model.followup_times.tolist(),
            censor_survival=model.censor_survival.tolist(),
        )
    else:
        state.update(
            model_type="binary_logistic_l2"
            if len(classes) == 2
            else "multinomial_logistic_l2",
            coef=model.coef_.tolist(),
            intercept=model.intercept_.tolist(),
        )
    return state


def _prediction_rows(
    donors: pd.DataFrame,
    oof: pd.DataFrame,
    classes: list[str],
) -> list[dict[str, Any]]:
    if classes:
        rows = [
            {
                "donor_id": donor,
                "label": donors.at[donor, "label"],
                "probabilities": dict(zip(classes, row, strict=True)),
            }
            for donor, row in zip(oof.index, oof.to_numpy().tolist(), strict=True)
        ]
    else:
        rows = (
            donors[["time", "event"]]
            .join(oof[["probability", "risk"]])
            .reset_index()
            .to_dict("records")
        )
    for row in rows:
        for col in ("cohort_id", "site_id"):
            if col in donors:
                row[col] = donors.at[row["donor_id"], col]
    return rows


def _prediction_v2(
    counts: _Floats,
    metadata: pd.DataFrame,
    genes: list[str],
    spec: PhenotypePredictionSpec,
    locked_path: Path | None,
    external_counts: Path | None,
    external_metadata: Path | None,
) -> dict[str, Any]:
    x, donors = _donor_data(counts, metadata, spec.task_type)
    classes = sorted(set(donors["label"])) if spec.task_type != "survival" else []
    reports: list[dict[str, Any]] = []
    predictions: list[pd.DataFrame] = []
    for train, test in _donor_folds(donors, spec.n_splits, spec):
        prep, model, chosen, tuning = _fit_v2(x[train], donors.iloc[train], spec)
        held = prep.scaler.transform(x[test][:, prep.columns])
        predictions.append(_predict_task(model, held, donors.iloc[test]))
        reports.append(
            {
                "fold": len(reports) + 1,
                "training_donors": donors.index[train].tolist(),
                "test_donors": donors.index[test].tolist(),
                "chosen_c": chosen,
                "tuning": tuning,
                "selected_features": [genes[i] for i in prep.columns],
            }
        )
    oof = pd.concat(predictions, verify_integrity=True).loc[donors.index]
    metrics, sidecar = _evaluate_v2(donors, oof, classes, spec)
    rows = _prediction_rows(donors, oof, classes)
    group_columns = _group_columns(donors)
    sets = [set(fold["selected_features"]) for fold in reports]
    locked = external = None
    frozen = _fit_v2(x, donors, spec)
    state = _frozen_state(frozen, genes, classes)
    frozen_hash = content_sha256(state)
    if locked_path is not None:
        assert spec.independent_evaluation_partition_sha256 is not None
        xc, mc = _locked_inputs(
            locked_path,
            spec.independent_evaluation_partition_sha256,
            genes,
            survival=spec.task_type == "survival",
            include_site=True,
        )
        locked_metadata = mc
        locked = _partition_report(
            xc, mc, genes, frozen, spec, metrics, sidecar, metadata, classes
        )
        locked.update(
            partition_sha256=spec.independent_evaluation_partition_sha256,
            frozen_model_sha256=frozen_hash,
        )
    if external_counts is not None:
        assert external_metadata is not None
        assert spec.external_counts_sha256 is not None
        assert spec.external_metadata_sha256 is not None
        xc, mc, eg = read_count_and_metadata(
            external_counts,
            external_metadata,
            spec.external_counts_sha256,
            spec.external_metadata_sha256,
            "sample_id",
        )
        if "cohort_id" not in metadata or "cohort_id" not in mc:
            raise ValueError("external_transport_requires_attested_cohort_ids")
        if set(eg) != set(genes):
            raise ValueError("external_evaluation_requires_matching_feature_axis")
        if locked_path is not None:
            _check_independent_partition(locked_metadata, mc)
        external = _partition_report(
            xc[:, pd.Index(eg).get_indexer(genes)],
            mc,
            genes,
            frozen,
            spec,
            metrics,
            sidecar,
            metadata,
            classes,
        )
        external.update(
            frozen_model_sha256=frozen_hash,
            transportability_status="evaluated_external_cohort",
            development_sites=sorted(set(metadata["site_id"]))
            if "site_id" in metadata
            else None,
            external_sites=sorted(set(mc["site_id"])) if "site_id" in mc else None,
            development_cohorts=sorted(set(metadata["cohort_id"])),
            external_cohorts=sorted(set(mc["cohort_id"])),
            counts_sha256=spec.external_counts_sha256,
            metadata_sha256=spec.external_metadata_sha256,
            clinical_release_allowed=False,
        )
    partition_digest = spec.independent_evaluation_partition_sha256
    return solver_receipt(
        "devbench.phenotype-prediction-result/2",
        spec,
        {
            "counts": spec.counts_sha256,
            "metadata": spec.metadata_sha256,
            "independent_evaluation_partition": partition_digest,
            "external_counts": spec.external_counts_sha256,
            "external_metadata": spec.external_metadata_sha256,
        },
        {
            "status": "completed",
            "claim_scope": "research_phenotype_predictive_performance",
            "method": (
                "Average log1p library-normalized expression per donor. Fit feature "
                "selection and scaling inside both grouped CV levels. Fit ridge Cox "
                "PH with Breslow ties or L2 logistic regression. Select C by inner "
                "discrimination, breaking ties toward smaller C. Survival IPCW uses "
                "training reverse KM under independent censoring. Multiclass curves "
                "use one-vs-rest probabilities and macro-average ECE."
            ),
            "task_type": spec.task_type,
            "count1_unchanged": True,
            "classes": classes,
            "cv_group_columns": group_columns,
            "cv_group_column": group_columns[0]
            if len(group_columns) == 1
            else "cohort_site_connected_component",
            "out_of_fold_metrics": metrics,
            "calibration_sidecar": sidecar,
            "out_of_fold_donor_predictions": rows,
            "outer_folds": reports,
            "feature_selection_stability": float(
                np.mean([len(a & b) / len(a | b) for a, b in combinations(sets, 2)])
            ),
            "independent_evaluation": locked,
            "external_transportability": external,
            "frozen_model_sha256": frozen_hash,
            "frozen_model_state": state,
            "transportability_status": "evaluated_external_cohort"
            if external is not None
            else "not_evaluated",
        },
    )
