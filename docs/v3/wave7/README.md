# Wave 7 • T13 estimator qualification

**Corrective decision.** Prior T13-01 acceptance was withdrawn. The [development successor requirements](corrective/SUCCESSOR.md), [35-item register](corrective/REGISTER.md), [reproductions](corrective/REPRODUCTIONS.md), [independent controls](corrective/controls/README.md), [verification procedure](corrective/VERIFICATION.md) and [migration rules](corrective/MIGRATION.md) govern the corrective phase. Stage 7.1 remains unauthorized.

[Project index](../README.md) · [R2.1](../SPECIFICATION.md) · [T13 assignment](../handoffs/T13.md) · [Task register](PLAN.md) · [Tracker](../TRACKER.md)

**For review. No implementation or study is authorized by this document.** This is the proposed R2.1 addendum for T13. The first deliverable is a verified, development-only assessment path that can tell T14 exactly why a route is held. Its strongest scientific output is a documented hold. Clinical release is permanently prohibited. I04 and I05 stay open. T18 stays mock-only.

## Reading order

| Document | Decision or deliverable |
|---|---|
| [Evidence and decisions](DECISIONS.md) | Wave 6 chain, reviews A–D, adjudication B01–B06 and code evidence |
| [Scope and independent truth](SCIENCE.md) | Estimands, eligibility, assignment oracle, generator challenges, claims |
| [Precision and outcomes](STATISTICS.md) | Statistical family, dual budgets, assurance, exact cutoffs, failure rules |
| [Evidence contracts](CONTRACTS.md) | Internal records, external evidence, ports, signing, retained bytes and migration |
| [Execution and custody](EXECUTION.md) | Fixture-only lifecycle, deterministic recovery, independent authority and cost |
| [Adversarial gates](ACCEPTANCE.md) | R2.1 mappings, new tests, decision and evidence requirements |
| [Implementation plan](PLAN.md) | Nine independently assignable changes, file boundaries, dependencies, future blockers |
| [Common handoff](HANDOFF.md) | Immutable base selection, worktree procedure, verification, review and return packet |

Use the existing [specification](../SPECIFICATION.md), [contract decisions](../decisions/wire.md), [invariants](../SPECIFICATION.md), [review conditions](../REVIEW.md) and [workflow](../WORKFLOW.md) together with this package. The T00 revision 1 wire, scientific custody, evidence ceilings and protected state guards remain binding. Conflicts stop the affected path for owner adjudication. The hold remains in force even if every engineering example passes.

## Outcome of a successful Wave 7

1. Starting with a development specification and independently defined public software fixtures, rebuild the roster, measured inputs, exact design, actual T11 outputs and expected results. Retain adverse results and reproduce the conclusion after interruption.
2. Detect every substitution, omission and unsupported regime in the [case register](ACCEPTANCE.md). Demonstrate deterministic positive and negative controls. Independently calculate the precision required for a future study. Do not generate a locked trial.
3. Provide T14 with a typed reason and verified evidence for a disabled route. The actual estimator, adaptive and external gates stay `NOT_EVALUATED`. A witnessed attempt, a real scientific assessor, a deployable isolated host and a compatible scientific route cannot be manufactured by software tests.
4. Preserve `custody ← bio ← runtime ← interfaces`. Only lower or same-layer acyclic dependencies are allowed. Independent references live outside production and the wheel. No scientific release from Studio, API, MCP, CLI, a model, a passing software scorecard or this documentation.

**Baseline** is [60df9503683e68a0b1f9c30112a03ee987b93594](https://github.com/Vajraaaang/bio-agent-harness/commit/60df9503683e68a0b1f9c30112a03ee987b93594). This is the verified upstream architecture reference. An implementation branch will also need the approved documentation and accepted predecessor changes on its exact assigned commit. See [dispatch](HANDOFF.md).
