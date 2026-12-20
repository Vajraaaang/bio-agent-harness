# R01 · U01 legacy DE controls

Frozen on #43 at bda2646d64f5199b1f97c0e24b139dcacf811b5b before production
changes. The owner requested corrections for the RET-06 and RET-07 premises
in wave7/corrective/{RETIREMENT,VERIFICATION}.md at
25811ee3e43d78551d3f6c6d7d448edf0a142c01. Sources are SPECIFICATION §3,
wave7/SCIENCE eligibility 1–2, corrective/REGISTER and C02 biology 01–03
at that revision. The existing U01 README records predecessor checks and
limits. The numeric batch slope and unconverged fallback behavior are
superseded only for the successor.

These are author controls on disclosed synthetic cases. One time, fixed
observed arms, declared independent donors, all supplied features and
unrelated control genes for size factors where specified. No randomization
or independent provenance is inferred. No study, prior-access exemption,
qualification or validation. The null is zero adjusted arm coefficient,
on the supplied continuous scale or log2 rate scale. Examine the keyed
family, including failures in BH and showing all-zero exclusions separately.
Use absolute tolerance 1e-10 for equivalent finite output unless stated.
The original U01 tests and layer boundaries remain in force.

| Requirement and owner | Entry and frozen expectation | Next consumer and limit |
|---|---|---|
| SCI-01/06/07/08, A01/02, Q13, P0-06/08, P2-02, U01 | handle_bulk_de and run_bulk_de. Retain test_permutation and test_consumption. test_nominal_basis checks an imbalanced three-level batch under renaming against the explicit categorical fit, including a separate quantitative age term. Keep requested diagnostics and check rank and residual df of the actual matrix. Refuse ambiguous custom numeric batch without explicit categorical coding. | Service binds the consumed design. No invented covariate, automatic centering or change to either 1000 condition guard. |
| SCI-06/07, STAT-05/08, RET-06/07, U01 | test_arm_scale. Reject unqualified numeric 0/2 slopes as unsupported. Explicit treatment reference reversal changes sign, preserves magnitude, uncertainty and p. Check against differences of means and log2 ratios with fixed controls. | Service and direct arrays. Optional rank-sensitivity labels do not set the main contrast. |
| SCI-02/03/11, A02/14b, P0-07, P2-01, U01 | aggregate_donor_pseudobulk, aggregate writer and dreamlet. test_donor_identity and test_covariates require donor sums across libraries, reject split donors and conflicting donor covariates before publication. Keep donor-constant numeric age and nominal identities through leave-one-out. | U02 handles measurement and ancestry (SCI-04/05). No assumption that a new sample label proves donor identity. Retain existing four-unit and complete-pair controls. No claims about unobserved populations. |
| SCI-09, STAT-01–04, A13, Q27, P1-12, U01 to U03 | test_separation_solver and test_failure_census. Retain the existing NB Wald and completely separated ridge LRT only. Check signed separation against the score, ordinary success against group means, singular systems and exhausted 25-step solves against missing estimates. No fallback on ordinary failure. | U03 checks family and critic. A failure carries no effect, interval or probabilities. No-estimate families cannot substantiate a finding. |
| CUST-01/03/06/07/09/10, STAT-06/07/09/10, cross-owner | Offline fixtures only. Current execution, access, history and stronger-tier refusals remain with custody, interfaces and primary integration. | L1 ceiling. No signatures, plan changes, releases or qualification. Clinical use stays prohibited. |

SCI-10/12, other custody changes, T11 registration, study and exposure
controls are outside this legacy numerical component. Retain historical
results and hold affected descendants for reconciliation. Independent
challenge and composed review remain outstanding.

## Engineering record

The preregistered author expectations are at
`b809812f9e398d2696ffaec8f61c7d9d5bbb051b`.
The ten initial cases at `4bb0ab477ac4392d01b68035f209c5c2f2ffd881`
all failed on the unchanged #43 source. The imbalanced batch fixture gave
14.630188679245272 instead of 5. The singular solve produced effect 0 and
p = 1. Both ordinary failure and iteration exhaustion produced finite
effects. The donor split and numeric conflict paths proceeded, as did
both unqualified 0/2 fits. An earlier run without the orthogonal residual
also had ten failures.

Production and final controls are at
`156a39bc418289ec38903982c97da0333009205a`.
The 53 existing U01 cases are unchanged. No threshold or estimator was
replaced. The results and scope for this source follow.

