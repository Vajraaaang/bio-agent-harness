# U02 · Selected measurement scale

## Pre-implementation expectations

Use only disposable synthetic fixtures. Apply P1-13 and P2-03 in the
[decision register](https://github.com/Vajraaaang/bio-agent-harness/blob/62631e54190a7271b2644c61ade25c12468c8c98/docs/v3/wave7/corrective/REGISTER.md)
and [public biology controls](https://github.com/Vajraaaang/bio-agent-harness/blob/62631e54190a7271b2644c61ade25c12468c8c98/docs/v3/wave7/corrective/controls/biology.md).
The following are engineering fixture choices.

* Compare integers, marker scopes, refusal codes and historical bytes exactly.
  For two technical rows (0,3) and (4,0), require (4,3) after separate
  copies and one sum. Change only an attached declaration at a time.
  Retain the numerical audit and refuse COUNT_ANCESTRY even with an approved
  raw manifest and valid signatures. Exercise roots, intermediate copies,
  the target, lengths and the last Parquet row group.
* Vary HDF5, direct and consolidated Zarr, and Parquet declarations.
  Ignore notes and X-only annotations on separately verified raw layers.
  Keep hard-link and logical-type exclusions. Keep the existing V2 empirical
  guards and override limits. Integer doubling alone cannot prove a transform.
* An old accepted proof 4 must round-trip unchanged. Before current use,
  deny newly conflicting evidence on both pages and cache hits. An interrupted
  inspection must never publish a result. Preserve genuine controls.
* Two donors sharing a physical library remain unsupported (UNIT_UNVERIFIED).
  Reusing a barcode in distinct verified libraries remains possible.

## Current use and limits

The selected scope includes container-wide declarations, the selected
matrix and its sparse components. A named layer also inherits the layers
container. Reserved direct children and attributes of `uns` apply to X.
Treat a reserved marker (including unsupported encodings and the
`devharness_transform` namespace) as a reason to withhold count use.
This conservative rule cannot establish which operation actually ran.
Free text and unrelated annotations do not establish a transform. A raw
label cannot clear a conflicting marker. See the [shared vocabulary](../../../../src/devharness/bio/measurement_v3/logical.py).
Existing numeric, logical, physical, identity and empirical checks still apply.

The legacy directory reader checks both Zarr views. T06 checks direct
and consolidated ZIP metadata. Parquet declarations include the footer,
embedded and reconstructed Arrow schemas, fields, pandas metadata and
every column chunk. The legacy feature identifier column is outside the
measurement. Matrix-wide declarations still apply. Neither stripped
metadata nor a clean empirical screen verifies provenance. Doubling,
rounded normalization and genuine counts can produce identical integers.
The legacy badge cannot substitute for a signed T06 admission.

Each current session pins the retained objects, scans every distinct
annotated selection and role once in bounded blocks, reconciles count
audits and effective lengths, and checks signed roots and curator evidence
before exposing any page or cache entry. This adds a sequential scan
per annotated selection even on cache hits. Native u64/f64 have no embedded
metadata and retain their existing hash, proof and authorization checks.
Page and commit guards still apply. Historical retrieval reads the original
bytes without granting current authority. No proof version or T00 record
changes. A shared library across donors remains outside this identity model.

## Targeted migration

1. Inventory affected sources by content, format, selected layer, axes and
   role, including lengths. Include newly recognized markers, declarations
   formerly masked by other metadata, ambiguous aliases and missing or
   uncertain provenance. Hold those sources, every copy, subset, merge and
   sum they reach, and dependent designs, caches, runs, exports, reviews
   and approvals. Preserve original bytes, refusals, exposure and spend.
   Do not invalidate unrelated independently verified layers by association.
2. Reconcile the retained custody prefix, source signatures, originals,
   environment, scales, units, memberships and selected metadata against
   current independent evidence. Apply [T06 migration and interruption rules](../T06/README.md#revision-4-migration).
   A conflicting or incomplete input stays held. An interruption leaves no
   new decision. Preserve incidents and retry only with authorization.
3. For affected sources with resolved evidence, obtain fresh admission and
   bind new downstream identities and scopes under [T10](../T10/README.md).
   Recompute and review dependent results. Never patch a proof, reuse an
   old favorable decision or infer that a correction validates prior work.
   Unaffected proof-4 inputs still require successful current checks.

Run the [workflow gates](../../WORKFLOW.md) and the dedicated T06 and
legacy measurement tests. These tests establish synthetic engineering
behavior only. Scientific qualification remains on hold, I04/I05 remain
open, T18 stays mock-only and clinical release stays disabled.

## Legacy compatibility after review

Require an explicit feature column followed by uniquely named samples.
Reject a stored pandas index, including a named gene index, because legacy
readers can otherwise disagree on sample zero. A metadata-only range index
may accompany the explicit column. Compare the projected sample keys on
every block. Require direct HDF5 hard links through each selected path.
Reject shared selected storage even with compatible integer values.

Both spellings of normalization use the same rules. A false Boolean
`is_normalized` flag does not clear any other declaration. The legacy
reader accepts compatible scalar `uns/representation` values and checks
length-scaled expected counts against their declared class when requested.
Effective lengths and existing empirical checks remain mandatory. T06
retains its stricter reserved-child rule.

Changes to the legacy measurement and storage modules invalidate the
previous V2 calibration snapshot. Preserve the signed manifest and hold
affected transitions. No recalibration or operator acknowledgement is
part of this correction.

A hard link alone cannot establish independent backing. The legacy reader
rejects virtual or external datasets for the selected matrix and its
sparse components before reading their values. A false scalar legacy
`uns/is_normalized` flag has the same interpretation as the corresponding
attribute. Unknown encodings remain ineligible. T06 reserved children of
`uns` remain unsupported even when the legacy reader can decode them.

## Observation metadata handoff

For H5AD and directory Zarr, carry AnnData nullable integer and Boolean
columns, including their masks, into the keyed observation frame. Reject
unsupported grouped columns, inconsistent declared column sets and
disagreement between Zarr observation catalogs. Missing entries remain
missing. Absent fields provide no evidence of balance or independence.
The consuming service must align the observation keys, reconcile external
and embedded batch and donor evidence and refuse missing, confounded or
unsupported designs before fitting. Include prior runs where a grouped
design column may have been omitted in the targeted hold.

Keep design evidence within the hashed source. Reject HDF5 links outside
the file, shared or virtual axis storage and external backing at the axis
root, index, direct columns and categorical or nullable components. Reject
linked Zarr trees and unsafe axis keys before selecting observations. Hold
prior uses where an unbound side file could have changed the identities.
Legacy files are still assumed immutable throughout inspection and use.

When the AnnData index attribute and column order explicitly name the
same unique nonempty keys, expose the validated physical index as both
the index and the declared metadata column. Do not synthesize a column
for an index-only declaration. Duplicate declarations, unaccounted keys
and indirect backing remain invalid.
