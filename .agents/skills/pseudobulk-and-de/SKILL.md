---
name: pseudobulk-and-de
description: Design and interpret donor-level bulk or pseudobulk differential expression and distinguish selective cluster markers from confirmatory effects.
---

# Differential expression by independent unit

Trace COUNT-1 through every ancestor of every summand back to raw, nonnegative integer counts. Audit a documented layer, transformations and aggregation membership. An integer-valued log2 matrix, rounded normalized abundance or an unknown parent fails COUNT-1. Use the documented continuous scale or abstain when lineage is unresolved.

For pseudobulk, sum counts within each defined cell type and donor–condition combination. For bulk, use the library-to-specimen map. Keep repeated samples paired or modeled within donor. Verify donors per group, residual degrees of freedom, design rank and contrast estimability after exclusions. Cross-tabulate donors, captures, chemistries and flowcells by condition where available. Report which shared strata support each contrast and the profiles lost on restriction. Fully confounded batch and condition require a narrower estimand or new data.

For a governed fit, apply ADR-15 routing using design and panel information before examining outcomes. For fewer than 500 eligible genes use the targeted edgeR v4 policy (TMM, filterByExpr, robust QL, abundance trend disabled). For small balanced or paired designs use edgeR v4 QL with limma-voom sensitivity. Use dreamlet for unbalanced repeated or longitudinal profiles, and limma-voom with quality weights for large or heterogeneous independent-donor cohorts with edgeR sensitivity. Check regime calibration. DESeq2 is a candidate in method comparisons with frozen criteria. Include library-size offsets and dispersion estimation for count models.

Clustering and testing markers on the same observations creates selection bias. Return exploratory rankings without inferential p/q values unless independent held-out data or a calibrated selective procedure such as ClusterDE supports the test. Freeze the tested universe and BH family. After fitting, use leave-one-donor-out (LODO) refits to inspect sign changes, rank stability and single-donor leverage. Report infeasible refits, failed estimates and sensitivity to donor removal, including for negative findings.

In E2, bind the eligible layer, unit mapping and any verified subset. Rank descriptive effects over the common gene universe on the documented scale with explicit detection support, equal-unit weighting where appropriate, and no inferential p/q. Preserve curated markers alongside genes found by the scan. In ordered studies with at least three groups, tabulate adjacent and end-to-end effects so a middle-stage peak survives a near-zero endpoint contrast. Inspect library depth, ribosomal or mitochondrial patterns and variation among units alongside biological programs.

Compare each lead against QC restrictions, shared technical strata and leave-one-unit-out results. Retain the changes in magnitude and sign, the group sizes and infeasible comparisons. If only capture IDs exist, report descriptive capture-deletion leverage. With eligible E5 evidence, inspect the MA or volcano plot and donor-influence intervals, then read the fitted rows behind each figure. Tie each conclusion to the relevant receipt and tested universe.
