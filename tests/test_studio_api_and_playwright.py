"""Companion Studio API security tests and headless Playwright Chromium E2E tests."""

from __future__ import annotations

import io
import socket
import stat
import tempfile
import threading
import time
from pathlib import Path
from typing import Any

import anndata as ad
import numpy as np
import pandas as pd
import pyarrow.ipc as pa_ipc
import pytest
import scipy.sparse as sp
import uvicorn
from starlette.testclient import TestClient

from devharness.custody.canonical import sha256_bytes, sha256_file
from devharness.custody.epistemic import propose_aim
from devharness.custody.policy import init_workspace_policy, load_workspace_policy
from devharness.custody.trust import (
    TrustedSigner,
    add_trusted_signer,
    build_approval_payload,
    generate_ed25519_keypair,
    sign_approval,
)
from devharness.interfaces.studio_api import COOKIE_NAME, StudioRuntime, create_studio_app
from devharness.interfaces.workspace_ops import WorkspaceKernelService
from devharness.runtime.executor import ExecutionRequest, RuntimeExecutor


def _produce_studio_table(
    ops: WorkspaceKernelService,
    session_id: str,
    artifact_id: str,
    path: Path,
    metadata: dict[str, Any],
) -> str:
    """Commit a synthetic display table through a real exploratory run and its DAG."""

    def produce() -> dict[str, Any]:
        digest = ops.register_derived_artifact(
            artifact_id=artifact_id,
            session_id=session_id,
            path=path,
            fmt=path.suffix[1:],
            source_lane="tier1_curated",
            metadata=metadata,
        )
        # A deferred registration has no row until commit. An eager
        # registration is present but cannot be consumed before its producer.
        with ops.ledger.transaction() as conn:
            registered = conn.execute(
                "SELECT 1 FROM artifacts WHERE artifact_id=?", (artifact_id,)
            ).fetchone()
        with pytest.raises((KeyError, PermissionError)) as refused:
            ops.resolve_artifact(artifact_id, session_id=session_id)
        if registered is None:
            assert isinstance(refused.value, KeyError) and "Unknown table_id or artifact_id" in str(
                refused.value
            )
        else:
            assert isinstance(refused.value, PermissionError) and "committed L1 producer" in str(
                refused.value
            )
        return {"table_id": artifact_id, "table_sha256": digest}

    executor = RuntimeExecutor(
        workspace=ops.workspace,
        ledger=ops.ledger,
        dag=ops.dag,
        policy=load_workspace_policy(ops.workspace),
        tier1_handlers={"matrix_audit": produce},
    )
    result = executor.execute_tier1(
        ExecutionRequest(
            session_id=session_id,
            branch_id=f"{session_id}:main",
            execution_lane="tier1_curated",
            kernel_id="matrix_audit",
            step_name=f"synthetic_{artifact_id}",
            purpose="exploratory",
        )
    )
    assert result.status == "completed" and result.evidence_tier == "L1", result.error
    assert result.payload["table_sha256"] == sha256_file(path)
    assert ops.resolve_artifact(artifact_id, session_id=session_id)[0] == path
    return result.run_id


def _seed_studio_workspace(
    root: Path, *, max_upload_bytes: int = 1024 * 1024
) -> tuple[StudioRuntime, str]:
    ws = root.resolve() / "priv_ws"
    init_workspace_policy(ws, "private_offline")
    rt = StudioRuntime(
        workspace=ws,
        session_ttl_seconds=300.0,
        max_upload_bytes=max_upload_bytes,
    )
    rt.ledger.create_session(
        session_id="s_studio", title="Private Studio", workspace_mode="private_offline"
    )
    propose_aim(
        rt.ledger,
        session_id="s_studio",
        aim_id="aim_1",
        kind="bulk_de",
        question="Private cohort differential expression",
        estimand="log2FC",
        claim_type="differential_expression",
        definition={},
    )
    data_dir = ws / "data"
    data_dir.mkdir(parents=True, exist_ok=True)

    # Seed 30k-gene DE result Parquet
    pq_path = data_dir / "de_results.parquet"
    rng = np.random.default_rng(30_000)
    n_rows = 30_000
    features = ["TP53", "BRCA1", "GAPDH", "ACTB"] + [f"GENE_{i:05d}" for i in range(4, n_rows)]
    eff = rng.normal(0.0, 0.8, size=n_rows)
    pvals = rng.uniform(0.005, 0.99, size=n_rows)
    eff[0], pvals[0] = 2.4, 0.0001
    eff[1], pvals[1] = -1.7, 0.002
    eff[2], pvals[2] = 0.12, 0.65
    eff[3], pvals[3] = -0.05, 0.81
    qvals = np.clip(pvals * 1.25, pvals, 1.0)
    qvals[0], qvals[1] = 0.0004, 0.004
    pd.DataFrame(
        {"feature_id": features, "effect": eff, "p_value": pvals, "q_value": qvals}
    ).to_parquet(pq_path, index=False)
    _produce_studio_table(rt.ops, "s_studio", "art_de", pq_path, {"n_rows": n_rows})

    # Seed 100k-point real embedding Parquet served by GET /api/sessions/{sid}/embedding/{aid}
    emb_path = data_dir / "umap_embedding.parquet"
    n_cells = 100_000
    angles = rng.uniform(0.0, 2.0 * np.pi, size=n_cells)
    radii = rng.uniform(0.0, 1.5, size=n_cells)
    clusters = np.array(["T_cell", "B_cell", "Myeloid", "NK_cell"])[np.arange(n_cells) % 4]
    cx = np.where(np.arange(n_cells) % 4 < 2, -2.0, 2.0)
    cy = np.where(np.arange(n_cells) % 2 == 0, -1.5, 1.5)
    pd.DataFrame(
        {
            "umap_1": cx + np.cos(angles) * radii,
            "umap_2": cy + np.sin(angles) * radii,
            "cluster": clusters,
        }
    ).to_parquet(emb_path, index=False)
    _produce_studio_table(
        rt.ops, "s_studio", "art_umap", emb_path, {"kind": "embedding", "n_rows": n_cells}
    )
    return rt, ws.as_posix()


def test_studio_api_security_bootstrap_413_arrow_and_export() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_st_api_") as tmpdir:
        rt, _ = _seed_studio_workspace(Path(tmpdir), max_upload_bytes=512)
        try:
            app = create_studio_app(rt)
            client = TestClient(app, base_url="http://127.0.0.1:8765")

            # 1) Non-loopback Host & cross-site/cross-port Origin POST rejected (403)
            r_bad_host = client.get("/api/health", headers={"Host": "evil.example:8765"})
            assert r_bad_host.status_code == 403
            r_bad_origin = client.post(
                "/api/bootstrap",
                json={"code": "abc"},
                headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
            )
            assert r_bad_origin.status_code == 403
            r_cross_port = client.post(
                "/api/bootstrap",
                json={"code": "abc"},
                headers={"Origin": "http://127.0.0.1:9999"},
            )
            assert r_cross_port.status_code == 403

            # 2) /api/health returns 200 authenticated=false; /api/workspace returns 401
            h0 = client.get("/api/health")
            assert h0.status_code == 200 and h0.json()["authenticated"] is False
            assert client.get("/api/workspace").status_code == 401

            # 3) Nonce CSP present on index without unsafe-inline style-src
            idx = client.get("/")
            assert idx.status_code == 200
            csp = idx.headers.get("content-security-policy", "")
            assert "script-src 'nonce-" in csp and "object-src 'none'" in csp
            assert "style-src 'self'; style-src-attr 'unsafe-inline'" in csp

            # 4) Single-use 30s bootstrap code -> HttpOnly SameSite=Strict cookie; replay denied
            code = rt.issue_bootstrap_code("http://127.0.0.1:8765")
            r_boot = client.post(
                "/api/bootstrap",
                json={"code": code},
                headers={"Origin": "http://127.0.0.1:8765"},
            )
            assert r_boot.status_code == 200
            assert COOKIE_NAME in r_boot.cookies
            assert "httponly" in r_boot.headers.get("set-cookie", "").lower()
            assert "samesite=strict" in r_boot.headers.get("set-cookie", "").lower()
            assert (
                client.post(
                    "/api/bootstrap",
                    json={"code": code},
                    headers={"Origin": "http://127.0.0.1:8765"},
                ).status_code
                == 401
            )

            # Port-scoped cookie rejected under another loopback port Host
            assert (
                client.get("/api/workspace", headers={"Host": "127.0.0.1:9999"}).status_code == 401
            )

            # 5) Workspace + Arrow IPC + regex=False search + 100k embedding + deterministic exports
            ws_info = client.get("/api/workspace").json()
            assert ws_info["workspace_mode"] == "private_offline"
            assert ws_info["clinical_release_allowed"] is False

            arrow_resp = client.get("/api/sessions/s_studio/table/art_de?format=arrow")
            assert arrow_resp.status_code == 200
            with pa_ipc.open_stream(io.BytesIO(arrow_resp.content)) as reader:
                tbl = reader.read_all()
            assert tbl.num_rows == 30_000 and "TP53" in tbl["feature_id"].to_pylist()

            volc_resp = client.get("/api/sessions/s_studio/table/art_de?format=volcano_columns")
            assert volc_resp.status_code == 200
            volc_body = volc_resp.json()
            assert volc_body["total_rows"] == 30_000
            assert volc_body["returned_rows"] == 30_000
            assert len(volc_body["feature_id"]) == 30_000

            search_resp = client.get("/api/sessions/s_studio/table/art_de?search=TP53&limit=10")
            assert search_resp.status_code == 200
            search_body = search_resp.json()
            assert search_body["total_rows"] == 30_000
            assert search_body["matched_rows"] == 1
            assert search_body["rows"][0]["feature_id"] == "TP53"

            regex_safe = client.get("/api/sessions/s_studio/table/art_de?search=(a%2B)%2B$&limit=5")
            assert regex_safe.status_code == 200
            assert regex_safe.json()["matched_rows"] == 0

            emb_resp = client.get("/api/sessions/s_studio/embedding/art_umap")
            assert emb_resp.status_code == 200
            emb_body = emb_resp.json()
            assert emb_body["total_rows"] == 100_000
            assert emb_body["returned_rows"] == 100_000
            assert len(emb_body["x"]) == 100_000

            # Export rejects caller-supplied epistemic overrides with 400 and registers clean export
            spoof_resp = client.post(
                "/api/sessions/s_studio/export",
                json={
                    "artifact_id": "art_de",
                    "format": "svg",
                    "title": "Spoofed Header",
                    "evidence_level": "L3",
                },
            )
            assert spoof_resp.status_code == 400
            assert spoof_resp.json()["error_code"] == "HEADER_OVERRIDE_FORBIDDEN"
            for fmt in ("svg", "pdf", "png"):
                exp_resp = client.post(
                    "/api/sessions/s_studio/export",
                    json={
                        "artifact_id": "art_de",
                        "format": fmt,
                        "title": f"Studio {fmt.upper()}",
                    },
                )
                assert exp_resp.status_code == 200
                ej = exp_resp.json()
                assert len(ej["figure_sha256"]) == 64
                assert len(ej["provenance_sha256"]) == 64
                assert ej["epistemic_header"]["evidence_level"] == "L1"
                assert ej["epistemic_header"]["epistemic_status"] == "exploratory"

            # 6) Upload exceeding max_upload_bytes returns 413 cleanly
            r_big = client.post(
                "/api/sessions/s_studio/upload",
                content=b"X" * 1024,
                headers={"x-filename": "too_big.csv"},
            )
            assert r_big.status_code == 413

            # 7) Non-numeric metadata CSV upload (design.csv) succeeds with 0o600 mode
            design_bytes = b"sample_id,donor_id,arm,batch\nS1,D1,ctrl,B1\nS2,D2,stim,B2\n"
            r_meta = client.post(
                "/api/sessions/s_studio/upload",
                content=design_bytes,
                headers={"x-filename": "../design.csv"},
            )
            assert r_meta.status_code == 200
            mj = r_meta.json()
            assert mj["measurement_class"] == "metadata_only"
            uploaded_file = Path(rt.workspace) / mj["relative_path"]
            assert stat.S_IMODE(uploaded_file.stat().st_mode) == 0o600

            # 8) Logout invalidates session cookie
            assert client.post("/api/logout").status_code == 200
            assert client.get("/api/workspace").status_code == 401
        finally:
            rt.close()


