---
name: trajectory-and-programs
description: Assess inferred cell order, expression programs and enrichment against a verified gene universe while bounding regulatory interpretations.
---

# Trajectories, programs and pathways

Treat pseudotime as an inferred ordering and collection time as an observed reference. Freeze lineage/root choices without target-gene outcomes. Examine direction, branching, coverage and alternative roots within donors before pooling. tradeSeq count smoothers or donor-level splines need library-depth handling, enough independent donors, and evidence distinguishing developmental shifts from composition. Report uncertainty where order or lineage membership is ambiguous.

For cNMF or other gene programs, vary rank and initialization, compare stability across donors and identify batch, depth or composition factors. Test a selected program on independent evidence before elevating the claim.

Bind the source fit, gene IDs, estimable rows, tested-universe checksum, gene-set version, species and mapping policy. ORA draws its foreground from that tested background using a frozen threshold. For `fgsea` or `decoupleR`, rank the full eligible universe without a foreground q cutoff. The score is `math.copysign(-math.log10(max(p, 1e-300)), effect) if effect else 0.0`. Use the retained fitted effect and finite p-value. For example, a negative effect with p = 0.01 gives −2, a zero effect gives 0 and a positive effect with p = 0 gives 300. Exclude failed estimates and record exclusions. decoupleR additionally needs signed, aligned weights. CAMERA needs the matched expression, design and contrast to account for inter-gene correlation.

Distinguish inferred GRN associations, curated TF-target membership and motif-hit enrichment. Each supports a different claim. Causal regulation or direct binding needs independent perturbation or binding evidence.

In E2, compare curated programs with a genome-wide scan on a documented common feature universe. Resolve feature identities across files and record absent features. Use comparable unit-level profiles and a stated detection rule. With three or more ordered stages, record each adjacent signed effect and the endpoint effect. Inspect sustained increases and decreases, peaks, dips and near-flat profiles. A gene peaking in the middle can have nearly equal endpoints. With two groups, timing of a peak remains unresolved.

Check whether the signal follows independent program members, depth, ribosomal expression, mitochondrial content or chemistry. Define any state score once, hold its cut points fixed across groups and use a disjoint gene panel for the outcome. Compare changing state frequencies and within-state profiles using `composition-and-da`. Plot ordered lines by population or shared technical stratum and confirm the underlying support and values with the sidecar. At E3 compare alternative roots or bins, depth/QC restrictions and leave-one-unit-out influence. Report examples of effects that hold, weaken or reverse. Tie an RNA program to the measured transcripts. Use the post-evidence literature comparison to assess how well the observations support a proposed biological function.
