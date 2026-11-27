# M2-3 implementation and verification

All reported data are synthetic. The seven Tier 1 kernel IDs continue to issue L1 receipts with clinical release disabled. The registry refuses confirmatory promotion while qualification is incomplete.

## Pseudobulk differential expression

The registered campaign used 48 genes and a fixed seed schedule. Each row below summarizes 1,200 complete-null studies, 600 small-effect studies (absolute log2 fold change 0.35), and 600 moderate-effect studies (absolute log2 fold change 1). Power is the fraction of the eight planted genes called at BH 0.05 with the correct sign. The columns headed U give the one-sided Clopper–Pearson upper bound for any null discovery and the predictable empirical Bernstein upper bounds on mean study FDP for the two planted strata. The B1 family allocated 0.025 across 12 endpoints. No minimum power or joint B1+B3 release criterion was prespecified.

| Design | Null discovery studies | Null U | Small power | Small FDP U | Moderate power | Moderate FDP U |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| S-I | 82/1200 | 0.091776 | 2.0625% | 0.112864 | 67.4167% | 0.073760 |
| S-P | 47/1200 | 0.057983 | 10.0000% | 0.064770 | 99.3958% | 0.060087 |
| P-P | 49/1200 | 0.059960 | 9.8333% | 0.057145 | 99.5208% | 0.056579 |
| unbalanced | 51/1200 | 0.061931 | 10.3750% | 0.065684 | 99.5208% | 0.056841 |

Nine of the twelve error-rate endpoints met their registered bounds. S-I missed all three. Its null any-discovery rate was 6.83%, but the upper confidence bound was 9.18% against the 7.5% ceiling. S-I also missed the planted mean FDP upper bound of 0.07 at both effect sizes. All 9,600 cohorts completed. An independent replay traced the one failed gene estimate to g39 in unbalanced small-effect study 367 (seed 3734303732), leaving 460,799 of 460,800 estimates. Gene-level 95% interval coverage ranged from 95.09% to 96.12% across the twelve strata. All four regimes retain `uncalibrated_L1` in production. The source archive and all 96 per-study metric shards matched the registered hashes; independent recalculation reproduced all twelve bounds to within 3.11×10⁻¹⁵.

The three balanced designs routed to edgeR and the unbalanced repeated-donor design routed to dreamlet. The full campaign used primary fits. The twelve parity fixtures are the first studies of the twelve campaign endpoints and additionally exercised LODO. The 280-study pilot is included once in the full campaign. The campaign predates review changes to covariate encoding and population-pair admission. Its frozen source archive and immutable image are retained. [Campaign protocol](pseudobulk/registered-full-protocol.json), [study metrics and bounds](pseudobulk/full-campaign.json), [architecture replay](pseudobulk/adr16-sentinels.json).

The final reviewed images ran the complete mounted worker 36 times on the twelve sentinel inputs. Arm64 repeated the result, sidecar and summary byte for byte on all twelve. Arm64 versus emulated amd64 passed hybrid equivalence on the primary and sensitivity tables for all twelve. Reviewed arm64 output gene tables also matched the twelve frozen campaign sentinels byte for byte. [Complete-worker replay](pseudobulk/mounted-adr16.json), [review changes and replay evidence](pseudobulk/post-review-replay.json).

In the six-donor outlier fixture the full estimate was +0.284057 (SE 0.215895, BH q 0.561558). Dropping D0 changed the estimate to −0.281991. All six refits completed and only D0 reversed the sign. [Outlier receipt](pseudobulk/donor-outlier.json).

## Neighborhood abundance and expression

| Milo design | Complete-null result | Same architecture | Cross architecture |
| --- | --- | --- | --- |
| Independent QL | 43/1,200 positive studies, U 0.050806 | Passed | Passed |
| Balanced paired QL | 17/1,200 positive studies, U 0.024624 | Passed | Passed |
| Repeated donors, HE-NNLS | Four of four pilot studies had unestimable neighborhoods, conservative U 1 | Passed diagnostic replay | Passed for the all-singular fixture |
| Repeated donors, Fisher | 16 estimates, 12 nonconverged fits in a separate fixture | Passed | Failed 12 numerical checks and one singularity check |

