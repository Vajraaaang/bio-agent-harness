# Independent design review and release conditions

[Specification](SPECIFICATION.md) · Section 27

The first complete V3 design (R1) was rejected by separate architectural and statistical AI reviewers. The revised architecture received conditional design acceptance. The final scientific review accepted R2.1 for planning within a deliberately restricted scope. These are design challenges, without external peer review, clinical validation, implementation qualification or empirical results. Future PRs require fresh independent review.

## Architecture findings incorporated

| Counterexample | Normative resolution | Tests |
|---|---|---|
| Witness commits while coordinator loses reply | Serialized domain-wide intent, idempotent compare-and-set, reconcile by intent before mounting, no refunds | A23, A24 |
| Stale worker returns after replacement, cancellation or correction | Compare epoch, generation, attempt, token, lease, dependency versions and eligibility in publication transaction | A15, A16, A28 |
| Future predecessor digests are unknowable at approval | Signed deterministic template, resolved invocation, independent realization and port checks | A03, A25 |
| Errors, progress, IDs, timing or hashes reveal outcomes | Protected OS boundary and neutral projections. Reauthorize immediately before first byte, preserve partial exposure and immutable payload on retry | A26, A37 |
| Legitimate spend invalidates its own global-head approval | Sign scoped revisions, intent and witnessed prefix, verify successor and renewal without new budget | A27 |
| Existing siblings already inherited bad data | Distinguish branch abandonment from global correction. Fence before closure | A07, A28 |
| Paid task acceptance uncertain | Independent provider reconciliation, cancellation, termination and cost evidence, no blind retry | A29 |
| Migration or validation runs before its prerequisite | T04 follows T02/T03. T13 scopes estimator qualification. T19a follows review and agent integration, then T19b | M01, M02, A22 |
| Rollback during witness outage | No new protected operations. Permanently discovery-only work with local logging, lost tails quarantined | A38 |

## Scientific findings incorporated

| Counterexample | Normative resolution | Tests |
|---|---|---|
| Disjoint donors share labels, weights or feature selection | Trace training and application closure in both directions | A11, A30 |
| New study or rephrased question resets access | Curator-defined program, non-resettable slots and fresh evidence | A06, A24 |
| A frozen exclusion rule selects on responses | Admit only justified filters, verify attrition, pairing and partial-null invariance | A02, A31, A33 |
| Small slot benefits from permissive global tolerance | Slot-specific bound and actual program budget, independent simulations and formal validity | A32 |
| A sharp-null rejection becomes a population-direction claim | Reject only the specified sharp null. Descriptive direction, no interval or equivalence authority | A05, A34 |
| Coordinated changes affect otherwise null genes | Require endpoint-specific transformation invariance and justified nuisance handling | A33 |
| Correlated genes or selective abstention inflate accuracy | Study-level endpoints, complete denominators, power and coverage, fresh locked trials | A12, A36 |
| Computation cannot reach the multiplicity threshold | Blind attainable-resolution check against true assignment support | A35 |
| Public cohorts or table concordance substitute for validation | Treat public data as exposed. Require independent controlled evidence and supported directional hypotheses | A10, S02 |
| Digest reveals an enumerable randomization | Protected opening material and hiding commitments, independent reconstruction of legal assignments and the statistic | A37 |

## Remaining conditions

The host, curator and signer assumptions in [the threat boundary](SPECIFICATION.md) must be explicit. The eligible context, assignment mechanism and previous knowledge must be documented for every protected test. The witness cannot share ordinary rollback authority. Runtime correctness, biological L2, directional claims, interval and equivalence claims, adaptive reuse and L3 remain unverified. Keep the corresponding capabilities disabled until independently qualified. Clinical release remains permanently prohibited.

T00 converts reviewed design sketches into unambiguous contracts and records unresolved choices explicitly. Changes to scientific scope, evidence ceilings, authorization or state semantics require a documented decision, impact analysis, updated acceptance cases and independent review before adoption.
