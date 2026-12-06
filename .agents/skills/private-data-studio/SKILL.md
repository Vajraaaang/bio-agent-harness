---
name: private-data-studio
description: Hand private, clinical or embargoed RNA investigations to offline Companion Studio while keeping identifying details and results local.
---

# Private and clinical handoff (Companion Studio)

DevHarness enforces an immutable workspace policy in `.devharness-policy.json` (`public_only` vs `private_offline`) created at initialization (`devharness init --workspace <path> --mode private_offline`).

- `devharness mcp` and `literature_search` strictly **refuse to run** in `private_offline` workspaces.
- Never bypass `private_offline` isolation by inspecting, copying, plotting, or analyzing private inputs with standalone Python, R, shell scripts, or external model services outside offline Companion Studio.
- Treat filenames, sample/donor IDs, column names, statistics, plots, and error traces as potentially identifying; never paste private identifiers or local paths into external prompts. Persistent `private_identifiers` scrubbing strips registered IDs before diagnostics are returned.

## Local Offline Studio Workflow (`devharness studio`)

1. Launch loopback-only Companion Research Studio from the local terminal:
   ```sh
   uv run devharness studio --workspace /abs/path/to/priv_ws
   ```
   Studio prints the loopback URL (`http://127.0.0.1:8765`) and a **single-use 30-second bootstrap code** (never placed in URL `#token=` or CLI argv). Exchange it via `POST /api/bootstrap` for an origin-scoped HttpOnly `SameSite=Strict` session cookie.
2. Upload matrices/metadata cleanly inside Studio (`POST /api/sessions/{sid}/upload`, `0o600` vault storage, streaming HTTP `413` caps).
3. Inspect 30k-gene volcano plots, server-paginated result tables, and 100k+ WebGL2/Canvas2D embeddings (`/api/sessions/{sid}/embedding/{aid}`), and execute `private_offline` planning, dual-signer Ed25519 approvals, Tier 1 runs, critic reviews, and transitions locally via:
   - `POST /api/sessions/{sid}/plans`
   - `POST /api/sessions/{sid}/aims/{aim_id}/transition`
   - `POST /api/sessions/{sid}/runs`
   - `POST /api/sessions/{sid}/reviews`
   - `POST /api/sessions/{sid}/export` (deterministic SVG/PDF/PNG with server-derived `EpistemicPlotHeader` and SHA-256 provenance sidecar)

Keep `clinical_release_allowed = false` permanently across all Studio exports, banners, and receipts.
