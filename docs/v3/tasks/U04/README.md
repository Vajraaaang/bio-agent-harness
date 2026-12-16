# U04 · Legacy publication recovery

This change covers P1-14 on base `207c18b3a0e953cd43a989abff421abaddc2f98d`. The decision register and public history controls C02-H6/H7 were frozen at `62631e54190a7271b2644c61ade25c12468c8c98`. The [paired tests](../../../../tests/test_u04_publication.py) use disposable local fixtures.

## Failure and decision

At `d13033039b1a757957557dcac41777baf7e625e1`, all five clean controls passed. All five interrupted replacements left one reachable node where two were required. SQLite had already committed. Removing a staged node after a failed directory sync could also break the newly installed root.

The affected operations are plan freeze, run recording, fork, retirement with a DAG and backtrack. The existing ledger and its sibling `dag/` directory remain the storage boundary. Reversing the order of the two writes would leave the opposite failure window. Looking for a matching filename, latest timestamp or similar payload could select an unrelated attempt.

## Commit and restart

1. Runtime retains a private attempt file containing a run ID and request digest before execution. The immutable start records unresolved status. A separate private outcome retains the actual receipt, including error and status, and digest-addressed result bytes before any SQL append. Ledger lookup and Studio count unmatched attempts as unresolved. These files do not count as published results. The executor checks the active branch and compute invalidations both before execution and inside the publication transaction. An invalidated retained checkpoint blocks dependent execution even when its historical ID is still visible. A claim-only change leaves compute eligibility intact.
2. Writers take SQLite `BEGIN IMMEDIATE` before `dag.lock`. They stage the node and temporary root, verify the candidate chain including parent links and object digests, and sync object and node directories. A durable `.publication.pending` file fences DAG readers and new writers before SQL commit.
3. The final chained `dag_publication` event contains the same canonical `devharness.publication/1` bytes. These bind ledger identity, predecessor and last operation sequence and hash, old root, exact new node, staged result digest when applicable, temporary filename and node creation flag. The event adds one sequence number per paired transition. New paired nodes name their ledger. New direct ledger-only branch events identify that scope. The SQLite schema, DAG node and receipt versions stay unchanged.
4. After SQL commit the writer verifies the marker, installs and syncs the retained result if applicable, verifies the candidate, installs the named root, syncs the directory and clears the fence. If a commit raises, recovery releases the DAG lock before reacquiring the SQL writer. An error alone cannot establish rollback.
5. A writable ledger reopen or transaction reconciles under both locks. Read-only access refuses pending work. Only the detached migration reader explicitly requests a relational check on its read-only copy before it independently reconciles the copied DAG.

| Durable observations | Action |
| --- | --- |
| Exact predecessor in both stores | Preserve the incident and newly staged node outside the DAG. Keep the original heads. |
| Exact committed SQL history, original root and verified candidate | Install only the recorded successor. |
| Exact committed SQL history and successor already installed | Verify and sync it again. Keep a single event and node. |
| Response lost after completion | Look up the original identity from the committed events and reachable node. Recovery performs no computation. |
| Divergent prefix, later SQL suffix, conflicting root or corrupt pending evidence | Refuse reuse. Preserve evidence for reconciliation. |

After completion, ledger transactions reconcile the ordered paired events against reachable DAG nodes in both directions. Known standalone V2 receipts can advance the DAG. Restoring an older ledger cannot silently absorb a newer paired suffix. Repeated reads reuse a process-local check only while both heads, ledger identity and all observed node and object file signatures remain unchanged. File metadata checks still scale with history size. This assumes a cooperative local filesystem. A missing marker cannot authorize a rewind.

Pre-protocol runtime freezes must have the matching plan payload. Auto-recorded inline plans have no independent freeze. Historical run and backtrack references must be reachable. Branch creation and retirement need their matching publication or a covering backtrack unless explicitly ledger-only. The separate migration reader retains its existing treatment of incomplete histories. Retain affected and uncertain legacy histories, exposures, branches, caches, reports, exports and approvals on hold pending independent reconciliation. Never infer a missing node or retrospectively authorize an old result.

Studio brackets workspace verification with both immutable heads. Session reports also retain the initial snapshot identity from their first SQL read. A changed snapshot or missing required evidence produces an inconclusive response. The CLI's individual verifier outputs remain separate observations.

## Engineering checks and limits

The process matrix exits without cleanup at six boundaries for each writer, reopens twice and compares the result to the raw SQLite commitment. Additional checks exercise raised append, commit, sync and response faults, mutated evidence, concurrent recovery and competing writers. Backtrack preserves the source, retained checkpoint, excluded suffix, sibling, reason and prior view. Retirement during a handler must prevent stale publication.

The protocol assumes cooperative V2 callers, a local filesystem honoring locks, atomic rename and sync, and SQLite WAL durability. Raw file or SQL access is outside the publication API. Existing APIs assign a new run ID to a new execution request. After a lost reply use the original ledger identity. Resubmitting a request starts a separate attempt. Full chain checks cost time proportional to retained history and object bytes. Process exit tests do not establish physical power-loss behavior or protect against coordinated rollback of both stores without an external anchor.

This is synthetic engineering evidence only. Proof 4, T00, spending, historical records and scientific holds remain unchanged. I04 and I05 stay open, T18 remains mock-only, estimator qualification is unevaluated and clinical release stays disabled.

## Review corrections

Paired drafts stay outside the DAG until the marker is durable. An exit before preparation can leave a private candidate and an unresolved start. Neither enters migration inventory. Recovery never removes pre-existing objects. The detached migration reader checks exact post-protocol node identities and order in addition to its original independent checks. An empty archive with unresolved branches remains ineligible for migration.

A handler's synchronous artifact registrations and the OCI harvest registrations are staged as private declarations. The run transaction registers them with the original lineage and dependency edges. On rollback their files and declarations remain outside the published inventory. Session reports and ZIP exports therefore see only committed registrations. Independently registered artifacts retain their normal path. Parameter validation checks invalidated artifact IDs and workspace paths before handler dispatch. These guarantees apply to the supported executor context. Arbitrary external writers and detached threads are outside this protocol.

Forks with a DAG checkpoint resolve the associated visible run or refuse. Backtracking before an invalidated checkpoint excludes it from the retained set. Compute withdrawal prevents renewed E3 use and new critic registration for the withdrawn run. Historical observations remain available. Claim-only changes retain the existing compute semantics.

The local verifier reuses content hashes on unchanged open file signatures. It still checks reachable metadata and does not establish protection against coordinated replacement of the local state. Private candidates, outcomes, registrations and retained results add storage overhead. No garbage collection or evidence deletion is part of this correction.

Transfer names for paired marker, node and result links are private to the candidate and outside the exportable DAG. After an interrupted result link, recovery checks the recorded digest, file identity and link count before completing the transfer. A conflicting link remains fenced. The Tier 2 CSV stub exercises the ordinary harvested file path locally. The artifact registration and receipt bind the retained file by digest, so no extra unreferenced DAG object is needed.

The parameter check uses stripped identifiers and resolved workspace paths before dispatch. Retained artifact checkpoints are checked alongside run checkpoints. An explicit SQL connection during a synchronous handler does not exempt registrations from staging.
