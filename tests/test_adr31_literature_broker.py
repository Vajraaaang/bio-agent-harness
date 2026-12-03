"""Offline transport fixtures for the daemon literature-to-thesis comparison."""

import hashlib
import json
import sqlite3
from datetime import datetime, timedelta

import pytest

from devbench.analysis.thesis_literature import LiteratureComparisonPlan
from devbench.engine.workflow_operations import OperationBlocked
from devbench.mcp import literature
from devbench.platform.plugin_jobs import digest
from tests.test_m3_2_e2e import _freeze, _output
from tests.test_mcp_13_tool_control_plane import NAMES, _ok, control
from tests.test_mcp_literature import call, study, transport
from tests.test_research_daemon import _admission, _audit_plan

__all__ = ["control", "study", "transport"]
pytestmark = pytest.mark.wal


@pytest.fixture
def bound(control):
    matrix = control.input_root / "counts.csv"
    matrix.write_text("gene,A,B\ng1,2,5\ng2,3,4\n")
    registered = _ok(control, NAMES[2], _admission(matrix))
    plan = _freeze(control, _audit_plan(registered))
    run, _ = _output(control, plan, {"rows": 2})
    control.offline_only = False
    control.config["literature_provider"] = "europe_pmc"
    return control, {
        "session_id": registered["session_id"],
        "phase": "post_evidence",
        "query": "Skeletal muscle",
        "evidence_binding": {"run_id": run["run_id"], "receipt_sha256": digest(run)},
    }


def audit(study, **scope):
    ctx, args = study[:2]
    return ctx.authority.daemon_read(
        lambda db: literature.literature_audit(db, args["session_id"], **scope)
    )


def epmc(*rows):
    return {"resultList": {"result": list(rows)}}


def crossref(doi, **fields):
    return {"status": "ok", "message": {"DOI": doi, **fields}}


def test_duplicate_paper_retains_title_and_year():
    now = "2025-01-01T00:00:00+00:00"
    paper = {"doi": "10.1234/paper", "title": "Muscle development", "year": 2021}
    rows = [
        literature._normalize(r, now, replay=False)
        for r in (paper, {"doi": paper["doi"], "pmid": "12"})
    ]
    (merged,) = literature._merge_records(rows)
    assert merged["pmid"] == "12"
    assert merged["untrusted_literature_data"][1] == {
        "title": "Muscle development", "year": 2021,
    }


def test_replay_keeps_top_level_title_and_recovers_wrapped_year():
    paper = {
        "pmid": "12",
        "title": "Retained title",
        "untrusted_literature_data": [
            literature._BEGIN, {"title": "Other title", "year": 2020}, literature._END
        ],
    }
    row = literature._normalize(paper, "2025-01-01T00:00:00+00:00", replay=True)
    assert row["untrusted_literature_data"][1] == {
        "title": "Retained title", "year": 2020,
    }


def test_crossref_bibliographic_search_selects_publication_date(monkeypatch):
    def fetch(provider, params):
        assert provider == "crossref"
        selected = params["select"].split(",")
        assert "published" in selected and "issued" in selected
        work = {"DOI": "10.1234/paper", "published": {"date-parts": [[2021, 4]]}}
        return {"status": "ok", "message": {"items": [work]}}, {}

    monkeypatch.setattr(literature, "_get_json", fetch)
    (paper,), _ = literature._crossref("Muscle development", 1)
    assert literature.publication_year(paper) == 2021


def test_crossref_bibliographic_search_falls_back_to_issued_year(monkeypatch):
    def fetch(provider, params):
        assert provider == "crossref"
        work = {"DOI": "10.1234/legacy", "issued": {"date-parts": [[2019, 6]]}}
        return {"status": "ok", "message": {"items": [work]}}, {}

    monkeypatch.setattr(literature, "_get_json", fetch)
    (paper,), _ = literature._crossref("Legacy motor study", 1)
    assert literature.publication_year(paper) == 2019
    assert literature.publication_year({"pubdate": " 2018 Apr "}) == 2018
    assert literature.publication_year({"year": True}) is None


