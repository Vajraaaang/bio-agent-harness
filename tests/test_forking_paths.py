"""Concise adversarial tests for G5 forking-paths accounting and critic selection-bias holds."""

from __future__ import annotations

import re
from typing import Any

from devharness.bio.critic import (
    evaluate_forking_paths_holds,
    redact_pii_preserve_genes,
    validate_claim_scope,
)
from devharness.bio.forking_paths import (
    HOLD_EXTERNAL_COHORT_PEEKING,
    HOLD_RETIRED_BRANCH_PEEKING,
    HOLD_UNSPLIT_COHORT_PEEKING,
    OUTCOME_BLIND_KERNELS,
    OUTCOME_REVEALING_KERNELS,
    ArtifactNode,
    BranchSummary,
    EpistemicTransitionSummary,
    ForkingPathsInput,
    LineageEdge,
    PlanSummary,
    RunAuditRecord,
    audit_run_forking_paths,
    classify_kernel,
    is_outcome_revealing_run,
    summarize_session_forking_paths,
)
from devharness.bio.kernels.registry import KERNEL_CATALOG
from devharness.custody.canonical import canonical_json_bytes
from devharness.interfaces.workspace_ops import SENSITIVE_PII_KEYS


def _art(
    aid: str,
    sha: str,
    *,
    lane: Any = "intake",
    mclass: str = "raw_integer_counts",
    count_1: bool = True,
    fold_index: Any = None,
    unit_hashes: tuple[str, ...] = (),
    matrix_sha: str | None = None,
    values_sha: str | None = None,
    centered_sha: str | None = None,
    f_sketch: tuple[str, ...] = (),
    s_sketch: tuple[str, ...] = (),
    op: str | None = None,
) -> ArtifactNode:
    return ArtifactNode(
        artifact_id=aid,
        sha256=sha,
        source_lane=lane,
        measurement_class=mclass,
        count_1_verified=count_1,
        fold_index=fold_index,
        biological_unit_hashes=unit_hashes,
        input_matrix_sha256=matrix_sha,
        input_matrix_values_sha256=values_sha,
        input_matrix_centered_sha256=centered_sha,
        input_matrix_feature_sketch=f_sketch,
        input_matrix_sample_sketch=s_sketch,
        transform_operation=op,
    )


def _run(
    rid: str,
    *,
    pid: str | None = None,
    bid: str = "b_main",
    aim: str | None = "aim1",
    kid: str = "bulk_de",
    lane: Any = "tier1_curated",
    purpose: Any = "confirmatory",
    status: Any = "completed",
    seq: int | None = 10,
    inputs: tuple[str, ...] = (),
    outputs: tuple[str, ...] = (),
    file_shas: tuple[str, ...] = (),
    matrix_sha: str | None = None,
    values_sha: str | None = None,
    centered_sha: str | None = None,
    f_sketch: tuple[str, ...] = (),
    s_sketch: tuple[str, ...] = (),
    unit_hashes: tuple[str, ...] = (),
    f1_id: str | None = None,
    f2_id: str | None = None,
    f1_sha: str | None = None,
    f2_sha: str | None = None,
) -> RunAuditRecord:
    return RunAuditRecord(
        run_id=rid,
        plan_id=pid or f"plan_{rid}",
        branch_id=bid,
        aim_id=aim,
        kernel_id=kid,
        execution_lane=lane,
        purpose=purpose,
        status=status,
        event_seq=seq,
        input_artifact_ids=inputs,
        output_artifact_ids=outputs,
        input_file_sha256s=file_shas,
        input_matrix_sha256=matrix_sha,
        input_matrix_values_sha256=values_sha,
        input_matrix_centered_sha256=centered_sha,
        input_matrix_feature_sketch=f_sketch,
        input_matrix_sample_sketch=s_sketch,
        biological_unit_hashes=unit_hashes,
        fold_1_artifact_id=f1_id,
        fold_2_artifact_id=f2_id,
        fold_1_sha256=f1_sha,
        fold_2_sha256=f2_sha,
    )


