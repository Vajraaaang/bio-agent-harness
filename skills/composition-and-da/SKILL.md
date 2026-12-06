---
name: composition-and-da
description: Test cell-type composition or neighborhood differential abundance across biological units and assess reference-based bulk mixture estimates.
---

# Composition and differential abundance

Build a donor-by-population count table with retained-cell totals, capture and group labels. Confirm comparable sampling, QC retention and annotation across groups. Freeze the annotation and denominator before testing. Relative abundance alone does not identify an absolute increase or loss.

For discrete populations, choose and justify a stable compositional reference. Fit multi-chain scCODA via a ready implementation such as pertpy, retaining seeds, warm-up and chain diagnostics. Inspect convergence, posterior inclusion and sensitivity to alternate reference populations. An unstable reference changes interpretation across the entire composition.

For a continuous cell-state manifold, use miloR on prespecified neighborhoods. Count cells per independent biological unit in each neighborhood, model the donor-level design and exposure, and account for overlapping neighborhoods when controlling FDR. Check neighborhood construction across batches, sensitivity to graph parameters and cell-state annotation.

Bulk deconvolution estimates mixture fractions conditional on matched tissue, platform, scale and donor-replicated reference signatures. Check missing populations, signature collinearity and held-out donor accuracy. Propagate uncertainty before using estimated fractions as covariates. Distinguish mixture shifts from within-cell-type expression changes.

## Does composition explain a pooled expression change?

In E2, save per-unit state counts, denominators and mean expression on a common scale. Use a fixed state definition across the endpoints, and measure the outcome using genes outside the panel defining the states. For equal-unit estimates, give each contributing unit equal total weight and distribute it across that unit's cells. Derive both state fractions and state means from those weights. If only captures are available, label the weighting descriptive. Tabulate support in each state at both endpoints, the fraction of each endpoint covered and any excluded states.

On shared states, renormalize the state fractions within each endpoint. Let `p0, p1` be their fractions and `m0, m1` their mean expression using the same weights throughout. The composition contribution is `sum((p1 - p0) * (m0 + m1) / 2)`. The within-state contribution is `sum((p0 + p1) * (m1 - m0) / 2)`. Check that the two sum to the change in the weighted mean on this shared support. Missing states have unknown means. Sparse overlap may leave most of the original change unexplained.

Inspect the composition stacked bar alongside a `diverging_bar` of both signed contributions by population. Check the plotted values with `query_artifact_table`. At E3 repeat with an alternative annotation, finer bins or different score thresholds, then examine depth/retention restrictions and leave-one-unit-out influence. State which contributions persist, shrink or reverse and which comparisons remain too sparse. If a bulk reference only estimates fractions, report those estimates and leave within-state expression unresolved.
