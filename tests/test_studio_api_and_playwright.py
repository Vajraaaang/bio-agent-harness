"""Milestone 3 Studio API security tests and Playwright Chromium E2E test."""

from __future__ import annotations

import io
import socket
import tempfile
import threading
import time
from pathlib import Path

import pandas as pd
import pyarrow.ipc as pa_ipc
import pytest
import uvicorn
from starlette.testclient import TestClient

from devharness.custody.policy import init_workspace_policy
from devharness.interfaces.studio_api import COOKIE_NAME, StudioRuntime, create_studio_app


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
    from devharness.custody.epistemic import propose_aim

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
    pq_path = data_dir / "de_results.parquet"
    df = pd.DataFrame(
        {
            "feature_id": ["TP53", "BRCA1", "GAPDH", "ACTB"],
            "effect": [2.4, -1.7, 0.12, -0.05],
            "p_value": [0.0001, 0.002, 0.65, 0.81],
            "q_value": [0.0004, 0.004, 0.81, 0.81],
        }
    )
    df.to_parquet(pq_path, index=False)
    from devharness.custody.canonical import sha256_file

    rt.ledger.register_artifact(
        artifact_id="art_de",
        session_id="s_studio",
        relative_path="data/de_results.parquet",
        sha256=sha256_file(pq_path),
        fmt="parquet",
        measurement_class="derived_result",
        count_1_verified=False,
        tainted_noncount=False,
        privacy_class="private",
        source_lane="tier1_curated",
        metadata={"n_rows": 4},
    )
    return rt, ws.as_posix()


def test_studio_api_security_bootstrap_413_arrow_and_export() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_st_api_") as tmpdir:
        rt, _ = _seed_studio_workspace(Path(tmpdir), max_upload_bytes=512)
        app = create_studio_app(rt)
        client = TestClient(app, base_url="http://127.0.0.1:8765")

        # 1) Non-loopback Host & cross-site POST rejected (403)
        r_bad_host = client.get("/api/health", headers={"Host": "evil.example:8765"})
        assert r_bad_host.status_code == 403
        r_bad_origin = client.post(
            "/api/bootstrap",
            json={"code": "abc"},
            headers={"Origin": "https://evil.example", "Sec-Fetch-Site": "cross-site"},
        )
        assert r_bad_origin.status_code == 403

        # 2) Unauthenticated /api/workspace rejected (401)
        assert client.get("/api/workspace").status_code == 401

        # 3) Nonce CSP present on index
        idx = client.get("/")
        assert idx.status_code == 200
        csp = idx.headers.get("content-security-policy", "")
        assert "script-src 'nonce-" in csp and "object-src 'none'" in csp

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

        # 5) Workspace + Arrow IPC table streaming + deterministic SVG export
        ws_info = client.get("/api/workspace").json()
        assert ws_info["workspace_mode"] == "private_offline"
        assert ws_info["clinical_release_allowed"] is False

        arrow_resp = client.get("/api/sessions/s_studio/table/art_de?format=arrow")
        assert arrow_resp.status_code == 200
        with pa_ipc.open_stream(io.BytesIO(arrow_resp.content)) as reader:
            tbl = reader.read_all()
        assert tbl.num_rows == 4 and "TP53" in tbl["feature_id"].to_pylist()

        exp_resp = client.post(
            "/api/sessions/s_studio/export",
            json={"artifact_id": "art_de", "format": "svg", "title": "Studio SVG"},
        )
        assert exp_resp.status_code == 200 and len(exp_resp.json()["figure_sha256"]) == 64

        # 6) Upload exceeding max_upload_bytes returns 413 cleanly
        r_big = client.post(
            "/api/sessions/s_studio/upload",
            content=b"X" * 1024,
            headers={"x-filename": "too_big.csv"},
        )
        assert r_big.status_code == 413

        # 7) Logout invalidates session cookie
        assert client.post("/api/logout").status_code == 200
        assert client.get("/api/workspace").status_code == 401


@pytest.mark.browser
def test_studio_playwright_live_e2e_zero_console_errors() -> None:
    from playwright.sync_api import sync_playwright

    with tempfile.TemporaryDirectory(prefix="dh_st_pw_") as tmpdir:
        rt, _ = _seed_studio_workspace(Path(tmpdir))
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

                resp = page.goto(url, wait_until="networkidle")
                assert resp is not None and resp.status == 200
                csp = resp.headers.get("content-security-policy", "")
                assert "script-src 'nonce-" in csp

                page.get_by_label("Bootstrap Code").fill(code)
                page.get_by_role("button", name="Verify & Open Studio").click()

                page.get_by_text("private_offline").wait_for(timeout=10_000)
                assert page.get_by_test_id("clinical-banner").inner_text() == (
                    "clinical_release_allowed=false"
                )
                assert "aim_1" in page.content()

                # Switch to Volcano & Results tab and verify TanStack Table + SVG Export
                page.get_by_role("tab", name="Volcano & Results").click()
                page.get_by_text("TP53").wait_for(timeout=10_000)
                page.get_by_role("button", name="Export Deterministic SVG").click()
                page.get_by_test_id("export-status").wait_for(timeout=10_000)

                # Switch to WebGL2 Embedding tab (100k scatter points)
                page.get_by_role("tab", name="WebGL2 Embedding").click()
                page.get_by_test_id("deckgl-canvas").wait_for(timeout=10_000)

                # Logout returns cleanly to Bootstrap Gate
                page.get_by_role("button", name="Logout").click()
                page.get_by_label("Bootstrap Code").wait_for(timeout=10_000)
                browser.close()

            assert console_errors == [], f"Console errors: {console_errors}"
            assert page_errors == [], f"Page errors: {page_errors}"
        finally:
            server.should_exit = True
            thread.join(timeout=5)
            rt.supervisor.shutdown(wait=True)
