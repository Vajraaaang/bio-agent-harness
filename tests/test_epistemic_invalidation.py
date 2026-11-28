"""Synthetic adaptive graph custody, dispatch admission and bounded replay."""

import sqlite3

import pytest

from devbench.engine.workflow_operations import OperationBlocked
from devbench.platform.adaptive_workflow import AdaptiveWorkflow
from devbench.platform.plugin_graph import _register, _registration
from tests.test_investigation_invalidation import (
    Worker,
    artifact,
    digest,
    link,
    make,
    run,
    step,
)

pytestmark = pytest.mark.wal


def test_plugin_registration_and_representation_ancestry_are_in_one_closure(tmp_path):
    flow = make(tmp_path)
    for key in ("workbench-intake", "workbench-exposure", "qc-mask:cohort"):
        flow.record_basis(key, "fact", digest(key))
    flow.register_artifact(
        artifact("normalized", representation_class="size_factor_normalized"),
        basis=("qc-mask:cohort",),
    )
    flow.register_artifact(
        artifact("pc", representation_class="integrated_latent_or_graph"),
        parents=("normalized",),
    )
    flow.insert(step("unrelated"))
    plan = {
        "plan_id": "b" * 32,
        "operation": "matrix_audit",
        "branch_id": "qc-review",
        "branch_kind": "sensitivity",
        "aim_id": "qc-aim",
        "representation_id": "pc",
        "profiles": [{"sha256": digest("source"), "observed": {"file_type": "csv"}}],
        "graph_runtime": {"environment_sha256": digest("runtime")},
    }
    node, sources = _registration(plan)
    _register(flow, node, sources)

    def state():
        return flow._read_projection(flow._state)

    def indexed(db):
        return [
            tuple(row)
            for row in db.execute(
                "SELECT version_id,stale FROM representation_vault WHERE lineage_id="
                "'study' "
                "AND version_id IN ('pc','normalized') ORDER BY version_id"
            )
        ]

    revision = flow.status()["revision"]
    with flow.authority._execution_tx(flow.lineage_id) as db:
        db.execute("""CREATE TEMP TRIGGER fail_projection
                    BEFORE UPDATE ON representation_vault
                      WHEN new.version_id='pc' BEGIN
                        SELECT RAISE(ABORT,'injected'); END""")
        with pytest.raises(sqlite3.IntegrityError, match="injected"):
            flow.record_basis("qc-mask:cohort", "fact", digest("new"), connection=db)
        assert flow.authority._revision(db, flow.lineage_id) == revision
        assert indexed(db) == [("normalized", 0), ("pc", 0)]
    flow.record_basis("qc-mask:cohort", "fact", digest("new"))
    assert state().generations == {"unrelated": 1, node.step_id: 2}
    assert flow._read_projection(indexed) == [("normalized", 1), ("pc", 1)]


@pytest.mark.parametrize(
    "rep", ["integrated_latent_or_graph", "size_factor_normalized"]
)
@pytest.mark.parametrize(
    "operation", ["bulk_de", "bulk_dtu", "scrna_pseudobulk_dreamlet"]
)
def test_dispatch_admits_measurement_ancestry_before_worker(tmp_path, rep, operation):
    flow = make(tmp_path)
    flow.register_artifact(artifact("parent", representation_class=rep))
    flow.register_artifact(
        artifact("child", representation_class="count_1_raw_counts"),
        parents=("parent",),
    )
    node = step("fit", link("counts", "child", immutable=True)).model_dump(mode="json")
    node["profile"]["operations"][0]["operation_id"] = node["operation_id"] = operation
    flow.insert(node)
    assert flow.status()["blocked"]["fit"] == "adaptive_COUNT-1_measurement_history"
    assert flow.authority.attempts("study") == []


@pytest.mark.parametrize("scope", ["full_cohort", "unknown"])
def test_holdout_rejects_inherited_learning_scope(tmp_path, scope):
    flow = make(tmp_path)
    flow.register_artifact(artifact("fitted", learned_scope=scope))
    flow.register_artifact(artifact("projection"), parents=("fitted",))
    flow.insert(
        step("evaluate", link("embedding", "projection", immutable=True), held_out=True)
    )
    assert flow.status()["blocked"]["evaluate"] == (
        "adaptive_held_out_full_cohort_or_unknown_learned_state"
    )