def test_studio_api_mode_lock_integrity_and_private_workflow() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_st_wf_") as tmpdir:
        tmp = Path(tmpdir).resolve()
        ws_pub = tmp / "pub_ws"
        init_workspace_policy(ws_pub, "public_only")
        with pytest.raises(PermissionError, match="public_only"):
            StudioRuntime(workspace=ws_pub)

        rt, ws_str = _seed_studio_workspace(tmp)
        ws = Path(ws_str)
        try:
            # Concurrent StudioRuntime on same workspace rejected by live daemon mode.lock
            with pytest.raises(PermissionError, match="lock conflict"):
                StudioRuntime(workspace=ws)

            app = create_studio_app(rt)
            client = TestClient(app, base_url="http://127.0.0.1:8766")
            code = rt.issue_bootstrap_code("http://127.0.0.1:8766")
            assert (
                client.post(
                    "/api/bootstrap",
                    json={"code": code},
                    headers={"Origin": "http://127.0.0.1:8766"},
                ).status_code
                == 200
            )

            # Seed private raw count matrix & design CSV for real bulk_de workflow run
            rng = np.random.default_rng(19)
            n_genes, n_donors = 40, 8
            counts = rng.negative_binomial(12.0, 12.0 / (12.0 + 140.0), size=(n_genes, n_donors))
            counts[:6, 4:] = rng.negative_binomial(12.0, 12.0 / (12.0 + 500.0), size=(6, 4))
            df_counts = pd.DataFrame(
                counts,
                columns=[f"S{i}" for i in range(n_donors)],
            )
            df_counts.insert(0, "feature_id", [f"G{i}" for i in range(n_genes)])
            (ws / "data" / "priv_counts.csv").write_text(
                df_counts.to_csv(index=False), encoding="utf-8"
            )
            pd.DataFrame(
                {
                    "sample_id": df_counts.columns[1:],
                    "donor_id": [f"PRIV_DONOR_{i}" for i in range(n_donors)],
                    "arm": ["ctrl"] * 4 + ["stim"] * 4,
                    "batch": ["B1", "B2"] * 4,
                }
            ).to_csv(ws / "data" / "priv_design.csv", index=False)

            priv_a, pub_a = generate_ed25519_keypair()
            priv_r, pub_r = generate_ed25519_keypair()
            signer_a = TrustedSigner(
                key_id="k-author",
                subject_id="dr-author",
                role="author",
                public_key_pem=pub_a,
            )
            signer_r = TrustedSigner(
                key_id="k-reviewer",
                subject_id="dr-reviewer",
                role="reviewer",
                public_key_pem=pub_r,
            )
            add_trusted_signer(ws, signer_a)
            add_trusted_signer(ws, signer_r)

            assert (
                client.post(
                    "/api/sessions/s_studio/aims/aim_1/transition", json={"target_state": "E1"}
                ).status_code
                == 200
            )
            assert (
                client.post(
                    "/api/sessions/s_studio/aims/aim_1/transition", json={"target_state": "E2"}
                ).status_code
                == 200
            )
            request_body = {
                "aim_id": "aim_1",
                "kernel_id": "bulk_de",
                "purpose": "confirmatory",
                "parameters": {
                    "expression": "data/priv_counts.csv",
                    "metadata": "data/priv_design.csv",
                    "formula": "~ arm + batch",
                    "target_term": "arm",
                },
            }
            plans_url = "/api/sessions/s_studio/plans"
            unack = client.post(plans_url, json=request_body)
            assert unack.status_code == 200
            unack_plan = unack.json()["plan"]
            assert unack_plan["calibration_status"] == "uncalibrated_L1"
            unack_approvals = [
                sign_approval(
                    build_approval_payload(
                        plan_sha256=unack_plan["plan_sha256"],
                        plan_id=unack_plan["plan_id"],
                        session_id="s_studio",
                        revision=int(unack_plan["session_revision"]),
                        signer=signer,
                    ),
                    key,
                ).model_dump(mode="json")
                for signer, key in ((signer_a, priv_a), (signer_r, priv_r))
            ]
            denied_e5 = client.post(
                "/api/sessions/s_studio/aims/aim_1/transition",
                json={
                    "target_state": "E5",
                    "requested_tier": "L1",
                    "plan_id": unack_plan["plan_id"],
                    "approvals": unack_approvals,
                },
            )
            assert denied_e5.status_code == 403
            assert "acknowledg" in denied_e5.json()["error"].lower()
            with rt.ledger.transaction() as conn:
                assert conn.execute("SELECT epistemic_state FROM aims").fetchone()[0] == "E2"
                assert conn.execute("SELECT count(*) FROM approvals").fetchone()[0] == 0
            r_plan = client.post(plans_url, json={**request_body, "operator_acknowledged_l1": True})
            assert r_plan.status_code == 200
            plan = r_plan.json()["plan"]
            assert plan["plan_id"] != unack_plan["plan_id"]
            assert plan["calibration_status"] == "operator_acknowledged_L1"
            s_rev = int(plan["session_revision"])

            app_a = sign_approval(
                build_approval_payload(
                    plan_sha256=plan["plan_sha256"],
                    plan_id=plan["plan_id"],
                    session_id="s_studio",
                    revision=s_rev,
                    signer=signer_a,
                ),
                priv_a,
            )
            app_r = sign_approval(
                build_approval_payload(
                    plan_sha256=plan["plan_sha256"],
                    plan_id=plan["plan_id"],
                    session_id="s_studio",
                    revision=s_rev,
                    signer=signer_r,
                ),
                priv_r,
            )
            r_e5 = client.post(
                "/api/sessions/s_studio/aims/aim_1/transition",
                json={
                    "target_state": "E5",
                    "requested_tier": "L1",
                    "plan_id": plan["plan_id"],
                    "approvals": [
                        app_a.model_dump(mode="json"),
                        app_r.model_dump(mode="json"),
                    ],
                },
            )
            assert r_e5.status_code == 200

            run_request = {**request_body, "plan_id": plan["plan_id"]}
            runs_url = "/api/sessions/s_studio/runs"
            denied_run = client.post(runs_url, json=run_request)
            assert denied_run.status_code in (400, 403)
            assert "acknowledg" in denied_run.json()["error"].lower()
            with rt.ledger.transaction() as conn:
                assert not conn.execute(
                    "SELECT run_id FROM runs WHERE plan_id = ? AND status = 'completed'",
                    (plan["plan_id"],),
                ).fetchall()
            r_run = client.post(runs_url, json={**run_request, "operator_acknowledged_l1": True})
            assert r_run.status_code == 200, r_run.text
            run_body = r_run.json()
            assert run_body["status"] == "completed"
            assert run_body["calibration_status"] == "operator_acknowledged_L1"
            assert run_body["evidence_tier"] == "L1"

            # Verify GET /api/sessions/{sid}/runs/{run_id} & spoofed header / Host @ blocks
            r_det = client.get(f"/api/sessions/s_studio/runs/{run_body['run_id']}")
            assert r_det.status_code == 200 and r_det.json()["run"]["run_id"] == run_body["run_id"]
            assert (
                client.get("/api/workspace", headers={"Host": "evil@localhost:8765"}).status_code
                == 403
            )
            r_spoof = client.post(
                "/api/sessions/s_studio/export",
                json={"artifact_id": "art_de", "format": "svg", "evidence_level": "L3"},
            )
            assert (
                r_spoof.status_code == 400
                and r_spoof.json()["error_code"] == "HEADER_OVERRIDE_FORBIDDEN"
            )
            r_mismatch = client.post(
                "/api/sessions/s_studio/export",
                json={"artifact_id": "art_de", "format": "svg", "run_id": run_body["run_id"]},
            )
            assert r_mismatch.status_code == 403

            # Upload and stream .h5ad obsm embedding coordinates
            h5_tmp = tmp / "cells.h5ad"
            adata = ad.AnnData(
                X=sp.csr_matrix(np.ones((6, 3), dtype=np.int32)),
                obs=pd.DataFrame(
                    {"cell_type": ["A", "A", "B", "B", "A", "B"]},
                    index=[f"c{i}" for i in range(6)],
                ),
                var=pd.DataFrame(index=[f"g{j}" for j in range(3)]),
                obsm={
                    "X_umap": np.array(
                        [[0.1, 0.2], [0.3, 0.4], [1.1, 1.2], [1.3, 1.4], [0.2, 0.1], [1.2, 1.3]]
                    )
                },
            )
            adata.write_h5ad(h5_tmp)
            r_h5up = client.post(
                "/api/sessions/s_studio/upload",
                content=h5_tmp.read_bytes(),
                headers={"x-filename": "cells.h5ad"},
            )
            assert r_h5up.status_code == 200
            h5_aid = r_h5up.json()["artifact_id"]
            r_h5emb = client.get(f"/api/sessions/s_studio/embedding/{h5_aid}")
            assert r_h5emb.status_code == 200
            emb_body = r_h5emb.json()
            assert emb_body["returned_rows"] == 6 and emb_body["x_col"] == "X_umap[0]"

            review_request = {
                "aim_id": "aim_1",
                "run_id": run_body["run_id"],
                "claim_type": "differential_expression",
                "table_id": run_body["payload"]["table_id"],
            }
            reviews_url = "/api/sessions/s_studio/reviews"
            for tier in ("L2", "L3"):
                denied = client.post(reviews_url, json={**review_request, "requested_tier": tier})
                assert denied.status_code == 200
                veto = denied.json()["review"]
                assert veto["verdict"] == "VETO"
                assert "v2_prospective_authority_retired" in veto["holds"]
                assert "uncalibrated_kernel_cannot_support_L2_or_L3" in veto["holds"]
                assert veto["claim_tier"] == "none"
            r_rev = client.post(reviews_url, json={**review_request, "requested_tier": "L1"})
            assert r_rev.status_code == 200
            assert r_rev.json()["review"]["verdict"] == "PASS"
            assert r_rev.json()["review"]["claim_tier"] == "L1"

            r_e6 = client.post(
                "/api/sessions/s_studio/aims/aim_1/transition",
                json={
                    "target_state": "E6",
                    "plan_id": plan["plan_id"],
                    "run_id": run_body["run_id"],
                    "review_id": r_rev.json()["review"]["review_id"],
                    "requested_tier": "L1",
                },
            )
            assert r_e6.status_code == 200
            assert r_e6.json()["transition"]["epistemic_state"] == "E6"
            assert r_e6.json()["transition"]["claim_tier"] == "L1"

            # Tamper artifact bytes on disk -> 409 SHA-256 integrity rejection on /table/
            (ws / "data" / "de_results.parquet").write_bytes(b"corrupted")
            assert client.get("/api/sessions/s_studio/table/art_de").status_code == 409
            assert client.get("/api/sessions/s_studio/table/..bad").status_code == 400
        finally:
            rt.close()


