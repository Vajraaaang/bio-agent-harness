"""Cross-domain scientific custody using the real WAL, MCP, and local Tier A fits."""

import sqlite3

import pytest

from devbench.engine.epistemic_graph import transition_aim
from devbench.engine.workflow_operations import (
    OperationBlocked,
    WorkflowOperationLedger,
)
from devbench.mcp.approval import _current_basis
from devbench.platform.adaptive_workflow import AdaptiveWorkflow
from devbench.platform.adaptive_workflow_state import BasisUse
from devbench.platform.plugin_graph import _register, _registration
from devbench.platform.thesis_aims import AimOutcome, ThesisAimLifecycle
from devbench.platform.thesis_joint_bh import ThesisJointBHRegistry
from tests.test_investigation_invalidation import Worker, digest, run, step
from tests.test_mcp_13_tool_control_plane import NAMES, _ok, control
from tests.test_research_daemon import _admission, _audit_plan
from tests.test_thesis_aims import _aim, _approve
from tests.test_thesis_bulk_acceptance import _research_actions
from tests.test_thesis_joint_bh import _bind_fit, _freeze, _propose_pool, _second_cohort
from tests.test_tier_a_executor import _fixture

pytestmark = pytest.mark.wal
__all__ = ["control"]


def test_continuity_and_frozen_plan_backtrack_across_mcp(control):
    path = control.input_root / "counts.csv"
    path.write_text("gene,s1,s2\na,1,2\n")
    admitted = _ok(control, NAMES[2], _admission(path))
    sid = admitted["session_id"]
    rev = admitted["revision"]

    def mutate(action, **kwargs):
        nonlocal rev
        result = _ok(
            control,
            NAMES[9],
            {"session_id": sid, "action": action, "expected_revision": rev, **kwargs},
        )
        rev = result["revision"]
        return result

    for i in range(40):
        mutate("propose_aim", definition=_aim(f"aim-{i}").model_dump(mode="json"))
    for i in range(5):
        mutate(
            "revise_aim",
            aim_id="aim-0",
            definition=_aim("aim-0", question=f"Updated question {i}?").model_dump(
                mode="json"
            ),
        )
    ref = control.input_root / "reference.csv"
    ref.write_text("gene,set\na,A\n")
    admission = _admission(ref)
    admission["input"].update(
        file_kind="reference", investigation_role="gene_set_collection"
    )
    joined = _ok(
        control,
        NAMES[2],
        {
            **admission,
            "session_id": sid,
            "expected_revision": rev,
            "representation_class": "reference_only",
        },
    )
    rev = joined["revision"]
    seen = []
    cursor = 0
    while cursor is not None:
        page = _ok(
            control, NAMES[5], {"session_id": sid, "aim_offset": cursor, "aim_limit": 8}
        )
        seen.extend(page["epistemic_aim_states"])
        cursor = page["next_aim_offset"]
    assert len({x["aim"]["aim_id"] for x in seen}) == 40
    assert all(
        x["lineage_id"] == sid and x["clinical_release_allowed"] is False for x in seen
    )
    assert seen[-1]["aim"]["version"] == 6
    flow = AdaptiveWorkflow(control.authority.ledger, sid)
    basis = "qc-mask:discovery"
    flow.record_basis(basis, "membership", digest("old"))
    args = {
        **_audit_plan(admitted),
        "aim_id": "aim-0",
        "epistemic_purpose": "exploratory",
        "basis_uses": [{"basis_id": basis, "use": "compute", "sha256": digest("old")}],
    }
    frozen = _ok(control, NAMES[10], args)
    rev = control.session(sid)["revision"]
    review = mutate("request_critic_review", aim_id="aim-0", plan_id=frozen["plan_id"])
    flow.record_basis(basis, "membership", digest("new"), reason="diagnostic_revisit")
    plan = control.jobs.plan(sid, frozen["plan_id"])
    with flow.authority._execution_tx(sid) as db:
        with pytest.raises(OperationBlocked, match="stale_revision_conflict"):
            _current_basis(db, plan)
        assert (
            db.execute(
                "SELECT status FROM critic_reviews WHERE review_id=?",
                (review["critic_review_id"],),
            ).fetchone()[0]
            == "stale_evidence"
        )
        assert (
            db.execute(
                "SELECT count(*) FROM investigation_inputs WHERE lineage_id=?", (sid,)
            ).fetchone()[0]
            == 2
        )
        with pytest.raises(sqlite3.IntegrityError):
            db.execute("UPDATE investigation_metadata SET clinical_release_allowed=1")
    snapshot = _ok(control, NAMES[5], {"session_id": sid, "aim_offset": 39})
    assert snapshot["aims"][0]["status"] == "invalidated"


