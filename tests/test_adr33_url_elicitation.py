"""ADR-33. Passive wire equivalence, opt-in gates and one-time Studio codes."""

import asyncio
import json
import re
import socket
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager, nullcontext
from types import SimpleNamespace as NS
from unittest.mock import Mock
from urllib.parse import urlsplit

import mcp.types as mt
import pytest

from devbench.daemon import handoff
from devbench.mcp import elicitation, server
from tests.test_research_daemon import _admission, _daemon

ORIGIN = "http://127.0.0.1:8765"
PRIVATE = {
    "category": "private_data_local_studio_only",
    "studio_url": ORIGIN + "/",
    "launch_hint": "devbench workbench --offline-only",
}


def test_code_expiry_origin_binding_single_use_and_bounded_storage(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(handoff, "time", NS(monotonic=lambda: now[0]))
    codes = handoff.HandoffCodes()
    code = codes.issue(ORIGIN)
    assert re.fullmatch(r"[a-zA-Z0-9_-]{43}", code)
    assert not codes.consume("http://127.0.0.1:3000", code)
    with ThreadPoolExecutor(max_workers=8) as pool:
        assert sum(pool.map(lambda _: codes.consume(ORIGIN, code), range(32))) == 1
    issued = {codes.issue(ORIGIN) for _ in range(128)}
    assert len(issued) == 128
    with pytest.raises(RuntimeError):
        codes.issue(ORIGIN)
    now[0] = 60
    assert not codes.consume(ORIGIN, issued.pop())
    assert codes.issue(ORIGIN) not in issued


@pytest.mark.parametrize(
    "origin",
    [
        "https://example.com",
        "http://localhost:8765",
        "http://127.0.0.1:8765/?session_id=sensitive",
        "http://127.0.0.1:8765/#sensitive",
        "http://user@127.0.0.1:8765",
        "http://127.0.0.1:65536",
        "http://127.0.0.1:0",
        None,
    ],
)
def test_noncanonical_origin_never_issued(origin):
    with pytest.raises(ValueError):
        handoff.HandoffCodes().issue(origin)


def test_shim_requires_opt_in_terminal_and_interactive_ancestors(monkeypatch):
    monkeypatch.setattr(elicitation.os, "environ", {})
    monkeypatch.setattr(
        elicitation,
        "open",
        lambda *a, **k: nullcontext(NS(isatty=lambda: True)),
        raising=False,
    )
    process = Mock()
    process.parents.return_value = []
    monkeypatch.setattr(elicitation.psutil, "Process", lambda: process)
    assert not elicitation.interactive_shim(False)
    assert elicitation.interactive_shim(True)
    for key in ("CI", "DEVBENCH_DISABLE_URL_ELICITATION", "HEADLESS", "CODEX_EXEC"):
        with monkeypatch.context() as env:
            env.setenv(key, "1")
            assert not elicitation.interactive_shim(True)
    process.parents.return_value = [
        NS(name=lambda: "codex", cmdline=lambda: ["codex", "exec"])
    ]
    assert not elicitation.interactive_shim(True)
    process.parents.return_value = []
    monkeypatch.setattr(elicitation, "open", Mock(side_effect=OSError))
    assert not elicitation.interactive_shim(True)


@pytest.mark.parametrize(
    "mode", ["decline", "cancel", "exception", "cancelled", "timeout", "accept"]
)
def test_offer_does_not_mutate_reply_and_revokes_unused_codes(monkeypatch, mode):
    monkeypatch.setattr(server.os, "environ", {})
    calls = []
    codes = handoff.HandoffCodes()
    reply = server._packet(PRIVATE, error=True)
    before = reply.model_dump_json(by_alias=True)

    async def request(**kwargs):
        calls.append(kwargs)
        if mode == "exception":
            raise RuntimeError("PRIVATE_FAILURE_SENTINEL")
        if mode == "cancelled":
            raise asyncio.CancelledError
        if mode == "timeout":
            await asyncio.sleep(10)
        return NS(action=mode)

    session = NS(
        client_params=NS(capabilities=mt.ClientCapabilities(elicitation={"url": {}})),
        elicit_url=request,
    )
    token = elicitation.INTERACTIVE_SESSION.set(True)
    try:
        asyncio.run(
            server.offer_handoff(
                NS(request_id=2, session=session), reply, lambda: ORIGIN, codes, 0.05
            )
        )
    finally:
        elicitation.INTERACTIVE_SESSION.reset(token)
    assert before == reply.model_dump_json(by_alias=True)
    assert len(calls) == 1
    url = urlsplit(calls[0]["url"])
    assert url.path == "/handoff" and not url.query
    assert codes.consume(ORIGIN, url.fragment) == (mode == "accept")


@pytest.mark.parametrize(
    "interactive,capability,origin,data,disabled",
    [
        (False, {"url": {}}, ORIGIN, PRIVATE, False),
        (True, None, ORIGIN, PRIVATE, False),
        (True, {}, ORIGIN, PRIVATE, False),
        (True, {"form": {}}, ORIGIN, PRIVATE, False),
        (True, {"url": {}}, None, PRIVATE, False),
        (True, {"url": {}}, "http://host:123", PRIVATE, False),
        (True, {"url": {}}, ORIGIN, {"status": "completed"}, False),
        (True, {"url": {}}, ORIGIN, PRIVATE, True),
    ],
)
def test_ineligible_offer_does_not_issue_code(
    monkeypatch, interactive, capability, origin, data, disabled
):
    monkeypatch.setattr(
        server.os,
        "environ",
        {"DEVBENCH_DISABLE_URL_ELICITATION": "1"} if disabled else {},
    )
    session = NS(
        client_params=NS(capabilities=mt.ClientCapabilities(elicitation=capability))
    )
    codes = Mock()
    token = elicitation.INTERACTIVE_SESSION.set(interactive)
    try:
        asyncio.run(
            server.offer_handoff(
                NS(session=session), server._packet(data), lambda: origin, codes, 2
            )
        )
    finally:
        elicitation.INTERACTIVE_SESSION.reset(token)
    codes.issue.assert_not_called()


@pytest.mark.parametrize(
    "alive,offline,waiting,origin",
    [
        (False, True, False, ORIGIN),
        (True, False, False, ORIGIN),
        (True, True, True, ORIGIN),
        (True, True, False, "http://127.0.0.1:8766"),
        (True, True, False, ORIGIN),
    ],
)
def test_live_listener_and_attached_offline_app_required(
    alive, offline, waiting, origin
):
    from devbench.daemon.server import _Daemon

    daemon = NS(
        stop=NS(is_set=lambda: False),
        http_thread=NS(is_alive=lambda: alive),
        app=NS(offline_only=offline, awaiting_input_root=waiting),
        http=NS(socket=NS(getsockname=lambda: ("127.0.0.1", 8765))),
        url=origin,
    )
    expected = (
        ORIGIN if alive and offline and not waiting and origin == ORIGIN else None
    )
    assert _Daemon._live_studio_origin(daemon) == expected


@contextmanager
def _wire(address, interactive):
    with socket.socket(socket.AF_UNIX) as sock:
        sock.settimeout(8)
        sock.connect(address)
        with sock.makefile("rwb", buffering=0) as stream:

            def send(message):
                stream.write(json.dumps(message).encode() + b"\n")

            send({"op": "mcp", "interactive_url_elicitation": interactive})
            assert json.loads(stream.readline())["ok"]
            send(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "initialize",
                    "params": {
                        "protocolVersion": "2025-11-25",
                        "clientInfo": {"name": "synthetic-test", "version": "1"},
                        "capabilities": {"elicitation": {"url": {}}},
                    },
                }
            )
            assert "serverInfo" in json.loads(stream.readline())["result"]
            send({"jsonrpc": "2.0", "method": "notifications/initialized"})
            yield send, stream


