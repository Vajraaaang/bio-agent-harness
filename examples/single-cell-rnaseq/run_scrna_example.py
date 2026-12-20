"""Runnable DevHarness V2 single-cell pseudobulk RNA-seq example strictly via STDIO MCP."""

from __future__ import annotations

import asyncio
import json
import sys
import tempfile
from pathlib import Path
from typing import Any

import anndata as ad
import mcp.types as mcp_types
import numpy as np
import pandas as pd
import scipy.sparse as sp
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

import devharness
from devharness.custody.policy import init_workspace_policy


def _text_json(res: mcp_types.CallToolResult) -> dict[str, Any]:
    for block in res.content:
        if isinstance(block, mcp_types.TextContent):
            return dict(json.loads(block.text))
    raise AssertionError("Expected TextContent in MCP tool response")


async def _run_stdio_walkthrough() -> dict[str, Any]:
    rng = np.random.default_rng(77)
    n_cells, n_genes = 180, 40
    raw = rng.poisson(3.0, size=(n_cells, n_genes)).astype(np.int64)
    donors = [f"D{i % 6}" for i in range(n_cells)]
    arms = ["ctrl" if (i % 6) < 3 else "stim" for i in range(n_cells)]
    for i, arm in enumerate(arms):
        if arm == "stim":
            raw[i, :5] *= 4

    with tempfile.TemporaryDirectory(prefix="dh_ex_scrna_") as tmpdir:
        ws = Path(tmpdir).resolve() / "workspace"
        init_workspace_policy(ws, "public_only")
        (ws / "data").mkdir(parents=True)

        adata = ad.AnnData(X=sp.csr_matrix(np.log1p(raw)))
        adata.layers["counts"] = sp.csr_matrix(raw.astype(np.float32))
        adata.var_names = [f"GENE{i:03d}" for i in range(n_genes)]
        adata.obs = pd.DataFrame(
            {"donor_id": donors, "arm": arms, "cell_type": ["PBMC"] * n_cells},
            index=[f"cell_{i}" for i in range(n_cells)],
        )
        adata.write_h5ad(ws / "data" / "pbmc.h5ad")

        params = StdioServerParameters(
            # MCP strips PYTHONPATH by default. Run the same source as this client.
            env={"PYTHONPATH": str(Path(devharness.__file__).resolve().parents[1])},
            command=sys.executable,
            args=["-m", "devharness.interfaces.cli", "mcp", "--workspace", str(ws)],
        )
        async with stdio_client(params) as (read_stream, write_stream):
            async with ClientSession(read_stream, write_stream) as session:
                await session.initialize()
                await session.call_tool("session_open", {"session_id": "sc-ex", "title": "scRNA"})
                intake = _text_json(
                    await session.call_tool(
                        "intake_inspect",
                        {"session_id": "sc-ex", "path": "data/pbmc.h5ad"},
                    )
                )
                assert intake["selected_layer"] == "counts"
                assert intake["count_1_verified"] is True

                run_out = _text_json(
                    await session.call_tool(
                        "kernel_run",
                        {
                            "session_id": "sc-ex",
                            "kernel_id": "scrna_pseudobulk_dreamlet",
                            "purpose": "exploratory",
                            "design_regime": "two_arm_donor_pseudobulk",
                            "operator_acknowledged_l1": True,
                            "parameters": {
                                "expression": "data/pbmc.h5ad",
                                "condition_column": "arm",
                                "numerator": "stim",
                                "denominator": "ctrl",
                                "unit_column": "donor_id",
                                "layer": "counts",
                            },
                            "wait_sec": 30.0,
                        },
                    )
                )
                assert run_out["ok"] is True
                page = _text_json(
                    await session.call_tool(
                        "query_table",
                        {
                            "table_id": run_out["payload"]["table_id"],
                            "order_by": "q_value",
                            "limit": 5,
                        },
                    )
                )
                return {
                    "selected_layer": intake["selected_layer"],
                    "donor_count": run_out["payload"]["donor_count"],
                    "calibration_status": run_out["calibration_status"],
                    "top_genes": page["rows"],
                    "clinical_release_allowed": run_out["clinical_release_allowed"],
                }


def run_walkthrough() -> dict[str, Any]:
    """Execute H5AD layers/counts intake and donor pseudobulk DE via STDIO MCP."""
    return asyncio.run(_run_stdio_walkthrough())


if __name__ == "__main__":
    print(json.dumps(run_walkthrough(), indent=2))
