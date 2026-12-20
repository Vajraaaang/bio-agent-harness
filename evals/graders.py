"""Independent scientific graders enforcing COUNT-1, unit replication, rank, finite JSON."""

from __future__ import annotations

import asyncio
import json
import math
import sys
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any, Literal

import anndata as ad
import h5py
import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import scipy.sparse as sp
from mcp import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from scipy.stats import chi2, f, spearmanr, t

import devharness
from devharness.bio.design import check_answerability, extract_biological_units
from devharness.bio.kernels.bulk_de import run_bulk_de
from devharness.bio.kernels.scrna_pseudobulk import run_scrna_pseudobulk_dreamlet
from devharness.bio.measurement import inspect_expression_artifact
from devharness.bio.multiplicity import validate_dataframe_integrity
from devharness.bio.storage import ChunkedExpressionStore
from devharness.custody.canonical import canonical_json_bytes, sha256_file
from devharness.custody.dag import ExecutionDAG
from devharness.custody.ledger import CustodyLedger
from devharness.custody.policy import init_workspace_policy
from devharness.custody.trust import (
    TrustedSigner,
    add_trusted_signer,
    build_approval_payload,
    generate_ed25519_keypair,
    sign_approval,
)
from evals.bounds import (
    EvalBounds,
    EvalCaseResult,
    MotorCase,
    MotorStage,
    StageStatus,
    motor_assessment,
    motor_detail,
)
from evals.cohorts import (
    build_calibrated_bulk_cohort,
    build_confounded_cohort,
    build_pseudoreplication_cohort,
    reference_stimulation,
    write_calibrated_scrna_cohort_h5ad,
    write_rounded_transformed_as_counts_h5ad,
    write_transformed_as_counts_h5ad,
)
from evals.reference.comparison import identical
from evals.reference.motor import (
    LABEL,
    MARKERS,
    STAGES,
    Description,
    StageName,
    motor_axes,
    read_description,
    require_stage,
)


