# V2 component disposition and compatibility

[Specification](SPECIFICATION.md) · Sections 19–20 · [MigrationReceipt](CONTRACTS.md)

## 19. Code ownership changes

Source references are for [e37fe04](https://github.com/Vajraaaang/bio-agent-harness/tree/e37fe04f2e3169d1f20bdc8a87fc2843a867a52e). Paths start at `src/devharness/` except Studio frontend, evals, tests, skills and integrations. Recheck symbols against the implementation base. Remove a V2 capability only after a compatibility reader and replacement gates exist.

| V2 source | Disposition and rationale | Owner |
|---|---|---|
| `custody/canonical.py:38–79`, `custody/fs.py` | Retain verified filesystem primitives and legacy codec. Version V3 encoding separately with cross-runtime vectors. | T00, T01 |
| `custody/policy.py:25–38,212–260`, `custody/trust.py:173–203,277–334` | Preserve privacy checks and signature primitives. Extend domain, scope, revocation and lifecycle enforcement. | T03, T08 |
| `custody/ledger.py:1138–1299,1330–1343` | Split legacy verification from V3 event storage, projections and atomic logical publication. | T01, T04 |
| `custody/dag.py:96–158,378–403`, `runtime/executor.py:968–1043` | Keep immutable provenance. Replace separate database and filesystem root commits. | T01, T09 |
| `custody/epistemic.py:405–454,1311–1453`, `custody/ledger.py:2513–2660` | Replace implicit cutoffs and combined eligibility logic with explicit transitions, checkpoints, correction barriers and review. | T02, T08, T14 |
| `custody/failure_memory.py` | Consolidate retry, incident and decision history. Keep rejected attempts available. | T09, T17 |
| `bio/measurement.py:800–970`, `interfaces/workspace_ops.py:734–817` | Retain numerical screens. Require affirmative provenance and immutable input bindings. | T06 |
| `bio/design.py:407–419,503–618`, `interfaces/workspace_ops.py:1024–1114` | Reuse numerical helpers. Replace independent audits and fits with one keyed compiler and verified realization. | T07, T11 |
| `bio/calibration.py:114–334`, `bio/snapshot.py:10–39` | Replace kernel-wide badges with full implementation and regime applicability. | T13 |
| `bio/critic.py:206–236,401–557`, `interfaces/workspace_ops.py:2496–2556,2813–3219` | Replace caller-selected claims, optional probes and aggregate replication permissions with independent typed adjudication. | T14 |
| `bio/forking_paths.py:757–851,943–1082` | Replace blanket peer, session and benchmark exemptions with domain-wide exposure and programs. | T03, T08 |
| `bio/branch_compare.py:1424–1516` | Retain applicable metrics under frozen comparison and estimand compatibility. | T07, T12d |
| `bio/kernels/bulk_de.py:108–146,259–295,323–395,497–505` | Demote legacy estimates pending independent checks. Preserve true test, failures and diagnostics. | T11 |
| `bio/kernels/scrna_pseudobulk.py:19–185` | Reuse sparse aggregation concepts. Fix membership and pairing. Reserve method names for the actual estimator. | T11 |
| `bio/kernels/countsplit.py:417–422,517–549` | Research only. Bound memory and separately justify assumptions and label lineage. | T12d, T20 |
| `interfaces/workspace_ops.py:1274–1362,1518–1586` | Move scale, section, donor and study handling into typed assay adapters. | T12a–c |
| `runtime/supervisor.py:94–136,233–285,759–840` | Replace in-memory authority with persisted tasks, leases, cancellation and checkpoints. | T09 |
| `runtime/executor.py:1059–1251,1481–1654` | Separate signed template, invocation, execution, verification and fenced publication. | T08–T10 |
| `runtime/oci.py:134–149` | Preserve confinement, replace fixed resource envelope with authorized pinned profiles. | T10 |
| `runtime/cache.py:429–549,710–779` | Share eligibility with direct use and preserve ancestry across deterministic cache reuse. | T02, T10 |
| `interfaces/workspace_ops.py` | Retire as a monolith once clients consume the shared service. Scientific policy moves down to bio. | T15 |
| `interfaces/mcp_server.py:563–584,730–817,1218–1343,1637–1655` | Replace unbounded history and misleading queued errors with versioned commands, stable handles and projections. | T15 |
| `interfaces/mcp_query.py:20–98`, `interfaces/studio_api.py:1921–2053,2431–2506` | Replace repeated full reads and independent orchestrators with bounded queries and shared branch-aware contracts. | T10, T15, T16 |
| `interfaces/studio_report.py:1179–1269`, `studio-web/src/App.tsx:606–714` | Decompose presentation, approvals, per-claim evidence and whole-study completion. | T16 |
| `evals/graders.py:1027–1211`, `evals/runner.py:47–82` | Replace batch-as-donor grading, require justified abstention and explicit independent gate status. | T05, T19a |
| `skills/`, `.agents/skills/`, `integrations/codex/devharness/skills/` | Consolidate capability documentation from validated contracts, preserve scientific guidance and synchronized copies. | T15, T17 |

## 20. Non-destructive migration

Never upgrade a V2 store in place. V2 initialization can change schemas, triggers and permissions. V2 validates canonical DDL, so adding V3 tables changes verification. The existing controller can start a writable daemon and emit receipts even for reads. Use a version-detecting forensic reader in isolation.

1. Detect policy, ledger, DAG and package versions before any writable open. Obtain a consistent, quiescent snapshot of all components. Include committed WAL data and preserve original files, permissions and keys. Use destination scratch only. Never ignore a live or nonempty WAL through immutable fallback. [SQLite backup](https://www.sqlite.org/backup.html) alone does not synchronize external objects.
2. Verify the legacy minimum SQLite policy (3.51.3 at baseline), both accepted metadata layouts, canonical triggers and accepted legacy aliases. See `custody/ledger.py:31–46,449–461,1052–1059,1125–1162,1238–1299,1356–1420`.
3. Verify `devharness.ledger/2` with original canonical bytes, workspace-wide ordering across sessions and genesis SHA-256 of `devharness.ledger.v2.genesis`. Preserve event IDs, JSON, timestamps, receipt bytes and signature history. Recover failed versus abstained from events and receipts because both map to legacy failed rows in `custody/ledger.py:467–474`.
4. Verify `devharness.dag-node/2` from head to SHA-256 of empty bytes, with distinct previous, parents and objects. Require every referenced node, object and parent to be in the verified history. A missing root with expected history is unknown integrity, never a verified empty investigation. See `custody/dag.py:29,273–281,378–391,466–504`.
5. Cross-check ledger to DAG links, payloads, receipts and result digests where recorded. Rehash file and directory contents. Verify historical approvals with public keys and verification-time evidence where available. Record missing references, inconsistent snapshots, unverifiable keys and external anchor status separately. Quarantine contradictions. Internal consistency, anchoring, cryptographic verification, replayability and scientific qualification are independent findings.
6. Preserve IDs through a lossless map, original V2 evidence labels, relationships, retired branches, provenance, failed attempts, stale or revoked reviews and abstentions. Preserve historical bytes and explicit verification limitations. Never import fresh exposure, execution authority, cache eligibility, signed approval rights, count attestations, testing allocations, calibration authority or split exemptions. Re-admit inputs under V3 rules.
7. Stage the separate destination, derive the receipt in [CONTRACTS](CONTRACTS.md) over a committed destination prefix, then atomically activate after verification. Key idempotency by stable origin and roots. Reimporting identical evidence has no new effects. Divergence for the same identity requires reconciliation. Interrupt every boundary and verify both stores. Rollback selects the untouched V2 archive and preserves all V3 work, including spent history.

### Compatibility surface

| Asset | Behavior |
|---|---|
| V2 workspace and sealed results | Isolated read-only verification and historical reports. Retain original content and tier with a V2 label. |
| Approval, calibration and cache | Historical only. No automatic V3 authority. |
| `devharness.package/2` ZIP | Check checksums, explicit reference-only and missing inputs. Safe historical view only. No automatic resume. See `interfaces/studio_report.py:2529–2584,2630–2646`. |
| MCP and plugin | Retain V2 conformance fixtures including 18 tools and the 25 KiB list budget. Separate versioned V3 endpoint and plugin. Offer safe legacy reads. Return `UPGRADE_REQUIRED` on unsafe writes. No silent dual writes. |
| Private source | Keep offline, independently isolated and inaccessible to Codex, MCP and remote systems. Reject privacy downgrades. |

Compatibility evidence includes [M01 and M02](ACCEPTANCE.md), stale and sealed fixtures, key rotation, WAL-only commits, mismatched history prefixes, missing objects, duplicate import, ZIP-only input and private-mode refusal. Use disposable fixtures. Never test recovery by changing an actual research archive.
