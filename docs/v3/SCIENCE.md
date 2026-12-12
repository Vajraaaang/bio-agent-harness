# Exposure, inference and independent scientific review

[Specification](SPECIFICATION.md) · Sections 11–15 · [Record layouts](CONTRACTS.md) · [Qualification](QUALIFICATION.md)

## 11. Information access and protected evidence

A privacy domain owns a single authoritative history across managed workspaces and studies. Verify relatedness, shared donor, source and intake identity, derivatives, annotations and prior exposure before partitioning. Use curated identifiers, provenance and content similarities to detect potential overlap. A fingerprint mismatch alone cannot prove independence. Quarantine ambiguous links. Keep separated privacy domains physically isolated. Unknown history in another domain excludes a claim of freshness.

### Partition lifecycle

`UNADMITTED → IDENTITY_VERIFIED → PARTITIONED`. Assign whole independent and related units to DISCOVERY or PROTECTED. Freeze that partition before discovery. Only protected evidence can follow `PROTECTED → RESERVED → CONSUMED → DISCLOSED`. CONTAMINATED, UNKNOWN_HISTORY and QUARANTINED preclude protected use. Never restore consumed evidence through copying, withdrawal, a new session, a new study ID or restored backups. Preserve the evidence of prior access even for failed work.

Record the audience, source, purpose, decision, partition closure and time of potential disclosures. Include effects, p-values, counts, abundance, proportions, coordinates, figures, embeddings, learned populations, highly variable genes, inferred trajectories, group-dependent QC, filtering and normalization choices, failures, diagnostics, treatment assignments, timing, progress, size, result IDs, hashes, logs, summaries, previews, exports and API responses.

Track fit and application partitions, parameters, training closure, feature selection, annotation sources, authorized outcome access and estimand compatibility for all learned objects. Test bidirectional influence by perturbing one partition at a time. Disjoint donors do not undo full-data preprocessing. Unknown lineage prohibits confirmation absent a separate valid method-specific argument. Count splitting never creates donors or removes labels learned on unsplit data.

### Monotonic witness and access protocol

Use an independently controlled append-only witness outside workspace rollback authority. An offline witness with equivalent monotonic compare-and-set behavior is acceptable. A second file inside the same restorable workspace is insufficient.

```text
append(intent_id, expected_previous_digest, domain_sequence, event_history_digest,
       execution_root_digest, exposure_registry_digest, decision_budget_digest, intent_digest)
lookup(intent_id)
DURABLE_INTENT → WITNESS_PENDING → WITNESS_CONFIRMED → LOCAL_COMMIT
               → ACCESS_AUTHORIZED → ACCESS_CONSUMED
```

1. Bind scoped revisions, plan, slot, recipient and approved purpose. Establish an immediate barrier, persist the intent and serialize witness appends across the entire domain. Reject concurrent alias consumption and silently rebased authority.
2. Request a monotonic append against the previous verified prefix. Make identical requests idempotent. An uncertain response blocks access. Look up the same ID and verify the signed receipt, prefix and binding before a unique local confirmation. Divergence quarantines the affected history.
3. Record the allocation and partition as consumed **before** mounting protected data for the fenced invocation. Pending cancellation or correction must fence access even during reconciliation. A witnessed spend remains charged. Never refund a completed or uncertain spend. An approved restart reuses the original identity only.
4. Keep committed outputs restricted until any mandatory anchor and audience-specific authorization succeed. Revalidate audience, eligibility and authorization immediately before releasing the first byte. Record potential disclosure before release. Partial transfers and lost replies count as possible exposure. Retries may serve only the same immutable authorized content after revalidation.
5. During outage stop protected operations. Only already exposed, permanently discovery-only work may continue, recording local exposure before release. Reconcile the unanchored tail before restoring wider permissions. Missing tail on restore means unknown history.

Never expose protected assignments through enumerable hashes. Use hiding commitments with secret random opening material and independently verify the opening within the protected service. Agents must have no raw vault access. Until a fixed approved disclosure window, return only neutral preapproved status. Check progress, timing, failure and size channels as well as explicit data outputs. Record limits of protection outside the trusted host.

