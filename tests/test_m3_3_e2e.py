"""M3-3 integration checks at the daemon, authority and package boundaries."""

import json
from urllib.parse import urlsplit

import pytest

from devbench.analysis.thesis_synthesis import verify_thesis_package
from devbench.mcp.server import dispatch
from devbench.platform.plugin_jobs import digest
from tests.test_adr31_literature_broker import crossref, epmc
from tests.test_adr33_url_elicitation import _wire
from tests.test_m3_2_e2e import _assess_null, _call, _fit, _primary
from tests.test_mcp_13_tool_control_plane import NAMES, control
from tests.test_mcp_literature import transport
from tests.test_research_daemon import _admission, _daemon, _http

__all__ = ["control", "transport"]
pytestmark = pytest.mark.wal


def _manage(ctx, sid, action, **fields):
    return dispatch(
        ctx,
        NAMES[9],
        {
            "action": action,
            "session_id": sid,
            "expected_revision": ctx.session(sid)["revision"],
            **fields,
        },
    ).structuredContent


def test_completed_package_and_late_notice(control, monkeypatch, transport):
    sid, diag, primary, review = _primary(control, monkeypatch)
    assert review["status"] == "passed"
    fit, outcome = _fit(control, sid, primary)
    _assess_null(control, sid, diag, primary)
    control.offline_only = False
    control.config["literature_provider"] = "europe_pmc"
    _, replies = transport
    doi = "10.1234/study"
    paper = epmc({"doi": doi, "title": "Synthetic study"})
    replies.extend([(200, paper), (200, crossref(doi))])
    corpus = _call(
        control,
        sid,
        "query_literature",
        phase="post_evidence",
        query="synaptic expression",
        evidence_binding={"run_id": fit["run_id"], "receipt_sha256": digest(fit)},
    )
    sha = corpus["literature_records"][0]["snapshot_sha256"]
    result = _call(
        control, sid, "request_critic_review", aim_id="aim", gate=2, outcome=outcome
    )
    assert result["status"] == "passed", result
    _call(control, sid, "record_outcome", aim_id="aim", outcome=outcome)
    # Keep a failed scheduler attempt for an independent diagnostic plan.
    from uuid import uuid4

    from devbench.mcp.receipts import seal_terminal

    with control.authority.daemon_transaction() as db:
        unused = db.execute(
            """SELECT plan_id,plan_sha256 FROM mcp_frozen_plans p WHERE session_id=?
              AND NOT EXISTS(SELECT 1 FROM scientific_daemon_runs r
                             WHERE r.plan_id=p.plan_id)
              ORDER BY rowid LIMIT 1""",
            (sid,),
        ).fetchone()
        assert unused is not None
        failed = uuid4().hex
        db.execute(
            """INSERT INTO scientific_daemon_runs(run_id,session_id,plan_id,plan_sha256,
              profile,pool,memory_mb,deadline_sec,status,started_at,updated_at,cleanup_state)
              VALUES(?,?,?,?,'fixture','cpu',100,10,'failed',1,2,'confirmed')""",
            (failed, sid, *unused),
        )
        row = db.execute(
            "SELECT * FROM scientific_daemon_runs WHERE run_id=?", (failed,)
        ).fetchone()
        seal_terminal(control.authority, db, row)
    package = _call(
        control, sid, "build_research_package", spec={"outcome": "completed"}
    )
    root = (
        control.workspace / "research-packages" / sid / package["package_root_sha256"]
    )
    assert verify_thesis_package(root, root.name)["valid"]
    manifest = json.loads((root / "provenance_manifest.json").read_bytes())
    assert manifest["format"] == "devbench.adaptive-thesis/2"
    assert not manifest["clinical_release_allowed"]
    assert manifest["failed_attempts_preserved"] >= 1
    for name in ["critic_reviews", "benchmark_comparisons", "falsification_probes"]:
        assert (root / f"diagnostics/{name}.json").is_file()
    assert (
        json.loads((root / "literature/literature_comparison.json").read_bytes())[
            "snapshots"
        ][0]["snapshot_sha256"]
        == sha
    )
    # An independent acquisition supplies the later notice without touching the fit.
    replies.append(
        (200, epmc({"doi": doi, "isRetracted": "Y", "title": "Synthetic study"}))
    )
    _call(
        control, sid, "query_literature", phase="pre_study", query="publication status"
    )
    conflict = _manage(
        control, sid, "build_research_package", spec={"outcome": "completed"}
    )
    assert conflict["reason"] == "literature_corpus_source_retracted"
    with control.authority.daemon_transaction() as db:
        rows = db.execute(
            "SELECT edge_use FROM dependency_edges WHERE lineage_id=? AND source_id=?",
            (sid, "basis:literature:" + sha),
        ).fetchall()
        assert rows and {r[0] for r in rows} == {"claim"}
        from devbench.engine.epistemic_graph import invalidation_record
        from devbench.platform.adaptive_workflow import AdaptiveWorkflow

        assert (
            invalidation_record(db, sid, "artifact", "thesis-package-" + root.name)[
                "record"
            ]["state"]["use"]
            == "claim"
        )
        state = AdaptiveWorkflow(control.authority.ledger, sid)._state(db)
        assert not any(
            reason == "literature_corpus_source_retracted"
            for reason in state.tombstones.values()
        )
        assert (
            db.execute(
                "SELECT cleanup_state FROM scientific_daemon_runs WHERE run_id=?",
                (fit["run_id"],),
            ).fetchone()[0]
            == "confirmed"
        )