@pytest.mark.parametrize(
    ("kind", "status", "blocker"),
    [
        ("retraction", "retracted", "literature_corpus_source_retracted"),
        (
            "correction",
            "correction_unreviewed",
            "literature_corpus_correction_requires_review",
        ),
    ],
)
def test_crossref_exact_notice_raw_custody_and_frozen_comparison(
    bound, transport, kind, status, blocker
):
    ctx, args = bound
    requests, replies = transport
    doi = "10.1234/paper"
    papers = epmc(
        {"doi": doi.upper(), "pmid": "12", "title": "Café"},
        {"doi": doi, "pmid": "12", "title": "Café"},
    )
    checked = crossref(
        doi,
        **{
            "updated-by": [
                {"DOI": "10.1234/notice", "type": kind, "source": "retraction-watch"}
            ]
        },
    )
    replies.extend([(200, papers), (200, checked)])
    (row,) = call(bound)
    assert requests[-1] == ("api.crossref.org", "/works/" + doi, {})
    assert len(requests) == 2
    view = audit(bound)
    assert view["statuses"] == [status] and view["blockers"] == [blocker]
    (snapshot,) = view["snapshots"]
    assert snapshot["basis_id"] == "basis:literature:" + row["snapshot_sha256"]
    assert snapshot["semantic_entailment_verified"] is False
    plan = LiteratureComparisonPlan.model_validate_json(
        json.dumps(snapshot["comparison_plan"])
    )
    assert plan.corpus[0].receipt.model_dump(mode="json") == row["query_receipt"]
    assert plan.sha256() == snapshot["plan_sha256"]
    with ctx.authority.daemon_transaction() as db:
        for raw, receipt in zip((papers, checked), snapshot["responses"], strict=True):
            body = json.dumps(raw).encode()
            assert hashlib.sha256(body).hexdigest() == receipt["content_sha256"]
            assert datetime.fromisoformat(
                receipt["retrieved_at"]
            ).utcoffset() == timedelta(0)
            assert len(body) == receipt["size_bytes"]
            assert (
                db.execute(
                    "SELECT body FROM mcp_literature_bodies WHERE sha256=?",
                    (receipt["content_sha256"],),
                ).fetchone()[0]
                == body
            )
        with pytest.raises(sqlite3.IntegrityError, match="immutable"):
            db.execute("UPDATE mcp_literature_bodies SET body=X'01'")
        assert (
            db.execute(
                "SELECT DISTINCT edge_use FROM dependency_edges "
                "WHERE lineage_id=? AND source_id=?",
                (args["session_id"], snapshot["basis_id"]),
            ).fetchone()[0]
            == "claim"
        )
    ctx.offline_only = True
    assert call(bound, offline_snapshot_sha256=row["snapshot_sha256"]) == [row]


def test_late_notice_updates_prior_pmid_only_claim_through_later_alias(
    bound, transport
):
    ctx, args = bound
    _, replies = transport
    doi = "10.1234/original"
    replies.append((200, epmc({"pmid": "12", "isRetracted": "N"})))
    row = call(bound)[0]
    assert audit(bound)["statuses"] == ["current"]
    replies.append((200, epmc({"pmid": "12", "doi": doi})))
    call(bound, phase="pre_study", evidence_binding=None)
    ctx.config["literature_provider"] = "crossref"
    update = crossref(
        "10.1234/notice",
        **{"update-to": [{"DOI": doi, "type": "retraction", "source": "publisher"}]},
    )
    replies.append((200, update))
    notice = call(
        bound, phase="pre_study", query="10.1234/notice", evidence_binding=None
    )[0]
    assert notice["retraction_status"] == "not_flagged"
    view = audit(bound, run_id=args["evidence_binding"]["run_id"])
    assert view["statuses"] == ["retracted"]
    assert view["snapshots"][0]["snapshot_sha256"] == row["snapshot_sha256"]
    assert audit(bound, run_id="unrelated")["statuses"] == []
    with ctx.authority.daemon_transaction() as db:
        assert db.execute(
            """SELECT 1 FROM scientific_records WHERE lineage_id=?
            AND json_extract(payload,'$.event')='literature_notice_observed'
            AND json_extract(payload,'$.state.basis')=?""",
            (args["session_id"], view["snapshots"][0]["basis_id"]),
        ).fetchone()
        db.execute("INSERT INTO mcp_private_digests VALUES (?)", ("a" * 64,))
    with pytest.raises(OperationBlocked, match="private_data_local"):
        audit(bound)
    local = audit(bound, run_id=args["evidence_binding"]["run_id"], statuses_only=True)
    assert local["snapshots"] == [] and local["statuses"] == ["retracted"]


@pytest.mark.parametrize(
    "query",
    [
        "10.1234/donor-991",
        "10.1234/a/secret",
        "10.1234/" + "a" * 64,
        "mouse\x00brain",
        "1,2,3,4",
        "(617) 555-0151",
        "holdout feature list",
    ],
)
def test_egress_rejects_sensitive_content_even_inside_doi(study, transport, query):
    study[0].config["literature_provider"] = "europe_pmc"
    with pytest.raises(OperationBlocked, match="private_data_local"):
        call(study, query=query)
    assert transport == ([], [])


def test_wrong_crossref_doi_and_substituted_evidence_fail_before_disclosure(
    bound, transport
):
    requests, replies = transport
    replies.extend(
        [(200, epmc({"doi": "10.1234/paper"})), (200, crossref("10.1234/other"))]
    )
    with pytest.raises(OperationBlocked, match="runtime_prerequisite_missing"):
        call(bound)
    assert not audit(bound)["snapshots"]
    binding = {**bound[1]["evidence_binding"], "receipt_sha256": "a" * 64}
    with pytest.raises(OperationBlocked, match="plan_identity_mismatch"):
        call(bound, evidence_binding=binding)
    assert len(requests) == 2


