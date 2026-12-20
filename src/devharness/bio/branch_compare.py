"""Deterministic cross-branch comparison engine for RNA-seq analytical outputs (G6)."""

from __future__ import annotations

import itertools
import math
import statistics
import warnings
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

import numpy as np
import pandas as pd
from numpy.typing import NDArray
from pydantic import Field, model_validator
from scipy import stats

from devharness.custody.canonical import (
    FrozenContract,
    NonemptyText,
    check_finite_json_value,
)
from devharness.custody.v2_scope import RETIRED as RETIRED_AUTHORITY

COMPARABLE_KERNEL_IDS: frozenset[str] = frozenset(
    {
        "bulk_de",
        "scrna_pseudobulk_dreamlet",
        "meta_analysis",
        "spatial_svg",
        "scrna_ccc",
        "scrna_propeller",
        "pathways_ulm",
    }
)

DEFAULT_TOP_K = 50
DEFAULT_FDR_THRESHOLD = 0.05
DEFAULT_ZERO_EFFECT_TOL = 1e-12

FEATURE_ID_COLUMN_CANDIDATES: tuple[str, ...] = (
    "feature_id",
    "gene_id",
    "gene_symbol",
    "gene",
    "symbol",
    "cluster",
    "domain",
    "source",
    "pathway_id",
    "feature",
    "id",
)
COMPOSITE_CCC_COLUMNS: tuple[str, ...] = ("sender", "receiver", "ligand", "receptor")
EFFECT_COLUMN_CANDIDATES: tuple[str, ...] = (
    "effect",
    "pooled_effect",
    "log2_fold_change",
    "log2foldchange",
    "log2fc",
    "logfc",
    "lfc",
    "clr_effect",
    "moran_i",
    "activity_score",
    "slope",
    "effect_size",
    "score",
    "estimate",
    "stat",
    "t_stat",
)
P_VALUE_COLUMN_CANDIDATES: tuple[str, ...] = ("p_value", "pvalue", "pval", "p")
Q_VALUE_COLUMN_CANDIDATES: tuple[str, ...] = ("q_value", "qvalue", "padj", "fdr", "adj_p_val")

_LOG_FC_EFFECT_COLS: frozenset[str] = frozenset(
    {
        "effect",
        "pooled_effect",
        "log2_fold_change",
        "log2foldchange",
        "log2fc",
        "logfc",
        "lfc",
    }
)

BranchStatus = Literal["active", "retired", "unknown"]
RunStatus = Literal["queued", "running", "completed", "failed", "cancelled"]
RunPurpose = Literal["exploratory", "confirmatory", "benchmark", "unknown"]
CalibrationStatus = Literal[
    "calibrated_L2",
    "uncalibrated_L1",
    "operator_acknowledged_L1",
    "unknown",
]
EvidenceTier = Literal["none", "L1", "L2", "L3"]
CriticVerdict = Literal["PASS", "VETO", "ABSTAIN", "not_reviewed"]
RankCriterion = Literal["q_value", "p_value", "abs_effect"]
RankByOption = Literal["auto", "q_value", "p_value", "abs_effect"]


class ResolvedTableColumns(FrozenContract):
    """Canonical column mapping resolved from a kernel or harvested result table."""

    feature_id_column: NonemptyText
    is_composite_ccc: bool
    effect_column: NonemptyText
    p_value_column: str | None = None
    q_value_column: str | None = None
    status_column: str | None = None


class BranchRunCandidate(FrozenContract):
    """Run metadata record evaluated by deterministic cross-branch run selection."""

    branch_id: NonemptyText
    run_id: NonemptyText
    branch_status: BranchStatus = "active"
    kernel_id: NonemptyText
    run_status: RunStatus
    purpose: RunPurpose = "unknown"
    table_id: str | None = None
    table_sha256: str | None = None
    created_at: str = ""
    event_seq: int | None = None
    calibration_status: CalibrationStatus = "unknown"
    evidence_tier: EvidenceTier = "none"
    biological_unit_count: int | None = None
    observation_count: int | None = None
    measurement_class: str | None = None
    model: str | None = None
    count_1_verified: bool | None = None


class ProbeSummary(FrozenContract):
    """Aggregated falsification-probe and critic-hold status for one branch run."""

    status: Literal["passed", "failed", "inconclusive", "not_run"] = "not_run"
    critic_verdict: CriticVerdict = "not_reviewed"
    n_probes_run: int = Field(default=0, ge=0)
    n_passed: int = Field(default=0, ge=0)
    n_failed: int = Field(default=0, ge=0)
    n_inconclusive: int = Field(default=0, ge=0)
    passed_probes: tuple[str, ...] = ()
    failed_probes: tuple[str, ...] = ()
    inconclusive_probes: tuple[str, ...] = ()
    holds: tuple[str, ...] = ()


@dataclass(frozen=True)
class BranchComparisonInput:
    """In-memory branch table and custody metadata supplied to compare_branches()."""

    branch_id: str
    run_id: str
    table: pd.DataFrame
    branch_status: BranchStatus = "active"
    kernel_id: str = "unknown"
    purpose: RunPurpose = "unknown"
    table_id: str | None = None
    table_sha256: str | None = None
    calibration_status: CalibrationStatus = "unknown"
    evidence_tier: EvidenceTier = "none"
    biological_unit_count: int | None = None
    observation_count: int | None = None
    measurement_class: str | None = None
    model: str | None = None
    count_1_verified: bool | None = None
    probes: ProbeSummary | Mapping[str, Mapping[str, Any]] | None = None
    critic_verdict: CriticVerdict = "not_reviewed"
    critic_holds: tuple[str, ...] = ()
    feature_id_column: str | None = None
    effect_column: str | None = None
    p_value_column: str | None = None
    q_value_column: str | None = None

    def __post_init__(self) -> None:
        if not self.branch_id.strip():
            raise ValueError("branch_id must be non-empty")
        if not self.run_id.strip():
            raise ValueError("run_id must be non-empty")
        if not self.kernel_id.strip():
            raise ValueError("kernel_id must be non-empty")


class BranchSummary(FrozenContract):
    """Per-branch schema, effect distribution, and probe rollup."""

    slot: NonemptyText
    label: NonemptyText
    branch_id: NonemptyText
    run_id: NonemptyText
    branch_status: BranchStatus
    kernel_id: NonemptyText
    purpose: RunPurpose
    table_id: str | None = None
    table_sha256: str | None = None
    resolved_columns: ResolvedTableColumns
    measurement_class: str | None = None
    model: str | None = None
    count_1_verified: bool | None = None
    calibration_status: CalibrationStatus = "unknown"
    evidence_tier: EvidenceTier = "none"
    biological_unit_count: int | None = None
    observation_count: int | None = None
    n_rows_total: int = Field(ge=0)
    n_tested: int = Field(ge=0)
    n_estimated: int = Field(ge=0)
    n_filtered: int = Field(ge=0)
    n_failed: int = Field(ge=0)
    n_significant: int | None = None
    effect_median: float | None = None
    effect_iqr: float | None = None
    probes: ProbeSummary
    warnings: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _validate_finite(self) -> BranchSummary:
        check_finite_json_value(self.model_dump(mode="json"))
        return self


