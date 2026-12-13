"""Check the distinction between shape, authority and potentially visible knowledge."""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

import pytest
from contracts.v3.materialize import TRANSITIONS

from .boundaries import authorize_view, check_message, check_spend, current_use
from .codec import canonical, digest, envelope
from .make_vectors import PATH, uid
from .schema import CATALOG, HEX, STAMP, Record, example, validate


@pytest.mark.parametrize("name", ["Command", "ResultBody", "ProviderRequest"])
def test_pair_messages(name: str) -> None:
    pairs = (
        CATALOG["provider"]
        if name == "ProviderRequest"
        else CATALOG["commands"] | CATALOG["internal"]
    )
    for operation, types in pairs.items():
        target = types[int(name == "ResultBody")]
        row = example(name) | {"operation" if name == "ProviderRequest" else "verb": operation}
        validate(name, row)
        check_message(name, row, target)
        with pytest.raises(ValueError, match="WRONG_DOMAIN"):
            check_message(name, row, "AssignmentOpening")


def test_ordered_guard_proofs() -> None:
    for machine, table in TRANSITIONS["machines"].items():
        for edge in table["edges"]:
            name = machine + "Transition"
            facts = [{"guard": g, "proof": HEX} for g in edge["require"]]
            for before in edge["from"]:
                payload = example(name) | dict(
                    before=before, after=edge["to"], action=edge["action"], evidence=facts
                )
                validate(name, payload)
                with pytest.raises(ValueError):
                    validate(name, payload | {"evidence": facts[1:]})
                if len(facts) > 1:
                    with pytest.raises(ValueError):
                        validate(name, payload | {"evidence": facts[::-1]})


def test_witness_unknown_duplicate_replay() -> None:
    rows = json.loads(PATH.read_text())["records"]
    intent = rows["intent"]["envelope"]["payload"]
    prefix = rows["witness_genesis"]["digest"]
    signed = rows["witness"]["envelope"]
    key = rows["witness_key"]["envelope"]
    append = rows["append"]["envelope"]
    with pytest.raises(ValueError, match="WITNESS_UNCERTAIN"):
        check_spend(intent, prefix, append, None, key)
    first = check_spend(intent, prefix, append, signed, key)
    again = check_spend(intent, prefix, append, deepcopy(signed), key)
    assert first == again == rows["witness"]["digest"]
    for field in (
        "id",
        "family",
        "slot_id",
        "partition_id",
        "recipient",
        "dependency_versions",
        "plan",
        "approvals",
    ):
        with pytest.raises(ValueError, match="INTENT_MISMATCH"):
            check_spend(intent | {field: uid(200)}, prefix, append, signed, key)
    with pytest.raises(ValueError, match="PREFIX_DIVERGENCE"):
        check_spend(intent, HEX, append, signed, key)
    with pytest.raises(ValueError, match="key"):
        check_spend(intent, prefix, append, signed, rows["author_key"]["envelope"])


def test_grant_at_first_byte() -> None:
    audience = digest("Recipient", envelope("Recipient", example("Recipient")))
    authorized = example("DisclosureGrant") | dict(
        recipient=audience, expires_at="2031-01-01T00:00:00.000000Z"
    )
    exposure = example("Exposure") | dict(
        recipient=audience, disclosed_payload=authorized["payload"]
    )
    validate("DisclosureGrant", authorized)
    validate("Exposure", exposure)
    live: Record = dict(
        authorized=authorized,
        audience=audience,
        now=STAMP,
        scope=HEX,
        exposure=exposure,
        payload=HEX,
        anchored=True,
        window=True,
        current=True,
    )
    authorize_view(**live)
    for field, attack in [
        ("audience", "other"),
        ("now", authorized["expires_at"]),
        ("scope", "stale"),
        ("exposure", None),
        ("payload", "other"),
        ("anchored", False),
        ("window", False),
        ("current", False),
        ("exposure", exposure | {"disclosed_payload": None}),
        ("exposure", exposure | {"status": "partial"}),
    ]:
        with pytest.raises(ValueError, match="DISCLOSURE_DENIED"):
            authorize_view(**(live | {field: attack}))
    # Retry of the same bytes requires a new authorization check and potential exposure.
    authorize_view(**(live | {"exposure": exposure | {"id": uid(83), "sequence": 2}}))


def test_private_and_disabled_authority() -> None:
    for action in CATALOG["enums"]["ExternalAction"]:
        request = example("AccessRequest") | {"action": action, "privacy": "private"}
        validate("AccessRequest", request)
        for role in ("human", "agent"):
            if role == "human" and action == "local_human":
                current_use("private_offline", role, request, "L1")
            else:
                with pytest.raises(ValueError, match="PRIVATE_DENIED"):
                    current_use("private_offline", role, request, "L1")
    public = example("AccessRequest") | {"action": "local_human"}
    current_use("public_only", "human", public, "L1")
    for tier in ("L2", "L3", "L4"):
        with pytest.raises(ValueError, match="TIER_DISABLED"):
            current_use("public_only", "human", public, tier)


def test_resource_and_page_bounds() -> None:
    for name, key in [
        ("PageContent", "rows"),
        ("CatalogPage", "methods"),
        ("StudyProjection", "changes"),
    ]:
        validate(name, example(name) | {key: [HEX] * 100})
        with pytest.raises(ValueError):
            validate(name, example(name) | {key: [HEX] * 101})
    handoff = example("InvestigationHandoff")
    for count, fits in ((465, True), (500, False)):
        payload = handoff | {"objectives": [f"{j:064x}" for j in range(count)]}
        assert (len(canonical(payload)) <= 32768) == fits
        if fits:
            validate("InvestigationHandoff", payload)
        else:
            with pytest.raises(ValueError, match="handoff size"):
                validate("InvestigationHandoff", payload)


