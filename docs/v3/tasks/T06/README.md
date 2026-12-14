# T06 measurement admission

## Frozen fixture checks

Use synthetic offline inputs only. Compare permutations, integer values, membership and uint64 sums exactly against independently ordered fixtures. Effective lengths must be finite and positive with both source permutations preserved. Reject duplicate, ambiguous, missing or additional keys. A complete scan alone can establish numerical compatibility. Require independent scale, identity and membership evidence and a signed raw origin. Recheck all ancestors even for identical bytes. Reject substituted environment, layer, incomplete histories and revoked evidence. Compare bounded reads with independently generated sparse coordinates before any coalescing. Check restart via retained T01 history. Interruptions must leave no admission. D04, biological validity, independent replication, method qualification and release remain NOT_EVALUATED.

## Host integration

Use the public modules under `devharness.bio.measurement_v3` and `devharness.runtime.storage`. The V2 module remains importable. This host-only profile supports public-mode **software fixtures** only. No CLI, use grant, fitting, deployment or scientific promotion follows. Clinical release stays false.

1. Supply the same T03 coordinator Port and Codec as the T01 Store. Authorize the exact snapshot subject and domain writes. Use `snapshot.intake` with an approved absolute regular path, expected SHA-256, size and staging deadline. A verified private object replaces the path as the only computational input. Plan metadata and all source permutations are inline canonical bytes. A substituted path cannot redirect a read.
2. Encode `model.Plan` as `measurement.fixture/1`. Supply at most 64 topologically ordered nodes, the final target last. Every node must contribute. The host pins environment (including handler and lock), assay, selected layer, observation-by-feature order, source identities, build, namespace, scale, membership, aliases and exact transformations. Use canonical library-prefixed cell keys. Keep specimen, sample, aliquot, block, treatment, batch, time and pooling distinct. A pool or unresolved unit prevents admission. Shared units and relatedness survive alignment. Independent sample size, pairing and confounding belong to T07.
3. Supply an independent Curator. Its immutable Binding must pin the full manifest digest, actual runtime digest, revision digest, verified T03 cohort, independently confirmed ordered scale digests for **all** nodes, membership digests for **all derived** nodes, and observed T00 SourceRecord bytes for the roots. Empty membership is explicit for a root. The cohort names all and only verified units, blocks and distinct source object hashes. The curator must resolve semantic aliases, actual identity and completeness outside the applicant graph. Never synthesize approval from that graph. A reused digest alone carries no admission. Trust verifies a curator Attestation over the exact SourceAttestation. The profile derives ObjectReference and FormatSchema using the selected binary format and a fixed observation-by-feature orientation. Source records identify their original fixture object. Keep the original key registry and authorization history independently.
4. Call `Admission.admit` on canonical bytes. The final T01 compare-and-exchange rechecks live authority under the writer. Host registry, clock and environment changes must serialize with this check. Callbacks must be fast, bounded and local. No full-file hashing runs there. The `measurement.fixture.v1` stream stores `measurement.receipt/1` entries. Each points to a plan and `measurement.proof/4` containing per-node audits, exact permutations, binding digest, signed source identities and a refusal if applicable. Invalid envelopes fail before admission. Missing objects cannot become eligible. An interruption before commit leaves no receipt. Check the receipt stream before retrying after restart. Retain the latest T01 prefix independently.
5. The caller deadline covers staging. Before committing, extend holds on verified inputs, binding evidence, original source records, plan and proof to the maximum UTC timestamp. T01 re-stages one verified stream at a time, requiring temporary space up to one input object. An interrupted or fenced operation can leave durable unreferenced holds. Preserve these for host reconciliation. A hold is never a receipt. Read `history` and `historical` only as historical facts. `pages` requires current host evidence matching an accepted revision. Each session verifies the full retained input set once and checks object identity and live authority before and after each page read. Page offsets refer to source major order, with at most 100 rows (columns for CSC). Apply the proof permutations for aligned consumption.

## Supported storage and limits

