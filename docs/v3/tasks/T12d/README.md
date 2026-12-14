# T12d learned representations

The [frozen fixture protocol](PROTOCOL.md) precedes the first implementation.
This task adds host-side numerical adapters under
`devharness.bio.methods.representations`. Only **public software fixtures**
are supported. The second synthetic panel models a partition boundary.
Both panels are exposed. Outputs carry no freshness, independent validation,
clinical, testing, signature or dispatch authority.

## Host contract

1. Supply a pinned T01 Codec for [T00 revision 1](../../../../contracts/v3/README.md)
   in public mode. The trusted Host combines [T07 Source](../T07/README.md)
   with two ports. `current()` returns canonical `representations.fixture/1`
   bytes under the current authorized scope. `read(digest, size)` returns
   exact immutable native bytes. Require T02 permission and current T06
   admission at each use, including the raw cell root. The host independently
   authenticates the complete derivative, reference, exposure and alias
   graph, training labels, held-out truth, externally fixed exposures,
   environment, implementations, approved compatibility evidence and budget.
   Never implement this port from a caller description or a historical receipt.
   The software double uses signed admissions and opaque host evidence leaves.
   These records do not constitute a resolvable publication graph.
2. Use two `design.fixture/1` exploratory T07 requests with compatible
   populations, selectors, measurements, arms and feature masks. Supply
   independently retained `design.inputs/1` bytes and digests. The adapter
   uses `verify_consumption` for the approved population, units and axes.
   T07's count model and benchmark settings describe a separate endpoint.
   No count test is fitted. T12d builds a separate T07 Benchmark and
   SelectionProtocol with the representation MethodIdentity roster and
   IntegrationOptions. TrajectoryOptions commits the ordered training
   anchors and association-only rule. An empty reference axis denotes no
   recorded collection time. A single T07 time label stays a reference.
3. Call `adapter.freeze(codec, host)` before opening numerical inputs.
   Retain its digest, original bytes, evidence and chronology independently.
   `adapter.compare(codec, host, retained)` replays that freeze, consumes
   admitted raw cells and independently checks the exact sums against the
   aligned aggregate. Keep the immutable `representations.result/1` report
   together with its Evidence records and objects. Inspect every decision,
   failure and selection dependency. A non-null winner applies only to that
   engineering comparison. The score uses known held-out labels on **both**
   panels. Neither panel is available for unseen validation.
4. `split.split(codec, host, retained, page_size=...)` accepts the same
   study. Each `representations.split/1` page keeps the panel, donor,
   observation, source of each unsplit label and transitive provenance.
   It cannot make those labels independent. One keyed PCG64 stream per cell
   uses the little-endian SHA-256 of canonical
   `["binomial.half/1", 17, partition, key]`. Check both panels before
   the first page, then repeat the draws without collecting the folds.
   A failed diagnostic or changed grant aborts. Discard incomplete streams
   from computational use and retain the attempted prefix in history.
   There is no NB dispersion estimation, conditional independence
   certification or remedy for outcome-based selection.

## Limits and interpretation

The input profile is one raw u64 cell root and its verified full donor sum
per panel, independent units, two batches, two or three known states and a
single compatible question. Require distinct cell keys across the panels,
one relatedness block per donor and disjoint T03 cohort closures. The host
pins every origin as a root observation, external reference, learned
derivative or copy in topological order. Missing parents, cycles and unknowns
refuse. Externally learned inputs without donor-specific holdout proof,
joint fits, prior disclosures and cross-panel influences withhold selection.
Shared or misdeclared identities outside the authenticated snapshot cannot
be discovered from labels alone. No partition lifecycle changes occur.

T00 TrainingLineage and InformationClosure preserve the full stage chain,
fit and application keys, parameters and inputs for each fit and deletion.
A failed fit retains its completed prefix, reason and omitted unit. The
outer report binds selection to all alternatives, prior evidence and both
truth sources. Reconstruct realized settings through the exact retained
study, T07 manifests and stage objects together. Input errors raise a
custody refusal. Retain the original failed request and current evidence.
No implicit retries, exclusions or fallback estimator.

Distances and centroids use cells as descriptive observations. The
comparison makes no donor-level statistical estimate. Means can move with
composition. The two-coordinate projection can discard a real state.
Inferred order projects onto the first-to-last centroid direction,
without clipping or assuming branches or elapsed time. Programs use
normalized eligible expression before integration. Per donor, Pearson
association compares the regulator to the mean of curated targets. Motif
representation compares the fraction of program members with a hit to
that fraction in the fixed eligible universe. The candidate interaction
multiplies mean ligand in the predicted first state by mean receptor in
the last. Missing states and constant association inputs return missing
estimates with reasons. No promoter binding, causal network, physical
interaction, formal enrichment, partial-null validity or significance follows.

The [protocol](PROTOCOL.md) bounds the in-memory cell inputs. Raw counts
are at most 2³¹−1 per entry. T01 limits individual records to 1 MiB and
the evidence builder to 4,096 records and 16 MiB. The host reserves at
least 512 MiB memory and the evidence ceiling in storage. Apply the
smaller of 1 MiB and the output budget to the report or cumulative split
pages. The host owns process accounting and retention. [T10](../T10/README.md)
executes only its fixed worker. No new runtime path, live grant,
process isolation, scale or operational qualification is claimed.

## Verification

In the assigned checkout follow the [common gates](../../WORKFLOW.md)
and run these commands with a fresh absolute output directory.

```bash
UV_OFFLINE=1 uv run --frozen pytest tests/v3/t12d -W error::RuntimeWarning
UV_OFFLINE=1 uv run --frozen python -m tests.v3.t12d.trial "$out"
```

The trial retains study, T06 receipts, proof, matrices, design controls,
freeze, result and wire preimages. Fresh fixture keys change digests across
trials. Replay of the same retained fixture must agree exactly.

| Case | Independent software controls | Unavailable evidence |
|---|---|---|
| A11 | test_split checks counts, units, diagnostic, page order, copied history and revocation | T08 authority and T20 validity |
| A14h | test_controls and test_programs check erasure, perfect mixing under collapse, missing strata, refits, recovery shifts, ties and scalar program scores | Real conservation and integrated review |
| A30 | test_influence changes each side alone, swaps training labels, inspects actual wire ancestry and tests external copies | Domain history, physical isolation and protected execution |
| A33 | test_influence checks the entire normalization path against exact fixed and depth denominators | Endpoint-specific validity, T11 and T13 |
| SCI-01–05, SCI-10, STAT-05–07, STAT-10 | test_inputs refuses changed source, unit reuse, altered consumption, missing labels and insufficient budget | Full downstream validation |

The first perturbation exposed floating-point reordering of tied features.
The corrected ranking uses the frozen tolerance and key order. A separate
one-byte budget test exposed missing output enforcement. Both regressions
remain. The original V2 calibration, kernels, skills, contracts and
interfaces are unchanged. D01–D09, T19a integration, deployment, migration,
biological qualification and release remain NOT_EVALUATED by this task.
`clinical_release_allowed = false` permanently.
