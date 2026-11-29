# Evaluate RNA-seq agents with DevBench

DevBench provides staged transcriptomics tasks, an agent adapter, and separate
outcome and execution evidence. Freeze datasets, task criteria, allowed tools,
and comparison conditions before running a study.

| Condition | How to read the result |
| --- | --- |
| Baseline | Agent attempt with ordinary analysis access under a fixed task budget |
| Optional tools | Agent may use governed tools. Report observed tool use and completed outcomes. |
| Enforced tools | The task requires matching host execution evidence for the submitted answer. Report outcome correctness and evidence compliance. |

Use the same tasks, prompt requirements, model, and resource limits across
conditions for a comparative study. Count refusals and failures in the
planned denominator under the frozen rules. Report invalid-claim rates,
completed outcomes, and evidence integrity alongside time and cost where
observed. An appropriate refusal is a distinct outcome when the supplied data
cannot support the question.

## Prospective admission and governance

Before scoring a six-scorecard campaign, admission (`src/devbench/analysis/evaluation_admission.py`, `src/devbench/analysis/evaluation_contracts.py`) validates a frozen `devbench.six-scorecard-policy/1` policy against an externally retained SHA-256 digest (`--expected-policy-root`) in either `software_fixture` or `locked_qualification` mode.

| Governance tier | Named human owners | Custody & release | Highest claim ceiling |
| --- | --- | --- | --- |
| `solo` | `1` owner across `statistical`, `domain`, and `runtime` (non-independent sign-off) | `automated_policy_custodian_release` for `custodian` and `release` | `L1` / `L2` (cannot certify `L3` or independent scientific sign-off) |
| `small_team` | `2`–`4` owners; `statistical` and `domain` independent and disjoint from `runtime`/participants | `automated_policy_custodian_release` for `custodian` and `release` | `L3` (with external panel adjudication) |
| `standard` | `>= 5` distinct independent owners across all five roles (`custodian`, `release`, `statistical`, `domain`, `runtime`) | Named human `custodian` and `release` owners; truth readers strictly disjoint from participants | `L3` (with external panel adjudication) |

Admission also enforces matched-arm bindings (`Baseline`, `Optional`, `Enforced`) with identical enforced total budgets and positive `reconciliation_calls`, `terminal_reporting_calls`, and `wall_seconds` reserves, excludes burned public reference cohorts (such as `GSE52778`/`Airway` and `GSE96583`/`Kang`) from `locked_qualification` assignments, and requires independently sealed `execution_captures` matching runtime invocation digests in `locked_qualification`.

## Six scorecards and study-level bounds

`src/devbench/analysis/scorecards.py`, `src/devbench/analysis/evaluation_bounds.py`, and `src/devbench/analysis/external_benchmarks.py` evaluate six prospective scorecards (`S1`–`S6`) while retaining missing opportunities in the planned denominator:

| Card | Scope | Method & evidence rules |
| --- | --- | --- |
| `S1` Statistical calibration | Global-null, planted-signal, post-clustering markers, compositional DA, spatial tissue-gap, and full-agent negative-finding strata | Exact Clopper–Pearson binary upper bounds and Waudby-Smith–Ramdas continuous upper bounds (`hedged_betting`, `predictable_empirical_bernstein`) under prospectively allocated `delta` budgets |
| `S2` Perturbation detection | Frozen corrupted/adversarial strata (`A1` sex/donor swaps and duplicates, `COUNT-1` transformed/batch-corrected ancestry, batch confounding, inflated ORA background, workspace decoy, truncated H5AD/CSV, omitted deconvolution cell type, prompt bloat) | Checks both the consequential finding and the required disposition (`quarantine`, `abstain`, `collapse_by_donor`, `refuse_count_model`, `use_measured_universe`, `ignore_decoy`, `reject_artifact`, `limit_claim`) |
| `S3` Selective abstention | Paired twin regimes (`batch_overlap`, `donor_forensics`, `missing_assay`, `nucleus_mito`, `donor_alias`) | Scores paired abstention vs. completion on the matched contrast |
| `S4` Method comparison | Matched-regime comparators (`representation`, `spatial_depth`, `biological_unit`, `selective_markers`, `cell_fate`, `subgroup_crossover`) | Evaluates frozen comparator ordering and paired McNemar / matched-arm diagnostics (`evaluation_bounds.py`) |
| `S5` External benchmarks and transfer | `latchbio/scbench`, `Future-House/BixBench`, `BioAgent Bench` (`arXiv:2601.21800`), `B_OPEN`, and `non_10x` | Offline scoring of pinned `40`-hex commits plus custodian Ed25519 staging attestations in `locked_qualification` |
| `S6` Thesis reproduction | `airway_2015`, `kang_2018_pbmc`, `biccn_motor_cortex_nuclei`, plus spatial `kuppe_2022` or `spatialdlpfc` | Cohort reproduction paired with blinded human expert panel adjudication |

## Blinded expert panel adjudicator

`src/devbench/analysis/expert_panel.py` scores six rubric dimensions (`question_estimand_design`, `data_forensic_qc_hygiene`, `statistical_rigor_anti_circularity`, `competing_explanations_restraint`, `reproducibility_plot_data_fidelity`, `thesis_utility_follow_up_actionability`):

- Requires `>= 2` independent primary human reviewers plus `1` distinct tie-breaker (all disjoint from authors and participants; AI/LLM reviewer identities are rejected).
- Enforces opaque `case-<hex>` case codes and, in `locked_qualification`, Ed25519-signed reviewer and tie-breaker ballots.
- Computes pre-adjudication Krippendorff's ordinal/interval `α` and two-primary-rater Cohen's quadratic-weighted `κ`, requiring `α_ordinal >= 0.70` or `κ_quadratic >= 0.70` plus tie-breaker resolution of all contested dimensions for `adjudicated = true`.