def test_studio_p1_8_and_p2_host_export_upload_sessions_tuple_scrub() -> None:
    """Cover P1-8 plot epistemic non-elevation and P2 Studio API hardening."""
    import json
    import sqlite3
    from unittest.mock import patch

    from devharness.custody.canonical import sha256_json
    from devharness.runtime.executor import ExecutionResult

    with tempfile.TemporaryDirectory(prefix="dh_st_p2_") as tmpdir:
        tmp = Path(tmpdir).resolve()
        rt, ws_str = _seed_studio_workspace(tmp)
        ws = Path(ws_str)
        try:
            app = create_studio_app(rt)
            client = TestClient(app, base_url="http://127.0.0.1:8765")

            # Malformed IPv6 & bad port Host headers -> clean 400 (never 500); bad host -> 403
            for bad_syntax in (
                "[::1",
                "[::1]extra",
                "127.0.0.1]",
                "127.0.0.1:",
                "127.0.0.1:0",
                "127.0.0.1:abc",
                "127.0.0.1:99999",
                "[::1]:abc",
            ):
                r_400 = client.get("/api/health", headers={"Host": bad_syntax})
                assert r_400.status_code == 400, (bad_syntax, r_400.status_code)
            for bad_host in ("evil.example:8765", "evil@localhost:8765", "127.0.0.1:8765/evil"):
                r_403 = client.get("/api/health", headers={"Host": bad_host})
                assert r_403.status_code == 403, (bad_host, r_403.status_code)

            code = rt.issue_bootstrap_code("http://127.0.0.1:8765")
            assert (
                client.post(
                    "/api/bootstrap",
                    json={"code": code},
                    headers={"Origin": "http://127.0.0.1:8765"},
                ).status_code
                == 200
            )
            orig_hdr = {"Origin": "http://127.0.0.1:8765"}

            # Invalid JSON body in POST /api/sessions -> 400
            r_bad_sess = client.post("/api/sessions", content=b"{invalid-json", headers=orig_hdr)
            assert r_bad_sess.status_code == 400

            # Explicit empty claim_type rejected with 400 INVALID_CLAIM_TYPE
            r_empty_ct = client.post(
                "/api/sessions/s_studio/aims",
                json={"aim_id": "aim_empty_ct", "question": "Q", "claim_type": ""},
                headers=orig_hdr,
            )
            assert (
                r_empty_ct.status_code == 400
                and r_empty_ct.json()["error_code"] == "INVALID_CLAIM_TYPE"
            )

            # Empty CSV /upload -> 400 and leaves ZERO orphan file on disk
            before_uploads = set(rt.uploads_dir.iterdir())
            for empty_body, fname in (
                (b"", "zero.csv"),
                (b"   \n", "blank.csv"),
                (b"col1,col2\n", "header_only.csv"),
            ):
                r_empty = client.post(
                    "/api/sessions/s_studio/upload",
                    content=empty_body,
                    headers={**orig_hdr, "x-filename": fname},
                )
                assert r_empty.status_code == 400, (fname, r_empty.status_code)
            assert set(rt.uploads_dir.iterdir()) == before_uploads

            # DE CSV classification parity: both numeric-only and with status -> derived_result
            de_num_csv = b"feature_id,effect,se,p_value,q_value\nG1,1.2,0.2,0.01,0.02\n"
            de_stat_csv = (
                b"feature_id,effect,se,p_value,q_value,status\nG1,1.2,0.2,0.01,0.02,estimated\n"
            )
            for body_b, fname in ((de_num_csv, "de_num.csv"), (de_stat_csv, "de_stat.csv")):
                r_de = client.post(
                    "/api/sessions/s_studio/upload",
                    content=body_b,
                    headers={**orig_hdr, "x-filename": fname},
                )
                assert r_de.status_code == 200
                assert r_de.json()["measurement_class"] == "derived_result"

            # violin_kde export with y_field=None -> clean 400 (no 500)
            v_csv = b"grp,custom_metric\nA,1.1\nA,1.4\nB,2.2\nB,2.6\n"
            r_vup = client.post(
                "/api/sessions/s_studio/upload",
                content=v_csv,
                headers={**orig_hdr, "x-filename": "violin.csv"},
            )
            assert r_vup.status_code == 200
            r_vexp = client.post(
                "/api/sessions/s_studio/export",
                json={
                    "artifact_id": r_vup.json()["artifact_id"],
                    "format": "svg",
                    "chart_type": "violin_kde",
                    "group_field": "grp",
                    "y_field": None,
                },
                headers=orig_hdr,
            )
            assert r_vexp.status_code == 400

            # Tuple payload scrubbing in /runs
            with patch.object(
                rt.executor,
                "execute_tier1",
                return_value=ExecutionResult(
                    run_id="run_tup_scrub",
                    plan_id="p_tup",
                    execution_lane="tier1_curated",
                    status="completed",
                    calibration_status="uncalibrated_L1",
                    evidence_tier="L1",
                    execution_receipt_sha256="a" * 64,
                    dag_node_sha256="b" * 64,
                    payload={"nested": ("patient_id=TUPLE-CANARY-333", f"{ws}/secret.csv")},
                ),
            ):
                r_tup = client.post(
                    "/api/sessions/s_studio/runs",
                    json={
                        "aim_id": "aim_1",
                        "kernel_id": "bulk_de",
                        "purpose": "exploratory",
                        "parameters": {},
                    },
                    headers=orig_hdr,
                )
            assert r_tup.status_code == 200
            raw_tup = json.dumps(r_tup.json())
            assert "TUPLE-CANARY-333" not in raw_tup
            assert str(ws) not in raw_tup

            # P1-8: Seal aim_1 at E6/L1, then export exploratory L1 run_id paired with aim_1
            rng = np.random.default_rng(77)
            n_genes, n_donors = 30, 8
            counts = rng.negative_binomial(12.0, 12.0 / 152.0, size=(n_genes, n_donors))
            counts[:5, 4:] *= 3
            df_c = pd.DataFrame(counts, columns=[f"S{i}" for i in range(n_donors)])
            df_c.insert(0, "feature_id", [f"G{i}" for i in range(n_genes)])
            df_c.to_csv(ws / "data" / "p18_counts.csv", index=False)
            pd.DataFrame(
                {
                    "sample_id": df_c.columns[1:],
                    "donor_id": [f"P18_D{i}" for i in range(n_donors)],
                    "arm": ["ctrl"] * 4 + ["stim"] * 4,
                    "batch": ["B1", "B2"] * 4,
                }
            ).to_csv(ws / "data" / "p18_meta.csv", index=False)

            priv_a, pub_a = generate_ed25519_keypair()
            priv_r, pub_r = generate_ed25519_keypair()
            sa = TrustedSigner(key_id="ka18", subject_id="a18", role="author", public_key_pem=pub_a)
            sr = TrustedSigner(
                key_id="kr18", subject_id="r18", role="reviewer", public_key_pem=pub_r
            )
            add_trusted_signer(ws, sa)
            add_trusted_signer(ws, sr)

            client.post(
                "/api/sessions/s_studio/aims/aim_1/transition",
                json={"target_state": "E1"},
                headers=orig_hdr,
            )
            client.post(
                "/api/sessions/s_studio/aims/aim_1/transition",
                json={"target_state": "E2"},
                headers=orig_hdr,
            )
            p18_params = {
                "expression": "data/p18_counts.csv",
                "metadata": "data/p18_meta.csv",
                "formula": "~ arm + batch",
                "target_term": "arm",
            }
            p_res = client.post(
                "/api/sessions/s_studio/plans",
                json={
                    "aim_id": "aim_1",
                    "kernel_id": "bulk_de",
                    "purpose": "confirmatory",
                    "operator_acknowledged_l1": True,
                    "parameters": p18_params,
                },
                headers=orig_hdr,
            ).json()["plan"]
            assert p_res["calibration_status"] == "operator_acknowledged_L1"
            srev = int(p_res["session_revision"])
            apps = [
                sign_approval(
                    build_approval_payload(
                        plan_sha256=p_res["plan_sha256"],
                        plan_id=p_res["plan_id"],
                        session_id="s_studio",
                        revision=srev,
                        signer=s,
                    ),
                    k,
                ).model_dump(mode="json")
                for s, k in ((sa, priv_a), (sr, priv_r))
            ]
            assert (
                client.post(
                    "/api/sessions/s_studio/aims/aim_1/transition",
                    json={
                        "target_state": "E5",
                        "requested_tier": "L1",
                        "plan_id": p_res["plan_id"],
                        "approvals": apps,
                    },
                    headers=orig_hdr,
                ).status_code
                == 200
            )
            conf_run = client.post(
                "/api/sessions/s_studio/runs",
                json={
                    "aim_id": "aim_1",
                    "plan_id": p_res["plan_id"],
                    "kernel_id": "bulk_de",
                    "purpose": "confirmatory",
                    "operator_acknowledged_l1": True,
                    "parameters": p18_params,
                },
                headers=orig_hdr,
            ).json()
            assert conf_run["status"] == "completed"
            rev_c = client.post(
                "/api/sessions/s_studio/reviews",
                json={
                    "aim_id": "aim_1",
                    "run_id": conf_run["run_id"],
                    "claim_type": "differential_expression",
                    "requested_tier": "L1",
                },
                headers=orig_hdr,
            ).json()["review"]
            assert rev_c["verdict"] == "PASS"
            assert rev_c["claim_tier"] == "L1"
            denied_seal = client.post(
                "/api/sessions/s_studio/aims/aim_1/transition",
                json={
                    "target_state": "E6",
                    "plan_id": p_res["plan_id"],
                    "run_id": conf_run["run_id"],
                    "review_id": rev_c["review_id"],
                    "requested_tier": "L2",
                },
                headers=orig_hdr,
            )
            assert denied_seal.status_code in (400, 403)
            assert "retired" in denied_seal.json()["error"].lower()
            assert (
                client.post(
                    "/api/sessions/s_studio/aims/aim_1/transition",
                    json={
                        "target_state": "E6",
                        "plan_id": p_res["plan_id"],
                        "run_id": conf_run["run_id"],
                        "review_id": rev_c["review_id"],
                        "requested_tier": "L1",
                    },
                    headers=orig_hdr,
                ).status_code
                == 200
            )

            # Exploratory L1 run paired with sealed E6/L1 aim_1 MUST stay L1/exploratory
            exp_run = client.post(
                "/api/sessions/s_studio/runs",
                json={
                    "aim_id": "aim_1",
                    "kernel_id": "bulk_de",
                    "purpose": "exploratory",
                    "parameters": p18_params,
                },
                headers=orig_hdr,
            ).json()
            assert exp_run["status"] == "completed"
            exp_export = client.post(
                "/api/sessions/s_studio/export",
                json={
                    "artifact_id": exp_run["payload"]["table_id"],
                    "format": "svg",
                    "aim_id": "aim_1",
                    "run_id": exp_run["run_id"],
                },
                headers=orig_hdr,
            )
            assert exp_export.status_code == 200
            exp_hdr = exp_export.json()["epistemic_header"]
            assert exp_hdr["evidence_level"] == "L1"
            assert exp_hdr["epistemic_status"] == "exploratory"

            # Dual approval and a seal still permit only L1 exploratory plots.
            conf_export = client.post(
                "/api/sessions/s_studio/export",
                json={
                    "artifact_id": conf_run["payload"]["table_id"],
                    "format": "svg",
                    "aim_id": "aim_1",
                    "run_id": conf_run["run_id"],
                },
                headers=orig_hdr,
            )
            assert conf_export.status_code == 200
            conf_hdr = conf_export.json()["epistemic_header"]
            assert conf_hdr["evidence_level"] == "L1"
            assert conf_hdr["epistemic_status"] == "exploratory"
            assert conf_hdr["tested_universe_size"] == n_genes
            assert conf_run["run_id"] != exp_run["run_id"]

            # Stage 2 (#109 P1 #1): abstained aim (E6 -> E_ABSTAIN) MUST NOT elevate /export
            r_abs = client.post(
                "/api/sessions/s_studio/aims/aim_1/transition",
                json={"target_state": "E_ABSTAIN", "reason": "post_hoc_abstain"},
                headers=orig_hdr,
            )
            assert r_abs.status_code == 200
            abs_export = client.post(
                "/api/sessions/s_studio/export",
                json={
                    "artifact_id": conf_run["payload"]["table_id"],
                    "format": "svg",
                    "aim_id": "aim_1",
                    "run_id": conf_run["run_id"],
                },
                headers=orig_hdr,
            )
            assert abs_export.status_code == 200
            abs_hdr = abs_export.json()["epistemic_header"]
            assert abs_hdr["evidence_level"] == "L1"
            assert abs_hdr["epistemic_status"] == "exploratory"

            # Stage 2 (#109 P1 cross-session isolation): s_other cannot read s_studio artifacts
            r_s2 = client.post(
                "/api/sessions", json={"session_id": "s_other", "title": "Other"}, headers=orig_hdr
            )
            assert r_s2.status_code == 200
            de_priv = client.post(
                "/api/sessions/s_studio/upload",
                content=(
                    b"feature_id,effect,se,p_value,q_value\n"
                    b"SECRET_GENE_1,4.25,0.2,0.001,0.002\n"
                    b"SECRET_GENE_2,-3.1,0.2,0.001,0.002\n"
                    b"SECRET_GENE_3,1.5,0.2,0.01,0.02\n"
                ),
                headers={**orig_hdr, "x-filename": "priv_de.csv"},
            )
            assert de_priv.status_code == 200
            priv_aid = de_priv.json()["artifact_id"]
            prop_priv = client.post(
                "/api/sessions/s_studio/upload",
                content=(
                    b"donor_id,condition,SECRET_CELLTYPE_ALPHA,SECRET_CELLTYPE_BETA\n"
                    b"D1,ctrl,10,20\nD2,ctrl,12,18\nD3,stim,25,5\nD4,stim,28,4\n"
                ),
                headers={**orig_hdr, "x-filename": "priv_prop.csv"},
            )
            assert prop_priv.status_code == 200
            prop_aid = prop_priv.json()["artifact_id"]
            assert client.get(f"/api/sessions/s_other/table/{priv_aid}").status_code == 404

            for kid, params in (
                ("meta_analysis", {"study_table_ids": [priv_aid, priv_aid]}),
                (
                    "pathways_ulm",
                    {
                        "table_id": priv_aid,
                        "regulon_weights": {
                            "P1": {
                                "SECRET_GENE_1": 1.0,
                                "SECRET_GENE_2": -1.0,
                                "SECRET_GENE_3": 1.0,
                            }
                        },
                    },
                ),
                (
                    "scrna_propeller",
                    {"table_id": prop_aid, "numerator": "stim", "denominator": "ctrl"},
                ),
            ):
                r_x = client.post(
                    "/api/sessions/s_other/runs",
                    json={"kernel_id": kid, "purpose": "exploratory", "parameters": params},
                    headers=orig_hdr,
                )
                assert r_x.status_code == 400, (kid, r_x.status_code, r_x.text)
                assert r_x.json()["status"] == "failed"

            # Stage 2 (P1-A Studio dict-key scrubbing): dict keys AND values scrubbed
            with patch.object(
                rt.executor,
                "execute_tier1",
                return_value=ExecutionResult(
                    run_id="run_dict_key_scrub",
                    plan_id="p_dks",
                    execution_lane="tier1_curated",
                    status="completed",
                    calibration_status="uncalibrated_L1",
                    evidence_tier="L1",
                    execution_receipt_sha256="a" * 64,
                    dag_node_sha256="b" * 64,
                    payload={"DONOR_KEY_SECRET_99": "patient_id=CANARY-9911"},
                ),
            ):
                r_dk = client.post(
                    "/api/sessions/s_studio/runs",
                    json={"kernel_id": "bulk_de", "purpose": "exploratory", "parameters": {}},
                    headers=orig_hdr,
                )
            assert r_dk.status_code == 200
            raw_dk = json.dumps(r_dk.json())
            assert "DONOR_KEY_SECRET_99" not in raw_dk
            assert "CANARY-9911" not in raw_dk

            # Stage 2 (Studio 6 HTTP 500 -> clean 409/400/403 guards)
            assert (
                client.post(
                    "/api/sessions", json={"session_id": "s_studio"}, headers=orig_hdr
                ).status_code
                == 409
            )
            for bad_wait in ("abc", None, True, -1.0):
                assert (
                    client.post(
                        "/api/sessions/s_studio/runs",
                        json={
                            "kernel_id": "bulk_de",
                            "purpose": "exploratory",
                            "wait_sec": bad_wait,
                            "parameters": {},
                        },
                        headers=orig_hdr,
                    ).status_code
                    == 400
                )
            assert (
                client.post(
                    "/api/sessions/s_studio/upload",
                    content=b"a,b\n1,2\n",
                    headers={**orig_hdr, "x-filename": "x.csv", "Content-Length": "abc"},
                ).status_code
                == 400
            )
            assert (
                client.get("/api/sessions/s_studio/embedding/art_umap?limit=abc").status_code == 400
            )
            assert (
                client.post(
                    "/api/sessions/s_studio/export",
                    json={"artifact_id": "art_de", "format": ["svg"]},
                    headers=orig_hdr,
                ).status_code
                == 400
            )
            # Non-dict receipt_json ("[]") with matching sha -> 403 RECEIPT_TAMPERED
            db_path = ws / ".devharness-daemon" / "devharness.sqlite3"
            raw_conn = sqlite3.connect(db_path)
            try:
                trig_sql = str(
                    raw_conn.execute(
                        "SELECT sql FROM sqlite_master WHERE type='trigger' "
                        "AND name='runs_no_update_terminal'"
                    ).fetchone()[0]
                )
                raw_conn.execute("DROP TRIGGER runs_no_update_terminal")
                raw_conn.execute(
                    "UPDATE runs SET receipt_json = ?, receipt_sha256 = ? WHERE run_id = ?",
                    ("[]", sha256_json([]), exp_run["run_id"]),
                )
                raw_conn.execute(trig_sql)
                raw_conn.commit()
            finally:
                raw_conn.close()
            r_nondict = client.get(f"/api/sessions/s_studio/runs/{exp_run['run_id']}")
            assert r_nondict.status_code == 403
            assert r_nondict.json()["error_code"] == "RECEIPT_TAMPERED"

            # A corrupt receipt fences the current publication chain. Check
            # the earlier legitimate export separately from this refusal.
            broken = client.post(
                "/api/sessions/s_studio/export",
                json={
                    "artifact_id": conf_run["payload"]["table_id"],
                    "format": "svg",
                    "aim_id": "aim_1",
                    "run_id": conf_run["run_id"],
                },
                headers=orig_hdr,
            )
            assert broken.status_code == 409
            assert broken.json()["error_code"] == "INTEGRITY_ERROR"

            raw_conn2 = sqlite3.connect(db_path)
            try:
                raw_conn2.execute("DROP TRIGGER runs_no_update_terminal")
                raw_conn2.execute(
                    "UPDATE runs SET tasks_json = '{corrupt' WHERE run_id = ?",
                    (conf_run["run_id"],),
                )
                raw_conn2.execute(trig_sql)
                raw_conn2.commit()
            finally:
                raw_conn2.close()
            r_ctask = client.get(f"/api/sessions/s_studio/runs/{conf_run['run_id']}")
            assert r_ctask.status_code == 403
            assert r_ctask.json()["error_code"] == "RECEIPT_TAMPERED"
        finally:
            rt.close()


