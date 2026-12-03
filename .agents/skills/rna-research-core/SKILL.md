---
name: rna-research-core
description: Start or resume a governed RNA investigation, bind public inputs to an aim, and report the strongest claim its evidence supports.
---

# Governed RNA research

`data_classification` defaults to `"unclassified"` and stays fail-closed. Before calling `inspect_inputs` or `register_investigation_input`, if the user has not stated whether the files are `public`/`synthetic` or `private`/`clinical`, pause and ask the user **once**. Never guess `"public"`, and do not register unlabeled files as `"unclassified"` just to probe (admission sticky-taints the digest in the ledger). For confirmed `private`/`clinical` inputs, or if the user is uncertain, switch immediately to `private-data-studio` and stop cleanly at the offline Companion Studio handoff. **Never bypass `private_data_local_studio_only` or `awaiting_information` by reading files, computing summaries, or plotting with standalone local shell, Python, or Matplotlib scripts outside DevHarness.**

## Follow the investigation

1. Call `inspect_runtime_capabilities` and `inspect_inputs` for a bounded inventory. Record assay, measurement layer and ancestry, biological units, groups, ordered time labels and exclusions. Register each confirmed public or synthetic input with `register_investigation_input` (E1). Use a truthful `representation_class`. Read the session revision and available branches with `list_investigation_state`.
2. Write a testable hypothesis, an alternative explanation and the observation that would distinguish them. Propose the aim with `manage_research_aim`, supplying the current `expected_revision`. Attribute thresholds and endpoints to their actual source. Run `check_answerability` with registered artifacts, design and units. If E0 refuses a confirmatory fit, read `assessment.exploratory_status` and `assessment.exploratory_plan_b`. When E2 is eligible, report the original blocker and proceed descriptively, withholding inferential `p_value` and `q_value`. Otherwise record what evidence is missing and abstain.
3. Choose the method by its assumptions, then use `list_kernels_and_methods` to find a matching Tier 1 kernel or Tier 2 runtime. Select a locally installed image (`runtime_ready: true`) with the required language and packages, such as `devharness-explore-py` or a pinned scientific RNA kernel. For custom E2 work use `freeze_analysis_plan` with `plan_kind: "tier2_exploratory_code"` and `epistemic_purpose: "exploratory"`. Freeze script, image, seed, input bindings, expected outputs and parameter origins. Size work to the input and container memory. For large H5ADs use bounded HDF5 reads. Backed AnnData can still load layers and observations eagerly.
4. Submit the exact `session_id`, `plan_id` and `plan_sha256` with `submit_reviewed_run`. Per-plan approval is the default. An operator's `--auto-approve-tier2-public` policy can admit eligible public/synthetic L1 probes after offline OCI isolation checks. Follow any returned operator handoff. Poll `get_run_status` to terminal. On failure, inspect `failure_diagnostics`, especially `error_code`, `failure_kind`, `exit_code`, `oom_killed`, `memory_limit_mb`, `exception_type`, `stderr_tail` and `remediation`. Use the evidence to correct the source, contract or resource limit and freeze a new plan. Preserve the failed attempt and record what changed.
5. Read the receipt, then visually inspect **each** entry in `figure_artifacts` with a separate `get_run_receipt` call using `include_figure_preview: true` and its zero-based `figure_index`, or the figure's exact `figure_port` from `outputs`. Inspect the returned PNG image block. When the receipt is truncated, iterate indices up to `figure_count - 1`. Discover other output ports with `get_run_receipt(output_offset=0, output_limit=16)`, following `next_output_offset` until null. Check labels, units, group order, colour scale, missing groups and interval direction. Query the associated numeric sidecar with `query_artifact_table` using its `artifact_id`, `artifact_sha256` and `table_slot: "plot_sidecar"`. For other result tables use the matching slot. Use filters and selected columns, up to 200 rows per page. Record one concrete visual observation and its table check per figure. Record unavailable or unreadable evidence explicitly.
6. Choose the next question from the receipt. For example, a change in sampled cell types motivates a within-state comparison. Bind the verified QC subset and unit mapping using each output's `artifact_id` and `sha256`. Set the new plan's `depends_on` to the parent `plan_id` and `plan_sha256`. Retain the intended `aim_id` and `branch_id`. Scripts read port paths from `/inputs/bindings.json`.
7. Use `freeze_analysis_plan.graph_steps` when several planned checks can read inputs already registered. For example, freeze a design audit at `root` and two steps comparing a common-support restriction and a depth restriction. Give each step a unique `step_key`, its kernel or exploratory code, and `depends_on` keys drawn from `root` and earlier steps. To consume a newly produced table or choose a test from its values, read its receipt before freezing the next plan. Use `sweep_spec` for a frozen parameter, seed or donor-drop grid. Track failed members.
8. Fork E3 sensitivity or competing-explanation branches with `manage_research_aim(action="fork_branch")`. At E4, freeze comparison criteria and hold-out partitions before evaluating methods. E5 needs an eligible layer, verified independent units, an estimable contrast, outcome-blind Gate 1 review and explicit operator approval. Count models additionally need COUNT-1. Keep joint-BH and embargoed results sealed until release. Retain post-fit sensitivity checks and the Gate 2 decision.

