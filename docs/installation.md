# Install DevHarness

Install uv (CI uses 0.13.10) and run these commands from the repository root
to provision its pinned, native Python 3.13.18 on macOS or Linux.

```sh
uv sync --locked --extra dev --python-preference only-managed
repo="$(pwd -P)"
"$repo/.venv/bin/python" -c 'import platform, sqlite3; print(platform.machine(), sqlite3.sqlite_version)'
```

After pulling an update that relocates source files, rerun the sync command
with the extras you use to refresh an existing editable install.

On Apple Silicon, use an arm64 terminal and Python. The lockfile also offers
`--extra dev` for tests and linters, `--extra analysis` for the optional
single-cell packages, and `--extra reporting` for local figure exports.

## SQLite for local execution

The pinned interpreter supplies stdlib SQLite 3.51.3 or later for scientific WAL. Verify it from the checkout root.

```sh
make check-sqlite-wal VERIFY_PYTHON="$repo/.venv/bin/python"
```

For a separately installed system or Conda Python, the plugin configurator can check a patched Homebrew library on macOS or a Linux library selected with `DEVBENCH_SQLITE_LIB`. If macOS SIP strips the loader setting, run `uv python install` and repeat the locked sync. [Plugin binding and fallback options](../integrations/codex/devharness/README.md)

## Numerical runtimes

The Python runtime supports input inspection, design checks, matrix audits,
and pure-Python Tier 1 solvers. Containerized Tier 1 R/Python kernels and the
Tier 2 exploratory sandbox use a configured local container backend (**Docker**,
**Podman**, or **Apptainer**) with digest-pinned images (`--mounted-image-id`
where supported). Follow the runtime diagnostic returned by `check_answerability`
or `inspect_runtime_capabilities` if a required image or package is absent.
[RNA kernel image](../containers/rna-kernel-2.0) · [Native NB image](../containers/native-nb) · [Exploratory sandbox](../containers/exploratory-science) · [Workflow prerequisites](capabilities.md)

## Workspace daemon, approval, and Workbench

The STDIO `devbench mcp` entry point attaches to a workspace-scoped
`devbench daemon` (owner-only socket and SQLite WAL ledger). Routes that require
human sign-off hold at Critic Gate 1 until approved via `devbench approve` or
the local Workbench Studio. Start the loopback Workbench against the same input
root and workspace after the SQLite check:

```sh
mkdir -p "$repo/results/mcp-quickstart"
"$repo/.venv/bin/devbench" workbench \
  --input-root "$repo/examples/bulk-rnaseq/data" \
  --workspace "$repo/results/mcp-quickstart" \
  --enable-scientific --offline-only --port 8765
```

Open the URL printed by the command. Use the local Workbench for review and
data approved for local-only handling. For a fit in an authorized workspace,
start the Workbench with `--allow-data-execution` and complete the route's
review. [Interactive synthetic Studio demo](https://vajraaaang.github.io/bio-agent-harness/)
