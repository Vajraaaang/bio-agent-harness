---
name: rna-research-core
description: Start or resume a governed RNA investigation, bind public inputs to an aim, and report the strongest claim its evidence supports.
---

# Governed RNA research

`data_classification` defaults to `"unclassified"` and stays fail-closed. Before calling `inspect_inputs` or `register_investigation_input`, if the user has not stated whether the files are `public`/`synthetic` or `private`/`clinical`, pause and ask the user **once**. Never guess `"public"`, and do not register unlabeled files as `"unclassified"` just to probe (admission sticky-taints the digest in the ledger). For confirmed `private`/`clinical` inputs, or if the user is uncertain, switch immediately to `private-data-studio` and stop cleanly at the offline Companion Studio handoff. **Never bypass `private_data_local_studio_only` or `awaiting_information` by reading files, computing summaries, or plotting with standalone local shell, Python, or Matplotlib scripts outside DevHarness.**

## Follow the investigation

1. Call `inspect_runtime_capabilities` and `inspect_inputs` for a bounded inventory. Record assay, measurement layer and ancestry, captures, biological units, groups, time labels and exclusions. Register each confirmed public or synthetic input with `register_investigation_input` (E1). Use a truthful `representation_class`. Read the session revision and available branches with `list_investigation_state`.
2. Write a testable hypothesis, an alternative explanation and the observation that would distinguish them. Propose the aim with `manage_research_aim`, supplying the current `expected_revision`. Attribute thresholds and endpoints to their actual source. Run `check_answerability` with registered artifacts, design and units. If E0 refuses a confirmatory fit, read `assessment.exploratory_status` and `assessment.exploratory_plan_b`. When E2 is eligible, report the original blocker and proceed descriptively, withholding inferential `p_value` and `q_value`. Otherwise record what evidence is missing and abstain.
3. Choose the method by its assumptions, then use `list_kernels_and_methods` to find a matching Tier 1 kernel or Tier 2 runtime. Select a locally installed image (`runtime_ready: true`) with the required language and packages, such as `devharness-explore-py` or a pinned scientific RNA kernel. For custom E2 work use `freeze_analysis_plan` with `plan_kind: "tier2_exploratory_code"` and `epistemic_purpose: "exploratory"`. Freeze script, image, seed, input bindings, expected outputs and parameter origins. Size work to the input and container memory. For large H5ADs use bounded HDF5 reads. Backed AnnData can still load layers and observations eagerly.
4. Submit the exact `session_id`, `plan_id` and `plan_sha256` with `submit_reviewed_run`. Per-plan approval is the default. An operator's `--auto-approve-tier2-public` policy can admit eligible public/synthetic L1 probes after offline OCI isolation checks. Follow any returned operator handoff. Poll `get_run_status` to terminal. On failure, inspect `failure_diagnostics`, especially `error_code`, `failure_kind`, `exit_code`, `oom_killed`, `memory_limit_mb`, `exception_type`, `stderr_tail` and `remediation`. Use the evidence to correct the source, contract or resource limit and freeze a new plan. Preserve the failed attempt and record what changed.
5. Read the receipt, then visually inspect **each** entry in `figure_artifacts` with a separate `get_run_receipt` call using `include_figure_preview: true` and its zero-based `figure_index`, or the figure's exact `figure_port` from `outputs`. Inspect the returned PNG image block. When the receipt is truncated, iterate indices up to `figure_count - 1`. Discover other output ports with `get_run_receipt(output_offset=0, output_limit=16)`, following `next_output_offset` until null. Check labels, units, group order, colour scale, missing groups and interval direction. Query the associated numeric sidecar with `query_artifact_table` using its `artifact_id`, `artifact_sha256` and `table_slot: "plot_sidecar"`. For other result tables use the matching slot. Use filters and selected columns, up to 200 rows per page. Record one concrete visual observation and its table check per figure. Record unavailable or unreadable evidence explicitly.
6. Chain the next question to what the previous receipt established. For example, QC and composition can produce a filtered H5AD plus retention summaries. Bind that H5AD into a marker analysis, and compare the resulting dotplot, heatmap and stage profiles against retention. Build each new `input_bindings` entry from the registered output's `artifact_id` and `sha256`. Set `depends_on` to the parent plan's `plan_id` and `plan_sha256`, and retain the intended `aim_id` and `branch_id`. An isolated script reads per-port paths from `/inputs/bindings.json`. Use separate freezes when the next binding or decision depends on a newly produced result. Use `graph_steps` for a predeclared graph and `sweep_spec` for a frozen seed, parameter or donor-drop grid. List omitted or failed members.
7. At E3, use `manage_research_aim(action="fork_branch")` for a sensitivity or competing hypothesis. Change one interpretable choice and compare on the same units and endpoint. State which observation would change the conclusion. At E4, freeze comparison criteria and hold-out partitions before evaluating methods. Enter E5 only when count ancestry, independent-unit design, estimability and independent Gate 1 review support the fit. Keep joint-BH and embargoed results sealed until release. Retain post-fit sensitivity checks and the Gate 2 decision.
8. At E6, record the supported outcome, competing explanations, uncertainty and the receipt/port for every number or figure cited. Assemble the multi-figure report with `manage_research_aim(action="build_research_package")` at the current revision. Check the package's verified figure list and `unavailable_figures` against the intended evidence. Retain the package root SHA-256 for replay. Disclose the highest supported tier and any unmet gate.

