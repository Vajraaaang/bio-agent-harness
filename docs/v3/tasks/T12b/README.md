# T12b spatial exploration

## Protocol frozen before implementation

[T12b](../../handoffs/T12b.md) covers A14d and A14e at the bio adapter.
The following are engineering choices for disposable public software fixtures.
They confer no scientific authority. Keep clinical release permanently false.

* Bind a host-retained design to a current T07 admission, its complete T06
  proof/3, a T10 eligible immutable H5AD object and a pinned MethodIdentity.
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