## Which explanation fits the observations?

For any open-ended public or synthetic investigation where exploratory iteration is eligible, do not stop after 1–2 generic QC plots. Carry the investigation through design forensics, composition vs. within-state decomposition, genome-wide ranking across the measured universe, multi-axis E3 sensitivity checks, and expressive receipt-bound sidecar charts (`facet`/`panel`, `diverging_bar`, `reference_lines`). Choose checks that could change the answer and follow up on their results. Adapt the unit, endpoint and alternatives to the assay.

- **Which comparisons exist?** Cross-tabulate group or stage against biological donor, capture, chemistry, flowcell and batch where recorded. Show independent units and technical units separately. Check design rank and contrast estimability after exclusions. If captures nest within stage, identify which chemistries or flowcells span both endpoints. Tabulate the units and fraction of each endpoint retained on shared strata. A single shared flowcell limits the comparison to that flowcell. Its donor map determines biological replication.
- **What generated the pooled change?** For single-cell or spatial mixtures, quantify both changing state proportions and changing expression within comparable states. Use panels disjoint from the genes defining a state, report the coverage of shared states, and repeat under an alternative annotation or state definition. For bulk, use a matched reference only when its mixtures can be resolved. Otherwise retain composition as an open explanation.
- **What did a marker panel miss?** Rank effects across the eligible measured universe alongside curated markers. State the expression scale, detection rule, denominator and unit weighting. With three or more ordered groups, compare adjacent effects and the full interval. Look for sustained rises and falls, transient peaks or dips, and effects tracking depth, mitochondrial or ribosomal signal. With two groups, report supported directions and their variability. Quote gene-level values that support or complicate each interpretation.
- **Which conclusions survive?** Vary several independent, relevant assumptions at E3. Compare shared technical strata, a depth/QC restriction, an alternative population definition or weighting, and leave-one-unit-out influence. Change one assumption per comparison and report its support. Leave one donor out when identity is verified. With only technical captures, label each deletion as a check for capture leverage. Record baseline and branch effects on the same scale, identifying what persists, attenuates, reverses or lacks support. A reversal or loss of support should narrow the claim and guide the next branch.

## Match an interpretation to literature and seal it

When the daemon has a literature provider enabled, always query the audited broker with `manage_research_aim(action="query_literature")`, the current `session_id` and `expected_revision`, a public topic `query`, and `phase="post_evidence"` rather than relying on unverified standalone web searches so verified DOI/PMID citations bind directly into the sealed package and Companion Studio References. In `evidence_binding`, supply the completed run's `run_id` and set `receipt_sha256` to its `execution_receipt_sha256`. Request `get_run_receipt` with `output_offset=0` to obtain that digest. Offline, pass `offline_snapshot_sha256` for a registered reference or a pinned query with matching text, phase and run binding. If neither route is available, record the missing comparison and continue reporting local observations. Do not author redundant standalone `report.html` files outside DevHarness—Companion Studio and the sealed research package are the canonical interactive report.