@pytest.mark.parametrize(
    ("basis", "kind"),
    [
        ("qc-mask:arm", "membership"),
        ("ambient:arm", "learned_state"),
        ("donor-forensics:arm", "fact"),
    ],
)
def test_backtrack_invalidates_pooled_release_and_plugin(
    workspace_tmp_path, basis, kind
):
    flow, executor, envelope = _fixture(workspace_tmp_path, step_id="fit", insert=False)
    node, spec, inputs = executor.validate(envelope)
    other, second, other_inputs = _second_cohort(
        flow, executor, node, spec, inputs, peer_signal=False
    )
    aims = ThesisAimLifecycle(
        flow.ledger, flow.lineage_id, authorize_operator=lambda a: a == "researcher"
    )
    sid = flow.lineage_id
    plan, _ = _propose_pool(aims, spec, node.step_id, second=second)
    aims.propose(_aim("probe"))
    for i in range(5):
        aims.revise(
            _aim("probe", question=f"Inspect source iteration {i}?"),
            actor="researcher",
            rationale="Refined the diagnostic scope.",
        )
    definition = flow._read_projection(
        lambda db: aims._projection(db)[0].aims["second"].definition
    )
    aims.revise(
        definition.model_copy(update={"blinded_review_required": True}),
        actor="researcher",
        rationale="Require independent review of the pooled evidence.",
    )
    registry = ThesisJointBHRegistry(aims)
    _freeze(registry, plan)
    for aim in (*plan.aim_ids, "probe"):
        _approve(aims, aim)
    flow.record_basis(basis, kind, digest("before"))
    flow.record_basis("workbench-intake", "fact", digest("intake"))
    flow.record_basis("workbench-exposure", "fact", digest("exposure"))
    flow.insert(step("side"))
    run(flow, Worker(), "side")
    node = node.model_copy(update={"basis": (*node.basis, BasisUse(basis_id=basis))})
    design = _bind_fit(flow, node, executor, spec)
    _bind_fit(flow, other, executor, second, aim_id="second")
    actions = _research_actions(
        flow,
        executor,
        {**inputs, **{"other-" + k: v for k, v in other_inputs.items()}},
        {
            "sha256": design,
            "metrics": {"estimable": True},
            "scientific_validity_established": False,
        },
        step_ids=(node.step_id, other.step_id),
    )
    for fit in (node, other):
        assert actions.perform_adaptive(flow, fit.step_id)["status"] == "succeeded"
    release = actions.publish_joint_bh(flow, plan.family_id)
    output = flow.current_use(node.step_id, "result", purpose="export")
    peer = flow.current_use(other.step_id, "result", purpose="query")
    aims.open_blinded_review(
        "second",
        version=2,
        outcome=AimOutcome(
            status="supported",
            rationale="Synthetic proposed finding.",
            uncertainty="Pending independent review.",
            evidence=(
                {
                    "step_id": other.step_id,
                    "receipt_sha256": release.receipt_sha256(),
                    "artifact_sha256": peer.sha256,
                },
            ),
        ),
        reviewers=("reader-1", "reader-2"),
        actor="researcher",
        rationale="Blind the pooled result.",
        masked_packet_sha256=digest("masked pooled packet"),
    )
    from devbench.engine.partition_authority import PartitionAuthority

    partition = PartitionAuthority(
        flow.ledger, digest("partition cohort"), lineage_id=sid, cohort_id="arm"
    )
    partition.seal(
        {
            "cohort_sha256": digest("partition cohort"),
            "source_sha256": digest("partition source"),
            "inventory_sha256": digest("inventory"),
            "count_path": "X",
            "training": {
                "sha256": digest("training"),
                "units_sha256": digest("training units"),
            },
            "evaluation": {
                "sha256": digest("evaluation"),
                "units_sha256": digest("evaluation units"),
            },
        }
    )
    native, sources = _registration(
        {
            "plan_id": "f" * 32,
            "operation": "matrix_audit",
            "branch_id": "review",
            "branch_kind": "sensitivity",
            "aim_id": "probe",
            "representation_id": output.version_id,
            "profiles": [
                {"sha256": digest("source"), "observed": {"file_type": "csv"}}
            ],
            "graph_runtime": {"environment_sha256": digest("runtime")},
        }
    )
    _register(flow, native, sources)
    with flow.authority._execution_tx(sid) as db:
        # Advance the affected aims before applying the correction.
        for aim in ("probe", "first"):
            transition_aim(
                db,
                sid,
                aim,
                6 if aim == "probe" else 1,
                "E1",
                {"inputs_verified": True, "privacy_floor_set": True},
            )
        transition_aim(db, sid, "probe", 6, "E2", {"representation_admitted": True})
        transition_aim(
            db,
            sid,
            "probe",
            6,
            "E3",
            {"accepted_artifact": True, "defined_check": True},
        )
        guards = dict.fromkeys(
            (
                "forensics_passed",
                "count1_valid",
                "qc_outcome_blind",
                "calibrated",
                "probes_declared",
                "family_ready",
                "gate1_passed",
                "no_open_holds",
                "actor_approved",
                "private_approval_satisfied",
            ),
            True,
        )
        transition_aim(db, sid, "first", 1, "E5", guards)
    aims.record_outcome(
        "first",
        version=1,
        status="supported",
        rationale="Synthetic proposed comparison.",
        uncertainty="Synthetic data only.",
        evidence=(
            {
                "step_id": node.step_id,
                "receipt_sha256": release.receipt_sha256(),
                "artifact_sha256": output.sha256,
            },
        ),
    )
    flow.record_basis(basis, kind, digest("after"), reason="diagnostic_revisit")
    with pytest.raises(OperationBlocked):
        flow.current_use(node.step_id, "result", purpose="export")
    with pytest.raises(OperationBlocked):
        registry.read(plan.family_id)
    assert flow.current_use("side", "out", purpose="cache").sha256 == digest("side-v1")

    def inspect(db):
        state = flow._state(db)
        assert partition._status(db) == ("invalidated" if kind == "fact" else "sealed")
        assert (
            db.execute(
                "SELECT status FROM critic_reviews WHERE lineage_id=? AND "
                "aim_id='second'",
                (sid,),
            ).fetchone()[0]
            == "stale_evidence"
        )
        assert aims._projection(db)[0].aims["first"].invalidated_by
        assert state.generations[native.step_id] == 2
        assert state.generations[node.step_id] == 2
        artifact = state.latest[(node.step_id, 1)]["outputs"]["result"]["version_id"]
        assert (artifact in state.comparison_versions) == (kind != "fact")
        assert tuple(
            db.execute(
                "SELECT invalidated_by_basis,claim_tier FROM "
                "aim_epistemic_state WHERE lineage_id=? AND aim_id='probe'",
                (sid,),
            ).fetchone()
        ) == (basis, "none")

    flow._read_projection(inspect)
    assert release.receipt_sha256()