class PairwiseBranchComparison(FrozenContract):
    """Symmetric quantitative concordance metrics for one branch pair (A, B)."""

    pair_id: NonemptyText
    slot_a: NonemptyText
    slot_b: NonemptyText
    label_a: NonemptyText
    label_b: NonemptyText
    branch_a: NonemptyText
    run_a: NonemptyText
    branch_b: NonemptyText
    run_b: NonemptyText
    comparable: bool
    n_features_a: int = Field(ge=0)
    n_features_b: int = Field(ge=0)
    n_shared: int = Field(ge=0)
    universe_jaccard: float | None = None
    pearson_r: float | None = None
    pearson_p_value: float | None = None
    spearman_rho: float | None = None
    spearman_p_value: float | None = None
    n_sign_evaluated: int = Field(ge=0)
    n_sign_concordant: int = Field(ge=0)
    n_zero_or_near_zero_excluded: int = Field(ge=0)
    sign_concordance: float | None = None
    requested_top_k: int = Field(ge=1)
    effective_top_k: int = Field(ge=0)
    rank_criterion: RankCriterion
    top_k_overlap: int = Field(ge=0)
    top_k_jaccard: float | None = None
    fdr_hit_count_a: int | None = None
    fdr_hit_count_b: int | None = None
    fdr_hit_overlap: int | None = None
    fdr_hit_jaccard: float | None = None
    hit_sign_concordance: float | None = None
    diagnostics: tuple[str, ...] = ()

    @model_validator(mode="after")
    def _validate_finite(self) -> PairwiseBranchComparison:
        check_finite_json_value(self.model_dump(mode="json"))
        return self


class BranchComparisonSummary(FrozenContract):
    """Strict finite-JSON cross-branch comparison summary across B >= 2 branches."""

    schema_version: Literal["devharness.branch-compare/1"] = "devharness.branch-compare/1"
    n_branches: int = Field(ge=2)
    requested_top_k: int = Field(ge=1)
    rank_by: RankByOption
    fdr_threshold: float = Field(gt=0.0, le=1.0)
    zero_effect_tol: float = Field(ge=0.0)
    common_all_features_count: int = Field(ge=0)
    union_all_features_count: int = Field(ge=0)
    global_sign_evaluated_count: int = Field(ge=0)
    global_all_sign_concordant_count: int = Field(ge=0)
    global_all_sign_concordance: float | None = None
    min_pairwise_pearson_r: float | None = None
    median_pairwise_pearson_r: float | None = None
    min_pairwise_spearman_rho: float | None = None
    median_pairwise_spearman_rho: float | None = None
    min_pairwise_sign_concordance: float | None = None
    min_pairwise_top_k_jaccard: float | None = None
    branches: tuple[BranchSummary, ...]
    pairwise: tuple[PairwiseBranchComparison, ...]
    matrices: dict[str, dict[str, dict[str, float | int | None]]]
    branch_column_map: dict[str, dict[str, str]]
    warnings: tuple[str, ...] = ()
    clinical_release_allowed: Literal[False] = False

    @model_validator(mode="after")
    def _validate_finite(self) -> BranchComparisonSummary:
        check_finite_json_value(self.model_dump(mode="json"))
        return self


@dataclass(frozen=True)
class BranchComparisonResult:
    """Combined finite summary and canonical Parquet-compatible comparison tables."""

    summary: BranchComparisonSummary
    feature_table: pd.DataFrame
    pairwise_table: pd.DataFrame

    def to_json_dict(self) -> dict[str, Any]:
        """Return a strict finite-JSON dictionary representation of the summary."""
        payload = self.summary.model_dump(mode="json")
        check_finite_json_value(payload)
        return payload


@dataclass(frozen=True)
class _EstimatedFeature:
    effect: float
    p_value: float | None
    q_value: float | None


@dataclass(frozen=True)
class _ParsedBranch:
    summary: BranchSummary
    features: dict[str, _EstimatedFeature]


def _build_column_lookup(df: pd.DataFrame) -> tuple[dict[str, str], set[str]]:
    exact: set[str] = set()
    lower_map: dict[str, str] = {}
    for col in df.columns:
        col_str = str(col)
        exact.add(col_str)
        lower_map.setdefault(col_str.casefold(), col_str)
    return lower_map, exact


def _resolve_requested_or_candidate(
    lower_map: dict[str, str],
    exact: set[str],
    *,
    explicit: str | None,
    candidates: tuple[str, ...],
    label: str,
    required: bool,
    disallow: set[str] | None = None,
) -> str | None:
    if explicit is not None:
        if explicit in exact:
            return explicit
        match = lower_map.get(explicit.casefold())
        if match is None:
            raise ValueError(f"Requested {label} column {explicit!r} not found in table")
        return match
    blocked = disallow or set()
    for cand in candidates:
        match = lower_map.get(cand)
        if match is not None and match not in blocked:
            return match
    if required:
        raise ValueError(f"Could not resolve {label} column from table columns: {sorted(exact)}")
    return None


def resolve_result_table_columns(
    df: pd.DataFrame,
    *,
    feature_id_column: str | None = None,
    effect_column: str | None = None,
    p_value_column: str | None = None,
    q_value_column: str | None = None,
) -> ResolvedTableColumns:
    """Resolve feature ID, effect, p-value, q-value, and status columns case-insensitively."""
    lower_map, exact = _build_column_lookup(df)

    is_composite_ccc = False
    if feature_id_column is not None:
        resolved_feat = _resolve_requested_or_candidate(
            lower_map,
            exact,
            explicit=feature_id_column,
            candidates=(),
            label="feature_id",
            required=True,
        )
        assert resolved_feat is not None
        blocked = {resolved_feat}
    else:
        resolved_feat = _resolve_requested_or_candidate(
            lower_map,
            exact,
            explicit=None,
            candidates=FEATURE_ID_COLUMN_CANDIDATES,
            label="feature_id",
            required=False,
        )
        if resolved_feat is not None:
            blocked = {resolved_feat}
        elif all(col in lower_map for col in COMPOSITE_CCC_COLUMNS):
            is_composite_ccc = True
            resolved_feat = "->".join(
                [
                    lower_map["sender"],
                    f"{lower_map['receiver']}:{lower_map['ligand']}|{lower_map['receptor']}",
                ]
            )
            blocked = {lower_map[col] for col in COMPOSITE_CCC_COLUMNS}
        else:
            raise ValueError(
                f"Could not resolve feature_id or composite CCC columns in {sorted(exact)}"
            )

    resolved_eff = _resolve_requested_or_candidate(
        lower_map,
        exact,
        explicit=effect_column,
        candidates=EFFECT_COLUMN_CANDIDATES,
        label="effect",
        required=True,
        disallow=blocked,
    )
    assert resolved_eff is not None
    blocked.add(resolved_eff)

    resolved_p = _resolve_requested_or_candidate(
        lower_map,
        exact,
        explicit=p_value_column,
        candidates=P_VALUE_COLUMN_CANDIDATES,
        label="p_value",
        required=False,
        disallow=blocked,
    )
    resolved_q = _resolve_requested_or_candidate(
        lower_map,
        exact,
        explicit=q_value_column,
        candidates=Q_VALUE_COLUMN_CANDIDATES,
        label="q_value",
        required=False,
        disallow=blocked,
    )
    resolved_status = lower_map.get("status")
    return ResolvedTableColumns(
        feature_id_column=resolved_feat,
        is_composite_ccc=is_composite_ccc,
        effect_column=resolved_eff,
        p_value_column=resolved_p,
        q_value_column=resolved_q,
        status_column=resolved_status,
    )


