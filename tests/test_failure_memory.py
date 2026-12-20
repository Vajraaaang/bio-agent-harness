"""Tests for verified DAG object reads, typed backtracks, and G8 failure memory."""

from __future__ import annotations

import os
import sqlite3
import tempfile
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest

from devharness.custody import (
    BACKTRACK_TRIGGERS,
    DEFAULT_OBJECT_READ_LIMIT,
    CustodyLedger,
    ExecutionDAG,
    add_dependency_edge,
    backtrack_branch,
    classify_failure,
    collect_invalidated_compute_ids,
    compute_failure_fingerprint,
    match_deterministic_failure_loop,
    project_dead_ends,
    propagate_invalidation,
    propose_aim,
    recommend_checkpoint,
    transition_aim,
)
from devharness.custody.canonical import (
    canonical_json_bytes,
    canonical_json_str,
    sha256_bytes,
    sha256_json,
)
from devharness.custody.policy import init_workspace_policy


def _init_env(tmpdir: str, *, session_id: str = "s1") -> tuple[Path, CustodyLedger, ExecutionDAG]:
    ws = Path(tmpdir).resolve() / "ws"
    init_workspace_policy(ws, "public_only")
    ledger = CustodyLedger(
        ws / ".devharness-daemon" / "devharness.sqlite3", workspace_mode="public_only"
    )
    dag = ExecutionDAG(ws / ".devharness-daemon" / "dag")
    ledger.create_session(session_id=session_id, title="G8", workspace_mode="public_only")
    return ws, ledger, dag


def _seed_run(
    ledger: CustodyLedger,
    dag: ExecutionDAG,
    *,
    session_id: str,
    branch_id: str,
    plan_id: str,
    run_id: str,
    kernel_id: str = "bulk_de",
    execution_lane: str = "tier1_curated",
    status: str = "completed",
    backend: str = "tier1_python",
    parameters: dict[str, Any] | None = None,
    input_artifact_ids: tuple[str, ...] = (),
    output_artifact_ids: tuple[str, ...] = (),
    parent_run_id: str | None = None,
    error: str | None = None,
    extra_receipt: dict[str, Any] | None = None,
    code_sha256: str | None = None,
) -> str:
    params = parameters or {}
    policy = "devharness.v2.retirement/1"
    plan_body: dict[str, Any] = {
        "plan_id": plan_id,
        "session_id": session_id,
        "branch_id": branch_id,
        "purpose": "exploratory",
        "execution_lane": execution_lane,
        "kernel_id": kernel_id,
        "parameters": params,
        "retirement_policy": policy,
        "operator_acknowledged_l1": False,
        "input_artifact_ids": list(input_artifact_ids),
    }
    if code_sha256 is not None:
        plan_body["code_sha256"] = code_sha256
    plan_sha = sha256_json(plan_body)
    receipt: dict[str, Any] = {
        "schema_version": "devharness.receipt/2",
        "plan_sha256": plan_sha,
        "kernel_id": kernel_id,
        "execution_lane": execution_lane,
        "run_id": run_id,
        "plan_id": plan_id,
        "session_id": session_id,
        "branch_id": branch_id,
        "status": status,
        "calibration_status": "uncalibrated_L1",
        "retirement_policy": policy,
        "evidence_tier": "L1" if status == "completed" else "none",
        "error": error,
        "clinical_release_allowed": False,
    }
    if parent_run_id is not None:
        receipt["parent_run_id"] = parent_run_id
    if input_artifact_ids:
        receipt["input_artifact_ids"] = list(input_artifact_ids)
    if extra_receipt:
        receipt.update(extra_receipt)

    rec_sha = sha256_json(receipt)
    ev_kind = {
        "completed": "run_completed",
        "failed": "run_failed",
        "abstained": "run_abstained",
        "cancelled": "run_cancelled",
    }[status]
    db_status = "completed" if status == "abstained" else status
    dag_node = dag.record(kind=ev_kind, payload=receipt)

    with ledger.transaction() as conn:
        conn.execute(
            "INSERT INTO plans (plan_id, session_id, aim_id, branch_id, purpose, "
            "execution_lane, kernel_id, calibration_status, plan_json, plan_sha256, "
            "clinical_release_allowed, created_at) VALUES "
            "(?, ?, NULL, ?, 'exploratory', ?, ?, 'uncalibrated_L1', ?, ?, 0, 'now')",
            (
                plan_id,
                session_id,
                branch_id,
                execution_lane,
                kernel_id,
                canonical_json_str(plan_body),
                plan_sha,
            ),
        )
        ledger.append_event(
            conn,
            session_id=session_id,
            kind="plan_auto_recorded",
            payload={
                "plan_id": plan_id,
                "plan_sha256": plan_sha,
                "kernel_id": kernel_id,
                "branch_id": branch_id,
                "purpose": "exploratory",
                "calibration_status": "uncalibrated_L1",
                "retirement_policy": policy,
            },
        )
        conn.execute(
            "INSERT INTO runs (run_id, session_id, plan_id, plan_sha256, status, backend, "
            "tasks_json, receipt_json, receipt_sha256, evidence_tier, "
            "clinical_release_allowed, created_at, updated_at) VALUES "
            "(?, ?, ?, ?, ?, ?, '[]', ?, ?, ?, 0, 'now', 'now')",
            (
                run_id,
                session_id,
                plan_id,
                plan_sha,
                db_status,
                backend,
                canonical_json_str(receipt),
                rec_sha,
                receipt["evidence_tier"],
            ),
        )
        ledger.append_event(
            conn,
            session_id=session_id,
            kind=ev_kind,
            payload={
                "run_id": run_id,
                "plan_id": plan_id,
                "plan_sha256": plan_sha,
                "branch_id": branch_id,
                "receipt_sha256": rec_sha,
                "dag_node_sha256": dag_node,
                "status": status,
                "evidence_tier": receipt["evidence_tier"],
                "calibration_status": "uncalibrated_L1",
                "retirement_policy": policy,
            },
        )
        for in_aid in input_artifact_ids:
            add_dependency_edge(
                conn,
                session_id=session_id,
                source_kind="artifact",
                source_id=in_aid,
                target_kind="run",
                target_id=run_id,
            )
        if parent_run_id is not None:
            add_dependency_edge(
                conn,
                session_id=session_id,
                source_kind="run",
                source_id=parent_run_id,
                target_kind="run",
                target_id=run_id,
            )
        for out_aid in output_artifact_ids:
            add_dependency_edge(
                conn,
                session_id=session_id,
                source_kind="run",
                source_id=run_id,
                target_kind="artifact",
                target_id=out_aid,
            )
    return dag_node


