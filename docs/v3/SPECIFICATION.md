# DevHarness V3 architecture and implementation specification

**3.0 · Reviewed design R2.1 · 2026-12-12**

Baseline [V2 e37fe04f2e3169d1f20bdc8a87fc2843a867a52e](https://github.com/Vajraaaang/bio-agent-harness/tree/e37fe04f2e3169d1f20bdc8a87fc2843a867a52e). The independent reviews accepted planning within a restricted scope. No V3 implementation, runtime result or scientific qualification follows from that acceptance. `clinical_release_allowed = false` permanently. L4 has no representable state.

## Reading the specification

This file and the linked chapters form one specification. The table maps the numbered R2.1 sections to their repository homes. Normative terms such as *must* and *require* apply to future implementations. Profiles, thresholds, release stages, package names and method candidates are design proposals unless an invariant fixes them. Only a recorded user requirement can establish user prespecification. Use [the project index](README.md) for task dispatch.

| R2.1 sections | Normative material |
|---|---|
| 1–4 | Decisions, research, invariants and ownership below |
| 5–8 | [Entities, scientific input, design compiler, workflows and approvals](CONTRACTS.md) |
| 9–10 | [Events, leases, publication, recovery, branches and invalidation](EXECUTION.md) |
| 11–15 | [Exposure, inference, methods, independent review and scientific state machines](SCIENCE.md) |
| 16–18 | [Compute, Codex CLI, MCP and Companion Studio](OPERATIONS.md) |
| 19–20 | [V2 disposition, migration and compatibility](MIGRATION.md) |
| 21–22 and 24 | [Qualification, public datasets and operational targets](QUALIFICATION.md) |
| 23 | [Adversarial acceptance register](ACCEPTANCE.md) |
| 25 | [Dependency graph, deliverables and task contracts](ROADMAP.md) |
| 26 | [Verification and review workflow](WORKFLOW.md) and [independent gate verdicts](QUALIFICATION.md) |
| 27 | [Review decisions and residual limits](REVIEW.md) |
| 28–29 | Release sequence and end-to-end demonstration below |

## 1. Decision and system boundary

Build a durable scientific investigation system. An investigator can explore, compare methods, branch, fail, resume days later and narrow a claim while preserving three histories.

1. **Computation** describes immutable inputs, operations, attempts, outputs and reusable checkpoints.
2. **Scientific validity** describes current assumptions, units, eligibility, evidence and withdrawals.
3. **Knowledge** describes potential disclosures before each decision. Restoring a checkpoint never removes a disclosure.

For example, after a scientist selects a macrophage subtype from a broad screen, returning to the original counts permits a different computation. A hypothesis chosen from that screen remains selected. Confirming it requires fresh eligible evidence and a valid procedure accounting for the choice.

Replace the scientific decision boundary, process-local scheduling and selection accounting. Preserve useful cryptographic custody and numerical primitives. Qualify statistical methods selectively and redesign both interfaces. Build a small durable local coordinator to own scientific commitments, execution authority and publication. Delegate computations through typed adapters. An individual researcher can explore without a separate distributed orchestration deployment.

### Trust boundary

One authority manages each privacy domain, including related studies, workspaces and sessions. A trusted host administrator enforces process, mount and network isolation. An accountable curator verifies unit identity, relationship and prior use. Independently controlled signing material and monotonic witnesses are outside ordinary workspace rollback and agent authority. Reject writable clones or ambiguous domain overlap for protected testing. Public knowledge, unrecorded analyses and undisclosed sample reuse outside that boundary cannot be inferred away. Unknown exposure blocks fresh confirmation. A malicious host administrator or a false curator declaration is outside the guarantee. Report the boundary and residual side-channel assumptions.

Treat agents, workspace content, free text, uploaded files, remote outputs and tool suggestions as untrusted. Separate the agent view, scientific workers, protected vault, command service, transfer gateway, independent verifier and human signers. Expose only authorized views. No agent can sign, raise its budget, assign a tier, change policy, mount protected inputs or edit history. Use [AGENTS.md](../../AGENTS.md) for repository-wide custody and reporting rules. External anchoring detects divergence from retained evidence. It confers no clinical approval, compliance certification or authenticated legal identity.

## 2. Research basis and boundary of novelty

These references informed the design. They document capabilities and assumptions. No cross-product performance comparison was run. A claim that this entire combination is unique remains uncertain.

| Established reference | Decision for V3 |
|---|---|
| [Nextflow resume](https://docs.seqera.io/nextflow/cache-and-resume) and [Snakemake checkpoints](https://snakemake.readthedocs.io/en/stable/snakefiles/rules.html#data-dependent-conditional-execution) | Retain verified task outputs and allow declared data-dependent expansion. Reuse never grants scientific permission. |
| [AiiDA](https://github.com/aiidateam/aiida-core) and [Temporal durable execution](https://docs.temporal.io/durable-execution) | Persist workflow state, execution history and recoverable side effects. Start with a local coordinator. |
| [GA4GH TES](https://ga4gh.github.io/task-execution-schemas/docs/) and [TESK](https://github.com/elixir-cloud-aai/TESK) | Use an optional standardized batch port, qualifying each deployment separately. |
| [LangGraph checkpoint replay](https://docs.langchain.com/oss/python/langgraph/use-time-travel) and [Gardener](https://aclanthology.org/2026.acl-demo.40/) | Support agent continuation, immutable single-cell snapshots, comparison and branching. |
| [MPDAS](https://github.com/bioinfo-tsukuba/mpdas_paper) and [its workflow study](https://pmc.ncbi.nlm.nih.gov/articles/PMC13730267/) | Represent parallel strategies as independently assessable workflows. |
| [nf-core RNA-seq](https://github.com/nf-core/rnaseq) and [Process Run Crate](https://www.researchobject.org/workflow-run-crate/profiles/process_run_crate/) | Integrate mature preprocessing through controlled adapters and offer interoperable provenance alongside native evidence. |
| [Squair et al.](https://www.nature.com/articles/s41467-021-25960-2), [edgeR](https://bioconductor.org/packages/release/bioc/html/edgeR), [dreamlet](https://www.nature.com/articles/s41467-026-75680-8), [muscat](https://www.bioconductor.org/packages/release/bioc/html/muscat.html) | Validate independent units, evaluate count and repeated-measure models and use realistic multisample simulations. |
| [scIB](https://pmc.ncbi.nlm.nih.gov/articles/PMC8748196/), [latent-variable inference](https://academic.oup.com/biostatistics/article/25/1/270/6893953), [data thinning](https://jmlr.org/papers/volume25/23-0446/23-0446.pdf), [phenotype testing after clustering](https://pmc.ncbi.nlm.nih.gov/articles/PMC13692059/) | Assess biological conservation and track information in labels and learned transforms. Distributional assumptions restrict count-splitting claims. |
| [Adaptive reuse](https://pubmed.ncbi.nlm.nih.gov/26250683/), [directional replicability](https://pmc.ncbi.nlm.nih.gov/articles/PMC12959485/) and [finite permutation p-values](https://pubmed.ncbi.nlm.nih.gov/21044043/) | Limit initial confirmation to protected evidence, account for directions, and respect attainable significance. |
| [OmicsBench preprint](https://arxiv.org/abs/2610.21074) and [Biomni](https://pubmed.ncbi.nlm.nih.gov/42424436/) | Evaluate whole dependent agent trajectories, including recovery and justified restraint. |

**Established work** includes keyed alignment, immutable manifests, idempotent leased tasks, sparse block processing, paired models under appropriate designs, independent conformance tests and preregistered fresh validation.

**Open research** includes validity under unrestricted autonomous adaptation, finding equivalent disclosures across heterogeneous representations, automated equivalence of estimands, semantic propagation of assumption changes across arbitrary workflows and evaluating autonomous scientific judgment. Conservative human decisions, explicit typed dependencies and abstention are the initial controls. Experimental methods cannot bypass them.

## 3. Invariant register

Translate each invariant into relevant compiler checks, storage constraints, runtime admission checks and executable properties. These rules override requests to produce a positive conclusion.

| ID | Invariant |
|---|---|
| SCI-01 | Verify a keyed mapping from every analyzed observation to the measurement it describes. |
| SCI-02 | Distinguish biological units, specimens, libraries, aliquots and cells. |
| SCI-03 | Derive independent sample size from verified identity and experimental design. |
| SCI-04 | COUNT-1 covers every count-contributing ancestor and every parent of a sum. |
| SCI-05 | Numerical compatibility alone cannot establish raw provenance. |
| SCI-06 | Fit the approved, independently verified design realization. |
| SCI-07 | Test only identifiable and estimable contrasts. |
| SCI-08 | Dropping a confounded covariate cannot identify a causal effect. |
| SCI-09 | Distinguish estimated, filtered, failed and unavailable features. |
| SCI-10 | Record training lineage for labels, embeddings, integration and feature selection. |
| SCI-11 | Preserve missing populations and missing measurements separately from observed zeros. |
| SCI-12 | Spots and serial sections do not automatically count as independent replicates. |
| STAT-01 | Bind each inferential hypothesis to an explicit testing family. |
| STAT-02 | Reproduce the full family denominator after filtering or fit failure. |
| STAT-03 | Fitted p-values and BH q-values are finite with `0 ≤ p ≤ q ≤ 1`. |
| STAT-04 | Failed estimates remain missing with diagnostic reasons. |
| STAT-05 | Record method selection and condition interpretation on it. |
| STAT-06 | Unseen validation requires affirmative independence and access evidence. |
| STAT-07 | Apply qualification only within its verified design and estimator regime. |
| STAT-08 | Significance authorizes only the tested interpretation. Direction, practical importance, equivalence and causality need their own evidence. |
| STAT-09 | Retirement, relabeling, copying and session changes cannot upgrade exploratory results. |
| STAT-10 | Missing mandatory diagnostics prevent promotion. |
| CUST-01 | Commit only immutable artifacts with verified provenance. |
| CUST-02 | Create a durable attempt identity before analytical execution. |
| CUST-03 | Preserve failed attempts, abandoned branches and abstentions as history. |
| CUST-04 | Allow at most one successful committed publication per logical task revision. |
| CUST-05 | Expired, superseded or cancelled workers cannot publish eligible outputs. |
| CUST-06 | All computational consumers use the same eligibility decision. |
| CUST-07 | Exposure survives backtracking. |
| CUST-08 | Sign immutable scientific and computational commitments. |
| CUST-09 | Private-offline workspaces prohibit external models and remote compute. |
| CUST-10 | Enforce `clinical_release_allowed = false` permanently. There is no L4. |

## 4. Boundaries and proposed package responsibilities

`custody ← bio ← runtime ← interfaces`. Arrows point toward permitted imports. Layers may import their own public peers and lower layers. Reject cycles including self-loops, upward imports, cross-module private imports, dynamic evasions and production imports from tests, evals, examples, benchmarks, scripts or experiments. Preserve the explicit static export checks in [the architecture tests](../../tests/test_architecture_invariants.py).

| Layer under `src/devharness/` | Proposed modules | Decision owner |
|---|---|---|
| `custody` | canonical, contracts, identity, policy, trust, ledger, objects, graph, exposure, witness, transitions, legacy_v2 | Structural records, immutable bytes, identity and signature integrity, atomic transitions, history and replay. No kernel decisions. |
| `bio` | measurement, design, estimands, methods, qualification, selection, multiplicity, diagnostics, replication, claims, visualization | Measurement admission, unit definition, estimand, statistical applicability and scientific verdicts. Operate on explicit inputs without orchestrator imports. |
| `runtime` | investigations, eligibility, workflows, scheduling, publication, recovery, resources, storage, backends/{local,oci,tes} | Sole command service, current use permission, scheduling, durable ownership, verification orchestration and publication. Compose lower-layer decisions transactionally. |
| `interfaces` | cli, mcp, studio, reporting, export | Authenticated transport, typed requests and projections. No independent policy or estimator implementation. |

Custody stores typed digests for scientific objects without importing their implementing modules. Registry dispatch is explicit. A client may request a decision, never grant it. The project preserves V2 historical readers during replacement.

## 28. Proposed release sequence

| Stage | Required capability | Evidence limit |
|---|---|---|
| V3.0 Alpha | Custody, mapping, compiler and durable local execution | Exploratory L1 |
| V3.0 Beta | Branches, recovery, semantic invalidation, agent handoff, Studio | Reviewed exploration |
| V3.0 | Independently evaluated workflows, scoped method registry and migration | L1 plus only specifically qualified capabilities |
| V3.1 | Protected independent validation and justified fixed designs | Restricted biological L2 only after its gates |
| V3.2 | Expanded method qualification and independently assessed replication | L3 only where demonstrated |
| Research | Advanced adaptive reuse, selective inference and autonomous criticism | Experimental pending independent promotion |

These are capability milestones, with no delivery-date commitments. A disabled feature stays unavailable even in a later release if its gate is incomplete.

## 29. End-to-end demonstration

Prioritize the compiler, durable execution with semantic invalidation, then exposure-aware discovery. Demonstrate a multi-day study that processes multiple real cohorts, compares competing analytical strategies, finds an invalid assumption, restores an earlier clean checkpoint, preserves failures and knowledge, survives a coordinator crash and human delay, processes a metadata correction, refuses contaminated confirmation and publishes an independently assessed conclusion at the supportable ceiling. Record costs, work retained, work repeated, decisions and uncertainty. A correct abstention is an acceptable scientific outcome.
