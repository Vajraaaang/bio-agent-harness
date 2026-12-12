"""T00 assertions over tiny, separately attested synthetic evidence. No fits or grants."""

from collections import Counter
from fractions import Fraction
from graphlib import CycleError, TopologicalSorter
from typing import Any

from .codec import digest, envelope

type Record = dict[str, Any]


def check_counts(root: str, observed: dict[str, Record], verified: dict[str, Record]) -> None:
    """The verified map pins source attestations and independently replayed memberships."""
    parents = {key: row["parent_measurements"] for key, row in observed.items()}
    try:
        order = tuple(TopologicalSorter(parents).static_order())
    except CycleError as error:
        raise ValueError("COUNT_ANCESTRY") from error
    if root not in parents or set(order) != set(observed):
        raise ValueError("COUNT_ANCESTRY")
    for key in order:
        row = observed[key]
        inputs = parents[key]
        if inputs:
            permitted = (
                row["kind"] == "count_preserving_aggregate"
                and row["evidence"] == "VERIFIED_DERIVATION"
                and row["membership_proof"] is not None
                and row["transformation"] is not None
                and len(set(inputs)) == len(inputs)
            )
        else:
            permitted = (
                row["kind"] == "raw_integer_counts"
                and row["evidence"] == "SOURCE_ATTESTED"
                and row["source_attestation"] is not None
                and row["transformation"] is None
            )
        if (
            not permitted
            or verified.get(key) != row
            or key != digest("Measurement", envelope("Measurement", row))
        ):
            raise ValueError("COUNT_ANCESTRY")


def check_pairing(
    rows: list[Record], enrollment: dict[str, Record], approved: Record, consumed: Record
) -> int:
    """One predeclared library per arm and unrelated unit in this fixture."""
    keyed = {row["observation_id"]: row for row in rows}
    if len(rows) != len(keyed) or keyed.keys() - enrollment.keys():
        raise ValueError("KEY_MISMATCH")
    if keyed.keys() != enrollment.keys():
        raise ValueError("PAIR_INCOMPLETE")
    if keyed != enrollment:
        raise ValueError("UNIT_UNVERIFIED")
    units = {r["biological_unit_id"] for r in rows}
    pairs = Counter((r["biological_unit_id"], r["treatment_group"]) for r in rows)
    if pairs != Counter((u, arm) for u in units for arm in ("control", "active")):
        raise ValueError("PAIR_INCOMPLETE")
    if (
        approved != consumed
        or consumed["pairing_map"] is None
        or consumed["rank"] != len(consumed["coefficient_names"])
        or consumed["residual_df"] != len(rows) - consumed["rank"]
        or consumed["residual_df"] <= 0
        or not 1 <= consumed["standardized_condition_number"] <= 1000
    ):
        raise ValueError("DESIGN_MISMATCH")
    return len(units)


def check_freshness(
    candidate: str, history: list[Record], dependencies: dict[str, list[str]]
) -> None:
    """All potentially revealing events matter, regardless of study, session or delivery."""
    try:
        order = tuple(TopologicalSorter(dependencies).static_order())
    except CycleError as error:
        raise ValueError("EXPOSURE_UNSAFE") from error
    disclosed = {p for event in history for p in event["partition_ids"]}
    if not disclosed.union({candidate}, order) <= dependencies.keys():
        raise ValueError("EXPOSURE_UNSAFE")
    closure: dict[str, set[str]] = {}
    for key in order:
        closure[key] = {key}.union(*(closure[parent] for parent in dependencies[key]))
    if any(closure[candidate] & closure[p] for p in disclosed):
        raise ValueError("EXPOSURE_UNSAFE")


def check_preflight(
    program: Record, slots: list[Record], family: Record, frozen: Record, pairs: int
) -> None:
    """Blind necessary conditions for the fixture's exact uniform paired-flip law."""
    if sum(s["allocation_ppb"] for s in slots) > program["total_alpha_ppb"]:
        raise ValueError("BUDGET_EXCEEDED")
    closed_count = len(frozen["closed_ids"])
    if (
        [s["id"] for s in slots] != program["ordered_slots"]
        or len(slots) != len(frozen["slots"])
        or closed_count >= len(slots)
        or frozen["closed_ids"] != program["ordered_slots"][:closed_count]
        or len(set(program["ordered_slots"])) != len(slots)
        or len({s["permitted_partition"] for s in slots}) != len(slots)
        or program != frozen["program"]
        or family["slot_id"] != frozen["family"]["slot_id"]
    ):
        raise ValueError("SLOT_SCOPE")
    for index, (slot, registered) in enumerate(zip(slots, frozen["slots"], strict=True), 1):
        state = "closed" if index <= closed_count else "available"
        if (
            slot != registered | {"state": state}
            or slot["program_id"] != program["id"]
            or slot["ordinal"] != index
        ):
            raise ValueError("SLOT_SCOPE")
    selected = slots[closed_count]
    if selected["id"] != family["slot_id"] or selected["state"] != "available":
        raise ValueError("SLOT_SCOPE")
    m = family["hypothesis_count"]
    if pairs != frozen["pairs"] or any(
        family[k] != frozen["family"][k] for k in ("assignment_law", "validity_argument")
    ):
        raise ValueError("INVALID_PROCEDURE")
    if family != frozen["family"] or m < 1 or family["correction"] != "holm":
        raise ValueError("FAMILY_MISMATCH")
    if Fraction(1, 2**pairs) > Fraction(4 * selected["allocation_ppb"], 5_000_000_000 * m):
        raise ValueError("RESOLUTION_UNATTAINABLE")


