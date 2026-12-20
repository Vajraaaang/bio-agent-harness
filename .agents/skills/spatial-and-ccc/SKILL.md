---
name: spatial-and-ccc
description: Evaluate tissue spatial patterns and candidate cell–cell communication using section-aware coordinates, donor replication and curated interactions.
---

# Spatially variable genes and communication

Align raw spot-by-gene counts and physical spatial coordinates cleanly inside H5AD (`obsm["spatial"]`, section/donor metadata in `obs`). Exclude empty spots and construct graphs strictly within donor, tissue section, and concave/alpha-shape tissue boundaries (`build_tissue_graph`, section/component-aware Moran's I, multiplicative CLR).

- **Spatially Variable Genes (`spatial_svg`):** Inspect inputs with `intake_inspect`, optionally filter spots/genes via count-preserving `dataset_transform(operation="qc_filter")` (which preserves `obsm["spatial"]`), freeze parameters via `plan_freeze`, and run `spatial_svg` via `kernel_run` (or OCI-isolated inline Python via `exploratory_run` inside the pinned `python-science` container). Check spatial autocorrelation against library depth (`FP-DEPTH`) and verify replication across independent donors/sections before generalizing across tissues.
- **Cell–Cell Communication (`scrna_ccc`):** Supply validated ligand-receptor pairs (`lr_pairs`), `cell_type_column`, `condition_column`, and `unit_column`. The `scrna_ccc` kernel enforces dual L&R `min_pct_expressed` gating, geometric mean `sqrt(L * R)`, and double-normalization refusal guards. Because curated LR compatibility indicates a candidate hypothesis rather than physical signaling, use `claim_type="cell_communication"` / `"spatial_pattern"` cleanly.

Render interactive section-faceted spatial maps and interaction dotplots/heatmaps with `plot_render` (`spatial_scatter`, `dotplot`, `heatmap`, `scatter`), read back exact coordinates/effects via `query_table`, evaluate donor and depth probes in `critic_review`. Both kernels are limited to L1 execution evidence. Use `purpose="exploratory"` for exploration. Only the confirmatory workflow requires explicit `operator_acknowledged_l1=true` at both fresh `plan_freeze` and `kernel_run`, with dual distinct-signer approvals of that plan and revision at `E5` before execution.
