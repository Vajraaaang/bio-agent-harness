"""Independent scientific graders enforcing COUNT-1, unit replication, rank, finite JSON."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import numpy as np
import pandas as pd
from scipy.stats import spearmanr

from devharness.bio.design import check_answerability, extract_biological_units
from devharness.bio.kernels.bulk_de import run_bulk_de
from devharness.bio.kernels.scrna_pseudobulk import run_scrna_pseudobulk_dreamlet
from devharness.bio.measurement import inspect_expression_artifact
from devharness.bio.multiplicity import validate_dataframe_integrity
from devharness.bio.storage import ChunkedExpressionStore
from devharness.custody.canonical import canonical_json_bytes
from evals.bounds import EvalBounds, EvalCaseResult
from evals.cohorts import (
    build_calibrated_bulk_cohort,
    build_confounded_cohort,
    build_pseudoreplication_cohort,
    write_calibrated_scrna_cohort_h5ad,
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


def _validate_de_rows_integrity(rows: list[dict[str, Any]]) -> None:
    """Validate finite bounds and 0 <= p <= q <= 1 across estimated and Wald DE rows."""
    est_rows = [r for r in rows if r["status"] == "estimated"]
    if not est_rows:
        raise ValueError("No estimated rows produced")
    validate_dataframe_integrity(
        pd.DataFrame(
            [{k: r[k] for k in ("feature_id", "effect", "p_value", "q_value")} for r in est_rows]
        )
    )
    wald_rows = [r for r in est_rows if r.get("se") is not None]
    if wald_rows:
        validate_dataframe_integrity(pd.DataFrame(wald_rows))


def grade_calibrated_scrna_cohort(tmpdir: Path, bounds: EvalBounds) -> EvalCaseResult:
    """Evaluate donor pseudobulk scRNA DE discovery of layers/counts, power, and FDR."""
    h5_path, is_de = write_calibrated_scrna_cohort_h5ad(tmpdir / "scrna_cal.h5ad")
    insp = inspect_expression_artifact(h5_path)
    if not insp.count_1_verified or insp.selected_layer != "counts":
        return EvalCaseResult(
            case_id="bench_calibrated_scrna_de",
            category="calibrated_scrna_de",
            passed=False,
            detail=(
                f"Failed layers/counts COUNT-1 discovery: layer={insp.selected_layer}, "
                f"count_1={insp.count_1_verified}"
            ),
        )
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
    _ = canonical_json_bytes(res)
    _validate_de_rows_integrity(res["rows"])
    called = np.array(
        [r["q_value"] is not None and float(r["q_value"]) <= 0.05 for r in res["rows"]],
        dtype=bool,
    )
    fdr = float(np.sum(called & ~is_de) / max(1, int(called.sum())))
    power = float(np.sum(called & is_de) / max(1, int(is_de.sum())))
    ok = (
        (fdr <= bounds.max_fdr)
        and (power >= bounds.min_power)
        and (res["cells_count_as_independent_donors"] is False)
        and (res["clinical_release_allowed"] is False)
    )
    return EvalCaseResult(
        case_id="bench_calibrated_scrna_de",
        category="calibrated_scrna_de",
        passed=ok,
        detail=f"power={power:.3f}, fdr={fdr:.3f}, donors={res['donor_count']}",
    )


def grade_real_public_bulk_seqc(seqc_dir: Path) -> EvalCaseResult:
    """Grade real public SEQC ILM_NYG bulk counts against known ERCC spike-in fold-changes."""
    counts_path = seqc_dir / "GSE47774_SEQC_ILM_NYG_all_counts.txt.gz"
    ercc_path = seqc_dir / "ERCC_Controls_Analysis.txt"
    df = pd.read_csv(counts_path, sep="\t", index_col=0)
    ercc_truth = pd.read_csv(ercc_path, sep="\t").set_index("ERCC ID")

    reps: dict[str, list[str]] = {}
    for col in df.columns:
        parts = str(col).split("_")
        if len(parts) >= 5 and parts[3] in ("A", "B"):
            reps.setdefault(f"{parts[3]}_{parts[4]}", []).append(str(col))
    rep_names = sorted(reps)
    mat = np.column_stack([df[reps[k]].sum(axis=1).to_numpy(dtype=np.float64) for k in rep_names])

    is_ercc = df.index.astype(str).str.startswith("ERCC-")
    keep = np.zeros(len(df), dtype=bool)
    keep[is_ercc] = True
    keep[np.argsort(mat.sum(axis=1))[::-1][:1000]] = True

    meta = pd.DataFrame(
        {
            "donor_id": rep_names,
            "arm": ["A" if r.startswith("A_") else "B" for r in rep_names],
        }
    )
    ans = check_answerability(meta, formula="~ arm", target_column="arm")
    if not ans["answerable"]:
        return EvalCaseResult(
            case_id="real_public_seqc_bulk_ercc",
            category="real_bulk_rnaseq",
            passed=False,
            detail=f"SEQC design rejected: {ans['refusal_codes']}",
        )

    res = run_bulk_de(
        mat[keep],
        [str(g) for g in df.index[keep].tolist()],
        meta,
        formula="~ arm",
        target_term="arm",
    )
    _ = canonical_json_bytes(res)
    _validate_de_rows_integrity(res["rows"])

    tot_map = dict(zip((str(g) for g in df.index), mat.sum(axis=1), strict=True))
    est: list[float] = []
    truth: list[float] = []
    for row in res["rows"]:
        fid = str(row["feature_id"])
        if (
            fid in ercc_truth.index
            and row["status"] == "estimated"
            and row["effect"] is not None
            and float(tot_map[fid]) >= 50.0
        ):
            est.append(-float(row["effect"]))
            truth.append(float(ercc_truth.loc[fid, "log2(Mix 1/Mix 2)"]))
    stat_res = spearmanr(est, truth)
    rho = float(stat_res.statistic)
    ok = (len(est) >= 35) and (rho >= 0.85) and (res["clinical_release_allowed"] is False)
    return EvalCaseResult(
        case_id="real_public_seqc_bulk_ercc",
        category="real_bulk_rnaseq",
        passed=ok,
        detail=f"n_ercc={len(est)}, spearman_rho={rho:.4f}, reps={len(rep_names)}",
    )


def _stream_batch_pseudobulk(
    path: Path, *, cell_type: str, prefix: str, min_cells: int = 30
) -> tuple[ChunkedExpressionStore, np.ndarray, list[str]]:
    store = ChunkedExpressionStore(path, layer="counts")
    obs = store.obs_frame
    mask = (obs["celltypes"].astype(str) == cell_type).to_numpy()
    vc = obs.loc[mask, "batch_id"].astype(str).value_counts()
    batches = sorted(str(b) for b, cnt in vc.items() if int(cnt) >= min_cells)
    pb = np.zeros((store.n_vars, len(batches)), dtype=np.float64)
    idx_map = {b: i for i, b in enumerate(batches)}
    off = 0
    for blk in store.iter_csr_blocks(block_rows=4096):
        m = mask[off : off + blk.shape[0]]
        if np.any(m):
            sub = blk[m]
            ds = obs.iloc[off : off + blk.shape[0]].loc[m, "batch_id"].astype(str).to_numpy()
            for d in np.unique(ds):
                d_str = str(d)
                if d_str in idx_map:
                    pb[:, idx_map[d_str]] += np.asarray(sub[ds == d].sum(axis=0)).ravel()
        off += blk.shape[0]
    return store, pb, [f"{prefix}_{b}" for b in batches]


def grade_real_public_scrna_e09_e10(inputs_dir: Path) -> EvalCaseResult:
    """Grade real public mouse embryo E9.5 vs E10.5 scRNA motor-neuron pseudobulk DE."""
    e09_path = inputs_dir / "e09_integrated.h5ad"
    e10_path = inputs_dir / "e10_integrated.h5ad"
    insp9 = inspect_expression_artifact(e09_path)
    insp10 = inspect_expression_artifact(e10_path)
    if (
        not insp9.count_1_verified
        or not insp10.count_1_verified
        or insp9.selected_layer != "counts"
        or insp10.selected_layer != "counts"
    ):
        return EvalCaseResult(
            case_id="real_public_scrna_e09_e10",
            category="real_scrna_seq",
            passed=False,
            detail=(
                f"COUNT-1 failed: e09=({insp9.selected_layer},{insp9.count_1_verified}), "
                f"e10=({insp10.selected_layer},{insp10.count_1_verified})"
            ),
        )

    s9, pb9, d9 = _stream_batch_pseudobulk(
        e09_path, cell_type="Neuroblast: Motor neuron", prefix="e09"
    )
    s10, pb10, d10 = _stream_batch_pseudobulk(
        e10_path, cell_type="Neuroblast: Motor neuron", prefix="e10"
    )
    pos9 = {g: i for i, g in enumerate(s9.var_names)}
    pos10 = {g: i for i, g in enumerate(s10.var_names)}
    common = sorted(set(pos9) & set(pos10))
    idx9 = [pos9[g] for g in common]
    idx10 = [pos10[g] for g in common]

    mat = np.hstack([pb9[idx9], pb10[idx10]])
    top = np.argsort(mat.sum(axis=1))[::-1][:1000]
    meta = pd.DataFrame(
        {
            "donor_id": d9 + d10,
            "stage": ["E9.5"] * len(d9) + ["E10.5"] * len(d10),
        }
    )
    ans = check_answerability(meta, formula="~ stage", target_column="stage")
    if not ans["answerable"]:
        return EvalCaseResult(
            case_id="real_public_scrna_e09_e10",
            category="real_scrna_seq",
            passed=False,
            detail=f"Stage design rejected: {ans['refusal_codes']}",
        )

    res = run_bulk_de(
        mat[top],
        [common[int(i)] for i in top],
        meta,
        formula="~ stage",
        target_term="stage",
    )
    _ = canonical_json_bytes(res)
    _validate_de_rows_integrity(res["rows"])
    n_est = sum(1 for r in res["rows"] if r["status"] == "estimated")
    n_sig = sum(1 for r in res["rows"] if r["q_value"] is not None and float(r["q_value"]) <= 0.05)
    ok = (n_est >= 900) and (n_sig >= 10) and (res["clinical_release_allowed"] is False)
    return EvalCaseResult(
        case_id="real_public_scrna_e09_e10",
        category="real_scrna_seq",
        passed=ok,
        detail=(
            f"batches={len(d9)}+{len(d10)}, common_genes={len(common)}, "
            f"est={n_est}, sig_q05={n_sig}"
        ),
    )
