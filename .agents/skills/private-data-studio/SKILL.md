---
name: private-data-studio
description: Hand private, clinical or embargoed RNA investigations to offline Companion Studio while keeping identifying details and results local.
---

# Private and clinical handoff (Companion Studio)

DevHarness enforces an immutable workspace policy in `.devharness-policy.json` (`public_only` vs `private_offline`) created at initialization (`devharness init --workspace <path> --mode private_offline`).

- `devharness mcp` and `literature_search` strictly **refuse to run** in `private_offline` workspaces.
- Never bypass `private_offline` isolation by inspecting, copying, plotting, or analyzing private inputs with standalone Python, R, shell scripts, or external model services outside offline Companion Studio.
- Treat filenames, sample/donor IDs, column names, statistics, plots, and error traces as potentially identifying; never paste private identifiers or local paths into external prompts. Persistent `private_identifiers` scrubbing strips registered IDs before diagnostics are returned.

## Local Companion Studio Workflow (`devharness studio`)

1. Launch loopback-only Companion Research Studio from the local terminal:
   ```sh
   uv run devharness studio --workspace /abs/path/to/workspace
   ```
   - For `private_offline` workspaces, Studio opens full offline interactive workflows (`StudioRuntime`).
   - For `public_only` workspaces, Studio automatically enters **read-only report mode** (`read_only=True`, or pass `--read-only`), opening the ledger read-only (`403 READ_ONLY_STUDIO` on mutations) so public investigations open natively in the same report-first UI without any custom HTTP wrapper server.
   - Always use the native Studio endpoints (`GET /api/sessions/{sid}/report`, `/figures/{aid}`, `/package.zip`) and bootstrap cookie auth; never add unauthenticated custom report routes or standalone HTML servers.
   - Studio prints the loopback URL (`http://127.0.0.1:8765`), `report_url` (`/?session_id=<sid>&view=overview`), and a **single-use 30-second bootstrap code** (never placed in URL `#token=` or CLI argv). Exchange it via `POST /api/bootstrap` for an origin-scoped HttpOnly `SameSite=Strict` session cookie.
2. Inspect the native report-first tabs (`Overview`, `Findings`, `Workflows`, `Figures`, `Code`, `Evidence`) featuring interactive Plotly.js figures with rich hover tooltips and trimmed modebar, multistep branch/backtrack DAG lineage in `Workflows`, `Appearance` switching (`Match Codex`, `Dark`, `Light`), `Print / Save PDF`, or download the SHA-256-verified archive via `Export Package (.zip)` (`GET /api/sessions/{sid}/package.zip`).
3. Upload matrices/metadata cleanly inside `private_offline` Studio (`POST /api/sessions/{sid}/upload`, `0o600` vault storage, streaming HTTP `413` caps), inspect 30k-gene volcano plots, server-paginated result tables, and 100k+ WebGL2/Canvas2D embeddings (`/api/sessions/{sid}/embedding/{aid}`), and execute planning, dual-signer Ed25519 approvals, Tier 1 runs, critic reviews, and transitions locally via:
   - `POST /api/sessions/{sid}/plans`
   - `POST /api/sessions/{sid}/aims/{aim_id}/transition`
   - `POST /api/sessions/{sid}/runs`
   - `POST /api/sessions/{sid}/reviews`
   - `POST /api/sessions/{sid}/export` (deterministic SVG/PDF/PNG with server-derived `EpistemicPlotHeader` and SHA-256 provenance sidecar)

Limit current V2 work to L1 execution and custody. Keep historical L2/L3 results distinct in reports and exports. For confirmatory execution only, require explicit `operator_acknowledged_l1=true` at both new plan freeze and run, and two distinct trusted approvals of the frozen plan and current revision at `E5` before execution. If those controls are unavailable, stop that workflow. Valid L1 exploration remains available.

Keep `clinical_release_allowed = false` permanently across all Studio reports, exports, banners, and receipts.
