"""Tests for Layer 2 G7 cache-resume, CoW OCI staging, DAG/batch fan-out, and G8 enforcement."""

from __future__ import annotations

import errno
import os
import stat
import sys
import threading
from pathlib import Path
from typing import Any
from unittest.mock import patch

import pytest

from devharness.custody.canonical import sha256_bytes, sha256_file
from devharness.custody.dag import ExecutionDAG
from devharness.custody.epistemic import backtrack_branch, propose_aim, transition_aim
from devharness.custody.ledger import CustodyLedger
from devharness.custody.policy import init_workspace_policy
from devharness.custody.trust import (
    TrustedSigner,
    build_approval_payload,
    generate_ed25519_keypair,
    init_trust_store,
    sign_approval,
)
from devharness.runtime import (
    DaemonStartupConfig,
    DagStepSpec,
    ExecutionRequest,
    JobSupervisor,
    OciIsolationError,
    RuntimeExecutor,
    WorkspaceDaemon,
    hash_workspace_path_verified,
    resolve_execution_inputs,
    stage_file_cow_verified,
)


def _setup_workspace(
    tmp_path: Path,
    handlers: dict[str, Any] | None = None,
    *,
    oci_factory: Any = None,
) -> tuple[Path, WorkspaceDaemon, CustodyLedger, ExecutionDAG, RuntimeExecutor, str, str]:
    ws = (tmp_path / "ws").resolve()
    ws.mkdir()
    init_workspace_policy(ws, "public_only")
    cfg = DaemonStartupConfig(mode="mcp_public", session_secret="c" * 32)
    daemon = WorkspaceDaemon(workspace=ws, mode="mcp_public", startup_config=cfg)
    sid = "sess_g7g8"
    bid = f"{sid}:main"
    daemon.ledger.create_session(session_id=sid, title="G7G8 test", workspace_mode="public_only")
    executor = RuntimeExecutor(
        workspace=ws,
        ledger=daemon.ledger,
        dag=daemon.dag,
        policy=daemon.policy,
        tier1_handlers=handlers or {},
        oci_engine_factory=oci_factory,
    )
    return ws, daemon, daemon.ledger, daemon.dag, executor, sid, bid


def _register_file(
    ws: Path,
    ledger: CustodyLedger,
    *,
    session_id: str,
    artifact_id: str,
    rel_path: str,
    content: bytes,
    fmt: str = "csv",
    measurement_class: str = "raw_integer_counts",
    parents: tuple[tuple[str, str], ...] = (),
) -> tuple[Path, str]:
    fpath = ws / rel_path
    fpath.parent.mkdir(parents=True, exist_ok=True)
    fpath.write_bytes(content)
    fpath.chmod(0o600)
    digest = sha256_bytes(content)
    ledger.register_artifact(
        artifact_id=artifact_id,
        session_id=session_id,
        relative_path=rel_path,
        sha256=digest,
        fmt=fmt,
        measurement_class=measurement_class,
        count_1_verified=(measurement_class == "raw_integer_counts"),
        tainted_noncount=(measurement_class != "raw_integer_counts"),
        privacy_class="public",
        source_lane="intake",
        metadata={},
        parents=parents,
    )
    return fpath, digest


def test_input_digest_resolver_bindings_zarr_and_fail_safe(tmp_path: Path) -> None:
    ws, daemon, ledger, _dag, _ex, sid, bid = _setup_workspace(tmp_path)
    try:
        _run_input_digest_test(ws, ledger, sid, bid)
    finally:
        daemon.close()


