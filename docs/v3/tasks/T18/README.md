# T18 offline batch fixture

[Handoff](../../handoffs/T18.md) · [Acceptance](../../ACCEPTANCE.md) · [Workflow](../../WORKFLOW.md)

## Frozen test protocol

The assignment permits only a disposable in-memory provider. Use T00 wire revision 1,
one public T09 `inspect` step, one unmeasured software fixture byte and one output.
Use T03 coordinator and operator identities, T02 admission, T09 lease and approval
checks, T10 profiles and holds on the same T01 store. Pin the mock adapter in the
signed environment. No executable payload, real transfer, network, account, billing,
private data, protected work, external disclosure or scientific inference is in scope.
Clinical release remains false. All parameters here are fixture choices.

Use a non-idempotent provider to test the coordinator. An automatic retry on timeout
could double a charge. Journal the intent and maximum cost before any handoff, then
record possible delivery before the first byte. A missing provider record after this
point is inconclusive. Preserve the original key, provider IDs, acknowledgments,
usage, disputes and outcome. Never use cancellation as a refund. Require an independent
host decision for retry. Support only step restart. A checkpoint request must reveal
no invented checkpoint or chunk guarantee.

The public input is hex 00. Require output hex 01, exact SHA-256, matching typed
manifest, declared schema, environment, one port and independent local recomputation.
Accept no numeric or byte tolerance. T01 and T09 forbid remote publication. Publish
only the locally reproduced fixture result, using local accounting with zero real
remote cost and null provider ID. Preserve the provider transcript separately under
the same task, invocation, attempt and reservation. A provider success alone conveys
no publication permission.

| Case | Intervention and independent oracle |
|---|---|
| A16 | Pause A for 90 s, reopen and take over. Require verified cleanup and T09 backoff before B. After B commits, the sole T01 winner must name B. Cancel at staging and require no winner. |
| A17 | Run the 180 s, one-CPU T10 profile past 120 s. Renew every 20 s. Check both a deterministic clock and a real elapsed-time trial. Missing capacity, unsupported destination, grant or guarantee must leave zero mock submissions. |
| A29 | Simulate lost acknowledgment, duplicate lookup rows, ambiguous jobs, delayed cancellation, cleanup and invoices, corrupt retrieval and interruption. One unique receipt per intent. Hold 180 test microunits until verified. Charge one XTS microunit per started simulated second, minimum one, capped at 180. A 121 s job costs exactly 121. Recompute from timestamps and compare all invoice fields, with no rounding down, currency conversion or null-to-zero coercion. Reject even one extra unit or invoice. |
| S01 | Challenge private mode, mixed input, unapproved identities, disclosure and external execution routes. Expect denial before any mock byte or job. |

Use fresh disposable stores and the frozen synthetic T00 test signers. Test schema
and signature errors, grant expiry and revocation, budget overflow across attempts,
withdrawn eligibility, cancellation, wrong leases and missing evidence independently.
Treat remote output and cost assertions as untrusted. Expose no provider-specific
endpoint. Real deployment, A15 endurance, cross-surface integration, protected
execution, cohorts, scientific qualification and release remain NOT_EVALUATED.

## Trusted host procedure

This implements the nine logical [operations](../../OPERATIONS.md) as a closed
software simulation. No TES HTTP client, provider account, live adapter, real
tariff, deployment guarantee or T15 client route exists. Use the public package
`devharness.runtime.backends.tes` and a fresh disposable T09 fixture store.
The executable [example host](../../../../tests/v3/t18/fixtures.py) is test code.
It contains deliberately public fixture keys and a permissive test policy.

1. The trusted host pins one T03 coordinator, one operator, a distinct author
   and reviewer, the canonical domain root, a trusted clock, T02 policy, T09
   Evidence and T01 independent proofs. Pin the exact T10 host and one plan per
   adapter. Keep the host configuration, policy callbacks, in-memory provider,
   ledger and lease tokens outside the worker and client boundary. Retain the
   prefix independently across restart. Never enroll a protected domain here.
2. Set the signed Environment lock to the 32 bytes from `tes.identity()` with
   T10 media type `application/vnd.devharness.offline-launch.v1`. This pins the
   Python version and hashes of the mock, verifier, fixture, scheduler service
   and resource implementation, plus the T10 local launch identity. Pin the
   installation and dependencies externally.
   The distinct lock prevents standalone T09 publication without a T10 receipt.
