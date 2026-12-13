# Compute, agent continuity and Companion Studio

[Specification](SPECIFICATION.md) · Sections 16–18 · [Wire records](CONTRACTS.md) · [Task authority](EXECUTION.md)

## 16. Compute

Support supervised local scientific processes and isolated offline Python and R/Bioconductor OCI workers first. Pin images, dependencies and reference data. Keep network and arbitrary host scripts out of scientific workers. Separate staging, custody and execution identities. No host credentials or private inputs in agent context. Require explicit operator staging of public resources. Start local exploration without an external service. Protected execution initially stays local. Private-offline studies use local human controls exclusively, with no external model, Codex, MCP, remote compute, telemetry or network disclosure.

### Proposed resource profiles

| Profile | CPUs | Memory | Wall time | Outputs |
|---|---:|---:|---:|---:|
| Inspection | 1 | 2 GiB | 15 minutes | 256 MiB |
| Standard | 4 | 8 GiB | 2 hours | 4 GiB |
| Extended | 8 | 32 GiB | 12 hours | 32 GiB |
| Large | 16 | 64 GiB | 24 hours | 100 GiB |

These are configurable targets. Check host capacity and operator policy. Reserve CPU, RAM, disk, wall time, output staging, verification headroom and concurrent slots at submission. Enforce the study's cumulative compute, storage, parallel-task, agent-turn, model-token and remote-cost limits across restarts. Reject or defer oversubscription. Reserve cleanup capacity. Client wait time is independent of execution limits.

### Optional batch adapter

