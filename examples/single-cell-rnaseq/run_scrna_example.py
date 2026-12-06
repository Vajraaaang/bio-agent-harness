"""Runnable DevHarness V2 MCP-native single-cell pseudobulk RNA-seq example."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path
from typing import Any

import anndata as ad
import numpy as np
import pandas as pd
import scipy.sparse as sp

from devharness.custody.policy import init_workspace_policy
from devharness.interfaces.mcp_server import DevHarnessMcpController


def run_walkthrough() -> dict[str, Any]:
    """Execute H5AD layers/counts intake and donor pseudobulk DE via MCP tools."""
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

        ctrl = DevHarnessMcpController(ws)
        try:
            ctrl.call_tool("session_open", {"session_id": "sc-ex", "title": "scRNA PB"})
            intake = json.loads(
                ctrl.call_tool(
                    "intake_inspect",
                    {"session_id": "sc-ex", "path": "data/pbmc.h5ad"},
                )[0].text  # type: ignore[union-attr]
            )
            assert intake["selected_layer"] == "counts"
            assert intake["count_1_verified"] is True

            run_out = json.loads(
                ctrl.call_tool(
                    "kernel_run",
                    {
                        "session_id": "sc-ex",
                        "kernel_id": "scrna_pseudobulk_dreamlet",
                        "purpose": "confirmatory",
                        "design_regime": "two_arm_donor_pseudobulk",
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
                )[0].text  # type: ignore[union-attr]
            )
            assert run_out["ok"] is True
            page = json.loads(
                ctrl.call_tool(
                    "query_table",
                    {
                        "table_id": run_out["payload"]["table_id"],
                        "order_by": "q_value",
                        "limit": 5,
                    },
                )[0].text  # type: ignore[union-attr]
            )
            return {
                "selected_layer": intake["selected_layer"],
                "donor_count": run_out["payload"]["donor_count"],
                "calibration_status": run_out["calibration_status"],
                "top_genes": page["rows"],
                "clinical_release_allowed": run_out["clinical_release_allowed"],
            }
        finally:
            ctrl.supervisor.shutdown(wait=True)


if __name__ == "__main__":
    print(json.dumps(run_walkthrough(), indent=2))
