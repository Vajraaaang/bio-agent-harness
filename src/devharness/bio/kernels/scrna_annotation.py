"""Reference-once cell-type annotation with per-cell calibrated posterior probabilities."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any

import numpy as np
from sklearn.linear_model import LogisticRegression


class FittedCellTypeClassifier:
    """Single-fit multinomial classifier with per-cell calibrated probability abstention."""

    def __init__(self, model: LogisticRegression, classes: tuple[str, ...], fit_count: int) -> None:
        self.model = model
        self.classes = classes
        self.fit_count = fit_count

    def predict_query(
        self,
        query_matrix: np.ndarray,
        donor_ids: Sequence[str],
        *,
        min_probability: float = 0.60,
    ) -> dict[str, Any]:
        """Predict cell types across donors WITHOUT retraining inside the donor loop."""
        probs = self.model.predict_proba(np.asarray(query_matrix, dtype=float))
        best_idx = np.argmax(probs, axis=1)
        best_prob = np.max(probs, axis=1)
        labels = [
            self.classes[int(idx)] if float(p) >= min_probability else "abstained_unassigned"
            for idx, p in zip(best_idx, best_prob, strict=True)
        ]
        per_cell = [
            {
                "donor_id": str(d),
                "predicted_label": lbl,
                "posterior_probability": float(p),
                "abstained": lbl == "abstained_unassigned",
            }
            for d, lbl, p in zip(donor_ids, labels, best_prob, strict=True)
        ]
        return {
            "kernel_id": "scrna_annotation",
            "reference_fit_count": self.fit_count,
            "min_probability": min_probability,
            "abstained_fraction": float(np.mean(best_prob < min_probability))
            if len(best_prob)
            else 0.0,
            "predictions": per_cell,
        }


def fit_reference_classifier(
    ref_matrix: np.ndarray,
    ref_labels: Sequence[str],
    *,
    max_iter: int = 300,
) -> FittedCellTypeClassifier:
    """Fit the reference model ONCE before querying across any number of donors."""
    x = np.asarray(ref_matrix, dtype=float)
    y = np.asarray([str(lbl) for lbl in ref_labels])
    if x.shape[0] != len(y) or len(set(y.tolist())) < 2:
        raise ValueError("Reference annotation requires aligned observations and >=2 classes")
    clf = LogisticRegression(max_iter=max_iter, C=1.0)
    clf.fit(x, y)
    return FittedCellTypeClassifier(
        model=clf,
        classes=tuple(str(c) for c in clf.classes_),
        fit_count=1,
    )
