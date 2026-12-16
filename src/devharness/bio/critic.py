"""Outcome-blind scientific critic, structural ClaimType gating, and L3 corroboration."""

from __future__ import annotations

import math
import re
import unicodedata
from collections.abc import Mapping, Sequence
from typing import Any, Literal

import numpy as np
from scipy import stats

from devharness.bio.forking_paths import HOLD_EXTERNAL_COHORT_PEEKING, ForkingPathsAudit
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

_INVISIBLE_RE = re.compile(
    r"[\u200b-\u200f\u202a-\u202e\u2060-\u2069\u061c\u034f\u00ad\ufeff"
    r"\x00-\x08\x0b\x0c\x0e-\x1f\x7f]"
)
_PCT_INVISIBLE_RE = re.compile(
    r"%(?:25)*(?:0[0-8bce]|1[0-9a-f]|7f|c2%(?:25)*ad|cd%(?:25)*8f|d8%(?:25)*9c"
    r"|e2%(?:25)*80%(?:25)*(?:8[b-f]|a[a-e])|e2%(?:25)*81%(?:25)*a[0-9]"
    r"|ef%(?:25)*bb%(?:25)*bf)",
    re.IGNORECASE,
)

_ENC_QUOTE = r"(?:['\"]|%(?:25)*(?:22|27))"
_ENC_WS = r"(?:\s|%(?:25)*20)"
_ENC_DELIM = r"(?:[:=]|%(?:25)*3[ad])"
_KEY_SEP = r"(?:[-_\s]|%(?:25)*(?:20|5f))"
_KEY_SEP_DELIM = r"(?:[-_\s+]|%(?:25)*(?:20|5f))"
_ENTITY_ROOT = r"(?:mrns?|patients?|subjects?|donors?|specimens?|samples?)"
_ENTITY_CORE = rf"{_ENTITY_ROOT}(?:{_KEY_SEP_DELIM}+(?:ids?|names?))?"
_ENTITY_ID_CORE = rf"{_ENTITY_ROOT}{_KEY_SEP}+ids?"
_ENTITY_NAME_CORE = rf"{_ENTITY_ROOT}{_KEY_SEP_DELIM}+names?"
_DOB_CORE = rf"(?:dob|date{_KEY_SEP_DELIM}+of{_KEY_SEP_DELIM}+birth)"
_QUOTED_VAL = r"(?:\"(?:\\[\s\S]|[^\"\\]){1,512}\"|'(?:\\[\s\S]|[^'\\]){1,512}')"
_YAML_LIST_VAL = r"(?:[ \t]*\r?\n[ \t]*-[ \t]+[^\r\n]+)+"
_NAME_UNQUOTED_VAL = r"[A-Za-z][A-Za-z0-9_.'-]*(?:[ \t]+[A-Za-z][A-Za-z0-9_.'-]*(?![ \t]*[:=]))*"
_VAL_ATOM = (
    rf"(?:{_QUOTED_VAL}"
    r"|%(?:25)*22(?:(?!%(?:25)*22).){1,256}%(?:25)*22"
    r"|%(?:25)*27(?:(?!%(?:25)*27).){1,256}%(?:25)*27"
    r"|\[[^\]]{1,256}\]"
    r"|\{[^{}]{1,256}\}"
    r"|(?:[A-Za-z0-9_.-]|%[0-9A-Fa-f]{2}|(?<=[A-Za-z0-9])\+(?=[A-Za-z0-9])){2,}|\d)"
)
_DOB_VAL = (
    rf"(?:{_QUOTED_VAL}"
    r"|%(?:25)*22(?:(?!%(?:25)*22).){1,256}%(?:25)*22"
    r"|%(?:25)*27(?:(?!%(?:25)*27).){1,256}%(?:25)*27"
    r"|\[[^\]]{1,256}\]"
    r"|(?:[A-Za-z0-9_./-]|%[0-9A-Fa-f]{2}){2,})"
)

_CONTAINER_START_RE = re.compile(
    rf"(?:{_ENC_QUOTE}(?:{_ENTITY_CORE}|{_DOB_CORE}){_ENC_QUOTE}"
    rf"|\b(?:{_ENTITY_CORE}|{_DOB_CORE})\b)"
    rf"{_ENC_WS}*{_ENC_DELIM}{_ENC_WS}*(?=[{{\[])",
    re.IGNORECASE,
)

