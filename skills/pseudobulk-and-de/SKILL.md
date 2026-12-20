---
name: pseudobulk-and-de
description: Design and interpret donor-level bulk or pseudobulk differential expression and flag selective cluster markers and report L1 limitations.
---

# Differential expression by independent unit

Trace `COUNT-1` through every ancestor back to raw nonnegative integer counts using `intake_inspect`. Audit documented `layers/counts`, transformations, and aggregation membership. An integer-valued `log2` matrix, rounded normalized abundance, `dataset_transform(operation="normalize_log1p")` output, or unknown parent fails `COUNT-1` and cannot pass count-only kernels (`bulk_de`, `scrna_pseudobulk_dreamlet`, `pseudobulk_aggregate`, `scrna_nb_countsplit`).

For multistep single-cell workflows, chain `dataset_transform` (`qc_filter` / `merge_cohorts`) -> `pseudobulk_aggregate` (emitting count-preserving `pseudobulk_counts_id`, `pseudobulk_metadata_id`, and `cell_counts_table_id`) -> `bulk_de` or directly run `scrna_pseudobulk_dreamlet` on the filtered `transformed_dataset_id`. Always sum sparse counts within each defined cell type and independent biological unit (`donor_id`/`subject_id`), never treating cells as independent replicates. Verify donors per group, covariates (`10X`, `Sequencer`, batch), residual degrees of freedom, design rank, condition number (`cond <= 1000`), and contrast estimability with `design_audit`. Fully confounded batch and condition require narrowing the estimand, backtracking via `branch_manage(action="backtrack", ...)`, or `E_ABSTAIN`.

For governed differential expression:
- Inspect `kernel_catalog`. The signed L2 entries for `bulk_de` and `scrna_pseudobulk_dreamlet` are historical only. Current V2 work is limited to L1 execution and custody.
- Freeze parameters (`expression`, `metadata` or `condition_column`/`unit_column`, optional `control_genes` or `effective_lengths`) with `plan_freeze` and run via `kernel_run`. Specify `purpose="exploratory"` for exploration. For confirmatory execution only, require explicit `operator_acknowledged_l1=true` at both fresh freeze and run, with two distinct trusted Ed25519 approvals of the plan and current revision at `E5` before execution.
- `scrna_pseudobulk_dreamlet` emits both primary DE results (`table_id`) and leave-one-donor-out fits (`lodo_table_id`) for automatic `FP-LODO` falsification checks in `critic_review`.

Do not run inferential marker tests on clusters derived from the same cells without independent held-out folds or `scrna_nb_countsplit` diagnostics (`fold_1_table_id` / `fold_2_table_id` preserve `obs`/`var` metadata and `COUNT-1` lineage). Freeze the tested universe and BH family (`0 <= p <= q <= 1`, finite JSON, failed estimates retained as missing in the full eligible family). If no estimate is available, report that outcome without making an affirmative finding.

At `E3`/`critic_review`, inspect `FP-LODO`, `FP-DEPTH`, and `FP-NULL` probes alongside interactive Plotly `plot_render` (`volcano`, `ma`, `forest_ci`, `grouped_bar`, `line`, `box`) and paginate exact fitted rows via `query_table`, tying every conclusion to `run_receipt`.