- For recognized varying numeric batches, the bulk audit and kernel use
  the same nominal metadata. When this conversion occurs, top-level
  diagnostics describe the requested formula under the previous input
  types (`diagnostic_scope=requested_formula`). Use `consumed_design` for
  the actual rank, residual df and condition diagnostics. The digest
  binds that matrix. In the new 12-row example, explicit batch indicators
  plus quantitative age give rank 5 and df 7. The residual (3,−1,−2)
  has zero inner product with all design columns. Three label permutations
  reproduce effect 5 and independently reconstructed matrix digests.
  Custom numeric batch labels declared at the service require explicit
  `C(name)`. The service does not pass separate batch declarations to
  the array kernel. A bare custom numeric term there means quantitative.
- Non-unit binary numeric spans refuse with
  `unsupported_binary_target_scale`. An explicit categorical reference
  yields ±10 continuous units and ±1 log2 unit for the two directions.
  The slope is never rescaled after a penalized fit.
- Twelve synthetic donors with two libraries each produce twelve sums.
  The same split under three selected label names refuses. Donor-level
  covariates must have one observed value per retained donor. An arbitrary
  cell mean would change the design. Leave-one-out tables preserve the
  entire keyed feature axis, including filtered rows. In fixture development
  forcing a zero column in a dense Poisson matrix triggered the unchanged
  transformed-count screen in five tests. The original donor fixture stays
  intact. A separate negative-binomial fixture checks zero-row retention.
- Only binary complete separation uses the existing ridge LRT after a
  converged reduced fit. Interruption propagates, singular and nonfinite
  steps or exhaustion yield no estimate. A score identity independently
  verifies the successful balanced solution. Opposite separated inputs
  give opposite signed effects. The ordinary control gives log2 effect 1.
  With two failures among four eligible features its q is four times p.
  The fifth, all-zero feature remains filtered. The two-row all-failed
  service table retains null values and method-specific failure reasons.
  The first table check failed on missing reasons before they were added.

Fourteen isolated source mutations were generated and killed, with zero
equivalent, surviving, untested or blocked among those fourteen. They
removed nominal typing, custom refusal, estimator typing, scale checks,
donor checks, covariate consistency, nominal fold coding, fold census,
separation eligibility, singular rejection, exhaustion rejection, signed
orientation, legitimate fallback and missing-value handling in BH.
These are author checks only. The injected interruptions and nonfinite
steps affect the numerical solve alone.

## Local verification and remaining work

Python 3.13, offline, one OpenBLAS thread. Focused Ruff format, Ruff check
and strict mypy passed on the four changed Python files. The command
`python -m pytest -q -W error::RuntimeWarning` with the U01 directory,
six relevant bio kernel tests, three measurement/design tests, the first
two multistep tests and five architecture invariants passed 82 tests,
zero skipped. The only warning concerned AnnData's future Zarr default.

A disposable source export with the eight Core source deltas from
`c2ecf82a07b616c798a423d6cdd92f72e5c50379` relative to
`25811ee3e43d78551d3f6c6d7d448edf0a142c01` passed the same 77 science
and multistep cases, zero skipped. The five architecture cases above
inspect the checkout and were counted only there. Imports were checked
in both runs. Both lookups were uncalibrated L1 by default. The Core
overlay distinguished explicit acknowledged L1. The first overlay
preparation used an unavailable Git option and was retried from a fresh
export. No Ports delta was available for this run.

| Local record | SHA-256 |
|---|---|
| Initial ten failures at 4bb0ab4 | `eadf862f784dbb11166c9ae592bd3df0dd601879205707174370d7f6e91aff14` |
| Fixture and failure-reason development log | `2bd5af91bfd941b1d35af5f5aa161ebed253723bff7d0c9b4e18eb7ac1f8a5b1` |
| Standalone JUnit | `ea692574bbf83acdf785e5113ff73aa8eb2a185fdd74bdf1bf9fe94c014cd4d3` |
| Core overlay JUnit | `9a8c4fbf9b9079206a922cab1e0192511c424df134e02b3afa7795fe2267940b` |
| Standalone bio snapshot | `07c8b219d08fe4f91fc3f8d81d609a773025aee5bec620244d774e88316dd542` |
| Core overlay bio snapshot | `7d9aebf8e4fb6fa4a50937b37628c7171d1c55323384388ebd92d19bd07e5901` |

The service already forwards the audited digest and unit and persists
the full row list. No workspace_ops edit is required for these numerical
paths. Primary integration must retain those bindings, preserve failures
in critic input and enforce the no-estimate restriction through seal,
display and export. The composed source, full gates and independent reviews
remain pending. No release or scientific clearance.

## Independent review follow-up · controls frozen before correction

Base `ad04b6d22b3735dadd58e9582ce929788d1b6872`. These are disclosed
synthetic author checks prompted by independent review. Retain all earlier
gates. No statistical qualification, estimator, estimand or approval change.