def _run_input_digest_test(ws: Path, ledger: CustodyLedger, sid: str, bid: str) -> None:
    _, expr_sha = _register_file(
        ws,
        ledger,
        session_id=sid,
        artifact_id="art_expr",
        rel_path="data/expr.csv",
        content=b"g,s1\nA,1\n",
    )
    _, meta_sha = _register_file(
        ws,
        ledger,
        session_id=sid,
        artifact_id="art_meta",
        rel_path="data/meta.csv",
        content=b"s,c\ns1,a\n",
    )
    _, eff_sha = _register_file(
        ws,
        ledger,
        session_id=sid,
        artifact_id="art_eff",
        rel_path="data/eff.csv",
        content=b"g,l\nA,100\n",
    )
    zarr_dir = ws / "data" / "counts.zarr"
    zarr_dir.mkdir(parents=True)
    (zarr_dir / "zarr.json").write_text('{"zarr_format":3}', encoding="utf-8")
    (zarr_dir / "X.bin").write_bytes(b"\x01\x02\x03")
    zarr_sha = hash_workspace_path_verified(zarr_dir)
    ledger.register_artifact(
        artifact_id="art_zarr",
        session_id=sid,
        relative_path="data/counts.zarr",
        sha256=zarr_sha,
        fmt="zarr",
        measurement_class="raw_integer_counts",
        count_1_verified=True,
        tainted_noncount=False,
        privacy_class="public",
        source_lane="intake",
        metadata={},
    )
    raw_file = ws / "data" / "unregistered.tsv"
    raw_file.write_bytes(b"k\tv\nx\t1\n")
    raw_sha = sha256_file(raw_file)

    res = resolve_execution_inputs(
        workspace=ws,
        ledger=ledger,
        session_id=sid,
        branch_id=bid,
        execution_lane="tier1_curated",
        kernel_id="bulk_de",
        input_artifact_ids=("art_expr",),
        parameters={
            "expression": "art_expr",
            "expressions": ["art_expr", "data/unregistered.tsv"],
            "metadata": "art_meta",
            "effective_lengths": "art_eff",
            "table_id": "art_expr",
            "counts_table": "art_zarr",
            "study_tables": {"s1": "art_expr", "s2": "art_meta"},
            "study_table_ids": ("art_expr", "art_meta"),
            "layer": "counts",
            "measurement_class": "raw_integer_counts",
            "batch_columns": ("batch",),
            "unit_column": "donor",
            "section_column": "sec",
            "arm_column": "arm",
            "donor_column": "donor_id",
            "regulon_weights": "msigdb",
            "lr_pairs": [["L1", "R1"]],
            "covariates": ("age",),
            "control_genes": ("GAPDH",),
        },
    )
    assert res.resolved is True
    assert res.resolved_input_sha256s["input_artifact_ids"] == [expr_sha]
    assert res.resolved_input_sha256s["expression"] == expr_sha
    assert res.resolved_input_sha256s["expressions"] == [expr_sha, raw_sha]
    assert res.resolved_input_sha256s["effective_lengths"] == eff_sha
    assert res.resolved_input_sha256s["counts_table"] == zarr_sha
    assert res.resolved_input_sha256s["study_tables.s1"] == expr_sha
    assert res.resolved_input_sha256s["study_table_ids"] == [expr_sha, meta_sha]
    for semantic_key in (
        "layer",
        "measurement_class",
        "batch_columns",
        "unit_column",
        "section_column",
        "arm_column",
        "donor_column",
        "regulon_weights",
        "lr_pairs",
        "covariates",
        "control_genes",
    ):
        assert semantic_key in res.canonical_parameters
        assert semantic_key not in res.resolved_input_sha256s
    assert "expression" not in res.canonical_parameters

    # Symlink, missing, tampered, and non-visible sibling artifact all fail safe
    (ws / "data" / "sym.csv").symlink_to(ws / "data" / "expr.csv")
    bad_sym = resolve_execution_inputs(
        workspace=ws,
        ledger=ledger,
        session_id=sid,
        branch_id=bid,
        execution_lane="tier1_curated",
        kernel_id="bulk_de",
        parameters={"expression": "data/sym.csv"},
    )
    assert bad_sym.resolved is False

    bad_type = resolve_execution_inputs(
        workspace=ws,
        ledger=ledger,
        session_id=sid,
        branch_id=bid,
        execution_lane="tier1_curated",
        kernel_id="bulk_de",
        parameters={"expression": 12345},
    )
    assert bad_type.resolved is False

    (ws / "data" / "eff.csv").write_bytes(b"tampered")
    bad_tamper = resolve_execution_inputs(
        workspace=ws,
        ledger=ledger,
        session_id=sid,
        branch_id=bid,
        execution_lane="tier1_curated",
        kernel_id="bulk_de",
        input_artifact_ids=("art_eff",),
        parameters={},
    )
    assert bad_tamper.resolved is False


