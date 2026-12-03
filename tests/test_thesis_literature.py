"""Exercise thesis comparison with offline retained publication responses."""

import hashlib
import json
from contextlib import contextmanager
from datetime import datetime

import pytest

from devbench.platform.adaptive_workflow import AdaptiveWorkflow
from rna_kernels.canonical import canonical_json
from tests.test_literature_claim_support import PUBMED, api, assess, claim, service

pytestmark = pytest.mark.wal


def _capture(instance, binding, identity="search-source"):
    request = api().LiteratureRequest(
        operation="fetch",
        provider="pubmed",
        identifier="123",
    )
    return instance.execute(
        request, request_id=identity, context_id="ctx", binding=binding
    )


def _comparison(root, monkeypatch, *, freeze=True, forge=False):
    from devbench.analysis.thesis_literature import (
        LiteratureComparisonPlan,
        LiteratureQueryReference,
        ThesisLiteratureComparison,
    )

    instance, binding, calls, _ = service(root, monkeypatch)
    retained = _capture(instance, binding)
    assessment = assess(instance, binding, retained["snapshot_id"])
    assert assessment["eligible"]
    receipt = retained["query_receipt"]
    if forge:
        receipt = {**receipt, "policy_sha256": "f" * 64}
    plan = LiteratureComparisonPlan(
        claim=claim(),
        scope_description="The retrieved human airway expression contrast.",
        selection_rule="Use the specified archived publication passage.",
        comparison_dimensions=("Tissue", "Intervention", "Direction"),
        corpus=(
            LiteratureQueryReference(operation_id="search-source", receipt=receipt),
        ),
    )
    flow = AdaptiveWorkflow(instance.ledger, instance.lineage_id)
    if freeze:
        flow.record_basis("corpus-a", "review_basis", plan.sha256())
    comparison = ThesisLiteratureComparison(
        plan=plan,
        plan_basis_id="corpus-a",
        review_binding_sha256=binding.review_binding_sha256,
        assessment_id=assessment["assessment_id"],
    )
    return instance, binding, calls, flow, comparison, retained


@contextmanager
def _unexpected_artifact(_):
    raise AssertionError("Publication metadata must not open any expression artifact")
    yield


def _package(root, flow, comparison):
    from devbench.analysis.thesis_synthesis import (
        ThesisSynthesisSpec,
        verify_thesis_package,
        write_thesis_package,
    )

    schema = root / "answer_schema.json"
    raw = canonical_json({"type": "object"})
    schema.write_bytes(raw)
    spec = ThesisSynthesisSpec(
        question="Does the contrast agree with the specified published observation?",
        outcome="partial",
        expected_revision=flow.status()["revision"],
        answer_schema_sha256=hashlib.sha256(raw).hexdigest(),
        literature=comparison,
    )
    package = root / "package"
    sealed = write_thesis_package(
        package,
        flow,
        spec,
        answer_schema=schema,
        open_artifact=_unexpected_artifact,
    )
    assert verify_thesis_package(package, sealed["root_sha256"])["valid"]
    manifest = json.loads((package / "provenance_manifest.json").read_bytes())
    return manifest["literature_comparison"], (package / "summary.md").read_text()


def test_retained_paper_and_assessment_support_only_the_frozen_corpus(
    workspace_tmp_path,
    monkeypatch,
):
    root = workspace_tmp_path
    _, _, calls, flow, binding, retained = _comparison(root, monkeypatch)
    record, summary = _package(root, flow, binding)
    assert len(calls) == 1
    assert record["status"] == "supported_in_retrieved_corpus"
    assert record["assessment"]["assessment_id"] == binding.assessment_id
    assert record["plan_sha256"] == binding.plan.sha256()
    (source,) = record["sources"]
    assert source["query_receipt"] == retained["query_receipt"]
    assert source["publication"]["identifiers"]["pmid"] == "123"
    assert source["publication"]["retraction"] == "unknown"
    assert "coverage" in source["publication"] and "correction" in source["publication"]
    observed = source["responses"][0]["retrieved_at"]
    assert observed == retained["responses"][0]["retrieved_at"]
    assert datetime.fromisoformat(observed).utcoffset() is not None
    assert "retrieved corpus" in summary
    assert "limited publication notice coverage" in summary


