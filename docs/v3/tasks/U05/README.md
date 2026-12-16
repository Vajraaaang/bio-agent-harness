# U05 · Reporting controls

## Acceptance plan

Frozen before execution against main `207c18b3a0e953cd43a989abff421abaddc2f98d`.
The corrective register and public biology controls at
`62631e54190a7271b2644c61ade25c12468c8c98` supply the expectations.
Only disposable offline software fixtures are in scope. No scientific qualification.

- P1-16 / C02-05. Retain both partners in the roster. An uncollected group,
  zero recovery after QC and no members selected among six retained cells
  each lack an aggregate. Preserve the T00 roster count in
  `absent_population` and break it down by reason in linked diagnostics.
  This is an observation about inventory only. Collection and recovery
  are declarations. Selected membership needs count ancestry. Exclude
  only the predeclared incomplete pair. Count measured zeros only in
  included rows. Refuse missing counts, invented membership, incomplete
  inventories and unapproved exclusion before fitting.
- P2-08 / C02-06. Withhold the Pearson value on any regulator overlap.
  Preserve target order, program, motif, interaction and selection lineage.
  A disjoint target keeps its descriptive score. Check constant profiles
  and absent recipients independently. No marker validation, regulation,
  binding or signaling claims.
- P2-06. Require finite nonnegative spatial values even at the helper.
  Refuse negative constants and mixed signs with UNSUPPORTED_SCALE.
  Zero and positive constants remain unavailable. Check a varying path
  against direct arithmetic. Keep graph rules and thresholds fixed.

Compare ordered keys, counts and reasons exactly, real values within absolute
1e-10 and log offsets within 1e-14. No imputation, target editing, new tests
of significance or estimator changes. Require fresh source pins and preserve
historical identities and refusals.

## Reading a corrected report

For each pseudobulk feature, follow `diagnostics_digest` through
`FitDiagnostics.evidence`, the diagnostics evidence set and its artifact
to `expression.fit/1`. The `details.recovery` entry has scope
`inventory_only`. Check its `roster` digest against the original
`expression.recovery/1` bytes in archive chunk four (one-based).
For each arm, take only roster entries with zero selected members.
Count each entry once using this table.

| Declared collected | Declared after QC | Reason |
| --- | --- | --- |
| 0 | 0 | `not_collected` |
| Positive | 0 | `zero_recovery` |
| Positive | Positive | `no_selected_members` |

The sum matches the existing administrative `absent_population` count.
No row in this table establishes biological absence. A measured zero is
a feature value in an included aggregate. Missing count measurements
refuse the run, so successful rows retain `missing_measurement = 0`.
The raw roster, exclusion evidence, trial binding and T00 schema remain
unchanged. A missing recovery breakdown on older evidence is unknown.
Bulk and Fisher reports have no recovery roster.

For donor programs, `regulator_target_overlap` accompanies a null
`network_association` even if the regulator is only one of several
targets. Keep the full supplied set. Interaction unavailability remains
a separate reason. Predicted labels retain their training dependencies.
A label selected using the regulator cannot independently validate it.

## Evidence on disposable fixtures

The test-only revision was `2840e7691e175e9c58c42c1d4cfa99a59a993052`.
The corrected code revision was `2aedbada807843a4e1d4eee18638f83b16d79bef`.
The public biology packet matched SHA-256
`ea9c164a9994e8f07921e9f314d9e122dd99bb745c6cc21979c8404e3caa0c5d`.

Run with Python 3.13 and the frozen dev dependencies from the checkout root.

```bash
pytest -q -W error::RuntimeWarning \
  tests/v3/t11/test_recovery.py tests/v3/t12b/test_statistic.py \
  tests/v3/t12d/test_programs.py \
  tests/v3/t11/test_worker.py::test_a14a_absent_partner_distinct_from_zero
```

Before correction, 18 passed and 18 failed. Four cases lacked recovery
detail, nine returned circular scores and five missed the spatial scale
refusal, including a division by zero. Afterwards all 36 passed with
zero skips.

