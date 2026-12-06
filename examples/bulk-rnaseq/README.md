# Bulk RNA-seq MCP Example (DevHarness V2)

Demonstrates end-to-end governed bulk RNA-seq differential expression using the V2 MCP control plane:

1. `init_workspace_policy(ws, "public_only")`
2. `session_open` + `intake_inspect` (`COUNT-1` ancestry on raw integer counts)
3. `design_audit` (rank, `cond <= 1000`, biological donor units)
4. `kernel_run("bulk_de")` + Ed25519 approval + `query_table`
5. `plot_render("volcano")` + `critic_review` (`L2`)

Run:
```bash
uv run python examples/bulk-rnaseq/run_bulk_example.py
```
