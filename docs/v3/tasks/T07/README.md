# T07 scientific compiler

## Frozen checks before implementation

Use the [R2.1 handoff](../../handoffs/T07.md), [wire decision](../../decisions/wire.md)
and [scientific decision](../../decisions/science.md). These are engineering
choices for synthetic public software fixtures. They are not user-prespecified
research parameters. Work only on the bio layer. No workflow, application,
registry, estimator, grant, signer, spend, protected input or release action.
Clinical release stays false.

- A02 and SCI-01 through SCI-08. Derive the unit axis from T06 admission under
  an explicitly mapped custom field. Refuse repeat libraries unless a verified
  T06 sum has already coalesced them. Sixteen libraries mean at most eight
  mice. With four per arm, a partially balanced two-level batch and an
  intercept, expect rank three and five residual degrees of freedom. Require
  the checked nuisance columns and the active-minus-reference contrast together.
  Aliasing, omitted levels, related units and silent column drops must fail.
- A14a and A31. For eight complete pairs use one column per donor without
  intercept and a signed half-unit arm column. Expect rank nine, seven residual
  degrees of freedom and RMS condition one. Compare X, c, row permutations,
  pairing, denominator, filter and exposure inputs exactly to independently
  constructed fixtures. Use absolute tolerance 1e-10 for condition numbers,
  at most 1,000 for the engineering limit and require positive residual df.
  The only optional exclusion is the predeclared removal of incomplete pairs
  on independently evidenced blind missingness. Refuse response-dependent
  exclusions, changed references, response substitution or drift after freeze.
  Preserve the original exclusion and any supplied spend evidence on failure.
- A14b. No cell pooling without explicit all-cell mode or a complete, matched
  annotation and population. Refuse absent populations and unverified labels.
- A35 and STAT-01, STAT-02, STAT-05, STAT-08. Freeze the complete family and
  benchmark criteria. Reconstruct the legal paired assignments independently
  by Cartesian product and use exact rational arithmetic with inclusive ties.
  At 50,000,000 ppb the optimistic first tail of 1/256 permits a five-member
  screen and rules out 20,000 tests at 1/500,000 before access. Refuse
  unsupported laws, changed blocks, Monte Carlo substitutions and expanded
  interpretations. The sharp null does not test a population mean.

Use real T06 admission on disposable local fixtures where applicable, and
independently controlled synthetic ports for blind design. Compare all keys,
memberships, masks, identities, hashes, counts and refusal codes exactly.
Technical sum verification belongs to T06, fitting and statistic reconstruction
to T11, spend and actual access to T08, qualification to T13. Keep these
integration and assessment trials open. No selected method or benchmark
winner follows from this exercise.

## Host integration

All APIs below are in `devharness.bio`. These are pure, internal compilation
ports for public software fixtures. A host supplies T01's context-bound Codec
pinned to [T00 wire revision 1](../../../../contracts/v3/README.md). Keep V2
`design.py` at the exact original signed path. The T07 compiler lives under
`estimands/design/` to preserve the V2 calibration snapshot. No V2 fit, workflow or dispatcher calls
these ports. T07 does not rewrite a V2 store, publish, sign, open a vault,
spend, or select a winning procedure.

### Exploratory and benchmark path