## 12. Statistical inference policy

| Mode | Permitted work | Authority |
|---|---|---|
| exploratory | Interactive investigation, code, comparisons, alternative hypotheses | L1 biological descriptions and explicitly exploratory estimates |
| benchmark | Comparison against frozen estimand, candidates, parameters, scores, thresholds, exclusions, ties, resource limits and failure/abstention rules | Method evidence within the tested scope only |
| confirmatory | Approved testing on fresh protected evidence | Potential L2 or L3 after applicable qualification and review |

Freeze comparison criteria before results. No preference for existing implementations. Do not reward significance count, retained rows or speed alone. Benchmark ordering, active peer status, signatures and count-split identity supply no blanket exemption from prior exposure.

### Conservative adaptive discovery

A curator registers related decisions in one program. Use integer parts per billion to account for a proposed total allocation of 0.05 (50,000,000 ppb). Before discovery freeze ordered slots, allocations, permitted partitions, adaptation rules and stopping policy. A slot goes from available through reserved to spent and closed. Closure cannot replenish an allocation. Prevent semantic duplicates and alias resets. If scope or independence is unknown, withhold eligibility.

1. Verify and separate discovery and protected biological units.
2. Explore discovery data freely within authorization. Record all attempts, selection decisions and views.
3. After discovery, bind a realized hypothesis family and the exact plan to an unused allowed slot before opening fresh evidence. Verify power, method support, measurement and identity, partition independence and attainable resolution.
4. Obtain current dual approval. Consume the slot through the witness protocol.
5. Execute only the committed procedure, adjust the full family, independently review and preserve outcomes and alternative paths.
6. A new adaptive test requires eligible fresh data and remaining allocation. A deviation after access cannot be repaired by tuning on the protected outcomes.

For slot j, let H be the past permissible information immediately before opening it, including decisions, disclosures, adaptations, budgets and safely available design information. Exclude protected outcomes and the assignment randomness used by the test. Require each true-null component p-value to satisfy `Pr(p ≤ t | H) ≤ t` for all t in [0,1] under named assumptions. With valid within-slot error control and predictable spending, the union bound gives `Pr(any false rejection) ≤ Σ alpha_j ≤ alpha_program`. The argument applies within the auditable program. Empirical calibration alone cannot prove conditional validity for arbitrary selection policies.

### Multiplicity and attainable resolution

