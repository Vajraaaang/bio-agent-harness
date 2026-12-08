---
name: trajectory-and-programs
description: Assess inferred cell order, expression programs and enrichment against a verified gene universe while bounding regulatory interpretations.
---

# Trajectories, programs and pathways

Treat pseudotime as an inferred ordering and collection age as an observed reference. Freeze lineage/root choices and tested universe definitions before inspecting outcomes. Examine direction, branching, coverage, and donor consistency before pooling.

For downstream transcription factor and pathway activity from a completed DE table, use the registered `pathways_ulm` kernel (`plan_freeze` + `kernel_run(kernel_id="pathways_ulm", parameters={"table_id": ..., "regulon_weights": ...})`), which filters to estimated finite features, preserves tested-universe provenance, and emits finite activity scores and BH-adjusted q-values. For multistep exploratory pseudotime/program workflows, chain `dataset_transform` -> OCI-isolated `exploratory_run` (reading `/inputs/manifest.json` and writing derived CSV/Parquet tables or validated `*.plotly.json` figures to `/outputs`), and use `branch_manage(action="backtrack", ...)` when testing alternative roots, subsets, or lineage definitions.

Distinguish network associations, curated TF-target membership, and motif-hit enrichment (`claim_type="correlative_program"` or `"inferred_pseudotime"` in `aim_propose` / `critic_review`). Because `pathways_ulm` and inferred pseudotime are structurally bounded against causal claims without perturbation evidence, keep causal/direct-binding claims blocked unless supported by perturbation data.

Inspect interactive program trajectories, contrasts, heatmaps, violins, and forest intervals via `plot_render` (`line`, `grouped_bar`, `scatter`, `heatmap`, `violin_kde`, `forest_ci`), verify exact numeric values with `query_table`, run post-fit sensitivity probes (`FP-LODO`, `FP-DEPTH`) in `critic_review`, and bind post-evidence literature links strictly via `literature_search` (`claim` dependency edges only).