1. Resolve one exact `estimands.design.inputs.Snapshot` through a trusted Source. Use
   the committed T06 receipt, current `measurement.proof/4`, `measurement.fixture/1`
   manifest, current curator fingerprint and T03 cohort together. Check the
   actual T01 revision, current T06 authority and T02 use eligibility before
   each return. Never implement this port from a historical receipt alone.
   The test adapter compares the exact history revision, receipt, manifest,
   proof, cohort and curator fingerprint before opening current T06 pages.
   After [T06 readmission](../T06/README.md#revision-4-migration), rebuild the
   Snapshot, request, design and consumption evidence against the fresh receipt.
   Even a matching historical receipt and proof cannot enter the compiler.
   Recheck approval and downstream dependencies before any reuse.
   The compiler reconstructs each SignedSource digest. Current
   eligibility and the external scientific facts are explicit test premises.
2. The host also pins an independent Controls record and exact MethodIdentity
   envelope. Resolve all external evidence, original requirement sources,
   approval-independent method, design, environment and implementation
   references in that same trusted context. Verify that the method supports
   the entire requested profile, including eligibility predicates, before
   returning it. The compiler checks explicit method, assay, environment,
   source, axes, arm, replication, df and condition constraints. It never
   derives scientific suitability from a method name. The fixture uses opaque
   references for host-owned leaves. These are incomplete graphs for T01
   publication and cannot create eligibility.
3. Encode a closed `design.fixture/1` Request using the Snapshot digest. Use
   a fresh host aim identity for a changed objective. The initial estimand
   targets the log rate ratio on integer endpoints at a fixed exposure,
   within observed units. Arm orientation is independently pinned. The
   explicit exploratory option is fixed normalization, tagwise dispersion
   and a Wald test. This declares inputs to a future adapter only. The
   compiler never estimates dispersion or runs a test. For a benchmark
   freeze all MethodIdentity and ParameterManifest references, score, bound,
   exclusions, budget, failure and tie policy while blind. The declared
   settings must include this candidate's exact parameter manifest.
4. Call `estimands.design.compiler.compile_design(codec, source, raw)`. Retain the
   returned Candidate digest independently, the exact request, all input
   versions, typed records and raw objects. X, c and log exposures use
   native little-endian binary64 tables in axis order with a uint64 row
   count. Only the immutable `candidate.inputs.encode()` bytes
   (`design.inputs/1`) may describe the estimator input. They bind the
   response, admission, layer, source indices, units, membership, names,
   exclusions, mask, family and realization. Keep the same numerical
   environment for exact replay.
5. Call `verify_consumption(codec, source, raw, retained, actual)` using
   independently observed input bytes. It rebuilds the candidate under
   current facts. The host must also verify the actual bytes read, invocation
   and execution binding with T08/T10/T11. An adapter echo is insufficient.
   The host must retain DesignRefusal code, condition, evidence digest,
   exclusions, spend when supplied and any narrower option. Retain the
   original attempted inputs and history on failure. No automatic repair.

### Supported designs and boundaries

Use two categorical arms at one declared time, or no time labels. Each
unit must have its own relatedness block. Independent designs use an
intercept, explicit treatment coding for varying batches and a final
numerator indicator. Paired designs use no intercept, one column per unit,
any declared estimable batch effects and a final −½/+½ arm column. The
coefficient contrast selects this last column. Use the exact declared
batch levels with the first as baseline. A single observed level is
constant. Missing batch information supplies no comparability evidence.
Reuse the V2 RMS diagnostic, including the raw condition guard. Enforce
at least two verified units per arm and any stricter method limits.
Rank-deficient, saturated, confounded and unsupported designs abstain.

Keep complete response ancestry. Only T06 sums can combine libraries.
No input subsets, effective lengths, shared blocks, inferred labels,
post-outcome exclusions or ad hoc covariate removal. Pseudobulk requires
a verified aggregate of cells and the declared minimum per group.
Selected mode requires exhaustive, independently pinned matching annotation
and lineage for every contributing root cell. The input population must
already be isolated. The study population stays in the Estimand. Membership,
the hypothesis population and the population axis use the verified cell label.
Explicit pooling uses the reserved label `all_cells`. Refuse unsupported mixes.
Denominators describe included design rows only. No missing rows or zero
placeholders are synthesized. Actual feature zeros and feature-level missing
populations require separate adapter evidence.

### Blind path

Use `estimands.design.blind.compile_blind` with a `paired.fixture/1` request and
independently certified BlindSource. Its admissible history must be blind
including every identifier, permutation, feature list, setting, digest,
selection and commitment ancestor. Only the host can establish this.
Supply no responses or openings to preflight. Compare a rebuilt T00 law
to the independently registered law. Each legal mask encodes one bit per
pair, little-endian, zero padding, clear for first active. The support
object is a little-endian uint64 count followed by those packed masks in
ascending integer order. The mass table contains reduced uint64 numerator
and denominator columns. The one-sided upper tail includes ties. A
nonzero difference in every pair permits a unique maximum. Actual ties
can worsen resolution. This necessary screen establishes no power.

Only independent uniform paired flips and the T00 exact paired difference
candidate on an untransformed gene are represented. The sharp null fixes
every observation. A deterministic representative assignment checks the
orthogonal design before access. Swapping any pair permutes its two rows.
Preflight emits no observed X. Compare the exact aim, options, method,
design, selection and family definition when using `complete_family` with
a host-supplied FrozenPlan. Its return adds only the reverse plan link.
The blind.design/2 digest commits the derived records, objects and typed
fields. Completion independently re-derives them from the canonical request
and frozen host snapshot. Host validity, qualification, trust, history, signature, power and
allocation checks remain mandatory outside the compiler.

`estimands.design.opened.realize_fixture` reconstructs **already consumed synthetic
fixtures only**. Require a separately retained freeze and a current
FixtureSource that independently verifies the exact spend, plan, completed
family, charge, partition, object and T06 admission. Compare both openings,
the full ordered identities, exact source permutations, commitment-bound
object and actual arm labels. No exclusions, transformations, filtering,
estimated offsets or learned labels. `verify_fixture` replays against the
retained realization and observed inputs. Keep the entire opened path,
including diagnostics, restricted. Test-only synthetic secrets and
external reference placeholders confer no authority.

### Families and bounds

`estimands.family` freezes a rectangular feature × contrast × population ×
time × direction family in feature-major order. Each design here supplies
one comparison. AdjustmentFamily is slot-free. Confirmatory fixtures
instead use FamilyDefinition and TestingFamily. Use
`adjust(codec, retained, family, rows, inputs=actual)` after consumption
verification. Supply the independently retained Candidate digest, the
compiler family and the exact verified design bytes. Each Probability names
the same realization. Every masked feature must be filtered and have a
missing p. Included features can be estimated, failed or unavailable. Every
hypothesis counts in the denominator, including missing probabilities. It reports exact BH and Holm arithmetic
without making a claim. V2 multiplicity behavior is unchanged.

The T01 codec limits an envelope to 1 MiB. The builder enforces 4,096
records and 16 MiB of records and objects combined. Dense design work is
limited to 256 columns and 65,536 entries. Paired enumeration stops at
16 pairs. These are memory bounds for local fixtures. The A35 resolution
check precedes expansion into individual hypothesis records. Larger
otherwise attainable families still require a separate bounded transport.

## Verification map

Run the [common gates](../../WORKFLOW.md) and
`uv run --frozen pytest tests/v3/t07 -W error::RuntimeWarning`.
Use the candidate packet for exact digests and outcomes.

| Cases | Fixture evidence | Remaining checks |
|---|---|---|
| A02 | test_design checks real T06 sums, repeated libraries, relatedness, missing levels, aliasing, saturation and changed estimator bytes | T11 fitting, independent physical consumption |
| A14a, A31 | test_design decodes X and c independently, exercises blind exclusions and rejects response selection. test_blind retains simulated spend on mismatch | T08 authority, T13 attrition validity |
| A14b | test_design covers partial selectors, unverified population and explicit pooling | T11 raw membership and missing-population trials |
| A35 | test_support and test_blind reconstruct masks, masses, cutoffs, T00 options, reverse binding and actual permutations. test_family checks the full denominator | T08 spend, T11 statistic, T13 power and validity |

No deployment, endurance, private-data, migration, protected access, D01–D09,
independent replication, method qualification, adaptive inference or
scientific promotion is evaluated by these fixtures. The maximum scope
is L1 software evidence. Clinical release is permanently prohibited.


## Initial review corrections

The initial package move at `7196df5` removed the V2 snapshot path.
The original V2 file and its signed digest have been restored. No
calibration record changed. The four independent counterexamples are in
`tests/v3/t07/test_review.py`. They cover a fabricated estimate on an
excluded feature, conflicting study and cell labels, substituted blind
fields and rehashed proof evidence that differs from the T06 receipt.
The fixture adapter also checks revoked authority. Current independent
re-review and all downstream qualification requirements remain separate.
