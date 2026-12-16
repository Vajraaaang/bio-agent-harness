"""Original diagnostics and development dispositions are different namespaces."""

from dataclasses import dataclass

from devharness.custody.v3.codec import require

from .wire import shape


@dataclass(frozen=True, slots=True)
class Cause:
    original: str
    reason: str
    origin: str
    disposition: str


def classify(code: str, origin: str = "NATIVE") -> Cause:
    shape("S", code)
    require(origin in ("NATIVE", "DEVELOPMENT"))
    if origin == "DEVELOPMENT":
        shape("Reason", code)
        return Cause(code, code, origin, "HOLD")
    if code == "RESOURCE_LIMIT":
        return Cause(code, code, origin, "HOLD")
    if code in (
        "STALE_REVISION",
        "SPEND_CONFLICT",
        "SPEND_REQUIRED",
        "PRIVATE_DENIED",
        "AUTHORIZATION_REQUIRED",
        "PARTITION_MISMATCH",
        "KEY_MISMATCH",
        "UNKNOWN_HISTORY",
        "FORBIDDEN",
        "INPUT_MISMATCH",
        "EXPOSURE_UNSAFE",
        "COUNT_ANCESTRY",
        "INVALID_SCHEMA",
        "ROLE_CONFLICT",
        "DUPLICATE_ID",
        "INVALID_SIGNATURE",
        "EXPIRED",
        "REVOKED",
    ):
        return Cause(code, code, origin, "QUARANTINED")
    if code in (
        "UNSUPPORTED_DESIGN",
        "NOT_ESTIMABLE",
        "RESOLUTION_UNATTAINABLE",
        "UNSUPPORTED_CLAIM",
        "PAIR_INCOMPLETE",
        "UNIT_UNVERIFIED",
    ):
        return Cause(code, code, origin, "UNSUPPORTED")
    if code in ("INVALID_RESULT", "NUMERICAL_FAILURE"):
        return Cause(code, "NUMERICAL_FAILURE", origin, "FAILED")
    if code in (
        "DESIGN_MISMATCH",
        "FAMILY_MISMATCH",
        "INVALID_PROCEDURE",
        "INVALID_MEASUREMENT",
        "UNKNOWN_VERSION",
        "REFERENCE_MISSING",
        "SNAPSHOT_MISMATCH",
        "STALE_INPUT",
        "SOURCE_INELIGIBLE",
        "MISSING_DIAGNOSTIC",
        "INVALID_TEMPLATE",
        "INVALID_REQUEST",
        "BLOCKED",
        "POLICY_DENIED",
        "ALLOCATION_DENIED",
        "EXPIRED_LEASE",
        "STALE_ATTEMPT",
    ):
        return Cause(code, "NATIVE_REFUSAL", origin, "HOLD")
    return Cause(code, "UNKNOWN_CAUSE", origin, "HOLD")