def test_cache_resume_replay_confirmatory_guard_and_plan_sha(tmp_path: Path) -> None:
    calls = 0
    ws, daemon, ledger, dag, executor, sid, bid = _setup_workspace(tmp_path)
    try:
        _register_file(
            ws,
            ledger,
            session_id=sid,
            artifact_id="in_expr",
            rel_path="data/in.csv",
            content=b"g,s1\nA,5\n",
        )

        def _audit_handler(**kwargs: Any) -> dict[str, Any]:
            nonlocal calls
            calls += 1
            out_id = f"t1_tbl_{calls}"
            out_rel = f".devharness-daemon/outputs/{out_id}.parquet"
            out_file = ws / out_rel
            out_file.parent.mkdir(parents=True, exist_ok=True)
            out_bytes = b"PARQUET_STUB_" + str(calls).encode()
            out_file.write_bytes(out_bytes)
            out_sha = sha256_bytes(out_bytes)
            ledger.register_artifact(
                artifact_id=out_id,
                session_id=sid,
                relative_path=out_rel,
                sha256=out_sha,
                fmt="parquet",
                measurement_class="derived_result",
                count_1_verified=False,
                tainted_noncount=True,
                privacy_class="public",
                source_lane="tier1_curated",
                metadata={"branch_id": bid},
                parents=(("in_expr", "kernel_input"),),
            )
            return {
                "kernel_id": "matrix_audit",
                "table_id": out_id,
                "table_sha256": out_sha,
                "n_rows": 1,
                "formula": kwargs.get("formula", "~ condition"),
                "input_artifact_ids": ["in_expr"],
            }

        executor._tier1_handlers["matrix_audit"] = _audit_handler
        base_req = ExecutionRequest(
            session_id=sid,
            branch_id=bid,
            execution_lane="tier1_curated",
            kernel_id="matrix_audit",
            purpose="exploratory",
            parameters={"expression": "in_expr", "formula": "~ condition"},
            input_artifact_ids=("in_expr",),
        )
        r1 = executor.execute_tier1(base_req)
        assert calls == 1 and r1.cache_hit is False

        # Default use_cache=False ALWAYS re-executes
        r2 = executor.execute_tier1(base_req)
        assert calls == 2 and r2.cache_hit is False

        with ledger.transaction() as conn:
            art_count_before = int(conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0])

        # use_cache=True hits newest eligible run (r2), skips handler, 0 duplicate artifacts
        r3 = executor.execute_tier1(base_req.model_copy(update={"use_cache": True}))
        assert calls == 2
        assert r3.cache_hit is True
        assert r3.cache_source_run_id == r2.run_id
        assert r3.payload == r2.payload
        assert r3.plan_id != r2.plan_id
        with ledger.transaction() as conn:
            art_count_after = int(conn.execute("SELECT COUNT(*) FROM artifacts").fetchone()[0])
        assert art_count_after == art_count_before
        ok_chain, ev_count, _ = ledger.verify_chain()
        assert ok_chain is True and ev_count > 0
        ok_root, _root_count = dag.verify_root()
        assert ok_root is True

        # Confirmatory rejection & plan_sha256 invariance
        proposed = propose_aim(
            ledger,
            session_id=sid,
            aim_id="aim_conf",
            branch_id=bid,
            kind="exploratory",
            question="Confirmatory test",
            estimand="log2fc",
            claim_type="hypothesis_test",
            definition={},
        )
        reviewed = transition_aim(ledger, session_id=sid, aim_id="aim_conf", target_state="E1")
        assert reviewed["revision"] > proposed["revision"]
        k1, p1 = generate_ed25519_keypair()
        k2, p2 = generate_ed25519_keypair()
        s1 = TrustedSigner(key_id="op1", subject_id="alice", role="operator", public_key_pem=p1)
        s2 = TrustedSigner(key_id="rev1", subject_id="bob", role="reviewer", public_key_pem=p2)
        init_trust_store(ws, [s1, s2], overwrite=True)
        trusted = {"op1": s1, "rev1": s2}
        conf_req = ExecutionRequest(
            session_id=sid,
            branch_id=bid,
            aim_id="aim_conf",
            execution_lane="tier1_curated",
            kernel_id="matrix_audit",
            purpose="confirmatory",
            operator_acknowledged_l1=True,
            parameters={"expression": "in_expr"},
            input_artifact_ids=("in_expr",),
        )
        with pytest.raises(ValueError, match="confirmatory"):
            executor.freeze_plan(conf_req.model_copy(update={"use_cache": True}))
        frozen = executor.freeze_plan(conf_req)
        assert frozen["calibration_status"] == "operator_acknowledged_L1"
        with pytest.raises(PermissionError, match="operator_acknowledged_l1"):
            executor.execute_tier1(
                conf_req.model_copy(
                    update={"plan_id": frozen["plan_id"], "operator_acknowledged_l1": False}
                )
            )
        with ledger.transaction() as conn:
            stored_plan = conn.execute(
                "SELECT plan_json FROM plans WHERE plan_id = ?", (frozen["plan_id"],)
            ).fetchone()
        assert stored_plan is not None
        assert "use_cache" not in str(stored_plan["plan_json"])
        assert "force_retry_reason" not in str(stored_plan["plan_json"])
        for priv, signer in ((k1, s1), (k2, s2)):
            app = sign_approval(
                build_approval_payload(
                    plan_sha256=frozen["plan_sha256"],
                    plan_id=frozen["plan_id"],
                    session_id=sid,
                    revision=reviewed["revision"],
                    signer=signer,
                ),
                priv,
            )
            daemon.record_signed_approval(
                session_id=sid,
                plan_id=frozen["plan_id"],
                plan_sha256=frozen["plan_sha256"],
                approval=app,
                trusted_signers=trusted,
            )
        with pytest.raises(PermissionError, match="confirmatory"):
            executor.execute_tier1(
                conf_req.model_copy(update={"plan_id": frozen["plan_id"], "use_cache": True})
            )
        assert (
            transition_aim(
                ledger,
                session_id=sid,
                aim_id="aim_conf",
                target_state="E5",
                plan_id=frozen["plan_id"],
            )["claim_tier"]
            == "L1"
        )
        conf_res = executor.execute_tier1(
            conf_req.model_copy(
                update={"plan_id": frozen["plan_id"], "force_retry_reason": "verified rerun"}
            )
        )
        assert conf_res.status == "completed" and conf_res.cache_hit is False
        assert conf_res.evidence_tier == "L1"
    finally:
        daemon.close()