def test_single_use_studio_exchange_on_live_listener(workspace_tmp_path):
    with _daemon(workspace_tmp_path) as (_, inputs, metadata):
        path = inputs / "SYNTHETIC_PRIVATE_SENTINEL.csv"
        path.write_text("gene,PRIVATE_COLUMN\nPRIVATE_VALUE,1\n")
        entry = _admission(path, "private")["input"]
        entry.pop("investigation_role")
        with _wire(metadata["socket_path"], True) as (send, stream):
            send(
                {
                    "jsonrpc": "2.0",
                    "id": 7,
                    "method": "tools/call",
                    "params": {
                        "name": "inspect_inputs",
                        "arguments": {"inputs": [entry]},
                    },
                }
            )
            prompt = json.loads(stream.readline())
            assert prompt[
                "method"
            ] == "elicitation/create" and "PRIVATE" not in json.dumps(prompt)
            link = urlsplit(prompt["params"]["url"])
            assert link.path == "/handoff" and not link.query
            origin = metadata["http_url"].rstrip("/")
            assert _http(origin, "/handoff")[0] == 200
            body = json.dumps({"code": link.fragment})
            headers = {
                "Origin": "http://foreign.invalid",
                "Content-Type": "application/json",
            }
            assert (
                _http(
                    origin,
                    "/api/studio/handoff",
                    method="POST",
                    body=body,
                    headers=headers,
                )[0]
                == 403
            )
            headers["Origin"] = origin

            def exchange():
                return _http(
                    origin,
                    "/api/studio/handoff",
                    method="POST",
                    body=body,
                    headers=headers,
                )

            status, reply_headers, reply = exchange()
            assert (status, json.loads(reply)) == (200, {"status": "redeemed"})
            assert "Set-Cookie" not in reply_headers and exchange()[0] == 403
            send({"jsonrpc": "2.0", "id": prompt["id"], "result": {"action": "accept"}})
            assert (
                json.loads(stream.readline())["result"]["structuredContent"]["category"]
                == "private_data_local_studio_only"
            )