3. Use one exploratory root artifact in the current public domain. Require
   `software_fixture`, binary `fixture-byte` version 1 and one byte in each direction.
   Resolve the exact root, operation, environment, output schema, dependency
   vector, profile, workflow budget and approvals from the signed template.
   The transfer object must be the root object itself. No paths, commands,
   arbitrary payloads, secret keys or mode overrides enter this interface.
4. Provision `Permit` with the canonical T00 TransferGrant, operator transfer
   Attestation and ResourceBudget ceiling as UTF-8 strings. Destination is
   `memory-fixture`. The per-attempt ceiling covers one full signed profile,
   storage including staging, verification and cleanup, one parallel slot, zero
   turns and tokens, and one test microunit per wall second. The study must
   authorize XTS independently. A zero cap refuses this paid simulation.
5. Install `TransferPolicy` as the trusted Port decision, with the original trust,
   clock and underlying host decision. Configure the latter to allow the exact
   operator-reviewed `subject("preflight")` and `subject("submit")` separately
   for authorization, plus `subject("reconcile")` for internal domain work.
   Preserve this binding on recovery. Ordinary T01 and T09 permissions still
   apply. Revoking a transfer must leave the coordinator able to reconcile
   outstanding effects. Never delegate these policy decisions to a request.
6. Construct `Batch(scheduler, spec, MockProvider())`. Read
   `describe_capabilities()`. Use `admit(key, expected)`, then the T09 queue
   and lease operations, then `preflight(ticket)` and `submit(ticket, key)`.
   The private ticket resolves the exact T00 Invocation. A separate, stable
   UUIDv4 identifies the provider request. The provider has no idempotency.
   All provider-facing payload and result types use the T00 operation map.
   Trusted controls are local method arguments. Heartbeat through T09 while
   running. No wait timeout grants a new lease or extends the wall deadline.
7. Inspect by provider ID. `retrieve_checkpoint` reports a null checkpoint.
   Only a live ticket can call `retrieve_outputs(id, ticket)`. Verify the
   environment, manifest, edge, schema, output contract and download hash.
   Recompute locally from the T09 snapshot and stage only the exact matching
   local byte. The mock's provisional IDs cannot become a local publication.
   Call `verify_cleanup(id)` and inspect the reservation before publication.
8. Build the ordinary independently verified T09 Proposal with
   `accounting(ticket)`. Call `publish(ticket, proposal, revision)`, then use the
   T01 witness and T02 attachment procedure. T09 resolves the T10 hold, current
   operator binding and exact local usage in its existing publication transaction.
   T01 records one local winner and a later anchor event. Neither establishes a
   scientific result. No change to shared exports, V2 readers, service routes,
   package manifests, T00 contracts or existing ledgers is required.

## Accounting and recovery

The coordinator compares the complete T01 prefix on each append to the
`tes.mock.v1` stream. Reconstruct T00 records from the order, retained signed
template, T09 invocation and the frozen codec. The versioned local events record
reservation, possible handoff, acknowledgment, changed observations, stage,
dispute and settlement. Read `balance()` as simulated charged and outstanding
microunits for this study. Count each attempt once. T09 retains full profile
charges separately. T10 holds live capacity through verified cleanup.

The mock starts at the durable handoff instant. Its configured duration advances
on the host clock. At the profile deadline the mock fails and stops accruing
cost. The simulated worker uses one CPU second, two payload bytes of memory,
no scratch, one slot and one output byte on success. Mock Usage is separate from
the measured local verification stage. The fixed T10 local Python verifier
receives only the original public fixture byte. The coordinator checks the download
and compares the independently reproduced local byte before staging. T10
measures the isolated process group and reports CPU, wall time, peak memory,
scratch and block counters. Its [sampling limits](../T10/README.md) apply.
The 512 MiB ceiling is unchanged. A T18 launch marker without a subsequent
receipt confirming process reaping and scratch cleanup keeps both holds
open even if the mock has already removed its output. No live provider
resource guarantee follows.

- After interruption, reopen against the retained prefix, call T09 `recover`
  and rebuild the host with the same provider. Resolve `intent(attempt)`.
  Before possible handoff, `withdraw(intent.digest)` requires a fenced task
  and affirmative no-transfer evidence. After the handoff marker, even an empty
  provider inventory is inconclusive. Preserve both holds. A missing acknowledgment
  enters NEEDS_RECONCILIATION. Call `reconcile(intent.digest)` without resubmission.
  A recovered owner cannot publish with an old ticket.
