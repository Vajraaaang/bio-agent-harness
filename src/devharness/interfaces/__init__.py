"""Layer 3: STDIO MCP control plane, unified CLI, and Companion Studio API."""

from __future__ import annotations

from importlib import import_module
from typing import Any

_EXPORTS: dict[str, tuple[str, str]] = {
    "ALLOWED_LITERATURE_HOSTS": (
        "devharness.interfaces.mcp_literature",
        "ALLOWED_LITERATURE_HOSTS",
    ),
    "DevHarnessMcpController": ("devharness.interfaces.mcp_server", "DevHarnessMcpController"),
    "MAX_QUERY_LIMIT": ("devharness.interfaces.mcp_query", "MAX_QUERY_LIMIT"),
    "MAX_TOOLS_LIST_BYTES": ("devharness.interfaces.mcp_server", "MAX_TOOLS_LIST_BYTES"),
    "PrivacySafeDiagnostic": ("devharness.interfaces.mcp_diagnostics", "PrivacySafeDiagnostic"),
    "StudioRuntime": ("devharness.interfaces.studio_api", "StudioRuntime"),
    "TOOLS": ("devharness.interfaces.mcp_server", "TOOLS"),
    "build_diagnostic": ("devharness.interfaces.mcp_diagnostics", "build_diagnostic"),
    "build_mcp_server": ("devharness.interfaces.mcp_server", "build_mcp_server"),
    "build_parser": ("devharness.interfaces.cli", "build_parser"),
    "create_studio_app": ("devharness.interfaces.studio_api", "create_studio_app"),
    "main": ("devharness.interfaces.cli", "main"),
    "query_result_table": ("devharness.interfaces.mcp_query", "query_result_table"),
    "scrub_sensitive_text": ("devharness.interfaces.mcp_diagnostics", "scrub_sensitive_text"),
    "search_public_literature": (
        "devharness.interfaces.mcp_literature",
        "search_public_literature",
    ),
    "serve_stdio": ("devharness.interfaces.mcp_server", "serve_stdio"),
    "serve_studio": ("devharness.interfaces.studio_api", "serve_studio"),
    "to_opaque_workspace_path": (
        "devharness.interfaces.mcp_diagnostics",
        "to_opaque_workspace_path",
    ),
}

__all__ = sorted(_EXPORTS)


def __getattr__(name: str) -> Any:
    target = _EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    module_name, attr_name = target
    value = getattr(import_module(module_name), attr_name)
    globals()[name] = value
    return value
