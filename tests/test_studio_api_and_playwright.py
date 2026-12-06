"""Milestone 3 Studio API security tests and Playwright Chromium E2E test."""

from __future__ import annotations

import io
import socket
import tempfile
import threading
import time
from pathlib import Path

import numpy as np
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
    df = pd.DataFrame(
        {
            "feature_id": features,
            "effect": eff,
            "p_value": pvals,
            "q_value": qvals,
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
        metadata={"n_rows": n_rows},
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

        for fmt in ("svg", "pdf", "png"):
            exp_resp = client.post(
                "/api/sessions/s_studio/export",
                json={"artifact_id": "art_de", "format": fmt, "title": f"Studio {fmt.upper()}"},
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
        rt, _ = _seed_studio_workspace(Path(tmpdir), max_upload_bytes=512)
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
                assert "aim_1" in page.content()

                # Switch to Volcano & Results tab: 30k-gene volcano <-> table linking + SVG/PDF/PNG
                page.get_by_role("tab", name="Volcano & Results").click()
                page.get_by_test_id("volcano-count").wait_for(timeout=10_000)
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

                # Switch to WebGL2 Embedding tab (100k scatter points)
                page.get_by_role("tab", name="WebGL2 Embedding").click()
                page.get_by_test_id("deckgl-canvas").wait_for(timeout=10_000)
                assert "100,000" in page.content()

                # Verify live HTTP 413 oversized upload check on authenticated Studio API
                up_413 = page.request.post(
                    f"{url}/api/sessions/s_studio/upload",
                    data=b"X" * 1024,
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
            rt.supervisor.shutdown(wait=True)