def test_studio_stage2_pii_vault_sse_cookie_table_workspace_referer() -> None:
    """Cover Stage 2 confirmed fixes: P0 #6.1, P1-2, P1 #5.3, P1 #6.4, P2-1, P2-3, P2-4."""
    import asyncio
    import json
    from unittest.mock import patch

    from devharness.runtime.executor import ExecutionResult

    with tempfile.TemporaryDirectory(prefix="dh_st_s2_") as tmpdir:
        tmp = Path(tmpdir).resolve()
        rt, ws_str = _seed_studio_workspace(tmp, max_upload_bytes=1024 * 1024)
        ws = Path(ws_str)
        try:
            app = create_studio_app(rt)
            client = TestClient(app, base_url="http://127.0.0.1:8765")
            orig_hdr = {"Origin": "http://127.0.0.1:8765"}

            code = rt.issue_bootstrap_code("http://127.0.0.1:8765")
            r_boot = client.post("/api/bootstrap", json={"code": code}, headers=orig_hdr)
            assert r_boot.status_code == 200
            valid_cookie = r_boot.cookies[COOKIE_NAME]

            # 1) P0 #6.1: _scrub_value scrubs registered numeric IDs + sensitive PII keys
            rt.ledger.add_private_identifiers(["10042", "776655", "99887766", "12"])
            pii_payload = {
                "dob": "1980-05-12",
                "donor_id": 10042,
                "mrn": 99887766,
                "patient_id": 776655,
                "Patient_ID": "PAT_CAPS_991",
                "MRN": 55443322,
                "specimen_id": "SPEC_771",
                "Date-of-Birth": "1979-03-15",
                "patient_name": "Jane Doe",
                "donors": ["DNR_X1", 10042],
                "patient_ids": ["PT_ALPHA1", 776655],
                "patient": {"a": {"b": {"id": "DEEP_PT_42"}}},
                "ssn": "123-45-6789",
                "email": "alice@clinic.org",
                "phone": "555-0199",
                "subject_id": "SUBJ_44",
                "sample_id": "SAMP_88",
                "unlabeled_int": 99887766,
                "unlabeled_float": 10042.0,
                "unlabeled_list": [776655, 42],
                "feature_id": "TP53",
                "effect": 1.5,
                "se": 0.2,
                "p_value": 0.001,
                "q_value": 0.004,
                "status": "estimated",
                "flag": True,
                "zero": 0,
                "short_val": 12,
                "empty_note": "",
            }
            with patch.object(
                rt.executor,
                "execute_tier1",
                return_value=ExecutionResult(
                    run_id="run_pii_s2",
                    plan_id="plan_pii_s2",
                    execution_lane="tier1_curated",
                    status="completed",
                    calibration_status="uncalibrated_L1",
                    evidence_tier="L1",
                    execution_receipt_sha256="a" * 64,
                    dag_node_sha256="b" * 64,
                    payload=pii_payload,
                ),
            ):
                r_pii = client.post(
                    "/api/sessions/s_studio/runs",
                    json={"kernel_id": "bulk_de", "purpose": "exploratory", "parameters": {}},
                    headers=orig_hdr,
                )
            assert r_pii.status_code == 200
            body_pii = r_pii.json()
            raw_pii = json.dumps(body_pii)
            for forbidden in (
                "1980-05-12",
                "10042",
                "99887766",
                "776655",
                "PAT_CAPS_991",
                "55443322",
                "SPEC_771",
                "1979-03-15",
                "Jane Doe",
                "DNR_X1",
                "PT_ALPHA1",
                "DEEP_PT_42",
                "123-45-6789",
                "alice@clinic.org",
                "555-0199",
                "SUBJ_44",
                "SAMP_88",
            ):
                assert forbidden not in raw_pii, f"Leaked PII token: {forbidden}"
            pl = body_pii["payload"]
            assert pl["feature_id"] == "TP53"
            assert pl["effect"] == 1.5
            assert pl["se"] == 0.2
            assert pl["p_value"] == 0.001
            assert pl["q_value"] == 0.004
            assert pl["status"] == "estimated"
            assert pl["flag"] is True
            assert pl["zero"] == 0
            assert pl["short_val"] == 12
            assert pl["unlabeled_list"][1] == 42
            assert pl["empty_note"] == ""
            assert pl["dob"] == "[REDACTED_PII]"
            assert pl["donor_id"] == "[REDACTED_PII]"
            assert pl["mrn"] == "[REDACTED_PII]"
            assert pl["Patient_ID"] == "[REDACTED_PII]"
            assert pl["MRN"] == "[REDACTED_PII]"
            assert pl["specimen_id"] == "[REDACTED_PII]"
            assert pl["unlabeled_int"] == "[REDACTED_UNIT]"
            assert pl["unlabeled_float"] == "[REDACTED_UNIT]"
            assert pl["unlabeled_list"][0] == "[REDACTED_UNIT]"

            # 2) P1-2: Per-session upload vault isolation (0o700 dir, cross-session blocked)
            assert (
                client.post(
                    "/api/sessions", json={"session_id": "s_a", "title": "A"}, headers=orig_hdr
                ).status_code
                == 200
            )
            assert (
                client.post(
                    "/api/sessions", json={"session_id": "s_b", "title": "B"}, headers=orig_hdr
                ).status_code
                == 200
            )
            counts_csv = b"feature_id,S1,S2,S3,S4\nG1,10,12,25,28\nG2,15,18,5,4\n"
            r_up_a = client.post(
                "/api/sessions/s_a/upload",
                content=counts_csv,
                headers={**orig_hdr, "x-filename": "secret_counts_a.csv"},
            )
            assert r_up_a.status_code == 200
            rel_a = r_up_a.json()["relative_path"]
            assert rel_a.startswith(".devharness-daemon/studio_uploads/s_a/")
            assert stat.S_IMODE((rt.uploads_dir / "s_a").stat().st_mode) == 0o700
            assert stat.S_IMODE((ws / rel_a).stat().st_mode) == 0o600

            # Same-session kernel run succeeds on own upload
            r_own = client.post(
                "/api/sessions/s_a/runs",
                json={
                    "kernel_id": "matrix_audit",
                    "purpose": "exploratory",
                    "parameters": {"expression": rel_a},
                },
                headers=orig_hdr,
            )
            assert r_own.status_code == 200 and r_own.json()["status"] == "completed"

            # Cross-session s_b attempts (relative, uppercase APFS, traversal, absolute) -> 403
            rel_name_a = Path(rel_a).name
            for bad_path in (
                rel_a,
                f".DEVHARNESS-DAEMON/STUDIO_UPLOADS/s_a/{rel_name_a}",
                f".devharness-daemon/studio_uploads/s_b/../s_a/{rel_name_a}",
                str(ws / rel_a),
            ):
                r_xrun = client.post(
                    "/api/sessions/s_b/runs",
                    json={
                        "kernel_id": "matrix_audit",
                        "purpose": "exploratory",
                        "parameters": {"expression": bad_path},
                    },
                    headers=orig_hdr,
                )
                assert r_xrun.status_code == 403, (bad_path, r_xrun.status_code, r_xrun.text)
                r_xplan = client.post(
                    "/api/sessions/s_b/plans",
                    json={
                        "kernel_id": "matrix_audit",
                        "purpose": "exploratory",
                        "parameters": {"expression": bad_path},
                    },
                    headers=orig_hdr,
                )
                assert r_xplan.status_code == 403, (bad_path, r_xplan.status_code, r_xplan.text)

            # 3) P1 #5.3: Thread-safe SSE relay under debug=True + immediate delivery (zero stall)
            async def _verify_sse_thread_safety() -> None:
                q = rt.subscribe_events()
                try:
                    t_start = time.monotonic()

                    def _bg_push() -> None:
                        time.sleep(0.05)
                        rt.push_studio_event("s_a", "bg_ping", {"ok": True})

                    th = threading.Thread(target=_bg_push, daemon=True)
                    th.start()
                    evt = await asyncio.wait_for(q.get(), timeout=1.0)
                    elapsed = time.monotonic() - t_start
                    th.join(timeout=1.0)
                    assert evt["kind"] == "bg_ping"
                    assert elapsed < 0.6, f"SSE event stalled: {elapsed:.3f}s"

                    # Also verify real supervisor -> dh-studio-sse-relay delivery under debug=True
                    from devharness.custody.canonical import utc_now_iso
                    from devharness.runtime.supervisor import SupervisorEvent

                    t_sup = time.monotonic()
                    rt._sup_queue.put_nowait(
                        SupervisorEvent(
                            event_id="ev-debug-1",
                            job_id="job-debug-1",
                            session_id="s_a",
                            status="completed",
                            step="finished",
                            timestamp=utc_now_iso(),
                        )
                    )
                    relayed = await asyncio.wait_for(q.get(), timeout=1.5)
                    sup_elapsed = time.monotonic() - t_sup
                    assert relayed["kind"] == "job_status"
                    assert relayed["payload"]["job_id"] == "job-debug-1"
                    assert sup_elapsed < 1.0, f"Supervisor relay stalled: {sup_elapsed:.3f}s"
                    assert rt._relay_thread.is_alive()
                finally:
                    rt.unsubscribe_events(q)

            asyncio.run(_verify_sse_thread_safety(), debug=True)

            # Closed loop must not raise RuntimeError on subsequent push_studio_event
            closed_loop = asyncio.new_event_loop()
            closed_q: asyncio.Queue[dict[str, object]] = asyncio.Queue(maxsize=4)
            with rt._events_lock:
                rt._local_events.append((closed_loop, closed_q))
            closed_loop.close()
            try:
                rt.push_studio_event("s_a", "after_close", {"x": 1})
            finally:
                rt.unsubscribe_events(closed_q)

            # 4) P1 #6.4: Non-ASCII cookie (caf\xe9) -> clean 401/200, never HTTP 500
            from collections.abc import MutableMapping

            async def _raw_asgi_call(
                method: str, path: str, cookie_bytes: bytes
            ) -> tuple[int, bytes]:
                status_out = 0
                body_chunks: list[bytes] = []
                scope: MutableMapping[str, Any] = {
                    "type": "http",
                    "asgi": {"version": "3.0"},
                    "http_version": "1.1",
                    "method": method,
                    "scheme": "http",
                    "path": path,
                    "raw_path": path.encode("ascii"),
                    "query_string": b"",
                    "headers": [
                        (b"host", b"127.0.0.1:8765"),
                        (b"origin", b"http://127.0.0.1:8765"),
                        (b"cookie", cookie_bytes),
                    ],
                    "client": ("127.0.0.1", 54321),
                    "server": ("127.0.0.1", 8765),
                }

                async def _receive() -> MutableMapping[str, Any]:
                    return {"type": "http.request", "body": b"", "more_body": False}

                async def _send(msg: MutableMapping[str, Any]) -> None:
                    nonlocal status_out
                    if msg["type"] == "http.response.start":
                        status_out = int(str(msg["status"]))
                    elif msg["type"] == "http.response.body":
                        chunk = msg.get("body", b"")
                        if isinstance(chunk, bytes):
                            body_chunks.append(chunk)

                await app(scope, _receive, _send)
                return status_out, b"".join(body_chunks)

            non_ascii_cookie = f"{COOKIE_NAME}=caf".encode("ascii") + b"\xe9"
            st_ws, _ = asyncio.run(_raw_asgi_call("GET", "/api/workspace", non_ascii_cookie))
            assert st_ws == 401
            st_h, body_h = asyncio.run(_raw_asgi_call("GET", "/api/health", non_ascii_cookie))
            assert st_h == 200 and json.loads(body_h)["authenticated"] is False
            st_lo, _ = asyncio.run(_raw_asgi_call("POST", "/api/logout", non_ascii_cookie))
            assert st_lo == 200
            # Existing valid cookie must remain active
            st_ok, _ = asyncio.run(
                _raw_asgi_call("GET", "/api/workspace", f"{COOKIE_NAME}={valid_cookie}".encode())
            )
            assert st_ok == 200

            # 5) P2-1: /table with ndarray/list, Timestamp/NaT, bytes + /export non-numeric heatmap
            pq_complex = tmp / "complex.parquet"
            pd.DataFrame(
                {
                    "feature_id": [b"G1", b"G2"],
                    "effect": [1.2, -0.8],
                    "p_value": [0.01, 0.2],
                    "q_value": [0.02, 0.4],
                    "tags": [["a", "b"], ["c", "d"]],
                    "ts": [pd.Timestamp("2025-06-01T12:00:00Z"), pd.NaT],
                    "raw_bin": [b"\xff\xfe", b"hello"],
                }
            ).to_parquet(pq_complex, index=False)
            r_pq_up = client.post(
                "/api/sessions/s_a/upload",
                content=pq_complex.read_bytes(),
                headers={**orig_hdr, "x-filename": "complex.parquet"},
            )
            assert r_pq_up.status_code == 200
            pq_aid = r_pq_up.json()["artifact_id"]

            r_tbl = client.get(f"/api/sessions/s_a/table/{pq_aid}")
            assert r_tbl.status_code == 200
            rows = r_tbl.json()["rows"]
            assert len(rows) == 2
            assert rows[0]["feature_id"] == "G1"
            assert rows[0]["tags"] == ["a", "b"]
            assert rows[0]["ts"].startswith("2025-06-01T12:00:00")
            assert rows[1]["ts"] is None
            assert rows[0]["raw_bin"].startswith("base64:")
            assert rows[1]["raw_bin"] == "hello"

            r_volc = client.get(f"/api/sessions/s_a/table/{pq_aid}?format=volcano_columns")
            assert r_volc.status_code == 200
            assert r_volc.json()["feature_id"] == ["G1", "G2"]

            r_arr = client.get(f"/api/sessions/s_a/table/{pq_aid}?format=arrow")
            assert r_arr.status_code == 200

            r_sort_bad = client.get(f"/api/sessions/s_a/table/{pq_aid}?order_by=tags")
            assert r_sort_bad.status_code == 400
            assert r_sort_bad.json()["error_code"] == "UNSORTABLE_COLUMN"

            r_hm_up = client.post(
                "/api/sessions/s_a/upload",
                content=b"feature_id,group,value\nG1,A,not_numeric\nG2,B,still_text\n",
                headers={**orig_hdr, "x-filename": "bad_heatmap.csv"},
            )
            assert r_hm_up.status_code == 200
            r_hm_exp = client.post(
                "/api/sessions/s_a/export",
                json={
                    "artifact_id": r_hm_up.json()["artifact_id"],
                    "format": "svg",
                    "chart_type": "heatmap",
                },
                headers=orig_hdr,
            )
            assert r_hm_exp.status_code == 400
            assert r_hm_exp.json()["error_code"] == "EXPORT_FAILED"

            # 6) P2-3: _workspace blocked everywhere & /events validates sid + checks existence
            assert client.get("/api/sessions/_workspace").status_code == 400
            assert client.get("/api/sessions/_WORKSPACE").status_code == 400
            assert client.get("/api/sessions/_workspace/events").status_code == 400
            assert (
                client.post(
                    "/api/sessions/_workspace/upload",
                    content=b"a,b\n1,2\n",
                    headers={**orig_hdr, "x-filename": "w.csv"},
                ).status_code
                == 400
            )
            assert (
                client.post(
                    "/api/sessions", json={"session_id": "_workspace"}, headers=orig_hdr
                ).status_code
                == 400
            )
            assert (
                client.post(
                    "/api/sessions/_workspace/runs",
                    json={"kernel_id": "bulk_de", "purpose": "exploratory", "parameters": {}},
                    headers=orig_hdr,
                ).status_code
                == 400
            )
            assert client.get("/api/sessions/bad%20sid!!/events").status_code == 400
            assert client.get("/api/sessions/nonexistent_sid/events").status_code == 404
            assert (
                client.post(
                    "/api/sessions/nonexistent_sid/upload",
                    content=b"a,b\n1,2\n",
                    headers={**orig_hdr, "x-filename": "x.csv"},
                ).status_code
                == 404
            )

            # 7) P2-4: Referer fallback check on mutating requests when Origin/Sec-Fetch-Site absent
            for bad_ref in (
                "https://evil.example/csrf",
                "http://127.0.0.1:3000/page",
                "http://localhost:8765/page",
                "https://127.0.0.1:8765/page",
                "",
            ):
                r_ref = client.post(
                    "/api/sessions",
                    json={"session_id": "s_ref_blocked"},
                    headers={"Referer": bad_ref},
                )
                assert r_ref.status_code == 403, (bad_ref, r_ref.status_code)

            r_ref_ok = client.post(
                "/api/sessions",
                json={"session_id": "s_ref_ok", "title": "Ref OK"},
                headers={"Referer": "http://127.0.0.1:8765/dashboard"},
            )
            assert r_ref_ok.status_code == 200
        finally:
            rt.close()