def summarize_branch_probes(
    probes: Mapping[str, Mapping[str, Any]] | None,
    *,
    critic_verdict: CriticVerdict = "not_reviewed",
    critic_holds: Sequence[str] = (),
) -> ProbeSummary:
    """Summarize falsification probe results and critic holds without leaking PII."""
    passed: list[str] = []
    failed: list[str] = []
    inconclusive: list[str] = []
    holds_list: list[str] = [str(h) for h in critic_holds if str(h).strip()]

    if probes:
        for key in sorted(probes.keys()):
            payload = probes[key]
            p_name = str(payload.get("probe") or key)
            p_status = str(payload.get("status", "inconclusive")).strip().casefold()
            raw_holds = payload.get("holds") or ()
            for hold in raw_holds:
                hold_str = str(hold).strip()
                if hold_str:
                    holds_list.append(hold_str)
            if p_status == "passed":
                passed.append(p_name)
            elif p_status == "failed":
                failed.append(p_name)
            else:
                inconclusive.append(p_name)

    dedup_holds = tuple(dict.fromkeys(holds_list))
    n_run = len(passed) + len(failed) + len(inconclusive)
    if n_run == 0:
        status: Literal["passed", "failed", "inconclusive", "not_run"] = "not_run"
    elif failed or dedup_holds:
        status = "failed"
    elif inconclusive:
        status = "inconclusive"
    else:
        status = "passed"

    return ProbeSummary(
        status=status,
        critic_verdict=critic_verdict,
        n_probes_run=n_run,
        n_passed=len(passed),
        n_failed=len(failed),
        n_inconclusive=len(inconclusive),
        passed_probes=tuple(passed),
        failed_probes=tuple(failed),
        inconclusive_probes=tuple(inconclusive),
        holds=dedup_holds,
    )


def _run_sort_key(cand: BranchRunCandidate) -> tuple[int, str, str]:
    seq = cand.event_seq if cand.event_seq is not None else -1
    return (seq, cand.created_at, cand.run_id)


def _validate_unique_nonempty_ids(values: Sequence[str], kind: str) -> list[str]:
    cleaned: list[str] = []
    for val in values:
        stripped = val.strip()
        if not stripped:
            raise ValueError(f"{kind} must not contain empty strings")
        cleaned.append(stripped)
    unique = list(dict.fromkeys(cleaned))
    if len(unique) < 2:
        raise ValueError(f"{kind} requires at least 2 unique IDs")
    return unique


def _select_by_run_ids(
    candidates: Sequence[BranchRunCandidate],
    run_ids: Sequence[str],
    *,
    kernel_id: str | None,
) -> list[BranchRunCandidate]:
    unique_runs = _validate_unique_nonempty_ids(run_ids, "run_ids")
    by_id: dict[str, BranchRunCandidate] = {}
    for cand in candidates:
        if cand.run_id in by_id:
            raise ValueError(f"Duplicate candidate run_id: {cand.run_id}")
        by_id[cand.run_id] = cand

    selected: list[BranchRunCandidate] = []
    for rid in unique_runs:
        if rid not in by_id:
            raise KeyError(f"Unknown run_id: {rid}")
        cand = by_id[rid]
        if cand.run_status != "completed":
            raise ValueError(f"Run {rid!r} has status {cand.run_status!r}; expected 'completed'")
        if cand.table_id is None:
            raise ValueError(f"Run {rid!r} has no output table_id")
        if kernel_id is not None and cand.kernel_id != kernel_id:
            raise ValueError(f"Run {rid!r} uses kernel {cand.kernel_id!r}, expected {kernel_id!r}")
        selected.append(cand)
    return selected


def select_comparable_branch_runs(
    candidates: Sequence[BranchRunCandidate],
    *,
    compare_branch_ids: Sequence[str] | None = None,
    run_ids: Sequence[str] | None = None,
    kernel_id: str | None = None,
) -> list[BranchRunCandidate]:
    """Deterministically select completed runs with output tables across branches or run IDs."""
    if (run_ids is None) == (compare_branch_ids is None):
        raise ValueError("Provide exactly one of run_ids or compare_branch_ids")
    for candidate in candidates:
        if (
            candidate.run_id in (run_ids or ()) or candidate.branch_id in (compare_branch_ids or ())
        ) and (
            candidate.calibration_status == "calibrated_L2"
            or candidate.evidence_tier not in ("none", "L1")
        ):
            raise ValueError(RETIRED_AUTHORITY)
    if run_ids is not None:
        return _select_by_run_ids(candidates, run_ids, kernel_id=kernel_id)

    assert compare_branch_ids is not None
    unique_branches = _validate_unique_nonempty_ids(compare_branch_ids, "compare_branch_ids")
    allowed_kernels = {kernel_id} if kernel_id is not None else COMPARABLE_KERNEL_IDS

    latest_per_branch: dict[str, BranchRunCandidate] = {}
    latest_by_kernel: dict[str, dict[str, BranchRunCandidate]] = {}

    for bid in unique_branches:
        own_runs = [
            c
            for c in candidates
            if c.branch_id == bid
            and c.run_status == "completed"
            and c.table_id is not None
            and c.kernel_id in allowed_kernels
        ]
        if not own_runs:
            raise ValueError(f"Branch {bid!r} has no qualifying completed comparable run")
        by_k: dict[str, BranchRunCandidate] = {}
        for run in own_runs:
            prev = by_k.get(run.kernel_id)
            if prev is None or _run_sort_key(run) > _run_sort_key(prev):
                by_k[run.kernel_id] = run
        latest_by_kernel[bid] = by_k
        latest_per_branch[bid] = max(own_runs, key=_run_sort_key)

    if kernel_id is None:
        latest_kernels = {latest_per_branch[bid].kernel_id for bid in unique_branches}
        if len(latest_kernels) > 1:
            shared_kernels = set.intersection(
                *(set(latest_by_kernel[bid].keys()) for bid in unique_branches)
            )
            if shared_kernels:
                best_kernel = max(
                    shared_kernels,
                    key=lambda k: (
                        max(_run_sort_key(latest_by_kernel[bid][k]) for bid in unique_branches),
                        k,
                    ),
                )
                return [latest_by_kernel[bid][best_kernel] for bid in unique_branches]

    return [latest_per_branch[bid] for bid in unique_branches]


