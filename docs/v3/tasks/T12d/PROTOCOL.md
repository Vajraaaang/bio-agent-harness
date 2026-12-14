# T12d fixture protocol v1

Frozen before implementation on 6064dca16cf643ca1ffcc37646ae94f6839c10b8.
[R2.1](../../SPECIFICATION.md), [T00 revision 1](../../../../contracts/v3/README.md),
[T07](../T07/README.md) and [T10](../T10/README.md) govern. These choices
belong to the software fixture. They establish no user research parameters.
Use synthetic public fixtures only. Never open a protected partition. A second
public panel plays its role in perturbation tests.

## Inputs and reference

Use two disjoint signed T06 raw integer cell matrices and their independently
checked donor sums. Rebuild both T07 designs from the live source and require
identical retained input bytes, compatible cell selector, assay, mask, arm
orientation, batch levels, environment and question. Reconstruct permutations,
unit membership and sums by hand. Use all cells or the complete verified
selector. No outcome exclusions, missing observations, repeated units,
untested features in programs, ambiguous aliases, unknown training history or
extra mappings. Unknown influence, an expired source or changed bytes refuse.
The count design supplies population and measurement constraints only.
No Wald, DE, confirmatory, protected, cache or publication route is invoked.

Use independent fixture truth with two or three states, two batches, eight
donors per panel, balanced arm allocation and explicit training donors 0–3.
Hold out the other donors entirely from fitting. Use marker amplitudes
3 and 31 against a background of 1 and an additive technical shift on the
log scale made by multiplying one plus the counts by four. A second panel
changes an orthogonal marker. Independently derive corrected coordinates,
order, per-donor expression summaries, motif frequency ratio and diagnostic
values using scalar arithmetic, exact integers and explicit labels. Compare
keys, status, sets, counts, lineage, conservation and refusal codes exactly.
Use absolute tolerance 1e-10 for real values and tie comparisons. Run once
per case under the frozen environment, retain failures and investigate any
correction separately. No tuning or outcome-based exclusions.

## Comparison

Freeze T07 absolute-error selection with no exclusions, abstention on
fit failure and no winner on ties. Require all three candidates in the
record. Use a hard maximum residual displacement of 0.25 of a state gap.
These deliberately stringent engineering checks are for separated synthetic
states. They have no general biological calibration.

1. Keep variable training features in the approved mask. Compare log1p
   of counts per fixed externally specified exposure to log1p of counts
   per 10,000 total measured counts in separate frozen runs. Total depth
   uses the entire measured axis. Never recover raw status after either.
2. Fit an unintegrated control, additive batch-mean correction to the
   grand mean and complete smoothing to the pooled centroid as the adverse
   candidate. Batch centering assumes comparable composition. Challenge it
   by changing state proportions. Retain the two highest-variance dimensions
   after integration, ties by feature key, centered using training means.
   These projections are transparent fixture methods. Nonlinear manifold
   learning, learned reference transfer and new dispatch are out of scope.
3. Predict held-out labels by nearest training state centroid. Ties are
   unassigned. Require perfect held-out recall in every state and unchanged
   correct labels on refitting after removing each training donor. Check
   every state and batch on both panels. Measure the worst within-batch
   pairwise state separation relative to unintegrated normalized features.
   Require at least half each reference distance. A flat representation,
   erased population or missing reference cannot win. Score mixing by
   the largest same-state batch-centroid distance divided by the minimum
   reference state distance. Minimize worst-panel error among passing
   candidates. Keep all errors, ties, failed gates and rejected alternatives.
4. Record the feature, normalization, integration, embedding, annotation,
   inferred-order and program inputs, fitted values, fit and application
   keys, access, prior disclosures, annotation and reference closure. Refit
   separately and jointly. A30 requires changing either panel alone to
   change the other panel's jointly fitted result. Separate fits must leave
   the untouched numerical output invariant. Shared metadata, selection or
   references bar independence even if the perturbation is numerically mute.
   Do not select on a contaminated benchmark. Selection always sees both
   panels, including held-out scores. No output establishes unseen evidence.

## Interpretation and challenges

- A14h requires a failure on pooled centroids even with zero residual batch
  distance. Repeat with absent states, unequal recovery, no technical
  shift (tie), missing diagnostics and unstable training. Require a unique
  passing correction on the balanced positive control.
- A33 shifts several other features and library depth with fixed null
  counts. Verify the normalized endpoint against direct fractions and
  compare the fixed exposure control. Inspect predicted membership and
  record missing states. Neither control establishes partial-null invariance.
- A11 uses research-only binomial half thinning. The independent-Poisson
  premise is unverified. Never claim fold independence, donor replication
  or exemption, including under overdispersion. Use keyed PCG64 with
  fixture seed 17, check exact conservation and the realized half-fraction
  within six conditional standard deviations before yielding. Zero total,
  disabled diagnostics and omitted closure refuse. Exercise chunk boundaries,
  current permission on resume and copied unsplit labels. Do not concatenate
  folds. No significance test or optional diagnostic bypass.
- Project onto the line from the first to the last prespecified training
  centroid. Check endpoints 0 and 1 and reversal under swapped anchors.
  Report observed time separately. No lineage branching, elapsed time
  or causation follows. Compute expression program means, descriptive
  Pearson association, curated membership, motif-hit frequency relative
  to the measured eligible universe and candidate ligand/receptor expression
  products per donor. Preserve missing estimates and zero variance. No
  direct binding, signaling, formal enrichment test or mechanism claim.

Limit each fixture panel to 128 cells, 32 features and 16 donors. Limit
provenance to 64 external nodes. Use T01 byte/record limits and no more than
100 rows per split page. Restart deterministic computation at its boundary.
The trusted host retains prior attempts, evidence and immutable inputs.
No T10 scientific worker, real D03 or D04 evidence, release authority,
protected isolation, independent qualification or end-to-end case closure.