def test_kernel_classification_sync_and_fail_closed() -> None:
    assert OUTCOME_REVEALING_KERNELS.isdisjoint(OUTCOME_BLIND_KERNELS)
    assert set(KERNEL_CATALOG) <= (OUTCOME_REVEALING_KERNELS | OUTCOME_BLIND_KERNELS)

    for kid in OUTCOME_BLIND_KERNELS:
        assert classify_kernel(kid) == "outcome_blind"
        assert classify_kernel(kid, execution_lane="tier2_exploratory") == "outcome_revealing"

    for kid in (
        "bulk_de",
        "exploratory_python",
        "exploratory_r",
        "exploratory_script",
        "spatial_domains_deconv",
        "future_unclassified_kernel",
    ):
        assert classify_kernel(kid) == "outcome_revealing"

    assert is_outcome_revealing_run(_run("r_ok", kid="bulk_de", status="completed"))
    assert is_outcome_revealing_run(
        _run("r_abst_out", kid="bulk_de", status="abstained", outputs=("out_1",))
    )
    assert not is_outcome_revealing_run(_run("r_abst_empty", kid="bulk_de", status="abstained"))
    for st in ("failed", "cancelled", "queued", "running"):
        assert not is_outcome_revealing_run(_run(f"r_{st}", kid="bulk_de", status=st))
    assert not is_outcome_revealing_run(_run("r_blind", kid="matrix_audit", status="completed"))


def test_clean_workflows_have_zero_false_positives() -> None:
    data = ForkingPathsInput(
        session_id="sess_clean",
        branches=(
            BranchSummary(branch_id="b_main", status="active"),
            BranchSummary(branch_id="b_ret", parent_branch_id="b_main", status="retired"),
        ),
        artifacts=(
            _art("in_a", "sha_a", unit_hashes=("u1", "u2")),
            _art("in_b", "sha_b", unit_hashes=("u3", "u4")),
        ),
        runs=(
            _run(
                "r_audit",
                bid="b_ret",
                kid="matrix_audit",
                purpose="exploratory",
                seq=2,
                inputs=("in_a",),
            ),
            _run(
                "r_fail",
                bid="b_main",
                kid="bulk_de",
                purpose="exploratory",
                status="failed",
                seq=3,
                inputs=("in_a",),
            ),
            _run(
                "r_other",
                bid="b_main",
                kid="bulk_de",
                purpose="exploratory",
                seq=4,
                inputs=("in_b",),
            ),
            _run(
                "r_peer",
                bid="b_main",
                aim="aim1",
                kid="bulk_de",
                purpose="confirmatory",
                seq=5,
                inputs=("in_a",),
            ),
            _run(
                "r_target",
                bid="b_main",
                aim="aim2",
                kid="bulk_de",
                purpose="confirmatory",
                seq=10,
                inputs=("in_a",),
            ),
            _run(
                "r_post",
                bid="b_main",
                kid="bulk_de",
                purpose="exploratory",
                seq=20,
                inputs=("in_a",),
            ),
        ),
    )
    uncommitted = audit_run_forking_paths(data, target_run_id="r_target")
    assert uncommitted.requires_l1_cap
    assert uncommitted.max_supported_tier == "L1"
    assert uncommitted.holds == (HOLD_UNSPLIT_COHORT_PEEKING,)
    assert {r.run_id for r in uncommitted.unexempted_peeking_runs} == {"r_peer", "r_fail"}
    # A missing exposure record is not proof of no access. Commitments for
    # the two peers cannot excuse the separate failed exploratory attempt.

    # Independent fixture declarations precede any outcomes. Reserve sequence 1
    # for intake and 2–3 for commitments, preserving the original run order.
    intake = {"in_a": (1, "sha_a")}
    commitments = (("plan_r_peer", "aim1", 2), ("plan_r_target", "aim2", 3))
    plans = tuple(
        PlanSummary(
            plan_id=pid,
            aim_id=aim,
            branch_id="b_main",
            purpose="confirmatory",
            execution_lane="tier1_curated",
            kernel_id="bulk_de",
            calibration_status="uncalibrated_L1",
            frozen_event_seq=seq,
            inputs_precommitted=intake["in_a"][0] < seq
            and intake["in_a"][1] == data.artifacts[0].sha256,
        )
        for pid, aim, seq in commitments
    )
    runs = tuple(
        run.model_copy(update={"event_seq": run.event_seq + 3})
        if run.event_seq is not None
        else run
        for run in data.runs
    )
    data = data.model_copy(update={"plans": plans, "runs": runs})
    unresolved = audit_run_forking_paths(data, target_run_id="r_target")
    assert unresolved.requires_l1_cap
    # Unresolved first access gives no lower bound against which the two
    # commitments can be ordered, so the peer cannot be exempted either.
    exposure = {r.run_id: r for r in unresolved.unexempted_peeking_runs}
    assert set(exposure) == {"r_fail", "r_peer"}
    assert exposure["r_fail"].access_unresolved

    # Matched study with a failed exploratory run on the disjoint cohort.
    disjoint = tuple(
        r.model_copy(update={"input_artifact_ids": ("in_b",)}) if r.run_id == "r_fail" else r
        for r in runs
    )
    audit = audit_run_forking_paths(
        data.model_copy(update={"runs": disjoint}), target_run_id="r_target"
    )
    assert not audit.requires_l1_cap
    assert audit.max_supported_tier == "L3"
    assert audit.holds == ()
    assert audit.active_confirmatory_peer_count == 1
    assert audit.outcome_blind_prior_count == 1
    assert (
        validate_claim_scope(
            claim_type="differential_expression",
            design_kind="observational",
            calibration_status="calibrated_L2",
            requested_tier="L3",
            forking_paths_audit=audit,
        )
        == []
    )