@pytest.mark.wal
def test_real_wire_client_modes_share_daemon_without_sharing_interactivity(
    workspace_tmp_path,
):
    with _daemon(workspace_tmp_path) as (_, inputs, metadata):
        path = inputs / "SYNTHETIC_PRIVATE_FILENAME.csv"
        path.write_text("gene,PRIVATE_COLUMN\nPRIVATE_VALUE,1\n")
        entry = _admission(path, "private")["input"]
        del entry["investigation_role"]
        probe = {
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {
                "name": "inspect_inputs",
                "arguments": {"inputs": [entry]},
                "_meta": {"interactive_url_elicitation": True},
            },
        }
        address = metadata["socket_path"]
        with _wire(address, True) as (active, a), _wire(address, False) as (passive, p):
            active(probe)
            prompt = json.loads(a.readline())
            assert prompt["method"] == "elicitation/create"
            params = prompt["params"]
            assert params["mode"] == "url"
            url = urlsplit(params["url"])
            assert f"{url.scheme}://{url.netloc}/" == metadata["http_url"]
            assert url.path == "/handoff" and not url.query
            assert re.fullmatch(r"[A-Za-z0-9_-]{43}", url.fragment)
            assert "PRIVATE" not in json.dumps(prompt)
            passive(probe)
            baseline = json.loads(p.readline())
            assert (
                baseline["result"]["structuredContent"]["category"]
                == PRIVATE["category"]
            )
            active(
                {"jsonrpc": "2.0", "id": prompt["id"], "result": {"action": "accept"}}
            )
            assert json.loads(a.readline()) == baseline
