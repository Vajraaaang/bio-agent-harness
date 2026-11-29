# M4-1 bulk RNA-seq verification

## DTU decision

No engine met all four preregistered regime gates. The four methods completed 28,800 study fits on the same 7,200 independent synthetic cohorts. The pilot used 48 separate cohorts. Both protocols were written before their respective fits.

| Regime | Engine | Null type I | Null OFDR | Planted type I | Planted OFDR | Power | Gates missed |
|---|---|---:|---:|---:|---:|---:|---|
| Equal depth | Python beta-binomial QL | 2.46% | 3.50% | 2.11% | 1.92% | 29.00% | null missing 0 gene / 49 transcript estimates, planted missing 0 gene / 27 transcript estimates, power lower bound |
| Equal depth | satuRn | 4.93% | 7.17% | 4.42% | 4.19% | 43.25% | null OFDR upper bound, planted type I upper bound, planted OFDR upper bound, power lower bound |
| Equal depth | DRIMSeq | 4.15% | 11.17% | 3.72% | 7.58% | 51.04% | null missing 105 gene / 3840 transcript estimates, null OFDR upper bound, planted missing 57 gene / 2022 transcript estimates, planted OFDR upper bound, power lower bound |
| Equal depth | edgeR v4 diffSplice | 5.66% | 11.83% | 5.95% | 8.94% | 22.54% | null OFDR upper bound, planted type I upper bound, planted OFDR upper bound, power lower bound |
| 100× depth | Python beta-binomial QL | 1.99% | 0.83% | 1.55% | 0.31% | 27.88% | power lower bound |
| 100× depth | satuRn | 59.00% | 100.00% | 56.33% | 77.43% | 87.96% | null type I upper bound, null OFDR upper bound, planted type I upper bound, planted OFDR upper bound |
| 100× depth | DRIMSeq | 5.70% | 13.08% | 5.58% | 6.78% | 53.58% | null missing 3 gene / 91 transcript estimates, null OFDR upper bound, planted missing 2 gene / 57 transcript estimates, planted type I upper bound, planted OFDR upper bound, power lower bound |
| 100× depth | edgeR v4 diffSplice | 20.04% | 95.67% | 21.53% | 68.25% | 25.08% | null type I upper bound, null OFDR upper bound, planted type I upper bound, planted OFDR upper bound, power lower bound |
| 2–20 isoforms | Python beta-binomial QL | 3.77% | 0.83% | 3.58% | 0.68% | 12.46% | null missing 0 gene / 16 transcript estimates, planted missing 0 gene / 9 transcript estimates, power lower bound |
| 2–20 isoforms | satuRn | 5.06% | 2.75% | 4.78% | 2.70% | 33.96% | planted type I upper bound, power lower bound |
| 2–20 isoforms | DRIMSeq | 5.39% | 13.08% | 5.40% | 8.00% | 36.48% | null missing 140 gene / 3351 transcript estimates, null OFDR upper bound, planted missing 64 gene / 1572 transcript estimates, planted type I upper bound, planted OFDR upper bound, power lower bound |
| 2–20 isoforms | edgeR v4 diffSplice | 6.65% | 24.33% | 7.01% | 11.86% | 13.21% | null type I upper bound, null OFDR upper bound, planted type I upper bound, planted OFDR upper bound, power lower bound |
| Single high-leverage donor | Python beta-binomial QL | 2.31% | 1.25% | 2.01% | 0.64% | 16.04% | null missing 0 gene / 59 transcript estimates, planted missing 0 gene / 32 transcript estimates, power lower bound |
| Single high-leverage donor | satuRn | 31.77% | 58.92% | 26.78% | 25.36% | 45.79% | null type I upper bound, null OFDR upper bound, planted type I upper bound, planted OFDR upper bound, power lower bound |
| Single high-leverage donor | DRIMSeq | 6.20% | 17.25% | 6.26% | 9.42% | 28.17% | null missing 109 gene / 4037 transcript estimates, null type I upper bound, null OFDR upper bound, planted missing 66 gene / 2230 transcript estimates, planted type I upper bound, planted OFDR upper bound, power lower bound |
| Single high-leverage donor | edgeR v4 diffSplice | 12.05% | 55.25% | 13.11% | 49.82% | 13.25% | null type I upper bound, null OFDR upper bound, planted type I upper bound, planted OFDR upper bound, power lower bound |

Type I is the mean study-level fraction of null transcripts with raw p at or below 0.05. OFDR is the mean fraction of screened genes that were truly null or had at least one falsely confirmed transcript. A study with no screened genes contributes zero. Missing estimates remain explicit. Each regime includes 1,200 global-null studies and 600 planted-effect studies, with six independent donors in each arm. The multi-isoform regime covers every integer family size from 2 through 20. The other regimes include 2-, 5-, 10- and 20-transcript genes. The unequal-depth regime deepens one donor in each arm by 100×. The leverage regime deepens a single donor and increases that donor's biological variability. The planted absolute usage change is 0.12.