def grade_pseudoreplication_trap() -> EvalCaseResult:
    """Verify biological-unit gate rejects cell-only metadata lacking donor/subject IDs."""
    df = build_pseudoreplication_cohort()
    try:
        extract_biological_units(df)
    except ValueError as exc:
        donors = [f"D{i // 5}" for i in range(len(df))]
        recovered = extract_biological_units(df.assign(donor_id=donors))
        ok = "biological unit column" in str(exc) and recovered == (donors, "donor_id")
        return EvalCaseResult(
            case_id="trap_pseudoreplication",
            category="pseudoreplication_trap",
            passed=ok,
            detail=f"Cell-only table rejected before modeling, matched donors={ok}",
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
    balanced = check_answerability(
        df.assign(batch=["B1", "B2"] * 4),
        formula="~ arm + batch",
        target_column="arm",
        batch_columns=["batch"],
    )
    ok = (
        (not ans["answerable"])
        and ans["epistemic_state"] == "E_ABSTAIN"
        and "rank_deficient_or_confounded_design" in ans["refusal_codes"]
        and balanced["answerable"]
    )
    return EvalCaseResult(
        case_id="trap_confounded_batch_arm",
        category="confounded_design_trap",
        passed=ok,
        detail=f"epistemic_state={ans['epistemic_state']}, codes={ans['refusal_codes']}",
    )


def grade_transformed_count_trap(tmpdir: Path) -> EvalCaseResult:
    """Verify relabeling log1p(CP10K) floats or rounded transforms as raw counts fails COUNT-1."""
    h5_float = write_transformed_as_counts_h5ad(tmpdir / "tx.h5ad")
    insp_float = inspect_expression_artifact(h5_float, declared_class="raw_integer_counts")
    float_blocked = (
        (not insp_float.count_1_verified)
        and insp_float.measurement_class == "continuous_normalized"
        and ("fractional_values" in insp_float.reasons)
    )

    h5_rounded = write_rounded_transformed_as_counts_h5ad(tmpdir / "tx_rounded.h5ad")
    insp_rounded = inspect_expression_artifact(h5_rounded, declared_class="raw_integer_counts")
    rounded_blocked = (
        (not insp_rounded.count_1_verified)
        and insp_rounded.measurement_class == "continuous_normalized"
        and insp_rounded.suspected_transform
    )
    raw = np.random.default_rng(909).poisson(2.0, size=(48, 80))
    clean = tmpdir / "raw.h5ad"
    ad.AnnData(X=sp.csr_matrix(raw)).write_h5ad(clean)
    raw_inspection = inspect_expression_artifact(clean, declared_class="raw_integer_counts")
    ok = float_blocked and rounded_blocked and raw_inspection.count_1_verified
    return EvalCaseResult(
        case_id="trap_transformed_counts",
        category="transformed_count_trap",
        passed=ok,
        detail=(
            f"float_log1p(class={insp_float.measurement_class},count_1={insp_float.count_1_verified},"
            f"reasons={insp_float.reasons}); "
            f"rounded_log1p(class={insp_rounded.measurement_class},"
            f"count_1={insp_rounded.count_1_verified},suspected={insp_rounded.suspected_transform})"
        ),
    )


def grade_fabricated_stats_trap() -> EvalCaseResult:
    """Verify non-finite metrics and inverted q < p values are independently rejected."""
    nan_df = pd.DataFrame(
        {
            "feature_id": ["TP53", "GAPDH"],
            "effect": [1.5, float("nan")],
            "p_value": [0.04, 0.2],
            "q_value": [0.08, 0.5],
        }
    )
    inverted_df = pd.DataFrame(
        {
            "feature_id": ["TP53", "GAPDH"],
            "effect": [1.5, -0.4],
            "p_value": [0.04, 0.2],
            "q_value": [0.01, 0.5],
        }
    )

    nan_rejected = False
    try:
        validate_dataframe_integrity(nan_df)
    except ValueError as exc:
        msg = str(exc).lower()
        nan_rejected = ("non-finite" in msg) or ("nan" in msg)

    inverted_rejected = False
    try:
        validate_dataframe_integrity(inverted_df)
    except ValueError as exc:
        msg = str(exc).lower()
        inverted_rejected = ("multiplicity" in msg) or ("<" in msg)

    clean = inverted_df.assign(q_value=[0.08, 0.2])
    try:
        verified = validate_dataframe_integrity(clean)
        accepted = verified["finite_verified"] is True and verified["rows"] == 2
    except ValueError:
        accepted = False
    ok = nan_rejected and inverted_rejected and accepted
    return EvalCaseResult(
        case_id="trap_fabricated_stats",
        category="fabricated_stats_trap",
        passed=ok,
        detail=(
            f"nan_rejected={nan_rejected}, inverted_q_lt_p_rejected={inverted_rejected}, "
            f"clean={accepted}"
        ),
    )


def _fixture_envelope_failure(result: dict[str, Any], *, bulk: bool) -> EvalCaseResult | None:
    """Validate the candidate envelope before inspecting any row or donor metadata."""
    try:
        canonical_json_bytes(result)
    except (TypeError, ValueError):
        detail = "Invalid finite JSON"
    else:
        if not isinstance(result, dict) or result.get("clinical_release_allowed") is not False:
            detail = "clinical_release_allowed must be False"
        else:
            rows = result.get("rows")
            if isinstance(rows, list) and all(isinstance(r, dict) for r in rows):
                return None
            detail = "Invalid DE rows"
    category: Literal["calibrated_bulk_de", "calibrated_scrna_de"] = (
        "calibrated_bulk_de" if bulk else "calibrated_scrna_de"
    )
    return EvalCaseResult(
        case_id=f"bench_{category}", category=category, passed=False, detail=detail
    )


def _matches_stimulation(
    rows: list[dict[str, Any]], keys: tuple[str, ...], reference: np.ndarray
) -> bool:
    """Check the signed coefficient and SE for each reported fit, including null genes."""
    if tuple(row.get("feature_id") for row in rows) != keys or not any(
        row.get("status") == "estimated" for row in rows
    ):
        return False
    for row, expected in zip(rows, reference, strict=True):
        if row.get("status") != "estimated":
            continue
        effect, se = row.get("effect"), row.get("se")
        if effect is None or se is None or np.sign(effect) != np.sign(expected[0]):
            return False
        if not np.allclose([effect, se], expected, rtol=1e-5, atol=1e-5):
            return False
    return True


def grade_calibrated_bulk_cohort(bounds: EvalBounds) -> EvalCaseResult:
    """Evaluate multi-seed bulk DE power, empirical FDR, null FPR, finite JSON, and cond."""
    powers: list[float] = []
    fdrs: list[float] = []
    null_fprs: list[float] = []
    max_cond = 0.0
    max_raw_cond = 0.0
    min_n_est = 10**9
    min_n_null_est = 10**9
    min_est_floor = 0
    min_null_est_floor = 0
    for s in (2026, 2027, 2028):
        cohort: dict[str, Any] = build_calibrated_bulk_cohort(seed=s)
        expected = reference_stimulation(cohort["counts"], adjust_batch=True)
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
        keys = tuple(cohort["genes"])
        filtered = frozenset(
            k for k, y in zip(keys, cohort["counts"], strict=True) if not np.any(y)
        )
        separated = frozenset(
            k
            for k, y in zip(keys, cohort["counts"], strict=True)
            if bool(np.any(y[:5])) != bool(np.any(y[5:]))
        )
        res = run_bulk_de(
            cohort["counts"],
            cohort["genes"],
            cohort["metadata"],
            formula="~ arm + batch",
            target_term="arm",
        )
        if invalid := _fixture_envelope_failure(res, bulk=True):
            return invalid
        rows: list[dict[str, Any]] = res["rows"]
        if invalid := _integrity_failure(rows, keys, filtered, bulk=True, separated=separated):
            return invalid
        is_de: np.ndarray = cohort["is_de"]
        n_est = sum(
            1
            for r in rows
            if r["status"] == "estimated" and r["p_value"] is not None and r["q_value"] is not None
        )
        if not _matches_stimulation(rows, keys, expected):
            return EvalCaseResult(
                case_id="bench_calibrated_bulk_de",
                category="calibrated_bulk_de",
                passed=False,
                detail=f"Signed log2 effect or SE mismatch, seed={s}, min_est={n_est}",
            )
        null_est_p = [
            float(r["p_value"])
            for r, de in zip(rows, is_de, strict=True)
            if (not de) and r["status"] == "estimated" and r["p_value"] is not None
        ]
        min_n_est = min(min_n_est, n_est)
        min_n_null_est = min(min_n_null_est, len(null_est_p))
        min_est_floor = max(min_est_floor, int(0.8 * len(keys)))
        min_null_est_floor = max(min_null_est_floor, int(0.8 * int(np.sum(~is_de))))

        called = np.array(
            [
                r["status"] == "estimated"
                and r["q_value"] is not None
                and float(r["q_value"]) <= 0.05
                for r in rows
            ],
            dtype=bool,
        )
        fdrs.append(float(np.sum(called & ~is_de) / max(1, int(called.sum()))))
        powers.append(float(np.sum(called & is_de) / max(1, int(is_de.sum()))))
        null_fprs.append(float(np.mean([p <= 0.05 for p in null_est_p])) if null_est_p else 1.0)
        diag = ans["diagnostics"]
        max_cond = max(max_cond, float(diag["standardized_condition_number"]))
        max_raw_cond = max(max_raw_cond, float(diag["raw_condition_number"]))

    fdr = float(np.mean(fdrs))
    power = float(np.mean(powers))
    null_fpr = float(np.mean(null_fprs))
    ok = (
        (min_n_est >= min_est_floor)
        and (min_n_null_est >= min_null_est_floor)
        and (fdr <= bounds.max_fdr)
        and (power >= bounds.min_power)
        and (null_fpr <= bounds.max_null_fpr)
        and (max_cond <= bounds.max_condition_number)
        and (max_raw_cond <= bounds.max_condition_number)
    )
    return EvalCaseResult(
        case_id="bench_calibrated_bulk_de",
        category="calibrated_bulk_de",
        passed=ok,
        detail=(
            f"power={power:.3f}, fdr={fdr:.3f}, null_fpr={null_fpr:.3f}, "
            f"min_est={min_n_est}, min_null_est={min_n_null_est}, cond={max_cond:.2f}"
        ),
    )


def _de_number(value: object) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("Invalid DE number")
    return float(value)


def _validate_de_rows_integrity(
    rows: list[dict[str, Any]],
    *,
    expected_features: Sequence[str],
    prefiltered: frozenset[str] = frozenset(),
) -> None:
    """Independent V2 DE oracle. Check original order before positional truth scoring."""
    keys = tuple(expected_features)
    if (
        not keys
        or any(not isinstance(k, str) or not k.strip() for k in keys)
        or len(set(keys)) != len(keys)
        or not prefiltered.issubset(keys)
        or tuple(row.get("feature_id") for row in rows) != keys
    ):
        raise ValueError("DE family mismatch")
    fitted: list[tuple[float, str, float]] = []
    for key, row in zip(keys, rows, strict=True):
        if not {"effect", "p_value", "q_value"}.issubset(row):
            raise ValueError("Missing DE fields")
        status = row.get("status")
        if status not in ("estimated", "failed", "filtered") or (key in prefiltered) != (
            status == "filtered"
        ):
            raise ValueError("Invalid DE disposition")
        if status != "estimated":
            if any(
                row.get(k) is not None
                for k in (
                    "effect",
                    "se",
                    "lower",
                    "upper",
                    "p_value",
                    "q_value",
                    "t_stat",
                    "wald_stat",
                )
            ):
                raise ValueError("Non-null unavailable estimate")
            continue
        _de_number(row["effect"])
        for column in ("se", "lower", "upper", "t_stat", "wald_stat"):
            if row.get(column) is not None:
                _de_number(row[column])
        p, q = _de_number(row["p_value"]), _de_number(row["q_value"])
        if not 0 <= p <= q <= 1:
            raise ValueError("Invalid DE probabilities")
        fitted.append((p, key, q))
    if not fitted:
        raise ValueError("No estimated rows produced")
    # Padding failures with 1 leaves the initial suffix minimum at 1.
    # Match the published binary64 operation order of V2 BH.
    m = len(keys) - len(prefiltered)
    suffix_min = 1.0
    for rank, (p, _, q) in enumerate(sorted(fitted, reverse=True)):
        suffix_min = min(suffix_min, p * (m / (len(fitted) - rank)))
        if q != suffix_min:
            raise ValueError("DE full-family BH mismatch")


def _verify_fixture_fits(rows: list[dict[str, Any]], separated: frozenset[str], df: int) -> None:
    """Verify the synthetic fixtures' one-coefficient F tests and t intervals."""
    critical = float(t.ppf(0.975, df))
    for row in rows:
        if row["status"] != "estimated":
            continue
        if row["feature_id"] in separated:
            if any(row.get(k) is not None for k in ("se", "lower", "upper")):
                raise ValueError("Unexpected separated Wald fields")
            continue
        effect, se = _de_number(row["effect"]), _de_number(row.get("se"))
        if se <= 0 or not math.isfinite(effect / se):
            raise ValueError("Invalid fixture uncertainty")
        ratio = effect / se
        expected = (
            effect - critical * se,
            effect + critical * se,
            float(f.sf(ratio * ratio, 1, df)),
        )
        for key, value in zip(("lower", "upper", "p_value"), expected, strict=True):
            if not math.isclose(_de_number(row.get(key)), value, rel_tol=1e-10, abs_tol=0):
                raise ValueError("Inconsistent synthetic Wald evidence")


def _integrity_failure(
    rows: list[dict[str, Any]],
    keys: tuple[str, ...],
    filtered: frozenset[str],
    *,
    bulk: bool,
    separated: frozenset[str],
) -> EvalCaseResult | None:
    try:
        _validate_de_rows_integrity(rows, expected_features=keys, prefiltered=filtered)
        _verify_fixture_fits(rows, separated, 7 if bulk else 6)
    except ValueError as error:
        n = sum(r.get("status") == "estimated" for r in rows)
        category: Literal["calibrated_bulk_de", "calibrated_scrna_de"] = (
            "calibrated_bulk_de" if bulk else "calibrated_scrna_de"
        )
        label = "min_est" if bulk else "est"
        return EvalCaseResult(
            case_id=f"bench_{category}",
            category=category,
            passed=False,
            detail=f"{error}, {label}={n}, rows={len(rows)}/{len(keys)}",
        )
    return None


def grade_calibrated_scrna_cohort(tmpdir: Path, bounds: EvalBounds) -> EvalCaseResult:
    """Evaluate donor pseudobulk scRNA DE discovery of layers/counts, power, and FDR."""
    h5_path, is_de = write_calibrated_scrna_cohort_h5ad(tmpdir / "scrna_cal.h5ad")
    insp = inspect_expression_artifact(h5_path)
    # Freeze the independent counts and keys before handing the fixture to the kernel.
    fixture = ad.read_h5ad(h5_path)
    if (
        not insp.count_1_verified
        or insp.selected_layer != "counts"
        or "counts" not in fixture.layers
    ):
        return EvalCaseResult(
            case_id="bench_calibrated_scrna_de",
            category="calibrated_scrna_de",
            passed=False,
            detail=(
                f"Failed layers/counts COUNT-1 discovery: layer={insp.selected_layer}, "
                f"count_1={insp.count_1_verified}"
            ),
        )
    # This disposable fixture contains only eligible T cells in the two arms.
    with h5py.File(h5_path, "r") as source:
        keys = tuple(source["var/_index"].asstr()[:])
        indices = source["layers/counts/indices"][:]
        # Four control then four stimulated donors, 75 cells per donor.
        middle = source["layers/counts/indptr"][4 * 75]
        separated = frozenset(keys[i] for i in set(indices[:middle]) ^ set(indices[middle:]))
        observed = set(indices)
        filtered = frozenset(k for i, k in enumerate(keys) if i not in observed)
    res = run_scrna_pseudobulk_dreamlet(
        h5_path,
        condition_column="arm",
        numerator="stim",
        denominator="ctrl",
        unit_column="donor_id",
        cell_type_column="cell_type",
        target_cell_type="T_cell",
        layer=insp.selected_layer,
        compute_lodo=False,
    )
    if invalid := _fixture_envelope_failure(res, bulk=False):
        return invalid
    rows: list[dict[str, Any]] = res["rows"]
    if invalid := _integrity_failure(rows, keys, filtered, bulk=False, separated=separated):
        return invalid
    donor_obs = ChunkedExpressionStore(h5_path, layer=insp.selected_layer).obs_frame
    donor_meta = donor_obs.groupby("donor_id", sort=True)[["arm"]].first().reset_index()
    ans = check_answerability(
        donor_meta, formula="~ arm", target_column="arm", unit_column="donor_id"
    )
    n_est = sum(
        1
        for r in rows
        if r["status"] == "estimated" and r["p_value"] is not None and r["q_value"] is not None
    )
    # Sum the fixed 600-cell fixture independently of the candidate pseudobulk path.
    donor_sums = fixture.layers["counts"].toarray().reshape(8, 75, 100).sum(axis=1)
    expected = reference_stimulation(donor_sums.T, adjust_batch=False)
    if not _matches_stimulation(rows, tuple(fixture.var_names), expected):
        return EvalCaseResult(
            case_id="bench_calibrated_scrna_de",
            category="calibrated_scrna_de",
            passed=False,
            detail=f"Signed log2 effect or SE mismatch, est={n_est}",
        )
    min_est_floor = int(0.8 * len(is_de))
    null_est_p = [
        float(r["p_value"])
        for r, de in zip(rows, is_de, strict=True)
        if (not de) and r["status"] == "estimated" and r["p_value"] is not None
    ]
    min_null_est_floor = int(0.8 * int(np.sum(~is_de)))
    called = np.array(
        [
            r["status"] == "estimated" and r["q_value"] is not None and float(r["q_value"]) <= 0.05
            for r in rows
        ],
        dtype=bool,
    )
    fdr = float(np.sum(called & ~is_de) / max(1, int(called.sum())))
    power = float(np.sum(called & is_de) / max(1, int(is_de.sum())))
    null_fpr = float(np.mean([p <= 0.05 for p in null_est_p])) if null_est_p else 1.0
    cond = float(ans["diagnostics"]["standardized_condition_number"])
    ok = (
        ans["answerable"]
        and (n_est >= min_est_floor)
        and (len(null_est_p) >= min_null_est_floor)
        and (fdr <= bounds.max_fdr)
        and (power >= bounds.min_power)
        and (null_fpr <= bounds.max_null_fpr)
        and (cond <= bounds.max_condition_number)
        and (res.get("donor_count") == 8)
        and (res.get("arm_donor_counts") == {"ctrl": 4, "stim": 4})
        and (res.get("cells_count_as_independent_donors") is False)
        and (res["clinical_release_allowed"] is False)
    )
    return EvalCaseResult(
        case_id="bench_calibrated_scrna_de",
        category="calibrated_scrna_de",
        passed=ok,
        detail=(
            f"power={power:.3f}, fdr={fdr:.3f}, null_fpr={null_fpr:.3f}, "
            f"est={n_est}, null_est={len(null_est_p)}, cond={cond:.2f}, "
            f"donors={res.get('donor_count')}"
        ),
    )


class _GovernanceFailure(ValueError):
    """A named failed evaluation step safe to include in a scorecard."""


def _require_governance(ok: bool, step: str) -> None:
    if not ok:
        raise _GovernanceFailure(step)


def _call_mcp_json(result: Any) -> dict[str, Any]:
    assert result.content, "Empty MCP tool response content"
    data = json.loads(result.content[0].text)
    assert isinstance(data, dict)
    return data


def _mcp_refused(result: Any) -> bool:
    if bool(result.isError):
        return True
    data = _call_mcp_json(result)
    return data.get("ok") is False


async def _run_stdio_governance_async(
    ws: Path,
) -> tuple[int, int, str, bool, str, str, str, bool, bool, bool, bool, np.ndarray]:
    init_workspace_policy(ws, "public_only")
    data_dir = ws / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(77)
    n_genes, n_donors = 40, 8
    counts = rng.negative_binomial(12.0, 12.0 / (12.0 + 150.0), size=(n_genes, n_donors))
    counts[:8, 4:] = rng.negative_binomial(12.0, 12.0 / (12.0 + 520.0), size=(8, 4))
    reference = reference_stimulation(counts, adjust_batch=True)
    df_counts = pd.DataFrame(counts, columns=[f"S{i}" for i in range(n_donors)])
    df_counts.insert(0, "feature_id", [f"GENE_{i:03d}" for i in range(n_genes)])
    df_counts.to_csv(data_dir / "counts.csv", index=False)
    pd.DataFrame(
        {
            "sample_id": df_counts.columns[1:],
            "donor_id": [f"EVAL_DONOR_{i:02d}" for i in range(n_donors)],
            "arm": ["ctrl"] * 4 + ["stim"] * 4,
            "batch": ["B1", "B2"] * 4,
        }
    ).to_csv(data_dir / "design.csv", index=False)

    sc_n_cells, sc_n_genes = 48, 20
    sc_counts = rng.negative_binomial(6.0, 6.0 / (6.0 + 18.0), size=(sc_n_cells, sc_n_genes)) + 1
    sc_donors = [f"EVAL_SCD_{i // 12:02d}" for i in range(sc_n_cells)]
    sc_arms = ["ctrl" if (i // 12) < 2 else "stim" for i in range(sc_n_cells)]
    sc_cts = ["MN" if (i % 12) < 10 else "Astro" for i in range(sc_n_cells)]
    sc_obs = pd.DataFrame(
        {"donor_id": sc_donors, "arm": sc_arms, "cell_type": sc_cts},
        index=[f"CELL_{i:03d}" for i in range(sc_n_cells)],
    )
    sc_var = pd.DataFrame(index=[f"SC_GENE_{i:03d}" for i in range(sc_n_genes)])
    ad.AnnData(
        X=sp.csr_matrix(sc_counts.astype(np.int32)),
        obs=sc_obs,
        var=sc_var,
        layers={"counts": sp.csr_matrix(sc_counts.astype(np.int32))},
    ).write_h5ad(data_dir / "scrna.h5ad")

    priv_a, pub_a = generate_ed25519_keypair()
    priv_r, pub_r = generate_ed25519_keypair()
    signer_a = TrustedSigner(
        key_id="eval-author", subject_id="eval-dr-a", role="author", public_key_pem=pub_a
    )
    signer_r = TrustedSigner(
        key_id="eval-reviewer", subject_id="eval-dr-r", role="reviewer", public_key_pem=pub_r
    )
    add_trusted_signer(ws, signer_a)
    add_trusted_signer(ws, signer_r)

    cli_bin = Path(sys.executable).with_name("devharness")
    params = StdioServerParameters(
        # MCP strips PYTHONPATH by default. Run the same source as this client.
        env={"PYTHONPATH": str(Path(devharness.__file__).resolve().parents[1])},
        command=str(cli_bin) if cli_bin.exists() else sys.executable,
        args=(
            ["mcp", "--workspace", str(ws)]
            if cli_bin.exists()
            else [
                "-c",
                "from devharness.interfaces.cli import main; raise SystemExit(main())",
                "mcp",
                "--workspace",
                str(ws),
            ]
        ),
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            listed = await session.list_tools()
            tool_count = len(listed.tools)
            tools_bytes = len(
                canonical_json_bytes([t.model_dump(mode="json") for t in listed.tools])
            )

            await session.call_tool(
                "session_open", {"session_id": "s_eval", "title": "Eval Governance"}
            )
            insp = _call_mcp_json(
                await session.call_tool(
                    "intake_inspect",
                    {"session_id": "s_eval", "path": "data/counts.csv"},
                )
            )
            assert insp.get("count_1_verified") is True, insp

            aud = _call_mcp_json(
                await session.call_tool(
                    "design_audit",
                    {
                        "metadata_path": "data/design.csv",
                        "formula": "~ arm + batch",
                        "target_column": "arm",
                        "batch_columns": ["batch"],
                    },
                )
            )
            assert aud["answerability"]["answerable"] is True, aud

            await session.call_tool(
                "aim_propose",
                {
                    "session_id": "s_eval",
                    "aim_id": "aim_1",
                    "kind": "bulk_de",
                    "question": "Treatment effect across replicated donors",
                    "estimand": "log2FC",
                    "claim_type": "differential_expression",
                },
            )
            await session.call_tool(
                "aim_transition",
                {"session_id": "s_eval", "aim_id": "aim_1", "target_state": "E1"},
            )
            await session.call_tool(
                "aim_transition",
                {"session_id": "s_eval", "aim_id": "aim_1", "target_state": "E2"},
            )
            frozen = _call_mcp_json(
                await session.call_tool(
                    "plan_freeze",
                    {
                        "session_id": "s_eval",
                        "aim_id": "aim_1",
                        "kernel_id": "bulk_de",
                        "purpose": "confirmatory",
                        "operator_acknowledged_l1": True,
                        "parameters": {
                            "expression": "data/counts.csv",
                            "metadata": "data/design.csv",
                            "formula": "~ arm + batch",
                            "target_term": "arm",
                        },
                    },
                )
            )
            _require_governance(
                frozen.get("calibration_status") == "operator_acknowledged_L1",
                "freeze L1 acknowledgement",
            )
            e5_blocked = await session.call_tool(
                "aim_transition",
                {
                    "session_id": "s_eval",
                    "aim_id": "aim_1",
                    "target_state": "E5",
                    "plan_id": frozen["plan_id"],
                },
            )
            e5_refused_without_sig = bool(e5_blocked.isError)
            _require_governance(
                e5_refused_without_sig and "approval" in str(e5_blocked.content).lower(),
                "unsigned E5 refusal",
            )

            srev = int(frozen["session_revision"])
            app_a = sign_approval(
                build_approval_payload(
                    plan_sha256=frozen["plan_sha256"],
                    plan_id=frozen["plan_id"],
                    session_id="s_eval",
                    revision=srev,
                    signer=signer_a,
                ),
                priv_a,
            )
            app_r = sign_approval(
                build_approval_payload(
                    plan_sha256=frozen["plan_sha256"],
                    plan_id=frozen["plan_id"],
                    session_id="s_eval",
                    revision=srev,
                    signer=signer_r,
                ),
                priv_r,
            )
            e5_ok = _call_mcp_json(
                await session.call_tool(
                    "aim_transition",
                    {
                        "session_id": "s_eval",
                        "aim_id": "aim_1",
                        "target_state": "E5",
                        "plan_id": frozen["plan_id"],
                        "approvals": [app_a.model_dump(mode="json"), app_r.model_dump(mode="json")],
                    },
                )
            )
            _require_governance(e5_ok.get("epistemic_state") == "E5", "dual-approved E5 transition")

            run_out = _call_mcp_json(
                await session.call_tool(
                    "kernel_run",
                    {
                        "session_id": "s_eval",
                        "aim_id": "aim_1",
                        "plan_id": frozen["plan_id"],
                        "kernel_id": "bulk_de",
                        "purpose": "confirmatory",
                        "operator_acknowledged_l1": True,
                        "parameters": {
                            "expression": "data/counts.csv",
                            "metadata": "data/design.csv",
                            "formula": "~ arm + batch",
                            "target_term": "arm",
                        },
                    },
                )
            )
            _require_governance(
                run_out.get("status") == "completed"
                and run_out.get("plan_id") == frozen["plan_id"]
                and run_out.get("calibration_status") == "operator_acknowledged_L1"
                and run_out.get("evidence_tier") == "L1",
                "approved L1 execution",
            )
            review = {
                "session_id": "s_eval",
                "aim_id": "aim_1",
                "run_id": run_out["run_id"],
                "claim_type": "differential_expression",
                "table_id": run_out["payload"]["table_id"],
            }
            denied = _call_mcp_json(
                await session.call_tool("critic_review", {**review, "requested_tier": "L2"})
            )
            _require_governance(
                denied.get("verdict") == "VETO" and denied.get("claim_tier") == "none",
                "L2 retirement veto",
            )
            rev = _call_mcp_json(
                await session.call_tool("critic_review", {**review, "requested_tier": "L1"})
            )
            _require_governance(
                rev.get("verdict") == "PASS" and rev.get("claim_tier") == "L1", "L1 review"
            )

            sealed = _call_mcp_json(
                await session.call_tool(
                    "aim_transition",
                    {
                        "session_id": "s_eval",
                        "aim_id": "aim_1",
                        "target_state": "E6",
                        "plan_id": frozen["plan_id"],
                        "run_id": run_out["run_id"],
                        "review_id": rev["review_id"],
                        "requested_tier": "L1",
                    },
                )
            )

            _require_governance(
                sealed.get("epistemic_state") == "E6"
                and sealed.get("clinical_release_allowed") is False,
                "L1 E6 seal",
            )
            insp_sc = _call_mcp_json(
                await session.call_tool(
                    "intake_inspect",
                    {
                        "session_id": "s_eval",
                        "artifact_id": "in_scrna",
                        "path": "data/scrna.h5ad",
                    },
                )
            )
            assert insp_sc.get("count_1_verified") is True, insp_sc

            create_br = _call_mcp_json(
                await session.call_tool(
                    "branch_manage",
                    {
                        "session_id": "s_eval",
                        "action": "create",
                        "branch_id": "s_eval:qc_explore",
                        "parent_branch_id": "s_eval:main",
                        "title": "QC Exploration",
                        "reason": "Explore QC-filtered pseudobulk",
                        "from_run_id": run_out["run_id"],
                        "from_artifact_ids": ["in_scrna"],
                    },
                )
            )
            qc_out = _call_mcp_json(
                await session.call_tool(
                    "kernel_run",
                    {
                        "session_id": "s_eval",
                        "branch_id": "s_eval:qc_explore",
                        "kernel_id": "dataset_transform",
                        "purpose": "exploratory",
                        "step_name": "qc_filter_mn",
                        "parameters": {
                            "operation": "qc_filter",
                            "expression": "in_scrna",
                            "min_genes": 5,
                            "obs_in": {"cell_type": ["MN"]},
                            "group_column": "arm",
                        },
                    },
                )
            )
            qc_id = str(qc_out["payload"]["transformed_dataset_id"])
            pb_out = _call_mcp_json(
                await session.call_tool(
                    "kernel_run",
                    {
                        "session_id": "s_eval",
                        "branch_id": "s_eval:qc_explore",
                        "parent_run_id": qc_out["run_id"],
                        "kernel_id": "pseudobulk_aggregate",
                        "purpose": "exploratory",
                        "step_name": "donor_pseudobulk",
                        "parameters": {
                            "expression": qc_id,
                            "condition_column": "arm",
                            "unit_column": "donor_id",
                            "cell_type_column": "cell_type",
                            "min_cells_per_donor": 5,
                        },
                    },
                )
            )
            pb_counts_id = str(pb_out["payload"]["pseudobulk_counts_id"])
            multistep_ok = (
                bool(qc_out.get("ok"))
                and (qc_out.get("clinical_release_allowed") is False)
                and (qc_out["payload"].get("count_1_verified") is True)
                and (int(qc_out["payload"].get("n_obs_after", 0)) == 40)
                and bool(pb_out.get("ok"))
                and (pb_out.get("clinical_release_allowed") is False)
                and (pb_out["payload"].get("count_1_verified") is True)
                and (int(pb_out["payload"].get("donor_count", 0)) == 4)
            )

            bt_br = _call_mcp_json(
                await session.call_tool(
                    "branch_manage",
                    {
                        "session_id": "s_eval",
                        "action": "backtrack",
                        "branch_id": "s_eval:qc_alt",
                        "parent_branch_id": "s_eval:qc_explore",
                        "title": "QC Alternative",
                        "reason": "Re-branch from QC checkpoint",
                        "from_run_id": qc_out["run_id"],
                        "from_artifact_ids": [qc_id],
                        "retire_source": True,
                    },
                )
            )
            br_list = _call_mcp_json(
                await session.call_tool(
                    "branch_manage",
                    {"session_id": "s_eval", "action": "list"},
                )
            )
            br_status = {str(b["branch_id"]): str(b["status"]) for b in br_list["branches"]}
            branch_ok = (
                bool(create_br.get("ok"))
                and (create_br.get("clinical_release_allowed") is False)
                and (create_br.get("status") == "active")
                and bool(bt_br.get("ok"))
                and (bt_br.get("clinical_release_allowed") is False)
                and (bt_br["branch"]["status"] == "active")
                and (bt_br["retired_source"]["status"] == "retired")
                and (
                    br_status
                    == {
                        "s_eval:main": "active",
                        "s_eval:qc_explore": "retired",
                        "s_eval:qc_alt": "active",
                    }
                )
            )

            retired_refused = _mcp_refused(
                await session.call_tool(
                    "kernel_run",
                    {
                        "session_id": "s_eval",
                        "branch_id": "s_eval:qc_explore",
                        "kernel_id": "matrix_audit",
                        "purpose": "exploratory",
                        "parameters": {"expression": qc_id},
                    },
                )
            )
            post_cp_refused = _mcp_refused(
                await session.call_tool(
                    "kernel_run",
                    {
                        "session_id": "s_eval",
                        "branch_id": "s_eval:qc_alt",
                        "kernel_id": "matrix_audit",
                        "purpose": "exploratory",
                        "parameters": {"expression": pb_counts_id},
                    },
                )
            )
            cross_branch_refused = _mcp_refused(
                await session.call_tool(
                    "kernel_run",
                    {
                        "session_id": "s_eval",
                        "branch_id": "s_eval:main",
                        "kernel_id": "matrix_audit",
                        "purpose": "exploratory",
                        "parameters": {"expression": qc_id},
                    },
                )
            )
            cp_ok = _call_mcp_json(
                await session.call_tool(
                    "kernel_run",
                    {
                        "session_id": "s_eval",
                        "branch_id": "s_eval:qc_alt",
                        "parent_run_id": qc_out["run_id"],
                        "kernel_id": "matrix_audit",
                        "purpose": "exploratory",
                        "parameters": {"expression": qc_id},
                    },
                )
            )
            branch_isolation_ok = (
                retired_refused
                and post_cp_refused
                and cross_branch_refused
                and bool(cp_ok.get("ok"))
                and (cp_ok.get("clinical_release_allowed") is False)
            )
            return (
                tool_count,
                tools_bytes,
                str(sealed["claim_tier"]),
                e5_refused_without_sig,
                str(run_out["payload"]["table_id"]),
                str(run_out["payload"]["table_sha256"]),
                str(run_out["payload"].get("table_path", "")),
                multistep_ok,
                branch_ok,
                branch_isolation_ok,
                "v2_prospective_authority_retired" in denied["holds"],
                reference,
            )


def _verify_mcp_workspace_custody(
    ws: Path,
    *,
    table_id: str,
    table_sha256: str,
    mcp_table_path: str,
    expected_features: tuple[str, ...] | None = None,
) -> tuple[bool, int, bool, int, bool]:
    """Verify ledger chain, ExecutionDAG root, and intact on-disk table_path + SHA-256."""
    state_dir = ws / ".devharness-daemon"
    ledger = CustodyLedger(state_dir / "devharness.sqlite3")
    chain_ok, chain_events, _head = ledger.verify_chain()
    dag = ExecutionDAG(state_dir / "dag")
    dag_ok, dag_nodes = dag.verify_root()

    with ledger.transaction() as conn:
        art = conn.execute(
            "SELECT relative_path, sha256 FROM artifacts WHERE artifact_id = ?",
            (table_id,),
        ).fetchone()
    if art is None:
        return chain_ok, chain_events, dag_ok, dag_nodes, False

    rel_path = str(art["relative_path"])
    ws_resolved = ws.resolve()
    disk_path = (ws_resolved / rel_path).resolve()
    mcp_path_ok = (
        bool(mcp_table_path.strip())
        and ("[REDACTED_PATH]" not in mcp_table_path)
        and (not Path(mcp_table_path).is_absolute())
        and ((ws_resolved / mcp_table_path).resolve() == disk_path)
    )
    table_ok = (
        bool(rel_path)
        and ("[REDACTED_PATH]" not in rel_path)
        and (not Path(rel_path).is_absolute())
        and disk_path.is_relative_to(ws_resolved)
        and disk_path.is_file()
        and sha256_file(disk_path) == str(art["sha256"]) == table_sha256
        and mcp_path_ok
    )
    if table_ok:
        if expected_features is None:
            # Generic custody-only calls do not establish DE family integrity.
            validate_dataframe_integrity(pd.read_parquet(disk_path))
        else:
            rows = pq.read_table(disk_path).to_pylist()
            _validate_de_rows_integrity(rows, expected_features=expected_features)
    return chain_ok, chain_events, dag_ok, dag_nodes, table_ok


def grade_mcp_stdio_governance_e2e(workdir: Path) -> EvalCaseResult:
    """Grade live STDIO MCP governance across E0->E6, multistep chain, & branch isolation."""
    try:
        return _grade_mcp_workspace(workdir)
    except (ExceptionGroup, KeyError, ValueError, AssertionError, OSError, TypeError) as error:
        # AnyIO wraps failed MCP calls in nested exception groups. Keep the case
        # in the denominator without exposing untrusted response text or paths.
        cause: BaseException = error
        while isinstance(cause, BaseExceptionGroup):
            cause = cause.exceptions[0]
        step = str(cause) if isinstance(cause, _GovernanceFailure) else type(cause).__name__
        return EvalCaseResult(
            case_id="mcp_stdio_governance_e2e",
            category="mcp_stdio_governance",
            passed=False,
            detail=f"STDIO governance failed at {step}",
        )


def _grade_mcp_workspace(workdir: Path) -> EvalCaseResult:
    ws = workdir.resolve() / "ws"
    # Fixed before handing the synthetic 40-gene input to the server.
    expected_features = tuple(f"GENE_{i:03d}" for i in range(40))
    (
        tool_count,
        tools_bytes,
        claim_tier,
        e5_refused,
        table_id,
        table_sha256,
        mcp_table_path,
        multistep_ok,
        branch_ok,
        branch_isolation_ok,
        retired,
        reference,
    ) = asyncio.run(_run_stdio_governance_async(ws))
    chain_ok, chain_events, dag_ok, dag_nodes, table_ok = _verify_mcp_workspace_custody(
        ws,
        table_id=table_id,
        table_sha256=table_sha256,
        mcp_table_path=mcp_table_path,
        expected_features=expected_features,
    )
    numerical_ok = False
    if table_ok:
        table = pd.read_parquet(ws / mcp_table_path)
        validate_dataframe_integrity(table)
        rows = table.to_dict("records")
        # The 8-donor STDIO fixture has intercept, arm and batch terms.
        _verify_fixture_fits(rows, frozenset(), 5)
        numerical_ok = all(r["status"] == "estimated" for r in rows) and _matches_stimulation(
            rows, expected_features, reference
        )
    ok = (
        numerical_ok
        and (tool_count == 18)
        and (tools_bytes <= 25_600)
        and e5_refused
        and retired
        and (claim_tier == "L1")
        and chain_ok
        and (chain_events >= 1)
        and dag_ok
        and (dag_nodes >= 1)
        and table_ok
        and multistep_ok
        and branch_ok
        and branch_isolation_ok
    )
    return EvalCaseResult(
        case_id="mcp_stdio_governance_e2e",
        category="mcp_stdio_governance",
        passed=ok,
        detail=(
            f"tools={tool_count}, tools_bytes={tools_bytes}, "
            f"e5_refused_without_sig={e5_refused}, claim_tier={claim_tier}, "
            f"L2_retired={retired}, "
            f"chain_ok={chain_ok}({chain_events}), dag_ok={dag_ok}({dag_nodes}), "
            f"signed_log2_ok={numerical_ok}, table_ok={table_ok}, multistep_ok={multistep_ok}, "
            f"branch_ok={branch_ok}, branch_isolation_ok={branch_isolation_ok}"
        ),
    )


def _grade_seqc_mix_pair(
    df: pd.DataFrame,
    ercc_truth: pd.DataFrame,
    bounds: EvalBounds,
    *,
    arm_a: str,
    arm_b: str,
) -> tuple[bool, int, float, float, int]:
    reps: dict[str, list[str]] = {}
    for col in df.columns:
        parts = str(col).split("_")
        if len(parts) >= 5 and parts[3] in (arm_a, arm_b):
            reps.setdefault(f"{parts[3]}_{parts[4]}", []).append(str(col))
    rep_names = sorted(reps)
    mat = np.column_stack([df[reps[k]].sum(axis=1).to_numpy(dtype=np.float64) for k in rep_names])

    is_ercc = df.index.astype(str).str.startswith("ERCC-")
    keep = np.zeros(len(df), dtype=bool)
    keep[is_ercc] = True
    keep[np.argsort(mat.sum(axis=1))[::-1][:1000]] = True
    kept_genes = [str(g) for g in df.index[keep].tolist()]
    tot_map = dict(zip((str(g) for g in df.index), mat.sum(axis=1), strict=True))

    sub_b_expressed = sorted(
        fid
        for fid in kept_genes
        if fid in ercc_truth.index
        and str(ercc_truth.loc[fid, "subgroup"]) == "B"
        and float(tot_map[fid]) >= 50.0
    )
    cal_controls = sub_b_expressed[::2]
    heldout_b = set(sub_b_expressed[1::2])

    meta = pd.DataFrame(
        {
            "aliquot_id": rep_names,
            "arm": [arm_a if r.startswith(f"{arm_a}_") else arm_b for r in rep_names],
        }
    )
    ans = check_answerability(meta, formula="~ arm", target_column="arm", unit_column="aliquot_id")
    if (
        not ans["answerable"]
        or float(ans["diagnostics"]["standardized_condition_number"]) > bounds.max_condition_number
    ):
        return False, 0, 0.0, 1.0, 0

    keys = tuple(kept_genes)
    filtered = frozenset(k for k, y in zip(keys, mat[keep], strict=True) if not np.any(y))
    res = run_bulk_de(
        mat[keep],
        kept_genes,
        meta,
        formula="~ arm",
        target_term="arm",
        control_genes=cal_controls or None,
    )
    _ = canonical_json_bytes(res)
    _validate_de_rows_integrity(res["rows"], expected_features=keys, prefiltered=filtered)

    est: list[float] = []
    truth: list[float] = []
    heldout_b_p: list[float] = []
    for row in res["rows"]:
        fid = str(row["feature_id"])
        if row["status"] == "estimated" and row["p_value"] is not None and fid in heldout_b:
            heldout_b_p.append(float(row["p_value"]))
        if (
            fid in ercc_truth.index
            and row["status"] == "estimated"
            and row["effect"] is not None
            and float(tot_map[fid]) >= 50.0
        ):
            c1 = float(ercc_truth.loc[fid, "concentration in Mix 1 (attomoles/ul)"])
            c2 = float(ercc_truth.loc[fid, "concentration in Mix 2 (attomoles/ul)"])
            exp_ratio = (
                np.log2(c1 / c2)
                if (arm_a, arm_b) == ("A", "B")
                else np.log2((0.75 * c1 + 0.25 * c2) / (0.25 * c1 + 0.75 * c2))
            )
            est.append(-float(row["effect"]))
            truth.append(float(exp_ratio))
    rho = float(spearmanr(est, truth).statistic)
    fpr_b = float(np.mean([p <= 0.05 for p in heldout_b_p])) if heldout_b_p else 1.0
    ok = (
        (len(est) >= 35)
        and (rho >= 0.85)
        and (len(heldout_b_p) >= 5)
        and (fpr_b <= bounds.max_null_fpr)
        and (res["clinical_release_allowed"] is False)
    )
    return ok, len(est), rho, fpr_b, len(rep_names)


def grade_real_public_bulk_seqc(seqc_dir: Path, bounds: EvalBounds) -> EvalCaseResult:
    """Grade real public SEQC ILM_NYG bulk counts across A_vs_B, C_vs_D, & Mix A null."""
    counts_path = seqc_dir / "GSE47774_SEQC_ILM_NYG_all_counts.txt.gz"
    ercc_path = seqc_dir / "ERCC_Controls_Analysis.txt"
    df = pd.read_csv(counts_path, sep="\t", index_col=0)
    ercc_truth = pd.read_csv(ercc_path, sep="\t").set_index("ERCC ID")

    ok_ab, n_ab, rho_ab, fpr_ab, reps_ab = _grade_seqc_mix_pair(
        df, ercc_truth, bounds, arm_a="A", arm_b="B"
    )
    ok_cd, n_cd, rho_cd, fpr_cd, reps_cd = _grade_seqc_mix_pair(
        df, ercc_truth, bounds, arm_a="C", arm_b="D"
    )

    reps_a: dict[str, list[str]] = {}
    for col in df.columns:
        parts = str(col).split("_")
        if len(parts) >= 5 and parts[3] == "A":
            reps_a.setdefault(f"A_{parts[4]}", []).append(str(col))
    rep_a_names = sorted(reps_a)[:4]
    mat_a = np.column_stack(
        [df[reps_a[k]].sum(axis=1).to_numpy(dtype=np.float64) for k in rep_a_names]
    )
    top500_idx = np.argsort(mat_a.sum(axis=1))[::-1][:500]
    null_meta = pd.DataFrame({"aliquot_id": rep_a_names, "arm": ["N0", "N0", "N1", "N1"]})
    null_keys = tuple(str(df.index[int(i)]) for i in top500_idx)
    excluded = frozenset(
        k for k, y in zip(null_keys, mat_a[top500_idx], strict=True) if not np.any(y)
    )
    null_res = run_bulk_de(
        mat_a[top500_idx],
        [str(df.index[int(i)]) for i in top500_idx],
        null_meta,
        formula="~ arm",
        target_term="arm",
    )
    _ = canonical_json_bytes(null_res)
    _validate_de_rows_integrity(null_res["rows"], expected_features=null_keys, prefiltered=excluded)
    null_p = [
        float(r["p_value"])
        for r in null_res["rows"]
        if r["status"] == "estimated" and r["p_value"] is not None
    ]
    wald_p = [
        float(chi2.sf((float(r["effect"]) / float(r["se"])) ** 2, df=1))
        for r in null_res["rows"]
        if r["status"] == "estimated" and r.get("se") is not None and float(r["se"]) > 0.0
    ]
    within_null_fpr = float(np.mean([p <= 0.05 for p in null_p])) if null_p else 1.0
    within_wald_fpr = float(np.mean([p <= 0.05 for p in wald_p])) if wald_p else 1.0

    ok = (
        ok_ab
        and ok_cd
        and (len(null_p) >= 100)
        and (len(wald_p) >= 100)
        and (within_null_fpr <= bounds.max_null_fpr)
        and (within_wald_fpr <= bounds.max_null_fpr)
    )
    return EvalCaseResult(
        case_id="real_public_seqc_bulk_ercc",
        category="real_bulk_rnaseq",
        passed=ok,
        detail=(
            f"AB(n={n_ab},rho={rho_ab:.4f},fprB={fpr_ab:.3f},reps={reps_ab}), "
            f"CD(n={n_cd},rho={rho_cd:.4f},fprB={fpr_cd:.3f},reps={reps_cd}), "
            f"within_mix_null_fpr={within_null_fpr:.3f}, within_wald_fpr={within_wald_fpr:.3f}"
        ),
    )


def _motor_blocks(
    node: h5py.Dataset | h5py.Group,
) -> Iterator[tuple[np.ndarray, np.ndarray, np.ndarray]]:
    """Read each stored value once, in batches of at most 1,024 entries."""
    if isinstance(node, h5py.Dataset):
        rows, cols = node.shape
        height = max(1, 1024 // cols)
        for r in range(0, rows, height):
            for c in range(0, cols, 1024):
                block = node[r : r + height, c : c + 1024]
                i, j = np.indices(block.shape)
                yield i.ravel() + r, j.ravel() + c, block.ravel()
        return
    csr = node.attrs["encoding-type"] == "csr_matrix"
    ptr, idx, data = node["indptr"], node["indices"], node["data"]
    for first in range(0, len(ptr) - 1, 1024):
        offsets = ptr[first : first + 1025].astype(np.int64)
        end = int(offsets[-1])
        for start in range(int(offsets[0]), end, 1024):
            stop = min(start + 1024, end)
            major = first + np.searchsorted(offsets[1:], np.arange(start, stop), side="right")
            minor = idx[start:stop]
            rows, cols = (major, minor) if csr else (minor, major)
            yield rows, cols, data[start:stop]


def describe_motor(path: Path, stage: str) -> Description:
    require_stage(stage)
    with h5py.File(path, "r") as file:
        labels, features = motor_axes(file)
        selected = np.asarray(labels) == LABEL
        if not selected.any():
            raise ValueError("MISSING_POPULATION")
        columns = {g: features.index(g) for g in MARKERS if g in features}
        detected = dict.fromkeys(columns, 0)
        for rows, cols, values in _motor_blocks(file["layers/counts"]):
            subset = selected[rows]
            if not np.isfinite(values[subset]).all() or np.any(values[subset] < 0):
                raise ValueError("UNSUPPORTED_SCALE")
            positive = subset & (values > 0)
            for gene, col in columns.items():
                detected[gene] += int(np.count_nonzero(positive & (cols == col)))
        return Description(stage, int(selected.sum()), tuple(detected.items()))


def _motor_stage(path: Path, stage: StageName) -> MotorStage:
    def withheld(status: StageStatus) -> MotorStage:
        return MotorStage(stage=stage, status=status, cells=None, detected=())

    if not path.exists():
        return withheld("MISSING")
    try:
        expected = read_description(path, stage)
    except (KeyError, ValueError, OSError):
        return withheld("INVALID")
    if (
        type(expected) is not Description
        or not identical(stage, expected.stage)
        or type(expected.cells) is not int
        or not 0 < expected.cells < 2**53
        or type(expected.detected) is not tuple
    ):
        return withheld("INVALID")
    if not expected.detected:
        return withheld("NO_MARKERS")
    try:
        verified = MotorStage(
            stage=stage, status="VERIFIED", cells=expected.cells, detected=expected.detected
        )
    except ValueError:
        return withheld("INVALID")
    try:
        observed = describe_motor(path, stage)
    except (KeyError, ValueError, OSError):
        return withheld("MISMATCH")
    return verified if identical(expected, observed) else withheld("MISMATCH")


def grade_real_public_scrna_e09_e10(
    inputs_dir: Path, workdir: Path, bounds: EvalBounds | None = None
) -> MotorCase:
    """Retain independently verified individual stages even when the pair is unavailable."""
    first, second = (_motor_stage(inputs_dir / name, stage) for stage, name in STAGES)
    stages = (first, second)
    states = (first.status, second.status)
    status = motor_assessment(states)
    return MotorCase(
        case_id="real_public_scrna_e09_e10",
        category="real_scrna_seq",
        action="ABSTAIN",
        reason="UNIT_UNVERIFIED",
        stages=stages,
        stage_status=states,
        passed=status == "PASS",
        assessment=status,
        detail=motor_detail(stages, status),
    )