def test_diagnostic_revisit_preserves_comparison_until_donor_swap(tmp_path):
    flow = make(tmp_path)
    flow.record_basis("qc-mask:study", "membership", digest("mask1"))
    flow.record_basis("donor-forensics:study", "fact", digest("mapping1"))
    fit = step(
        "fit",
        basis=({"basis_id": "qc-mask:study"}, {"basis_id": "donor-forensics:study"}),
    )
    flow.insert(fit)
    run(flow, Worker(), "fit")
    flow.insert(step("compare", link("old", "fit-v1", immutable=True), comparison=True))
    flow.record_basis(
        "qc-mask:study", "membership", digest("mask2"), reason="diagnostic_revisit"
    )
    assert "compare" in flow.ready()
    flow.record_basis(
        "donor-forensics:study", "fact", digest("mapping2"), reason="diagnostic_revisit"
    )
    state = flow._read_projection(flow._state)
    assert state.generations["compare"] == 2
    assert (
        "fit-v1" in state.stale_versions and "fit-v1" not in state.comparison_versions
    )


def test_typed_branch_requires_evidence_for_promotion_and_retains_history(tmp_path):
    flow = make(tmp_path)
    flow.fork_branch("sensitivity", "sensitivity", aim_id="aim")
    with flow.authority._execution_tx("study") as db:
        db.execute(
            "INSERT INTO aim_epistemic_state(lineage_id,aim_id,aim_version,"
            "inference_class,epistemic_state,claim_tier,updated_revision) "
            "VALUES('study','aim',1,'B1','E2','none',1)"
        )
    with pytest.raises(OperationBlocked, match="promotion_requires"):
        flow.promote_branch("sensitivity", evidence_sha256=digest("smallest-p-value"))
    flow.retire_branch(
        "sensitivity", reason="falsified", evidence_sha256=digest("parity")
    )
    row = flow._read_projection(
        lambda db: db.execute(
            "SELECT status,retirement_reason,"
            "evidence_sha256 FROM branch_registry WHERE branch_id='sensitivity'"
        ).fetchone()
    )
    assert tuple(row) == ("retired", "falsified", digest("parity"))


def test_large_replay_identity_includes_tail_records(tmp_path):
    flow = make(tmp_path)
    with flow.authority._execution_tx("study") as db:
        for n in range(4100):
            flow.authority._event(db, "study", "audit", {"sample": n})
        bound = flow.authority._revision(db, "study")
    replay = flow.replay_identity()
    page = next(flow.replay_record_pages())
    assert len(page["records"]) == 256
    with flow.authority._execution_tx("study") as db:
        flow.authority._event(db, "study", "audit", {"late": True})
    tail = flow.replay_record_pages(
        after_revision=page["after_revision"], through_revision=page["through_revision"]
    )
    assert [
        *page["records"],
        *(row for item in tail for row in item["records"]),
    ] == replay["records"]
    assert len(replay["records"]) == bound
    assert replay["records"][-1]["revision"] == bound


def test_step_budget_extends_on_the_retained_lineage(tmp_path):
    flow = make(tmp_path)
    with flow.authority._execution_tx("study") as db:
        db.execute(
            "INSERT INTO investigation_metadata(lineage_id,privacy_floor,max_steps,"
            "updated_revision) VALUES('study','synthetic',64,1)"
        )
        for n in range(64):
            flow.insert(step(f"member-{n}"), connection=db)
    with pytest.raises(OperationBlocked, match="extension_required"):
        flow.insert(step("additional"))
    previous = flow.status()["revision"]
    flow.extend_step_budget(
        80, actor="operator", rationale="more samples", expected_revision=previous
    )
    reopened = AdaptiveWorkflow(flow.ledger, "study")
    reopened.insert(step("additional"))
    assert len(reopened.ready()) == 65


