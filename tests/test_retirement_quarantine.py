"""RET-02/04. Registration is not publication, even after a neighboring seal."""

from __future__ import annotations

import io
import json
import zipfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from starlette.testclient import TestClient

from devharness.custody.canonical import sha256_bytes, sha256_file, sha256_json
from devharness.custody.epistemic import add_dependency_edge, propose_aim, transition_aim
from devharness.custody.policy import init_workspace_policy
from devharness.interfaces.mcp_server import DevHarnessMcpController
from devharness.interfaces.studio_api import StudioRuntime, create_studio_app
from devharness.runtime.executor import (
    ExecutionRequest,
    ExecutionResult,
    RuntimeExecutor,
    _canonical_plan_body,
)

Owner = StudioRuntime | DevHarnessMcpController


@pytest.fixture(params=["public_only", "private_offline"])
def owner(tmp_path: Path, request: pytest.FixtureRequest) -> Iterator[Owner]:
    ws = tmp_path / "ws"
    mode = request.param
    init_workspace_policy(ws, mode)
    rt: Owner = (
        DevHarnessMcpController(ws) if mode == "public_only" else StudioRuntime(workspace=ws)
    )
    try:
        rt.ledger.create_session(session_id="s", title="Synthetic", workspace_mode=mode)
        raw = ws / "raw.csv"
        raw.write_text("gene_id,A,B\ng,10,11\n")
        rt.ledger.register_artifact(
            artifact_id="raw",
            session_id="s",
            relative_path=raw.name,
            sha256=sha256_file(raw),
            fmt="csv",
            measurement_class="raw_integer_counts",
            count_1_verified=True,
            tainted_noncount=False,
            privacy_class=rt.ops.privacy_class,
            source_lane="intake",
            metadata={},
        )
        yield rt
    finally:
        rt.close()


@pytest.fixture
def client(owner: Owner) -> Iterator[TestClient]:
    rt = (
        StudioRuntime(workspace=owner.workspace, read_only=True)
        if isinstance(owner, DevHarnessMcpController)
        else owner
    )
    origin = "http://127.0.0.1:8765"
    try:
        with TestClient(create_studio_app(rt), base_url=origin, headers={"Origin": origin}) as c:
            assert c.post(
                "/api/bootstrap", json={"code": rt.issue_bootstrap_code(origin)}
            ).is_success
            yield c
    finally:
        if rt is not owner:
            rt.close()


def _request(kernel: str, **fields: Any) -> ExecutionRequest:
    return ExecutionRequest(
        session_id="s",
        branch_id="s:main",
        purpose="exploratory",
        kernel_id=kernel,
        execution_lane="tier2_exploratory" if kernel == "tier2_exploratory" else "tier1_curated",
        **fields,
    )


def _seal_audit(owner: Owner, executor: RuntimeExecutor) -> str:
    ledger = owner.ledger
    propose_aim(
        ledger,
        session_id="s",
        aim_id="audit",
        kind="exploratory",
        question="Inventory?",
        estimand="observations",
        claim_type="correlative_program",
        definition={},
    )
    transition_aim(ledger, session_id="s", aim_id="audit", target_state="E1")
    transition_aim(ledger, session_id="s", aim_id="audit", target_state="E2")
    run = executor.execute_tier1(_request("matrix_audit", aim_id="audit"))
    transition_aim(ledger, session_id="s", aim_id="audit", target_state="E3", run_id=run.run_id)
    review = owner.ops.run_critic_review(
        session_id="s",
        aim_id="audit",
        run_id=run.run_id,
        claim_type="correlative_program",
        requested_tier="L1",
    )
    assert review["verdict"] == "PASS"
    sealed = transition_aim(
        ledger,
        session_id="s",
        aim_id="audit",
        target_state="E6",
        run_id=run.run_id,
        review_id=review["review_id"],
        requested_tier="L1",
    )
    assert sealed["claim_tier"] == "L1"
    return run.run_id


def _package(client: TestClient, forbidden: list[str]) -> dict[str, Any]:
    report = client.get("/api/sessions/s/report").json()
    assert report["ok"] and report["clinical_release_allowed"] is False
    response = client.get("/api/sessions/s/package.zip")
    assert response.status_code == 200, response.text[:300]
    with zipfile.ZipFile(io.BytesIO(response.content)) as archive:
        assert json.loads(archive.read("report.json")) == report
        assert all("raw.csv" not in name for name in archive.namelist())
        for token in forbidden:
            assert token not in json.dumps(report["findings_and_figures"])
            assert all(token not in name for name in archive.namelist())
            for name in ("summary.md", "report.html", "MANIFEST.json"):
                assert token.encode() not in archive.read(name)
    return dict(report)


