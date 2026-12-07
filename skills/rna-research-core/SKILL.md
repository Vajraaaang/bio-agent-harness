---
name: rna-research-core
description: Start or resume a governed DevHarness V2 RNA investigation, bind public inputs to an aim, and report the strongest claim its evidence supports.
---

# Governed RNA Research (DevHarness V2)

Workspaces enforce immutable data classification in `.devharness-policy.json` (`public_only` or `private_offline`) created via `devharness init`. In `private_offline` mode, external model/MCP services (`devharness mcp`, `literature_search`) refuse to start or egress data — hand off cleanly to `private-data-studio` (`devharness studio`). Never inspect private data outside DevHarness or relax `clinical_release_allowed = false`.

## V2 CLI & 17-Tool MCP Workflow

1. **Workspace, Session & State:** Run `workspace_status` and `session_open` (or `session_state` to resume and inspect aims, plans, runs, reviews, and stopping state) to verify `.devharness-policy.json`, chained SQLite WAL ledger integrity, SHA-256 `ExecutionDAG` root, and available OCI runtimes (`docker`, rootless `podman`).
2. **4-Class Measurement Intake (`COUNT-1`):** Run `intake_inspect` with workspace-relative paths. Auto-discovers H5AD `layers/counts` and chunked Zarr/Parquet/MTX/CSV inputs, classifies matrices into `raw_integer_counts`, `length_scaled_expected_counts` (requiring `effective_lengths`), `ambient_adjusted_counts` (requiring `FP-AMBIENT` concordance), or `continuous_normalized`, and rejects relabeled transformed descendants.
3. **Design & Donor Audit:** Run `design_audit` before modeling to verify full design rank (raw & RMS-standardized), `cond <= 1000`, rational `alias_proof`, and biological-unit (donor/subject) replication. Reject confounded designs or cell-level pseudoreplication cleanly into `E_ABSTAIN`.
4. **Method Selection, Plan Freeze & Execution:**
   - Query `kernel_catalog` for the 9 registered Tier 1 kernels (`matrix_audit`, `bulk_de`, `scrna_pseudobulk_dreamlet`, `scrna_nb_countsplit`, `spatial_svg`, `scrna_ccc`, `scrna_propeller`, `meta_analysis`, `pathways_ulm`), their schemas, and signed Ed25519 `calibration_status` (`calibrated_L2` vs `uncalibrated_L1`).
   - Freeze an immutable plan first via `plan_freeze` (`plan_sha256` bound to exact inputs, parameters, and kernel/image).
   - Submit Tier 1 kernels via `kernel_run(plan_id=..., wait_sec=...)`, or exploratory inline Python inside the pinned `python-science` OCI container via `exploratory_run` (arbitrary workspace `script_path` is disallowed). Track async jobs with `job_status` and inspect stored DB receipts with `run_receipt`.
5. **Tables & Receipt-Bound Visualization:** Page large gene/feature results via verified SQLite `query_table` (`<= 100` rows/page). Render deterministic figures via `plot_render` (all 8 `ChartType`s: `volcano`, `ma`, `violin_kde`, `umap_scatter`, `spatial_scatter`, `dotplot`, `heatmap`, `forest_ci`), returning a single `>= 640px` PNG `ImageContent` plus server-derived `EpistemicPlotHeader` and SHA-256 provenance sidecar.
6. **Epistemic Progression (`E0` -> `E6`), Critic & L3 Corroboration:**
   - Propose aims in `E0` with `aim_propose` (`claim_type`, `estimand`, `definition`), advance through `E1` -> `E2` via `aim_transition`.
   - Operator/review signers provision keys with `devharness approve keygen --out <key.pem>`, register public keys with `devharness approve trust-add`, and sign with `devharness approve sign`. Advancing to `E5` confirmatory requires dual distinct-signer Ed25519 approvals verified against the persistent `.devharness-trust/signers.json` store (`author`+`reviewer`, `author`+`operator`, or `operator`+`reviewer`) plus a frozen `plan_id` (`calibrated_L2` or `operator_acknowledged_l1`).
   - Run post-fit falsification probes (`FP-LODO`, `FP-AMBIENT`, `FP-DEPTH`, `FP-COMP`, `FP-NULL`) and optional `L3` external-cohort corroboration (`external_table_id` distinct in ID and SHA-256) via `critic_review`, then seal into `E6` with `aim_transition`.
   - Query public literature only in `public_only` workspaces via `literature_search` (binds strictly as `claim` dependency edges).

## Non-Negotiable Reporting & Presentation Invariants

- Always launch or direct the user to native Companion Research Studio (`uv run devharness studio --workspace <ws>`, opening directly to `Overview` at `/?session_id=<sid>&view=overview` and offering native `Export Package (.zip)`) — do not build ad-hoc unauthenticated wrapper servers for research reports.
- Always report the returned `execution_receipt_sha256`, strongest supported evidence tier (`L1`, `L2`, or `L3` — `L4` is structurally unrepresentable), and keep `clinical_release_allowed = false`.
- Keep all returned identifiers, paths, and error diagnostics free of sample/donor PII and host filesystem paths.