def test_two_aim_release_is_numerically_replayed(workspace_tmp_path):
    from devbench.analysis.thesis_replay import replay_thesis_package
    from devbench.analysis.thesis_synthesis import (
        ThesisSynthesisSpec,
        write_thesis_package,
    )
    from tests.test_adr32_joint_multiplicity_v2 import _exercise_accepted_release

    def verify_release(flow, executor, release):
        root = workspace_tmp_path / "joint-thesis"
        spec = ThesisSynthesisSpec.model_validate(
            {
                "question": "Do the two synthetic cohorts support a condition effect?",
                "outcome": "partial",
                "package_mode": "general_research",
                "expected_revision": flow.status()["revision"],
                "discovery_threshold": release.fdr,
                "fields": {
                    "gene_statistics": {
                        "step_id": "fit",
                        "port": "result",
                        "projection": "tier_a_gene_statistics",
                    }
                },
            }
        )
        seal = write_thesis_package(
            root,
            flow,
            spec,
            open_artifact=executor.open_output,
            tier_a_executor=executor,
        )
        manifest = json.loads((root / "provenance_manifest.json").read_bytes())
        assert (
            manifest["cross_aim_bh"][release.receipt_sha256()]["plan"]["procedure"]
            == "BY"
        )
        result = replay_thesis_package(
            root,
            seal["root_sha256"],
            output=workspace_tmp_path / "repeat",
            input_root=executor.training.root,
            allow_data_execution=True,
        )
        assert result["cross_aim_bh"][release.receipt_sha256()] == {
            aid: a.sha256 for aid, a in release.outputs.items()
        }

    _exercise_accepted_release(workspace_tmp_path, on_release=verify_release)


