# Agent Skill Discovery Mirror (`.agents/`)

`.agents/skills/` holds a byte-identical copy of the canonical eight DevHarness V2 RNA-seq skills in [`../skills/`](../skills/README.md) so coding agents that auto-discover skills from `.agents/skills/` receive the exact same instructions.

## Parity Guarantee

All three skill trees must remain byte-identical at every commit, enforced by [`tests/test_docs_and_skills_integrity.py`](../tests/test_docs_and_skills_integrity.py):

- [`skills/`](../skills/) (canonical source)
- `.agents/skills/` (agent auto-discovery mirror)
- [`integrations/codex/devharness/skills/`](../integrations/codex/devharness/skills/) (Codex plugin bundle mirror)

Do not edit files in `.agents/skills/` independently, and never place extra files (such as `README.md`) inside individual `.agents/skills/<skill>/` subdirectories. See [`skills/README.md`](../skills/README.md) for the index of all eight skills.
