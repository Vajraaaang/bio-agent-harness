"""Continuity of research aims, recoverable budgets and bounded conclusions."""

import json

import pytest
from pydantic import ValidationError

from devbench.engine.workflow_operations import OperationBlocked
from devbench.platform.thesis_aims import ResearchAimSpec
from devbench.platform.workbench_investigations import classify_question
from tests.test_mcp_13_tool_control_plane import control  # noqa: F401
from tests.test_thesis_aims import _aim, _approve, _lifecycle, _run_evidence

pytestmark = pytest.mark.wal


def test_forty_aims_and_attributed_revision_extension(workspace_tmp_path):
    flow, aims = _lifecycle(workspace_tmp_path)
    for i in range(40):
        aims.propose(_aim(f"aim-{i}"))
    for i in range(12):
        aims.revise(
            _aim("aim-0", question=f"Revised question {i}"),
            actor="researcher",
            rationale="Clarified the estimand against the source.",
        )
    with pytest.raises(OperationBlocked, match="revision_budget_extension"):
        aims.revise(_aim("aim-0"), actor="researcher", rationale="Re-evaluate design")
    with pytest.raises(PermissionError):
        aims.extend_budget(actor="unrelated", rationale="Extend", max_aim_revisions=14)
    aims.extend_budget(
        actor="researcher",
        rationale="Additional cohort registered",
        max_aim_revisions=14,
    )
    aims.revise(_aim("aim-0"), actor="researcher", rationale="Re-evaluate design")
    history = aims.history()
    assert [
        item["aim_version"] for item in history if item["aim_id"] == "aim-0"
    ] == list(range(1, 15))
    with flow.ledger._database() as db:
        assert (
            db.execute(
                "SELECT count(*) FROM aim_epistemic_state WHERE lineage_id=?",
                (flow.lineage_id,),
            ).fetchone()[0]
            == 40
        )
        events = [
            json.loads(row[0])["state"]
            for row in db.execute(
                """SELECT payload FROM scientific_records WHERE lineage_id=? AND
               json_extract(payload,'$.event')='aim_revision_audit_checkpoint'""",
                (flow.lineage_id,),
            )
        ]
    assert [(row["aim_id"], row["revisions"], row["actor"]) for row in events] == [
        ("aim-0", 3, "researcher")
    ]


def test_open_question_structured_framing_supersedes_text_hint():
    scope = {
        "inference_class": "B_OPEN",
        "target_estimand": "Difference in local gradients",
        "biological_unit": "donor",
        "unit_independence_status": "declared",
        "required_measurements": ["counts"],
        "falsification_criteria": ["Artifact of depth", "Cohort confounding"],
        "requirement_sources": [],
    }
    assert (
        classify_question("QC?", scope)["research_spec"]["inference_class"] == "B_OPEN"
    )
    assert not classify_question("QC?", scope)["inferred"]
    with pytest.raises(ValidationError):
        ResearchAimSpec.model_validate(
            {**scope, "falsification_criteria": ["Artifact of depth"]}
        )


def test_exploratory_closure_requires_current_evidence(workspace_tmp_path):
    flow, aims = _lifecycle(workspace_tmp_path)
    aims.propose(_aim("describe"))
    _approve(aims, "describe")
    with pytest.raises(ValidationError):
        aims.record_outcome(
            "describe",
            version=1,
            status="provisional_exploratory",
            rationale="Description",
            uncertainty="Small sample",
            evidence=[],
        )
    evidence = _run_evidence(flow, aims, "describe")
    aims.record_outcome(
        "describe",
        version=1,
        status="provisional_exploratory",
        rationale="Descriptive pattern only",
        uncertainty="Small sample",
        evidence=[evidence],
    )
    assert (
        aims.scientific_context()["research_aims"][0]["disposition"]
        == "provisional_exploratory"
    )
    with flow.ledger._database() as db:
        row = db.execute(
            "SELECT epistemic_state,disposition,claim_tier FROM aim_epistemic_state "
            "WHERE aim_id='describe'"
        ).fetchone()
        assert tuple(row) == ("E6", "provisional_exploratory", "none")


def test_daemon_descriptive_closure_rechecks_publication(control):  # noqa: F811
    from pathlib import Path

    from devbench.daemon import ipc
    from devbench.mcp.aim_evidence import verify_descriptive_evidence
    from devbench.platform.plugin_jobs import digest
    from tests.test_mcp_13_tool_control_plane import NAMES, _ok
    from tests.test_research_daemon import (
        _admission,
        _audit_plan,
        _stop_when_idle,
        _until,
    )

    path = control.input_root / "counts.csv"
    path.write_text("gene,one,two\na,1,2\n")
    reg = _ok(control, NAMES[2], _admission(path))
    sid = reg["session_id"]
    aim = "inspect"

    def manage(action, **fields):
        return _ok(
            control,
            NAMES[9],
            {
                "session_id": sid,
                "expected_revision": control.session(sid)["revision"],
                "action": action,
                **fields,
            },
        )

    manage(
        "propose_aim",
        definition={
            "aim_id": aim,
            "kind": "exploratory",
            "question": "How many genes?",
            "estimand": "Gene count",
        },
    )
    manage("approve_aim", aim_id=aim, rationale="Inspect the registered matrix only.")
    frozen = _ok(
        control,
        NAMES[10],
        {**_audit_plan(reg), "aim_id": aim, "epistemic_purpose": "exploratory"},
    )
    keys = {k: frozen[k] for k in ("session_id", "plan_id", "plan_sha256")}
    try:
        ipc.start_daemon(
            control.workspace, input_root=control.input_root, offline_only=True
        )
        rid = ipc.request(control.workspace, "submit", **keys)["run_id"]
        _until(
            lambda: control.jobs.managed_run(rid)["cleanup_state"] == "confirmed",
            timeout=45,
        )
        receipt = _ok(control, NAMES[8], {"session_id": sid, "run_id": rid})
        (ref,) = receipt["outputs"].values()
        evidence = {
            "step_id": "plugin-" + frozen["plan_id"],
            "receipt_sha256": digest(receipt),
            "artifact_sha256": ref["sha256"],
        }

        def verify(aim_id=aim, version=1, **overrides):
            return control.authority.daemon_read(
                lambda db: verify_descriptive_evidence(
                    db, sid, aim_id, version, {**evidence, **overrides}
                )
            )

        assert verify()
        for kwargs in (
            {"version": 2},
            {"aim_id": "unrelated"},
            {"receipt_sha256": "0" * 64},
        ):
            with pytest.raises(OperationBlocked):
                verify(**kwargs)
        manage(
            "record_outcome",
            aim_id=aim,
            outcome={
                "status": "provisional_exploratory",
                "rationale": "The archived matrix dimensions describe this input.",
                "uncertainty": "Independent donor replication is unknown.",
                "evidence": [evidence],
            },
        )
        archived = Path(control.artifact(sid, ref["artifact_id"])["path"])
        archived.chmod(0o600)
        archived.write_text("{}")
        with pytest.raises(OperationBlocked):
            verify()
    finally:
        _stop_when_idle(control.workspace)
