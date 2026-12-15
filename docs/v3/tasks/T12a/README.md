# T12a · Donor composition

## Frozen controls before implementation

Wave 6 starts at `6064dca16cf643ca1ffcc37646ae94f6839c10b8` with T07
and T10. The [assignment](../../handoffs/T12a.md) permits synthetic
membership. Everything below is an engineering choice for public software
fixtures. No user research parameter, data staging, method competition,
qualification, registration, dispatch or release is implied.

**Endpoint and assumptions.** Compare the donor mean of
`asin(sqrt(population cells / retained cells))` in radians, numerator
minus reference, for one time and two arms. Each verified donor has equal
weight. Require exhaustive exclusive fixed labels, comparable sampling,
retention and annotation, independent donor blocks, complete pairs for
repeated observations and no varying nuisance factor. The scale accommodates
measured zero and one without clipping. Logit would require an endpoint
policy. Pooled fractions would weight high-recovery donors more heavily.
Multinomial or overdispersed count models require a different variance
and sampling specification. There is no method selection or fallback.

**Procedure.** Use an exploratory two-sided Wald t statistic with the
sample-variance standard error and Welch–Satterthwaite degrees of freedom
for independent arms. For pairs, use the sample standard deviation of the
within-donor differences divided by the square root of the pair count,
with one fewer degree of freedom than pairs. Require at least two donors
per arm or two complete pairs, and respect stricter T07 limits. Reference
tails assume approximately normal transformed observations or differences.
Heterogeneous recovery, rare states and small samples can defeat that
approximation. Report standard errors without interval or direction claims.

**Errors and interpretation.** Reject invalid keys, roles, membership,
totals, units, pairing, changed inputs or stale authority before fitting.
Do not exclude rows. Keep unavailable populations and missing measurements
distinct, with no estimate for an incomplete endpoint. Preserve explicit
measured zeros. Fail singular variance, nonfinite arithmetic and unresolved
tails with null estimates. For the bounded angular scale, treat a spread
within eight binary64 ulps of π/2 as unresolved when checking constant
values or differences. This allows for rounding in roots, angle and
subtraction. Include every declared population in BH and Holm adjustment,
padding failures and missing tests only inside adjustment. Relative recovery
does not identify absolute abundance or within-state expression.

**Independent checks for A14c.** Use hand-written cell strings and count
triples, unequal retained totals, numeric metadata, a duplicate total and
constant per-cell expression. Expect eight independent donors or four
pairs for eight rows, with exact keys, arm counts, memberships, cell
totals, masks, statuses and refusal codes. Check an unchanged distribution,
a composition-only shift and a constant proportion. Challenge duplicate
units, missing rows and partners, relatedness, technical repeats, ambiguous
categories, absent labels, unknown measurements, unverified denominators
and substituted design bytes. Compare transformed values with an independent
arcsine implementation and test statistics, standard errors, degrees of
freedom and two-sided probabilities against SciPy reference t tests. Check
the complete adjustment denominator independently. Use absolute tolerance
1e-12 for these small numerical fixtures and exact integer comparisons.
No mutation, publication, evidence upgrade or automatic retry is allowed
on failure. Full [workflow checks](../../WORKFLOW.md) and independent
review remain separate. Clinical release stays false.

## Calling the offline adapter

Use `devharness.bio.methods.composition` with the pinned T00 revision 1
Codec and a trusted host implementing `model.Host`. The public ports are
pure calculations for bounded synthetic fixtures. They have no dispatcher,
persistence, disclosure or approval authority.

1. Retain the current [T07](../T07/README.md) exploratory all-cell
   request, Candidate digest and evidence from an admitted T06 cell sum.
   Keep the original host Source checks, including current T02 permission,
   exact receipt, proof, raw source and curator bindings. The companion
   count design supplies the observation order, membership, identity,
   formula, groups, X, c and pairing only. No expression model is fit.
2. Resolve a separate immutable `model.Reference` by digest. The trusted
   host pins that exact T07 revision, the approved table digest, composition
   protocol and canonical MethodIdentity bytes for `donor_arcsine_wald`
   version `1`. Independently verify the implementation, environment,
   method limits, fixed annotation lineage, requirements, original sampling
   and retention evidence, and current eligibility for every returned
   reference. Never derive those facts from the submitted table. Opaque
   external evidence references in tests are fixture premises. They cannot
   establish comparability, independence or a complete publication graph.
