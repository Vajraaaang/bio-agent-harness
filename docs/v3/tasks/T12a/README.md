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
