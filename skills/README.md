# Modular RNA Research Skills (`skills/`)

Canonical skill definitions and General Research Mode guidance ([`AGENTS.md`](AGENTS.md)) for AI assistants operating DevHarness V2.

## Skill Index

| Skill | Epistemic / Privacy Role | Summary |
| --- | --- | --- |
| [`rna-research-core`](rna-research-core/SKILL.md) | `E0`–`E6` core lifecycle | Initialize/resume governed investigations, use all 18 MCP tools, enforce `COUNT-1` & rank gates, and report current `L1` execution separately from historical `L2`/`L3` records. |
| [`scrna-snrna-qc-integration`](scrna-snrna-qc-integration/SKILL.md) | `E0`–`E2` single-cell QC | Assess droplet/nucleus quality, donor identity, chemistry/flowcell covariates, and integration representations before downstream inference. |
| [`pseudobulk-and-de`](pseudobulk-and-de/SKILL.md) | `E1`–`E6` differential expression | Design donor-level bulk or pseudobulk DE (`bulk_de`, `scrna_pseudobulk_dreamlet`, `pseudobulk_aggregate`, `scrna_nb_countsplit`) and guard cluster markers. |
| [`composition-and-da`](composition-and-da/SKILL.md) | `E1`–`E6` composition & DA | Run donor-level cell-type compositional testing (`scrna_propeller`) with independent biological units and retained-cell totals. |
| [`trajectory-and-programs`](trajectory-and-programs/SKILL.md) | `E1`–`E6` trajectories & pathways | Bound pseudotime vs. collection age and score expression programs/enrichment (`pathways_ulm`) against verified gene universes. |
| [`spatial-and-ccc`](spatial-and-ccc/SKILL.md) | `E1`–`E6` spatial & cell–cell comm | Evaluate tissue spatial patterns (`spatial_svg`) and cell–cell communication (`scrna_ccc`) using section-aware coordinates and donor replication. |
| [`method-benchmarking-and-critic`](method-benchmarking-and-critic/SKILL.md) | `E2`–`E6` benchmarking & review | Freeze comparison criteria in `plan_freeze` before viewing outcomes, govern `exploratory_run`, and route claims through `critic_review`. |
| [`private-data-studio`](private-data-studio/SKILL.md) | `private_offline` handoff | Hand private, clinical, or embargoed investigations to offline Companion Studio (`devharness studio`), where `devharness mcp` and `literature_search` are disabled. |

## Shared Rules & Triple-Mirror Parity

- [`skills/AGENTS.md`](AGENTS.md) mirrors the root [`AGENTS.md`](../AGENTS.md) General Research Mode rules.
- Every `SKILL.md` under `skills/` must stay **byte-identical** across all three trees:
  1. `skills/<skill>/SKILL.md` (canonical)
  2. [`.agents/skills/`](../.agents/skills/) (agent discovery mirror)
  3. [`integrations/codex/devharness/skills/`](../integrations/codex/devharness/skills/) (Codex plugin bundle)
- Parity and absence of stale V1 tokens are enforced by [`tests/test_docs_and_skills_integrity.py`](../tests/test_docs_and_skills_integrity.py). Never place a `README.md` inside individual `skills/<skill>/` directories.
