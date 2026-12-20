"""Deterministic regression suite covering every P0, P1, and P2 audit closure."""

from __future__ import annotations

import contextlib
import gzip
import io
import json
import math
import sqlite3
import stat
import subprocess
import tarfile
import tempfile
import threading
from io import BytesIO
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import anndata as ad
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import scipy.sparse as sp
import zarr
from pydantic import ValidationError
from scipy.io import mmwrite
from shapely.geometry import MultiPolygon
from starlette.testclient import TestClient

from devharness.bio.critic import corroborate_external_cohort, validate_claim_scope
from devharness.bio.design import check_answerability, design_matrix_diagnostics, parse_safe_formula
from devharness.bio.kernels.bulk_de import run_bulk_de
from devharness.bio.kernels.countsplit import FoldDiagnostics, run_nb_countsplit
from devharness.bio.kernels.normalization import calibrate_dispersions
from devharness.bio.kernels.scrna_ccc import run_scrna_ccc
from devharness.bio.kernels.spatial import alpha_shape_polygon
from devharness.bio.measurement import inspect_expression_artifact
from devharness.bio.measurement_v3.model import permutation
from devharness.bio.storage import ChunkedExpressionStore
from devharness.bio.viz.exporter import export_publication_figure
from devharness.bio.viz.plot_spec import (
    EpistemicPlotHeader,
    PlotSpecV2,
    SpatialImageRegistration,
)
from devharness.custody.canonical import (
    canonical_json_str,
    parse_strict_json,
    sha256_file,
    sha256_json,
)
from devharness.custody.dag import ExecutionDAG
from devharness.custody.epistemic import backtrack_branch, fork_branch, propose_aim, transition_aim
from devharness.custody.ledger import CustodyLedger
from devharness.custody.policy import (
    WorkspacePolicyError,
    init_workspace_policy,
    load_workspace_policy,
)
from devharness.custody.trust import (
    TrustedSigner,
    build_approval_payload,
    generate_ed25519_keypair,
    init_trust_store,
    sign_approval,
)
from devharness.interfaces.cli import main as cli_main
from devharness.interfaces.mcp_server import MAX_TOOLS_LIST_BYTES, TOOLS, DevHarnessMcpController
from devharness.interfaces.studio_api import StudioRuntime, create_studio_app, serve_studio
from devharness.interfaces.studio_report import build_session_report
from devharness.runtime.daemon import DaemonStartupConfig, WorkspaceDaemon
from devharness.runtime.executor import ExecutionRequest, ExecutionResult, RuntimeExecutor
from devharness.runtime.images import load_images_lock, verify_lockfile_hashes
from devharness.runtime.oci import (
    DEFAULT_SECCOMP_PROFILE,
    OciEngine,
    OciExecutionSpec,
    OciIsolationError,
    _extract_harvest_stream,
    _write_harvested_tar,
    verify_container_inspect_payload,
    verify_seccomp_profile,
)
from devharness.runtime.supervisor import JobSupervisor

REPO_ROOT = Path(__file__).resolve().parents[1]


_RETIRED = "v2_prospective_authority_retired"
_SHARED_EXPRESSION = "L3_external_cohort_must_use_independent_expression_input"


def _assert_retired(review: dict[str, Any], *domain_holds: str) -> None:
    assert review["verdict"] == "VETO" and review["claim_tier"] == "none", review
    assert review["clinical_release_allowed"] is False
    assert {_RETIRED, *domain_holds} <= set(review["holds"]), review["holds"]


def _check_l1_execution(
    ctrl: DevHarnessMcpController, session_id: str, aim_id: str, run: dict[str, Any]
) -> None:
    assert run["ok"] is True and run["status"] == "completed", run
    assert run["calibration_status"] == "operator_acknowledged_L1"
    assert run["evidence_tier"] == "L1" and run["clinical_release_allowed"] is False
    # Bind the completed run to the approved E5 before recording the E3 result.
    with ctrl.ledger.transaction() as conn:
        row = conn.execute(
            "SELECT a.epistemic_state, a.claim_tier, p.plan_json, r.receipt_json "
            "FROM runs r JOIN plans p ON p.plan_id=r.plan_id AND p.session_id=r.session_id "
            "JOIN aims a ON a.aim_id=p.aim_id AND a.session_id=p.session_id "
            "WHERE r.run_id=? AND a.session_id=? AND a.aim_id=? AND p.plan_id=?",
            (run["run_id"], session_id, aim_id, run["plan_id"]),
        ).fetchone()
    assert row["epistemic_state"] == "E5" and row["claim_tier"] == "L1"
    plan = parse_strict_json(row["plan_json"])
    receipt = parse_strict_json(row["receipt_json"])
    assert isinstance(plan, dict) and isinstance(receipt, dict)
    assert plan["operator_acknowledged_l1"] is True
    assert plan["retirement_policy"] == receipt["retirement_policy"] == "devharness.v2.retirement/1"
    state = parse_strict_json(
        ctrl.call_tool(
            "aim_transition",
            {
                "session_id": session_id,
                "aim_id": aim_id,
                "target_state": "E3",
                "run_id": run["run_id"],
                "plan_id": run["plan_id"],
            },
        )[0].text  # type: ignore[union-attr]
    )
    assert isinstance(state, dict) and state["ok"] is True, state
    assert state["epistemic_state"] == "E3" and state["claim_tier"] == "L1"


def _verified_fit(
    ctrl: DevHarnessMcpController, session_id: str, run_id: str
) -> tuple[dict[str, Any], pd.DataFrame]:
    """Independently bind the result bytes and recompute BH over the entire fixture family."""
    with ctrl.ledger.transaction() as conn:
        row = conn.execute(
            "SELECT receipt_json, receipt_sha256 FROM runs WHERE session_id=? AND run_id=?",
            (session_id, run_id),
        ).fetchone()
    receipt = parse_strict_json(row["receipt_json"])
    assert isinstance(receipt, dict) and sha256_json(receipt) == row["receipt_sha256"]
    path = ctrl.ops.resolve_table(receipt["table_id"], session_id=session_id)
    assert sha256_file(path) == receipt["table_sha256"]
    frame = pd.read_parquet(path).set_index("feature_id", verify_integrity=True)
    assert len(frame) > 0 and (frame["status"] == "estimated").all()
    assert np.isfinite(frame[["effect", "se", "p_value", "q_value"]]).all().all()
    assert (frame["se"] > 0).all()
    ranked = frame.sort_values("p_value")
    p, q = ranked["p_value"].to_numpy(), ranked["q_value"].to_numpy()
    assert ((0 <= p) & (p <= q) & (q <= 1)).all()
    adjusted = p * len(p) / np.arange(1, len(p) + 1)
    np.testing.assert_allclose(q, np.minimum.accumulate(adjusted[::-1])[::-1], rtol=1e-12)
    return receipt, frame


def _review_l1(
    ctrl: DevHarnessMcpController, session_id: str, aim_id: str, run_id: str
) -> dict[str, Any]:
    review = parse_strict_json(
        ctrl.call_tool(
            "critic_review",
            {
                "session_id": session_id,
                "aim_id": aim_id,
                "run_id": run_id,
                "claim_type": "differential_expression",
                "requested_tier": "L1",
            },
        )[0].text  # type: ignore[union-attr]
    )
    assert isinstance(review, dict) and review["ok"] is True, review
    assert review["verdict"] == "PASS" and review["claim_tier"] == "L1", review
    assert review["holds"] == [] and review["clinical_release_allowed"] is False
    receipt, frame = _verified_fit(ctrl, session_id, run_id)
    assert review["run_id"] == run_id and review["receipt_sha256"] == sha256_json(receipt)
    assert review["estimate_census"] == {
        "estimated": len(frame),
        "rows": len(frame),
        "failed": 0,
        "filtered": 0,
    }
    return review


def _seal_l1(ctrl: DevHarnessMcpController, session_id: str, aim_id: str, run_id: str) -> None:
    review = _review_l1(ctrl, session_id, aim_id, run_id)
    args = {
        "session_id": session_id,
        "aim_id": aim_id,
        "run_id": run_id,
        "target_state": "E6",
        "review_id": review["review_id"],
    }
    for tier in ("L2", "L3"):
        denied = parse_strict_json(
            ctrl.call_tool("aim_transition", {**args, "requested_tier": tier})[0].text  # type: ignore[union-attr]
        )
        assert isinstance(denied, dict) and denied["ok"] is False, denied
        assert _RETIRED in denied["diagnostics"][0]["message"]
    sealed = parse_strict_json(
        ctrl.call_tool("aim_transition", {**args, "requested_tier": "L1"})[0].text  # type: ignore[union-attr]
    )
    assert isinstance(sealed, dict) and sealed["ok"] is True, sealed
    assert sealed["epistemic_state"] == "E6" and sealed["claim_tier"] == "L1"
    with ctrl.ledger.transaction() as conn:
        event = conn.execute(
            "SELECT payload_json FROM events WHERE session_id=? AND kind='epistemic_transition' "
            "ORDER BY seq DESC LIMIT 1",
            (session_id,),
        ).fetchone()
    transition = parse_strict_json(event["payload_json"])
    assert isinstance(transition, dict) and transition["to_state"] == "E6"
    assert transition["aim_id"] == aim_id and transition["run_id"] == run_id
    assert transition["review_id"] == review["review_id"] and transition["claim_tier"] == "L1"


def _checked_question(ctrl: DevHarnessMcpController, session_id: str, plan_id: str) -> str:
    """Check the frozen design before comparing the two fixture questions."""
    with ctrl.ledger.transaction() as conn:
        row = conn.execute(
            "SELECT p.plan_json, p.plan_sha256, a.question, a.estimand, a.claim_type "
            "FROM plans p JOIN aims a ON a.session_id=p.session_id AND a.aim_id=p.aim_id "
            "WHERE p.session_id=? AND p.plan_id=?",
            (session_id, plan_id),
        ).fetchone()
    plan = parse_strict_json(row["plan_json"])
    assert isinstance(plan, dict) and sha256_json(plan) == row["plan_sha256"]
    assert row["estimand"] == "log2FC" and row["claim_type"] == "differential_expression"
    params = plan["parameters"]
    if plan["kernel_id"] == "bulk_de":
        assert params["formula"] == "~ arm + batch" and params["target_term"] == "arm"
    else:
        assert plan["kernel_id"] == "scrna_pseudobulk_dreamlet"
        assert params["condition_column"] == "arm" and params["unit_column"] == "donor_id"
        assert (params["numerator"], params["denominator"]) == ("stim", "ctrl")
    assert isinstance(row["question"], str) and row["question"]
    return str(row["question"])


def _check_replication(
    ctrl: DevHarnessMcpController,
    session_id: str,
    primary: dict[str, Any],
    external: dict[str, Any],
    review: dict[str, Any],
    *,
    family_size: int,
    gene_prefix: str = "G",
    concordant: bool = True,
) -> None:
    """Check keyed signs and denominators independently of the critic's tier decision."""
    _assert_retired(review)
    assert review["forking_paths_audit"]["requires_l1_cap"] is False
    assert review["external_forking_paths_audit"]["requires_l1_cap"] is False
    assert review["corroboration"]["diagnostic_only"] is True
    assert primary["run_id"] == review["run_id"] != external["run_id"]
    assert _checked_question(ctrl, session_id, primary["plan_id"]) == _checked_question(
        ctrl, session_id, external["plan_id"]
    )
    frames = []
    for run in (primary, external):
        receipt, frame = _verified_fit(ctrl, session_id, run["run_id"])
        assert receipt["table_sha256"] == run["payload"]["table_sha256"]
        assert receipt["table_id"] == run["payload"]["table_id"]
        assert len(frame) == family_size
        frames.append(frame)
    left, right = frames
    assert (
        set(left.index) == set(right.index) == {f"{gene_prefix}{i:03d}" for i in range(family_size)}
    )
    # Each generator raises the first ten genes in stim, except the reversed peer.
    # Cross-cohort concordance alone cannot catch two reversed contrasts.
    stimulated = [f"{gene_prefix}{i:03d}" for i in range(10)]
    assert left.loc[stimulated, "effect"].median() > 0
    direction = 1 if concordant else -1
    assert direction * right.loc[stimulated, "effect"].median() > 0
    hits = left.index[left["q_value"] <= 0.05]
    same = left.loc[hits, "effect"] * right.loc[hits, "effect"] > 0
    corroboration = review["corroboration"]
    assert corroboration["shared_universe_size"] == family_size
    assert corroboration["primary_hit_count"] == len(hits) > 0
    assert corroboration["same_sign_count"] == int(same.sum())
    assert corroboration["external_supported_count"] == int(
        (same & (right.loc[hits, "p_value"] <= 0.05)).sum()
    )
    assert corroboration["sign_concordance"] == pytest.approx(same.mean())
    assert bool(same.mean() >= 0.70) is concordant
    assert corroboration["corroborated"] is concordant
    if concordant:
        assert set(review["holds"]) <= {_RETIRED, "uncalibrated_kernel_cannot_support_L2_or_L3"}
        assert corroboration["sign_binomial_p_value"] < 0.05
        assert corroboration["external_storey_pi1"] >= 0.20
        # Same universe and uncertainties, opposite direction. Never publish this diagnostic.
        opposite = right.assign(effect=-right["effect"])
        if {"lower", "upper"} <= set(right.columns):
            opposite = opposite.assign(lower=-right["upper"], upper=-right["lower"])
        dissent = corroborate_external_cohort(
            primary_rows=left.reset_index().to_dict("records"),
            external_rows=opposite.reset_index().to_dict("records"),
            claim_type="differential_expression",
        )
        assert dissent["shared_universe_size"] == family_size
        assert dissent["corroborated"] is False and dissent["sign_concordance"] < 0.70
    else:
        assert "L3_corroboration_failed:discordant" in review["holds"]


def _setup_counts_and_meta(ws: Path, *, donor_prefix: str = "D") -> tuple[Path, Path]:
    (ws / "data").mkdir(parents=True, exist_ok=True)
    rng = np.random.default_rng(701)
    n_genes, n_donors = 40, 8
    counts = rng.negative_binomial(12.0, 12.0 / (12.0 + 120.0), size=(n_genes, n_donors))
    counts[:8, 4:] = rng.negative_binomial(12.0, 12.0 / (12.0 + 380.0), size=(8, 4))
    cdf = pd.DataFrame(counts, columns=[f"S{i}" for i in range(n_donors)])
    cdf.insert(0, "feature_id", [f"G{i:03d}" for i in range(n_genes)])
    cp = ws / "data" / "counts.csv"
    cdf.to_csv(cp, index=False)
    mp = ws / "data" / "meta.csv"
    pd.DataFrame(
        {
            "sample_id": cdf.columns[1:],
            "donor_id": [f"{donor_prefix}{i}" for i in range(n_donors)],
            "arm": ["ctrl"] * 4 + ["stim"] * 4,
            "batch": ["B1", "B2"] * 4,
        }
    ).to_csv(mp, index=False)
    return cp, mp