def _extract_feature_ids(df: pd.DataFrame, resolved: ResolvedTableColumns) -> list[str]:
    if resolved.is_composite_ccc:
        lower_map, _ = _build_column_lookup(df)
        s_col = lower_map["sender"]
        r_col = lower_map["receiver"]
        l_col = lower_map["ligand"]
        rec_col = lower_map["receptor"]
        out: list[str] = []
        for s_val, r_val, l_val, rec_val in zip(
            df[s_col], df[r_col], df[l_col], df[rec_col], strict=True
        ):
            parts = [s_val, r_val, l_val, rec_val]
            if any(pd.isna(v) or not str(v).strip() for v in parts):
                raise ValueError(
                    "Composite CCC identifier columns cannot contain missing/empty values"
                )
            out.append(
                f"{str(s_val).strip()}->{str(r_val).strip()}:"
                f"{str(l_val).strip()}|{str(rec_val).strip()}"
            )
        return out

    col = resolved.feature_id_column
    out = []
    for val in df[col]:
        if pd.isna(val) or not str(val).strip():
            raise ValueError(
                f"Feature identifier column {col!r} cannot contain missing/empty values"
            )
        out.append(str(val).strip())
    return out


def _to_float_array(series: pd.Series, col_name: str) -> NDArray[np.float64]:
    if pd.api.types.is_bool_dtype(series):
        raise ValueError(f"Numeric column {col_name!r} cannot have boolean dtype")
    if series.dtype == object and any(isinstance(v, bool) for v in series.tolist()):
        raise ValueError(f"Numeric column {col_name!r} cannot contain boolean values")
    arr: NDArray[np.float64] = np.asarray(pd.to_numeric(series, errors="raise"), dtype=np.float64)
    if np.isinf(arr).any():
        raise ValueError(f"Non-finite (+/-Inf) values detected in column {col_name!r}")
    return arr


def _validate_probability_bounds(
    *,
    p_val: float | None,
    q_val: float | None,
    feature_id: str,
) -> None:
    if p_val is not None and not (0.0 <= p_val <= 1.0):
        raise ValueError(f"p_value out of [0, 1] for feature {feature_id!r}: {p_val}")
    if q_val is not None and not (0.0 <= q_val <= 1.0):
        raise ValueError(f"q_value out of [0, 1] for feature {feature_id!r}: {q_val}")
    if p_val is not None and q_val is not None and p_val > q_val + 1e-12:
        raise ValueError(
            f"Multiplicity invariant 0 <= p <= q <= 1 violated for {feature_id!r}: "
            f"p={p_val}, q={q_val}"
        )


def _parse_branch_input(
    inp: BranchComparisonInput,
    *,
    slot: str,
    label: str,
    fdr_threshold: float,
) -> _ParsedBranch:
    df = inp.table
    resolved = resolve_result_table_columns(
        df,
        feature_id_column=inp.feature_id_column,
        effect_column=inp.effect_column,
        p_value_column=inp.p_value_column,
        q_value_column=inp.q_value_column,
    )
    fids = _extract_feature_ids(df, resolved)
    seen: set[str] = set()
    for fid in fids:
        if fid in seen:
            raise ValueError(f"Duplicate feature_id {fid!r} in branch {label!r}")
        seen.add(fid)

    eff_arr = _to_float_array(df[resolved.effect_column], resolved.effect_column)
    p_arr = (
        _to_float_array(df[resolved.p_value_column], resolved.p_value_column)
        if resolved.p_value_column is not None
        else None
    )
    q_arr = (
        _to_float_array(df[resolved.q_value_column], resolved.q_value_column)
        if resolved.q_value_column is not None
        else None
    )

    statuses = (
        [str(s).strip().casefold() for s in df[resolved.status_column].tolist()]
        if resolved.status_column is not None
        else ["estimated"] * len(df)
    )

    features: dict[str, _EstimatedFeature] = {}
    n_filtered = 0
    n_failed = 0
    est_effects: list[float] = []
    q_vals_present = 0
    n_sig = 0
    missing_any_q = resolved.q_value_column is None

    for idx, fid in enumerate(fids):
        st = statuses[idx]
        if st == "filtered":
            n_filtered += 1
            continue
        if st == "failed":
            n_failed += 1
            continue
        eff = float(eff_arr[idx])
        if not math.isfinite(eff):
            raise ValueError(f"Non-finite effect value for estimated feature {fid!r}")
        p_val = None if p_arr is None or math.isnan(float(p_arr[idx])) else float(p_arr[idx])
        q_val = None if q_arr is None or math.isnan(float(q_arr[idx])) else float(q_arr[idx])
        if q_val is None:
            missing_any_q = True
        else:
            q_vals_present += 1
            if q_val <= fdr_threshold:
                n_sig += 1
        _validate_probability_bounds(p_val=p_val, q_val=q_val, feature_id=fid)
        features[fid] = _EstimatedFeature(effect=eff, p_value=p_val, q_value=q_val)
        est_effects.append(eff)

    probes = (
        inp.probes
        if isinstance(inp.probes, ProbeSummary)
        else summarize_branch_probes(
            inp.probes, critic_verdict=inp.critic_verdict, critic_holds=inp.critic_holds
        )
    )

    n_rows_total = len(df)
    n_estimated = len(features)
    n_tested = n_rows_total - n_filtered
    n_significant: int | None
    if resolved.q_value_column is None or (n_estimated > 0 and q_vals_present == 0):
        n_significant = None
    else:
        n_significant = n_sig

    if est_effects:
        eff_vec = np.asarray(est_effects, dtype=float)
        effect_median: float | None = float(np.median(eff_vec))
        effect_iqr: float | None = float(
            np.percentile(eff_vec, 75.0) - np.percentile(eff_vec, 25.0)
        )
    else:
        effect_median = None
        effect_iqr = None

    branch_warnings: list[str] = []
    if n_estimated == 0:
        branch_warnings.append("no_estimated_features")
    if missing_any_q:
        branch_warnings.append("missing_q_value")
    if probes.status == "not_run":
        branch_warnings.append("probes_not_run")
    if inp.branch_status == "retired":
        branch_warnings.append("retired_branch")

    summary = BranchSummary(
        slot=slot,
        label=label,
        branch_id=inp.branch_id,
        run_id=inp.run_id,
        branch_status=inp.branch_status,
        kernel_id=inp.kernel_id,
        purpose=inp.purpose,
        table_id=inp.table_id,
        table_sha256=inp.table_sha256,
        resolved_columns=resolved,
        measurement_class=inp.measurement_class,
        model=inp.model,
        count_1_verified=inp.count_1_verified,
        calibration_status=inp.calibration_status,
        evidence_tier=inp.evidence_tier,
        biological_unit_count=inp.biological_unit_count,
        observation_count=inp.observation_count,
        n_rows_total=n_rows_total,
        n_tested=n_tested,
        n_estimated=n_estimated,
        n_filtered=n_filtered,
        n_failed=n_failed,
        n_significant=n_significant,
        effect_median=effect_median,
        effect_iqr=effect_iqr,
        probes=probes,
        warnings=tuple(branch_warnings),
    )
    return _ParsedBranch(summary=summary, features=features)


def _is_constant_vector(vec: NDArray[np.float64]) -> bool:
    if vec.size < 2 or np.unique(vec).size <= 1:
        return True
    scale = max(1.0, float(np.max(np.abs(vec))))
    return float(np.ptp(vec)) <= 1e-15 * scale