def _committed_feature(owner: Owner) -> ExecutionResult:
    """Use a real one-feature continuous contrast with the same positive finding identity."""
    (owner.workspace / "expression.csv").write_text(
        "gene_id,S0,S1,S2,S3,S4,S5,S6,S7\nCOMMITTED_FEATURE,1.1,1.2,1.3,1.4,3.1,3.2,3.3,3.4\n"
    )
    (owner.workspace / "units.csv").write_text(
        "sample_id,donor_id,arm\n" + "".join(f"S{i},D{i},{i // 4}\n" for i in range(8))
    )
    executor = RuntimeExecutor(
        workspace=owner.workspace,
        ledger=owner.ledger,
        dag=owner.dag,
        policy=owner.policy,
        tier1_handlers=owner.ops.build_handlers(),
    )
    run = executor.execute_tier1(
        _request(
            "bulk_de",
            parameters=dict(
                expression="expression.csv",
                metadata="units.csv",
                measurement_class="continuous_normalized",
                formula="~ arm",
                target_term="arm",
                unit_column="donor_id",
            ),
        )
    )
    assert run.status == "completed", run.error
    return run


def _assert_inconclusive(owner: Owner, client: TestClient, error: str) -> None:
    """U03 rejects contradictory chronology. U04 fences the entire package."""
    with pytest.raises(ValueError, match=error):
        owner.ops.audit_forking_paths("s")
    for endpoint in ("report", "package.zip"):
        response = client.get(f"/api/sessions/s/{endpoint}")
        assert response.status_code == 409
        assert response.json() == {
            "ok": False,
            "error_code": "CUSTODY_INCONCLUSIVE",
            "clinical_release_allowed": False,
        }


def test_late_failure_and_rejected_authority_after_unrelated_seal(
    owner: Owner, client: TestClient
) -> None:
    labels = iter(("REJECTED_FEATURE", "FAILED_FEATURE", "COMMITTED_FEATURE"))
    tables: list[str] = []

    def handler() -> dict[str, Any]:
        label = next(labels)
        aid, _, digest = owner.ops.save_result_table(
            "bulk_de",
            [dict(feature_id=label, effect=2.0, p_value=0.01, q_value=0.01, status="estimated")],
            parents=(("raw", "bulk_de_input"),),
        )
        tables.append(aid)
        if label == "FAILED_FEATURE":
            raise ValueError("late synthetic failure")
        return dict(
            table_id=aid,
            table_sha256=digest,
            input_artifact_ids=["raw"],
            evidence_tier="L2" if label == "REJECTED_FEATURE" else "L1",
        )

    executor = RuntimeExecutor(
        workspace=owner.workspace,
        ledger=owner.ledger,
        dag=owner.dag,
        policy=owner.policy,
        tier1_handlers={"bulk_de": handler, "matrix_audit": lambda: {"audit": True}},
    )
    request = _request("bulk_de", input_artifact_ids=("raw",))
    with pytest.raises((ValueError, PermissionError), match="retired"):
        executor.execute_tier1(request)
    failed = executor.execute_tier1(request)
    assert failed.status == "failed"
    _seal_audit(owner, executor)
    assert len(tables) == 2
    for aid in tables:
        with pytest.raises((PermissionError, KeyError)):
            owner.ops.resolve_artifact(aid, session_id="s")
        assert client.get(f"/api/sessions/s/table/{aid}").status_code in (404, 409)
    assert client.get("/api/sessions/s/table/raw?format=csv").status_code == 200
    detail = client.get("/api/sessions/s").json()
    assert [a["artifact_id"] for a in detail["artifacts"]] == ["raw"]
    forbidden = [*tables, "REJECTED_FEATURE", "FAILED_FEATURE"]
    report = _package(client, forbidden)
    assert report["kpis"]["outcome"] == "Completed" and report["key_findings"] == []
    assert report["findings_and_figures"]["tables"] == []
    assert failed.run_id in {
        r["run_id"] for r in report["findings_and_figures"]["execution_diagnostics"]
    }
    unbound = executor.execute_tier1(request)
    assert unbound.status == "completed"
    assert _package(client, forbidden)["key_findings"] == []
    assert client.get(f"/api/sessions/s/table/{tables[2]}").status_code == 409
    good = _committed_feature(owner)
    report = _package(client, forbidden)
    (finding,) = report["key_findings"]
    assert finding["label"] == "COMMITTED_FEATURE" and finding["source_run_id"] == good.run_id
    assert finding["source_artifact_id"] == good.payload["table_id"]
    assert finding["source_artifact_id"] != tables[2]
    assert owner.ledger.verify_chain()[0] and owner.dag.verify_root()[0]