The null endpoint was any neighborhood with Milo spatial FDR ≤0.05, using a 0.025/3 error allocation. The whole Python-and-R worker peaked at 2,263,576,576 bytes (2.108 GiB) for one million cells, 24 donors, k=5, d=3, and prop=0.0001. The graph had 100 neighborhoods. Other graph densities have a 4 GiB worker ceiling and can exhaust it. miloDE matched its separate count artifact to the embedding and checked the retained donor design in each neighborhood. The optional pertpy/PyDESeq2 comparison estimated all 21 neighborhoods in its E4 fixture. [Milo validation and reproducible commands](milo/README.md).

## Composition

The following fits used four independent NumPyro chains, 1,000 warm-up draws and 1,500 retained draws per chain. Both tascCODA reference fits passed. The shared BC node had posterior median 0.9239 and 95% credible interval [0.5985, 1.2042].

| Model and reference | Max rank split R-hat | Min bulk ESS | Min tail ESS | Divergences |
| --- | ---: | ---: | ---: | ---: |
| tascCODA primary | 1.002902 | 2378.24 | 2163.18 | 0 |
| tascCODA alternate | 1.001533 | 2260.05 | 2275.86 | 0 |
| scCODA, target acceptance 0.98 | 1.003990 | 1387.03 | 1356.28 | 8 |
| scCODA, target acceptance 0.999 | 1.003893 | 1111.47 | 1727.47 | 5 |
| scCODA, target acceptance 0.999 with dense mass matrix | 1.006393 | 850.54 | 634.30 | 1 |

All three flat scCODA runs withheld effects. The native propeller fixture estimated a 0.149835 difference for state A on the arcsine-square-root scale (95% CI 0.108260 to 0.191409, BH q 1.5952×10⁻⁶). These are relative proportions of captured and labeled cells. [Composition receipts and interventions](composition/native-probes.json).

## Software verification

AMD64 OCI execution used emulation on the arm64 host. Commands used the managed Python 3.13.18 environment, with no DYLD_LIBRARY_PATH override. The requested statistical pytest run limited BLAS to one thread.

The final requested 13-file command additionally set `DEVBENCH_RNA_KERNEL_TEST_IMAGE=sha256:cf15dbd3a904d471df6c68990057f4ededa6420f9870dc107b61e193e4d2af91` for the historical routed, pathway and scCODA cases. The M2-3 tests automatically selected their own registered wave-three images.

| Check | Observed output |
| --- | --- |
| Final 13-file pytest run with OCI | `140 passed, 1 warning in 344.34s (0:05:44)`; zero skips |
| Ruff check, all 35 changed Python files | `All checks passed!` |
| Ruff format --check | `35 files already formatted` |
| mypy on MCP, daemon and container backend | `Success: no issues found in 42 source files` |
| git diff --check | Exit 0, no output |
| Final synthetic native CLI verification | 7/7 checks passed, protected identity unchanged |
| Fake CLI regression | `107 passed in 47.95s` |
| Source bundle custody | `24 passed`; the final checkout and staged bundle contained the same 789 members |
| Additional wheel regression on the earlier integration snapshot | `632 passed, 49 skipped, 1 warning in 924.04s (0:15:24)` |

The pytest warning concerned upstream AnnData support for zarr v2. The separate wheel run skipped optional host dependencies and image-gated integrations. All M2-3 native methods ran in offline OCI. The final tested image IDs were `sha256:474e7420bf0b30d18ac52d2da51289991838a6d6eae25a36b843257c0b43da60` on arm64 and `sha256:7bfc7549f0161146784e1564dbaa1c19f54d9acf1926eeba2deea992f95a92ed` on amd64.

The daemon startup regression during integration came from the 16 MB source-bundle size limit. The checkout builder and extractor now share a 17 MB limit. Wheel staging also includes the explicitly declared examples package initializer when its source snapshot has no Git metadata.

## Changed files

