# T05 independent evaluation fixtures

These are evaluator-owned software controls for A12 and A36. They run under Python 3.13 with the repository lock. They do not open protected assignments, call a V3 estimator, grant eligibility, qualify a method or establish biological replication. All D01–D09 resources remain exposed and unevaluated. Clinical release stays false.

## Reproduce

From the pinned checkout with staged development dependencies, run

```bash
export UV_OFFLINE=1
uv run --frozen pytest tests/v3/evaluation tests/test_evals_end_to_end.py -W error::RuntimeWarning
uv run --frozen python -c 'from evals.reference.protocol import MANIFESTS; print([(p.phase,p.digest) for p in MANIFESTS])'
uv run --frozen python -c 'from evals.runner import run_eval_suite; print(run_eval_suite().model_dump_json(indent=2))'
```

### Inputs and custody

[Protocol definitions](../../../../evals/reference/protocol.py) fix the family, alternatives, first-slot sentinel, source, design, trial count, thresholds, tolerances and ordered one-sided specifications before scoring. These local records use the T00 vocabulary and separate fixture identities. They are neither signed T00 envelopes nor a storage service. The local fingerprint uses SHA-256 over the UTF-8 prefix `t05/1/<domain>`, a zero byte and compact, sorted ASCII JSON, with exact fractions represented as numerator and denominator. The test source defines the generated inputs and deliberate corruptions.

| Phase | Manifest SHA-256 | Content |
|---|---|---|
| development | `fb9b3a6666d7b2f2838fbaad41efd355154c6d52b208bb4abe8f3055ec293189` | Two synthetic accounting cases per stratum |
| calibration | `6d52b4cfdc169bfe8c8bb37d3e67224d40fe80d5cf5df5535ab6286d82fb78be` | Four separate accounting cases per stratum |
| locked | `d047f17f0f0eac8bcf79576136f6671ade3ed56282a66f4b5a4a0cbcecd0b0d8` | Unavailable independent custody, no enrolled cases |
| external | `f58e59a77e61b29ecfe00ea90ae10b7fad83e5b467b467bca8f782b94545fefc` | No independent validation input or enrolled cases |

Synthetic trial IDs, seed identities, aliases, related blocks and fixture IDs are deterministic. Reconstruct each enrollment from the evaluator's protocol. Check all phases for overlap and require an ordered, disjoint prior-attempt prefix for repeat accounting. The trusted inputs are the evaluator's original protocol, case generation, unit roster, complete attempt history and actual observed rows. A duplicate result relabeled outside this boundary or an undisclosed prior attempt requires independent custody evidence. Replaying a public fixture gives no new evidence. Locked and external templates refuse execution even with a caller-supplied roster. Their placeholder design and size do not prescribe a future independent study.

### Reference scope

- [Design](../../../../evals/reference/design.py) takes synthetic integer roots and a curated library map. It joins both axes, namespaces barcodes, checks wide sums and returns exact membership. Related units, mixed-specimen technical sums, cross-batch pooling, missing pairs, unmodeled repeats and rank failure are refused. Multiple technical libraries can contribute to one unit. A missing group has no row. An observed zero has a row. This restricted fixture does not authenticate input provenance, pool multiple biological specimens by inference or implement general COUNT-1.
- [Randomization](../../../../evals/reference/randomization.py) uses an independently fixed block roster and a single raw endpoint per feature with fixed inclusion and labels, no offsets, no nuisance fit and no interference. This makes other features irrelevant under partial nulls. The evaluator reconstructs every legal assignment for 2–16 pairs and the full arithmetic mean of active minus control. Mask bits follow T00 least-significant-bit order. Ties count in the upper tail. Conditioned and unequal masses are diagnostic controls. The finite-draw diagnostic uses Python 3.13 Random with the fixture seed, uniform sampling with replacement and the plus-one rule. Neither extension is accepted by the exact paired candidate comparison.
- [Family](../../../../evals/reference/family.py) fixes the Cartesian product before fitting. Preserve ordered rows and require explicit reasons for missing fits. Pad only inside BH and Holm, sorting equal probabilities by fixture digest. Use rational comparison at four fifths of the slot allocation. With eight fair flips the optimistic 1/256 exceeds 0.04/20,000. Extra draws cannot repair that. Realized ties can make the minimum larger. Only the specified Fisher sharp null may be rejected. No average effect direction, interval or replication follows.
- [Study accounting](../../../../evals/reference/trials.py) is a separate arithmetic test on evaluator-provided tables. It reconstructs rejections from exact fixture probabilities and known truth. It cannot establish that a reported fit was obtained from a particular estimator. The program event is any false rejection across slots within a study. Power and optional artificial coverage concern the fixed first-slot sentinel. An explicit failed slot or failed fit counts once per affected study for numerical failure. A failed or abstained slot, all-missing slot or missing sentinel counts as a no-call. Missing sentinel outcomes remain in power and unconditional coverage. Conditional coverage and bias use observed intervals and estimates respectively. FDP uses all reported rejections in one study and zero for no rejections. The complete-table control requires a global null and a powered partial null, each with at least 10,000 opportunities and no missing fits. Its arithmetic screen cannot award any release gate.
- For attempt r the total confidence error is 0.05 divided by 2 to the power r. Split it across all K prespecified bounds. Use one-sided Clopper–Pearson limits and actual ppb allocations. In the hand-constructed two-stratum control K is seven. 300 of 10,000 studies each reject two correlated nulls. The upper limit is about 0.03489. It clears 0.05 and fails 0.005. The lower power limit for 8,300/10,000 is about 0.81968. These constructed rows test denominators and arithmetic only. They are not simulations of method performance.

