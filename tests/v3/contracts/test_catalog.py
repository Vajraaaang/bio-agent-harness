"""Independent R2.1 shape inventory and minimal counterexamples before any execution."""

import json
import re
from pathlib import Path
from typing import Any

import pytest

from .schema import CATALOG, ROOT, SCHEMA, example, validate, validate_envelope

DOCS = ROOT / "docs" / "v3"
HERE = Path(__file__).resolve().parent


def test_reviewed_inventory() -> None:
    source = (DOCS / "CONTRACTS.md").read_text()
    reviewed = re.findall(r"^(\w+)\((.*?)\)$", source, re.M | re.S)
    assert len(reviewed) == 39
    counts = [0, 0, 0, 0]
    for name, spec in reviewed:
        fields = dict(field.strip().split(":") for field in spec.split(","))
        actual = CATALOG["records"][name]["fields"]
        assert actual.keys() == fields.keys(), name
        for key, spelling in fields.items():
            field = actual[key]
            counts[0] += 1
            counts[1] += spelling.endswith("?")
            assert field.endswith("?") == spelling.endswith("?"), (name, key)
            base = spelling.strip("[]?")
            if base == "D":
                counts[2] += 1
                assert field.strip("+[]{}?").startswith(("@", "!")), (name, key)
            if base.startswith("@"):
                counts[3] += 1
                assert field.strip("+[]{}?") == base
            assert spelling.startswith("[") == field.startswith(("[", "{", "+[", "+{"))
            if "|" in base:
                assert set(CATALOG["enums"][field]) == set(base.split("|"))
    assert counts == [433, 63, 217, 18]


def test_catalog_closed_and_linked() -> None:
    types = SCHEMA["$defs"]
    for name, info in CATALOG["records"].items():
        assert info["owner"] in ("custody", "bio", "runtime", "interfaces")
        assert info["invariants"] and set(info["invariants"]) <= CATALOG["invariants"].keys()
        shape = types[name]
        assert shape["additionalProperties"] is False
        assert set(shape["required"]) == set(shape["properties"]) == set(info["fields"])
        for code in info["fields"].values():
            target = code.strip("+[]{}?")
            if target.startswith("@"):
                assert set(target[1:].split("|")) <= CATALOG["records"].keys(), (name, code)
            elif target.startswith("!"):
                assert target[1:] in CATALOG["raw"], (name, code)
            else:
                assert target in types, (name, code)
    for ref in re.findall(r'"#/\$defs/(\w+)"', json.dumps(SCHEMA)):
        assert ref in types
    assert "L4" not in json.dumps(SCHEMA)


@pytest.mark.parametrize("name", sorted(CATALOG["records"].keys() - {"Envelope"}))
def test_required_closed_payload(name: str) -> None:
    payload = example(name)
    validate(name, payload)
    with pytest.raises(ValueError):
        validate(name, {**payload, "caller_override": True})
    for field in payload:
        with pytest.raises(ValueError):
            validate(name, {k: v for k, v in payload.items() if k != field})


@pytest.mark.parametrize("case", json.loads((HERE / "wire_cases.json").read_text()))
def test_wire(case: dict[str, Any]) -> None:
    name = case["type"]
    good = {**example(name), **case["positive"]}
    validate(name, good)
    for attack in case["negative"]:
        with pytest.raises(ValueError):
            validate(name, {**good, **attack})


def test_envelope_confusion_and_privilege() -> None:
    good = {
        "schema_version": "urn:devharness:v3:Genesis:1",
        "workspace_mode": "public_only",
        "workspace_id": "11111111-1111-4111-8111-111111111111",
        "privacy_domain_id": "22222222-2222-4222-8222-222222222222",
        "clinical_release_allowed": False,
        "payload": {"kind": "events"},
    }
    validate_envelope(good)
    for patch in [
        {"schema_version": "urn:devharness:v3:Genesis:2"},
        {"schema_version": "urn:devharness:v3:Task:1"},
        {"workspace_id": "ffffffff-ffff-ffff-ffff-ffffffffffff"},
        {"payload": {"kind": "events", "override": True}},
        {"clinical_release_allowed": True},
        {"clinical_release_allowed": 0},
        {"clinical_release_allowed": None},
        {"tier": "L4"},
    ]:
        with pytest.raises(ValueError):
            validate_envelope({**good, **patch})
