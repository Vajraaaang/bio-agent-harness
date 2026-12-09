# DevHarness RNA Research Plugin (V2)

Use the DevHarness `2.0.0` plugin to inspect RNA inputs, audit biological-unit design rank and `COUNT-1` measurement ancestry, freeze immutable `plan_sha256` execution plans, and verify SHA-256 receipts. Native report-first Companion Research Studio supports both workspace modes.

## Setup

From the repository root:

```sh
uv sync --extra dev --python 3.13
uv run devharness init --workspace /abs/path/to/ws --mode public_only
uv run python integrations/codex/devharness/scripts/configure.py \
  --workspace /abs/path/to/ws \
  --mode public_only \
  --executable "$PWD/.venv/bin/devharness"
```

The helper returns `workspace_mode`, `clinical_release_allowed`, `mcp_config`, and `studio_command`. The last field is the complete argument list for launching native Studio in either mode. `mcp_config` uses the Agent Plugins `1.0.0` MCP schema and contains a STDIO server for `public_only` and an empty `mcpServers` object for `private_offline`.

## Open Companion Research Studio

Run `devharness studio --workspace <ws>` with the configured executable. Studio binds to loopback (`127.0.0.1` by default).

- `public_only` opens in read-only report mode (`read_only=True`, also available explicitly with `--read-only`). Studio opens the SQLite WAL ledger with `?mode=ro` and `PRAGMA query_only = ON` without acquiring `mode.lock`. After bootstrap, workspace mutations receive `403 READ_ONLY_STUDIO`. With an existing session, the printed `report_url` opens directly at `/?session_id=<sid>&view=overview`.
- `private_offline` opens the full offline interactive workbench. `devharness mcp` and `literature_search` are refused.

The native report has **Overview**, **Findings**, **Workflows**, **Figures**, **Code**, and **Evidence** tabs. **Export Package (.zip)** downloads the custody-verified research archive.

Exchange the single-use, 30-second bootstrap code at `POST /api/bootstrap` for an origin-bound `HttpOnly`, `SameSite=Strict` session cookie. The following native endpoints require that cookie.

| Endpoint | Content |
| --- | --- |
| `GET /api/sessions/{sid}/report` | Structured report for the session |
| `GET /api/sessions/{sid}/figures/{aid}` | Custody-verified figure bytes |
| `GET /api/sessions/{sid}/package.zip` | Custody-verified research package |

Never attach unauthenticated custom HTML report routes to Studio or serve the report from a standalone HTML wrapper.

## Public workspace MCP tools

`devharness mcp --workspace <ws>` exposes 18 tools over STDIO for `public_only` workspaces.

| Stage | Tools |
| --- | --- |
| Workspace, branching, intake, and catalog | `workspace_status`, `session_open`, `session_state`, `branch_manage`, `intake_inspect`, `design_audit`, `kernel_catalog` |
| Plan freeze and execution | `plan_freeze`, `kernel_run`, `exploratory_run`, `job_status`, `run_receipt` |
| Aims, review, and visualization | `aim_propose`, `aim_transition`, `query_table`, `plot_render`, `critic_review`, `literature_search` |

Confirmatory progression into `E5` requires dual distinct-signer Ed25519 approvals verified against `.devharness-trust/signers.json` (`devharness approve keygen --out`, `devharness approve trust-add`, `devharness approve sign`).

## Packaged Assets & Skills

- [`.codex-plugin/plugin.json`](.codex-plugin/plugin.json) (and [`plugin.json`](plugin.json)) references [`./skills/`](skills/) and [`./.mcp.json`](.mcp.json) (mirrored in [`mcp.json`](mcp.json)).
- [`skills/`](skills/) bundles all eight canonical RNA research skills (`rna-research-core`, `scrna-snrna-qc-integration`, `pseudobulk-and-de`, `composition-and-da`, `trajectory-and-programs`, `spatial-and-ccc`, `method-benchmarking-and-critic`, `private-data-studio`), kept byte-identical to the top-level `skills/` tree.
- [`scripts/configure.py`](scripts/configure.py) initializes `.devharness-policy.json` and emits the MCP config and native Studio launch command.

All outputs keep `clinical_release_allowed = false` permanently; `L4` is structurally unrepresentable.
