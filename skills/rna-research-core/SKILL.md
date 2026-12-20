---
name: rna-research-core
description: Start or resume a governed DevHarness V2 RNA investigation, bind public inputs to an aim, and report L1 execution evidence and scientific limits.
---

# Governed RNA Research (DevHarness V2)

Workspaces enforce immutable data classification in `.devharness-policy.json` (`public_only` or `private_offline`) created via `devharness init`. In `private_offline` mode, external model/MCP services (`devharness mcp`, `literature_search`) refuse to start or egress data — hand off cleanly to `private-data-studio` (`devharness studio`). Never inspect private data outside DevHarness or relax `clinical_release_allowed = false`.

## V2 CLI & 18-Tool MCP Workflow

1. **Workspace, Session & State:** Run `workspace_status` and `session_open` (or `session_state` to resume and inspect branches, artifacts, lineage, dependency edges, aims, plans, runs, reviews, and stopping state) to verify `.devharness-policy.json`, chained SQLite WAL ledger integrity, SHA-256 `ExecutionDAG` root, and available OCI runtimes (`docker`, rootless `podman`).
2. **4-Class Measurement Intake (`COUNT-1`):** Run `intake_inspect` with workspace-relative paths. Auto-discovers H5AD `layers/counts` and chunked Zarr/Parquet/MTX/CSV inputs, classifies matrices into `raw_integer_counts`, `length_scaled_expected_counts` (requiring `effective_lengths`), `ambient_adjusted_counts` (requiring `FP-AMBIENT` concordance), or `continuous_normalized`, and rejects relabeled transformed descendants.
3. **Design & Donor Audit:** Run `design_audit` (accepting a workspace path or registered `artifact_id`) before modeling to verify full design rank (raw & RMS-standardized), `cond <= 1000`, rational `alias_proof`, and biological-unit (donor/subject) replication. Reject confounded designs or cell-level pseudoreplication cleanly into `E_ABSTAIN`.
4. **Multistep Data Transforms, Branching & Backtracking:**
   - Chain datasets step by step by passing prior `artifact_id`s (`transformed_dataset_id`, `pseudobulk_counts_id`, `pseudobulk_metadata_id`, `cell_counts_table_id`, `fold_1_table_id`, `table_id`, or harvested Tier-2 `artifact_id`s) into downstream Tier 1 kernels or `exploratory_run(input_artifact_ids=[...])`, setting `branch_id`, `parent_run_id`, and `step_name` so `artifact_lineage`, `dependency_edges`, and DAG `parents[]` link every step.
   - Use Tier 1 `dataset_transform` (`qc_filter`, `merge_cohorts`, `normalize_log1p`) and `pseudobulk_aggregate` for count-preserving subsetting, cohort merging, and donor pseudobulking (sticky `COUNT-1` lineage preserves raw integer counts across subset/merge/sum while permanently tainting normalized descendants).
   - When a QC gate, design audit, or falsification probe invalidates the active hypothesis, use `branch_manage(action="backtrack", branch_id=..., parent_branch_id=..., from_run_id=..., reason=..., retire_source=True, invalidate_aim_ids=[...])` (or `create` / `retire` / `list`) to fork a new active branch from an earlier verified checkpoint while preserving retired dead-ends in immutable DAG custody.
5. **Method Selection, Plan Freeze & Execution:**
   - Query `kernel_catalog` for the 11 registered Tier 1 kernels (`matrix_audit`, `dataset_transform`, `pseudobulk_aggregate`, `bulk_de`, `scrna_pseudobulk_dreamlet`, `scrna_nb_countsplit`, `spatial_svg`, `scrna_ccc`, `scrna_propeller`, `meta_analysis`, `pathways_ulm`), their schemas and `calibration_status`. All have an L1 ceiling for new work.
   - For exploration, specify `purpose="exploratory"` on `kernel_run` and any `plan_freeze`. For the confirmatory workflow, follow the approval sequence below before execution.
   - Submit Tier 1 kernels via `kernel_run` with the session, kernel, parameters, purpose, branch and applicable aim, plan and parent run identifiers, or exploratory inline Python inside the pinned `python-science` OCI container via `exploratory_run` (reads `/inputs/manifest.json` and `/inputs/data/*`; arbitrary workspace `script_path` is disallowed; harvested CSV/Parquet/H5AD and validated `*.plotly.json` outputs register automatically with lineage). Track async jobs with `job_status` and inspect stored DB receipts with `run_receipt`.
6. **Tables & Receipt-Bound Interactive Plotly Visualization:** Page large gene/feature results via verified SQLite `query_table` (`<= 100` rows/page). Render receipt-bound interactive figures via `plot_render` across all 13 `ChartType`s (`volcano`, `ma`, `violin_kde`, `umap_scatter`, `spatial_scatter`, `dotplot`, `heatmap`, `forest_ci`, `line`, `bar`, `grouped_bar`, `scatter`, `box`), emitting both a `>= 640px` PNG `ImageContent` and a validated interactive `<plot_id>.plotly.json` spec with rich hover tooltips, server-derived `EpistemicPlotHeader`, and SHA-256 provenance sidecar.
7. **Aim progression, review and sealing**
   - Propose aims in `E0` with `aim_propose` (`session_id`, `aim_id`, `branch_id`, `kind`, `question`, `claim_type`, `estimand`) and advance via `aim_transition` to `E1`. Exploration can proceed via `E2` without `E5` approvals.
   - For `purpose="confirmatory"` only, obtain explicit operator acknowledgement of L1. Set `operator_acknowledged_l1=true` at both a fresh `plan_freeze` and matching `kernel_run`. Between them, transition to `E5` with the frozen `plan_id` and two distinct trusted signers’ Ed25519 approvals bound to its `plan_sha256` and current `session_revision`. Never assume acknowledgement or reuse historical approvals.
   - At `E3` run applicable post-fit probes (`FP-LODO`, `FP-AMBIENT`, `FP-DEPTH`, `FP-COMP`, `FP-NULL`) via `critic_review`. Request `requested_tier="L1"` at review and `E6` sealing. Seal only with a valid review for the same session, aim, branch, plan and run. Refuse stronger requests explicitly.
   - Query public literature only in `public_only` workspaces via `literature_search` (binds strictly as `claim` dependency edges).

## Non-Negotiable Reporting & Presentation Invariants

- Always launch or direct the user to native Companion Research Studio (`uv run devharness studio --workspace <ws>`, opening directly to `Overview` at `/?session_id=<sid>&view=overview` and offering native `Export Package (.zip)`) — do not build ad-hoc unauthenticated wrapper servers for research reports.
- Report the returned `execution_receipt_sha256` and actual decision. L1 documents execution and custody only. Preserve historical L2/L3 tiers and results as history. Old manifests, frozen plans, cached results, replay and exports confer no authority for new work. L4 remains structurally unrepresentable and `clinical_release_allowed = false`.
- Keep all returned identifiers, paths, and error diagnostics free of sample/donor PII and host filesystem paths.
