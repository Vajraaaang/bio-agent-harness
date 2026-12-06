"""Cross-architecture numerical equivalence and BH recomputation audit (ADR-16)."""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from typing import Any

import numpy as np

from devharness.bio.multiplicity import adjust_probabilities


def verify_numerical_equivalence(
    source_rows: Sequence[Mapping[str, Any]],
    target_rows: Sequence[Mapping[str, Any]],
    *,
    source_arch: str = "arm64",
    target_arch: str = "amd64",
    alpha: float = 0.05,
    effect_rtol: float = 1e-5,
    effect_atol: float = 1e-7,
    prob_atol: float = 1e-5,
) -> dict[str, Any]:
    """Compare two numeric result tables across architectures and verify BH recomputation."""
    src_map = {str(r["feature_id"]): r for r in source_rows}
    tgt_map = {str(r["feature_id"]): r for r in target_rows}
    violations: list[str] = []
    if set(src_map) != set(tgt_map):
        violations.append("feature_universe_mismatch")
        return {
            "passed": False,
            "violations": violations,
            "source_arch": source_arch,
            "target_arch": target_arch,
        }

    genes = sorted(src_map)
    boundary_band: list[str] = []
    for side_name, mapping in (("source", src_map), ("target", tgt_map)):
        tested = [g for g in genes if mapping[g].get("status") != "filtered"]
        p_raw = [mapping[g].get("p_value") for g in tested]
        recomputed = adjust_probabilities(p_raw, method="BH")
        for g, q_exp in zip(tested, recomputed, strict=True):
            q_obs = mapping[g].get("q_value")
            if q_exp is None or q_obs is None:
                if q_exp != q_obs:
                    violations.append(f"{side_name}:{g}:bh_null_mismatch")
            elif abs(float(q_obs) - float(q_exp)) > 1e-12:
                violations.append(f"{side_name}:{g}:bh_mismatch")

    max_eff_diff = 0.0
    max_prob_diff = 0.0
    for g in genes:
        sr, tr = src_map[g], tgt_map[g]
        if sr.get("status") != tr.get("status"):
            violations.append(f"{g}:status_mismatch")
            continue
        if sr.get("status") != "estimated":
            continue
        se, te = float(sr["effect"]), float(tr["effect"])
        sp, tp = float(sr["p_value"]), float(tr["p_value"])
        sq, tq = float(sr["q_value"]), float(tr["q_value"])
        max_eff_diff = max(max_eff_diff, abs(se - te))
        max_prob_diff = max(max_prob_diff, abs(sp - tp), abs(sq - tq))
        if not math.isclose(se, te, rel_tol=effect_rtol, abs_tol=effect_atol):
            violations.append(f"{g}:effect_drift")
        if abs(sp - tp) > prob_atol or abs(sq - tq) > prob_atol:
            violations.append(f"{g}:probability_drift")
        if (sq <= alpha) != (tq <= alpha):
            if max(abs(sq - alpha), abs(tq - alpha)) <= 1e-4:
                boundary_band.append(g)
            else:
                violations.append(f"{g}:decision_flip_outside_boundary")

    _ = np  # preserve numpy import availability if expanded
    return {
        "policy": "ADR-16",
        "source_arch": source_arch,
        "target_arch": target_arch,
        "passed": len(violations) == 0,
        "feature_count": len(genes),
        "max_effect_diff": max_eff_diff,
        "max_probability_diff": max_prob_diff,
        "boundary_band_genes": boundary_band,
        "violations": violations,
    }
