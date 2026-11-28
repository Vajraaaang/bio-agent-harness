"""M3 keeps the SDK in its two transport adapters and retains explicit handles."""

import ast
import tomllib
from pathlib import Path

from devbench.mcp import schemas, server

ROOT = Path(__file__).resolve().parents[1]
TOOLS = {
    "inspect_runtime_capabilities",
    "inspect_inputs",
    "register_investigation_input",
    "check_answerability",
    "list_kernels_and_methods",
    "list_investigation_state",
    "query_artifact_table",
    "get_run_status",
    "get_run_receipt",
    "manage_research_aim",
    "freeze_analysis_plan",
    "submit_reviewed_run",
    "cancel_run",
}


def test_m3_sdk_range_and_explicit_handles():
    with (ROOT / "pyproject.toml").open("rb") as file:
        dependencies = tomllib.load(file)["project"]["dependencies"]
    assert [d for d in dependencies if d.partition(">")[0] == "mcp"] == [
        "mcp>=1.29.1,<2"
    ]
    assert set(schemas.INPUTS) == set(server._MODULES) == TOOLS


def test_all_devbench_sdk_imports_live_in_transport_adapters():
    source = ROOT / "src" / "devbench"
    offenders = []
    for file in source.rglob("*.py"):
        path = file.relative_to(source).as_posix()
        if path in {"mcp/server.py", "mcp/shim.py"}:
            continue
        for node in ast.walk(ast.parse(file.read_bytes())):
            if isinstance(node, ast.Import):
                names = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and not node.level:
                names = [node.module or ""]
            elif (
                isinstance(node, ast.Call)
                and node.args
                and isinstance(node.args[0], ast.Constant)
                and isinstance(node.args[0].value, str)
                and (
                    isinstance(node.func, ast.Name)
                    and node.func.id in {"import_module", "__import__"}
                    or isinstance(node.func, ast.Attribute)
                    and node.func.attr == "import_module"
                )
            ):
                names = [node.args[0].value]
            else:
                continue
            if any(name.partition(".")[0] == "mcp" for name in names):
                offenders.append(f"{path}:{node.lineno}")
    assert offenders == []