The native u64 and f64 files use a little-endian uint64 row count followed by row-major eight-byte values. Only exact integer storage can enter this fixture count route. Dense H5AD, canonical compressed CSR and CSC H5AD, uncompressed Zarr v2 sparse ZIP members and flat numeric Parquet row groups have bounded read paths. Embedded H5AD keys must agree when present. Zarr uses external pinned axes and rejects embedded obs/var groups. Parquet feature names must match. Reject external or virtual HDF5 storage, missing chunks, unsafe conversions, noncanonical sparse indices and unsupported encodings. CSC is available for scans and major-axis reads. Reconstruction requires row-addressable inputs. Unsupported layouts fail closed.

A block has at most 65,536 stored values, with at most 4,096 compressed major entries per pointer window. HDF5 chunks are capped at 1,048,576 elements and Parquet row groups at 8 MiB uncompressed. T01 canonical records including the inline identity manifest and proof each have a 1 MiB limit. Million-row tests exercise the block layer independently. Large external axis manifests, untrusted parser isolation, scientific cohort admission, general query indexes, durable mid-chunk scheduling, worker-tree resource qualification and page latency trials remain open. Use only curator-approved offline format fixtures.

## Evidence map

Run the [common gates](../../WORKFLOW.md) and `uv run --frozen pytest tests/v3/t06 -s -W error::RuntimeWarning`.

| Cases | Independent checks | Open dependencies |
|---|---|---|
| A01 | All 32 combinations of small independently permuted expression, metadata and length axes, duplicate and missing keys, embedded labels | T07 and T11 fitting |
| A03 | Replaced intake bytes, changed environment and metadata, final guard denial, interruption, expiry, collection, restart and revoked signer | T08 and T09 execution |
| A04 | Exact hand sums, shuffled copies, subsets, merges, repeated leaves, overflow, layer metadata, tainted ancestor at every depth and independent membership and scale denials | T10 cache and T11 inference |
| A12 | Renamed batch, missing cohort, ambiguous library and pool refusals with numerical evidence preserved | Real cohorts NOT_EVALUATED |
| A18 | Million-row native and sparse byte counters, bounded pages, CSR/CSC duplicate challenges, interrupted writer recovery | D04 and concurrent system trials NOT_EVALUATED |

These are software controls for SCI-01 through SCI-05 and custody boundaries. No calibration, biological replication, L4 or clinical authority is available.

## Corrected fixture admission

Revision 4 retains the revision 3 requirement for matching specimen and batch across every member and the output, in addition to unit, block, arm and collection time. An unknown batch matches only another unknown batch and supplies no evidence of batch comparability. Different libraries and aliquots can contribute technical replicates under the verified membership. Output sample and library names may label the aggregate. An asserted aliquot or cell barcode must agree with every contributor. Proof revisions 1 through 3 remain readable through historical lookup only. No proof or upstream T00 record is rewritten.

A contradictory scale, declared scale, transformation, representation or log1p marker vetoes the raw route even with a valid curator signature. Check HDF5 and Zarr roots, selected layer containers, sparse arrays, and X-specific uns metadata. Reserved uns entries with unsupported encodings also block raw use. Inspect both direct and consolidated Zarr metadata and Parquet file, schema, field and column chunk metadata. Preserve numerical compatibility separately. A declaration confined to X does not change the interpretation of a separately verified raw layer.

The signed controls in `test_corrections.py` cover conflicting source metadata, mixed and invented specimen or batch identities, missing batches, differing aliquots, valid technical sums and historical proof refusal.

For HDF5, require exactly one hard link for the selected layers directory, matrix group or dense dataset and each sparse component. A shared group aliases its children even when their own reference counts are one. An ambiguous path blocks count admission independently of numerical compatibility and transformation metadata. This bounded check uses object headers, without a file-wide traversal. A separate physical copy may pass only with its own validated authority and membership. Identical values never establish biological independence.

## Revision 4 migration

**I09** affected the interpretation of integer-backed logical types. Keep every
original proof, refusal, receipt, invocation and prior decision unchanged.
The host-only proof version lives in `bio.measurement_v3.model`. The T00 wire
revision, manifest and receipt formats stay unchanged. Each completed node
audit now records the verified primitive `logical_dtype`. A preliminary revision
4 proof without this field (including the initial correction draft) also
requires fresh admission. Historical reads do not synthesize a missing field.

