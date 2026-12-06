"""Outcome-blind scientific critic, structural ClaimType gating, and L3 corroboration."""

from __future__ import annotations

import math
import re
from collections.abc import Mapping, Sequence
from typing import Any, Literal

import numpy as np
from scipy import stats

from devharness.bio.kernels.meta_analysis import pool_effects

ClaimType = Literal[
    "differential_expression",
    "correlative_program",
    "inferred_pseudotime",
    "perturbation_causal",
    "composition_shift",
    "spatial_pattern",
    "cell_communication",
    "null_finding",
]

_PII_PATTERN = re.compile(
    r"['\"]?\b(?:mrn|patient|subject|donor|specimen)(?:[-_]id)?\b['\"]?"
    r"\s*(?:[:=]|%3[ad])\s*"
    r"(?:\"[^\"\r\n]{2,}\"|'[^'\r\n]{2,}'|(?:[A-Za-z0-9_.-]|%[0-9A-Fa-f]{2}){2,})"
    r"|['\"]?\b(?:mrn|patient|subject|donor|specimen)[-_]id\b['\"]?"
    r"\s+(?:\"[^\"\r\n]{2,}\"|'[^'\r\n]{2,}'|(?:[A-Za-z0-9_.-]|%[0-9A-Fa-f]{2}){2,})"
    r"|\bmrn\s+(?:\"[^\"\r\n]{2,}\"|'[^'\r\n]{2,}'|[A-Za-z0-9_.-]{2,})"
    r"|\b(?:mrn|patient|subject)[-_][A-Za-z0-9]+(?:[-_.][A-Za-z0-9]+)*\b"
    r"|\b(?:mrn|patient|subject)\d+[A-Za-z0-9_.-]*\b"
    r"|['\"]?\bdob\b['\"]?\s*(?:[:=]|%3[ad])\s*"
    r"(?:\"[^\"\r\n]{2,}\"|'[^'\r\n]{2,}'|(?:[A-Za-z0-9_./-]|%[0-9A-Fa-f]{2}){2,})"
    r"|\bdob[-_:]?\d{4}[-/]\d{2}[-/]\d{2}\b"
    r"|\b\d{3}-\d{2}-\d{4}\b"
    r"|[\w.+-]+@[\w-]+\.[\w.-]+",
    re.IGNORECASE,
)


def _finite_float(val: Any) -> float | None:
    if val is None or isinstance(val, bool):
        return None
    try:
        out = float(val)
    except (TypeError, ValueError):
        return None
    return out if math.isfinite(out) else None


def redact_pii_preserve_genes(text: str, *, private_identifiers: Sequence[str] = ()) -> str:
    """Redact donor/patient PII and private sample IDs while keeping public gene symbols."""
    cleaned = _PII_PATTERN.sub("[REDACTED_PII]", text)
    for ident in sorted((str(x) for x in private_identifiers if str(x)), key=len, reverse=True):
        cleaned = cleaned.replace(ident, "[REDACTED_UNIT]")
    return cleaned


def validate_claim_scope(
    *,
    claim_type: ClaimType,
    design_kind: str,
    calibration_status: str,
    requested_tier: Literal["L1", "L2", "L3"],
) -> list[str]:
    """Structurally gate causal/trajectory claims without brittle English regex heuristics."""
    if requested_tier not in ("L1", "L2", "L3"):
        raise ValueError(f"Unsupported evidence tier: {requested_tier!r}")
    holds: list[str] = []
    if claim_type == "perturbation_causal" and design_kind != "perturbation":
        holds.append("causal_claim_requires_perturbation_design")
    if claim_type == "inferred_pseudotime" and design_kind not in (
        "observational",
        "time_course",
        "scrna",
    ):
        holds.append("pseudotime_design_mismatch")
    if requested_tier in ("L2", "L3") and calibration_status != "calibrated_L2":
        holds.append("uncalibrated_kernel_cannot_support_L2_or_L3")
    return holds


def estimate_storey_pi1(p_values: Sequence[float], *, lam: float = 0.5) -> float:
    """Conservative Storey pi_1 = 1 - min(1, mean(p > lam) / (1 - lam)) on shared features."""
    if not p_values:
        return 0.0
    arr = np.asarray(p_values, dtype=float)
    if not np.all(np.isfinite(arr)):
        raise ValueError("Storey pi_1 requires finite p-values")
    pi0 = min(1.0, float(np.mean(arr > lam)) / (1.0 - lam))
    return max(0.0, 1.0 - pi0)


