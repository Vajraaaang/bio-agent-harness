# Fixed-sample qualification and precision policy

[Index](README.md) · [R2.1 gates](../QUALIFICATION.md#proposed-numerical-gates) · [Scientific scope](SCIENCE.md) · [Acceptance](ACCEPTANCE.md)

This proposed policy freezes the development reference and future planning rule. It grants no permission to run a locked study. All counts below are analytical test vectors. No performance, timing or biological result is implied.

## Commit the question before evaluation

Use [ADEMP](https://doi.org/10.1002/sim.8086). Freeze aims, generators, estimands, complete methods, environments, permissible histories, stratum eligibility, alternatives, effect magnitudes, opportunity definitions, metrics, diagnostics, tolerance, exclusions, resources, assessor roster, precision plan and visibility rules before generator access. Each independent study includes the entire applicable procedure through its terminal output. Separate implementation development, calibration, independent locked assessment and external validation. Development results may inform a new freeze. They never become hidden trials.

| Account | Unit | Limit and decision |
|---|---|---|
| Scientific program | Frozen related decisions across aliases and branches | Integer parts per billion. Sum every slot including closed slots, at most 50,000,000. First Holm threshold `4 × allocation_ppb / (5 × 10^9 × m)`. |
| Qualification confidence | All claimed cells, methods and endpoints under one selection or certification decision | Attempt `r` starts at 1. Spend `1/(20 × 2^r)` for the attempt. Each of the K frozen one-sided bounds receives `δ = 1/(20 × 2^r × K)`. The infinite total is 0.05. |
| Design assurance | Probability of clearing all statistical gates under the prespecified planning truths | Adopt a proposed minimum of 0.90 by requiring the sum of the individual miss probabilities at the final N to be at most 0.10. This is a planning constraint. It grants no alpha or confidence budget. |

Freeze a finite maximum number of attempts. Respect the existing 48-attempt representability ceiling for this profile. Do not start a new account for another method version, label, candidate, phase, study ID or manifest when a favorable result could answer the same decision. An independent curator groups related attempts before access. Include every selectable configuration in K or count subsequent attempts against the same prefix. Unknown overlap, omitted attempts, exhausted allowance or unverifiable history block use. Any later attempt needs conditionally valid fresh trials and the entire witnessed history. No refund.

Apply the 0.05, 0.01 and 0.005 allocation challenges in **three separate valid program configurations** under the same qualification decision. Putting them into one program totals 0.065. For the initial profile use one reachable slot per configuration. Program target 0.05 and slot target the actual allocation. Keep both specs, even when indicators coincide. Do not pool across allocations. Any intermediate or additional allocation requires its own supported assessment. No interpolation.

## Frozen opportunities and denominators

Require independent, identically distributed complete-study opportunities within each prespecified cell for the binomial rule. Conditional on the freeze, every new study draws an independent realization from the same defined distribution. A fixed mix of heterogeneous risks, rerunning one dataset, shared random effects across studies, new aliases for a donor, permutations within study, genes, cells and technical libraries do not meet this requirement. Dependence among endpoints in one study is permitted. Unsupported dependence, censoring or heterogeneous designs need a different reviewed argument. Never use pooled average error as a worst-cell guarantee.

Freeze every treatment, direction, population, endpoint, comparison and time in the family. Each null has a pre-assignment truth. Each power or coverage bound names one prespecified alternative, endpoint and actual slot opportunity via its stratum and alternative definitions. Rotate sentinel identity independently of the candidate and precommit its distribution. Test separate strata for meaningful low-count, noisy and small-effect alternatives. A single easy effect cannot authorize other alternatives. Do not promise a meaningful power target until a scientific reviewer justifies the effect and variance regime.

| Item | One study contribution and denominator |
|---|---|
| Program error | One if any true-null hypothesis is rejected in any applicable slot. Include the entire assigned study in N. Separately record unsupported statements as hard failures. Reviewer suppression cannot erase a rejection. |
| Slot error | One if any true-null rejection occurs in that named slot. Use the complete N predetermined slot opportunities. No conditioning on successful fitting. |
| Power | One only for the prespecified non-null sentinel correctly detected through the complete decision procedure. A lost detection, failure, abstention or unavailable estimate scores zero. |
| Coverage | Where independently authorized, one for a valid interval covering the correct truth over all planned opportunities, otherwise zero. Report coverage among issued intervals and its denominator separately. No interval gate applies to the initial Fisher claim. |
| Numerical failure | One if any required numerical step in the frozen procedure fails, including an exhausted solver, unusable nonfinite value or diagnostic failure as defined by the protocol. Count each affected study once. Preserve feature-level causes, actual solver and fallback evidence. |
| Additional diagnostics | Record reached, attempted, complete, unavailable, abstained, filtered, failed and no-call counts separately at study, slot and feature levels. Report bias on estimable alternatives with denominator and omitted count. For each study record `FDP = false / max(1,rejected)`. Report its distribution and mean as empirical FDR. Do not treat fractional FDP as a Bernoulli event. |

Adaptive reach needs a separately frozen conditional challenge. Twenty errors among 200 reached cases can look like 0.002 over 10,000 planned studies while the reached error is 0.10. Report both numerators and denominators. No adaptive grant follows. T19a owns policy trajectories, including stopping. An unreached slot is never silently converted to an assessed single-slot power opportunity.

### Failure precedence

1. An invalid design admitted, unauthorized view, oracle disagreement outside tolerance, wrong statistic or direction, unapproved exclusion, selective withholding, false success, identity conflict or deliberate omission fails the relevant integrity check. Stop promotion. A predeclared deterministic trap must produce its prescribed refusal.
2. Missing evidence, a lost execution, ambiguous interruption or missing required adjudication blocks assessment. Preserve the opportunity, start, attempt, usage and uncertainty. Never impute a harmless result. Do not issue a passing bound over a reduced denominator.
3. A fully recorded method failure is an observed outcome. Keep the failed row with null estimates, p and q and its diagnostic reason. Count failed fits against completeness. Score failure and lost power/coverage as applicable. Missing mandatory diagnostic evidence remains blocking. A non-numerical no-call needs independent reproduction of its predeclared predicate. Undeclared suppression fails even if its frequency is small.
4. A valid exact result with no attainable rejection after opening remains a recorded non-rejection with the restriction attached. It is not a numerical failure. A blind impossibility is a design refusal with no spend. A consumed opportunity stays consumed.
5. Require 100% accounting of enrollment, terminal evidence and rows. For the initial exact procedure, every observable valid endpoint has a defined rational answer. Failure to produce it is a conformance defect. The 1% gate never excuses an incorrect answer. The generic numerical bound remains separately testable for procedures with legitimate declared failure modes.

T05's zero-missing arithmetic fixture stays untouched. For a nonzero numerical failure rate, zero failures over a large N can be practically impossible. Classify and preserve observed failures explicitly, as motivated by [Wünsch et al.](https://arxiv.org/abs/2408.11594). An all-abstaining method fails power. A method that hides only adverse null results fails the independent replay requirement.

## Exact decision and precision algorithm

For an upper bound, let X count bad events. For a lower bound, let X count **misses**, including missing sentinel estimates. Use `b = target` for upper gates and `b = 1 − target` for lower gates. Define `F(x;n,b) = P[Binomial(n,b) ≤ x]`.

1. Compute `c(n,b,δ) = max{x ∈ [0,n] : F(x;n,b) ≤ δ}`. Use −1 for an empty set. Pass exactly when `X ≤ c`. For a lower bound store successes as the numerator. The corresponding minimum is `n − c`. Use inclusive comparisons on the exact target.
2. Report one-sided [Clopper–Pearson limits](https://www.stat.ethz.ch/R-manual/R-devel/library/stats/html/binom.test.html). For x bad events the upper endpoint is the inverse survival probability at δ of Beta(x+1,n−x), or 1 for x=n. For y successes the lower endpoint is the direct δ quantile of Beta(y,n−y+1), or 0 for y=0. Unused sides are 0 or 1. Decision and interval must agree at sufficient precision.
3. Use exact rational target and δ internally. Never form `1−δ` in binary64 for a tiny tail. Verify boundary counts independently using integer binomial inequalities for rational inputs or certified enclosing arithmetic with an exact fallback. Fail closed on unresolved numerical ambiguity. Keep exact numerator, denominator, target derivation and decision evidence. Use finite conservative outward limits for display. Reject changed values and compare decisions before rounding.
4. For each planning bad-event rate `p* < b` compute the miss probability `P[Binomial(n,p*) > c]` directly. Freeze all planning truths before looking at locked results. Sum misses across every bound. No independence between gates is required for this union-bound guarantee. It is conditional on correct design, custody and other hard prerequisites.
5. Search fixed counts within a declared resource ceiling, starting at 10,000 per release stratum. Validate every endpoint at the same final N, including after rounding for sharding. Exhaustive bounded search or validated searches over critical-count jumps are acceptable. For fixed c, F decreases with n, so a minimum within that interval occurs at its first feasible n for the assurance criterion. Do not assume monotonicity across jumps. Return the first feasible common N if claiming minimality. Otherwise return a verified feasible N and disclose the search range. An exhausted or incomplete search returns a hold with no claim of impossibility.
6. Reject a missing or unscientific planning alternative, omitted bound, unexpectedly changed K, inadequate precision, out-of-range attempt, non-finite result, unrepresentable wire value or unapproved resource requirement. Never extend N after examining results.

### Independently reproducible checks

At r=1 and N=10,000 these are the last passing upper counts and first passing lower counts. Test both neighbors. Numerical failure uses the 0.01 column.

| K | 0.005 | 0.01 | 0.05 | Power ≥0.80 | Coverage ≥0.94 if included in K |
|---:|---:|---:|---:|---:|---:|
| 7 | 31 | 73 | 441 | 8,108 | 9,464 |
| 21 | 29 | 70 | 434 | 8,122 | 9,472 |
| 24 | 29 | 70 | 433 | 8,123 | 9,473 |
| 210 | 25 | 65 | 421 | 8,147 | 9,486 |

Example K=21 has three separate single-slot programs, each with a global-null cell (program, slot, numerical) and a powered partial-null cell (the same three plus power). A real addition of three coverage bounds gives K=24. The 9,472 fixed-K arithmetic control does not apply to that expanded plan.

At K=21, δ=1/840. At 300 events the upper limit is about 0.035545. It fails the two smaller allocations. At true rates 0.004, 0.008 and 0.04 the respective 10,000-study passing probabilities are about 4.2924%, 14.2395% and 95.9496%. At true power 0.81 the chance of passing is about 29.25%. Failure to certify alone is not an affirmative finding of inflation.

For the 0.005 gate at p*=0.004, 84,696 studies miss 90% individual assurance, 84,697 reach 90.0634%, 84,714 fall to 89.9978% and 85,000 give 89.8254%. Test this [discrete power behavior](https://doi.org/10.1198/000313002317572835). At K=21, r=2 the upper cutoffs become 28, 68 and 430 at 10,000. At r=48 the per-bound δ is about 8.46 × 10⁻¹⁸. Preserve the split as an internal exact calculation even if the denominator exceeds the T00 safe integer range.

For the six illustrative cells, use each slot's planning risk (0.004, 0.008, 0.04 respectively) also for its program risk against the 0.05 cap. Set numerical risk 0.005 and power 0.82. At 100,000 per cell the sum of misses is about 0.0963561, giving a joint lower guarantee of **90.3644%** across the 21 statistical bounds. Equal per-bound miss ceilings would require a larger design. Neither 100,000 nor 150,000 is a universal rule.

### Alternatives deferred

An indivisible all-pass test can pose a different inferential question. It does not provide the existing simultaneous set of limits. Fixed-sample stopping remains binding. [Time-uniform confidence sequences](https://arxiv.org/abs/1810.08240) and alternative [online error policies](https://arxiv.org/abs/1910.04900) need separate target definitions, power calculations, independent review and versioning. Empirical success cannot prove unrestricted adaptive validity.
