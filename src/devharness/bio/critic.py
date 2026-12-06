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
    r"\b(?:mrn|patient)(?:_id)?\s*[:=]\s*['\"]?[A-Za-z0-9_.-]{2,}['\"]?"
    r"|\b(?:mrn|patient)[-_][A-Za-z0-9]+(?:[-_.][A-Za-z0-9]+)*\b"
    r"|\bdob[-_:]?\d{4}[-/]\d{2}[-/]\d{2}\b"
    r"|[\w.+-]+@[\w-]+\.[\w.-]+",
    re.IGNORECASE,
)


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

    prim_hits = [fid for fid in shared_ids if float(prim[fid]["q_value"]) <= fdr]
    if claim_type == "null_finding":
        # Strict bidirectional TOST equivalence: both primary & external 95% CIs <= null_mde_log2fc.
        ext_hits = [fid for fid in shared_ids if float(ext[fid]["q_value"]) <= fdr]
        prim_bounds: list[float] = []
        tost_bounds: list[float] = []
        missing_se = False
        for fid in shared_ids:
            se_p_raw = prim[fid].get("se")
            se_e_raw = ext[fid].get("se")
            eff_p_raw = prim[fid].get("effect")
            eff_e_raw = ext[fid].get("effect")
            if (
                se_p_raw is None
                or eff_p_raw is None
                or eff_e_raw is None
                or not math.isfinite(float(se_p_raw))
                or float(se_p_raw) <= 0.0
                or not math.isfinite(float(se_e_raw or 0.0))
                or se_e_raw is None
                or float(se_e_raw) <= 0.0
                or not math.isfinite(float(eff_p_raw))
                or not math.isfinite(float(eff_e_raw))
            ):
                missing_se = True
                break
            prim_bounds.append(abs(float(eff_p_raw)) + 1.96 * float(se_p_raw))
            tost_bounds.append(abs(float(eff_e_raw)) + 1.96 * float(se_e_raw))
        max_prim_ci = max(prim_bounds) if prim_bounds else float("inf")
        max_ci_bound = max(tost_bounds) if tost_bounds else float("inf")
        corroborated = (
            (not missing_se)
            and (not prim_hits)
            and (not ext_hits)
            and (max_prim_ci <= null_mde_log2fc)
            and (max_ci_bound <= null_mde_log2fc)
        )
        return {
            "corroborated": bool(corroborated),
            "mode": "null_equivalence",
            "shared_universe_size": len(shared_ids),
            "primary_hit_count": len(prim_hits),
            "external_hit_count": len(ext_hits),
            "missing_or_invalid_se": missing_se,
            "max_primary_ci95_upper": max_prim_ci if math.isfinite(max_prim_ci) else None,
            "max_external_ci95_upper": max_ci_bound if math.isfinite(max_ci_bound) else None,
            "mde_bound": null_mde_log2fc,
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
    same_sign = sum(
        1 for fid in prim_hits if (float(prim[fid]["effect"]) * float(ext[fid]["effect"])) > 0.0
    )
    concordance = same_sign / len(prim_hits)
    sign_p = float(stats.binomtest(same_sign, len(prim_hits), p=0.5, alternative="greater").pvalue)
    ext_hit_pvals = [float(ext[fid]["p_value"]) for fid in prim_hits]
    pi1 = estimate_storey_pi1(ext_hit_pvals)

    ext_supported = sum(
        1
        for fid in prim_hits
        if float(ext[fid]["p_value"]) <= 0.05
        and (float(prim[fid]["effect"]) * float(ext[fid]["effect"])) > 0.0
    )
    meta_supported = 0
    for fid in prim_hits:
        se_p = prim[fid].get("se")
        se_e = ext[fid].get("se")
        if se_p is not None and se_e is not None and float(se_p) > 0 and float(se_e) > 0:
            pooled = pool_effects(
                [float(prim[fid]["effect"]), float(ext[fid]["effect"])],
                [float(se_p), float(se_e)],
            )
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


def review_evidence(
    *,
    claim_type: ClaimType,
    design_kind: str,
    calibration_status: str,
    requested_tier: Literal["L1", "L2", "L3"],
    probe_results: Sequence[Mapping[str, Any]],
    external_corroboration: Mapping[str, Any] | None = None,
    private_identifiers: Sequence[str] = (),
    summary_text: str = "",
) -> dict[str, Any]:
    """Produce a structured critic review verdict (PASS/VETO/ABSTAIN) bounded by evidence tier."""
    holds = validate_claim_scope(
        claim_type=claim_type,
        design_kind=design_kind,
        calibration_status=calibration_status,
        requested_tier=requested_tier,
    )
    for res in probe_results:
        holds.extend(str(h) for h in res.get("holds", []))
    if requested_tier == "L3":
        if not external_corroboration or not external_corroboration.get("corroborated"):
            holds.append("l3_external_corroboration_unmet")

    verdict: Literal["PASS", "VETO", "ABSTAIN"] = "VETO" if holds else "PASS"
    achieved_tier: Literal["none", "L1", "L2", "L3"] = "none" if holds else requested_tier
    return {
        "verdict": verdict,
        "claim_tier": achieved_tier,
        "clinical_release_allowed": False,
        "holds": holds,
        "sanitized_summary": redact_pii_preserve_genes(
            summary_text, private_identifiers=private_identifiers
        ),
        "probes": list(probe_results),
        "external_corroboration": dict(external_corroboration) if external_corroboration else None,
    }