def test_cohort_matching_and_peeking_holds_across_vectors() -> None:
    base_artifacts = (
        _art("raw_a", "sha_raw_a", unit_hashes=("u1", "u2")),
        _art("qc_a1", "sha_qc1", lane="tier1_curated"),
        _art("qc_a2", "sha_qc2", lane="tier1_curated"),
        _art("de_out", "sha_de_out", lane="tier1_curated", mclass="derived_result"),
        _art("dup_raw", "sha_raw_a"),
    )
    base_edges = (
        LineageEdge(child_artifact_id="qc_a1", parent_artifact_id="raw_a", relation="qc"),
        LineageEdge(child_artifact_id="qc_a2", parent_artifact_id="raw_a", relation="qc"),
        LineageEdge(child_artifact_id="de_out", parent_artifact_id="qc_a1", relation="de"),
    )

    # Exploratory python on staged raw_a vs confirmatory on unregistered copy via file_shas,
    # plus matrix/values/centered/sketch/unit/downstream/retired/unfrozen benchmark vectors.
    scenarios: list[tuple[RunAuditRecord, tuple[str, ...]]] = [
        (
            _run("p_mat", purpose="exploratory", seq=2, matrix_sha="m1"),
            (HOLD_UNSPLIT_COHORT_PEEKING,),
        ),
        (
            _run("p_val", purpose="exploratory", seq=2, values_sha="v1"),
            (HOLD_UNSPLIT_COHORT_PEEKING,),
        ),
        (
            _run("p_cen", purpose="exploratory", seq=2, centered_sha="c1"),
            (HOLD_UNSPLIT_COHORT_PEEKING,),
        ),
        (
            _run("p_sk", purpose="exploratory", seq=2, f_sketch=("G1", "G2", "G3", "G4")),
            (HOLD_UNSPLIT_COHORT_PEEKING,),
        ),
        (
            _run("p_qc", purpose="exploratory", seq=2, inputs=("qc_a1",)),
            (HOLD_UNSPLIT_COHORT_PEEKING,),
        ),
        (
            _run("p_dup", purpose="exploratory", seq=2, inputs=("dup_raw",)),
            (HOLD_UNSPLIT_COHORT_PEEKING,),
        ),
        (
            _run("p_ulm", kid="pathways_ulm", purpose="exploratory", seq=2, inputs=("de_out",)),
            (HOLD_UNSPLIT_COHORT_PEEKING,),
        ),
        (
            _run(
                "p_tier2",
                kid="exploratory_python",
                lane="tier2_exploratory",
                purpose="exploratory",
                seq=2,
                inputs=("raw_a",),
            ),
            (HOLD_UNSPLIT_COHORT_PEEKING,),
        ),
        (
            _run("p_bench", purpose="benchmark", seq=2, inputs=("qc_a1",)),
            (HOLD_UNSPLIT_COHORT_PEEKING,),
        ),
        (
            _run("p_ret_conf", bid="b_ret", purpose="confirmatory", seq=2, inputs=("qc_a1",)),
            (HOLD_RETIRED_BRANCH_PEEKING,),
        ),
        (
            _run("p_ret_exp", bid="b_ret", purpose="exploratory", seq=2, inputs=("qc_a1",)),
            (HOLD_UNSPLIT_COHORT_PEEKING, HOLD_RETIRED_BRANCH_PEEKING),
        ),
    ]

    target = _run(
        "r_conf",
        seq=10,
        inputs=("qc_a2",),
        file_shas=("sha_raw_a",),
        matrix_sha="m1",
        values_sha="v1",
        centered_sha="c1",
        f_sketch=("G1", "G2", "G3", "G5"),
        unit_hashes=("u1",),
    )
    branches = (
        BranchSummary(branch_id="b_main", status="active"),
        BranchSummary(branch_id="b_ret", parent_branch_id="b_main", status="retired"),
    )
    for cand, expected_holds in scenarios:
        audit = audit_run_forking_paths(
            ForkingPathsInput(
                session_id="sess_vec",
                branches=branches,
                artifacts=base_artifacts,
                artifact_lineage=base_edges,
                runs=(cand, target),
            ),
            target_run_id="r_conf",
        )
        assert audit.requires_l1_cap
        assert audit.max_supported_tier == "L1"
        assert audit.holds == expected_holds
        assert audit.holds_for_tier("L1") == []
        assert audit.holds_for_tier("L2") == list(expected_holds)
        assert audit.selection_bias_disclosure is not None

    # L3 external cohort peeking triggers HOLD_EXTERNAL_COHORT_PEEKING only at L3.
    clean_audit = audit_run_forking_paths(
        ForkingPathsInput(session_id="s_clean", runs=(_run("r_p", seq=5),)),
        target_run_id="r_p",
    )
    peeked_ext = audit_run_forking_paths(
        ForkingPathsInput(
            session_id="s_ext",
            artifacts=base_artifacts,
            artifact_lineage=base_edges,
            runs=(scenarios[0][0], target),
        ),
        target_run_id="r_conf",
    )
    assert (
        evaluate_forking_paths_holds(
            primary_audit=clean_audit, external_audit=peeked_ext, requested_tier="L2"
        )
        == []
    )
    assert evaluate_forking_paths_holds(
        primary_audit=clean_audit, external_audit=peeked_ext, requested_tier="L3"
    ) == [HOLD_EXTERNAL_COHORT_PEEKING]


