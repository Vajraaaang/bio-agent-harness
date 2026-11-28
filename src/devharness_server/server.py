"""Official MCP SDK stdio entry point; importing never starts an event loop."""

import argparse
import asyncio
import json
from pathlib import Path

from mcp.server import Server
from mcp.server.stdio import stdio_server
from mcp.types import TextContent, Tool

from devharness_server.dispatcher import ToolDispatcher


def create_server(
    *, enrichment_source=None, foreground_q_max=0.05, enrichment_component=None
):
    dispatcher = ToolDispatcher(
        allowed_root=Path.cwd().resolve(),
        enrichment_source=enrichment_source,
        foreground_q_max=foreground_q_max,
        enrichment_component=enrichment_component,
    )
    server = Server("devharness")

    @server.list_tools()
    async def list_tools() -> list[Tool]:
        return [
            Tool(
                **schema, outputSchema={"type": "object", "additionalProperties": True}
            )
            for schema in dispatcher.get_schemas()
        ]

    # The dispatcher validates raw JSON and records its own failures. SDK argument
    # preprocessing must not coerce values or discard unknown parameters first.
    @server.call_tool(validate_input=False)
    async def call_tool(name: str, arguments: dict):
        encoded = dispatcher.execute(name, arguments)
        # A tuple retains the SDK's output-schema validation for structured data.
        return [TextContent(type="text", text=encoded)], json.loads(encoded)

    return server


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--de-workspace", type=Path)
    parser.add_argument("--de-session")
    parser.add_argument("--de-run")
    parser.add_argument("--foreground-q-max", type=float, default=0.05)
    parser.add_argument(
        "--de-component", help="Cell type for a staged pseudobulk DE family"
    )
    args = parser.parse_args()
    bound = [args.de_workspace, args.de_session, args.de_run]
    if any(bound) and not all(bound):
        parser.error("A retained DE source requires workspace, session and run")
    source = None
    if all(bound):
        from ._runtime_scope import require_coordinator_runtime
        from .enrichment_custody import CanonicalDE

        require_coordinator_runtime()
        source = CanonicalDE(
            args.de_workspace.resolve(strict=True), args.de_session, args.de_run
        )

    async def serve():
        server = create_server(
            enrichment_source=source,
            foreground_q_max=args.foreground_q_max,
            enrichment_component=args.de_component,
        )
        async with stdio_server() as (reader, writer):
            await server.run(reader, writer, server.create_initialization_options())

    asyncio.run(serve())


if __name__ == "__main__":
    main()
