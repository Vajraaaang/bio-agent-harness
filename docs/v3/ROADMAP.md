# R2.1 implementation roadmap

[Start here](README.md) · [Live tracker](TRACKER.md) · [Worktree, verification and review procedure](WORKFLOW.md)

## 25. Ordering and work ownership

Each link opens a standalone task assignment. Each task uses its own fresh Codex chat, linked worktree and draft PR. The primary architecture thread owns integration, dependency changes, cross-task decisions, evidence reconciliation and tracking. Separate the planned dependency graph below from current readiness in the tracker.

The graph has **25 tasks and 13 waves**. Wave equals one plus the maximum predecessor wave, with an empty maximum of zero. Dependencies are mandatory, waves show possible parallelism. A task may start only with an assignment and a verified base containing its required accepted dependencies. No unrelated task in another branch can substitute for a prerequisite. Cross-task ports use the frozen contracts and isolated doubles until integration.

| Wave | Parallel tasks | Milestone or dependency boundary |
|---:|---|---|
| 1 | [T00](handoffs/T00.md) | Freeze contracts and safety boundaries before subsystem work. |
| 2 | [T01](handoffs/T01.md), [T05](handoffs/T05.md) | Storage and independent evaluation foundations. |
| 3 | [T02](handoffs/T02.md), [T03](handoffs/T03.md) | Eligibility and access authority. |
| 4 | [T04](handoffs/T04.md), [T06](handoffs/T06.md), [T09](handoffs/T09.md) | Legacy ingestion, measurement admission and synthetic scheduling. |
| 5 | [T07](handoffs/T07.md), [T10](handoffs/T10.md) | Compile scientific designs and run bounded offline workers. |
| 6 | [T08](handoffs/T08.md), [T11](handoffs/T11.md), [T12a](handoffs/T12a.md), [T12b](handoffs/T12b.md), [T12c](handoffs/T12c.md), [T12d](handoffs/T12d.md), [T18](handoffs/T18.md) | Protected protocol, independently owned assay adapters and mock remote integration. |
| 7 | [T13](handoffs/T13.md) | [Proposed four-stage plan and nine assignments](wave7/PLAN.md) within T13. Development evidence and an explicit scientific hold. |
| 8 | [T14](handoffs/T14.md) | Compile reviews against actual qualification evidence. |
| 9 | [T15](handoffs/T15.md) | Expose shared services. |
| 10 | [T16](handoffs/T16.md), [T17](handoffs/T17.md) | Build human and agent continuation surfaces. |
| 11 | [T19a](handoffs/T19a.md) | Challenge whole investigation policies and modalities. |
| 12 | [T19b](handoffs/T19b.md) | Reconcile migration, mock remote and integrated evidence. |
| 13 | [T20](handoffs/T20.md) | Optional research beyond the core release gate. |

## Task register

