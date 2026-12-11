<div align="center">

# DevHarness

**A review-gated MCP control plane, Ed25519 custody ledger, and offline Companion Studio for trustworthy AI-assisted RNA-seq.**

Give Codex, Claude Code, Cursor, or any STDIO MCP client deterministic gates to audit sticky `COUNT-1` measurement ancestry and biological-unit rank, enforce branch isolation, atomic backtracking, forking-paths/data-peeking accounting, cross-branch comparison, content-addressed cache-resume, and failure-memory checkpoint recovery, freeze immutable `plan_sha256` contracts, isolate exploratory Python in hardened OCI containers, and verify streaming SHA-256 execution receipts.

[![CI](https://img.shields.io/github/actions/workflow/status/Vajraaaang/bio-agent-harness/ci.yml?branch=main&style=flat-square&label=CI&labelColor=0a0a0a)](https://github.com/Vajraaaang/bio-agent-harness/actions/workflows/ci.yml)
[![Python 3.13+](https://img.shields.io/badge/Python-3.13%2B-262626?style=flat-square&labelColor=0a0a0a)](pyproject.toml)
[![License: MIT](https://img.shields.io/badge/License-MIT-262626?style=flat-square&labelColor=0a0a0a)](LICENSE)
[![Scope: Research Only](https://img.shields.io/badge/Scope-Computational%20Research-525252?style=flat-square&labelColor=0a0a0a)](AGENTS.md)

[Why DevHarness](#why-devharness) · [Quickstart](#quickstart) · [Kernels & Calibration](#kernels--pinned-calibration) · [MCP Control Plane](#mcp-control-plane--skills) · [Companion Studio](#companion-research-studio) · [Evals & Rigor](#adversarial-evals--engineering-rigor) · [Architecture](#architecture) · [Structure](#repository-structure)

<br />

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/workflow-map-g8-dark.gif" />
  <source media="(prefers-color-scheme: light)" srcset="docs/assets/workflow-map-g8.gif" />
  <img alt="Animated DevHarness V2 Epistemic and Custody Architecture diagram across 18 MCP tools, a 14-table SQLite WAL ledger, Ed25519 signatures, a SHA-256 DAG, and G1-G8 branching controls: E0 Scope and E1 Intake & Custody (4-class sticky COUNT-1, intake_inspect, dataset_transform, pseudobulk_aggregate, scrna_nb_countsplit fold_1/fold_2) feed dual E2 Exploratory (Tier 2 OCI, --network none, L1 only, tracked by G5) and E4 Pre-Frozen Plan (immutable plan_sha256, pinned L2 calibration) lanes or hard-refuse to E_ABSTAIN; GATE 1 Outcome-blind Design Critic gates dual-signer Ed25519 E5 Confirmatory execution (11 kernels), E3 Post-Fit Falsification probes (FP-LODO, FP-DEPTH, FP-NULL, FP-AMBIENT, FP-COMP), GATE 2 Claim Critic (Probes + G5 + L3), and E6 Sealed Synthesis (BH, BY, Holm, stageR, package.zip, L3 max, L4 blocked), with a WAL + BFS INVALIDATION + G8 CHECKPOINT backtrack loop to E0/E1. Bottom 2x2 engine panels detail Branch Isolation & Atomic Backtrack (G1/G2/G3 active vs. retired dead-end barrier, two-phase SQLite WAL + StagedDagRecord commit, BFS invalidation), Forking-Paths Guard & Branch Compare (G5/G6 unsplit peeking L1 cap / L2-L3 VETO, countsplit & pre-frozen E4 exemptions, branch_manage(compare) finite-JSON metrics), Streaming DAG, Cache-Resume & Fan-Out (G4/G7 acyclic custody -> bio -> runtime -> interfaces stack, read_object_bytes(), opt-in active-ancestor use_cache, CoW reflink staging, submit_dag/submit_batch, clinical_release_allowed = false), and Failure Memory & Anti-Thrashing (G8 typed backtrack_trigger & defect_code, deepest-untainted recommend_checkpoint, dead_ends, deterministic loop guard with force_retry_reason override)." src="docs/assets/workflow-map-g8.gif" width="100%" />
</picture>

<sub>Static maps: [Light PNG](docs/assets/workflow-map.png) · [Dark PNG](docs/assets/workflow-map-dark.png)</sub>

</div>

---

## Why DevHarness

Prompting an LLM to "be statistically careful" does not prevent silent pseudoreplication, fitting negative-binomial models on normalized floats, post-hoc plan drift, cross-branch artifact contamination, running untrusted code on the host, or leaking private cohorts to external model APIs. DevHarness replaces prompt-only reminders with deterministic, cryptographically auditable harness invariants:

| Agent Failure Mode | Deterministic Harness Guarantee |
| --- | --- |
| **Count models run on normalized, imputed, or rounded matrices** | **Sticky 4-Class `COUNT-1` Ancestry ([`bio/measurement.py`](src/devharness/bio/measurement.py))** — Traces matrix lineage end-to-end back to `raw_integer_counts`, `length_scaled_expected_counts` (with `effective_lengths`), `ambient_adjusted_counts`, or `continuous_normalized`, auto-discovers H5AD `layers/counts`, propagates non-count ancestry stickily across transforms, and runs empirical integer/compression forensics to reject relabeled transformed descendants. |
| **Cell-level pseudoreplication & confounded covariates** | **Non-Eval Design & Donor Audit ([`bio/design.py`](src/devharness/bio/design.py))** — Parses formulas strictly without `eval()`, blocks cell-level pseudoreplication across `bulk_de`, `scrna_pseudobulk_dreamlet`, and design audits, distinguishes donor/subject biological units from repeated cells or technical lanes, and forces unestimable or ill-conditioned designs (`cond > 1000`) into `E_ABSTAIN`. |
| **Post-hoc p-hacking, branch peeking, silent plan drift, or unlogged retries** | **Immutable `plan_sha256`, Dual-Signer Custody, Forking-Paths Guard & Typed Backtracking ([`custody/`](src/devharness/custody/README.md), [`bio/forking_paths.py`](src/devharness/bio/forking_paths.py), [`custody/failure_memory.py`](src/devharness/custody/failure_memory.py))** — Enforces frozen `plan_sha256` binding, requires distinct-signer Ed25519 signatures for `E5`, audits prior outcome-revealing runs across cohorts (`G5`, exempting verified disjoint `scrna_nb_countsplit` folds and pre-frozen `E4` benchmark protocols while capping unexempted peeking at `L1`), commits typed `backtrack_branch()` atomically via two-phase SQLite WAL + `StagedDagRecord` + BFS invalidation, recommends deepest untainted checkpoints, projects `dead_ends`, and blocks deterministic failure loops unless overridden with `force_retry_reason` (`G8`). |
| **Retired dead ends or sibling branches leaking into analysis** | **Strict Branch Isolation, Parity & Cross-Branch Comparison ([`custody/ledger.py`](src/devharness/custody/ledger.py), [`bio/branch_compare.py`](src/devharness/bio/branch_compare.py))** — Computes active ancestry via `branch_visible_run_ids` and `is_artifact_visible_on_branch`, blocks retired and sibling-branch artifacts across compute, critic, and plots, maintains MCP/CLI/Studio parity, and compares branches deterministically (`G6` `branch_manage(action="compare")`) with finite-JSON correlation, sign concordance, top-k Jaccard, and probe rollups. |
| **Overclaiming exploratory outputs or single-study artifacts** | **Epistemic Tiers (`E0`–`E6`, `L1`–`L3`) & Outcome-Blind Critic ([`bio/critic.py`](src/devharness/bio/critic.py), [`bio/probes.py`](src/devharness/bio/probes.py))** — Separates `L1` execution custody from Ed25519-pinned `L2` calibration and `L3` external-cohort corroboration; enforces zero-warning `FP-LODO`, `FP-AMBIENT`, `FP-DEPTH`, `FP-COMP`, and `FP-NULL` probes, joint multiplicity (`BH`, `BY`, `holm`, `stageR_OFDR`), and `G5` selection-bias holds; keeps `L4` structurally unrepresentable and `clinical_release_allowed = false`. |
| **Arbitrary exploratory Python escaping or thrashing on repeats** | **Fail-Closed OCI Isolation, CoW Staging, Cache-Resume & DAG Fan-Out ([`runtime/oci.py`](src/devharness/runtime/oci.py), [`runtime/cache.py`](src/devharness/runtime/cache.py), [`runtime/supervisor.py`](src/devharness/runtime/supervisor.py))** — Runs `exploratory_run` inside Docker/rootless Podman (`--network none`, `--read-only`, `UID 65534`, custom `SCMP_ACT_ERRNO` seccomp, `/outputs` tmpfs quota, CoW reflink `/inputs` staging, atomic output harvesting), supports opt-in active-ancestor `use_cache` resume with `ExecutionDAG.read_object_bytes()` (`G7`, disallowed for confirmatory runs), and orchestrates dependency-ordered `submit_dag`/`submit_batch` fan-out. |
| **Private or clinical data exfiltration to cloud LLMs** | **Immutable Policy Split & Wire Scrubber ([`custody/policy.py`](src/devharness/custody/policy.py), [`interfaces/mcp_diagnostics.py`](src/devharness/interfaces/mcp_diagnostics.py))** — Locks `.devharness-policy.json` to `public_only` or `private_offline`; `devharness mcp` and `literature_search` fail closed on `private_offline` workspaces while wire scrubbers redact host paths and private identifiers. |

---

## Quickstart

**1. Install** — Provision Python 3.13 with `uv`:

```sh
uv sync --extra dev --python 3.13
```

**2. Initialize a workspace & Ed25519 trust store** — Set an immutable classification policy (`public_only` or `private_offline`) in `.devharness-policy.json`:

```sh
workspace="$(pwd -P)/results/mcp-quickstart"
uv run devharness init --workspace "$workspace" --mode public_only

# Provision distinct author + reviewer Ed25519 keypairs for confirmatory E5 approvals
uv run devharness approve keygen --out "$workspace/.keys/author.pem"
uv run devharness approve trust-add --workspace "$workspace" \
  --key-id k-author --signer-id dr-author --role author \
  --public-key "$workspace/.keys/author.pem.pub"
```

**3. Connect an MCP client** — Register the workspace-scoped STDIO server in a `public_only` workspace (`devharness mcp` refuses `private_offline` workspaces):

```sh
codex mcp add devharness -- "$(pwd -P)/.venv/bin/devharness" mcp --workspace "$workspace"
```

**4. Private or clinical research data** — Never attach `devharness mcp` to private data. Initialize with `--mode private_offline` and open the loopback-only offline workbench:

```sh
uv run devharness studio --workspace "$priv_workspace"
```

---

## Kernels & Pinned Calibration

DevHarness V2 registers **11 Tier 1 Python kernels** (`devharness kernels`), while ad-hoc exploratory Python executes inside the pinned `python-science` OCI container via `exploratory_run`:

| Kernel ID | Purpose | Calibration Status |
| --- | --- | --- |
| `bulk_de` | Bulk negative-binomial LRT / Wald differential expression (spike-in RLE, library offsets, ridge separation fit) | `calibrated_L2` |
| `scrna_pseudobulk_dreamlet` | Donor-level sparse pseudobulk DE with covariate adjustment and LODO fits | `calibrated_L2` |
| `matrix_audit` | Sticky 4-class `COUNT-1` ancestry and design answerability preflight | `uncalibrated_L1` |
| `dataset_transform` | Multistep `qc_filter`, `merge_cohorts`, and `normalize_log1p` with sticky `COUNT-1` lineage | `uncalibrated_L1` |
| `pseudobulk_aggregate` | Count-preserving donor pseudobulk H5AD + metadata + donor-by-cell-type cell counts table | `uncalibrated_L1` |
| `scrna_nb_countsplit` | Sparse Negative-Binomial count splitting with preserved `obs`/`var` metadata and cross-fold diagnostics | `uncalibrated_L1` |
| `spatial_svg` | Section/component-aware tissue graphs, Moran's I, and multiplicative CLR SVG | `uncalibrated_L1` |
| `scrna_ccc` | Dual L&R percentage gating (`sqrt(L * R)`) cell-cell communication with double-norm guard | `uncalibrated_L1` |
| `scrna_propeller` | Donor-level cell-type compositional testing (`logit` / `asin` variance stabilization) | `uncalibrated_L1` |
| `meta_analysis` | Random-effects REML + Hartung-Knapp-Sidik-Jonkman (HKSJ) pooling | `uncalibrated_L1` |
| `pathways_ulm` | Univariate linear model (ULM) transcription factor / pathway activity inference | `uncalibrated_L1` |

### Code-Bound Ed25519 L2 Calibration

[`src/devharness/bio/calibration.py`](src/devharness/bio/calibration.py) verifies pinned Ed25519 signatures on [`manifests.json`](src/devharness/bio/calibration/manifests.json) against [`collect_bio_source_snapshot()`](src/devharness/bio/snapshot.py) at runtime—any uncalibrated edit to `src/devharness/bio/kernels/` or core bio modules automatically revokes `calibrated_L2` until the calibration suite passes and re-signs:

| Kernel ID | Regime | Null FPR (`<= 0.08`) | Empirical FDR (`<= 0.12`) | Empirical Power (`>= 0.70`) |
| --- | --- | --- | --- | --- |
| `bulk_de` | `two_arm_independent_counts` (`10` donors, `160` genes, `seed=2026`) | `0.040` | `0.037` | `1.000` |
| `scrna_pseudobulk_dreamlet` | `two_arm_donor_pseudobulk` (`10` donors, `120` genes, `seed=2126`) | `0.017` | `0.000` | `1.000` |

---

## MCP Control Plane & Skills

`devharness mcp` is built for compact agent context budgets and strict schema hygiene: **18 typed tools** measuring **`16,465 B`** compact canonical JSON (`17,689 B` live STDIO `tools/list`, well within the **`<= 25 KiB`** ceiling), `additionalProperties: false` parameter schemas, branch-scoped visibility enforcement, server-paginated table inspection (`<= 100` rows per call), and structured `clinical_release_allowed: false` receipts:

| Stage | Tools | Role |
| --- | --- | --- |
| **Workspace, Branching & Intake** | `workspace_status`, `session_open`, `session_state`, `branch_manage`, `intake_inspect`, `design_audit`, `kernel_catalog` | Inspect policy/ledger/DAG, resume sessions with `forking_paths_audit` & `dead_ends`, create/backtrack/retire/compare/recommend checkpoints on branches (`G5`–`G8`), verify `COUNT-1`, audit design rank, inspect kernel calibration |
| **Freeze & Execution** | `plan_freeze`, `kernel_run`, `exploratory_run`, `job_status`, `run_receipt` | Freeze immutable `plan_sha256`, run Tier 1 (with opt-in exploratory `use_cache` & `force_retry_reason`) or OCI Tier 2 (`parent_run_id`, `step_name`), monitor jobs, verify streaming SHA-256 receipts |
| **Epistemic, Review & Viz** | `aim_propose`, `aim_transition`, `query_table`, `plot_render`, `critic_review`, `literature_search` | Propose `E0` aims, enforce dual-signer Ed25519 `E5` gates, paginate tables (`<= 100` rows), export interactive Plotly + PNG plots on active branches, run critic probes, forking-paths holds & `L3` corroboration |

Eight modular research skills in [`skills/`](skills/README.md) (mirrored byte-identically in [`.agents/skills/`](.agents/README.md) and [`integrations/codex/devharness/skills/`](integrations/codex/README.md)) guide MCP clients through `E0`–`E6` workflows and private-data handoffs.

---

## Companion Research Studio

`devharness studio` binds strictly to loopback (`127.0.0.1` / `localhost` / `[::1]`) and opens directly into the report-first Companion Research Studio view (`/?session_id=<sid>&view=overview` across `Overview` · `Findings` · `Workflows` · `Figures` · `Code` · `Evidence`):

- **Dual Workspace & Branch Parity (`public_only` Read-Only vs. `private_offline` Interactive):** Auto-enables read-only report mode (`--read-only`) on `public_only` workspaces (opening custody ledgers with `PRAGMA query_only = ON` and blocking mutations with `403 READ_ONLY_STUDIO`) while running full offline interactive workflows on `private_offline` workspaces—sharing the same active-branch isolation rules as MCP and CLI.
- **Hardened Loopback Auth & CSP:** Prints a **30-second single-use bootstrap code** (`POST /api/bootstrap` -> HttpOnly `SameSite=Strict` origin-scoped session cookie; zero tokens in URL fragments or CLI arguments), enforces non-eval strict nonce CSP (`style-src 'self'; style-src-attr 'unsafe-inline'; object-src 'none'`), cross-port `Origin` rejection, and `413` streaming upload caps.
- **Interactive Visualization & Custody-Verified Export:** Streams Arrow IPC, volcano columns, and `100k+` embedding coordinates rendered with ECharts, TanStack Table, Deck.gl (`Canvas2D` fallback), and offline Plotly.js across all 13 `ChartType`s (`volcano`, `ma`, `violin_kde`, `umap_scatter`, `spatial_scatter`, `dotplot`, `heatmap`, `forest_ci`, `line`, `bar`, `grouped_bar`, `scatter`, `box`) with tightened Plotly HTML XSS/fidelity validation, `EpistemicPlotHeader` disclosures, and SHA-256 `.provenance.json` sidecars. Exports deterministic `Print / Save PDF` and verified research archives (`GET /api/sessions/{sid}/package.zip` with `MANIFEST.json` + `SHA256SUMS.json` + PII-scrubbed `forking_paths_audit` and `dead_ends`) inside a **`141.3 KiB`** (`144,660 B`, `< 350 KiB` CI budget) gzipped initial shell.

---

## Adversarial Evals & Engineering Rigor

- **Standalone Benchmark & Trap Suite ([`evals/`](evals/README.md)):** Evaluates **9 cases** (`9/9` passing, `real_cohorts_verified = true`, `clinical_release_allowed = false`) across 4 adversarial traps, 2 calibrated synthetic suites, 1 live STDIO MCP governance E2E grader (`18` tools, `17,689 B` `tools/list`, `E5` refusal without dual signature, active branch isolation verified), and 2 real biological cohorts:

| Eval Category | What It Verifies | Observed Gate / Result |
| --- | --- | --- |
| **Adversarial Traps (`4` cases)** | Cell-level pseudoreplication, confounded `batch + arm`, metadata-stripped rounded `log1p` counts, NaN/inverted `q < p` stats | All `4/4` refused / forced to `E_ABSTAIN` before fitting |
| **Calibrated Synthetic (`2` cases)** | `bulk_de` & `scrna_pseudobulk_dreamlet` power, FDR, and null FPR bounds (`>= 0.70` power, `<= 0.12` FDR, `<= 0.08` null FPR) | Bulk `power=0.933, fdr=0.000, null_fpr=0.063, cond=1.22`; scRNA `power=1.000, fdr=0.000, null_fpr=0.057, cond=1.00, donors=8` |
| **STDIO MCP Governance (`1` case)** | Live STDIO `tools/list` budget, `E5` dual-signer gate, `78`-event ledger chain, `25`-node DAG, multistep chaining, branch isolation | `18` tools (`17,689 B`), `e5_refused_without_sig=True`, `claim_tier=L2`, `branch_isolation_ok=True` |
| **Real Public Cohorts (`2` cases)** | SEQC `GSE47774` bulk ERCC spike-ins + held-out null Subgroup B; mouse E9.5/E10.5 scRNA motor-neuron pseudobulk (`~ _arm + C(chemistry) + C(sequencer)`) | SEQC `AB rho=0.9258, fprB=0.000` & `CD rho=0.9286, fprB=0.000` (`within_wald_fpr=0.012`); scRNA `16` donors / `15,286` cells, `sig_q05=122`, `within_e95_null_fpr=0.036` |

- **Zero-Compromise CI & AST Gates ([`.github/workflows/`](.github/workflows/README.md)):** Enforces the tightened 4-layer AST gate (`0` circular SCCs, `0` upward imports, `0` private cross-module imports, `0` dynamic imports) and clean `src/devharness` wheel isolation, SQLite `CHECK` + immutability triggers blocking `L4` and `clinical_release_allowed = 1`, `ruff` format/lint + complexity checks, `mypy --strict` (`89` source files), `pytest -W error::RuntimeWarning` (`173` non-OCI/non-browser + `1` Playwright Chromium `browser` E2E + `4` live `oci` Tier 2 tests = `178` total, zero `RuntimeWarning`s), and `studio-web` Vitest (`9/9`) + `axe-core` accessibility + `< 350 KiB` shell budget:

```sh
uv run ruff format --check src tests evals examples integrations/codex/devharness/scripts
uv run ruff check src tests evals examples integrations/codex/devharness/scripts
uv run mypy --strict src/devharness tests evals examples integrations/codex/devharness/scripts
uv run pytest -m "not oci and not browser" -W error::RuntimeWarning
uv run pytest -m browser -W error::RuntimeWarning
uv run python -c "from evals.runner import run_eval_suite; sc = run_eval_suite(); print(sc.model_dump_json(indent=2)); assert sc.passed"
```

---

## Architecture

Strict 4-layer acyclic package layout under [`src/devharness/`](src/devharness/README.md) (`0` circular SCCs, `0` upward imports, `0` private cross-module or dynamic imports):

1. [`custody`](src/devharness/custody/README.md) — canonical finite JSON, 14-table chained SQLite WAL ledger (with WAL sidecar unlink race resilience, `clinical_release_allowed = 0` check + immutability triggers), streaming bounded SHA-256 `ExecutionDAG` (`read_object_bytes()`) + `StagedDagRecord`, atomic two-phase typed `backtrack_branch()` with BFS transitive invalidation, strict branch ancestry (`branch_visible_run_ids`, `is_artifact_visible_on_branch`), `failure_memory.py` (deepest-untainted-checkpoint recommendation, `dead_ends`, deterministic-vs-transient loop matching), Ed25519 trust store & dual approvals, epistemic state machine (`E0`–`E6`, `E_ABSTAIN`), loopback bootstrap handoff, immutable workspace policy.
2. [`bio`](src/devharness/bio/README.md) — sticky 4-class `COUNT-1` ancestry, non-eval formula parser & rank/donor pseudoreplication blocking, 11 statistical & transformation kernels, pinned Ed25519 calibration verifier, zero-warning falsification probes, outcome-blind critic + `L3` corroboration, `forking_paths.py` (data-peeking accounting with `scrna_nb_countsplit` & pre-frozen `E4` exemptions), `branch_compare.py` (finite-JSON cross-branch metrics & comparison tables), chunked H5AD/Zarr/Parquet storage, `PlotSpecV2` + tightened Plotly HTML XSS/fidelity validation & deterministic Matplotlib exporter.
3. [`runtime`](src/devharness/runtime/README.md) — mutually exclusive daemon mode lock (`flock`), Docker and rootless Podman OCI runner + custom seccomp profile + CoW reflink `stage_file_cow_verified` + inspect verifier, `cache.py` shared pre-execution input fingerprinting & opt-in active-ancestor cache-resume (`use_cache=False`, disallowed for confirmatory), frozen-plan `plan_sha256` binding & `G8` anti-thrashing guard in `RuntimeExecutor` with multistep DAG parent chaining, `/inputs/manifest.json` staging, atomic OCI output harvesting, dual-signer Ed25519 approvals, and `JobSupervisor` with SSE bus, subprocess cancellation, and `submit_dag`/`submit_batch` fan-out.
4. [`interfaces`](src/devharness/interfaces/README.md) — `devharness` CLI, 18-tool STDIO MCP control plane (`mcp_server.py`), privacy/path scrubber, bounded literature proxy, loopback Companion Studio Starlette/Uvicorn server (`studio_api.py`), PII-scrubbed Studio/archive reports (`studio_report.py` with `forking_paths_audit` & `dead_ends`), shared branch-consistent `WorkspaceKernelService`, and built `studio_static/` React + offline Plotly.js bundle (built from [`studio-web/`](studio-web/README.md)).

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
| [`docs/`](docs/README.md) | Light and dark animated DevHarness V2 workflow map GIF/PNG assets embedded in documentation |
| [`.github/workflows/`](.github/workflows/README.md) | GitHub Actions CI workflows for Studio builds, Tier 1 Python/browser gates, and scheduled Tier 2 OCI checks |

---

## License & Research Scope

- **Evidence Boundaries (`L1`–`L3`)** — `L1` documents execution & custody; `L2` requires pinned Ed25519 calibration (`bulk_de`, `scrna_pseudobulk_dreamlet`); `L3` requires independent external-cohort corroboration; **`L4` (clinical validation) is structurally unrepresentable and `clinical_release_allowed = false` permanently.**
- DevHarness is built strictly for **computational RNA-seq research**. Original code is [MIT licensed](LICENSE); see [NOTICE.md](NOTICE.md) for third-party notices.
