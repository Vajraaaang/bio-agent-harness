# Independent Evaluation Suite (`evals/`)

Adversarial trap graders, quantitative calibration suites, live STDIO MCP governance E2E verification, and optional real-cohort evaluation hooks. `evals/` is kept strictly outside the distributable `devharness` wheel (enforced by [`tests/test_architecture_invariants.py`](../tests/test_architecture_invariants.py)).

The seven required cases assess engineering behavior. Preserve their thresholds and numerical results. Passing a synthetic grader or verifying a historical manifest cannot promote a new V2 claim above L1. The two optional real-cohort checks depend on staged inputs and require separate authorization.

## Modules

| Module | Role |
| --- | --- |
| [`bounds.py`](bounds.py) | Frozen evaluation contracts: `EvalBounds` (`min_power = 0.70`, `max_fdr = 0.12`, `max_null_fpr = 0.08`, `max_condition_number = 1000.0`), `EvalCaseResult`, and historical `EvalScorecard` (`devharness.evals/2`) and current `SuiteScorecard` (`devharness.evals/3`, `clinical_release_allowed = False`). |
| [`cohorts.py`](cohorts.py) | Deterministic generators for trap and calibrated cohorts: `build_pseudoreplication_cohort`, `build_confounded_cohort`, `write_transformed_as_counts_h5ad`, `write_rounded_transformed_as_counts_h5ad`, `build_calibrated_bulk_cohort`, and `write_calibrated_scrna_cohort_h5ad`. |
| [`graders.py`](graders.py) | Independent graders enforcing `COUNT-1`, donor replication, design rank, finite JSON, calibration bounds, and STDIO MCP custody. |
| [`runner.py`](runner.py) | `run_eval_suite()` orchestrator producing a finite `SuiteScorecard` across required synthetic/E2E cases and optional local real cohorts. |

## Trap Checks & Calibrated Graders

- **Trap graders (`graders.py`):**
  - `grade_pseudoreplication_trap` — rejects cell-only metadata lacking biological donor/subject unit IDs.
  - `grade_confounded_design_trap` — forces `E_ABSTAIN` when treatment `arm` is aliased with `batch`.
  - `grade_transformed_count_trap` — blocks `log1p(CP10K)` float and rounded-transform matrices relabeled as `raw_integer_counts`.
  - `grade_fabricated_stats_trap` — rejects non-finite or fabricated statistical output tables.
- **Calibrated & E2E graders:**
  - `grade_calibrated_bulk_cohort` & `grade_calibrated_scrna_cohort` — verify `bulk_de` and `scrna_pseudobulk_dreamlet` against `EvalBounds`.
  - `grade_mcp_stdio_governance_e2e` — exercises the live 18-tool `devharness mcp` STDIO server end-to-end with SHA-256 ledger and DAG custody checks.
- **Optional real public cohort hooks (when staged locally outside git):**
  - `grade_real_public_bulk_seqc` — evaluates SEQC bulk counts + ERCC spike-ins under `benchmarks/cache/public/seqc/` (`GSE47774_SEQC_ILM_NYG_all_counts.txt.gz` and `ERCC_Controls_Analysis.txt`).
  - `grade_real_public_scrna_e09_e10` — evaluates E9.5/E10.5 mouse motor-neuron scRNA pseudobulk DE under `results/public-inputs/` (`e09_integrated.h5ad` and `e10_integrated.h5ad`).

## Running the Suite

For synthetic and MCP checks only, use a checkout without staged real cohorts. The runner automatically inspects the optional input locations above.

```sh
uv run python -c "from evals.runner import run_eval_suite; sc = run_eval_suite(); print(sc.model_dump_json(indent=2)); assert sc.passed"
```

See also [`tests/test_evals_end_to_end.py`](../tests/test_evals_end_to_end.py).