@pytest.mark.parametrize(
    ("procedure", "size"), [("BH", 33), ("BY", 2), ("holm", 2), ("stageR_OFDR", 2)]
)
def test_native_multi_aim_pool_freezes_dispatches_releases_and_revokes(
    control, monkeypatch, procedure, size
):
    from uuid import uuid4

    from devbench.core.joint_bh import JointBHMember, JointBHPlan, JointBHSpecification
    from devbench.engine.epistemic_graph import propagate_invalidation
    from devbench.mcp.joint_multiplicity import kernel_parameters_identity
    from tests.test_m3_2_e2e import _cohort_aim
    from tests.test_mcp_13_tool_control_plane import _ok
    from tests.test_research_daemon import _audit_plan

    first = _cohort_aim(control, "B7", large=procedure == "BY")
    sid = first[0]["session_id"]
    cohorts = [first, _cohort_aim(control, "B5", sid)]
    cohorts.extend(
        _cohort_aim(control, "B7", sid, aim_id=f"cohort-{i:02d}")
        for i in range(2, size)
    )
    specs, members = {}, []
    for reg, aim in cohorts:
        ref = reg["artifact"]
        request = {
            **_audit_plan(reg),
            "kernel": {
                "kernel_id": "synthetic-calibrated-fit",
                "version": "1",
                "parameters": {
                    "biological_unit_column": "donor_id",
                    "condition_column": "arm",
                    "numerator": "B",
                    "denominator": "A",
                },
            },
            "review_design": {
                "metadata_artifact_id": ref["artifact_id"],
                "formula": "~arm",
                "biological_unit": "donor_id",
                "contrast": {"factor": "arm", "numerator": "B", "denominator": "A"},
            },
        }
        spec = JointBHSpecification(
            operation_id="synthetic-calibrated-fit",
            analysis_family=aim.research_spec.inference_class,
            feature_ids=("g1", "g2"),
            source_parameters_sha256=kernel_parameters_identity(request),
        )
        specs[aim.aim_id] = spec
        members.append(
            JointBHMember.from_specification(
                aim.aim_id, spec, step_id="plugin-" + uuid4().hex
            )
        )
    parents = None
    if procedure == "stageR_OFDR":
        parents = [
            {
                "parent_id": m.aim_id,
                "omnibus": {"aim_id": m.aim_id, "feature_id": "g1"},
                "children": [{"aim_id": m.aim_id, "feature_id": "g2"}],
            }
            for m in members
        ]
    joint = JointBHPlan(
        format="devbench.thesis-joint-bh/2",
        family_id="primary-cohorts",
        fdr=0.05,
        procedure=procedure,
        parents=parents,
        dependence="arbitrary_or_negative" if procedure == "BY" else "independence",
        dependence_rationale="Related endpoints.",
        members=tuple(members),
    )
    for _, aim in cohorts:
        definition = aim.model_dump(mode="json")
        definition["multiplicity"] = {
            "family_id": joint.family_id,
            "fdr": joint.fdr,
            "hypotheses_sha256": joint.sha256(),
            "adjustment": procedure,
            "aim_ids": joint.aim_ids,
        }
        _call(control, sid, "propose_aim", definition=definition)
    _call(control, sid, "freeze_joint_bh", plan=joint.model_dump(mode="json"))
    receipts = []
    for i, (reg, aim) in enumerate(cohorts):
        _call(control, sid, "approve_aim", aim_id=aim.aim_id)
        _, diag, primary, review = _primary(
            control,
            monkeypatch,
            aim.research_spec.inference_class,
            external_sid=sid if i else None,
            approved=(reg, aim),
            joint_specification=specs[aim.aim_id].model_dump(mode="json"),
        )
        assert review["status"] == "passed", review
        if not i:
            receipt, outcome = _fit(control, sid, primary)
        else:
            from devbench.mcp.epistemic_guards import enter_confirmatory
            from tests.test_m3_2_e2e import _output

            with control.authority.daemon_transaction() as db:
                enter_confirmatory(control.authority, db, primary, digest(primary))
            rows = [
                {
                    "gene_id": "g1",
                    "p_value": None,
                    "q_value": None,
                    "log2fc": None,
                    "estimate_status": "not_estimable",
                },
                {
                    "gene_id": "g2",
                    "p_value": 0.8,
                    "q_value": 1.0,
                    "log2fc": 0.1,
                    "estimate_status": "estimated",
                },
            ]
            receipt, evidence = _output(control, primary, rows, fitted=True)
            outcome = {
                "status": "no_significant_finding",
                "rationale": "No discoveries in this synthetic contrast.",
                "uncertainty": "Eight donors limit sensitivity to small effects.",
                "evidence": [evidence],
            }
        receipts.append((receipt, outcome, primary, diag))
        result = _ok(
            control, NAMES[8], {"session_id": sid, "run_id": receipt["run_id"]}
        )
        assert result["outputs"] == {} and result["summary_tables"] == []
        if i == 0:
            held = _manage(control, sid, "release_joint_bh", family_id=joint.family_id)
            assert held.get("error")
    released = _call(control, sid, "release_joint_bh", family_id=joint.family_id)
    for receipt, outcome, primary, diag in receipts:
        _assess_null(control, sid, diag, primary)
        view = _ok(control, NAMES[8], {"session_id": sid, "run_id": receipt["run_id"]})
        ref = view["outputs"]["pooled"]
        assert (
            view["joint_release_sha256"] == released["joint_bh_state"]["receipt_sha256"]
        )
        from pathlib import Path

        import pyarrow.parquet as pq

        path = Path(control.artifact(sid, ref["artifact_id"], ref["sha256"])["path"])
        qs = pq.read_table(path, columns=["q_value"])["q_value"].to_pylist()
        discoveries = any(q is not None and q <= joint.fdr for q in qs)
        outcome.update(
            status="supported" if discoveries else "no_significant_finding",
            rationale="The pooled contrast differed."
            if discoveries
            else "No discoveries in the pooled contrast.",
        )
        outcome["evidence"] = [
            {
                "step_id": "plugin-" + primary["plan_id"],
                "receipt_sha256": view["joint_release_sha256"],
                "artifact_sha256": ref["sha256"],
            }
        ]
        adjudicated = _call(
            control,
            sid,
            "request_critic_review",
            aim_id=primary["aim_id"],
            gate=2,
            outcome=outcome,
        )
        assert adjudicated["status"] == "passed", adjudicated
        _call(
            control,
            sid,
            "record_outcome",
            aim_id=primary["aim_id"],
            outcome=outcome,
            power_or_mde_note="Eight donors limit sensitivity to small effects.",
        )
    pkg = _call(control, sid, "build_research_package", spec={"outcome": "completed"})
    root = control.workspace / "research-packages" / sid / pkg["package_root_sha256"]
    assert verify_thesis_package(root, root.name)["valid"]
    assert len(list((root / "results/cross_aim_bh").glob("*.parquet"))) >= 2
    manifest = json.loads((root / "provenance_manifest.json").read_bytes())
    assert manifest["negative_aim_families"]["replicate"][0]["tested_hypotheses"] == 1
    if procedure == "BY":
        pointers = manifest["external_large_artifacts"]
        assert any(row["sha256"] == first[0]["artifact"]["sha256"] for row in pointers)
    stored = manifest["cross_aim_bh"][released["joint_bh_state"]["receipt_sha256"]]
    assert len(stored["sources"]) == size and stored["attempted_hypotheses"] == 2 * size

    _repeat_synthetic_pool(control, root, receipts, stored)
    with control.authority.daemon_transaction() as db:
        m = members[0]
        propagate_invalidation(
            db, sid, [("step", m.step_id, "compute")], "qc-mask-revised"
        )
    current = _manage(control, sid, "release_joint_bh", family_id=joint.family_id)
    assert current.get("error")


