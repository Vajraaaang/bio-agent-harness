"""Offline contract probes for V2 identity preservation and static import restrictions."""

import ast

from .codec import digest, envelope
from .schema import Record, validate


def check_identity(mapping: Record, origin: Record, trusted: list[Record]) -> None:
    """Compare a synthetic map to the pinned origin, allocation and exact source keys."""
    validate("LegacyOrigin", origin)
    validate("IdentifierMap", mapping)
    source = digest("LegacyOrigin", envelope("LegacyOrigin", origin))
    rows: list[Record] = mapping["bindings"]
    keys = {(row["kind"], row["session_id"], row["original"]) for row in rows}
    targets = {row["replacement"] for row in rows}
    if (
        origin["schema"] != "devharness.ledger/2"
        or mapping["source_origin"] != source
        or rows != trusted
        or len(keys) != len(rows)
        or len(targets) != len(rows)
    ):
        raise ValueError("IDENTITY_CONFLICT")
    for kind in ("workspace", "ledger"):
        if [name for k, _, name in keys if k == kind] != [origin[kind]]:
            raise ValueError("IDENTITY_CONFLICT")
    for kind, session, _ in keys:
        if kind == "aim" and ("session", None, session) not in keys:
            raise ValueError("IDENTITY_CONFLICT")


def reject_dynamic(tree: ast.Module) -> None:
    """Reject importer acquisition in A22 snippets, before calls can hide behind aliases."""
    forbidden = {"__import__", "import_module"}
    modules = {"builtins", "importlib"}
    aliases = {
        alias.asname or alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
        if alias.name in modules
    }
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.module in modules:
            if any(alias.name in forbidden | {"*"} for alias in node.names):
                raise ValueError("FORBIDDEN")
        if isinstance(node, ast.Name) and node.id in forbidden:
            raise ValueError("FORBIDDEN")
        if isinstance(node, ast.Attribute) and node.attr in forbidden:
            raise ValueError("FORBIDDEN")
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            if node.func.id == "getattr" and len(node.args) >= 2:
                subject, name = node.args[:2]
                if isinstance(subject, ast.Name) and subject.id in aliases:
                    raise ValueError("FORBIDDEN")
                if isinstance(name, ast.Constant) and name.value in forbidden:
                    raise ValueError("FORBIDDEN")
