# Connect an MCP client

Install with `uv sync --locked --extra dev --python-preference only-managed` from the checkout root.
Check the interpreter and patched SQLite runtime before connecting the server.
[Installation](installation.md)

In the setup commands, run this block from the repository root. The example
directory holds public synthetic inputs. Use separate, existing directories for
your own inputs and the writable workspace.

```sh
repo="$(pwd -P)"
input_root="$repo/examples/bulk-rnaseq/data"
workspace="$repo/results/mcp-quickstart"
mkdir -p "$workspace"
```

## Install the Codex plugin

The plugin adds eight research skills and carries the configured server entry.
For repeated public or synthetic exploratory analyses, we recommend the
operator opt-in shown below. `--auto-approve-tier2-public` allows eligible L1
Tier 2 probes to run in verified OCI containers with `--network none`, and
`--literature-provider europe_pmc` enables audited public citation lookup.
Omit `--auto-approve-tier2-public` for per-plan approval, the default. Private
and clinical work requires offline Studio review. E5 confirmatory fits require
outcome-blind Gate 1 review and explicit operator approval for the exact plan.

```sh
marketplace="$repo/results/mcp-local-marketplace"
mkdir -p "$marketplace"
"$repo/.venv/bin/python" "$repo/integrations/codex/devharness/scripts/configure.py" \
  --python "$repo/.venv/bin/python" \
  --input-root "$input_root" --workspace "$workspace" \
  --auto-approve-tier2-public \
  --literature-provider europe_pmc \
  --output "$marketplace/devharness" --write-marketplace "$marketplace"
codex plugin marketplace add "$marketplace" --json
codex plugin add devharness@devharness-local
```

Start a new session and select `@devharness` or invoke `$rna-research-core`.
Keep the configured copy local because it contains local paths. Choose either
the plugin or the direct server registration below for this workspace.
[Plugin configuration reference](../integrations/codex/devharness/README.md)

## Register the server directly in Codex

The same opt-in is available on the `devbench mcp` command for direct clients.
The examples below use its per-plan default. If a workspace daemon is already
running, its startup policy must match the requested setting.

```sh
codex mcp add devharness -- "$repo/.venv/bin/devbench" mcp \
  --input-root "$input_root" --workspace "$workspace" --no-auto-browser
codex mcp list
```

## Claude Code

```sh
claude mcp add --transport stdio --scope local devharness -- \
  "$repo/.venv/bin/devbench" mcp \
  --input-root "$input_root" --workspace "$workspace" --no-auto-browser
claude mcp list
```

[Claude Code MCP documentation](https://code.claude.com/docs/en/mcp#option-3-add-a-local-stdio-server)

## Cursor and other STDIO clients

For Cursor, add the entry to the project’s `.cursor/mcp.json`. Use the same
command and argument array in other clients that accept an `mcpServers` map.
Replace each example path with an actual absolute path.

```json
{
  "mcpServers": {
    "devharness": {
      "type": "stdio",
      "command": "/absolute/bio-agent-harness/.venv/bin/devbench",
      "args": [
        "mcp",
        "--input-root", "/absolute/bio-agent-harness/examples/bulk-rnaseq/data",
        "--workspace", "/absolute/bio-agent-harness/results/mcp-quickstart",
        "--no-auto-browser"
      ]
    }
  }
}
```

The configured plugin binds the verified Python runtime automatically. [Cursor MCP documentation](https://cursor.com/docs/mcp) · [SQLite setup](installation.md#sqlite-for-local-execution)

## First investigation

Give the client the absolute paths of the synthetic `counts.csv` and
`design.csv`, their classification, the objective, contrast and source of the
donor IDs. Ask whether the treated–control difference can be separated from
batch. In this example each group occupies a different batch, so the matrix
audit can describe the measurements and the adjusted contrast remains
unresolved. [Bulk example](../examples/bulk-rnaseq/README.md) · [Tool reference](mcp-tools.md)

For an open-ended investigation, ask which units support each comparison,
what changes across the measured gene universe, and which effects persist
within shared strata or after dropping one unit. Inspect the figures and
sidecars that support the answer. For a literature comparison, the
`query_literature` aim action can bind a pinned offline snapshot to a
completed run. Online lookup requires an explicitly enabled daemon literature
provider. If no source is available, report the local findings and the missing
comparison.
