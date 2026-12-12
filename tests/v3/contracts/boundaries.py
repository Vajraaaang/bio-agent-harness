"""Contract-only comparisons against pinned fixture identity and client policy."""

from .codec import digest, envelope, verify
from .schema import CATALOG, Record, example, validate


def check_identity(mapping: Record, trusted: list[Record]) -> None:
    validate("IdentifierMap", mapping)
    pairs = mapping["bindings"]
    sources = {(v["kind"], v["original"]) for v in pairs}
    targets = {v["replacement"] for v in pairs}
    if pairs != trusted or len(sources) != len(pairs) or len(targets) != len(pairs):
        raise ValueError("IDENTITY_CONFLICT")


def surface_result(channel: str, command: Record, role: str, mode: str, stale: bool) -> Record:
    """An already authenticated artifact query. No I/O or real transport."""
    validate("Command", command)
    if command["verb"] not in CATALOG["commands"] or command["verb"] != "artifact_query":
        raise ValueError("FORBIDDEN")
    validate("PrincipalRequest", example("PrincipalRequest") | {"channel": channel})
    decision = example("EligibilityDecision") | {"applicable_evidence_ceiling": "L1"}
    if mode == "private_offline" and (
        role != "human" or channel not in ("cli", "studio", "direct")
    ):
        decision.update(
            eligible=False, reasons=["PRIVATE_DENIED"], applicable_evidence_ceiling="none"
        )
    elif stale:
        decision.update(
            eligible=False,
            reasons=["SCOPE_FENCED"],
            required_actions=["reverify"],
            applicable_evidence_ceiling="none",
        )
    return decision


def check_message(name: str, body: Record, resolved_type: str) -> None:
    if name == "ProviderRequest":
        expected = CATALOG["provider"][body["operation"]][0]
    else:
        pair = (CATALOG["commands"] | CATALOG["internal"])[body["verb"]]
        expected = pair[int(name == "ResultBody")]
    if resolved_type != expected:
        raise ValueError("WRONG_DOMAIN")


def check_spend(
    intent: Record, prefix: str, append: Record, signed: Record | None, key: Record
) -> str:
    """A pinned local intent and predecessor against the witness lookup result."""
    if signed is None:
        raise ValueError("WITNESS_UNCERTAIN")
    verify(signed, key)
    expected = append["payload"]
    if (
        expected["expected_previous_digest"] != prefix
        or digest("WitnessAppend", append) != signed["payload"]["append_digest"]
    ):
        raise ValueError("PREFIX_DIVERGENCE")
    if expected["intent_id"] != intent["id"] or expected["intent_digest"] != digest(
        "SpendIntent", envelope("SpendIntent", intent)
    ):
        raise ValueError("INTENT_MISMATCH")
    return digest("WitnessReceipt", signed)


def authorize_view(
    *,
    authorized: Record,
    audience: str,
    now: str,
    scope: str,
    exposure: Record | None,
    payload: str,
    anchored: bool,
    window: bool,
    current: bool,
) -> None:
    """Input grant is independently authenticated. Compare again before first byte."""
    if (
        not anchored
        or not window
        or not current
        or now >= authorized["expires_at"]
        or scope != authorized["dependency_versions"]
        or audience != authorized["recipient"]
        or payload != authorized["payload"]
        or exposure is None
        or exposure["status"] != "potential"
        or exposure["disclosed_payload"] != payload
        or exposure["recipient"] != audience
    ):
        raise ValueError("DISCLOSURE_DENIED")


def current_use(mode: str, role: str, request: Record, tier: str) -> None:
    """Restrictive T00 fixture. No route to activate an implementation."""
    if mode == "private_offline" or request["privacy"] == "private":
        if mode != "private_offline" or role != "human" or request["action"] != "local_human":
            raise ValueError("PRIVATE_DENIED")
    if tier not in ("none", "L1"):
        raise ValueError("TIER_DISABLED")