def test_countsplit_disjoint_fold_proof_and_attacks() -> None:
    branches = (
        BranchSummary(branch_id="b_main", status="active"),
        BranchSummary(branch_id="b_exp", parent_branch_id="b_main", status="retired"),
    )
    artifacts = (
        _art("raw", "sha_raw", unit_hashes=("u1", "u2")),
        _art("f1", "sha_f1", lane="tier1_curated", fold_index=1, unit_hashes=("u1", "u2")),
        _art("f2", "sha_f2", lane="tier1_curated", fold_index=2, unit_hashes=("u1", "u2")),
        _art("f1_qc", "sha_f1_qc", lane="tier1_curated"),
        _art("f2_qc", "sha_f2_qc", lane="tier1_curated"),
        _art("f1_de", "sha_f1_de", lane="tier1_curated", mclass="derived_result"),
        _art("merged_both", "sha_mb", lane="tier1_curated", op="merge_cohorts"),
        _art("merged_raw", "sha_mr", lane="tier1_curated", op="merge_cohorts"),
        _art("smuggled", "sha_sm", lane="tier1_curated", op="merge_cohorts"),
        _art("f1_b", "sha_f1_b", lane="tier1_curated", fold_index=1),
        _art("f2_b", "sha_f2_b", lane="tier1_curated", fold_index=2),
    )
    edges = (
        LineageEdge(child_artifact_id="f1", parent_artifact_id="raw", relation="countsplit_fold"),
        LineageEdge(child_artifact_id="f2", parent_artifact_id="raw", relation="countsplit_fold"),
        LineageEdge(child_artifact_id="f1_qc", parent_artifact_id="f1", relation="qc"),
        LineageEdge(child_artifact_id="f2_qc", parent_artifact_id="f2", relation="qc"),
        LineageEdge(child_artifact_id="f1_de", parent_artifact_id="f1_qc", relation="de"),
        LineageEdge(child_artifact_id="merged_both", parent_artifact_id="f1_qc", relation="merge"),
        LineageEdge(child_artifact_id="merged_both", parent_artifact_id="f2_qc", relation="merge"),
        LineageEdge(child_artifact_id="merged_raw", parent_artifact_id="f2_qc", relation="merge"),
        LineageEdge(child_artifact_id="merged_raw", parent_artifact_id="raw", relation="merge"),
        LineageEdge(child_artifact_id="smuggled", parent_artifact_id="f2_qc", relation="merge"),
        LineageEdge(child_artifact_id="f1_b", parent_artifact_id="raw", relation="countsplit_fold"),
        LineageEdge(child_artifact_id="f2_b", parent_artifact_id="raw", relation="countsplit_fold"),
    )
    s1 = _run(
        "s1",
        kid="scrna_nb_countsplit",
        purpose="exploratory",
        seq=2,
        inputs=("raw",),
        outputs=("f1", "f2"),
        f1_id="f1",
        f2_id="f2",
        f1_sha="sha_f1",
        f2_sha="sha_f2",
    )
    s2 = _run(
        "s2",
        kid="scrna_nb_countsplit",
        purpose="exploratory",
        seq=3,
        inputs=("raw",),
        outputs=("f1_b", "f2_b"),
        f1_id="f1_b",
        f2_id="f2_b",
        f1_sha="sha_f1_b",
        f2_sha="sha_f2_b",
    )
    exp_f1_ulm = _run(
        "exp_ulm",
        bid="b_exp",
        kid="pathways_ulm",
        purpose="exploratory",
        seq=4,
        inputs=("f1_de",),
        matrix_sha="m_f1",
    )
    conf_f2 = _run(
        "conf_f2",
        bid="b_main",
        kid="bulk_de",
        purpose="confirmatory",
        seq=10,
        inputs=("f2_qc",),
        matrix_sha="m_f2",
    )

    # Valid multi-step opposite-fold split (even with retired exploratory branch) PASSES.
    clean = audit_run_forking_paths(
        ForkingPathsInput(
            session_id="sess_cs",
            branches=branches,
            artifacts=artifacts,
            artifact_lineage=edges,
            runs=(s1, exp_f1_ulm, conf_f2),
        ),
        target_run_id="conf_f2",
    )
    assert not clean.requires_l1_cap
    assert clean.countsplit_proof.verified
    assert clean.countsplit_proof.exempt_prior_run_ids == ("exp_ulm",)

    # Attacks: merged folds, merged raw, single-parent merge_cohorts, raw peek, fold_2 peek,
    # cross-split S1!=S2, tier2 staging both folds, failed split, identical digests.
    attack_cases = [
        ((s1, exp_f1_ulm, _run("t_mb", seq=10, inputs=("merged_both",))), "t_mb"),
        ((s1, exp_f1_ulm, _run("t_mr", seq=10, inputs=("merged_raw",))), "t_mr"),
        ((s1, exp_f1_ulm, _run("t_sm", seq=10, inputs=("smuggled",))), "t_sm"),
        ((s1, _run("raw_peek", purpose="exploratory", seq=1, inputs=("raw",)), conf_f2), "conf_f2"),
        (
            (s1, _run("f2_peek", purpose="exploratory", seq=5, inputs=("f2_qc",)), conf_f2),
            "conf_f2",
        ),
        ((s1, s2, exp_f1_ulm, _run("t_s2", seq=10, inputs=("f2_b",))), "t_s2"),
        (
            (
                s1,
                _run(
                    "t2_both",
                    kid="exploratory_python",
                    lane="tier2_exploratory",
                    purpose="exploratory",
                    seq=5,
                    inputs=("f1",),
                    file_shas=("sha_f2",),
                ),
                conf_f2,
            ),
            "conf_f2",
        ),
        (
            (
                _run(
                    "s_fail",
                    kid="scrna_nb_countsplit",
                    purpose="exploratory",
                    status="failed",
                    seq=2,
                    inputs=("raw",),
                    f1_id="f1",
                    f2_id="f2",
                ),
                exp_f1_ulm,
                conf_f2,
            ),
            "conf_f2",
        ),
        (
            (
                _run(
                    "s_ident",
                    kid="scrna_nb_countsplit",
                    purpose="exploratory",
                    seq=2,
                    inputs=("raw",),
                    f1_id="f1",
                    f2_id="f2",
                    f1_sha="same",
                    f2_sha="same",
                ),
                exp_f1_ulm,
                conf_f2,
            ),
            "conf_f2",
        ),
    ]
    for runs_tuple, tid in attack_cases:
        attack_audit = audit_run_forking_paths(
            ForkingPathsInput(
                session_id="sess_cs_atk",
                branches=branches,
                artifacts=artifacts,
                artifact_lineage=edges,
                runs=runs_tuple,
            ),
            target_run_id=tid,
        )
        assert attack_audit.requires_l1_cap, f"Expected hold for attack target {tid}"


