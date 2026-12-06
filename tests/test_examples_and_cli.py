"""Milestone 2 CLI, Codex plugin manifest schema validation, and runnable examples tests."""

from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

from jsonschema import Draft202012Validator  # type: ignore[import-untyped]

from devharness.custody.canonical import canonical_json_str
from devharness.interfaces.cli import main as cli_main

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_cli_init_runtime_probe_verify_and_codex_manifests(capsys: object) -> None:
    _ = capsys
    help_proc = subprocess.run(
        [sys.executable, "-m", "devharness.interfaces.cli", "--help"],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert help_proc.returncode == 0
    for cmd_name in ("init", "mcp", "daemon", "approve", "studio", "runtime", "verify"):
        assert cmd_name in help_proc.stdout

    with tempfile.TemporaryDirectory(prefix="dh_cli_") as tmpdir:
        base = Path(tmpdir).resolve()
        ws = base / "ws"
        assert cli_main(["init", "--workspace", str(ws), "--mode", "public_only"]) == 0
        assert cli_main(["runtime", "probe"]) == 0
        assert cli_main(["verify", "manifest"]) == 0

        # Daemon CLI reads startup secret strictly from stdin
        cfg_json = canonical_json_str({"mode": "mcp_public", "session_secret": "s" * 32})
        with patch.object(sys, "stdin", io.StringIO(cfg_json)):
            assert (
                cli_main(["daemon", "--workspace", str(ws), "--mode", "mcp_public", "--oneshot"])
                == 0
            )
        assert cli_main(["verify", "ledger", "--workspace", str(ws)]) == 0
        assert cli_main(["verify", "dag", "--workspace", str(ws)]) == 0

    # Codex plugin manifests validate cleanly against bundled JSON schemas
    schemas_dir = REPO_ROOT / "integrations" / "codex" / "tests" / "schemas"
    plugin_dir = REPO_ROOT / "integrations" / "codex" / "devharness"
    plugin_schema = json.loads((schemas_dir / "plugin.schema.json").read_text(encoding="utf-8"))
    mcp_schema = json.loads((schemas_dir / "mcp.schema.json").read_text(encoding="utf-8"))
    plugin_doc = json.loads((plugin_dir / "plugin.json").read_text(encoding="utf-8"))
    mcp_doc = json.loads((plugin_dir / "mcp.json").read_text(encoding="utf-8"))
    Draft202012Validator(plugin_schema).validate(plugin_doc)
    Draft202012Validator(mcp_schema).validate(mcp_doc)
    assert plugin_doc["version"] == "2.0.0"
    assert mcp_doc["mcpServers"]["devharness"]["command"] == "devharness"

    # Skills parity between skills/ and .agents/skills/
    for skill in (
        "rna-research-core",
        "scrna-snrna-qc-integration",
        "pseudobulk-and-de",
        "composition-and-da",
        "trajectory-and-programs",
        "spatial-and-ccc",
        "method-benchmarking-and-critic",
        "private-data-studio",
    ):
        assert (REPO_ROOT / "skills" / skill / "SKILL.md").exists()
        assert (REPO_ROOT / ".agents" / "skills" / skill / "SKILL.md").exists()


def test_mcp_native_examples_run_end_to_end() -> None:
    for rel_script in (
        "examples/bulk-rnaseq/run_bulk_example.py",
        "examples/single-cell-rnaseq/run_scrna_example.py",
    ):
        path = REPO_ROOT / rel_script
        spec = importlib.util.spec_from_file_location("ex_mod", path)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        summary = mod.run_walkthrough()
        assert summary["clinical_release_allowed"] is False
