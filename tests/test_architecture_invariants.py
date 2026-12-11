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
from collections.abc import Collection
from pathlib import Path

import pytest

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


def _extract_interfaces_static_exports(
    tree: ast.AST, *, src_label: str | Path
) -> tuple[dict[str, tuple[str, str]], set[int]]:
    """Validate devharness.interfaces.__init__ static _EXPORTS dispatch and return allowed calls."""
    exports_dict: ast.Dict | None = None
    getattr_fn: ast.FunctionDef | None = None
    if isinstance(tree, ast.Module):
        for stmt in tree.body:
            if (
                isinstance(stmt, ast.AnnAssign)
                and isinstance(stmt.target, ast.Name)
                and stmt.target.id == "_EXPORTS"
                and isinstance(stmt.value, ast.Dict)
            ):
                exports_dict = stmt.value
            elif (
                isinstance(stmt, ast.Assign)
                and len(stmt.targets) == 1
                and isinstance(stmt.targets[0], ast.Name)
                and stmt.targets[0].id == "_EXPORTS"
                and isinstance(stmt.value, ast.Dict)
            ):
                exports_dict = stmt.value
            elif isinstance(stmt, ast.FunctionDef) and stmt.name == "__getattr__":
                getattr_fn = stmt

    assert exports_dict is not None, f"Missing static _EXPORTS dict in {src_label}"
    parsed: dict[str, tuple[str, str]] = {}
    for k_node, v_node in zip(exports_dict.keys, exports_dict.values, strict=True):
        assert isinstance(k_node, ast.Constant) and isinstance(k_node.value, str), (
            f"Non-static _EXPORTS key in {src_label}"
        )
        assert (
            isinstance(v_node, ast.Tuple)
            and len(v_node.elts) == 2
            and isinstance(v_node.elts[0], ast.Constant)
            and isinstance(v_node.elts[0].value, str)
            and isinstance(v_node.elts[1], ast.Constant)
            and isinstance(v_node.elts[1].value, str)
        ), f"Non-static _EXPORTS target in {src_label}"
        mod_target, attr_target = v_node.elts[0].value, v_node.elts[1].value
        assert mod_target.startswith("devharness.interfaces."), (
            f"_EXPORTS target outside devharness.interfaces.*: {mod_target!r}"
        )
        assert not any(seg.startswith("_") for seg in mod_target.split(".")[1:]), (
            f"Private module in _EXPORTS: {mod_target!r}"
        )
        assert not attr_target.startswith("_"), f"Private attr in _EXPORTS: {attr_target!r}"
        parsed[k_node.value] = (mod_target, attr_target)

    allowed_calls: set[int] = set()
    if getattr_fn is not None:
        for sub in ast.walk(getattr_fn):
            if isinstance(sub, ast.Call):
                fn = sub.func
                is_im = (isinstance(fn, ast.Name) and fn.id == "import_module") or (
                    isinstance(fn, ast.Attribute) and fn.attr == "import_module"
                )
                if is_im and len(sub.args) == 1 and isinstance(sub.args[0], ast.Name):
                    allowed_calls.add(id(sub))
    return parsed, allowed_calls


def _check_import_target(
    target: str,
    *,
    module_name: str,
    src_layer: str | None,
    src_label: str | Path,
) -> None:
    if not target:
        return
    root_pkg = target.split(".")[0]
    assert root_pkg not in FORBIDDEN_PREFIXES, (
        f"Production code in {src_label} cannot import {target!r}"
    )
    if target == "devharness" or target.startswith("devharness."):
        tgt_parts = target.split(".")
        for seg in tgt_parts[1:]:
            assert not seg.startswith("_"), (
                f"Private module import forbidden: {src_label} -> {target!r}"
            )
        if len(tgt_parts) > 1 and tgt_parts[1] in LAYER_RANK:
            tgt_layer = tgt_parts[1]
            assert src_layer is not None, (
                f"Top-level {src_label} ({module_name}) cannot import layer {tgt_layer}"
            )
            assert LAYER_RANK[tgt_layer] <= LAYER_RANK[src_layer], (
                f"Upward import forbidden: {src_layer} ({src_label}) -> {tgt_layer}"
            )


def _resolve_from_module(
    node: ast.ImportFrom,
    *,
    pkg_parts: list[str],
    src_label: str | Path,
) -> str:
    if node.level == 0:
        return node.module or ""
    strip = node.level - 1
    assert len(pkg_parts) > 0 and strip <= len(pkg_parts), (
        f"Relative import escapes package root in {src_label}"
    )
    base_parts = pkg_parts[: len(pkg_parts) - strip]
    resolved_mod = ".".join([*base_parts, node.module] if node.module else base_parts)
    assert resolved_mod, f"Empty resolved relative import in {src_label}"
    return resolved_mod


def _check_dynamic_import_call(
    node: ast.Call,
    *,
    allowed_import_module_ids: set[int],
    src_label: str | Path,
) -> None:
    fn = node.func
    call_name: str | None = None
    if isinstance(fn, ast.Name):
        call_name = fn.id
    elif isinstance(fn, ast.Attribute):
        call_name = fn.attr
    if call_name == "__import__":
        raise AssertionError(f"Dynamic __import__ forbidden in {src_label}")
    if call_name == "import_module" and id(node) not in allowed_import_module_ids:
        raise AssertionError(f"Dynamic import_module forbidden in {src_label}")