def test_prefrozen_e4_protocol_and_attacks() -> None:
    branches = (
        BranchSummary(branch_id="b_main", status="active"),
        BranchSummary(
            branch_id="b_lose",
            parent_branch_id="b_main",
            status="retired",
            created_seq=2,
            retired_seq=14,
        ),
    )
    art = (_art("raw", "sha_raw", unit_hashes=("u1", "u2")),)
    p_b1 = PlanSummary(
        plan_id="p_b1",
        branch_id="b_main",
        aim_id="aim1",
        purpose="benchmark",
        execution_lane="tier1_curated",
        kernel_id="bulk_de",
        calibration_status="calibrated_L2",
        frozen_event_seq=4,
    )
    p_b2 = PlanSummary(
        plan_id="p_b2",
        branch_id="b_lose",
        aim_id="aim1",
        purpose="benchmark",
        execution_lane="tier1_curated",
        kernel_id="bulk_de",
        calibration_status="calibrated_L2",
        frozen_event_seq=5,
    )
    p_late = PlanSummary(
        plan_id="p_late",
        branch_id="b_lose",
        aim_id="aim1",
        purpose="benchmark",
        execution_lane="tier1_curated",
        kernel_id="bulk_de",
        calibration_status="calibrated_L2",
        frozen_event_seq=12,
    )
    t_e4 = EpistemicTransitionSummary(
        aim_id="aim1", from_state="E2", to_state="E4", plan_id="p_b1", event_seq=6
    )
    r_b1 = _run("r_b1", pid="p_b1", bid="b_main", purpose="benchmark", seq=10, inputs=("raw",))
    r_b2 = _run("r_b2", pid="p_b2", bid="b_lose", purpose="benchmark", seq=11, inputs=("raw",))
    r_conf = _run("r_conf", bid="b_main", purpose="confirmatory", seq=20, inputs=("raw",))

    clean = audit_run_forking_paths(
        ForkingPathsInput(
            session_id="s_e4",
            branches=branches,
            plans=(p_b1, p_b2),
            transitions=(t_e4,),
            artifacts=art,
            runs=(r_b1, r_b2, r_conf),
        ),
        target_run_id="r_conf",
    )
    assert not clean.requires_l1_cap
    assert clean.e4_protocol_proof.verified
    assert clean.e4_protocol_proof.exempt_prior_run_ids == ("r_b1", "r_b2")

    # Retroactive E4 after peeking, dummy E4 + ad-hoc exploratory_python, adaptive second plan.
    retro = audit_run_forking_paths(
        ForkingPathsInput(
            session_id="s_e4_retro",
            branches=branches,
            plans=(p_b1,),
            transitions=(t_e4,),
            artifacts=art,
            runs=(_run("early", purpose="exploratory", seq=2, inputs=("raw",)), r_b1, r_conf),
        ),
        target_run_id="r_conf",
    )
    assert retro.requires_l1_cap and not retro.e4_protocol_proof.verified

    adhoc = audit_run_forking_paths(
        ForkingPathsInput(
            session_id="s_e4_adhoc",
            branches=branches,
            plans=(p_b1,),
            transitions=(t_e4,),
            artifacts=art,
            runs=(
                r_b1,
                _run(
                    "adhoc",
                    kid="exploratory_python",
                    lane="tier2_exploratory",
                    purpose="exploratory",
                    seq=12,
                    inputs=("raw",),
                ),
                r_conf,
            ),
        ),
        target_run_id="r_conf",
    )
    assert adhoc.requires_l1_cap and not adhoc.e4_protocol_proof.verified

    adaptive = audit_run_forking_paths(
        ForkingPathsInput(
            session_id="s_e4_adapt",
            branches=branches,
            plans=(p_b1, p_late),
            transitions=(t_e4,),
            artifacts=art,
            runs=(
                r_b1,
                _run(
                    "r_late",
                    pid="p_late",
                    bid="b_lose",
                    purpose="benchmark",
                    seq=14,
                    inputs=("raw",),
                ),
                r_conf,
            ),
        ),
        target_run_id="r_conf",
    )
    assert adaptive.requires_l1_cap and not adaptive.e4_protocol_proof.verified