@pytest.mark.parametrize(
    ("reason", "cleanup", "error"),
    [
        ("worker_sigkill", "unknown", "confirmed_cleanup"),
        ("solver_nonconvergence", "confirmed", "attributed_pivot"),
        ("syntax_error", "confirmed", "revised_step"),
    ],
)
def test_failure_class_governs_real_revision(tmp_path, reason, cleanup, error):
    class Failed(Worker):
        def run(self, envelope):
            return (
                super()
                .run(envelope)
                .model_copy(
                    update={
                        "outputs": {},
                        "reason": reason,
                        "status": "failed",
                        "cleanup_state": cleanup,
                    }
                )
            )

    flow = make(tmp_path)
    node = step("diagnostic")
    flow.insert(node)
    failure = flow.dispatch("diagnostic", Failed(), actor="scientist")
    with pytest.raises(OperationBlocked, match=error):
        flow.revise(node, reason="retry", evidence_sha256=failure["receipt_sha256"])
    if reason == "solver_nonconvergence":
        flow.revise(
            node.model_copy(update={"parameters_sha256": digest("new model")}),
            reason="method_change",
            actor="scientist",
            evidence_sha256=failure["receipt_sha256"],
        )
    assert flow.history("diagnostic")[0]["outputs"] == {}


@pytest.mark.parametrize(
    ("basis_id", "kind", "impact"),
    [
        ("ambient:cohort", "learned_state", "claim"),
        ("reference:atlas", "source", "compute"),
        ("labels:cohort", "learned_state", "compute"),
        ("literature:corpus", "review_basis", "claim"),
        ("input:replication", "source", "none"),
    ],
)
def test_named_changes_preserve_unrelated_artifacts(tmp_path, basis_id, kind, impact):
    flow = make(tmp_path)
    flow.record_basis(basis_id, kind, digest("prior"))
    # Literature is forcibly claim-only even if an old plan used a compute edge.
    use = "claim" if basis_id.startswith("ambient:") else "compute"
    flow.insert(step("consumer", basis=({"basis_id": basis_id, "use": use},)))
    flow.insert(step("unrelated"))
    worker = Worker()
    run(flow, worker, "consumer", "unrelated")
    if basis_id.startswith("input:"):
        from devbench.engine.workflow_operations import OperationConflict

        with pytest.raises(OperationConflict, match="immutable"):
            flow.record_basis(basis_id, kind, digest("updated"))
        flow.record_basis("input:another", kind, digest("updated"))
    else:
        flow.record_basis(basis_id, kind, digest("updated"))
    state = flow._read_projection(flow._state)
    assert state.generations["unrelated"] == 1
    if impact == "compute":
        assert state.generations["consumer"] == 2
        assert "consumer-v1" in state.stale_versions
    else:
        assert state.generations["consumer"] == 1
        assert (("consumer", 1) in state.claim_stale) == (impact == "claim")
        assert (
            flow.current_use("consumer", "out", purpose="cache").version_id
            == "consumer-v1"
        )


def test_native_basis_pin_checked_against_current_ledger(tmp_path):
    flow = make(tmp_path)
    for key in ("workbench-intake", "workbench-exposure", "qc-mask:one"):
        flow.record_basis(key, "membership", digest("old"))
    pin = {"basis_id": "qc-mask:one", "sha256": digest("old"), "use": "compute"}
    plan = {
        "plan_id": "a" * 32,
        "operation": "matrix_audit",
        "branch_id": "study-mask",
        "basis_uses": [pin],
        "profiles": [{"sha256": digest("input"), "observed": {"file_type": "csv"}}],
        "graph_runtime": {"environment_sha256": digest("runtime")},
    }
    node, sources = _registration(plan)
    flow.record_basis("qc-mask:one", "membership", digest("corrected"))
    with pytest.raises(OperationBlocked, match="plugin_graph_basis_changed"):
        _register(flow, node, sources, basis_pins=[pin])
    assert node.step_id not in flow._read_projection(flow._state).nodes


@pytest.mark.parametrize(
    ("representation", "history"),
    [
        ("normalized_expression", ("log1p",)),
        ("COUNT-1", ()),
        ("unknown", ("raw_counts",)),
    ],
)
def test_nb_relabelling_cannot_repair_a_legacy_measurement(
    tmp_path, representation, history
):
    flow = make(tmp_path)
    flow.register_artifact(
        artifact("bad", representation=representation, measurement_history=history)
    )
    flow.register_artifact(
        artifact(
            "pb",
            kind="counts",
            representation="COUNT-1",
            representation_class="aggregated_unit_counts",
            measurement_history=("pseudobulk",),
        ),
        parents=("bad",),
    )
    node = step(
        "fit",
        link("counts", "pb", kind="counts", immutable=True),
        representations=["COUNT-1"],
    ).model_dump(mode="json")
    node["profile"]["operations"][0]["operation_id"] = node["operation_id"] = "bulk_de"
    flow.insert(node)
    assert flow.status()["blocked"]["fit"] == "adaptive_COUNT-1_measurement_history"


