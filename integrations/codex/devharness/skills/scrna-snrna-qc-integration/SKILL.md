---
name: scrna-snrna-qc-integration
description: Assess droplet and nucleus quality, donor identity and integration choices before downstream single-cell inference.
---

# Capture, identity and integration QC

Map cells to capture, donor or specimen, library chemistry and flowcell where known. Record the assay and sequencing reference. Distinguish independently verified donor identities from capture labels. Preserve raw droplets, filtered counts, normalized expression and latent coordinates as distinct representations. Compare per-capture depth, complexity, ambient signal and retained fractions by condition before selecting exclusions.

- Inspect measurement ancestry with `intake_inspect` and check `COUNT-1` on `layers/counts` before pooling or pseudobulking. Use Tier 1 `dataset_transform` (`qc_filter`, `merge_cohorts`, `normalize_log1p`) to emit versioned derived H5AD artifacts with sticky `COUNT-1` lineage (subset/merge remain count-preserving when all parents pass `COUNT-1`; `normalize_log1p` is permanently marked `continuous_normalized`). Run `scrna_nb_countsplit` when count-splitting independent folds with preserved `obs`/`var` metadata and cross-fold residual diagnostics (`max_abs_cross_fold_corr`).
- For empty-droplet or ambient-adjusted matrices, verify ambient profile genes match the primary universe and check `FP-AMBIENT` concordance via `critic_review`.
- For snRNA, document whether introns were counted, nuclear complexity and library size. Check genomic feature IDs and annotation before using mitochondrial fractions.
- Run doublet/integration diagnostics cleanly inside OCI via `exploratory_run` (inline Python scripts inside the pinned `python-science` container reading `/inputs/manifest.json`) alongside `matrix_audit`, `dataset_transform`, and `scrna_nb_countsplit`, without pooling non-independent cells across batches that alias condition.

Discover available registered implementations with `kernel_catalog` and verify rank/donor replication with `design_audit` before freezing via `plan_freeze`. Specify `purpose="exploratory"` on the plan and run for exploratory QC. Current V2 work is limited to L1 execution and custody.

In `E2`, cross-tabulate stage or condition against capture, donor, chemistry and flowcell. Compare the design rank with and without the condition term and check the requested contrast. If a condition occurs only under one chemistry or batch, narrow the estimand, backtrack cleanly via `branch_manage(action="backtrack", ...)` to try a narrower cohort subset, or abstain into `E_ABSTAIN`.

Chain derived artifact IDs cleanly across steps with `parent_run_id` and `step_name`, bind upstream artifact digests into frozen plans, and at `E3` evaluate depth/QC restrictions and leave-one-donor-out (`FP-LODO`) sensitivity using `critic_review` + interactive `plot_render` (`bar`, `grouped_bar`, `box`, `umap_scatter`, `violin_kde`).