def test_v1_reader_upgrade_and_second_open(workspace_tmp_path):
    from devbench.engine.scientific_authority import _V1_VERSION_DDL, EPISTEMIC_SCHEMA
    from tests.test_investigation_invalidation import make

    flow = make(workspace_tmp_path)
    flow.record_basis("labels:arm", "learned_state", digest("labels"))
    flow.insert(step("aggregate", basis=({"basis_id": "labels:arm"},)))
    path = flow.ledger.path
    with flow.ledger._database() as db:
        for name in reversed(EPISTEMIC_SCHEMA):
            kind = "INDEX" if name.startswith("idx_") else "TABLE"
            db.execute(f"DROP {kind} {name}")
        db.execute("DROP TABLE scientific_schema")
        db.execute(_V1_VERSION_DDL)
        db.execute("INSERT INTO scientific_schema VALUES(1)")
    readonly = WorkflowOperationLedger(path, readonly=True)
    assert (
        readonly._read(
            lambda db: db.execute("SELECT version FROM scientific_schema").fetchone()[0]
        )
        == 1
    )
    upgraded = AdaptiveWorkflow(WorkflowOperationLedger(path), "study")
    upgraded.record_basis("labels:arm", "learned_state", digest("new"))
    assert upgraded._read_projection(upgraded._state).generations["aggregate"] == 2
    reopened = WorkflowOperationLedger(path)
    assert (
        reopened._read(
            lambda db: db.execute("SELECT version FROM scientific_schema").fetchone()[0]
        )
        == 2
    )


