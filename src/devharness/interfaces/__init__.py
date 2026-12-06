"""Layer 3: STDIO MCP control plane, unified CLI, and Companion Studio API."""

from devharness.interfaces.cli import build_parser, main
from devharness.interfaces.mcp_diagnostics import (
    PrivacySafeDiagnostic,
    build_diagnostic,
    scrub_sensitive_text,
    to_opaque_workspace_path,
)
from devharness.interfaces.mcp_literature import ALLOWED_LITERATURE_HOSTS, search_public_literature
from devharness.interfaces.mcp_query import MAX_QUERY_LIMIT, query_result_table
from devharness.interfaces.mcp_server import (
    MAX_TOOLS_LIST_BYTES,
    TOOLS,
    DevHarnessMcpController,
    build_mcp_server,
    serve_stdio,
)
from devharness.interfaces.studio_api import (
    StudioRuntime,
    create_studio_app,
    serve_studio,
)

__all__ = [
    "ALLOWED_LITERATURE_HOSTS",
    "DevHarnessMcpController",
    "MAX_QUERY_LIMIT",
    "MAX_TOOLS_LIST_BYTES",
    "PrivacySafeDiagnostic",
    "StudioRuntime",
    "TOOLS",
    "build_diagnostic",
    "build_mcp_server",
    "build_parser",
    "create_studio_app",
    "main",
    "query_result_table",
    "scrub_sensitive_text",
    "search_public_literature",
    "serve_stdio",
    "serve_studio",
    "to_opaque_workspace_path",
]
