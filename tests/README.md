# Test Suite (`tests/`)

Automated verification suites covering architecture invariants, custody & security, biological kernels, STDIO MCP conformance, Companion Studio API/Playwright browser E2E, evals, examples, docs parity, and live OCI isolation.

## Test Modules

| Test Module | Coverage |
| --- | --- |
| [`test_architecture_invariants.py`](test_architecture_invariants.py) | 4-layer DAG (`custody <- bio <- runtime <- interfaces`), zero circular SCCs/private cross-imports, zero `L4`/clinical release, and wheel isolation. |
| [`test_custody_and_security.py`](test_custody_and_security.py) | Canonical finite JSON, POSIX `dir_fd` / `O_NOFOLLOW` custody, Ed25519 approvals, SHA-256 `ExecutionDAG`, chained SQLite WAL ledger, and `E0`–`E6` / `E_ABSTAIN` transitions. |
| [`test_measurement_and_design.py`](test_measurement_and_design.py) | `COUNT-1` ancestry forensics, formula/design rank & condition number audits, BH/BY/Holm/`stageR` multiplicity, falsification probes, and critic review. |
| [`test_bio_kernels.py`](test_bio_kernels.py) | All 11 Tier 1 biological kernels, scaling/memory bounds, statistical validity, and `PlotSpecV2` figure export. |
| [`test_runtime_oci_and_daemon.py`](test_runtime_oci_and_daemon.py) | Seccomp profile, container inspect verification, OCI fail-closed behavior, `WorkspaceDaemon` mode lock, and `JobSupervisor`. |
| [`test_mcp_conformance.py`](test_mcp_conformance.py) | 18-tool STDIO MCP conformance (`<= 25 KiB` `tools/list`), typed schemas, receipts, and image lock contracts. |
| [`test_privacy_sentinel_leakage.py`](test_privacy_sentinel_leakage.py) | Wire sentinel leakage tests on STDIO MCP and `private_offline` isolation enforcement. |
| [`test_e2e_confirmatory_l2_l3.py`](test_e2e_confirmatory_l2_l3.py) | STDIO MCP confirmatory workflow. The original `L2` and `L3` grants are historical. Current controls require refusal above L1 and valid L1 review and sealing. |
| [`test_multistep_backtrack_and_plotly.py`](test_multistep_backtrack_and_plotly.py) | Multistep transforms (`parent_run_id`), `branch_manage` backtracking/forking, interactive Plotly validation, and literature links. |
| [`test_studio_report_and_plotly.py`](test_studio_report_and_plotly.py) | Studio report projection, offline Plotly synthesis, branches, and custody-verified ZIP package export. |
| [`test_studio_api_and_playwright.py`](test_studio_api_and_playwright.py) | Companion Studio API security (bootstrap auth, CSP, origin checks, read-only public mode, 413 caps) and `@pytest.mark.browser` Chromium E2E test. |
| [`test_evals_end_to_end.py`](test_evals_end_to_end.py) | Standalone `evals/` suite execution and wheel isolation checks. |
| [`test_examples_and_cli.py`](test_examples_and_cli.py) | Unified `devharness` CLI, Codex plugin manifest schema validation, and runnable `examples/` walkthroughs. |
| [`test_docs_and_skills_integrity.py`](test_docs_and_skills_integrity.py) | 18-tool parity in docs/skills, triple-mirror byte-identical skill trees, Codex plugin paths, and zero stale V1/capability tokens. |
| [`test_v2_audit_regressions.py`](test_v2_audit_regressions.py) | Regression coverage for P0, P1, and P2 audit findings. |
| [`test_oci_live_tier2.py`](test_oci_live_tier2.py) | `@pytest.mark.oci` live Docker/Podman Tier 2 container isolation tests. |

## Pytest Markers & Commands

Custom markers configured in [`pyproject.toml`](../pyproject.toml): `oci` (live container engine) and `browser` (headless Playwright Chromium).

```sh
# Tier 1 suite (default, 0 unexpected skips)
uv run pytest -m "not oci and not browser" -W error::RuntimeWarning

# Playwright Chromium browser E2E
uv run playwright install chromium
uv run pytest -m browser -W error::RuntimeWarning

# Live Tier 2 OCI container suite (requires Docker or rootless Podman + built image)
DEVHARNESS_REQUIRE_LIVE_OCI=1 uv run pytest -m oci -W error::RuntimeWarning
```