def _reg_art(
    ledger: CustodyLedger,
    *,
    session_id: str,
    artifact_id: str,
    measurement_class: str = "raw_integer_counts",
    count_1_verified: bool = True,
    tainted_noncount: bool = False,
    source_lane: str = "tier1_curated",
    parents: tuple[tuple[str, str], ...] = (),
    sha256: str | None = None,
) -> str:
    digest = sha256 or sha256_bytes(artifact_id.encode("utf-8"))
    ledger.register_artifact(
        artifact_id=artifact_id,
        session_id=session_id,
        relative_path=f"out/{artifact_id}.bin",
        sha256=digest,
        fmt="parquet",
        measurement_class=measurement_class,
        count_1_verified=count_1_verified,
        tainted_noncount=tainted_noncount,
        privacy_class="public",
        source_lane=source_lane,
        metadata={},
        parents=parents,
    )
    return digest


def test_dag_read_object_bytes_verified_and_adversarial() -> None:
    """Verified read_object_bytes works read-only and rejects bad inputs/symlinks."""
    assert DEFAULT_OBJECT_READ_LIMIT == 16_000_000
    with tempfile.TemporaryDirectory(prefix="dh_g8_dag_") as tmpdir:
        root = Path(tmpdir).resolve() / "dag"
        dag = ExecutionDAG(root)

        empty_sha = dag.store_bytes(b"")
        assert dag.read_object_bytes(empty_sha, limit=0) == b""

        payload = b"hello-custody-blob"
        blob_sha = dag.store_bytes(payload)
        src_file = Path(tmpdir).resolve() / "file.bin"
        src_file.write_bytes(b"from-file")
        file_sha = dag.store_file(src_file)

        ro_dag = ExecutionDAG(root, read_only=True)
        assert ro_dag.read_object_bytes(blob_sha) == payload
        assert ro_dag.read_object_bytes(file_sha) == b"from-file"
        with pytest.raises(FileNotFoundError):
            ro_dag.read_object_bytes("a" * 64)
        with pytest.raises(FileNotFoundError):
            ExecutionDAG(Path(tmpdir).resolve() / "missing_dag", read_only=True).read_object_bytes(
                "a" * 64
            )

        with pytest.raises(ValueError, match="Invalid DAG object digest"):
            ro_dag.read_object_bytes("../evil")
        with pytest.raises(ValueError, match="Invalid object read limit"):
            ro_dag.read_object_bytes(blob_sha, limit=-1)
        with pytest.raises(ValueError, match="Invalid object read limit"):
            ro_dag.read_object_bytes(blob_sha, limit=True)
        with pytest.raises(ValueError, match="exceeds bounded size"):
            ro_dag.read_object_bytes(blob_sha, limit=4)

        obj_path = dag.objects_dir / blob_sha
        os.chmod(obj_path, 0o600)
        obj_path.write_bytes(b"tampered-bytes-xxx")
        with pytest.raises(ValueError, match="Hash mismatch"):
            ro_dag.read_object_bytes(blob_sha)

        sym_digest = "b" * 64
        (dag.objects_dir / sym_digest).symlink_to(src_file)
        with pytest.raises(PermissionError):
            ro_dag.read_object_bytes(sym_digest)


