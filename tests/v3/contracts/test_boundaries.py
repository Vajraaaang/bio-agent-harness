"""A22, S01, S02. Offline contract projections, never a live service."""

import ast
import json
import re
from graphlib import CycleError, TopologicalSorter

import pytest

from .boundaries import check_identity, surface_result
from .codec import canonical
from .make_vectors import uid
from .schema import CATALOG, ROOT, example, validate


def test_surface_parity() -> None:
    channels = ("direct", "cli", "mcp", "studio", "export")
    expected = example("EligibilityDecision") | {"applicable_evidence_ceiling": "L1"}
    command = example("Command") | {"verb": "artifact_query"}
    for stale, code in ((False, None), (True, "SCOPE_FENCED")):
        results = []
        for channel in channels:
            decision = surface_result(channel, command, "human", "public_only", stale)
            validate("EligibilityDecision", decision)
            results.append(canonical(decision))
        if code:
            expected.update(
                eligible=False,
                reasons=[code],
                applicable_evidence_ceiling="none",
                required_actions=["reverify"],
            )
        assert results == [canonical(expected)] * len(channels)
    for channel in channels:
        denied = surface_result(channel, command, "agent", "private_offline", False)
        assert denied["reasons"] == ["PRIVATE_DENIED"]
        with pytest.raises(ValueError):
            surface_result(channel, command | {"claim_tier": "L3"}, "human", "public_only", False)
        with pytest.raises(ValueError):
            surface_result(channel, command | {"verb": "approve"}, "agent", "public_only", False)


def test_dependency_injections(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.syspath_prepend(str(ROOT / "tests"))
    from test_architecture_invariants import validate_module_imports

    module = "devharness.custody.contracts"
    good = validate_module_imports(
        ast.parse("from .canonical import sha256_bytes"), module_name=module
    )
    assert good == {"devharness.custody.canonical"}
    for code in (
        "import devharness.bio.design",
        "from . import _secret",
        "import tests",
        "import importlib\nimportlib.import_module('devharness.runtime')",
        "__import__('devharness.interfaces')",
    ):
        with pytest.raises(AssertionError):
            validate_module_imports(ast.parse(code), module_name=module)
    for peer in (module, "devharness.custody.other"):
        graph = {
            m: validate_module_imports(ast.parse("import " + n), module_name=m)
            for m, n in ((module, peer), (peer, module))
        }
        with pytest.raises(CycleError):
            tuple(TopologicalSorter(graph).static_order())


def test_legacy_identity() -> None:
    ids = [
        ("workspace", "v2:ABC"),
        ("aim", "v2:ABC"),
        ("aim", "v2:abc"),
        ("aim", "e\u0301"),
        ("aim", "é"),
        ("branch", "a/b"),
    ]
    entries = [
        {"kind": kind, "original": old, "replacement": uid(i + 1)}
        for i, (kind, old) in enumerate(ids)
    ]
    mapping = example("IdentifierMap") | {"bindings": entries}
    validate("IdentifierMap", mapping)
    check_identity(mapping, entries)
    for change in (
        {"replacement": uid(1)},
        {"original": "v2:abc"},
        {"kind": "workspace"},
        {"original": "normalized"},
    ):
        mutated = entries.copy()
        mutated[1] = mutated[1] | change
        with pytest.raises(ValueError, match="IDENTITY_CONFLICT"):
            check_identity(mapping | {"bindings": mutated}, entries)


def test_closed_operation_register() -> None:
    source = (ROOT / "docs/v3/OPERATIONS.md").read_text()
    verbs = re.findall(r"^\| `(\w+)` \|", source, re.M)
    provider = re.findall(r"^(\w+)\(.*?\)$", source, re.M)
    assert len(verbs) == 19 and set(verbs) == CATALOG["commands"].keys()
    assert len(provider) == 9 and set(provider) == CATALOG["provider"].keys()
    for interface in ("commands", "internal", "provider"):
        for request, result in CATALOG[interface].values():
            assert {request, result} <= CATALOG["records"].keys()
    assert {"witness_append", "witness_lookup", "can_use"} <= CATALOG["internal"].keys()
    for name in (
        "Conclusion",
        "Review",
        "EligibilityDecision",
        "ExportPackage",
        "ReleaseAssessment",
    ):
        for change in ({"clinical_release_allowed": True}, {"tier": "L4"}, {"maximum_tier": "L4"}):
            with pytest.raises(ValueError):
                validate(name, example(name) | change)


def test_neutral_projection() -> None:
    neutral = example("NeutralProjection")
    validate("NeutralProjection", neutral)
    assert canonical(neutral) == b'{"status":"pending"}'
    for key in ("id", "digest", "error", "progress", "timing", "size", "opening", "logs"):
        with pytest.raises(ValueError):
            validate("NeutralProjection", neutral | {key: "canary"})
    assert all("L4" not in choices for choices in CATALOG["enums"].values())
    assert json.loads(canonical(example("ExportPackage")))["clinical_release_allowed"] is False
