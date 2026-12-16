# U01 legacy bulk engineering controls

Frozen before implementation against 207c18b3a0e953cd43a989abff421abaddc2f98d.
Decision source is corrective REGISTER and public biology at
62631e54190a7271b2644c61ade25c12468c8c98. All fixtures are disposable
synthetic engineering inputs. Biological identity is a fixture declaration.

- P0-06 requires exact source positions for sorted sample and feature axes.
  Compare actual service results, matrices and lengths across independent
  permutations. Require exact keys and statuses, absolute tolerance 1e-10
  for finite values and 1e-14 for log offsets. Ambiguous keys, changed
  registered bytes and nonpositive or nonfinite lengths must stop before fit.
- P0-07 rejects repeated technical rows and unblocked pairs even under a
  custom unit column. Retain independent aggregates and categorical blocks.
- P0-08 checks the fitted design against the approved one. Omitted variable
  batch, confounding and a substituted model matrix must stop before fit.
  Accept a predeclared identified adjustment and constant batch without
  inventing predictors. No imputation or automatic aggregation.
- P2-01 and P2-02 retain the four-unit minimum and both condition guards.
  Compare three and four pairs, raw and explicitly centered age. Separate
  policy refusals from rank and residual degrees of freedom.

No estimator, threshold, scientific qualification or release change.

## Service contract and compatibility

The legacy service uses samples in columns of the expression table and
features in its first column, or the embedded observation and feature
indices for a matrix store. Use an explicit sample_id or sample key in
metadata. Named Parquet metadata levels become columns before alignment.
Ambiguous names, contradictory embedded labels and disagreement between
the inspected and consumed dimensions fail closed. For Parquet expression,
write the gene key as the first physical column with index=False. A pandas
index projection that changes the scanner view is unsupported.

Effective lengths carry both feature and sample keys. Use a feature column
first, or sample_id first for the transposed layout. The existing measurement
screen still applies. Continuous OLS cannot consume length offsets. All
inputs stay read-only. Registered inputs must match the ledger digest even
by path. For unregistered files the source hash records bytes observed in
the invocation. A relabelled file first supplied without a trusted prior
binding cannot establish its own authenticity.

The table and response carry bulk_alignment (zero-based source positions
in lexical output order), bulk_sources_sha256, bulk_design_sha256 and
bulk_design_diagnostics. The design digest binds ordered model columns,
samples, biological units, resolved unit column, target and numeric matrix.
The fit checks it before estimation. The observations supplied by a user
remain declarations. A custom identifier cannot override recognized
repeated donor evidence. This cannot establish physical independence
without a verified crosswalk. Direct array callers remain responsible for
axis identity. The general design audit can assess a hypothetical
aggregation. Only the service's bulk_fit check authorizes these actual rows.

A varying declared or recognized batch requires a main effect. Numeric
batch identities also get a categorical rank check, distinct from the
requested fit. It prevents a numeric slope from hiding arm aliases. It
does not establish that a linear trend is adequate. The estimator consumes
only the requested formula. A constant batch needs no added predictor.
For blocked comparisons only units varying in target contribute to the
minimum. A singleton alongside four complete pairs still blocks the fit.
Inputs are never silently paired, dropped or aggregated.

## Synthetic engineering record

The three initial tests ran against the base production files. The
permuted first effect changed from -0.042436199821368724 to
+0.041421662623214846. The handler accepted four mice with five libraries
each and an omitted declared batch. The corrected result is
-0.042436199821368724 in both orders. Both inadmissible designs refuse.
The tests check five independent axes, lengths on filtered rows, changed
registered lengths, consumed counts and log offsets, an altered full-rank
design, paired and independent controls, and repeated-unit overrides.

The independent review of cc2a25b985fa5b3a1c34276e0c27ac464b7f2f30
identified additional cases. The numeric three-batch alias passed at
rank 3 and residual df 9. Three pairs plus a singleton passed at rank 5
and residual df 2. Both now refuse, as does the second four-batch alias.
Balanced numeric and categorical fits retain ranks 3 and 4 in the
three-batch example. The balanced four-batch categorical fit has rank 5.
A Parquet projection that excluded the first physical sample from
inspection now refuses. A separate metadata-index check failed on
411c1d7d93855b50c69d3859a41979808e2c7441. The correction preserves
single and multiple named levels and rejects collisions.

