"""CLI command, Codex plugin manifest schema validation, and runnable examples tests."""

from __future__ import annotations

import importlib.util
import io
import json
import subprocess
import sys
import tempfile
from pathlib import Path
from unittest.mock import patch

import pytest
from jsonschema import Draft202012Validator  # type: ignore[import-untyped]

from devharness.bio.kernels.registry import list_kernels
from devharness.custody.canonical import canonical_json_str
from devharness.interfaces.cli import build_parser
from devharness.interfaces.cli import main as cli_main
from devharness.runtime.images import EngineProbe

REPO_ROOT = Path(__file__).resolve().parents[1]


def test_cli_init_runtime_probe_verify_and_codex_manifests(
    capsys: pytest.CaptureFixture[str],
) -> None:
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

    # CLI runtime choices exclude unsupported Apptainer while accepting docker/podman
    parser = build_parser()
    for rt_cmd in ("pull", "build", "verify"):
        assert parser.parse_args(["runtime", rt_cmd, "--engine", "docker"]).engine == "docker"
        assert parser.parse_args(["runtime", rt_cmd, "--engine", "podman"]).engine == "podman"
        with pytest.raises(SystemExit) as exc_info:
            parser.parse_args(["runtime", rt_cmd, "--engine", "apptainer"])
        assert exc_info.value.code != 0

    with tempfile.TemporaryDirectory(prefix="dh_cli_") as tmpdir:
        base = Path(tmpdir).resolve()
        ws = base / "ws"
        assert cli_main(["init", "--workspace", str(ws), "--mode", "public_only"]) == 0
        capsys.readouterr()
        assert cli_main(["runtime", "probe"]) == 0
        probe_out = json.loads(capsys.readouterr().out)
        assert {e["engine"] for e in probe_out["engines"]} == {"docker", "podman"}
        assert cli_main(["verify", "manifest"]) == 0
        capsys.readouterr()

        # `devharness kernels` ignores apptainer readiness and checks docker/podman only
        fake_probes = [
            EngineProbe(
                engine="docker", binary_path=None, ready=False, rootless=False, detail="absent"
            ),
            EngineProbe(
                engine="podman", binary_path=None, ready=False, rootless=True, detail="absent"
            ),
            EngineProbe(
                engine="apptainer",
                binary_path="/usr/bin/apptainer",
                ready=True,
                rootless=True,
                detail="apptainer 1.3",
            ),
        ]
        with (
            patch("devharness.interfaces.cli.probe_engines", return_value=fake_probes),
            patch("devharness.interfaces.cli.list_kernels", wraps=list_kernels) as mock_lk,
        ):
            assert cli_main(["kernels"]) == 0
            mock_lk.assert_called_once_with(oci_available=False)
        kernels_out = json.loads(capsys.readouterr().out)
        assert kernels_out["ok"] is True
        assert len(kernels_out["kernels"]) == 11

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


@pytest.mark.parametrize("mode", ["public_only", "private_offline"])
def test_codex_configure_emits_native_studio_command(tmp_path: Path, mode: str) -> None:
    script = REPO_ROOT / "integrations" / "codex" / "devharness" / "scripts" / "configure.py"
    workspace = tmp_path.resolve() / "investigation workspace"
    executable = str(tmp_path.resolve() / "venv with spaces" / "bin" / "devharness")
    proc = subprocess.run(
        [
            sys.executable,
            str(script),
            "--workspace",
            str(workspace),
            "--mode",
            mode,
            "--executable",
            executable,
        ],
        capture_output=True,
        text=True,
        timeout=15,
        check=True,
    )
    config = json.loads(proc.stdout)
    assert config["studio_command"] == [executable, "studio", "--workspace", str(workspace)]
    assert config["workspace_mode"] == mode
    assert config["clinical_release_allowed"] is False
    assert config["mcp_config"]["mcpServers"] == (
        {
            "devharness": {
                "type": "stdio",
                "command": executable,
                "args": ["mcp", "--workspace", str(workspace)],
            }
        }
        if mode == "public_only"
        else {}
    )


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
        assert summary["calibration_status"] == "operator_acknowledged_L1"
        if "bulk-rnaseq" in rel_script:
            assert summary["epistemic_path"] == ["E0", "E1", "E5", "E3", "E6"]
            assert summary["exploratory_seal"] == "L1"
            assert summary["e5_refused_without_sig"] is True
            assert "v2_prospective_authority_retired" in summary["retired_tier_holds"]
            assert summary["critic_verdict"] == "PASS"
            assert summary["sealed_state"] == "E6" and summary["claim_tier"] == "L1"
            assert len(summary["table_rows_preview"]) == 5
            assert "image" in summary["plot_content_types"]
        else:
            assert summary["selected_layer"] == "counts" and summary["donor_count"] == 6
            assert len(summary["top_genes"]) == 5


def test_cli_verify_readonly_missing_and_tampered_exit_nonzero(
    capsys: pytest.CaptureFixture[str],
) -> None:
    """`devharness verify ledger|dag` must be strictly read-only and exit non-zero on gaps."""
    import sqlite3

    with tempfile.TemporaryDirectory(prefix="dh_cli_ro_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        assert cli_main(["init", "--workspace", str(ws), "--mode", "public_only"]) == 0
        capsys.readouterr()

        state = ws / ".devharness-daemon"
        db_path = state / "devharness.sqlite3"
        dag_dir = state / "dag"
        assert not db_path.exists()
        assert not dag_dir.exists()

        # Uninitialized workspace -> exit 1 without creating DB or DAG files
        assert cli_main(["verify", "ledger", "--workspace", str(ws)]) == 1
        err_l = capsys.readouterr().err
        assert err_l.strip()
        assert not db_path.exists()

        assert cli_main(["verify", "dag", "--workspace", str(ws)]) == 1
        err_d = capsys.readouterr().err
        assert err_d.strip()
        assert not dag_dir.exists()

        # Initialize ledger + DAG via daemon --oneshot, then verify read-only mtime/size stability
        cfg_json = canonical_json_str({"mode": "mcp_public", "session_secret": "s" * 32})
        with patch.object(sys, "stdin", io.StringIO(cfg_json)):
            assert (
                cli_main(["daemon", "--workspace", str(ws), "--mode", "mcp_public", "--oneshot"])
                == 0
            )
        capsys.readouterr()
        stat_before = (db_path.stat().st_mtime_ns, db_path.stat().st_size)
        assert cli_main(["verify", "ledger", "--workspace", str(ws)]) == 0
        capsys.readouterr()
        assert (db_path.stat().st_mtime_ns, db_path.stat().st_size) == stat_before

        # Tamper ledger event chain -> verify ledger exits 1
        conn = sqlite3.connect(db_path)
        try:
            with conn:
                conn.execute("DROP TRIGGER events_no_update")
                conn.execute("UPDATE events SET event_sha256 = 'deadbeef' WHERE seq = 1")
        finally:
            conn.close()
        assert cli_main(["verify", "ledger", "--workspace", str(ws)]) == 1
        capsys.readouterr()

        # Tamper DAG root digest -> verify dag exits 1
        (dag_dir / "root.sha256").write_text("0" * 64 + "\n", encoding="utf-8")
        assert cli_main(["verify", "dag", "--workspace", str(ws)]) == 1
        capsys.readouterr()