def test_v2_summary_includes_audited_adaptive_reference(
    workspace_tmp_path, monkeypatch
):
    from devbench.analysis.thesis_report import audited_references
    from devbench.analysis.thesis_synthesis import (
        ThesisSynthesisSpec,
        write_thesis_package,
    )

    _, _, _, flow, comparison, _ = _comparison(workspace_tmp_path, monkeypatch)
    root = workspace_tmp_path / "package"
    write_thesis_package(
        root,
        flow,
        ThesisSynthesisSpec(
            question="Does the retained publication support the contrast?",
            outcome="partial",
            expected_revision=flow.status()["revision"],
            literature=comparison,
            package_mode="general_research",
        ),
        open_artifact=_unexpected_artifact,
    )
    audit = json.loads((root / "literature/literature_comparison.json").read_bytes())
    (ref,) = audited_references(audit)
    assert (ref["pmid"], ref["doi"]) == ("123", "10.1000/test")
    references = (root / "summary.md").read_text().split("## References\n")[1]
    assert f"[{ref['title']}](https://doi.org/10.1000/test)" in references


@pytest.mark.parametrize(
    ("change", "reason"),
    [
        ("unfrozen", "literature_comparison_plan_not_frozen"),
        ("forgery", "literature_query_receipt_unverified"),
        ("retraction", "literature_claim_assessment_unavailable_or_stale"),
        ("correction", "literature_claim_assessment_unavailable_or_stale"),
    ],
)
def test_thesis_withholds_unverified_or_stale_comparisons(
    workspace_tmp_path,
    monkeypatch,
    change,
    reason,
):
    root = workspace_tmp_path
    instance, binding, calls, flow, comparison, _ = _comparison(
        root,
        monkeypatch,
        freeze=change != "unfrozen",
        forge=change == "forgery",
    )
    if change in {"retraction", "correction"}:
        from devbench.analysis import method_sources

        relation = "RetractionIn" if change == "retraction" else "ErratumIn"
        notice = (
            '<CommentsCorrectionsList><CommentsCorrections RefType="'
            + relation
            + '"><PMID>999</PMID></CommentsCorrections>'
            "</CommentsCorrectionsList>"
        ).encode()
        body = PUBMED.replace(b"</MedlineCitation>", notice + b"</MedlineCitation>")
        monkeypatch.setattr(
            method_sources,
            "_fetch_hop",
            lambda *_, **__: (None, body, "application/xml"),
        )
        _capture(instance, binding, "status-refresh")
    count = len(calls)
    record, summary = _package(root, flow, comparison)
    assert len(calls) == count
    assert record["status"] == "withheld" and record["reason"] == reason
    assert "sources" not in record and "assessment" not in record
    assert "comparison was withheld" in summary


def test_a_frozen_subset_cannot_replace_the_complete_assessed_corpus(
    workspace_tmp_path,
    monkeypatch,
):
    from devbench.analysis import method_sources

    root = workspace_tmp_path
    instance, binding, _, flow, comparison, primary = _comparison(root, monkeypatch)
    another = PUBMED.replace(b">123<", b">456<").replace(b"/test", b"/second")
    monkeypatch.setattr(
        method_sources,
        "_fetch_hop",
        lambda *_, **__: (None, another, "application/xml"),
    )
    instance.execute(
        api().LiteratureRequest(operation="fetch", provider="pubmed", identifier="456"),
        request_id="second-source",
        context_id="ctx",
        binding=binding,
    )
    updated = assess(instance, binding, primary["snapshot_id"])
    comparison = comparison.model_copy(
        update={"assessment_id": updated["assessment_id"]}
    )
    record, _ = _package(root, flow, comparison)
    assert record["status"] == "withheld"
    assert record["reason"] == "literature_corpus_differs_from_assessed_dependencies"


