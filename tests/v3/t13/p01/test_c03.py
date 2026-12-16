"""Current use cannot silently accept a withdrawn assessment."""

import json
from pathlib import Path

import pytest

from devharness.bio.qualification.contracts import (
    Refused,
    assessment_disposition,
    classify,
    decode_artifact,
    decode_page,
    inspect_precision,
    inspect_submission,
    validate_artifact,
)
from devharness.bio.qualification.contracts.graph import Graph
from devharness.bio.qualification.contracts.lineage import influence
from devharness.bio.qualification.contracts.validation import reconcile
from devharness.custody.v3.codec import Refusal

from ...custody.test_codec import CONTEXT
from .test_controls import cut
from .test_review import checked, complete, page_rows, rewrite
from .vectors import CLOCK, Corpus, Row, h, payload, text, uid


def test_withdrawn_legacy_assessment() -> None:
    data = json.loads(Path(__file__).with_name("literal.json").read_bytes())
    raw = data["objects"][data["ids"]["Assessment"]].encode()
    with pytest.raises(Refusal, match="UNKNOWN_VERSION"):
        decode_artifact(raw, CONTEXT, "Assessment")


def test_standalone_precision_is_only_transport() -> None:
    c = Corpus()
    case: Row = dict(
        gate=uid(42),
        numerator=70,
        denominator=10000,
        cutoff=70,
        bound=0.009921397867942256,
        exact_check=c.put(
            "Exact",
            dict(
                gate=uid(42),
                plan=c.ids["Plan"],
                metric="slot",
                n=10000,
                bad=70,
                attempt=1,
                k=21,
                target=[1, 100],
                cutoff=70,
                delta_denominator=c.put("Integer", bytes.fromhex("4803")),
                left=c.put(
                    "Enclosure",
                    dict(
                        low=c.put("Integer", (925570).to_bytes(3, "little")),
                        high=c.put("Integer", (925571).to_bytes(3, "little")),
                        denominator=c.put("Integer", (10**9).to_bytes(4, "little")),
                    ),
                ),
                right=c.put(
                    "Enclosure",
                    dict(
                        low=c.put("Integer", (1346303).to_bytes(3, "little")),
                        high=c.put("Integer", (1346304).to_bytes(3, "little")),
                        denominator=c.put("Integer", (10**9).to_bytes(4, "little")),
                    ),
                ),
                status="PROVED",
            ),
        ),
        **{"pass": True},
    )
    # Values above are the frozen C02 arithmetic vector, outside this runner's inventory profile.
    framed = inspect_precision(text(case), "Limit")
    assert framed.raw == text(case) and framed.disposition == "UNVERIFIED" and not framed.enabled
    raw = c.objects[case["exact_check"]["content"]]
    assert inspect_precision(raw, "Exact").digest == h(raw)
    data = complete()
    a = payload(data.objects, data.ids["Assessment"])
    a["limits"] = [case]
    submitted = data.objects[data.add("Assessment", dict(a, decision="CONFORMANT"))]
    assert inspect_submission(submitted, CONTEXT, "Assessment").disposition == "UNVERIFIED"
    with pytest.raises(Refusal, match="UNQUALIFIED_METHODOLOGY"):
        validate_artifact(submitted, cut(data), "Assessment")


def test_unresolved_is_not_a_software_failure() -> None:
    c = complete()
    raw = c.objects[c.ids["Assessment"]]
    decision = assessment_disposition(raw, cut(c))
    assert decision.decision == "HOLD" and "UNCERTIFIED_LIMIT" in decision.reasons
    assert not decision.enabled and decision.estimator_qualification == "NOT_EVALUATED"


def test_two_notices_same_reason() -> None:
    c = Corpus()
    notes = [
        c.put(
            "Notice",
            dict(
                reason=name,
                actor=uid(i + 30),
                instant=CLOCK,
                known=[c.ids["Scope"]],
                ordinal=i,
                count=3,
            ),
        )
        for i, name in enumerate(("KEY_MISMATCH", "KEY_MISMATCH", "RESOURCE_LIMIT"), 1)
    ]
    hold = payload(c.objects, c.ids["Hold"])
    hold.update(evidence=notes, reasons=["KEY_MISMATCH", "RESOURCE_LIMIT"])
    c.add("Hold", hold)
    checked(c, "Hold")
    for loss in (dict(evidence=notes[1:]), dict(reasons=["RESOURCE_LIMIT"])):
        c.add("Hold", dict(hold, **loss))
        with pytest.raises(Refusal, match="INPUT_MISMATCH"):
            checked(c, "Hold")


@pytest.mark.parametrize(
    "role", ["Interventions", "Checks", "Items", "Opportunities", "Journal", "Path", "Orphans"]
)
def test_empty_syntax_vs_graph(role: str) -> None:
    c = Corpus()
    empty = c.put(role, [])
    assert decode_page(role, c.objects[empty["content"]]) == ()
    if role == "Interventions":
        assert Graph(cut(c)).file(empty, role) == ()
    else:
        with pytest.raises(Refusal, match="INVALID_SCHEMA"):
            Graph(cut(c)).file(empty, role)


