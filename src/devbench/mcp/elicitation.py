"""Optional Studio navigation, isolated from scientific results and run state."""

from __future__ import annotations

import os
from contextvars import ContextVar
from pathlib import Path

import psutil

# Context is inherited by request tasks from their individual Unix connection.
# HTTP clients and shims predating ADR-33 have no affirmative interactive signal.
INTERACTIVE_SESSION = ContextVar("interactive_url_elicitation", default=False)


def disabled_environment(environ) -> bool:
    return environ.get("DEVBENCH_DISABLE_URL_ELICITATION") == "1" or any(
        environ.get(key) not in (None, "", "0", "false", "False")
        for key in (
            "CI",
            "GITHUB_ACTIONS",
            "GITLAB_CI",
            "BUILDKITE",
            "JENKINS_URL",
            "TF_BUILD",
            "HEADLESS",
            "DEVBENCH_HEADLESS",
            "CODEX_EXEC",
            "CODEX_NON_INTERACTIVE",
            "SSH_CONNECTION",
            "SSH_TTY",
        )
    )


def interactive_shim(requested: bool) -> bool:
    if not requested or disabled_environment(os.environ):
        return False
    try:
        # MCP stdio is piped, so check for an actual controlling terminal.
        with open("/dev/tty", "rb", buffering=0) as tty:
            if not tty.isatty():
                return False
        for parent in psutil.Process().parents():
            name = Path(parent.name()).name.lower()
            if name in {"codex", "codex-cli", "node", "claude", "claude-code"}:
                argv = parent.cmdline()
                if not argv:
                    return False
                if name == "node" and not any(
                    Path(arg).stem in {"codex", "claude"} for arg in argv[1:3]
                ):
                    continue
                if any(
                    arg
                    in {
                        "exec",
                        "e",
                        "exec-server",
                        "--non-interactive",
                        "-p",
                        "--print",
                    }
                    for arg in argv[1:]
                ):
                    return False
    except (OSError, psutil.Error):
        return False
    return True


def handoff_result(data) -> bool:
    return (
        data.get("category") in {"private_data_local_studio_only", "awaiting_review"}
        or data.get("status") in {"awaiting_review", "local_studio_only"}
        or (data.get("redacted") is True and "studio_url" in data)
    )