| Task | Wave | Direct prerequisites | Deliverable | Completion gate |
|---|---:|---|---|---|
| [T00](handoffs/T00.md) | 1 | None | Freeze contracts, invariants and threat model | Every published example validates or fails for the intended reason. All type references resolve, every transition has positive and negative fixtures, and independent architecture and statistical reviewers reconcile the complete catalog against R2.1. Publish exact commands, vector digests and outcomes. Downstream work can consume the versioned contract without using this conversation. |
| [T01](handoffs/T01.md) | 2 | T00 | Build V3 custody and atomic publication storage | Projection rebuild agrees with committed state. No reader observes a half-publication. Original V2 fixtures still verify byte-for-byte. |
| [T05](handoffs/T05.md) | 2 | T00 | Build independent evaluation foundations | Blind graders reject fabricated units, power by omission, skipped real evidence and self-report oracles. Preserve V2 historical records. |
| [T02](handoffs/T02.md) | 3 | T01 | Unify eligibility, checkpoints and invalidation | A hand-labeled dependency oracle agrees with all invalidated and untouched nodes. Current authorization is distinct from historical visibility. |
| [T03](handoffs/T03.md) | 3 | T01 | Establish privacy, identity and the exposure authority | Racing aliases cannot spend twice. Recovery across every witness boundary cannot reset prior knowledge. Privacy policy is enforced under failure. |
| [T04](handoffs/T04.md) | 4 | T02, T03 | Import V2 evidence without changing its source | Compare source files, hashes, permissions, IDs and chronology before and after. Prove safe repeat import and no inherited authority. |
| [T06](handoffs/T06.md) | 4 | T01, T03 | Admit measurements and biological observation identities | Input order is immaterial after alignment. Missing identity or raw lineage cannot enter count inference. Evidence remains traceable across subset, merge and aggregation. |
| [T09](handoffs/T09.md) | 4 | T01, T02, T03 | Replace in-memory scheduling with durable coordination | Fresh-process recovery matches an uninterrupted reference. No stale worker can publish. No compute is held during human waits. |
| [T07](handoffs/T07.md) | 5 | T06 | Compile estimands, designs and testing families | Audit and estimator receive one verifiable ordered design. Every refusal identifies evidence and offending condition. No response-driven redesign. |
| [T10](handoffs/T10.md) | 5 | T06, T09 | Run offline local jobs and bounded data queries | Authorized long jobs survive the legacy limit. Process termination, quota boundaries and stale cache refusals agree with independently checked manifests. |
| [T08](handoffs/T08.md) | 6 | T02, T03, T07 | Enforce protected analysis and statistical spending | Demonstrate a permitted adaptive follow-up using fresh independent data and reject every active-peer, fork, benchmark and session-reset bypass. |
| [T11](handoffs/T11.md) | 6 | T07, T10 | Implement verified bulk and pseudobulk adapters | Conformance to independently executed pinned references and sum oracles is documented with prespecified tolerances. No inherent scientific badge. |
| [T12a](handoffs/T12a.md) | 6 | T07, T10 | Validate donor-level composition | A hand-constructed membership oracle and independent transformed proportions agree. Duplicated units cannot raise effective replication. |
| [T12b](handoffs/T12b.md) | 6 | T07, T10 | Enforce spatial frames and valid measurement scales | Independent geometry oracle finds no invalid edges. Recreated normalization and selected layer agree. Twelve sections from three donors remain three donors. |
| [T12c](handoffs/T12c.md) | 6 | T07, T10 | Harmonize and synthesize independent cohorts | Reference pooling matches known cases. Duplicate cohorts, opposite orientation and unknown overlap cannot produce a replicated biological claim. |
| [T12d](handoffs/T12d.md) | 6 | T07, T10 | Track learned representations and biological conservation | Independent perturbations detect cross-partition influence. Collapsed embeddings cannot win. Shared learned metadata cannot establish unseen evidence. |
| [T18](handoffs/T18.md) | 6 | T03, T09, T10 | Specify and verify optional isolated batch execution | Mock provider acceptance, refusal and failure cases pass without networking, provisioning or charges. Live use has separate deployment-specific approval and evidence gates. |
| [T13](handoffs/T13.md) | 7 | T05, T08, T11 | Qualify estimator-specific statistical regimes | Reproducible oracle results and blind trials establish a narrowly supported route or a recorded hold with the route disabled. Missing trials are never a pass. |
| [T14](handoffs/T14.md) | 8 | T08, T09, T13 | Compile independent reviews and sealed claims | A caller cannot omit decisive probes or change a proposition during review. Tiers stay within enabled scope and positive controls remain narrow. |
| [T15](handoffs/T15.md) | 9 | T08, T09, T10, T14 | Publish versioned service and MCP contracts | Protocol distinguishes queued acceptance from scientific and transport failures. State reads stay bounded. No alternate client grants additional permission. |
| [T16](handoffs/T16.md) | 10 | T15 | Deliver branch-aware Studio and portable reports | Browser and direct service agree including retired main and partially complete study. Verified package and figure digests, accessibility, isolation and shell-size checks pass. |
| [T17](handoffs/T17.md) | 10 | T15 | Support durable autonomous Codex investigations | A fresh client recovers correct objective, eligible next actions, failure history and active jobs without original dialogue, duplicate submissions or self-granted authority. |
| [T19a](handoffs/T19a.md) | 11 | T05, T11, T12a, T12b, T12c, T12d, T14, T16, T17 | Evaluate complete scientific investigations | Every applicable investigation test has reproducible evidence or a documented unresolved gate. Evidence cannot grant untested authority. Failed trials are preserved. |
| [T19b](handoffs/T19b.md) | 12 | T04, T18, T19a | Reconcile migration, durability and release evidence | No unresolved P0. All mandatory gates for the proposed scope pass. Missing scientific evidence keeps those capabilities disabled. User decides release and merge. |
| [T20](handoffs/T20.md) | 13 | T19b | Evaluate experimental scientific extensions | A reproducible protocol and honest positive, negative or inconclusive assessment. No authority to modify production eligibility. |

## Integration rules

- T00 alone starts Wave 1. Independent reviewers check both the architecture and the statistical restrictions. Retain V2 behavior. T05 can design independent truth and references without T01.
- T04 consumes T02 and T03. Migration must preserve exposure restrictions and private isolation. T09 exercises synthetic handlers in isolation. Do not activate real scientific dispatch until T08 admission and invocation checks are connected.
- T11 and T12a–d can progress separately after T07 and T10. Coordinate shared registry edits here. Each first submits its own adapter and tests against the published boundary. Method implementation alone grants no statistical authority.
- T11 owns the disabled Fisher sharp-null candidate. T05 owns the independent legal-assignment and statistic oracle. T13 qualifies estimators within measured regimes. Other methods require their own qualification before promotion. T14 requires the independent verdict path and must support blocked methods. T19a tests the complete agent policy after T14, T16 and T17.
- T18 mock integration is required by T19b. A live provider is separately gated. T19b reaches every predecessor except T20, which is research-only. A user decision is required to merge or release any proposed change.

## Handoff contract

Each task submission identifies owned paths and exclusions, schema and dependency versions, implementation choices, positive and adversarial public-entry tests, independent verification, compatibility and migration effects, failure/recovery behavior, performance for affected operations, documentation and skill changes, and remaining limitations. Follow [acceptance IDs](ACCEPTANCE.md) and [gate definitions](QUALIFICATION.md). Post the evidence packet from [TRACKER](TRACKER.md). A task cannot pass statistical qualification merely by testing itself.