def test_backtrack_branch_typed_triggers_and_atomic_rollback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Typed backtrack metadata persists in SQLite + DAG and rolls back atomically on fault."""
    assert "probe_failure" in BACKTRACK_TRIGGERS
    with tempfile.TemporaryDirectory(prefix="dh_g8_bt_") as tmpdir:
        ws, ledger, dag = _init_env(tmpdir)
        _seed_run(ledger, dag, session_id="s1", branch_id="s1:main", plan_id="p1", run_id="r1")
        _seed_run(
            ledger,
            dag,
            session_id="s1",
            branch_id="s1:main",
            plan_id="p2",
            run_id="r2",
            status="failed",
            error="ValueError: bad formula",
            parent_run_id="r1",
        )
        ledger.create_branch(
            session_id="s1",
            branch_id="s1:sib",
            parent_branch_id="s1:main",
            title="Sibling",
            fork_from_run_id="r1",
        )
        _seed_run(ledger, dag, session_id="s1", branch_id="s1:sib", plan_id="p3", run_id="r_sib")

        with pytest.raises(ValueError, match="Invalid backtrack_trigger"):
            backtrack_branch(
                ledger,
                dag,
                session_id="s1",
                source_branch_id="s1:main",
                new_branch_id="s1:b_bad",
                title="Bad",
                reason="bad",
                from_run_id="r1",
                backtrack_trigger="not_a_trigger",  # type: ignore[arg-type]
            )
        with pytest.raises(KeyError, match="Unknown failed_run_id"):
            backtrack_branch(
                ledger,
                dag,
                session_id="s1",
                source_branch_id="s1:main",
                new_branch_id="s1:b_bad2",
                title="Bad",
                reason="bad",
                from_run_id="r1",
                failed_run_id="r_missing",
            )
        with pytest.raises(ValueError, match="not visible on source branch"):
            backtrack_branch(
                ledger,
                dag,
                session_id="s1",
                source_branch_id="s1:main",
                new_branch_id="s1:b_bad3",
                title="Bad",
                reason="bad",
                from_run_id="r1",
                failed_run_id="r_sib",
            )
        with pytest.raises(ValueError, match="cannot equal checkpoint from_run_id"):
            backtrack_branch(
                ledger,
                dag,
                session_id="s1",
                source_branch_id="s1:main",
                new_branch_id="s1:b_bad4",
                title="Bad",
                reason="bad",
                from_run_id="r1",
                failed_run_id="r1",
            )

        orig_tx = ledger.transaction
        with monkeypatch.context() as mp:

            @contextmanager
            def _fail_commit() -> Any:
                with orig_tx() as c:
                    yield c
                    raise sqlite3.OperationalError("commit boom")

            mp.setattr(ledger, "transaction", _fail_commit)
            with pytest.raises(sqlite3.OperationalError, match="commit boom"):
                backtrack_branch(
                    ledger,
                    dag,
                    session_id="s1",
                    source_branch_id="s1:main",
                    new_branch_id="s1:b_fail",
                    title="Fail",
                    reason="rollback",
                    from_run_id="r1",
                    backtrack_trigger="runtime_error",
                    failed_run_id="r2",
                    defect_code="bad_formula",
                )

        res = backtrack_branch(
            ledger,
            dag,
            session_id="s1",
            source_branch_id="s1:main",
            new_branch_id="s1:b_v2",
            title="Recovered",
            reason="fix formula",
            from_run_id="r1",
            backtrack_trigger="runtime_error",
            failed_run_id="r2",
            defect_code="  bad_formula  ",
        )
        assert res["backtrack_trigger"] == "runtime_error"
        assert res["failed_run_id"] == "r2"
        assert res["defect_code"] == "bad_formula"
        assert isinstance(res["event_seq"], int)
        assert ledger.verify_chain()[0] is True
        assert dag.verify_root()[0] is True

        node = dag.read_node(res["dag_node_sha256"])
        assert node["kind"] == "branch_backtrack"
        assert node["payload"]["backtrack_trigger"] == "runtime_error"
        assert node["payload"]["failed_run_id"] == "r2"
        assert node["payload"]["defect_code"] == "bad_formula"

        with ledger.transaction() as conn:
            tables = {
                str(r["name"])
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            }
            assert len(tables) == 14
            ev = conn.execute(
                "SELECT kind, payload_json FROM events WHERE seq = ?", (res["event_seq"],)
            ).fetchone()
            assert ev is not None and ev["kind"] == "branch_backtrack"

        ro_ledger = CustodyLedger(
            ws / ".devharness-daemon" / "devharness.sqlite3",
            workspace_mode="public_only",
            read_only=True,
        )
        assert ro_ledger.verify_chain()[0] is True


def test_recommend_checkpoint_count1_and_non_count1_chains() -> None:
    """COUNT-1 preserves auxiliary summaries on clean runs; non-COUNT-1 keeps derived outputs."""
    with tempfile.TemporaryDirectory(prefix="dh_g8_rec1_") as tmpdir:
        _, ledger, dag = _init_env(tmpdir)
        _reg_art(ledger, session_id="s1", artifact_id="intake_raw", source_lane="intake")
        _reg_art(
            ledger,
            session_id="s1",
            artifact_id="qc_ds",
            measurement_class="raw_integer_counts",
            count_1_verified=True,
            tainted_noncount=False,
        )
        _reg_art(
            ledger,
            session_id="s1",
            artifact_id="qc_summary",
            measurement_class="derived_result",
            count_1_verified=False,
            tainted_noncount=True,
        )
        _reg_art(
            ledger,
            session_id="s1",
            artifact_id="norm_ds",
            measurement_class="continuous_normalized",
            count_1_verified=False,
            tainted_noncount=True,
        )
        _seed_run(
            ledger,
            dag,
            session_id="s1",
            branch_id="s1:main",
            plan_id="p_qc",
            run_id="r_qc",
            kernel_id="dataset_transform",
            input_artifact_ids=("intake_raw",),
            output_artifact_ids=("qc_ds", "qc_summary"),
            extra_receipt={"count_1_verified": True},
        )
        _seed_run(
            ledger,
            dag,
            session_id="s1",
            branch_id="s1:main",
            plan_id="p_norm",
            run_id="r_norm",
            kernel_id="normalize_log1p",
            input_artifact_ids=("qc_ds",),
            output_artifact_ids=("norm_ds",),
            extra_receipt={"count_1_verified": False},
        )
        _seed_run(
            ledger,
            dag,
            session_id="s1",
            branch_id="s1:main",
            plan_id="p_pb",
            run_id="r_pb",
            kernel_id="pseudobulk_aggregate",
            status="failed",
            input_artifact_ids=("norm_ds",),
            error="COUNT-1 violation: normalized matrix input",
            extra_receipt={"count_1_verified": False},
        )

        rec = recommend_checkpoint(
            ledger,
            session_id="s1",
            branch_id="s1:main",
            failed_run_id="r_pb",
            backtrack_trigger="count1_tainted",
        )
        assert rec.strategy == "provenance_ancestor"
        assert rec.require_count_1 is True
        assert rec.recommended_from_run_id == "r_qc"
        assert rec.recommended_from_artifact_ids == ("qc_ds",)
        assert "r_norm" in rec.tainted_run_ids

        bt = backtrack_branch(
            ledger,
            dag,
            session_id="s1",
            source_branch_id="s1:main",
            new_branch_id="s1:bt_clean",
            title="Backtrack to qc_ds",
            reason="drop normalized branch",
            from_run_id=rec.recommended_from_run_id,
            from_artifact_ids=rec.recommended_from_artifact_ids,
            backtrack_trigger="count1_tainted",
            failed_run_id="r_pb",
        )
        assert bt["from_artifact_ids"] == ["qc_ds"]

        # Non-COUNT-1 chain on new branch: bulk_de -> derived_result -> failed pathways_ulm
        _reg_art(
            ledger,
            session_id="s1",
            artifact_id="de_res",
            measurement_class="derived_result",
            count_1_verified=False,
            tainted_noncount=True,
        )
        _seed_run(
            ledger,
            dag,
            session_id="s1",
            branch_id="s1:bt_clean",
            plan_id="p_de",
            run_id="r_de",
            kernel_id="bulk_de",
            input_artifact_ids=("qc_ds",),
            output_artifact_ids=("de_res",),
        )
        _seed_run(
            ledger,
            dag,
            session_id="s1",
            branch_id="s1:bt_clean",
            plan_id="p_path",
            run_id="r_path",
            kernel_id="pathways_ulm",
            status="failed",
            input_artifact_ids=("de_res",),
            error="ValueError: unknown gene set",
        )
        rec2 = recommend_checkpoint(
            ledger, session_id="s1", branch_id="s1:bt_clean", failed_run_id="r_path"
        )
        assert rec2.require_count_1 is False
        assert rec2.strategy == "provenance_ancestor"
        assert rec2.recommended_from_run_id == "r_de"
        assert rec2.recommended_from_artifact_ids == ("de_res",)


def test_recommend_checkpoint_diamond_invalidation_and_fallbacks() -> None:
    """Diamond ancestry skips tainted predecessors and handles invalidation/fallbacks."""
    with tempfile.TemporaryDirectory(prefix="dh_g8_rec2_") as tmpdir:
        _, ledger, dag = _init_env(tmpdir)
        _reg_art(ledger, session_id="s1", artifact_id="in0", source_lane="intake")
        _reg_art(ledger, session_id="s1", artifact_id="a_clean")
        _reg_art(
            ledger,
            session_id="s1",
            artifact_id="a_taint",
            measurement_class="continuous_normalized",
            count_1_verified=False,
            tainted_noncount=True,
        )
        _reg_art(ledger, session_id="s1", artifact_id="a_merge")
        _seed_run(
            ledger,
            dag,
            session_id="s1",
            branch_id="s1:main",
            plan_id="p0",
            run_id="r0",
            input_artifact_ids=("in0",),
            output_artifact_ids=("a_clean",),
        )
        _seed_run(
            ledger,
            dag,
            session_id="s1",
            branch_id="s1:main",
            plan_id="p_t",
            run_id="r_taint",
            input_artifact_ids=("a_clean",),
            output_artifact_ids=("a_taint",),
        )
        _seed_run(
            ledger,
            dag,
            session_id="s1",
            branch_id="s1:main",
            plan_id="p_m",
            run_id="r_merge",
            input_artifact_ids=("a_clean", "a_taint"),
            output_artifact_ids=("a_merge",),
        )
        _seed_run(
            ledger,
            dag,
            session_id="s1",
            branch_id="s1:main",
            plan_id="p_f",
            run_id="r_fail",
            status="failed",
            input_artifact_ids=("a_merge",),
            error="COUNT-1 violation",
        )
        rec_diamond = recommend_checkpoint(
            ledger, session_id="s1", branch_id="s1:main", failed_run_id="r_fail"
        )
        assert rec_diamond.recommended_from_run_id == "r0"

        # Claim-only invalidation does NOT taint compute; compute invalidation DOES
        propose_aim(
            ledger,
            session_id="s1",
            branch_id="s1:main",
            aim_id="aim1",
            kind="bulk_de",
            question="Q",
            estimand="log2FC",
            claim_type="differential_expression",
            definition={},
        )
        transition_aim(ledger, session_id="s1", aim_id="aim1", target_state="E1")
        propagate_invalidation(
            ledger, session_id="s1", seeds=[("run", "r0", "claim")], reason="lit_update"
        )
        inv_runs, _ = collect_invalidated_compute_ids(ledger, session_id="s1")
        assert "r0" not in inv_runs
        propagate_invalidation(
            ledger, session_id="s1", seeds=[("run", "r_taint", "compute")], reason="bad_branch"
        )
        inv_runs2, _ = collect_invalidated_compute_ids(ledger, session_id="s1")
        assert "r_taint" in inv_runs2 and "r_merge" in inv_runs2 and "r0" not in inv_runs2

        # Unlinked failure falls back to prior clean run on branch
        _seed_run(
            ledger,
            dag,
            session_id="s1",
            branch_id="s1:main",
            plan_id="p_unlinked",
            run_id="r_unlinked",
            status="failed",
            error="ValueError: unregistered path",
        )
        rec_unlinked = recommend_checkpoint(
            ledger, session_id="s1", branch_id="s1:main", failed_run_id="r_unlinked"
        )
        assert rec_unlinked.strategy == "branch_prior_run_fallback"
        assert rec_unlinked.recommended_from_run_id == "r0"

        # Tainted intake -> no_clean_checkpoint
        ledger.create_branch(
            session_id="s1", branch_id="s1:tainted_b", parent_branch_id=None, title="Tainted"
        )
        _reg_art(
            ledger,
            session_id="s1",
            artifact_id="in_norm",
            measurement_class="continuous_normalized",
            count_1_verified=False,
            tainted_noncount=True,
            source_lane="intake",
        )
        _seed_run(
            ledger,
            dag,
            session_id="s1",
            branch_id="s1:tainted_b",
            plan_id="p_tb",
            run_id="r_tb",
            status="failed",
            input_artifact_ids=("in_norm",),
            error="COUNT-1 error",
        )
        rec_none = recommend_checkpoint(
            ledger, session_id="s1", branch_id="s1:tainted_b", failed_run_id="r_tb"
        )
        assert rec_none.strategy == "no_clean_checkpoint"
        assert rec_none.recommended_from_run_id is None


def test_project_dead_ends_dedup_enrichment_and_filtering() -> None:
    """Dead-end memory deduplicates backtrack/retire pairs and enriches vetoes."""
    with tempfile.TemporaryDirectory(prefix="dh_g8_de_") as tmpdir:
        ws, ledger, dag = _init_env(tmpdir)
        _reg_art(ledger, session_id="s1", artifact_id="in1", source_lane="intake")
        _seed_run(
            ledger,
            dag,
            session_id="s1",
            branch_id="s1:main",
            plan_id="p1",
            run_id="r1",
            input_artifact_ids=("in1",),
        )
        _seed_run(
            ledger,
            dag,
            session_id="s1",
            branch_id="s1:main",
            plan_id="p2",
            run_id="r2",
            status="failed",
            input_artifact_ids=("in1",),
            error="ValueError: singular design",
        )

        # Benign parallel fork (retire_source=False, no trigger/failed_run/defect) must be omitted
        backtrack_branch(
            ledger,
            dag,
            session_id="s1",
            source_branch_id="s1:main",
            new_branch_id="s1:fork_ok",
            title="Explore",
            reason="parallel",
            from_run_id="r1",
            retire_source=False,
        )
        # Actual backtrack with trigger + failed_run_id + retire_source=True
        backtrack_branch(
            ledger,
            dag,
            session_id="s1",
            source_branch_id="s1:main",
            new_branch_id="s1:b2",
            title="Pivot",
            reason="singular matrix",
            from_run_id="r1",
            retire_source=True,
            backtrack_trigger="design_confounded",
            failed_run_id="r2",
            defect_code="design_confounded",
        )

        # Non-stale critic VETO on r2 enriches dead-end record
        with ledger.transaction() as conn:
            rep = {
                "review_id": "rev1",
                "verdict": "VETO",
                "claim_tier": "none",
                "holds": [{"code": "HOLD_DESIGN_CONFOUNDED"}],
                "clinical_release_allowed": False,
            }
            conn.execute(
                "INSERT INTO critic_reviews (review_id, session_id, aim_id, run_id, verdict, "
                "claim_tier, stale, report_json, report_sha256, created_at) "
                "VALUES ('rev1', 's1', 'aim_x', 'r2', 'VETO', 'none', 0, ?, ?, 'now')",
                (canonical_json_str(rep), sha256_json(rep)),
            )

        ro_ledger = CustodyLedger(
            ws / ".devharness-daemon" / "devharness.sqlite3",
            workspace_mode="public_only",
            read_only=True,
        )
        mem = project_dead_ends(ro_ledger, session_id="s1")
        assert mem.total_count == 1
        rec = mem.dead_ends[0]
        assert rec.source_kind == "branch_backtrack"
        assert rec.failed_run_id == "r2"
        assert "HOLD_DESIGN_CONFOUNDED" in rec.constraint
        assert rec.failure_fingerprint is not None
        assert mem.by_trigger == {"design_confounded": 1}
        assert mem.retired_branch_ids == ("s1:main",)
        assert len(canonical_json_bytes(mem.model_dump(mode="json"))) > 0
        assert project_dead_ends(ro_ledger, session_id="s1", branch_id="s1:b2").total_count == 0


def test_failure_classification_and_anti_thrashing_loop_guard() -> None:
    """Transient failures never block; deterministic repeats warn once then block."""
    with tempfile.TemporaryDirectory(prefix="dh_g8_loop_") as tmpdir:
        _, ledger, dag = _init_env(tmpdir)
        in_sha = _reg_art(ledger, session_id="s1", artifact_id="in1", source_lane="intake")
        params = {"contrast": "treat_vs_ctrl"}
        fp = compute_failure_fingerprint(
            kernel_id="bulk_de",
            canonical_parameters=params,
            resolved_input_sha256s=[in_sha],
        )

        # Transient classification checks
        for kw in (
            {"status": "cancelled"},
            {"status": "failed", "backend": "oci_unavailable"},
            {"status": "failed", "timed_out": True},
            {"status": "failed", "returncode": 137},
            {"status": "failed", "error": "sqlite3.OperationalError: database is locked"},
        ):
            assert classify_failure(**kw).failure_class == "transient"
        assert classify_failure(status="failed", error="").failure_class == "unknown"
        assert (
            classify_failure(status="failed", error="ValueError: bad column").failure_class
            == "deterministic"
        )

        # Repeated transient failures across branches never block
        ledger.create_branch(
            session_id="s1", branch_id="s1:b_other", parent_branch_id="s1:main", title="Other"
        )
        for i in range(4):
            _seed_run(
                ledger,
                dag,
                session_id="s1",
                branch_id="s1:b_other",
                plan_id=f"pt{i}",
                run_id=f"rt{i}",
                status="failed",
                backend="oci_unavailable",
                parameters=params,
                input_artifact_ids=("in1",),
                error="OCI daemon is not running",
                extra_receipt={"execution_fingerprint": fp, "timed_out": True},
            )
        res_tr = match_deterministic_failure_loop(
            ledger,
            session_id="s1",
            branch_id="s1:main",
            kernel_id="bulk_de",
            canonical_parameters=params,
            resolved_input_sha256s=[in_sha],
        )
        assert res_tr.blocked is False
        assert res_tr.decision == "allow"
        assert res_tr.transient_match_count == 4

        # 1st same-branch deterministic failure -> allow_with_warning
        _seed_run(
            ledger,
            dag,
            session_id="s1",
            branch_id="s1:main",
            plan_id="pd1",
            run_id="rd1",
            status="failed",
            parameters=params,
            input_artifact_ids=("in1",),
            error="ValueError: invalid contrast",
            extra_receipt={"execution_fingerprint": fp},
        )
        # Synthetic loop_blocked refusal must NOT inflate count
        _seed_run(
            ledger,
            dag,
            session_id="s1",
            branch_id="s1:main",
            plan_id="pd_lb",
            run_id="rd_lb",
            status="failed",
            parameters=params,
            input_artifact_ids=("in1",),
            error="Blocked by failure loop",
            extra_receipt={"execution_fingerprint": fp, "loop_blocked": True},
        )
        res_one = match_deterministic_failure_loop(
            ledger,
            session_id="s1",
            branch_id="s1:main",
            kernel_id="bulk_de",
            canonical_parameters=params,
            resolved_input_sha256s=[in_sha],
        )
        assert res_one.blocked is False
        assert res_one.decision == "allow_with_warning"
        assert res_one.same_branch_match_count == 1

        # 2nd same-branch failure -> block; blank override rejected; non-empty overrides
        _seed_run(
            ledger,
            dag,
            session_id="s1",
            branch_id="s1:main",
            plan_id="pd2",
            run_id="rd2",
            status="failed",
            parameters=params,
            input_artifact_ids=("in1",),
            error="ValueError: invalid contrast",
            extra_receipt={"execution_fingerprint": fp},
        )
        res_two = match_deterministic_failure_loop(
            ledger,
            session_id="s1",
            branch_id="s1:main",
            kernel_id="bulk_de",
            canonical_parameters=params,
            resolved_input_sha256s=[in_sha],
            force_retry_reason="   ",
        )
        assert res_two.blocked is True
        assert res_two.decision == "block_repeated_same_branch"
        assert res_two.override_reason is None

        res_ovr = match_deterministic_failure_loop(
            ledger,
            session_id="s1",
            branch_id="s1:main",
            kernel_id="bulk_de",
            canonical_parameters=params,
            resolved_input_sha256s=[in_sha],
            force_retry_reason="verified fix upstream",
        )
        assert res_ovr.blocked is False
        assert res_ovr.decision == "override_allowed"

        # Cross-branch repeat -> block_cross_branch_repeat
        res_cross = match_deterministic_failure_loop(
            ledger,
            session_id="s1",
            branch_id="s1:b_other",
            kernel_id="bulk_de",
            canonical_parameters=params,
            resolved_input_sha256s=[in_sha],
        )
        assert res_cross.blocked is True
        assert res_cross.decision == "block_cross_branch_repeat"

        # Completed run marked failed_run_id via probe_failure blocks cross-branch (counted once)
        _seed_run(
            ledger,
            dag,
            session_id="s1",
            branch_id="s1:main",
            plan_id="p_comp",
            run_id="r_comp",
            kernel_id="scrna_nb_countsplit",
            status="completed",
            parameters={"seed": 7},
            input_artifact_ids=("in1",),
        )
        backtrack_branch(
            ledger,
            dag,
            session_id="s1",
            source_branch_id="s1:main",
            new_branch_id="s1:b_probe",
            title="Probe failed",
            reason="LODO failed",
            retire_source=False,
            backtrack_trigger="probe_failure",
            failed_run_id="r_comp",
        )
        res_probe = match_deterministic_failure_loop(
            ledger,
            session_id="s1",
            branch_id="s1:b_probe",
            kernel_id="scrna_nb_countsplit",
            canonical_parameters={"seed": 7},
            resolved_input_sha256s=[in_sha],
        )
        assert res_probe.blocked is True
        assert res_probe.prior_match_count == 1
        assert res_probe.prior_matches[0].from_backtrack is True

        # Tier 2 different inline_code_sha256 never collides
        fp_t2_a = compute_failure_fingerprint(
            kernel_id="tier2",
            canonical_parameters={},
            resolved_input_sha256s=[in_sha],
            execution_lane="tier2_exploratory",
            inline_code_sha256="1" * 64,
            language="python",
        )
        fp_t2_b = compute_failure_fingerprint(
            kernel_id="tier2",
            canonical_parameters={},
            resolved_input_sha256s=[in_sha],
            execution_lane="tier2_exploratory",
            inline_code_sha256="2" * 64,
            language="python",
        )
        assert fp_t2_a != fp_t2_b