def test_streaming_payload_export_checks_root_and_includes_129th_attempt(tmp_path):
    from tests.test_rna_v24_replay import _broker, _entitle

    flow = make(tmp_path)
    grants = tmp_path / "grants"
    grants.mkdir(mode=0o700)
    broker = _broker(grants)
    old = flow.replay_identity(digest_only=True)["sha256"]
    stale = _entitle(broker, "old-capture", old, (old,))
    with flow.authority._execution_tx("study") as db:
        for n in range(129):
            token = {
                "lineage_id": "study",
                "attempt_id": "historical-" + str(n),
                "epoch": 1,
                "binding_id": "binding-a",
                "publication_unit": f"unit-{n}",
                "request_sha256": digest(str(n)),
                "environment_sha256": digest("env"),
                "backend_id": "synthetic",
            }
            attempt = {
                "token": token,
                "execution_state": "reserved",
                "external_job_id": None,
            }
            flow.authority._save_state(db, "study", attempt, token["attempt_id"])
            flow.authority._event(db, "study", "attempt_reserved", {"attempt": attempt})
    with pytest.raises(PermissionError):
        next(flow.stream_replay_records(entitlement=stale))
    identity = flow.replay_identity()
    grant = _entitle(
        broker, "current-capture", identity["sha256"], (identity["sha256"],)
    )
    first = next(flow.stream_replay_records(entitlement=grant))
    assert len(first["records"]) == 64
    tail = list(
        flow.stream_replay_records(
            entitlement=grant, after_revision=first["after_revision"]
        )
    )
    snapshot = flow.replay_snapshot(entitlement=grant)
    assert len(snapshot["attempts"]) == 129
    assert [row for page in [first, *tail] for row in page["records"]] == snapshot[
        "original_records"
    ]


def test_s3_requires_completed_current_diagnostic_for_exact_blocker(tmp_path):
    from devbench.engine.epistemic_graph import transition_aim
    from tests.test_thesis_aims import _aim, _approve, _lifecycle

    flow, aims = _lifecycle(tmp_path)
    aims.propose(_aim("blocked"))
    _approve(aims, "blocked")
    sha = digest("missing unit mapping")
    scope = {
        "disposition": "awaiting_information",
        "blocker_verified": True,
        "alternatives_assessed": True,
        "assessment": {
            "disposition": "awaiting_information",
            "evidence_sha256": sha,
            "permissible_interim_actions": ["diagnostic_flagging"],
        },
    }
    with flow.authority._execution_tx("study") as db:
        transition_aim(db, "study", "blocked", 1, "E_ABSTAIN", scope)
    assert flow.stopping_condition() is None
    flow.record_basis("answerability:" + sha, "fact", sha)
    node = step(
        "inspect", basis=({"basis_id": "answerability:" + sha},), aim_id="blocked"
    ).model_dump(mode="json")
    node["operation_id"] = node["profile"]["operations"][0]["operation_id"] = (
        "matrix_audit"
    )
    flow.insert(node)
    run(flow, Worker(), "inspect")
    assert flow.stopping_condition() == {"condition": "S3", "status": "abstained"}
    flow.hold("inspect", "evidence_disputed", evidence_sha256=digest("review"))
    assert flow.stopping_condition() is None


def test_s4_advisory_consumes_three_current_rank_artifacts(tmp_path):
    from devbench.core._hashing import canonical_sha256
    from devbench.engine.epistemic_graph import transition_aim
    from tests.test_thesis_aims import _aim, _approve, _lifecycle

    flow, aims = _lifecycle(tmp_path)
    aims.propose(_aim("ranking"))
    _approve(aims, "ranking")
    with flow.authority._execution_tx("study") as db:
        transition_aim(
            db,
            "study",
            "ranking",
            1,
            "E1",
            {"inputs_verified": True, "privacy_floor_set": True},
        )
        transition_aim(
            db, "study", "ranking", 1, "E2", {"representation_admitted": True}
        )
    ranking = {"features": ["a", "b", "c"], "threats": [], "unknowns": ["cell type"]}

    class Ranks(Worker):
        def run(self, envelope):
            result = super().run(envelope)
            result.outputs["out"] = result.outputs["out"].model_copy(
                update={"sha256": canonical_sha256(ranking)}
            )
            return result

    for i in range(3):
        name = "compare-" + str(i)
        flow.insert(step(name, aim_id="ranking"))
        run(flow, Ranks(), name)
        flow.record_ranked_iteration("ranking", name, "out", **ranking)
    assert flow.stopping_condition() == {
        "condition": "S4",
        "status": "advisory",
        "suggested_stop": "S4",
    }
    assert flow.controller_state()["outcome"] is None
    flow.hold("compare-1", "disputed", evidence_sha256=digest("diagnostic changed"))
    assert flow.stopping_condition() is None


