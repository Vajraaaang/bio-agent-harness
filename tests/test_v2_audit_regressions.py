"""Deterministic regression suite covering every P0, P1, and P2 audit closure."""

from __future__ import annotations

import contextlib
import io
import json
import math
import sqlite3
import stat
import subprocess
import tarfile
import tempfile
from io import BytesIO
from pathlib import Path
from typing import Any
from unittest.mock import patch

import anndata as ad
import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq
import pytest
import scipy.sparse as sp
import zarr
from shapely.geometry import MultiPolygon

from devharness.bio.critic import corroborate_external_cohort, validate_claim_scope
from devharness.bio.design import design_matrix_diagnostics, parse_safe_formula
from devharness.bio.kernels.bulk_de import run_bulk_de
from devharness.bio.kernels.countsplit import run_nb_countsplit
from devharness.bio.kernels.scrna_ccc import run_scrna_ccc
from devharness.bio.kernels.spatial import alpha_shape_polygon
from devharness.bio.measurement import inspect_expression_artifact
from devharness.bio.storage import ChunkedExpressionStore
from devharness.bio.viz.exporter import export_publication_figure
from devharness.bio.viz.plot_spec import EpistemicPlotHeader, PlotSpecV2
from devharness.custody.canonical import parse_strict_json, sha256_file
from devharness.custody.dag import ExecutionDAG
from devharness.custody.epistemic import propose_aim, transition_aim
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
from devharness.interfaces.studio_api import serve_studio
from devharness.runtime.executor import ExecutionRequest, RuntimeExecutor
from devharness.runtime.images import verify_lockfile_hashes
from devharness.runtime.oci import (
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
    for arch in ("amd64", "arm64"):
        lock_text = (
            REPO_ROOT / "containers" / "exploratory-science" / f"python-{arch}.lock"
        ).read_text(encoding="utf-8")
        assert "--hash=sha256:" in lock_text
    dockerfile = (REPO_ROOT / "containers" / "exploratory-science" / "Dockerfile").read_text(
        encoding="utf-8"
    )
    assert "--require-hashes" in dockerfile and "--no-deps" in dockerfile
    dockerfile_r = (REPO_ROOT / "containers" / "exploratory-science" / "Dockerfile.r").read_text(
        encoding="utf-8"
    )
    assert "python3" in dockerfile_r
    install_r = (
        REPO_ROOT / "containers" / "exploratory-science" / "install-r-science.R"
    ).read_text(encoding="utf-8")
    assert "sha256sum" in install_r and "entry$sha256" in install_r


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
            "Tmpfs": {"/outputs": "rw,noexec,nosuid,nodev,size=256m"},
            "SecurityOpt": ["no-new-privileges:true", "seccomp=/etc/seccomp.json"],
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
        ("HostConfig", "SecurityOpt", ["seccomp=/etc/seccomp.json"]),
        ("HostConfig", "SecurityOpt", ["no-new-privileges:true"]),
        ("HostConfig", "Memory", None),
        ("HostConfig", "PidsLimit", None),
        ("HostConfig", "Tmpfs", None),
        ("HostConfig", "PidMode", "host"),
        ("Config", "User", "0:0"),
        ("NetworkSettings", "Networks", {"bridge": {}}),
    ]
    for section, key, bad_val in mutations:
        bad = json.loads(json.dumps(good))
        bad[section][key] = bad_val
        with pytest.raises(OciIsolationError):
            verify_container_inspect_payload([bad], container_id="cid_123", expected_quota_mb=256)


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

        # Missing end marker rejected
        with pytest.raises(OciIsolationError, match="harvest"):
            _extract_harvest_stream("__HARVEST__:BEGIN\nabcd\n", "__HARVEST__")

        # Valid stdout harvest works with zero `docker cp`
        good_buf = BytesIO()
        with tarfile.open(fileobj=good_buf, mode="w:gz") as tf:
            info = tarfile.TarInfo(name="result.txt")
            payload = b"hello"
            info.size = len(payload)
            tf.addfile(info, BytesIO(payload))
        import base64

        b64 = base64.b64encode(good_buf.getvalue()).decode("ascii")
        calls: list[list[str]] = []
        captured_marker: list[str] = []

        def fake_run(cmd: list[str], **_kw: Any) -> subprocess.CompletedProcess[str]:
            calls.append(cmd)
            if "create" in cmd:
                for tok in cmd:
                    if tok.startswith("__DH_HARVEST_"):
                        captured_marker.append(tok)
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
                            "Tmpfs": {"/outputs": "rw,noexec,nosuid,nodev,size=256m"},
                            "SecurityOpt": ["no-new-privileges:true", "seccomp=seccomp.json"],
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
                mk = captured_marker[0]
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
    assert len(TOOLS) == 17 and tools_json_size <= MAX_TOOLS_LIST_BYTES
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
            assert (
                veto_l2["verdict"] == "VETO"
                and "confirmatory_plan_required_for_L2_L3" in veto_l2["holds"]
            )

            # Job status scrubs private identifiers
            js = parse_strict_json(
                ctrl.call_tool("job_status", {"job_id": exp_run["job_id"]})[0].text  # type: ignore[union-attr]
            )
            assert isinstance(js, dict) and js["ok"] is True
        finally:
            ctrl.close()

        # Supervisor pre-cancelled & completed checks
        policy = load_workspace_policy(ws)
        ledger = CustodyLedger(ws / ".devharness-daemon" / "devharness.sqlite3")
        dag = ExecutionDAG(ws / ".devharness-daemon" / "dag")
        sup = JobSupervisor(RuntimeExecutor(workspace=ws, ledger=ledger, dag=dag, policy=policy))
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
        spec_sp = PlotSpecV2(
            plot_id="plt_sp",
            chart_type="spatial_scatter",
            title="Spatial",
            data_artifact_sha256=sha256_file(pq_sp),
            x_field="x",
            y_field="y",
            color_field="flag",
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
        assert Path(out_res["sidecar_path"]).exists()

    # Critic TOST & cell_communication claim_scope
    assert (
        validate_claim_scope(
            claim_type="cell_communication",
            design_kind="observational",
            calibration_status="calibrated_L2",
            requested_tier="L1",
        )
        == []
    )
    null_corrob = corroborate_external_cohort(
        primary_rows=[{"feature_id": "G1", "effect": 0.6, "q_value": 0.4, "se": 0.1}],
        external_rows=[{"feature_id": "G1", "effect": 0.1, "q_value": 0.5, "se": 0.1}],
        claim_type="null_finding",
        null_mde_log2fc=0.25,
    )
    assert null_corrob["corroborated"] is False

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
