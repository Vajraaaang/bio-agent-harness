---
name: method-benchmarking-and-critic
description: Compare candidate methods on frozen criteria, govern exploratory code and review L1 execution evidence without promoting scientific claims.
---

# Comparative evaluation and independent review

Freeze comparison criteria (`estimand`, candidate methods, calibration bounds, primary metrics, and failure/abstention rules) before viewing results (`purpose="benchmark"` or `"exploratory"` in `plan_freeze`). Keep held-out/external validation cohorts distinct in both `table_id` and `sha256`.

Use `kernel_catalog` to inspect schemas. All current V2 work is limited to L1 execution and custody. Preserve historical L2/L3 tiers and numerical evidence separately. Neither a prior plan nor a cached result can reinstate scientific authority. For Tier 2 exploratory Python code inside the pinned `python-science` OCI container (`--network none`, custom seccomp profile, kernel `/outputs` quotas), bind inline source via `exploratory_run(input_artifact_ids=[...], parent_run_id=..., step_name=...)`; arbitrary host `script_path` execution is disallowed. Harvested CSV/Parquet/H5AD artifacts and validated `*.plotly.json` figures register automatically with full parent lineage and can be fed into downstream steps or `plot_render(..., run_id=...)`.

When a benchmark comparison, design audit, or critic falsification probe vetoes an analytical path, call `branch_manage(action="backtrack", branch_id=..., parent_branch_id=..., from_run_id=..., reason=..., retire_source=True, invalidate_aim_ids=[...])` to fork a fresh active branch from an earlier verified DAG checkpoint, retire the dead-end branch monotonically, and stale affected critic reviews without deleting custody history.

For exploration use `purpose="exploratory"` without the `E5` approval process. The confirmatory workflow governs L1 execution only.

1. Propose the aim, advance to `E1` and obtain explicit operator acknowledgement. Freeze exact parameters and inputs in a new `plan_freeze` with `purpose="confirmatory"` and `operator_acknowledged_l1=true`. No default acknowledgement is permitted.
2. Obtain dual distinct-signer Ed25519 approvals signed against the frozen `plan_sha256` and current `session_revision` (keypairs provisioned via `devharness approve keygen --out`, registered via `devharness approve trust-add`, and signed via `devharness approve sign`).
3. Submit dual approvals with `aim_transition(session_id=..., aim_id=..., target_state="E5", plan_id=..., approvals=[...])`.
4. Execute `kernel_run` with the same plan ID, session, aim, branch, kernel and inputs, `purpose="confirmatory"` and `operator_acknowledged_l1=true`. Advance to `E3` with the resulting run ID. Inspect `run_receipt` and bounded `query_table` rows.
5. Request execution review with `critic_review(session_id=..., aim_id=..., run_id=..., claim_type=..., requested_tier="L1")`, attaching applicable falsification probes (`lodo_table_id` for `FP-LODO`, `empty_droplet_counts` for `FP-AMBIENT`, `library_depths`+`group_labels` for `FP-DEPTH`, `donor_proportions` for `FP-COMP`, `null_table_id` for `FP-NULL`).
6. Require a valid review tied to that exact plan and run before sealing with `aim_transition(session_id=..., aim_id=..., target_state="E6", plan_id=..., run_id=..., review_id=..., requested_tier="L1")`. Preserve failed gates and abstain where required. Explicitly refuse higher tiers. An entirely unavailable family supports no affirmative finding.

Always preserve receipts, vetoes, missing probes, and `clinical_release_allowed = false`; `L4` is structurally unrepresentable.
