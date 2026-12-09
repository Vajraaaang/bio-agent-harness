"""STDIO MCP conformance tests: 18 tools <=25 KiB, typed ports, receipts, and image checks."""

from __future__ import annotations

import base64
import json
import struct
import tempfile
from pathlib import Path

import pandas as pd
import pytest

from devharness.custody.canonical import canonical_json_bytes
from devharness.custody.policy import init_workspace_policy
from devharness.interfaces.mcp_server import (
    MAX_TOOLS_LIST_BYTES,
    DevHarnessMcpController,
    build_mcp_server,
)


def test_mcp_tools_list_count_size_and_typed_ports() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_mcp_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        server, ctrl = build_mcp_server(ws)
        try:
            assert server.name == "devharness"
            tools = ctrl.list_tools()
            assert len(tools) == 18
            raw = canonical_json_bytes([t.model_dump(mode="json") for t in tools])
            assert len(raw) <= MAX_TOOLS_LIST_BYTES
            for tool in tools:
                assert tool.outputSchema is not None
                assert tool.annotations is not None

            cat = json.loads(ctrl.call_tool("kernel_catalog", {})[0].text)  # type: ignore[union-attr]
            assert cat["ok"] is True
            assert cat["clinical_release_allowed"] is False
            assert len(cat["execution_receipt_sha256"]) == 64
            by_id = {k["kernel_id"]: k for k in cat["kernels"]}
            assert "bulk_de" in by_id
            assert len(by_id["bulk_de"]["input_ports"]) >= 2
            assert "de_table" in by_id["bulk_de"]["output_ports"]
            assert by_id["bulk_de"]["calibration_status"] == "calibrated_L2"

            ws_stat = json.loads(ctrl.call_tool("workspace_status", {})[0].text)  # type: ignore[union-attr]
            assert ws_stat["ok"] is True
            assert {e["engine"] for e in ws_stat["oci_engines"]} == {"docker", "podman"}
        finally:
            ctrl.supervisor.shutdown(wait=True)


def test_mcp_always_present_receipts_and_private_offline_refusal() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_mcp2_") as tmpdir:
        base = Path(tmpdir).resolve()
        ws_priv = base / "priv"
        init_workspace_policy(ws_priv, "private_offline")
        with pytest.raises(PermissionError, match="private_offline"):
            DevHarnessMcpController(ws_priv)

        ws_pub = base / "pub"
        init_workspace_policy(ws_pub, "public_only")
        ctrl = DevHarnessMcpController(ws_pub)
        try:
            # Unknown tool & exploratory script_path traversal STILL emit execution_receipt_sha256
            err1 = json.loads(ctrl.call_tool("no_such_tool", {})[0].text)  # type: ignore[union-attr]
            assert err1["ok"] is False
            assert err1["clinical_release_allowed"] is False
            assert len(err1["execution_receipt_sha256"]) == 64

            err2 = json.loads(
                ctrl.call_tool(
                    "exploratory_run",
                    {
                        "session_id": "s1",
                        "language": "python",
                        "inline_code": "print(1)",
                        "script_path": "/etc/passwd",
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert err2["ok"] is False
            assert len(err2["execution_receipt_sha256"]) == 64
        finally:
            ctrl.supervisor.shutdown(wait=True)


def test_mcp_plot_render_non_duplicated_image_and_query_pagination() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_mcp3_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        (ws / "data").mkdir(parents=True)
        rows = [
            {"feature_id": f"G{i:03d}", "effect": float(i - 50) * 0.1, "q_value": (i + 1) / 200.0}
            for i in range(120)
        ]
        pd.DataFrame(rows).to_parquet(ws / "data" / "results.parquet", index=False)

        ctrl = DevHarnessMcpController(ws)
        try:
            ctrl.call_tool("session_open", {"session_id": "s1", "title": "PlotTest"})
            intake = json.loads(
                ctrl.call_tool(
                    "intake_inspect",
                    {"session_id": "s1", "artifact_id": "res_tbl", "path": "data/results.parquet"},
                )[0].text  # type: ignore[union-attr]
            )
            assert intake["path"] == "data/results.parquet"

            # Pagination cap & filter
            page = json.loads(
                ctrl.call_tool(
                    "query_table",
                    {
                        "table_id": "res_tbl",
                        "max_q": 0.05,
                        "order_by": "q_value",
                        "limit": 999,
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert page["limit"] == 100
            assert page["returned_rows"] <= 10
            assert all(r["q_value"] <= 0.05 for r in page["rows"])

            # plot_render emits TextContent (no embedded base64) + ImageContent (>= 640px wide)
            blocks = ctrl.call_tool(
                "plot_render",
                {
                    "session_id": "s1",
                    "chart_type": "volcano",
                    "title": "Conformant Volcano",
                    "table_id": "res_tbl",
                },
            )
            assert len(blocks) == 2
            text_block, img_block = blocks[0], blocks[1]
            assert text_block.type == "text"
            assert img_block.type == "image" and img_block.mimeType == "image/png"
            assert img_block.data[:40] not in text_block.text
            meta = json.loads(text_block.text)
            assert meta["ok"] is True and meta["clinical_release_allowed"] is False
            raw_png = base64.b64decode(img_block.data)
            assert raw_png[:8] == b"\x89PNG\r\n\x1a\n"
            png_width, _png_height = struct.unpack(">II", raw_png[16:24])
            assert png_width >= 640

            # Path traversal and SHA-256 tamper rejection on _resolve_table / query_table
            trav = json.loads(
                ctrl.call_tool("query_table", {"table_id": "../secret"})[0].text  # type: ignore[union-attr]
            )
            assert trav["ok"] is False

            # Tamper artifact bytes on disk -> SHA-256 mismatch refused
            (ws / "data" / "results.parquet").write_bytes(b"corrupted")
            tamp = json.loads(
                ctrl.call_tool("query_table", {"table_id": "res_tbl"})[0].text  # type: ignore[union-attr]
            )
            assert tamp["ok"] is False

            # Caller-supplied header override on plot_render and calibration_status on critic_review
            bad_plt = json.loads(
                ctrl.call_tool(
                    "plot_render",
                    {
                        "session_id": "s1",
                        "chart_type": "volcano",
                        "title": "Spoof",
                        "table_id": "res_tbl",
                        "evidence_level": "L3",
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert bad_plt["ok"] is False

            bad_rev = json.loads(
                ctrl.call_tool(
                    "critic_review",
                    {
                        "session_id": "s1",
                        "aim_id": "a1",
                        "run_id": "r1",
                        "claim_type": "differential_expression",
                        "requested_tier": "L2",
                        "calibration_status": "calibrated_L2",
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert bad_rev["ok"] is False

            state = json.loads(
                ctrl.call_tool("session_state", {"session_id": "s1"})[0].text  # type: ignore[union-attr]
            )
            assert state["ok"] is True and state["session"]["session_id"] == "s1"
        finally:
            ctrl.supervisor.shutdown(wait=True)