1. Withhold current use of every revision 1–3 proof. Include its aliases,
   derived measurements, designs, cache entries, dependent runs and reviews in
   the host's impact assessment. Keep prior exposure and any spend intact.
   Missing or ambiguous dependencies stay on hold. This code performs no
   retrospective changes to any store.
2. Reconcile the independently retained T01 prefix, original source records,
   curator and signer evidence, manifest, all matrix and length bytes, axes,
   membership, environment and live authority. When authorized, run
   `Admission.admit` anew. Never upgrade a version field or repair an input
   in place. Missing originals or unresolved lineage prevent use.
3. Bind only a fresh accepted revision 4 receipt. Rebuild the
   [T07 design](../T07/README.md) and [T10 source and cache](../T10/README.md)
   with their new identities and applicable grants. Recheck downstream
   consumption, diagnostics and review before relying on dependent results.
   A historical read establishes what was recorded at that time.

The selected matrix's declared type must agree with the actual value
storage. Check sparse vector declarations against their own types and table
declarations against the column types. For X, reserved children of `uns`
that name a type, coding, scale or transformation are unsupported declarations.
Unrelated annotations and X-specific markers outside the selected raw layer
do not veto that layer.

For HDF5, require primitive integer or floating storage with a matching NumPy
layout. Reject enums, bitfields and booleans. For sparse HDF5 and Zarr check
values, integer indices and pointers even when the stored value count is zero.
Check direct and consolidated Zarr declarations. For Parquet check the native
logical type, reconstructed Arrow schema, embedded IPC schema when present,
pandas column metadata and batch types before conversion. Ordinary Parquet
dictionary compression of numbers is valid. An Arrow dictionary or a
categorical column is ineligible. Count storage must be integer throughout.
Numeric zero and an empty canonical sparse row remain valid. Effective lengths
must be quantitative, finite and strictly positive with compatible scale.

These checks cover the supported encodings and recognized declarations.
If the original type and its metadata have been stripped, an integer code
can have exactly the same bytes as a count. Native uint64 has no independent
logical annotation. The curator must resolve provenance, including the
original format and scale. Abstain when it cannot be established.

## Interruption and recovery

**I10** made older `INPUT_MISMATCH` refusals ambiguous. An empty audit list
alone cannot distinguish a failed read from corrupt input. Preserve the
refusal and investigate the original evidence. Never turn it into a success
or an asserted interruption. Use a new admission for any authorized retry.

* A typed data refusal can have a receipt. An interrupted inspection, timeout,
  cancellation, I/O fault or unclassified runtime failure propagates to the
  host. Before commit it creates no measurement receipt. Recognized decoder
  corruption is a data error. Ambiguous HDF5 errors remain operational.
  A retry starts its own failure context, including inside a previous exception
  handler. Explicit causes, suppressed failures and grouped errors within
  this attempt still count.
* After initial authorization, `Admission.incidents()` reads a separate T01
  stream, `measurement.incidents.v1`. Each incident binds a manifest, phase,
  failure category and, at commit, the proposed revision and receipt digest.
  It confers no authority and contains no exception message. A journal outage
  can leave its write unconfirmed. Retain the attached exception note locally.
  If cancellation interrupts the incident write, the cancellation carries the
  note with the original failure in its exception context. A process killed
  before reporting may leave only holds and prior history.
* Reopen against an independently retained prefix. Check the proposed revision
  and exact receipt digest in `history()` before retrying. A matching commit
  survives a lost reply, including a committed refusal. Recover it through
  `historical()`. Resolve conflicting or uncertain history first. With no commit,
  revalidate and retry the identical bytes under current authority. An expired
  staging hold may require authorized restaging. Reconcile any extended
  unreferenced holds separately.

The signed controls in `test_logical.py`, `test_interruption.py` and
`test_corrections.py` exercise A01, A03, A04 and the T06 portion of A18.
They do not qualify real cohorts, independent deployment or system endurance.
