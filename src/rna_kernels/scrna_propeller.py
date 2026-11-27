"""Speckle propeller two-condition contrast on counted biological-unit profiles."""

from __future__ import annotations

import json
import subprocess
import tempfile
from pathlib import Path
from typing import Literal

import numpy as np

from devbench.core._files import read_bounded_file
from devbench.core.scientific_types import FrozenContract
from devbench.core.scrna_composition import (
    MAX_COMPOSITION_BYTES,
    CompositionInput,
    Covariates,
    Label,
)
from devbench.core.scrna_composition_design import design_matrix
from rna_kernels.scrna_composition import composition_files


class Parameters(FrozenContract):
    baseline_condition: Label
    target_condition: Label
    transform: Literal["asin", "logit"] = "asin"
    paired: bool = False
    adjust_batch: bool = False
    covariates: Covariates = ()


PARAMETERS = {"scrna_propeller": Parameters}


def _fit(data, spec):
    if (
        set(r.condition for r in data.samples)
        != {spec.baseline_condition, spec.target_condition}
        or spec.baseline_condition == spec.target_condition
    ):
        raise ValueError("propeller_requires_two_declared_conditions")
    if (
        min(
            len({r.biological_unit_id for r in data.samples if r.condition == g})
            for g in (spec.baseline_condition, spec.target_condition)
        )
        < 3
    ):
        raise ValueError("insufficient_biological_units")
    _, columns = design_matrix(
        data, spec.baseline_condition, spec.paired, spec.adjust_batch, spec.covariates
    )
    if len(set(data.cell_types)) != len(data.cell_types) or any(
        len(r.counts) != len(data.cell_types) or sum(r.counts) != r.cells_observed
        for r in data.samples
    ):
        raise ValueError("incomplete_or_inconsistent_cell_counts")
    counts = np.array([r.counts for r in data.samples], dtype=np.int64)
    if np.any(counts.sum(axis=0) == 0):
        raise ValueError("cell_type_unobserved_in_cohort")
    target = np.array(columns["condition_0"])
    design = np.column_stack((1 - target, *columns.values()))
    with tempfile.TemporaryDirectory() as tmp:
        directory = Path(tmp)
        np.savetxt(directory / "counts", counts, fmt="%d", delimiter="\t")
        np.savetxt(directory / "design", design, fmt="%.17g", delimiter="\t")
        script = Path(__file__).with_name("r") / "scrna_propeller.R"
        proc = subprocess.run(
            ["Rscript", "--vanilla", str(script), str(directory), spec.transform],
            capture_output=True,
            text=True,
            timeout=180,
        )
        if proc.returncode == 42:
            return {
                "status": "unavailable",
                "reason": "speckle_runtime_unavailable",
                "effects": [],
            }
        if proc.returncode:
            return {"status": "failed", "reason": "speckle_fit_failed", "effects": []}
        result = json.loads((directory / "fit.json").read_text())
    rows = result["effects"]
    if len(rows) != len(data.cell_types):
        raise ValueError("unexpected_propeller_result_axes")
    for label, row in zip(data.cell_types, rows, strict=True):
        row["cell_type"] = label
        if not (
            0 <= row["p_value"] <= row["q_value"] <= 1
            and row["lower"] <= row["effect"] <= row["upper"]
        ):
            raise ValueError("invalid_propeller_statistics")
    return result | {"status": "completed", "reason": None}


def run_m2(op, paths, params, outputs):
    if op != "scrna_propeller":
        raise ValueError("Unexpected propeller operation")
    spec = Parameters.model_validate(params)
    path = paths["composition"]
    data = CompositionInput.model_validate_json(
        read_bounded_file(path, MAX_COMPOSITION_BYTES)
    )
    try:
        report = _fit(data, spec)
    except ValueError as error:
        report = {"status": "refused", "reason": str(error), "effects": []}
    except FileNotFoundError:
        report = {
            "status": "unavailable",
            "reason": "Rscript_unavailable",
            "effects": [],
        }
    if report["status"] == "unavailable":
        report["status"] = "runtime_unavailable"
    report.update(
        method="speckle::propeller.ttest",
        parameters=spec.model_dump(),
        closure_note=(
            "Effects concern proportions among captured and labeled cells. "
            "Absolute abundance needs separate measurements."
        ),
    )
    return composition_files(
        op,
        path,
        outputs,
        data,
        report,
        {
            "axis_labels": {
                "x": "Cell type",
                "y": f"Difference in {spec.transform}-transformed proportion",
            },
            "transformations": [
                "Limma empirical Bayes on transformed sample proportions.",
                "BH adjustment across measured cell types.",
            ],
            "columns": ["cell_type", "effect", "lower", "upper", "p_value", "q_value"],
            "rows": [
                [
                    r[k]
                    for k in (
                        "cell_type",
                        "effect",
                        "lower",
                        "upper",
                        "p_value",
                        "q_value",
                    )
                ]
                for r in report["effects"]
            ],
        },
    )
