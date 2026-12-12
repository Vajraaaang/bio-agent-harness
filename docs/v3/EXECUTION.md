# Durable execution, recovery and backtracking

[Specification](SPECIFICATION.md) · Sections 9–10 · [Record layouts](CONTRACTS.md) · [Protected access](SCIENCE.md)

## 9. Authority and storage

One authoritative coordinator per privacy domain, one host-local SQLite WAL database with a serialized writer and FULL synchronous commits. Keep related workspaces under the same authority. Never mount writable WAL state on a network share. [SQLite WAL](https://www.sqlite.org/wal.html) depends on same-host coordination. Immutable object storage holds large bytes. The database owns the event chain and projections, study and branch revisions, workflow templates, attempts and leases, dependency versions, approvals, exposure and program records, publications, durable outbound requests and logical DAG heads. File-based head pointers and exports are projections.

A command carries an authenticated principal, scope, study, idempotency key, expected scope revision, verb and typed payload digest. Authenticate on every request. An identical replay returns the original logical result with current authorization and eligibility checked again. Different payload under the same key is a conflict. Reject stale revision changes. Never reissue a disclosure as a new computation on retry. Record rejected transitions, reasons and responsible actor. Pure state reads expose bounded non-outcome information without appending full snapshots.

Enforce uniqueness for each of the following.

| Record | Unique identity |
|---|---|
| Event | Domain sequence and separately event ID |
| Entity | Entity ID plus revision |
| Command | Principal, scope, idempotency key |
| Task | Workflow revision and logical step |
| Attempt | Task identity and attempt number |
| Publication | Logical task revision |
| Approval | Signer, plan digest and nonce |
| Statistical spend | Program and slot |
| Witness request | Privacy domain and intent ID |
| Legacy import | Source identity and verified roots |

Rebuild all projections from events. Maintain chronological predecessor and computational parent edges separately. Every attempted run has a durable ID before computation. Log inputs, realized parameters, runtime and reference versions, environment, resource usage, start and end, outputs, diagnostics, failures, intervention and eligibility. Treat cancellation, failure and abstention separately.

### Scheduler

Validate the acyclic template, port types, resources and expansion policy before queueing. Schedule the ready frontier under reservations. Independent steps may run concurrently. Joins require all declared publications. A required failed parent blocks descendants with a reason. Alternatives and retries obey the frozen policy. Expanding outside the signed rule creates a revision. A human gate persists without an occupied worker.

| Transition | Guard or effect |
|---|---|
| WAITING → READY | All required inputs are published, eligible and compatible. |
| WAITING or READY → WAITING_APPROVAL | Human or governance prerequisite pending. Return through WAITING after a current decision. |
| READY → LEASED | Atomically reserve resources, issue worker lease and record attempt. |
| LEASED → RUNNING | Check input and environment digests, dependency versions, scope, valid authorization, generation and protected spend where applicable. |
| RUNNING → STAGING | Process ended with a provisional output manifest. Validate before publication. |
| STAGING → SUCCEEDED | Independent output checks and atomic publication succeed. |
| Active → RETRY_WAIT → READY | Classified transient infrastructure failure, remaining budget and valid retry policy. Recheck inputs and approvals. |
| Active → FAILED | Terminal technical failure or exhausted retries. Keep attempt records. |
| Active → ABSTAINED | Scientific refusal or non-estimability. No implicit method fallback. |
| Waiting → BLOCKED | Required parent or valid authority unavailable. Resume through WAITING only after resolution. |
| Nonterminal → NEEDS_RECONCILIATION | External execution, commit or authorization is uncertain. Resolve from authoritative evidence before resuming, retrying or terminating. |
| Nonterminal → CANCEL_REQUESTED → CANCELLED | Fence publication immediately, then verify process or provider termination. Track unresolved cleanup separately. |
| Nonterminal → SUPERSEDED | A correction or new task revision revokes execution authority. Revoke leases and reconcile outstanding effects. |

Historical SUCCEEDED remains immutable. Subsequent scientific eligibility can become stale. Defaults for first evaluation are 20 s heartbeats, 90 s leases, exponential backoff and at most three automatic attempts per retryable infrastructure failure. Budget constraints may stop earlier. Scientific refusal never triggers automatic substitution.

### Publication protocol

1. Record a durable attempt and leases before any analytical work. Increment a persistent coordinator epoch on ownership recovery. Never grant old workers new authority implicitly.
2. Stream output into private staging. Validate digests, size, schema, diagnostics and ancestry outside the writer lock. Recheck against immutable input snapshots to prevent check/use races.
3. Durably install immutable objects, syncing contents and directories. Keep unpublished objects inaccessible. Reclaim only unreferenced, unleased objects after retention and recovery checks.
4. In a short transaction conditionally compare coordinator epoch, task generation, task revision, attempt identity, lease token and expiry, cancellation state, scoped dependency vector, branch eligibility, approvals, policy and exact input identities. Any mismatch prevents publication. Enforce one publication per logical task revision.
5. Commit output references, receipts, dependency edges, DAG node, authoritative logical root, task result, event and outbound work in that transaction. Persist changes and return the committed identity.
6. Reconstruct derived files and exports by replay. Anchor a committed prefix without including the witness receipt in its own hash. An anchor-required object stays restricted until the independent witness confirms it.

`STAGED → COMMITTED_RESTRICTED → ANCHORED → DISCLOSURE_AUTHORIZED → DISCLOSED`. A committed result is available internally only within the authorized scope. Protected external views must obey all stages. Record partial or uncertain disclosure before any new grant.

### Recovery table

| Evidence after restart | Required action |
|---|---|
| Admitted step without attempt | Re-evaluate dependencies and reserve once. |
| Expired lease | Fence worker, reconcile external execution, then retry if eligible. |
| Complete staged output without publication | Independently verify under current ownership or discard from eligible use. |
| Committed output missing file head or export | Rebuild projection without rerunning computation. |
| Unknown provider submission or outstanding cancellation | Reconcile by durable intent and provider identity. Hold resource and cost reservations. |
| Protected operation already spent | Retry only approved identical computation with original spend and no intervening revealing decision. Otherwise abstain. |
| Conflicting witness prefix or restored backup | Quarantine, verify bytes and rebuild state. Never silently accept a shorter exposure history. |

Checkpoint-capable methods persist chunk ordering, hashes, algorithm version, input snapshot, random state and progress. Verify all before continuing. Other methods restart at step boundaries. Report recomputation and partial work. Preserve determinism policy, including declared numeric tolerances where byte identity is unsupported.

## 10. Branches, invalidation and cache

Use exactly two choices for a restore target, an explicit verified checkpoint or `INPUT_ROOT` representing admitted inputs. A missing target is an error. Verify the retained set is closed under dependencies, history is consistent and assets remain eligible. A branch has immutable ancestry and an append-only changing head. Fork only from eligible history. Do not inherit a retired tail by inferring a cutoff from event time.

A backtrack records its reason, source, retained set, excluded suffix, affected aims and impact. Create the replacement branch and by default retire the source. Preserve the discarded computation, diagnostic evidence and prior exposures in history. For example, after integration A collapses cell types, a scientist can restore verified QC and run B plus an unintegrated sensitivity comparison. B cannot silently consume A's output.

**Scope matters.** Abandoning a hypothesis excludes its discarded suffix on the replacement path. Existing siblings with independently eligible prefixes remain usable. A scientific defect invalidates relevant dependencies everywhere, including inherited sibling results, aliases, caches and imports. Fence uncertain scope immediately, then compute exact closure asynchronously. Review impact before committing a planned change. Classification uncertainty must never permit use while preview or traversal is pending. Recheck eligibility at publication. Withdrawal is a new record linked to the old seal.

| Edge | Required propagation |
|---|---|
| MEASUREMENT | Changed values invalidate numerical descendants, derived representations and claims. |
| MEMBERSHIP | Changed units, donors, inclusion or grouping invalidate affected aggregation, design, replication and inference. |
| ANNOTATION | Changed labels invalidate dependent subsets, population measurements and conclusions. |
| FIT | Treatment assignments, estimator or parameter changes invalidate affected fits, methods and calibration applicability. |
| COMPUTE | Traverse downstream operation inputs and derived artifacts. |
| EVIDENCE | Reassess diagnostics, external evidence and supported claims. |
| CLAIM | Withdraw affected interpretations and reviews. Literature-only changes need not recompute counts. |
| DISPLAY | Rebuild affected figures and presentation artifacts. |
| EXPOSURE | Retain permanently, independent of every computational correction. |

All direct inputs, implicit ports, cache hits, parent outputs, comparisons, plots, checkpoints, reviews, reports and exports call `can_use(principal, artifact, target_branch, intended_purpose, dependency_revision, authorization_context) → EligibilityDecision`. Include reason codes, applicable ceiling, required actions and evaluated sequence. Historical inspection requires separate permission and never makes an input eligible.

Use deterministic exploration caching only in the first release. Bind object digests, full semantic ancestry, unit membership, training closure, partition, method, complete settings, environment, seed, numerical reproducibility policy and authorization scope. Verify original receipts, immutable outputs, current ancestry and eligibility before every hit. Record reuse provenance and the current invocation. Equal bytes cannot erase non-count taint or cross branches. No exploratory cache use for confirmation. A protected restart uses the original verified attempt chain under the same plan.