def test_stochastic_seed_branch_isolation_invalidation_and_tamper(tmp_path: Path) -> None:
    cs_calls = 0
    ws, daemon, ledger, dag, executor, sid, bid = _setup_workspace(tmp_path)
    try:
        _register_file(
            ws,
            ledger,
            session_id=sid,
            artifact_id="sc_in",
            rel_path="data/sc.csv",
            content=b"g,c1\nA,4\n",
        )

        def _cs_handler(**kwargs: Any) -> dict[str, Any]:
            nonlocal cs_calls
            cs_calls += 1
            f1 = f"t1_f1_{cs_calls}"
            f2 = f"t1_f2_{cs_calls}"
            b1 = f"fold1_{cs_calls}".encode()
            b2 = f"fold2_{cs_calls}".encode()
            _, s1 = _register_file(
                ws,
                ledger,
                session_id=sid,
                artifact_id=f1,
                rel_path=f".devharness-daemon/outputs/{f1}.h5ad",
                content=b1,
                fmt="h5ad",
            )
            _, s2 = _register_file(
                ws,
                ledger,
                session_id=sid,
                artifact_id=f2,
                rel_path=f".devharness-daemon/outputs/{f2}.h5ad",
                content=b2,
                fmt="h5ad",
            )
            return {
                "kernel_id": "scrna_nb_countsplit",
                "fold_1_table_id": f1,
                "fold_1_table_sha256": s1,
                "fold_2_table_id": f2,
                "fold_2_table_sha256": s2,
                "seed": kwargs.get("seed", 42),
                "input_artifact_ids": ["sc_in"],
            }

        executor._tier1_handlers["scrna_nb_countsplit"] = _cs_handler

        # Omitting explicit seed -> NEVER hits cache
        no_seed = ExecutionRequest(
            session_id=sid,
            branch_id=bid,
            execution_lane="tier1_curated",
            kernel_id="scrna_nb_countsplit",
            purpose="exploratory",
            parameters={"expression": "sc_in"},
            input_artifact_ids=("sc_in",),
            use_cache=True,
        )
        executor.execute_tier1(no_seed)
        executor.execute_tier1(no_seed)
        assert cs_calls == 2

        # Explicit seed -> hits cache on matching seed, misses on different seed
        seed7 = no_seed.model_copy(update={"parameters": {"expression": "sc_in", "seed": 7}})
        r_seed7 = executor.execute_tier1(seed7)
        r_seed7_hit = executor.execute_tier1(seed7)
        assert (
            cs_calls == 3
            and r_seed7_hit.cache_hit is True
            and r_seed7_hit.cache_source_run_id == r_seed7.run_id
        )
        executor.execute_tier1(
            no_seed.model_copy(update={"parameters": {"expression": "sc_in", "seed": 99}})
        )
        assert cs_calls == 4

        # Fork two active child branches at r_seed7 (before a post-fork run on main)
        r_post_fork = executor.execute_tier1(
            no_seed.model_copy(update={"parameters": {"expression": "sc_in", "seed": 11}})
        )
        assert cs_calls == 5
        child1 = f"{sid}:child1"
        child2 = f"{sid}:child2"
        ledger.create_branch(
            session_id=sid,
            branch_id=child1,
            title="C1",
            parent_branch_id=bid,
            fork_from_run_id=r_seed7.run_id,
        )
        ledger.create_branch(
            session_id=sid,
            branch_id=child2,
            title="C2",
            parent_branch_id=bid,
            fork_from_run_id=r_seed7.run_id,
        )
        # child1 hits active ancestor r_seed7 AND preserves G3 visibility for main + child2
        c1_hit = executor.execute_tier1(seed7.model_copy(update={"branch_id": child1}))
        assert (
            cs_calls == 5
            and c1_hit.cache_hit is True
            and c1_hit.cache_source_run_id == r_seed7.run_id
        )
        f1_aid = str(r_seed7.payload["fold_1_table_id"])
        assert ledger.is_artifact_visible_on_branch(sid, bid, f1_aid) is True
        assert ledger.is_artifact_visible_on_branch(sid, child2, f1_aid) is True
        # child1 misses post-fork ancestor r_post_fork
        executor.execute_tier1(
            no_seed.model_copy(
                update={"branch_id": child1, "parameters": {"expression": "sc_in", "seed": 11}}
            )
        )
        assert cs_calls == 6

        # Retiring child1 MUST NOT invalidate r_seed7 or f1_aid on main/child2 (G3 preserved!)
        backtrack_branch(
            ledger,
            dag,
            session_id=sid,
            source_branch_id=child1,
            new_branch_id=f"{sid}:child1_v2",
            title="Retire child1",
            reason="Pivot",
            retire_source=True,
        )
        assert ledger.is_artifact_visible_on_branch(sid, bid, f1_aid) is True
        assert ledger.is_artifact_visible_on_branch(sid, child2, f1_aid) is True

        # Disk tamper on cached output artifact causes clean cache miss + re-execution
        tamper_path = ws / ".devharness-daemon" / "outputs" / f"{f1_aid}.h5ad"
        tamper_path.write_bytes(b"corrupted_on_disk")
        r_after_tamper = executor.execute_tier1(seed7.model_copy(update={"branch_id": child2}))
        assert cs_calls == 7 and r_after_tamper.cache_hit is False

        # Retired branch run is NEVER reused (Option A)
        backtrack_branch(
            ledger,
            dag,
            session_id=sid,
            source_branch_id=bid,
            new_branch_id=f"{sid}:main_v2",
            title="Retire main",
            reason="Retired main",
            from_run_id=r_seed7.run_id,
            retire_source=True,
        )
        r_on_main_v2 = executor.execute_tier1(
            seed7.model_copy(update={"branch_id": f"{sid}:main_v2"})
        )
        assert cs_calls == 8 and r_on_main_v2.cache_hit is False
        assert r_post_fork.run_id != r_on_main_v2.run_id
    finally:
        daemon.close()


