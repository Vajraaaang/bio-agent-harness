"""Milestone 2 MCP conformance tests: 14 tools <=25 KiB, typed ports, receipts, images."""

from __future__ import annotations

import base64
import io
import json
import tempfile
from pathlib import Path

import pandas as pd
import pytest
from PIL import Image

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
            assert 12 <= len(tools) <= 15
            raw = canonical_json_bytes([t.model_dump(mode="json") for t in tools])
            assert len(raw) <= MAX_TOOLS_LIST_BYTES

            cat = json.loads(ctrl.call_tool("kernel_catalog", {})[0].text)  # type: ignore[union-attr]
            assert cat["ok"] is True
            assert cat["clinical_release_allowed"] is False
            assert len(cat["execution_receipt_sha256"]) == 64
            by_id = {k["kernel_id"]: k for k in cat["kernels"]}
            assert "bulk_de" in by_id
            assert len(by_id["bulk_de"]["input_ports"]) >= 2
            assert "de_table" in by_id["bulk_de"]["output_ports"]
            assert by_id["bulk_de"]["calibration_status"] == "calibrated_L2"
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
            with Image.open(io.BytesIO(raw_png)) as im:
                assert im.size[0] >= 640
        finally:
            ctrl.supervisor.shutdown(wait=True)