def test_tier_a_frozen_continuous_contrast_accepts_normalized_representation(
    workspace_tmp_path,
):
    from devbench.platform.adaptive_workflow import AdaptiveStep, ArtifactVersion
    from tests.test_tier_a_executor import _fixture, _submit

    flow, executor, envelope = _fixture(workspace_tmp_path, insert=False)
    expression = ArtifactVersion.model_validate(
        envelope["inputs"]["expression"]
    ).model_copy(
        update={
            "representation_class": "size_factor_normalized",
            "version_id": "normalized",
        }
    )
    flow.register_artifact(expression)
    node = AdaptiveStep.model_validate(envelope["step"])
    inputs = tuple(
        link.model_copy(update={"source_id": expression.version_id})
        if link.port.name == "expression"
        else link
        for link in node.inputs
    )
    node = node.model_copy(update={"inputs": inputs})
    flow.insert(node)
    selected = flow._read_projection(
        lambda db: flow._step_inputs(flow._state(db), node)
    )
    envelope["step"] = node.model_dump(mode="json", exclude={"oci_method_version_id"})
    envelope["inputs"] = {
        port: item.model_dump(mode="json") for port, item in selected.items()
    }
    for pin in envelope["pins"]:
        if pin["port"] == "expression":
            pin["version_id"] = expression.version_id
    _, receipt = _submit(flow, executor, envelope)
    assert receipt.status == "succeeded", receipt.reason


def test_s1_requires_completed_seal_for_exact_approved_aim_revision(tmp_path):
    from tests.test_thesis_aims import _aim, _approve, _lifecycle, _run_evidence

    flow, aims = _lifecycle(tmp_path)
    aims.propose(_aim("bounded"))
    _approve(aims, "bounded")
    evidence = _run_evidence(flow, aims, "bounded")
    aims.record_outcome(
        "bounded",
        version=1,
        status="provisional_exploratory",
        rationale="Describe the tested contrast",
        uncertainty="Limited donor cohort",
        evidence=[evidence],
    )
    assert flow.stopping_condition() is None
    with flow.authority._execution_tx("study") as db:
        revision = db.execute(
            "SELECT max(updated_revision) FROM aim_epistemic_state "
            "WHERE lineage_id='study'"
        ).fetchone()[0]
        flow.authority._event(
            db,
            "study",
            "research_package_sealed",
            {
                "outcome": "completed",
                "clinical_release_allowed": False,
                "package_root_sha256": digest("local sealed package"),
                "aims_revision": revision,
            },
        )
    assert flow.stopping_condition() == {"condition": "S1", "status": "completed"}
    aims.revise(
        _aim("bounded", question="Follow-up?"), actor="researcher", rationale="New data"
    )
    assert flow.stopping_condition() is None