def test_g8_failure_memory_runtime_enforcement(tmp_path: Path) -> None:
    ws, daemon, ledger, _dag, executor, sid, bid = _setup_workspace(
        tmp_path, oci_factory=lambda: (_ for _ in ()).throw(OciIsolationError("OCI unavailable"))
    )
    try:
        _register_file(
            ws,
            ledger,
            session_id=sid,
            artifact_id="g8_in",
            rel_path="data/g8.csv",
            content=b"g,s1\nA,1\n",
        )
        det_calls = 0

        def _bad_handler(**_kwargs: Any) -> dict[str, Any]:
            nonlocal det_calls
            det_calls += 1
            raise ValueError("unknown column 'bad_col'")

        executor._tier1_handlers["matrix_audit"] = _bad_handler
        req = ExecutionRequest(
            session_id=sid,
            branch_id=bid,
            execution_lane="tier1_curated",
            kernel_id="matrix_audit",
            purpose="exploratory",
            parameters={"expression": "g8_in", "formula": "~ bad_col"},
            input_artifact_ids=("g8_in",),
        )
        f1 = executor.execute_tier1(req)
        f2 = executor.execute_tier1(req)  # single same-branch retry allowed
        assert det_calls == 2 and f1.status == "failed" and f2.status == "failed"

        # 3rd same-branch retry blocked by failure_memory_guard without invoking handler
        f3 = executor.execute_tier1(req)
        assert det_calls == 2 and f3.status == "failed"
        assert f3.payload.get("blocked_by_failure_memory") is True
        assert f3.execution_receipt_sha256

        # Whitespace-only force_retry_reason does not bypass; non-empty reason overrides
        f3_blank = executor.execute_tier1(req.model_copy(update={"force_retry_reason": "   "}))
        assert det_calls == 2 and f3_blank.payload.get("blocked_by_failure_memory") is True

        # Cross-branch identical deterministic retry blocked immediately on 1st attempt
        b2 = f"{sid}:branch2"
        ledger.create_branch(session_id=sid, branch_id=b2, title="B2", parent_branch_id=bid)
        f_cross = executor.execute_tier1(req.model_copy(update={"branch_id": b2}))
        assert det_calls == 2 and f_cross.payload.get("blocked_by_failure_memory") is True

        f_override = executor.execute_tier1(
            req.model_copy(update={"branch_id": b2, "force_retry_reason": "Fixed formula schema"})
        )
        assert det_calls == 3 and "blocked_by_failure_memory" not in f_override.payload

        # Transient Tier 2 OCI unavailable failures NEVER block even after 4 retries across branches
        t2_transient = ExecutionRequest(
            session_id=sid,
            branch_id=bid,
            execution_lane="tier2_exploratory",
            kernel_id="tier2_python",
            purpose="exploratory",
            inline_code="print('hi')",
            input_artifact_ids=("g8_in",),
        )
        for i in range(4):
            target_b = bid if i < 2 else b2
            tr = executor.execute_tier2_oci(t2_transient.model_copy(update={"branch_id": target_b}))
            assert tr.status == "failed" and "blocked_by_failure_memory" not in tr.payload

        # Tier 2 deterministic failure (language='r') blocks cross-branch & unblocks on code change
        t2_r = t2_transient.model_copy(update={"language": "r", "inline_code": "cat('x')"})
        r_fail = executor.execute_tier2_oci(t2_r)
        assert r_fail.status == "failed" and "blocked_by_failure_memory" not in r_fail.payload
        r_cross = executor.execute_tier2_oci(t2_r.model_copy(update={"branch_id": b2}))
        assert r_cross.payload.get("blocked_by_failure_memory") is True
        r_changed = executor.execute_tier2_oci(
            t2_r.model_copy(update={"branch_id": b2, "inline_code": "cat('y')"})
        )
        assert "blocked_by_failure_memory" not in r_changed.payload
    finally:
        daemon.close()