def test_answerability_reports_bounded_donor_exploration_and_inventory(control):
    counts = control.input_root / "matrix.csv"
    counts.write_text("gene,s1,s2\na,2,4\n")
    enrolled = _ok(control, NAMES[2], _admission(counts))
    sid = enrolled["session_id"]
    query = {
        "session_id": sid,
        "question_text": "Describe unsplit clusters.",
        "artifact_ids": [enrolled["artifact"]["artifact_id"]],
        "assay": "scrna_seq",
        "entry_point": "count_matrix",
        "axis_b_class": "B2",
        "requested_scope": "exploratory",
        "label_origin": "unsplit_post_clustering",
    }
    result = _ok(control, NAMES[3], query)
    assert result["assessment"]["disposition"] == "provisional_exploratory"
    assert result["epistemic_state"] == "E2"
    assert (
        result["assessment"]["p_value"] is None
        and result["assessment"]["q_value"] is None
    )
    physical = {
        **query,
        "requested_scope": "confirmatory",
        "axis_b_class": "B11",
        "required_measurements": ["genotypes"],
        "inventory_complete": True,
    }
    physical.pop("label_origin")
    assert (
        _ok(control, NAMES[3], physical)["assessment"]["disposition"]
        == "scientific_refusal"
    )
    panel = control.input_root / "panel.csv"
    panel.write_text("unit,variant\na,0\nb,1\n")
    admission = _admission(panel)
    admission["input"].update(
        file_kind="reference", investigation_role="genotype_panel"
    )
    _ok(
        control,
        NAMES[2],
        {**admission, "session_id": sid, "representation_class": "reference_only"},
    )
    assert (
        _ok(control, NAMES[3], physical)["assessment"]["disposition"]
        == "awaiting_information"
    )


def test_corrected_user_fact_cannot_be_resurrected_by_alias(workspace_tmp_path):
    from devbench.core._hashing import canonical_sha256
    from tests.test_thesis_aims import _lifecycle

    prompt = {"name": "target", "value": "paired", "evidence": "Compare paired donors"}
    flow, aims = _lifecycle(workspace_tmp_path, user_requirements=[prompt])
    sha = canonical_sha256(prompt)
    req = {
        "name": "target",
        "value_sha256": canonical_sha256("paired"),
        "origin": "user_prespecified",
        "source_sha256": sha,
    }
    aims.propose(_aim("before", requirement_sources=(req,)))
    flow.record_basis("requirement:" + sha, "fact", digest("correction"))
    flow.record_basis("other-note", "fact", sha)
    for lifecycle in (aims, ThesisAimLifecycle(flow.ledger, flow.lineage_id)):
        with pytest.raises(ValueError, match="retained user requirement"):
            lifecycle.propose(_aim("after", requirement_sources=(req,)))


def test_refusal_requires_matching_aim_and_permits_exact_interim_check(control):
    from devbench.mcp.server import dispatch

    path = control.input_root / "matrix.csv"
    path.write_text("gene,a,b\nt,1,3\n")
    reg = _ok(control, NAMES[2], _admission(path))
    sid = reg["session_id"]
    sha = reg["artifact"]["sha256"]
    question = "Which variants are associated with expression?"
    estimand = "Allelic regression slope"
    definition = {
        "aim_id": "eqtl",
        "kind": "confirmatory",
        "question": question,
        "estimand": estimand,
        "input_sha256s": [sha],
        "evaluation_sha256s": [sha],
        "multiplicity": {
            "aim_ids": ["eqtl"],
            "family_id": "eqtl-family",
            "fdr": 0.05,
            "hypotheses_sha256": digest("hypotheses"),
        },
        "research_spec": {
            "inference_class": "B11",
            "target_estimand": estimand,
            "biological_unit": "donor",
            "unit_independence_status": "declared",
            "epistemic_designation": "confirmatory",
            "required_measurements": ["genotypes"],
            "falsification_criteria": ["Population structure"],
            "requirement_sources": [],
        },
    }

    def manage(action, **args):
        return {
            "session_id": sid,
            "action": action,
            "expected_revision": control.session(sid)["revision"],
            **args,
        }

    _ok(control, NAMES[9], manage("propose_aim", definition=definition))
    _ok(control, NAMES[9], manage("approve_aim", aim_id="eqtl"))
    outcome = {
        "status": "refused",
        "rationale": "Genotypes are missing.",
        "uncertainty": "Restricted to registered inputs.",
    }
    query = {
        "question_text": question,
        "requested_scope": "confirmatory",
        "axis_b_class": "B11",
        "assay": "bulk_rna_seq",
        "entry_point": "count_matrix",
        "artifact_ids": [reg["artifact"]["artifact_id"]],
        "inventory_complete": True,
        "required_measurements": ["genotypes"],
    }
    assert dispatch(
        control, NAMES[9], manage("record_outcome", aim_id="eqtl", outcome=outcome)
    ).isError
    assert dispatch(
        control,
        NAMES[9],
        manage(
            "record_outcome",
            aim_id="eqtl",
            outcome=outcome,
            answerability={**query, "requested_scope": "exploratory"},
        ),
    ).isError
    decision = _ok(control, NAMES[3], {**query, "session_id": sid})
    _ok(
        control,
        NAMES[9],
        manage("record_outcome", aim_id="eqtl", outcome=outcome, answerability=query),
    )
    audit = {**_audit_plan(reg), "aim_id": "eqtl"}
    assert dispatch(control, NAMES[10], audit).isError
    evidence = decision["assessment"]["evidence_sha256"]
    _ok(
        control,
        NAMES[10],
        {
            **audit,
            "basis_uses": [
                {
                    "basis_id": "answerability:" + evidence,
                    "sha256": evidence,
                    "use": "compute",
                }
            ],
        },
    )
    view = _ok(control, NAMES[5], {"session_id": sid})["epistemic_aim_states"][0]["aim"]
    assert (view["disposition"], view["epistemic_state"]) == (
        "scientific_refusal",
        "E_ABSTAIN",
    )