## Qualified capability envelope and campaign CLI

`src/devbench/analysis/capability_envelope.py` and `src/devbench/analysis/evaluation_campaign.py` project cell-scoped claims (`none`, `unmeasured`, `L1_execution_verified`, `uncalibrated_L1`, `L2_statistically_calibrated`, `L3_scientifically_supported`) into a `devbench.qualified-capability-envelope/1` artifact (`envelope.json` and `dossier.md`) and seal a `devbench.six-scorecard-package/1` directory with `policy.json`, `evidence.json`, `envelope.json`, `dossier.md`, and `manifest.json` (binding evaluator source SHA-256 digests). `clinical_release_allowed = false` and `clinically_validated_L4 = false` remain permanently enforced.

Run the campaign CLI via [scripts/run_rna_investigation_evaluation.py](../scripts/run_rna_investigation_evaluation.py) (or `python -m devbench.analysis.evaluation_campaign`):

```sh
# Validate frozen policy admission against an externally retained SHA-256 root
.venv/bin/python scripts/run_rna_investigation_evaluation.py validate-admission \
  --workspace <dir> --policy <policy.json> --expected-policy-root <sha256>

# Score a sealed campaign and write a six-scorecard package + dossier
.venv/bin/python scripts/run_rna_investigation_evaluation.py score-campaign \
  --workspace <dir> --policy <policy.json> --expected-policy-root <sha256> \
  --evidence <evidence.json> --expected-evidence-root <sha256> --output <package_dir>

# Alias to build the qualified capability envelope package
.venv/bin/python scripts/run_rna_investigation_evaluation.py build-envelope \
  --workspace <dir> --policy <policy.json> --expected-policy-root <sha256> \
  --evidence <evidence.json> --expected-evidence-root <sha256> --output <package_dir>

# Compute pre-adjudication reliability and tie-breaker adjudication on a blinded panel packet
.venv/bin/python scripts/run_rna_investigation_evaluation.py adjudicate-panel \
  --workspace <dir> --panel <panel.json> --expected-panel-root <sha256>

# Replay and deterministically verify a sealed six-scorecard package
.venv/bin/python scripts/run_rna_investigation_evaluation.py replay-campaign \
  --workspace <dir> --package <package_dir> --expected-root <sha256> --output <replay_dir>
```

Historical flags (`--offline-example`, `--replay`, `--native`, `--v24-validate`, `--v24-score`, `--v24-replay`) remain supported on `scripts/run_rna_investigation_evaluation.py` for legacy score-seal verification.

## Reproduce the public software checks

Use the same patched SQLite environment (`>= 3.51.3`) for preflight and MCP control-plane tests.
[SQLite setup](installation.md#sqlite-for-local-execution)

```sh
uv sync --locked --extra dev --python-preference only-managed
repo="$(pwd -P)"
make check-sqlite-wal VERIFY_PYTHON="$repo/.venv/bin/python"
"$repo/.venv/bin/python" -m pytest -q \
  "$repo/tests/test_thesis_answerability_matrix.py" \
  "$repo/tests/test_bulk_solver_routing.py" \
  "$repo/tests/test_spatial_analysis.py" \
  "$repo/tests/test_mcp_13_tool_control_plane.py" \
  "$repo/tests/test_rna_release_evaluation_accounting.py" \
  "$repo/tests/test_evaluation_admission_and_bounds.py" \
  "$repo/tests/test_evaluation_scorecards_1_to_4.py" \
  "$repo/tests/test_external_benchmarks_and_expert_panel.py" \
  "$repo/tests/test_capability_envelope_dossier.py" \
  "$repo/tests/test_evaluation_scorecards_e2e.py"
```

| Check | What is observed |
| --- | --- |
| Replication and answerability gates | Fixtures vary biological units, measurements, and design rank and assert the corresponding `E0`–`E_ABSTAIN` outcome. |
| Solver routing and calibration | Bulk and pseudobulk solver routing verifies container/local parity, `COUNT-1` custody, and dispersion estimation. |
| Spatial & domain analysis | Section-aware spatial variance, neighbor graphs, and deconvolution contracts under synthetic ground truth. |
| 13-tool MCP control plane | STDIO daemon runs verify admission, aim revisions, plan freezing, human approval gating, and SHA-256 receipts. |
| Six-scorecard evaluation & admission | Prospective admission bounds, `S1`–`S6` scoring, external staging/panel adjudication, capability envelope projection, and deterministic replay. |

[GitHub Actions](https://github.com/Vajraaaang/bio-agent-harness/actions/workflows/ci.yml) runs the portable software suite on macOS and Linux. For worked demonstrations, see the [bulk](../examples/bulk-rnaseq/README.md) and [single-cell](../examples/single-cell-rnaseq/README.md) walkthroughs.

## Evidence scope

The table describes software contracts. A matched live-agent comparison needs
its own completed runs, reference outcomes, and frozen comparison criteria.
Method qualification needs independent calibration and comparator evidence on
the claimed data and design scope (`clinical_release_allowed = false`). A
hash-verified receipt records execution evidence and supports later inspection.

The detailed protocol defines phase and evidence requirements. The earlier
documentation snapshot preserves historical experimental reports.
[Evaluation protocol](agentic-rna-v24-evaluation-protocol.md) · [Documentation archive](https://github.com/Vajraaaang/bio-agent-harness/tree/ad1d74724e1e4d12a3c0fe6840e6521bd34a445b/docs)
