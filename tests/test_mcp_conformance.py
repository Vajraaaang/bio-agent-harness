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
from devharness.interfaces.mcp_literature import (
    MAX_LITERATURE_BYTES,
    _default_http_get,
    _parse_literature_results,
)
from devharness.interfaces.mcp_server import (
    MAX_TOOLS_LIST_BYTES,
    TOOLS,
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
            for kernel in ("bulk_de", "scrna_pseudobulk_dreamlet"):
                assert by_id[kernel]["calibration_status"] == "uncalibrated_L1"
            assert all(k["calibration_status"] != "calibrated_L2" for k in cat["kernels"])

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


def test_mcp_branch_fork_retire_validation_and_literature_hardening() -> None:
    """Verify G2 fork_branch/retire_branch_with_invalidation, _workspace block, and lit guards."""
    from typing import Any
    from unittest.mock import patch

    wire = canonical_json_bytes([t.model_dump(mode="json", exclude_none=True) for t in TOOLS])
    assert len(TOOLS) == 18
    assert len(wire) <= MAX_TOOLS_LIST_BYTES

    # Null/non-dict/non-list fields in literature results must not crash
    assert _parse_literature_results("europepmc", {"resultList": None}, 5) == []
    assert _parse_literature_results("europepmc", {"resultList": {"result": None}}, 5) == []
    assert _parse_literature_results("openalex", {"results": None}, 5) == []

    # Streaming HTTP check rejects oversized chunked responses before buffering unbounded bytes
    class _StreamResp:
        status_code = 200

        def __enter__(self) -> _StreamResp:
            return self

        def __exit__(self, *_args: object) -> None:
            return None

        def iter_bytes(self) -> list[bytes]:
            return [b"x" * (MAX_LITERATURE_BYTES // 2 + 10), b"y" * (MAX_LITERATURE_BYTES // 2)]

    with (
        patch("httpx.Client.stream", return_value=_StreamResp()),
        pytest.raises(RuntimeError, match="bounded"),
    ):
        _default_http_get("https://www.ebi.ac.uk/europepmc/webservices/rest/search?query=TP53", 5.0)

    with tempfile.TemporaryDirectory(prefix="dh_mcp_g2_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        init_workspace_policy(ws, "public_only")
        (ws / "counts.csv").write_text("feature_id,S1,S2\nG1,10,20\nG2,30,40\n", encoding="utf-8")
        ctrl = DevHarnessMcpController(ws)
        try:
            # Reserved _workspace rejected across session-scoped tools
            for tool_name, tool_args in (
                ("session_open", {"session_id": "_workspace", "title": "bad"}),
                ("session_state", {"session_id": "_workspace"}),
                ("intake_inspect", {"session_id": "_workspace", "path": "counts.csv"}),
                ("query_table", {"session_id": "_workspace", "table_id": "x"}),
            ):
                res_ws = json.loads(ctrl.call_tool(tool_name, tool_args)[0].text)  # type: ignore[union-attr]
                assert res_ws["ok"] is False
                assert len(res_ws["execution_receipt_sha256"]) == 64

            ctrl.call_tool("session_open", {"session_id": "s1", "title": "MCP G2"})
            intake = json.loads(
                ctrl.call_tool(
                    "intake_inspect",
                    {"session_id": "s1", "artifact_id": "in_c", "path": "counts.csv"},
                )[0].text  # type: ignore[union-attr]
            )
            assert intake["ok"] is True

            # aim_propose rejects bad aim_id and nonexistent parent_artifact_ids atomically
            bad_aim = json.loads(
                ctrl.call_tool(
                    "aim_propose",
                    {
                        "session_id": "s1",
                        "aim_id": "../bad_aim",
                        "kind": "de",
                        "question": "Q",
                        "estimand": "log2FC",
                        "claim_type": "differential_expression",
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert bad_aim["ok"] is False

            missing_parent_aim = json.loads(
                ctrl.call_tool(
                    "aim_propose",
                    {
                        "session_id": "s1",
                        "aim_id": "aim_orphan",
                        "kind": "de",
                        "question": "Q",
                        "estimand": "log2FC",
                        "claim_type": "differential_expression",
                        "parent_artifact_ids": ["art_missing"],
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert missing_parent_aim["ok"] is False
            state_chk = json.loads(
                ctrl.call_tool("session_state", {"session_id": "s1"})[0].text  # type: ignore[union-attr]
            )
            assert [a["aim_id"] for a in state_chk["aims"]] == []

            # Run a Tier 1 matrix_audit to get a real checkpoint run + DAG node
            r1 = json.loads(
                ctrl.call_tool(
                    "kernel_run",
                    {
                        "session_id": "s1",
                        "kernel_id": "matrix_audit",
                        "purpose": "exploratory",
                        "parameters": {"expression": "in_c"},
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert r1["ok"] is True
            # Scrubbing applied to tasks as well
            assert isinstance(r1["tasks"], list)

            # branch_manage(action="create") rejects bogus from_run_id and from_artifact_ids
            bad_br_run = json.loads(
                ctrl.call_tool(
                    "branch_manage",
                    {
                        "session_id": "s1",
                        "action": "create",
                        "branch_id": "s1:bad1",
                        "from_run_id": "run-DOES-NOT-EXIST",
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert bad_br_run["ok"] is False

            bad_br_art = json.loads(
                ctrl.call_tool(
                    "branch_manage",
                    {
                        "session_id": "s1",
                        "action": "create",
                        "branch_id": "s1:bad2",
                        "from_artifact_ids": ["art-DOES-NOT-EXIST"],
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert bad_br_art["ok"] is False

            # Valid create returns flat keys + fork_from_dag_node + artifact_ids + dag_node_sha256
            good_br = json.loads(
                ctrl.call_tool(
                    "branch_manage",
                    {
                        "session_id": "s1",
                        "action": "create",
                        "branch_id": "s1:fork1",
                        "from_run_id": r1["run_id"],
                        "from_artifact_ids": ["in_c"],
                        "reason": "Explore alternative threshold",
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert good_br["ok"] is True
            assert good_br["branch_id"] == "s1:fork1"
            assert good_br["fork_from_dag_node"]
            assert good_br["from_artifact_ids"] == ["in_c"]
            assert len(good_br["dag_node_sha256"]) == 64

            # Propose and advance an aim on s1:fork1, then retire via branch_manage(action="retire")
            assert json.loads(
                ctrl.call_tool(
                    "aim_propose",
                    {
                        "session_id": "s1",
                        "branch_id": "s1:fork1",
                        "aim_id": "aim_f",
                        "kind": "de",
                        "question": "Q",
                        "estimand": "log2FC",
                        "claim_type": "differential_expression",
                        "parent_artifact_ids": ["in_c"],
                    },
                )[0].text  # type: ignore[union-attr]
            )["ok"]
            assert json.loads(
                ctrl.call_tool(
                    "aim_transition",
                    {"session_id": "s1", "aim_id": "aim_f", "target_state": "E1"},
                )[0].text  # type: ignore[union-attr]
            )["ok"]
            assert json.loads(
                ctrl.call_tool(
                    "aim_transition",
                    {"session_id": "s1", "aim_id": "aim_f", "target_state": "E2"},
                )[0].text  # type: ignore[union-attr]
            )["ok"]

            retire_res = json.loads(
                ctrl.call_tool(
                    "branch_manage",
                    {
                        "session_id": "s1",
                        "action": "retire",
                        "branch_id": "s1:fork1",
                        "reason": "Abandoned fork",
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert retire_res["ok"] is True
            assert any(item["id"] == "aim_f" for item in retire_res["invalidation_impact"])

            # Verify exploratory_run scrubs tasks & aim_f reverted to E1
            exp_res: dict[str, Any] = json.loads(
                ctrl.call_tool(
                    "exploratory_run",
                    {
                        "session_id": "s1",
                        "language": "python",
                        "inline_code": "print('ok')",
                    },
                )[0].text  # type: ignore[union-attr]
            )
            assert "tasks" in exp_res
            st_after = json.loads(
                ctrl.call_tool("session_state", {"session_id": "s1"})[0].text  # type: ignore[union-attr]
            )
            aim_f = next(a for a in st_after["aims"] if a["aim_id"] == "aim_f")
            assert aim_f["epistemic_state"] == "E1"
            assert aim_f["disposition"] == "invalidated"
        finally:
            ctrl.supervisor.shutdown(wait=True)
