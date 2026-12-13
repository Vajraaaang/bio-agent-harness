"""A22, S01, S02. Offline contract projections, never a live service."""

import ast
import json
import re
from graphlib import CycleError, TopologicalSorter

import pytest

from .boundaries import surface_result
from .codec import canonical, digest, envelope
from .identity import check_identity, reject_dynamic
from .make_vectors import uid
from .schema import CATALOG, ROOT, Record, example, validate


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
    """M01, M02. V2 scopes aim IDs by session and other entity IDs by table."""
    origin = {"workspace": "v2:workspace", "ledger": "legacy", "schema": "devharness.ledger/2"}
    ids = [
        ("workspace", None, origin["workspace"]),
        ("ledger", None, origin["ledger"]),
        ("session", None, "s1"),
        ("session", None, "s2"),
        ("aim", "s1", "v2:ABC"),
        ("aim", "s2", "v2:ABC"),
        ("aim", "s1", "v2:abc"),
        ("aim", "s1", "e\u0301"),
        ("aim", "s1", "é"),
        ("aim", "s1", "é "),
        ("branch", None, "v2:ABC"),
        ("plan", None, "v2:ABC"),
        ("run", None, "v2:ABC"),
        ("joint_family", None, "v2:ABC"),
    ]
    entries: list[Record] = [
        dict(kind=kind, session_id=session, original=old, replacement=uid(i + 101))
        for i, (kind, session, old) in enumerate(ids)
    ]
    mapping = {
        "source_origin": digest("LegacyOrigin", envelope("LegacyOrigin", origin)),
        "bindings": entries,
    }
    check_identity(mapping, origin, entries)
    # Even a purported source inventory cannot declare an impossible primary key.
    for index, change in (
        (5, {"session_id": "s1"}),
        (4, {"session_id": "unknown"}),
        (4, {"original": "v2:abc"}),
        (7, {"original": "é"}),
        (9, {"original": "é"}),
        (11, {"kind": "run"}),
        (12, {"replacement": entries[4]["replacement"]}),
        (0, {"original": "new workspace"}),
        (1, {"original": "other ledger"}),
    ):
        mutated = entries.copy()
        mutated[index] = entries[index] | change
        with pytest.raises(ValueError, match="^IDENTITY_CONFLICT$"):
            check_identity(mapping | {"bindings": mutated}, origin, mutated)

    for replacement in ({"replacement": uid(900)}, {"original": "renamed"}):
        changed = entries[:-1] + [entries[-1] | replacement]
        with pytest.raises(ValueError, match="^IDENTITY_CONFLICT$"):
            check_identity(mapping | {"bindings": changed}, origin, entries)
    with pytest.raises(ValueError, match="^IDENTITY_CONFLICT$"):
        check_identity(mapping, origin | {"ledger": "other"}, entries)
    with pytest.raises(ValueError, match="^IDENTITY_CONFLICT$"):
        check_identity(mapping | {"source_origin": "f" * 64}, origin, entries)
    for invalid in (
        entries[4] | {"session_id": None},
        entries[11] | {"session_id": "s1"},
        {k: v for k, v in entries[4].items() if k != "session_id"},
    ):
        with pytest.raises(ValueError, match="LegacyIdentifier"):
            validate("LegacyIdentifier", invalid)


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


def test_aliased_import_injections() -> None:
    reject_dynamic(ast.parse("import math as m\nx=m.sqrt(4)"))
    reject_dynamic(ast.parse("from importlib import resources as r"))
    for snippet in (
        "from importlib import import_module as load\nload('devharness.runtime')",
        "import importlib as loader\nloader.import_module('devharness.runtime')",
        "from builtins import __import__ as load\nload('devharness.runtime')",
        "load=__import__\nload('devharness.runtime')",
        "import importlib as lib\nload=lib.import_module\nload('devharness.runtime')",
        "import builtins as b\ngetattr(b, '__import__')('devharness.runtime')",
        "import importlib as lib\ngetattr(lib, symbol)('devharness.runtime')",
        "from importlib import *\nimport_module('devharness.runtime')",
    ):
        with pytest.raises(ValueError, match="^FORBIDDEN$"):
            reject_dynamic(ast.parse(snippet))
