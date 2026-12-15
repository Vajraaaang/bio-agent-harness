# T12b spatial exploration

## Protocol frozen before implementation

[T12b](../../handoffs/T12b.md) covers A14d and A14e at the bio adapter.
The following are engineering choices for disposable public software fixtures.
They confer no scientific authority. Keep clinical release permanently false.

* Bind a host-retained design to a current T07 admission, its complete T06
  proof, a T10 eligible immutable H5AD object and a pinned MethodIdentity.
  The original fixture used revision 3. Current use requires revision 4.
  Use one unaggregated raw UMI root. Join by exact keys including library
  barcodes. Verify both axes and preserve permutations. Require explicit
  donor, specimen, section, frame and physical unit per spot. A repeated
  section is descriptive only. Retain unique donor identities separately.
* Use integer nm, um or mm coordinates, scale to nm and apply a declared
  proper quarter-turn rotation and integer nm translation. Verify transformed
  positions against explicit polygons in the target frame. Refuse collisions
  within a frame, ambiguous masks, missing or extra frames, shear, reflection,
  pixel units and unsupported storage. Accept reused local positions across
  frames. Exclude outside, boundary and empty spots with recorded reasons.
* Build a binary undirected graph at a fixed inclusive radius in nm within
  donor × specimen × section × frame. Require the entire segment strictly
  inside one polygon, avoiding holes and tangencies. K-nearest and Delaunay
  graphs can bridge gaps. Inferring a hull from expression-bearing spots
  cannot supply missing tissue evidence. Squidpy is a candidate for separate
  comparison. This adapter uses integer distances and Shapely predicates.
* Compute Moran's I separately in each connected component. For n vertices,
  m undirected edges and centered values z, use n/m times the sum of edge
  products divided by the sum of squared deviations. Under uniform relabeling
  of the fixed component, each distinct pair has expected product
  −sum(z²)/(n(n−1)). Thus the descriptive reference is −1/(n−1). This assumes
  exchangeability conditional on component, graph and values. Depth, cell
  composition, capture and anatomy can violate it. Report the same depth
  diagnostic. Do not pool disconnected groups, assume Gaussian tails,
  compute p-values, rank genes, test donors or establish replication.
  Keep isolates, complete graphs (invariant statistic), constant and
  numerically unresolved components explicit with missing estimates.
* A14e compares two approved choices. Transform counts exactly once by
  ln(1 + target × count / whole-spot library size). For documented
  log-normalized X from the same raw layer, preserve binary64 values exactly.
  Reconcile every entry with the declared recipe and independently admitted
  raw counts. Require exact zeros and relative tolerance 1e−12 otherwise.
  This allows binary64 arithmetic differences, excluding float32, unknown
  scales and arbitrary alternative normalizations. Treat a range within twice
  this relative error of the maximum as unresolved. Reject unsafe totals.
  Empty libraries require all-zero X if selected and have no analyzed value.
* Test independently with exact integer or rational segment intersections,
  explicit fixtures with concavities, holes, rotations, gaps and repeated
  labels, and mathematical reconstruction of every eligible edge. Require
  exact graph equality and zero invalid edges. Use 12 sections of three
  synthetic donors. Compare raw normalization with high-precision Decimal
  arithmetic to absolute 1e−12, selected X bit-for-bit, and Moran's I and the
  reference mean with a directed matrix calculation and exhaustive small
  permutations to absolute 1e−12. Compare keys, dimensions, counts, status,
  digests and reasons exactly. No claimed method superiority or qualification.
* Freeze adverse controls for axis, proof, frame, mask, scale, input and
  method substitution, revocation and unsupported scope. Preserve refusals
  and original evidence. No retry, automatic repair, publication or
  scientific worker dispatch. Full D05, T19a integration, independent review,
  inferential qualification, protection and deployment remain separate.

## Implemented host contract

Use `devharness.bio.methods.spatial.analyze(codec, source, key)` in the
trusted fixture host. It returns a frozen `Analysis` with a `spatial.report/1`
report and T07 Builder evidence. No exposed service calls this code.
The full SHA-256 key names the independently retained canonical
`spatial.design/1` bytes, including procedure, panel, radius, frame order,
masks, T07 Admission root, identity and assignment evidence, T10 artifact
and T00 MethodIdentity. Changing any of these requires a fresh key.
The procedure is `component_moran` version 1, implemented in DevHarness.
The trusted host pins its implementation, runtime and supporting evidence
before use. No method selection, comparison, registry edit or fallback.

