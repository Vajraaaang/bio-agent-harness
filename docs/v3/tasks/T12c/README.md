# T12c · Independent cohort synthesis

## Frozen development protocol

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
