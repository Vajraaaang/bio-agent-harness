# M2-4 verification

The public MCP freezes the analysis plan, stages digest-bound inputs, launches an offline worker and verifies its result and plot data before publishing the receipt. All wave-four receipts retain L1 execution evidence and prohibit clinical release. The SCEPTRE calibration below applies to the measured synthetic screen.

## Synthetic SCEPTRE screen

The fixture contains 1,600 cells, 48 measured genes, six donors, eight non-targeting guides and a planted knockdown. The data seed is 20261127 and the solver seed is 0. SCEPTRE 0.99.0 fitted the raw guide and RNA measurements in the arm64 worker with two CPUs and 4 GiB of memory. The batch-adjusted low-MOI and omitted-batch fits use the same cells and guide assignments.

| Screen | Rejections at 0.05 | Empirical rate | Lambda | NTC gate |
|---|---:|---:|---:|---|
| Low MOI, observed batch adjusted | 16/256 | 0.062500 | 1.066929 | `calibrated` |
| Low MOI, batch omitted | 24/256 | 0.093750 | 1.417596 | `miscalibrated_inflated` |
| Low MOI, confounded NTC assignments | 256/256 | 1.000000 | 213.958867 | `miscalibrated_inflated` |
| High MOI | 9/256 | 0.035156 | 0.659118 | `calibrated` |

The batch-adjusted planted effect was −2.775751 log₂ fold change with p = q = 5.4718764 × 10⁻⁷⁴. The 256 guide–response pairs share cells, guides and genes. The binomial reference and QQ diagnostics describe this screen. Independent replication, general null-FDR calibration and clinical validation remain open. Request hashes, result hashes, QQ values, the planned covariates and gate decisions are in `sceptre-ntc.json`.

## P1 registry inventory

The contract enumerates 30 mounted operations from the four M2 waves and the three pathway/enrichment routes. It checks each entry against the public 13-tool catalog, its input representations, permitted image digests and companion schema. Each wave-four operation also has a live submission through the MCP on synthetic data.

| Axis | Registered operations |
|---|---|
| A1 | `donor_forensics` |
| A2 | `snrna_droplet_qc`, `scrna_ambient_decontamination`, `scrna_doublets` |
| B1 | `scrna_pseudobulk_dreamlet`, `scrna_nebula_glmm`, `scrna_lemur_de` |
| B2 | `scrna_nb_countsplit`, `scrna_annotate_cells`, `scrna_clusterde`, `scrna_cadet` |
| B3 | `scrna_milo_da`, `scrna_milode`, `scrna_sccoda`, `scrna_propeller` |
| B5 | `rna_scenic_plus`, `rna_decoupler_consensus`, `network_motif_enrichment`, `network_regulon_enrichment`, `rna_pathway_camera` |
| B6 | `fit_donor_trajectory`, `scrna_cellrank2`, `scrna_lamian`, `scrna_condiments`, `scrna_tradeseq`, `scrna_palantir` |
| B7 | `scrna_integrate_qualified`, `scrna_cross_species_integrate` |
| B9 | `scrna_ccc_liana`, `scrna_multinichenet` |
| B10 | `scrna_sceptre`, `scrna_mixscape`, `scrna_cinema_ot` |

## Runtime pins

* Linux arm64 wave-four worker `sha256:91580b57f331b249ad0d0bc20ec861e350f9f657147999e2e469d93c1d930845`.
* Linux amd64 SCENIC+ worker `sha256:f154d7a50b3d9b5d23c3a5d43f5a1b5543c11546f484844ae928f42be45f1f8c`. The MCP launches its separate Python 3.11 interpreter.

## Verification outputs

| Check | Observed result |
|---|---|
| Requested 15-file pytest selection in the worktree venv, four BLAS thread limits set to 1, DYLD_LIBRARY_PATH unset | `144 passed, 15 skipped, 1 warning in 291.44s (0:04:51)` |
| Previous-tier selector run with the available routed arm64 image, covering donor trajectory, pathways and the MCP kernel registry | `30 passed, 1 warning in 38.58s` |
| M2-1, M2-2 and M2-3 MCP end-to-end regressions | `46 passed, 8 warnings in 222.45s (0:03:42)` |
| Core scientific boundary, MCP resilience, cross-architecture contract and bulk routing regressions | `112 passed in 20.69s` |
| Ruff on every changed Python file | `All checks passed!` |
| Ruff formatting | `42 files already formatted` |
| Requested mypy scope | `Success: no issues found in 43 source files` |
| Whitespace and ADR-18 mirrors | `git diff --check` produced no output. All three R script pairs matched byte-for-byte. |
| Post-correction native CellRank2 MCP test | `1 passed, 1 warning in 20.70s` |
| Controlled synthetic verification | Count and continuous repeats matched, audit checks passed and both R reference runs completed. |

