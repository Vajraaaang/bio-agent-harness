# Dependency-ordered Wave 7 plan

**Corrective prerequisite.** Keep the nine owners below. Require the versioned successor, corrected upstream method-identity reconciliation, both fresh reviews, exact integrated verification and separate authorization before Stage 7.1 dispatch. C03 itself uses the already assigned #39 path under [corrective preflight](HANDOFF.md#existing-c03-checkout). See [ordering and dependencies](corrective/MIGRATION.md#ownership-and-barriers). No branch is an approved implementation base by its name.

[Index](README.md) · [All parent waves](../ROADMAP.md) · [Common dispatch instructions](HANDOFF.md)

**Approved decomposition.** Preserve the parent graph of 25 tasks and 13 waves. Decompose the T13 implementation and review workload into nine individually gated draft PRs. The parent is the integration milestone. No tenth umbrella implementation branch is needed. A handoff is a future assignment template, never permission to start.

The integrated [baseline](DECISIONS.md#integrated-revision) contains T05, T08 and T11 and their upstream prerequisites. The original addendum was integrated by #38. Require the corrective decisions and reviewed implementation on the actual upstream base before any later stage. Confirm the final scope and assumptions on the actual base. The current tracker marks dependency readiness only.

## Implementation register

Numbers in the predecessor column refer to T13 children. A task may use only the public surfaces of the merged predecessor closure. Every child owns its own tests in `tests/v3/t13/pNN/` and task documentation in `docs/v3/tasks/T13/NN/`. Replace NN with its two-digit number. Each owner creates their own subpackage markers. The only shared markers are reserved to 01 below.

| Stage | Future handoff | Required predecessors | Deliverable | Exclusive source root |
|---|---|---|---|---|
| 7.0 | [T13-01](handoffs/T13-01.md) | T05, T08, T11 | Freeze development records and test vectors | `src/devharness/bio/qualification/contracts/` |
| 7.1 | [T13-02](handoffs/T13-02.md) | 01 | Plan precision and compute bounds | `src/devharness/bio/qualification/precision/` |
| 7.1 | [T13-03](handoffs/T13-03.md) | 01 | Model assessor trust and attempt custody | `src/devharness/custody/v3/qualification/` |
| 7.1 | [T13-04](handoffs/T13-04.md) | 01 | Verify estimator scope and realized inputs | `src/devharness/bio/qualification/scope/` |
| 7.1 | [T13-05](handoffs/T13-05.md) | 01 | Build independent fixture generators and oracles | `evals/qualification/reference/` |
| 7.2 | [T13-06](handoffs/T13-06.md) | 01, 03, 04, 05 | Capture real fixture executions and recover shards | `evals/qualification/driver/` |
| 7.2 | [T13-07](handoffs/T13-07.md) | 01, 05 | Reconstruct and grade studies independently | `evals/qualification/audit/` |
| 7.2 | [T13-08](handoffs/T13-08.md) | 01, 02, 03, 04 | Verify evidence and issue a scientific hold | `src/devharness/bio/qualification/verdict/` |
| 7.3 | [T13-09](handoffs/T13-09.md) | 01, 02, 03, 04, 05, 06, 07, 08 | Reconcile the full fixture path and T14 boundary | `evals/qualification/integration/` |

### Integration barriers

| Stage | Parallelism | Evidence required before advancing |
|---|---|---|
| 7.0 | 01 alone | Freeze all development formats, role schemas, typed ports, identity preimages and independent positive/adverse vector corpus. Reconcile T00 compatibility and package discovery. No dependent development until the interface review closes. |
| 7.1 | 02, 03, 04, 05 together | Reproduce probability boundaries, recovery state model, current-scope refusals and independent finite truth. Compare all four against the same versioned records. No shared imports from active branches. |
| 7.2 | 06, 07, 08 together | Bound actual T11 output capture, independent scoring and production-side refusal. Exercise each against 01 vectors, including malformed and missing evidence, before joining actual outputs. No sibling imports or uncommitted inputs. |
| 7.3 | 09 alone | Integrate the accepted layers, inject faults and missing gates, reverify unmodified upstream controls, reconcile Q01–Q36 and the R2.1 cases, deliver explicit T14 hold evidence. |

Merge order, **if later authorized**, is numerical within each stage. Reverify each exact head and combined preview against current main. Preserve Git history, verify post-merge tree and CI, then pin the next stage's common SHA. Independent task success never substitutes for this barrier. A discovered interface change goes back to its owner in a separate reviewed correction. Revalidate every dependent candidate. Preserve failures, superseded results and spending.

### Conflict and dependency controls

- 01 alone also owns `src/devharness/bio/qualification/__init__.py`, `evals/qualification/__init__.py` and `tests/v3/t13/__init__.py`. Keep them import-free. Independent reference and audit read public schemas and fixtures as data. They implement their own logic. No runtime import of those references. Release wheels exclude evaluation and test code.
- 03 depends on the **specification** from 01, never production bio code. It defines lower-layer types and ports over signed bytes, public custody primitives and supplied host facts. It has no upward import. No code changes under existing T03 authority. 04 uses verified data records, never a runtime source object.
- 06 may call accepted public entry points on the sole serialized candidate store and consume serialized public case inputs from 05 through a restricted boundary. Pass only the allowed portion to candidate processes. 07 may compare to the independently produced 05 trace only after its own reconstruction from primitive schedules. It never imports 06, 08 or a production answer. 08 consumes a typed evidence snapshot with an independent reference origin and separately recomputed checks. It has no evaluator dependency. 09 compares exchanged **bytes** across all paths and owns the only cross-child integration harness.
- Every sibling stays inside its allowlist. No edits to parent markers, shared tracker, production exports, workflows, T00 schemas, registries, environment locks, T05 references, T06–T12 implementations or V2 evidence. Report integration needs to the architecture owner. Use a separate approval for any shared change. Do not touch clinical prohibitions, eligibility ceilings, proof requirements or T18.
- Keep separate author, evaluator and reviewer roles. The author of an evaluated method must not control the oracle or approve its own qualification. Software reviewers are independent of implementation but do not constitute a scientific assessor roster.

## Deferred prerequisites for any positive qualification

These are **blocked future decisions**, outside the nine development assignments. They have no execution permission, allocated branches or automatic activation. A future positive route needs a new independently reviewed specification and explicit approval for each change in scientific authority.

| ID and owner | Depends on | Required correction and gate |
|---|---|---|
| P1 • T00 contract owner | Accepted engineering feedback | Negotiate a successor wire for scalable membership and relatedness, qualification intent, witnessed account, blinded inventory, execution and evidence, temporal roster binding, signatures and migration. Verify old-reader rejection, unchanged old bytes, graph closure, revoked keys and independent vectors. |
| P2 • custody and host authority | P1 | Implement independently administered domain history and retained floor, external custody of openings, complete independent roster and disclosure controls. Prove rollback, alias, race, outage and side-channel behavior. I02 remains open until separately verified. |
| P3 • execution owners | P1, P2 for live linkage | Establish a measured candidate environment, complete source/native closure, actual source-class support and a separately verified non-confirmatory qualification runner. Preserve the original exploratory and protected restrictions. Prove durable publication, costs, recovery and isolation or qualify an independently operated equivalent. |
| P4 • independent science owners | P1, can design alongside P2 and P3 | Defend each true-null and assignment assumption, realistic generators, justified alternatives, exact independent numerical references, claims and jointly adequate precision. Independently preapprove the protocol, blind partition, resources, intervention rules and budget before generation. |
| P5 • independent qualification authority | P2–P4 plus explicit study permission | Conduct fresh locked evaluation under the approved policy. Reconcile independently retained raw evidence and adverse outcomes. Collect the entire authorized assessor set over one exact scope. Fail closed on any unresolved requirement. |

No dependency on a future T14 approval is necessary to test a T13 hold. T14 consumes that hold under [its current contract](../handoffs/T14.md). T19a evaluates the complete policy and T19b adjudicates nine independent release fields. External validation and clinical status cannot be inferred from a positive estimator result. No clinical tier exists.

## Research outside the critical path

Established components include exact finite enumeration, Holm adjustment, simultaneous one-sided binomial bounds, deterministic streams, content identity and fenced recovery. Scope-specific design and independent deployment still require evidence. Unrestricted agent selection, general partial-null validity for arbitrary preprocessing, biological representativeness of synthetic data and safe qualification transfer across changed implementations are research questions. Do not promise them as outputs of these nine PRs.