def _bounded_stat(val: Any, lo: float, hi: float) -> float | None:
    try:
        fval = float(val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(fval):
        return None
    return max(lo, min(hi, fval))


def _compute_correlations(
    e_a: NDArray[np.float64],
    e_b: NDArray[np.float64],
    diagnostics: list[str],
) -> tuple[float | None, float | None, float | None, float | None]:
    n_shared = int(e_a.size)
    if n_shared < 2:
        return None, None, None, None
    const_a = _is_constant_vector(e_a)
    const_b = _is_constant_vector(e_b)
    if const_a:
        diagnostics.append("constant_effect_vector_a")
    if const_b:
        diagnostics.append("constant_effect_vector_b")
    if const_a or const_b:
        return None, None, None, None

    with warnings.catch_warnings():
        warnings.simplefilter("ignore")
        pr_res = stats.pearsonr(e_a, e_b)
        sp_res = stats.spearmanr(e_a, e_b)

    r_val = _bounded_stat(pr_res.statistic, -1.0, 1.0)
    rho_val = _bounded_stat(sp_res.statistic, -1.0, 1.0)
    if n_shared == 2:
        diagnostics.append("small_shared_universe_p_unavailable")
        return r_val, None, rho_val, None

    p_pearson = _bounded_stat(pr_res.pvalue, 0.0, 1.0)
    p_spearman = _bounded_stat(sp_res.pvalue, 0.0, 1.0)
    if r_val is None or rho_val is None:
        diagnostics.append("nonfinite_correlation_coerced")
    return r_val, p_pearson, rho_val, p_spearman


def _compute_sign_metrics(
    e_a: NDArray[np.float64],
    e_b: NDArray[np.float64],
    zero_effect_tol: float,
) -> tuple[int, int, int, float | None]:
    if e_a.size == 0:
        return 0, 0, 0, None
    nonzero = (np.abs(e_a) > zero_effect_tol) & (np.abs(e_b) > zero_effect_tol)
    n_eval = int(np.sum(nonzero))
    n_excluded = int(e_a.size) - n_eval
    if n_eval == 0:
        return 0, 0, n_excluded, None
    n_conc = int(np.sum((e_a[nonzero] * e_b[nonzero]) > 0.0))
    return n_eval, n_conc, n_excluded, n_conc / n_eval


def _rank_key(
    feat: _EstimatedFeature,
    fid: str,
    criterion: RankCriterion,
) -> tuple[Any, ...]:
    if criterion == "q_value":
        assert feat.q_value is not None
        p_or_1 = feat.p_value if feat.p_value is not None else 1.0
        return (feat.q_value, p_or_1, -abs(feat.effect), fid)
    if criterion == "p_value":
        assert feat.p_value is not None
        return (feat.p_value, -abs(feat.effect), fid)
    return (-abs(feat.effect), fid)


def _resolve_rank_criterion(
    branches: Sequence[_ParsedBranch],
    feature_ids: Sequence[str],
    rank_by: RankByOption,
) -> tuple[RankCriterion, str | None]:
    if not feature_ids:
        if rank_by in ("q_value", "p_value"):
            return "abs_effect", None
        return ("abs_effect" if rank_by == "auto" else rank_by), None

    has_q = all(b.features[fid].q_value is not None for b in branches for fid in feature_ids)
    has_p = all(b.features[fid].p_value is not None for b in branches for fid in feature_ids)

    if rank_by == "q_value":
        return ("q_value", None) if has_q else ("abs_effect", "rank_fallback_to_abs_effect")
    if rank_by == "p_value":
        return ("p_value", None) if has_p else ("abs_effect", "rank_fallback_to_abs_effect")
    if rank_by == "abs_effect":
        return "abs_effect", None
    if has_q:
        return "q_value", None
    if has_p:
        return "p_value", "rank_fallback_to_p_value"
    return "abs_effect", "rank_fallback_to_abs_effect"


def _compute_fdr_overlap_metrics(
    branch_a: _ParsedBranch,
    branch_b: _ParsedBranch,
    shared_ids: Sequence[str],
    *,
    fdr_threshold: float,
    zero_effect_tol: float,
) -> tuple[int | None, int | None, int | None, float | None, float | None]:
    if not shared_ids:
        return None, None, None, None, None
    has_q = all(
        branch_a.features[g].q_value is not None and branch_b.features[g].q_value is not None
        for g in shared_ids
    )
    if not has_q:
        return None, None, None, None, None

    hits_a = {
        g
        for g in shared_ids
        if (q := branch_a.features[g].q_value) is not None and q <= fdr_threshold
    }
    hits_b = {
        g
        for g in shared_ids
        if (q := branch_b.features[g].q_value) is not None and q <= fdr_threshold
    }
    overlap = len(hits_a & hits_b)
    hit_union = sorted(hits_a | hits_b)
    if not hit_union:
        return len(hits_a), len(hits_b), overlap, None, None

    jaccard = overlap / len(hit_union)
    ea = np.array([branch_a.features[g].effect for g in hit_union], dtype=float)
    eb = np.array([branch_b.features[g].effect for g in hit_union], dtype=float)
    _, _, _, hit_sc = _compute_sign_metrics(ea, eb, zero_effect_tol)
    return len(hits_a), len(hits_b), overlap, jaccard, hit_sc


def _compare_pair(
    branch_a: _ParsedBranch,
    branch_b: _ParsedBranch,
    *,
    top_k: int,
    rank_by: RankByOption,
    fdr_threshold: float,
    zero_effect_tol: float,
) -> PairwiseBranchComparison:
    sa, sb = branch_a.summary, branch_b.summary
    keys_a = set(branch_a.features)
    keys_b = set(branch_b.features)
    shared_ids = sorted(keys_a & keys_b)
    n_shared = len(shared_ids)
    union_size = len(keys_a | keys_b)
    universe_jaccard = (n_shared / union_size) if union_size > 0 else None

    diagnostics: list[str] = []
    criterion, rank_diag = _resolve_rank_criterion((branch_a, branch_b), shared_ids, rank_by)
    if rank_diag is not None:
        diagnostics.append(rank_diag)

    if n_shared == 0:
        diagnostics.append("disjoint_feature_universes")
        return PairwiseBranchComparison(
            pair_id=f"{sa.slot}_vs_{sb.slot}",
            slot_a=sa.slot,
            slot_b=sb.slot,
            label_a=sa.label,
            label_b=sb.label,
            branch_a=sa.branch_id,
            run_a=sa.run_id,
            branch_b=sb.branch_id,
            run_b=sb.run_id,
            comparable=False,
            n_features_a=len(keys_a),
            n_features_b=len(keys_b),
            n_shared=0,
            universe_jaccard=universe_jaccard,
            n_sign_evaluated=0,
            n_sign_concordant=0,
            n_zero_or_near_zero_excluded=0,
            requested_top_k=top_k,
            effective_top_k=0,
            rank_criterion=criterion,
            top_k_overlap=0,
            diagnostics=tuple(dict.fromkeys(diagnostics)),
        )

    e_a = np.array([branch_a.features[g].effect for g in shared_ids], dtype=float)
    e_b = np.array([branch_b.features[g].effect for g in shared_ids], dtype=float)
    n_eval, n_conc, n_excl, sign_conc = _compute_sign_metrics(e_a, e_b, zero_effect_tol)
    if n_eval == 0:
        diagnostics.append("no_nonzero_shared_effects")
    elif n_eval < 5:
        diagnostics.append("small_sign_concordance_denominator")

    if n_shared == 1:
        diagnostics.append("insufficient_shared_features_for_correlation")
        return PairwiseBranchComparison(
            pair_id=f"{sa.slot}_vs_{sb.slot}",
            slot_a=sa.slot,
            slot_b=sb.slot,
            label_a=sa.label,
            label_b=sb.label,
            branch_a=sa.branch_id,
            run_a=sa.run_id,
            branch_b=sb.branch_id,
            run_b=sb.run_id,
            comparable=False,
            n_features_a=len(keys_a),
            n_features_b=len(keys_b),
            n_shared=1,
            universe_jaccard=universe_jaccard,
            n_sign_evaluated=n_eval,
            n_sign_concordant=n_conc,
            n_zero_or_near_zero_excluded=n_excl,
            sign_concordance=sign_conc,
            requested_top_k=top_k,
            effective_top_k=0,
            rank_criterion=criterion,
            top_k_overlap=0,
            diagnostics=tuple(dict.fromkeys(diagnostics)),
        )

    pearson_r, pearson_p, spearman_rho, spearman_p = _compute_correlations(e_a, e_b, diagnostics)
    if top_k < n_shared:
        effective_top_k = top_k
    else:
        effective_top_k = max(1, n_shared // 2)
        diagnostics.append("top_k_capped_for_non_degenerate_jaccard")

    top_a = set(
        sorted(shared_ids, key=lambda g: _rank_key(branch_a.features[g], g, criterion))[
            :effective_top_k
        ]
    )
    top_b = set(
        sorted(shared_ids, key=lambda g: _rank_key(branch_b.features[g], g, criterion))[
            :effective_top_k
        ]
    )
    top_k_overlap = len(top_a & top_b)
    top_k_jaccard = top_k_overlap / len(top_a | top_b)

    fdr_a, fdr_b, fdr_overlap, fdr_jaccard, hit_sc = _compute_fdr_overlap_metrics(
        branch_a,
        branch_b,
        shared_ids,
        fdr_threshold=fdr_threshold,
        zero_effect_tol=zero_effect_tol,
    )

    return PairwiseBranchComparison(
        pair_id=f"{sa.slot}_vs_{sb.slot}",
        slot_a=sa.slot,
        slot_b=sb.slot,
        label_a=sa.label,
        label_b=sb.label,
        branch_a=sa.branch_id,
        run_a=sa.run_id,
        branch_b=sb.branch_id,
        run_b=sb.run_id,
        comparable=True,
        n_features_a=len(keys_a),
        n_features_b=len(keys_b),
        n_shared=n_shared,
        universe_jaccard=universe_jaccard,
        pearson_r=pearson_r,
        pearson_p_value=pearson_p,
        spearman_rho=spearman_rho,
        spearman_p_value=spearman_p,
        n_sign_evaluated=n_eval,
        n_sign_concordant=n_conc,
        n_zero_or_near_zero_excluded=n_excl,
        sign_concordance=sign_conc,
        requested_top_k=top_k,
        effective_top_k=effective_top_k,
        rank_criterion=criterion,
        top_k_overlap=top_k_overlap,
        top_k_jaccard=top_k_jaccard,
        fdr_hit_count_a=fdr_a,
        fdr_hit_count_b=fdr_b,
        fdr_hit_overlap=fdr_overlap,
        fdr_hit_jaccard=fdr_jaccard,
        hit_sign_concordance=hit_sc,
        diagnostics=tuple(dict.fromkeys(diagnostics)),
    )


def _effect_scale_family(summary: BranchSummary) -> str:
    col = summary.resolved_columns.effect_column.casefold()
    if summary.kernel_id == "spatial_svg" or col == "moran_i":
        return "moran_i"
    if summary.kernel_id == "pathways_ulm" or col in ("activity_score", "slope"):
        return "pathway_activity"
    if summary.kernel_id == "spatial_domains_deconv" or col == "clr_effect":
        return "clr_proportion"
    if summary.kernel_id == "scrna_propeller":
        return "proportion_shift"
    if col in _LOG_FC_EFFECT_COLS:
        return "log_fold_change"
    return col


def _build_matrices(
    parsed: Sequence[_ParsedBranch],
    pairwise: Sequence[PairwiseBranchComparison],
    zero_effect_tol: float,
) -> dict[str, dict[str, dict[str, float | int | None]]]:
    metric_names = (
        "n_shared",
        "pearson_r",
        "spearman_rho",
        "sign_concordance",
        "top_k_jaccard",
    )
    slots = [b.summary.slot for b in parsed]
    matrices: dict[str, dict[str, dict[str, float | int | None]]] = {
        m: {s: {} for s in slots} for m in metric_names
    }
    for b in parsed:
        s = b.summary.slot
        effs = np.array([f.effect for f in b.features.values()], dtype=float)
        non_const = len(b.features) >= 2 and not _is_constant_vector(effs)
        has_nonzero = any(abs(f.effect) > zero_effect_tol for f in b.features.values())
        matrices["n_shared"][s][s] = len(b.features)
        matrices["pearson_r"][s][s] = 1.0 if non_const else None
        matrices["spearman_rho"][s][s] = 1.0 if non_const else None
        matrices["sign_concordance"][s][s] = 1.0 if has_nonzero else None
        matrices["top_k_jaccard"][s][s] = 1.0 if len(b.features) >= 2 else None

    for pair in pairwise:
        sa, sb = pair.slot_a, pair.slot_b
        values: dict[str, float | int | None] = {
            "n_shared": pair.n_shared,
            "pearson_r": pair.pearson_r,
            "spearman_rho": pair.spearman_rho,
            "sign_concordance": pair.sign_concordance,
            "top_k_jaccard": pair.top_k_jaccard,
        }
        for m, val in values.items():
            matrices[m][sa][sb] = val
            matrices[m][sb][sa] = val

    return matrices


def _build_branch_column_map(
    parsed: Sequence[_ParsedBranch],
    include_q: Sequence[bool],
    include_p: Sequence[bool],
) -> dict[str, dict[str, str]]:
    col_map: dict[str, dict[str, str]] = {}
    for idx, b in enumerate(parsed):
        s = b.summary.slot
        entry: dict[str, str] = {
            "slot": s,
            "label": b.summary.label,
            "branch_id": b.summary.branch_id,
            "run_id": b.summary.run_id,
            "effect_col": f"effect_{s}",
            "rank_col": f"rank_{s}",
        }
        if include_q[idx]:
            entry["q_value_col"] = f"q_value_{s}"
        if include_p[idx]:
            entry["p_value_col"] = f"p_value_{s}"
        col_map[s] = entry
    return col_map


def _build_feature_row(
    fid: str,
    parsed: Sequence[_ParsedBranch],
    rank_maps: Sequence[dict[str, int]],
    *,
    include_q: Sequence[bool],
    include_p: Sequence[bool],
    include_consensus_q: bool,
    zero_effect_tol: float,
) -> dict[str, Any]:
    effects = [b.features[fid].effect for b in parsed]
    ranks = [rmap[fid] for rmap in rank_maps]
    if any(abs(e) <= zero_effect_tol for e in effects):
        sign_label = "near_zero"
    elif all(e > 0.0 for e in effects) or all(e < 0.0 for e in effects):
        sign_label = "concordant"
    else:
        sign_label = "discordant"

    eff_arr = np.asarray(effects, dtype=float)
    row: dict[str, Any] = {"feature_id": fid, "status": "estimated"}
    for idx, b in enumerate(parsed):
        row[f"effect_{b.summary.slot}"] = float(effects[idx])
    for idx, b in enumerate(parsed):
        row[f"rank_{b.summary.slot}"] = int(ranks[idx])
    row["effect_mean"] = float(np.mean(eff_arr))
    row["effect_std"] = float(np.std(eff_arr, ddof=0))
    row["max_abs_effect_diff"] = float(np.max(eff_arr) - np.min(eff_arr))
    row["max_rank_diff"] = int(max(ranks) - min(ranks))
    row["sign_concordant"] = sign_label
    for idx, b in enumerate(parsed):
        if include_q[idx]:
            q_val = b.features[fid].q_value
            assert q_val is not None
            row[f"q_value_{b.summary.slot}"] = float(q_val)
    for idx, b in enumerate(parsed):
        if include_p[idx]:
            p_val = b.features[fid].p_value
            assert p_val is not None
            row[f"p_value_{b.summary.slot}"] = float(p_val)
    if include_consensus_q:
        q_vals = [b.features[fid].q_value for b in parsed]
        row["q_value"] = float(max(q for q in q_vals if q is not None))
    row["_min_rank"] = min(ranks)
    return row


def _build_empty_feature_table(
    parsed: Sequence[_ParsedBranch],
    *,
    include_q: Sequence[bool],
    include_p: Sequence[bool],
    include_consensus_q: bool,
) -> pd.DataFrame:
    empty_cols: dict[str, pd.Series] = {
        "feature_id": pd.Series(dtype="object"),
        "status": pd.Series(dtype="object"),
    }
    for b in parsed:
        empty_cols[f"effect_{b.summary.slot}"] = pd.Series(dtype="float64")
    for b in parsed:
        empty_cols[f"rank_{b.summary.slot}"] = pd.Series(dtype="int64")
    empty_cols["effect_mean"] = pd.Series(dtype="float64")
    empty_cols["effect_std"] = pd.Series(dtype="float64")
    empty_cols["max_abs_effect_diff"] = pd.Series(dtype="float64")
    empty_cols["max_rank_diff"] = pd.Series(dtype="int64")
    empty_cols["sign_concordant"] = pd.Series(dtype="object")
    for idx, b in enumerate(parsed):
        if include_q[idx]:
            empty_cols[f"q_value_{b.summary.slot}"] = pd.Series(dtype="float64")
    for idx, b in enumerate(parsed):
        if include_p[idx]:
            empty_cols[f"p_value_{b.summary.slot}"] = pd.Series(dtype="float64")
    if include_consensus_q:
        empty_cols["q_value"] = pd.Series(dtype="float64")
    return pd.DataFrame(empty_cols)


def _build_feature_table(
    parsed: Sequence[_ParsedBranch],
    common_all: Sequence[str],
    *,
    rank_by: RankByOption,
    zero_effect_tol: float,
) -> tuple[pd.DataFrame, dict[str, dict[str, str]]]:
    criterion, _ = _resolve_rank_criterion(parsed, common_all, rank_by)
    rank_maps = [
        {
            g: idx + 1
            for idx, g in enumerate(
                sorted(common_all, key=lambda g: _rank_key(b.features[g], g, criterion))
            )
        }
        for b in parsed
    ]
    include_q = [
        (
            all(b.features[g].q_value is not None for g in common_all)
            if common_all
            else b.summary.resolved_columns.q_value_column is not None
        )
        for b in parsed
    ]
    include_p = [
        (
            all(b.features[g].p_value is not None for g in common_all)
            if common_all
            else b.summary.resolved_columns.p_value_column is not None
        )
        for b in parsed
    ]
    include_consensus_q = all(include_q)
    col_map = _build_branch_column_map(parsed, include_q, include_p)

    if not common_all:
        return (
            _build_empty_feature_table(
                parsed,
                include_q=include_q,
                include_p=include_p,
                include_consensus_q=include_consensus_q,
            ),
            col_map,
        )

    rows = [
        _build_feature_row(
            fid,
            parsed,
            rank_maps,
            include_q=include_q,
            include_p=include_p,
            include_consensus_q=include_consensus_q,
            zero_effect_tol=zero_effect_tol,
        )
        for fid in common_all
    ]
    rows.sort(key=lambda r: (int(r["_min_rank"]), str(r["feature_id"])))
    for r in rows:
        del r["_min_rank"]
    return pd.DataFrame(rows), col_map


def _build_pairwise_table(pairwise: Sequence[PairwiseBranchComparison]) -> pd.DataFrame:
    rows: list[dict[str, Any]] = []
    for pair in pairwise:
        core_floats = (
            pair.universe_jaccard,
            pair.pearson_r,
            pair.spearman_rho,
            pair.sign_concordance,
            pair.top_k_jaccard,
        )
        all_finite = all(v is not None and math.isfinite(v) for v in core_floats)
        rows.append(
            {
                "pair_id": pair.pair_id,
                "branch_a": pair.branch_a,
                "run_a": pair.run_a,
                "branch_b": pair.branch_b,
                "run_b": pair.run_b,
                "status": "estimated" if all_finite else "failed",
                "comparable": bool(pair.comparable),
                "n_features_a": int(pair.n_features_a),
                "n_features_b": int(pair.n_features_b),
                "n_shared": int(pair.n_shared),
                "n_sign_evaluated": int(pair.n_sign_evaluated),
                "effective_top_k": int(pair.effective_top_k),
                "top_k_overlap": int(pair.top_k_overlap),
                "universe_jaccard": (
                    float(pair.universe_jaccard) if pair.universe_jaccard is not None else np.nan
                ),
                "pearson_r": float(pair.pearson_r) if pair.pearson_r is not None else np.nan,
                "spearman_rho": (
                    float(pair.spearman_rho) if pair.spearman_rho is not None else np.nan
                ),
                "sign_concordance": (
                    float(pair.sign_concordance) if pair.sign_concordance is not None else np.nan
                ),
                "top_k_jaccard": (
                    float(pair.top_k_jaccard) if pair.top_k_jaccard is not None else np.nan
                ),
            }
        )
    return pd.DataFrame(rows)


def _compute_global_sign_metrics(
    parsed: Sequence[_ParsedBranch],
    common_all: Sequence[str],
    zero_effect_tol: float,
) -> tuple[int, int, float | None]:
    evaluated = 0
    concordant = 0
    for fid in common_all:
        effects = [b.features[fid].effect for b in parsed]
        if all(abs(e) > zero_effect_tol for e in effects):
            evaluated += 1
            if all(e > 0.0 for e in effects) or all(e < 0.0 for e in effects):
                concordant += 1
    conc_rate = (concordant / evaluated) if evaluated > 0 else None
    return evaluated, concordant, conc_rate


def _collect_summary_warnings(
    summaries: Sequence[BranchSummary],
    *,
    common_all_count: int,
) -> tuple[str, ...]:
    warnings_out: list[str] = []
    if len({s.kernel_id for s in summaries}) > 1:
        warnings_out.append("heterogeneous_kernel_comparison")
    if len({_effect_scale_family(s) for s in summaries}) > 1:
        warnings_out.append("heterogeneous_effect_scale")
    meas_classes = {s.measurement_class for s in summaries if s.measurement_class is not None}
    if len(meas_classes) > 1:
        warnings_out.append("heterogeneous_measurement_class")
    if any(s.branch_status == "retired" for s in summaries):
        warnings_out.append("includes_retired_branch")
    if common_all_count == 0:
        warnings_out.append("empty_global_feature_intersection")
    if any(s.n_estimated == 0 for s in summaries):
        warnings_out.append("no_estimated_features")
    if any("missing_q_value" in s.warnings for s in summaries):
        warnings_out.append("missing_q_value")
    if any(s.probes.status == "not_run" for s in summaries):
        warnings_out.append("probes_not_run")
    return tuple(warnings_out)


def compare_branches(
    inputs: Sequence[BranchComparisonInput],
    *,
    top_k: int = DEFAULT_TOP_K,
    rank_by: RankByOption = "auto",
    fdr_threshold: float = DEFAULT_FDR_THRESHOLD,
    zero_effect_tol: float = DEFAULT_ZERO_EFFECT_TOL,
) -> BranchComparisonResult:
    """Compare B >= 2 analytical branch result tables deterministically."""
    if len(inputs) < 2:
        raise ValueError("compare_branches requires at least 2 branch inputs")
    if top_k < 1:
        raise ValueError("top_k must be >= 1")
    if rank_by not in ("auto", "q_value", "p_value", "abs_effect"):
        raise ValueError(f"Unsupported rank_by option: {rank_by!r}")
    if not math.isfinite(fdr_threshold) or not (0.0 < fdr_threshold <= 1.0):
        raise ValueError("fdr_threshold must be finite and in (0, 1]")
    if not math.isfinite(zero_effect_tol) or zero_effect_tol < 0.0:
        raise ValueError("zero_effect_tol must be finite and >= 0")

    branch_counts = Counter(inp.branch_id for inp in inputs)
    pair_counts = Counter((inp.branch_id, inp.run_id) for inp in inputs)
    parsed: list[_ParsedBranch] = []
    for idx, inp in enumerate(inputs):
        if inp.calibration_status == "calibrated_L2" or inp.evidence_tier not in ("none", "L1"):
            raise ValueError(RETIRED_AUTHORITY)
        slot = f"b{idx + 1}"
        if branch_counts[inp.branch_id] == 1:
            label = inp.branch_id
        elif pair_counts[(inp.branch_id, inp.run_id)] == 1:
            label = f"{inp.branch_id}@{inp.run_id}"
        else:
            label = f"{inp.branch_id}@{inp.run_id}#{idx + 1}"
        parsed.append(_parse_branch_input(inp, slot=slot, label=label, fdr_threshold=fdr_threshold))

    pairwise = tuple(
        _compare_pair(
            parsed[i],
            parsed[j],
            top_k=top_k,
            rank_by=rank_by,
            fdr_threshold=fdr_threshold,
            zero_effect_tol=zero_effect_tol,
        )
        for i, j in itertools.combinations(range(len(parsed)), 2)
    )

    feature_sets = [set(b.features) for b in parsed]
    common_all = sorted(set.intersection(*feature_sets))
    union_all_count = len(set.union(*feature_sets))
    global_eval, global_conc, global_conc_rate = _compute_global_sign_metrics(
        parsed, common_all, zero_effect_tol
    )

    r_vals = [p.pearson_r for p in pairwise if p.pearson_r is not None]
    rho_vals = [p.spearman_rho for p in pairwise if p.spearman_rho is not None]
    sc_vals = [p.sign_concordance for p in pairwise if p.sign_concordance is not None]
    tk_vals = [p.top_k_jaccard for p in pairwise if p.top_k_jaccard is not None]

    feature_table, col_map = _build_feature_table(
        parsed, common_all, rank_by=rank_by, zero_effect_tol=zero_effect_tol
    )
    pairwise_table = _build_pairwise_table(pairwise)
    summaries = tuple(b.summary for b in parsed)

    summary = BranchComparisonSummary(
        n_branches=len(parsed),
        requested_top_k=top_k,
        rank_by=rank_by,
        fdr_threshold=fdr_threshold,
        zero_effect_tol=zero_effect_tol,
        common_all_features_count=len(common_all),
        union_all_features_count=union_all_count,
        global_sign_evaluated_count=global_eval,
        global_all_sign_concordant_count=global_conc,
        global_all_sign_concordance=global_conc_rate,
        min_pairwise_pearson_r=min(r_vals) if r_vals else None,
        median_pairwise_pearson_r=float(statistics.median(r_vals)) if r_vals else None,
        min_pairwise_spearman_rho=min(rho_vals) if rho_vals else None,
        median_pairwise_spearman_rho=float(statistics.median(rho_vals)) if rho_vals else None,
        min_pairwise_sign_concordance=min(sc_vals) if sc_vals else None,
        min_pairwise_top_k_jaccard=min(tk_vals) if tk_vals else None,
        branches=summaries,
        pairwise=pairwise,
        matrices=_build_matrices(parsed, pairwise, zero_effect_tol),
        branch_column_map=col_map,
        warnings=_collect_summary_warnings(summaries, common_all_count=len(common_all)),
    )
    return BranchComparisonResult(
        summary=summary,
        feature_table=feature_table,
        pairwise_table=pairwise_table,
    )


def build_long_feature_table(result: BranchComparisonResult) -> pd.DataFrame:
    """Build a tidy zero-NaN long-format feature table for heatmap/box/violin plots."""
    ft = result.feature_table
    if ft.empty:
        return pd.DataFrame(
            {
                "feature_id": pd.Series(dtype="object"),
                "branch_slot": pd.Series(dtype="object"),
                "branch_label": pd.Series(dtype="object"),
                "effect": pd.Series(dtype="float64"),
                "rank": pd.Series(dtype="int64"),
                "sign_concordant": pd.Series(dtype="object"),
            }
        )

    frames: list[pd.DataFrame] = []
    for branch in result.summary.branches:
        slot = branch.slot
        frames.append(
            pd.DataFrame(
                {
                    "feature_id": ft["feature_id"].astype(str),
                    "branch_slot": slot,
                    "branch_label": branch.label,
                    "effect": ft[f"effect_{slot}"].astype(float),
                    "rank": ft[f"rank_{slot}"].astype(int),
                    "sign_concordant": ft["sign_concordant"].astype(str),
                }
            )
        )
    return pd.concat(frames, ignore_index=True)
