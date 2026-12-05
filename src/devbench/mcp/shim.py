"""The public STDIO entry point attaches to the workspace-scoped daemon."""

from __future__ import annotations

import argparse
import asyncio
import re
import select
import socket
import sys
from pathlib import Path

import anyio
from mcp import types
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from mcp.server.transport_security import TransportSecuritySettings
from mcp.shared.message import SessionMessage

from devbench.daemon.ipc import MAX_FRAME, stdio_shim
from devbench.mcp import LITERATURE_PROVIDERS

from .elicitation import interactive_shim

# The base plan and at most sixteen graph steps may each carry a 512 KiB
# script. JSON escaping can expand a byte to six ASCII characters.
MCP_INPUT_BYTES = 17 * 512 * 1024 * 6 + MAX_FRAME


async def serve_socket(server, reader, writer, frame_bytes):
    """The socket carries the same UTF-8 JSON-RPC lines as the SDK stdio transport."""
    send_in, read_in = anyio.create_memory_object_stream(0)
    send_out, read_out = anyio.create_memory_object_stream(0)

    async def read_messages():
        async with send_in:
            while line := await reader.readline():
                if not line.endswith(b"\n") or len(line) > MCP_INPUT_BYTES:
                    raise ValueError("Invalid MCP frame")
                try:
                    message = types.JSONRPCMessage.model_validate_json(line)
                except ValueError:
                    writer.write(
                        b'{"jsonrpc":"2.0","id":null,"error":'
                        b'{"code":-32700,"message":"Invalid message"}}\n'
                    )
                    await writer.drain()
                    continue
                await send_in.send(SessionMessage(message))

    async def write_messages():
        async with read_out:
            async for item in read_out:
                encoded = item.message.model_dump_json(by_alias=True, exclude_none=True)
                data = encoded.encode()
                if len(data) + 1 > frame_bytes:
                    raise ValueError("MCP response too large")
                writer.write(data + b"\n")
                await writer.drain()

    async with anyio.create_task_group() as group:
        group.start_soon(read_messages)
        group.start_soon(write_messages)
        async with read_in, send_out:
            await server.run(read_in, send_out, server.create_initialization_options())
        group.cancel_scope.cancel()


def _http_body(handler):
    headers = handler.headers
    lengths = headers.get_all("Content-Length", [])
    if headers.get_all("Transfer-Encoding") or len(lengths) > 1:
        raise ValueError("Invalid MCP body framing")
    raw = lengths[0] if lengths else "0"
    if not re.fullmatch(r"[0-9]{1,9}", raw) or int(raw) > MCP_INPUT_BYTES:
        raise ValueError("MCP body too large")
    length = int(raw)
    if length and handler.command != "POST":
        raise ValueError("Unexpected MCP request body")
    handler.connection.settimeout(10)
    body = handler.rfile.read(length)
    if len(body) != length:
        raise ValueError("Incomplete MCP request body")
    return body


def _send_http(handler, message):
    if message["type"] == "http.response.start":
        handler.send_response(message["status"])
        for name, value in message["headers"]:
            if name.lower() not in {b"connection", b"transfer-encoding"}:
                handler.send_header(name.decode("ascii"), value.decode("latin-1"))
        handler.send_header("Connection", "close")
        handler.send_header("X-Content-Type-Options", "nosniff")
        handler.send_header("Referrer-Policy", "no-referrer")
        handler.end_headers()
        handler._headers_prepared = True
        handler.close_connection = True
    elif content := message.get("body"):
        handler.wfile.write(content)
        handler.wfile.flush()


def _send_transport_error(handler, status):
    # SDK validation errors can echo an entire invalid request (including its
    # values) in their body. Preserve the HTTP status without disclosing inputs.
    body = (
        b'{"jsonrpc":"2.0","id":null,"error":'
        b'{"code":-32600,"message":"MCP request rejected"}}'
    )
    _send_http(
        handler,
        {
            "type": "http.response.start",
            "status": status,
            "headers": [
                (b"content-type", b"application/json"),
                (b"content-length", str(len(body)).encode()),
                (b"cache-control", b"no-store"),
            ],
        },
    )
    _send_http(handler, {"type": "http.response.body", "body": body})