def _assert_pii_safe_keys(obj: Any) -> None:
    if isinstance(obj, dict):
        for k, v in obj.items():
            norm = re.sub(r"[^a-z0-9]", "", k.lower())
            assert norm not in SENSITIVE_PII_KEYS, f"PII key collision: {k}"
            _assert_pii_safe_keys(v)
    elif isinstance(obj, list):
        for item in obj:
            _assert_pii_safe_keys(item)


def test_determinism_cycle_safety_and_pii_safety() -> None:
    branches = (BranchSummary(branch_id="b_main", status="active"),)
    artifacts = (
        _art("a1", "s1", unit_hashes=("h1",)),
        _art("a2", "s2", unit_hashes=("h1",)),
    )
    cyclic_edges = (
        LineageEdge(child_artifact_id="a1", parent_artifact_id="a2", relation="cyc"),
        LineageEdge(child_artifact_id="a2", parent_artifact_id="a1", relation="cyc"),
    )
    r_exp = _run("r1", purpose="exploratory", seq=2, inputs=("a1",))
    r_conf = _run("r2", purpose="confirmatory", seq=5, inputs=("a2",))

    d1 = ForkingPathsInput(
        session_id="s_det",
        branches=branches,
        artifacts=artifacts,
        artifact_lineage=cyclic_edges,
        runs=(r_exp, r_conf),
    )
    d2 = ForkingPathsInput(
        session_id="s_det",
        branches=branches,
        artifacts=tuple(reversed(artifacts)),
        artifact_lineage=tuple(reversed(cyclic_edges)),
        runs=(r_conf, r_exp),
    )
    a1 = audit_run_forking_paths(d1, target_run_id="r2")
    a2 = audit_run_forking_paths(d2, target_run_id="r2")
    assert canonical_json_bytes(a1.to_report_dict()) == canonical_json_bytes(a2.to_report_dict())

    summary = summarize_session_forking_paths(d1)
    assert summary.any_l1_cap_active
    assert summary.flagged_confirmatory_run_ids == ("r2",)
    assert summary.clinical_release_allowed is False
    assert a1.clinical_release_allowed is False
    assert a1.selection_bias_disclosure is not None
    assert redact_pii_preserve_genes(a1.selection_bias_disclosure) == a1.selection_bias_disclosure
    assert summary.disclosure is not None
    assert redact_pii_preserve_genes(summary.disclosure) == summary.disclosure
    _assert_pii_safe_keys(a1.to_report_dict())
    _assert_pii_safe_keys(summary.to_report_dict())