def test_native_new_refusal_requires_verified_blocker_even_for_legacy_shape(
    workspace_tmp_path,
):
    from tests.test_thesis_aims import _lifecycle

    _, aims = _lifecycle(workspace_tmp_path)
    aims.propose(_aim("claim"))
    _approve(aims, "claim")
    with pytest.raises(OperationBlocked, match="guarded_disposition"):
        aims.record_outcome(
            "claim",
            version=1,
            status="refused",
            rationale="Assumption",
            uncertainty="Unchecked",
        )


def test_uncited_siblings_preserve_r1_outcome_and_joint_family(
    control, workspace_tmp_path
):
    from devbench.daemon import ipc
    from devbench.platform.plugin_jobs import digest as receipt_digest
    from tests.test_investigation_invalidation import artifact, link
    from tests.test_research_daemon import _stop_when_idle, _until

    path = control.input_root / "counts.csv"
    path.write_text("gene,one,two\na,1,2\n")
    enrolled = _ok(control, NAMES[2], _admission(path))
    sid = enrolled["session_id"]
    flow = AdaptiveWorkflow(control.authority.ledger, sid)
    aims = ThesisAimLifecycle(
        flow.ledger, sid, authorize_operator=lambda a: a == "researcher"
    )
    _, executor, envelope = _fixture(workspace_tmp_path / "family-definition")
    _, spec, _ = executor.validate(envelope)
    plan, _ = _propose_pool(
        aims,
        spec.model_copy(update={"expression_sha256": enrolled["artifact"]["sha256"]}),
        "fit",
    )
    registry = ThesisJointBHRegistry(aims)
    _freeze(registry, plan)
    for aim in plan.aim_ids:
        _approve(aims, aim)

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

    for branch, kind in (("raw", "primary"), ("scratch", "exploratory_scratch")):
        manage(
            "fork_branch",
            parent_branch_id="primary",
            branch_id=branch,
            branch_kind=kind,
            aim_id="first",
        )
    audit = {
        **_audit_plan(enrolled),
        "aim_id": "first",
        "epistemic_purpose": "exploratory",
    }
    raw = _ok(control, NAMES[10], {**audit, "branch_id": "raw"})
    scratch = _ok(control, NAMES[10], {**audit, "branch_id": "scratch"})
    raw_step = "plugin-" + raw["plan_id"]
    flow.record_basis("ambient:arm", "learned_state", digest("original ambient"))
    flow.register_artifact(
        artifact("corrected", representation_class="ambient_adjusted_counts"),
        basis=("ambient:arm",),
    )
    flow.insert(
        step(
            "s-r2",
            link("counts", "corrected", immutable=True),
            aim_id="first",
            branch_id="ambient-check",
            branch_kind="sensitivity",
        )
    )
    flow.insert(step("uncited", aim_id="first", branch_kind="exploratory_scratch"))

    try:
        ipc.start_daemon(
            control.workspace, input_root=control.input_root, offline_only=True
        )
        rid = ipc.request(
            control.workspace,
            "submit",
            **{k: raw[k] for k in ("session_id", "plan_id", "plan_sha256")},
        )["run_id"]
        _until(
            lambda: control.jobs.managed_run(rid)["cleanup_state"] == "confirmed",
            timeout=45,
        )
        receipt = _ok(control, NAMES[8], {"session_id": sid, "run_id": rid})
        evidence = {
            "step_id": raw_step,
            "receipt_sha256": receipt_digest(receipt),
            "artifact_sha256": next(iter(receipt["outputs"].values()))["sha256"],
        }
        manage(
            "record_outcome",
            aim_id="first",
            outcome={
                "status": "provisional_exploratory",
                "rationale": "Describe the R1 matrix",
                "uncertainty": "Replication unknown",
                "evidence": [evidence],
            },
        )
    finally:
        _stop_when_idle(control.workspace)

    def assert_current():
        assert registry.read(plan.family_id).plan == plan
        listing = _ok(control, NAMES[5], {"session_id": sid})
        primary = next(
            s["aim"]
            for s in listing["epistemic_aim_states"]
            if s["aim"]["aim_id"] == "first"
        )
        assert (
            primary["epistemic_state"],
            primary["disposition"],
            primary["primary_branch_id"],
        ) == ("E6", "provisional_exploratory", "raw")
        assert not primary["stale_dependencies"]
        assert (
            next(a["status"] for a in listing["aims"] if a["aim_id"] == "first")
            == "outcome_recorded"
        )
        assert flow._read_projection(flow._state).generations[raw_step] == 1
        retained = aims._read(lambda db: aims._projection(db)[0].aims["first"], None)
        assert retained.outcome.evidence[0].model_dump(mode="json") == evidence

    assert_current()
    flow.retire_branch(
        "uncited", reason="irrelevant", evidence_sha256=digest("native audit")
    )
    assert_current()
    manage(
        "retire_branch",
        branch_id="scratch",
        reason="irrelevant",
        evidence_sha256=digest("scratch audit"),
    )
    assert_current()
    flow.record_basis("ambient:arm", "learned_state", digest("corrected ambient"))
    assert_current()
    state = flow._read_projection(flow._state)
    assert "corrected" in state.stale_versions
    assert all(
        state.generations[k] == 2
        for k in ("uncited", "s-r2", "plugin-" + scratch["plan_id"])
    )
    flow.retire_branch(
        "raw", reason="falsified", evidence_sha256=digest("primary audit")
    )
    with pytest.raises(OperationBlocked, match="thesis_joint_bh_member_invalidated"):
        registry.read(plan.family_id)


