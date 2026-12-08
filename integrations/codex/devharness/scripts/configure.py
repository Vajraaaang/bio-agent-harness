"""Configure a local V2 DevHarness Codex plugin workspace with strict public/private gates."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from devharness.custody.canonical import canonical_json_str
from devharness.custody.policy import WorkspaceMode, init_workspace_policy, load_workspace_policy


def configure_codex_workspace(
    workspace: Path,
    *,
    mode: WorkspaceMode = "public_only",
    devharness_executable: str = "devharness",
) -> dict[str, Any]:
    """Initialize workspace policy and emit Codex MCP and Studio launch configuration."""
    ws = Path(workspace).resolve()
    ws.mkdir(mode=0o700, parents=True, exist_ok=True)
    policy_file = ws / ".devharness-policy.json"
    if policy_file.exists():
        policy = load_workspace_policy(ws)
        if policy.workspace_mode != mode:
            raise PermissionError(
                f"Existing workspace policy is {policy.workspace_mode!r}, "
                f"cannot reconfigure to {mode!r}"
            )
    else:
        policy = init_workspace_policy(ws, mode)
    mcp_cfg: dict[str, Any] = {
        "$schema": "https://agent-plugins.org/schemas/1.0.0/mcp.schema.json",
        "mcpServers": (
            {
                "devharness": {
                    "type": "stdio",
                    "command": devharness_executable,
                    "args": ["mcp", "--workspace", str(ws)],
                }
            }
            if mode == "public_only"
            else {}
        ),
    }
    return {
        "workspace_mode": policy.workspace_mode,
        "clinical_release_allowed": False,
        "mcp_config": mcp_cfg,
        "studio_command": [devharness_executable, "studio", "--workspace", str(ws)],
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Configure DevHarness V2 Codex plugin workspace")
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--mode", default="public_only", choices=["public_only", "private_offline"])
    parser.add_argument("--executable", default="devharness")
    ns = parser.parse_args(argv)
    out = configure_codex_workspace(
        Path(ns.workspace),
        mode=ns.mode,
        devharness_executable=ns.executable,
    )
    sys.stdout.write(canonical_json_str(json.loads(json.dumps(out))) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