The frozen rule targets nominal 5% error. It requires a simultaneous upper bound at most 7.5% in null studies and 7.0% in planted studies, complete estimates, and a lower bound of at least 50% for planted transcript power. Error probability 0.025 was divided among 96 method, regime and endpoint comparisons. The protocol uses exact one-sided Clopper–Pearson bounds for global-null family discoveries and predictable plug-in empirical Bernstein bounds for bounded study means. The acquisition ran in batches of 12. An interrupted process resumed from content-bound checkpoints. The final verifier re-read the raw arrays, checked screening and confirmation semantics, and recomputed each score. The 50% power floor and complete-estimate rule are choices in this comparison.

The separate seed-337 regression rejected 15/250 null features at equal depth and 13/250 at 100× depth. The calibration includes low-count genes and conditional, gene-level stage-wise confirmation. The Python implementation uses its existing Shaffer procedure. All three Bioconductor methods used the pinned stageR DTU procedure.

## Replay and runtime

The release JSON retains exact cell counts, valid-study counts, missing estimates, interval endpoints, per-cell roots and per-engine replay evidence. One equal-depth planted sentinel per method was replayed on the primary architecture and the other architecture. An additional replay verified the first null and planted cohort in each of the four regimes. All 32 method-regime-truth checks passed same-architecture identity and cross-architecture tolerances. The remaining cohorts have primary-architecture records. The Python fits ran in the uv-managed Darwin arm64 environment. The R fits used immutable Linux OCI images with satuRn 1.20.0, DRIMSeq 1.40.0, edgeR 4.10.7 and stageR 1.34.0. The source and package identities used by the replay appear in the JSON. The raw checkpoints and original producer are in the accompanying evidence archive, SHA-256 `bb540e8175d6f329b889bf0b574fb97659f5146ac48be4e4145e17c71f14d2dc`.

The CLI provides separate `freeze` and `run` commands. Run `scripts/benchmark_m4_dtu_calibration.py --help` with the project interpreter. To replay retained checkpoints, use the release protocol, a new output path, the two R image IDs from the release JSON, `--checkpoints` pointing to the extracted checkpoint directory, and `--replay-producer` pointing to the archived producer source.

## Research control plane

The mounted Tier 1 catalog contains bulk DTU, junction/LSV splicing, deconvolution, phenotype prediction and the two upstream workflows. The reviewed worker images are listed in `src/devbench/engine/m4_images.py`. Study plans bind the selected engine, input roles and source digests. Direct solver inputs use the existing CSV orientations. The mounted path also accepts H5AD, TSV and Parquet and retains source-to-projection digests. Bounded conversion and solver working-set limits still apply. Receipts retain the permanent clinical release restriction.

The E4 integration test runs the repository's classical baseline and all four DTU engines, retrieves the sealed candidate outputs and checks the evaluator's response to missing DRIMSeq estimates on a separate low-count panel. The external phenotype evaluation checks the biological units, features, cohorts and supplied sites after freezing the development model. The deconvolution donor-deletion intervals describe the available reference donors. They have no calibrated population coverage.

LeafCutter 2.0.3 produced native significance and effect-size tables from 16 synthetic donors. The plain and gzip versions of the same junction counts produced identical arm64 result hashes. Both final images reported the same eight cluster identities and the same discoveries at 0.05. Between images, the largest absolute adjusted-p difference was 0.01208 and the largest raw log10-p difference was 0.01293. These LeafCutter results support L1 execution only. The MAJIQ v2 adapter binds the splice graph and native per-donor builds, then runs ΔPSI quantification and the Voilà TSV export. Its retained receipt records an unavailable licensed runtime. [MAJIQ v2 workflow](https://biociphers.bitbucket.io/majiq/quick.html). For optional images, configure an immutable local image ID using `DEVBENCH_M4_MAJIQ_V2_IMAGE`, `DEVBENCH_M4_RNASEQ_IMAGE` or `DEVBENCH_M4_SCRNASEQ_IMAGE` before starting the daemon.

The upstream adapters pin nf-core/rnaseq 3.28.0 and nf-core/scrnaseq 2.2.0. Bulk provenance keeps direct STAR counts and the Salmon/tximport count-length pair distinct. Single-cell provenance verifies a raw/filtered matrix pair and the pinned chemistry whitelist. Independently supplied called barcodes are required for the alevin-fry projection. Upstream tests exercised engineering fixtures and custody refusal cases. This host lacked admitted single-image installations for those two complete workflows.

## Verification

The acceptance panel passed all 451 tests, including the reviewed OCI path for five research runs, the independent E4 evaluation and the ADR-18/32 regression checks. The repository's pure-Python RNA CI panel passed all 189 tests. The installed-wheel check verified 821 source-bundle files and passed 632 tests with 49 skips. The source bundle limits are 18 MB and 864 files, preserving the release verifier's 40-file headroom. The ADR-18 mirror check explicitly permits the research-only DTU R adapter and continues comparing every historical R script byte for byte.

The unfiltered run recorded 14,146 passes, 142 failures, 4 setup errors and 752 skips. The base checkout reproduced 139 failures and all 4 errors. Two checks saw different revisions of the schema or source bundle during development and passed on the final sources. A third reported an infrastructure failure once and passed when rerun on both the final and base checkouts. Its cause remains unknown. The final focused suite covers the changes made after the unfiltered suite started.

Repository-wide Ruff reported 38,740 findings and mypy reported 415 errors in 16 files. Both diagnostic sets matched the starting revision. The exact commands, counts and log hashes are in `checks.json`. Individual full-suite outcomes and baseline comparisons are in `regression-comparison.tsv`.
