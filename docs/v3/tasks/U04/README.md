# U04 · Legacy publication recovery

This change covers P1-14 on base `207c18b3a0e953cd43a989abff421abaddc2f98d`. The decision register and public history controls C02-H6/H7 were frozen at `62631e54190a7271b2644c61ade25c12468c8c98`. The [paired tests](../../../../tests/test_u04_publication.py) use disposable local fixtures.

## Failure and decision

At `d13033039b1a757957557dcac41777baf7e625e1`, all five clean controls passed. All five interrupted replacements left one reachable node where two were required. SQLite had already committed. Removing a staged node after a failed directory sync could also break the newly installed root.

The affected operations are plan freeze, run recording, fork, retirement with a DAG and backtrack. The existing ledger and its sibling `dag/` directory remain the storage boundary. Reversing the order of the two writes would leave the opposite failure window. Looking for a matching filename, latest timestamp or similar payload could select an unrelated attempt.

## Commit and restart

1. Runtime retains a private attempt file containing a run ID and request digest before execution. An unmatched attempt remains unresolved. The executor checks the active branch and inputs again inside the publication transaction.
2. Writers take SQLite `BEGIN IMMEDIATE` before `dag.lock`. They stage the node and temporary root, verify the candidate chain including parent links and object digests, and sync object and node directories. A durable `.publication.pending` file fences DAG readers and new writers before SQL commit.
3. The final chained `dag_publication` event contains the same canonical `devharness.publication/1` bytes. These bind ledger identity, predecessor and last operation sequence and hash, old root, exact new node, temporary filename and node creation flag. The event adds one sequence number per paired transition. Existing operation events keep their original identities and payload formats. The SQLite schema, DAG node and receipt versions stay unchanged.
4. After SQL commit the writer verifies the marker and candidate, installs the named root, syncs the directory and clears the fence. If a commit raises, recovery releases the DAG lock before reacquiring the SQL writer. An error alone cannot establish rollback.
5. A writable ledger reopen or transaction reconciles under both locks. Read-only access refuses pending work. Detached read-only migration snapshots can verify relational integrity separately before the migration reader reconciles the copied DAG.

| Durable observations | Action |
| --- | --- |
| Exact predecessor in both stores | Preserve the incident and newly staged node outside the DAG. Keep the original heads. |
| Exact committed SQL history, original root and verified candidate | Install only the recorded successor. |
| Exact committed SQL history and successor already installed | Verify and sync it again. Keep a single event and node. |
| Response lost after completion | Look up the original identity from the committed events and reachable node. Recovery performs no computation. |
| Divergent prefix, later SQL suffix, conflicting root or corrupt pending evidence | Refuse reuse. Preserve evidence for reconciliation. |

After completion, ledger transactions check reachability of the latest paired node even when other V2 receipts have advanced the DAG. A missing marker cannot authorize a rewind. Pre-protocol explicit run and backtrack references must be reachable. Historical unbound plans and ledger-only branch operations cannot establish paired publication from their event alone. Retain affected and uncertain legacy histories, exposures, branches, caches, reports, exports and approvals on hold pending independent reconciliation. Never infer a missing node or retrospectively authorize an old result.

## Engineering checks and limits

The process matrix exits without cleanup at six boundaries for each writer, reopens twice and compares the result to the raw SQLite commitment. Additional checks exercise raised append, commit, sync and response faults, mutated evidence, concurrent recovery and competing writers. Backtrack preserves the source, retained checkpoint, excluded suffix, sibling, reason and prior view. Retirement during a handler must prevent stale publication.

The protocol assumes cooperative V2 callers, a local filesystem honoring locks, atomic rename and sync, and SQLite WAL durability. Raw file or SQL access is outside the publication API. Existing APIs assign a new run ID to a new execution request. After a lost reply use the original ledger identity. Resubmitting a request starts a separate attempt. Full chain checks cost time proportional to retained history and object bytes. Process exit tests do not establish physical power-loss behavior or protect against coordinated rollback of both stores without an external anchor.

This is synthetic engineering evidence only. Proof 4, T00, spending, historical records and scientific holds remain unchanged. I04 and I05 stay open, T18 remains mock-only, estimator qualification is unevaluated and clinical release stays disabled.
