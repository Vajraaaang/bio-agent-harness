# `devharness` Package (`src/devharness/`)

Core Python 3.13 implementation of DevHarness V2, organized into a **strict 4-layer acyclic dependency hierarchy**:

```text
custody  <-  bio  <-  runtime  <-  interfaces
```

Each layer may import only from itself and lower layers—with **0 circular strongly connected components**, **0 upward imports**, **0 cross-module private imports**, and **0 imports from `evals/`, `examples/`, or `tests/`** (enforced by [`tests/test_architecture_invariants.py`](../../tests/test_architecture_invariants.py)).

## Layers & Package Markers

| Layer | Subpackage | Responsibility |
| --- | --- | --- |
| **Layer 0** | [`custody/`](custody/README.md) | Canonical finite JSON, chained WAL SQLite ledger, SHA-256 `ExecutionDAG`, POSIX `dir_fd` file custody, Ed25519 trust store, epistemic state machine (`E0`–`E6`, `E_ABSTAIN`), workspace policy, and Studio handoff codes. |
| **Layer 1** | [`bio/`](bio/README.md) | `COUNT-1` ancestry, formula/design rank & donor audits, 11 Tier 1 statistical & transformation kernels, historical Ed25519 calibration manifests, falsification probes, outcome-blind critic, out-of-core storage, and `PlotSpecV2` / Plotly / Matplotlib rendering. |
| **Layer 2** | [`runtime/`](runtime/README.md) | Mutually exclusive workspace mode daemon (`flock`), hardened Docker/Podman OCI executor + seccomp profile, frozen-plan `RuntimeExecutor`, and background `JobSupervisor`. |
| **Layer 3** | [`interfaces/`](interfaces/README.md) | Unified `devharness` CLI, 18-tool STDIO MCP server, bounded query/literature/diagnostics helpers, shared `WorkspaceKernelService`, and loopback Companion Research Studio API + static assets. |

[`py.typed`](py.typed) marks `devharness` as PEP 561 typed (`mypy --strict` verified).