3. The protocol names the observation key, verified unit and arm fields,
   one retained-cell denominator, any redundant totals and metadata, and
   at least two categories in T00 canonical set order. Map every admitted
   library-prefixed cell key to one label and each label to one category.
   The table supplies exactly those columns, in any order, with each
   observation once. The arm field matches the T07 exposure name. Values
   are strict text identifiers or safe integers in the bounded submission.
   The verified response uses T00 native nullable uint64 counts followed
   by the non-null retained total, in realized row and category order.
   Ancestor and original table permutations remain independently replayable.
4. Supply an exhaustive gap list. Every other entry is explicitly measured.
   A measured zero requires zero classified members. A missing population
   requires no members and a null cell. A missing measurement requires a
   null even if a label exists. Both disable the entire endpoint. If both
   occur, the summary reason is MISSING_POPULATION and each individual
   reason survives. Missing units, undeclared columns, missing labels,
   conflicting counts or totals, related donors, unpaired repeats, multiple
   libraries in one aggregate, incomplete pairs, exclusions and varying
   batches refuse the design. A single library per row cannot establish
   true independence without the verified identity evidence.
5. Encode `model.Submission` as `composition.fixture/1`. Call
   `compile_composition(codec, host, raw)` and independently retain the
   Candidate digest, its `design.inputs/1` bytes, raw input, reference
   and evidence. The composition aim has separate requirements, an
   offset-free transformed endpoint, one two-sided contrast, one time,
   one all-cell denominator and a slot-free AdjustmentFamily across
   population names on the feature axis. T00 CompositionOptions and
   ParameterManifest bind the denominator, unit, pairing, procedure and
   family. The implementation computes the angle by the equivalent
   `atan2(sqrt(count), sqrt(total - count))`.
6. Call `fit_composition(codec, host, raw, retained, actual)` with that
   digest and independently observed design bytes. Replay and compare
   the current design before any test. The result contains an immutable
   `composition.report/1` and T00 evidence. Resolve report result keys
   against records by digest. FeatureResult and Denominators give design
   units, group sizes and missingness. Group totals are null for incomplete
   measurements. Fitted units count only successful estimates. The report
   gives test, scale, t statistics, degrees of freedom, donor rows and arm
   totals in reference then numerator order. FeatureResult carries the
   standard error, p, BH and Holm values. Failed or unavailable results
   have null numerical estimates, no substitute fit and explicit reasons.
7. Recheck authority after calculation. Retain any DesignRefusal with
   condition, source evidence digest and original input. Preserve the
   cause and failed attempt. No partial fit or automatic redesign on
   refusal. Recovery requires a fresh check of the same immutable input.
   A host must independently observe actual execution and control
   publication. The adapter alone cannot provide those guarantees.

## Verification and limitations

Run `uv run --frozen pytest tests/v3/t12a -W error::RuntimeWarning` and
the [common gates](../../WORKFLOW.md) in the assigned checkout.

| A14c evidence | Check |
|---|---|
| [Membership](../../../../tests/v3/t12a/test_membership.py) | Eight rows, four donors per arm, 20 and 24 retained cells, alpha totals 5 and 15. Four paired or eight independent units. Reject repeated donors, altered columns, invalid counts and overlapping labels. |
| [Numerical controls](../../../../tests/v3/t12a/test_fits.py) | Independent transformation, t tests, uncertainty and multiplicity over four endpoints including missing and singular cases. Check unequal group sizes and immutable input replay. |
| [Binding controls](../../../../tests/v3/t12a/test_binding.py) | Reconstruct native bytes, mixed pair orientations and T00 records. Test technical libraries, late revocation, private denial and the same T06 admission under T10 cache and T02 correction. |

The [T10](../T10/README.md) check uses its existing fixture read and
reduction port. One invariant transcript per cell yields 44 across the
two arms. T10 does not dispatch this adapter. No V2 kernel, skill, sealed
evidence, calibration, schema, registry or client changed. This procedure
does not implement a moderated propeller model. The T01 1 MiB record,
T07 dense design and evidence bounds apply. No large-cohort support,
learned labels, missing-data model or nuisance adjustment is inferred.

The local evidence packet records the initial missing-module control,
a smoke trial refused for an unresolved temporary path, test annotation
type errors and a corrected expectation for the T02 correction barrier.
T02 returns SCOPE_FENCED while a barrier is active. Retiring a branch is a
separate condition. D03, protected execution, independent qualification,
validation, promotion and integrated investigation trials remain open.
At most exploratory L1 software evidence is supported. Neither a test
pass nor this implementation confers a tier. Clinical release is false.
