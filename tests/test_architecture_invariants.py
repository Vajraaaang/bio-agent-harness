"""Architecture invariants: 4-layer DAG, zero private cross-imports, and zero L4/clinical."""

from __future__ import annotations

import ast
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import tomllib
import zipfile
from pathlib import Path

from devharness.custody.ledger import CustodyLedger
from devharness.custody.policy import WorkspacePolicy, init_workspace_policy

REPO_ROOT = Path(__file__).resolve().parents[1]
SRC_ROOT = REPO_ROOT / "src" / "devharness"
LAYERS = ("custody", "bio", "runtime", "interfaces")
LAYER_RANK = {name: idx for idx, name in enumerate(LAYERS)}
FORBIDDEN_PREFIXES = ("evals", "examples", "scripts", "benchmarks", "experiments", "tests")


def _tarjan_sccs(graph: dict[str, set[str]]) -> list[list[str]]:
    index_counter = 0
    indices: dict[str, int] = {}
    lowlink: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    sccs: list[list[str]] = []

    def strongconnect(node: str) -> None:
        nonlocal index_counter
        indices[node] = index_counter
        lowlink[node] = index_counter
        index_counter += 1
        stack.append(node)
        on_stack.add(node)

        for dep in graph.get(node, ()):
            if dep not in indices:
                strongconnect(dep)
                lowlink[node] = min(lowlink[node], lowlink[dep])
            elif dep in on_stack:
                lowlink[node] = min(lowlink[node], indices[dep])

        if lowlink[node] == indices[node]:
            comp: list[str] = []
            while True:
                member = stack.pop()
                on_stack.remove(member)
                comp.append(member)
                if member == node:
                    break
            if len(comp) > 1 or node in graph.get(node, ()):
                sccs.append(comp)

    for v in graph:
        if v not in indices:
            strongconnect(v)
    return sccs


def test_strict_four_layer_dag_and_zero_cycles() -> None:
    """Enforce custody <- bio <- runtime <- interfaces with 0 SCCs and 0 upward imports."""
    py_files = sorted(SRC_ROOT.rglob("*.py"))
    assert len(py_files) >= 40
    graph: dict[str, set[str]] = {}
    for path in py_files:
        rel = path.relative_to(SRC_ROOT.parent)
        mod = ".".join(rel.with_suffix("").parts)
        if mod.endswith(".__init__"):
            mod = mod[: -len(".__init__")]
        parts = path.relative_to(SRC_ROOT).parts
        src_layer = parts[0] if len(parts) > 1 and parts[0] in LAYER_RANK else None
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        deps: set[str] = set()
        for node in ast.walk(tree):
            imported: list[str] = []
            if isinstance(node, ast.Import):
                imported = [alias.name for alias in node.names]
            elif isinstance(node, ast.ImportFrom) and node.module:
                imported = [node.module]
                if node.module.startswith("devharness."):
                    for alias in node.names:
                        assert not alias.name.startswith("_"), (
                            f"Cross-module private import forbidden: {path} <- "
                            f"{node.module}.{alias.name}"
                        )
            for target in imported:
                root_pkg = target.split(".")[0]
                assert root_pkg not in FORBIDDEN_PREFIXES, (
                    f"Production code in {path} cannot import {target!r}"
                )
                if target.startswith("devharness."):
                    deps.add(target)
                    tgt_parts = target.split(".")
                    if len(tgt_parts) > 1 and tgt_parts[1] in LAYER_RANK:
                        tgt_layer = tgt_parts[1]
                        assert src_layer is not None, (
                            f"Top-level {path} cannot import layer {tgt_layer}"
                        )
                        assert LAYER_RANK[tgt_layer] <= LAYER_RANK[src_layer], (
                            f"Upward import forbidden: {src_layer} ({path}) -> {tgt_layer}"
                        )
        graph[mod] = deps

    sccs = _tarjan_sccs(graph)
    assert sccs == [], f"Circular dependencies detected: {sccs}"


def test_no_shims_no_test_fixtures_in_src() -> None:
    """Reject sys.modules[__name__] shims and hardcoded 'synthetic-calibrated-fit' in src/."""
    for path in SRC_ROOT.rglob("*.py"):
        text = path.read_text(encoding="utf-8")
        assert "sys.modules[__name__]" not in text, f"Shim forbidden in {path}"
        assert "synthetic-calibrated-fit" not in text, f"Test fixture forbidden in {path}"


