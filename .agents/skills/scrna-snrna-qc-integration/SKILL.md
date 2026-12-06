---
name: scrna-snrna-qc-integration
description: Assess droplet and nucleus quality, donor identity and integration choices before downstream single-cell inference.
---

# Capture, identity and integration QC

Map cells to capture, donor or specimen, library chemistry and flowcell where known. Record the assay and sequencing reference. Distinguish independently verified donor identities from capture labels. Preserve raw droplets, filtered counts, normalized expression and latent coordinates as distinct representations. Compare per-capture depth, complexity, ambient signal and retained fractions by condition before selecting exclusions.

- Inspect measurement ancestry with `intake_inspect` and check `COUNT-1` on `layers/counts` before pooling or pseudobulking. Run `scrna_nb_countsplit` when count-splitting independent folds with cross-fold residual diagnostics (`max_abs_cross_fold_corr`).
- For empty-droplet or ambient-adjusted matrices, verify ambient profile genes match the primary universe and check `FP-AMBIENT` concordance via `critic_review`.
- For snRNA, document whether introns were counted, nuclear complexity and library size. Check genomic feature IDs and annotation before using mitochondrial fractions.
- Run doublet/integration diagnostics cleanly inside OCI via `exploratory_run` (inline Python scripts inside the pinned `python-science` container) alongside `matrix_audit` and `scrna_nb_countsplit`, without pooling non-independent cells across batches that alias condition.

Discover available registered implementations with `kernel_catalog` and verify rank/donor replication with `design_audit` before freezing via `plan_freeze`.

In `E2`, cross-tabulate stage or condition against capture, donor, chemistry and flowcell. Compare the design rank with and without the condition term and check the requested contrast. If a condition occurs only under one chemistry or batch, narrow the estimand or abstain into `E_ABSTAIN`.

Save filtered outputs cleanly inside the workspace vault, bind upstream artifact digests into the frozen plan, and at `E3` evaluate depth/QC restrictions and leave-one-donor-out (`FP-LODO`) sensitivity using `critic_review` + `plot_render`.