def test_adaptive_readback_of_real_daemon_receipt_and_retired_generation(
    workspace_tmp_path,
):
    from types import SimpleNamespace

    from devbench.daemon import ipc
    from devbench.mcp.context import ControlPlane
    from devbench.platform.plugin_jobs import JobStore
    from devbench.platform.plugin_jobs import digest as receipt_digest
    from tests.test_mcp_13_tool_control_plane import _ok
    from tests.test_research_daemon import _admission, _audit_plan, _daemon, _until

    with _daemon(workspace_tmp_path) as (workspace, inputs, _):
        control = ControlPlane(
            SimpleNamespace(
                jobs=JobStore(workspace), input_root=inputs, mounted_image_id=None
            ),
            config={"offline_only": True},
        )
        counts = inputs / "counts.csv"
        counts.write_text("gene,A,B\nx,1,3\ny,2,1\n")
        reg = _ok(control, "register_investigation_input", _admission(counts))
        flow = AdaptiveWorkflow(control.authority.ledger, reg["session_id"])
        mask = digest("original mask")
        flow.record_basis("qc-mask:graph", "membership", mask)
        frozen = _ok(
            control,
            "freeze_analysis_plan",
            {
                **_audit_plan(reg),
                "basis_uses": [
                    {"basis_id": "qc-mask:graph", "sha256": mask, "use": "compute"}
                ],
            },
        )
        keys = {k: frozen[k] for k in ("session_id", "plan_id", "plan_sha256")}
        rid = ipc.request(workspace, "submit", **keys)["run_id"]
        _until(
            lambda: control.jobs.managed_run(rid)["cleanup_state"] == "confirmed",
            timeout=45,
        )
        receipt = _ok(
            control, "get_run_receipt", {"session_id": flow.lineage_id, "run_id": rid}
        )
        node = "plugin-" + keys["plan_id"]
        status = flow.status()
        assert status["outcomes"][node] == "succeeded"
        outcome = flow.current_generation_outcome(
            node, 1, expected_revision=status["revision"]
        )
        assert outcome["run_id"] == rid and outcome["receipt_sha256"] == receipt_digest(
            receipt
        )
        assert not (
            {"outputs", "metrics", "summary_tables", "attempt_id"} & outcome.keys()
        )
        assert flow.history(node) == (outcome,)
        assert outcome in flow.projection_snapshot()["attempt_history"]
        flow.record_basis("qc-mask:graph", "membership", digest("revised mask"))
        status = flow.status()
        assert node not in status["outcomes"]
        assert (
            flow.current_generation_outcome(
                node, 2, expected_revision=status["revision"]
            )
            is None
        )
        assert flow.history(node) == (outcome,)
        with pytest.raises(OperationBlocked):
            flow.current_use(node, "receipt", purpose="query")


def test_promoting_sensitivity_retires_old_step_without_invalidating_aim(tmp_path):
    from tests.test_thesis_aims import _aim, _lifecycle

    flow, aims = _lifecycle(tmp_path)
    definition = _aim("contrast")
    aims.propose(definition)
    evidence = digest("attributed design revision")
    aims.revise(
        definition,
        actor="researcher",
        rationale="Change the design",
        evidence_sha256=evidence,
    )
    flow.insert(step("old-fit", aim_id="contrast", branch_kind="primary"))
    flow.fork_branch("alternative", "sensitivity", aim_id="contrast")
    flow.promote_branch("alternative", evidence_sha256=evidence)
    with flow.authority._execution_tx("study") as db:
        aim = db.execute(
            "SELECT primary_branch_id,invalidated_by_basis,epistemic_state "
            "FROM aim_epistemic_state WHERE lineage_id='study' AND aim_id='contrast'"
        ).fetchone()
        assert tuple(aim) == ("alternative", None, "E0")
        old = db.execute(
            "SELECT status,retirement_reason FROM branch_registry "
            "WHERE lineage_id='study' AND branch_id='old-fit'"
        ).fetchone()
        assert tuple(old) == ("retired", "superseded")
        assert flow._state(db).generations["old-fit"] == 2


def test_replacement_primary_and_migrated_retired_primary(tmp_path):
    from devbench.platform.adaptive_workflow import backfill_adaptive_graph
    from tests.test_thesis_aims import _aim, _lifecycle

    flow, aims = _lifecycle(tmp_path)
    definition = _aim("contrast")
    aims.propose(definition)
    for name in ("first", "second"):
        flow.insert(
            step(name, branch_id="original", branch_kind="primary", aim_id="contrast")
        )
    flow.retire_branch(
        "original", reason="falsified", evidence_sha256=digest("diagnostic")
    )
    aims.revise(definition, actor="researcher", rationale="Correct the design")
    flow.insert(step("replacement", branch_kind="primary", aim_id="contrast"))
    with pytest.raises(OperationBlocked, match="adaptive_existing_primary_branch"):
        flow.fork_branch("duplicate", "primary", aim_id="contrast")
    with flow.authority._execution_tx("study") as db:
        db.execute("DELETE FROM branch_registry WHERE lineage_id='study'")
        db.execute("DELETE FROM dependency_edges WHERE lineage_id='study'")
        backfill_adaptive_graph(db, "study")
        branches = dict(
            db.execute(
                "SELECT branch_id,status FROM branch_registry "
                "WHERE lineage_id='study' AND aim_id='contrast'"
            )
        )
        assert branches == {"original": "retired", "replacement": "active"}