def test_claim_only_ambient_revision_preserves_open_joint_member(workspace_tmp_path):
    from tests.test_investigation_invalidation import artifact, link

    flow, executor, envelope = _fixture(workspace_tmp_path, insert=False)
    _, spec, _ = executor.validate(envelope)
    aims = ThesisAimLifecycle(
        flow.ledger, flow.lineage_id, authorize_operator=lambda a: a == "researcher"
    )
    plan, _ = _propose_pool(aims, spec, "primary-fit")
    registry = ThesisJointBHRegistry(aims)
    _freeze(registry, plan)
    for name in plan.aim_ids:
        _approve(aims, name)
    before = aims.require_ready("first")
    flow.record_basis("ambient:arm", "learned_state", digest("original"))
    flow.register_artifact(
        artifact("r2", representation_class="ambient_adjusted_counts"),
        basis=("ambient:arm",),
    )
    flow.insert(
        step(
            "sensitivity",
            link("counts", "r2", immutable=True),
            aim_id="first",
            branch_kind="sensitivity",
        )
    )
    flow.record_basis("ambient:arm", "learned_state", digest("revised"))

    with flow.authority._execution_tx(flow.lineage_id) as db:
        assert flow._state(db).generations["sensitivity"] == 2
        assert tuple(
            db.execute(
                "SELECT primary_branch_id,epistemic_state,invalidated_by_basis,"
                "claim_tier FROM aim_epistemic_state WHERE lineage_id=? "
                "AND aim_id='first'",
                (flow.lineage_id,),
            ).fetchone()
        ) == (None, "E3", "ambient:arm", "none")
        assert registry.read(plan.family_id, connection=db).plan == plan
        assert aims.require_ready("first", connection=db) == before


