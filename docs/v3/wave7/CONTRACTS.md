# Evidence contracts and authority boundaries

**Development amendment.** Apply the [successor invariants and compatibility rules](corrective/SUCCESSOR.md) before interpreting the original proposed fields below. Retain the old version and T00 bytes. Freeze a distinct canonical table and reject mixtures. A packet can be validly encoded while containing false scientific claims. Do not derive authority, current applicability or independent assessment from the submitted packet alone.

[Index](README.md) · [Execution](EXECUTION.md) · [R2.1 contracts](../CONTRACTS.md#qualification-release-and-migration-records) · [T00 wire](../decisions/wire.md)

## Two separate identities

1. The existing [T00 catalog](../../../contracts/v3/catalog.json) and its schemas, signed projections and vectors remain revision 1. Verify those bytes with the existing public codec and original domain. No new enum values, command verbs, typed reference targets, guard effects or projection changes in Wave 7.
2. Use **internal development artifacts** for the following records. They exercise the data relationships without conferring T00 authority. They may be stored as raw objects under a pinned `FormatSchema` and `ObjectReference` where authorized. A valid content hash alone never verifies the contents. Do not emit a live qualification, enrollment, access grant, scientific publication or new witness type. A developer fixture cannot be upgraded in place.

### Byte and type contract

T13-01 supplies closed, machine-readable schemas, reference-target table, annotated examples, mutation vectors and import-free package markers **after approval**. Require strict [T00 canonical JSON](../decisions/encoding.md#byte-identity), all fields present, no extras or duplicate keys, no coercion or nonfinite numbers. Each internal envelope has exactly `{format:"qualification.development/1", kind:S, domain:I, workspace:I, clinical_release_allowed:false, payload:Record}`. Use the record name below as kind. Hash `UTF8("devharness.qualification.development/1/" + kind) || 0x00 || JCS(envelope)` with SHA-256. Verify original bytes on every boundary. Changing a field or interpretation needs a new development version. No T00 URN or signature domain reuse.

`I` is a canonical lowercase UUIDv4, `S` nonempty UTF-8 text, `D` lowercase 64-hex SHA-256, `U` a nonnegative safe integer, `P` a positive safe integer, `B` boolean, `R` a reduced nonnegative rational pair `[U,P]`, `F` finite binary64. `?` permits explicit null. `[T]` is an ordered list, `+[T]` nonempty. Identity sets use unique ascending canonical bytes. `@T` means a digest resolving to a named internal envelope or original T00 record T in its own verified context. Reject unresolved, ambiguous, cross-context, cyclic, duplicate or rebound evidence. `File` is an inline descriptor over exact raw bytes, never a URL, path or authority. Specify byte order, encoding, bounds and media rules per schema. Uppercase enum literals below are closed. Scientific amounts and probabilities must lie in range. Larger exact numerics require a separately pinned binary schema, never a rounded substitute.

## Acyclic development records

The following field inventories are normative. Nested value types (File, Challenge, Gate, Range, Item, Opportunity, Check, Limit and Usage) are inline. Other named records use envelopes. T00 targets retain their original names.

```text
File(schema:D, media:S, bytes:U, content:D)
Challenge(id:I, definition:File, family:File, program:I, program_ppb:P,
          slot:I, allocation_ppb:P, truth_rule:File, alternative:File?,
          sentinel_rule:File?, failure_rule:File, selection_rule:File)
Gate(id:I, challenge:I, metric:BoundMetric, slot:I?, alternative:File?,
     side:BoundSide, target:R, planning_rate:R)
Scope(lineage:I, support_matrix:File, method:@MethodIdentity, environment:@Environment,
      implementation:@Implementation, closure:File, predicate:@EligibilityPredicate,
      assumptions:@Assumptions, claims:@ClaimClasses, diagnostics:@DiagnosticPolicy,
      generator:File, oracle:File, tolerance:@Tolerance, stream_policy:File,
      review_policy:File, resources:File)
Plan(scope:@Scope, phase:DEVELOPMENT|CALIBRATION, attempt:P,
     previous:@Closure?, cells:+[Challenge], gates:+[Gate], k:P, n:P,
     attempt_budget:R, assurance_target:R, max_attempts:P, protocol_rules:File)
EnrollmentReservation(id:I, plan:@Plan, account:I, attempt:P, previous:@Closure?,
                      predecessor:D, amount:R, approval:File)
Opportunity(cell:I, index:U, id:I, units:File, blind_input:File,
            realization_commitment:D, truth_commitment:D)
Range(cell:I, start:U, count:P, data:File)
CaseInventory(reservation:@EnrollmentReservation, plan:@Plan, partition:I, length:P, page_index:File,
          membership:File, relatedness:File, prior_use:File, root:D)
Intent(id:I, reservation:@EnrollmentReservation, plan:@Plan, inventory:@CaseInventory, account:I, attempt:P,
       predecessor:D, policy:File, officers:File, ceiling:File)
Debit(intent:@Intent, receipt:File, prefix:D, ordinal:P, amount:R)
Usage(cpu_s:U?, wall_s:U?, peak_bytes:U?, read_bytes:U?, written_bytes:U?,
      reserved:File, termination:File?)
Start(id:I, debit:@Debit, cell:I, index:U, opportunity:I, epoch:P,
      generation:P, ordinal:P, lease:File, worker:I, request:File,
      inputs:File, implementation:@Implementation, environment:@Environment)
Execution(start:@Start, outcome:COMPLETED|FAILED|ABSTAINED|INTERRUPTED|CANCELLED,
          method_attempt:D?, admission:File?, proof:File?, realization:File?,
          consumed:File?, archive:File?, capture:File?, refusal:File?, usage:Usage, prior:File?)
Item(opportunity:I, execution:@Execution, history:File, evidence:File)
Shard(debit:@Debit, cell:I, start:U, count:P, items:File, observation_root:D,
      history_root:D, resource_log:File)
ObservationSeal(debit:@Debit, inventory:@CaseInventory, shard_index:File,
     observations_root:D, history_root:D, accounting:File)
Check(opportunity:I, execution:@Execution, truth:File, reconstruction:File,
      comparison:File, program_false:B, slot_false:B, detected:B?, covered:B?,
      numerical_failure:B, no_call:B, omissions:U, exclusions:U,
      false_count:U, rejection_count:U, effect_error:F?)
Judgment(seal:@ObservationSeal, oracle:File, checks:File, adjudication_root:D, totals:File, failures:File,
         reach:File, independence:File, discrepancies:File)
Limit(gate:I, numerator:U, denominator:P, cutoff:U?, bound:F,
      pass:B, exact_check:File)
Assessment(plan:@Plan, judgment:@Judgment, limits:+[Limit], planning:File,
           diagnostic_evidence:File, roster:File, decision:CONFORMANT|FAIL|HOLD)
Closure(reservation:@EnrollmentReservation, intent:@Intent?, debit:@Debit?, assessment:@Assessment?,
        disposition:CONFORMANT|FAIL|HOLD|UNSUPPORTED|QUARANTINED,
        log:File, charges:File, interventions:File, partial_inventory:File?, previous:@Closure?)
Hold(scope:@Scope, closure:@Closure?, reasons:+[S], evidence:+[File],
     estimator_qualification:NOT_EVALUATED, authority:NONE, enabled:false)
```

- Before freeze independently resolve `Scope.support_matrix` from approved policy. Derive the exact cells, alternatives and gate IDs required by [the coverage rule](STATISTICS.md#mandatory-cells). Require set and order equality for proposals as well as revisions. A self-consistent shorter plan fails.
- `BoundMetric` and `BoundSide` use T00 values. Gates reference existing cells and applicable alternatives only. Slot ID is present only for `slot`. Power and coverage bind a non-null alternative and a lower side. Other sides are upper and alternatives null. Store planning probabilities on the metric's original scale. Derive bad-event rates as in [statistics](STATISTICS.md). Reject duplicate semantic gates even when UUIDs differ. Recompute the whole bound inventory, target, budget and assurance. `n` counts planned studies per cell. Small development cases must stay visibly below release status.
- Freeze scope including alias lineage, complete runtime closure, candidate selection, generator and independent oracle algorithms, claim restrictions, all measurement classes, design rules and discovery inputs before drawing. Freeze attempt and predecessor before enrollment. `previous` is null only at genesis. The reservation binds the unique account predecessor before case generation. Require identical plan, predecessor closure, account, amount and ordinal across records that carry them. Each intent also binds the current retained prefix, which must be a verified successor of the reservation. A closure without intent is allowed only on verified pre-intent abort, with the partial inventory or explicit zero-generation evidence, incident, terminal forfeiture and retained floor. It cannot carry a debit or assessment. Uncertain acceptance stays pending. No replacement under the same ordinal. `Intent` commits to the completed blinded inventory, never a future debit, result or signature. Recovery uses the same immutable IDs. A new assessment links the last closed attempt and the independently verified account prefix.
- `CaseInventory.length = n × len(cells)` with overflow checks. Require one exact, ordered entry per `(cell,index)` in protocol order, zero-based and gap-free, and a distinct preallocated ID. Unique units, aliases, latent roots and stream allocations across independent opportunities require evidence beyond identifiers. Bind complete memberships and relatedness including cross-page links. Files must describe study-level units separately from opportunities.
- T13-01 must freeze the schema and semantics of **every** File role and its maximum bytes before downstream work. A file cannot stand for an unchecked truth flag. Definitions include support ranges, law, coding, legal preprocessing, time, exposure, estimand and exact comparison. Execution files include raw artifacts, original receipt and proof, ordered actual inputs, candidate archive, typed rows, side effects and original T11 journal cut. Truth files bind the hidden potential schedule, assignment, endpoint truth and sentinel. Comparison files include component, diagnostic, threshold and full-family agreement. Registry, authority, incident and resource files retain the scoped actor, original disposition and chronology. Validate referents recursively with bounded traversal. Missing mandatory schemas stop the affected child.
- `COMPLETED` requires all method, admission, proof, realization, consumption, archive and capture references and no refusal. `FAILED` or `ABSTAINED` requires independently replayable causes, complete expected feature dispositions and evidence of the reached stage. Preserve originals even when no archive exists. An interruption or cancellation cannot be a successful study. An unknown usage field keeps its reservation. `prior` retains any earlier attempts for this opportunity. Later adjudication can use only an independently reconciled winner. A start without resolution prevents a passing seal.
- Require `false_count ≤ rejection_count ≤ m` and a consistent slot and program indicator. In this single-slot profile they agree. `detected` is null only outside powered cells. `covered` is null only when coverage is inapplicable. Missing required detection or authorized coverage scores false. Missing effect means no estimate and an explicit reason. `cutoff` uses the largest allowed count of bad events and is null when no count passes. Hard failures override numerical success. A hold may be issued before a plan or assessment is complete. If even the minimum scope cannot be resolved, return a typed refusal with known evidence and no authority. Never fabricate a scope. `CONFORMANT` is an internal software comparison only. No record has a route to a positive scientific grant.

### Captured public fixture boundary

`Execution.capture` has one closed role, `expression.fixture.capture/1`. This raw fixture is distinct from admitting a T00 reference graph. Preserve the original fixture plan, registration, snapshot, synthetic consumption, openings, archive, receipt, all associated bytes and digests. Decode and verify each present envelope in its original context. Inventory every detached edge by exact record, field path, expected digest and role. T13-01 freezes the complete concrete allowlist for each supported fixture revision from the reviewed baseline. The only permitted categories of detached leaves in the raw capture are:

- Placeholder `FrozenPlan.qualification_scope` (the repeated `d` hex in `tests/v3/t07/test_blind.py:213–231`), workflow, selection, authorization/disclosure policy and dependency fixture references.
- Fixture-only enrollment partition manifest, requirement attribution, identity, overlap, blind, assignment, randomization and validity premise references from `tests/v3/t07/fixtures.py:62–93` and `tests/v3/t07/test_blind.py:118–197`, including their exact echoed occurrences in the fixture graph.
- The pre-consumed fixture spend token (repeated `c` hex in `tests/v3/t11/test_fisher.py:94–103`). No actual debit, grant or open event can be inferred from it.

The category list is an upper bound, never a wildcard. Pin the expected bytes or derivation for each exact occurrence before accepting a capture. Every opaque edge is permanently tagged unavailable for T00 authority. Any unlisted unresolved edge, missing expected raw record, substitute context or changed stub fails. An unsupported capture profile stays held. Never hide a missing input behind this exception.

Require **separate fully resolved** development evidence for the actual method, environment, implementation, scope, T06 proof and receipt, eligibility facts, independent unit and assignment schedule, actual observation bytes, law, family, realized design, diagnostic outputs and candidate journal entry. Check field-by-field correspondence with the capture. No stub can satisfy any of those obligations. Never submit a captured plan to T00 graph admission or import its dummy grant. Validate promotion refusal on the same bytes. T00 catalog validation and the complete development graph outside the capture retain ordinary strict reference closure.

### Scalable index and roots

Use ordered immutable page files. A page consists of a uint64 little-endian row count followed by that many length-prefixed canonical records, each length uint64 little-endian. Validate lengths before allocation, exact counts, offsets and end-of-file. Each index is itself a paged list of Range rows describing contiguous ranges of the child table. If necessary use bounded index levels, decreasing depth and an explicit schema for the child type. Freeze depth, fanout, byte and row limits. Reject cycles, page substitution, overlap, trailing data, missing tails and descriptor mismatches. A paged index cannot justify skipping full reconciliation.

The raw File content digest covers exact bytes. For semantic roots stream the canonical length-prefixed rows in fixed cell and index order independent of page cuts. Prefix the stream with `UTF8("devharness.qualification.rows/1/" + role) || 0x00 || uint64_le(total_rows)`. Freeze a canonical projection per role. CaseInventory rows include the frozen plan digest and the entire Opportunity. Observation rows bind the plan, cell, index, measurement content and axes, realized method-relevant inputs, ordered estimates, terminal diagnostic outcomes and actual reported probabilities only. T13-06 seals the ordered rows in `ObservationSeal.observations_root` without truth, oracle comparisons or claim decisions. T13-07 verifies this root before truth access. Its separate `Judgment.adjudication_root` commits to the observation root, independently verified openings and each canonical Check including the reconstructed decision. A changed opening must fail verification or change the judgment. It cannot change the earlier observation seal. Strip only incident-specific values identified in the approved projection, such as worker, wall clock, lease, attempt and random execution IDs. Resolve equivalent IDs to their frozen logical keys. History rows retain the full original records and all execution identities. Recompute every shard and full root. Never infer history equality from a matching observation root.

## Ports and responsibility

Proposed public typed functions below operate on immutable verified inputs. The development harness may call production public functions through the driver. The independent generator and verifier may read only frozen specifications, approved primitive libraries and actual evidence bytes. They cannot import the candidate, driver, production calculators, production schema parser or tests. Separately implement input parsing and statistical checks. Never pass a `verified=True` shortcut across boundaries.

| Owner | Proposed surface | Contract |
|---|---|---|
| 01 | `decode_artifact(bytes, context, schema) → Record`, `validate_plan(plan, snapshot) → FrozenScope` | Strict version, references, scope and typed refusal. No runtime imports. |
| 02 | `plan_precision(plan, cap) → PlanDecision`, `calculate_bounds(plan, counts) → Limits` | Common feasible N, miss probabilities, ordered limits, adjacent cutoffs, diagnostics and reason. |
| 03 | `check_roster(policy, subjects, signatures, instant) → RosterDecision`, `advance(prefix, event) → HistoryDecision` | Explicitly non-authorizing fixture checks. Compare proposed transition to current prefix and return an immutable next state or fence. |
| 04 | `evaluate_scope(scope, realization, evidence) → ScopeDecision` | Rebuild measured and declared support. Return matched facts, missing dependencies and reasons. |
| 05 | `generate_case(cell, stream) → CasePair`, `reconstruct(case, observation) → OracleTrace` | Separate candidate-visible input and assessor-only truth. Reconstruct legal assignments and complete decision. |
| 06 | `run_shard(plan, inventory, range, journal) → ShardOrIncident`, `recover(prefix, journal) → RecoveryDecision` | Actual disposable T11 fixture capture, isolated scheduling and durable history. |
| 07 | `grade(inventory, seal, openings, oracle) → JudgmentOrHold` | Independent primitive-schedule, truth and observation reconstruction, streaming join and separate bound verification. |
| 08 | `verify_assessment(plan, seal, judgment, snapshot) → AssessmentOrHold`, `verify_qualification(catalog, realization, registry) → Hold` | Verify independently derived facts and projections. Recompute applicable checks. No authority even for valid development input. |
| 09 | `exercise(packet) → EvidenceReport` | Non-production integration controls and T14 hold consumption tests. |

## Signature and migration rules

For bounded signature examples, follow [T00 encoding](../decisions/encoding.md#digest-order). Project `MethodIdentity` without the qualification list. Bind the identical environment and all 14 unsigned qualification fields. Each `UnsignedAssessment` binds the typed unsigned qualification digest, accountable actor, public key and exact assessor role. Verify the original [Ed25519](https://www.rfc-editor.org/rfc/rfc8032.html) preimage and registry. Sort signed assessment digests canonically, hash `QualificationManifest`, then sort qualification digests for `MethodManifest`. Reconstruct both projections and all reverse references. Reject a valid signature over another domain or partial evidence.

Enroll the complete required assessor set independently of submissions. Require at least two distinct accountable subjects, one active key per subject, unique raw key material across aliases, independently verified eligibility and separation from each other, the investigator, candidate developer, worker and signing authorities for the evaluated work. Bind roster version and purpose before assessment and to retained evidence. Preserve proof of admission time at an authenticated prefix because an assessor signature carries no timestamp. Recheck rotation, revocation and expiry at each new use. Preserve historical verification. Leave T03 `Trust` and its approval-pair cardinality untouched.

`tests/v3/contracts/make_vectors.py:80–116` uses placeholders. Thirteen unsigned qualification references other than method identity have no matching vector records on this base. Golden projection success is a positive byte check and a negative complete-evidence check. Do not treat `Evaluation.disposition` as a gate enum. A real synthetic evaluation would have a null benchmark. An unavailable estimator gate is `GateEvidence.status=NOT_EVALUATED` with a reason. T19b owns all nine release fields.

### Production migration

Existing `SimulationProtocol.locked_cases → Partition.units → Membership.rows` and inline relatedness must retain their full meaning. Even 10,000 illustrative rows at 153 bytes each exceed the 1 MiB record cap. Graph limits are 4,096 records and 16 MiB. Domain delta limit is 384 KiB. A large raw file referenced from `Evaluation.details` can document results but cannot replace enrollment.

Before live use require a separately reviewed T00 successor for bounded membership and relatedness roots, qualification-purpose intent, account, chronology, receipts, transitions, access consumption, binding of signed evidence to registry/time and applicable manifest. Specify exact schema identities, negotiation, old-reader rejection, byte/signature vectors, graph limits, impact and rollback. Bind cross-page identity and alias checks. Preserve v1 readers and evidence verbatim, require fresh authority and signatures, never backfill favorable trials or reset budgets. Do not grant authority from V2 badges, v1 fixtures or development artifacts. Reconcile affected dependencies under [migration rules](../MIGRATION.md). No production wire change is part of this assignment.
