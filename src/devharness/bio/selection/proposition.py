"""Proposition equality at both T14 boundaries. Never returns a verdict or signature."""

from dataclasses import dataclass
from typing import Literal

from devharness.bio.estimands.design.blind import Preflight, checked, complete_family
from devharness.custody.v3.codec import Codec, require


@dataclass(frozen=True, slots=True)
class Proposition:
    plan: bytes
    family: bytes
    aim: bytes
    design: bytes
    estimand: bytes
    claim: bytes
    statement: bytes


def check_proposition(
    codec: Codec,
    pre: Preflight,
    retained: Proposition,
    proposed: Proposition,
    boundary: Literal["review", "seal"],
) -> None:
    """Compare against independent retention, including the result, scope and selection links.

    Matching a proposed sharp-null rejection is necessary only. Whether any rejection
    occurred, validity of the evidence and a current review pass remain external.
    """
    require(boundary in ("review", "seal") and retained == proposed, "CLAIM_MISMATCH")
    plan = checked(codec, "FrozenPlan", proposed.plan)
    require(complete_family(codec, pre, plan.raw).raw == proposed.family, "FAMILY_MISMATCH")
    claim = checked(codec, "Claim", proposed.claim)
    statement = checked(codec, "SupportedStatement", proposed.statement)
    aim = checked(codec, "Aim", proposed.aim)
    design = checked(codec, "DesignTemplate", proposed.design)
    estimand = checked(codec, "Estimand", proposed.estimand)
    body = claim.payload
    assertion = statement.payload
    require(
        aim.digest == body["aim_digest"] == plan.payload["aim"]
        and design.digest == plan.payload["design"]
        and estimand.digest
        == plan.payload["estimand"]
        == body["estimand_digest"]
        == aim.payload["estimand"]
        and aim.payload["claim_type"] == assertion["claim_type"] == "fisher_sharp_null"
        and body["hypothesis_digest"] == assertion["hypothesis"] in pre.family.ordered
        and body["supported_statement"] == statement.digest
        and assertion["sharp_null_rejected"] is True
        and assertion["observed_direction"] == "unspecified",
        "CLAIM_MISMATCH",
    )
