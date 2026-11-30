<div align="center">

# DevHarness

**A review-gated MCP control plane and local workbench for AI-assisted RNA-seq.**

Give Codex, Claude Code, Cursor, or any STDIO MCP client bounded tools to inspect local expression data, audit experimental design and biological units, freeze immutable analysis plans, and verify SHA-256 execution receipts.

[![CI](https://img.shields.io/github/actions/workflow/status/Vajraaaang/bio-agent-harness/ci.yml?branch=main&style=flat-square&label=CI&labelColor=0a0a0a)](https://github.com/Vajraaaang/bio-agent-harness/actions/workflows/ci.yml)
[![Python 3.13+](https://img.shields.io/badge/Python-3.13%2B-262626?style=flat-square&labelColor=0a0a0a)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/License-MIT-262626?style=flat-square&labelColor=0a0a0a)](LICENSE)
[![Scope: Research Only](https://img.shields.io/badge/Scope-Computational%20Research-525252?style=flat-square&labelColor=0a0a0a)](AGENTS.md)

[Quickstart](#quickstart) · [Capabilities](#capabilities) · [Workflows](#workflows) · [MCP Tools](#mcp-tools) · [Architecture](#architecture) · [Evaluation](#evaluation) · [PBMC Case Study](examples/single-cell-rnaseq/README.md) · [Studio Demo](https://vajraaaang.github.io/bio-agent-harness/)

<br />

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/workflow-map-dark.gif" />
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/workflow-map.gif" />
  <img alt="Epistemic Investigation Graph (E0 Scope through E6 Multi-Aim Synthesis) showing E1 Custody & Vault, dual E2 Exploratory and E4 Benchmark lanes, Critic Gate 1, E5 Confirmatory fit, E3 Falsification probes, Critic Gate 2, E_ABSTAIN hold branch, and SQLite WAL atomic transitive invalidation loop." src="docs/assets/workflow-map.gif" width="100%" />
</picture>

<sub>Static maps: [Light PNG](docs/assets/workflow-map.png) · [Dark PNG](docs/assets/workflow-map-dark.png)</sub>

</div>

---

## Quickstart

**1. Install** — Provision the locked Python 3.13 environment (`uv`-managed SQLite ≥ 3.51.3 for scientific WAL) on native macOS or Linux. See [Installation](docs/installation.md) for runtime and container details.

```sh
uv sync --locked --extra dev --python-preference only-managed
```

**2. Connect an MCP client** — Register the workspace-scoped STDIO server in Codex (or install the [Codex plugin](docs/quickstart.md#install-the-codex-plugin) with eight modular RNA research skills). Claude Code, Cursor, and generic STDIO clients use the same server command; see [Client setup](docs/quickstart.md).

```sh
repo="$(pwd -P)"
input_root="$repo/examples/bulk-rnaseq/data"
workspace="$repo/results/mcp-quickstart"
mkdir -p "$workspace"

codex mcp add devharness -- "$repo/.venv/bin/devbench" mcp \
  --input-root "$input_root" --workspace "$workspace" --no-auto-browser
```

**3. Run your first investigation** — Pass the absolute paths to `counts.csv` and `design.csv` in your client:

> Use DevHarness to inspect these files. The synthetic study has distinct donors identified by `donor_id`. Check whether treated versus control is estimable with `~ condition + batch`. If the contrast is blocked, explain why and run a descriptive audit of the original counts.

See the [bulk walkthrough](examples/bulk-rnaseq/README.md) for the expected design refusal and matrix-audit receipt, or the [Kang PBMC single-cell walkthrough](examples/single-cell-rnaseq/README.md) for a worked multi-donor plan revision.

---

## Capabilities

- **Design, Unit & `COUNT-1` Gates (`A0`–`A2`)** — Audits measurement ancestry back to nonnegative integer counts, distinguishes donors/subjects from repeated cells or technical captures, verifies full-rank estimable contrasts before model fitting, and issues structured `E_ABSTAIN` holds when evidence is missing.
- **Epistemic Investigation Graph (`E0`–`E6`)** — Tracks aims, branches, and dependencies in a SQLite WAL ledger with atomic transitive invalidation, frozen `E4` method benchmarks, post-fit falsification probes (`FP-LODO`, `FP-DEPTH`, `FP-AMBIENT`, `FP-COMP`, `FP-NULL`), cross-aim joint multiplicity (`BH`, `BY`, `Holm`, `stageR_OFDR`), read-only literature retraction checks, and a 3-layer Non-Author Critic.
- **Dual-Lane Execution & Custody** — Routes across **59 registered Tier 1 kernels** or a **Tier 2** offline exploratory Python/R sandbox over Docker, rootless Podman, or HPC Apptainer (`--network none`), with out-of-core H5AD/Zarr/`SpatialData`/`TileDB-SOMA` streaming and SHA-256 content-addressed receipts.
- **Verified Scientific Visualization & Reporting** — Ships **87 ledger-bound RNA-seq plot capabilities** across all domains (`A0`–`A3`, `B1`–`B12`, `C1`–`C2`, `B_OPEN`) with colorblind-safe Okabe–Ito and Crameri v8.0 palettes, strict finite JSON (`allow_nan=False`), epistemic/custody badges (`COUNT-1`, `L1`–`L3`, exploratory vs. confirmatory), paired `plot_sidecar.json` + static figures across all 59 Tier 1 MCP kernels, offline `plotly-strict` v4.3.0 HTML reports, nonce-CSP Companion Studio rendering, and Thesis Package v2 exports.
- **Private-Data Isolation** — Keeps `private` and `unclassified` investigations confined to the local offline Workbench/Studio (`--offline-only`) with opaque handles, fail-closed MCP plot/sidecar redaction, and zero external model disclosure.

---

## Workflows

DevHarness exposes **59 registered Tier 1 kernels** across upstream intake, bulk, single-cell, long-read, multimodal, eQTL/ASE, meta-analysis, perturbation, and spatial transcriptomics:

| Domain | Registered Scope | Starting Point |
| --- | --- | --- |
| **Upstream & Custody (`A0`–`A2`)** | `matrix_audit`, `donor_forensics`, ambient decontamination (`CellBender`, `SoupX`, `DecontX`), doublets, droplet QC, offline `nf-core/rnaseq` & `nf-core/scrnaseq` | Raw reads/manifests or unfiltered/filtered count matrices with capture and donor declarations |
| **Bulk & Prediction (`B1`, `B3`, `B4`, `B12`)** | Regime-routed bulk DE (`edgeR v4`, `limma-voom`, `DESeq2`), continuous contrasts, `bulk_dtu` & `LeafCutter` splicing, `bulk_deconvolution`, `phenotype_prediction` | Replicated count matrices and design metadata, or donor-linked outcomes with locked partitions |
| **Single-Cell Core (`B1`–`B3`, `B7`)** | Qualified integration (`scib-metrics`, cross-species), reference annotation, `ClusterDE`/`CADET`/count-splitting, donor pseudobulk (`dreamlet`, `NEBULA`, `lemur`), `miloR` DA, `scCODA`/`propeller` | Accepted QC selection, donor identities, cell-type labels, and compatible representations |
| **Programs & Perturbations (`B5`, `B6`, `B9`, `B10`)** | Donor trajectories (`CellRank 2`, `Lamian`, `condiments`, `tradeSeq`, `Palantir`), `CAMERA`/`decoupler`/`SCENIC+`, `LIANA`/`MultiNicheNet`, `SCEPTRE`/`Mixscape`/`CINEMA-OT` | Verified upstream fits, mapped gene/ligand–receptor universes, and replicated control groups |
| **Spatial (`B8`)** | `SpatialData` v0.8+ intake, tissue-mask graphs, depth-conditioned `SPARK-X` / `nnSVG`, `Banksy`, `RCTD`, `Giotto` | Expression matrices with physical coordinates, tissue masks, donor IDs, and section IDs |
| **Long-Read, Multimodal, Genetics & Meta (`A3`, `B4×A3`, `B11`, `C1`–`C2`)** | `SQANTI3` long-read isoforms, `MuData` multimodal & `Scirpy` immune repertoire, `tensorQTL`/`WASP2` ASE & matched-normal somatic RNA, REML+HKSJ meta-analysis, frozen-criteria method benchmarking | Verified long-read/multimodal/genotype inputs or donor-level cohort summaries with explicit reference universes |

Exact prerequisites, parameter schemas, and review points are documented in [Workflows](docs/capabilities.md) and [MCP Tools](docs/mcp-tools.md).

---

## MCP Tools

`devbench mcp` attaches a STDIO client to the workspace daemon and exposes **13 typed tools** with JSON `outputSchema` and explicit read-only annotations:

| Stage | Tools | Role |
| --- | --- | --- |
| **Inspection & Custody** | `inspect_runtime_capabilities`, `inspect_inputs`, `register_investigation_input`, `check_answerability`, `list_kernels_and_methods`, `list_investigation_state` | Probe local runtimes/images, inspect bounded inputs, register digest-bound files, verify design estimability, and resume sessions |
| **Planning & Review** | `manage_research_aim`, `freeze_analysis_plan`, `submit_reviewed_run`, `cancel_run` | Maintain epistemic aims/branches, request Critic review or joint multiplicity, freeze exact plan digests, and submit or cancel runs |
| **Verification & Readback** | `get_run_status`, `get_run_receipt`, `query_artifact_table` | Poll run completion, verify SHA-256 terminal receipts and plot bindings, and paginate bounded artifact tables (`<= 200` rows/call) |

Eight modular agent skills in [`.agents/skills/`](.agents/skills/) (`rna-research-core`, `scrna-snrna-qc-integration`, `pseudobulk-and-de`, `composition-and-da`, `trajectory-and-programs`, `spatial-and-ccc`, `method-benchmarking-and-critic`, and `private-data-studio`) guide Codex, Claude Code, and Cursor through the `E0`–`E6` protocol. See [MCP Tool Reference](docs/mcp-tools.md) for payload examples.

---

## Architecture

A workspace-scoped daemon (`devbench daemon`) coordinates SQLite WAL investigation state, bounded input projections, worker pools, and container isolation across both the STDIO MCP shim (`devbench mcp`) and the local loopback Workbench (`devbench workbench` / `devbench approve`). Every frozen plan receives an immutable `plan_sha256` bound to its inputs, parameters, and runtime image before execution. See [Architecture and trust boundaries](docs/architecture.md) for the full execution flow.

---

## Evaluation

- **DevBench Harness** — Evaluates AI agents across matched **baseline**, **optional-tool**, and **enforced-tool** conditions against synthetic and public transcriptomics tasks with deterministic biological/mathematical graders (`src/devbench_engine/`). See [Evaluation](docs/evaluation.md).
- **Visualization Verification** — Binds all 87 plot capabilities to a byte-for-byte reproducible verification ledger (`src/devbench/analysis/assets/scientific-plot-verification.json`) and validates strict-Plotly v4.3.0 compatibility, sidecar numeric parity, privacy redaction, and live nonce-CSP rendering via a 4-tier E2E + headless Chromium Playwright suite (`tests/e2e_plots/`).
- **Evidence Boundaries (`L1`–`L4`)** — Tier 1 CI verifies `L1` software contracts, custody, and privacy boundaries on macOS and Linux. `L2` calibration applies only to explicitly benchmarked regimes (such as paired bulk DE routing and depth-conditioned `SPARK-X` at 18/1,200 complete-null studies, Clopper–Pearson UCB 0.0262 ≤ 0.075), while bulk DTU engines remain `uncalibrated_L1` and external `L3` evaluation remains pending. **Clinical use is permanently out of scope (`clinical_release_allowed = false`).** See [Evaluation](docs/evaluation.md).

---

## License & Scope

DevHarness is built strictly for **computational RNA-seq research**. Original code is [MIT licensed](LICENSE); see [NOTICE.md](NOTICE.md) for third-party data and reference terms.