def test_orphan_and_descendant_cannot_borrow_completed_run(
    owner: Owner, client: TestClient
) -> None:
    executor = RuntimeExecutor(
        workspace=owner.workspace,
        ledger=owner.ledger,
        dag=owner.dag,
        policy=owner.policy,
        tier1_handlers={"matrix_audit": lambda: {"audit": True}},
    )
    rid = _seal_audit(owner, executor)
    clean = _package(client, ["UNBOUND_LABEL", "research_findings.csv"])
    assert clean["kpis"]["outcome"] == "Completed" and not clean["key_findings"]
    path = owner.workspace / "research_findings.csv"
    path.write_text("metric,value\nUNBOUND_LABEL,1\n")
    owner.ops.register_derived_artifact(
        session_id="s",
        artifact_id="orphan",
        path=path,
        fmt="csv",
        source_lane="tier1_curated",
        metadata={"run_id": rid},
    )
    with owner.ledger.transaction() as conn:
        add_dependency_edge(
            conn,
            session_id="s",
            source_kind="run",
            source_id=rid,
            target_kind="artifact",
            target_id="orphan",
        )
    owner.ops.register_derived_artifact(
        session_id="s",
        artifact_id="child",
        path=path,
        fmt="png",
        source_lane="export",
        measurement_class="plot_spec",
        metadata={"source_artifact_id": "orphan"},
        parents=(("orphan", "plot_source"),),
    )
    for ref in ("orphan", "child", path.name):
        with pytest.raises(PermissionError, match="committed"):
            owner.ops.resolve_input_artifact(ref, session_id="s")
    assert client.get(f"/api/sessions/s/runs/{rid}/code").json()["output_artifacts"] == []
    if hasattr(owner.ledger, "verify_workspace") and hasattr(
        owner.ops, "_first_output_registration"
    ):
        _assert_inconclusive(owner, client, "Missing or late output registration")
    else:
        assert not _package(client, ["UNBOUND_LABEL", "research_findings.csv"])["key_findings"]
        assert owner.ledger.verify_chain()[0]


def test_harvest_pending_failed_digest_and_valid(owner: Owner, client: TestClient) -> None:
    executor = RuntimeExecutor(
        workspace=owner.workspace,
        ledger=owner.ledger,
        dag=owner.dag,
        policy=owner.policy,
    )
    req = _request("tier2_exploratory", inline_code="print(1)", input_artifact_ids=("raw",))
    rejected = []
    for rid in ("failed", "digest", "parent", "valid"):
        harvest = owner.workspace / rid
        harvest.mkdir()
        (harvest / "research_findings.csv").write_text(f"metric,value\n{rid}_metric,5\n")
        outputs = executor._register_harvested_outputs(
            session_id="s",
            run_id=rid,
            branch_id="s:main",
            harvest_dir=harvest,
            input_artifact_ids=() if rid == "parent" else ("raw",),
        )
        aid = outputs[0]["artifact_id"]
        with pytest.raises(PermissionError, match="committed"):
            owner.ops.resolve_table(aid, session_id="s")
        if rid == "digest":
            outputs[0]["sha256"] = "0" * 64
        plan_id = f"plan_{rid}"
        plan = _canonical_plan_body(req, plan_id=plan_id)
        plan["code_sha256"] = sha256_bytes(b"print(1)")
        executor._record_run(
            request=req,
            run_id=rid,
            plan_id=plan_id,
            plan_sha256=sha256_json(plan),
            auto_plan_body=plan,
            calibration_status="uncalibrated_L1",
            status="failed" if rid == "failed" else "completed",
            backend="oci",
            evidence_tier="none" if rid == "failed" else "L1",
            payload={"harvested_outputs": outputs},
            error="failure" if rid == "failed" else None,
        )
        if rid != "valid":
            rejected.extend([aid, f"{rid}_metric"])
            assert client.get(f"/api/sessions/s/table/{aid}").status_code == 409
            assert client.get(f"/api/sessions/s/runs/{rid}/code").json()["output_artifacts"] == []
        else:
            assert client.get(f"/api/sessions/s/table/{aid}").status_code == 200
    report = _package(client, rejected)
    assert [f["label"] for f in report["key_findings"]] == ["valid_metric"]
    assert report["kpis"]["failed_runs"] == 1
    assert owner.ledger.verify_chain()[0]