def test_uploaded_correction_review_flag_is_inert_and_replay_checks_inventory(study):
    ctx, args, _, request = study
    path = ctx.input_root / "update.json"
    path.write_text(
        json.dumps(
            {
                "records": [
                    {
                        "doi": "10.1234/original",
                        "correction_status": "correction_reviewed",
                        "isRetracted": "N",
                    }
                ]
            }
        )
    )
    from devbench.mcp.intake import register_investigation_input

    grant = register_investigation_input(
        ctx,
        {
            **request,
            "session_id": args["session_id"],
            "expected_revision": ctx.session(args["session_id"])["revision"],
            "input": {**request["input"], "path": str(path)},
        },
    )
    ctx.offline_only = True
    row = call(study, offline_snapshot_sha256=grant["artifact"]["sha256"])[0]
    (snap,) = audit(study)["snapshots"]
    assert snap["publications"][0]["status"] == "correction_unreviewed"
    assert not audit(study)["blockers"]  # Framing is distinct from a bound comparison.
    with ctx.authority.daemon_transaction() as db:
        db.execute(
            "DELETE FROM mcp_literature_snapshots WHERE sha256=?",
            (row["snapshot_sha256"],),
        )
    with pytest.raises(OperationBlocked, match="plan_identity_mismatch"):
        audit(study)


def test_medrxiv_fixed_path_and_server_identity(study, transport):
    ctx = study[0]
    ctx.config["literature_provider"] = "medrxiv"
    requests, replies = transport
    doi = "10.1101/0123"
    replies.extend(
        [
            (200, {"collection": [{"server": p, "doi": doi}]})
            for p in ("medRxiv", "bioRxiv")
        ]
    )
    row = call(study, query=doi)[0]
    assert (
        row["provider"] == "medrxiv"
        and requests[0][1] == "/details/medrxiv/" + doi + "/na/json"
    )
    with pytest.raises(OperationBlocked, match="runtime_prerequisite_missing"):
        call(study, query=doi)


def test_only_review_of_exact_current_notices_can_clear_a_correction(bound, transport):
    ctx, args = bound
    _, replies = transport
    doi = "10.1234/original"
    replies.extend(
        [
            (200, epmc({"doi": doi})),
            (
                200,
                crossref(
                    doi,
                    **{
                        "updated-by": [{"DOI": "10.1234/erratum", "type": "correction"}]
                    },
                ),
            ),
        ]
    )
    (row,) = call(bound)
    view = audit(bound)
    hold = view["snapshots"][0]["publications"][0]["correction_review_hold_id"]
    run = args["evidence_binding"]["run_id"]
    sid = args["session_id"]
    with ctx.authority.daemon_transaction() as db:
        plan_id, sha = db.execute(
            "SELECT plan_id,plan_sha256 FROM scientific_daemon_runs WHERE run_id=?",
            (run,),
        ).fetchone()
        rationale = "Reviewed the corrected effect interpretation. " + hold
        waiver = {
            "kind": "waiver",
            "plan_id": plan_id,
            "plan_sha256": sha,
            "rationale_sha256": digest(rationale),
        }
        db.execute(
            "INSERT INTO mcp_holds VALUES (?,?,'waived',?)",
            (sid, hold, json.dumps(waiver)),
        )
        assert literature.literature_audit(db, sid)["statuses"] == [
            "correction_unreviewed"
        ]
        db.execute(
            """INSERT INTO scientific_plan_approvals(session_id,plan_id,plan_sha256,
            actor_id,surface,auth_method,granted_at_utc,rationale)
            VALUES(?,?,?,'fixture-reviewer','cli','fixture','2026-01-01',?)""",
            (sid, plan_id, sha, rationale),
        )
    assert audit(bound)["statuses"] == ["correction_reviewed"]
    ctx.config["literature_provider"] = "crossref"
    second = "10.1234/erratum-two"
    replies.append(
        (200, crossref(second, **{"update-to": [{"DOI": doi, "type": "correction"}]}))
    )
    call(bound, phase="pre_study", query=second, evidence_binding=None)
    review = audit(bound, run_id=run)
    assert review["snapshots"][0]["snapshot_sha256"] == row["snapshot_sha256"]
    assert review["statuses"] == ["correction_unreviewed"]
    assert (
        review["snapshots"][0]["publications"][0]["correction_review_hold_id"] != hold
    )


def test_damaged_body_is_detected_even_if_local_immutability_is_removed(study):
    ctx, args, sha, _ = study
    published = call(study, offline_snapshot_sha256=sha)[0]["snapshot_sha256"]
    with ctx.authority.daemon_transaction() as db:
        db.execute("DROP TRIGGER mcp_literature_bodies_no_UPDATE")
        db.execute("UPDATE mcp_literature_bodies SET body=zeroblob(length(body))")
    for action in (
        lambda: audit(study),
        lambda: call(study, offline_snapshot_sha256=published),
    ):
        with pytest.raises(OperationBlocked, match="plan_identity_mismatch"):
            action()