- Eight donors, four in each arm (0 then 1). Use values
  (19,20,21,20,9,10,11,10) with an independent constant 20 control.
  Require −10 continuous units or −1 log2 unit under an intercept and
  equivalent full categorical block bases. Refuse through-origin binary
  slopes, implicit arm means and target interactions in audit and fit.
  Preserve nuisance interactions and legitimate complete pairs. Keep the
  separate explicitly named direct Gaussian coefficient diagnostic of
  tests/test_bio_kernels.py distinct from an audited difference.
- Cross batch (0,0,1,1) twice. For (19,21,0,0,9,11,0,0) require no
  estimate under either reference or a full batch basis. Check both
  empty-nuisance and ordinary arm separation. Keep finite supported
  ordinary, sparse crossed and penalized arm controls, with all eligible
  failures in BH. A small change in deviance alone cannot establish a
  finite maximum. Check a combined nuisance direction too.
- For the 12-donor fixture require refusal of omitted varying known
  technical identities in donor DE, even under an alias of arm. Explicit
  adjustment must fail for the alias and succeed for crossed batches.
  Keep a constant nuisance harmless and preserve valid donor sums and
  batch evidence in exploratory aggregation.

Follow-up amendment, still before production changes. At `fd68f51`
16 failed, 15 passed. Two failures exposed an incorrect author oracle.
In a blocked NB fit, ratios differing by block need not give the
marginal ratio. Retain the original eight observations for the unblocked
comparison and check blocked equivalence for those observations. Also
use (18,20,22,20) in the first arm so every pair has ratio two for the
exact blocked NB check. Keep 1e-10 throughout.

The reviewer additionally requested checks on the initial dispersion
fit and missing labels. Exhaust the real IRLS pilot alone. Require no
effect, uncertainty or probabilities for any affected feature, including
complete separation, and no silent prior substitution. Retain valid
features and whole-family BH. Require refusal on missing arm or batch
categories and target cell type without a column. Keep an explicitly
selected subset and all-cells aggregation with a cell-count column.

The separate optional PyDESeq2 route returns per-feature diagnostics,
including imputed nonfinite dispersions and unresolved convergence
failures. The caller discards them on this base. Before correcting that
path, inject one NaN in the real synthetic MAP output. Require a failed
row with no effect, uncertainty or probabilities for that feature and
retain successful rows. Successful optimizer retries alone are not failures.

### Follow-up engineering record

Initial controls at `08e25b4`, `fd68f51` and `a993b55` preceded source
edits. The amended run failed 20 of 37 tests on the unchanged source.
The added PyDESeq2 case at `a099da1` then failed before that adapter
correction. The other four dispersion and cell subset checks passed.
Implementation `28f11ba67cdedc842faeeeac332d6d96b61f678d` changes only
the three biology modules in this assignment.

- An audited binary arm must have a single additive coefficient at unit
  distance, and the remaining columns must span the constant vector.
  Refuse target interactions and ambiguous or through-origin arm requests.
  The unblocked comparison gives −10 continuous units and −1 log2 unit.
  Complete paired and independent full block bases agree with their
  corresponding intercept bases. A direct, unaudited Gaussian request for
  an explicit group coefficient alone retains its named level mean,
  labelled `explicit_level_mean`. It is outside the arm-difference path.
- A direction that vanishes at positive counts and decreases the predictor
  at some zero counts without increasing it elsewhere prevents a finite
  unpenalized NB maximum. Check positive-row rank first. If deficient,
  require weights orthogonal to the design and strictly positive on zero
  rows. This rules out such a direction by taking the inner product.
  In the existing completely separated LRT only the arm receives a ridge
  penalty. Require this support check on the remaining design and a
  converged reduced fit. The bounded initial mean calculation there is
  only a dispersion step. It cannot certify a finite ordinary arm fit.
  No failed pilot contributes to the empirical prior. Suppress unresolved
  or imputed optional PyDESeq2 estimates using the adapter diagnostics.
  The crossed seven-row family keeps three failures in BH, retains the
  sparse diagonal Wald case and the arm-only ridge fit, and gives −1 for
  the ordinary twofold control. With zero pilot iterations every eligible
  estimate fails. A single nonfinite pilot leaves the other two estimates
  equal to a separate fit with that row absent and fixed size controls.
- The donor table retains recognized batch identities. Inference rejects
  omitted varying batch and explicit confounding. A crossed batch retains
  all 12 donor omission fits. Missing categorical donor, arm, nuisance
  and cell selection labels cannot become levels or disappear as an
  unrequested exclusion. A target type requires a column. Selecting C
  retains the exact six-cell sums per donor. A column alone gives the
  exact 12-cell sums and preserves the separate cell count table.