@pytest.mark.browser
def test_studio_playwright_live_e2e_zero_console_errors() -> None:
    import json
    import zipfile

    from playwright.sync_api import sync_playwright

    with tempfile.TemporaryDirectory(prefix="dh_st_pw_") as tmpdir:
        tmp = Path(tmpdir).resolve()
        rt, ws_str = _seed_studio_workspace(tmp, max_upload_bytes=64 * 1024)
        ws = Path(ws_str)

        # Seed small count/design CSVs + dual trusted signers for full browser UI workflow
        rng = np.random.default_rng(123)
        n_genes, n_donors = 20, 8
        counts = rng.negative_binomial(8.0, 8.0 / 68.0, size=(n_genes, n_donors))
        counts[:4, 4:] = rng.negative_binomial(12.0, 12.0 / 412.0, size=(4, 4))
        df_c = pd.DataFrame(counts, columns=[f"S{i}" for i in range(n_donors)])
        df_c.insert(0, "feature_id", [f"G{i}" for i in range(n_genes)])
        df_c.to_csv(ws / "data" / "pw_counts.csv", index=False)
        pd.DataFrame(
            {
                "sample_id": df_c.columns[1:],
                "donor_id": [f"PW_DONOR_{i}" for i in range(n_donors)],
                "arm": ["ctrl"] * 4 + ["stim"] * 4,
                "batch": ["B1", "B2"] * 4,
            }
        ).to_csv(ws / "data" / "pw_meta.csv", index=False)

        priv_a, pub_a = generate_ed25519_keypair()
        priv_r, pub_r = generate_ed25519_keypair()
        signer_a = TrustedSigner(
            key_id="k-pw-a", subject_id="pw-author", role="author", public_key_pem=pub_a
        )
        signer_r = TrustedSigner(
            key_id="k-pw-r", subject_id="pw-rev", role="reviewer", public_key_pem=pub_r
        )
        add_trusted_signer(ws, signer_a)
        add_trusted_signer(ws, signer_r)

        h5_up = tmp / "pw_cells.h5ad"
        ad.AnnData(
            X=sp.csr_matrix(np.ones((4, 2), dtype=np.float32)),
            obs=pd.DataFrame({"cell_type": ["T", "B", "T", "B"]}, index=["c0", "c1", "c2", "c3"]),
            var=pd.DataFrame(index=["g0", "g1"]),
            obsm={"X_umap": np.array([[0.1, 0.2], [1.1, 1.2], [0.2, 0.3], [1.2, 1.1]])},
        ).write_h5ad(h5_up)

        app = create_studio_app(rt)

        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.bind(("127.0.0.1", 0))
            port = int(s.getsockname()[1])

        config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
        server = uvicorn.Server(config)
        thread = threading.Thread(target=server.run, daemon=True)
        thread.start()
        try:
            url = f"http://127.0.0.1:{port}"
            for _ in range(40):
                try:
                    with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                        break
                except OSError:
                    time.sleep(0.05)

            code = rt.issue_bootstrap_code(url)
            console_errors: list[str] = []
            page_errors: list[str] = []

            with sync_playwright() as p:
                browser = p.chromium.launch(headless=True)
                page = browser.new_page()
                page.on(
                    "console",
                    lambda msg: console_errors.append(msg.text) if msg.type == "error" else None,
                )
                page.on("pageerror", lambda err: page_errors.append(str(err)))

                resp = page.goto(url, wait_until="domcontentloaded")
                assert resp is not None and resp.status == 200
                page.get_by_label("Bootstrap Code").wait_for(timeout=5_000)
                nav_ms = float(
                    page.evaluate(
                        "() => { const n = performance.getEntriesByType('navigation')[0]; "
                        "return n ? (n.domContentLoadedEventEnd - n.startTime) : 0; }"
                    )
                )
                assert nav_ms < 500.0, f"Initial shell load exceeded 500ms budget: {nav_ms:.1f}ms"
                assert "#token=" not in page.url and "token=" not in page.url
                csp = resp.headers.get("content-security-policy", "")
                assert "script-src 'nonce-" in csp

                page.get_by_label("Bootstrap Code").fill(code)
                page.get_by_role("button", name="Verify & Open Studio").click()

                page.get_by_text("private_offline").wait_for(timeout=10_000)
                assert page.get_by_test_id("clinical-banner").inner_text() == (
                    "clinical_release_allowed=false"
                )
                # Default Overview tab renders KPIs, Package export, and Appearance
                page.get_by_test_id("report-overview").wait_for(timeout=10_000)
                kpi_text = page.get_by_test_id("kpi-outcome").inner_text()
                assert any(tok in kpi_text for tok in ("In Progress", "Completed", "Abstained"))
                page.get_by_label("Appearance").select_option("light")
                assert page.evaluate("document.documentElement.dataset.theme") == "light"
                page.get_by_label("Appearance").select_option("dark")
                assert page.evaluate("document.documentElement.dataset.theme") == "dark"

                # Switch to Workflows tab & open Sessions drawer
                page.get_by_role("tab", name="Workflows").click()
                page.get_by_text("aim_1").wait_for(timeout=10_000)

                # Exercise UI file upload in s_studio
                page.get_by_label("Upload artifact").set_input_files(str(h5_up))
                page.get_by_text("Uploaded art_").wait_for(timeout=10_000)

                # Full confirmatory browser workflow on aim_1: E1->E2->Freeze->E5->Run->L1->E6
                page.locator("#trans-aim-id").fill("aim_1")
                page.locator("#trans-state").select_option("E1")
                page.get_by_role("button", name="Transition Aim").click()
                page.get_by_text("E1 / none").wait_for(timeout=10_000)

                page.locator("#trans-state").select_option("E2")
                page.get_by_role("button", name="Transition Aim").click()
                page.get_by_text("E2 / L1").wait_for(timeout=10_000)

                page.locator("#plan-aim-id").fill("aim_1")
                page.locator("#plan-kernel-id").select_option("bulk_de")
                page.locator("#plan-purpose").select_option("confirmatory")
                page.locator("#plan-params-json").fill(
                    json.dumps(
                        {
                            "expression": "data/pw_counts.csv",
                            "metadata": "data/pw_meta.csv",
                            "formula": "~ arm + batch",
                            "target_term": "arm",
                        }
                    )
                )
                freeze = page.get_by_role("button", name="Freeze Plan")
                run = page.get_by_role("button", name="Submit Kernel Run")
                ack_freeze = page.get_by_label("I acknowledge L1 only for this freeze")
                ack_run = page.get_by_label("I acknowledge L1 only for this run")
                assert "prospective calibration" in page.get_by_test_id("v2-limit").inner_text()
                assert not ack_freeze.is_checked() and not ack_run.is_checked()
                assert freeze.is_disabled() and run.is_disabled()
                assert page.locator("#trans-tier option").all_text_contents() == ["none", "L1"]
                assert page.locator("#rev-tier option").all_text_contents() == ["L1"]
                ack_freeze.check()
                assert freeze.is_enabled() and run.is_disabled()
                with page.expect_request("**/s_studio/plans") as plan_request:
                    freeze.click()
                frozen_request = plan_request.value.post_data_json
                assert isinstance(frozen_request, dict)
                assert frozen_request["operator_acknowledged_l1"] is True
                page.get_by_text("Frozen plan plan-").wait_for(timeout=10_000)
                frozen_plan_id = page.locator("#plan-id-input").input_value()
                assert frozen_plan_id.startswith("plan-")

                with rt.ledger.transaction() as conn:
                    prow = conn.execute(
                        "SELECT plan_sha256 FROM plans WHERE plan_id = ?", (frozen_plan_id,)
                    ).fetchone()
                    srow = conn.execute(
                        "SELECT revision FROM sessions WHERE session_id = 's_studio'"
                    ).fetchone()
                assert prow is not None and srow is not None
                s_rev = int(srow["revision"])
                plan_sha = str(prow["plan_sha256"])
                apps_json = json.dumps(
                    [
                        sign_approval(
                            build_approval_payload(
                                plan_sha256=plan_sha,
                                plan_id=frozen_plan_id,
                                session_id="s_studio",
                                revision=s_rev,
                                signer=signer_a,
                            ),
                            priv_a,
                        ).model_dump(mode="json"),
                        sign_approval(
                            build_approval_payload(
                                plan_sha256=plan_sha,
                                plan_id=frozen_plan_id,
                                session_id="s_studio",
                                revision=s_rev,
                                signer=signer_r,
                            ),
                            priv_r,
                        ).model_dump(mode="json"),
                    ]
                )
                assert not ack_freeze.is_checked() and not ack_run.is_checked()
                # Use the same authenticated browser session and real signed payload.
                denied = page.request.post(
                    f"{url}/api/sessions/s_studio/aims/aim_1/transition",
                    data={
                        "target_state": "E5",
                        "requested_tier": "L1",
                        "plan_id": frozen_plan_id,
                        "approvals": json.loads(apps_json)[:1],
                    },
                    headers={"Origin": url},
                )
                assert denied.status == 400
                assert "Exactly two signed approvals" in denied.json()["error"]
                with rt.ledger.transaction() as conn:
                    assert conn.execute("SELECT epistemic_state FROM aims").fetchone()[0] == "E2"
                    assert conn.execute("SELECT count(*) FROM approvals").fetchone()[0] == 0
                page.locator("#approvals-json").fill(apps_json)
                page.locator("#trans-state").select_option("E5")
                with page.expect_response("**/aims/aim_1/transition") as transition:
                    page.get_by_role("button", name="Transition Aim").click()
                assert transition.value.status == 200
                assert transition.value.json()["transition"]["claim_tier"] == "L1"
                page.get_by_text("E5 / L1").wait_for(timeout=10_000)

                assert run.is_disabled() and not ack_run.is_checked()
                ack_run.check()
                assert freeze.is_disabled()
                with page.expect_request("**/s_studio/runs") as run_submission:
                    run.click()
                submitted = run_submission.value.post_data_json
                assert isinstance(submitted, dict)
                assert submitted["operator_acknowledged_l1"] is True
                assert submitted["plan_id"] == frozen_plan_id
                assert not ack_run.is_checked() and run.is_disabled()
                page.get_by_text("status: completed").wait_for(timeout=15_000)

                submitted_run_id = page.locator("#rev-run-id").input_value()
                assert submitted_run_id.startswith("run-")
                page.get_by_role("listitem").filter(
                    has_text=f"{submitted_run_id} · completed"
                ).get_by_role("button", name="Inspect Receipt").click()
                page.get_by_test_id("run-receipt-viewer").wait_for(timeout=10_000)
                receipt_text = page.get_by_test_id("run-receipt-viewer").inner_text()
                assert "receipt_sha256" in receipt_text
                inspected_run = json.loads(receipt_text)["run"]
                assert inspected_run["run_id"] == submitted_run_id
                assert inspected_run["evidence_tier"] == "L1"
                assert inspected_run["plan_sha256"] == plan_sha
                receipt_dialog = page.get_by_role("dialog")
                if receipt_dialog.count() > 0:
                    receipt_dialog.get_by_role("button", name="Close").click()

                page.locator("#rev-aim-id").fill("aim_1")
                page.locator("#rev-tier").select_option("L1")
                page.get_by_role("button", name="Run Critic Review").click()
                page.get_by_text("Critic review complete:").wait_for(timeout=10_000)
                review_id_val = page.locator("#trans-review-id").input_value()
                assert review_id_val.startswith("rev-")

                page.locator("#trans-state").select_option("E6")
                page.locator("#trans-tier").select_option("L1")
                page.get_by_role("button", name="Transition Aim").click()
                page.get_by_text("E6 / L1").wait_for(timeout=10_000)

                # Exercise Sessions drawer: Create Session + Propose Aim + Switch Back reset check
                ack_freeze.check()
                page.get_by_role("button", name="← Sessions").click()
                page.get_by_label("New Session ID").fill("s_pw_ui")
                page.get_by_label("Title").fill("PW UI Session")
                page.get_by_role("button", name="Create Session").click()
                page.get_by_text("Created session s_pw_ui").wait_for(timeout=10_000)
                assert not ack_freeze.is_checked() and not ack_run.is_checked()
                assert page.locator("#plan-params-json").input_value() == "{}"
                page.get_by_label("Aim ID", exact=True).fill("aim_pw")
                page.get_by_label("Research Question").fill("UI proposed offline aim?")
                page.get_by_role("button", name="Propose Aim").click()
                page.get_by_text("Proposed aim aim_pw in E0").wait_for(timeout=10_000)
                page.get_by_label("Aim ID", exact=True).fill("aim_unsaved_leak")
                page.get_by_label("Research Question").fill("Unsaved question leak")
                page.get_by_label("Active Session").select_option("s_studio")
                page.get_by_text("aim_1", exact=True).first.wait_for(timeout=10_000)
                assert page.locator("#new-aim-id").input_value() == ""
                assert page.locator("#new-aim-question").input_value() == ""
                assert page.locator("#plan-params-json").input_value() == "{}"

                # Switch to Findings tab: 30k-gene volcano <-> table + SVG/PDF/PNG + 100k embedding
                page.get_by_role("tab", name="Findings").click()
                page.locator("#result-artifact-select").wait_for(timeout=10_000)
                page.locator("#result-artifact-select").select_option("art_de")
                page.get_by_test_id("volcano-count").wait_for(timeout=10_000)
                page.get_by_text("Plotted genes: 30,000").wait_for(timeout=10_000)
                assert "30,000" in page.get_by_test_id("volcano-count").inner_text()
                page.get_by_test_id("table-total-count").wait_for(timeout=10_000)
                assert "30,000" in page.get_by_test_id("table-total-count").inner_text()

                page.get_by_label("Filter gene symbol").fill("TP53")
                page.get_by_role("cell", name="TP53", exact=True).wait_for(timeout=10_000)
                page.get_by_role("cell", name="TP53", exact=True).click()
                page.get_by_test_id("selected-feature").wait_for(timeout=5_000)
                assert "TP53" in page.get_by_test_id("selected-feature").inner_text()

                for btn_name, ext in (
                    ("Export Deterministic SVG", ".svg"),
                    ("Export Deterministic PDF", ".pdf"),
                    ("Export 300 DPI PNG", ".png"),
                ):
                    page.get_by_role("button", name=btn_name).click()
                    status_badge = page.get_by_test_id("export-status").filter(has_text=ext)
                    status_badge.wait_for(timeout=10_000)
                    files = list(rt.exports_dir.glob(f"*{ext}"))
                    assert files, f"Missing exported {ext} artifact"
                    assert files[0].with_suffix(ext + ".provenance.json").exists()

                page.locator("#embedding-artifact-select").select_option("art_umap")
                page.get_by_test_id("deckgl-canvas").wait_for(timeout=10_000)
                page.get_by_text("100,000 points").wait_for(timeout=10_000)

                # Exercise Figures (interactive Plotly + static toggle), Code, Evidence, Overview
                page.get_by_role("tab", name="Figures").click()
                figures_panel = page.get_by_role("tabpanel", name="Figures")
                figures_panel.get_by_text("Studio Differential Expression Volcano").first.wait_for(
                    timeout=10_000
                )
                figures_panel.get_by_role("button", name="Static PNG").first.click()
                figures_panel.locator(
                    'img[alt="Studio Differential Expression Volcano"]:visible'
                ).first.wait_for(timeout=10_000)
                page.get_by_role("tab", name="Code").click()
                page.get_by_text("bulk_de", exact=True).first.wait_for(timeout=10_000)
                page.get_by_role("tab", name="Evidence").click()
                page.get_by_text("Ed25519 Plan Approvals").wait_for(timeout=10_000)
                page.get_by_role("tab", name="Overview").click()
                page.get_by_test_id("report-overview").wait_for(timeout=10_000)
                assert "Completed" in page.get_by_test_id("kpi-outcome").inner_text()
                assert "L1 · Execution verified" in page.get_by_test_id("kpi-evidence").inner_text()
                current = page.locator("#sec-conclusions li", has_text="Current")
                assert current.count() == 1 and "L1" in (current.text_content() or "")

                pkg_resp = page.request.get(f"{url}/api/sessions/s_studio/package.zip")
                assert pkg_resp.status == 200
                assert "application/zip" in pkg_resp.headers.get("content-type", "")

                with zipfile.ZipFile(io.BytesIO(pkg_resp.body())) as archive:
                    report = json.loads(archive.read("report.json"))
                    assert report["clinical_release_allowed"] is False
                    assert report["kpis"]["evidence_tier"] == "L1"
                    assert len(report["references"]["custody"]["approvals"]) == 2
                    review = report["conclusions_and_uncertainty"]["reviews"][0]
                    assert review["review_id"] == review_id_val and review["claim_tier"] == "L1"
                    (reported_run,) = [
                        item
                        for item in report["findings_and_figures"]["runs"]
                        if item["plan_id"] == frozen_plan_id
                    ]
                    assert review["run_id"] == reported_run["run_id"] == inspected_run["run_id"]
                    assert reported_run["receipt_sha256"] == inspected_run["receipt_sha256"]

                # Verify live HTTP 413 oversized upload check on authenticated Studio API
                up_413 = page.request.post(
                    f"{url}/api/sessions/s_studio/upload",
                    data=b"X" * 96 * 1024,
                    headers={"x-filename": "too_big.csv", "Origin": url},
                )
                assert up_413.status == 413

                # Logout returns cleanly to Bootstrap Gate
                page.get_by_role("button", name="Logout").click()
                page.get_by_label("Bootstrap Code").wait_for(timeout=10_000)
                browser.close()

            assert console_errors == [], f"Console errors: {console_errors}"
            assert page_errors == [], f"Page errors: {page_errors}"
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            rt.close()