def test_literature_retraction_preserves_joint_release_but_stales_claim(
    workspace_tmp_path,
):
    from devbench.core.thesis_blinded_review import BlindedAimAssessment
    from devbench.engine.epistemic_graph import add_edge, propagate_invalidation
    from devbench.platform.thesis_aims import _binding, _outcome_current

    flow, executor, envelope = _fixture(workspace_tmp_path, step_id="fit", insert=False)
    node, spec, inputs = executor.validate(envelope)
    other, second, other_inputs = _second_cohort(
        flow, executor, node, spec, inputs, peer_signal=False
    )
    sid = flow.lineage_id
    aims = ThesisAimLifecycle(
        flow.ledger,
        sid,
        authorize_operator=lambda a: a == "researcher",
        verify_blinded_review=lambda subject, a: a.receipt_sha256
        == digest(subject.sha256() + a.reviewer),
    )
    plan, _ = _propose_pool(aims, spec, node.step_id, second=second)
    definition = flow._read_projection(
        lambda db: aims._projection(db)[0].aims["first"].definition
    )
    aims.revise(
        definition.model_copy(update={"blinded_review_required": True}),
        actor="researcher",
        rationale="Require independent review of the pooled claim.",
    )
    registry = ThesisJointBHRegistry(aims)
    _freeze(registry, plan)
    for name in plan.aim_ids:
        _approve(aims, name)
    binding = aims.require_ready("first")
    design = _bind_fit(flow, node, executor, spec)
    _bind_fit(flow, other, executor, second, aim_id="second")
    actions = _research_actions(
        flow,
        executor,
        {**inputs, **{"other-" + k: v for k, v in other_inputs.items()}},
        {
            "sha256": design,
            "metrics": {"estimable": True},
            "scientific_validity_established": False,
        },
        step_ids=(node.step_id, other.step_id),
    )
    for fit in (node, other):
        assert actions.perform_adaptive(flow, fit.step_id)["status"] == "succeeded"
    release = actions.publish_joint_bh(flow, plan.family_id)
    for aim_id, fit, version in (("first", node, 2), ("second", other, 1)):
        result = flow.current_use(fit.step_id, "result", purpose="export")
        outcome = AimOutcome(
            status="supported",
            rationale="Synthetic pooled comparison.",
            uncertainty="Limited to this fixture.",
            evidence=(
                {
                    "step_id": fit.step_id,
                    "receipt_sha256": release.receipt_sha256(),
                    "artifact_sha256": result.sha256,
                },
            ),
        )
        if aim_id == "first":
            reviewers = ("reader-a", "reader-b")
            aims.open_blinded_review(
                aim_id,
                version=version,
                outcome=outcome,
                reviewers=reviewers,
                actor="researcher",
                rationale="Review the scoped outcome.",
                masked_packet_sha256=digest("masked comparison"),
            )
            subject = flow._read_projection(
                lambda db: aims._projection(db)[0]
                .aims["first"]
                .review_panel.subject.sha256()
            )
            for reader in reviewers:
                aims.submit_blinded_review(
                    aim_id,
                    version=version,
                    assessment=BlindedAimAssessment(
                        reviewer=reader,
                        subject_sha256=subject,
                        receipt_sha256=digest(subject + reader),
                        ratings=dict.fromkeys(
                            (
                                "units",
                                "design",
                                "provenance",
                                "claim_scope",
                                "alternatives",
                                "follow_up",
                            ),
                            "supports",
                        ),
                        rationale="Reviewed the masked fixture.",
                    ),
                )
        aims.record_outcome(aim_id, version=version, **outcome.model_dump())

    basis = "literature:cohort-study"
    with flow.authority._execution_tx(sid) as db:
        first = aims._projection(db)[0].aims["first"]
        assert _outcome_current(first, aims._evidence_context(db))
        # Supply the remaining gate projections and seal for the S1 precondition.
        revision = flow.authority._revision(db, sid)
        for aim_id, version, gate in (
            ("first", 2, "design_promotion_E5"),
            ("second", 1, "design_promotion_E5"),
            ("second", 1, "claim_release_E6"),
        ):
            review_id = aim_id + gate
            db.execute(
                "INSERT INTO critic_reviews VALUES "
                "(?,?,?,?,?,'deterministic_verifier',?,?,'passed','[]',?)",
                (
                    sid,
                    review_id,
                    aim_id,
                    version,
                    gate,
                    digest(review_id),
                    digest(review_id),
                    revision,
                ),
            )
        aim_revision = db.execute(
            "SELECT max(updated_revision) FROM aim_epistemic_state WHERE lineage_id=?",
            (sid,),
        ).fetchone()[0]
        flow.authority._event(
            db,
            sid,
            "research_package_sealed",
            {
                "outcome": "completed",
                "clinical_release_allowed": False,
                "package_root_sha256": digest("sealed"),
                "aims_revision": aim_revision,
            },
        )
        assert flow.stopping_condition(connection=db) == {
            "condition": "S1",
            "status": "completed",
        }
        add_edge(db, sid, "basis", basis, "aim", "first", "claim")
        propagate_invalidation(
            db, sid, [("basis", basis, "claim")], "literature_corpus_source_retracted"
        )

    with flow.authority._execution_tx(sid) as db:
        assert registry.read(plan.family_id, connection=db).plan == plan
        first = aims._projection(db)[0].aims["first"]
        assert _binding(first) == binding
        assert not _outcome_current(first, aims._evidence_context(db))
        assert tuple(
            db.execute(
                "SELECT epistemic_state,invalidated_by_basis,claim_tier "
                "FROM aim_epistemic_state WHERE lineage_id=? AND aim_id='first'",
                (sid,),
            ).fetchone()
        ) == ("E3", basis, "none")
        assert flow.stopping_condition(connection=db) is None
    panel = next(
        row["blinded_review"]
        for row in aims.scientific_context()["research_aims"]
        if row["aim_id"] == "first"
    )
    assert (panel["status"], panel["adjudicated"], panel["reason"]) == (
        "stale_evidence",
        False,
        "thesis_aim_claim_stale",
    )
    assert (
        flow.current_use(node.step_id, "result", purpose="cache")
        == release.outputs["first"]
    )


