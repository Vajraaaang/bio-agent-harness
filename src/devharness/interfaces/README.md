# Layer 3: CLI, STDIO MCP & Companion Studio (`interfaces/`)

User- and agent-facing entrypoints wired over `custody`, `bio`, and `runtime`.

| File / Directory | Responsibility |
| --- | --- |
| [`cli.py`](cli.py) | Unified `devharness` CLI (`init`, `mcp`, `daemon`, `approve`, `studio`, `kernels`, `runtime`, `verify`). |
| [`mcp_server.py`](mcp_server.py) | 18-tool STDIO MCP control plane (`<= 25 KiB` `tools/list`, strict schemas, `public_only` enforcement). |
| [`mcp_diagnostics.py`](mcp_diagnostics.py) | Privacy-safe structured MCP error sanitization (zero host paths or PII). |
| [`mcp_literature.py`](mcp_literature.py) | Allowlisted HTTPS-only public literature broker (disabled in `private_offline` mode). |
| [`mcp_query.py`](mcp_query.py) | Bounded SQLite-backed `query_table` spool (`<= 100` rows per page) for Parquet, CSV, TSV, and JSON results. |
| [`workspace_ops.py`](workspace_ops.py) | Shared `WorkspaceKernelService` for kernel dispatch, artifact verification, approvals, and critic review across MCP and Studio. |
| [`studio_api.py`](studio_api.py) | Loopback Starlette/Uvicorn server (`127.0.0.1` / `localhost` / `[::1]`) with 30s single-use bootstrap cookie auth, strict nonce CSP, `--read-only` public mode, Arrow IPC streaming, and SSE updates. |
| [`studio_report.py`](studio_report.py) | Custody-verified report assembly, Plotly JSON synthesis, and verified `.zip` package export (`MANIFEST.json` + `SHA256SUMS.json`). |
| `studio_static/` | Compiled React/Vite frontend output built from [`studio-web/`](../../../studio-web/README.md). **Do not add manual files or a `README.md` inside `studio_static/`** — `vite build` empties and overwrites it. |
| `studio_vendor/` | Offline vendored `plotly-strict.min.js.gz` and license (`plotly-strict.LICENSE.txt`) served locally by Studio. |