def check_slot_bound(slot: Record, bound: Record) -> None:
    """A sanity check on a supplied study-level bound, never an estimate of uncertainty."""
    alpha = Fraction(slot["allocation_ppb"], 1_000_000_000)
    if (
        bound["metric"] != "slot"
        or bound["slot_id"] != slot["id"]
        or Fraction(str(bound["target"])) != alpha
        or not (
            Fraction(str(bound["lower"]))
            <= Fraction(bound["numerator"], bound["denominator"])
            <= Fraction(str(bound["upper"]))
            <= alpha
        )
    ):
        raise ValueError("UNQUALIFIED_METHODOLOGY")


def check_adjustments(rows: list[Record], expected: dict[str, Record]) -> None:
    """The oracle is a hand-calculated table. All probabilities are exact dyadics."""
    if Counter(row["hypothesis_digest"] for row in rows) != Counter(expected.keys()):
        raise ValueError("FAMILY_MISMATCH")
    for row in rows:
        if row["status"] == "estimated":
            p, q, holm = row["p_value"], row["q_bh"], row["adjusted_p_holm"]
            if None in (p, q, holm) or not (0 < p <= q <= 1 and p <= holm <= 1):
                raise ValueError("INVALID_RESULT")
        elif any(
            row[k] is not None
            for k in (
                "effect",
                "standard_error",
                "lower_bound",
                "upper_bound",
                "p_value",
                "q_bh",
                "adjusted_p_holm",
            )
        ):
            raise ValueError("INVALID_RESULT")
        if row != expected[row["hypothesis_digest"]]:
            raise ValueError("INVALID_RESULT")


def check_statement(aim: Record, proposed: str, adjusted_p: Fraction, slot_ppb: int) -> None:
    """Adjudicate using the verified rational mass before binary64 reporting."""
    if (
        proposed != aim["claim_type"]
        or proposed != "fisher_sharp_null"
        or not isinstance(adjusted_p, Fraction)
        or not 0 < adjusted_p <= Fraction(4 * slot_ppb, 5_000_000_000)
    ):
        raise ValueError("CLAIM_MISMATCH")


def check_review(claim: Record, review: Record, independent: Record, scope: Record) -> None:
    """Only a current independently reviewed L1 description is usable in this fixture."""
    if (
        claim["evidence_scope"] != digest("EvidenceScope", envelope("EvidenceScope", scope))
        or digest("Claim", envelope("Claim", claim)) != independent["claim_digest"]
    ):
        raise ValueError("CLAIM_MISMATCH")
    tier = review["maximum_tier"]
    if tier == "L2" and scope["source"] != "independent_validation":
        raise ValueError("SOURCE_INELIGIBLE")
    if tier != "L1":
        raise ValueError("TIER_DISABLED")
    for field in ("diagnostic_results", "independent_assessments"):
        if not review[field] or review[field] != independent[field]:
            raise ValueError("DIAGNOSTIC_REQUIRED")
    if review != independent or review["verdict"] != "pass":
        raise ValueError("CLAIM_MISMATCH")


def check_unprotected_family(
    plan: Record, manifest: Record, family: Record, hypotheses: Record, reported: list[str]
) -> None:
    ordered = hypotheses["ordered"]
    if (
        plan["mode"] not in ("exploratory", "benchmark")
        or plan["testing_family"] is not None
        or plan["parameter_manifest"]
        != digest("ParameterManifest", envelope("ParameterManifest", manifest))
        or manifest["adjustment_family"]
        != digest("AdjustmentFamily", envelope("AdjustmentFamily", family))
        or family["frozen_hypotheses"] != digest("Hypotheses", envelope("Hypotheses", hypotheses))
        or len(set(ordered)) != len(ordered)
        or len(ordered) != family["hypothesis_count"]
        or Counter(reported) != Counter(ordered)
    ):
        raise ValueError("FAMILY_MISMATCH")
