"""Tier 4 E2E Playwright smoke wrapper runnable under ``.venv/bin/pytest``."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
ANACONDA_PYTHON = Path("/opt/anaconda3/bin/python3")
RUNNER_PATH = REPO_ROOT / "tests" / "e2e_plots" / "tier4_playwright_runner.py"


@pytest.mark.wal
def test_tier4_playwright_headless_render_and_csp(tmp_path: Path) -> None:
    if not ANACONDA_PYTHON.exists():
        pytest.fail(f"Required Playwright Python interpreter not found at {ANACONDA_PYTHON}")
    output_dir = (tmp_path / "tier4_screenshots").resolve()
    result = subprocess.run(
        [str(ANACONDA_PYTHON), str(RUNNER_PATH), "--output-dir", str(output_dir)],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=180,
    )
    report_path = output_dir / "tier4_report.json"
    assert report_path.is_file(), (
        f"tier4_report.json missing (exit={result.returncode}).\n"
        f"STDOUT:\n{result.stdout}\nSTDERR:\n{result.stderr}"
    )
    report = json.loads(report_path.read_text(encoding="utf-8"))
    assert result.returncode == 0 and report.get("passed") is True, (
        f"Tier 4 Playwright checks failed: {json.dumps(report, indent=2)}\n"
        f"STDERR:\n{result.stderr}"
    )

    for shot_name in (
        "studio_main.png",
        "studio_plotly_iframe.png",
        "standalone_html.png",
        "mcp_receipt_card.png",
    ):
        shot_path = output_dir / shot_name
        assert shot_path.is_file() and shot_path.stat().st_size > 0, f"Missing screenshot {shot_name}"

    studio_checks = report["checks"]["studio"]
    assert studio_checks["csp_violations"] == []
    assert studio_checks["console_errors"] == []
    assert studio_checks["page_errors"] == []
    assert studio_checks["http_errors"] == []
    assert studio_checks["plotly_iframe"]["studio_plotly_ready"] is True