_PII_PATTERN = re.compile(
    rf"(?:{_ENC_QUOTE}{_ENTITY_NAME_CORE}{_ENC_QUOTE}|\b{_ENTITY_NAME_CORE}\b)"
    rf"{_ENC_WS}*{_ENC_DELIM}(?:{_YAML_LIST_VAL}|{_ENC_WS}*(?:{_QUOTED_VAL}|{_NAME_UNQUOTED_VAL}))"
    rf"|(?:{_ENC_QUOTE}{_ENTITY_CORE}{_ENC_QUOTE}|\b{_ENTITY_CORE}\b)"
    rf"{_ENC_WS}*{_ENC_DELIM}(?:{_YAML_LIST_VAL}|{_ENC_WS}*{_VAL_ATOM})"
    rf"|(?:{_ENC_QUOTE}{_ENTITY_ID_CORE}{_ENC_QUOTE}|\b{_ENTITY_ID_CORE}\b)"
    rf"{_ENC_WS}+{_VAL_ATOM}"
    rf"|\bmrn\s+(?:{_QUOTED_VAL}|[A-Za-z0-9_.-]{{2,}})"
    r"|\b(?:patient|subject|donor)\s+"
    rf"(?:{_QUOTED_VAL}|(?=[A-Za-z0-9_.-]*\d)[A-Za-z0-9_.-]{{2,}})\b"
    r"|\b(?:mrn|patient|subject)[-_](?!ids?\b|names?\b)[A-Za-z0-9]+(?:[-_.][A-Za-z0-9]+)*\b"
    r"|\b(?:mrn|patient|subject)\d+[A-Za-z0-9_.-]*\b"
    rf"|(?:{_ENC_QUOTE}{_DOB_CORE}{_ENC_QUOTE}|\b{_DOB_CORE}\b)"
    rf"{_ENC_WS}*{_ENC_DELIM}(?:{_YAML_LIST_VAL}|{_ENC_WS}*{_DOB_VAL})"
    rf"|\b{_DOB_CORE}\s+['\"]?"
    r"(?:\d{4}[-/]\d{1,2}[-/]\d{1,2}|\d{1,2}[-/]\d{1,2}[-/]\d{2,4})['\"]?"
    r"|\bdob[-_:]?\d{4}[-/]\d{2}[-/]\d{2}\b"
    r"|\b\d{3}-\d{2}-\d{4}\b"
    r"|[\w.+-]+@[\w-]+\.[\w.-]+",
    re.IGNORECASE,
)


def _normalize_for_pii(text: str) -> str:
    stripped_pct = _PCT_INVISIBLE_RE.sub("", text)
    normalized = unicodedata.normalize("NFKC", stripped_pct)
    return _INVISIBLE_RE.sub("", normalized)


def _redact_nested_containers(text: str) -> str:
    """Redact arbitrarily nested JSON/array values attached to sensitive PII keys."""
    out: list[str] = []
    pos = 0
    n = len(text)
    while pos < n:
        match = _CONTAINER_START_RE.search(text, pos)
        if match is None:
            out.append(text[pos:])
            break
        start, open_idx = match.start(), match.end()
        if open_idx >= n or text[open_idx] not in "{[":
            out.append(text[pos : open_idx + 1])
            pos = open_idx + 1
            continue
        depth = 0
        quote: str | None = None
        escaped = False
        scan_limit = min(n, open_idx + 8192)
        end_idx = -1
        for i in range(open_idx, scan_limit):
            ch = text[i]
            if quote is not None:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == quote:
                    quote = None
                continue
            if ch in "\"'":
                quote = ch
            elif ch in "{[":
                depth += 1
            elif ch in "}]":
                depth -= 1
                if depth == 0:
                    end_idx = i + 1
                    break
        if end_idx != -1:
            out.append(text[pos:start])
            out.append("[REDACTED_PII]")
            pos = end_idx
        else:
            out.append(text[pos : open_idx + 1])
            pos = open_idx + 1
    return "".join(out)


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
    normalized = _normalize_for_pii(text)
    cleaned = _redact_nested_containers(normalized)
    cleaned = _PII_PATTERN.sub("[REDACTED_PII]", cleaned)
    norm_idents = {
        _normalize_for_pii(str(x).strip()) for x in private_identifiers if str(x).strip()
    }
    for ident in sorted({i for i in norm_idents if i}, key=len, reverse=True):
        pat = re.escape(ident).replace("_", r"(?:_|%(?:25)*5f)")
        cleaned = re.sub(
            rf"(?<![A-Za-z0-9]){pat}(?![A-Za-z0-9])",
            "[REDACTED_UNIT]",
            cleaned,
            flags=re.IGNORECASE,
        )
    return cleaned