async def _http_request(manager, handler, body, closing):
    # The public HTTP handler has already verified the bearer, Host and Origin.
    endpoint = handler.server.server_address
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": handler.request_version.removeprefix("HTTP/"),
        "method": handler.command,
        "scheme": "http",
        "path": "/mcp",
        "raw_path": b"/mcp",
        "query_string": b"",
        "root_path": "",
        "headers": [
            (k.lower().encode("ascii"), v.encode("latin-1"))
            for k, v in handler.headers.items()
            if k.lower() not in {"authorization", "cookie"}
        ],
        "server": endpoint,
        "client": handler.client_address,
    }
    first = True

    async def receive():
        nonlocal first
        if first:
            first = False
            return {"type": "http.request", "body": body, "more_body": False}
        while not closing.is_set():
            await asyncio.sleep(0.2)
            try:
                readable, _, _ = select.select([handler.connection], [], [], 0)
                if readable and not handler.connection.recv(1, socket.MSG_PEEK):
                    break
            except (OSError, ValueError):
                break
        return {"type": "http.disconnect"}

    rejected = False

    async def send(message):
        nonlocal rejected
        if message["type"] == "http.response.start" and message["status"] >= 400:
            rejected = True
            await asyncio.to_thread(_send_transport_error, handler, message["status"])
        elif not rejected:
            await asyncio.to_thread(_send_http, handler, message)

    await manager.handle_request(scope, receive, send)


class StreamableTransport:
    """Run the SDK session manager on the daemon loop for all HTTP connections."""

    def __init__(self, http_url):
        self.loop = asyncio.get_running_loop()
        self.origin = http_url.rstrip("/")
        self.manager = None
        self.ready = asyncio.Event()
        self.done = asyncio.Event()
        self.task = None

    async def start(self, server):
        self.manager = StreamableHTTPSessionManager(
            server,
            json_response=True,
            security_settings=TransportSecuritySettings(
                allowed_hosts=[self.origin.removeprefix("http://")],
                allowed_origins=[self.origin],
            ),
            max_request_body_size=MCP_INPUT_BYTES,
        )

        async def lifespan():
            async with self.manager.run():
                self.ready.set()
                await self.done.wait()

        # An input root may be attached by an IPC client later. The manager's
        # AnyIO task group must enter and exit in one persistent asyncio task.
        self.task = asyncio.create_task(lifespan())
        ready = asyncio.create_task(self.ready.wait())
        try:
            await asyncio.wait({self.task, ready}, return_when=asyncio.FIRST_COMPLETED)
            if self.task.done():
                await self.task
        finally:
            ready.cancel()

    def handle(self, handler):
        if not self.ready.is_set() or self.done.is_set():
            raise RuntimeError("MCP input root unavailable")
        body = _http_body(handler)
        request = _http_request(self.manager, handler, body, self.done)
        asyncio.run_coroutine_threadsafe(request, self.loop).result()

    async def close(self):
        self.done.set()
        if self.task is not None:
            await self.task


def main(argv=None):
    parser = argparse.ArgumentParser(prog="devbench mcp", description=__doc__)
    parser.add_argument("--workspace", type=Path, required=True)
    parser.add_argument("--input-root", type=Path, required=True)
    browser = parser.add_mutually_exclusive_group()
    browser.add_argument(
        "--no-auto-browser",
        action="store_true",
        help="Keep Studio links passive (default)",
    )
    browser.add_argument(
        "--interactive-url-elicitation",
        action="store_true",
        help="Offer offline Studio links in an interactive local terminal",
    )
    parser.add_argument("--mounted-image-id")
    parser.add_argument("--allow-external-input-files", action="store_true")
    parser.add_argument(
        "--auto-approve-tier2-public",
        action="store_true",
        help="Require the operator's public Tier 2 policy when starting or attaching.",
    )
    parser.add_argument(
        "--literature-provider",
        choices=LITERATURE_PROVIDERS,
        help="Allow public literature queries through this fixed host broker.",
    )
    args = parser.parse_args(argv)
    try:
        return stdio_shim(
            args.workspace,
            args.input_root,
            interactive_url_elicitation=interactive_shim(
                args.interactive_url_elicitation
            ),
            mounted_image_id=args.mounted_image_id,
            allow_external_input_files=args.allow_external_input_files,
            **(
                {"auto_approve_tier2_public": True}
                if args.auto_approve_tier2_public
                else {}
            ),
            **(
                {"literature_provider": args.literature_provider}
                if args.literature_provider
                else {}
            ),
        )
    except (OSError, ValueError, RuntimeError):
        print("devbench mcp: workspace daemon connection failed", file=sys.stderr)
        return 1
