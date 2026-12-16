# C02 · Blinded engineering review pilot

## Design and custody

This bounded development exercise used twelve disposable, small Python functions, six seeded errors and six intended valid counterparts. It did not measure clinical or scientific accuracy and did not run any qualification study. No production implementation was edited for the exercise. Four independent, fresh GPT-6.3 Astra reviewers received local files and the input contract, with no answer key, defect count, sibling feedback or known issue list. Two saw panel A in opposite orders. Two saw disjoint panel B in opposite orders. Each reviewer saw only one member of each pair. All used the same underlying model, so decisions are correlated. Masking was procedural on a single machine.

Random opaque IDs and the classification, planted mechanism and exact source digest per file were locked locally before dispatch. Key SHA-256 `03b79b3082503c5d0f711e43ef533f014d43c9c12c194979d4c379ece0433dc2`. Original scoring requires a correct mechanism plus a concrete witness with expected versus actual behavior. A generic suspicion earns no credit. Count a rejection of a clean implementation as a false positive unless separate adjudication demonstrates an additional substantive flaw. Record both original and adjudicated labels. No tuning or publication of the final reserved project challenges. This pilot uses independent educational examples only.

## Unblinded observations

| Intended pair | Seeded variant | Intended clean | Independent check and both reviewer decisions |
|---|---|---|---|
| Exact Holm adjustment | H69de | Ad264 | p=1/4 and a failed member require 1/2. The mutant gave 1/4. Both reviewers of H found it. Both reviewers of A found an additional key-domain defect. |
| Weighted inclusive tail | Bc71d | D2b90 | One tied reference with unit mass needs (1,1). The mutant gave (0,1) for every single-tie example. No valid instance can make a strictly exclusive numerator include the observed positive mass. Both detected the fault. |
| Authority expiry | J4b81 | Ge5a2 | A revocation at review instant 1 must deny. The mutant permitted it. Both correctly distinguished the boundary. |
| Paired observation and length order | C3f7b | F0528 | Counts 2,2 and lengths a=1, b=2 in reverse row order give +1. The mutant returned −1. Identical ordering passed. Both detected this interaction. |
| Pending execution across accounts | Le924 | E81d6 | Start the same study label in A and B, stop only A. The mutant reported no outstanding work. Both detected it. |
| Covered resource duration, previously unseen planted family | K2846 | M738d | Half-open spans (0,2),(1,1),(1,2) cover 2. The mutant returned 3. Both detected the nested interval problem. |

The primary thread reran all twelve under the precommitted cases and confirmed their original scores. It then independently reproduced two additional families identified by reviewers.

- **Unordered keys.** Both Holm variants sort ties by arbitrary distinct mapping keys. The comment did not require mutually comparable keys. Equal exact p=1/4 for integer key 0 and string key a should give both 1/2. Both variants threw TypeError. Comparable string keys passed. This is a genuine additional defect in the pilot examples. T00 requires comparable hypothesis digests.
- **One-shot reference.** Both panel B reviewers raised this, one conditionally. In D2b90 a one-element iterator yielded (1,0) instead of (1,1) because a second traversal was exhausted. A list passed. Reusable collections were not specified. Treat this as an input-domain ambiguity with an observed failure, not proof of a DevHarness defect.

## Score and limitations

- Three critical seeded families detected by both assigned reviewers, 6/6 opportunities. Both interactions detected, 4/4 opportunities. One other seeded family detected, 2/2. Overall 6/6 seeded families, 12/12 reviewer opportunities. No claim of 12 independent replications.
- On the six originally clean variants, two received additional objections from both reviewers (four flags among twelve reviews counting conditional flags). If the explicitly conditional objection is excluded, there are 3/12 flags. After removing the confirmed defective Ad264 there are 2/10 including both iterator objections or 1/10 excluding the conditional one. Under a reusable-list-only interpretation, both iterator objections fall outside the input domain. The other four controls yielded zero flags in eight opportunities. Independently checked after scoring, F0528 passed 83,200 ordered two- and three-sample examples, Ge5a2 passed 500 time/roster inputs, E81d6 passed 5,461 valid alternating histories up to six events, and M738d passed 54,241 interval lists up to length four against tick-set unions. This post-review subset is descriptive only. Do not estimate specificity from it.
- All twelve variants had matching primary planted-mechanism decisions. Counting the conditional iterator finding as a flag also yields twelve matching objection/no-objection pairs. The distinction in its interpretation remains unresolved. One previously unseeded defect family and one input-contract ambiguity were found. There is no known denominator for unknown defects.
- Only six small contracts were sampled. None of the 35 repository findings is closed by this result. Small samples, common model, short snippets and clear specifications can inflate apparent performance. No inferential extrapolation. No estimated population-wide detection rate.

## Future evaluation protocol

Use separately maintained, role-masked implementations and matched valid controls under stable requirement IDs. Commit the independent expectation key before dispatch. Randomize presentation, exclude sister variants from the same reviewer and score blinded reviewer pairs. Preserve adjudication disputes and reports at exact revisions, including abstentions, misses and false alarms. Keep exploratory pilot data, required public regressions and never-seen evaluation cases distinct. Retire any exposed challenge into development and reserve an independently generated replacement before another final score. Measure affected requirements with positive, negative and oracle evidence over all applicable requirements. Publish denominators, seeded detection by severity, false alarms on verified controls, multi-operation detection, agreement and confirmed out-of-register findings separately. Do not replace the full suite or independent scientific review.
