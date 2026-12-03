---
name: scrna-snrna-qc-integration
description: Assess droplet and nucleus quality, donor identity and integration choices before downstream single-cell inference.
---

# Capture, identity and integration QC

Map cells to capture, donor or specimen, library chemistry and flowcell where known. Record the assay and sequencing reference. Distinguish independently verified donor identities from capture labels. Preserve raw droplets, filtered counts, normalized expression and latent coordinates as distinct representations. Compare per-capture depth, complexity, ambient signal and retained fractions by condition before selecting exclusions.

- CellBender and SoupX need evidence about the ambient pool. Check for an unfiltered droplet matrix and matching features/barcodes. Preserve estimated ambient fractions, removed signal and the original counts. If empty droplets are missing, record the resulting uncertainty and assess sensitivity to ambient markers.
- For snRNA, document whether introns were counted, nuclear complexity and library size. Check genomic feature IDs and annotation before using mitochondrial fractions. If mito symbols are absent, report the metric as unavailable and record the features tested. Avoid thresholds transferred from whole cells without assay-specific evidence.
- Run scDblFinder or Scrublet by capture, matching loading rate and sample multiplexing. Retain scores, call thresholds and borderline cells for sensitivity analyses. With authorized, locally staged SNP evidence, compare souporcell or Vireo assignments to independently documented donor identities. Flag mixed, swapped or unresolved assignments before pseudobulk.
- Compare an unintegrated baseline and candidate integrations under the same feature and cell selection. Use scib-metrics to assess both batch mixing and biological conservation within comparable cell types. Inspect donor-level effects, rare type retention and stability. When batch and condition coincide, integrated proximity cannot establish an adjusted condition effect.

Discover available implementations with `list_kernels_and_methods`. Bind the selected cell set, parameters, diagnostic plots and alternatives to a receipt. Keep inference on an eligible measurement layer.

In E2, cross-tabulate stage or condition against capture, donor, chemistry and flowcell. Compare the design rank with and without the condition term and check the requested contrast. Show which strata span both endpoints and how much of each population they cover. If a condition occurs only under one chemistry, the shared-chemistry analysis describes that restricted population. Keep independently fitted embeddings in their original frames.

Save a filtered H5AD, per-capture retention counts and complexity summaries. Query the numerators and denominators behind the stacked bar and QC distributions. Bind the filtered artifact into the next plan. At E3 compare a depth/QC restriction, leave-one-capture-out leverage and alternative identity calls, including stricter marker thresholds or individual versus consensus labels. Use a faceted plot on shared axes to see which cell types disappear or retain a signal across comparable strata. Show how much support a rare population loses before interpreting a changed effect.