def _has_invalid_explicit_se(row: Mapping[str, Any]) -> bool:
    raw_se = row.get("se")
    if raw_se is None:
        return False
    if isinstance(raw_se, bool):
        return True
    try:
        se_f = float(raw_se)
    except (TypeError, ValueError):
        return True
    if math.isnan(se_f):
        # Parquet/DataFrame round-trips encode unavailable complete-separation se as NaN.
        return False
    return (not math.isfinite(se_f)) or se_f <= 0.0


def _extract_shared_metrics(
    prim: Mapping[str, Mapping[str, Any]],
    ext: Mapping[str, Mapping[str, Any]],
    shared_ids: Sequence[str],
) -> tuple[
    dict[str, float], dict[str, float], dict[str, float], dict[str, float], bool, bool, bool
]:
    prim_q: dict[str, float] = {}
    ext_q: dict[str, float] = {}
    prim_eff: dict[str, float] = {}
    ext_eff: dict[str, float] = {}
    invalid_q = False
    invalid_effect = False
    invalid_se_value = False
    for fid in shared_ids:
        qp = _finite_float(prim[fid].get("q_value"))
        qe = _finite_float(ext[fid].get("q_value"))
        if qp is None or qe is None or not (0.0 <= qp <= 1.0) or not (0.0 <= qe <= 1.0):
            invalid_q = True
        else:
            prim_q[fid] = qp
            ext_q[fid] = qe
        ep = _finite_float(prim[fid].get("effect"))
        ee = _finite_float(ext[fid].get("effect"))
        if ep is None or ee is None:
            invalid_effect = True
        else:
            prim_eff[fid] = ep
            ext_eff[fid] = ee
        if _has_invalid_explicit_se(prim[fid]) or _has_invalid_explicit_se(ext[fid]):
            invalid_se_value = True
    return prim_q, ext_q, prim_eff, ext_eff, invalid_q, invalid_effect, invalid_se_value


def _corroborate_null_equivalence(
    *,
    prim: Mapping[str, Mapping[str, Any]],
    ext: Mapping[str, Mapping[str, Any]],
    shared_ids: Sequence[str],
    prim_hits: Sequence[str],
    ext_q: Mapping[str, float],
    prim_eff: Mapping[str, float],
    ext_eff: Mapping[str, float],
    invalid_q: bool,
    invalid_effect: bool,
    invalid_se_value: bool,
    fdr: float,
    null_mde_log2fc: float,
) -> dict[str, Any]:
    # Strict bidirectional TOST equivalence: both primary & external 95% CIs <= null_mde_log2fc.
    ext_hits = [fid for fid in shared_ids if fid in ext_q and ext_q[fid] <= fdr]
    prim_bounds: list[float] = []
    tost_bounds: list[float] = []
    missing_se = invalid_effect or invalid_se_value
    if not missing_se:
        for fid in shared_ids:
            se_p = _finite_float(prim[fid].get("se"))
            se_e = _finite_float(ext[fid].get("se"))
            if se_p is None or se_p <= 0.0 or se_e is None or se_e <= 0.0:
                missing_se = True
                break
            prim_bounds.append(abs(prim_eff[fid]) + 1.96 * se_p)
            tost_bounds.append(abs(ext_eff[fid]) + 1.96 * se_e)
    max_prim_ci = max(prim_bounds) if (prim_bounds and not missing_se) else float("inf")
    max_ci_bound = max(tost_bounds) if (tost_bounds and not missing_se) else float("inf")
    corroborated = (
        (not invalid_q)
        and (not missing_se)
        and (not prim_hits)
        and (not ext_hits)
        and (max_prim_ci <= null_mde_log2fc)
        and (max_ci_bound <= null_mde_log2fc)
    )
    out: dict[str, Any] = {
        "corroborated": bool(corroborated),
        "mode": "null_equivalence",
        "shared_universe_size": len(shared_ids),
        "primary_hit_count": len(prim_hits),
        "external_hit_count": len(ext_hits),
        "invalid_q_value": invalid_q,
        "missing_or_invalid_se": missing_se,
        "max_primary_ci95_upper": max_prim_ci if math.isfinite(max_prim_ci) else None,
        "max_external_ci95_upper": max_ci_bound if math.isfinite(max_ci_bound) else None,
        "mde_bound": null_mde_log2fc,
    }
    if not corroborated:
        if invalid_q:
            out["reason"] = "invalid_or_missing_q_value"
        elif invalid_effect:
            out["reason"] = "invalid_or_missing_effect"
        elif missing_se:
            out["reason"] = "missing_or_invalid_se"
        elif prim_hits or ext_hits:
            out["reason"] = "nonzero_discoveries_under_null"
        else:
            out["reason"] = "ci95_exceeds_mde"
    return out


