# DevHarness V2 Codex Plugin

DevHarness V2 (`2.0.0`) opens native report-first Companion Research Studio on loopback for both workspace modes with interactive Plotly figures and multistep workflow/branch visualization. The plugin bundles eight RNA research skills. Public workspaces also expose **18 control-plane tools** over `devharness mcp` STDIO (`<= 25 KiB` `tools/list`).

| Stage | Tools |
| --- | --- |
| Workspace, Branching & Intake | `workspace_status`, `session_open`, `session_state`, `branch_manage`, `intake_inspect`, `design_audit`, `kernel_catalog` |
| Plan Freeze & Execution | `plan_freeze`, `kernel_run`, `exploratory_run`, `job_status`, `run_receipt` |
| Aims, Review & Visualization | `aim_propose`, `aim_transition`, `query_table`, `plot_render`, `critic_review`, `literature_search` |

## Configure a Local Workspace

Provision the Python 3.13 environment and configure an isolated workspace:

```sh
uv sync --extra dev --python 3.13
uv run python integrations/codex/devharness/scripts/configure.py \
  --workspace /absolute/path/to/investigation-workspace \
  --mode public_only \
  --executable "$PWD/.venv/bin/devharness"
```

The helper emits `workspace_mode`, `clinical_release_allowed`, `mcp_config`, and `studio_command`. Use the `studio_command` argument list to launch Studio with the same CLI executable and resolved workspace path in either mode. Keep inputs, workspace, and source checkout disjoint.

V2 documents execution and custody at L1 only. Preserve historical L2/L3 records separately. Use `purpose="exploratory"` for exploration without `E5` approvals. For confirmatory execution only, require explicit `operator_acknowledged_l1=true` at both a fresh `plan_freeze` and matching `kernel_run`. Obtain two distinct trusted Ed25519 approvals for that plan and current revision before `E5` execution. See the [approval sequence](devharness/README.md#public-workspace-mcp-tools).

## Open Companion Research Studio

Run `devharness studio --workspace <ws>` using the configured executable.

- `public_only` automatically launches in read-only report mode (`read_only=True`). `--read-only` makes the choice explicit. Studio opens the SQLite WAL ledger with `?mode=ro` and `PRAGMA query_only = ON` without acquiring `mode.lock`. After bootstrap, workspace mutations receive `403 READ_ONLY_STUDIO`. For an existing session, Studio provides a `report_url` that opens directly at `/?session_id=<sid>&view=overview`.
- `private_offline` launches the full offline interactive workbench. `devharness mcp` and `literature_search` are refused.

The native report has **Overview**, **Findings**, **Workflows**, **Figures**, **Code**, and **Evidence** tabs, with **Export Package (.zip)** for the custody-verified archive. Exchange the single-use bootstrap code at `POST /api/bootstrap` for the Studio session cookie. The native `GET /api/sessions/{sid}/report`, `GET /api/sessions/{sid}/figures/{aid}`, and `GET /api/sessions/{sid}/package.zip` endpoints require that cookie. Never attach unauthenticated custom HTML report routes to Studio or serve the report from a standalone HTML wrapper.

See [the plugin guide](devharness/README.md), [`tests/schemas/`](tests/schemas/), and [`examples/bulk-rnaseq/README.md`](../../examples/bulk-rnaseq/README.md).