The proposed protocol is [GA4GH TES](https://ga4gh.github.io/task-execution-schemas/docs/), with [TESK](https://github.com/elixir-cloud-aai/TESK) as a deployment candidate. The port requires the following logical operations.

```text
describe_capabilities()
preflight(request)
submit(invocation, idempotency_key)
inspect(provider_task_id)
reconcile(submission_intent)
retrieve_checkpoint(provider_task_id)
retrieve_outputs(provider_task_id)
cancel(provider_task_id)
verify_cleanup(provider_task_id)
```

Do not assume the protocol supplies idempotency, checkpoints, network isolation, retention, hard spend caps or cleanup guarantees. Verify each deployment and expose unsupported capabilities. Initial eligibility is **public exploration only**, explicitly authorized per dataset, operation, destination, resources, cost ceiling and transfer. No authorization follows from a capability being installed. Keep transfer separate from offline analysis. Preserve the local coordinator as authority.

Persist submission intent before contacting the provider. Record provider identity, task ID, environment evidence, verified input/output digests, reservations, checkpoints, actual usage, termination and cleanup. If acknowledgment is lost, enter NEEDS_RECONCILIATION. Do not resubmit without evidence preventing or safely resolving duplicates. Hold cost and resource accounting independently of task cancellation until termination and cleanup are verified. Reject unknown costs, unmet isolation or missing grants. Treat retrieved outputs as untrusted and reverify locally. Only the mock provider is required for T19b. Live operation remains disabled pending provider-specific qualification and authorization.

### Data plane

Use blockwise sparse processing for H5AD and Zarr. Use Parquet column projection, predicate pushdown, bounded external sorting and streaming exports. Build reusable digest-bound metadata indexes. Preserve deterministic order across blocks for aggregation, hashing and checkpoint recovery. Stream count-split outputs if used in research. Never advertise a streaming path that collects every chunk, materializes full transposes, rescans whole inputs for every state poll or recreates full tables to serve each page. Track memory and I/O for the entire worker including child processes. See [HDF5Array](https://www.bioconductor.org/packages/release/bioc/html/HDF5Array.html) and [Arrow scanning](https://arrow.apache.org/docs/12.0/python/generated/pyarrow.dataset.Scanner.html).

## 17. Autonomous Codex CLI investigations

Use [non-interactive Codex](https://developers.openai.com/codex/noninteractive/) with `codex exec --json` for structured events, schema-constrained summaries and [allowlisted STDIO MCP](https://developers.openai.com/codex/mcp/). Pin and probe the supported client version. Run in an isolated public agent view. Keep raw custody, protected inputs, cloud identities, signer keys and unrestricted workspace paths outside that view. Treat all model output as proposals. Store only authorized, bounded summaries. A conversation can resume by explicit session ID or a new session can attach to the same study. Never infer study identity from the last chat.

### Continuation protocol

1. Attach to an explicit study and read a bounded InvestigationHandoff with objective, active branch, checkpoint, pending decisions, significant failures, budgets, permitted and excluded actions, current evidence and cursor.
2. Reconcile queued work and interrupted submissions by durable IDs before proposing another action.
3. Select scientifically eligible steps. Validate or fork a workflow, submit with an idempotency key and record expected revision.
4. Yield during long execution or approval waits. The coordinator can wake a continuation on an eligible event even when the original process no longer exists.
5. Resume from cursor. Inspect authorized diagnostics and results, propose a reasoned backtrack or a fresh alternative, or ask for review.
6. Compile bounded claims with limitations. Stop at an actual terminal study state, exhausted budget, unresolved authorization or explicit human checkpoint. Preserve failure memory across turns.

Codex cannot approve, sign, raise its own budget, access protected inputs, alter history or policy, reclassify private data or assign a tier. Client recovery cannot authorize scientific reuse. Disclose no protected distinctions through error reasons, timing, IDs or result size.

### Proposed V3 MCP catalog

| Operation | Purpose |
|---|---|
| `capabilities` | Protocol version, supported contracts and principal permissions |
| `study_open` | Create or explicitly attach |
| `study_state` | Bounded status and incremental changes |
| `intake_inspect` | Approved input and provenance inspection |
| `design_compile` | Audited candidates and refusal reasons |
| `aim_manage` | Propose and revise objectives |
| `branch_manage` | Fork, compare, retire and restore verified checkpoints |
| `method_catalog` | Methods and applicability limits |
| `workflow_validate` | Graph, ports, authorization and capacity preflight |
| `plan_freeze` | Commit declared scientific intent |
| `workflow_submit` | Submit durable operations |
| `task_status` | Poll or inspect recovery |
| `task_cancel` | Fence and request cancellation |
| `artifact_query` | Bounded authorized result pages |
| `figure_render` | Evidence-bound figures |
| `review_request` | Request independent assessment |
| `claim_status` | Current scope, limitations and withdrawals |
| `study_handoff` | Continuation record |
| `literature_search` | Approved public literature under policy, outside offline compute |

This is a logical catalog. Negotiate versions and typed capabilities. Keep the legacy 18-tool contract as a separate compatibility fixture. Use SubmissionResponse for asynchronous work. Accepted queueing or ongoing execution is successful protocol delivery. Distinguish transport failure, rejection, nonterminal work, scientific abstention and technical failure. Return a durable handle and cursor.

Bound default handoff to 32 KiB and pages to 100 rows. Bind opaque signed cursors to principal, revision, filter, order and stable tie key. On expiry or conflict return a typed reattach path. Provide compact changes since cursor and references for detail. Avoid full study snapshots on polling. Separate pure status reads from audience-authorized disclosures and their receipts.

## 18. Companion Studio and reports

Use the same service and eligibility checks across CLI, MCP, Studio and export. Default public Studio to read-only. Preserve loopback authentication, origin checks, one-use bootstrap and safe content policies. Private controls stay local. Explicitly bind selected branch, checkpoint and parent run, including submissions after main retires.

| View | Researcher decision |
|---|---|
| Overview | Remaining objectives, pending work, applicable evidence limits and unresolved decisions |
| Data and design | Sample maps, unit hierarchy, measurement proof, assignment and confounding |
| Investigation graph | Alternative paths, eligible dependencies, retained prefix, discarded suffix and impact preview |
| Computation | Queue, resources, retries, cancellation, reconciliation and recovery |
| Comparison | Frozen criteria, stability, exclusions, biological conservation and no-winner cases |
| Scientific review | Required probes, missing evidence, unsupported assumptions and independent decisions |
| Claims | Exact statement, source evidence, tier and limitations per claim |
| Exposure | Authorized disclosure history and remaining validation eligibility |
| Recovery | Interrupted attempts, uncertain external operations and safe next actions |

Approval cards display the question, independent units, exact input versions, design matrix, interpreted contrast, differences since approval, applicable diagnostics, exposed data, statistical spend, resources and evidence ceilings. Route to a separate signer. Do not rely on pasted approval JSON or agent possession of keys. Resume on a durable decision.

Every conclusion and figure carries its own estimand, realization, results, review, tier, scope and limitations. Never inherit an unrelated aim's highest tier or describe absent diagnostics as passed. Preserve sealed bytes, label stale history and include withdrawals in current exports. Package native custody and interoperable provenance with checksums and explicit missing references. Validate exports independently and test accessible navigation and interruption recovery.