Use Holm family-wise error control initially, with a proposed decision cutoff of `0.8 × slot allocation`. The margin is an engineering proposal. The formal bound follows from conditional validity, family control and spending. Include every frozen gene, contrast, population, time and direction hypothesis. Preserve m through filtering and failures, padding missing p-values with one **only inside adjustment**. Report BH q-values across the declared universe on fitted rows, with finite `0 ≤ p ≤ q ≤ 1`. Leave failed reported estimates, p and q missing. Report Holm-adjusted p separately. Ordinary BH after exploration supplies no program-wide guarantee. See [multiple-testing methods](https://stat.ethz.ch/R-manual/R-devel/RHOME/library/stats/html/p.adjust.html).

Before spend, compute attainable rejection thresholds from the actual assignment support and the correction. For eight equally weighted paired flips, the smallest exact one-sided p is 1/256 = 0.00390625. At alpha 0.05 and 20,000 hypotheses the first Holm threshold is 0.04/20,000 = 0.000002. A family with no possible first rejection must abstain or be redesigned while blind. Extra Monte Carlo draws cannot fix finite assignment resolution.

### First eligible biological confirmation procedure

Only a documented design-based test of a specified Fisher sharp null on a precisely defined endpoint may be considered initially. Require valid randomization, no interference under that formulation, and an invariance argument for the complete transformation pipeline under each tested null, including partial nulls. Other genes responding to treatment can change estimated size factors, inclusion or labels. Use admissible outcome-independent offsets and filters, or require independent route-specific justification. Reject response-driven attrition even if the realized matrix has full rank.

Specify blocking, pairing, restricted or unequal assignment law, seed, allowed support, ties and test statistic. Independently reconstruct legal assignments, their probabilities and the complete statistic under each assignment. Recompute assignment-dependent components as required. Prefer exact enumeration with correct mass. For eligible uniform random draws, use a justified finite-sampling rule such as `(1 + number of T_b ≥ T_observed)/(B + 1)`. Never emit zero from a finite random sample. See [Phipson and Smyth](https://pubmed.ncbi.nlm.nih.gov/21044043/).

An accepted result may reject the specified sharp null and describe observed direction. It cannot assert a positive population-average effect, interval, equivalence or signed replication. Model-based RNA-seq approaches remain exploratory pending a separate validity argument and qualification.

### Future replication scope

L3 is disabled pending separate justification, scoped qualification, independent scientific assessment and genuinely independent data. The proposed conservative product rule requires two compatible independent confirmation cohorts. Discovery cannot count as one. Align populations, units, interventions, times, effect scales, orientation, feature namespace, missingness and independence before assessing replication.

For a prespecified direction with valid one-sided component tests of the corresponding composite nulls, use `p_rep = max(p1,p2)`. If both directions are considered, register each as a separate hypothesis in the Holm family, with one directional multiplicity correction. Preserve both cohort effects, supported uncertainty, feature-specific n, group denominators, component p-values, fitted status, missingness, overlap proof, compatibility and replication adjustment. Test no-effect-in-one-cohort and reversed-sign cases. Set-level concordance and meta-analysis cannot establish named-gene replication. See [directional replicability](https://pmc.ncbi.nlm.nih.gov/articles/PMC12959485/).

Absence of significance cannot establish equivalence. A future equivalence route needs a frozen meaningful margin, valid testing procedure and power criterion. Causal interpretation requires verified intervention/assignment, identification assumptions and evidentiary support beyond correlation.

Keep reusable holdouts, adaptive online FDR, sequential e-values, selection after arbitrary filtering, estimated-dispersion count-split exemptions, data-derived latent-population confirmation, autonomous observational causal claims and protected-outcome model selection research-only. Each needs explicit assumptions, reference implementation, simulation plan and failure conditions.

## 13. Method registry and assay rules

See [MethodManifest and FeatureResult](CONTRACTS.md). The registry advertises capabilities. Derive actual eligibility from the realized method, design, source, environment, diagnostic policy and qualification predicate. Method names must identify what ran. Preserve per-feature test, dispersion source, convergence and fallback reasons. A singular solve, exhausted budget or failed estimate cannot produce an apparently successful value because the final iterate is finite.

| Domain | Initial candidates and requirements |
|---|---|
| Bulk | Evaluate [edgeR](https://bioconductor.org/packages/release/bioc/html/edgeR) quasi-likelihood and the legacy NB implementation independently. Require counts, justified normalization, offsets, dispersion diagnostics, sample and feature joins, control-gene/spike-in provenance, explicit contrasts and independent design checks. |
| Continuous and expected abundance | Use documented measurement-specific variance models or separately qualified expected-count procedures. Never restore raw-count status. |
| scRNA and snRNA | Preserve raw layers separately from normalized/integrated representations. Sum via verified donor × condition × time × population membership. Record cells per group and donor, cell recovery, QC attrition, missingness and composition shifts. Require a complete pair of population selectors or explicit all-cell mode. |
| Repeated and multi-sample state | Use paired blocking or evaluate real [dreamlet](https://github.com/GabrielHoffman/dreamlet) and [muscat](https://www.bioconductor.org/packages/release/bioc/html/muscat.html) adapters with appropriate variance components. Explicitly refuse unsupported repeated designs. |
| Integration | Freeze candidate transformations, biological conservation, batch removal, stability, held-out label and collapse assessments. Reject high mixing caused by oversmoothing. |
| Composition | Use explicit mutually exclusive populations and denominators, exclude totals and numeric IDs, verify unique biological units or supported pairing. |
| Spatial | Evaluate section-aware methods including [Squidpy](https://github.com/scverse/squidpy). Partition donor × specimen × section × coordinate frame, verify physical units and transformations, mask gaps, handle disconnected components, normalize exactly once and justify the reference null. Separate within-section association from replicated effects. |
| Multi-cohort | Harmonize genome build, features, scale, estimand and direction. Verify overlap before pooling, preserve cohort designs, report per-feature k, actual fixed/random method, fallbacks, warnings, heterogeneity and sensitivity. Refuse incompatible pooling. |
| Trajectory, programs, networks and communication | Treat collection age as a reference and pseudotime as inferred order. Distinguish association, curated membership, motif enrichment and physical binding. Candidate communication is not proof of a mechanism. |

Candidates are open to evaluation. None earns automatic priority or a tier.

## 14. Independent review

The scientific contract determines probe applicability, thresholds, exclusions and permitted interpretations before outcomes open. No investigator-provided exemption. For each applicable check bind evidence to the exact run and inputs. A required FAIL, MISSING or INCONCLUSIVE blocks promotion. NOT_APPLICABLE requires a policy-derived reason. PASS must cite affirmative evidence.

| Probe | Trigger or required check |
|---|---|
| Leave-one-donor-out | Replicated donor effects. Verify all planned folds and prespecified instability criteria. |
| Depth and batch | Count comparisons, multiple technical groups, nuisance and sensitivity assumptions. |
| Composition and ambient | Cell-state or aggregate claims and applicable droplet assays. |
| Negative controls | Valid controls or justified exchangeability. |
| Annotation and integration | Learned membership, conservation and stability. |
| Spatial | Adjacency and autocorrelation claims. |
| Cohort | Multi-study compatibility, overlap and sensitivity. |
| Measurement | Independently reconcile counts and memberships. |
| Selection | Every inferential promotion, including discarded alternatives. |

Independent verification reconstructs membership sums, source design and contrasts, exclusions, adjustment, legal assignments, solver status, LODO coverage and cohort comparability. Calling the implementation under test as its own oracle is insufficient. Preserve independent assessor identities and evidence.

Review the exact immutable Claim, Aim, Estimand, realization and published result. Reject caller-supplied replacements for claim type, design, diagnostics, evidence or desired tier. A seal requires a current non-stale pass and matching authorizations, dependencies and evidence root. Restrict generated prose to supported statements and label unsupported commentary explicitly. L1 documents custody and exploration. L2 requires quantitative qualification within scope. L3 additionally requires independent scientific assessment and biological replication. A task status never grants a claim tier. `clinical_release_allowed = false` permanently.

## 15. State machines

Separate operational state from scientific state. Preserve V2 E0–E6 and E_ABSTAIN as historical projections only.

- **Aim** moves DRAFT → AUDITED → SCOPED → INVESTIGATING → REVIEW_PENDING → SEALED, ABSTAINED or REVISION_REQUIRED. A revision creates a new immutable aim version. Preserve diagnostic abstentions and withdraw invalidated current seals without rewriting them.
- **Confirmation** moves PROPOSED → ELIGIBILITY_VERIFIED → FROZEN → AWAITING_APPROVAL → AUTHORIZED → SPEND_PENDING → SPENT → EXECUTING → VERIFICATION_PENDING → REVIEW_PENDING → ACCEPTED, VETOED or ABSTAINED. A protected restart after SPENT cannot open a fresh test. Record refusals at any gate and prevent execution until resolved. No outcome-driven retry.
- **Study** derives from all required aims, outstanding operations and current eligibility. IN_PROGRESS means work remains. WAITING_FOR_HUMAN requires a decision. INTERRUPTED requires recovery or reconciliation. PARTIALLY_COMPLETED means some aims remain unresolved. COMPLETED requires valid seals for all required aims. COMPLETED_WITH_ABSTENTIONS requires all terminal and at least one justified abstention. WITHDRAWN marks lost eligibility after completion. Never mark complete with pending continuations or a single sealed aim among unresolved aims.

T00 must fix precedence for simultaneous nonterminal conditions and define materialized transition guards. No client may directly set a derived study outcome.