def test_p0_1_artifact_id_symlink_and_managed_state_blocked() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_p01_") as tmpdir:
        base = Path(tmpdir).resolve()
        ws = base / "ws"
        init_workspace_policy(ws, "public_only")
        cp, _ = _setup_counts_and_meta(ws)
        secret = base / "outside.txt"
        secret.write_text("SECRET_OUTSIDE", encoding="utf-8")
        sym_dir = ws / "data" / "link_dir"
        sym_dir.symlink_to(base)

        ctrl = DevHarnessMcpController(ws)
        try:
            ctrl.ledger.create_session(session_id="s1", title="P0-1", workspace_mode="public_only")
            res = parse_strict_json(
                ctrl.call_tool(
                    "intake_inspect",
                    {
                        "session_id": "s1",
                        "artifact_id": "../../outside",
                        "path": "data/counts.csv",
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert isinstance(res, dict) and res["ok"] is False
            with pytest.raises(PermissionError, match="artifact_id"):
                ctrl.ledger.register_artifact(
                    artifact_id="../evil",
                    session_id="s1",
                    relative_path="data/counts.csv",
                    sha256=sha256_file(cp),
                    fmt="csv",
                    measurement_class="raw_integer_counts",
                    count_1_verified=True,
                    tainted_noncount=False,
                    privacy_class="public",
                    source_lane="intake",
                    metadata={},
                )
            with pytest.raises(PermissionError, match="Symbolic links"):
                ctrl.ops.resolve_ws_path("data/link_dir/outside.txt")
            with pytest.raises(PermissionError, match="managed custody"):
                ctrl.ops.resolve_ws_path(".devharness-daemon/devharness.sqlite3")
            with pytest.raises(PermissionError, match="managed custody"):
                ctrl.ops.resolve_ws_path(".devharness-policy.json")

            # _stage_oci_inputs blocks unsafe artifact_id via executor staging helper
            stage_tmp = Path(tmpdir) / "stage"
            stage_tmp.mkdir(parents=True, exist_ok=True)
            with pytest.raises(PermissionError, match="Invalid artifact_id"):
                ctrl.executor._stage_oci_inputs(stage_tmp, "s1", ("../evil",))
        finally:
            ctrl.close()


def test_p0_2_lockfile_and_container_pinning() -> None:
    res = verify_lockfile_hashes(REPO_ROOT)
    assert res and all(res.values())
    assert list(load_images_lock().images.keys()) == ["python-science"]
    assert not (REPO_ROOT / "containers" / "exploratory-science" / "Dockerfile.r").exists()
    for arch in ("amd64", "arm64"):
        lock_text = (
            REPO_ROOT / "containers" / "exploratory-science" / f"python-{arch}.lock"
        ).read_text(encoding="utf-8")
        assert "--hash=sha256:" in lock_text
    dockerfile = (REPO_ROOT / "containers" / "exploratory-science" / "Dockerfile").read_text(
        encoding="utf-8"
    )
    assert "--require-hashes" in dockerfile and "--no-deps" in dockerfile

    with tempfile.TemporaryDirectory(prefix="dh_p02_r_") as td:
        ws = Path(td).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        ctrl = DevHarnessMcpController(ws)
        try:
            ctrl.ledger.create_session(
                session_id="s_r", title="R refuse", workspace_mode="public_only"
            )
            res_r = ctrl.executor.execute_tier2_oci(
                ExecutionRequest(
                    session_id="s_r",
                    branch_id="s_r:main",
                    aim_id=None,
                    execution_lane="tier2_exploratory",
                    kernel_id="exploratory_script",
                    purpose="exploratory",
                    language="r",
                    inline_code="cat('hi\n')",
                )
            )
            assert res_r.status == "failed"
            assert res_r.evidence_tier == "none"
            assert "R exploratory container image is disabled" in (res_r.error or "")
            with ctrl.ledger.transaction() as c:
                r_row = c.execute(
                    "SELECT backend FROM runs WHERE run_id = ?", (res_r.run_id,)
                ).fetchone()
            assert r_row is not None and str(r_row["backend"]) == "oci_r_unsupported"
        finally:
            ctrl.close()


def test_p0_3_seccomp_and_inspect_none_bypass_refusals() -> None:
    seccomp_path = REPO_ROOT / "src" / "devharness" / "runtime" / "seccomp" / "minimal-compute.json"
    verify_seccomp_profile(seccomp_path)
    profile = json.loads(seccomp_path.read_text(encoding="utf-8"))
    blocked_names = {
        n
        for rule in profile["syscalls"]
        if str(rule.get("action", "")).startswith("SCMP_ACT_ERRNO")
        for n in rule.get("names", [])
    }
    assert "clone3" in blocked_names
    allowed_names = {
        n
        for rule in profile["syscalls"]
        if rule.get("action") == "SCMP_ACT_ALLOW"
        for n in rule.get("names", [])
    }
    assert "memfd_create" not in allowed_names and "execveat" not in allowed_names

    good = {
        "Config": {"User": "65534:65534", "NetworkDisabled": True},
        "HostConfig": {
            "NetworkMode": "none",
            "ReadonlyRootfs": True,
            "CapDrop": ["ALL"],
            "CapAdd": None,
            "Privileged": False,
            "PidMode": "",
            "IpcMode": "",
            "UTSMode": "",
            "CgroupnsMode": "",
            "Tmpfs": {
                "/outputs": "rw,noexec,nosuid,nodev,size=256m",
                "/tmp": "rw,noexec,nosuid,nodev,size=64m",
            },
            "SecurityOpt": ["no-new-privileges:true", f"seccomp={seccomp_path}"],
            "Memory": 1024,
            "NanoCpus": 1_000_000_000,
            "PidsLimit": 64,
        },
        "Mounts": [],
        "NetworkSettings": {"Networks": {}},
    }
    verify_container_inspect_payload([good], container_id="cid_123", expected_quota_mb=256)

    mutations: list[tuple[str, str, Any]] = [
        ("HostConfig", "NetworkMode", "bridge"),
        ("HostConfig", "ReadonlyRootfs", None),
        ("HostConfig", "CapDrop", ["NET_RAW"]),
        ("HostConfig", "CapAdd", ["SYS_ADMIN"]),
        ("HostConfig", "Privileged", None),
        ("HostConfig", "SecurityOpt", [f"seccomp={seccomp_path}"]),
        ("HostConfig", "SecurityOpt", ["no-new-privileges:true"]),
        (
            "HostConfig",
            "SecurityOpt",
            ["no-new-privileges:true", "no-new-privileges:0", f"seccomp={seccomp_path}"],
        ),
        (
            "HostConfig",
            "SecurityOpt",
            ["no-new-privileges:true", 'seccomp={"defaultAction":"SCMP_ACT_ALLOW"}'],
        ),
        ("HostConfig", "Memory", None),
        ("HostConfig", "NanoCpus", None),
        ("HostConfig", "NanoCpus", 0),
        ("HostConfig", "PidsLimit", None),
        ("HostConfig", "Tmpfs", None),
        ("HostConfig", "Tmpfs", {"/outputs": "rw,noexec,nosuid,nodev,size=256m"}),
        (
            "HostConfig",
            "Tmpfs",
            {
                "/outputs": "rw,noexec,nosuid,nodev,size=256m",
                "/tmp": "rw,noexec,nosuid,nodev",
            },
        ),
        (
            "HostConfig",
            "Tmpfs",
            {
                "/outputs": "rw,exec,nosuid,nodev,size=256m",
                "/tmp": "rw,noexec,nosuid,nodev,size=64m",
            },
        ),
        ("HostConfig", "Mounts", [{"Type": "bind", "Target": "/mnt", "RW": True}]),
        ("HostConfig", "Binds", "/etc:/mnt:rw"),
        ("HostConfig", "PidMode", "host"),
        ("Config", "User", "0:0"),
        ("NetworkSettings", "Networks", {"bridge": {}}),
    ]
    for section, key, bad_val in mutations:
        bad = json.loads(json.dumps(good))
        bad[section][key] = bad_val
        with pytest.raises(OciIsolationError):
            verify_container_inspect_payload([bad], container_id="cid_123", expected_quota_mb=256)

    with tempfile.NamedTemporaryFile("w", suffix=".json", delete=False) as tf:
        bad_prof = json.loads(json.dumps(profile))
        bad_prof["syscalls"].append({"names": ["clone3"], "action": "SCMP_ACT_ALLOW"})
        tf.write(json.dumps(bad_prof))
        bad_prof_path = Path(tf.name)
    try:
        with pytest.raises(OciIsolationError, match="clone3"):
            verify_seccomp_profile(bad_prof_path)
    finally:
        bad_prof_path.unlink(missing_ok=True)


def test_p0_4_stdout_harvest_and_tar_traversal_refusals() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_p04_") as tmpdir:
        out_dir = Path(tmpdir) / "outputs"
        # Traversal member rejected
        bad_buf = BytesIO()
        with tarfile.open(fileobj=bad_buf, mode="w:gz") as tf:
            info = tarfile.TarInfo(name="../escape.txt")
            data = b"pwn"
            info.size = len(data)
            tf.addfile(info, BytesIO(data))
        with pytest.raises(OciIsolationError, match=r"Illegal|non-regular|escapes"):
            _write_harvested_tar(bad_buf.getvalue(), out_dir, max_bytes=1024 * 1024)

        # Symlink member rejected
        sym_buf = BytesIO()
        with tarfile.open(fileobj=sym_buf, mode="w:gz") as tf:
            info = tarfile.TarInfo(name="sym")
            info.type = tarfile.SYMTYPE
            info.linkname = "/etc/passwd"
            tf.addfile(info)
        with pytest.raises(OciIsolationError, match=r"Illegal|non-regular|escapes"):
            _write_harvested_tar(sym_buf.getvalue(), out_dir, max_bytes=1024 * 1024)

        # Missing end marker and duplicated begin/end markers rejected
        with pytest.raises(OciIsolationError, match="harvest"):
            _extract_harvest_stream("__HARVEST__:BEGIN\nabcd\n", "__HARVEST__")
        with pytest.raises(OciIsolationError, match=r"markers|harvest"):
            _extract_harvest_stream(
                "__HARVEST__:BEGIN\na\n__HARVEST__:BEGIN\nb\n__HARVEST__:END\n",
                "__HARVEST__",
            )
        with pytest.raises(OciIsolationError, match=r"markers|harvest"):
            _extract_harvest_stream(
                "__HARVEST__:BEGIN\na\n__HARVEST__:END\n__HARVEST__:END\n",
                "__HARVEST__",
            )

        # Gzip bomb, truncated gzip, duplicate tar member, and pre-seeded output symlink fail closed
        bomb_buf = BytesIO()
        with tarfile.open(fileobj=bomb_buf, mode="w:gz") as tf:
            info = tarfile.TarInfo(name="zeros.bin")
            zpayload = b"\x00" * (2 * 1024 * 1024)
            info.size = len(zpayload)
            tf.addfile(info, BytesIO(zpayload))
        with pytest.raises(OciIsolationError, match="byte limit"):
            _write_harvested_tar(bomb_buf.getvalue(), out_dir, max_bytes=1024)

        with pytest.raises(OciIsolationError, match="Corrupt"):
            _write_harvested_tar(gzip.compress(b"truncated")[:12], out_dir, max_bytes=1024 * 1024)

        dup_buf = BytesIO()
        with tarfile.open(fileobj=dup_buf, mode="w:gz") as tf:
            for _ in range(2):
                info = tarfile.TarInfo(name="dup.txt")
                info.size = 1
                tf.addfile(info, BytesIO(b"x"))
        with pytest.raises(OciIsolationError, match="Corrupt"):
            _write_harvested_tar(dup_buf.getvalue(), out_dir, max_bytes=1024 * 1024)

        sym_out = Path(tmpdir) / "sym_outputs"
        sym_out.mkdir(parents=True, exist_ok=True)
        (sym_out / "sub").symlink_to(Path(tmpdir))
        sub_buf = BytesIO()
        with tarfile.open(fileobj=sub_buf, mode="w:gz") as tf:
            info = tarfile.TarInfo(name="sub/pwn.txt")
            info.size = 3
            tf.addfile(info, BytesIO(b"pwn"))
        with pytest.raises(OciIsolationError, match="Symlink"):
            _write_harvested_tar(sub_buf.getvalue(), sym_out, max_bytes=1024 * 1024)

        # Valid stdout harvest works with zero `docker cp` and no marker in argv
        good_buf = BytesIO()
        with tarfile.open(fileobj=good_buf, mode="w:gz") as tf:
            info = tarfile.TarInfo(name="result.txt")
            payload = b"hello"
            info.size = len(payload)
            tf.addfile(info, BytesIO(payload))
        import base64

        b64 = base64.b64encode(good_buf.getvalue()).decode("ascii")
        calls: list[list[str]] = []

        def fake_run(cmd: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if "create" in cmd:
                assert "-i" in cmd
                assert not any(tok.startswith("__DH_HARVEST_") for tok in cmd)
                return subprocess.CompletedProcess(cmd, 0, stdout="cid_123\n", stderr="")
            if "inspect" in cmd:
                inspect_payload = [
                    {
                        "Config": {"User": "65534:65534"},
                        "HostConfig": {
                            "NetworkMode": "none",
                            "ReadonlyRootfs": True,
                            "CapDrop": ["ALL"],
                            "CapAdd": [],
                            "Privileged": False,
                            "PidMode": "",
                            "IpcMode": "",
                            "UTSMode": "",
                            "CgroupnsMode": "",
                            "Tmpfs": {
                                "/outputs": "rw,noexec,nosuid,nodev,size=256m",
                                "/tmp": "rw,noexec,nosuid,nodev,size=64m",
                            },
                            "SecurityOpt": [
                                "no-new-privileges:true",
                                f"seccomp={DEFAULT_SECCOMP_PROFILE}",
                            ],
                            "Memory": 1024 * 1024 * 1024,
                            "NanoCpus": 1_000_000_000,
                            "PidsLimit": 64,
                        },
                        "Mounts": [],
                        "NetworkSettings": {"Networks": {}},
                    }
                ]
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=json.dumps(inspect_payload), stderr=""
                )
            if "start" in cmd:
                assert "-i" in cmd
                mk = str(_kw.get("input", "")).strip()
                assert mk.startswith("__DH_HARVEST_")
                return subprocess.CompletedProcess(
                    cmd, 0, stdout=f"user output\n{mk}:BEGIN\n{b64}\n{mk}:END\n", stderr=""
                )
            return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

        with tempfile.TemporaryDirectory(prefix="dh_oci_in_") as in_tmp:
            runner = OciEngine(engine="docker", binary="/usr/bin/docker")
            with patch("subprocess.run", side_effect=fake_run):
                res = runner.run(
                    OciExecutionSpec(
                        image_ref="ghcr.io/example/img@sha256:" + "a" * 64,
                        command=("python3", "-c", "pass"),
                        input_dir=in_tmp,
                        output_dir=str(out_dir),
                    )
                )
        assert not any("cp" in c for c in calls)
        assert res.stdout.strip() == "user output"
        assert (out_dir / "result.txt").read_bytes() == b"hello"


def test_p0_5_custody_single_signer_triggers_and_chain_tamper() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_p05_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        cp, mp = _setup_counts_and_meta(ws)
        priv1, pub1 = generate_ed25519_keypair()
        priv2, pub2 = generate_ed25519_keypair()
        s_a = TrustedSigner(
            key_id="k1", subject_id="same-person", role="author", public_key_pem=pub1
        )
        s_r = TrustedSigner(
            key_id="k2", subject_id="same-person", role="reviewer", public_key_pem=pub2
        )
        init_trust_store(ws, [s_a, s_r])

        ctrl = DevHarnessMcpController(ws)
        try:
            ctrl.ledger.create_session(session_id="s1", title="P0-5", workspace_mode="public_only")
            propose_aim(
                ctrl.ledger,
                session_id="s1",
                aim_id="a1",
                kind="bulk_de",
                question="Q",
                estimand="log2FC",
                claim_type="differential_expression",
                definition={},
            )
            propose_aim(
                ctrl.ledger,
                session_id="s1",
                aim_id="a2",
                kind="bulk_de",
                question="Q2",
                estimand="log2FC",
                claim_type="differential_expression",
                definition={},
            )
            transition_aim(ctrl.ledger, session_id="s1", aim_id="a1", target_state="E1")
            transition_aim(ctrl.ledger, session_id="s1", aim_id="a1", target_state="E2")
            frozen = ctrl.executor.freeze_plan(
                ExecutionRequest(
                    session_id="s1",
                    branch_id="s1:main",
                    aim_id="a1",
                    execution_lane="tier1_curated",
                    kernel_id="bulk_de",
                    purpose="confirmatory",
                    operator_acknowledged_l1=True,
                    parameters={
                        "expression": str(cp),
                        "metadata": str(mp),
                        "formula": "~ arm + batch",
                        "target_term": "arm",
                    },
                )
            )
            with ctrl.ledger.transaction() as c:
                srev = int(
                    c.execute("SELECT revision FROM sessions WHERE session_id = 's1'").fetchone()[
                        "revision"
                    ]
                )
            p1 = sign_approval(
                build_approval_payload(
                    plan_sha256=frozen["plan_sha256"],
                    plan_id=frozen["plan_id"],
                    session_id="s1",
                    revision=srev,
                    signer=s_a,
                ),
                priv1,
            ).model_dump(mode="json")
            p2 = sign_approval(
                build_approval_payload(
                    plan_sha256=frozen["plan_sha256"],
                    plan_id=frozen["plan_id"],
                    session_id="s1",
                    revision=srev,
                    signer=s_r,
                ),
                priv2,
            ).model_dump(mode="json")
            with pytest.raises((PermissionError, ValueError), match="distinct"):
                ctrl.ops.transition_aim_with_approvals(
                    session_id="s1",
                    aim_id="a1",
                    target_state="E5",
                    plan_id=frozen["plan_id"],
                    approvals=[p1, p2],
                )
            # Direct executor execution refuses cross-aim plan reuse
            with pytest.raises(PermissionError, match="different aim_id"):
                ctrl.executor.execute_tier1(
                    ExecutionRequest(
                        session_id="s1",
                        branch_id="s1:main",
                        aim_id="a2",
                        plan_id=frozen["plan_id"],
                        execution_lane="tier1_curated",
                        kernel_id="bulk_de",
                        purpose="confirmatory",
                        operator_acknowledged_l1=True,
                        parameters={
                            "expression": str(cp),
                            "metadata": str(mp),
                            "formula": "~ arm + batch",
                            "target_term": "arm",
                        },
                    )
                )

            # DAG invalid object_digests fails closed
            with pytest.raises(ValueError, match="Invalid object digest"):
                ctrl.dag.record(kind="bad", payload={}, object_digests=("not-a-hex-digest",))

            # critic_reviews delete trigger fails closed (insert a row so row trigger fires)
            conn = sqlite3.connect(ws / ".devharness-daemon" / "devharness.sqlite3")
            try:
                conn.execute(
                    "INSERT INTO critic_reviews (review_id, session_id, aim_id, run_id, verdict, "
                    "claim_tier, stale, report_json, report_sha256, created_at) VALUES "
                    "('rev_trig', 's1', 'a1', NULL, 'VETO', 'L1', 0, '{}', ?, 'now')",
                    ("a" * 64,),
                )
                with pytest.raises(sqlite3.IntegrityError):
                    conn.execute("DELETE FROM critic_reviews")
            finally:
                conn.close()
        finally:
            ctrl.close()

        # Corrupt SQLite fails closed in policy loader
        bad_db = ws / ".devharness-daemon" / "devharness.sqlite3"
        bad_db.write_bytes(b"corrupt sqlite header bytes")
        with pytest.raises(WorkspacePolicyError):
            load_workspace_policy(ws)


def test_p0_6_p0_7_countsplit_duplicates_and_default_misspecification() -> None:
    rng = np.random.default_rng(11)
    # Include explicit duplicate COO coordinates at (0, 0) plus NB-distributed background
    bg = rng.negative_binomial(100.0, 100.0 / (100.0 + 4.0), size=(60, 12)).astype(np.float64)
    bg_coo = sp.csr_matrix(bg).tocoo()
    rows_idx = np.concatenate([[0, 0], bg_coo.row])
    cols_idx = np.concatenate([[0, 0], bg_coo.col])
    vals = np.concatenate([[2.0, 3.0], bg_coo.data])
    coo = sp.coo_matrix((vals, (rows_idx, cols_idx)), shape=(60, 12), dtype=np.float64)
    csr = coo.tocsr()
    theta = np.full(12, 100.0)
    f1, f2, diag = run_nb_countsplit([csr], theta, fraction=0.5, seed=7)
    csr.sum_duplicates()
    assert int(f1[0, 0] + f2[0, 0]) == int(csr[0, 0])
    assert diag["conservation_verified"] is True

    nb_mat = sp.csr_matrix(rng.negative_binomial(0.5, 0.5 / (0.5 + 8.0), size=(200, 30)))
    with pytest.raises(ValueError, match="Misspecified"):
        run_nb_countsplit([nb_mat], np.full(30, 1000.0), fraction=0.5, seed=1)


def test_p1_mcp_critic_design_measurement_storage_kernels_and_skills() -> None:
    tools_json_size = len(json.dumps([t.model_dump(mode="json") for t in TOOLS]).encode("utf-8"))
    assert len(TOOLS) == 18 and tools_json_size <= MAX_TOOLS_LIST_BYTES
    assert not any(attr.startswith("_handle_") for attr in dir(DevHarnessMcpController))

    with tempfile.TemporaryDirectory(prefix="dh_p1_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        cp, mp = _setup_counts_and_meta(ws, donor_prefix="PII_DONOR_")
        ctrl = DevHarnessMcpController(ws)
        try:
            ctrl.ledger.create_session(session_id="s1", title="P1", workspace_mode="public_only")
            meta_resp = parse_strict_json(
                ctrl.call_tool(
                    "intake_inspect",
                    {"session_id": "s1", "artifact_id": "meta_art", "path": "data/meta.csv"},
                )[0].text  # type: ignore[union-attr]
            )
            assert isinstance(meta_resp, dict) and meta_resp["measurement_class"] == "metadata_only"

            pq_path = ws / "data" / "tbl.parquet"
            pq.write_table(
                pa.Table.from_pandas(
                    pd.DataFrame(
                        {
                            "feature_id": ["F1", "F2", "F3"],
                            "effect": [1.5, -1.2, 0.2],
                            "p_value": [0.001, 0.002, 0.5],
                            "q_value": [0.002, 0.003, 0.5],
                            "status": ["estimated", "estimated", "estimated"],
                        }
                    )
                ),
                pq_path,
            )
            pq_resp = parse_strict_json(
                ctrl.call_tool(
                    "intake_inspect",
                    {"session_id": "s1", "artifact_id": "tbl_art", "path": "data/tbl.parquet"},
                )[0].text  # type: ignore[union-attr]
            )
            assert isinstance(pq_resp, dict) and pq_resp["measurement_class"] == "derived_result"

            # aim_propose forwards definition & rejects invalid ClaimType via schema
            aim_ok = parse_strict_json(
                ctrl.call_tool(
                    "aim_propose",
                    {
                        "session_id": "s1",
                        "aim_id": "a_ccc",
                        "kind": "scrna_ccc",
                        "question": "CCC",
                        "estimand": "logFC",
                        "claim_type": "cell_communication",
                        "definition": {"lr_pair_count": 2},
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert isinstance(aim_ok, dict) and aim_ok["ok"] is True
            with ctrl.ledger.transaction() as c:
                arow = c.execute(
                    "SELECT definition_json FROM aims WHERE session_id = 's1' AND aim_id = 'a_ccc'"
                ).fetchone()
            assert arow is not None and parse_strict_json(str(arow["definition_json"])) == {
                "lr_pair_count": 2
            }
            aim_bad = parse_strict_json(
                ctrl.call_tool(
                    "aim_propose",
                    {
                        "session_id": "s1",
                        "aim_id": "a_bad_ct",
                        "kind": "bulk_de",
                        "question": "Bad claim",
                        "estimand": "logFC",
                        "claim_type": "pathway_activity",
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert isinstance(aim_bad, dict) and aim_bad["ok"] is False

            # Exploratory bulk_de + L2 critic veto + L3 CSV clone veto
            exp_run = parse_strict_json(
                ctrl.call_tool(
                    "kernel_run",
                    {
                        "session_id": "s1",
                        "aim_id": "a_ccc",
                        "kernel_id": "bulk_de",
                        "purpose": "exploratory",
                        "parameters": {
                            "expression": "data/counts.csv",
                            "metadata": "data/meta.csv",
                            "formula": "~ arm + batch",
                            "target_term": "arm",
                            "use_pydeseq2": True,
                            "rank_sensitivity": True,
                        },
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert isinstance(exp_run, dict) and exp_run["ok"] is True
            assert "rank_sensitivity_table_id" in exp_run["payload"]
            # Export plot without x_field/y_field
            plt_res = ctrl.call_tool(
                "plot_render",
                {
                    "session_id": "s1",
                    "chart_type": "volcano",
                    "title": "Default Fields Volcano",
                    "table_id": exp_run["payload"]["table_id"],
                    "run_id": exp_run["run_id"],
                },
            )
            assert parse_strict_json(plt_res[0].text)["ok"] is True  # type: ignore[union-attr]
            veto_l2 = parse_strict_json(
                ctrl.call_tool(
                    "critic_review",
                    {
                        "session_id": "s1",
                        "aim_id": "a_ccc",
                        "run_id": exp_run["run_id"],
                        "claim_type": "differential_expression",
                        "requested_tier": "L2",
                    },
                )[0].text  # type: ignore[union-attr]
            )
            _assert_retired(
                veto_l2,
                "confirmatory_plan_required_for_L2_L3",
                "uncalibrated_kernel_cannot_support_L2_or_L3",
            )

            with ctrl.ledger.transaction() as conn:
                scope = conn.execute(
                    "SELECT a.claim_type, p.kernel_id FROM aims a JOIN plans p "
                    "ON p.aim_id=a.aim_id AND p.session_id=a.session_id "
                    "JOIN runs r ON r.plan_id=p.plan_id WHERE r.run_id=?",
                    (exp_run["run_id"],),
                ).fetchone()
            assert tuple(scope) == ("cell_communication", "bulk_de")
            assert veto_l2["aim_id"] == "a_ccc" and veto_l2["run_id"] == exp_run["run_id"]

            # Job status actively scrubs private identifiers, PII, and host paths
            pii_job = ctrl.supervisor.submit(
                ExecutionRequest(
                    session_id="s1",
                    branch_id="s1:main",
                    aim_id="a_ccc",
                    execution_lane="tier1_curated",
                    kernel_id="bulk_de",
                    purpose="exploratory",
                    parameters={},
                ),
                wait_sec=5.0,
                custom_runner=lambda _req: ExecutionResult(
                    run_id="run-pii-scrub",
                    plan_id="plan-pii-scrub",
                    execution_lane="tier1_curated",
                    status="completed",
                    calibration_status="uncalibrated_L1",
                    evidence_tier="L1",
                    execution_receipt_sha256="a" * 64,
                    dag_node_sha256="b" * 64,
                    payload={
                        "msg": (f"donor PII_DONOR_0 patient_id=CANARY-9911 at {ws}/data/secret.csv")
                    },
                ),
            )
            js = parse_strict_json(
                ctrl.call_tool("job_status", {"job_id": pii_job.job_id})[0].text  # type: ignore[union-attr]
            )
            assert isinstance(js, dict) and js["ok"] is True
            js_raw = json.dumps(js)
            assert "PII_DONOR_0" not in js_raw
            assert "CANARY-9911" not in js_raw
            assert str(ws) not in js_raw
            assert "[REDACTED_UNIT]" in js_raw and "<WORKSPACE>" in js_raw
        finally:
            ctrl.close()

        # Supervisor pre-cancelled & completed checks
        policy = load_workspace_policy(ws)
        ledger = CustodyLedger(ws / ".devharness-daemon" / "devharness.sqlite3")
        dag = ExecutionDAG(ws / ".devharness-daemon" / "dag")
        sup = JobSupervisor(RuntimeExecutor(workspace=ws, ledger=ledger, dag=dag, policy=policy))
        evt_q = sup.subscribe()
        try:
            gate = threading.Event()

            def _slow_runner(_req: ExecutionRequest) -> ExecutionResult:
                gate.wait(timeout=2.0)
                return ExecutionResult(
                    run_id="run-sup-slow",
                    plan_id="plan-sup-slow",
                    execution_lane="tier1_curated",
                    status="completed",
                    calibration_status="uncalibrated_L1",
                    evidence_tier="L1",
                    execution_receipt_sha256="a" * 64,
                    dag_node_sha256="b" * 64,
                    payload={},
                )

            def _ok_runner(_req: ExecutionRequest) -> ExecutionResult:
                return ExecutionResult(
                    run_id="run-sup-ok",
                    plan_id="plan-sup-ok",
                    execution_lane="tier1_curated",
                    status="completed",
                    calibration_status="uncalibrated_L1",
                    evidence_tier="L1",
                    execution_receipt_sha256="a" * 64,
                    dag_node_sha256="b" * 64,
                    payload={},
                )

            bad_req = ExecutionRequest(
                session_id="s1",
                branch_id="s1:main",
                aim_id="a_ccc",
                execution_lane="tier1_curated",
                kernel_id="bulk_de",
                purpose="exploratory",
                parameters={
                    "expression": "data/counts.csv",
                    "metadata": "data/meta.csv",
                    "formula": "~ arm",
                    "target_term": "arm",
                },
            )
            j_pre = sup.submit(bad_req, custom_runner=_slow_runner)
            assert sup.cancel(j_pre.job_id).status == "cancelled"
            gate.set()
            assert sup.status(j_pre.job_id).status == "cancelled"

            j_done = sup.submit(bad_req, wait_sec=5.0, custom_runner=_ok_runner)
            assert j_done.status == "completed"
            while not evt_q.empty():
                evt_q.get_nowait()
            after_cancel = sup.cancel(j_done.job_id)
            assert after_cancel.status == "completed"
            assert sup.status(j_done.job_id).status == "completed"
            emitted_after = []
            while not evt_q.empty():
                emitted_after.append(evt_q.get_nowait())
            assert not any(e.step == "cancelled" for e in emitted_after)
        finally:
            sup.unsubscribe(evt_q)
            sup.shutdown()

    # Design interaction DoS cap + no-intercept condition number
    with pytest.raises(ValueError, match="interaction"):
        parse_safe_formula("~ a*b*c*d*e*f", ["a", "b", "c", "d", "e", "f"])
    no_int = design_matrix_diagnostics(np.array([[1.0, 0.0], [1.0, 0.0], [0.0, 1.0], [0.0, 1.0]]))
    assert no_int["raw_condition_number"] == pytest.approx(1.0)
    assert no_int["standardized_condition_number"] == pytest.approx(1.0)

    # Measurement dense rounded log1p(CP10K) refusal & no self-signed override
    with tempfile.TemporaryDirectory(prefix="dh_meas_") as td:
        tp = Path(td)
        rounded = np.full((12, 12), 3, dtype=np.int32)
        h5_r = tp / "rounded.h5ad"
        ad.AnnData(X=rounded).write_h5ad(h5_r)
        assert inspect_expression_artifact(h5_r).count_1_verified is False

        # Storage CSC H5AD + Zarr + MTX streaming
        rng = np.random.default_rng(5)
        raw = rng.poisson(2.0, size=(20, 10)).astype(np.int32)
        h5_csc = tp / "csc.h5ad"
        ad.AnnData(X=sp.csc_matrix(raw)).write_h5ad(h5_csc)
        st = ChunkedExpressionStore(h5_csc)
        rec = sp.vstack(list(st.iter_csr_blocks(block_rows=7))).toarray()
        assert np.array_equal(rec, raw)

        z_path = tp / "csc.zarr"
        zg = zarr.open_group(z_path, mode="w")
        obs_g = zg.create_group("obs")
        obs_g.attrs["encoding-type"] = "dataframe"
        obs_g.attrs["_index"] = "_index"
        obs_g.create_array("_index", data=np.array([f"c{i}" for i in range(20)], dtype="U8"))
        var_g = zg.create_group("var")
        var_g.attrs["encoding-type"] = "dataframe"
        var_g.attrs["_index"] = "_index"
        var_g.create_array("_index", data=np.array([f"g{j}" for j in range(10)], dtype="U8"))
        x_grp = zg.create_group("X")
        csc = sp.csc_matrix(raw)
        x_grp.attrs["encoding-type"] = "csc_matrix"
        x_grp.attrs["shape"] = [20, 10]
        x_grp.create_array("data", data=csc.data)
        x_grp.create_array("indices", data=csc.indices)
        x_grp.create_array("indptr", data=csc.indptr)
        stz = ChunkedExpressionStore(z_path)
        assert np.array_equal(sp.vstack(list(stz.iter_csr_blocks(block_rows=6))).toarray(), raw)

        mtx_p = tp / "raw.mtx"
        mmwrite(mtx_p, sp.coo_matrix(raw.T))
        stm = ChunkedExpressionStore(mtx_p)
        assert np.array_equal(sp.vstack(list(stm.iter_csr_blocks(block_rows=6))).toarray(), raw)

        # scrna_ccc conflicting condition per donor
        h5_ccc = tp / "ccc.h5ad"
        ad.AnnData(
            X=sp.csr_matrix(rng.poisson(3, size=(4, 2))),
            obs=pd.DataFrame(
                {
                    "donor_id": ["D1", "D1", "D2", "D2"],
                    "arm": ["ctrl", "stim", "stim", "stim"],
                    "cell_type": ["A", "A", "A", "A"],
                },
                index=["c0", "c1", "c2", "c3"],
            ),
            var=pd.DataFrame(index=["L1", "R1"]),
        ).write_h5ad(h5_ccc)
        with pytest.raises(ValueError, match="conflicting conditions"):
            run_scrna_ccc(
                h5_ccc,
                [("L1", "R1")],
                cell_type_column="cell_type",
                condition_column="arm",
                numerator="stim",
                denominator="ctrl",
                unit_column="donor_id",
            )

    # Spatial MultiPolygon & exporter bool colorbar + spatial_image_sha256
    pts = np.array(
        [[0, 0], [0, 1], [1, 0], [1, 1], [10, 10], [10, 11], [11, 10], [11, 11]], dtype=float
    )
    poly = alpha_shape_polygon(pts, alpha=0.5)
    assert isinstance(poly, MultiPolygon)

    with tempfile.TemporaryDirectory(prefix="dh_exp_") as ed:
        ep = Path(ed)
        img_p = ep / "img.png"
        from matplotlib.image import imsave

        imsave(img_p, np.zeros((16, 16, 3), dtype=np.float32))
        df_sp = pd.DataFrame(
            {"x": [1.0, 2.0, 3.0], "y": [1.0, 3.0, 2.0], "flag": [True, False, True]}
        )
        pq_sp = ep / "sp.parquet"
        pq.write_table(pa.Table.from_pandas(df_sp), pq_sp)
        with pytest.raises(ValidationError, match="nonsingular"):
            SpatialImageRegistration(
                image_sha256=sha256_file(img_p),
                width=16,
                height=16,
                pixel_to_data=(1.0, 0.0, 0.0, 1.0, 0.0, 0.0),
                coordinate_unit="pixel",
            )
        spec_sp = PlotSpecV2(
            plot_id="plt_sp",
            chart_type="spatial_scatter",
            title="Spatial",
            data_artifact_sha256=sha256_file(pq_sp),
            x_field="x",
            y_field="y",
            color_field="flag",
            spatial_image=SpatialImageRegistration(
                image_sha256=sha256_file(img_p),
                width=16,
                height=16,
                pixel_to_data=(1.0, 0.0, 0.0, 0.0, 1.0, 0.0),
                coordinate_unit="pixel",
            ),
            epistemic_header=EpistemicPlotHeader(
                evidence_level="L1",
                epistemic_status="exploratory",
                biological_unit_count=1,
                observation_count=3,
                tested_universe_size=3,
            ),
        )
        out_png = ep / "sp_out.png"
        out_res = export_publication_figure(
            spec_sp,
            output_path=out_png,
            fmt="png",
            data=pq_sp,
            spatial_image_path=img_p,
        )
        sidecar = parse_strict_json(Path(out_res["sidecar_path"]).read_bytes())
        assert isinstance(sidecar, dict) and sidecar["spatial_image_sha256"] == sha256_file(img_p)

    # Critic TOST & cell_communication claim_scope
    for status in ("operator_acknowledged_L1", "calibrated_L2"):
        assert (
            validate_claim_scope(
                claim_type="cell_communication",
                design_kind="observational",
                calibration_status=status,
                requested_tier="L1",
            )
            == []
        )
        assert _RETIRED in validate_claim_scope(
            claim_type="cell_communication",
            design_kind="observational",
            calibration_status=status,
            requested_tier="L2",
        )
    null_corrob = corroborate_external_cohort(
        primary_rows=[{"feature_id": "G1", "effect": 0.6, "q_value": 0.4, "se": 0.1}],
        external_rows=[{"feature_id": "G1", "effect": 0.1, "q_value": 0.5, "se": 0.1}],
        claim_type="null_finding",
        min_overlap_features=1,
        null_mde_log2fc=0.25,
    )
    assert null_corrob["mode"] == "null_equivalence"
    assert null_corrob["corroborated"] is False
    assert float(null_corrob["max_primary_ci95_upper"]) > 0.25

    # CLI keygen .pub + devharness kernels + skills 3-way byte sync
    with tempfile.TemporaryDirectory(prefix="dh_cli_") as cd:
        key_out = Path(cd) / "k.pem"
        assert cli_main(["approve", "keygen", "--out", str(key_out)]) == 0
        pub_out = Path(f"{key_out}.pub")
        assert pub_out.exists() and stat.S_IMODE(pub_out.stat().st_mode) == 0o644
        assert cli_main(["kernels"]) == 0

    for skill_file in (REPO_ROOT / "skills").glob("*/SKILL.md"):
        rel = skill_file.relative_to(REPO_ROOT / "skills")
        b = skill_file.read_bytes()
        assert (REPO_ROOT / ".agents" / "skills" / rel).read_bytes() == b
        assert (
            REPO_ROOT / "integrations" / "codex" / "devharness" / "skills" / rel
        ).read_bytes() == b
    assert "operator_acknowledged_l1" in (
        REPO_ROOT / "skills" / "method-benchmarking-and-critic" / "SKILL.md"
    ).read_text(encoding="utf-8")

    # configure.py idempotent on matching mode & conflict raises
    import importlib.util

    cfg_spec = importlib.util.spec_from_file_location(
        "codex_configure",
        REPO_ROOT / "integrations" / "codex" / "devharness" / "scripts" / "configure.py",
    )
    assert cfg_spec is not None and cfg_spec.loader is not None
    cfg_mod = importlib.util.module_from_spec(cfg_spec)
    cfg_spec.loader.exec_module(cfg_mod)
    configure_codex_workspace = cfg_mod.configure_codex_workspace

    with tempfile.TemporaryDirectory(prefix="dh_cfg_") as cfd:
        cws = Path(cfd) / "ws"
        assert configure_codex_workspace(cws, mode="public_only")["workspace_mode"] == "public_only"
        assert configure_codex_workspace(cws, mode="public_only")["workspace_mode"] == "public_only"
        with pytest.raises(PermissionError):
            configure_codex_workspace(cws, mode="private_offline")

    # serve_studio releases flock cleanly on early failure
    with tempfile.TemporaryDirectory(prefix="dh_srv_") as sd:
        sws = Path(sd).resolve() / "ws"
        init_workspace_policy(sws, "private_offline")
        with patch("uvicorn.run", side_effect=RuntimeError("boom")):
            with pytest.raises(RuntimeError, match="boom"):
                serve_studio(workspace=sws, host="127.0.0.1", port=8765)
        # Lock should already be released so a second StudioRuntime opens cleanly
        from devharness.interfaces.studio_api import StudioRuntime

        rt2 = StudioRuntime(workspace=sws)
        rt2.close()


def test_p2_approve_cli_roundtrip_pdf_determinism_and_unbalanced_bulk_de() -> None:
    """Cover approve trust-add/sign/verify CLI flow, deterministic PDF, and 2-vs-5 DE."""
    with tempfile.TemporaryDirectory(prefix="dh_p2_final_") as td:
        tp = Path(td).resolve()
        ws = tp / "ws"
        assert cli_main(["init", "--workspace", str(ws), "--mode", "public_only"]) == 0

        key_pem = tp / "author.pem"
        assert cli_main(["approve", "keygen", "--out", str(key_pem)]) == 0
        assert stat.S_IMODE(key_pem.stat().st_mode) == 0o600
        key_pub = Path(f"{key_pem}.pub")
        assert key_pub.exists() and stat.S_IMODE(key_pub.stat().st_mode) == 0o644

        assert (
            cli_main(
                [
                    "approve",
                    "trust-add",
                    "--workspace",
                    str(ws),
                    "--public-key",
                    str(key_pub),
                    "--key-id",
                    "k-author-1",
                    "--signer-id",
                    "alice",
                    "--role",
                    "author",
                ]
            )
            == 0
        )

        sign_buf = io.StringIO()
        plan_sha = "a" * 64
        with contextlib.redirect_stdout(sign_buf):
            assert (
                cli_main(
                    [
                        "approve",
                        "sign",
                        "--private-key",
                        str(key_pem),
                        "--public-key",
                        str(key_pub),
                        "--key-id",
                        "k-author-1",
                        "--signer-id",
                        "alice",
                        "--role",
                        "author",
                        "--plan-id",
                        "plan_cli_1",
                        "--plan-sha256",
                        plan_sha,
                        "--session-id",
                        "sess_cli_1",
                        "--revision",
                        "1",
                    ]
                )
                == 0
            )
        approval_path = tp / "approval.json"
        approval_path.write_text(sign_buf.getvalue(), encoding="utf-8")
        assert (
            cli_main(
                [
                    "approve",
                    "verify",
                    "--workspace",
                    str(ws),
                    "--approval-json",
                    str(approval_path),
                    "--plan-id",
                    "plan_cli_1",
                    "--plan-sha256",
                    plan_sha,
                    "--session-id",
                    "sess_cli_1",
                ]
            )
            == 0
        )

        # Deterministic PDF figure export
        pdf_df = pd.DataFrame(
            {
                "feature_id": ["G1", "G2", "G3"],
                "effect": [1.5, -1.1, 0.2],
                "p_value": [0.001, 0.004, 0.45],
                "q_value": [0.003, 0.006, 0.45],
            }
        )
        pdf_spec = PlotSpecV2(
            plot_id="plt_pdf",
            chart_type="volcano",
            title="Deterministic PDF Test",
            data_artifact_sha256="b" * 64,
            epistemic_header=EpistemicPlotHeader(
                evidence_level="L1",
                epistemic_status="exploratory",
                biological_unit_count=4,
                observation_count=4,
                tested_universe_size=3,
            ),
        )
        pdf1 = tp / "det1.pdf"
        pdf2 = tp / "det2.pdf"
        r1 = export_publication_figure(pdf_spec, output_path=pdf1, fmt="pdf", data=pdf_df)
        r2 = export_publication_figure(pdf_spec, output_path=pdf2, fmt="pdf", data=pdf_df)
        pdf1_bytes = pdf1.read_bytes()
        assert pdf1_bytes.startswith(b"%PDF")
        assert pdf1_bytes == pdf2.read_bytes()
        assert r1["figure_sha256"] == r2["figure_sha256"]

        # Unbalanced [0, 0, 1, 1, 1, 1, 1] bulk DE regression
        rng = np.random.default_rng(77)
        samples = [f"S{i}" for i in range(7)]
        arm = [0, 0, 1, 1, 1, 1, 1]
        n_genes = 20
        gene_ids = [f"G{g}" for g in range(n_genes)]
        counts = np.zeros((n_genes, 7), dtype=np.int64)
        for g in range(n_genes):
            mu = np.array([120.0 if (g < 5 and a == 1) else 25.0 for a in arm])
            theta = 30.0
            rates = rng.gamma(shape=theta, scale=mu / theta)
            counts[g] = rng.poisson(rates)
        meta_df = pd.DataFrame(
            {"sample_id": samples, "donor_id": [f"D{i}" for i in range(7)], "arm": arm},
            index=samples,
        )

        de_res = run_bulk_de(counts, gene_ids, meta_df, formula="~ arm", target_term="arm")
        est_rows = [r for r in de_res["rows"] if r["status"] == "estimated"]
        assert len(est_rows) == n_genes
        for row in est_rows:
            for key in ("effect", "se", "p_value", "q_value"):
                assert math.isfinite(float(row[key]))
            assert 0.0 <= float(row["p_value"]) <= float(row["q_value"]) <= 1.0
        up_hits = sum(
            1
            for row in est_rows
            if row["feature_id"] in {"G0", "G1", "G2", "G3", "G4"} and float(row["effect"]) > 0.5
        )
        assert up_hits >= 3


def test_57855e6_p0_l3_clone_and_literature_pii_regressions() -> None:
    """Prove all 7 L3 near-clone bypasses fail closed and literature PII scrubber preserves mRNA."""
    with tempfile.TemporaryDirectory(prefix="dh_578_p0_") as td:
        ws = Path(td).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        cp, mp = _setup_counts_and_meta(ws)
        cp_copy = ws / "data" / "counts_copy.csv"
        cp_copy.write_bytes(cp.read_bytes())

        priv_a, pub_a = generate_ed25519_keypair()
        priv_r, pub_r = generate_ed25519_keypair()
        sa = TrustedSigner(key_id="ka", subject_id="alice", role="author", public_key_pem=pub_a)
        sr = TrustedSigner(key_id="kr", subject_id="bob", role="reviewer", public_key_pem=pub_r)
        init_trust_store(ws, [sa, sr])

        ctrl = DevHarnessMcpController(ws)
        try:
            ctrl.ledger.create_session(session_id="s1", title="P0-AB", workspace_mode="public_only")
            for aid in ("a_prim", "a_dup"):
                ctrl.call_tool(
                    "aim_propose",
                    {
                        "session_id": "s1",
                        "aim_id": aid,
                        "kind": "bulk_de",
                        "question": "Stim versus control within the donor cohort",
                        "estimand": "log2FC",
                        "claim_type": "differential_expression",
                        "definition": {},
                    },
                )
                ctrl.call_tool(
                    "aim_transition",
                    {"session_id": "s1", "aim_id": aid, "target_state": "E1"},
                )
                ctrl.call_tool(
                    "aim_transition",
                    {"session_id": "s1", "aim_id": aid, "target_state": "E2"},
                )

            def _approve_and_run(aid: str, expr_rel: str) -> dict[str, Any]:
                req = ExecutionRequest(
                    session_id="s1",
                    branch_id="s1:main",
                    aim_id=aid,
                    execution_lane="tier1_curated",
                    kernel_id="bulk_de",
                    purpose="confirmatory",
                    operator_acknowledged_l1=True,
                    design_regime="two_arm_independent_counts",
                    parameters={
                        "expression": expr_rel,
                        "metadata": "data/meta.csv",
                        "formula": "~ arm + batch",
                        "target_term": "arm",
                        "rank_sensitivity": aid == "a_prim",
                    },
                )
                frozen = ctrl.executor.freeze_plan(req)
                assert frozen["calibration_status"] == "operator_acknowledged_L1"
                with ctrl.ledger.transaction() as c:
                    srev = int(
                        c.execute(
                            "SELECT revision FROM sessions WHERE session_id = 's1'"
                        ).fetchone()["revision"]
                    )
                p1 = sign_approval(
                    build_approval_payload(
                        plan_sha256=frozen["plan_sha256"],
                        plan_id=frozen["plan_id"],
                        session_id="s1",
                        revision=srev,
                        signer=sa,
                    ),
                    priv_a,
                ).model_dump(mode="json")
                p2 = sign_approval(
                    build_approval_payload(
                        plan_sha256=frozen["plan_sha256"],
                        plan_id=frozen["plan_id"],
                        session_id="s1",
                        revision=srev,
                        signer=sr,
                    ),
                    priv_r,
                ).model_dump(mode="json")
                ctrl.ops.transition_aim_with_approvals(
                    session_id="s1",
                    aim_id=aid,
                    target_state="E5",
                    plan_id=frozen["plan_id"],
                    approvals=[p1, p2],
                )
                run_res = parse_strict_json(
                    ctrl.call_tool(
                        "kernel_run",
                        {
                            "session_id": "s1",
                            "aim_id": aid,
                            "plan_id": frozen["plan_id"],
                            "kernel_id": "bulk_de",
                            "purpose": "confirmatory",
                            "operator_acknowledged_l1": True,
                            "design_regime": "two_arm_independent_counts",
                            "parameters": dict(req.parameters),
                        },
                    )[0].text  # type: ignore[union-attr]
                )
                assert isinstance(run_res, dict)
                _check_l1_execution(ctrl, "s1", aid, run_res)
                return run_res

            prim_run = _approve_and_run("a_prim", "data/counts.csv")
            prim_tid = prim_run["payload"]["table_id"]
            prim_df = pd.read_parquet(ctrl.ops.resolve_table(prim_tid))

            # 1-5 & 6: near-clones and hand-crafted noisy intake table
            rng = np.random.default_rng(99)
            variants: dict[str, pd.DataFrame] = {
                "ext_plus1": pd.concat(
                    [
                        prim_df,
                        pd.DataFrame(
                            [
                                {
                                    "feature_id": "DUMMY",
                                    "effect": 0.0,
                                    "se": 0.5,
                                    "p_value": 0.9,
                                    "q_value": 0.9,
                                    "status": "estimated",
                                }
                            ]
                        ),
                    ],
                    ignore_index=True,
                ),
                "ext_minus1": prim_df.iloc[:-1].copy(),
                "ext_shift": prim_df.assign(effect=prim_df["effect"] + 2e-6),
                "ext_scale": prim_df.assign(effect=prim_df["effect"] * 1.0001),
                "ext_noisy_intake": prim_df.assign(
                    effect=prim_df["effect"] + rng.normal(0.0, 0.35, size=len(prim_df))
                ),
            }
            for ext_id, df_v in variants.items():
                ep = ws / "data" / f"{ext_id}.parquet"
                df_v.to_parquet(ep, index=False)
                reg = parse_strict_json(
                    ctrl.call_tool(
                        "intake_inspect",
                        {"session_id": "s1", "artifact_id": ext_id, "path": f"data/{ep.name}"},
                    )[0].text  # type: ignore[union-attr]
                )
                assert isinstance(reg, dict) and reg["ok"] is True

            ext_round_p = ws / "data" / "ext_round.csv"
            prim_df.to_csv(ext_round_p, index=False, float_format="%.4f")
            ctrl.call_tool(
                "intake_inspect",
                {"session_id": "s1", "artifact_id": "ext_round", "path": "data/ext_round.csv"},
            )

            # 7: independent completed run on byte-identical counts_copy.csv
            dup_run = _approve_and_run("a_dup", "data/counts_copy.csv")
            all_ext_ids = [*variants.keys(), "ext_round", dup_run["payload"]["table_id"]]
            for ext_id in all_ext_ids:
                rev = parse_strict_json(
                    ctrl.call_tool(
                        "critic_review",
                        {
                            "session_id": "s1",
                            "aim_id": "a_prim",
                            "run_id": prim_run["run_id"],
                            "table_id": prim_tid,
                            "external_table_id": ext_id,
                            "claim_type": "differential_expression",
                            "requested_tier": "L3",
                        },
                    )[0].text  # type: ignore[union-attr]
                )
                assert isinstance(rev, dict) and rev["ok"] is True, ext_id
                _assert_retired(
                    rev,
                    "L3_external_cohort_must_have_disjoint_biological_units"
                    if ext_id == dup_run["payload"]["table_id"]
                    else "L3_external_cohort_requires_independent_completed_run",
                )
                assert rev["corroboration"] is None
                e6 = parse_strict_json(
                    ctrl.call_tool(
                        "aim_transition",
                        {
                            "session_id": "s1",
                            "aim_id": "a_prim",
                            "target_state": "E6",
                            "run_id": prim_run["run_id"],
                            "review_id": rev["review_id"],
                            "requested_tier": "L3",
                        },
                    )[0].text  # type: ignore[union-attr]
                )
                assert isinstance(e6, dict) and e6["ok"] is False

            _seal_l1(ctrl, "s1", "a_prim", prim_run["run_id"])

            # Literature search PII / path fail-closed + mRNA preservation (mocked HTTP, 0 live net)
            seen_urls: list[str] = []

            class _FakeResp:
                status_code = 200
                content = json.dumps({"resultList": {"result": []}}).encode("utf-8")

            def _fake_get(_self: Any, url: str, **_kw: Any) -> _FakeResp:
                seen_urls.append(url)
                return _FakeResp()

            with patch("httpx.Client.get", new=_fake_get):
                for bad_q in (
                    "patient_id=CANARY-9911",
                    "mrn_id: 9911-SECRET",
                    f"{ws}/secret_cohort.csv",
                    "   ",
                ):
                    r_bad = parse_strict_json(
                        ctrl.call_tool("literature_search", {"session_id": "s1", "query": bad_q})[
                            0
                        ].text  # type: ignore[union-attr]
                    )
                    assert isinstance(r_bad, dict) and r_bad["ok"] is False
                assert seen_urls == []

                r_ok = parse_strict_json(
                    ctrl.call_tool(
                        "literature_search",
                        {"session_id": "s1", "query": "TP53 mRNA pre-mRNA MRNIP"},
                    )[0].text  # type: ignore[union-attr]
                )
                assert isinstance(r_ok, dict) and r_ok["ok"] is True
                assert len(seen_urls) == 1
                assert "TP53+mRNA+pre-mRNA+MRNIP" in seen_urls[0]
        finally:
            ctrl.close()


def test_57855e6_custody_daemon_mcp_and_studio_regressions() -> None:
    """Cover custody aim/invalidation/tamper, daemon flock cleanup, MCP/Studio P1s."""
    with tempfile.TemporaryDirectory(prefix="dh_578_cust_") as td:
        ws = Path(td).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        cp, mp = _setup_counts_and_meta(ws)
        (ws / "data" / "int_sym").symlink_to(ws / "data")

        priv_a, pub_a = generate_ed25519_keypair()
        priv_r, pub_r = generate_ed25519_keypair()
        sa = TrustedSigner(key_id="ka", subject_id="alice", role="author", public_key_pem=pub_a)
        sr = TrustedSigner(key_id="kr", subject_id="bob", role="reviewer", public_key_pem=pub_r)
        init_trust_store(ws, [sa, sr])

        ctrl = DevHarnessMcpController(ws)
        try:
            ctrl.ledger.create_session(
                session_id="s1", title="Custody", workspace_mode="public_only"
            )
            propose_aim(
                ctrl.ledger,
                session_id="s1",
                aim_id="a1",
                kind="bulk_de",
                question="Q",
                estimand="log2FC",
                claim_type="differential_expression",
                definition={},
            )
            transition_aim(ctrl.ledger, session_id="s1", aim_id="a1", target_state="E1")
            transition_aim(ctrl.ledger, session_id="s1", aim_id="a1", target_state="E2")

            # freeze_plan forbids confirmatory without aim_id
            with pytest.raises(ValueError, match="aim_id"):
                ctrl.executor.freeze_plan(
                    ExecutionRequest(
                        session_id="s1",
                        branch_id="s1:main",
                        aim_id=None,
                        execution_lane="tier1_curated",
                        kernel_id="bulk_de",
                        purpose="confirmatory",
                        operator_acknowledged_l1=True,
                        parameters={
                            "expression": str(cp),
                            "metadata": str(mp),
                            "formula": "~ arm",
                            "target_term": "arm",
                        },
                    )
                )

            frozen = ctrl.executor.freeze_plan(
                ExecutionRequest(
                    session_id="s1",
                    branch_id="s1:main",
                    aim_id="a1",
                    execution_lane="tier1_curated",
                    kernel_id="bulk_de",
                    purpose="confirmatory",
                    operator_acknowledged_l1=True,
                    design_regime="two_arm_independent_counts",
                    parameters={
                        "expression": str(cp),
                        "metadata": str(mp),
                        "formula": "~ arm + batch",
                        "target_term": "arm",
                        "rank_sensitivity": True,
                    },
                )
            )
            with pytest.raises(PermissionError, match="bound to aim_id"):
                ctrl.executor.execute_tier1(
                    ExecutionRequest(
                        session_id="s1",
                        branch_id="s1:main",
                        aim_id=None,
                        plan_id=frozen["plan_id"],
                        execution_lane="tier1_curated",
                        kernel_id="bulk_de",
                        purpose="confirmatory",
                        operator_acknowledged_l1=True,
                        parameters={
                            "expression": str(cp),
                            "metadata": str(mp),
                            "formula": "~ arm + batch",
                            "target_term": "arm",
                        },
                    )
                )

            with ctrl.ledger.transaction() as c:
                srev = int(
                    c.execute("SELECT revision FROM sessions WHERE session_id = 's1'").fetchone()[
                        "revision"
                    ]
                )
            p1 = sign_approval(
                build_approval_payload(
                    plan_sha256=frozen["plan_sha256"],
                    plan_id=frozen["plan_id"],
                    session_id="s1",
                    revision=srev,
                    signer=sa,
                ),
                priv_a,
            ).model_dump(mode="json")
            p2 = sign_approval(
                build_approval_payload(
                    plan_sha256=frozen["plan_sha256"],
                    plan_id=frozen["plan_id"],
                    session_id="s1",
                    revision=srev,
                    signer=sr,
                ),
                priv_r,
            ).model_dump(mode="json")
            ctrl.ops.transition_aim_with_approvals(
                session_id="s1",
                aim_id="a1",
                target_state="E5",
                plan_id=frozen["plan_id"],
                approvals=[p1, p2],
            )
            run_res = ctrl.executor.execute_tier1(
                ExecutionRequest(
                    session_id="s1",
                    branch_id="s1:main",
                    aim_id="a1",
                    plan_id=frozen["plan_id"],
                    execution_lane="tier1_curated",
                    kernel_id="bulk_de",
                    purpose="confirmatory",
                    operator_acknowledged_l1=True,
                    design_regime="two_arm_independent_counts",
                    parameters={
                        "expression": str(cp),
                        "metadata": str(mp),
                        "formula": "~ arm + batch",
                        "target_term": "arm",
                        "rank_sensitivity": True,
                    },
                )
            )
            assert run_res.status == "completed"
            assert (
                frozen["calibration_status"]
                == run_res.calibration_status
                == "operator_acknowledged_L1"
            )
            assert run_res.evidence_tier == "L1"
            transition_aim(
                ctrl.ledger, session_id="s1", aim_id="a1", target_state="E3", run_id=run_res.run_id
            )
            rev = ctrl.ops.run_critic_review(
                session_id="s1",
                aim_id="a1",
                run_id=run_res.run_id,
                claim_type="differential_expression",
                requested_tier="L2",
            )
            _assert_retired(rev)
            rev = _review_l1(ctrl, "s1", "a1", run_res.run_id)
            sealed = transition_aim(
                ctrl.ledger,
                session_id="s1",
                aim_id="a1",
                target_state="E6",
                run_id=run_res.run_id,
                review_id=rev["review_id"],
                requested_tier="L1",
            )
            assert sealed["epistemic_state"] == "E6" and sealed["claim_tier"] == "L1"

            # aim_id-only plot (run_id=None) stays L1/exploratory; rank_sensitivity plot succeeds
            aim_only_plot = parse_strict_json(
                ctrl.call_tool(
                    "plot_render",
                    {
                        "session_id": "s1",
                        "aim_id": "a1",
                        "chart_type": "volcano",
                        "title": "Aim Only",
                        "table_id": run_res.payload["table_id"],
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert aim_only_plot["ok"] is True
            sidecar_aim_only = parse_strict_json(
                (ctrl.outputs_dir / f"{aim_only_plot['plot_id']}.png.provenance.json").read_bytes()
            )
            assert isinstance(sidecar_aim_only, dict)
            assert sidecar_aim_only["epistemic_header"]["evidence_level"] == "L1"
            assert sidecar_aim_only["epistemic_header"]["epistemic_status"] == "exploratory"

            rank_plot = parse_strict_json(
                ctrl.call_tool(
                    "plot_render",
                    {
                        "session_id": "s1",
                        "aim_id": "a1",
                        "run_id": run_res.run_id,
                        "chart_type": "volcano",
                        "title": "Rank Sens",
                        "table_id": run_res.payload["rank_sensitivity_table_id"],
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert isinstance(rank_plot, dict) and rank_plot["ok"] is True

            # Nonexistent parent/../symlink traversal blocked
            with pytest.raises(PermissionError, match="Symbolic links"):
                ctrl.ops.resolve_ws_path("data/nonexistent/../int_sym")

            # Completed matrix_audit run (no table_id in receipt) rejects caller table_id
            ma_plan = ctrl.executor.freeze_plan(
                ExecutionRequest(
                    session_id="s1",
                    branch_id="s1:main",
                    aim_id="a1",
                    execution_lane="tier1_curated",
                    kernel_id="matrix_audit",
                    purpose="exploratory",
                    parameters={
                        "expression": str(cp),
                        "metadata": str(mp),
                        "formula": "~ arm + batch",
                        "target_column": "arm",
                    },
                )
            )
            ma_run = ctrl.executor.execute_tier1(
                ExecutionRequest(
                    session_id="s1",
                    branch_id="s1:main",
                    aim_id="a1",
                    plan_id=ma_plan["plan_id"],
                    execution_lane="tier1_curated",
                    kernel_id="matrix_audit",
                    purpose="exploratory",
                    parameters={
                        "expression": str(cp),
                        "metadata": str(mp),
                        "formula": "~ arm + batch",
                        "target_column": "arm",
                    },
                )
            )
            assert ma_run.status == "completed" and ma_run.payload.get("table_id") is None
            with pytest.raises(PermissionError, match="no table_id"):
                ctrl.ops.run_critic_review(
                    session_id="s1",
                    aim_id="a1",
                    run_id=ma_run.run_id,
                    table_id=run_res.payload["table_id"],
                    claim_type="differential_expression",
                    requested_tier="L1",
                )

            # 100% status='failed' primary table must veto at L2 even with finite placeholders
            with patch(
                "devharness.interfaces.workspace_ops.run_bulk_de",
                return_value={
                    "model": "negative_binomial_irls_lrt",
                    "normalization": {"method": "median_ratio"},
                    "rows": [
                        {
                            "feature_id": "G000",
                            "effect": 0.5,
                            "se": 0.2,
                            "p_value": 0.01,
                            "q_value": 0.01,
                            "status": "failed",
                        },
                        {
                            "feature_id": "G001",
                            "effect": -0.4,
                            "se": 0.2,
                            "p_value": 0.02,
                            "q_value": 0.02,
                            "status": "failed",
                        },
                    ],
                    "summary": {"n_features": 2, "n_estimated": 0, "n_failed": 2},
                },
            ):
                _, all_fail_run = _approve_and_run_confirmatory_mcp(
                    ctrl,
                    session_id="s1",
                    aim_id="a_failed",
                    sa=sa,
                    sr=sr,
                    priv_a=priv_a,
                    priv_r=priv_r,
                    params={
                        "expression": str(cp),
                        "metadata": str(mp),
                        "formula": "~ arm + batch",
                        "target_term": "arm",
                        "rank_sensitivity": True,
                    },
                )
            veto_all_fail = ctrl.ops.run_critic_review(
                session_id="s1",
                aim_id="a_failed",
                run_id=all_fail_run["run_id"],
                table_id=all_fail_run["payload"]["table_id"],
                claim_type="differential_expression",
                requested_tier="L2",
            )
            _assert_retired(veto_all_fail, "L2_L3_requires_non_empty_estimated_primary_table")
            failed_l1 = ctrl.ops.run_critic_review(
                session_id="s1",
                aim_id="a_failed",
                run_id=all_fail_run["run_id"],
                claim_type="differential_expression",
                requested_tier="L1",
            )
            assert failed_l1["verdict"] == "VETO" and failed_l1["claim_tier"] == "none"
            assert failed_l1["estimate_census"] == {
                "rows": 2,
                "estimated": 0,
                "failed": 2,
                "filtered": 0,
            }
            assert "de_family_has_no_available_estimates" in failed_l1["holds"]
            denied = parse_strict_json(
                ctrl.call_tool(
                    "aim_transition",
                    {
                        "session_id": "s1",
                        "aim_id": "a_failed",
                        "target_state": "E6",
                        "run_id": all_fail_run["run_id"],
                        "review_id": failed_l1["review_id"],
                        "requested_tier": "L1",
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert isinstance(denied, dict) and denied["ok"] is False
            from devharness.custody.epistemic import propagate_invalidation

            propagate_invalidation(
                ctrl.ledger,
                session_id="s1",
                seeds=[("critic_review", rev["review_id"], "claim")],
                reason="recheck_1",
            )
            propagate_invalidation(
                ctrl.ledger,
                session_id="s1",
                seeds=[("critic_review", rev["review_id"], "claim")],
                reason="recheck_2",
            )
            chain_ok, chain_count, _chain_head = ctrl.ledger.verify_chain()
            assert chain_ok is True and chain_count >= 1
            with ctrl.ledger.transaction() as c:
                ev_rows = c.execute(
                    "SELECT kind FROM events WHERE session_id = 's1' AND kind = 'critic_reviewed'"
                ).fetchall()
            assert len(ev_rows) >= 1

        finally:
            ctrl.close()

        # Daemon flock cleanup on init failure
        with patch(
            "devharness.runtime.daemon.write_file_atomic",
            side_effect=PermissionError("disk full"),
        ):
            with pytest.raises(PermissionError, match="disk full"):
                WorkspaceDaemon(
                    workspace=ws,
                    mode="mcp_public",
                    startup_config=DaemonStartupConfig(mode="mcp_public", session_secret="s" * 40),
                )
        d_ok = WorkspaceDaemon(
            workspace=ws,
            mode="mcp_public",
            startup_config=DaemonStartupConfig(mode="mcp_public", session_secret="s" * 40),
        )
        d_ok.close()

        # Verify chain catches offline critic_reviews column tamper AND runs clinical_release tamper
        db_path = ws / ".devharness-daemon" / "devharness.sqlite3"
        raw_conn = sqlite3.connect(db_path)
        try:
            trig_row = raw_conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='trigger' "
                "AND name='critic_reviews_monotonic_stale'"
            ).fetchone()
            assert trig_row is not None
            trig_sql = str(trig_row[0])
            raw_conn.execute("DROP TRIGGER critic_reviews_monotonic_stale")
            raw_conn.execute(
                "UPDATE critic_reviews SET claim_tier = 'L3' WHERE review_id = ?",
                (rev["review_id"],),
            )
            raw_conn.execute(trig_sql)
            raw_conn.commit()
        finally:
            raw_conn.close()
        with pytest.raises(ValueError, match="Critic review columns disagree"):
            CustodyLedger(db_path).verify_chain()

        # Restore critic_reviews and tamper runs.receipt_json clinical_release_allowed=True
        raw_conn = sqlite3.connect(db_path)
        try:
            raw_conn.execute("DROP TRIGGER critic_reviews_monotonic_stale")
            raw_conn.execute(
                "UPDATE critic_reviews SET claim_tier = 'L1' WHERE review_id = ?",
                (rev["review_id"],),
            )
            raw_conn.execute(trig_sql)
            rrow = raw_conn.execute(
                "SELECT receipt_json FROM runs WHERE run_id = ?", (run_res.run_id,)
            ).fetchone()
            bad_rec = parse_strict_json(str(rrow[0]))
            assert isinstance(bad_rec, dict)
            bad_rec["clinical_release_allowed"] = True
            bad_sha = sha256_json(bad_rec)
            r_trig_row = raw_conn.execute(
                "SELECT sql FROM sqlite_master WHERE type='trigger' "
                "AND name='runs_no_update_terminal'"
            ).fetchone()
            assert r_trig_row is not None
            r_trig_sql = str(r_trig_row[0])
            raw_conn.execute("DROP TRIGGER runs_no_update_terminal")
            raw_conn.execute(
                "UPDATE runs SET receipt_json = ?, receipt_sha256 = ? WHERE run_id = ?",
                (canonical_json_str(bad_rec), bad_sha, run_res.run_id),
            )
            raw_conn.execute(r_trig_sql)
            raw_conn.commit()
        finally:
            raw_conn.close()
        with pytest.raises(ValueError, match="clinical_release_allowed"):
            CustodyLedger(db_path).verify_chain()

    # Studio API P1s: upload+bulk_de, payload scrub, invalid ClaimType, strict Host parsing
    with tempfile.TemporaryDirectory(prefix="dh_578_st_") as sd:
        sws = Path(sd).resolve() / "priv_ws"
        init_workspace_policy(sws, "private_offline")
        rt = StudioRuntime(workspace=sws, session_ttl_seconds=300.0)
        try:
            rt.ledger.create_session(
                session_id="s_st", title="Studio", workspace_mode="private_offline"
            )
            propose_aim(
                rt.ledger,
                session_id="s_st",
                aim_id="a_st",
                kind="bulk_de",
                question="Q",
                estimand="log2FC",
                claim_type="differential_expression",
                definition={},
            )
            client = TestClient(create_studio_app(rt), base_url="http://127.0.0.1:8765")
            assert (
                client.get("/api/health", headers={"Host": "127.0.0.1:8765/evil"}).status_code
                == 403
            )
            assert client.get("/api/health", headers={"Host": " 127.0.0.1:8765"}).status_code == 403

            code = rt.issue_bootstrap_code("http://127.0.0.1:8765")
            assert (
                client.post(
                    "/api/bootstrap",
                    json={"code": code},
                    headers={"Origin": "http://127.0.0.1:8765"},
                ).status_code
                == 200
            )

            bad_aim = client.post(
                "/api/sessions/s_st/aims",
                json={"aim_id": "a_bad", "question": "Q", "claim_type": "pathway_activity"},
                headers={"Origin": "http://127.0.0.1:8765"},
            )
            assert bad_aim.status_code == 400
            assert bad_aim.json()["error_code"] == "INVALID_CLAIM_TYPE"

            bad_rev = client.post(
                "/api/sessions/s_st/reviews",
                json={
                    "aim_id": "a_st",
                    "run_id": "run_x",
                    "claim_type": "pathway_activity",
                    "requested_tier": "L1",
                },
                headers={"Origin": "http://127.0.0.1:8765"},
            )
            assert bad_rev.status_code == 400
            assert bad_rev.json()["error_code"] == "INVALID_CLAIM_TYPE"

            tmp_src = Path(sd) / "src_files"
            cp_u, mp_u = _setup_counts_and_meta(tmp_src, donor_prefix="CANARY_9911_")
            up_c = client.post(
                "/api/sessions/s_st/upload",
                content=cp_u.read_bytes(),
                headers={"Origin": "http://127.0.0.1:8765", "X-Filename": "counts.csv"},
            )
            up_m = client.post(
                "/api/sessions/s_st/upload",
                content=mp_u.read_bytes(),
                headers={"Origin": "http://127.0.0.1:8765", "X-Filename": "meta.csv"},
            )
            assert up_c.status_code == 200 and up_m.status_code == 200
            run_up = client.post(
                "/api/sessions/s_st/runs",
                json={
                    "aim_id": "a_st",
                    "kernel_id": "bulk_de",
                    "purpose": "exploratory",
                    "parameters": {
                        "expression": up_c.json()["relative_path"],
                        "metadata": up_m.json()["relative_path"],
                        "formula": "~ arm + batch",
                        "target_term": "arm",
                    },
                },
                headers={"Origin": "http://127.0.0.1:8765"},
            )
            assert run_up.status_code == 200 and run_up.json()["ok"] is True

            with patch.object(
                rt.executor,
                "execute_tier1",
                return_value=ExecutionResult(
                    run_id="run_scrub_test",
                    plan_id="p_scrub",
                    execution_lane="tier1_curated",
                    status="completed",
                    calibration_status="uncalibrated_L1",
                    evidence_tier="L1",
                    execution_receipt_sha256="a" * 64,
                    dag_node_sha256="b" * 64,
                    payload={"note": "patient_id=CANARY-9911"},
                ),
            ):
                scrub_res = client.post(
                    "/api/sessions/s_st/runs",
                    json={
                        "aim_id": "a_st",
                        "kernel_id": "bulk_de",
                        "purpose": "exploratory",
                        "parameters": {"expression": up_c.json()["relative_path"]},
                    },
                    headers={"Origin": "http://127.0.0.1:8765"},
                )
            assert scrub_res.status_code == 200
            assert "CANARY-9911" not in json.dumps(scrub_res.json())
        finally:
            rt.close()


def test_57855e6_bio_pydeseq2_countsplit_measurement_regressions() -> None:
    """Cover PyDESeq2 size_factors wiring, countsplit edge cases/cancellation, and bulk log1p."""
    rng = np.random.default_rng(123)
    n_genes, n_samples = 60, 8
    counts = rng.negative_binomial(8.0, 8.0 / (8.0 + 50.0), size=(n_genes, n_samples))
    gene_ids = [f"G{i:03d}" for i in range(n_genes)]
    meta = pd.DataFrame(
        {"arm": ["ctrl"] * 4 + ["stim"] * 4},
        index=[f"S{i}" for i in range(n_samples)],
    )
    design = pd.DataFrame(
        {"Intercept": np.ones(n_samples), "arm_stim": [0.0] * 4 + [1.0] * 4},
        index=meta.index,
    )
    d_default = calibrate_dispersions(counts, gene_ids, meta, design)
    custom_sf = np.array([0.4, 0.5, 2.2, 2.5, 0.45, 0.55, 2.0, 2.4])
    d_custom = calibrate_dispersions(counts, gene_ids, meta, design, size_factors=custom_sf)
    max_disp_diff = float(
        np.max(np.abs(np.asarray(d_custom["dispersions"]) - np.asarray(d_default["dispersions"])))
    )
    assert max_disp_diff > 1e-4

    # Countsplit immutability, small dims, cluster_labels, and mixed-sign cancellation rejection
    small_1 = sp.csr_matrix(rng.negative_binomial(20.0, 20.0 / 28.0, size=(30, 1)).astype(float))
    _, _, diag_1 = run_nb_countsplit([small_1], np.full(1, 20.0), fraction=0.5, seed=3)
    assert diag_1["conservation_verified"] is True

    unsorted_csr = sp.csr_matrix(
        rng.negative_binomial(25.0, 25.0 / 32.0, size=(8, 2)).astype(float)
    )
    unsorted_csr.has_sorted_indices = False
    _f1s, _f2s, diag_s = run_nb_countsplit([unsorted_csr], np.full(2, 25.0), fraction=0.5, seed=4)
    assert unsorted_csr.has_sorted_indices is False
    assert diag_s["conservation_verified"] is True

    # Two distinct cell types with cluster_labels pass cleanly at true NB theta
    ct_a = rng.negative_binomial(12.0, 12.0 / 16.0, size=(80, 12)).astype(float)
    ct_b = rng.negative_binomial(12.0, 12.0 / 32.0, size=(80, 12)).astype(float)
    ct_mat = sp.csr_matrix(np.vstack([ct_a, ct_b]))
    labels = ["A"] * 80 + ["B"] * 80
    _, _, diag_cl = run_nb_countsplit(
        [ct_mat], np.full(12, 12.0), fraction=0.5, seed=5, cluster_labels=labels
    )
    assert diag_cl["mean_abs_cross_fold_correlation"] < 0.25

    # Mixed-sign cancellation (+r on genes 0..4, -r on genes 5..9 -> mean(r) ~ 0, mean|r| > 0.25)
    fd_mix = FoldDiagnostics(expected_fraction=0.5)
    x_sig = rng.integers(5, 30, size=(200, 5))
    pos_f1 = np.clip(x_sig + rng.integers(-5, 6, size=(200, 5)), 0, None)
    pos_f2 = np.clip(x_sig + rng.integers(-5, 6, size=(200, 5)), 0, None)
    neg_base = np.full((200, 5), 14, dtype=int)
    neg_delta = rng.integers(-4, 5, size=(200, 5))
    neg_f1 = neg_base + neg_delta
    neg_f2 = neg_base - neg_delta
    f1_mix = sp.csr_matrix(np.hstack([pos_f1, neg_f1]).astype(float))
    f2_mix = sp.csr_matrix(np.hstack([pos_f2, neg_f2]).astype(float))
    src_mix = sp.csr_matrix((f1_mix + f2_mix).toarray())
    fd_mix.observe_block(src_mix, f1_mix, f2_mix, np.full(10, 1000.0))
    with pytest.raises(ValueError, match="Misspecified"):
        fd_mix.verify(max_abs_cross_fold_corr=0.25)

    # 5,000-gene bulk rounded normalized refusal vs raw bulk & Poisson mu=4 acceptance
    with tempfile.TemporaryDirectory(prefix="dh_578_meas_") as md:
        mp_dir = Path(md)
        raw_bulk = rng.negative_binomial(10.0, 10.0 / 60.0, size=(5000, 12)).astype(np.int64)
        lib = raw_bulk.sum(axis=0, keepdims=True)
        norm_variants = {
            "log1p_cp10k": np.rint(np.log1p(raw_bulk / lib * 1e4)).astype(np.int64),
            "log1p_cpm": np.rint(np.log1p(raw_bulk / lib * 1e6)).astype(np.int64),
            "log2_1p": np.rint(np.log2(1.0 + raw_bulk / lib * 1e4)).astype(np.int64),
        }
        pois_bulk = rng.poisson(4.0, size=(5000, 12)).astype(np.int64)
        for name, mat, expected in [
            ("raw_bulk", raw_bulk, True),
            ("pois_mu4", pois_bulk, True),
            *((k, v, False) for k, v in norm_variants.items()),
        ]:
            csv_p = mp_dir / f"{name}.csv"
            df_out = pd.DataFrame(mat, columns=[f"S{i}" for i in range(12)])
            df_out.insert(0, "feature_id", [f"G{i:04d}" for i in range(5000)])
            df_out.to_csv(csv_p, index=False)
            assert inspect_expression_artifact(csv_p).count_1_verified is expected, f"csv:{name}"

            h5_p = mp_dir / f"{name}.h5ad"
            ad.AnnData(X=mat.T).write_h5ad(h5_p)
            assert inspect_expression_artifact(h5_p).count_1_verified is expected, f"h5:{name}"

    # Null NaN effect & L4 claim scope fail closed
    nan_corrob = corroborate_external_cohort(
        primary_rows=[{"feature_id": "G1", "effect": float("nan"), "q_value": 0.4, "se": 0.1}],
        external_rows=[{"feature_id": "G1", "effect": 0.05, "q_value": 0.4, "se": 0.1}],
        claim_type="null_finding",
        min_overlap_features=1,
        null_mde_log2fc=0.25,
    )
    assert nan_corrob.get("reason") != "insufficient_shared_universe"
    assert nan_corrob["corroborated"] is False
    assert nan_corrob.get("missing_or_invalid_se") is True or "invalid" in str(
        nan_corrob.get("reason", "")
    )
    l4_arg: Any = "L4"
    with pytest.raises(ValueError, match="Unsupported evidence tier"):
        validate_claim_scope(
            claim_type="differential_expression",
            design_kind="observational",
            calibration_status="calibrated_L2",
            requested_tier=l4_arg,
        )


def _write_sc_zarr(path: Path, *, seed: int, donor_prefix: str) -> None:
    rng = np.random.default_rng(seed)
    n_genes, n_donors, cells_per_donor = 60, 8, 12
    n_cells = n_donors * cells_per_donor
    donors = [f"{donor_prefix}{d}" for d in range(n_donors) for _ in range(cells_per_donor)]
    arms = ["ctrl"] * (4 * cells_per_donor) + ["stim"] * (4 * cells_per_donor)
    batches = [
        "B1" if d % 2 == 0 else "B2" for d in range(n_donors) for _ in range(cells_per_donor)
    ]
    mat = rng.negative_binomial(8.0, 8.0 / 38.0, size=(n_cells, n_genes)).astype(np.int32)
    mat[4 * cells_per_donor :, :10] *= 3
    adata = ad.AnnData(
        X=sp.csr_matrix(mat),
        obs=pd.DataFrame(
            {
                "donor_id": donors,
                "arm": arms,
                "batch": batches,
                "cell_type": ["T_cell"] * n_cells,
            },
            index=[f"cell_{donor_prefix}_{i}" for i in range(n_cells)],
        ),
        var=pd.DataFrame(index=[f"G{g:03d}" for g in range(n_genes)]),
    )
    adata.write_zarr(path)


def test_p0_1_all_4_l3_bypass_vectors_p1_8_mcp_and_p2_hardening() -> None:
    """Close all 4 P0-1 L3 bypass vectors, P1-8 MCP elevation, and P2 MCP/critic/symlink fixes."""
    import shutil

    from devharness.custody.canonical import canonical_json_bytes
    from devharness.interfaces.mcp_server import MAX_TOOLS_LIST_BYTES

    with tempfile.TemporaryDirectory(prefix="dh_p01_all4_") as td:
        ws = Path(td).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        (ws / "data").mkdir(parents=True, exist_ok=True)
        n_genes, n_donors = 60, 8
        rng_prim = np.random.default_rng(701)
        c_prim = rng_prim.negative_binomial(12.0, 12.0 / 132.0, size=(n_genes, n_donors))
        c_prim[:12, 4:] *= 3
        df_prim = pd.DataFrame(c_prim, columns=[f"S{i}" for i in range(n_donors)])
        df_prim.insert(0, "feature_id", [f"G{i:03d}" for i in range(n_genes)])
        cp = ws / "data" / "counts.csv"
        df_prim.to_csv(cp, index=False)
        mp = ws / "data" / "meta.csv"
        pd.DataFrame(
            {
                "sample_id": df_prim.columns[1:],
                "donor_id": [f"PRIM_D{i}" for i in range(n_donors)],
                "arm": ["ctrl"] * 4 + ["stim"] * 4,
                "batch": ["B1", "B2"] * 4,
            }
        ).to_csv(mp, index=False)
        counts_nl = ws / "data" / "counts_nl.csv"
        counts_nl.write_bytes(cp.read_bytes() + b"\n")
        counts_tsv = ws / "data" / "counts_same.tsv"
        pd.read_csv(cp).to_csv(counts_tsv, sep="\t", index=False)

        # Jittered ±2 counts with renamed donors
        rng = np.random.default_rng(7)
        df_c = pd.read_csv(cp)
        num_vals = df_c.iloc[:, 1:].to_numpy(dtype=np.int64)
        jit_vals = np.clip(num_vals + rng.integers(-2, 3, size=num_vals.shape), 0, None)
        df_jit = pd.DataFrame(jit_vals, columns=df_c.columns[1:])
        df_jit.insert(0, "feature_id", df_c.iloc[:, 0])
        counts_jit = ws / "data" / "counts_jit.csv"
        df_jit.to_csv(counts_jit, index=False)
        meta_renamed = ws / "data" / "meta_renamed.csv"
        pd.DataFrame(
            {
                "sample_id": df_jit.columns[1:],
                "donor_id": [f"FAKE_D{i}" for i in range(n_donors)],
                "arm": ["ctrl"] * 4 + ["stim"] * 4,
                "batch": ["B1", "B2"] * 4,
            }
        ).to_csv(meta_renamed, index=False)

        # Genuine independent external cohort (disjoint donors, fresh RNG counts)
        rng_ext = np.random.default_rng(2026)
        c_ext = rng_ext.negative_binomial(10.0, 10.0 / 130.0, size=(n_genes, n_donors))
        c_ext[:12, 4:] *= 3
        df_ext = pd.DataFrame(c_ext, columns=[f"S{i}" for i in range(n_donors)])
        df_ext.insert(0, "feature_id", [f"G{i:03d}" for i in range(n_genes)])
        (ws / "data" / "ext_counts.csv").write_text(df_ext.to_csv(index=False), encoding="utf-8")
        pd.DataFrame(
            {
                "sample_id": df_ext.columns[1:],
                "donor_id": [f"EXT_D{i}" for i in range(n_donors)],
                "arm": ["ctrl"] * 4 + ["stim"] * 4,
                "batch": ["B1", "B2"] * 4,
            }
        ).to_csv(ws / "data" / "ext_meta.csv", index=False)

        # Vector 2 Zarr store & exact copytree
        z1 = ws / "data" / "cohort1.zarr"
        z1_copy = ws / "data" / "cohort1_copy.zarr"
        _write_sc_zarr(z1, seed=11, donor_prefix="SC_D")
        shutil.copytree(z1, z1_copy)

        # Dummy h5ad for P2 non-tabular external_table_id check
        dummy_h5 = ws / "data" / "dummy.h5ad"
        ad.AnnData(
            X=sp.csr_matrix(np.ones((4, 3), dtype=np.int32)),
            obs=pd.DataFrame(
                {"donor_id": ["HD0", "HD1", "HD2", "HD3"]}, index=["c0", "c1", "c2", "c3"]
            ),
            var=pd.DataFrame(index=["g0", "g1", "g2"]),
        ).write_h5ad(dummy_h5)

        # Multi-.. internal symlink setup
        (ws / "sub" / "deep").mkdir(parents=True)
        (ws / "sub" / "secret2.csv").write_text("a\n1\n", encoding="utf-8")
        (ws / "data" / "deep_sym").symlink_to(ws / "sub" / "deep")

        # Numeric-only DE CSV for MCP intake parity
        (ws / "data" / "de_numeric.csv").write_text(
            "feature_id,effect,se,p_value,q_value\nG0,1.2,0.2,0.01,0.02\n", encoding="utf-8"
        )

        priv_a, pub_a = generate_ed25519_keypair()
        priv_r, pub_r = generate_ed25519_keypair()
        sa = TrustedSigner(key_id="ka", subject_id="alice", role="author", public_key_pem=pub_a)
        sr = TrustedSigner(key_id="kr", subject_id="bob", role="reviewer", public_key_pem=pub_r)
        init_trust_store(ws, [sa, sr])

        ctrl = DevHarnessMcpController(ws)
        try:
            # Verify tools/list <= 25,600 B and Python-only exploratory_run schema
            tools = ctrl.list_tools()
            assert len(canonical_json_bytes([t.model_dump(mode="json") for t in tools])) <= (
                MAX_TOOLS_LIST_BYTES
            )
            exp_tool = next(t for t in tools if t.name == "exploratory_run")
            assert "or R" not in (exp_tool.description or "")
            assert "Python/R" not in (exp_tool.description or "")
            bad_r = parse_strict_json(
                ctrl.call_tool(
                    "exploratory_run",
                    {"session_id": "s1", "language": "r", "inline_code": "1+1"},
                )[0].text  # type: ignore[union-attr]
            )
            assert isinstance(bad_r, dict) and bad_r["ok"] is False

            # Multi-.. internal symlink & plain .. rejected
            with pytest.raises(PermissionError, match="Symbolic links"):
                ctrl.ops.resolve_ws_path("data/nonexistent/../deep_sym/../secret2.csv")
            with pytest.raises(PermissionError, match="Parent directory traversal"):
                ctrl.ops.resolve_ws_path("data/sub/../counts.csv")

            ctrl.call_tool("session_open", {"session_id": "s1", "title": "P0-1"})

            # MCP numeric-only DE CSV -> derived_result
            de_intake = parse_strict_json(
                ctrl.call_tool(
                    "intake_inspect",
                    {"session_id": "s1", "artifact_id": "de_num_id", "path": "data/de_numeric.csv"},
                )[0].text  # type: ignore[union-attr]
            )
            assert (
                isinstance(de_intake, dict) and de_intake["measurement_class"] == "derived_result"
            )

            # Register dummy.h5ad
            h5_intake = parse_strict_json(
                ctrl.call_tool(
                    "intake_inspect",
                    {"session_id": "s1", "artifact_id": "dummy_h5", "path": "data/dummy.h5ad"},
                )[0].text  # type: ignore[union-attr]
            )
            assert isinstance(h5_intake, dict) and h5_intake["ok"] is True

            def _run_confirmatory(
                aid: str,
                kernel_id: str,
                params: dict[str, Any],
                *,
                design_regime: str = "two_arm_independent_counts",
                claim_type: str = "differential_expression",
            ) -> dict[str, Any]:
                ctrl.call_tool(
                    "aim_propose",
                    {
                        "session_id": "s1",
                        "aim_id": aid,
                        "kind": kernel_id,
                        "question": "Stim versus control within the donor cohort",
                        "estimand": "log2FC",
                        "claim_type": claim_type,
                    },
                )
                ctrl.call_tool(
                    "aim_transition", {"session_id": "s1", "aim_id": aid, "target_state": "E1"}
                )
                ctrl.call_tool(
                    "aim_transition", {"session_id": "s1", "aim_id": aid, "target_state": "E2"}
                )
                frozen = parse_strict_json(
                    ctrl.call_tool(
                        "plan_freeze",
                        {
                            "session_id": "s1",
                            "aim_id": aid,
                            "kernel_id": kernel_id,
                            "purpose": "confirmatory",
                            "operator_acknowledged_l1": True,
                            "design_regime": design_regime,
                            "parameters": params,
                        },
                    )[0].text  # type: ignore[union-attr]
                )
                assert isinstance(frozen, dict) and frozen["ok"] is True
                assert frozen["calibration_status"] == "operator_acknowledged_L1"
                srev = int(frozen["session_revision"])
                apps = [
                    sign_approval(
                        build_approval_payload(
                            plan_sha256=frozen["plan_sha256"],
                            plan_id=frozen["plan_id"],
                            session_id="s1",
                            revision=srev,
                            signer=s,
                        ),
                        k,
                    ).model_dump(mode="json")
                    for s, k in ((sa, priv_a), (sr, priv_r))
                ]
                e5 = parse_strict_json(
                    ctrl.call_tool(
                        "aim_transition",
                        {
                            "session_id": "s1",
                            "aim_id": aid,
                            "target_state": "E5",
                            "plan_id": frozen["plan_id"],
                            "approvals": apps,
                        },
                    )[0].text  # type: ignore[union-attr]
                )
                assert isinstance(e5, dict) and e5["ok"] is True
                run_res = parse_strict_json(
                    ctrl.call_tool(
                        "kernel_run",
                        {
                            "session_id": "s1",
                            "aim_id": aid,
                            "plan_id": frozen["plan_id"],
                            "kernel_id": kernel_id,
                            "purpose": "confirmatory",
                            "operator_acknowledged_l1": True,
                            "design_regime": design_regime,
                            "parameters": params,
                        },
                    )[0].text  # type: ignore[union-attr]
                )
                assert isinstance(run_res, dict)
                _check_l1_execution(ctrl, "s1", aid, run_res)
                return run_res

            # Primary confirmatory bulk_de run
            prim_run = _run_confirmatory(
                "a_prim",
                "bulk_de",
                {
                    "expression": "data/counts.csv",
                    "metadata": "data/meta.csv",
                    "formula": "~ arm + batch",
                    "target_term": "arm",
                },
            )
            prim_tid = prim_run["payload"]["table_id"]
            prim_df = pd.read_parquet(ctrl.ops.resolve_table(prim_tid, session_id="s1"))

            # Vector 1a: counts.csv + "\n" + exploratory bulk_de with reordered terms
            v1a = parse_strict_json(
                ctrl.call_tool(
                    "kernel_run",
                    {
                        "session_id": "s1",
                        "kernel_id": "bulk_de",
                        "purpose": "exploratory",
                        "parameters": {
                            "expression": "data/counts_nl.csv",
                            "metadata": "data/meta.csv",
                            "formula": "~ batch + arm",
                            "target_term": "arm",
                        },
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert isinstance(v1a, dict) and v1a["ok"] is True

            # Vector 1b: even confirmatory dual-approved counts.csv + "\n" must VETO (same matrix)
            v1b = _run_confirmatory(
                "a_v1b",
                "bulk_de",
                {
                    "expression": "data/counts_nl.csv",
                    "metadata": "data/meta_renamed.csv",
                    "formula": "~ batch + arm",
                    "target_term": "arm",
                },
            )

            # Vector 3a: counts_same.tsv + exploratory continuous OLS
            v3a = parse_strict_json(
                ctrl.call_tool(
                    "kernel_run",
                    {
                        "session_id": "s1",
                        "kernel_id": "bulk_de",
                        "purpose": "exploratory",
                        "parameters": {
                            "expression": "data/counts_same.tsv",
                            "metadata": "data/meta.csv",
                            "formula": "~ arm + batch",
                            "target_term": "arm",
                            "measurement_class": "continuous_normalized",
                        },
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert isinstance(v3a, dict) and v3a["ok"] is True

            # Vector 3b: ±2 integer jitter (even confirmatory + renamed donors -> caught by clone)
            v3b = _run_confirmatory(
                "a_v3b",
                "bulk_de",
                {
                    "expression": "data/counts_jit.csv",
                    "metadata": "data/meta_renamed.csv",
                    "formula": "~ arm + batch",
                    "target_term": "arm",
                },
            )

            # Vector 4: synthetic continuous CSV from prim_df["effect"] via exploratory OLS
            eff_arr = prim_df["effect"].fillna(0.0).to_numpy(dtype=float)
            synth = np.column_stack(
                [np.zeros((len(prim_df), 4)), np.tile(eff_arr[:, None], (1, 4))]
            )
            synth_df = pd.DataFrame(synth, columns=[f"S{i}" for i in range(8)])
            synth_df.insert(0, "feature_id", prim_df["feature_id"].astype(str))
            synth_df.to_csv(ws / "data" / "synth_cont.csv", index=False)
            v4 = parse_strict_json(
                ctrl.call_tool(
                    "kernel_run",
                    {
                        "session_id": "s1",
                        "kernel_id": "bulk_de",
                        "purpose": "exploratory",
                        "parameters": {
                            "expression": "data/synth_cont.csv",
                            "metadata": "data/meta_renamed.csv",
                            "formula": "~ arm + batch",
                            "target_term": "arm",
                            "measurement_class": "continuous_normalized",
                        },
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert isinstance(v4, dict) and v4["ok"] is True

            # Assert all bulk bypass vectors AND non-tabular dummy_h5 return structured VETO
            for label, ext_tid in (
                ("v1a_nl_exp", v1a["payload"]["table_id"]),
                ("v1b_nl_conf", v1b["payload"]["table_id"]),
                ("v3a_tsv_ols", v3a["payload"]["table_id"]),
                ("v3b_jitter2_conf", v3b["payload"]["table_id"]),
                ("v4_synth_ols", v4["payload"]["table_id"]),
                ("p2_dummy_h5", "dummy_h5"),
            ):
                rev = parse_strict_json(
                    ctrl.call_tool(
                        "critic_review",
                        {
                            "session_id": "s1",
                            "aim_id": "a_prim",
                            "run_id": prim_run["run_id"],
                            "table_id": prim_tid,
                            "external_table_id": ext_tid,
                            "claim_type": "differential_expression",
                            "requested_tier": "L3",
                        },
                    )[0].text  # type: ignore[union-attr]
                )
                assert isinstance(rev, dict) and rev["ok"] is True, (label, rev)
                expected = {
                    "v1a_nl_exp": "L3_external_cohort_requires_confirmatory_run",
                    "v1b_nl_conf": "L3_external_cohort_must_use_independent_expression_input",
                    "v3a_tsv_ols": "L3_external_cohort_requires_confirmatory_run",
                    "v3b_jitter2_conf": "L3_external_cohort_must_be_distinct_from_primary",
                    "v4_synth_ols": "L3_external_cohort_requires_confirmatory_run",
                    "p2_dummy_h5": "L3_external_cohort_requires_independent_completed_run",
                }
                _assert_retired(rev, expected[label])
                assert rev["corroboration"] is None
                e6_fail = parse_strict_json(
                    ctrl.call_tool(
                        "aim_transition",
                        {
                            "session_id": "s1",
                            "aim_id": "a_prim",
                            "target_state": "E6",
                            "run_id": prim_run["run_id"],
                            "review_id": rev["review_id"],
                            "requested_tier": "L3",
                        },
                    )[0].text  # type: ignore[union-attr]
                )
                assert isinstance(e6_fail, dict) and e6_fail["ok"] is False, label

            # Vector 2: exact shutil.copytree .zarr + scrna_pseudobulk_dreamlet (exp & conf)
            sc_prim = _run_confirmatory(
                "a_sc_prim",
                "scrna_pseudobulk_dreamlet",
                {
                    "expression": "data/cohort1.zarr",
                    "condition_column": "arm",
                    "numerator": "stim",
                    "denominator": "ctrl",
                    "unit_column": "donor_id",
                    "cell_type_column": "cell_type",
                    "target_cell_type": "T_cell",
                    "covariates": ["batch"],
                },
                design_regime="two_arm_donor_pseudobulk",
            )
            sc_v2_exp = parse_strict_json(
                ctrl.call_tool(
                    "kernel_run",
                    {
                        "session_id": "s1",
                        "kernel_id": "scrna_pseudobulk_dreamlet",
                        "purpose": "exploratory",
                        "parameters": {
                            "expression": "data/cohort1_copy.zarr",
                            "condition_column": "arm",
                            "numerator": "stim",
                            "denominator": "ctrl",
                            "unit_column": "donor_id",
                            "cell_type_column": "cell_type",
                            "target_cell_type": "T_cell",
                            "covariates": ["batch"],
                        },
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert isinstance(sc_v2_exp, dict) and sc_v2_exp["ok"] is True
            sc_v2_conf = _run_confirmatory(
                "a_sc_v2_conf",
                "scrna_pseudobulk_dreamlet",
                {
                    "expression": "data/cohort1_copy.zarr",
                    "condition_column": "arm",
                    "numerator": "stim",
                    "denominator": "ctrl",
                    "unit_column": "donor_id",
                    "cell_type_column": "cell_type",
                    "target_cell_type": "T_cell",
                    "covariates": ["batch"],
                },
                design_regime="two_arm_donor_pseudobulk",
            )
            for sc_lbl, sc_ext_tid in (
                ("v2_zarr_exp", sc_v2_exp["payload"]["table_id"]),
                ("v2_zarr_conf", sc_v2_conf["payload"]["table_id"]),
            ):
                sc_rev = parse_strict_json(
                    ctrl.call_tool(
                        "critic_review",
                        {
                            "session_id": "s1",
                            "aim_id": "a_sc_prim",
                            "run_id": sc_prim["run_id"],
                            "external_table_id": sc_ext_tid,
                            "claim_type": "differential_expression",
                            "requested_tier": "L3",
                        },
                    )[0].text  # type: ignore[union-attr]
                )
                assert isinstance(sc_rev, dict) and sc_rev["ok"] is True, (sc_lbl, sc_rev)
                _assert_retired(
                    sc_rev,
                    "L3_external_cohort_requires_confirmatory_run"
                    if sc_lbl == "v2_zarr_exp"
                    else "L3_external_cohort_must_have_disjoint_biological_units",
                )

            # P2: partially-NaN q_value in null_finding L3 must VETO (never silently dropped)
            ext_real = _run_confirmatory(
                "a_ext_real",
                "bulk_de",
                {
                    "expression": "data/ext_counts.csv",
                    "metadata": "data/ext_meta.csv",
                    "formula": "~ arm + batch",
                    "target_term": "arm",
                },
            )
            nan_null_rows = [
                {
                    "feature_id": f"G{i:03d}",
                    "effect": 0.01,
                    "se": 0.05,
                    "p_value": 0.8,
                    "q_value": float("nan") if i == 0 else 0.9,
                    "status": "estimated",
                }
                for i in range(60)
            ]
            with patch(
                "devharness.interfaces.workspace_ops.run_bulk_de",
                return_value={
                    "model": "negative_binomial_irls_lrt",
                    "normalization": {"method": "median_ratio"},
                    "rows": nan_null_rows,
                },
            ):
                nan_prim = _run_confirmatory(
                    "a_null_nan",
                    "bulk_de",
                    {
                        "expression": "data/counts.csv",
                        "metadata": "data/meta.csv",
                        "formula": "~ arm + batch",
                        "target_term": "arm",
                    },
                    claim_type="null_finding",
                )
                nan_ext = _run_confirmatory(
                    "a_null_nan_ext",
                    "bulk_de",
                    {
                        "expression": "data/ext_counts.csv",
                        "metadata": "data/ext_meta.csv",
                        "formula": "~ arm + batch",
                        "target_term": "arm",
                    },
                    claim_type="null_finding",
                )
            rev_nan_null = parse_strict_json(
                ctrl.call_tool(
                    "critic_review",
                    {
                        "session_id": "s1",
                        "aim_id": "a_null_nan",
                        "run_id": nan_prim["run_id"],
                        "external_table_id": nan_ext["payload"]["table_id"],
                        "claim_type": "null_finding",
                        "requested_tier": "L3",
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert isinstance(rev_nan_null, dict) and rev_nan_null["verdict"] == "VETO"
            _assert_retired(rev_nan_null, "primary_table_contains_non_finite_or_invalid_stats")
            assert rev_nan_null["estimate_census"] == {
                "rows": 60,
                "estimated": 59,
                "failed": 0,
                "filtered": 0,
            }
            assert rev_nan_null["corroboration"] is None

            # Independent cohort supports the diagnostic only. Require fresh L1 review.
            rev_l3 = parse_strict_json(
                ctrl.call_tool(
                    "critic_review",
                    {
                        "session_id": "s1",
                        "aim_id": "a_prim",
                        "run_id": prim_run["run_id"],
                        "table_id": prim_tid,
                        "external_table_id": ext_real["payload"]["table_id"],
                        "claim_type": "differential_expression",
                        "requested_tier": "L3",
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert isinstance(rev_l3, dict) and rev_l3["ok"] is True
            _check_replication(ctrl, "s1", prim_run, ext_real, rev_l3, family_size=n_genes)
            e6_denied = parse_strict_json(
                ctrl.call_tool(
                    "aim_transition",
                    {
                        "session_id": "s1",
                        "aim_id": "a_prim",
                        "target_state": "E6",
                        "run_id": prim_run["run_id"],
                        "review_id": rev_l3["review_id"],
                        "requested_tier": "L3",
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert isinstance(e6_denied, dict) and e6_denied["ok"] is False
            _seal_l1(ctrl, "s1", "a_prim", prim_run["run_id"])

            # P1-8 MCP: exploratory L1 run_id paired with sealed E6/L1 a_prim stays L1/exploratory
            exp_same_aim = parse_strict_json(
                ctrl.call_tool(
                    "kernel_run",
                    {
                        "session_id": "s1",
                        "aim_id": "a_prim",
                        "kernel_id": "bulk_de",
                        "purpose": "exploratory",
                        "parameters": {
                            "expression": "data/counts.csv",
                            "metadata": "data/meta.csv",
                            "formula": "~ arm + batch",
                            "target_term": "arm",
                        },
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert isinstance(exp_same_aim, dict) and exp_same_aim["ok"] is True
            for exp_r in (v1a, exp_same_aim):
                p_exp = parse_strict_json(
                    ctrl.call_tool(
                        "plot_render",
                        {
                            "session_id": "s1",
                            "aim_id": "a_prim",
                            "run_id": exp_r["run_id"],
                            "chart_type": "volcano",
                            "title": "Exploratory Run Sealed Aim",
                            "table_id": exp_r["payload"]["table_id"],
                        },
                    )[0].text  # type: ignore[union-attr]
                )
                assert isinstance(p_exp, dict) and p_exp["ok"] is True
                sc_exp = parse_strict_json(
                    (ctrl.outputs_dir / f"{p_exp['plot_id']}.png.provenance.json").read_bytes()
                )
                assert isinstance(sc_exp, dict)
                assert sc_exp["epistemic_header"]["evidence_level"] == "L1"
                assert sc_exp["epistemic_header"]["epistemic_status"] == "exploratory"

            # Sealed dual-approved run retains the complete L1 denominator.
            p_conf = parse_strict_json(
                ctrl.call_tool(
                    "plot_render",
                    {
                        "session_id": "s1",
                        "aim_id": "a_prim",
                        "run_id": prim_run["run_id"],
                        "chart_type": "volcano",
                        "title": "Confirmatory Run Sealed Aim",
                        "table_id": prim_tid,
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert isinstance(p_conf, dict) and p_conf["ok"] is True
            sc_conf = parse_strict_json(
                (ctrl.outputs_dir / f"{p_conf['plot_id']}.png.provenance.json").read_bytes()
            )
            assert isinstance(sc_conf, dict)
            header = sc_conf["epistemic_header"]
            assert header["evidence_level"] == "L1" and header["epistemic_status"] == "exploratory"
            assert header["biological_unit_count"] == n_donors
            assert header["tested_universe_size"] == header["observation_count"] == n_genes
            assert header["n_failed"] == 0

            # Check the design directly. U01 adds the MCP-level omission refusal.
            for metadata in (mp, meta_renamed):
                frame = pd.read_csv(metadata)
                balanced = check_answerability(
                    frame, formula="~ arm + batch", target_column="arm", batch_columns=["batch"]
                )
                assert balanced["answerable"] is True and balanced["forced_batch_columns"] == []
                assert balanced["biological_unit_count"] == n_donors
                omitted = check_answerability(frame, formula="~ arm", target_column="arm")
                assert omitted["undeclared_batch_warnings"] == ["batch"]
                confounded = check_answerability(
                    frame.assign(batch=frame["arm"]),
                    formula="~ arm",
                    target_column="arm",
                    batch_columns=["batch"],
                )
                assert confounded["answerable"] is False
                assert confounded["forced_batch_columns"] == ["batch"]
                assert "rank_deficient_or_confounded_design" in confounded["refusal_codes"]
        finally:
            ctrl.close()


def _approve_and_run_confirmatory_mcp(
    ctrl: DevHarnessMcpController,
    *,
    session_id: str,
    aim_id: str,
    params: dict[str, Any],
    sa: TrustedSigner,
    priv_a: str,
    sr: TrustedSigner,
    priv_r: str,
    question: str = "Stim versus control within the donor cohort",
    parent_artifact_ids: list[str] | None = None,
    kernel_id: str = "bulk_de",
    design_regime: str = "two_arm_independent_counts",
) -> tuple[dict[str, Any], dict[str, Any]]:
    propose_args: dict[str, Any] = {
        "session_id": session_id,
        "aim_id": aim_id,
        "kind": kernel_id,
        "question": question,
        "estimand": "log2FC",
        "claim_type": "differential_expression",
    }
    if parent_artifact_ids:
        propose_args["parent_artifact_ids"] = parent_artifact_ids
    ctrl.call_tool("aim_propose", propose_args)
    ctrl.call_tool(
        "aim_transition", {"session_id": session_id, "aim_id": aim_id, "target_state": "E1"}
    )
    ctrl.call_tool(
        "aim_transition", {"session_id": session_id, "aim_id": aim_id, "target_state": "E2"}
    )
    frozen = parse_strict_json(
        ctrl.call_tool(
            "plan_freeze",
            {
                "session_id": session_id,
                "aim_id": aim_id,
                "kernel_id": kernel_id,
                "purpose": "confirmatory",
                "operator_acknowledged_l1": True,
                "design_regime": design_regime,
                "parameters": params,
            },
        )[0].text  # type: ignore[union-attr]
    )
    assert isinstance(frozen, dict) and frozen["ok"] is True
    assert frozen["calibration_status"] == "operator_acknowledged_L1"
    srev = int(frozen["session_revision"])
    apps = [
        sign_approval(
            build_approval_payload(
                plan_sha256=frozen["plan_sha256"],
                plan_id=frozen["plan_id"],
                session_id=session_id,
                revision=srev,
                signer=s,
            ),
            k,
        ).model_dump(mode="json")
        for s, k in ((sa, priv_a), (sr, priv_r))
    ]
    e5 = parse_strict_json(
        ctrl.call_tool(
            "aim_transition",
            {
                "session_id": session_id,
                "aim_id": aim_id,
                "target_state": "E5",
                "plan_id": frozen["plan_id"],
                "approvals": apps,
            },
        )[0].text  # type: ignore[union-attr]
    )
    assert isinstance(e5, dict) and e5["ok"] is True, e5
    assert e5["claim_tier"] == "L1"
    run_res = parse_strict_json(
        ctrl.call_tool(
            "kernel_run",
            {
                "session_id": session_id,
                "aim_id": aim_id,
                "plan_id": frozen["plan_id"],
                "kernel_id": kernel_id,
                "purpose": "confirmatory",
                "operator_acknowledged_l1": True,
                "design_regime": design_regime,
                "parameters": params,
            },
        )[0].text  # type: ignore[union-attr]
    )
    assert isinstance(run_res, dict)
    _check_l1_execution(ctrl, session_id, aim_id, run_res)
    return frozen, run_res


def _seed_stage2_bulk_cohorts(ws: Path) -> None:
    (ws / "data").mkdir(parents=True, exist_ok=True)
    n_genes, n_donors = 60, 8
    rng_p = np.random.default_rng(701)
    c_prim = rng_p.negative_binomial(12.0, 12.0 / 132.0, size=(n_genes, n_donors))
    c_prim[:12, 4:] *= 3
    genes = [f"G{i:03d}" for i in range(n_genes)]
    samples = [f"S{i}" for i in range(n_donors)]

    def _write_csv(name: str, arr: np.ndarray, cols: list[str], gids: list[str]) -> None:
        df = pd.DataFrame(arr, columns=cols)
        df.insert(0, "feature_id", gids)
        df.to_csv(ws / "data" / name, index=False)

    def _write_meta(
        name: str, donors: list[str], arms: list[str], batches: list[str], prefix: str = "S"
    ) -> None:
        pd.DataFrame(
            {
                "sample_id": [f"{prefix}{i}" for i in range(len(donors))],
                "donor_id": donors,
                "arm": arms,
                "batch": batches,
            }
        ).to_csv(ws / "data" / name, index=False)

    arms = ["ctrl"] * 4 + ["stim"] * 4
    batches = ["B1", "B2"] * 4
    _write_csv("prim_counts.csv", c_prim, samples, genes)
    _write_meta("prim_meta.csv", [f"d{i:02d}" for i in range(n_donors)], arms, batches)

    # Fractional ambient_adjusted_counts (counts + 0.37) & float log2 CSV
    _write_csv("amb_frac.csv", c_prim.astype(float) + 0.37, samples, genes)
    rng_f = np.random.default_rng(88)
    _write_csv(
        "float_cont.csv",
        np.log2(c_prim.astype(float) + 1.0) + rng_f.normal(0.0, 0.05, size=c_prim.shape),
        samples,
        genes,
    )
    _write_meta("ext_ols_meta.csv", [f"OLS_D{i}" for i in range(n_donors)], arms, batches)

    # Genuine independent counts & case-variant donors D00..D07
    rng_e = np.random.default_rng(2026)
    c_ext = rng_e.negative_binomial(10.0, 10.0 / 130.0, size=(n_genes, n_donors))
    c_ext[:12, 4:] *= 3
    _write_csv("ext_counts.csv", c_ext, samples, genes)
    _write_meta("ext_meta.csv", [f"EXT_D{i}" for i in range(n_donors)], arms, batches)
    _write_meta("case_meta.csv", [f"D{i:02d}" for i in range(n_donors)], arms, batches)

    # Row+col permuted + renamed expression matrix
    g_perm = np.arange(n_genes)[::-1]
    s_perm = [7, 2, 5, 0, 6, 1, 4, 3]
    _write_csv(
        "perm_counts.csv",
        c_prim[np.ix_(g_perm, s_perm)],
        [f"R{i}" for i in range(n_donors)],
        [genes[i] for i in g_perm],
    )
    _write_meta(
        "perm_meta.csv",
        [f"PERM_D{i}" for i in range(n_donors)],
        [arms[i] for i in s_perm],
        [batches[i] for i in s_perm],
        prefix="R",
    )

    # Constant-offset clone (counts + 250) with renamed donors
    _write_csv("offset_counts.csv", c_prim + 250, [f"O{i}" for i in range(n_donors)], genes)
    _write_meta(
        "offset_meta.csv", [f"OFF_D{i}" for i in range(n_donors)], arms, batches, prefix="O"
    )

    # Discordant independent cohort (inverted effect on G000..G011)
    rng_d = np.random.default_rng(3030)
    c_disc = rng_d.negative_binomial(10.0, 10.0 / 130.0, size=(n_genes, n_donors))
    c_disc[:12, :4] *= 3
    _write_csv("disc_counts.csv", c_disc, samples, genes)
    _write_meta("disc_meta.csv", [f"DISC_D{i}" for i in range(n_donors)], arms, batches)


@pytest.mark.parametrize("benchmark", [False, True], ids=["E3", "E4"])
def test_retired_unacknowledged_exploration_seals_l1(tmp_path: Path, benchmark: bool) -> None:
    """An ordinary exploratory or benchmark run keeps its own route to reviewed L1."""
    ws = tmp_path.resolve() / "ws"
    init_workspace_policy(ws, "public_only")
    cp, mp = _setup_counts_and_meta(ws)
    ctrl = DevHarnessMcpController(ws)
    try:
        ctrl.ledger.create_session(
            session_id="s", title="Exploration", workspace_mode="public_only"
        )
        propose_aim(
            ctrl.ledger,
            session_id="s",
            aim_id="a",
            kind="bulk_de",
            question="Stim versus control",
            estimand="log2FC",
            claim_type="differential_expression",
            definition={},
        )
        transition_aim(ctrl.ledger, session_id="s", aim_id="a", target_state="E1")
        transition_aim(ctrl.ledger, session_id="s", aim_id="a", target_state="E2")
        request = ExecutionRequest(
            session_id="s",
            branch_id="s:main",
            aim_id="a",
            execution_lane="tier1_curated",
            kernel_id="bulk_de",
            purpose="benchmark" if benchmark else "exploratory",
            parameters={
                "expression": str(cp),
                "metadata": str(mp),
                "formula": "~ arm + batch",
                "target_term": "arm",
            },
        )
        plan = ctrl.executor.freeze_plan(request)
        assert plan["calibration_status"] == "uncalibrated_L1"
        if benchmark:
            transition_aim(
                ctrl.ledger, session_id="s", aim_id="a", target_state="E4", plan_id=plan["plan_id"]
            )
        result = ctrl.executor.execute_tier1(
            request.model_copy(update={"plan_id": plan["plan_id"]})
        )
        assert result.status == "completed" and result.evidence_tier == "L1"
        assert result.calibration_status == "uncalibrated_L1"
        if not benchmark:
            transition_aim(
                ctrl.ledger, session_id="s", aim_id="a", target_state="E3", run_id=result.run_id
            )
        _seal_l1(ctrl, "s", "a", result.run_id)
        with ctrl.ledger.transaction() as conn:
            assert conn.execute("SELECT count(*) FROM approvals").fetchone()[0] == 0
        assert ctrl.ledger.verify_chain()[0] is True
    finally:
        ctrl.close()


def test_retired_l1_report_and_keyed_input_controls(tmp_path: Path) -> None:
    """Verify the report refers to the actual reviewed fit and physical donor axis."""
    ws = tmp_path.resolve() / "ws"
    init_workspace_policy(ws, "public_only")
    _seed_stage2_bulk_cohorts(ws)
    priv_a, pub_a = generate_ed25519_keypair()
    priv_r, pub_r = generate_ed25519_keypair()
    sa = TrustedSigner(key_id="ka", subject_id="alice", role="author", public_key_pem=pub_a)
    sr = TrustedSigner(key_id="kr", subject_id="bob", role="reviewer", public_key_pem=pub_r)
    init_trust_store(ws, [sa, sr])
    meta = pd.read_csv(ws / "data/prim_meta.csv")
    # The current bulk reader is positional. Exercise key reconciliation at the
    # measurement boundary until U01 binds the same protection in the MCP reader.
    samples = tuple(pd.read_csv(ws / "data/prim_counts.csv", nrows=0).columns[1:])
    rev_meta = meta.iloc[::-1]
    order = permutation(samples, tuple(rev_meta["sample_id"]))
    assert order == tuple(range(7, -1, -1))
    aligned = rev_meta.iloc[list(order)]
    pd.testing.assert_frame_equal(aligned, meta)
    aligned.to_csv(ws / "data/aligned.csv", index=False)
    ctrl = DevHarnessMcpController(ws)
    try:
        ctrl.call_tool("session_open", {"session_id": "report", "title": "Keyed fit"})
        params = {
            "expression": "data/prim_counts.csv",
            "metadata": "data/aligned.csv",
            "formula": "~ arm + batch",
            "target_term": "arm",
        }
        _, run = _approve_and_run_confirmatory_mcp(
            ctrl,
            session_id="report",
            aim_id="de",
            params=params,
            sa=sa,
            sr=sr,
            priv_a=priv_a,
            priv_r=priv_r,
        )
        payload = run["payload"]
        assert payload["biological_unit_count"] == len(set(payload["biological_unit_hashes"])) == 8
        table = pd.read_parquet(ctrl.ops.resolve_table(payload["table_id"], session_id="report"))
        fit = table.set_index("feature_id", verify_integrity=True)
        assert set(fit.index) == {f"G{i:03d}" for i in range(60)}
        assert (fit.loc[[f"G{i:03d}" for i in range(12)], "effect"] > 0).all()
        _seal_l1(ctrl, "report", "de", run["run_id"])
        report = build_session_report(
            policy=ctrl.policy,
            ledger=ctrl.ledger,
            dag=ctrl.dag,
            ops=ctrl.ops,
            session_id="report",
            read_only=True,
            scrub_fn=ctrl._scrub_value,
        )
        conclusions = report["conclusions_and_uncertainty"]
        assert report["kpis"]["evidence_tier"] == conclusions["highest_evidence_tier"] == "L1"
        assert conclusions["clinical_release_allowed"] is False
        (aim,) = report["questions"]
        assert aim["epistemic_state"] == "E6" and aim["claim_tier"] == "L1"
        (review,) = conclusions["reviews"]
        assert review["aim_id"] == aim["aim_id"] == "de" and review["run_id"] == run["run_id"]
        assert review["verdict"] == "PASS" and review["claim_tier"] == "L1"
        with ctrl.ledger.transaction() as conn:
            record = conn.execute(
                "SELECT report_json FROM critic_reviews WHERE review_id=?", (review["review_id"],)
            ).fetchone()
        stored = parse_strict_json(record["report_json"])
        assert isinstance(stored, dict) and sha256_json(stored) == review["report_sha256"]
        receipt, checked = _verified_fit(ctrl, "report", run["run_id"])
        assert stored["receipt_sha256"] == sha256_json(receipt)
        assert receipt["table_sha256"] == payload["table_sha256"]
        pd.testing.assert_frame_equal(checked, fit)
        for invalid in ((), ("S0",) * len(samples), (*samples[:-1], "unknown_sample")):
            with pytest.raises(ValueError, match="KEY_MISMATCH"):
                permutation(samples, invalid)
        assert ctrl.ledger.verify_chain()[0] is True
    finally:
        ctrl.close()


def _expose_bulk(
    ctrl: DevHarnessMcpController, session_id: str, params: dict[str, Any]
) -> dict[str, Any]:
    """Disclose results before the next freeze via a real exploratory run."""
    result = parse_strict_json(
        ctrl.call_tool(
            "kernel_run",
            {
                "session_id": session_id,
                "kernel_id": "bulk_de",
                "purpose": "exploratory",
                "parameters": params,
            },
        )[0].text  # type: ignore[union-attr]
    )
    assert isinstance(result, dict) and result["ok"] is True and result["evidence_tier"] == "L1"
    _verified_fit(ctrl, session_id, result["run_id"])
    return result


@pytest.mark.parametrize("scenario", ["matched", "question", "exposed", "missing"])
def test_retired_review_comparison_scope(tmp_path: Path, scenario: str) -> None:
    """Change only the frozen question, prior peer disclosure or supplied evidence."""
    ws = tmp_path.resolve() / "ws"
    init_workspace_policy(ws, "public_only")
    _seed_stage2_bulk_cohorts(ws)
    priv_a, pub_a = generate_ed25519_keypair()
    priv_r, pub_r = generate_ed25519_keypair()
    sa = TrustedSigner(key_id="ka", subject_id="alice", role="author", public_key_pem=pub_a)
    sr = TrustedSigner(key_id="kr", subject_id="bob", role="reviewer", public_key_pem=pub_r)
    init_trust_store(ws, [sa, sr])
    ctrl = DevHarnessMcpController(ws)
    try:
        ctrl.call_tool("session_open", {"session_id": "scope", "title": "Comparison scope"})

        def fit(aim: str, cohort: str, question: str = "Stim versus control") -> dict[str, Any]:
            _, run = _approve_and_run_confirmatory_mcp(
                ctrl,
                session_id="scope",
                aim_id=aim,
                question=question,
                sa=sa,
                sr=sr,
                priv_a=priv_a,
                priv_r=priv_r,
                params={
                    "expression": f"data/{cohort}_counts.csv",
                    "metadata": f"data/{cohort}_meta.csv",
                    "formula": "~ arm + batch",
                    "target_term": "arm",
                },
            )
            return run

        primary = fit("primary", "prim")
        prior = None
        if scenario == "exposed":
            prior = _expose_bulk(
                ctrl,
                "scope",
                {
                    "expression": "data/ext_counts.csv",
                    "metadata": "data/ext_meta.csv",
                    "formula": "~ arm + batch",
                    "target_term": "arm",
                },
            )
        question = (
            "Another scientific question" if scenario == "question" else "Stim versus control"
        )
        peer = fit("peer", "ext", question)
        left = _review_l1(ctrl, "scope", "primary", primary["run_id"])
        right = _review_l1(ctrl, "scope", "peer", peer["run_id"])
        a = _checked_question(ctrl, "scope", left["plan_id"])
        b = _checked_question(ctrl, "scope", right["plan_id"])
        assert a == "Stim versus control" and b == question
        assert (a == b) == (scenario != "question")
        # All four scenarios have the same numerical support. Only the recorded
        # question, evidence supplied at review, or prior access differs.
        tables = [
            pd.read_parquet(ctrl.ops.resolve_table(r["payload"]["table_id"], session_id="scope"))
            for r in (primary, peer)
        ]
        diagnostic = corroborate_external_cohort(
            primary_rows=tables[0].to_dict("records"),
            external_rows=tables[1].to_dict("records"),
            claim_type="differential_expression",
        )
        assert diagnostic["shared_universe_size"] == 60 and diagnostic["corroborated"] is True
        audit = right["forking_paths_audit"]
        assert audit["requires_l1_cap"] is (prior is not None)
        if prior is not None:
            assert [r["run_id"] for r in audit["unexempted_peeking_runs"]] == [prior["run_id"]]
        review = ctrl.ops.run_critic_review(
            session_id="scope",
            aim_id="primary",
            run_id=primary["run_id"],
            claim_type="differential_expression",
            requested_tier="L3",
            external_table_id=None if scenario == "missing" else peer["payload"]["table_id"],
        )
        if scenario == "question":
            # U03 owns the specific contrast-compatibility veto. A diagnostic on
            # this predecessor must never grant authority despite numerical agreement.
            _assert_retired(review, "uncalibrated_kernel_cannot_support_L2_or_L3")
            assert review["corroboration"]["diagnostic_only"] is True
            with pytest.raises(ValueError, match=_RETIRED):
                ctrl.ops.transition_aim_with_approvals(
                    session_id="scope",
                    aim_id="primary",
                    run_id=primary["run_id"],
                    review_id=review["review_id"],
                    target_state="E6",
                    requested_tier="L3",
                )
        elif scenario == "exposed":
            _assert_retired(review, "forking_paths_external_cohort_peeked_L1_cap")
            assert review["external_forking_paths_audit"] == audit
        elif scenario == "missing":
            _assert_retired(review, "L3_requires_external_cohort_table")
            assert review["corroboration"] is None
        else:
            _check_replication(ctrl, "scope", primary, peer, review, family_size=60)
        assert ctrl.ledger.verify_chain()[0] is True
    finally:
        ctrl.close()


def test_retired_null_diagnostic_requires_complete_statistics() -> None:
    rows = [
        dict(
            feature_id=f"G{i:03d}",
            effect=0.01,
            se=0.05,
            p_value=0.8,
            q_value=0.8,
            status="estimated",
        )
        for i in range(60)
    ]
    peer = [dict(row, effect=-0.01) for row in reversed(rows)]
    good = corroborate_external_cohort(
        primary_rows=rows, external_rows=peer, claim_type="null_finding", null_mde_log2fc=0.25
    )
    assert good["corroborated"] is True and good["shared_universe_size"] == 60
    for value in (None, float("nan")):
        damaged = [dict(peer[0], q_value=value), *peer[1:]]
        rejected = corroborate_external_cohort(
            primary_rows=rows,
            external_rows=damaged,
            claim_type="null_finding",
            null_mde_log2fc=0.25,
        )
        assert rejected["corroborated"] is False and rejected["shared_universe_size"] == 60
        assert rejected["reason"] == "invalid_or_missing_q_value"


def test_stage2_p0_1_p0_3_p1_5_p1_6_bulk_de_l3_and_approvals() -> None:
    """Close Stage 2 P0 #1, P0 #3, P1 #5, and P1 #6 deterministically."""
    with tempfile.TemporaryDirectory(prefix="dh_s2_l3_") as td:
        ws = Path(td).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        _seed_stage2_bulk_cohorts(ws)
        priv_a, pub_a = generate_ed25519_keypair()
        priv_r, pub_r = generate_ed25519_keypair()
        sa = TrustedSigner(key_id="ka", subject_id="alice", role="author", public_key_pem=pub_a)
        sr = TrustedSigner(key_id="kr", subject_id="bob", role="reviewer", public_key_pem=pub_r)
        init_trust_store(ws, [sa, sr])

        ctrl = DevHarnessMcpController(ws)
        try:
            ctrl.call_tool("session_open", {"session_id": "s1", "title": "Stage2L3"})
            prim_params = {
                "expression": "data/prim_counts.csv",
                "metadata": "data/prim_meta.csv",
                "formula": "~ arm + batch",
                "target_term": "arm",
            }
            _, prim_run = _approve_and_run_confirmatory_mcp(
                ctrl,
                session_id="s1",
                aim_id="a_prim",
                params=prim_params,
                sa=sa,
                priv_a=priv_a,
                sr=sr,
                priv_r=priv_r,
            )
            assert prim_run is not None and prim_run["ok"] is True
            prim_tid = prim_run["payload"]["table_id"]
            assert prim_run["payload"]["model"] == "negative_binomial_irls_lrt"
            assert prim_run["payload"]["measurement_class"] == "raw_integer_counts"
            assert prim_run["payload"]["count_1_verified"] is True
            assert len(prim_run["payload"]["input_matrix_values_sha256"]) == 64
            assert len(prim_run["payload"]["input_matrix_centered_sha256"]) == 64
            with ctrl.ledger.transaction() as conn:
                prim_rrow = conn.execute(
                    "SELECT receipt_json FROM runs WHERE run_id = ?", (prim_run["run_id"],)
                ).fetchone()
                prim_arow = conn.execute(
                    "SELECT metadata_json FROM artifacts WHERE artifact_id = ?", (prim_tid,)
                ).fetchone()
            assert prim_rrow is not None and prim_arow is not None
            prim_rec_obj = parse_strict_json(str(prim_rrow["receipt_json"]))
            prim_art_meta = parse_strict_json(str(prim_arow["metadata_json"]))
            assert isinstance(prim_rec_obj, dict) and isinstance(prim_art_meta, dict)
            assert (
                prim_rec_obj["input_matrix_centered_sha256"]
                == prim_run["payload"]["input_matrix_centered_sha256"]
            )
            assert (
                prim_art_meta["input_matrix_centered_sha256"]
                == prim_run["payload"]["input_matrix_centered_sha256"]
            )

            # P1 #5: approval_verified event binds ALL cryptographic approval fields
            with ctrl.ledger.transaction() as conn:
                app_rows = conn.execute("SELECT * FROM approvals").fetchall()
                ev_rows = conn.execute(
                    "SELECT seq, payload_json FROM events WHERE kind = 'approval_verified'"
                ).fetchall()
            assert len(app_rows) == 2 and len(ev_rows) == 2
            assert {(ar["role"], ar["signer_id"]) for ar in app_rows} == {
                ("author", "alice"),
                ("reviewer", "bob"),
            }
            ev_by_seq = {int(r["seq"]): parse_strict_json(str(r["payload_json"])) for r in ev_rows}
            for ar in app_rows:
                ev_pay = ev_by_seq[int(ar["event_seq"])]
                assert isinstance(ev_pay, dict)
                for col in (
                    "approval_id",
                    "plan_id",
                    "plan_sha256",
                    "role",
                    "signer_id",
                    "key_id",
                    "public_key_sha256",
                    "nonce",
                    "signature",
                    "approval_sha256",
                ):
                    assert ev_pay.get(col) == str(ar[col]), (col, ev_pay)

            # P0 #1b: Gaussian OLS (explicit continuous_normalized & auto-detected float CSV)
            ols_params = {
                "expression": "data/prim_counts.csv",
                "metadata": "data/ext_ols_meta.csv",
                "formula": "~ arm + batch",
                "target_term": "arm",
                "measurement_class": "continuous_normalized",
            }
            prior_ols = _expose_bulk(ctrl, "s1", prim_params)
            ols_frozen, ols_run = _approve_and_run_confirmatory_mcp(
                ctrl,
                session_id="s1",
                aim_id="a_ols",
                params=ols_params,
                sa=sa,
                priv_a=priv_a,
                sr=sr,
                priv_r=priv_r,
            )
            assert ols_frozen["calibration_status"] == "operator_acknowledged_L1"
            assert ols_run["payload"]["model"] == "gaussian_ols"
            assert ols_run["payload"]["count_1_verified"] is False
            rev_ols_l2 = ctrl.ops.run_critic_review(
                session_id="s1",
                aim_id="a_ols",
                run_id=ols_run["run_id"],
                claim_type="differential_expression",
                requested_tier="L2",
            )
            _assert_retired(rev_ols_l2, "forking_paths_unsplit_cohort_peeked_L1_cap")
            assert prior_ols["run_id"] in {
                link["run_id"]
                for link in rev_ols_l2["forking_paths_audit"]["unexempted_peeking_runs"]
            }
            rev_ols_l3 = ctrl.ops.run_critic_review(
                session_id="s1",
                aim_id="a_prim",
                run_id=prim_run["run_id"],
                external_table_id=ols_run["payload"]["table_id"],
                claim_type="differential_expression",
                requested_tier="L3",
            )
            _assert_retired(rev_ols_l3, "L3_external_cohort_requires_calibrated_count_model")

            float_params = {
                "expression": "data/float_cont.csv",
                "metadata": "data/ext_ols_meta.csv",
                "formula": "~ arm + batch",
                "target_term": "arm",
            }
            _, float_run = _approve_and_run_confirmatory_mcp(
                ctrl,
                session_id="s1",
                aim_id="a_float",
                params=float_params,
                sa=sa,
                priv_a=priv_a,
                sr=sr,
                priv_r=priv_r,
            )
            assert float_run["payload"]["count_1_verified"] is False
            assert float_run["payload"]["model"] == "gaussian_ols"
            rev_fl_l3 = ctrl.ops.run_critic_review(
                session_id="s1",
                aim_id="a_prim",
                run_id=prim_run["run_id"],
                external_table_id=float_run["payload"]["table_id"],
                claim_type="differential_expression",
                requested_tier="L3",
            )
            _assert_retired(rev_fl_l3, "L3_external_cohort_requires_calibrated_count_model")

            # Review before the case-variant reuse exposes these same counts.
            _, good_ext = _approve_and_run_confirmatory_mcp(
                ctrl,
                session_id="s1",
                aim_id="a_good_ext",
                params={
                    "expression": "data/ext_counts.csv",
                    "metadata": "data/ext_meta.csv",
                    "formula": "~ arm + batch",
                    "target_term": "arm",
                },
                sa=sa,
                priv_a=priv_a,
                sr=sr,
                priv_r=priv_r,
            )
            assert good_ext is not None and good_ext["ok"] is True
            rev_ok = ctrl.ops.run_critic_review(
                session_id="s1",
                aim_id="a_prim",
                run_id=prim_run["run_id"],
                table_id=prim_tid,
                external_table_id=good_ext["payload"]["table_id"],
                claim_type="differential_expression",
                requested_tier="L3",
            )
            _check_replication(ctrl, "s1", prim_run, good_ext, rev_ok, family_size=60)

            # P1 #6: case-variant donors, permuted+renamed matrix, and counts+250 all VETOed
            for aid, expr, meta, want_hold in (
                (
                    "a_case",
                    "data/ext_counts.csv",
                    "data/case_meta.csv",
                    "L3_external_cohort_must_have_disjoint_biological_units",
                ),
                (
                    "a_perm",
                    "data/perm_counts.csv",
                    "data/perm_meta.csv",
                    _SHARED_EXPRESSION,
                ),
                (
                    "a_offset",
                    "data/offset_counts.csv",
                    "data/offset_meta.csv",
                    _SHARED_EXPRESSION,
                ),
            ):
                _, ext_r = _approve_and_run_confirmatory_mcp(
                    ctrl,
                    session_id="s1",
                    aim_id=aid,
                    params={
                        "expression": expr,
                        "metadata": meta,
                        "formula": "~ arm + batch",
                        "target_term": "arm",
                    },
                    sa=sa,
                    priv_a=priv_a,
                    sr=sr,
                    priv_r=priv_r,
                )
                assert ext_r is not None and ext_r["ok"] is True
                if aid == "a_perm":
                    assert (
                        ext_r["payload"]["input_matrix_sha256"]
                        != prim_run["payload"]["input_matrix_sha256"]
                    )
                    assert (
                        ext_r["payload"]["input_matrix_values_sha256"]
                        == prim_run["payload"]["input_matrix_values_sha256"]
                    )
                    assert (
                        ext_r["payload"]["input_matrix_centered_sha256"]
                        == prim_run["payload"]["input_matrix_centered_sha256"]
                    )
                if aid == "a_offset":
                    assert (
                        ext_r["payload"]["input_matrix_values_sha256"]
                        != prim_run["payload"]["input_matrix_values_sha256"]
                    )
                    assert (
                        ext_r["payload"]["input_matrix_centered_sha256"]
                        == prim_run["payload"]["input_matrix_centered_sha256"]
                    )
                rev_veto = ctrl.ops.run_critic_review(
                    session_id="s1",
                    aim_id="a_prim",
                    run_id=prim_run["run_id"],
                    table_id=prim_tid,
                    external_table_id=ext_r["payload"]["table_id"],
                    claim_type="differential_expression",
                    requested_tier="L3",
                )
                _assert_retired(rev_veto, want_hold)
                assert rev_veto["corroboration"] is None

            # P0 #3: discordant external parquet sign-flip + artifacts.sha256 tamper fails closed
            _, disc_run = _approve_and_run_confirmatory_mcp(
                ctrl,
                session_id="s1",
                aim_id="a_disc",
                params={
                    "expression": "data/disc_counts.csv",
                    "metadata": "data/disc_meta.csv",
                    "formula": "~ arm + batch",
                    "target_term": "arm",
                },
                sa=sa,
                priv_a=priv_a,
                sr=sr,
                priv_r=priv_r,
            )
            assert disc_run is not None and disc_run["ok"] is True
            disc_tid = disc_run["payload"]["table_id"]
            rev_disc = ctrl.ops.run_critic_review(
                session_id="s1",
                aim_id="a_prim",
                run_id=prim_run["run_id"],
                table_id=prim_tid,
                external_table_id=disc_tid,
                claim_type="differential_expression",
                requested_tier="L3",
            )
            _check_replication(
                ctrl, "s1", prim_run, disc_run, rev_disc, family_size=60, concordant=False
            )
            # P0 #1a: fractional ambient_adjusted_counts refused cleanly by COUNT-1
            amb_run = parse_strict_json(
                ctrl.call_tool(
                    "kernel_run",
                    {
                        "session_id": "s1",
                        "kernel_id": "bulk_de",
                        "purpose": "exploratory",
                        "parameters": {
                            "expression": "data/amb_frac.csv",
                            "metadata": "data/prim_meta.csv",
                            "formula": "~ arm + batch",
                            "target_term": "arm",
                            "measurement_class": "ambient_adjusted_counts",
                        },
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert isinstance(amb_run, dict) and amb_run["ok"] is False
            assert "COUNT-1 verification failed" in amb_run["error"]

            _seal_l1(ctrl, "s1", "a_prim", prim_run["run_id"])
            assert ctrl.ledger.verify_chain()[0] is True

            disc_path = ctrl.ops.resolve_table(disc_tid, session_id="s1")
            flipped_df = pd.read_parquet(disc_path)
            flipped_df["effect"] = -flipped_df["effect"]
            flipped_df.to_parquet(disc_path, index=False)
            tampered_sha = sha256_file(disc_path)
            db_path = ws / ".devharness-daemon" / "devharness.sqlite3"
            raw_conn = sqlite3.connect(db_path)
            try:
                trig_sql = str(
                    raw_conn.execute(
                        "SELECT sql FROM sqlite_master WHERE type='trigger' "
                        "AND name='artifacts_no_update'"
                    ).fetchone()[0]
                )
                raw_conn.execute("DROP TRIGGER artifacts_no_update")
                raw_conn.execute(
                    "UPDATE artifacts SET sha256 = ? WHERE artifact_id = ?",
                    (tampered_sha, disc_tid),
                )
                raw_conn.execute(trig_sql)
                raw_conn.commit()
            finally:
                raw_conn.close()

            with pytest.raises(PermissionError, match="table_sha256"):
                ctrl.ops.run_critic_review(
                    session_id="s1",
                    aim_id="a_prim",
                    run_id=prim_run["run_id"],
                    table_id=prim_tid,
                    external_table_id=disc_tid,
                    claim_type="differential_expression",
                    requested_tier="L3",
                )
            mcp_tamper = parse_strict_json(
                ctrl.call_tool(
                    "critic_review",
                    {
                        "session_id": "s1",
                        "aim_id": "a_prim",
                        "run_id": prim_run["run_id"],
                        "table_id": prim_tid,
                        "external_table_id": disc_tid,
                        "claim_type": "differential_expression",
                        "requested_tier": "L3",
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert isinstance(mcp_tamper, dict) and mcp_tamper["ok"] is False
            assert "table_sha256" in mcp_tamper["diagnostics"][0]["message"]
        finally:
            ctrl.close()


def test_stage2_p1_plot_abstention_invalidation_and_mcp_cross_session_isolation() -> None:
    """Close #109 P1 #1 (E_ABSTAIN/invalidated/E6-none plots) and cross-session isolation."""
    from devharness.custody.epistemic import propagate_invalidation

    with tempfile.TemporaryDirectory(prefix="dh_s2_plt_") as td:
        ws = Path(td).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        _seed_stage2_bulk_cohorts(ws)
        pd.DataFrame(
            {
                "donor_id": ["D1", "D2", "D3", "D4"],
                "condition": ["ctrl", "ctrl", "stim", "stim"],
                "SECRET_CT_A": [10, 12, 28, 30],
                "SECRET_CT_B": [20, 18, 5, 4],
            }
        ).to_csv(ws / "data" / "prop.csv", index=False)

        priv_a, pub_a = generate_ed25519_keypair()
        priv_r, pub_r = generate_ed25519_keypair()
        sa = TrustedSigner(key_id="ka", subject_id="alice", role="author", public_key_pem=pub_a)
        sr = TrustedSigner(key_id="kr", subject_id="bob", role="reviewer", public_key_pem=pub_r)
        init_trust_store(ws, [sa, sr])

        ctrl = DevHarnessMcpController(ws)
        try:
            ctrl.call_tool("session_open", {"session_id": "s1", "title": "Session1"})
            ctrl.call_tool(
                "intake_inspect",
                {"session_id": "s1", "artifact_id": "art_c1", "path": "data/prim_counts.csv"},
            )
            ctrl.call_tool(
                "intake_inspect",
                {"session_id": "s1", "artifact_id": "prop_s1", "path": "data/prop.csv"},
            )
            params = {
                "expression": "data/prim_counts.csv",
                "metadata": "data/prim_meta.csv",
                "formula": "~ arm + batch",
                "target_term": "arm",
            }

            def _plot_header(aim_id: str, run_id: str, table_id: str) -> dict[str, Any]:
                plt_out = parse_strict_json(
                    ctrl.call_tool(
                        "plot_render",
                        {
                            "session_id": "s1",
                            "aim_id": aim_id,
                            "run_id": run_id,
                            "chart_type": "volcano",
                            "title": f"Plot {aim_id}",
                            "table_id": table_id,
                        },
                    )[0].text  # type: ignore[union-attr]
                )
                assert isinstance(plt_out, dict) and plt_out["ok"] is True
                sidecar = parse_strict_json(
                    (ctrl.outputs_dir / f"{plt_out['plot_id']}.png.provenance.json").read_bytes()
                )
                assert isinstance(sidecar, dict)
                return dict(sidecar["epistemic_header"])

            # 1) E6/L1 -> E_ABSTAIN MUST stay L1/exploratory
            _, r_abs = _approve_and_run_confirmatory_mcp(
                ctrl,
                session_id="s1",
                aim_id="a_abs",
                params=params,
                sa=sa,
                priv_a=priv_a,
                sr=sr,
                priv_r=priv_r,
            )
            assert r_abs is not None and r_abs["ok"] is True
            rev_abs = ctrl.ops.run_critic_review(
                session_id="s1",
                aim_id="a_abs",
                run_id=r_abs["run_id"],
                claim_type="differential_expression",
                requested_tier="L2",
            )
            _assert_retired(rev_abs)
            rev_abs = _review_l1(ctrl, "s1", "a_abs", r_abs["run_id"])
            sealed = ctrl.ops.transition_aim_with_approvals(
                session_id="s1",
                aim_id="a_abs",
                target_state="E6",
                run_id=r_abs["run_id"],
                review_id=rev_abs["review_id"],
                requested_tier="L1",
            )
            assert sealed["epistemic_state"] == "E6" and sealed["claim_tier"] == "L1"
            ctrl.ops.transition_aim_with_approvals(
                session_id="s1",
                aim_id="a_abs",
                target_state="E_ABSTAIN",
                reason="retracted_by_operator",
            )
            with ctrl.ledger.transaction() as conn:
                revoked = conn.execute(
                    "SELECT stale FROM critic_reviews WHERE review_id = ?", (rev_abs["review_id"],)
                ).fetchone()
            assert revoked["stale"] == 1
            hdr_abs = _plot_header("a_abs", r_abs["run_id"], r_abs["payload"]["table_id"])
            assert hdr_abs["evidence_level"] == "L1"
            assert hdr_abs["epistemic_status"] == "exploratory"

            # 2) Compute withdrawal stales the review and forbids new plots.
            prior_inv = _expose_bulk(ctrl, "s1", params)
            _, r_inv = _approve_and_run_confirmatory_mcp(
                ctrl,
                session_id="s1",
                aim_id="a_inv",
                params=params,
                sa=sa,
                priv_a=priv_a,
                sr=sr,
                priv_r=priv_r,
                parent_artifact_ids=["art_c1"],
            )
            assert r_inv is not None and r_inv["ok"] is True
            rev_inv = ctrl.ops.run_critic_review(
                session_id="s1",
                aim_id="a_inv",
                run_id=r_inv["run_id"],
                claim_type="differential_expression",
                requested_tier="L2",
            )
            _assert_retired(rev_inv, "forking_paths_unsplit_cohort_peeked_L1_cap")
            assert prior_inv["run_id"] in {
                link["run_id"] for link in rev_inv["forking_paths_audit"]["unexempted_peeking_runs"]
            }
            rev_inv = _review_l1(ctrl, "s1", "a_inv", r_inv["run_id"])
            sealed = ctrl.ops.transition_aim_with_approvals(
                session_id="s1",
                aim_id="a_inv",
                target_state="E6",
                run_id=r_inv["run_id"],
                review_id=rev_inv["review_id"],
                requested_tier="L1",
            )
            assert sealed["epistemic_state"] == "E6" and sealed["claim_tier"] == "L1"
            propagate_invalidation(
                ctrl.ledger,
                session_id="s1",
                seeds=[("artifact", "art_c1", "compute")],
                reason="Input counts retracted",
            )
            with ctrl.ledger.transaction() as conn:
                stale_row = conn.execute(
                    "SELECT stale FROM critic_reviews WHERE review_id = ?", (rev_inv["review_id"],)
                ).fetchone()
            assert stale_row is not None and int(stale_row["stale"]) == 1
            assert ctrl.ledger.verify_chain()[0] is True
            denied = parse_strict_json(
                ctrl.call_tool(
                    "plot_render",
                    {
                        "session_id": "s1",
                        "aim_id": "a_inv",
                        "run_id": r_inv["run_id"],
                        "table_id": r_inv["payload"]["table_id"],
                        "chart_type": "volcano",
                        "title": "Plot a_inv",
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert isinstance(denied, dict) and denied["ok"] is False
            assert denied["diagnostics"][0]["message"] == "compute_evidence_withdrawn"

            before_retry = ctrl.ledger.verify_chain()
            # A stale L1 PASS can no longer be used for a seal. The separate
            # path-based compute-input refusal belongs to the pending stack.
            with pytest.raises(ValueError, match="non-stale PASS critic review"):
                ctrl.ops.transition_aim_with_approvals(
                    session_id="s1",
                    aim_id="a_inv",
                    target_state="E6",
                    run_id=r_inv["run_id"],
                    review_id=rev_inv["review_id"],
                    requested_tier="L1",
                )
            assert ctrl.ledger.verify_chain() == before_retry

            # 3) Refuse an implicit E6 tier. The unsealed plot must stay L1/exploratory.
            _, r_none = _approve_and_run_confirmatory_mcp(
                ctrl,
                session_id="s1",
                aim_id="a_e6_none",
                # The independent synthetic cohort is unaffected by the retraction.
                params={
                    **params,
                    "expression": "data/ext_counts.csv",
                    "metadata": "data/ext_meta.csv",
                },
                sa=sa,
                priv_a=priv_a,
                sr=sr,
                priv_r=priv_r,
            )
            assert r_none is not None and r_none["ok"] is True
            rev_none = ctrl.ops.run_critic_review(
                session_id="s1",
                aim_id="a_e6_none",
                run_id=r_none["run_id"],
                claim_type="differential_expression",
                requested_tier="L2",
            )
            _assert_retired(rev_none)
            rev_none = _review_l1(ctrl, "s1", "a_e6_none", r_none["run_id"])
            with pytest.raises(ValueError, match="explicit L1 request"):
                ctrl.ops.transition_aim_with_approvals(
                    session_id="s1",
                    aim_id="a_e6_none",
                    target_state="E6",
                    run_id=r_none["run_id"],
                    review_id=rev_none["review_id"],
                    requested_tier="none",
                )
            hdr_none = _plot_header("a_e6_none", r_none["run_id"], r_none["payload"]["table_id"])
            assert hdr_none["evidence_level"] == "L1"
            assert hdr_none["epistemic_status"] == "exploratory"

            _seal_l1(ctrl, "s1", "a_e6_none", r_none["run_id"])

            # 4) Cross-session isolation in MCP table kernels & query_table
            ctrl.call_tool("session_open", {"session_id": "s2", "title": "Session2"})
            qt_withdrawn = parse_strict_json(
                ctrl.call_tool(
                    "query_table", {"session_id": "s1", "table_id": r_abs["payload"]["table_id"]}
                )[0].text  # type: ignore[union-attr]
            )
            assert isinstance(qt_withdrawn, dict) and qt_withdrawn["ok"] is False
            assert qt_withdrawn["diagnostics"][0]["message"] == "compute_evidence_withdrawn"
            # Keep the positive same-session query on the unaffected independent cohort.
            s1_tid = r_none["payload"]["table_id"]
            for kid, kparams in (
                ("meta_analysis", {"study_table_ids": [s1_tid, s1_tid]}),
                (
                    "pathways_ulm",
                    {
                        "table_id": s1_tid,
                        "regulon_weights": {"P1": {"G000": 1.0, "G001": 1.0, "G002": -1.0}},
                    },
                ),
                (
                    "scrna_propeller",
                    {"table_id": "prop_s1", "numerator": "stim", "denominator": "ctrl"},
                ),
            ):
                cross_run = parse_strict_json(
                    ctrl.call_tool(
                        "kernel_run",
                        {
                            "session_id": "s2",
                            "kernel_id": kid,
                            "purpose": "exploratory",
                            "parameters": kparams,
                        },
                    )[0].text  # type: ignore[union-attr]
                )
                assert isinstance(cross_run, dict) and cross_run["ok"] is False, (kid, cross_run)

            qt_cross = parse_strict_json(
                ctrl.call_tool("query_table", {"session_id": "s2", "table_id": s1_tid})[0].text  # type: ignore[union-attr]
            )
            assert isinstance(qt_cross, dict) and qt_cross["ok"] is False
            qt_omitted = parse_strict_json(
                ctrl.call_tool("query_table", {"table_id": s1_tid})[0].text  # type: ignore[union-attr]
            )
            assert isinstance(qt_omitted, dict) and qt_omitted["ok"] is False
            qt_same = parse_strict_json(
                ctrl.call_tool("query_table", {"session_id": "s1", "table_id": s1_tid})[0].text  # type: ignore[union-attr]
            )
            assert isinstance(qt_same, dict) and qt_same["ok"] is True
        finally:
            ctrl.close()


def test_stage2_p1_6c_heterogeneous_shift_scale_l3_veto_and_h5ad_parity() -> None:
    """Close P1 #6(c): heterogeneous lognormal counts +250/+500/+c_g/2x+250 VETO L3 cleanly."""
    from devharness.interfaces.workspace_ops import _canonical_csr_blocks_matrix_fingerprints

    with tempfile.TemporaryDirectory(prefix="dh_p1_6c_") as td:
        ws = Path(td).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        (ws / "data").mkdir(parents=True, exist_ok=True)

        n_genes, n_donors = 80, 8
        rng = np.random.default_rng(202606)
        mu = rng.lognormal(4.0, 1.2, size=n_genes)
        theta = 15.0
        probs = theta / (theta + mu[:, None])
        c_prim = rng.negative_binomial(theta, probs, size=(n_genes, n_donors)).astype(np.int64)
        c_prim[:10, 4:] *= 4
        c_prim[10:20, :4] *= 4

        genes = [f"HG{i:03d}" for i in range(n_genes)]
        samples = [f"HS{i}" for i in range(n_donors)]
        arms = ["ctrl"] * 4 + ["stim"] * 4
        batches = ["B1", "B2"] * 4

        def _write_csv(name: str, arr: np.ndarray, cols: list[str], gids: list[str]) -> None:
            df = pd.DataFrame(arr, columns=cols)
            df.insert(0, "feature_id", gids)
            df.to_csv(ws / "data" / name, index=False)

        def _write_meta(
            name: str, donors: list[str], arm_l: list[str], bat_l: list[str], prefix: str = "HS"
        ) -> None:
            pd.DataFrame(
                {
                    "sample_id": [f"{prefix}{i}" for i in range(len(donors))],
                    "donor_id": donors,
                    "arm": arm_l,
                    "batch": bat_l,
                }
            ).to_csv(ws / "data" / name, index=False)

        _write_csv("prim.csv", c_prim, samples, genes)
        _write_meta("prim_meta.csv", [f"p{i:02d}" for i in range(n_donors)], arms, batches)

        # Attack 1: global +250 with renamed donors
        _write_csv("shift250.csv", c_prim + 250, [f"A{i}" for i in range(n_donors)], genes)
        _write_meta(
            "shift250_meta.csv", [f"A_D{i:02d}" for i in range(n_donors)], arms, batches, prefix="A"
        )

        # Attack 2: global +500 with renamed donors
        _write_csv("shift500.csv", c_prim + 500, [f"B{i}" for i in range(n_donors)], genes)
        _write_meta(
            "shift500_meta.csv", [f"B_D{i:02d}" for i in range(n_donors)], arms, batches, prefix="B"
        )

        # Attack 3: per-gene +c_g with renamed donors
        cg = rng.integers(5, 600, size=(n_genes, 1), dtype=np.int64)
        _write_csv("per_gene.csv", c_prim + cg, [f"C{i}" for i in range(n_donors)], genes)
        _write_meta(
            "per_gene_meta.csv", [f"C_D{i:02d}" for i in range(n_donors)], arms, batches, prefix="C"
        )

        # Attack 4: integer scale + shift (2 * counts + 250) + row/col permutation + renamed donors
        g_perm = np.arange(n_genes)[::-1]
        s_perm = [6, 1, 7, 0, 5, 2, 4, 3]
        _write_csv(
            "scale_shift_perm.csv",
            (2 * c_prim + 250)[np.ix_(g_perm, s_perm)],
            [f"D{i}" for i in range(n_donors)],
            [genes[i] for i in g_perm],
        )
        _write_meta(
            "scale_shift_perm_meta.csv",
            [f"D_D{i:02d}" for i in range(n_donors)],
            [arms[i] for i in s_perm],
            [batches[i] for i in s_perm],
            prefix="D",
        )

        # Attack 5: AnnData H5AD (obs x vars) with per-gene +c_g and renamed donors
        h5_path = ws / "data" / "per_gene.h5ad"
        ad.AnnData(
            X=sp.csr_matrix((c_prim + cg).T.astype(np.int32)),
            obs=pd.DataFrame(
                {
                    "donor_id": [f"H5_D{i:02d}" for i in range(n_donors)],
                    "arm": arms,
                    "batch": batches,
                },
                index=[f"H5S{i}" for i in range(n_donors)],
            ),
            var=pd.DataFrame(index=genes),
        ).write_h5ad(h5_path)
        _write_meta(
            "h5_meta.csv", [f"H5_D{i:02d}" for i in range(n_donors)], arms, batches, prefix="H5S"
        )

        # Genuine independent heterogeneous biological cohort (fresh RNG draw, same biology)
        rng_ind = np.random.default_rng(999111)
        c_ind = rng_ind.negative_binomial(theta, probs, size=(n_genes, n_donors)).astype(np.int64)
        c_ind[:10, 4:] *= 4
        c_ind[10:20, :4] *= 4
        _write_csv("indep.csv", c_ind, [f"I{i}" for i in range(n_donors)], genes)
        _write_meta(
            "indep_meta.csv", [f"IND_D{i:02d}" for i in range(n_donors)], arms, batches, prefix="I"
        )

        # Direct digest invariants across chunked CSR, per-gene shifts, scales, and signed floats
        _, _, c_base, _, _ = _canonical_csr_blocks_matrix_fingerprints(
            [sp.csr_matrix(c_prim.T)], samples, genes
        )
        # Split AnnData (obs x vars) across two CSR blocks
        c_shifted_t = sp.csr_matrix((2 * c_prim + cg).T)
        _, _, c_chunked, _, _ = _canonical_csr_blocks_matrix_fingerprints(
            [c_shifted_t[:3, :], c_shifted_t[3:, :]],
            [f"X{i}" for i in range(n_donors)],
            [f"Y{i}" for i in range(n_genes)],
        )
        assert c_chunked == c_base

        flt_mat = np.array(
            [[-2.5, 0.0, 1.25], [0.0, 4.0, 0.0], [0.0, 2.0, -0.75], [1.5, 0.0, 3.25]],
            dtype=np.float64,
        )
        _, _, f_base, _, _ = _canonical_csr_blocks_matrix_fingerprints(
            [sp.csr_matrix(flt_mat)], ["o0", "o1", "o2", "o3"], ["g0", "g1", "g2"]
        )
        _, _, f_affine, _, _ = _canonical_csr_blocks_matrix_fingerprints(
            [sp.csr_matrix(3.5 * flt_mat + np.array([10.0, -7.25, 100.5]))],
            ["z0", "z1", "z2", "z3"],
            ["f0", "f1", "f2"],
        )
        assert f_affine == f_base

        priv_a, pub_a = generate_ed25519_keypair()
        priv_r, pub_r = generate_ed25519_keypair()
        sa = TrustedSigner(key_id="ka", subject_id="alice", role="author", public_key_pem=pub_a)
        sr = TrustedSigner(key_id="kr", subject_id="bob", role="reviewer", public_key_pem=pub_r)
        init_trust_store(ws, [sa, sr])

        ctrl = DevHarnessMcpController(ws)
        try:
            ctrl.call_tool("session_open", {"session_id": "sh", "title": "HetL3"})
            _, prim_run = _approve_and_run_confirmatory_mcp(
                ctrl,
                session_id="sh",
                aim_id="a_prim",
                params={
                    "expression": "data/prim.csv",
                    "metadata": "data/prim_meta.csv",
                    "formula": "~ arm + batch",
                    "target_term": "arm",
                },
                sa=sa,
                priv_a=priv_a,
                sr=sr,
                priv_r=priv_r,
            )
            assert prim_run is not None and prim_run["ok"] is True
            prim_tid = prim_run["payload"]["table_id"]
            prim_centered = prim_run["payload"]["input_matrix_centered_sha256"]
            assert prim_centered == c_base

            for aid, expr, meta in (
                ("a_s250", "data/shift250.csv", "data/shift250_meta.csv"),
                ("a_s500", "data/shift500.csv", "data/shift500_meta.csv"),
                ("a_cg", "data/per_gene.csv", "data/per_gene_meta.csv"),
                ("a_2x250", "data/scale_shift_perm.csv", "data/scale_shift_perm_meta.csv"),
                ("a_h5cg", "data/per_gene.h5ad", "data/h5_meta.csv"),
            ):
                _, ext_r = _approve_and_run_confirmatory_mcp(
                    ctrl,
                    session_id="sh",
                    aim_id=aid,
                    params={
                        "expression": expr,
                        "metadata": meta,
                        "formula": "~ arm + batch",
                        "target_term": "arm",
                    },
                    sa=sa,
                    priv_a=priv_a,
                    sr=sr,
                    priv_r=priv_r,
                )
                assert ext_r is not None and ext_r["ok"] is True, (aid, ext_r)
                assert ext_r["payload"]["input_matrix_centered_sha256"] == prim_centered, aid
                rev = ctrl.ops.run_critic_review(
                    session_id="sh",
                    aim_id="a_prim",
                    run_id=prim_run["run_id"],
                    table_id=prim_tid,
                    external_table_id=ext_r["payload"]["table_id"],
                    claim_type="differential_expression",
                    requested_tier="L3",
                )
                assert rev["verdict"] == "VETO", (aid, rev)
                _assert_retired(rev, _SHARED_EXPRESSION)
                assert rev["corroboration"] is None
                e6_refuse = parse_strict_json(
                    ctrl.call_tool(
                        "aim_transition",
                        {
                            "session_id": "sh",
                            "aim_id": "a_prim",
                            "target_state": "E6",
                            "run_id": prim_run["run_id"],
                            "review_id": rev["review_id"],
                            "requested_tier": "L3",
                        },
                    )[0].text  # type: ignore[union-attr]
                )
                assert isinstance(e6_refuse, dict) and e6_refuse["ok"] is False, (aid, e6_refuse)

            # Independent heterogeneous cohort gives diagnostic support without promotion.
            _, ind_r = _approve_and_run_confirmatory_mcp(
                ctrl,
                session_id="sh",
                aim_id="a_indep",
                params={
                    "expression": "data/indep.csv",
                    "metadata": "data/indep_meta.csv",
                    "formula": "~ arm + batch",
                    "target_term": "arm",
                },
                sa=sa,
                priv_a=priv_a,
                sr=sr,
                priv_r=priv_r,
            )
            assert ind_r is not None and ind_r["ok"] is True
            assert ind_r["payload"]["input_matrix_centered_sha256"] != prim_centered
            rev_independent = ctrl.ops.run_critic_review(
                session_id="sh",
                aim_id="a_prim",
                run_id=prim_run["run_id"],
                table_id=prim_tid,
                external_table_id=ind_r["payload"]["table_id"],
                claim_type="differential_expression",
                requested_tier="L3",
            )
            _check_replication(
                ctrl, "sh", prim_run, ind_r, rev_independent, family_size=n_genes, gene_prefix="HG"
            )
            e6_denied = parse_strict_json(
                ctrl.call_tool(
                    "aim_transition",
                    {
                        "session_id": "sh",
                        "aim_id": "a_prim",
                        "target_state": "E6",
                        "run_id": prim_run["run_id"],
                        "review_id": rev_independent["review_id"],
                        "requested_tier": "L3",
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert isinstance(e6_denied, dict) and e6_denied["ok"] is False
            _seal_l1(ctrl, "sh", "a_prim", prim_run["run_id"])
            assert ctrl.ledger.verify_chain()[0] is True
        finally:
            ctrl.close()


def _write_bulk_pair_for_stage2(
    data_dir: Path,
    stem: str,
    mat: np.ndarray,
    samples: list[str],
    genes: list[str],
    donors: list[str],
    arms: list[str],
    batches: list[str],
) -> tuple[str, str]:
    df = pd.DataFrame(mat, columns=samples)
    df.insert(0, "feature_id", genes)
    df.to_csv(data_dir / f"{stem}.csv", index=False)
    pd.DataFrame({"sample_id": samples, "donor_id": donors, "arm": arms, "batch": batches}).to_csv(
        data_dir / f"{stem}_meta.csv", index=False
    )
    return f"data/{stem}.csv", f"data/{stem}_meta.csv"


def _seed_scrna_h5ad_with_pseudobulk(
    data_dir: Path,
    *,
    stem: str,
    donor_prefix: str,
    seed: int,
    n_genes: int = 80,
    n_donors: int = 12,
    cells_per_donor: int = 20,
) -> tuple[str, np.ndarray, list[str], list[str], list[str]]:
    rng = np.random.default_rng(seed)
    base_mu = rng.uniform(1.5, 8.0, size=n_genes)
    rows: list[np.ndarray] = []
    obs_donors: list[str] = []
    obs_arms: list[str] = []
    donors = [f"{donor_prefix}{i:02d}" for i in range(n_donors)]
    arms = ["ctrl"] * (n_donors // 2) + ["stim"] * (n_donors // 2)
    pb_mat = np.zeros((n_genes, n_donors), dtype=np.int64)
    for d_idx, (donor, arm) in enumerate(zip(donors, arms, strict=True)):
        mu = base_mu.copy()
        if arm == "stim":
            mu[:15] *= 3.5
            mu[15:30] *= 0.3
        cell_mat = rng.negative_binomial(4.0, 4.0 / (4.0 + mu), size=(cells_per_donor, n_genes))
        rows.append(cell_mat.astype(np.int32))
        obs_donors.extend([donor] * cells_per_donor)
        obs_arms.extend([arm] * cells_per_donor)
        pb_mat[:, d_idx] = cell_mat.sum(axis=0)
    full_x = np.vstack(rows)
    genes = [f"G{i:03d}" for i in range(n_genes)]
    ad.AnnData(
        X=sp.csr_matrix(full_x),
        obs=pd.DataFrame(
            {"donor_id": obs_donors, "arm": obs_arms},
            index=[f"{stem}_c{i}" for i in range(full_x.shape[0])],
        ),
        var=pd.DataFrame(index=genes),
    ).write_h5ad(data_dir / f"{stem}.h5ad")
    return f"data/{stem}.h5ad", pb_mat, donors, arms, genes


def test_stage2_p1_1_l3_partial_edit_drop_one_float_boundary_and_scrna_pb() -> None:
    """Close #148 P1 #1: all 8 partial-edit/drop-1/scRNA-vs-pseudobulk attacks VETOed, 0 FPs."""
    from devharness.interfaces.workspace_ops import _canonical_csr_blocks_matrix_fingerprints

    # 1. Float boundary scale invariance (unified normalization, no b'I' vs b'F' split)
    fmat = np.array(
        [[0.5, 1.0, 2.0], [1.5, 0.5, 3.5], [2.5, 2.0, 0.5], [0.0, 1.5, 1.0]], dtype=np.float64
    )
    _, _, c_f1, fs_f1, ss_f1 = _canonical_csr_blocks_matrix_fingerprints(
        [sp.csr_matrix(fmat)], ["o0", "o1", "o2", "o3"], ["g0", "g1", "g2"]
    )
    _, _, c_f2, fs_f2, ss_f2 = _canonical_csr_blocks_matrix_fingerprints(
        [sp.csr_matrix(2.0 * fmat)], ["a0", "a1", "a2", "a3"], ["x0", "x1", "x2"]
    )
    assert c_f1 == c_f2 and fs_f1 == fs_f2 and ss_f1 == ss_f2

    neg = np.array([[-1.5, 0.0, 0.0, 3.0], [2.0, -0.5, 1.0, 0.0]], dtype=np.float64).T
    _, _, c_n1, _, _ = _canonical_csr_blocks_matrix_fingerprints(
        [sp.csr_matrix(neg)], ["o0", "o1", "o2", "o3"], ["g0", "g1"]
    )
    _, _, c_n2, _, _ = _canonical_csr_blocks_matrix_fingerprints(
        [sp.csr_matrix(2.0 * neg + 10.0)], ["a0", "a1", "a2", "a3"], ["x0", "x1"]
    )
    assert c_n1 == c_n2

    with tempfile.TemporaryDirectory(prefix="dh_p11_l3_") as td:
        ws = Path(td).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        data_dir = ws / "data"
        data_dir.mkdir(parents=True, exist_ok=True)

        rng = np.random.default_rng(77)
        n_genes, n_donors = 80, 12
        genes = [f"G{i:03d}" for i in range(n_genes)]
        arms12 = ["ctrl"] * 6 + ["stim"] * 6
        batches12 = ["B1", "B2"] * 6
        mu_vec = np.geomspace(15.0, 600.0, n_genes)[:, None]
        theta = 2.5
        c_prim = rng.negative_binomial(
            theta, theta / (theta + mu_vec), size=(n_genes, n_donors)
        ).astype(np.int64)
        c_prim[:15, 6:] *= 4
        c_prim[15:30, :6] *= 4

        _, _, c_cnt1, _, _ = _canonical_csr_blocks_matrix_fingerprints(
            [sp.csr_matrix(c_prim.T)], [f"S{i}" for i in range(n_donors)], genes
        )
        _, _, c_cnt_half, _, _ = _canonical_csr_blocks_matrix_fingerprints(
            [sp.csr_matrix((0.5 * c_prim).T)], [f"H{i}" for i in range(n_donors)], genes
        )
        assert c_cnt1 == c_cnt_half

        p_expr, p_meta = _write_bulk_pair_for_stage2(
            data_dir,
            "prim",
            c_prim,
            [f"P{i}" for i in range(n_donors)],
            genes,
            [f"PD{i:02d}" for i in range(n_donors)],
            arms12,
            batches12,
        )

        # Build attacks 1-6 on 80x12
        m_1cell = c_prim + 250
        m_1cell[0, 0] += 1
        a1_e, a1_m = _write_bulk_pair_for_stage2(
            data_dir,
            "a1_1cell",
            m_1cell,
            [f"A1S{i}" for i in range(n_donors)],
            genes,
            [f"A1D{i:02d}" for i in range(n_donors)],
            arms12,
            batches12,
        )
        m_2x1c = 2 * c_prim + 250
        m_2x1c[0, 0] += 1
        a2_e, a2_m = _write_bulk_pair_for_stage2(
            data_dir,
            "a2_2x1c",
            m_2x1c,
            [f"A2S{i}" for i in range(n_donors)],
            genes,
            [f"A2D{i:02d}" for i in range(n_donors)],
            arms12,
            batches12,
        )
        cg = rng.integers(50, 500, size=(n_genes, 1), dtype=np.int64)
        m_cg1c = c_prim + cg
        m_cg1c[0, 0] += 1
        a3_e, a3_m = _write_bulk_pair_for_stage2(
            data_dir,
            "a3_cg1c",
            m_cg1c,
            [f"A3S{i}" for i in range(n_donors)],
            genes,
            [f"A3D{i:02d}" for i in range(n_donors)],
            arms12,
            batches12,
        )
        a4_e, a4_m = _write_bulk_pair_for_stage2(
            data_dir,
            "a4_drop1g",
            (c_prim + 250)[1:, :],
            [f"A4S{i}" for i in range(n_donors)],
            genes[1:],
            [f"A4D{i:02d}" for i in range(n_donors)],
            arms12,
            batches12,
        )
        a5_e, a5_m = _write_bulk_pair_for_stage2(
            data_dir,
            "a5_drop1s",
            (c_prim + 250)[:, 1:],
            [f"A5S{i}" for i in range(n_donors - 1)],
            genes,
            [f"A5D{i:02d}" for i in range(n_donors - 1)],
            arms12[1:],
            batches12[1:],
        )
        ad.AnnData(
            X=sp.csr_matrix(m_1cell.T.astype(np.int32)),
            obs=pd.DataFrame(
                {
                    "donor_id": [f"A6D{i:02d}" for i in range(n_donors)],
                    "arm": arms12,
                    "batch": batches12,
                },
                index=[f"A6S{i}" for i in range(n_donors)],
            ),
            var=pd.DataFrame(index=genes),
        ).write_h5ad(data_dir / "a6_h5_1cell.h5ad")
        pd.DataFrame(
            {
                "sample_id": [f"A6S{i}" for i in range(n_donors)],
                "donor_id": [f"A6D{i:02d}" for i in range(n_donors)],
                "arm": arms12,
                "batch": batches12,
            }
        ).to_csv(data_dir / "a6_meta.csv", index=False)

        # Attack 7: drop 1/8 sample with ZERO shift (seed 22, n=4/arm)
        rng22 = np.random.default_rng(22)
        c8 = rng22.negative_binomial(theta, theta / (theta + mu_vec), size=(n_genes, 8)).astype(
            np.int64
        )
        c8[:15, 4:] *= 4
        c8[15:30, :4] *= 4
        arms8 = ["ctrl"] * 4 + ["stim"] * 4
        batches8 = ["B1", "B2"] * 4
        p8_e, p8_m = _write_bulk_pair_for_stage2(
            data_dir,
            "p8",
            c8,
            [f"P8S{i}" for i in range(8)],
            genes,
            [f"P8D{i:02d}" for i in range(8)],
            arms8,
            batches8,
        )
        d7_e, d7_m = _write_bulk_pair_for_stage2(
            data_dir,
            "d7_zero",
            c8[:, 1:],
            [f"D7S{i}" for i in range(7)],
            genes,
            [f"D7D{i:02d}" for i in range(7)],
            arms8[1:],
            batches8[1:],
        )

        # Attack 8: scRNA H5AD vs own donor-pseudobulk CSV + 250, plus genuine independent scRNA
        sc1_e, sc1_pb, _sc1_d, sc1_arms, sc_genes = _seed_scrna_h5ad_with_pseudobulk(
            data_dir, stem="sc1", donor_prefix="SC1D", seed=301
        )
        sc1_pb_e, sc1_pb_m = _write_bulk_pair_for_stage2(
            data_dir,
            "sc1_pb250",
            sc1_pb + 250,
            [f"PB1S{i}" for i in range(12)],
            sc_genes,
            [f"PB1D{i:02d}" for i in range(12)],
            sc1_arms,
            batches12,
        )
        sc2_e, _, _, _, _ = _seed_scrna_h5ad_with_pseudobulk(
            data_dir, stem="sc2_indep", donor_prefix="SC2D", seed=909
        )

        # Genuine independent bulk cohort
        rng_ind = np.random.default_rng(4242)
        c_ind = rng_ind.negative_binomial(
            theta, theta / (theta + mu_vec), size=(n_genes, n_donors)
        ).astype(np.int64)
        c_ind[:15, 6:] *= 4
        c_ind[15:30, :6] *= 4
        ind_e, ind_m = _write_bulk_pair_for_stage2(
            data_dir,
            "indep_bulk",
            c_ind,
            [f"IS{i}" for i in range(n_donors)],
            genes,
            [f"ID{i:02d}" for i in range(n_donors)],
            arms12,
            batches12,
        )

        priv_a, pub_a = generate_ed25519_keypair()
        priv_r, pub_r = generate_ed25519_keypair()
        sa = TrustedSigner(key_id="ka", subject_id="alice", role="author", public_key_pem=pub_a)
        sr = TrustedSigner(key_id="kr", subject_id="bob", role="reviewer", public_key_pem=pub_r)
        init_trust_store(ws, [sa, sr])

        ctrl = DevHarnessMcpController(ws)
        try:
            ctrl.call_tool("session_open", {"session_id": "sp11", "title": "P11L3"})
            _, prim_r = _approve_and_run_confirmatory_mcp(
                ctrl,
                session_id="sp11",
                aim_id="a_prim",
                params={
                    "expression": p_expr,
                    "metadata": p_meta,
                    "formula": "~ arm + batch",
                    "target_term": "arm",
                },
                sa=sa,
                priv_a=priv_a,
                sr=sr,
                priv_r=priv_r,
            )
            assert prim_r is not None and prim_r["ok"] is True
            assert len(prim_r["payload"]["input_matrix_feature_sketch"]) > 0
            assert len(prim_r["payload"]["input_matrix_sample_sketch"]) > 0

            for aid, expr, meta in (
                ("a_1c", a1_e, a1_m),
                ("a_2x1c", a2_e, a2_m),
                ("a_cg1c", a3_e, a3_m),
                ("a_drop1g", a4_e, a4_m),
                ("a_drop1s", a5_e, a5_m),
                ("a_h5_1c", "data/a6_h5_1cell.h5ad", "data/a6_meta.csv"),
            ):
                _, ext_r = _approve_and_run_confirmatory_mcp(
                    ctrl,
                    session_id="sp11",
                    aim_id=aid,
                    params={
                        "expression": expr,
                        "metadata": meta,
                        "formula": "~ arm + batch",
                        "target_term": "arm",
                    },
                    sa=sa,
                    priv_a=priv_a,
                    sr=sr,
                    priv_r=priv_r,
                )
                assert ext_r is not None and ext_r["ok"] is True, (aid, ext_r)
                rev = ctrl.ops.run_critic_review(
                    session_id="sp11",
                    aim_id="a_prim",
                    run_id=prim_r["run_id"],
                    table_id=prim_r["payload"]["table_id"],
                    external_table_id=ext_r["payload"]["table_id"],
                    claim_type="differential_expression",
                    requested_tier="L3",
                )
                assert rev["verdict"] == "VETO", (aid, rev)
                _assert_retired(rev, _SHARED_EXPRESSION)
                assert rev["corroboration"] is None

            # Attack 7: drop 1/8 zero-shift VETOed
            _, p8_r = _approve_and_run_confirmatory_mcp(
                ctrl,
                session_id="sp11",
                aim_id="a_p8",
                params={
                    "expression": p8_e,
                    "metadata": p8_m,
                    "formula": "~ arm + batch",
                    "target_term": "arm",
                },
                sa=sa,
                priv_a=priv_a,
                sr=sr,
                priv_r=priv_r,
            )
            _, d7_r = _approve_and_run_confirmatory_mcp(
                ctrl,
                session_id="sp11",
                aim_id="a_d7",
                params={
                    "expression": d7_e,
                    "metadata": d7_m,
                    "formula": "~ arm + batch",
                    "target_term": "arm",
                },
                sa=sa,
                priv_a=priv_a,
                sr=sr,
                priv_r=priv_r,
            )
            assert p8_r is not None and d7_r is not None
            rev_d7 = ctrl.ops.run_critic_review(
                session_id="sp11",
                aim_id="a_p8",
                run_id=p8_r["run_id"],
                table_id=p8_r["payload"]["table_id"],
                external_table_id=d7_r["payload"]["table_id"],
                claim_type="differential_expression",
                requested_tier="L3",
            )
            assert rev_d7["verdict"] == "VETO"
            _assert_retired(rev_d7, _SHARED_EXPRESSION)
            assert rev_d7["corroboration"] is None

            # Attack 8: scRNA H5AD vs own donor-pseudobulk CSV + 250 VETOed
            _, sc1_r = _approve_and_run_confirmatory_mcp(
                ctrl,
                session_id="sp11",
                aim_id="a_sc1",
                kernel_id="scrna_pseudobulk_dreamlet",
                design_regime="two_arm_donor_pseudobulk",
                params={
                    "expression": sc1_e,
                    "condition_column": "arm",
                    "numerator": "stim",
                    "denominator": "ctrl",
                    "unit_column": "donor_id",
                },
                sa=sa,
                priv_a=priv_a,
                sr=sr,
                priv_r=priv_r,
            )
            _, sc1_pb_r = _approve_and_run_confirmatory_mcp(
                ctrl,
                session_id="sp11",
                aim_id="a_sc1_pb",
                params={
                    "expression": sc1_pb_e,
                    "metadata": sc1_pb_m,
                    "formula": "~ arm + batch",
                    "target_term": "arm",
                },
                sa=sa,
                priv_a=priv_a,
                sr=sr,
                priv_r=priv_r,
            )
            assert sc1_r is not None and sc1_pb_r is not None
            rev_sc_pb = ctrl.ops.run_critic_review(
                session_id="sp11",
                aim_id="a_sc1",
                run_id=sc1_r["run_id"],
                table_id=sc1_r["payload"]["table_id"],
                external_table_id=sc1_pb_r["payload"]["table_id"],
                claim_type="differential_expression",
                requested_tier="L3",
            )
            assert rev_sc_pb["verdict"] == "VETO", rev_sc_pb
            _assert_retired(rev_sc_pb, _SHARED_EXPRESSION)
            assert rev_sc_pb["corroboration"] is None

            # Independent bulk and scRNA controls must both pass the diagnostic.
            _, ind_r = _approve_and_run_confirmatory_mcp(
                ctrl,
                session_id="sp11",
                aim_id="a_ind",
                params={
                    "expression": ind_e,
                    "metadata": ind_m,
                    "formula": "~ arm + batch",
                    "target_term": "arm",
                },
                sa=sa,
                priv_a=priv_a,
                sr=sr,
                priv_r=priv_r,
            )
            _, sc2_r = _approve_and_run_confirmatory_mcp(
                ctrl,
                session_id="sp11",
                aim_id="a_sc2",
                kernel_id="scrna_pseudobulk_dreamlet",
                design_regime="two_arm_donor_pseudobulk",
                params={
                    "expression": sc2_e,
                    "condition_column": "arm",
                    "numerator": "stim",
                    "denominator": "ctrl",
                    "unit_column": "donor_id",
                },
                sa=sa,
                priv_a=priv_a,
                sr=sr,
                priv_r=priv_r,
            )
            assert ind_r is not None and sc2_r is not None
            rev_ind = ctrl.ops.run_critic_review(
                session_id="sp11",
                aim_id="a_prim",
                run_id=prim_r["run_id"],
                table_id=prim_r["payload"]["table_id"],
                external_table_id=ind_r["payload"]["table_id"],
                claim_type="differential_expression",
                requested_tier="L3",
            )
            _check_replication(ctrl, "sp11", prim_r, ind_r, rev_ind, family_size=n_genes)
            rev_sc_ind = ctrl.ops.run_critic_review(
                session_id="sp11",
                aim_id="a_sc1",
                run_id=sc1_r["run_id"],
                table_id=sc1_r["payload"]["table_id"],
                external_table_id=sc2_r["payload"]["table_id"],
                claim_type="differential_expression",
                requested_tier="L3",
            )
            _check_replication(ctrl, "sp11", sc1_r, sc2_r, rev_sc_ind, family_size=len(sc_genes))
            _seal_l1(ctrl, "sp11", "a_prim", prim_r["run_id"])
            _seal_l1(ctrl, "sp11", "a_sc1", sc1_r["run_id"])
            assert ctrl.ledger.verify_chain()[0] is True
        finally:
            ctrl.close()


def test_stage2_apfs_case_isolation_staggered_e5_pii_sanitize_critic_and_pq() -> None:
    """Close #149 P1-1/P1-2/P2-1/P2-6, #148 P2 #1, #150 P0 #6.1 intake, and #151 P1-4."""
    from datetime import UTC, datetime

    from devharness.custody.canonical import canonical_json_bytes
    from devharness.interfaces.workspace_ops import (
        WorkspaceKernelService,
        sanitize_finite_value,
    )

    # 1. #149 P2-1: sanitize_finite_value converts ndarray/Timestamp/bytes/NaN/Inf cleanly
    raw_obj = {
        "arr": np.array([1.0, float("nan"), float("inf")]),
        "tup": (np.int64(7), np.bool_(True)),
        "ts": pd.Timestamp("2026-01-02T03:04:05Z"),
        "nat": pd.NaT,
        "dt": datetime(2026, 1, 2, tzinfo=UTC),
        "utf8": b"hello",
        "bin": b"\xff\xfe\x00",
    }
    sanitized = sanitize_finite_value(raw_obj)
    serialized = canonical_json_bytes(sanitized)
    parsed = parse_strict_json(serialized)
    assert isinstance(parsed, dict)
    assert parsed["arr"] == [1.0, None, None]
    assert parsed["tup"] == [7, True]
    assert parsed["nat"] is None
    assert parsed["utf8"] == "hello"
    assert str(parsed["bin"]).startswith("base64:")

    # 2. #151 P1-4: _has_non_finite_stats rejects inverted p_value > q_value
    assert WorkspaceKernelService._has_non_finite_stats(
        [{"feature_id": "G1", "effect": 2.0, "p_value": 0.90, "q_value": 0.001}]
    )
    assert WorkspaceKernelService._has_non_finite_stats(
        [{"feature_id": "G1", "effect": 2.0, "p_value": 0.02, "q_value": 0.001}]
    )
    assert not WorkspaceKernelService._has_non_finite_stats(
        [{"feature_id": "G1", "effect": 2.0, "p_value": 0.001, "q_value": 0.02}]
    )

    with tempfile.TemporaryDirectory(prefix="dh_s2_misc_") as td:
        ws = Path(td).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        cp, mp = _setup_counts_and_meta(ws / "data")
        priv_a, pub_a = generate_ed25519_keypair()
        priv_r, pub_r = generate_ed25519_keypair()
        sa = TrustedSigner(key_id="ka", subject_id="alice", role="author", public_key_pem=pub_a)
        sr = TrustedSigner(key_id="kr", subject_id="bob", role="reviewer", public_key_pem=pub_r)
        init_trust_store(ws, [sa, sr])

        ctrl = DevHarnessMcpController(ws)
        try:
            ctrl.call_tool("session_open", {"session_id": "s_a", "title": "SessionA"})
            ctrl.call_tool("session_open", {"session_id": "s_b", "title": "SessionB"})

            # 3. #149 P1-1: case-insensitive managed-state paths blocked on APFS
            for bad_case in (
                ".DEVHARNESS-DAEMON/devharness.sqlite3",
                ".DevHarness-Daemon/outputs/foo.parquet",
                ".DEVHARNESS-POLICY.JSON",
                ".DevHarness-Trust/signers.json",
            ):
                with pytest.raises(PermissionError, match="managed custody"):
                    ctrl.ops.resolve_ws_path(bad_case)

            # 4. #149 P1-2: session-scoped studio_uploads isolation in resolve_ws_path
            uploads_root = (ws / ".devharness-daemon" / "studio_uploads").resolve()
            (uploads_root / "s_a").mkdir(mode=0o700, parents=True, exist_ok=True)
            sa_file = uploads_root / "s_a" / "secret_a.csv"
            sa_file.write_text("a,b\n1,2\n", encoding="utf-8")
            ops_up = WorkspaceKernelService(
                workspace=ws,
                ledger=ctrl.ledger,
                dag=ctrl.dag,
                outputs_dir=ws / ".devharness-daemon" / "outputs",
                allowed_input_managed_dirs=(uploads_root,),
            )
            rel_sa = ".devharness-daemon/studio_uploads/s_a/secret_a.csv"
            assert ops_up.resolve_ws_path(rel_sa, allow_managed_inputs=True, session_id="s_a") == (
                sa_file.resolve()
            )
            with pytest.raises(PermissionError, match="managed custody"):
                ops_up.resolve_ws_path(rel_sa, allow_managed_inputs=True, session_id="s_b")
            with pytest.raises(PermissionError, match="managed custody"):
                ops_up.resolve_ws_path(rel_sa, allow_managed_inputs=True, session_id="_workspace")

            # 5. #150 P0 #6.1: case-insensitive & expanded SENSITIVE_ID_COLUMNS + numeric IDs
            pii_df = pd.DataFrame(
                {
                    "Patient_ID": ["PAT_CAPS_991"],
                    "MRN": [55443322],
                    "donor_id": [10042],
                    "dob": ["1979-03-15"],
                    "date_of_birth": ["1980-05-12"],
                    "specimen_id": ["SPEC_771"],
                    "patient_name": ["Jane Doe"],
                }
            )
            ctrl.ops.record_sensitive_ids_from_df(pii_df)
            recorded_priv = set(ctrl.ledger.list_private_identifiers())
            for expected_id in (
                "PAT_CAPS_991",
                "55443322",
                "10042",
                "1979-03-15",
                "1980-05-12",
                "SPEC_771",
                "Jane Doe",
            ):
                assert expected_id in recorded_priv, (expected_id, recorded_priv)

            # 6. #148 P2 #1: staggered single-approval does not persist; revoked/stale fails E5
            propose_aim(
                ctrl.ledger,
                session_id="s_a",
                aim_id="a_stag",
                kind="bulk_de",
                question="Staggered approval test",
                estimand="log2FC",
                claim_type="differential_expression",
                definition={},
            )
            transition_aim(ctrl.ledger, session_id="s_a", aim_id="a_stag", target_state="E1")
            frozen = ctrl.executor.freeze_plan(
                ExecutionRequest(
                    session_id="s_a",
                    branch_id="s_a:main",
                    aim_id="a_stag",
                    execution_lane="tier1_curated",
                    kernel_id="bulk_de",
                    purpose="confirmatory",
                    operator_acknowledged_l1=True,
                    parameters={
                        "expression": str(cp),
                        "metadata": str(mp),
                        "formula": "~ arm + batch",
                        "target_term": "arm",
                    },
                )
            )
            with ctrl.ledger.transaction() as c:
                rev_before = int(
                    c.execute("SELECT revision FROM sessions WHERE session_id = 's_a'").fetchone()[
                        "revision"
                    ]
                )
            app1 = sign_approval(
                build_approval_payload(
                    plan_sha256=frozen["plan_sha256"],
                    plan_id=frozen["plan_id"],
                    session_id="s_a",
                    revision=rev_before,
                    signer=sa,
                ),
                priv_a,
            ).model_dump(mode="json")
            with pytest.raises(PermissionError, match="dual distinct-signer"):
                ctrl.ops.transition_aim_with_approvals(
                    session_id="s_a",
                    aim_id="a_stag",
                    target_state="E5",
                    plan_id=frozen["plan_id"],
                    approval=app1,
                )
            # Atomic rollback: 0 approval rows persisted on failed E5!
            with ctrl.ledger.transaction() as c:
                cnt_after_fail = int(
                    c.execute(
                        "SELECT COUNT(*) FROM approvals WHERE plan_id = ?", (frozen["plan_id"],)
                    ).fetchone()[0]
                )
            assert cnt_after_fail == 0

            # Even if app1 was recorded on a non-E5 step, rev bump + revoking alice blocks E5!
            ctrl.ops.transition_aim_with_approvals(
                session_id="s_a",
                aim_id="a_stag",
                target_state="E2",
                plan_id=frozen["plan_id"],
                approval=app1,
            )
            # Bump revision via artifact registration and revoke alice from trust store
            ctrl.ledger.register_artifact(
                artifact_id="art_bump_rev",
                session_id="s_a",
                relative_path="data/counts.csv",
                sha256=sha256_file(cp),
                fmt="csv",
                measurement_class="raw_integer_counts",
                count_1_verified=True,
                tainted_noncount=False,
                privacy_class="public",
                source_lane="intake",
                metadata={},
            )
            init_trust_store(ws, [sr], overwrite=True)
            with ctrl.ledger.transaction() as c:
                rev_after = int(
                    c.execute("SELECT revision FROM sessions WHERE session_id = 's_a'").fetchone()[
                        "revision"
                    ]
                )
            assert rev_after > rev_before
            app2 = sign_approval(
                build_approval_payload(
                    plan_sha256=frozen["plan_sha256"],
                    plan_id=frozen["plan_id"],
                    session_id="s_a",
                    revision=rev_after,
                    signer=sr,
                ),
                priv_r,
            ).model_dump(mode="json")
            with pytest.raises(PermissionError, match="currently trusted signers"):
                ctrl.ops.transition_aim_with_approvals(
                    session_id="s_a",
                    aim_id="a_stag",
                    target_state="E5",
                    plan_id=frozen["plan_id"],
                    approval=app2,
                )

            # 7. #149 P2-6: run_critic_review rejects nonexistent or cross-session aim_id
            exp_run = ctrl.executor.execute_tier1(
                ExecutionRequest(
                    session_id="s_a",
                    branch_id="s_a:main",
                    aim_id="a_stag",
                    execution_lane="tier1_curated",
                    kernel_id="bulk_de",
                    purpose="exploratory",
                    parameters={
                        "expression": str(cp),
                        "metadata": str(mp),
                        "formula": "~ arm + batch",
                        "target_term": "arm",
                    },
                )
            )
            assert exp_run.status == "completed"
            propose_aim(
                ctrl.ledger,
                session_id="s_b",
                aim_id="aim_only_in_b",
                kind="bulk_de",
                question="Other session aim",
                estimand="log2FC",
                claim_type="differential_expression",
                definition={},
            )
            for bad_aim in ("nonexistent_aim_xyz", "aim_only_in_b"):
                with pytest.raises(KeyError, match="Unknown aim_id"):
                    ctrl.ops.run_critic_review(
                        session_id="s_a",
                        aim_id=bad_aim,
                        run_id=exp_run.run_id,
                        claim_type="differential_expression",
                        requested_tier="L1",
                    )
            assert ctrl.ledger.verify_chain()[0] is True
        finally:
            ctrl.close()


def test_audit_g3_cross_branch_isolation_and_twophase_harvest() -> None:
    """Retired-tail/sibling run & artifact isolation (Tier 1 & Tier 2) and two-phase harvest."""
    with tempfile.TemporaryDirectory(prefix="dh_g3_cross_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        cp, mp = _setup_counts_and_meta(ws)

        def _register_out_handler(
            *,
            aid: str,
            rel_name: str,
            parent_aid: str | None = None,
            extra_inputs: list[str] | None = None,
        ) -> dict[str, Any]:
            out_dir = ws / ".devharness-daemon" / "outputs"
            out_dir.mkdir(parents=True, exist_ok=True)
            out_p = out_dir / rel_name
            out_p.write_text("gene,s1\nG1,10\n", encoding="utf-8")
            ctrl.ledger.register_artifact(
                artifact_id=aid,
                session_id="s1",
                relative_path=f".devharness-daemon/outputs/{rel_name}",
                sha256=sha256_file(out_p),
                fmt="csv",
                measurement_class="derived_result",
                count_1_verified=False,
                tainted_noncount=True,
                privacy_class="public",
                source_lane="tier1_curated",
                metadata={"n_rows": 1},
                parents=((parent_aid, "derived"),) if parent_aid else (),
            )
            res: dict[str, Any] = {"table_id": aid}
            if extra_inputs is not None:
                res["input_artifact_ids"] = extra_inputs
            elif parent_aid is not None:
                res["input_artifact_ids"] = [parent_aid]
            return res

        ctrl = DevHarnessMcpController(ws)
        try:
            sid = "s1"
            ctrl.ledger.create_session(
                session_id=sid, title="G3 Cross", workspace_mode="public_only"
            )
            ctrl.ledger.register_artifact(
                artifact_id="intake_cnt",
                session_id=sid,
                relative_path="data/counts.csv",
                sha256=sha256_file(cp),
                fmt="csv",
                measurement_class="raw_integer_counts",
                count_1_verified=True,
                tainted_noncount=False,
                privacy_class="public",
                source_lane="intake",
                metadata={},
            )
            ctrl.ledger.register_artifact(
                artifact_id="intake_meta",
                session_id=sid,
                relative_path="data/meta.csv",
                sha256=sha256_file(mp),
                fmt="csv",
                measurement_class="metadata_only",
                count_1_verified=False,
                tainted_noncount=True,
                privacy_class="public",
                source_lane="intake",
                metadata={},
            )

            mode_box: dict[str, Any] = {"step": "r1"}

            def _t1_handler(**_kw: object) -> dict[str, Any]:
                step = str(mode_box["step"])
                if step == "r1":
                    return _register_out_handler(
                        aid="a1", rel_name="a1.csv", parent_aid="intake_cnt"
                    )
                if step == "r2":
                    return _register_out_handler(aid="a2", rel_name="a2.csv", parent_aid="a1")
                if step == "rsib":
                    return _register_out_handler(
                        aid="a_sib", rel_name="a_sib.csv", parent_aid="intake_cnt"
                    )
                if step == "return_bad_input":
                    return {"table_id": "t_bad", "input_artifact_ids": ["a2"]}
                return {"ok": True, "input_artifact_ids": ["a1"]}

            mock_oci = MagicMock(spec=OciEngine)
            mock_oci.engine = "docker"
            executor = RuntimeExecutor(
                workspace=ws,
                ledger=ctrl.ledger,
                dag=ctrl.dag,
                policy=ctrl.policy,
                tier1_handlers={"bulk_de": _t1_handler, "meta_analysis": _t1_handler},
                oci_engine_factory=lambda: mock_oci,
            )

            # r1(a1) -> r2(a2) on s1:main; also sibling s1:sib with r_sib(a_sib)
            r1 = executor.execute_tier1(
                ExecutionRequest(
                    session_id=sid,
                    branch_id=f"{sid}:main",
                    execution_lane="tier1_curated",
                    kernel_id="bulk_de",
                    purpose="exploratory",
                    input_artifact_ids=("intake_cnt",),
                )
            )
            assert r1.status == "completed"
            mode_box["step"] = "r2"
            r2 = executor.execute_tier1(
                ExecutionRequest(
                    session_id=sid,
                    branch_id=f"{sid}:main",
                    parent_run_id=r1.run_id,
                    execution_lane="tier1_curated",
                    kernel_id="bulk_de",
                    purpose="exploratory",
                    input_artifact_ids=("a1",),
                    parameters={"expression": "a1"},
                )
            )
            assert r2.status == "completed"

            fork_branch(
                ctrl.ledger,
                ctrl.dag,
                session_id=sid,
                branch_id=f"{sid}:sib",
                parent_branch_id=f"{sid}:main",
                title="Sibling",
                from_run_id=r1.run_id,
                from_artifact_ids=("a1",),
                reason="sibling explore",
            )
            mode_box["step"] = "rsib"
            r_sib = executor.execute_tier1(
                ExecutionRequest(
                    session_id=sid,
                    branch_id=f"{sid}:sib",
                    parent_run_id=r1.run_id,
                    execution_lane="tier1_curated",
                    kernel_id="bulk_de",
                    purpose="exploratory",
                    input_artifact_ids=("intake_cnt",),
                )
            )
            assert r_sib.status == "completed"

            # Backtrack s1:main at (r1, [a1]) -> s1:clean (retiring s1:main)
            backtrack_branch(
                ctrl.ledger,
                ctrl.dag,
                session_id=sid,
                source_branch_id=f"{sid}:main",
                new_branch_id=f"{sid}:clean",
                title="Clean branch",
                from_run_id=r1.run_id,
                from_artifact_ids=("a1",),
                retire_source=True,
                reason="drop r2",
            )

            # Allowed on s1:clean: r1 / a1 / intake_cnt
            mode_box["step"] = "clean_ok"
            propose_aim(
                ctrl.ledger,
                session_id=sid,
                aim_id="a_clean",
                kind="bulk_de",
                question="Clean",
                estimand="log2FC",
                claim_type="differential_expression",
                definition={},
                branch_id=f"{sid}:clean",
            )
            ok_clean = executor.execute_tier1(
                ExecutionRequest(
                    session_id=sid,
                    branch_id=f"{sid}:clean",
                    aim_id="a_clean",
                    parent_run_id=r1.run_id,
                    execution_lane="tier1_curated",
                    kernel_id="bulk_de",
                    purpose="exploratory",
                    input_artifact_ids=("a1", "intake_cnt"),
                    parameters={"expression": "a1", "metadata": "intake_meta"},
                )
            )
            assert ok_clean.status == "completed"

            # Rejected on s1:clean: r2, r_sib, bogus run_id across freeze_plan, tier1, tier2
            for bad_run in (r2.run_id, r_sib.run_id, "run-nonexistent"):
                req_bad_run = ExecutionRequest(
                    session_id=sid,
                    branch_id=f"{sid}:clean",
                    aim_id="a_clean",
                    parent_run_id=bad_run,
                    execution_lane="tier1_curated",
                    kernel_id="bulk_de",
                    purpose="exploratory",
                )
                with pytest.raises(PermissionError, match="not visible"):
                    executor.freeze_plan(req_bad_run)
                with pytest.raises(PermissionError, match="not visible"):
                    executor.execute_tier1(req_bad_run)
                with pytest.raises(PermissionError, match="not visible"):
                    executor.execute_tier2_oci(
                        ExecutionRequest(
                            session_id=sid,
                            branch_id=f"{sid}:clean",
                            parent_run_id=bad_run,
                            execution_lane="tier2_exploratory",
                            kernel_id="exploratory_python",
                            purpose="exploratory",
                            inline_code="print(1)",
                        )
                    )

            # Rejected on s1:clean: a2 (retired tail) and a_sib (sibling) via inputs & params
            for bad_aid in ("a2", "a_sib"):
                with pytest.raises(PermissionError, match="not visible"):
                    executor.freeze_plan(
                        ExecutionRequest(
                            session_id=sid,
                            branch_id=f"{sid}:clean",
                            aim_id="a_clean",
                            execution_lane="tier1_curated",
                            kernel_id="bulk_de",
                            purpose="exploratory",
                            input_artifact_ids=(bad_aid,),
                        )
                    )
                with pytest.raises(PermissionError, match="not visible"):
                    executor.execute_tier1(
                        ExecutionRequest(
                            session_id=sid,
                            branch_id=f"{sid}:clean",
                            execution_lane="tier1_curated",
                            kernel_id="bulk_de",
                            purpose="exploratory",
                            parameters={"expression": bad_aid},
                        )
                    )
                with pytest.raises(PermissionError, match="not visible"):
                    executor.execute_tier1(
                        ExecutionRequest(
                            session_id=sid,
                            branch_id=f"{sid}:clean",
                            execution_lane="tier1_curated",
                            kernel_id="meta_analysis",
                            purpose="exploratory",
                            parameters={"study_tables": [bad_aid]},
                        )
                    )
                with pytest.raises(PermissionError, match="not visible"):
                    executor.execute_tier1(
                        ExecutionRequest(
                            session_id=sid,
                            branch_id=f"{sid}:clean",
                            execution_lane="tier1_curated",
                            kernel_id="bulk_de",
                            purpose="exploratory",
                            parameters={"expression": f".devharness-daemon/outputs/{bad_aid}.csv"},
                        )
                    )
                with pytest.raises(PermissionError, match="not visible"):
                    executor.execute_tier2_oci(
                        ExecutionRequest(
                            session_id=sid,
                            branch_id=f"{sid}:clean",
                            execution_lane="tier2_exploratory",
                            kernel_id="exploratory_python",
                            purpose="exploratory",
                            input_artifact_ids=(bad_aid,),
                            inline_code="print(1)",
                        )
                    )

            # Handler returning invisible input_artifact_ids in payload fails BEFORE _record_run
            mode_box["step"] = "return_bad_input"
            dag_head_before = ctrl.dag.head()
            with pytest.raises(PermissionError, match="not visible"):
                executor.execute_tier1(
                    ExecutionRequest(
                        session_id=sid,
                        branch_id=f"{sid}:clean",
                        execution_lane="tier1_curated",
                        kernel_id="bulk_de",
                        purpose="exploratory",
                    )
                )
            assert ctrl.dag.head() == dag_head_before

            # Two-phase harvest: a_ok.csv + z_evil.plotly.json leaves 0 files & 0 artifacts rows
            with ctrl.ledger.transaction() as conn:
                art_count_before = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM artifacts WHERE session_id = ?", (sid,)
                    ).fetchone()[0]
                )
            with tempfile.TemporaryDirectory(prefix="dh_harv_2ph_") as hdir:
                hp = Path(hdir)
                (hp / "a_ok.csv").write_text("col\n1\n", encoding="utf-8")
                (hp / "z_evil.plotly.json").write_text(
                    json.dumps(
                        {
                            "data": [
                                {
                                    "type": "scatter",
                                    "x": [1],
                                    "y": [2],
                                    "hovertemplate": "<script>alert(1)</script>",
                                }
                            ],
                            "layout": {"title": {"text": "Bad"}},
                        }
                    ),
                    encoding="utf-8",
                )
                bad_run_id = "run-harv-atomic-1"
                with pytest.raises(ValueError, match="Invalid harvested Plotly"):
                    executor._register_harvested_outputs(
                        run_id=bad_run_id,
                        session_id=sid,
                        harvest_dir=hp,
                        branch_id=f"{sid}:clean",
                    )
                assert not (ws / ".devharness-daemon" / "tier2_outputs" / bad_run_id).exists()

            with tempfile.TemporaryDirectory(prefix="dh_harv_many_") as hdir_many:
                hp_many = Path(hdir_many)
                for idx in range(257):
                    (hp_many / f"f_{idx:03d}.txt").write_text("x", encoding="utf-8")
                many_run_id = "run-harv-many-1"
                with pytest.raises(ValueError, match="256 file limit"):
                    executor._register_harvested_outputs(
                        run_id=many_run_id,
                        session_id=sid,
                        harvest_dir=hp_many,
                        branch_id=f"{sid}:clean",
                    )
                assert not (ws / ".devharness-daemon" / "tier2_outputs" / many_run_id).exists()

            with ctrl.ledger.transaction() as conn:
                art_count_after = int(
                    conn.execute(
                        "SELECT COUNT(*) FROM artifacts WHERE session_id = ?", (sid,)
                    ).fetchone()[0]
                )
            assert art_count_after == art_count_before
            assert ctrl.ledger.verify_chain()[0] is True
            assert ctrl.dag.verify_root()[0] is True
        finally:
            ctrl.close()