def validate_module_imports(
    tree: ast.AST,
    *,
    module_name: str,
    is_package: bool = False,
    known_modules: Collection[str] = (),
    src_label: str | Path = "<ast>",
) -> set[str]:
    """Validate 4-layer DAG, relative/root/private/dynamic imports, and return devharness deps."""
    known = set(known_modules)
    src_parts = module_name.split(".")
    src_layer = src_parts[1] if len(src_parts) > 1 and src_parts[1] in LAYER_RANK else None
    package_name = module_name if is_package else module_name.rpartition(".")[0]
    pkg_parts = [p for p in package_name.split(".") if p]

    deps: set[str] = set()
    allowed_import_module_ids: set[int] = set()
    if module_name == "devharness.interfaces" and is_package:
        exports, allowed_import_module_ids = _extract_interfaces_static_exports(
            tree, src_label=src_label
        )
        deps.update(mod_target for mod_target, _attr in exports.values())

    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                _check_import_target(
                    alias.name, module_name=module_name, src_layer=src_layer, src_label=src_label
                )
                if alias.name == "devharness" or alias.name.startswith("devharness."):
                    deps.add(alias.name)
        elif isinstance(node, ast.ImportFrom):
            resolved_mod = _resolve_from_module(node, pkg_parts=pkg_parts, src_label=src_label)
            _check_import_target(
                resolved_mod, module_name=module_name, src_layer=src_layer, src_label=src_label
            )
            if resolved_mod == "devharness" or resolved_mod.startswith("devharness."):
                for alias in node.names:
                    if alias.name == "*":
                        deps.add(resolved_mod)
                        continue
                    assert not alias.name.startswith("_"), (
                        f"Cross-module private import forbidden: {src_label} <- "
                        f"{resolved_mod}.{alias.name}"
                    )
                    candidate = f"{resolved_mod}.{alias.name}"
                    if candidate in known or (
                        resolved_mod == "devharness" and alias.name in LAYER_RANK
                    ):
                        _check_import_target(
                            candidate,
                            module_name=module_name,
                            src_layer=src_layer,
                            src_label=src_label,
                        )
                        deps.add(candidate)
                    else:
                        deps.add(resolved_mod)
        elif isinstance(node, ast.Call):
            _check_dynamic_import_call(
                node,
                allowed_import_module_ids=allowed_import_module_ids,
                src_label=src_label,
            )

    return deps


def test_strict_four_layer_dag_and_zero_cycles() -> None:
    """Enforce custody <- bio <- runtime <- interfaces with 0 SCCs and 0 upward imports."""
    py_files = sorted(SRC_ROOT.rglob("*.py"))
    assert len(py_files) >= 40
    mod_map: dict[str, tuple[Path, bool]] = {}
    for path in py_files:
        rel = path.relative_to(SRC_ROOT.parent)
        is_pkg = path.name == "__init__.py"
        mod = ".".join(rel.with_suffix("").parts)
        if mod.endswith(".__init__"):
            mod = mod[: -len(".__init__")]
        mod_map[mod] = (path, is_pkg)

    graph: dict[str, set[str]] = {}
    for mod, (path, is_pkg) in mod_map.items():
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        graph[mod] = validate_module_imports(
            tree,
            module_name=mod,
            is_package=is_pkg,
            known_modules=mod_map,
            src_label=path,
        )

    sccs = _tarjan_sccs(graph)
    assert sccs == [], f"Circular dependencies detected: {sccs}"


def test_ast_import_validator_rejects_relative_root_private_and_dynamic_imports() -> None:
    """Targeted regression tests for synthetic offending AST patterns."""
    known = {
        "devharness",
        "devharness.custody",
        "devharness.custody.ledger",
        "devharness.interfaces",
        "devharness.interfaces.cli",
    }
    cases = [
        ("devharness.custody.ledger", False, "from ..interfaces import cli"),
        ("devharness.custody.ledger", False, "from . import _secret"),
        ("devharness.custody.ledger", False, "from devharness import interfaces"),
        ("devharness.custody.ledger", False, "from devharness import _priv"),
        ("devharness.custody.ledger", False, "import devharness._priv"),
        ("devharness.custody.ledger", False, "import devharness.custody._priv"),
        (
            "devharness.custody.ledger",
            False,
            'import importlib\nimportlib.import_module("evals.runner")',
        ),
        ("devharness.custody.ledger", False, '__import__("evals.runner")'),
    ]
    for mod, is_pkg, code in cases:
        with pytest.raises(AssertionError):
            validate_module_imports(
                ast.parse(code),
                module_name=mod,
                is_package=is_pkg,
                known_modules=known,
                src_label=f"<synthetic:{code!r}>",
            )

    # Submodule-level cycle tracking catches a <-> b without collapsing to parent package
    cycle_graph = {
        "devharness.custody.a": validate_module_imports(
            ast.parse("from devharness.custody import b"),
            module_name="devharness.custody.a",
            known_modules={"devharness.custody.a", "devharness.custody.b"},
        ),
        "devharness.custody.b": validate_module_imports(
            ast.parse("from devharness.custody import a"),
            module_name="devharness.custody.b",
            known_modules={"devharness.custody.a", "devharness.custody.b"},
        ),
    }
    assert _tarjan_sccs(cycle_graph) != []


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
