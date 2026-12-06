# DevHarness RNA Research Plugin (V2)

Use the DevHarness `2.0.0` plugin to inspect RNA inputs, audit biological-unit design rank and `COUNT-1` measurement ancestry, freeze immutable `plan_sha256` execution plans, and verify SHA-256 receipts across **17 typed MCP tools**.

## Setup

From the repository root:

```sh
uv sync --extra dev --python 3.13
uv run devharness init --workspace /abs/path/to/ws --mode public_only
uv run python integrations/codex/devharness/scripts/configure.py \
  --workspace /abs/path/to/ws \
  --mode public_only
```

- `public_only` workspaces attach via `devharness mcp --workspace <ws>` over STDIO.
- `private_offline` workspaces **refuse** `devharness mcp` and `literature_search`; launch `devharness studio --workspace <ws>` on loopback (`127.0.0.1`) with a 30s single-use bootstrap code instead.
- Confirmatory progression into `E5` requires dual distinct-signer Ed25519 approvals verified against `.devharness-trust/signers.json` (`devharness approve keygen --out`, `devharness approve trust-add`, `devharness approve sign`).

## Packaged Assets & Skills

- `.codex-plugin/plugin.json` references `./skills/` and `./.mcp.json`.
- `skills/` bundles all eight canonical RNA research skills (`rna-research-core`, `scrna-snrna-qc-integration`, `pseudobulk-and-de`, `composition-and-da`, `trajectory-and-programs`, `spatial-and-ccc`, `method-benchmarking-and-critic`, `private-data-studio`).
- `scripts/configure.py` initializes `.devharness-policy.json` and emits an Agent Plugins `1.0.0` MCP config (`mcp.schema.json`).

All outputs keep `clinical_release_allowed = false` permanently; `L4` is structurally unrepresentable.