def corroborate_external_cohort(
    *,
    primary_rows: Sequence[Mapping[str, Any]],
    external_rows: Sequence[Mapping[str, Any]],
    claim_type: ClaimType,
    fdr: float = 0.05,
    min_overlap_features: int = 50,
    min_sign_concordance: float = 0.70,
    min_pi1: float = 0.20,
    null_mde_log2fc: float = 0.50,
) -> dict[str, Any]:
    """Evaluate L3 external replication on the intersected tested universe (positive or null)."""
    prim = {str(r["feature_id"]): r for r in primary_rows}
    ext = {str(r["feature_id"]): r for r in external_rows}
    shared_ids = sorted(prim.keys() & ext.keys())
    if len(shared_ids) < min_overlap_features:
        return {
            "corroborated": False,
            "reason": "insufficient_shared_universe",
            "shared_universe_size": len(shared_ids),
        }

    (
        prim_q,
        ext_q,
        prim_eff,
        ext_eff,
        invalid_q,
        invalid_effect,
        invalid_se_value,
    ) = _extract_shared_metrics(prim, ext, shared_ids)

    prim_hits = [fid for fid in shared_ids if fid in prim_q and prim_q[fid] <= fdr]
    if claim_type == "null_finding":
        return _corroborate_null_equivalence(
            prim=prim,
            ext=ext,
            shared_ids=shared_ids,
            prim_hits=prim_hits,
            ext_q=ext_q,
            prim_eff=prim_eff,
            ext_eff=ext_eff,
            invalid_q=invalid_q,
            invalid_effect=invalid_effect,
            invalid_se_value=invalid_se_value,
            fdr=fdr,
            null_mde_log2fc=null_mde_log2fc,
        )

    if invalid_q or invalid_effect or invalid_se_value:
        fail_reason = (
            "invalid_or_missing_q_value"
            if invalid_q
            else ("invalid_or_missing_effect" if invalid_effect else "invalid_se")
        )
        return {
            "corroborated": False,
            "mode": "positive_discovery_replication",
            "reason": fail_reason,
            "shared_universe_size": len(shared_ids),
            "primary_hit_count": len(prim_hits),
            "invalid_q_value": invalid_q,
        }

    if not prim_hits:
        return {
            "corroborated": False,
            "mode": "positive_discovery_replication",
            "reason": "no_primary_discoveries",
            "shared_universe_size": len(shared_ids),
            "primary_hit_count": 0,
        }

    # Positive discovery corroboration: require independent external support.
    ext_hit_pvals: list[float] = []
    for fid in prim_hits:
        p_ext = _finite_float(ext[fid].get("p_value"))
        if p_ext is None or not (0.0 <= p_ext <= 1.0):
            return {
                "corroborated": False,
                "mode": "positive_discovery_replication",
                "reason": "invalid_or_missing_external_p_value",
                "shared_universe_size": len(shared_ids),
                "primary_hit_count": len(prim_hits),
            }
        ext_hit_pvals.append(p_ext)

    same_sign = sum(1 for fid in prim_hits if (prim_eff[fid] * ext_eff[fid]) > 0.0)
    concordance = same_sign / len(prim_hits)
    sign_p = float(stats.binomtest(same_sign, len(prim_hits), p=0.5, alternative="greater").pvalue)
    pi1 = estimate_storey_pi1(ext_hit_pvals)

    ext_supported = sum(
        1
        for fid, p_ext in zip(prim_hits, ext_hit_pvals, strict=True)
        if p_ext <= 0.05 and (prim_eff[fid] * ext_eff[fid]) > 0.0
    )
    meta_supported = 0
    for fid in prim_hits:
        se_p = _finite_float(prim[fid].get("se"))
        se_e = _finite_float(ext[fid].get("se"))
        if se_p is not None and se_e is not None and se_p > 0.0 and se_e > 0.0:
            pooled = pool_effects([prim_eff[fid], ext_eff[fid]], [se_p, se_e])
            if pooled["p_value"] is not None and pooled["p_value"] <= fdr:
                meta_supported += 1

    corroborated = (
        concordance >= min_sign_concordance
        and sign_p < 0.05
        and pi1 >= min_pi1
        and ext_supported >= max(1, len(prim_hits) // 2)
    )
    return {
        "corroborated": bool(corroborated),
        "mode": "positive_discovery_replication",
        "shared_universe_size": len(shared_ids),
        "primary_hit_count": len(prim_hits),
        "same_sign_count": same_sign,
        "sign_concordance": concordance,
        "sign_binomial_p_value": sign_p,
        "external_storey_pi1": pi1,
        "external_supported_count": ext_supported,
        "meta_supported_count": meta_supported,
    }
