# T12c · Independent cohort synthesis

## Frozen development protocol

The proof version below records the original fixture baseline. Current use
requires fresh [T06 proof 4](../T06/README.md#revision-4-migration) with
verified logical types, updated downstream identities and renewed eligibility.
Preserve historical inputs, attempts, exposure and spend.

Base 6064dca16cf643ca1ffcc37646ae94f6839c10b8, R2.1, T00 revision 1,
T03 identity and trust, T06 proof 3, T07 design inputs 1. See the
[assignment](../../handoffs/T12c.md) and [science policy](../../SCIENCE.md).
The choices below are engineering decisions for public synthetic software
fixtures. No user-prespecified research parameters or biological validation.

Before results, freeze an exact signed identity mapping, ordered roster,
feature union, T07 design and target per study, external pair if any,
estimator and two-study policy. Require the same estimand, population,
unit, tissue, observed time, assay, scale, namespace, genome build, exposure,
arms, direction and assumptions. Accept exact identifiers and sign +1 only.
Refuse unknowns, sign inversions, crosswalks, incompatible adjustment,
discovery as an external component, outcome selection, shared donors under
aliases, relatives, roots or learned influences and cloned effect tables.
Require affirmative current curated evidence in addition to collision
checks. No claim of freshness. Keep missing measurements, absent populations,
filtering, failures and observed zeros distinct. Retain the complete axis
for every adjustment. Incomplete or contradictory submitted tables fail.

### Candidate methods

Use prespecified inverse sampling variance weighting of natural log rate
ratios. Assume independent studies with comparable estimates, fixed external
exposures, reliable positive standard errors, approximately normal component
Wald statistics and ignorable missing studies. These are working assumptions.
Biased selection, correlated estimates or different estimands invalidate this
interpretation. Do not choose a model by significance or heterogeneity.

* Fixed common effect uses weights 1/v, v = SE², weighted mean b and
  SE = sqrt(1/sum(w)). Use the standard normal reference.
* For exchangeable effects and at least three contributors use
  DerSimonian–Laird moments. With Q = sum(w (y−b)²), d = k−1 and
  C = sum(w) − sum(w²)/sum(w), tau² = max(0,(Q−d)/C).
  Refit with weights 1/(v+tau²). Use modified Hartung–Knapp uncertainty
  sqrt(max(1,Q_random/d)/sum(w_random)) and Student t with d degrees
  of freedom. Report the floor, Q, d, I² = max(0,1−d/Q) (zero for Q=0)
  and tau² when estimated. This closed form allows exact arithmetic before
  conversion. DL can underestimate heterogeneity with few studies. REML
  would need an independently checked optimizer and boundary handling.
  Equal weights discard known precision, and Fisher combination has no
  pooled effect. Correlated-study models need covariance evidence.
* Two contributors always get a warning. A fixed plan stays fixed. A random
  plan with no fallback abstains at k=2. Only an explicit prior declaration
  permits fixed-effect sensitivity at k=2. Fewer than two never fit.
  Record actual method, pivot, fallback, uncertainty, reasons and all
  included and missing studies for each feature. Use the registered tail
  for p, two-sided 95% working intervals for diagnostics. Preserve failed
  arithmetic as missing. No numerical rescue or post hoc estimator.
  Compute leave-one-study-out diagnostics by the same rule. Show missing
  folds, insufficient k and changed signs. No automatic assessment.
* Keep descriptive sign counts, pooled estimates and per-feature external
  evidence separate. Only a specified pair of external software fixtures
  with identical one-sided composite nulls gets exploratory max(p1,p2)
  arithmetic. No directional conversion of two-sided tests. Missing
  components stay missing. Adjust BH and Holm separately over each entire
  frozen family with ones only inside adjustment. No threshold or finding.
  Two directions would require a larger family and are unsupported here.

### Independent expectations before execution

* A14g. For y=(1,3), SE=(1,2) expect b=7/5, variance 4/5, Q=4/5 and
  I²=0. For y=(−2,0,2), all SE=1 expect Q=8, DL tau²=3, b=0 and
  modified variance 4/3. Recompute weighted moment identities independently
  by pairwise differences. Check both the two-study normal and df=2 t
  reference with analytic probabilities and quantiles. Compare to absolute
  and relative 1e−10, exact IDs, statuses, fold sets and k. Enumerate
  missing-study masks independently from source fixtures. Include k=0,1,
  ties, heterogeneity, sign flips, underflow and explicit fallback refusal.
* A10. Five matching signs with external p=(.04,.04,.40,.40,.40)
  and smaller partner values yield first BH .10 and Holm .20 for the
  one-sided pair. Withhold every gene. Also check a small maximum,
  zero and opposite effects, absent components and post-selection.
* A14f. Rebuild T07 over real disposable T06 intakes and compare exact
  current identity, signed mapping and design. Independently perturb
  scientific fields, ancestry, aliases, prior evidence, content and order.
  Expect a typed refusal before pooling on any incompatible input.
  Retain all failures and reproduce valid runs without custody writes.
  No access, scheduling, publishing, migration, approval or release.
  Qualification, external replication and D06/D07 remain NOT_EVALUATED.
  Clinical release is permanently false.

## Adapter and evidence boundary

Use the public entry points in `devharness.bio.methods.cohorts`.
The numerical kernel, component reconciliation and correspondence helpers
are internal calculations. They do not establish permission or independence.
All inputs below are disposable, exposed software fixtures under one
T00 public-only context. The emitted evidence has at most L1 exploratory
scope. No worker, protected analysis, command, claim, approval, catalog,
migration, V2 calibration or release change is made.

1. A trusted host separately supplies a current T03 Trust, clock, T07
   Source and immutable Design bindings. These must be independently
   registered, eligible for comparison under T02 and matched to the
   actual observed T07 input bytes. The host resolves T00 references in
   the same context, including all supporting evidence, diagnostics,
   scope and publication references. Only public software fixtures with
   full authority, lineage and history may reach the port. A proposal
   cannot serve as its own registry. See the
   [T07 integration instructions](../T07/README.md).
2. Before viewing results the host retains one `cohorts.mapping/1`.
   Every study entry binds the retained T07 design digest and an exact
   +1 identity map. T07 does not supply tissue. The curator must separately
   establish the one tissue across **all** observations in each design.
   Resolve every local biological unit to one canonical donor and one
   unrelated block. Supply all outcome-bearing influence identities,
   including learned metadata and selection dependencies, and a current
   joint overlap evidence digest. The role is part of that signed scope.
   A pair, if requested, names two external fixtures in fixed order.
   Use `alignment.statement(codec, mapping)` as the source subject of a
   T00 curator Attestation. The source is declared metadata with measurement
   kind unknown. It cannot attest raw counts. Retain the signature separately.
   The host verifies chronology, original authority, disjointness and prior
   selection independently. A false curator statement, undisclosed reuse or
   unrecorded access outside this boundary cannot be detected reliably.
3. Call `alignment.prepare(trust, host)` and retain the returned
   `freeze.digest()` and all records independently. It verifies the signature,
   reconstructs each T07 candidate, checks exact estimator consumption,
   the T03 registry, alias coverage and cross-study dependencies. It
   requires identical supported formula, method, environment and estimand,
   explicit time and compatible selectors. No post-exclusion designs.
   Features are the sorted union of verified T07 axes. T00
   MultiCohortOptions, ParameterManifest and distinct AdjustmentFamily
   records bind the pooled target, any two-study fixed sensitivity and
   any one-sided external diagnostic to this map. Each has the full
   denominator. No study result is read by this operation.
4. The host supplies a canonical `tables.Batch` (`cohorts.results/1`)
   in registered study order. For each study require one verified result
   publication for that exact design, no omitted or substituted rows,
   one natural log rate ratio per fitted feature and fixed study and
   arm denominators. Missing genes outside a study's design are explicit
   OUTSIDE_AXIS entries. No feature-specific sample attrition is supported.
   The host independently verifies all fit evidence, the full table,
   actual consumption and complete attempted family, then registers the
   batch SHA-256 against the prior freeze. The adapter verifies T07 masks,
   status and numerical fields, recomputes component Wald tails to relative
   tolerance 1e−10 and uses T07 adjustment. Exact keyed effect and SE
   duplicates are quarantined even under reordered rows, different
   diagnostic IDs or missing padding. Coincidental equality can therefore
   refuse a valid comparison. Fingerprint differences never prove independence.
5. Call `adapter.synthesize(trust, host, retained, raw)`. It repeats the
   freeze, checks the independently retained batch, computes the report
   and rechecks current inputs before handoff. Preserve all signed bytes,
   attempted inputs, T07 evidence, reports, refusals and prior revisions.
   No storage writes are performed by the adapter. On failure the host
   records the attempted digests and typed refusal. A changed study,
   method, family or eligibility needs a new decision. No automatic retry.
   T10 executes a fixed fixture operation only. The synthetic tables
   exercise the integration boundary without dispatching a scientific job,
   deriving study effects from the fixture counts or creating publications.

### Reading the report

`cohorts.report/1` is an internal canonical fixture document. It binds
the complete freeze and batch with ordered publication references.
Each meta row reports the study components, eligible contributor count
k, actual method if attempted, fallback reason, small-study warnings,
residual Q with k−1 degrees of freedom, I² as a fraction, DL tau² and
modified scale when applicable. The interval describes the pooled working
model. It is not a prediction interval. BH and Holm refer to the indicated
full family. A fallback fit occupies only the fixed sensitivity family.
Insufficient k, no declared fallback or unrepresentable arithmetic leaves
all pooled estimates and probabilities null. Independent component failures
stay visible even if other studies permit a pooled estimate.

The all-study sign tally requires complete observations. It counts zeros
and incomplete features separately. The external diagnostic retains
the prespecified pair and exact component values in the corresponding
feature row. Its one-sided arithmetic is illustrative only. Discovery,
two-sided results, pooled estimates or sign counts cannot substitute for
independent confirmation. No ReplicationEvidence for promotion is issued.
Leave-one-study-out folds include the omitted identity, fit or refusal,
and a sign-change flag when both estimates exist. Fold probabilities are
nominal diagnostics with no testing decision. T14 must independently
reconstruct the complete roster, missing studies, identities, adjustments,
folds and applicable decision criteria. A fold, absent study, diagnostic
or report cannot self-certify a review.

The implementation uses exact rational moments of binary64 inputs and
finite T00-profile output. A vanishing or unrepresentable tail, invalid
interval or unrepresentable heterogeneity yields a failed fit. Invalid
input rows refuse the batch before pooling. Each canonical document is
bounded by the 1 MiB codec, in addition to T07 builder limits. This
in-memory profile supports 2–12 studies and at most 256 study × feature
slots. Recomputing all folds costs O(features × studies²) small rational
operations after preflight. This is a verification scope, with no
whole-transcriptome scale or scientific qualification.

## Reproducing the controls

Run the [common gates](../../WORKFLOW.md) from the assigned checkout
with offline dependencies. Set `out` to a fresh absolute path inside the
ignored evidence directory. Tests create ephemeral public fixture keys.
Exact run digests change with new keys. Compare numeric values using the
frozen tolerances above and check each run against its own evidence.

```bash
UV_OFFLINE=1 uv run --frozen pytest tests/v3/t12c -s -W error::RuntimeWarning
UV_OFFLINE=1 uv run --frozen python -m tests.v3.t12c.trial "$out"
```

| ID | Controls under tests/v3/t12c | Retained trial and remaining gate |
|---|---|---|
| A10 | test_synthesis checks five signs, weak and opposite components, discovery restrictions, two-sided results and row selection. test_alignment rejects pair role changes. | A10 stores the input batch and report. T14 and actual fresh external replication remain open. |
| A14f | test_alignment and test_synthesis check original source and donor collisions, alias coverage, reversed or changed targets, signed scope, duplicates, stale evidence and incompatible scales. | A14f stores the reversed mapping and refusal. No D06/D07 comparability assessment. |
| A14g | test_pool checks analytic values. test_reference compares each of 16 masks and 64 planned fold positions per policy by independent pairwise moment identities, integrated t tails and bisection. Fabricated k and missing lists must fail. | A14g retains the declared fallback trial. Worker integration and independent statistical qualification remain open. |

The development run preserved an initial refusal of imprecise fixture
probabilities at z=6. The generator now uses the direct normal tail.
The adapter tolerance and independent comparator are unchanged. Control
evidence concerns SCI-01–03, SCI-06–11, STAT-01–10 and CUST-01, CUST-06,
CUST-08–10 at this layer only. The host doubles provide opaque external
references. They cannot discharge operational custody, deployment,
migration, adaptive inference, scientific or clinical gates.

## Outcome dependency review

The first candidate checked study inputs during preparation and duplicate
publication IDs at synthesis, but missed a study that explicitly depended
on another study's later publication. Before numerical pooling, reconcile
each study's actual publication, table, rows and all outcome-bearing
diagnostic identities with its curated input and influence closure.
Require the resulting sets to be disjoint across the entire roster.
Missing and failed rows still expose diagnostics. Shared method,
environment, estimand, contrast and family definitions alone convey no
outcomes. The trusted host must resolve transitive dependencies behind
opaque references before supplying the curated closure. See
`test_dependencies.py` for the original failure, the converse direction,
crossed result references and the shared non-outcome control.
