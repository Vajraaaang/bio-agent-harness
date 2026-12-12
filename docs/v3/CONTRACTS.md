# R2.1 contracts and scientific compilation

[Specification](SPECIFICATION.md) · Sections 5–8 and the record definitions referenced by sections 9–26

## 5. Entity boundaries

One **privacy domain** shares an authoritative identity, exposure and decision registry across related studies and workspaces. A **study** persists across **sessions**. A session is a temporary human or agent interaction. A **decision program** binds related scientific decisions to a precommitted error policy. An **aim** versions the biological question. A **branch** represents a computational alternative. Its **checkpoint** retains a dependency-closed cut of eligible history. A workflow **template** commits operations and derivations. An **invocation** resolves concrete inputs. A **realization** records what was analyzed. A **task** is schedulable, an **attempt** executes it, and a **publication** atomically commits results. A **review** evaluates a claim. A **seal** preserves the reviewed conclusion. An **exposure** records potential disclosure, including during failures.

### Encoding and notation

The blocks below are normative data contracts, expressed in compact notation. T00 freezes their machine-readable schemas, validation examples, versioning rules and unresolved type registries. They describe planned APIs. V2 retains its original codec and byte identities.

| Symbol | Meaning |
|---|---|
| I | Opaque UUIDv4 |
| D | Lowercase 64-character hexadecimal SHA-256 |
| S | Nonempty string |
| U | Nonnegative safe integer |
| F | Finite binary64 |
| T | UTC timestamp |
| B | Boolean |
| @Type | Digest reference to a validated immutable record of that type |
| Type? | Required field permitting explicit null |
| [Type] | Ordered collection |
| a or b, or a named enum | Closed choice |

Fields are required. Reject duplicate or unknown fields, invalid referents, cycles in derivations, nonfinite JSON numbers and unsafe integer representations. Sort unordered sets deterministically and reject duplicate identities. Preserve semantically meaningful axis and vector order. Version migrations are explicit. Exact integer counts live in typed binary tables. Large arrays and manifests use digest references with a schema and deterministic serialization. No mutable path is a scientific identity.

```text
Envelope(schema_version:S, workspace_id:I, privacy_domain_id:I,
  workspace_mode:public_only|private_offline, payload:TypedPayload,
  clinical_release_allowed:false)
```