## Emit a custom chart

Declare each figure's data in `exploratory_code.expected_outputs`, for example
`{"port":"markers_sidecar","path":"markers.json","kind":"plot_sidecar","format":"json"}`.
Use a different port and filename for each chart. Write the declared JSON in
`/outputs`. The host verifies each sidecar and produces its PNG and render report.
Studio uses the same receipt-bound rows for interactive Plotly.

A complete synthetic `plot_sidecar.json` for one group is shown below.

```json
{
  "chart_type": "dotplot",
  "title": "Markers by stage",
  "axis_labels": {"x": "Stage", "y": "Gene"},
  "transformations": ["fraction above zero", "mean log-normalized expression"],
  "sample_count": 2,
  "donor_count": 2,
  "epistemic_status": "descriptive",
  "evidence_level": "L1",
  "clinical_release_allowed": false,
  "columns": ["gene", "group", "fraction", "mean"],
  "rows": [["MarkerA", "early", 0.5, 1.2]]
}
```

| `chart_type` | Long-form columns | Reading the figure |
| --- | --- | --- |
| `dot`, `dotplot` | `gene, group, fraction, mean` (or `median`) | Fraction expressing in [0, 1] controls area. Colour shows expression on the declared scale. |
| `bar` | `group, value` | Label the unit as a count, retained fraction or percentage. |
| `grouped_bar`, `stacked_bar` | `group, series, value` | One row per group and series. State the denominator for proportions. |
| `heatmap` | `gene, group, value` | One aggregate per tile. A missing combination remains missing. |
| `box`, `violin` | `group, min, q1, median, q3, max` | Ordered five-number summaries. The violin displays quartile bands. Width reflects the span of each quarter of the data. |
| `scatter`, `scattergl` | `x, y, group` or `x, y, expression` | Set `color_encoding` to the corresponding column. Keep embeddings in a shared coordinate frame. For MA or eligible volcano plots, name the transformations and axes. |
| `line` | `stage, series, value` or `pseudotime, series, value` with optional `lower, upper` | Supply stages in study order. Label interval meaning, and distinguish observed age from inferred order. |
| `interval` | `label, estimate, lower, upper` | Declare the effect unit and interval definition. |

Use finite, bounded, long-form summaries (1–4,096 rows, up to 32 columns and
4 MiB). Use at most 24 series and 100,000 heatmap tiles. Record the samples and known independent donors contributing to the
summary. Explain an unknown donor count in the limitations. Keep identifiers,
barcodes, per-cell expression matrices and clinical labels out of public sidecars.

L1 documents execution and custody. L2 requires quantitative comparison or calibration in the applicable regime. L3 adds independent scientific assessment and appropriate biological replication. L4 requires qualified clinical validation outside this workflow. Keep `clinical_release_allowed = false`.
