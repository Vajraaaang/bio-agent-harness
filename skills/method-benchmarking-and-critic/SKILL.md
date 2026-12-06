---
name: method-benchmarking-and-critic
description: Compare candidate methods on frozen criteria, govern exploratory code and route confirmatory claims through independent review.
---

# Comparative evaluation and independent review

Freeze comparison criteria (`estimand`, candidate methods, calibration bounds, primary metrics, and failure/abstention rules) before viewing results (`purpose="benchmark"` or `"exploratory"` in `plan_freeze`). Keep held-out/external validation cohorts distinct in both `table_id` and `sha256`.

Use `kernel_catalog` to inspect kernel calibration status (`calibrated_L2` vs `uncalibrated_L1`) and schemas. For Tier 2 exploratory Python code inside the pinned `python-science` OCI container (`--network none`, custom seccomp profile, kernel `/outputs` quotas), bind inline source via `exploratory_run`; arbitrary host `script_path` execution is disallowed.

Route confirmatory progression strictly through outcome-blind governance:
1. Freeze exact parameters and inputs with `plan_freeze` (`aim_propose` -> `aim_transition` `E0` -> `E1` -> `E2`).
2. Obtain dual distinct-signer Ed25519 approvals signed against the frozen `plan_sha256` and current `session_revision` (keypairs provisioned via `devharness approve keygen --out`, registered via `devharness approve trust-add`, and signed via `devharness approve sign`).
3. Submit dual approvals with `aim_transition(target_state="E5", plan_id=..., approvals=[...])`. For `uncalibrated_L1` kernels, explicit `operator_acknowledged_l1=True` is mandatory on the frozen plan.
4. Execute `kernel_run(plan_id=...)` and inspect `run_receipt` + bounded `query_table` rows.
5. Request independent evaluation with `critic_review(session_id=..., aim_id=..., run_id=..., claim_type=..., requested_tier=...)`, attaching applicable falsification probes (`lodo_table_id` for `FP-LODO`, `empty_droplet_counts` for `FP-AMBIENT`, `library_depths`+`group_labels` for `FP-DEPTH`, `donor_proportions` for `FP-COMP`, `null_table_id` for `FP-NULL`) and `external_table_id` (intersected gene-universe corroboration required for `L3`).
6. Seal valid aims to `E6` with `aim_transition(target_state="E6", plan_id=..., run_id=..., review_id=..., requested_tier=...)`. Any failed gate or conflicting design moves cleanly into `E_ABSTAIN`.

Always preserve receipts, vetoes, missing probes, and `clinical_release_allowed = false`; `L4` is structurally unrepresentable.
