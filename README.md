<div align="center">

# DevHarness

**A review-gated MCP control plane, Ed25519 custody ledger, and offline Companion Studio for trustworthy AI-assisted RNA-seq.**

Give Codex, Claude Code, Cursor, or any STDIO MCP client bounded tools to inspect local expression data, audit experimental design and biological units, freeze immutable analysis plans, and verify SHA-256 execution receipts.

[![CI](https://img.shields.io/github/actions/workflow/status/Vajraaaang/bio-agent-harness/ci.yml?branch=main&style=flat-square&label=CI&labelColor=0a0a0a)](https://github.com/Vajraaaang/bio-agent-harness/actions/workflows/ci.yml)
[![Python 3.13+](https://img.shields.io/badge/Python-3.13%2B-262626?style=flat-square&labelColor=0a0a0a)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/License-MIT-262626?style=flat-square&labelColor=0a0a0a)](LICENSE)
[![Scope: Research Only](https://img.shields.io/badge/Scope-Computational%20Research-525252?style=flat-square&labelColor=0a0a0a)](AGENTS.md)

[Quickstart](#quickstart) · [Capabilities](#capabilities) · [Kernels](#kernels) · [MCP Tools](#mcp-tools) · [Architecture](#architecture) · [Companion Studio](#companion-studio) · [Evaluation](#evaluation) · [Structure](#repository-structure) · [Examples](examples/README.md)

<br />

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/harness-lifecycle-dark.svg" />
  <img alt="Animated DevHarness V2 lifecycle showing E0 Intake, E1 Design Audit, E2 Multistep Transforms, E3/E4 Critic Gate, Backtrack and Fork via branch_manage, E5 Sign-Off, and E6 Custody-Sealed Report" src="docs/assets/harness-lifecycle-light.svg" width="100%" />
</picture>

</div>

---

## Quickstart

**1. Install** — Provision the Python 3.13 environment with `uv`:

```sh
uv sync --extra dev --python 3.13
```

**2. Initialize a workspace & Ed25519 trust store** — Set an immutable classification policy (`public_only` or `private_offline`) in `.devharness-policy.json`:

```sh
workspace="$(pwd -P)/results/mcp-quickstart"
uv run devharness init --workspace "$workspace" --mode public_only

# Generate Ed25519 keypairs for dual-signer confirmatory approvals (author + reviewer)
uv run devharness approve keygen --out "$workspace/.keys/author.pem"
uv run devharness approve trust-add --workspace "$workspace" \
  --key-id k-author --signer-id dr-author --role author \
  --public-key "$workspace/.keys/author.pem.pub"
```

**3. Connect an MCP client** — Register the workspace-scoped STDIO server in a `public_only` workspace (`devharness mcp` refuses `private_offline` workspaces):

```sh
codex mcp add devharness -- "$(pwd -P)/.venv/bin/devharness" mcp --workspace "$workspace"
```

**4. Private or clinical data** — Never attach `devharness mcp` to private workspaces. Initialize with `--mode private_offline` and open the offline loopback workbench:

```sh
uv run devharness studio --workspace "$priv_workspace"
```

---

## Capabilities

- **4-Class `COUNT-1` Measurement Ancestry (`bio/measurement.py`)** — Audits matrix lineage back to raw nonnegative integer counts (`raw_integer_counts`, `length_scaled_expected_counts` with `effective_lengths`, `ambient_adjusted_counts`, `continuous_normalized`), auto-discovers H5AD `layers/counts` and Zarr/MatrixMarket/chunked CSV/Parquet inputs, and refuses relabeled transformed descendants.
- **Design Rank & Biological-Unit Gates (`bio/design.py`)** — Parses formulas strictly without `eval()`, distinguishes donor/subject biological units from repeated cells or technical lanes, rejects confounded designs and unestimable contrasts into `E_ABSTAIN`, and checks raw and RMS-standardized condition numbers (`cond <= 1000`).
- **Epistemic Investigation Graph (`E0`–`E6`, `E_ABSTAIN`) & Backtracking** — Stores branches (with explicit backtrack/retirement via `branch_manage`), aims, plans, Ed25519 dual-signer approvals, runs, critic reviews, and compute/claim dependencies in a chained-SHA-256 SQLite WAL ledger with BFS transitive invalidation.
- **Outcome-Blind Critic & Falsification Probes (`bio/critic.py`, `bio/probes.py`)** — Evaluates `FP-LODO`, `FP-AMBIENT`, `FP-DEPTH`, `FP-COMP`, and `FP-NULL`, cross-aim joint multiplicity (`BH`, `BY`, `holm`, `stageR_OFDR`), read-only literature links (`claim`-only edges), and `L3` external cohort corroboration over intersected gene universes.
- **Unified OCI Isolation (`runtime/oci.py`)** — Runs exploratory inline Python code (`exploratory_run`) inside Docker or rootless Podman using the pinned `python-science` image (`--network none`, read-only rootfs, custom `SCMP_ACT_ERRNO` seccomp profile, kernel `/outputs` quotas, UID 65534, zero non-OCI fallbacks), staging `/inputs/manifest.json` + verified derived artifacts and harvesting CSV/Parquet/H5AD + validated `*.plotly.json` outputs with full lineage.
- **Interactive Plotly & Deterministic Publication Figures (`bio/viz/`)** — Renders all 13 `ChartType`s (`volcano`, `ma`, `violin_kde`, `umap_scatter`, `spatial_scatter`, `dotplot`, `heatmap`, `forest_ci`, `line`, `bar`, `grouped_bar`, `scatter`, `box`) deterministically to validated interactive Plotly JSON specs (with rich hover tooltips and trimmed modebar) plus SVG, PDF, and PNG (`>= 640px`), all stamped with `EpistemicPlotHeader` disclosures and SHA-256 `.provenance.json` sidecars.

---

## Kernels

DevHarness V2 registers **11 Tier 1 Python kernels** (`devharness kernels`), backed by pinned-key multi-seed Ed25519 calibration manifests (`src/devharness/bio/calibration/manifests.json`), while exploratory Python scripts run isolated via `exploratory_run` inside the pinned `python-science` OCI container:

| Kernel ID | Purpose | Calibration Status |
| --- | --- | --- |
| `bulk_de` | Bulk negative-binomial LRT / Wald differential expression (spike-in RLE, library offsets, ridge separation fit) | `calibrated_L2` |
| `scrna_pseudobulk_dreamlet` | Donor-level sparse pseudobulk DE with covariate adjustment and LODO fits | `calibrated_L2` |
| `matrix_audit` | 4-class `COUNT-1` ancestry and design answerability preflight | `uncalibrated_L1` |
| `dataset_transform` | Multistep `qc_filter`, `merge_cohorts`, and `normalize_log1p` with sticky `COUNT-1` lineage | `uncalibrated_L1` |
| `pseudobulk_aggregate` | Count-preserving donor pseudobulk H5AD + metadata + donor-by-cell-type cell counts table | `uncalibrated_L1` |
| `scrna_nb_countsplit` | Sparse Negative-Binomial count splitting with preserved `obs`/`var` metadata and cross-fold correlation diagnostics | `uncalibrated_L1` |
| `spatial_svg` | Section/component-aware tissue graphs, Moran's I, and multiplicative CLR SVG | `uncalibrated_L1` |
| `scrna_ccc` | Dual L&R percentage gating (`sqrt(L * R)`) cell-cell communication with double-norm guard | `uncalibrated_L1` |
| `scrna_propeller` | Donor-level cell-type compositional testing (`logit` / `asin` variance stabilization) | `uncalibrated_L1` |
| `meta_analysis` | Random-effects REML + Hartung-Knapp-Sidik-Jonkman (HKSJ) pooling | `uncalibrated_L1` |
| `pathways_ulm` | Univariate linear model (ULM) transcription factor / pathway activity inference | `uncalibrated_L1` |

---

## MCP Tools

`devharness mcp` serves **18 typed tools** (`tools/list <= 25 KiB`) with strict `additionalProperties: False` schemas, structured `clinical_release_allowed: false` outputs, and read-only annotations:

| Stage | Tools | Role |
| --- | --- | --- |
| **Workspace, Branching & Intake** | `workspace_status`, `session_open`, `session_state`, `branch_manage`, `intake_inspect`, `design_audit`, `kernel_catalog` | Inspect policy/ledger/DAG, resume sessions, create/backtrack/retire branches, verify `COUNT-1`, audit design rank, inspect kernel calibration |
| **Freeze & Execution** | `plan_freeze`, `kernel_run`, `exploratory_run`, `job_status`, `run_receipt` | Freeze immutable `plan_sha256`, chain multistep Tier 1 or OCI Tier 2 runs (`parent_run_id`, `step_name`), monitor jobs, verify SHA-256 receipts |
| **Epistemic, Review & Viz** | `aim_propose`, `aim_transition`, `query_table`, `plot_render`, `critic_review`, `literature_search` | Propose `E0` aims, enforce dual-signer Ed25519 `E5` gates, paginate tables (`<= 100` rows), export interactive Plotly + PNG plots, run critic probes & `L3` corroboration |

Eight modular research skills in [`skills/`](skills/) (mirrored identically in [`.agents/skills/`](.agents/skills/) and [`integrations/codex/devharness/skills/`](integrations/codex/devharness/skills/)) guide MCP clients through `E0`–`E6` workflows and private-data handoffs.

---

## Architecture

Strict 4-layer acyclic package layout under [`src/devharness/`](src/devharness/README.md) (`0` circular SCCs, `0` upward imports):

1. [`custody`](src/devharness/custody/README.md) — canonical finite JSON, chained WAL SQLite ledger (`clinical_release_allowed = 0` check + immutability triggers), SHA-256 `ExecutionDAG`, Ed25519 trust store & dual approvals, epistemic state machine (`E0`–`E6`, `E_ABSTAIN`), loopback bootstrap handoff, immutable workspace policy.
2. [`bio`](src/devharness/bio/README.md) — `COUNT-1` ancestry, non-eval formula parser & rank/donor audits, 11 statistical & transformation kernels, pinned Ed25519 calibration verifier, falsification probes, outcome-blind critic + `L3` corroboration, chunked H5AD/Zarr/Parquet storage, `PlotSpecV2` + interactive Plotly builder & deterministic Matplotlib exporter.
3. [`runtime`](src/devharness/runtime/README.md) — mutually exclusive daemon mode lock (`flock`), Docker and rootless Podman OCI runner + custom seccomp profile + inspect verifier, frozen-plan `RuntimeExecutor` with multistep DAG parent chaining, `/inputs/manifest.json` staging, and validated `*.plotly.json` harvesting, `JobSupervisor` with SSE bus and subprocess cancellation.
4. [`interfaces`](src/devharness/interfaces/README.md) — `devharness` CLI, 18-tool STDIO MCP control plane (`mcp_server.py`), privacy/path scrubber, bounded literature proxy, loopback Companion Studio Starlette/Uvicorn server (`studio_api.py`), shared `WorkspaceKernelService`, and built `studio_static/` React + offline Plotly.js bundle (built from [`studio-web/`](studio-web/README.md)).

---

## Companion Studio

`devharness studio` binds strictly to loopback (`127.0.0.1` / `localhost` / `[::1]`) and opens directly into the report-first Companion Research Studio view (`/?session_id=<sid>&view=overview` across `Overview` · `Findings` · `Workflows` · `Figures` · `Code` · `Evidence`):

- **Dual Workspace Support (`public_only` Read-Only vs. `private_offline` Interactive):** Auto-enables read-only report mode (`--read-only`) on `public_only` workspaces (opening custody ledgers read-only with `PRAGMA query_only = ON` and blocking mutations with `403 READ_ONLY_STUDIO`) while running full offline interactive workflows on `private_offline` workspaces.
- **Hardened Loopback Auth & CSP:** Prints a **30-second single-use bootstrap code** (`POST /api/bootstrap` -> HttpOnly `SameSite=Strict` origin-scoped session cookie; zero tokens in URL fragments or CLI arguments), enforces non-eval strict nonce CSP (`style-src 'self'; style-src-attr 'unsafe-inline'; object-src 'none'`), cross-port `Origin` rejection, and `413` streaming upload caps.
- **Custody-Verified Report, Figures & Package Export:** Serves structured ledger-verified summaries (`GET /api/sessions/{sid}/report`), SHA-256-verified figure assets (`GET /api/sessions/{sid}/figures/{aid}` with sandboxed CSP on SVG/PDF), deterministic `Print / Save PDF`, `Match Codex` / `Dark` / `Light` appearance switching, and verified research archive downloads (`GET /api/sessions/{sid}/package.zip` with `MANIFEST.json` + `SHA256SUMS.json`).
- **Interactive Findings, Animated Lifecycle & Workflows:** Streams Arrow IPC, volcano columns, server-paginated results, and `100k+` embedding coordinates (`/api/sessions/{sid}/embedding/{aid}`) rendered with ECharts, TanStack Table, and Deck.gl (`Canvas2D` fallback), pairs with an interactive animated stages & `branch_manage` backtracking diagram across Overview, Workflows, and bootstrap views, and supports live SSE updates and `private_offline` plan/run/review/transition endpoints.

---

## Evaluation

- **Independent Benchmark & Trap Suite ([`evals/`](evals/README.md))** — Tests pseudoreplication refusal, confounded batch+arm -> `E_ABSTAIN`, transformed-as-counts `COUNT-1` refusal, fabricated/NaN stats refusal, calibrated bulk & scRNA power/FDR (`min_power >= 0.70`, `max_fdr <= 0.12`), live STDIO MCP governance end-to-end (`grade_mcp_stdio_governance_e2e`), real public SEQC bulk counts (`ERCC` correlation + held-out Subgroup B null `FPR <= 0.08`), and real mouse E9.5/E10.5 scRNA motor-neuron pseudobulk DE with `chemistry` + `sequencer` covariates.
- **Evidence Boundaries (`L1`–`L3`)** — `L1` establishes execution & custody; `L2` requires pinned Ed25519 calibration (`bulk_de`, `scrna_pseudobulk_dreamlet`); `L3` requires independent external-cohort corroboration; **`L4` is structurally unrepresentable and `clinical_release_allowed = false` permanently.**

---

## Repository Structure

| Directory | Purpose |
| --- | --- |
| [`src/`](src/README.md) | Core Python 3.13 package (`devharness`) enforcing the 4-layer acyclic architecture (`custody` -> `bio` -> `runtime` -> `interfaces`) |
| [`studio-web/`](studio-web/README.md) | React, Vite, Tailwind, ECharts, Deck.gl, and offline Plotly frontend compiled into `src/devharness/interfaces/studio_static/` |
| [`skills/`](skills/README.md) | Canonical 8 modular RNA-seq agent skills (`E0`–`E6`, privacy handoff) and `skills/AGENTS.md` |
| [`.agents/`](.agents/README.md) | Byte-identical mirror of `skills/` at `.agents/skills/` for standard agent skill discovery |
| [`integrations/`](integrations/README.md) | Client plugins, including the Codex plugin and its mirrored skill bundle (`integrations/codex/devharness/`) |
| [`containers/`](containers/README.md) | Digest-pinned, non-root `python-science` OCI container build definition and multi-arch lockfiles |
| [`evals/`](evals/README.md) | Independent adversarial trap checks, calibrated bulk/scRNA graders, STDIO MCP E2E grader, and real-cohort hooks |
| [`examples/`](examples/README.md) | Runnable bulk and single-cell RNA-seq walkthroughs driven strictly over STDIO MCP |
| [`tests/`](tests/README.md) | Unit, architecture, security, MCP conformance, Studio API/Playwright, and live OCI test suites |
| [`docs/`](docs/README.md) | Light and dark animated DevHarness V2 lifecycle SVG assets embedded in documentation |
| [`.github/`](.github/README.md) | GitHub Actions CI workflows for Studio builds, Tier 1 Python/browser gates, and scheduled Tier 2 OCI checks |

---

## License & Scope

DevHarness is built strictly for **computational RNA-seq research**. Original code is [MIT licensed](LICENSE); see [NOTICE.md](NOTICE.md) for third-party notices.
