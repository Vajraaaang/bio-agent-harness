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
  "$repo/tests/test_mcp_13_tool_control_plane.py"
```

| Check | What is observed |
| --- | --- |
| Replication and answerability gates | Fixtures vary biological units, measurements, and design rank and assert the corresponding `E0`–`E_ABSTAIN` outcome. |
| Solver routing and calibration | Bulk and pseudobulk solver routing verifies container/local parity, `COUNT-1` custody, and dispersion estimation. |
| Spatial & domain analysis | Section-aware spatial variance, neighbor graphs, and deconvolution contracts under synthetic ground truth. |
| 13-tool MCP control plane | STDIO daemon runs verify admission, aim revisions, plan freezing, human approval gating, and SHA-256 receipts. |

[GitHub Actions](https://github.com/Vajraaaang/bio-agent-harness/actions/workflows/ci.yml) runs the portable software suite on macOS and Linux. For worked demonstrations, see the [bulk](../examples/bulk-rnaseq/README.md) and [single-cell](../examples/single-cell-rnaseq/README.md) walkthroughs.

## Evidence scope

The table describes software contracts. A matched live-agent comparison needs
its own completed runs, reference outcomes, and frozen comparison criteria.
Method qualification needs independent calibration and comparator evidence on
the claimed data and design scope (`clinical_release_allowed = false`). A
hash-verified receipt records execution evidence and supports later inspection.

Key audits and validation suites recorded in the repository:

- [RNA capability audit](audits/2026-11-23-rna-capabilities/README.md) · [Execution release gate](audits/2026-11-23-rna-capabilities/execution-release-gate.md)
- [edgeR ablation & parity audit](audits/2026-11-26-m0-edger-ablation/README.md) · [ClusterDE planted verification](audits/2026-11-27-m2-2/verification.md)
- [Research agent implementation status](specs/rna-research-agent/STATUS.md)
- Domain validation archives: [M1-3](../validation/m1-3/verification.md) · [M2-3](../validation/m2-3/verification.md) · [M2-4](../validation/m2-4/verification.md) · [M4-1](../validation/m4-1/README.md) · [M4-2](../validation/m4-2/README.md)

The detailed protocol defines phase and evidence requirements. The earlier
documentation snapshot preserves historical experimental reports.
[Evaluation protocol](agentic-rna-v24-evaluation-protocol.md) · [Documentation archive](https://github.com/Vajraaaang/bio-agent-harness/tree/ad1d74724e1e4d12a3c0fe6840e6521bd34a445b/docs)