All 17 wave-four MCP integration cases passed. The positive solver tests used the locally installed, pinned images. The four direct SCEPTRE panels and two pertpy cases also ran native packages in offline containers. Mocked discovery or simulated outputs contributed no numerical calibration evidence. Four tests in the default selection skipped host-only imports or local interpreter/library checks. The live MCP tests exercised those same four methods. Eleven earlier integration tests skipped an unset image selector. The separate selector run exercised them. The single warning in the requested selection was AnnData's upstream Zarr v2 deprecation.

The independent custody review rechecked the miscalibrated-screen E2 downgrade, downstream velocity restrictions, tampered sidecar rejection, and successful standalone and staged enrichment from verified DE. The public CellRank E2E checks both artifact restrictions and the sealed manifest.

An additional legacy stdio matrix-audit test, `test_stdio_explicit_files_outside_input_root`, returned `local_workflow_unavailable` on both this worktree and the unmodified base. It remains an existing limitation outside the required test selection.

The inherited M2-3 S-I pseudobulk regime remains outside the registered qualification bounds. Its null upper bound was 0.091776 against 0.075, and both planted-effect FDP bounds missed. The M2-4 closeout covers the registry and guardrail criteria in M2 #1 and #5. See `validation/m2-3/verification.md` for the prior campaign.

## Changed files

Paths are relative to the repository root.

```text
containers/rna-kernel-2.0/Dockerfile.m2-wave4
containers/rna-kernel-2.0/Dockerfile.m2-wave4-scenic
containers/rna-kernel-2.0/Dockerfile.m2-wave4-scenic.dockerignore
containers/rna-kernel-2.0/Dockerfile.m2-wave4.dockerignore
containers/rna-kernel-2.0/install-m2-wave4.R
containers/rna-kernel-2.0/m2-wave4-build.md
containers/rna-kernel-2.0/python-m2-wave4-arm64.lock
containers/rna-kernel-2.0/r-m2-wave4-sources.lock.json
src/devbench/core/perturbation_analysis.py
src/devbench/core/rna_pathway_analysis.py
src/devbench/core/scrna_ccc.py
src/devbench/core/scrna_donor_trajectory.py
src/devbench/engine/mounted_worker_registry.py
src/devbench/engine/tier_a_pathways.py
src/devbench/mcp/context.py
src/devbench/mcp/execution.py
src/devbench/mcp/planning.py
src/devbench/mcp/plot_sidecars.py
src/devbench/mcp/receipts.py
src/devbench/mcp/registry.py
src/devbench/mcp/registry_execution.py
src/devbench/mcp/registry_m2.py
src/devbench/mcp/registry_m2_wave4.py
src/devbench/mcp/registry_promotions.py
src/devbench/mcp/schemas.py
src/devbench/platform/plugin_workflows.py
src/devbench/study/biology_tools_singlecell.py
src/devharness_controlled/native-kernel-runtime.lock.json
src/devharness_controlled/native_contracts.py
src/devharness_server/dispatcher.py
src/devharness_server/enrichment_custody.py
src/devharness_server/r/scrna_multinichenet.R
src/devharness_server/r/scrna_sceptre.R
src/devharness_server/r/scrna_trajectories.R
src/devharness_server/server.py
src/devharness_server/tools_network.py
src/devharness_server/tools_rna_pathways.py
src/rna_kernels/m2_contract.py
src/rna_kernels/mounted_m2.py
src/rna_kernels/network.py
src/rna_kernels/pathways.py
src/rna_kernels/r/scrna_multinichenet.R
src/rna_kernels/r/scrna_sceptre.R
src/rna_kernels/r/scrna_trajectories.R
src/rna_kernels/scenicplus_driver.py
src/rna_kernels/scrna_ccc_liana.py
src/rna_kernels/scrna_perturbation.py
src/rna_kernels/scrna_trajectories.py
tests/test_biology_advanced.py
tests/test_biology_singlecell_tools.py
tests/test_m2_4_e2e.py
tests/test_m2_zero_stranded_kernels.py
tests/test_mcp_kernel_registry.py
tests/test_pathways_decoupler_ccc_liana.py
tests/test_perturbation_sceptre_ntc.py
tests/test_plugin_mcp_server.py
tests/test_trajectories_and_velocity_gate.py
validation/m2-4/sceptre-ntc.json
validation/m2-4/verification.md
```