def test_audited_references_ignores_malformed_adaptive_comparison_fields(
    workspace_tmp_path,
    monkeypatch,
):
    from devbench.analysis.thesis_report import audited_references

    assert audited_references({"adaptive_comparison": "not-a-dict"}) == []
    root = workspace_tmp_path
    _, _, _, _, comparison, _ = _comparison(root, monkeypatch)
    plan = comparison.plan.model_dump(mode="json")
    base = {
        "status": "supported_in_retrieved_corpus",
        "plan": plan,
        "plan_sha256": comparison.plan.sha256(),
    }
    assert audited_references({"adaptive_comparison": {**base, "sources": None}}) == []
    assert audited_references(
        {"adaptive_comparison": {**base, "sources": [None, "bad"]}}
    ) == []
    assert audited_references({"snapshots": None}) == []
    assert (
        audited_references({"snapshots": [None, "bad", {"publications": None}]}) == []
    )
    assert audited_references(
        {"snapshots": [{"query_receipt": None, "publications": [None, "bad"]}]}
    ) == []


def test_broker_literature_snapshots_emit_audited_markdown_references():
    from devbench.analysis.checkpoints import digest as checkpoint_digest
    from devbench.analysis.thesis_literature import LiteratureQueryReceipt
    from devbench.analysis.thesis_report import (
        CITATION_NOTE,
        audited_references,
        reference_lines,
    )
    from devbench.mcp.literature import _BEGIN, _END, _SNAPSHOT
    from devbench.platform.plugin_jobs import digest as snapshot_digest

    responses = [{"provider": "crossref", "body_sha256": "a" * 64}]
    query_sha = snapshot_digest({"query": "spinal motor neuron maturation"})
    active_wrap = [
        _BEGIN,
        {
            "title": "Motor neuron subtype transcriptional programs",
            "year": 2024,
        },
        _END,
    ]
    retracted_wrap = [
        _BEGIN,
        {
            "title": "Retracted motor neuron paper",
            "year": 2022,
        },
        _END,
    ]
    records = [
        {
            "doi": "10.1234/mn.2024",
            "pmid": "39123456",
            "retraction_status": "none",
            "untrusted_literature_data": active_wrap,
        },
        {
            "doi": "10.1234/retracted.2022",
            "pmid": None,
            "retraction_status": "retracted",
            "untrusted_literature_data": retracted_wrap,
        },
    ]
    source_snapshot = {
        "format": _SNAPSHOT,
        "query_sha256": query_sha,
        "responses": responses,
        "records": records,
    }
    snap_id = snapshot_digest(source_snapshot)
    receipt = LiteratureQueryReceipt(
        format="devbench.literature-query-receipt/1",
        disclosure_reservation_id="res-1",
        query_sha256=query_sha,
        snapshot_id=snap_id,
        policy_sha256="b" * 64,
        claim_binding_sha256="c" * 64,
        content_identity_sha256=checkpoint_digest(responses),
    )
    audit = {
        "snapshots": [
            {
                "snapshot_sha256": snap_id,
                "query_receipt": receipt.model_dump(mode="json"),
                "source_snapshot": source_snapshot,
                "responses": responses,
                "publications": [
                    {
                        "doi": "10.1234/mn.2024",
                        "pmid": "39123456",
                        "status": "current",
                        "untrusted_literature_data": active_wrap,
                    },
                    {
                        "doi": "10.1234/retracted.2022",
                        "pmid": None,
                        "status": "current",
                        "untrusted_literature_data": retracted_wrap,
                    },
                ],
            }
        ]
    }
    refs = audited_references(audit)
    assert len(refs) == 1
    assert refs[0]["doi"] == "10.1234/mn.2024"
    assert refs[0]["pmid"] == "39123456"
    assert refs[0]["year"] == 2024
    rendered = "\n".join(reference_lines(refs))
    assert "## References" in rendered
    assert "Motor neuron subtype transcriptional programs" in rendered
    assert "DOI 10.1234/mn.2024" in rendered
    assert "PMID 39123456" in rendered
    assert "retracted.2022" not in rendered
    assert CITATION_NOTE in rendered

    # Tampered metadata wrapper must not survive auditing.
    tampered = {
        "snapshots": [
            {
                **audit["snapshots"][0],
                "publications": [
                    {
                        **audit["snapshots"][0]["publications"][0],
                        "untrusted_literature_data": [
                            _BEGIN,
                            {"title": "Injected title", "year": 2024},
                            _END,
                        ],
                    }
                ],
            }
        ]
    }
    assert audited_references(tampered) == []