def test_studio_read_only_public_report_figures_and_package_zip() -> None:
    """Verify public_only read_only Studio serves /report, /figures, and /package.zip."""
    import io
    import json
    import zipfile
    from unittest.mock import MagicMock

    from devharness.bio.viz.exporter import export_publication_figure
    from devharness.bio.viz.plot_spec import EpistemicPlotHeader, PlotSpecV2
    from devharness.custody.dag import ExecutionDAG
    from devharness.custody.epistemic import propose_aim, transition_aim
    from devharness.custody.ledger import CustodyLedger
    from devharness.runtime.oci import OciEngine, OciExecutionResult, OciExecutionSpec

    with tempfile.TemporaryDirectory(prefix="dh_st_pub_") as tmpdir:
        tmp = Path(tmpdir).resolve()
        ws = tmp / "pub_ws"
        init_workspace_policy(ws, "public_only")
        (ws / "data").mkdir(parents=True, exist_ok=True)

        # Default read_only=False still rejects public_only workspaces
        with pytest.raises(PermissionError, match="public_only"):
            StudioRuntime(workspace=ws)

        state = ws / ".devharness-daemon"
        ledger = CustodyLedger(state / "devharness.sqlite3", workspace_mode="public_only")
        dag = ExecutionDAG(state / "dag")
        ops = WorkspaceKernelService(
            workspace=ws,
            ledger=ledger,
            dag=dag,
            outputs_dir=state / "outputs",
            privacy_class="public",
        )
        ledger.create_session(
            session_id="s_pub",
            title="Public Motor Neuron Study",
            workspace_mode="public_only",
        )
        in_csv = ws / "data" / "intake_counts.csv"
        in_csv.write_text("feature_id,S1,S2\nG1,10,12\nG2,4,8\n", encoding="utf-8")
        ledger.register_artifact(
            artifact_id="in_1",
            session_id="s_pub",
            relative_path="data/intake_counts.csv",
            sha256=sha256_bytes(in_csv.read_bytes()),
            fmt="csv",
            measurement_class="raw_integer_counts",
            count_1_verified=True,
            tainted_noncount=False,
            privacy_class="public",
            source_lane="intake",
            metadata={"n_obs": 2, "n_vars": 2},
        )
        # Simulate only the container. The executor stages, harvests and commits the preview.
        summary = "stage,fraction\nE9,0.15\nE10,0.30\nE11,0.63\n"
        code = (
            f"from pathlib import Path\nPath('/outputs/stage_summary.csv').write_text({summary!r})"
        )

        def write_summary(spec: OciExecutionSpec, **kwargs: Any) -> OciExecutionResult:
            assert spec.input_dir and spec.output_dir
            assert (Path(spec.input_dir) / "exploratory.py").read_text() == code
            (Path(spec.output_dir) / "stage_summary.csv").write_text(summary, encoding="utf-8")
            return OciExecutionResult(
                engine="docker",
                container_id="synthetic_summary",
                returncode=0,
                stdout="",
                stderr="",
                timed_out=False,
            )

        engine = MagicMock(spec=OciEngine)
        engine.engine = "docker"
        engine.run.side_effect = write_summary
        executor = RuntimeExecutor(
            workspace=ws,
            ledger=ledger,
            dag=dag,
            policy=load_workspace_policy(ws),
            oci_engine_factory=lambda: engine,
        )
        run = executor.execute_tier2_oci(
            ExecutionRequest(
                session_id="s_pub",
                branch_id="s_pub:main",
                execution_lane="tier2_exploratory",
                kernel_id="tier2_exploratory",
                purpose="exploratory",
                inline_code=code,
            )
        )
        assert run.status == "completed" and run.evidence_tier == "L1", run.error
        (preview,) = run.payload["harvested_outputs"]
        assert preview["sha256"] == sha256_bytes(summary.encode())

        # Derived DE table + exported PNG & SVG figures with provenance sidecars
        de_csv = state / "outputs" / "de_pub.csv"
        de_csv.write_text(
            "feature_id,effect,p_value,q_value\nChat,1.8,0.001,0.005\nIsl1,-1.1,0.02,0.04\n",
            encoding="utf-8",
        )
        de_sha = sha256_bytes(de_csv.read_bytes())
        de_run_id = _produce_studio_table(
            ops, "s_pub", "tbl_de", de_csv, {"bytes": de_csv.stat().st_size}
        )
        hdr = EpistemicPlotHeader(
            evidence_level="L1",
            epistemic_status="exploratory",
            biological_unit_count=3,
            observation_count=6,
            tested_universe_size=2,
            n_failed=0,
            clinical_release_allowed=False,
        )
        for fmt in ("png", "svg"):
            fig_path = state / "outputs" / f"plt_pub.{fmt}"
            spec = PlotSpecV2(
                plot_id=f"plt_pub_{fmt}",
                chart_type="volcano",
                title="Public Volcano",
                data_artifact_sha256=de_sha,
                epistemic_header=hdr,
            )
            export_publication_figure(
                spec, output_path=fig_path, fmt=fmt, data=de_csv, dpi=150, verify_data_sha256=True
            )
            ops.register_derived_artifact(
                artifact_id=f"plt_{fmt}",
                session_id="s_pub",
                path=fig_path,
                fmt=fmt,
                source_lane="export",
                measurement_class="plot_spec",
                metadata={
                    "chart_type": "volcano",
                    "title": f"Public Volcano ({fmt})",
                    "source_artifact_id": "tbl_de",
                    "run_id": de_run_id,
                },
                parents=(("tbl_de", "plot_source"),),
            )

        propose_aim(
            ledger,
            session_id="s_pub",
            aim_id="aim_abstain",
            kind="confirmatory",
            question="Confirmatory test?",
            estimand="log2FC",
            claim_type="differential_expression",
            definition={},
        )
        transition_aim(
            ledger,
            session_id="s_pub",
            aim_id="aim_abstain",
            target_state="E_ABSTAIN",
            outcome={"blocking_gates": ["Embryo identifiers unavailable"]},
        )

        # Record a verified literature citation event in the ledger
        with ledger.transaction() as conn:
            ledger.append_event(
                conn,
                session_id="s_pub",
                kind="literature_search",
                payload={
                    "provider": "europepmc",
                    "query": "motor neuron",
                    "results": [
                        {
                            "title": "Mouse Motor Neuron Atlas",
                            "doi": "10.1000/atlas",
                            "year": "2024",
                        }
                    ],
                },
            )

        # Open read-only StudioRuntime (must not acquire mode.lock or write DB)
        assert not (state / "mode.lock").exists()
        rt = StudioRuntime(workspace=ws, read_only=True)
        assert rt.read_only is True
        assert not (state / "mode.lock").exists()
        try:
            app = create_studio_app(rt)
            client = TestClient(app, base_url="http://127.0.0.1:8765")
            orig = {"Origin": "http://127.0.0.1:8765"}

            # Unauthenticated access blocked
            assert client.get("/api/sessions/s_pub/report").status_code == 401
            assert client.get("/api/sessions/s_pub/figures/plt_png").status_code == 401
            assert client.get("/api/sessions/s_pub/package.zip").status_code == 401

            code = rt.issue_bootstrap_code("http://127.0.0.1:8765")
            r_boot = client.post("/api/bootstrap", json={"code": code}, headers=orig)
            assert r_boot.status_code == 200 and r_boot.json()["read_only"] is True
            assert client.get("/api/workspace").json()["read_only"] is True

            # All mutating routes blocked with 403 READ_ONLY_STUDIO
            for path, payload in (
                ("/api/sessions", {"session_id": "s_new"}),
                ("/api/sessions/s_pub/aims", {"aim_id": "a2", "question": "Q"}),
                ("/api/sessions/s_pub/plans", {"kernel_id": "bulk_de", "parameters": {}}),
                ("/api/sessions/s_pub/runs", {"kernel_id": "bulk_de", "parameters": {}}),
                (
                    "/api/sessions/s_pub/aims/aim_abstain/transition",
                    {"target_state": "E1"},
                ),
                (
                    "/api/sessions/s_pub/reviews",
                    {
                        "aim_id": "aim_abstain",
                        "run_id": "r1",
                        "claim_type": "differential_expression",
                        "requested_tier": "L1",
                    },
                ),
                ("/api/sessions/s_pub/export", {"artifact_id": "tbl_de", "format": "png"}),
            ):
                r_mut = client.post(path, json=payload, headers=orig)
                assert r_mut.status_code == 403 and r_mut.json()["error_code"] == "READ_ONLY_STUDIO"
            r_up = client.post(
                "/api/sessions/s_pub/upload",
                content=b"a,b\n1,2\n",
                headers={**orig, "x-filename": "x.csv"},
            )
            assert r_up.status_code == 403 and r_up.json()["error_code"] == "READ_ONLY_STUDIO"

            # Verify /report payload accuracy
            r_rep = client.get("/api/sessions/s_pub/report")
            assert r_rep.status_code == 200
            rep = r_rep.json()
            assert rep["read_only"] is True
            assert rep["clinical_release_allowed"] is False
            assert rep["kpis"]["outcome"] == "Abstained"
            assert rep["kpis"]["datasets"] == 1
            assert rep["kpis"]["figures"] == 2
            assert rep["kpis"]["verified_citations"] == 1
            by_run = {
                item["run_id"]: set(item["output_artifact_ids"])
                for item in rep["findings_and_figures"]["runs"]
            }
            assert by_run[run.run_id] == {preview["artifact_id"]}
            assert by_run[de_run_id] == {"tbl_de", "plt_png", "plt_svg"}
            assert rep["data_and_design"]["datasets"][0]["name"] == "intake_counts.csv"
            assert any(
                "Embryo identifiers unavailable" in g
                for g in rep["conclusions_and_uncertainty"]["unmet_gates"]
            )
            assert any(
                tp["name"] == "stage_summary.csv"
                for tp in rep["findings_and_figures"]["table_previews"]
            )

            # Verify /figures/{aid} headers and CSP sandbox on SVG
            r_png = client.get("/api/sessions/s_pub/figures/plt_png")
            assert r_png.status_code == 200 and r_png.headers["content-type"] == "image/png"
            r_svg = client.get("/api/sessions/s_pub/figures/plt_svg")
            assert r_svg.status_code == 200
            assert "image/svg+xml" in r_svg.headers["content-type"]
            assert "sandbox" in r_svg.headers.get("content-security-policy", "")
            assert client.get("/api/sessions/s_pub/figures/tbl_de").status_code == 400

            # Verify /package.zip contents and custody SHA256SUMS
            r_pkg = client.get("/api/sessions/s_pub/package.zip")
            assert r_pkg.status_code == 200
            with zipfile.ZipFile(io.BytesIO(r_pkg.content)) as zf:
                names = set(zf.namelist())
                assert "report.json" in names
                assert "custody_verification.json" in names
                assert "MANIFEST.json" in names
                assert "SHA256SUMS.json" in names
                assert not any("sqlite3" in n for n in names)
                assert any(n.startswith("figures/plt_png_") for n in names)
                assert any(n.endswith(".provenance.json") for n in names)
                sums = json.loads(zf.read("SHA256SUMS.json"))["files"]
                for member, digest in sums.items():
                    assert sha256_bytes(zf.read(member)) == digest
                manifest = json.loads(zf.read("MANIFEST.json"))
                assert manifest["clinical_release_allowed"] is False
                assert manifest["referenced_inputs"][0]["artifact_id"] == "in_1"

            # Tamper registered artifact on disk -> 409 on both /figures and /package.zip
            (state / "outputs" / "plt_pub.png").write_bytes(b"tampered")
            assert client.get("/api/sessions/s_pub/figures/plt_png").status_code == 409
            assert client.get("/api/sessions/s_pub/package.zip").status_code == 409
        finally:
            rt.close()


