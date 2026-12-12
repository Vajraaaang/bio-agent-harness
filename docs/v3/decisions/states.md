# T00 decision · Transitions, corrections and derived outcomes

[Execution](../EXECUTION.md) · [Science](../SCIENCE.md) · [Machine tables](../../../contracts/v3/transitions.json) · [Acceptance fixtures](../../../tests/v3/contracts/test_transitions.py)

## Reading the tables

Version 3.0.0 freezes a finite relation for each machine. For each member of `from`, the row defines one edge to `to`. Its `action` names the exact effect within the machine. Each scope has one authoritative current state and an append-only sequence of previous revisions. A request cannot supply its own state, evidence verdict, guard flags or effects. The listed owner decides semantics within its layer. Runtime composes the decisions and custody commits the evidence and projections together.

Check authentication, privacy, typed request, idempotency and scope revision first. A verified replay returns the original logical identity subject to current use and disclosure checks. It never repeats effects. For a fresh command, require exactly one listed edge or refuse `INVALID_TRANSITION`. Require every listed guard in order, with fresh affirmative evidence from the appropriate owner. A committed transition must name the listed action and include exactly one matching GuardEvidence proof for each required guard in table order, bound to this entity, revision, action, scope and evaluation. A missing or false fact returns that guard's `refusal`. Preserve the attempted transition, principal and reasons without granting its effects. Keep any existing denial, spend or disclosure in force. Send internal refusal details only to an authorized audience. Protected pre-window views remain neutral.

Initialize only from verified creation evidence. An initial label confers no permission. Create a task after template and resource preflight, a publication candidate from the exact attempt's private stage and a branch from admitted inputs or a verified dependency-closed checkpoint. Enter eligibility `CURRENT` only after a successful scoped use evaluation. A seal starts only at `Aim.seal_aim`. Create an aim draft, confirmation proposal, preallocated slot or unadmitted partition in its authorized scope. Register exposure before disclosure, a correction at its immediate barrier and the protected spend witness at its durable intent. Study is derived even on creation.

## Atomic boundaries and restart

| Boundary | Required coordination |
|---|---|
| Start | Reserve capacity at admission and convert the reservation to an attempt lease without double counting. Persist attempt before execution. Issue a new epoch on coordinator takeover. Use generation to revoke authority on replacement or cancellation. An expired worker cannot renew or publish by returning late. |
| Retry | The frozen ceiling, consumed resources, backoff deadline and exact invocation survive blocking, human waits, takeover and reconciliation. Apply them again at lease. Require verified termination and a classified infrastructure fault. A protected retry uses the same spend, approval scope and attempt chain. No second test or decision on revealed results. |
| Recovery | Rebuild committed winners and missing projections from events. Reconcile uncertain effects by their original durable identities. A confirmed winner is already `SUCCEEDED`. Resume a live execution or stage only under current ownership and verified evidence. Otherwise fence and discard stale output from eligible use. Reconcile termination, cleanup and final charges independently, even for cancelled or superseded work. |
| Publish | `Task.succeed` and `Publication.commit` are the same transaction. Preverify immutable objects outside the lock. Recompare every guard inside. Compare-and-set one winner per task revision and commit all references, receipts, event, outbound work and logical root. A later scientific withdrawal leaves `SUCCEEDED` intact. |
| Reserve | `Confirmation.spend`, `Slot.reserve_slot`, `Partition.reserve_partition` and creation of the durable witness intent are one serialized domain decision. Its own reservation permits only this intent to progress. All aliases and competing intents remain fenced. Before dispatching the append, persist `WITNESS_PENDING`. |
| Reconcile | A lost reply leaves the intent pending with its full allocation encumbered. Look up the same ID. Verify the exact signed append and authorized predecessor. Reissue only the identical request if authoritative evidence excludes prior acceptance and authority is current. No silent rebase. A conflict or missing tail fences the scope. Leave unresolved reservations unavailable, including abandoned ones. |
| Charge | `Witness.charge`, `Slot.debit` and `Partition.consume` commit once together. Project the pending confirmation as spent. Cancellation, revocation, abstention or a correction can prevent access but cannot stop accounting. Immediately fence a disputed partition. If a spend is pending, finish any required debit before appending its terminal denial. Keep the fence and full encumbrance during uncertainty. Preserve a terminal abstention too. Never decrement charges. |
| Access | Recheck authority after charge and again before mount. Bind to the current fenced invocation. Persist `ACCESS_CONSUMED` before the first mount. Reverify exact restart scope, witness availability and lease for each subsequent mount. Unrelated witness advances do not revoke correct scoped approvals. Renewal cannot change the authorized intent or replenish the slot. |
| Deliver | Verify the anchor before granting restricted disclosure. Record a potential exposure, then reauthorize at the first-byte boundary. `Publication.release` and first protected `Partition.disclose` record possible disclosure together. Later streams require a fresh audience-specific grant, full release guards and a new exposure receipt. A retry can only serve the same approved bytes. Keep partial and lost replies in history. |