- C02-05 retained 18 roster entries and 34 selected cells. Excluding D9/C
  left 16 design rows, rank 9 and residual df 7. In the order units,
  observations, administrative absence, missing measurement and observed
  zero, control had (8,8,0,0,0) for both genes. Active had (8,8,1,0,1)
  then (8,8,1,0,0). Removing approval, dropping a roster entry, inventing
  selected members or contradicting measured membership refused. Truncated
  and transformed parent blocks each left a refused attempt without a fit.
- C02-06 gave 0.6 for the disjoint target. Self-only and partial overlap
  previously gave 1 and approximately 0.894427. Both now abstain. The
  four-cell arithmetic check fixes the labels at the summary boundary.
  Separate two-panel tests exercise the adapter and both target orders.
- P2-06 gave Moran I of −1 on the three-node path with values (0,3,0).
  The constant and invalid controls behaved as specified. This helper
  defect alone establishes no invalid admitted spatial result.

The T11 implementation digests below are local fixture observations.
Recompute pins on the combined revision, including U02. Never reuse a
previous authorization or rewrite historical evidence.

| Method | Before | After |
| --- | --- | --- |
| `pydeseq2.genewise.wald` | `14aee403fb08599d059d9e30e35aee8685fa4942af14a93da7615e9696062198` | `6136f354fa6ef839c02bd4d6664601c07fd534e60bad54585a361e35dbaed342` |
| `devharness.nb-irls.wald-f` | `2b1d2762f19d4c42ed88123cbe56dc3d3d01c2355534a925a17617946ed33cf4` | `6ed9a6e65f803b2d310dc3bf6492dd255731dd93fe89b8041072420f7b96c084` |
| `devharness.paired-sharp-null` | `5e39816101fca50f549097788ce44aacc1fd5c3619df258dada8bb513ea5a6a5` | `c9d63cfe65548f146f9eb19877c48461c245352f51d5319c28f077ef98fce8c1` |

## Restrictions and changed paths

Hold historical absence interpretations, circular associations and their
descendants, including cached reports, exports and approvals. Hold uncertain
lineage pending reconciliation. Preserve original results, attempts, exposure
and spending. Independent review and combined verification remain separate.
No qualification, release or Stage 7.1 authority follows. I04 and I05 stay
open, T18 stays mock-only and `clinical_release_allowed = false`.

- Under `src/devharness/bio/methods/` the changes are `bulk/results.py`,
  `pseudobulk/membership.py`, `representations/programs.py` and
  `spatial/statistic.py`.
- Under `tests/v3/` the changes are `t11/fixtures.py`, `t11/test_recovery.py`,
  `t12b/test_statistic.py` and `t12d/test_programs.py`.
- This file is the only documentation change. No T06, proof 4, contract,
  registry, estimator, threshold, workflow or dependency edits.

## Spatial arithmetic follow-up

Review identified finite helper inputs outside the usual admitted scale
that exhausted binary64 arithmetic. On the three-node path, direct probes
of the original correction reproduced division by zero at (0,1e−200,0),
a NaN estimate at (0,1e200,0) and summation overflow at (0,1.8e154,0)
and (0,1e308,1e308). All four now return `unavailable` with reason
`unresolved` and both numbers null. The helper retains the original
calculation and relative-error threshold. Direct checks at (0,1,0) and
(0,3,0) each gave −1 before and after. The focused command above now
includes five additional cases. No new expression scale is admitted.

A second review found that a positive subnormal sum of squares can still
give a misleading finite result. For peaks 3e−162, 4e−162 and 6e−162
the first arithmetic fix yielded 0, −3 and −1.2. The helper now withholds
the ratio when energy falls below the smallest normal binary64 value.
The statistical rules remain unchanged. These three
cases return `unresolved` and a fourth control at 1e−153 retains −1 within
1e−10. The final focused set contains 45 cases.
