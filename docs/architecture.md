# Architecture and trust boundaries

DevHarness connects a client’s RNA-seq request to a workspace-scoped daemon, an **Epistemic Investigation Graph (`E0`–`E6` + `E_ABSTAIN`)**, and a digest-pinned container/local Workbench runtime.

```mermaid
flowchart LR
    agent["STDIO MCP Client"] --> shim["devbench mcp (13 tools)"]
    shim --> daemon["Workspace Daemon (SQLite WAL)"]
    files["Read-only Input Root"] --> e1["E0/E1 Inspect & Admit"]
    daemon --> e1
    e1 --> gate{"Answerability & Custody"}
    gate -->|"Hold / missing units"| abstain["E_ABSTAIN"]
    gate -->|"Admissible route"| lanes["E2 Exploratory & E4 Benchmark"]
    lanes --> freeze["Freeze Immutable Plan (SHA-256)"]
    freeze --> review["Critic Gate 1 & Approval"]
    studio["devbench approve / Workbench"] --> review
    review --> worker["ContainerBackend / Tier 1 & Tier 2"]
    worker --> e5["E5 Fit + E3 Probes (LODO/DEPTH/AMBIENT/COMP/NULL)"]
    e5 --> synth["Critic Gate 2 & E6 Joint Multiplicity + Literature"]
    synth --> ledger["SHA-256 Execution DAG & Replay Bundle"]
    ledger -->|"Aim or data change"| inv["Transitive Invalidation Loop"]
    inv -.-> e1
```

1. **Scope & Admit (`E0`–`E1`).** Inspect files out-of-core (`inspect_inputs`), admit artifacts with `register_investigation_input`, bind explicit `COUNT-1` / provenance declarations, and separate confirmatory vs. held-out partitions.
2. **Check Answerability (`E2` / `E_ABSTAIN`).** Evaluate question, biological units, design rank, and method assumptions (`check_answerability`). Confounded or rank-deficient contrasts halt in `E_ABSTAIN`.
3. **Explore, Benchmark & Freeze (`E2`–`E4`).** Record aims (`manage_research_aim`), compare candidate methods on frozen `E4` criteria (`benchmark_protocol`), and lock input digests, parameters, runtime pins, and scripts in `freeze_analysis_plan`.
4. **Critic Gate 1 & Execution Admission (`submit_reviewed_run`).** Routes requiring human sign-off hold for `devbench approve` or the offline `devbench workbench` Studio. Admitted runs execute through `ContainerBackend` (Docker, Podman, or Apptainer) or curated local kernels with read-only inputs.
5. **Falsification & Synthesis (`E3`, `E5`–`E6`).** Run post-fit falsification probes (`FP-LODO`, `FP-DEPTH`, `FP-AMBIENT`, `FP-COMP`, `FP-NULL`), cross-aim joint multiplicity (`BH`, `BY`, `Holm`, `stageR_OFDR`), read-only literature retraction checks, and 3-layer Non-Author Critic audit (`Gate 2`).
6. **Verify & Transitive Invalidation.** Read bounded summaries (`get_run_receipt`, `query_artifact_table`) and verify SHA-256 receipts/replay bundles. Revising an upstream aim, input, or plan in SQLite WAL atomically invalidates dependent downstream nodes while preserving full audit history.

| Layer | Source |
| --- | --- |
| STDIO control plane & workspace daemon | [MCP server](../src/devbench/mcp/server.py) · [Workspace daemon](../src/devbench/daemon/server.py) |
| Epistemic graph & SQLite WAL custody | [Epistemic graph](../src/devbench/engine/epistemic_graph.py) · [Scientific authority](../src/devbench/engine/scientific_authority.py) |
| Measurement requirements & design | [Answerability registry](../src/devbench/core/rna_answerability.py) · [Contrast design](../src/devbench/core/contrast_design.py) |
| Curated kernels & container runtime | [Kernel registry](../src/devbench/mcp/registry.py) · [Container backend](../src/devbench/engine/container_backend.py) |
| Probes, critic, multiplicity & literature | [Non-author critic](../src/devbench/mcp/critic.py) · [Probes](../src/devbench/mcp/probes.py) · [Joint multiplicity](../src/devbench/mcp/joint_multiplicity.py) · [Literature broker](../src/devbench/mcp/literature.py) |
| Local Workbench & replay custody | [Workbench service](../src/devbench/platform/workbench_ui.py) · [Package replay](../src/devbench/mcp/package_replay.py) · [Replay verification](../src/devbench/analysis/thesis_replay.py) |

Input classification and workspace custody govern what the MCP server can
disclose (`clinical_release_allowed = false` permanently). Private and clinical
data remain offline on local Workbench/daemon routes. Server-side verification
establishes artifact and SHA-256 execution-DAG integrity; scientific review
evaluates design, assumptions, and claim ceilings. [Evaluation](evaluation.md)