1. Supply the pinned [T00 codec](../../../../contracts/v3/README.md).
   A trusted `Source.resolve` authenticates current public software fixture
   scope and the exact authorized design before each return. Reconcile its
   T10 Source with the artifact, size, content, current branch, T02
   exploration decision, T06 revision, manifest, proof and T03 curator.
   Verify the committed receipt and retained authoritative bytes against
   that revision. Use T06 current pages to check the live binding.
   Bind the physical frame registration, labels and masks independently of
   outcomes. Test fixture keys and opaque evidence references stand in
   for external facts. A caller-supplied source is outside this boundary.
2. T07's Admission reader rechecks receipt, signed roots, axes, identity and
   COUNT-1. Require one spot per library-qualified barcode, an unpooled
   donor and one distinct relatedness block per donor. Refuse unsupported
   repeats across blocks. The T07 two-arm compiler cannot describe this
   estimand. No arm contrast, assignment law, family or adjustment applies.
3. `Source.open` supplies one eligible, pinned, immutable T10 binary
   descriptor, checking the identity again on close. The adapter rehashes
   it, rechecks embedded axes and uses the T06 block reader. It re-resolves
   the snapshot before return. Keep the authoritative host checks for
   use, exposure and publication separate. The T10 fixed worker remains
   fixture-only. See [the executable fixture adapter](../../../../tests/v3/t12b/fixtures.py).
4. Retain the exact design, source and result bytes, T00 records and raw
   objects together. The report points to ParameterManifest → SpatialOptions,
   Frame → Matrix, the nm mask and the relabeling Definition. ObservationMap
   preserves source indices. Each frame returns spots in observation key
   order, exclusions, local and transformed positions, depths, ordered
   panel values, edges and components. Feature columns refer to the original
   matrix. Pattern order follows the declared panel. Included donors have at
   least one unmasked nonempty spot, including isolates. Neither donor list
   establishes replication. All-excluded frames remain present with zero
   included spots and no components. Keep DesignRefusal code, condition,
   evidence key, original failed inputs and any exclusions with the attempt.
   A failed run emits no partial analysis. Retry only through the host.

### Current admission and interrupted analysis