def test_stage_file_cow_verified_reflink_and_fallback(tmp_path: Path) -> None:
    src = tmp_path / "src.bin"
    payload = b"cow-payload-" * 1024
    src.write_bytes(payload)
    src.chmod(0o600)
    digest = sha256_bytes(payload)

    dst_cow = tmp_path / "dst_cow.bin"
    mode = stage_file_cow_verified(src, dst_cow, expected_sha256=digest, label="test_cow")
    if sys.platform == "darwin":
        assert mode in {"reflink_clonefile", "copy"}
    assert dst_cow.read_bytes() == payload
    src_st = os.stat(src)
    dst_st = os.stat(dst_cow)
    assert (dst_st.st_dev, dst_st.st_ino) != (src_st.st_dev, src_st.st_ino)
    assert dst_st.st_nlink == 1
    assert stat.S_IMODE(dst_st.st_mode) == 0o444
    assert stat.S_IMODE(src_st.st_mode) == 0o600

    # Forced EXDEV / allow_reflink=False falls back cleanly to copy
    dst_fb = tmp_path / "dst_fb.bin"
    mode_fb = stage_file_cow_verified(
        src, dst_fb, expected_sha256=digest, label="test_fb", allow_reflink=False
    )
    assert mode_fb == "copy"
    assert stat.S_IMODE(os.stat(dst_fb).st_mode) == 0o444
    assert stat.S_IMODE(os.stat(src).st_mode) == 0o600

    if sys.platform == "darwin":
        dst_exdev = tmp_path / "dst_exdev.bin"
        with patch("devharness.runtime.oci._try_darwin_fclonefileat", return_value=False):
            assert (
                stage_file_cow_verified(src, dst_exdev, expected_sha256=digest, label="exdev")
                == "copy"
            )
            assert dst_exdev.read_bytes() == payload

    # Hash mismatch unlinks destination; symlink and FIFO rejected
    dst_bad = tmp_path / "dst_bad.bin"
    with pytest.raises(PermissionError, match="digest mismatch"):
        stage_file_cow_verified(src, dst_bad, expected_sha256="0" * 64, label="bad_sha")
    assert not dst_bad.exists()

    sym = tmp_path / "sym.bin"
    sym.symlink_to(src)
    with pytest.raises(PermissionError):
        stage_file_cow_verified(sym, tmp_path / "dst_sym.bin", expected_sha256=digest)

    fifo = tmp_path / "pipe.fifo"
    os.mkfifo(fifo)
    with pytest.raises(PermissionError, match="regular file"):
        stage_file_cow_verified(fifo, tmp_path / "dst_fifo.bin", expected_sha256=digest)
    assert errno.EXDEV != 0


