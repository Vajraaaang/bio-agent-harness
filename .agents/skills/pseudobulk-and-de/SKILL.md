---
name: pseudobulk-and-de
description: Design and interpret donor-level bulk or pseudobulk differential expression and distinguish selective cluster markers from confirmatory effects.
---

# Differential expression by independent unit

Trace `COUNT-1` through every ancestor back to raw nonnegative integer counts using `intake_inspect`. Audit documented `layers/counts`, transformations, and aggregation membership. An integer-valued `log2` matrix, rounded normalized abundance, or unknown parent fails `COUNT-1` and cannot pass count-only kernels (`bulk_de`, `scrna_pseudobulk_dreamlet`, `scrna_nb_countsplit`).

For pseudobulk (`scrna_pseudobulk_dreamlet`), sum sparse counts within each defined cell type and independent biological unit (`donor_id`/`subject_id`), never treating cells as independent replicates. Verify donors per group, covariates (`10X`, `Sequencer`, batch), residual degrees of freedom, design rank, condition number (`cond <= 1000`), and contrast estimability with `design_audit`. Fully confounded batch and condition require narrowing the estimand or `E_ABSTAIN`.

For governed differential expression:
- Inspect `kernel_catalog`: `bulk_de` and `scrna_pseudobulk_dreamlet` carry pinned Ed25519 `calibrated_L2` certification (`manifests.json`).
- Freeze parameters (`expression`, `metadata` or `condition_column`/`unit_column`, optional `control_genes` or `effective_lengths`) with `plan_freeze`, approve with dual Ed25519 signatures for `E5`, and run via `kernel_run`.
- `scrna_pseudobulk_dreamlet` emits both primary DE results (`table_id`) and leave-one-donor-out fits (`lodo_table_id`) for automatic `FP-LODO` falsification checks in `critic_review`.

Do not run inferential marker tests on clusters derived from the same cells without independent held-out folds or `scrna_nb_countsplit` diagnostics. Freeze the tested universe and BH family (`0 <= p <= q <= 1`, finite JSON, failed estimates preserved cleanly with non-estimated status).

At `E3`/`critic_review`, inspect `FP-LODO`, `FP-DEPTH`, and `FP-NULL` probes alongside `plot_render` (`volcano`, `ma`, `forest_ci`) and paginate exact fitted rows via `query_table`, tying every conclusion to `run_receipt`.
