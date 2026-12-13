# T09 public software fixtures

## Frozen expectations

Use disposable local stores, T00 wire revision 1, a pinned T03 coordinator and explicit
fixture authorization. Inputs are single bytes. The expected output on each port is
one plus the sum of input bytes modulo 256. Compare exactly. No scientific execution,
external provider, private enrollment, cache reuse or external release is authorized.

- A03 and A25 require the exact signed plan, input order and producer ports. Reject
  changed objects and unauthorized expansion. Mutable paths never reach a worker.
- A15 and A16 require durable waits without workers, attempt history across process
  loss, one committed result per revision, and zero late winners. Uncertain cleanup
  retains the reservation. Restart from a step, never an unverified chunk.
- A19 requires one stable admission on lost reply, with conflicting payload refused.
- A28 requires T02 to fence active work, including at the writer boundary.
  Historical winners remain immutable.

The real 100-operation, 12-hour parallel investigation and 72-hour human wait require
a separately frozen hardware profile, workload, fault schedule, independent rerun and
resource measurements. This gate remains NOT_EVALUATED. Virtual time and disposable
fixtures do not establish deployment durability or scientific qualification.

## Privileged host interface

Use a fresh public T01 domain with the T03 `runtime.authority.policy.Port` for an
authenticated coordinator. Keep the original actor and trusted clock across recovery.
Pin the distinct author, reviewer and witness with T03 Trust. The decision callback
must authorize the exact subjects locally. Provide T01 independent proofs and a
T02 `Coordinator` with an explicit policy on the same Store. Missing policy denies
use. Never enroll the protected fixture namespace to run public work.

1. Register trusted initial entities through `Store.register_version` and stage
   retained immutable objects before T02 Admit. This is a journaled initialization
   only. It cannot reset an advanced entity. Keep the independently retained prefix
   outside the rollback boundary, including after non-publication changes.
2. Construct `runtime.workflows.template.Template` with version fixture/1, the
   FrozenPlan, Branch and Authorization digests, exactly the canonical envelopes
   reachable from those roots, and optional additional human gates by step ID.
   The host chooses these extra stops. They confer no approval. Only exploratory
   root checkpoints, software fixture bytes, inspect/aggregate/summarize labels,
   fixed expansion, required joins and step restart are enabled. No arbitrary code
   runs. T01 verifies signatures and file identities. T03 checks current trust.
   All submitted roots must agree with T02 admission. Template metadata is capped
   at 320 KiB before compilation and the complete admission delta at T02's 384 KiB.
3. Construct `runtime.scheduling.service.Scheduler(coordinator, evidence, epoch=1)`
   on first creation. Submit with an opaque command UUID, scheduler revision
   and template. The private Handle returns the original receipt, task IDs in
   template order and admission cursor. This cursor is local. T15 owns signed
   transport cursors and the external SubmissionResponse. Replay rechecks the
   authenticated scope and current eligibility. Poll status or page history
   without recording successful reads.
4. Call queue for waiting steps. It derives the ordered invocation from eligible
   anchored winners. Attach each T02 Extend with the exact output edges after
   anchoring. Queue again after a verified decision or expired retry deadline.
   A terminal failure blocks the dependent frontier on evaluation. The host
   drives this loop and may lease independent ready steps in parallel.
5. Lease before starting work. Keep the returned 32-byte capability private.
   The assignment/1 port supplies the plan, step, worker, attempt, reservation,
   exact invocation records and scoped vector to a trusted local host. Dispatch
   returns immutable ordered bytes after durable RUNNING. Heartbeat every 20 s
   for leases up to 90 s, capped by the profile deadline. Stage verifies the
   fixture result independently and installs it privately. Publish takes the
   ticket, a T01 Proposal from the trusted verifier and the branch publication
   revision. For multiple inputs also pin an independently verified JSON
   ObjectReference over the canonical ordered object digest list. T10 can drive
   this sequence with its isolated fixture worker. Production handlers, scientific
   approval, OS quota enforcement and protected access stay disabled.
6. Use cancel to latch cancellation and interrupt for uncertain execution.
   The trusted Evidence port must check the subject against the exact job,
   decision or incident classification, termination, cleanup and final accounting.
   It must reject unknowns. Call settle only with that evidence and the original
   attempt ID. Superseded jobs keep outstanding resources until settled. Only
   verified transient infrastructure failures can retry. Conservatively charge
   the full profile including verification, staging and cleanup for each attempt.
   Reserve one profile for each step on admission. Limit live worker slots and
   memory separately. Never refund a failed attempt. The host supplies external
   capacity admission. These counters describe logical reservations.
