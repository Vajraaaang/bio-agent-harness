# T11 development protocol, revision 1

Frozen before inspecting numerical outcomes. The [handoff](../../handoffs/T11.md)
and [wire decision](../../decisions/science.md) supply the requirements. The
algorithms, constants, examples and tolerances below are implementation choices
for disposable public software fixtures on base
`6064dca16cf643ca1ffcc37646ae94f6839c10b8`. This is a conformance comparison.
There is no ranking, significance target, tuning, retry with another method,
scientific approval or clinical use. Count every missing or failed fit. A
mismatch fails its check. Preserve all attempts, including failed checks.

## Inputs and criteria

* A01, A02, A04. Use T06 signed fixture admission, current T10 access and T07
  fixed log exposures. Independently permute source axes, sum two libraries
  per custom mouse ID, verify eight mice, balanced arms and two partially
  crossed batches. Expect rank 3 and residual df 5. Independently enumerate
  ordered X, c, mask, features and both length permutations. Require exact
  keys, integer values and membership, log offsets within 1e-14 absolute.
  Refuse ambiguous, missing, duplicate, repeated, tainted, stale, aliased,
  unrepresentable or changed inputs before fitting. Preserve numerical audits.
  Effective lengths can be aligned in T06. T07 excludes them from the model.
* A14a and A14b. Use eight paired units at fixed time, donor indicators and
  a signed half-unit arm term. Expect rank 9, residual df 7. Compute group
  totals independently from generated cell counts and the donor, arm, time
  and population roster. Require exact cells, group sizes, zeros and sums.
  Test explicit pooling, isolated annotated populations and missing groups.
  Never fill an absent population with zeros. Refuse incomplete selectors,
  changes to approved membership, and incomplete pairs except under the
  T07 predeclared blind exclusion contract.
* A13. Include positive, negative, zero, separated and masked features.
  Analyze the two-sided natural log rate ratio at known fixed exposures
  using the checked X and contrast. Require full positive-count design
  support for a finite unpenalized solution. Conservatively abstain on
  deficient positive support. Reject singular systems, exhaustion, invalid
  dispersions, unverified convergence, nonfinite output and undeclared
  test or fallback changes. No estimate or probability on failure.
  Keep every hypothesis. Reconstruct BH and Holm independently over the
  entire universe with missing values padded only inside adjustment.
  Absolute tolerance 1e-12 against an independent probability adjustment.
  No interval claims.

## Procedures

1. PyDESeq2 0.5.4 from the frozen lock. Use the upstream rough and moment
   initialization, gene-wise Cox–Reid dispersion MLE (bounds 1e-8 to
   max(10,n)), NB log-link IRLS and two-sided Wald z. Fixed scaling, mean
   floor 0.5, beta tolerance 1e-8, ridge 1e-6 and 250-step switch boundary.
   Reject a switch to another optimizer or grid estimate. Check the IRLS
   path because an upstream success flag can also mean optimizer success.
   No trend, MAP shrinkage, outlier replacement, Cook filtering or independent
   filtering. Compare against a separate upstream DeseqDataSet execution
   selecting gene-wise dispersions explicitly, fit_LFC and DeseqStats'
   run_wald_test. Compare initial and final dispersion, effect, SE and p
   within 1e-6 absolute plus 1e-5 relative. Check exposure alignment and
   normalized observations independently. Include a treatment reversal.
2. Legacy NB correction. Preserve the V2 dense IRLS equations and public
   design primitive, design-conditioned Pearson moments from a pilot at
   0.001, leverage weights floored at 0.001, finite tagwise moments bounded
   to [0.0001,10] and 10 prior df at their median. Exclude failed moments
   from the prior and fail those rows. Recompute Fisher information at the
   final mean. Use the one-contrast Wald F with residual df and record
   the actual reference distribution. Keep the legacy limit of 200 steps,
   absolute deviance tolerance 1e-8 and linear predictor bound 36.
   No ridge LRT rescue. Independently solve the NB score with SciPy,
   reconstruct moments, covariance and tail. Also compare to the original
   public IRLS at fixed dispersion. Allow 2e-4 absolute plus 2e-4 relative
   for the legacy stopping rule. Report both procedures on the same
   synthetic table, including all no-calls and differences. Differences
   between procedures are expected. No cross-method equality criterion.
3. Alternative edgeR quasi-likelihood is outside the admitted T07 Wald
   design and lacks a locked R science environment. No mixed models,
   expected counts, inferred labels, learned offsets or post-hoc exclusions.
   Keep these arms unevaluated. D01–D03 are unavailable by assignment.

## Disabled design-based candidate

A33–A35. Require the committed T07 paired flip law, exact inclusive upper
tail and raw integer endpoint under the unit-level Fisher sharp null.
Require independent blind evidence for fixed labels, inclusion, no
interference, legal randomization and invariance under partial nulls.
Recompute active minus control for each block under every assignment.
Compare the exact arithmetic mean, tail mass and tie resolution to a
separate Cartesian-product calculation with rational weights, zero
tolerance. Exercise nonuniform restricted support and uniform draws with
replacement (Python 3.13 Random, fixed seed, plus-one correction) separately
as synthetic arithmetic diagnostics only. They cannot enter T07's registered
test. No unknown mechanisms, direction inference or evidence of equivalence.

Shift nuisance genes and change depth or recovery to challenge estimated
normalization and labels. Test the unchanged raw endpoint as the admissible
control. Include a heterogeneous potential-outcome example with an extreme
positive observation despite a nonpositive average. With eight uniform flips
and 50,000,000 ppb require refusal for m=20,000 before observation because
1/256 exceeds 1/500000. Five hypotheses can clear this necessary screen.
Extra draws cannot change the exact limit. No protected dispatch or spending.

Run the [workflow](../../WORKFLOW.md) including the focused T11 suite.
Use bounded fixture matrices and T07 record limits. Preserve exact attempts
and test outputs locally. Independent qualification, T05 comparison by T13,
real cohorts, deployment, integration and clinical authority stay outside
these software trials. Clinical release remains false.
