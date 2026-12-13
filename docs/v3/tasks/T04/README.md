# T04 historical ingestion

## Frozen fixture oracle

Use disposable public V2 archives and a separate T01 destination. A valid session with a committed WAL tail must show the original sequence and identity even without SHM. Expect exact equality of bytes, paths, IDs, modes and chronology across reads. Require independent framing and checksums before accepting SQLite recovery. An immutable open could miss a tail. A writable source connection could create files.

M01 must reject corrupt frames, mismatched or missing links, objects and files, preserve stale labels, differentiate failed and abstained outcomes and check historical signatures separately from present authority. ZIP checksums can support only a historical summary. S01 must refuse private or mixed histories before staging. M02 must recover across each durable boundary with one allocation and one signed activation. A38 requires the independently retained T01 floor. Contradictions require reconciliation. Rollback must leave subsequent history intact. No numerical tolerance, inherited rights, scientific assessment or clinical release applies.

## Host boundary

Use only a quiescent isolated public archive, canonical absolute paths and private local scratch outside the source. The host authenticates the source selection, excludes live writers and separates domains. The policy check precedes a ledger-only copy. A second copy selects the policy, DB and sidecars, DAG, public trust file, registered files and directory trees and their provenance sidecars. Other workspace files stay at the source. Preserve that archive separately. SQLite opens only a third, disposable database copy without the source SHM. Original WAL bytes must contain complete committed frames of one generation. Dirty tails, recycled generations, ambiguous histories and unsupported layouts require offline operator reconciliation.

Use `python -m devharness.interfaces.legacy_v2 archive ABSOLUTE_ARCHIVE ABSOLUTE_SCRATCH` or `python -m devharness.interfaces.legacy_v2 package ABSOLUTE_ZIP` for local public summaries. There is no private mode, network surface, export, remote invocation, legacy write path or CLI migration. ZIP HTML is never rendered. A package can establish internal checksums only. The view distinguishes references from absent inventory items. No result is replayable. Refusals quarantine the candidate by withholding activation. No damaged source or private bytes enter a new domain record. A signed or active historical entry is never erased by a later failed request.

Use the privileged `runtime.migration.service.Migration.run` with a T02 Coordinator on a T01 Store, a T03 service Principal, pinned verifier Trust and independent host attestation callback. Attach the real T03 Journal when the authority stream is present. Provide a separately retained current Prefix and use Store.open against an independently retained floor after interruption. An optional trusted V2 anchor supplies policy hash, event head and DAG root in that order. No anchor means missing. A fully lost commit or consistent replacement cannot be detected without external history. Public key fingerprints and original approval times support historical cryptography only. Supply rotated keys and revocation fingerprints through KeyHistory. Missing keys stay unverified.

One location per origin is a host responsibility. The host serializes archival operations and independently retains the journal floor before acknowledging changes. The legacy.v2 stream shares the destination WAL. It records the UUID allocation, a verified prepared graph over the committed cut, the signed receipt, activation and optional rollback selection. Use a deterministic, idempotent verifier keyed by receipt digest. The verifier checks the entire bundle and original snapshot independently before returning a migration Attestation. Only the activated historical view is usable for local inspection. No imported artifact enters T02 admission. Rollback selects the original archive and preserves spent and disclosure history. Repeating the exact archive, verification inputs and importer returns the same receipt. Any changed evidence requires explicit reconciliation. Staged objects use T01 retention holds until the maximum wire timestamp, including interrupted imports. There is no automatic cleanup or destructive repair.

The local reader limits the ledger and WAL individually to 64 MiB, selected trees to 4,096 entries and depth 32, ZIP compressed and expanded size to 256 MiB each and ZIP JSON documents to 1 MiB. The V2 verifier materializes bounded relational rows. T01 limits each domain delta to 384 KiB. Oversized or unrepresentable evidence is unavailable. The source archive remains authoritative for V2. The local importer code record covers the migration modules. Native runtime and build dependencies require the separate locked environment and wheel evidence.

## Evidence map

Run `uv run --frozen pytest tests/v3/t04 -W error::RuntimeWarning` and the [common gates](../../WORKFLOW.md). The fixture trust roots, approval keys and verifier are disposable. The staged verifier double tests protocol binding only. Independent reviews, production isolation, real witnesses, scientific qualifications, deployed migration and release remain NOT_EVALUATED.

| Case | Checks |
|---|---|
| M01 | test_reader covers real WAL, absent SHM, corrupted frames, layouts, aliases and directory hashes. test_history reconciles V2 execution and synthetic sealed receipts, stale withdrawal, key rotation, scoped aims, divergent DAG, objects and roots. test_package uses actual Studio ZIPs. |
| M02 | test_restart reopens after every migration phase and tests journal stability, rollback and divergence. test_attestation exercises independent signature, revocation and anchor denial. test_wal_change_during_signature changes only the source tail. |
| A38 | test_a38 binds T03 to the real T01 domain port, restores a missing disclosure, contradicts the witness and preserves spent history across selection. T02 denies confirmation. |
| S01 | test_s01 rejects private input and non-service actors. test_private and test_package cover policy and archive refusal. |

V2 evidence levels are historical labels. No fresh scientific evidence level is assigned. Clinical release is permanently false.

## Wave 4 corrective controls

The disposable MCP controller emits a branch receipt node in addition to the underlying branch operation. The reader checks the receipt digest, the earlier referenced node, its session and branch, causal parents, dependency edges and ledger event identities. Backtrack can bind creation and retirement in one node. A nullable fork reference is valid without a run. Full approval events from workspace operations bind the original signature fields and subsequent epistemic transition in the ledger. The daemon emits a shorter approval event with a distinct DAG node. Surplus nodes and mismatched claims fail verification.

A fork with recorded compute dependencies requires its node even when the whole DAG is gone. Bare ledger creation and some parentless forks cannot be distinguished after losing the DAG. The local summary reports unknown DAG status for unresolved branch events. Activation is withheld. The reader does not infer an empty verified history. A public policy can still have a populated private identifier registry after V2 redaction. The public importer rejects that archive before artifact staging. Keep it isolated and do not remove its registry to obtain admission.

The T01 writer rechecks the selected source and retained object identities, current host access, and T03 retained floor and witness tip before committing activation or rollback. The privileged host must provide fast authenticated local witness checks. Replay of a prior selection grants no fresh use. The importer digest includes the emitter checks. Keep prior experimental destinations with their original importer and use separate disposable destinations for the corrected version.

The tests in test_emitters exercise public creation, retirement, backtrack and dual approval through E5, absent DAGs, rehashed contradictions, injected nodes and private registry refusal. The two writer guard tests for rollback and witness drift exercise precommit intervention and subsequent recovery on the real T01 domain port.
