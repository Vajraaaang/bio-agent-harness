# DevHarness V2 Codex Plugin

DevHarness V2 (`2.0.0`) connects a local Codex or STDIO MCP client to a governed workspace through `devharness mcp` (`public_only` workspaces only) or launches the offline loopback workbench through `devharness studio` (`private_offline` workspaces). The packaged plugin ships eight modular RNA research skills and exposes **17 control-plane tools** (`<= 25 KiB` `tools/list`).

| Stage | Tools |
| --- | --- |
| Workspace, Intake & Catalog | `workspace_status`, `session_open`, `session_state`, `intake_inspect`, `design_audit`, `kernel_catalog` |
| Plan Freeze & Execution | `plan_freeze`, `kernel_run`, `exploratory_run`, `job_status`, `run_receipt` |
| Aims, Review & Visualization | `aim_propose`, `aim_transition`, `query_table`, `plot_render`, `critic_review`, `literature_search` |

## Configure a Local Workspace

Provision the Python 3.13 environment and configure an isolated workspace:

```sh
uv sync --extra dev --python 3.13
uv run python integrations/codex/devharness/scripts/configure.py \
  --workspace /absolute/path/to/investigation-workspace \
  --mode public_only
```

Keep inputs, workspace, and source checkout disjoint. For `public_only`, provision dual distinct-signer Ed25519 keys with `devharness approve keygen --out` and `devharness approve trust-add` before advancing confirmatory plans into `E5`. For `private_offline`, never attach `devharness mcp`; launch `uv run devharness studio --workspace <ws>` instead.

See [the plugin guide](devharness/README.md) and [`examples/bulk-rnaseq/README.md`](../../examples/bulk-rnaseq/README.md).