def test_supervisor_dag_fanout_partial_failure_resume_and_batch(tmp_path: Path) -> None:
    ws, daemon, ledger, _dag, executor, sid, bid = _setup_workspace(tmp_path)
    try:
        _run_supervisor_fanout_test(ws, ledger, executor, sid, bid)
    finally:
        daemon.close()


def _run_supervisor_fanout_test(
    ws: Path, ledger: CustodyLedger, executor: RuntimeExecutor, sid: str, bid: str
) -> None:
    _register_file(
        ws,
        ledger,
        session_id=sid,
        artifact_id="dag_in",
        rel_path="data/dag_in.csv",
        content=b"g,s1\nA,2\n",
    )
    barrier = threading.Barrier(2)

    def _transform_handler(**kwargs: Any) -> dict[str, Any]:
        op = str(kwargs.get("operation", "qc_filter"))
        if op == "merge_cohorts" and fail_branch_b:
            raise ValueError("branch B failure")
        if kwargs.get("use_barrier"):
            barrier.wait(timeout=2.0)
        aid = f"t1_ds_{op}"
        rel = f".devharness-daemon/outputs/{aid}.h5ad"
        if not (ws / rel).exists():
            _, sha = _register_file(
                ws,
                ledger,
                session_id=sid,
                artifact_id=aid,
                rel_path=rel,
                content=op.encode(),
                fmt="h5ad",
            )
        else:
            sha = sha256_file(ws / rel)
        return {
            "kernel_id": "dataset_transform",
            "transformed_dataset_id": aid,
            "transformed_dataset_sha256": sha,
            "operation": op,
            "input_artifact_ids": ["dag_in"],
        }

    fail_branch_b = True

    def _audit_handler(**kwargs: Any) -> dict[str, Any]:
        if kwargs.get("formula") == "~ parallel":
            barrier.wait(timeout=2.0)
        return {
            "kernel_id": "matrix_audit",
            "expression": kwargs.get("expression"),
            "input_artifact_ids": [str(kwargs.get("expression"))],
        }

    executor._tier1_handlers["dataset_transform"] = _transform_handler
    executor._tier1_handlers["matrix_audit"] = _audit_handler

    sup = JobSupervisor(executor, max_workers=3)
    try:
        # Cycle rejection & missing output_bindings caught cleanly
        c1 = ExecutionRequest(
            session_id=sid,
            branch_id=bid,
            execution_lane="tier1_curated",
            kernel_id="matrix_audit",
            purpose="exploratory",
            parameters={"expression": "dag_in"},
        )
        with pytest.raises(ValueError, match="Cycle"):
            sup.submit_dag(
                [
                    DagStepSpec(step_id="a", request=c1, depends_on=("b",)),
                    DagStepSpec(step_id="b", request=c1, depends_on=("a",)),
                ]
            )

        # Partial failure: left branch succeeds in parallel with failing right branch; join skipped
        dag_steps = [
            DagStepSpec(
                step_id="root",
                request=ExecutionRequest(
                    session_id=sid,
                    branch_id=bid,
                    execution_lane="tier1_curated",
                    kernel_id="dataset_transform",
                    purpose="exploratory",
                    parameters={"expression": "dag_in", "operation": "qc_filter"},
                    input_artifact_ids=("dag_in",),
                ),
            ),
            DagStepSpec(
                step_id="branch_a",
                request=ExecutionRequest(
                    session_id=sid,
                    branch_id=bid,
                    execution_lane="tier1_curated",
                    kernel_id="dataset_transform",
                    purpose="exploratory",
                    parameters={"operation": "normalize_log1p"},
                ),
                depends_on=("root",),
                parent_step_id="root",
                output_bindings={"expression": "root.transformed_dataset_id"},
            ),
            DagStepSpec(
                step_id="branch_b",
                request=ExecutionRequest(
                    session_id=sid,
                    branch_id=bid,
                    execution_lane="tier1_curated",
                    kernel_id="dataset_transform",
                    purpose="exploratory",
                    parameters={"operation": "merge_cohorts"},
                ),
                depends_on=("root",),
                parent_step_id="root",
                output_bindings={"expression": "root.transformed_dataset_id"},
            ),
            DagStepSpec(
                step_id="join",
                request=ExecutionRequest(
                    session_id=sid,
                    branch_id=bid,
                    execution_lane="tier1_curated",
                    kernel_id="matrix_audit",
                    purpose="exploratory",
                    parameters={},
                ),
                depends_on=("branch_a", "branch_b"),
                output_bindings={"expression": "branch_a.transformed_dataset_id"},
            ),
        ]
        res_partial = sup.submit_dag(dag_steps, wait_sec=10.0)
        assert res_partial.status == "partial_failure"
        assert set(res_partial.completed_step_ids) == {"root", "branch_a"}
        assert res_partial.failed_step_ids == ("branch_b",)
        assert res_partial.skipped_step_ids == ("join",)

        # Fix branch_b and resume with use_cache=True -> root & branch_a hit cache
        fail_branch_b = False
        res_resumed = sup.submit_dag(dag_steps, use_cache=True, wait_sec=10.0)
        assert res_resumed.status == "completed"
        assert set(res_resumed.cached_step_ids) == {"root", "branch_a"}
        assert "branch_b" not in res_resumed.cached_step_ids

        # Missing output_bindings key handled as failed step checkpoint, never crashing
        bad_bind = sup.submit_dag(
            [
                DagStepSpec(step_id="s1", request=c1),
                DagStepSpec(
                    step_id="s2",
                    request=c1,
                    depends_on=("s1",),
                    output_bindings={"expression": "s1.nonexistent_key"},
                ),
            ],
            wait_sec=5.0,
        )
        assert bad_bind.status == "partial_failure"
        assert bad_bind.steps["s2"].status == "failed"
        assert "nonexistent_key" in str(bad_bind.steps["s2"].error)

        # submit_batch proves true parallel execution via barrier + backward-compatible submit()
        p_req = c1.model_copy(
            update={"parameters": {"expression": "dag_in", "formula": "~ parallel"}}
        )
        batch = sup.submit_batch([p_req, p_req], wait_sec=5.0)
        assert batch.status == "completed"
        assert len(batch.completed_step_ids) == 2
        single = sup.submit(c1, wait_sec=5.0)
        assert single.status == "completed"
    finally:
        sup.shutdown()