@pytest.mark.parametrize(
    ("initial", "phase", "later", "use"),
    [
        ("qc-mask:arm", "E1", "literature:doi1", "claim"),
        ("donor-forensics:arm", "E0", "literature:doi1", "claim"),
        ("donor-forensics:arm", "E0", "qc-mask:arm", "compute"),
    ],
)
def test_less_severe_invalidation_keeps_active_compute_block(
    workspace_tmp_path, initial, phase, later, use
):
    from devbench.engine.epistemic_graph import add_edge, propagate_invalidation
    from tests.test_thesis_aims import _lifecycle

    flow, aims = _lifecycle(workspace_tmp_path)
    sid = flow.lineage_id
    aims.propose(_aim("target"))
    _approve(aims, "target")
    assert aims.require_ready("target").version == 1

    for basis, edge_use in ((initial, "compute"), (later, use)):
        with flow.authority._execution_tx(sid) as db:
            add_edge(db, sid, "basis", basis, "aim", "target", edge_use)
            report = propagate_invalidation(
                db, sid, [("basis", basis, edge_use)], "correction"
            )
            assert report.impact[("aim", "target")] == edge_use
        with flow._read_connection() as db:
            row = db.execute(
                "SELECT epistemic_state,invalidated_by_basis FROM aim_epistemic_state "
                "WHERE lineage_id=? AND aim_id='target'",
                (sid,),
            ).fetchone()
            assert tuple(row) == (phase, initial)
            assert aims._projection(db)[0].aims["target"].invalidated_by == initial
            with pytest.raises(
                OperationBlocked, match="thesis_aim_approval_or_revision_required"
            ):
                aims.require_ready("target", connection=db)


def test_revised_aim_accepts_claim_only_invalidation_with_current_joint_family(
    workspace_tmp_path,
):
    from devbench.engine.epistemic_graph import add_edge, propagate_invalidation

    flow, executor, envelope = _fixture(workspace_tmp_path, insert=False)
    _, spec, _ = executor.validate(envelope)
    sid = flow.lineage_id
    aims = ThesisAimLifecycle(
        flow.ledger, sid, authorize_operator=lambda a: a == "researcher"
    )
    plan, _ = _propose_pool(aims, spec, "primary-fit")
    with flow.authority._execution_tx(sid) as db:
        add_edge(db, sid, "basis", "donor-forensics:arm", "aim", "first", "compute")
        propagate_invalidation(
            db, sid, [("basis", "donor-forensics:arm", "compute")], "mapping_corrected"
        )
        first = aims._projection(db)[0].aims["first"]
        assert first.invalidated_by == "donor-forensics:arm"

    aims.revise(
        first.definition, actor="researcher", rationale="Use the corrected mapping"
    )
    registry = ThesisJointBHRegistry(aims)
    _freeze(registry, plan)
    for name in plan.aim_ids:
        _approve(aims, name)
    binding = aims.require_ready("first")
    assert binding.version == 2
    with flow.authority._execution_tx(sid) as db:
        query = (
            "SELECT aim_version,epistemic_state,invalidated_by_basis "
            "FROM aim_epistemic_state WHERE lineage_id=? AND aim_id='first'"
        )
        assert tuple(db.execute(query, (sid,)).fetchone()) == (2, "E0", None)
        basis = "literature:doi1"
        add_edge(db, sid, "basis", basis, "aim", "first", "claim")
        propagate_invalidation(
            db, sid, [("basis", basis, "claim")], "literature_corpus_source_retracted"
        )
        assert tuple(db.execute(query, (sid,)).fetchone()) == (2, "E3", basis)
    assert aims.require_ready("first") == binding
    retained = registry.read(plan.family_id)
    assert retained.plan == plan and retained.aim_versions["first"] == 2