def test_studio_api_branch_parity_lineage_pii_scrub_and_bounded_posts() -> None:
    """Verify Studio G2 branch parity, aim/plan/run/export lineage, PII scrub, and 1 MiB cap."""
    import asyncio
    import json
    import sqlite3

    with tempfile.TemporaryDirectory(prefix="dh_st_hard_") as tmpdir:
        rt, _ = _seed_studio_workspace(Path(tmpdir).resolve())
        try:
            rt.ledger.add_private_identifiers(["DONOR_SECRET_99", "MRN-99887766"])
            app = create_studio_app(rt)
            client = TestClient(app, base_url="http://127.0.0.1:8765")
            orig = {"Origin": "http://127.0.0.1:8765"}
            code = rt.issue_bootstrap_code("http://127.0.0.1:8765")
            assert (
                client.post("/api/bootstrap", json={"code": code}, headers=orig).status_code == 200
            )

            # Upload counts & metadata to s_studio
            counts_csv = b"feature_id,S1,S2,S3,S4\nG1,10,12,40,42\nG2,20,22,8,9\n"
            r_up_c = client.post(
                "/api/sessions/s_studio/upload",
                content=counts_csv,
                headers={**orig, "x-filename": "counts.csv"},
            )
            assert r_up_c.status_code == 200
            c_aid = r_up_c.json()["artifact_id"]

            # 1) Create a Studio branch without parent_branch_id -> defaults to s_studio:main
            #    and rejects bogus from_run_id / non-list from_artifact_ids
            r_bad_run = client.post(
                "/api/sessions/s_studio/branches",
                json={"branch_id": "s_studio:b_bad", "title": "Bad", "from_run_id": "run-FAKE"},
                headers=orig,
            )
            assert r_bad_run.status_code == 400
            r_bad_list = client.post(
                "/api/sessions/s_studio/branches",
                json={"branch_id": "s_studio:b_bad2", "title": "Bad", "from_artifact_ids": "in_1"},
                headers=orig,
            )
            assert r_bad_list.status_code == 400

            r_br = client.post(
                "/api/sessions/s_studio/branches",
                json={
                    "branch_id": "s_studio:b_good",
                    "title": "Good Branch",
                    "from_artifact_ids": [c_aid],
                    "reason": "Explore alternative model",
                },
                headers=orig,
            )
            assert r_br.status_code == 200
            br_data = r_br.json()["branch"]
            assert br_data["parent_branch_id"] == "s_studio:main"
            assert br_data["from_artifact_ids"] == [c_aid]
            assert len(br_data["dag_node_sha256"]) == 64

            # Backtrack requires non-empty reason and list types
            r_bt_no_reason = client.post(
                "/api/sessions/s_studio/branches/s_studio:b_good/backtrack",
                json={"title": "BT"},
                headers=orig,
            )
            assert r_bt_no_reason.status_code == 400
            r_bt_bad_list = client.post(
                "/api/sessions/s_studio/branches/s_studio:b_good/backtrack",
                json={"title": "BT", "reason": "Why", "invalidate_aim_ids": "aim_1"},
                headers=orig,
            )
            assert r_bt_bad_list.status_code == 400

            # 2) aims_endpoint validates & forwards branch_id + parent_artifact_ids edges
            r_aim = client.post(
                "/api/sessions/s_studio/aims",
                json={
                    "aim_id": "aim_branch",
                    "branch_id": "s_studio:b_good",
                    "question": "What happens for DONOR_SECRET_99 at /Users/secretuser/x.h5ad?",
                    "parent_artifact_ids": [c_aid],
                },
                headers=orig,
            )
            assert r_aim.status_code == 200
            assert r_aim.json()["aim"]["branch_id"] == "s_studio:b_good"
            edges = rt.ledger.list_dependency_edges("s_studio")
            assert any(
                e["source_kind"] == "artifact"
                and e["source_id"] == c_aid
                and e["target_kind"] == "aim"
                and e["target_id"] == "aim_branch"
                for e in edges
            )

            # 3) runs_endpoint and plans_endpoint forward step_name & parent_run_id
            r_run1 = client.post(
                "/api/sessions/s_studio/runs",
                json={
                    "kernel_id": "matrix_audit",
                    "branch_id": "s_studio:b_good",
                    "purpose": "exploratory",
                    "step_name": "step_one_audit",
                    "parameters": {"expression": c_aid},
                },
                headers=orig,
            )
            assert r_run1.status_code == 200
            rid1 = r_run1.json()["run_id"]
            r_plan2 = client.post(
                "/api/sessions/s_studio/plans",
                json={
                    "kernel_id": "matrix_audit",
                    "branch_id": "s_studio:b_good",
                    "aim_id": "aim_branch",
                    "parent_run_id": rid1,
                    "step_name": "step_two_plan",
                    "purpose": "exploratory",
                    "parameters": {"expression": c_aid},
                },
                headers=orig,
            )
            assert r_plan2.status_code == 200
            with rt.ledger.transaction() as conn:
                prow = conn.execute(
                    "SELECT plan_json FROM plans WHERE plan_id = ?",
                    (r_plan2.json()["plan"]["plan_id"],),
                ).fetchone()
                p_obj = json.loads(str(prow["plan_json"]))
                assert p_obj["parent_run_id"] == rid1
                assert p_obj["step_name"] == "step_two_plan"

            # 4) export_figure records plot_source parent edge
            de_csv = b"feature_id,effect,p_value,q_value\nG1,1.5,0.001,0.01\nG2,-1.2,0.01,0.05\n"
            r_up_de = client.post(
                "/api/sessions/s_studio/upload",
                content=de_csv,
                headers={**orig, "x-filename": "de.csv"},
            )
            assert r_up_de.status_code == 200
            de_aid = r_up_de.json()["artifact_id"]
            r_exp = client.post(
                "/api/sessions/s_studio/export",
                json={"artifact_id": de_aid, "format": "png", "chart_type": "volcano"},
                headers=orig,
            )
            assert r_exp.status_code == 200
            plt_aid = r_exp.json()["artifact_id"]
            lineage = rt.ledger.list_artifact_lineage("s_studio")
            assert any(
                ln["parent_artifact_id"] == de_aid
                and ln["child_artifact_id"] == plt_aid
                and ln["relation"] == "plot_source"
                for ln in lineage
            )

            # 5) session_detail & sessions_endpoint scrub PII, host paths, & expanded PII keys
            r_sess_post = client.post(
                "/api/sessions",
                json={
                    "session_id": "s_pii",
                    "title": "DONOR_SECRET_99 MRN-99887766 /Users/secretuser/raw.h5ad",
                },
                headers=orig,
            )
            assert r_sess_post.status_code == 200
            s_post_txt = r_sess_post.text
            for tok in ("DONOR_SECRET_99", "MRN-99887766", "/Users/secretuser"):
                assert tok not in s_post_txt
            assert "DONOR_SECRET_99" not in client.get("/api/sessions").text
            det_txt = client.get("/api/sessions/s_studio").text
            for tok in ("DONOR_SECRET_99", "/Users/secretuser"):
                assert tok not in det_txt

            # push_studio_event scrubs payload (including expanded keys like subjectname)
            async def _capture_sse() -> dict[str, Any]:
                q = rt.subscribe_events()
                try:
                    rt.push_studio_event(
                        "s_studio",
                        "test_evt",
                        {
                            "subjectname": "Alice Secret",
                            "birthdate": "1990-01-01",
                            "phonenumber": "555-0199",
                            "note": "DONOR_SECRET_99 /Users/secretuser/raw.h5ad",
                        },
                    )
                    return await q.get()
                finally:
                    rt.unsubscribe_events(q)

            evt = asyncio.run(_capture_sse())
            evt_str = json.dumps(evt)
            for forbidden in (
                "Alice Secret",
                "1990-01-01",
                "555-0199",
                "DONOR_SECRET_99",
                "/Users/secretuser",
            ):
                assert forbidden not in evt_str

            # 6) Bounded JSON POST (> 1 MiB) -> 413
            big_body = json.dumps({"title": "A" * (1024 * 1024 + 64)}).encode("utf-8")
            r_big = client.post(
                "/api/sessions/s_studio/branches",
                content=big_body,
                headers={**orig, "content-type": "application/json"},
            )
            assert r_big.status_code == 413

            # 7) Corrupt plan_json in run_code returns 409 instead of silently passing
            conn = sqlite3.connect(rt.ledger.db_path)
            try:
                with conn:
                    conn.execute("DROP TRIGGER plans_no_update")
                    conn.execute(
                        "UPDATE plans SET plan_json = '{bad-json' WHERE plan_id = ?",
                        (r_run1.json()["plan_id"],),
                    )
            finally:
                conn.close()
            r_rc = client.get(f"/api/sessions/s_studio/runs/{rid1}/code")
            assert r_rc.status_code == 409
        finally:
            rt.close()
