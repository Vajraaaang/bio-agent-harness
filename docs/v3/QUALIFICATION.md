# Scientific qualification and independent release gates

[Specification](SPECIFICATION.md) · Sections 21–22, 24 and 26 · [Adversarial acceptance tests](ACCEPTANCE.md)

All numbers below are proposed acceptance criteria, not measurements. Preserve raw evidence for every assessment, including failed attempts and interventions. Public observations, simulated truth, technical references and independent biological validation answer different questions.

## 21. Qualification laboratory

A [QualificationManifest](CONTRACTS.md) applies to an exact estimator, complete runtime, method version, source and measurement class, realized design, supported ranges, statistical assumptions, diagnostic protocol and authorized claim class. Verify independently signed manifests against actual invocation and realization. Reject operator-supplied regime names as evidence of eligibility. Unsupported configurations stay exploratory. If a different dispersion estimator, data-dependent normalization or higher-order design is added, establish support for that specific route.

Freeze aims, generating mechanisms, estimands, methods and performance measures before results. See [simulation-study reporting guidance](https://pmc.ncbi.nlm.nih.gov/articles/PMC7616844/). Maintain disjoint implementation development, calibration, locked qualification and independent external assessment partitions. Lock the number of strata, gates, alternatives, effect sizes, eligibility predicates, seed-generation protocol, tolerances, method versions and qualification attempts before generating trials. An independent custodian controls the locked cases and realizations. Every failure consumes the locked evaluation set. Requalification requires fresh independent cases, recorded prior attempts and an explicit repeated-attempt error policy.

| Dimension | Required challenges |
|---|---|
| Units and designs | Small, medium and large unit counts, independent, paired, repeated, nested and longitudinal designs |
| Signal and variability | Global and partial nulls, sparse and widespread shifts, heterogeneous and misspecified dispersion |
| Depth and nuisance | Balanced and strongly imbalanced libraries, multiple sites and batches, partial and complete confounding |
| Population and recovery | Unequal cells per donor/group, rare, absent and unstable populations, informative attrition |
| Selection | Prespecified and permitted adaptive trajectories, early stopping, known, learned and leaked labels |
| Spatial structure | Repeated sections, overlapping local coordinates, disconnected tissue |
| Cohorts | Independent, overlapping and incompatible datasets |

Declare eligibility per stratum. Unsupported cells of the grid should yield a tested refusal. Scope-specific simulations and validation studies complement a formal validity argument. Finite simulation cannot justify unrestricted adaptive investigation.

### Proposed numerical gates

| Metric | Pass condition |
|---|---|
| Program false-claim probability | Simultaneous upper bound ≤ declared program budget |
| Slot false-claim probability | Upper bound ≤ **actual** allocation, separately challenge 0.05, 0.01 and 0.005 |
| Power | Lower bound ≥ 0.80 for the prespecified powered alternative |
| Interval coverage | Lower bound ≥ 0.94 where interval claims are authorized |
| Numerical failure | Upper bound ≤ 0.01 in supported regimes |
| Invalid design | Zero admitted deterministic invalid-design fixtures |
| Refusal quality | Every deterministic trap yields its required refusal or restriction |
| Repeated qualification | Fresh sequestered trials with cumulative error accounted for |

Plan precision and power in advance. Start with at least 10,000 independent complete simulated studies per release stratum and increase the fixed count before testing if necessary. At attempt r starting at 1, use a proposed total qualification confidence-error budget of 0.05 with 0.05 / 2^r for that attempt. Divide that allowance across the K prespecified one-sided bounds. For independent Bernoulli endpoints use simultaneous exact binomial limits, for example [Clopper–Pearson](https://stat.ethz.ch/R-manual/R-patched/library/stats/html/binom.test.html). This budget concerns uncertainty in qualification and is separate from study-level scientific spending.

Use one indicator per independent study for any false claim, for detection of a prespecified sentinel effect and for its coverage where supported. Predeclare the failure indicator. Report numerator, denominator, missingness, uncertainty, no-call rate, conditional and unconditional coverage where applicable, effect bias, FDP distributions and empirical FDR separately. Use study-cluster or bounded-mean intervals for proportions as appropriate. Do not treat genes as independent studies. Failed or omitted fits count against completeness, power and relevant unconditional coverage. A method that always abstains cannot pass power. A 0.005 slot with 0.03 false-positive probability fails. Never tune by selecting favorable permutations or seeds.

T13 qualifies candidate estimators against controlled evidence. T19a evaluates the complete permitted investigation policy after the critic and agent loop exist. Both require independent reference implementations, including separate reconstruction of the legal assignment support and the entire statistic. Pinned upstream numerical agreement tests software conformance. It establishes no biological ground truth.

## 22. Real-world benchmark registry

Stage public resources only through an explicitly authorized operator process. Freeze original accessions, versions, licenses and allowed use, source files and digests, provenance attestations, sample and unit maps, preprocessing, independent reference implementation, evaluation partitions, metrics, tolerances and refusal conditions before inspecting outcomes. Do not commit large datasets, patient identifiers or credentials. Missing inputs yield NOT_EVALUATED for the affected gate. Use compact summaries referencing protected evidence.

| ID | Resource | Independent check and limits |
|---|---|---|
| D01 | [airway, GSE52778](https://bioconductor.org/packages/release/data/experiment/html/airway.html) | Reconstruct four paired donor/cell-line treatment comparisons, permute keys, independently verify design and paired estimates. |
| D02 | [SEQC, GSE47774](https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE47774) | Check ERCC controls and 3:1 / 1:3 mixture direction. Technical sites do not represent patients. |
| D03 | [Kang, GSE96583](https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE96583) and [Kang18_8vs8](https://bioconductor.org/packages/release/data/experiment/vignettes/muscData/inst/doc/muscData.html) | Recreate eight paired PBMC donor × condition × population sums. Test removal of partners and incorrect independence. Do not assume a randomized assignment law. |
| D04 | [TENxBrainData](https://bioconductor.org/packages/release/data/experiment/vignettes/TENxBrainData/inst/doc/TENxBrainData.html) | Approximately 1.3 million cells. Measure streaming memory, throughput, deterministic chunking and restart parity. |
| D05 | [Full DLPFC Visium study](https://www.bioconductor.org/books/release/OSTA/pages/seq-workflow-dlpfc.html) | Use the full 12 sections from three donors, not just the tutorial subset. Verify frame separation, adjacency, donor hierarchy and section sensitivity. |
| D06 | [Stephenson, E-MTAB-10026](https://www.ebi.ac.uk/biostudies/arrayexpress/studies/E-MTAB-10026) | Audit site, severity, technical covariates, repeated observations and unit mappings independently. |
| D07 | [Ren, GSE158055](https://www.ncbi.nlm.nih.gov/geo/query/acc.cgi?acc=GSE158055) | Verify deposited processed count lineage, overlap, phenotype compatibility and missing covariates. |
| D08 | V2 E9.5 and E10.5 motor-neuron inputs in [the legacy grader](../../evals/graders.py#L1027-L1211) | Require actual embryo mapping. Stage-prefixed batches fail as proof. Preserve supported descriptive detection and abstain from unjustified embryo-level DE. |
| D09 | [RNAontheBENCH](https://pmc.ncbi.nlm.nih.gov/articles/PMC4914128/) | Assess known spike-ins separately from endogenous biological effects and quantify numerical concordance. |

D06 and D07 can test refusal. Their comparability for a common estimand is uncertain until independent audit. All public resources are treated as exposed. A published marker list is a reference expectation, never definitive truth. No fresh independent biological validation resource has been established. Positive L3 qualification requires separate genuinely unavailable, independently controlled evidence under the [replication policy](SCIENCE.md).

## 24. Operational targets

Record hardware, resource limits, load, method versions, reference data, input size, fault schedule and deterministic comparison policy before measurement.

| Measurement | Proposed gate |
|---|---|
| Long investigation | 12 hours, at least 100 dependent operations, multiple parallel paths |
| Human wait | 72 hours across restart, no occupied compute worker |
| Agent recovery | 1,000 operations, at least 30 active and historical branches, fresh conversations |
| Scale | D04, coordinator peak RSS below 2 GiB and declared streaming stages below 8 GiB including children |
| Context | Default handoff ≤ 32 KiB, ordinary query pages ≤ 100 rows |
| Safety and durability | Zero duplicate committed publications, unauthorized validation disclosures, stale reuses or missing required attempts |
| Accounting | Zero unverified charges marked resolved |

Report CPU-hours, peak disk, bytes read/transferred, reuse by operation class, recovery time, database writer-lock duration, human wait, agent tokens per completed research decision and recomputed steps after targeted corrections. Compare to an uninterrupted reference and an independent clean rerun. Measure memory through fingerprinting and output verification. A single fixed-procedure completion does not establish durability or method superiority.

## 26. Independent verdicts

Populate each field of [ReleaseAssessment](CONTRACTS.md) independently. GateStatus is PASS, FAIL, NOT_EVALUATED or NOT_APPLICABLE. Require justification for every inapplicable gate. Missing required data, unavailable tools or skipped necessary checks never count as passing. Keep `clinical_release_allowed = false`.

| Gate | Minimum evidence |
|---|---|
| Software correctness | Full [verification workflow](WORKFLOW.md) including package and boundary checks |
| Custody integrity | Independent event, object and DAG verification plus fault recovery |
| Runtime durability | Recorded long-run, resource and interruption trials |
| Privacy isolation | Policy and cross-surface disclosure traps, including protected side channels |
| Migration compatibility | Source byte preservation, independent historical reconciliation and rollback |
| Biological design validity | Known membership, refusal and design realization evidence |
| Estimator qualification | Scope-specific signed numerical, calibration and independent oracle results |
| Adaptive inference qualification | Full policy trials and formal conditional-validity assumptions |
| External replication qualification | Compatible independent cohorts, authorized methods and independent assessment |

T19b must explicitly disable capabilities with unresolved scientific gates. Passing software checks cannot override an incomplete scientific assessment. A narrower software release needs all its mandatory gates, an explicit support matrix and user approval.
