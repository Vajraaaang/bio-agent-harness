"""Documentation, skill parity, Codex plugin, and MCP tool accuracy tests."""

from __future__ import annotations

import json
import tempfile
from pathlib import Path

from devharness.custody.policy import init_workspace_policy
from devharness.interfaces.mcp_server import DevHarnessMcpController

REPO_ROOT = Path(__file__).resolve().parents[1]

EXPECTED_SKILLS = (
    "rna-research-core",
    "scrna-snrna-qc-integration",
    "pseudobulk-and-de",
    "composition-and-da",
    "trajectory-and-programs",
    "spatial-and-ccc",
    "method-benchmarking-and-critic",
    "private-data-studio",
)

FORBIDDEN_V1_TOKENS = (
    "devbench",
    "59 registered",
    "87 ledger-bound",
    "14-Tool MCP",
    "13 typed tools",
    "13 control-plane",
    "list_kernels_and_methods",
    "freeze_analysis_plan",
    "query_artifact_table",
    "manage_research_aim",
    "get_run_receipt",
    "vajraaaang.github.io/bio-agent-harness",
)

FORBIDDEN_STALE_CAPABILITY_TOKENS = (
    "python/r",
    "apptainer",
)


def test_docs_skills_parity_and_v2_accuracy() -> None:
    with tempfile.TemporaryDirectory(prefix="dh_docs_") as tmpdir:
        ws = Path(tmpdir).resolve() / "pub"
        init_workspace_policy(ws, "public_only")
        ctrl = DevHarnessMcpController(ws)
        try:
            tool_names = [t.name for t in ctrl.list_tools()]
        finally:
            ctrl.close()

    assert len(tool_names) == 18

    readme_text = (REPO_ROOT / "README.md").read_text(encoding="utf-8")
    for name in tool_names:
        assert name in readme_text, f"Missing MCP tool {name!r} in README.md"

    core_skill = (REPO_ROOT / "skills" / "rna-research-core" / "SKILL.md").read_text(
        encoding="utf-8"
    )
    for name in tool_names:
        assert name in core_skill, f"Missing MCP tool {name!r} in rna-research-core"

    # Verify byte-identical skill copies across skills/, .agents/skills/, and plugin skills/
    skill_roots = (
        REPO_ROOT / "skills",
        REPO_ROOT / ".agents" / "skills",
        REPO_ROOT / "integrations" / "codex" / "devharness" / "skills",
    )
    texts_to_audit: list[tuple[str, str]] = [
        ("README.md", readme_text),
        ("AGENTS.md", (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")),
        ("skills/AGENTS.md", (REPO_ROOT / "skills" / "AGENTS.md").read_text(encoding="utf-8")),
        (
            "integrations/codex/README.md",
            (REPO_ROOT / "integrations" / "codex" / "README.md").read_text(encoding="utf-8"),
        ),
        (
            "integrations/codex/devharness/README.md",
            (REPO_ROOT / "integrations" / "codex" / "devharness" / "README.md").read_text(
                encoding="utf-8"
            ),
        ),
        (
            "examples/bulk-rnaseq/README.md",
            (REPO_ROOT / "examples" / "bulk-rnaseq" / "README.md").read_text(encoding="utf-8"),
        ),
        (
            "examples/single-cell-rnaseq/README.md",
            (REPO_ROOT / "examples" / "single-cell-rnaseq" / "README.md").read_text(
                encoding="utf-8"
            ),
        ),
    ]

    for skill in EXPECTED_SKILLS:
        canonical_bytes = (skill_roots[0] / skill / "SKILL.md").read_bytes()
        canonical_text = canonical_bytes.decode("utf-8")
        texts_to_audit.append((f"skills/{skill}/SKILL.md", canonical_text))
        for tree_root in skill_roots:
            skill_file = tree_root / skill / "SKILL.md"
            assert skill_file.exists(), f"Missing mirrored skill: {skill_file}"
            skill_bytes = skill_file.read_bytes()
            assert skill_bytes == canonical_bytes, f"Skill drift between skills/ and {skill_file}"
            assert "operator_acknowledged_L1" not in skill_bytes.decode("utf-8"), (
                f"Uppercase MCP parameter typo 'operator_acknowledged_L1' found in {skill_file}"
            )

    for label, content in texts_to_audit:
        for bad in FORBIDDEN_V1_TOKENS:
            assert bad not in content, f"Stale V1 token {bad!r} found in {label}"
        low_content = content.lower()
        for stale in FORBIDDEN_STALE_CAPABILITY_TOKENS:
            assert stale not in low_content, f"Stale capability drift {stale!r} found in {label}"

    # Verify Codex plugin paths referenced by .codex-plugin/plugin.json exist
    plugin_dir = REPO_ROOT / "integrations" / "codex" / "devharness"
    plugin_meta = json.loads(
        (plugin_dir / ".codex-plugin" / "plugin.json").read_text(encoding="utf-8")
    )
    assert (plugin_dir / plugin_meta["skills"]).is_dir()
    assert (plugin_dir / plugin_meta["mcpServers"]).is_file()
