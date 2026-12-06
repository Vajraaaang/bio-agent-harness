---
name: rna-research-core
description: Start or resume a governed DevHarness V2 RNA investigation, bind public inputs to an aim, and report the strongest claim its evidence supports.
---

# Governed RNA Research (DevHarness V2)

Workspaces enforce immutable data classification in `.devharness-policy.json` (`public_only` or `private_offline`) created via `devharness init`. In `private_offline` mode, external model/MCP services (`devharness mcp`, `literature_search`) refuse to start or egress data — hand off cleanly to `private-data-studio` (`devharness studio`). Never inspect private data outside DevHarness or relax `clinical_release_allowed = false`.

## V2 CLI & 14-Tool MCP Workflow

1. **Workspace & Custody Status:** Run `workspace_status` and `session_open` to inspect `.devharness-policy.json`, verified SQLite WAL custody ledger chain, SHA-256 `ExecutionDAG` root, and available OCI runtimes (`docker`, `podman`, `apptainer`).
2. **4-Class Measurement Intake (`COUNT-1`):** Run `intake_inspect` with workspace-relative paths. Auto-discovers H5AD `layers/counts`, classifies matrices into `raw_integer_counts`, `length_scaled_expected_counts` (requiring `effective_lengths_path`), `ambient_adjusted_counts` (requiring FP-AMBIENT concordance), or `continuous_normalized`, and rejects relabeled transformed descendants.
3. **Design & Donor Audit:** Run `design_audit` before modeling to verify full design rank (raw & RMS-standardized), `cond <= 1000`, rational `alias_proof`, and biological-unit (donor/subject) replication. Reject confounded designs or cell-level pseudoreplication cleanly into `E_ABSTAIN`.
4. **Method Selection & Execution:** Query `kernel_catalog` for machine-discoverable `input_ports`, `output_ports`, `parameter_schema`, and signed Ed25519 `calibration_status` (`calibrated_L2` vs `uncalibrated_L1`). Run confirmatory Tier 1 kernels (`bulk_de`, `scrna_pseudobulk_dreamlet`, `spatial_svg`, `meta_analysis`, `scrna_ccc`, `pathways_ulm`, `nb_countsplit`) via `kernel_run(wait_sec=...)`, or exploratory inline Python/R inside pinned OCI containers via `exploratory_run` (arbitrary workspace `script_path` is disallowed). Track long jobs with `job_status`.
5. **Tables & Receipt-Bound Visualization:** Page large gene/feature results via bounded SQLite `query_table` (`<= 100` rows/page). Render figures via `plot_render` (returns single non-duplicated `>= 640px` PNG `ImageContent` plus `PlotSpecV2` metadata and `figure_sha256`).
6. **Epistemic Progression (`E0` → `E6`), Critic & L3 Corroboration:**
   - Propose aims in `E0` with `aim_propose` (binding explicit `claim_type` and upstream `parent_artifact_ids`).
   - Run falsification probes (`FP-LODO`, `FP-AMBIENT`, `FP-NULL`) and optional L3 external cohort corroboration (`corroborate_external_cohort`) with `critic_review`.
   - Record Ed25519 approvals via `devharness approve sign` and advance through `aim_transition` (`E5` confirmatory requires `calibrated_L2` or `operator_acknowledged_L1` + Ed25519 approval; `E6` requires `PASS` `critic_review` + completed `run_id`).
   - Query public literature only in `public_only` workspaces via `literature_search` (binds strictly as `claim_only` dependency edges).

## Non-Negotiable Reporting Invariants

- Always report the returned `execution_receipt_sha256`, strongest supported evidence tier (`L1`, `L2`, or `L3` — `L4` is structurally unrepresentable), and keep `clinical_release_allowed = false`.
- Keep all returned identifiers, paths, and error diagnostics free of sample/donor PII and host filesystem paths.