def test_closed_causes_and_study_denominator() -> None:
    for name in (
        "KEY_MISMATCH",
        "RESOURCE_LIMIT",
        "UNIT_UNVERIFIED",
        "NOT_ESTIMABLE",
        "PAIR_INCOMPLETE",
    ):
        native = classify(name)
        assert native.original == native.reason == name
        assert Refused((native.reason,), ()).authority == "NONE"
    assert classify("UNFAMILIAR").reason == "UNKNOWN_CAUSE"
    assert classify("LOCAL_LIMIT", "DEVELOPMENT").origin == "DEVELOPMENT"
    c = Corpus()
    c.failed = {1}
    c.cases()
    c.seal()
    c.judge()
    checked(c, "Judgment")
    j = payload(c.objects, c.ids["Judgment"])
    reach = page_rows(c, j, "reach")
    assert len(reach) == 6 and reach[1]["failed"] == 2 and reach[0]["unavailable"] == 2
    assert sum(v["numerical"] for v in page_rows(c, j, "totals")) == 1
    e = payload(c.objects, c.winners[1])
    c.add("Execution", dict(e, outcome="ABSTAINED"))
    with pytest.raises(Refusal, match="INPUT_MISMATCH"):
        checked(c, "Execution")
    incident = json.loads(c.objects[e["refusal"]["content"]])
    c.add("Execution", dict(e, refusal=c.put("Incident", dict(incident, trace=None))))
    with pytest.raises(Refusal, match="MISSING_DIAGNOSTIC"):
        checked(c, "Execution")


@pytest.mark.parametrize(
    "change", ["acquisition", "specimen", "donor", "innovation", "intermediate"]
)
def test_rekeyed_sources_and_transitive_influence(change: str) -> None:
    c = Corpus()
    c.cases()
    checked(c, "CaseInventory")
    a, b = c.origins[:2]
    if change == "acquisition":
        b["acquisition"] = a["acquisition"]
    if change == "specimen":
        b["members"][0]["specimen"] = a["members"][1]["specimen"]
    if change == "donor":
        for v in b["members"][:2]:
            v["donor"] = a["members"][0]["donor"]
    if change == "innovation":
        b["innovation"] = a["innovation"]
    links = []
    if change == "intermediate":
        b["influences"] = ["1" * 64]
        links = [
            dict(id="1" * 64, operation="view", parents=["2" * 64]),
            dict(id="2" * 64, operation="source", parents=[a["innovation"]]),
        ]
    c.retain_lineage(links)
    with pytest.raises(Refusal, match="UNIT_UNVERIFIED"):
        checked(c, "CaseInventory")


@pytest.mark.parametrize("fault", ["overlap", "labels", "intermediate", "shared_fit", "unknown"])
def test_discovery_dependencies(fault: str) -> None:
    c = Corpus()
    c.cases()
    g = Graph(cut(c))
    g.record(c.ids["CaseInventory"], "CaseInventory")
    reconcile(g)
    key = h(b"disjoint discovery")
    discovery = c.put("Discovery", dict(partition=uid(900), lineage=[key], used_for="choice"))
    g.raw[discovery["content"]] = c.objects[discovery["content"]]
    g.file(discovery, "Discovery")
    influence(g)
    target = c.origins[0]["innovation"]
    links: list[Row] = []
    if fault == "overlap":
        key = target
    if fault == "intermediate":
        links = [
            dict(id=key, operation="view", parents=[h(b"middle")]),
            dict(id=h(b"middle"), operation="annotation", parents=[target]),
        ]
    if fault == "shared_fit":
        c.origins[0]["influences"] = [h(b"fit")]
        links = [
            dict(id=key, operation="view", parents=[h(b"fit")]),
            dict(id=h(b"fit"), operation="fitting", parents=[h(b"both")]),
        ]
    if fault == "unknown":
        c.origins[0]["basis"] = "unknown"
    c.retain_lineage(links)
    change = c.put(
        "Discovery",
        dict(
            partition=uid(900), lineage=[key], used_for="labels" if fault == "labels" else "choice"
        ),
    )
    fresh = Graph(cut(c))
    with pytest.raises(Refusal, match="EXPOSURE_UNSAFE|INVALID_SCHEMA"):
        fresh.file(change, "Discovery")
        fresh.record(c.ids["CaseInventory"], "CaseInventory")
        reconcile(fresh)


@pytest.mark.parametrize("outcome", ["INTERRUPTED", "CANCELLED"])
def test_accounting_without_scientific_winner(outcome: str) -> None:
    c = complete()
    e = payload(c.objects, c.winners[0])
    incident = json.loads(c.objects[e["refusal"]["content"]])
    refusal = c.put("Incident", dict(incident, cause=outcome))
    key = c.add(
        "Execution", dict(e, outcome=outcome, refusal=refusal, usage=dict(e["usage"], cpu_s=None))
    )
    checked(c, "Execution")
    c.path[0]["terminal"] = key
    c.path_file = c.put("Path", c.path)
    close = payload(c.objects, c.ids["Closure"])
    events = page_rows(c, close, "log")
    rewrite(c, close, events, path=c.path_file)
    with pytest.raises(Refusal, match="UNKNOWN_HISTORY"):
        checked(c, "Closure")
