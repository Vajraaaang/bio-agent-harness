"""Ceiling on new V2 records. Historical readers do not call this predicate."""

from typing import Any

RETIREMENT_POLICY = "devharness.v2.retirement/1"
RETIRED = "v2_prospective_authority_retired"


def require_l1_scope(payload: dict[str, Any]) -> None:
    """A current writer cannot repeat a historical grant or assert a stronger scope."""
    if (
        any(
            payload.get(k, "none") not in ("none", "L1")
            for k in ("evidence_tier", "claim_tier", "evidence_level")
        )
        or payload.get("calibration_status", "uncalibrated_L1")
        not in ("operator_acknowledged_L1", "uncalibrated_L1")
        or payload.get("clinical_release_allowed", False) is not False
    ):
        raise ValueError(RETIRED)
