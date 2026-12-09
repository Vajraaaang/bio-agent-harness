# GitHub Actions Workflows

Continuous integration and OCI verification workflows under [`.github/workflows/`](workflows/).

## Workflows

| Workflow | Trigger | Jobs & Verification Gates |
| --- | --- | --- |
| [`workflows/ci.yml`](workflows/ci.yml) (`DevHarness V2 Tier 1 + Studio CI`) | `push` / `pull_request` on `main` | **1. `studio-web` (`ubuntu-latest`, Node 24):** `npm ci`, `npm run typecheck`, `npm test`, `npm run build`, enforces `<350 KB` gzipped initial shell in `src/devharness/interfaces/studio_static/`, and checks `studio_static/` has zero uncommitted diff.<br>**2. `tier1-python-and-browser` (`ubuntu-latest`, `macos-latest`, Python 3.13, `uv` `0.13.13`):** `uv lock --check`, `uv sync --frozen --extra dev --python 3.13`, `ruff format --check`, `ruff check`, `mypy --strict`, `pytest -m "not oci and not browser" -W error::RuntimeWarning` (0 skips allowed), Chromium `pytest -m browser -W error::RuntimeWarning` (0 skips allowed), `evals.runner.run_eval_suite()`, and `uv build --wheel` verifying `evals/`, `examples/`, `tests/`, `benchmarks/`, `scripts/`, and `experiments/` are excluded while package assets (`py.typed`, `calibration/manifests.json`, `seccomp/minimal-compute.json`, `runtime/images.lock.json`, `studio_static/index.html`) are included. |
| [`workflows/ci-tier2-oci.yml`](workflows/ci-tier2-oci.yml) (`DevHarness V2 Tier 2 OCI Verification`) | Daily `07:00 UTC` cron & `workflow_dispatch` | Probes host OCI runtime (`devharness runtime probe`), builds `ghcr.io/vajraaaang/devharness-python-science:2.0.0` from [`containers/exploratory-science/Dockerfile`](../containers/exploratory-science/Dockerfile), and runs `DEVHARNESS_REQUIRE_LIVE_OCI=1 uv run pytest -m oci -W error::RuntimeWarning` with 0 skips allowed. |