def test_private_uploaded_de_is_an_input_not_a_finding(tmp_path: Path) -> None:
    ws = tmp_path / "ws"
    init_workspace_policy(ws, "private_offline")
    rt = StudioRuntime(workspace=ws)
    try:
        rt.ledger.create_session(session_id="s", title="Uploaded", workspace_mode="private_offline")
        origin = "http://127.0.0.1:8765"
        with TestClient(create_studio_app(rt), base_url=origin, headers={"Origin": origin}) as c:
            assert c.post(
                "/api/bootstrap", json={"code": rt.issue_bootstrap_code(origin)}
            ).is_success
            raw = b"feature_id,effect,p_value,q_value\nORIGINAL,2.3,0.01,0.03\n"
            upload = c.post(
                "/api/sessions/s/upload", headers={"x-filename": "original.csv"}, content=raw
            )
            assert upload.status_code == 200, upload.text
            aid = upload.json()["artifact_id"]
            assert rt.ops.resolve_artifact(aid, session_id="s")[0].read_bytes() == raw
            assert c.get(f"/api/sessions/s/table/{aid}?format=csv").is_success
            report = _package(c, ["ORIGINAL"])
            assert report["key_findings"] == []
            assert report["data_and_design"]["datasets"][0]["artifact_id"] == aid
            plot = c.post("/api/sessions/s/export", json={"artifact_id": aid, "format": "svg"})
            assert plot.status_code == 200, plot.text
            assert c.get(f"/api/sessions/s/figures/{plot.json()['artifact_id']}").is_success
    finally:
        rt.close()


def test_curated_receipt_requires_matching_session_run_and_digest(
    owner: Owner, client: TestClient
) -> None:
    owner.ledger.create_session(
        session_id="other", title="Separate", workspace_mode=owner.policy.workspace_mode
    )
    valid = _committed_feature(owner)
    aid = valid.payload["table_id"]
    assert client.get(f"/api/sessions/other/table/{aid}").status_code == 404
    assert client.get(f"/api/sessions/s/table/{aid}").status_code == 200
    clean = _package(client, [])
    assert [f["source_run_id"] for f in clean["key_findings"]] == [valid.run_id]
    cases = iter(("session", "run", "digest"))

    def handler() -> dict[str, Any]:
        case = next(cases)
        meta = {"session_id": "other"} if case == "session" else {}
        if case == "run":
            meta["run_id"] = "unrelated"
        aid, _, digest = owner.ops.save_result_table(
            "bulk_de",
            [dict(feature_id=case, effect=1.0, p_value=0.1, q_value=0.1, status="estimated")],
            extra_metadata=meta,
            parents=(("raw", "bulk_de_input"),),
        )
        return dict(
            table_id=aid,
            table_sha256="0" * 64 if case == "digest" else digest,
            input_artifact_ids=["raw"],
        )

    executor = RuntimeExecutor(
        workspace=owner.workspace,
        ledger=owner.ledger,
        dag=owner.dag,
        policy=owner.policy,
        tier1_handlers={"bulk_de": handler},
    )
    request = _request("bulk_de", input_artifact_ids=("raw",))
    rejected = []
    for _ in range(3):
        run = executor.execute_tier1(request)
        assert run.status == "completed"
        aid = run.payload["table_id"]
        rejected.append(aid)
        with pytest.raises(PermissionError, match="committed"):
            owner.ops.resolve_artifact(aid, session_id="s")
    if hasattr(owner.ledger, "verify_workspace") and hasattr(
        owner.ops, "_first_output_registration"
    ):
        _assert_inconclusive(owner, client, "Unbound output registration")
    else:
        report = _package(client, rejected)
        assert [f["source_run_id"] for f in report["key_findings"]] == [valid.run_id]
        assert owner.ledger.verify_chain()[0]
