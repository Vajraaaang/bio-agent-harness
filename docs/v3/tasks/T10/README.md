# T10 offline fixture execution and queries

## Frozen checks

Use the Wave 5 base 4e8dba99ff78053d7d4e12d938aca68e6fa3e6b6 with T00
wire revision 1, T02 eligibility and T09 assignment/1. The original Wave 5
trial used T06 measurement.proof/3. Current count reductions require
[measurement.proof/4](../T06/README.md#revision-4-migration).
All inputs are disposable public software fixtures. The profiles and data
generators below are engineering choices. No user scientific parameters,
protected access, fitting, release decision or clinical authority follow.

* A17 and S01. In a signed T09 fixture, compute one plus the sum of ordered
  bytes modulo 256. Require exact equality before staging. Compare the
  manifest with the task, object and independent verifier. Require a real
  121 second controlled wait under a 180 second profile with renewals.
  Exercise fixed Python and R adapters, including pinned local OCI images
  where staged. No tags, pulls, mounts of host inputs, shell requests,
  network, private mode, telemetry, remote work or grants by a caller.
  Refuse unsupported resources before submission. Cancel during execution,
  check the process group and the scheduler separately. Keep uncertain
  reservations held. Charge the complete signed profile even on failure.
* A04 and A07. Keep numerical observations independent from count eligibility.
  Check an exact admitted sum, then taint an equal-byte parent, change the
  source proof, revoke trust, alter output and retire the branch. Reject
  historical, implicit, path, confirmation and stale inputs. Recheck the
  original immutable objects and the full current closure on each hit.
* A18. Independently generate one million integer fixture rows in Parquet.
  Project selected columns and test a range predicate, ties and both orders.
  Compare exact sorted bytes and sums to an independently generated sequence.
  Interrupt after a committed block, reopen and resume, compare a differently
  split clean run. No in-memory whole table or per-page reindexing. Check cold
  construction, warm seeks, bytes read, parallel T01 commands and writer
  durations. Require at most 100 rows per page, coordinator peak RSS below
  2 GiB and streaming tree below 8 GiB. Reject changed requests, expiry and
  forged cursors. Check hashes outside serialized writes.

Record host limits and input identities before each trial. Use a local
exclusive verification lock for full gates. The scale control is a synthetic
result table. T06 inline axis admission, D04, independent deployment, real
12-hour execution and a 72-hour human wait remain unqualified. The host
ports return private coordinator evidence only. T15 owns external delivery
and exposure checks. No legacy behavior or contract revisions change.

## Trusted integration boundary

T10 extends the T09 **public software fixture** only. Use the accepted T01
Store, T03 coordinator Port, T02 Coordinator and T09 Scheduler on the same
authority. All methods here are for that trusted host. Require independently
provisioned policy, original keys, proof verification, monotonic time and
external prefix retention. Keep the working directory and interpreter
installation immutable to workers. No agent receives a signing key, input
descriptor, process handle, scratch path or lease. There is no public script,
path, network, remote, private, protected, scientific or clinical route.

### Launch and publish

1. Pin a local operator Host in `runtime.backends` before template signing.
   Supply the chosen Python or R language and optional OCI backend. OCI
   requires a staged image ID as 64 lowercase hex digits. Use local Docker
   on its Unix socket with cgroup v2, a current minimal compute seccomp
   profile and a restricted non-root image with the required interpreter
   and /bin/cat. Check the ID with image inspect and create with pull disabled.
   Missing images or required controls fail closed. No tag is executed.
2. Store the 32 bytes from `bytes.fromhex(local.identity(host))` as the
   T00 Environment lock ObjectReference with media type
   `application/vnd.devharness.offline-launch.v1`. The identity commits the
   adapter, supervisor, resource implementation, program, delay and native
   executable identities or image and confinement profile. The operator
   must independently pin the installed OS, native libraries and dependent
   tools. Sign the T09 fixture template with an explicit ResourceProfile.
   Authorize the exact launch binding over the immutable template, host
   configuration and identity through T03. Never derive that permission
   from the work request.
3. Call `Runtime(scheduler, spec, host).submit(key, revision)`. T09 charges
   cumulative CPU, wall, output and storage, including verification and
   cleanup, and persists parallel and memory reservations. Agent, token
   and remote spend are always zero. Queue and lease via T09, then call
   `execute(ticket)`. A second host-wide capacity check and hold precedes
   dispatch. Only the ordered immutable bytes from T09 dispatch reach the
   fixed adapter. T09 renews the lease at 20-second intervals within its
   original deadline. A stale ticket, loss of authority, cancellation or
   quota breach stops execution. Successful bytes are independently checked
   against the signed input order before staging.
4. Build the ordinary independent T09 proposal using the actual backend
   and `accounting(ticket)`. Call `publish`, then the ordinary witness and
   T02 attachment procedure. The scheduler resolves the backend from
   `offline.workers.v1` and rechecks the exact usage digest and launch
   grant when committing. Native T09 fixtures keep the original local
   binding. A T10 lock with missing evidence cannot fall back. The local
   Docker container ID remains in the host receipt. No provider is contacted.
5. Request cancellation through T09. A killed worker is only one step in
   cancellation. Verify the entire process group, container removal, scratch
   cleanup and accounting independently before T09 settlement. On ownership
   loss use T09 recovery, then `reconcile(task, attempt, evidence)` for an
   unresolved host hold. The T09 Evidence port must verify the exact cleanup
   proof for that job under the writer. Preserve unknown measurements.
   Settle separately with the approved outcome and corresponding evidence.
   Never rerun or release an uncertain hold just because its lease expired.

### Enforcement limits

The default Profile is a one-CPU fixture with 512 MiB RAM, 180 s wall,
64 MiB scratch, 1 MiB output, 8 MiB verification and 1 MiB cleanup. These
limits describe this control, independent of the proposed production
profiles. Additional live holds cover verification and cleanup capacity.
Native Linux requires libseccomp, CPU affinity and address-space limits.
macOS requires sandbox-exec. Native jobs use isolated startup, fixed
single-thread settings, empty scratch, no network, CPU and file-size
rlimits, bounded pipes and a process group. Poll group RSS, CPU and scratch
at approximately 100 ms and recheck wait4 counters. These are sampled
aggregate limits. File limits apply per file. Short between-sample peaks
can escape measurement. No claim of hard aggregate native isolation or
support for arbitrary code follows. The host must isolate its data and
supply realistic capacity caps. This implementation supports a single
coordinating domain per assigned host quota.

Docker applies hard CPU rate, memory, swap, PID and tmpfs limits and
read-only root confinement. Verify inspect before start. The fixed program
holds its output open while the supervisor separately reads cgroup memory
peak, CPU and I/O counters. The receipt distinguishes guest counters from
host CLI block I/O. The charged memory conservatively sums guest cgroup
peak and host process peak. Guest file cache and the counter reader can
contribute. Host engine overhead outside the container and work after
sampling are outside this measurement. Failure before measurement confers
no verified accounting or publication. Full profile reservations remain
charged independently.

## Storage

Register `Source.artifact(codec).digest` under T02. The descriptor includes
an explicit object digest, size, fixture ID and either a T06 revision,
manifest and proof or an explicit null for a standalone Parquet result
table. A Scope binds canonical T00 Branch bytes and a current T02 Use.
The exact operator-authorized artifact, current branch, purpose, principal,
dependency versions and T02 ancestry must agree. A path or alias cannot
substitute for the registered identity. Registration of these software
fixtures never establishes COUNT-1 by itself.

* `Cache.reduce` computes exact uint64 column totals in aligned feature
  order across T06 pages. Check the original immutable plan and proof,
  target, every contributing object, binding, curator and T02 closure
  even on hits. Each reduction uses a single T06 session. Its verified object
  identities also guard the T10 commit. Preserve old cache entries as history.
  Reject prior proofs before lookup, including retries of the original invocation.
  Register a fresh Source and T02 scope after readmission, then use a new
  invocation and recompute the first result. Equal bytes give no exemption.
  Require the trusted registry to authorize the complete
  semantic key, including T00 CacheKey, current scope and asset closure.
  Only deterministic exploration is supported. The host supplies verified
  membership, training, method, environment, parameters, randomness and
  tolerance digests. Record each invocation and origin in
  `offline.reductions.v1`. No row of that stream grants scientific use.
* `Queries.open` accepts explicit public fixture tables only. Project
  one to eight non-null int64 columns with JSON-safe integers. Sort by
  the first field and original row ordinal. Descending reverses both.
  The optional inclusive minimum applies to the first field. Each group
  is bounded to 65,536 rows and 8 MiB, at most 128 groups. Use trusted
  staged Parquet metadata. Unsupported layouts are refused. Reserve space
  for runs, merge and installation under a 1 GiB index construction ceiling.
  The operator must budget retained objects separately.
* The T01 journal stores digest-linked part records and a final manifest.
  Resume at the first uncommitted row group after checking retained parts.
  Keep the descriptor session open across pages. Every new session verifies
  the source and index once. Warm pages use direct seeks, check immutable
  identities and reauthorize. No table is recreated on a page request.
  `View.page` and streaming `export` use one signed cursor implementation.
  Export delivers one complete checked Page per yield. After a pause,
  resuming the iterator requires a live session and current permission.
  The host signer returns an Attestation over the supplied CursorBody digest.
  Require the currently pinned T03 coordinator. The opaque token binds the
  T00 QueryScope, exact cursor-free ArtifactQuery, projection, ordering,
  stable tie, scope, principal, eligibility revision and event prefix.
  Expiry after five minutes or a conflict requires reattachment. These
  objects are internal projections. No T15 disclosure grant or audience
  receipt is implied.

## Reproduction

Run the [workflow](../../WORKFLOW.md) and focused tests under the same
checkout and offline environment. Use a fresh absolute path per trial.
Supply the operator-staged R image ID without its sha256 prefix.

```bash
uv run --frozen pytest tests/v3/t10 -W error::RuntimeWarning -s
uv run --frozen python -m tests.v3.t10.trial "$out/extended" extended
uv run --frozen python -m tests.v3.t10.trial "$out/scale" scale
uv run --frozen python -m tests.v3.t10.trial "$out/native-r" R
uv run --frozen python -m tests.v3.t10.trial "$out/container-r" R-oci "$r_image"
```

The extended trial advances the synthetic fixture epoch with actual
elapsed monotonic seconds. The scale trial writes one million deterministic
rows, exits a separate process after seven of 31 groups and changes batch
size on restart. Compare against a fresh store and independent ordered
integer encoding. Run 40 parallel ledger writes during 50 pages. T01
hooks time each observed writer from lock acquisition to commit. Instrument
object verification and installation to reject hashing by the writer.
Separate simulated counter breaches from the actual process cancellation
and reaping checks. A15 endurance, D01–D09, deployment isolation, biological
and statistical qualification and release remain NOT_EVALUATED here.
`clinical_release_allowed = false` permanently.

### Review corrections

A reservation now replays the T09 public state before the writer, compares
the exact template, assignment, lease, epoch and profile, and prepares the
T02 closure. T01 checks the retained journal prefix, approval, grant and
expiry during both writer checks. Cancellation or takeover before that
commit leaves no new hold. Later cancellation keeps the hold through
cleanup. A scratch cleanup error leaves the host hold unresolved even when
the process group has exited. The receipt records an attempt-scoped scratch
name. Reconciliation checks absence and requires independent host evidence.

Projection validation revision 2 invalidates prior experimental indexes
without deleting them. Skip a filtered group only when the trusted metadata
proves that every selected column contains non-null, JSON-safe int64 values.
Otherwise inspect the projected data before applying the filter. The
reconciliation tests vary the row-group boundary around the same invalid row.

### Native Linux peak accounting

A forked child's initial Linux wait4 high-water mark can include the
coordinator's resident memory before exec. A small isolated launcher now
forks the fixed adapter after a fresh exec. It closes the accounting
descriptor in the child, reads the child wait4 usage independently, and
adds its own post-exec VmHWM. Charge the larger of this conservative sum
and the live group sample. A missing completion measurement prevents success.
The original wall, CPU, address-space, output and memory ceilings still
apply. The regression keeps 80 MiB resident in the coordinator while
running a separate 64 MiB worker profile.
