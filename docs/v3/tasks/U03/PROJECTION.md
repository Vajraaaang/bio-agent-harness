# U03 · R04 and R01 composition

Synthetic, public author controls for the [retirement decision](../../wave7/corrective/RETIREMENT.md)
and [verification rules](../../wave7/corrective/VERIFICATION.md) at
`25811ee3e43d78551d3f6c6d7d448edf0a142c01`. Base
`7fb267a103bfb35e6b9e17b9aa95380edc4e45f6`. Compose the design, bulk and
donor kernel files from `ad04b6d22b3735dadd58e9582ce929788d1b6872`.
These disclosed expectations precede the reviewer correction. The
independent finding concerns residual degrees of freedom for the original
basis. See [R04](RETIREMENT.md), [U03](README.md) and the R01 public controls
at that source revision. No new scientific eligibility or promotion.

| Requirement and consumer | Matched controls for workspace review |
|---|---|
| RET-06, P1-12, SCI-02, STAT-08 · bulk contrast and family review | Twelve distinct units, crossed arm and three technical labels, 12 − 1 − 1 − 2 = 8 residual df. Verify independent indicator bytes under row permutation, bare or explicit batch and reversed reference. Reject slope substitution even with a fresh digest. Reject numeric 0/2, interactions involving arm and through-origin coefficients as binary differences. Keep explicit categorical 0/2 and a full nuisance block without a separate intercept. |
| RET-06, P1-12, SCI-02, STAT-08 · donor review | Twelve donors, six cells per donor, crossed two-arm and three-batch design with quantitative age. Expect 12 − 1 − 1 − 2 − 1 = 7 residual df. Distinguish an actual categorical fit from a historic numeric slope and absent basis. Keep constant nuisance terms harmless. Check aliases, missing labels and omitted known batches. |
| RET-06, P1-11, STAT-05/06, CUST-02/07 · G5 peer chronology | First registered output precedes termination on a completed result. Use the earliest bound registration. Unknown partial access stays unknown. No pre-access closure from missing evidence. A split requires completed publication, handled by the exposure owner. |

Fixtures stipulate units and technical labels. Time, randomized assignment,
population inference, prior external exposure and independence are unknown.
The reviewed contrast is numerator minus denominator on the documented
continuous or count model log2 scale. No causal or null inference. Preserve
the complete expressed family, failed rows and independently known zero
exclusions. No refitting or change to BH, claim thresholds or sealed history.
The Q12 and Q22 limitations and A06/A11 safeguards in R04 remain in force.

## Retained checks

[Projection controls](../../../../tests/v3/u03/test_retirement_projection.py)
at `12149aed8aa21c65b065ddd621008b7f1e8559ea` produced five failures
on the ad04b6d overlay. Three nominal design digests disagreed and two
pseudobulk results lacked the new formula binding. The next development
run with the added tests at `09387f3` exposed a missing batch omission
hold and an unclassified missing registration. Five cases passed and
two failed. A later check against `d067949` exposed the projection of
a partial fold registration at 3 as if it were sufficient for the
split completed at 8. The final check leaves the outcome-blind producer's
first view unset, retaining completion for publication. The exposure
owner separately verifies split chronology in the typed audit.

| Permanent controls | Result at `269fe62a54441255c6c37dc1f8ea5df42a1e6509` |
|---|---|
| `test_registered_bulk_basis`, `test_consumed_bulk_review` | Explicit and composed bare nominal fits recover effect 5 and 8 residual df. Legacy bare slope digest refused. Reversed categorical contrast and full block accepted. Wrong direction, through-origin, target interaction and numeric 0/2 refused. |
| `test_registered_donor_basis`, `test_donor_basis_proof` | All ten fitted interval widths match the t multiplier for 7 df on the nominal design. The old bare slope consumes 8 df and gets a VETO. Missing or inconsistent formulas, aliased design, omitted varying batch and missing nuisance labels fail. Both nominal control paths pass L1 review with intact chains. |
| `test_registration_chronology`, `test_registered_donor_basis` | Earliest of two registered outputs projected before the terminal event. Missing, late or digest-inconsistent records refused. Incomplete cases have no inferred first view, so prior exposure remains possible. |

Focused Ruff and strict mypy passed. The U03 and legacy forking-path tests
passed 77/77 standalone and 77/77 in the ad04b6d archive overlay. A second
archive added the three R01 files and U01 tests at
`b20d301769273d3905d90e48e5e200318f14b714` plus the R04 forking-path
module and exposure tests at `f89876caf880073e800de59da6883131d27d5629`.
The same suites with U01 passed 200/200. All were offline, with no skips.
These are author checks, pending independent review and full integration.

The donor result and registered table metadata carry the kernel formula.
The receipt binds the result digest and table identity. The reviewer
constructs the donor indicators directly, checks rank and reconciles
the required formula. Older metadata without this proof stays historical.
The reviewer shares the public identity vocabulary, source aggregation,
bulk formula builder and numerical diagnostics with the implementation.
The tests use independently specified columns and interval widths.
Registration indicates potential visibility, never proof of human access.
These checks cannot establish authentic computation or rule out earlier
unrecorded exposure. No historical bytes, authority or spending changed.