After [T06 revision 4](../T06/README.md#revision-4-migration), require a
fresh accepted `measurement.proof/4` with the audited primitive logical
type. Preserve proofs 1–3, historical refusals and prior exposure. Never
relabel an old proof or use its dependent design for a new computation.
A contradictory raw encoding now yields a retained `INVALID_SCHEMA`
refusal at admission for either spatial layer choice. No current pages,
spatial source or computational grant follow. The six affected layout
cases check the exact refusal, denied pages and denied proof-bound session.
Independent calls to the spatial layout check still reject the same
declarations. Later checks retain their own exact outcomes.

The adapter uses the T06 decoder classification for coordinate data and
the T06 block reader for expression. Confirmed format corruption, including
a failed HDF5 checksum, is a data refusal. Descriptor errors, ambiguous I/O,
timeouts, cancellation and interruption propagate to the caller. A typed
refusal hiding an operational failure becomes an incomplete-analysis
runtime error with its original cause. No failed analysis returns a partial
report or writes an admission receipt. The host retains the failure with
the attempt. An authorized retry resolves the original design and current
authority again, including when invoked inside an earlier error handler.
Revoked authority bars rereading. No automatic retry is performed.

[Interruption controls](../../../../tests/v3/t12b/test_interruption.py)
exercise the byte stream, both layers, coordinates, geometry, source
lifecycle and authority checks. They compare successful retries to an
uninterrupted analysis and require the admission, incident history and
ledger prefix to remain unchanged.

### Supported input

One admitted `rna` UMI H5AD root with integer `layers/counts`. Require
`obs` and `var` indexes, plus explicit string columns `donor`, `specimen`,
`section`, `coordinate_frame`, `physical_unit` in `obs`. Each row of the
integer `obsm/spatial` array is (x, y) for the observation at that same
source index. Physical coordinates and the translation in the two-row
affine matrix must fit ±(2³¹−1) nm before and after transformation. The
matrix acts on (x in nm, y in nm, 1). Use simple polygons with unique
vertices and implicit closure. Distinct regions must be disjoint.

Select `counts` with scale `counts` and a positive integer target, or
`X` with scale `log_normalized` and the exact declared target. In the
second case require binary64 X with scalar attributes
`scale="log_normalized"`, `transformation="log1p"`, `target_sum=<integer>`.
Use only the closed metadata profile in `measurement.declared_x`, including
empty or absent uns. The stored log values are consumed unchanged. The
raw layer supplies a separate validation calculation and depth in both
cases. No deduction from positivity, no recovery of counts from X.
Both matrices use dense or canonical CSR storage. Unsupported encodings
and incompatible or incomplete metadata require a separate reviewed adapter.

This small fixture profile bounds H5AD to 256 MiB, 1,024 spots, 65,536
features, 16 selected features, 64 frames, 64 polygons per frame and
8,192 accepted edges overall. These are engineering budgets to bound
quadratic candidate enumeration, row work and retained evidence. The
T01 1 MiB canonical record limit and T07 builder limits also apply.
The matrix pass holds bounded blocks and rows plus the selected panel.
No full-study throughput, hostile file isolation or scale guarantee follows.

## Verification

Run the [common gates](../../WORKFLOW.md) plus the following with an
absolute, unused trial directory inside the ignored evidence packet.

```bash
UV_OFFLINE=1 uv run --frozen pytest "$checkout/tests/v3/t12b" -W error::RuntimeWarning
UV_OFFLINE=1 uv run --frozen python -W error::RuntimeWarning -m tests.v3.t12b.trial "$trial"
```

| Case | Independent expectations and retained evidence |
|---|---|
| A14d · SCI-01/02/03/12 | test_geometry and oracle implement integer segment intersections and rational ray crossings, including concavities, holes, islands, collisions, units, rotations, separate frames and missing metadata. The trial checks both layers across 108 spots, 12 empty exclusions, 12 sections, 24 components and three donors. |
| A14e · SCI-04/05/06/09/11 | test_measurement, test_spatial and the trial check exact raw sums, Decimal normalization, unchanged X, every entry including unselected genes, exhaustive small permutations, low variation and unsupported scales. |
| Both · STAT-04/05/07/08/10 and CUST-10 | test_binding checks the T00 records, immutable replay, stale or changed input, correction barrier, authority loss and private-mode denial. No clinical or inferential capability is introduced. |

The trial prints the exact object, admission and report digests, numerical
errors and refusal evidence. Its test curator is ephemeral, so new runs can
have different admission identities. Development failures included a
misspelled test radius, an oracle that included an empty spot and a donor
swap crossing unmatched sections. The corrected fixtures enforce the frozen
rules. Malformed sparse shape and array-valued scale controls also exposed
missing validation. Both now refuse explicitly.

All changes are additive. V2 kernel and workspace defaults, T00 schemas,
calibration, legacy evidence, skills and other methods remain unchanged.
These are adapter conformance checks only. D01–D09 including the full D05
study, T19a workflow trials, independent statistical and architecture review,
qualification, clinical use and release are outside the adapter's authority.

### Independent review correction

At `684a02f` a dense dataset could declare CSC layout, incompatible shape
or a foreign version. Affected values still passed the numerical controls.
The new test_layout controls check the actual array, every consumed matrix
and the sparse children against explicit storage metadata. Dense numeric
arrays and string label columns allow their matching H5AD `array` or
`string-array` encoding version `0.2.0`. CSR groups require `csr_matrix`
and the exact two-dimensional shape, with version `0.1.0` when present.
Every explicit shape must be a one-dimensional integer vector matching
the physical dataset or admitted matrix dimensions. Missing optional
declarations remain supported. A conflict reaching the spatial layout
check returns INPUT_MISMATCH before normalization. The original failed
controls are retained in the first candidate's evidence directory. Independent re-review remains separate.

At `2b28cc1` the same check was missing for the observation and feature
index datasets. T06 already checked the physical values and lengths.
The spatial reader now validates the declared string-array layout at
the actual index named by each group's `_index` attribute, falling back
to the conventional dataset only when that attribute is absent.
The identity controls cover both layers, both axes, custom names with
a decoy column, matching or omitted declarations and each contradiction.