A second review of df3afbf9fa65ef73ed659e6c8c6bc40cf90832ed found that
an extra singleton survived beside four complete pairs, lexical CSV
labels 01 and 1 merged on parse, and arm:age could stand in for arm.
Those service cases reproduced before correction. The service now checks
CSV and TSV lexical cardinality for recognized and declared identities,
target and nuisance labels. It requires a main target and rejects incomplete
pairs. The kernel also rejects an interaction-only target. The adjusted
main-effect control stays usable. Embedded reconciliation depends on
which fields the storage reader exposes. The separate U02 reader work
requires combined verification.

Review of ae951fc6d5c82bc8b2c61ec34261fad6d125bbf3 caught the
legitimate label B:20 being mistaken for an interaction. The selector now
uses parsed factors and observed level labels. The unchanged multistep
test at 7b80ecb8a25bcca1db043b664cd9de8f281b115f failed at step four
because the aggregate writer had dropped the observation key. The writer
now emits the H5AD observation identity as sample_id alongside the unit,
checking agreement and uniqueness before publication. The original
multistep assertions pass in direct replay. The donor aggregation and
estimator are unchanged.

The writer at 9c2fa0b55bcd7924635a216a6d20b77794b46804 and the
unchanged multistep path both failed with the four U02 source changes
from f10238ed2dad5617098b598fa903e3f7d7a88a01 overlaid on the U01
source archive. The H5AD index dataset shared the unit column name.
Removing only the index name preserved its values, sample_id and
named unit column. Both tests passed in standalone and combined
direct replay. The overlay was disposable and never staged.

Three complete pairs have positive residual df 2 but fail the existing
minimum policy. Four pairs pass. The raw age condition number
1040.952615010624 fails the 1000 guard despite standardized condition
1.0000000000000002. Explicitly centering at 68 gives 10.233345472033854
and 1.0000000000000002. No automatic centering or solver change.

## Evidence limits

The historical signed digest
1df6181b8f80b083d93160dc4722658e5104f9282bea0724f9540d05a388a627
matches the base. The three changed bio files produce
855f3b241bf6f94591d5a0f9d0fb96e116359a4494786e5471b74627356b2814
at 14299629ef83cad28fe6f1667edb795e7ae082ad. V2 binds its bulk
and pseudobulk entries to one shared snapshot. Both resolve to
uncalibrated_L1. The signed history, trust roots and tests requiring
historical L2 remain unchanged. No scientific qualification or authority
to renew calibration is implied.

Hold historical tables, plots, caches and downstream claims affected by
uncertain alignment, replication or batch handling pending reconciliation
or authorized rerun. Preserve all refusals and original artifacts. No
retroactive validation. Proof 4, T00, spending, I04/I05 open status, T18
mock-only status and permanently disabled clinical release are unchanged.

## Verification packet