def test_clinical_release_and_l4_permanently_blocked() -> None:
    """Verify clinical_release_allowed=0 and L4 structurally unrepresentable."""
    with tempfile.TemporaryDirectory(prefix="dh_inv_") as tmpdir:
        ws = Path(tmpdir).resolve() / "ws"
        policy = init_workspace_policy(ws, "public_only")
        assert isinstance(policy, WorkspacePolicy)
        assert policy.clinical_release_allowed is False

        ledger = CustodyLedger(ws / ".devharness-daemon" / "devharness.sqlite3")
        with ledger.transaction() as conn:
            tables = [
                r["name"]
                for r in conn.execute(
                    "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
                ).fetchall()
            ]
            assert len(tables) <= 15, f"Too many ledger tables: {tables}"

        conn = sqlite3.connect(ledger.db_path)
        try:
            try:
                conn.execute(
                    "INSERT INTO sessions (session_id, title, workspace_mode, revision, "
                    "created_at, updated_at) VALUES ('s1', 't', 'public_only', 1, 'now', 'now')"
                )
                conn.execute(
                    "INSERT INTO branches (branch_id, session_id, parent_branch_id, title, "
                    "status, created_at) VALUES ('b1', 's1', NULL, 'main', 'active', 'now')"
                )
                with conn:
                    conn.execute(
                        "INSERT INTO aims (aim_id, session_id, branch_id, kind, question, "
                        "estimand, claim_type, epistemic_state, claim_tier, definition_json, "
                        "clinical_release_allowed) VALUES "
                        "('a1', 's1', 'b1', 'de', 'q', 'e', 'differential_expression', "
                        "'E0', 'L4', '{}', 0)"
                    )
                raise AssertionError("SQLite accepted forbidden claim_tier='L4'")
            except sqlite3.IntegrityError:
                pass

            try:
                with conn:
                    conn.execute(
                        "INSERT INTO events (event_id, session_id, kind, payload_json, "
                        "payload_sha256, prev_sha256, event_sha256, created_at, "
                        "clinical_release_allowed) VALUES "
                        "('e1', 's1', 'k', '{}', '0', '0', '0', 'now', 1)"
                    )
                raise AssertionError("SQLite accepted clinical_release_allowed=1")
            except sqlite3.IntegrityError:
                pass
        finally:
            conn.close()


def test_pyproject_excludes_unused_deps_and_non_src_dirs() -> None:
    """Confirm unused heavy deps were dropped and wheel config isolates src/devharness only."""
    pyproject = tomllib.loads((REPO_ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    deps = " ".join(pyproject["project"]["dependencies"]).lower()
    for removed in ("langgraph", "langchain-core", "tree-sitter", "networkx"):
        assert removed not in deps
    assert "zarr>=3" in deps.replace(" ", "")

    find_cfg = pyproject["tool"]["setuptools"]["packages"]["find"]
    assert find_cfg["where"] == ["src"]
    assert "devharness*" in find_cfg["include"]

    required_entries = (
        "devharness/py.typed",
        "devharness/bio/calibration/manifests.json",
        "devharness/runtime/seccomp/minimal-compute.json",
        "devharness/runtime/images.lock.json",
        "devharness/interfaces/studio_static/index.html",
    )

    def _assert_wheel_ok(whl: Path) -> None:
        assert whl.exists() and whl.stat().st_size > 0, f"Empty/missing wheel: {whl}"
        with zipfile.ZipFile(whl) as zf:
            names = zf.namelist()
        assert len(names) > 0
        for bad in ("evals/", "examples/", "tests/", "benchmarks/", "scripts/", "experiments/"):
            assert not any(n.startswith(bad) for n in names), f"Forbidden prefix {bad} in {whl}"
        for req in required_entries:
            assert req in names, f"Missing {req} in {whl}"

    dist_dir = REPO_ROOT / "dist"
    if dist_dir.exists():
        dist_wheels = sorted(dist_dir.glob("devharness-*.whl"))
        assert dist_wheels, "dist/ exists without a devharness-*.whl artifact"
        for whl in dist_wheels:
            _assert_wheel_ok(whl)
        return

    with tempfile.TemporaryDirectory(prefix="dh_wheel_test_") as td:
        tp = Path(td)
        stage_dir = tp / "stage"
        stage_dir.mkdir()
        for doc_name in ("pyproject.toml", "README.md", "LICENSE", "NOTICE.md"):
            if (REPO_ROOT / doc_name).exists():
                shutil.copy2(REPO_ROOT / doc_name, stage_dir / doc_name)
        shutil.copytree(
            REPO_ROOT / "src",
            stage_dir / "src",
            ignore=shutil.ignore_patterns("__pycache__", "*.egg-info", "*.pyc"),
        )
        for non_pkg in ("evals", "examples", "tests", "benchmarks", "scripts", "experiments"):
            (stage_dir / non_pkg).mkdir(exist_ok=True)
            (stage_dir / non_pkg / "__init__.py").write_text("", encoding="utf-8")
        out_dir = tp / "dist"
        out_dir.mkdir()
        uv_bin = shutil.which("uv")
        if uv_bin is not None:
            cmd = [
                uv_bin,
                "build",
                "--wheel",
                "--offline",
                "--out-dir",
                str(out_dir),
                str(stage_dir),
            ]
        else:
            cmd = [
                sys.executable,
                "-m",
                "build",
                "--wheel",
                "--outdir",
                str(out_dir),
                str(stage_dir),
            ]
        subprocess.run(cmd, check=True, capture_output=True, text=True)
        built_wheels = sorted(out_dir.glob("devharness-*.whl"))
        assert len(built_wheels) == 1
        _assert_wheel_ok(built_wheels[0])