- Use T09 cancellation first for a missing ID. Once known, `cancel(id)` latches
  cancellation before asking the mock to stop. Continue checking termination,
  cleanup and billing independently. Unexpected job identities, conflicting
  replies, duplicate invoice lines, reused invoices and inconsistent amounts
  remain disputed. No automatic dispute override or refund exists.
- T09 Evidence must independently check the cleanup subject under the writer
  from locally pinned facts, without reentry or I/O. The subject is SHA-256 of
  canonical JSON over `["tes.cleanup/1", task, attempt, reservation, invocation,
  detail]`. Detail is null only for proven non-delivery. Otherwise it is
  `[intent_digest, provider_id, start, end, status, invoice_id, amount, "XTS"]`.
  Check actual termination, removed payload, final billing and unique task.
  The closed T00 Reservation binds the exact Usage. If the coordinator stops
  after that append, repeat cleanup verification to complete the T10 release.
- Use T09 `settle` with separate evidence of the exact classified outcome.
  Only verified transient incidents within T09 backoff, attempt and budget
  limits permit a new attempt. The adapter rechecks remaining cost before
  any further handoff. A permanent dispute or lost in-memory provider can
  hold capacity indefinitely. This is deliberate conservative behavior.

## Evidence and limits

| Case | Reproduction |
|---|---|
| A16 | [Recovery](../../../../tests/v3/t18/test_recovery.py) covers takeover, paused staging and commit-time cancellation, grant expiry, revocation and correction. |
| A17 | [Timed trial](../../../../tests/v3/t18/trial.py) uses monotonic time and six scheduled heartbeats. The ordinary suite uses deterministic clock jumps. [Boundary](../../../../tests/v3/t18/test_boundary.py) checks overrun, capacity, separate permissions and remaining budget. |
| A29 | [Batch](../../../../tests/v3/t18/test_batch.py), recovery and boundary tests check delayed replies, disputes, rehashed corrupt bytes, concurrent replay, failed cleanup evidence and interrupted writes before and after acknowledgment and settlement. |
| S01 | Boundary tests check private mode on privileged methods, mixed or unsupported requests and no mock transfer. Other interfaces and operational privacy remain separate gates. |

Run the [common checks](../../WORKFLOW.md) on the same SHA. From the assigned
checkout, set `out` to a fresh absolute ignored evidence directory.

```bash
UV_OFFLINE=1 uv run --frozen pytest "$checkout/tests/v3/t18" -W error::RuntimeWarning
UV_OFFLINE=1 uv run --frozen python -m tests.v3.t18.trial "$out/extended"
```

Store restart tests inject exceptions and reopen against committed prefixes
with a surviving mock or explicitly missing inventory. They do not demonstrate
real host crash survival, external retention, deployment security or live TES
conformance. T19b owns integrated acceptance. I07 remains open for live use.
`clinical_release_allowed = false` permanently.

### Withdrawal after coordinator loss

Before the handoff marker, a coordinator can stop after the T18 reservation,
the T10 hold or T09 dispatch. T09 may already have settled or replaced that
attempt when recovery begins. Use the original attempt, reservation and
invocation to find its cancellation, interruption, supersession or settlement
in T09 history. The current task may belong to a different worker. Never
interrupt or release that worker to reconcile an older reservation.

For this cut the host Evidence port must also confirm `no_handoff` for the
original Job and SubmissionIntent digest. Check that exact intent and attempt
against the authoritative fixture inventory. Unrelated jobs and their invoices
remain intact. A missing provider response alone cannot establish non-delivery.
Any durable handoff marker, including one without a returned ID, prohibits
withdrawal. A live unfenced lease also prohibits it.

The owner-only `tes.withdraw.lock` in the disposable domain serializes concurrent
withdrawals through release of the original T10 hold. The WAL retains authority.
Replaying an already committed withdrawal can finish that release once. The
[withdrawal controls](../../../../tests/v3/t18/test_withdraw.py) combine A16
takeover with A29 interruption, concurrent handles, a running replacement, lost
withdrawal responses and a previous confirmed invoice.

### Verification history

The first Ubuntu preview charged the lifetime peak of the entire test runner
to each mock verification. Fourteen T18 cases refused at the 512 MiB ceiling.
[Meter controls](../../../../tests/v3/t18/test_meter.py) require T10 worker
evidence, reject a one-byte memory overrun and hold through missing worker
and scratch cleanup receipts. The provider remains an in-memory double.
Experimental transcripts from earlier draft revisions are retained for
inspection only. Never resume them under a new implementation lock.
