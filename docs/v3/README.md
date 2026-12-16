# DevHarness V3 · Architecture and project index

**Reviewed R2.1 design.** See the [project tracker](TRACKER.md) for current implementation status. An investigation should survive a process restart, a corrected sample sheet and a discarded hypothesis while retaining every attempt and prior disclosure. Scientific conclusions remain limited to independently supportable evidence.

[T00 acceptance and integration order](reviews/T00-2b6b1e8.md) · [All 25 tasks and 13 waves](ROADMAP.md) · [Live tracker](TRACKER.md) · [Git and review procedure](WORKFLOW.md)

**Wave 7 design proposal.** Read the [T13 addendum](wave7/README.md), [nine child handoffs](wave7/PLAN.md) and [adversarial controls](wave7/ACCEPTANCE.md). No child is dispatched. The [T01 custody prompt](prompts/T01.md), [T05 evaluation prompt](prompts/T05.md) and [initial T00 findings](reviews/T00-3b10279.md) remain as history.

## For an implementation chat

1. Read [AGENTS.md](../../AGENTS.md), the [specification](SPECIFICATION.md), [review conditions](REVIEW.md) and [workflow](WORKFLOW.md). Confirm the assigned task, base and ownership with [the tracker](TRACKER.md). Work in an isolated linked checkout.
2. Open the task's handoff from [the roadmap](ROADMAP.md). Each contains dependencies, source starting points, ownership, exclusions, a sequence, acceptance cases and verification. Use the tested current base to check for moved files.
3. Execute only the authorized assignment. Return the evidence packet to the primary architecture thread. Do not merge without the user's explicit approval. No task confers permission to download data, expose private information, provision compute or incur charges.

## Complete design

| Chapter | What it decides |
|---|---|
| [Specification](SPECIFICATION.md) | Navigation for all 29 R2.1 sections, research basis, 32 invariants, four-layer boundaries, trust assumptions, milestones and demonstration |
| [Contracts](CONTRACTS.md) | Required record fields, canonical bytes, measurement lineage, keyed study design, workflow templates, realized inputs and approval scope |
| [Execution](EXECUTION.md) | Durable tasks, leases, publication, recovery, branching and semantic invalidation |
| [Science](SCIENCE.md) | Exposure, one-use protected partitions, multiplicity, methods, claim review and state machines |
| [Operations](OPERATIONS.md) | Local resources, optional authorized batch service, Codex CLI continuity, MCP, human decisions and Studio |
| [Migration](MIGRATION.md) | Retain, replace and consolidate V2 components, historical compatibility and rollback |
| [Qualification](QUALIFICATION.md) | D01–D09 references, independent statistical and operational targets, gate-specific verdicts |
| [Adversarial acceptance](ACCEPTANCE.md) | All 49 cases with contributor handoffs and mandatory outcomes |
| [Independent review](REVIEW.md) | Initial objections, revisions and limits on scientific promotion |

## Project controls

- [Roadmap](ROADMAP.md) is the dependency plan. [Tracker](TRACKER.md) is the mutable status and decision record. The primary thread coordinates parallel work and updates shared status. [Workflow](WORKFLOW.md) sets development, verification, review and Git conventions.
- The linked chapters together preserve R2.1. Treat individual handoffs as scoped views. In a conflict, record the specific discrepancy for architectural adjudication and continue unaffected work. Never relax an invariant or rewrite sealed evidence to resolve a conflict.
- This package is self-contained at the documentation base. It requires no local untracked plans or conversation transcript. Pinned V2 source is the baseline, separate from proposed V3 interfaces. T00 owns the formal machine-readable freeze.
- Keep `custody ← bio ← runtime ← interfaces` acyclic. Preserve `clinical_release_allowed = false` permanently. Higher scientific tiers require their own successful independent gates. No clinical state exists.