For each relevant source, retain the returned DOI or PMID, snapshot SHA-256, query receipt and publication status. Compare species, tissue, conditions and endpoint to the observed result. Record agreement, disagreement or limited applicability and the passage or metadata available to assess it. Respect retractions and correction holds. A verified citation binding identifies what was retrieved and the run it accompanies. Semantic entailment remains unverified.

At E6, state the biological result in its measured units, the strongest competing explanation, and the evidence needed to distinguish what remains. Tie every number and figure to its receipt and port. Always close the lifecycle cleanly rather than stopping at an open exploratory run:

1. Close each completed exploratory aim to **E6** via `manage_research_aim(action="record_outcome")` with `session_id`, current `expected_revision`, `aim_id`, and `outcome: {"status": "provisional_exploratory", "rationale": "...", "uncertainty": "...", "evidence": [{"step_id": "plugin-<plan_id>", "receipt_sha256": "<execution_receipt_sha256>", "artifact_sha256": "<output_sha256>"}]}` (using `plugin-<plan_id>` for `step_id`, the run's `execution_receipt_sha256`, and a current output artifact's `sha256`; confirmatory aims follow Gate 2 release).
2. Call `manage_research_aim(action="build_research_package")` at the updated revision with `spec.outcome: "completed"` once all aims are dispositioned and no runs or holds remain pending, and supply `spec.report_sections` grouping related verified figures in narrative order (pairing 2 figures per section where side-by-side comparison clarifies the biology). Copy `run_id`, `image_sha256` and `data_sha256` from each verified run and `figure_artifacts` pair's `artifact.sha256` and `sidecar.sha256`.
3. Call `list_investigation_state` to confirm the aims and session transitioned to `DONE`, and inspect `unavailable_figures` and broker-sourced references against the intended evidence. Report the Companion Studio URL, `package_root_sha256`, strongest supported evidence level, and remaining uncertainties or unmet gates.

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
| `diverging_bar` | `category, effect` | Read signed effects from zero. Use the same effect scale to compare the composition and within-state contributions. |
| `grouped_bar`, `stacked_bar` | `group, series, value` | One row per group and series. State the denominator for proportions. |
| `heatmap` | `gene, group, value` | One aggregate per tile. A missing combination remains missing. |
| `box`, `violin` | `group, min, q1, median, q3, max` | Ordered five-number summaries. The violin displays quartile bands. Width reflects the span of each quarter of the data. |
| `scatter`, `scattergl` | `x, y, group` or `x, y, expression` | Set `color_encoding` to the corresponding column. Keep embeddings in a shared coordinate frame. For MA or eligible volcano plots, name the transformations and axes. |
| `line` | `stage, series, value` or `pseudotime, series, value` with optional `lower, upper` | Supply stages in study order. Label interval meaning, and distinguish observed age from inferred order. |
| `interval` | `label, estimate, lower, upper` | Declare the effect unit and interval definition. |

For a faceted bar, line, dotplot, interval or scatter chart, add a `facet` or `panel` column with 2–12 groups. For example, `facet, category, effect` can show one population per panel and each component of its change as a signed bar. Supply rows in panel order. Use the default `facet_scales="shared"` to compare magnitudes. Use `"free_y"` for differing ranges and label that choice. A line chart faceted by chemistry can show whether a peak occurs in both chemistries. Numeric axes accept up to four `reference_lines` entries such as `{"axis":"y","value":0,"label":"No change"}`. Inspect the PNG and read back the values for every panel.

Use finite, bounded, long-form summaries (1–4,096 rows, up to 32 columns and
4 MiB). Sanitize or omit non-finite values (`NaN`/`Inf` from empty strata or zero-count denominators) to `None` before serializing JSON (`allow_nan=False`). Use at most 24 series and 100,000 heatmap tiles. Record the samples and known independent donors contributing to the
summary. Explain an unknown donor count in the limitations. Keep identifiers,
barcodes, per-cell expression matrices and clinical labels out of public sidecars.

L1 documents execution and custody. L2 requires quantitative comparison or calibration in the applicable regime. L3 adds independent scientific assessment and appropriate biological replication. L4 requires qualified clinical validation outside this workflow. Keep `clinical_release_allowed = false`.
