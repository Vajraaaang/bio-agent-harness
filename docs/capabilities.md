# RNA-seq workflows

DevHarness organizes computational RNA-seq across **51 Tier 1 curated kernels** (`A0`–`A2`, `B1`–`B10`, `B12`, `C2`) and a sandboxed **Tier 2** exploratory code lane. Start by identifying the measured features, biological units, and comparison. Use a compatible representation (`COUNT-1` ancestry verified for count-based inference) and retain the origin of design declarations. Cells or libraries from a shared donor contribute observations within that unit; independent donors or specimens supply replication.

| Domain / Class | Kernels & Prerequisites | Analysis and Outputs |
| --- | --- | --- |
| Upstream & QC (`A0`, `A1`, `B2`) | `nfcore_rnaseq`, `nfcore_scrnaseq`, `matrix_audit`, `donor_forensics`, `snrna_droplet_qc`, `scrna_ambient_decontamination`, `scrna_doublets`, `scrna_integrate_qualified`, `scrna_cross_species_integrate`, `scrna_annotate_cells` | Pipeline QC/quantification routes, `COUNT-1` matrix audits, donor-identity forensics, droplet/ambient QC, doublets, qualified integration, and reference cell-type annotation. Droplet QC requires verified raw-droplet provenance. |
| Bulk & pseudobulk DE (`B1`) | `bulk_de`, `bulk_continuous_contrast`, `scrna_pseudobulk_dreamlet`, `scrna_nebula_glmm`, `scrna_clusterde`, `scrna_lemur_de`, `scrna_nb_countsplit` (`edgeR`, `DESeq2`, `limma-voom`, `dreamlet`, `NEBULA`, `ClusterDE`, `LEMUR`, `NB-countsplit`) | Exact-design count-model fits with library-size offsets, dispersion estimation, and BH multiple-testing adjustment after rank and biological-unit checks. |
| Composition & neighborhood DA (`B3`) | `scrna_sccoda`, `scrna_propeller`, `scrna_milo_da`, `scrna_milode`, `scrna_condiments` | Relative compositional effects (`scCODA` with explicit reference type), transformed donor proportions (`propeller`), and overlapping-neighborhood abundance/state tests (`Milo`, `miloDE`, `condiments`). |
| Differential transcript usage & splicing (`B4`) | `bulk_dtu`, `bulk_splicing` (`LeafCutter` container route + pure-Python DTU) | Transcript-proportion and intron-cluster differential splicing tests conditioned on donor replication and junction/transcript support. |
| Trajectories & programs (`B5`, `B6`, `B7`) | `fit_donor_trajectory`, `scrna_cellrank2`, `scrna_palantir`, `scrna_tradeseq`, `scrna_lamian`, `rna_pathway_camera`, `rna_decoupler_consensus`, `rna_scenic_plus`, `network_motif_enrichment`, `network_regulon_enrichment`, `bulk_deconvolution` | Donor-aware pseudotime ordering, branch probabilities, GAM gene dynamics, competitive/consensus gene-set and regulon enrichment against a verified tested universe, and donor-referenced bulk deconvolution. |
| Spatial & cell–cell (`B8`, `B9`) | `spatial_pattern`, `spatial_svg` (`SPARK-X`), `spatial_banksy`, `spatial_deconvolution` (`RCTD`), `spatial_giotto`, `spatial_tissue_graph`, `scrna_ccc`, `scrna_ccc_liana`, `scrna_multinichenet` | `SpatialData` and section-aware spatial variation/domain clustering, spot deconvolution, spatial neighborhoods, and donor-stratified ligand–receptor coexpression (`LIANA`, `MultiNicheNet`). |
| Perturbation, phenotype & exploratory (`B10`, `B12`, `C2`) | `perturbation_response`, `scrna_sceptre`, `scrna_mixscape`, `scrna_cadet`, `scrna_cinema_ot`, `phenotype_prediction`, plus **Tier 2** `tier2_exploratory_code` | Replicate- and negative-control-aware perturbation calibration (`SCEPTRE`, `Mixscape`, `CINEMA-OT`), nested fold-isolated predictive evaluation with independent held-out partitions, and sandboxed exploratory scripting with read-only inputs and immutable plan digests. |

Choose the analysis using the data and question first. For example, pseudobulk
tests within-population expression, while scCODA estimates relative shifts in
population abundance. A design may support one question and need more evidence
for the other. Choice of reference, filtering, and contrasts affects the
interpretation of a fitted result.

The server reports eligibility or the evidence required to continue. A method
can also need a mounted runtime (`--mounted-image-id`), human/Workbench review (`devbench approve`), or a frozen `E4` benchmark basis. [MCP requests](mcp-tools.md) · [Worked single-cell walkthrough](../examples/single-cell-rnaseq/README.md)

DevHarness is scoped to computational RNA-seq research (`clinical_release_allowed = false`). Calibration, reference
comparisons, and review apply to the specific method and data. [Evaluation](evaluation.md)
