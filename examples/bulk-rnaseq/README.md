# Bulk RNA-seq design check and matrix audit

The input contains six synthetic RNA-seq libraries across six independent
donors. All three control libraries are in batch A. All three treated
libraries are in batch B. The count and design files are small, fixed fixtures.
[Counts](data/counts.csv) · [Design](data/design.csv)

> Inspect the original count matrix. Can I estimate treated versus control after adjusting for batch? Audit the matrix if a contrast is ineligible.

## Run the MCP walkthrough

Install the locked environment and use the patched SQLite runtime. Run these
commands from the repository root. Choose a new output directory on each run.
[Installation](../../docs/installation.md)

```sh
repo="$(pwd -P)"
"$repo/.venv/bin/python" "$repo/examples/run_rna_demo.py" bulk \
  --output "$repo/results/bulk-mcp-demo"
```

The script uses the real STDIO `devbench mcp` server and saves the requests and
responses in `trace.json`. Here is the observed call sequence.

```text
inspect_inputs                 counts.csv and design.csv
register_investigation_input   counts.csv (count_1_raw_counts) and design.csv (metadata_only)
check_answerability            refused · E_ABSTAIN · rank 2 of 3 (confounded condition & batch)
freeze_analysis_plan           matrix_audit · immutable plan ID & SHA-256
submit_reviewed_run            queued/running · run ID returned (tier1_curated)
get_run_status                 completed
get_run_receipt                L1_execution_verified · 6 genes · 6 observations · replay bundle SHA-256
```

## Result

The `~ condition + batch` design cannot identify the condition effect separately
from the batch effect (rank 2 of 3; `condition` and `batch` are confounded). The
differential-expression contrast is refused at `E_ABSTAIN`. The diagnostic
`matrix_audit` runs under its own frozen plan (`tier1_curated`) and retains an
`L1_execution_verified` receipt for six genes across six observations. The audit
describes the matrix, so it leaves the treatment effect unresolved.

| Observed result | Value |
| --- | --- |
| Bulk contrast | `refused` (`E_ABSTAIN`) |
| Design diagnostics | Rank `2` of `3`; confounded terms: `condition`, `batch`; 3 donors per arm |
| Matrix audit | `completed` (`L1_execution_verified`) |
| Audited matrix | `6` genes × `6` observations |
| Retained evidence | Execution receipt and SHA-256 replay bundle |

This diagnostic run returned no figure preview.
