"""Reconcile the T00 crosswalk against the reviewed registers and actual test symbols."""

import ast
import json
import re
from pathlib import Path

HERE = Path(__file__).resolve().parent
DOCS = HERE.parents[2] / "docs/v3"


def evidence_references() -> set[str]:
    sections = {
        "§" + number
        for source in DOCS.glob("*.md")
        for number in re.findall(r"^## (\d+)\.", source.read_text(), re.M)
    }
    tests = {
        f"{source.name}::{node.name}"
        for source in HERE.glob("test_*.py")
        for node in ast.parse(source.read_text()).body
        if isinstance(node, ast.FunctionDef) and node.name.startswith("test_")
    }
    return sections | tests


def test_traceability() -> None:
    spec = (DOCS / "SPECIFICATION.md").read_text()
    obligations = dict(re.findall(r"^\| ((?:SCI|STAT|CUST)-\d+) \| (.*?) \|$", spec, re.M))
    catalog = json.loads((HERE.parents[2] / "contracts/v3/catalog.json").read_text())
    assert catalog["invariants"] == obligations
    invariants = set(obligations)
    acceptance = (DOCS / "ACCEPTANCE.md").read_text()
    owners = {
        case: re.findall(r"\[(T\w+)\]", assigned)
        for case, assigned in re.findall(r"^\| ([ASM]\d+[a-z]?) \| (.*?) \|", acceptance, re.M)
    }
    assert len(invariants) == 32 and len(owners) == 49
    records = catalog["records"]
    references = evidence_references()
    matrix = (DOCS / "decisions/traceability.md").read_text()
    assert "Integration status for every row is **NOT_EVALUATED**" in matrix
    seen: set[str] = set()
    linked: set[str] = set()
    cited: set[str] = set()
    for line in matrix.splitlines():
        if not line.startswith("| ") or line.startswith("| ID "):
            continue
        key, schemas, challenge, decision, checks, links = (
            cell.strip().replace("`", "") for cell in line.strip("|").split("|")
        )
        assert key not in seen and challenge and decision, key
        seen.add(key)
        assert schemas and set(schemas.split()) <= records.keys(), key
        assert checks, key
        cited.update(checks.split())
        if key in invariants:
            assert any(key in records[name]["invariants"] for name in schemas.split()), key
            assert links and set(links.split()) <= owners.keys(), key
            linked.update(links.split())
        else:
            assert links.split() == owners[key], key
            if "T00" in owners[key]:
                assert "::test_" in checks, key
    assert seen == invariants | owners.keys()
    assert linked == owners.keys()
    assert not cited - references, f"Missing evidence: {sorted(cited - references)}"