Offline author verification on Python 3.13 with one OpenBLAS thread,
RuntimeWarning as error. Ruff format, Ruff check and strict mypy passed
on the four changed Python files. The 93 U01 tests, six adjacent synthetic
kernel cases, three measurement/design cases, two multistep cases and five
architecture invariants passed (109 total). A disposable source copy
with the four U02 production deltas at
`523640030832da4dd2a3e261ad1404fe3ee6a1ed` relative to `207c18b`
passed the same 104 non-architecture cases. Neither run skipped tests.
The sole warning concerned AnnData's future Zarr default.

| Local record | SHA-256 |
|---|---|
| First review failures | `5c0f4f6d1ed687f59a6a4b6a69904b54b3fe1f6ffa709df69670c33390cdf306` |
| Amended review failures | `7420f493b35ca91925d8f409385711c9e28982216b8811841a53bbe66087b8b2` |
| Standalone JUnit | `70e6d05a3df321783320248fdab74d2481d0b7a288239d5bcc1424f653997677` |
| U02 overlay JUnit | `8b616617d6fd943a0e2106afa477f64e9a4b3b7439574be5c92c15a387c1e272` |

These are focused checks. Full composed gates, source pin reconciliation,
independent review and release decisions remain with integration. No
signature, scientific recalibration, locked qualification or clinical use.

### Gaussian variance review · frozen at parent b20d301

The independent reviewer found that equivalent formula orientations can
turn exact separation into an apparently precise estimate through QR
roundoff. Before changing OLS, test six synthetic donors per arm,
(20 × 6, 10 × 6), an all-20 null control, and residuals (−1,1,0,0,0,0)
within both arms. Test numeric and reversed treatment coding. Repeat at
unit scales 1, 1e−180 and 1e180. Exact nonconstant fits must fail with
no estimate, interval or probability, retaining their place in BH.
Require the matched noisy effect ±10 and SE sqrt(2/15) after undoing
the unit change. Preserve the original zero and constant null controls
from tests/test_bio_kernels.py. The explicitly named Gaussian mean is
not a null arm contrast. The original paired and nuisance-interaction
examples at b20d301 also have exact additive fits. Keep those inputs
as adverse checks and add nonzero residuals orthogonal to the target
for matched positives. Keep tolerance 1e−10, with no absolute floor on
the input scale. Existing evidence and all prior restrictions stand.

At `f9bc344` all six orientation-by-scale cases failed before the fix,
including overflow of squared residuals at 1e180. The two additional exact
blocked controls at `7306e1c` also reproduced the error. Original
author controls remain recoverable at
`b20d301769273d3905d90e48e5e200318f14b714`.

The same QR fit now operates in power-of-two units per feature. The
residual is unresolved if its largest absolute component does not
exceed machine epsilon times the larger design dimension times the
largest component of |y| + |X||β|. This numerical guard addresses
roundoff. It supplies no variance estimate. Only a constant row with
a numerically null coefficient retains the original zero-effect,
p = 1 diagnostic. A nonfinite estimate or interval upon restoring units
also fails, independently of other rows. The noisy controls in both
directions retain the expected effects, standard errors and BH family.
The 100 U01 tests and same 16 adjacent checks passed with RuntimeWarning
as error, zero skipped. The AnnData Zarr notice remained. Ruff format,
Ruff check and strict mypy passed on both edited Python files.
Local JUnit SHA-256
`a55a55ba2dd0055029e417f5008e3b62b6b5e8b3dffa1e5028f793abcba24b0d`.
This is targeted engineering evidence. Composed checks and independent
review are still required.

### Repeated formula terms · review controls at 77eba6b

The independent reviewer found that repeating a term with different
coding or a different treatment reference could silently select the
first occurrence. Freeze both orders of numeric and string arms, bare
versus categorical coding, opposed references and an absent reference.
Exercise the same conflict after star expansion and in a repeated
nuisance interaction. Require refusal in both audit and fit. Keep genuine
repeats, including equivalent quote/space syntax and expanded supported
nuisance interactions, identical in consumed digest and fitted results
to a single declaration. For eight donors with four per arm, rates 10
then 20 and a constant 20 control, require ±1 log2 as determined by the
single unambiguous reference at tolerance 1e−10. Synthetic checks only.

At `79a5cc6` all eight adverse tests failed on their first conflict,
and both genuine-repeat controls passed. The parser now compares the
entire parsed factor tuple before dropping a repeat of the same ordered
term. It rejects inconsistent coding or references with
`conflicting_formula_coding` in both audit and fit, independent of which
declaration appears first. Matching repeats preserve column order,
design digest and fitted output, including ±1 in the positive controls.
The 110 U01 tests and 16 adjacent tests passed with no skips. The only
warning concerned the future AnnData Zarr default. Ruff format, Ruff
check and strict mypy passed on the two changed Python files.
Local JUnit SHA-256
`02c94926ac5f344044cf9e9504235e47d5740a59e03a6eefa7c35c2bf2db3382`.
These are targeted controls, still subject to composed verification and
independent review.