On 2026-12-16 the U01 owner tested production and fixtures at `14299629ef83cad28fe6f1667edb795e7ae082ad`
on `vajraang/v3-u01-bulk` for [draft #43](https://github.com/Vajraaaang/bio-agent-harness/pull/43).
Local macOS, Python 3.13.18, offline cached dependencies, umask 022.
Heavy commands acquired the shared advisory lock individually.
Private logs and JUnit files stay outside Git. The digest list identifies
those local artifacts. No real inputs were present in the checkout.

| Gate | Observed result |
|---|---|
| Offline lock and frozen dev sync | PASS, 89 resolved packages |
| Ruff format and lint | PASS, 391 Python files |
| Strict mypy | PASS, 391 files |
| Focused service and original multistep | PASS, 54 passed, zero skipped |
| General Tier 1 | FAIL, 2,772 passed, 31 failed, zero skipped |
| Browser | FAIL, one failed at E5 / L2 visibility, zero skipped |
| Required live local offline OCI | PASS, five passed, zero skipped |
| Evaluation runner | FAIL, E5 approval refused, missing epistemic_state at graders.py line 562 |
| Wheel | PASS, 220 entries, isolation, RECORD digests, assets and installed imports |
| Studio | PASS, typecheck and nine tests including accessibility, identical static build, gzip shell 144,660 bytes |
| Scientific qualification and real cohorts | NOT_EVALUATED, excluded. Neither SEQC nor E09/E10 was run |
| Release | HOLD, historical signed calibration mismatch. Clinical use remains prohibited |

The earlier general run started before the writer fix and ended during
revision. It recorded 2,770 passes and 32 failures. The exact revision
rerun supersedes it. The original multistep path now passes. Count-split
progressed through exploratory fitting and then stopped at E5. The 31
remaining failures assert calibration, tier or downstream E5 behavior.
Checks behind the blocked transition remain unverified. No thresholds,
signatures or tests were relaxed to restore historical status. Independent
review of the final revision and combined verification remain separate.

### Reproduction

Run from the assigned checkout after verifying the real cohort paths are
absent. The shell variable D denotes a private disposable output directory.
The following commands omit the per-command advisory lock wrapper.
Failures returned exit 1 and passing checks returned exit 0.

```bash
export UV_OFFLINE=1 UV_PYTHON_DOWNLOADS=never UV_LINK_MODE=copy
uv lock --check
uv sync --frozen --extra dev --python 3.13
scope=(tests evals examples integrations/codex/devharness/scripts)
.venv/bin/ruff format --check src "${scope[@]}"
.venv/bin/ruff check src "${scope[@]}"
.venv/bin/mypy --strict src/devharness "${scope[@]}"
.venv/bin/pytest tests/v3/u01 tests/test_multistep_backtrack_and_plotly.py::test_multistep_tier1_transform_pseudobulk_de_and_sticky_count1 -W error::RuntimeWarning -q
.venv/bin/pytest tests -m 'not oci and not browser' -W error::RuntimeWarning -q
.venv/bin/pytest tests -m browser -W error::RuntimeWarning -q
DEVHARNESS_REQUIRE_LIVE_OCI=1 .venv/bin/pytest tests -m oci -W error::RuntimeWarning -q
.venv/bin/python -c 'from evals.runner import run_eval_suite; sc=run_eval_suite(); print(sc.model_dump_json(indent=2)); assert sc.passed'
uv build --wheel --offline -o "$D/dist7"
uv pip install --offline --no-deps --target "$D/installed7" "$D"/dist7/*.whl
npm --prefix studio-web ci --offline
npm --prefix studio-web run typecheck
npm --prefix studio-web test
npm --prefix studio-web run build -- --outDir "$D/static"
diff -qr src/devharness/interfaces/studio_static "$D/static"
git diff --check 207c18b3a0e953cd43a989abff421abaddc2f98d
```

### Local evidence SHA-256

```text
6b6909b537978a157ce54c8c712bf568ae58bcf6ba338accbff589bf7977a943  focused JUnit
2a3592958df398a763a960056e69af71c0a9481262d16fcbfd3f4fe6e0466c78  Tier 1 JUnit
9c44adcb90dff69955af1127cc3e2bcdcc08412cd05e7cbdba16b7a1eb37edfb  browser JUnit
c3983ba5e60a848dbbbb58081145528af6e26ed4bf297737c732ac0af267af32  OCI JUnit
628c0d5193b095fb7af6e240f2598bdc7ac6d118c3b5b9b587852dcb139dcd9f  evaluation log
25e6d09a07c5061835d31cf9a25c637da7fe7134a0f0e651e8d03d4d6cb44f39  wheel
```

### Changed paths

Production owns bulk design, the kernel, the workspace handler and the
narrow pseudobulk observation-key writer. The other callers supply synthetic
sample keys. The branch comparison and duplicate-cohort fixtures specify
varying batch with reordered terms. Their existing assertions are preserved.

```text
docs/v3/tasks/U01/README.md
evals/graders.py
examples/bulk-rnaseq/run_bulk_example.py
src/devharness/bio/design.py
src/devharness/bio/kernels/bulk_de.py
src/devharness/bio/kernels/scrna_pseudobulk.py
src/devharness/interfaces/workspace_ops.py
tests/test_branching_engine_e2e.py
tests/test_e2e_confirmatory_l2_l3.py
tests/test_multistep_backtrack_and_plotly.py
tests/test_privacy_sentinel_leakage.py
tests/test_studio_api_and_playwright.py
tests/test_v2_audit_regressions.py
tests/v3/u01/test_bulk_service.py
```
