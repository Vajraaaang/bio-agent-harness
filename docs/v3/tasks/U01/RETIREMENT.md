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