def test_supervisor_max_workers_1_no_deadlock_and_cancel_dag(tmp_path: Path) -> None:
    ws, daemon, ledger, _dag, executor, sid, bid = _setup_workspace(tmp_path)
    try:
        _run_max_workers_1_test(ws, ledger, executor, sid, bid)
    finally:
        daemon.close()


def _run_max_workers_1_test(
    ws: Path, ledger: CustodyLedger, executor: RuntimeExecutor, sid: str, bid: str
) -> None:
    _register_file(
        ws,
        ledger,
        session_id=sid,
        artifact_id="mw_in",
        rel_path="data/mw.csv",
        content=b"g,s1\nA,1\n",
    )
    started = threading.Event()
    release = threading.Event()

    def _audit(**kwargs: Any) -> dict[str, Any]:
        if kwargs.get("formula") == "~ slow":
            started.set()
            release.wait(timeout=3.0)
        return {"kernel_id": "matrix_audit", "input_artifact_ids": ["mw_in"]}

    executor._tier1_handlers["matrix_audit"] = _audit
    sup = JobSupervisor(executor, max_workers=1)
    try:
        r_fast = ExecutionRequest(
            session_id=sid,
            branch_id=bid,
            execution_lane="tier1_curated",
            kernel_id="matrix_audit",
            purpose="exploratory",
            parameters={"expression": "mw_in", "formula": "~ fast"},
            input_artifact_ids=("mw_in",),
        )
        linear = sup.submit_dag(
            [
                DagStepSpec(step_id="s1", request=r_fast),
                DagStepSpec(step_id="s2", request=r_fast, depends_on=("s1",), parent_step_id="s1"),
            ],
            wait_sec=5.0,
        )
        assert linear.status == "completed"

        slow_req = r_fast.model_copy(
            update={"parameters": {"expression": "mw_in", "formula": "~ slow"}}
        )
        async_dag = sup.submit_dag(
            [
                DagStepSpec(step_id="s1", request=slow_req),
                DagStepSpec(step_id="s2", request=r_fast, depends_on=("s1",)),
            ],
            wait_sec=0.0,
        )
        assert started.wait(timeout=2.0)
        cancelled = sup.cancel_dag(async_dag.dag_id)
        release.set()
        assert cancelled.status == "cancelled"
        assert cancelled.steps["s2"].status == "cancelled"
    finally:
        release.set()
        sup.shutdown()