Use UTF-8 and [RFC 8785](https://www.rfc-editor.org/rfc/rfc8785.html) canonical JSON. For schema identity T and canonical unsigned payload x, `H(T,x) = SHA256(UTF8(T) || 0x00 || Canonical(x))`. Include envelope context in the committed record and fix the exact preimage in T00 vectors. Store the digest outside its preimage. Use domain-separated detached [Ed25519](https://www.rfc-editor.org/rfc/rfc8032) signatures over unsigned record digests. Raw binary objects retain byte-level SHA-256 independently. Use hiding commitments with secret opening material for protected values, especially enumerable assignments. A plain hash of a small assignment space discloses the assignment. Keep raw hashes, salt and opening evidence restricted.

### Outstanding wire decisions owned by T00

Freeze explicit values for schema identities, timestamps, binary digest layouts, closed enums, every D target and nullability constraint. Define typed records for dependencies, partitions, commits, commitments, grants, cursors, refusal codes, method-specific options, receipt bodies, projections and witness operations. Define the unsigned Approval preimage, signature encoding, key identity and protected opening procedure. Use opaque preallocated IDs for back-references such as publication identity and slot identity to prevent circular content hashes. Bind any such ID to exactly one immutable record revision on consumption. Distinguish unspecified fields in design prose from permitted nulls on the wire. Document resolutions as decision records and obtain independent review. Do not silently reinterpret a reviewed field.

## 6. Requirements, objectives and admission

```text
Requirement(id:I, source:user|operator|agent|default|fixture|literature, source_record:D,
  text:S, parameter:S?, normalized_value:D?, supersedes:I?)
Study(id:I, title:S, requirements:[@Requirement], privacy_domain_id:I,
  decision_program_id:I?, root_branch_id:I, resource_budget:@ResourceBudget, created_at:T)
Aim(id:I, revision:U, study_id:I, question:S, estimand:@Estimand,
  claim_type:ClaimType, requirements:[@Requirement], parent_aims:[D], supersedes:D?)
ObjectReference(content_sha256:D, byte_length:U, media_type:S, format_schema:D, tree_manifest:D?)
Artifact(id:I, object:@ObjectReference, source_class:SourceClass, measurement:@Measurement?,
  observation_map:D?, feature_map:D?, cohort:@Cohort?, training_lineage:@TrainingLineage?,
  parents:[@Dependency], producer_publication:I?, privacy_class:public|private)
Measurement(assay:S, layer:S, unit:S, kind:MeasurementKind, evidence:MeasurementEvidence,
  source_attestation:D?, transformation:D?, parent_measurements:[D], membership_proof:D?,
  numerical_audit:D, declared_scale:S?)
Observation(observation_id:S, sample_id:S, library_id:S, aliquot_id:S?, specimen_id:S,
  biological_unit_id:S, relatedness_block_id:S, treatment_group:S, collection_time:S?,
  batch_id:S?, tissue:S?, section_id:S?, coordinate_frame_id:S?,
  assignment_evidence:D, identity_evidence:D)
Cohort(id:I, revision:U, observations:D, independent_unit_definition:S,
  unit_membership:D, relatedness_map:D, overlap_evidence:D,
  assignment_mechanism:D?, prior_exposure_status:known|unknown|exposed, partition_manifest:D?)
TrainingLineage(transform_id:D, training_partitions:[I], application_partitions:[I],
  learned_parameters:D, training_inputs:[D], feature_selection_inputs:[D],
  annotation_sources:[D], permitted_outcome_access:D, training_closure:D,
  estimand_compatibility:D)
```

Record original prompts, changes of attribution and superseded evidence. Only matching user evidence establishes a user-prespecified parameter. Distinguish observed, declared, inferred and unknown facts.

SourceClass must distinguish public observation, private observation, prospective observation, synthetic, semi-synthetic, technical reference, independent validation and software fixture. Preserve origin even when eligibility changes. A label alone cannot establish independence. Synthetic data, fixtures and technical references cannot provide biological replication.

### Measurement policy

| MeasurementKind | Admission |
|---|---|
| `raw_integer_counts` | Requires verified raw provenance |
| `count_preserving_aggregate` | Recursively verified parents and membership |
| `expected_counts` | Separate qualified expected-count procedure |
| `length_scaled_abundance` | Separate scale-specific procedure |
| `continuous_normalized` | Documented continuous-scale modeling |
| `ambient_adjusted` | Correction-specific qualification |
| `imputed` | Exploration unless independently justified for another procedure |
| `unknown` | No count-only inference |

MeasurementEvidence is `UNKNOWN`, `NUMERICALLY_COMPATIBLE`, `DECLARED`, `SOURCE_ATTESTED`, `VERIFIED_DERIVATION` or `REJECTED`. Numerical inspection alone reaches at most NUMERICALLY_COMPATIBLE. A declaration is an assertion. Accept only attested raw roots and valid count-preserving descendants for COUNT-1. Preserve rejection and taint through aliases or copies.

1. Resolve **every** measurement parent to its raw root. Require valid source attestations.
2. Scan the complete selected measurement for nonnegative integers. Detect overflow, unsupported transformations, duplicates and mismatched axes.
3. Reproduce each subset, merge or sum from declared membership, or verify a trusted versioned derivation. Reject unexplained duplication and any unknown, normalized, transformed, rounded or imputed contributing count ancestor.
4. Record the verified proof root. Keep metadata and offsets as distinct dependency roles. Use [tximport](https://www.bioconductor.org/packages/release/bioc/html/tximport.html) as a reference for expected-count and length policies, with no automatic raw-count designation.

### Keyed joins

Join expression to metadata by unique verified observation keys. Join features by explicit identifiers and effective lengths by **both** axes. Namespace cell barcodes by sample or library. Preserve technical replicates under a common verified unit. Represent pooling, uncertainty, relatedness and repeated measurements explicitly. Reject missing, duplicate or ambiguous join keys and unexpected extra mappings. Deterministically realign reordered axes and preserve the permutation. Unverified unit mapping permits descriptive analysis or abstention only. Unit labels alone never establish independent donors or animals.

## 7. Scientific design compiler

```text
Estimand(population:D, independent_unit:S, outcome:D, outcome_scale:S,
  intervention_or_exposure:D, numerator:S, denominator:S, time_window:D?,
  effect_measure:S, target_parameter:S, null_hypothesis:D, alternative_hypothesis:D,
  direction:positive|negative|two_sided|unspecified,
  identification_assumptions:[D], generalization_scope:D)
DesignTemplate(cohort:@Cohort, observation_mapping:D, allowed_observations:D,
  aggregation_rule:D, inclusion_rule:D, assignment_commitment:D?, assignment_law:D?,
  factor_encoding:D, reference_levels:D, formula_ast:D, contrast_rule:D, offset_rule:D,
  normalization_rule:D, filtering_rule:D, nuisance_policy:D, minimum_replication:D,
  eligibility_constraints:D)
DesignRealization(template:@DesignTemplate, ordered_observations:D,
  aggregation_membership:D, full_feature_universe:D, included_features:D,
  excluded_observations:D, group_denominators:D, pairing_map:D?,
  model_matrix:D, coefficient_names:[S], contrast_vector:D, offsets:D?,
  normalization_parameters:D, rank:U, residual_df:U,
  standardized_condition_number:F, diagnostics:D)
```

Freeze the exact design when outcome-blind construction is possible. Otherwise freeze allowed inputs, deterministic algorithms and their validity conditions. Resolve protected assignments and derive the realized design inside the vault. Independently reconstruct actual ordered keys, memberships, exclusions, X, coefficient basis, contrast c, offsets and filter masks. Verify what the estimator consumed. A signed rule that excludes the least-responsive donors is still inadmissible.

**Preflight and realization must both check** sample and feature alignment, independent units, aggregation membership, repeated-measure handling, factor encoding and reference levels, finite X, full rank under initial policy, contrast estimability, positive residual degrees of freedom, method-appropriate replication, declared nuisance handling, qualification applicability, measurement compatibility, defensible filtering and normalization, and interpretation compatible with design. Recheck donor attrition, paired completeness, effect orientation, support and estimand after realization. Retain a standardized condition-number limit of 1,000 as an inherited engineering guardrail subject to method-specific qualification.

A failure preserves evidence and returns a typed refusal with possible narrower aims. A different population, covariate set, comparison, reference group or estimator requires a new version. Never silently repair a failed design inside a worker. A material deviation after test access consumes that partition and requires abstention or explicitly exploratory reporting.

## 8. Templates, invocations and signatures

```text
InputBinding(port:S, source:root_artifact|predecessor_output, artifact_digest:D?,
  predecessor_step:I?, predecessor_port:S?, required_schema:D,
  required_measurement:D?, permitted_derivation:D)
StepTemplate(id:I, operation:D, dependencies:[I], inputs:[@InputBinding], parameters:D,
  output_contracts:[D], environment:D, randomization:D, resource_profile:D,
  retry_policy:D, checkpoint_policy:D, failure_policy:D)
WorkflowTemplate(id:I, revision:U, study_id:I, branch_id:I, checkpoint:D,
  root_inputs:[D], steps:[@StepTemplate], expansion_policy:D?, budget:D)
FrozenPlan(aim:@Aim, mode:exploratory|benchmark|confirmatory, workflow:@WorkflowTemplate,
  design:@DesignTemplate, estimand:@Estimand, method:D, implementation_snapshot:D,
  environment_snapshot:D, parameter_manifest:D, testing_family:D?,
  qualification_scope:D?, required_diagnostics:D, selection_protocol:D?,
  disclosure_policy:D, approval_policy:D, dependency_versions:D,
  authorization_intent_id:I?, revision:U)
Invocation(plan:@FrozenPlan, workflow_step_id:I, resolved_input_artifacts:[D],
  resolved_input_objects:[D], resolved_parent_publications:[D], environment:D,
  parameters:D, dependency_versions:D, eligibility_proof:D)
Approval(plan:D, scoped_revision:U, dependency_versions:D, authorized_intent_id:I,
  witnessed_prefix:D, actor_id:I, role:author|independent_reviewer,
  public_key_id:D, nonce:I, expires_at:T, signature:S)
```

Require exactly one root artifact or a declared predecessor step and output port. Verify schema, measurement, dependency reachability and permitted derivation. Reject cycles and arbitrary expansion. Bind root digests, branch, checkpoint, exact algorithm, numerical configuration, reference data, seed policy, adapter, handlers, native dependencies, environment lock and image digests before signing. Runtime resolves future outputs only from their approved port and committed eligible publication. Swapping a compatible-looking table fails. The realization binds the invocation to actual measurements. An agent cannot supply its own eligible inputs after approval.

Protected execution requires distinct accountable author and independent reviewer signatures. Bind the authorized intent, scope versions and witnessed predecessor prefix. An authorized successor spend may advance the witness. Unrelated events do not expire unrelated approvals. Recheck active keys, role, nonce, scope, expiry and relevant corrections at dispatch and publication. No silent rebase. Renewal of unchanged scope never restores statistical budget.

## Runtime and interface records

```text
Event(event_id:I, domain_sequence:U, previous_event_sha256:D, command_sha256:D,
  actor_id:I, study_id:I?, entity_id:I, entity_revision:U, event_kind:S,
  payload:D, created_at:T)
Attempt(id:I, task_id:I, task_revision:U, attempt_number:U, coordinator_epoch:U,
  task_generation:U, worker_id:I, lease_token_digest:D, lease_expires_at:T,
  backend:local|oci|tes, provider_task_id:S?, started_at:T, ended_at:T?,
  outcome:S?, resource_usage:D?, failure_record:D?)
Checkpoint(id:I, study_id:I, source_branch_id:I, retained_nodes:[D],
  retained_artifacts:[D], dependency_versions:D, eligibility_evaluation:D, event_prefix:D)
Branch(id:I, study_id:I, parent_branch_id:I?, checkpoint:D, excluded_nodes:[D],
  status:active|suspended|retired, reason:D)
EligibilityDecision(eligible:B, reasons:[S], dependency_versions:D,
  applicable_evidence_ceiling:none|L1|L2|L3, required_actions:[S], evaluated_at_sequence:U)
ResourceBudget(max_cpu_seconds:U, max_memory_bytes:U, max_wall_seconds:U,
  max_storage_bytes:U, max_output_bytes:U, max_parallel_tasks:U, max_agent_turns:U,
  max_model_tokens:U, max_remote_cost_microunits:U, currency:S?)
InvestigationHandoff(study_id:I, study_revision:U, event_cursor:D, active_branch_id:I,
  objectives:[D], current_checkpoint:D, completed_aims:[D], unresolved_aims:[D],
  active_tasks:[D], pending_human_decisions:[D], significant_failures:[D],
  permitted_actions:[D], excluded_actions:[D], remaining_budgets:D, evidence_summary:D)
SubmissionResponse(accepted:B, task_id:I?, status:TaskState, terminal:B,
  retryable:B, receipt_digest:D?, next_cursor:D?, diagnostic_codes:[S])
```

## Scientific decision and review records

```text
Exposure(id:I, domain_id:I, sequence:U, partition_ids:[I], information_closure:D,
  disclosure_kind:ExposureKind, recipient:D, originating_plan:D?,
  decision_program_id:I?, spend_intent_id:I?, disclosed_payload:D?,
  status:potential|completed|partial|uncertain, created_at:T)
DecisionProgram(id:I, scientific_scope:D, identity_domain:I, preregistration:D,
  allowed_adaptations:D, stopping_policy:D, total_alpha_ppb:U, ordered_slots:[I],
  exposure_prefix:D)
TestingSlot(id:I, program_id:I, ordinal:U, allocation_ppb:U, permitted_partition:D,
  permitted_hypothesis_scope:D, state:available|reserved|spent|closed)
TestingFamily(slot_id:I, plan_digest:D, frozen_hypotheses:D, feature_universe:D,
  multiplier_dimensions:D, hypothesis_count:U, correction:holm,
  assignment_law:D?, validity_argument:D, minimum_attainable_p:D)
MethodManifest(method_id:S, method_version:S, upstream_identity:S, adapter_digest:D,
  implementation_digest:D, environment_digest:D, supported_assays:[S],
  measurement_requirements:D, design_requirements:D, input_contracts:[D],
  output_contracts:[D], statistical_assumptions:D, failure_conditions:D,
  diagnostic_requirements:D, qualification_manifests:[D])
FeatureResult(hypothesis_digest:D, feature_id:S, contrast_digest:D, estimator_digest:D,
  test_digest:D, status:estimated|filtered|failed|unavailable, reason_code:S?,
  group_denominators:D, biological_unit_count:U, effect_scale:S, effect:F?,
  standard_error:F?, lower_bound:F?, upper_bound:F?, p_value:F?, q_bh:F?,
  adjusted_p_holm:F?, convergence_status:S, diagnostics_digest:D)
Claim(id:I, aim_digest:D, estimand_digest:D, hypothesis_digest:D, evidence_scope:D,
  result_references:[D], supported_statement:D, limitations:[D],
  required_assumptions:[D], selection_disclosure:D)
Review(id:I, plan_digest:D, claim_digest:D, realization_digest:D, publication_digest:D,
  diagnostic_results:[D], exposure_proof:D, qualification_proof:D?,
  replication_evidence:[D], eligibility_revision:D, verdict:pass|veto|abstain,
  maximum_tier:none|L1|L2|L3, reasons:[S], independent_assessments:[D])
Seal(aim_digest:D, claim_digest:D, review_digest:D, evidence_root:D,
  authorization_digest:D, issued_at:T)
```

**Digest-order constraint for T00.** R2.1 describes both `FrozenPlan.testing_family` and `TestingFamily.plan_digest`. Prevent recursive hashing by committing the immutable family definition (all fields except the plan back-reference) first. Reference that definition digest from the plan. Bind the resulting plan digest in the completed family record and check exact agreement. Sign the plan and verify the binding before granting use. Freeze this interpretation or an equivalent non-circular representation in a reviewed decision and cross-runtime vector. A null family on a confirmatory plan must fail.

## Qualification, release and migration records

```text
QualificationManifest(method_digest:D, environment_digest:D, eligibility_predicate:D,
  supported_designs:D, measurement_classes:D, design_regimes:D, assumption_manifest:D,
  simulation_protocol:D, independent_oracle:D, heldout_evaluation_digest:D,
  numerical_tolerance:D, statistical_bounds:D, failure_analysis:D,
  authorized_claim_classes:D, assessor_signatures:[D])
ReleaseAssessment(software_correctness:GateStatus, custody_integrity:GateStatus,
  runtime_durability:GateStatus, privacy_isolation:GateStatus,
  migration_compatibility:GateStatus, biological_design_validity:GateStatus,
  estimator_qualification:GateStatus, adaptive_inference_qualification:GateStatus,
  external_replication_qualification:GateStatus, clinical_release_allowed:false)
MigrationReceipt(source_workspace_id:I, source_ledger_id:S, source_schema:S,
  source_policy_sha256:D, source_event_count:U, source_event_head:D, source_dag_root:D,
  source_dag_node_count:U, artifact_inventory_digest:D, importer_digest:D,
  identifier_map:D, signature_verification:D, external_anchor_status:S,
  missing_dependencies:[D], exposure_status:S, destination_root:D)
```

**Method and qualification digest order.** T00 also needs an acyclic preimage for `MethodManifest.qualification_manifests` and `QualificationManifest.method_digest`. Define an immutable method identity independent of its later qualifications. Sign the unsigned qualification over that identity and the exact environment, excluding its own assessor signatures. A versioned catalog can then reference the signed qualification digests. Verify the reverse binding and missing or substituted assessor signatures with golden and negative vectors.

Legacy source IDs can be non-UUID strings. Preserve the original exact identity in the identifier map. T00 must define a lossless mapping for the typed source identity and prevent collisions. Never rewrite a legacy digest or historical signed payload. See [migration](MIGRATION.md), [state and inference](SCIENCE.md) and [gate semantics](QUALIFICATION.md).