### Compatibility and open gates

The V2 `EvalScorecard` reader preserves `devharness.evals/2`. New `run_eval_suite` output is `devharness.evals/3` with benchmark and release rows. Its `passed` field covers executed software cases only. The historical V2 calibration smoke checks retain their original scope and cutoffs. The current schema checks the exact case, cohort, benchmark and gate inventories. The D08 hook rejects duplicate observation keys and compares stage-wise detection on the supplied layer against an independent reader and abstains from embryo DE. A stage or capture name supplies no embryo mapping. With both files absent the runner skips the hook. With either present the runner records a typed D08 case. Its stage_status pair follows E9.5 then E10.5. Only independently matching counts appear in a stage description. A missing or invalid partner or absent marker panel leaves the combined assessment NOT_EVALUATED in the skipped cohort inventory. Such an attempted case has passed=false and retains the other verified description. With two assessable inputs a reader mismatch yields FAIL and counts as evaluated. Exact agreement yields PASS for this descriptive check only. V3 rejects plain D08 cases missing stage evidence. The historical V2 reader is unchanged.

Dense and sparse numeric data must have quantitative HDF5 storage and compatible advertised encodings. Sparse coordinate and pointer arrays must be true integers. A nonzero enumeration is never a detection count. Each reader traverses the storage order in slices of at most 1,024 count values. Axis metadata and uniqueness sets remain proportional to their respective axes. Even two successful local hooks cannot set `real_cohorts_verified` without independent evidence. No sealed V2 record changes.

### D08 storage limits

The hook assumes a fixed local H5AD file per stage. It checks each consumed path component for a hard link before opening it. It refuses soft and external links, virtual datasets, external raw storage, null dataspaces and empty axes. This applies to observation and feature keys, labels, categorical codes and categories, nullable masks and values, dense counts and sparse data, pointers and indices. It does not scan unrelated layers.

The supported profile uses allocated internal contiguous storage or incrementally allocated chunks covering the full logical grid, including edge chunks. It accepts unfiltered data and supported lossless HDF5 filters (deflate, shuffle, Fletcher32, LZF, SZIP and N-bit). Compact, early-allocated, nonincremental chunked and other filtered layouts are outside the profile. Early allocation can make unwritten fill look fully materialized. Explicit stored zeros are retained. Empty sparse data and indices represent zeros only when the nonempty shape and complete pointer array agree.

Allocation metadata cannot distinguish every unwritten element within an allocated chunk or contiguous extent. A fill value equal to a measured value cannot resolve that uncertainty. This check establishes neither complete write history, raw-count provenance, correct cell annotation nor scientific validity. The descriptive result concerns the admitted stored representation only.

T13 must bind actual invocations, verified data and assignment provenance, transformation validity, predeclared scope, independently sequestered trials, cumulative attempts and signed assessments. T19a must exercise the whole permitted policy, including unavailable real cohorts, refusals, adverse selections, failures and recovery. T19b reconciles release. I04 and I05 stay open. These controls neither execute those trials nor establish biological L2 or L3.
