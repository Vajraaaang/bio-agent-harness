# Bulk RNA-seq MCP Example (DevHarness V2)

Demonstrates end-to-end governed bulk RNA-seq differential expression using the V2 CLI and 18-tool STDIO MCP control plane ([`run_bulk_example.py`](run_bulk_example.py)):

1. `init_workspace_policy(ws, "public_only")`
2. Provision dual Ed25519 trust-store signers (`author` + `reviewer`)
3. `session_open` -> `intake_inspect` (`COUNT-1` ancestry) -> `design_audit` (`cond <= 1000`, biological donor units)
4. `aim_propose` -> `aim_transition("E1")` -> `plan_freeze("bulk_de")` -> dual Ed25519 `aim_transition("E5")`
5. `kernel_run("bulk_de")` -> `aim_transition("E3")` -> `query_table` -> `plot_render("volcano")` -> `critic_review(L2)` -> `aim_transition("E6")`

Run:
```sh
uv run python examples/bulk-rnaseq/run_bulk_example.py
```