@pytest.mark.parametrize(
    ("name", "positive", "negative"),
    [
        (
            "SubmissionResponse",
            {
                "accepted": False,
                "task_id": None,
                "receipt_digest": None,
                "next_cursor": None,
                "status": "BLOCKED",
                "diagnostic_codes": ["FORBIDDEN"],
            },
            {"status": "SUCCEEDED", "terminal": True},
        ),
        ("Measurement", {}, {"kind": "continuous_normalized"}),
        ("Bound", {}, {"metric": "program"}),
        ("HumanDecision", {}, {"approvals": [HEX]}),
        ("ReleaseReport", {}, {"gates": [HEX]}),
        ("PopulationSelector", {}, {"population": "A"}),
        ("Exposure", {}, {"spend_intent_id": uid(2)}),
        ("SubmissionResponse", {}, {"terminal": True}),
        ("SubmissionResponse", {}, {"accepted": False}),
        ("GateEvidence", {}, {"evidence": []}),
        ("ProbeResult", {}, {"status": "NOT_APPLICABLE"}),
        ("TaskResult", {"publication": HEX}, {"failure": HEX}),
        ("ProviderResponse", {}, {"status": "succeeded"}),
        ("Usage", {"remote_cost_microunits": 0}, {"remote_cost_microunits": 8}),
        ("SourceRecord", {"source": "fixture"}, {"source": "user", "actor_id": None}),
        ("AgentSummary", {"event": "wait", "proposal": None}, {"event": "proposal"}),
        ("FisherOptions", {}, {"sampling": "uniform_plus_one"}),
        ("EligibilityDecision", {}, {"eligible": False}),
        ("FeatureResult", {}, {"convergence_status": "converged"}),
        ("BranchManage", {}, {"operation": "retire"}),
        ("WitnessResult", {}, {"status": "unknown"}),
        ("Attempt", {}, {"outcome": "succeeded"}),
    ],
)
def test_conditionals(name: str, positive: dict[str, Any], negative: Record) -> None:
    good = example(name) | positive
    validate(name, good)
    with pytest.raises(ValueError):
        validate(name, good | negative)


def test_qualification_bound_binding() -> None:
    from .boundaries import check_bound_plan

    specs = [
        example("BoundSpec")
        | dict(
            stratum=f"{i:064x}",
            alternative=HEX,
            metric="power",
            side="lower",
            target=0.8,
            slot_id=None,
        )
        for i in (3, 4)
    ]
    for spec in specs:
        validate("BoundSpec", spec)
    ids = [digest("BoundSpec", envelope("BoundSpec", s)) for s in specs]
    protocol = example("SimulationProtocol") | dict(
        trials_per_stratum=10000,
        error_budget={"numerator": 1, "denominator": 40},  # Illustrative first attempt.
        strata=[s["stratum"] for s in specs],
        alternatives=[HEX],
        endpoints=["power"],
        bounds=2,
        bound_specs=ids,
    )
    rows = [
        example("Bound")
        | dict(
            spec=i,
            metric="power",
            slot_id=None,
            target=0.8,
            lower=0.81,
            upper=1,
            numerator=8300,
            denominator=10000,
        )
        for i in ids
    ]
    validate("SimulationProtocol", protocol)
    for row in rows:
        validate("Bound", row)
    check_bound_plan(protocol, specs, rows)
    missing = {k: v for k, v in rows[0].items() if k != "denominator"}
    with pytest.raises(ValueError, match="UNQUALIFIED_METHODOLOGY"):
        check_bound_plan(protocol, specs, [missing, rows[1]])
    for denominator in (0, 9999, 10001):
        with pytest.raises(ValueError, match="UNQUALIFIED_METHODOLOGY"):
            check_bound_plan(protocol, specs, [rows[0], rows[1] | {"denominator": denominator}])
    with pytest.raises(ValueError, match="UNQUALIFIED_METHODOLOGY"):
        check_bound_plan(protocol | {"trials_per_stratum": 1}, specs, rows)
    for invalid in (rows[:1], rows[:1] * 2, rows[::-1], [rows[0] | {"target": 0.5}, rows[1]]):
        with pytest.raises(ValueError, match="UNQUALIFIED_METHODOLOGY"):
            check_bound_plan(protocol, specs, invalid)


def test_page_scope() -> None:
    from .boundaries import check_page

    for kind in ("public_reference", "partitioned"):
        page = example("PageContent")
        content = digest("PageContent", envelope("PageContent", page))
        grant = example("DisclosureGrant") | dict(scope=kind, payload=content)
        exposure = example("Exposure") | dict(
            disclosed_payload=content,
            disclosure_kind="api_response" if kind == "partitioned" else "public_reference",
            partition_ids=[] if kind == "public_reference" else [uid(9)],
        )
        validate("DisclosureGrant", grant)
        validate("Exposure", exposure)
        origin = "LiteratureRecord" if kind == "public_reference" else "Publication"
        check_page(page, grant, exposure, origin)
        with pytest.raises(ValueError, match="DISCLOSURE_DENIED"):
            check_page(page | {"next_cursor": HEX}, grant, exposure, origin)
        with pytest.raises(ValueError, match="DISCLOSURE_DENIED"):
            check_page(
                page,
                grant,
                exposure,
                "Publication" if kind == "public_reference" else "LiteratureRecord",
            )
    with pytest.raises(ValueError):
        validate("Exposure", exposure | {"partition_ids": []})
