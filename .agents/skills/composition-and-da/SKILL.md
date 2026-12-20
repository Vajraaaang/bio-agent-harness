---
name: composition-and-da
description: Test cell-type composition or neighborhood differential abundance across biological units and assess reference-based bulk mixture estimates.
---

# Composition and differential abundance

Build a donor-by-population count table (directly from `pseudobulk_aggregate` via `cell_counts_table_id` or from audited metadata) with retained-cell totals and independent unit labels (`donor_id`, arm/condition). Confirm comparable sampling, QC retention, and annotation across groups before freezing analysis. Relative abundance alone does not identify an absolute increase or loss.

Use `scrna_propeller` via `plan_freeze` + `kernel_run` (`counts_table=cell_counts_table_id`, `transform="logit"` or `"asin"`) for donor-level cell-type compositional inference, or run `FP-COMP` directly inside `critic_review(donor_proportions=...)` to test whether differential expression is confounded by cell-type composition shifts across arms.

## Compositional Sensitivity & Reporting

In `E2`, save per-unit state counts, denominators, and mean expression on a common scale using fixed state definitions. On shared states, renormalize state fractions (`p0`, `p1`) and compare composition contribution `sum((p1 - p0) * (m0 + m1) / 2)` against within-state change `sum((p0 + p1) * (m1 - m0) / 2)`.

`scrna_propeller` is limited to L1 execution evidence. Use `purpose="exploratory"` for exploration. Only the confirmatory workflow requires explicit `operator_acknowledged_l1=true` at both fresh `plan_freeze` and `kernel_run`, with dual distinct-signer approvals of that plan and revision at `E5` before execution. Inspect interactive composition figures with `plot_render` (`grouped_bar`, `bar`, `dotplot`, `heatmap`, `forest_ci`, `box`) and check underlying numeric rows via `query_table`. At `E3`, check leave-one-donor-out sensitivity and depth restrictions before finalizing conclusions in `E6`.
