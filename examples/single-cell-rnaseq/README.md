# Single-Cell RNA-seq Pseudobulk MCP Example (DevHarness V2)

Demonstrates H5AD `layers/counts` auto-discovery, `COUNT-1` custody, exploratory `scrna_pseudobulk_dreamlet` execution (`operator_acknowledged_l1=True`), and bounded `query_table` readback strictly over STDIO MCP (`devharness mcp`) in [`run_scrna_example.py`](run_scrna_example.py). Returns `selected_layer`, `donor_count`, `calibration_status`, `top_genes`, and `clinical_release_allowed=false`.

Run:
```sh
uv run python examples/single-cell-rnaseq/run_scrna_example.py
```