The witness table describes protected spending. Publication anchors sign a prefix excluding their own receipt. Only an explicitly exempt, permanently discovery-only, already exposed scope can continue locally in a witness outage. For that scope the publication anchor stage records the local prefix and external confirmation remains pending. Log locally before release. A local prefix cannot satisfy an independent anchor requirement. Reconcile all such tails before widening permissions. An irrecoverably missing tail makes exposure unknown.

The confirmation guards describe a conditional future route. `qualified` is false for actual T00 use. A successful synthetic edge fixture assumes its named evidence solely to test the relation. No test here enables clinical release, biological confirmation, population direction, interval, equivalence, causality or L3.

## Scope of invalidation

Key the affected set by exact revision, semantic input facet and use scope. A branch abandonment excludes the discarded suffix and its dependents on the replacement path. Verify retained dependencies and record the reason and impact. Retire the source by default. Eligible siblings retain their independently valid prefixes. The retained root is explicit, either a named checkpoint or `INPUT_ROOT`.

For a scientific defect, fence every potentially linked scope immediately, including active attempts, before classification or preview. Seed the changed facets and traverse the directed dependency graph from those exact inputs to consumers to a fixed point using the table's `propagate` flag. Include implicit inputs, cache hits, imported identities, aliases, siblings, checkpoints, diagnostics, seals and exports. A literature change reaches dependent interpretations, without walking backward into unchanged count measurements. Keep exposure edges and prior knowledge permanently. If any mapping or edge role is ambiguous, retain the broader fence.

Review the exact preview and compare the closure versions again under the writer lock. A conflict keeps the fence and requires another preview. Append revocations and withdrawals linked to prior bytes. A fenced revision returns to current only on proof it is unaffected and all other active barriers have cleared. A stale revision requires a new identity for future computation. Historical inspection remains a separate permission.

## Study precedence

Refuse direct writes with `STUDY_DERIVED`. Compute flags over **all** required current aim revisions, the current completion record, and every outstanding obligation. Apply the first matching `study_precedence` row. All listed flags must hold. The empty list is the fallback.

| Flag | Evidence |
|---|---|
| `lost` | A prior completed outcome for this study revision has lost required eligibility. Keep withdrawal visible. A new revision can be assessed separately. |
| `interrupted` | Recovery, unresolved external effects, an uncertain commit, or witness reconciliation is required. |
| `human` | A durable decision is pending. |
| `partial` | At least one required aim is resolved and at least one is unresolved. |
| `terminal` | The required set is nonempty. Every member has a current eligible seal or a justified diagnostic abstention. No work, continuations, decisions, recovery or cleanup obligations remain. |
| `abstained` | At least one required aim has a justified diagnostic abstention. |

A missing, stale or superseded seal cannot resolve an aim. A historical withdrawal takes precedence over other flags. Recovery precedes waiting for a person, which precedes partial completion. Keep all lower-priority facts available to authorized reviewers. Even with every aim sealed, a pending continuation leaves the study in progress.