- `containers/rna-kernel-2.0/Dockerfile.m2-wave3`
- `containers/rna-kernel-2.0/Dockerfile.m2-wave3.dockerignore`
- `containers/rna-kernel-2.0/install-m2-wave3.R`
- `containers/rna-kernel-2.0/m2-wave3-build.md`
- `containers/rna-kernel-2.0/python-m2-wave3.lock`
- `containers/rna-kernel-2.0/r-m2-wave3-sources.lock.json`
- `scripts/source_bundle.py`
- `src/devbench/core/scrna_composition.py`
- `src/devbench/core/scrna_composition_data.py`
- `src/devbench/core/scrna_composition_design.py`
- `src/devbench/core/scrna_composition_solver.py`
- `src/devbench/core/scrna_neighborhood_da.py`
- `src/devbench/engine/mounted_worker_registry.py`
- `src/devbench/engine/tier_a_scrna.py`
- `src/devbench/mcp/planning.py`
- `src/devbench/mcp/registry.py`
- `src/devbench/mcp/registry_execution.py`
- `src/devbench/mcp/registry_m2.py`
- `src/devbench/mcp/registry_m2_b1.py`
- `src/devbench/mcp/registry_m2_wave3.py`
- `src/devbench/mcp/species_scope.py`
- `src/devbench/platform/plugin_workflows.py`
- `src/devharness_controlled/native-kernel-runtime.lock.json`
- `src/devharness_controlled/native_contracts.py`
- `src/devharness_server/r/scrna_dreamlet.R`
- `src/devharness_server/r/scrna_milo.R`
- `src/devharness_server/r/scrna_milo_common.R`
- `src/devharness_server/r/scrna_milode.R`
- `src/devharness_server/r/scrna_nebula_lemur.R`
- `src/devharness_server/r/scrna_propeller.R`
- `src/rna_kernels/m2_contract.py`
- `src/rna_kernels/mounted_m2.py`
- `src/rna_kernels/mounted_milo.py`
- `src/rna_kernels/r/scrna_dreamlet.R`
- `src/rna_kernels/r/scrna_milo.R`
- `src/rna_kernels/r/scrna_milo_common.R`
- `src/rna_kernels/r/scrna_milode.R`
- `src/rna_kernels/r/scrna_nebula_lemur.R`
- `src/rna_kernels/r/scrna_propeller.R`
- `src/rna_kernels/scrna_composition.py`
- `src/rna_kernels/scrna_primary_pseudobulk.py`
- `src/rna_kernels/scrna_propeller.py`
- `src/rna_kernels/scrna_pseudobulk_de.py`
- `tests/m2_wave3_runtime.py`
- `tests/pseudobulk_b1_batch.R`
- `tests/pseudobulk_b1_batch.py`
- `tests/pseudobulk_b1_calibration.py`
- `tests/pseudobulk_b1_full_campaign.py`
- `tests/pseudobulk_b1_mounted_parity.py`
- `tests/test_adr26_milo_da.py`
- `tests/test_m2_3_e2e.py`
- `tests/test_multichain_sccoda_and_propeller.py`
- `tests/test_pseudobulk_dreamlet_lodo.py`
- `validation/m2-3/composition/native-probes.json`
- `validation/m2-3/milo/README.md`
- `validation/m2-3/milo/donor_null.R`
- `validation/m2-3/milo/independent.csv`
- `validation/m2-3/milo/million-cells.json`
- `validation/m2-3/milo/million_cells.py`
- `validation/m2-3/milo/native-method-smokes.json`
- `validation/m2-3/milo/null-independent.json`
- `validation/m2-3/milo/null-paired.json`
- `validation/m2-3/milo/null-repeated.json`
- `validation/m2-3/milo/null-run-provenance.json`
- `validation/m2-3/milo/paired.csv`
- `validation/m2-3/milo/parity-independent.json`
- `validation/m2-3/milo/parity-paired.json`
- `validation/m2-3/milo/parity-repeated_Fisher.json`
- `validation/m2-3/milo/parity-repeated_HE-NNLS.json`
- `validation/m2-3/milo/repeated.csv`
- `validation/m2-3/milo/verify.py`
- `validation/m2-3/pseudobulk/adr16-sentinels.json`
- `validation/m2-3/pseudobulk/donor-outlier.json`
- `validation/m2-3/pseudobulk/full-campaign.json`
- `validation/m2-3/pseudobulk/full-study-metrics.tar.gz`
- `validation/m2-3/pseudobulk/mounted-adr16.json`
- `validation/m2-3/pseudobulk/post-review-replay.json`
- `validation/m2-3/pseudobulk/primary-pilot.json`
- `validation/m2-3/pseudobulk/registered-full-protocol.json`
- `validation/m2-3/pseudobulk/registered-sources.tar.gz`
- `validation/m2-3/verification.md`