def _repeat_synthetic_pool(ctx, root, receipts, release):
    """Re-run the two deterministic fixture fits, then use the real pool replay."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    from devbench.mcp.package_replay import _replay_pools

    destination = ctx.workspace.parent / "native-repeat"
    destination.mkdir()
    rebuilt = {}
    for receipt, _, plan, _ in receipts:
        if plan["aim_id"] == "aim":
            rows = [
                {"gene_id": "g1", "p_value": 0.001, "q_value": 0.002, "log2fc": 1.0},
                {"gene_id": "g2", "p_value": 0.8, "q_value": 0.8, "log2fc": 0.1},
            ]
        else:
            rows = [
                {
                    "gene_id": "g1",
                    "p_value": None,
                    "q_value": None,
                    "log2fc": None,
                    "estimate_status": "not_estimable",
                },
                {
                    "gene_id": "g2",
                    "p_value": 0.8,
                    "q_value": 1.0,
                    "log2fc": 0.1,
                    "estimate_status": "estimated",
                },
            ]
        path = destination / (plan["plan_id"] + ".parquet")
        pq.write_table(pa.Table.from_pylist(rows), path)
        rebuilt[receipt["run_id"]] = (plan, receipt, {"result": (path, "parquet")})
    with pytest.raises(ValueError, match="lacks an accepted member"):
        _replay_pools(root, destination, {})
    computed = _replay_pools(root, destination, rebuilt)
    assert list(computed.values()) == [
        {aid: ref["sha256"] for aid, ref in release["outputs"].items()}
    ]


@pytest.mark.parametrize("origin", ["ai_critic_review", "panel_with_replication"])
def test_sealed_claim_tier(control, monkeypatch, origin):
    from tests.test_m3_2_e2e import _adjudicated_study

    def check(ctx, sid, released):
        seal = _call(ctx, sid, "build_research_package", spec={"outcome": "completed"})
        root = ctx.workspace / "research-packages" / sid / seal["package_root_sha256"]
        assert verify_thesis_package(root, root.name)["valid"]
        manifest = json.loads((root / "provenance_manifest.json").read_bytes())
        tier = manifest["claim_summary"]
        assert tier["highest_claim_tier"] == released["claim_tier"]
        assert tier["ai_critic_verified"] is (origin == "ai_critic_review")
        assert tier["scientifically_supported_L3"] is (
            origin == "panel_with_replication"
        )
        assert (
            tier["clinically_validated_L4"]
            is manifest["clinical_release_allowed"]
            is False
        )

    _adjudicated_study(control, monkeypatch, origin, check)


@pytest.mark.parametrize("swept", [False, True])
def test_native_fit_cannot_be_reused_for_late_family(control, monkeypatch, swept):
    from uuid import uuid4

    from devbench.core.joint_bh import JointBHMember, JointBHPlan, JointBHSpecification
    from devbench.engine.workflow_operations import OperationConflict
    from devbench.mcp.joint_multiplicity import kernel_parameters_identity
    from devbench.platform.thesis_joint_bh import _require_prospective_daemon
    from tests.test_m3_2_e2e import _freeze, _output
    from tests.test_mcp_13_tool_control_plane import _ok
    from tests.test_research_daemon import _audit_plan

    path = control.input_root / "matrix.csv"
    path.write_text("gene,S1,S2\na,1,3\n")
    reg = _ok(control, NAMES[2], _admission(path))
    from tests.test_m3_2_e2e import _kernel_pins

    _kernel_pins(monkeypatch)
    req = {
        **_audit_plan(reg),
        "kernel": {
            "kernel_id": "synthetic-calibrated-fit",
            "version": "1",
            "parameters": {"threshold": 0.01},
        },
    }
    if swept:
        req["sweep_spec"] = {
            "kind": "parameter_grid",
            "parameter_sets": [{"threshold": 0.05}],
        }
    plan = _freeze(control, req)
    _output(control, plan, {"rows": 2})
    actual = {
        **plan,
        "kernel": {
            **plan["kernel"],
            "parameters": {"threshold": 0.05 if swept else 0.01},
        },
    }
    native = kernel_parameters_identity(actual)
    specs = [
        JointBHSpecification(
            operation_id=plan["kernel"]["kernel_id"],
            analysis_family="B1",
            source_parameters_sha256=s,
            feature_ids=("a",),
        )
        for s in (native, "0" * 64)
    ]
    members = [
        JointBHMember.from_specification(aim, spec, step_id="plugin-" + uuid4().hex)
        for aim, spec in zip(["a", "b"], specs, strict=True)
    ]
    prospective = JointBHPlan(
        format="devbench.thesis-joint-bh/2",
        family_id="late",
        procedure="BH",
        dependence="independence",
        dependence_rationale="Synthetic panel",
        fdr=0.05,
        members=tuple(members),
    )
    with (
        control.authority.daemon_transaction() as db,
        pytest.raises(OperationConflict, match="before a member fit"),
    ):
        _require_prospective_daemon(db, reg["session_id"], prospective)


def test_completed_package_transitions_e6_aims_to_done_and_preserves_tiers(
    control, monkeypatch
):
    from tests.test_m3_2_e2e import _adjudicated_study

    def check(ctx, sid, released):
        seal = _call(ctx, sid, "build_research_package", spec={"outcome": "completed"})
        assert seal["status"] == "built"
        state = dispatch(
            ctx, "list_investigation_state", {"session_id": sid}
        ).structuredContent
        assert state["epistemic_state"] == "DONE"
        aim_states = {
            row["aim"]["aim_id"]: row["aim"] for row in state["epistemic_aim_states"]
        }
        assert aim_states["aim"]["epistemic_state"] == "DONE"
        assert aim_states["aim"]["claim_tier"] == released["claim_tier"]
        row = ctx.authority.daemon_read(
            lambda db: db.execute(
                "SELECT epistemic_state,claim_tier,ai_critic_verified,"
                "l3_corroboration_basis FROM aim_epistemic_state "
                "WHERE lineage_id=? AND aim_id='aim'",
                (sid,),
            ).fetchone()
        )
        assert row["epistemic_state"] == "DONE"
        assert row["claim_tier"] == released["claim_tier"]
        from devbench.platform.adaptive_workflow import AdaptiveWorkflow

        assert AdaptiveWorkflow(ctx.authority.ledger, sid).stopping_condition() == {
            "condition": "S1",
            "status": "completed",
        }

    _adjudicated_study(control, monkeypatch, "panel_with_replication", check)


def test_legacy_aim_epistemic_state_schema_reads_inertly_and_upgrades_on_write(
    workspace_tmp_path,
):
    from devbench.engine.scientific_authority import (
        _LEGACY_AIM_STATE_SQL,
        EPISTEMIC_SCHEMA,
        ScientificAuthority,
        check_schema,
    )
    from devbench.engine.workflow_operations import WorkflowOperationLedger

    path = workspace_tmp_path / "legacy-epistemic.sqlite3"
    ledger = WorkflowOperationLedger(path, scientific=True)
    with ledger._database() as db:
        db.execute("DROP TABLE aim_epistemic_state")
        db.execute(_LEGACY_AIM_STATE_SQL)
        db.execute(
            """INSERT INTO aim_epistemic_state(
                lineage_id,aim_id,aim_version,inference_class,epistemic_state,
                claim_tier,updated_revision
            ) VALUES ('study','aim-1',1,'B1','E6','L1_execution_verified',1)"""
        )

    readonly = WorkflowOperationLedger(path, readonly=True)
    assert readonly._read(check_schema) is True
    assert (
        readonly._read(
            lambda db: db.execute(
                "SELECT sql FROM sqlite_master WHERE name='aim_epistemic_state'"
            ).fetchone()[0]
        )
        == _LEGACY_AIM_STATE_SQL
    )

    authority = ScientificAuthority(WorkflowOperationLedger(path))
    with authority.daemon_transaction() as db:
        assert (
            db.execute(
                "SELECT sql FROM sqlite_master WHERE name='aim_epistemic_state'"
            ).fetchone()[0]
            == EPISTEMIC_SCHEMA["aim_epistemic_state"]
        )
        db.execute(
            "UPDATE aim_epistemic_state SET epistemic_state='DONE' "
            "WHERE lineage_id='study' AND aim_id='aim-1'"
        )
        assert (
            db.execute(
                "SELECT epistemic_state FROM aim_epistemic_state "
                "WHERE lineage_id='study' AND aim_id='aim-1'"
            ).fetchone()[0]
            == "DONE"
        )


def test_partial_package_does_not_transition_e6_to_done_and_exploratory_completed_does(
    control,
):
    from tests.test_control_plane_studio import (
        _admit_csv,
        _freeze_tier2,
        _insert_completed_run,
    )

    admitted = _admit_csv(control, control.input_root, filename="explore_done.csv")
    sid = admitted["session_id"]
    proposed = _call(
        control,
        sid,
        "propose_aim",
        definition={
            "aim_id": "exp-aim",
            "kind": "exploratory",
            "question": "Describe marker profiles",
            "estimand": "Mean expression",
        },
    )
    assert proposed["status"] == "recorded"
    frozen = _freeze_tier2(control, admitted, objective="Exploratory marker summary")
    with control.authority.daemon_transaction() as db:
        db.execute(
            "UPDATE aim_epistemic_state SET epistemic_state='E2' "
            "WHERE lineage_id=? AND aim_id='exp-aim'",
            (sid,),
        )
    run_info = _insert_completed_run(
        control,
        control.workspace,
        sid,
        frozen["plan_id"],
        frozen["plan_sha256"],
        run_id="7" * 32,
    )
    with control.authority.daemon_transaction() as db:
        db.execute(
            "UPDATE aim_epistemic_state SET epistemic_state='E6',"
            "disposition='provisional_exploratory',claim_tier='L1_execution_verified' "
            "WHERE lineage_id=? AND aim_id='exp-aim'",
            (sid,),
        )
    _call(control, sid, "build_research_package", spec={"outcome": "partial"})
    partial_state = dispatch(
        control, "list_investigation_state", {"session_id": sid}
    ).structuredContent
    assert partial_state["epistemic_aim_states"][0]["aim"]["epistemic_state"] == "E6"
    assert partial_state["epistemic_state"] != "DONE"

    # Omitting outcome auto-resolves to completed when every aim and gate is closed.
    _call(control, sid, "build_research_package", spec={})
    done_state = dispatch(
        control, "list_investigation_state", {"session_id": sid}
    ).structuredContent
    assert done_state["epistemic_aim_states"][0]["aim"]["epistemic_state"] == "DONE"
    assert done_state["epistemic_state"] == "DONE"
    _call(control, sid, "build_research_package", spec={"outcome": "completed"})
    assert run_info["run_id"]


def test_packaging_call_budget_exceeds_default_4_65s_and_sources_deadline_inherits():
    import math
    from time import monotonic

    from devbench.engine.dispatch_deadline import deadline as dispatch_deadline
    from devbench.mcp._sources import deadline as source_deadline
    from devbench.mcp.server import _call_budget

    pkg_inner, pkg_outer = _call_budget(
        "manage_research_aim", {"action": "build_research_package"}
    )
    default_inner, default_outer = _call_budget(
        "manage_research_aim", {"action": "list"}
    )
    other_inner, other_outer = _call_budget("list_investigation_state", {})
    assert pkg_inner == 55.0 and pkg_outer == 58.0
    assert (default_inner, default_outer) == (4.65, 4.85)
    assert (other_inner, other_outer) == (4.65, 4.85)

    # Outside call_tool, source_deadline defaults to ~4.25s; inside it inherits.
    outside = source_deadline() - monotonic()
    assert 3.5 <= outside <= 4.5
    token = dispatch_deadline.set(monotonic() + 55.0)
    try:
        inherited = source_deadline()
        assert math.isfinite(inherited)
        assert 50.0 <= inherited - monotonic() <= 55.5
    finally:
        dispatch_deadline.reset(token)