7. On ownership loss reopen Store with the retained prefix and reattach T02.
   Call `runtime.recovery.restart.recover` with the prior epoch. The epoch advances
   before any reconciliation. Old active attempts are fenced even if recovery is
   itself interrupted. Reconcile before retry. For a lost publication response
   inspect the T01 winner and pending_anchor. Resolve that same request with
   the trusted witness and attach its receipt via Store.anchor. Rebuild the
   private view via Store.project. No external disclosure or export is enabled.

## Writer and replay

The scheduler.v1 domain stream holds scheduler/1 admission and task deltas.
Each delta commits its prior digest, custody head and epoch. Task transitions
carry T00 wire records. Guard evidence preimages are reproducible from the
original delta and actor using scheduling.model.transition. These are local
software fixture observations. T01 retains its separate independent proof
requirements for publication and anchoring.

The narrow T01 extension uses the existing schema and serialized FULL WAL
writer. The initial scheduler stream requires no preexisting bound tasks.
Standalone bind cannot bypass this stream. The scheduled control checks the
latest durable stage, attempt, token digest, invocation, reservation and epoch,
then binds in the same transaction as the T01 publication. Recovery rejects
an orphaned scheduled control. A failed comparison rolls both writes back.
The scheduler projects SUCCEEDED directly from that winner, even after lost
replies. The stream retains all attempts, including those never reaching
publication. T01's attempts projection only indexes bound publication attempts.
Existing unscheduled V3 histories retain their old behavior. V2 is untouched.

## Verification and limits

Run the [common gates](../../WORKFLOW.md) and the focused tests in
`tests/v3/t09`. Run the separate virtual trial from this checkout with
`uv run --frozen python -m tests.v3.t09.trial "$(mktemp -d "$PWD/tmp/t09/run.XXXXXX")"`.
The trial checks ten paths of ten operations, logical clock advances and
the ordered output digests against an independent byte sequence. The
interruption matrix uses smaller fixtures. No real-time or scale claim follows.

| Case | Evidence |
|---|---|
| A03 | test_fences checks replaced root and shared fixture implementation/lock bytes, post-dispatch replacement and wrong output. |
| A15 | test_recovery compares fresh-process losses to uninterrupted bytes across admission, lease, staging, sync, commit, witness and view projection. test_history checks further before/after control failures. trial exercises virtual time separately. |
| A16 | test_fences covers paused takeover, late submission, cancellation during staging, revocation and live writer expiry. |
| A19 | test_scheduler covers concurrent and repeated submission, revoked replay and conflicting payload. test_recovery kills the submitting process. |
| A25 | test_scheduler publishes and anchors a signed chain. test_fences swaps a predecessor and rejects expansion. test_join consumes two distinct producers of equal bytes. |
| A28 | test_history checks a sibling import, cache, review, report and staged consumer through T02 barrier and reviewed closure. test_fences races the writer. |

I02 and I06 remain open. Independent deployment custody, runtime durability,
privacy, migration, design validity, qualification, adaptive inference and
external replication remain NOT_EVALUATED here. There is no tier assignment,
clinical release, L4, external service or scientific evidence upgrade.

## Coordination corrections

The scheduler prepares each live T02 decision before acquiring the SQLite writer.
It uses the public checkpoint reducer to capture the same revision's immutable
policy subjects, including transitive inputs. The T01 compare-and-exchange
requires the complete original journal prefix. A correction, dependency advance,
enrollment or unrelated stream write between preparation and commit invalidates
that cut. Only bounded, non-reentrant policy and trust callbacks run inside the
writer. They recheck the current identities, science policy, approvals and lease
without acquiring the eligibility coordinator lock. If the scheduler commits
first, a concurrent T02 command may need to retry its stale prefix. Reuse the
original key and expected T02 revision. Never interpret a conflict as acceptance.

The study budget charges each admitted step once and each additional promised
retry once. The existing durable retry deadline holds that promise while waiting,
blocked or ready. Leasing replaces the promise with the numbered attempt in one
delta. The promise holds no worker. Unfundable transient retries end in FAILED
with BUDGET_EXCEEDED. Previously overcommitted experimental histories fail
budget verification on replay. Preserve them for inspection.

The controls in test_coordination exercise both writer orders at lease, dispatch
and stage, policy revocation, a separate domain stream, and two competing retries
across restart with four-byte and five-byte output limits.

During concurrent admission, the journal can advance inside T02 validation.
A scope change permits one replay-only lookup after fresh authorization.
An intervening barrier still fences use and a changed submission still conflicts.

For macOS SQLite teardown, T01 rechecks a WAL, SHM or rollback journal pathname
once when the observed regular inode has zero links, the current owner and mode
0600. A vanished name follows the existing missing-sidecar path. Any remaining
entry must pass the original ownership, file type, permissions and single-link
checks. The primary database and directory checks are unchanged. The lifetime
and refusal fixtures are in test_sidecars.
