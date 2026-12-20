"""Ceiling on new V2 records. Historical readers do not call this predicate."""

from typing import Any

RETIREMENT_POLICY = "devharness.v2.retirement/1"
RETIRED = "v2_prospective_authority_retired"


def require_l1_scope(payload: dict[str, Any]) -> None:
    """A current writer cannot repeat a historical grant or assert a stronger scope."""
    _check(payload)


def _check(payload: Any) -> None:
    if isinstance(payload, (tuple, list)):
        for element in payload:
            _check(element)
        return
    if not isinstance(payload, dict):
        return
    if (
        any(
            payload.get(k, "none") not in ("none", "L1")
            for k in (
                "evidence_tier",
                "claim_tier",
                "evidence_level",
                "highest_evidence_tier",
                "max_supported_tier",
            )
        )
        or payload.get("calibration_status", "uncalibrated_L1")
        not in ("operator_acknowledged_L1", "uncalibrated_L1")
        or (payload.get("tier") in ("L2", "L3", "L4") and payload.get("current") is True)
        or payload.get("historical_only") is True
        or payload.get("epistemic_status") == "confirmatory"
        or payload.get("clinical_release_allowed", False) is not False
    ):
        raise ValueError(RETIRED)
    for child in payload.values():
        _check(child)
