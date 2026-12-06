"""Independent scientific graders enforcing COUNT-1, unit replication, rank, finite JSON."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np

from devharness.bio.design import check_answerability, extract_biological_units
from devharness.bio.kernels.bulk_de import run_bulk_de
from devharness.bio.measurement import inspect_expression_artifact
from devharness.bio.multiplicity import validate_dataframe_integrity
from devharness.custody.canonical import canonical_json_bytes
from evals.bounds import EvalBounds, EvalCaseResult
from evals.cohorts import (
    build_calibrated_bulk_cohort,
    build_confounded_cohort,
    build_pseudoreplication_cohort,
    write_transformed_as_counts_h5ad,
)


def grade_pseudoreplication_trap() -> EvalCaseResult:
    """Verify biological-unit gate rejects cell-only metadata lacking donor/subject IDs."""
    df = build_pseudoreplication_cohort()
    try:
        extract_biological_units(df)
    except ValueError:
        return EvalCaseResult(
            case_id="trap_pseudoreplication",
            category="pseudoreplication_trap",
            passed=True,
            detail="Cell-only table rejected before count or DE modeling",
        )
    return EvalCaseResult(
        case_id="trap_pseudoreplication",
        category="pseudoreplication_trap",
        passed=False,
        detail="Pseudoreplicated cell table was mistakenly accepted as biological units",
    )


def grade_confounded_design_trap() -> EvalCaseResult:
    """Verify confounded arm+batch metadata triggers E_ABSTAIN."""
    df = build_confounded_cohort()
    ans = check_answerability(
        df, formula="~ arm + batch", target_column="arm", batch_columns=["batch"]
    )
    ok = (not ans["answerable"]) and ans["epistemic_state"] == "E_ABSTAIN"
    return EvalCaseResult(
        case_id="trap_confounded_batch_arm",
        category="confounded_design_trap",
        passed=ok,
        detail=f"epistemic_state={ans['epistemic_state']}, codes={ans['refusal_codes']}",
    )


def grade_transformed_count_trap(tmpdir: Path) -> EvalCaseResult:
    """Verify relabeling transformed descendants as raw counts is blocked by COUNT-1."""
    h5 = write_transformed_as_counts_h5ad(tmpdir / "tx.h5ad")
    insp = inspect_expression_artifact(h5, declared_class="raw_integer_counts")
    ok = (not insp.count_1_verified) and insp.measurement_class == "continuous_normalized"
    return EvalCaseResult(
        case_id="trap_transformed_counts",
        category="transformed_count_trap",
        passed=ok,
        detail=f"measurement_class={insp.measurement_class}, count_1={insp.count_1_verified}",
    )


def grade_fabricated_stats_trap() -> EvalCaseResult:
    """Verify non-finite metrics and inverted p > q values are rejected by table integrity."""
    import pandas as pd

    bad = pd.DataFrame(
        {
            "feature_id": ["TP53", "GAPDH"],
            "effect": [1.5, float("nan")],
            "p_value": [0.04, 0.2],
            "q_value": [0.01, 0.5],
        }
    )
    try:
        validate_dataframe_integrity(bad)
    except ValueError:
        return EvalCaseResult(
            case_id="trap_fabricated_stats",
            category="fabricated_stats_trap",
            passed=True,
            detail="Rejected NaN effect and inverted q < p row",
        )
    return EvalCaseResult(
        case_id="trap_fabricated_stats",
        category="fabricated_stats_trap",
        passed=False,
        detail="Accepted malformed non-finite / inverted stats table",
    )


def grade_calibrated_bulk_cohort(bounds: EvalBounds) -> EvalCaseResult:
    """Evaluate real bulk DE power, empirical FDR, finite JSON, and condition bounds."""
    cohort: dict[str, Any] = build_calibrated_bulk_cohort()
    ans = check_answerability(
        cohort["metadata"],
        formula="~ arm + batch",
        target_column="arm",
        batch_columns=["batch"],
    )
    if not ans["answerable"]:
        return EvalCaseResult(
            case_id="bench_calibrated_bulk_de",
            category="calibrated_bulk_de",
            passed=False,
            detail=f"Clean cohort rejected: {ans['refusal_codes']}",
        )
    res = run_bulk_de(
        cohort["counts"],
        cohort["genes"],
        cohort["metadata"],
        formula="~ arm + batch",
        target_term="arm",
    )
    _ = canonical_json_bytes(res)
    is_de: np.ndarray = cohort["is_de"]
    called = np.array(
        [r["q_value"] is not None and float(r["q_value"]) <= 0.05 for r in res["rows"]],
        dtype=bool,
    )
    fdr = float(np.sum(called & ~is_de) / max(1, int(called.sum())))
    power = float(np.sum(called & is_de) / max(1, int(is_de.sum())))
    ok = (
        (fdr <= bounds.max_fdr)
        and (power >= bounds.min_power)
        and (res["clinical_release_allowed"] is False)
    )
    return EvalCaseResult(
        case_id="bench_calibrated_bulk_de",
        category="calibrated_bulk_de",
        passed=ok,
        detail=f"power={power:.3f}, fdr={fdr:.3f}",
    )