def evaluate_forking_paths_holds(
    *,
    primary_audit: ForkingPathsAudit | None,
    external_audit: ForkingPathsAudit | None = None,
    requested_tier: Literal["L1", "L2", "L3"],
) -> list[str]:
    """Evaluate G5 forking-paths selection-bias holds for primary and optional L3 external runs."""
    if requested_tier not in ("L1", "L2", "L3"):
        raise ValueError(f"Unsupported evidence tier: {requested_tier!r}")
    if requested_tier == "L1":
        return []
    holds: list[str] = []
    if primary_audit is not None:
        holds.extend(primary_audit.holds_for_tier(requested_tier))
    if (
        requested_tier == "L3"
        and external_audit is not None
        and external_audit.requires_l1_cap
        and HOLD_EXTERNAL_COHORT_PEEKING not in holds
    ):
        holds.append(HOLD_EXTERNAL_COHORT_PEEKING)
    return holds


def validate_claim_scope(
    *,
    claim_type: ClaimType,
    design_kind: str,
    calibration_status: str,
    requested_tier: Literal["L1", "L2", "L3"],
    forking_paths_audit: ForkingPathsAudit | None = None,
    external_forking_paths_audit: ForkingPathsAudit | None = None,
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
    holds.extend(
        evaluate_forking_paths_holds(
            primary_audit=forking_paths_audit,
            external_audit=external_forking_paths_audit,
            requested_tier=requested_tier,
        )
    )
    return holds


def estimate_storey_pi1(p_values: Sequence[float], *, lam: float = 0.5) -> float:
    """Conservative Storey pi_1 = 1 - min(1, mean(p > lam) / (1 - lam)) on shared features."""
    if (
        isinstance(lam, bool)
        or not isinstance(lam, (int, float))
        or not math.isfinite(lam)
        or not (0.0 < float(lam) < 1.0)
    ):
        raise ValueError("Storey pi_1 requires finite lam strictly in (0, 1)")
    if not p_values:
        return 0.0
    arr = np.asarray(p_values, dtype=float)
    if not np.all(np.isfinite(arr)) or np.any((arr < 0.0) | (arr > 1.0)):
        raise ValueError("Storey pi_1 requires finite p-values in [0, 1]")
    lam_f = float(lam)
    pi0 = min(1.0, float(np.mean(arr > lam_f)) / (1.0 - lam_f))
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


def _has_invalid_explicit_p(row: Mapping[str, Any], q_val: float | None = None) -> bool:
    if "p_value" not in row:
        return False
    p_f = _finite_float(row.get("p_value"))
    if p_f is None or not (0.0 <= p_f <= 1.0):
        return True
    return q_val is not None and p_f > q_val + 1e-12


def _extract_shared_metrics(
    prim: Mapping[str, Mapping[str, Any]],
    ext: Mapping[str, Mapping[str, Any]],
    shared_ids: Sequence[str],
) -> tuple[
    dict[str, float],
    dict[str, float],
    dict[str, float],
    dict[str, float],
    bool,
    bool,
    bool,
    bool,
]:
    prim_q: dict[str, float] = {}
    ext_q: dict[str, float] = {}
    prim_eff: dict[str, float] = {}
    ext_eff: dict[str, float] = {}
    invalid_q = False
    invalid_p = False
    invalid_effect = False
    invalid_se_value = False
    for fid in shared_ids:
        qp = _finite_float(prim[fid].get("q_value"))
        qe = _finite_float(ext[fid].get("q_value"))
        qp_valid: float | None = qp if (qp is not None and 0.0 <= qp <= 1.0) else None
        qe_valid: float | None = qe if (qe is not None and 0.0 <= qe <= 1.0) else None
        if qp_valid is None or qe_valid is None:
            invalid_q = True
        else:
            prim_q[fid] = qp_valid
            ext_q[fid] = qe_valid
        if _has_invalid_explicit_p(prim[fid], qp_valid) or _has_invalid_explicit_p(
            ext[fid], qe_valid
        ):
            invalid_p = True
        ep = _finite_float(prim[fid].get("effect"))
        ee = _finite_float(ext[fid].get("effect"))
        if ep is None or ee is None:
            invalid_effect = True
        else:
            prim_eff[fid] = ep
            ext_eff[fid] = ee
        if _has_invalid_explicit_se(prim[fid]) or _has_invalid_explicit_se(ext[fid]):
            invalid_se_value = True
    return prim_q, ext_q, prim_eff, ext_eff, invalid_q, invalid_p, invalid_effect, invalid_se_value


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
    invalid_p: bool,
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
            for row, effect, se, bounds in (
                (prim[fid], prim_eff[fid], se_p, prim_bounds),
                (ext[fid], ext_eff[fid], se_e, tost_bounds),
            ):
                # Generic legacy rows may lack intervals. Never replace an emitted
                # interval with a narrower normal approximation.
                bound = abs(effect) + 1.96 * se
                if "lower" in row or "upper" in row:
                    lo, hi = _finite_float(row.get("lower")), _finite_float(row.get("upper"))
                    if lo is None or hi is None or not lo <= effect <= hi:
                        missing_se = True
                        break
                    bound = max(bound, abs(lo), abs(hi))
                bounds.append(bound)
    max_prim_ci = max(prim_bounds) if (prim_bounds and not missing_se) else float("inf")
    max_ci_bound = max(tost_bounds) if (tost_bounds and not missing_se) else float("inf")
    corroborated = (
        (not invalid_q)
        and (not invalid_p)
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
        "invalid_p_value": invalid_p,
        "missing_or_invalid_se": missing_se,
        "max_primary_ci95_upper": max_prim_ci if math.isfinite(max_prim_ci) else None,
        "max_external_ci95_upper": max_ci_bound if math.isfinite(max_ci_bound) else None,
        "mde_bound": null_mde_log2fc,
    }
    if not corroborated:
        if invalid_q:
            out["reason"] = "invalid_or_missing_q_value"
        elif invalid_p:
            out["reason"] = "invalid_or_missing_p_value"
        elif invalid_effect:
            out["reason"] = "invalid_or_missing_effect"
        elif missing_se:
            out["reason"] = "missing_or_invalid_se"
        elif prim_hits or ext_hits:
            out["reason"] = "nonzero_discoveries_under_null"
        else:
            out["reason"] = "ci95_exceeds_mde"
    return out


def null_family_supported(
    rows: Sequence[Mapping[str, Any]], *, fdr: float, df_resid: int | None = None
) -> bool:
    """Apply both existing no-discovery and 95% equivalence requirements to every fit."""
    if not rows or df_resid is None or df_resid <= 0:
        return False
    critical = float(stats.t.ppf(0.975, df_resid))
    for row in rows:
        lower = _finite_float(row.get("lower"))
        upper = _finite_float(row.get("upper"))
        effect = _finite_float(row.get("effect"))
        se = _finite_float(row.get("se"))
        q = _finite_float(row.get("q_value"))
        p = _finite_float(row.get("p_value"))
        if (
            row.get("status", "estimated") != "estimated"
            or effect is None
            or se is None
            or se <= 0
            or p is None
            or q is None
            or not 0 <= p <= q <= 1
            or q <= fdr
            or lower is None
            or upper is None
            or not -0.50 <= lower <= effect <= upper <= 0.50
            or lower != effect - critical * se
            or upper != effect + critical * se
        ):
            return False
    return True


def _eligible_rows(
    rows: Sequence[Mapping[str, Any]], excluded: frozenset[str]
) -> list[Mapping[str, Any]] | None:
    """The caller supplies independently verified all-zero keys, never inferred from status."""
    fitted = []
    seen: set[str] = set()
    for row in rows:
        key = str(row["feature_id"])
        if key not in excluded:
            if row.get("status", "estimated") != "estimated":
                return None
            fitted.append(row)
        elif (
            key in seen
            or row.get("status") != "filtered"
            or any(
                row.get(col) is not None
                for col in ("effect", "se", "lower", "upper", "p_value", "q_value")
            )
        ):
            return None
        else:
            seen.add(key)
    return fitted if seen == excluded else None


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
    primary_prefiltered: frozenset[str] = frozenset(),
    external_prefiltered: frozenset[str] = frozenset(),
) -> dict[str, Any]:
    """Evaluate L3 external replication on the intersected tested universe (positive or null)."""
    left = _eligible_rows(primary_rows, primary_prefiltered)
    right = _eligible_rows(external_rows, external_prefiltered)
    if left is None or right is None:
        return {"corroborated": False, "reason": "unavailable_estimates", "shared_universe_size": 0}
    primary_rows, external_rows = left, right
    prim = {str(row["feature_id"]): row for row in primary_rows}
    ext = {str(row["feature_id"]): row for row in external_rows}
    if len(prim) != len(primary_rows) or len(ext) != len(external_rows):
        return {"corroborated": False, "reason": "duplicate_feature_id", "shared_universe_size": 0}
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
        invalid_p,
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
            invalid_p=invalid_p,
            invalid_effect=invalid_effect,
            invalid_se_value=invalid_se_value,
            fdr=fdr,
            null_mde_log2fc=null_mde_log2fc,
        )

    if invalid_q or invalid_p or invalid_effect or invalid_se_value:
        fail_reason = (
            "invalid_or_missing_q_value"
            if invalid_q
            else (
                "invalid_or_missing_p_value"
                if invalid_p
                else ("invalid_or_missing_effect" if invalid_effect else "invalid_se")
            )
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
            try:
                pooled = pool_effects([prim_eff[fid], ext_eff[fid]], [se_p, se_e])
            except ValueError:
                return {
                    "corroborated": False,
                    "mode": "positive_discovery_replication",
                    "reason": "invalid_or_underflowing_se_in_meta_pooling",
                    "shared_universe_size": len(shared_ids),
                    "primary_hit_count": len(prim_hits),
                }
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
